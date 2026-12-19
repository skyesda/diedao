"""本机媒体取帧。浏览器仅提交静态帧，不保存音轨和原始媒体。"""
import math
import threading
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from flask import jsonify, request

from media_utils import MediaError, save_image

_lock = threading.Lock()
KINDS = {"camera": "本机摄像头", "video": "本地视频"}


def _position(seconds):
    whole = int(seconds)
    return f"{whole//3600:02}:{whole//60%60:02}:{whole%60:02}.{round(seconds*1000)%1000:03}"


def _clock(event, seconds):
    if not event["recorded_at"]:
        return _position(seconds)
    base = datetime.fromisoformat(event["recorded_at"])
    return (base + timedelta(seconds=seconds)).strftime("%H:%M:%S.%f")[:-3]


def _knife_frame(frame, detections, classify):
    labeled = [(d, classify(d["label"])) for d in detections]
    options = [(d, hit) for d, hit in labeled if hit]
    det, hit = max(options, key=lambda pair: (pair[1][2], pair[0]["conf"]), default=(None, None))
    category, key, knife = hit or ("未检出", None, False)
    frame.update(category=category, target_kind="knife" if knife else key,
                 confusable_key=key, conf=det["conf"] if det else 0,
                 box=det["norm"] if det else None,
                 detection_source=det.get("source_model") if det else None,
                 detected_label=det["label"] if det else None,
                 detections=[d for d, label in options if label[2] or label[1] == key])


def capture_frame(runtime, directory, engine, context, settings, decorate, *,
                  fall_candidates=None, observed_posture=None, classify=None, persist=None):
    """一组画面共享一条记录，按视频位置或本机单调时钟计时。"""
    kind = request.form.get("kind")
    previous_id = request.form.get("id", "")
    file = request.files.get("frame")
    if file is None or kind not in KINDS:
        return jsonify(error="请提供视频或摄像头的单帧图片"), 400
    try:
        seconds = round(float(request.form.get("seconds", "")), 3)
        if not math.isfinite(seconds) or not 0 <= seconds < 8640000:
            raise ValueError
        info = context()
        if info["recorded_at"]:
            datetime.fromisoformat(info["recorded_at"]) + timedelta(seconds=seconds)
    except (MediaError, ValueError, OverflowError):
        return jsonify(error="请检查画面时间及记录日期"), 400
    with _lock:
        events = runtime["events"]
        old = next((ev for ev in events if ev["id"] == previous_id), None)
        if previous_id and (old is None or old.get("capture_kind") != kind or
                            old["status"] != "待复核" or old.get("media_type") != "sequence"):
            return jsonify(error="该段已复核或清空，请重新开始识别"), 409
        if old and seconds <= old["frames"][-1]["seconds"]:
            return jsonify(error="采集时间未前进，请重新开始识别"), 409
        if old:
            info = {key: old[key] for key in info}
        elif kind == "camera":
            info.update(recorded_at=datetime.now().isoformat(timespec="milliseconds"),
                        time_source="本机摄像头采集时间")
            info["time"] = info["recorded_at"][11:19]
        elif info["recorded_at"]:
            info["time_source"] = "视频起始时间由用户填写"
        else:
            info.update(time_source="视频内相对时间", time="片内 " + _position(seconds))
        try:
            url, image, _ = save_image(file, directory)
        except MediaError as exc:
            return jsonify(error=str(exc)), 400
        accepted = False
        try:
            with image:
                signature = sha256(image.tobytes()).hexdigest() if fall_candidates else None
                result = engine.predict(image)
            if not result.get("available"):
                return jsonify(error=result.get("message") or "模型未就绪"), 503
            if events is not runtime["events"] or (old and old["status"] != "待复核"):
                return jsonify(error="记录发生变动，已停止本次采集"), 409

            # 每两分钟分为一条新记录。跌倒任务保留跨段所需的前序证据。
            split = old and (seconds - old["chunk_start"] >= 120 or len(old["frames"]) >= 360)
            if old and not split:
                event = dict(old)
                event["frames"] = list(old["frames"])
                if fall_candidates:
                    event["fall_samples"] = list(old["fall_samples"])
            else:
                event = dict(info, id="EV-" + uuid4().hex[:10], media_type="sequence",
                             capture_kind=kind, channel=KINDS[kind], status="待复核", history=[],
                             frames=[], chunk_start=seconds, inference_ms=0, ongoing=False, conf=0,
                             scene_conf=None, scene=url, evidence_frame=url, poster=url, box=None,
                             detections=[], note=KINDS[kind] + " · 本机取帧，仅供人工核查。")
                if fall_candidates:
                    event.update(posture="未检出", fall_samples=[])
                    if split and old.get("fall_samples"):
                        start = seconds - settings["duration_threshold"] - 1.1
                        tail = [s for s in old["fall_samples"] if s["t"] >= start][-130:]
                        if tail:
                            tail_frames = old["frames"][-len(tail):]
                            event.update(
                                fall_samples=tail,
                                frames=tail_frames,
                                scene_conf=max((f.get("scene_conf") or 0 for f in tail_frames), default=0),
                            )
            t = _clock(event, seconds)
            frame = dict(src=url, seconds=seconds, timestamp_s=seconds, time=t, t=t,
                         label=KINDS[kind] + " · " + _position(seconds), analyzed=True)
            if fall_candidates:
                samples = event["fall_samples"]
                repeat = any(s.get("signature") == signature for s in samples)
                action = result.get("action")
                samples.append(dict(t=seconds, detections=result["detections"], repeat=repeat,
                                    signature=signature, action=action))
                candidates = fall_candidates(result["detections"], settings, action)
                frame.update(detections=candidates, conf=max((d["conf"] for d in candidates), default=0),
                             repeat=repeat, scene_conf=result.get("scene_conf"), action=action,
                             observations=observed_posture(result["detections"], action))
                event["scene_conf"] = max(event["scene_conf"] or 0, frame["scene_conf"] or 0)
                event["action"] = action or event.get("action")
            else:
                _knife_frame(frame, result["detections"], classify)
                if not event["frames"] or (frame["target_kind"] == "knife", frame["conf"]) > (
                        event.get("target_kind") == "knife", event["conf"]):
                    event.update({k: frame[k] for k in ("category", "target_kind", "confusable_key", "conf",
                                 "box", "detected_label", "detection_source", "detections")})
                    event.update(scene=url, evidence_frame=url, poster=url, object=frame["category"])
            event["frames"].append(frame)
            event["sequence_span"] = round(seconds - event["frames"][0]["seconds"], 3)
            event["inference_ms"] = round(event["inference_ms"] + result["elapsed_ms"], 1)
            if result.get("degraded"):
                event.update(degraded=True, note="部分模型不可用，请人工核实。")
            item = decorate(event, settings, event["id"])
            if old and not split:
                events[events.index(old)] = event
            else:
                events.insert(0, event)
            accepted = True
            runtime.update(selected=event["id"], elapsed_ms=event["inference_ms"], notice=event["note"])
            if persist is not None:
                persist(event)
            return jsonify(id=event["id"], frame=item["frames"][-1], alarm=item["alarm_ready"],
                           duration=item.get("duration_s"), trigger_at=item.get("trigger_at"),
                           degraded=bool(event.get("degraded")), inference_ms=result["elapsed_ms"])
        finally:
            if not accepted:
                (directory / Path(url).name).unlink(missing_ok=True)

