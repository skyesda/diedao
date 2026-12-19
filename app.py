"""订单03 人员晕倒、跌倒识别 —— 本地离线 Web 界面（Flask）。

运行：
    C:\\Users\\18083\\Anaconda\\envs\\yolov8-env\\python.exe app.py
默认端口 8103。默认使用 models/fall.pt 和 models/fall_scene_classifier.pt。
使用 ORDER_MODEL_PATH 可以指定单独的自定义定位权重。
"""
from __future__ import annotations

import contextlib
import copy
import json
import math
import os
import threading
import time
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from flask import Flask, jsonify, render_template, request

from fall_rules import (
    ACTION_EXCLUSIONS,
    EXCLUDE_LABELS,
    action_exclusion,
    classify_fall_label,
    fall_candidates,
    fall_exclusion,
    fall_track,
    longest_fall,
    observed_posture,
)
from history_store import HistoryStore
from media_utils import MediaError, save_image
from yolo_engine import FallEngine, YoloEngine

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
UPLOAD_DIR = BASE_DIR / "static" / "uploads"
EVENTS_PATH = DATA_DIR / "events.json"
SETTINGS_PATH = DATA_DIR / "settings.json"
HISTORY_DB = Path(os.environ.get("ORDER_HISTORY_DB", DATA_DIR / "history.db"))
MODEL_PATH = Path(os.environ.get("ORDER_MODEL_PATH", BASE_DIR / "models" / "fall.pt"))

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024
app.json.ensure_ascii = False
app.config["TEMPLATES_AUTO_RELOAD"] = True


@app.errorhandler(413)
def too_large(_e):
    return jsonify({"error": "上传文件过大：每张静态图片不超过 20MB，整次上传不超过 200MB"}), 413

engine = (
    FallEngine(MODEL_PATH, BASE_DIR / "models" / "fall_scene_classifier.pt")
    if "ORDER_MODEL_PATH" not in os.environ else YoloEngine(MODEL_PATH, default_conf=0.2)
)
if "ORDER_MODEL_PATH" not in os.environ and (BASE_DIR / "models" / "dual_fall.enabled").is_file():
    from dual_fall import DualFallEngine
    engine = DualFallEngine(MODEL_PATH, BASE_DIR / "models" / "fall_scene_classifier.pt",
                            BASE_DIR / "models" / "fall_transfer_v1.pt")
SCENE_THRESHOLD = 0.90

DEFAULT_SETTINGS = {
    "duration_threshold": 10,
    "min_conf": 0.25,
    "exclude_sit": True,
    "exclude_squat": True,
    "exclude_bend": True,
    "exclude_photo": True,
}
ACTIONS = {
    "miss": ("已确认", "人工补报疑似线索"),
    "confirm": ("已确认", "确认有人倒地并提示"),
    "misreport": ("误报", "判定为误报"),
    "dispose": ("已处置", "标记已处置"),
    "reopen": ("待复核", "撤回复核"),
}

store = HistoryStore(HISTORY_DB)

started_at = time.time()
runtime = {
    "events": store.load_queue(),
    "selected": store.load_selected(),
    "notice": None,
    "elapsed_ms": None,
}
if runtime["events"] and not any(ev["id"] == runtime["selected"] for ev in runtime["events"]):
    runtime["selected"] = runtime["events"][0]["id"]

# 部署升级时可恢复刚从本地 API 导出的复核队列。
if os.environ.get("ORDER_RESTORE_QUEUE_PATH"):
    snapshot = json.loads(Path(os.environ["ORDER_RESTORE_QUEUE_PATH"]).read_text(encoding="utf-8-sig"))
    for event in snapshot["events"]:
        event.setdefault("duration_base", event.get("duration_s", 0))
        event["ongoing"] = False
    runtime.update(events=snapshot["events"], selected=(snapshot.get("selected") or {}).get("id"),
                   notice=snapshot.get("notice"), elapsed_ms=snapshot.get("elapsed_ms"))


def now_hms() -> str:
    return datetime.now().strftime("%H:%M:%S")


def image_context():
    location = request.form.get("location", "").strip()[:100] or "未填写测试点位"
    source = request.form.get("source", "").strip()[:100] or "未填写"
    recorded = request.form.get("recorded_at", "").strip()
    captured = None
    if recorded:
        try:
            captured = datetime.fromisoformat(recorded)
        except ValueError as exc:
            raise MediaError("请填写有效的图片记录时间") from exc
    return {
        "location": location,
        "source": source,
        "time": captured.strftime("%H:%M:%S") if captured else now_hms(),
        "recorded_at": captured.isoformat(timespec="seconds") if captured else None,
        "time_source": "用户填写的图片记录时间" if captured else "本次上传时间",
    }


def load_settings() -> dict:
    saved = store.load_settings()
    if saved is None and SETTINGS_PATH.exists():
        with contextlib.suppress(Exception):
            saved = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    saved = saved or {}
    s = copy.deepcopy(DEFAULT_SETTINGS)
    for k in s:
        if k not in saved:
            continue
        if k == "duration_threshold":
            with contextlib.suppress(Exception):
                s[k] = max(3, min(60, int(float(saved[k]))))
        elif k == "min_conf":
            with contextlib.suppress(Exception):
                s[k] = min(0.95, max(0.2, float(saved[k])))
        else:
            s[k] = bool(saved[k])
    return s


def save_settings(settings: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    store.save_settings(settings)


def ensure_events() -> list[dict]:
    """事件队列仅来自本机真实上传推理，不加载任何预置演示数据。"""
    return runtime["events"]


def persist_event(event: dict, settings: dict | None = None) -> None:
    """写入本地 SQLite：工作台队列与历史记录共用同一张表。"""
    try:
        item = decorate(event, settings or load_settings(), event["id"])
        store.save_event(event, summary=event_summary(item), score=best_score(item) or 0)
    except Exception:
        app.logger.exception("历史记录写入失败")


def event_summary(item: dict) -> str:
    """历史记录列表展示用的摘要文本。"""
    posture = item.get("posture") or item.get("category") or "未检出"
    if item.get("excluded"):
        action = (item.get("action") or {}).get("label") if isinstance(item.get("action"), dict) else None
        return f"动作排除 · {action or posture}"
    if item.get("alarm_ready"):
        return f"持续倒地待核查 · {posture}"
    if item.get("manual_review_ready"):
        return f"待人工复核 · {posture}"
    return posture


def best_score(item: dict) -> float | None:
    if item.get("posture") == "疑似倒地场景":
        return item.get("scene_conf")
    return item.get("conf") if (item.get("conf") or 0) > 0 else None


def sync_selected() -> None:
    with contextlib.suppress(Exception):
        store.save_selected(runtime.get("selected"))


def decorate(ev: dict, settings: dict, sel_id: str | None) -> dict:
    samples = ev.get("fall_samples")
    item = copy.deepcopy({k: v for k, v in ev.items() if k != "fall_samples"})
    duration = float(item.get("duration_base", 0))
    if samples is not None and item.get("media_type") == "sequence":
        track = fall_track(samples, settings, item.get("action"))
        duration = track["duration"]
        frames = item["frames"]
        for frame, sample in zip(frames, samples, strict=True):
            detections = fall_candidates(sample["detections"], settings, sample.get("action"))
            excluded = bool(sample.get("action") and not detections and sample["detections"]
                            and action_exclusion(sample["action"], settings))
            frame.update(detections=detections, conf=max((d["conf"] for d in detections), default=0),
                         action_excluded=excluded)
        eligible = [(d["conf"], i, d) for i, frame in enumerate(frames) for d in frame["detections"]]
        score, index, det = max(eligible, key=lambda t: t[0], default=(0, 0, None))
        scene_only = (item.get("scene_conf") or 0) >= SCENE_THRESHOLD and score < settings["min_conf"]
        if track["path"]:
            index = track["trigger"] if track["trigger"] is not None else track["end"]
            det = track["path"][index - track["start"]]
            score = det["conf"]
            for i, target in enumerate(track["path"], track["start"]):
                frames[i]["track_box"] = target["norm"]
        elif scene_only:
            index = max(range(len(frames)), key=lambda i: frames[i].get("scene_conf") or 0)
            det, score = None, 0
        chosen = frames[index]
        trigger = track["trigger"]
        trigger_at = None
        if trigger is not None:
            if item.get("recorded_at"):
                trigger_at = (datetime.fromisoformat(item["recorded_at"]) +
                              timedelta(seconds=frames[trigger]["seconds"])).isoformat(timespec="milliseconds")
            else:
                trigger_at = "片内 " + frames[trigger]["time"]
        box = det["norm"] if det else None
        posture = "疑似倒地场景" if scene_only else "倒地" if det else "未检出"
        item.update(scene=chosen["src"], poster=chosen["src"], evidence_frame=chosen["src"], box=box,
                    posture=posture, conf=score,
                    detections=chosen["detections"], observations=chosen.get("observations"),
                    action=chosen.get("action") or item.get("action"), excluded=bool(chosen.get("action_excluded")),
                    track_start=track["start"], track_end=track["end"], trigger_index=trigger,
                    trigger_at=trigger_at, repeat_count=sum(bool(f.get("repeat")) for f in frames))
    elif samples is not None:
        duration = longest_fall(samples, settings, item.get("action"))
    if item.get("ongoing"):
        duration += max(0.0, time.time() - started_at)
    item["duration_s"] = round(duration, 2)
    item["duration_text"] = f"{int(duration) // 60:02d}:{int(duration) % 60:02d}"
    # 是否达到告警条件（姿态 + 持续时长 + 置信度 + 排除动作）
    is_fall_like = item.get("posture") == "倒地"
    alarm = (
        is_fall_like
        and duration > settings["duration_threshold"]
        and item.get("conf", 0) >= settings["min_conf"]
    )
    item["alarm_ready"] = bool(alarm)
    if item.get("status") == "待复核":
        item["display_status"] = "待复核" if alarm else "观察中"
    else:
        item["display_status"] = item.get("status")
    item["is_selected"] = item["id"] == sel_id
    item["manual_review_ready"] = is_fall_like or item.get("posture") == "疑似倒地场景"
    item["history"] = item.get("history", [])
    return item


def build_state(notice=None) -> dict:
    settings = load_settings()
    model = engine.status()
    events = ensure_events()
    if runtime["selected"] is None and events:
        runtime["selected"] = events[0]["id"]
    sel_id = runtime["selected"]
    decorated = [decorate(ev, settings, sel_id) for ev in events]
    selected = next((e for e in decorated if e["id"] == sel_id), decorated[0] if decorated else None)
    counts = {"all": len(events), "待复核": 0, "已确认": 0, "误报": 0, "已处置": 0}
    for ev in events:
        st = ev.get("status")
        if st in counts:
            counts[st] += 1
    try:
        history_total = store.history(page=1, page_size=1)["total_all"]
    except Exception:
        history_total = 0
    return {
        "server_time": now_hms(),
        "events": decorated,
        "selected": selected,
        "counts": counts,
        "settings": settings,
        "exclude_labels": EXCLUDE_LABELS,
        "supported_exclusions": [
            key for key in EXCLUDE_LABELS
            if any(fall_exclusion(label) == key for label in model["classes"].values())
            or any(ACTION_EXCLUSIONS.get(label) == key
                   for label in (model.get("action_model") or {}).get("labels", []))
        ],
        "notice": notice if notice is not None else runtime.get("notice"),
        "disclaimer": "AI 仅对画面中的姿态与持续时间做初筛提示，不构成医疗诊断；是否跌倒须由现场人员或复核员确认。",
        "model": model,
        "elapsed_ms": runtime.get("elapsed_ms"),
        "history_total": history_total,
        "review_reasons": REVIEW_REASONS,
    }


@app.route("/")
def index():
    return render_template("index.html", bootstrap=build_state(), mode="fall")


@app.route("/api/state")
def api_state():
    return jsonify(build_state())


@app.route("/api/health")
def api_health():
    return jsonify({"ok": True, "model": engine.status(), "uptime": round(time.time())})


@app.route("/api/select", methods=["POST"])
def api_select():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not isinstance(payload.get("id"), str):
        return jsonify(error="请选择有效的记录"), 400
    events = ensure_events()
    target = next((e for e in events if e["id"] == payload.get("id")), None)
    if target is None:
        return jsonify({"error": "事件不存在"}), 404
    runtime["selected"] = target["id"]
    sync_selected()
    return jsonify(build_state())


@app.get("/api/history")
def api_history():
    """历史记录分页查询，数据来自本地 SQLite。"""
    try:
        page = int(request.args.get("page", "1"))
        page_size = int(request.args.get("page_size", "10"))
    except ValueError:
        return jsonify(error="分页参数无效"), 400
    data = store.history(
        keyword=request.args.get("q", "").strip()[:100],
        status=request.args.get("status", "").strip()[:20],
        channel=request.args.get("channel", "").strip()[:20],
        page=page,
        page_size=page_size,
    )
    return jsonify(data)


@app.post("/api/history/<event_id>/restore")
def api_history_restore(event_id):
    """把历史记录重新载入工作台队列，便于再次查看与复核。"""
    if any(ev["id"] == event_id for ev in runtime["events"]):
        return jsonify(error="该记录已在工作台队列中"), 409
    event = store.restore_event(event_id)
    if event is None:
        return jsonify(error="历史记录不存在"), 404
    persist_event(event)
    runtime["events"].insert(0, event)
    runtime["selected"] = event_id
    sync_selected()
    return jsonify(build_state())


REVIEW_REASONS = ['坐下', '蹲下', '系鞋带', '拍照下蹲', '弯腰', '躺卧休息', '站立或行走', '其他正常动作']


@app.post("/api/events/<event_id>/compare")
def api_compare(event_id):
    from review_assist import compare
    event = next((ev for ev in ensure_events() if ev["id"] == event_id), None)
    if event is None:
        return jsonify(error="记录已不存在"), 404
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify(error="请选择要核对的区域"), 400
    try:
        return jsonify(compare(UPLOAD_DIR, event, payload, getattr(engine, "_verifier", None)))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except Exception:
        app.logger.exception("局部辅助核对失败")
        return jsonify(error="本机辅助模型暂不可用，原始识别结果保留，请人工核对"), 503


@app.route("/api/events/<event_id>/review", methods=["POST"])
def api_review(event_id):
    payload = request.get_json(silent=True) or {}
    action = payload.get("action") if isinstance(payload, dict) else None
    if not isinstance(action, str) or action not in ACTIONS:
        return jsonify({"error": "不支持的处置动作"}), 400
    events = ensure_events()
    target = next((e for e in events if e["id"] == event_id), None)
    if target is None:
        return jsonify({"error": "事件不存在"}), 404
    allowed = {"待复核": ("confirm", "misreport", "miss"), "已确认": ("reopen", "dispose"),
               "已处置": ("reopen",), "误报": ("reopen",)}
    if action not in allowed.get(target["status"], ()):
        return jsonify(error="复核状态已变动，请刷新后再试"), 409
    if action == "confirm" and not decorate(target, load_settings(), event_id)["manual_review_ready"]:
        return jsonify(error="没有倒地候选。如发现遗漏，请使用人工补报。"), 400
    reason = payload.get("reason", "")
    if reason and reason not in REVIEW_REASONS:
        return jsonify(error="请选择列表中的复核原因"), 400
    region = payload.get("region")
    if region is not None:
        from review_assist import checked_region
        try:
            checked_region(region)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
    frame = payload.get("frame", 0)
    if type(frame) is not int or not 0 <= frame < max(1, len(target.get("frames") or [])):
        return jsonify(error="复核帧无效"), 400
    status, label = ACTIONS[action]
    if action != "reopen":
        target["status"] = status
        target["ongoing"] = False
        entry = {"time": now_hms(), "who": "复核员", "action": label}
        if action == "confirm":
            entry["note"] = "已记录人工确认的疑似倒地提示，请按现场流程核查。"
            target["note"] = "已记录人工确认。"
        elif action == "misreport":
            entry["note"] = "复核为非跌倒动作，判定误报并排除。"
            target["note"] = "经人工复核判定为误报。"
        elif action == "dispose":
            entry["note"] = "复核员已标记本条复核完成。"
            target["note"] = "已记录复核完成。"
        elif action == "miss":
            entry["note"] = "人工发现疑似漏检，需另行核查。保留原始机器结果。"
            target["note"] = entry["note"]
        if action == "misreport" and reason:
            entry["note"] = "人工排除原因 · " + reason
            target["note"] = entry["note"]
        if region is not None:
            entry.update(region=region, frame=frame)
        if target.get("media_type") == "sequence":
            entry["note"] += " 复核画面 " + target["frames"][frame]["time"]
        target.setdefault("history", []).insert(0, entry)
    else:
        # 撤回：恢复为待复核，重新计时
        target["status"] = "待复核"
        target["note"] = "已撤回复核结论，恢复待复核。"
        entry = {"time": now_hms(), "who": "复核员", "action": "撤回复核", "note": "恢复为待复核状态。"}
        target.setdefault("history", []).insert(0, entry)
    runtime["selected"] = target["id"]
    runtime["notice"] = None
    persist_event(target)
    sync_selected()
    return jsonify(build_state(notice=None))


@app.route("/api/settings", methods=["POST"])
def api_settings():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify(error="规则格式不正确"), 400
    for key, value in payload.items():
        if key not in DEFAULT_SETTINGS:
            return jsonify(error="不支持的设置项"), 400
        if key.startswith("exclude_"):
            if type(value) is not bool:
                return jsonify(error="排除开关须为布尔值"), 400
        else:
            try:
                if isinstance(value, bool) or not math.isfinite(float(value)):
                    raise ValueError
            except (ValueError, TypeError, OverflowError):
                return jsonify(error="阈值须为有效数字"), 400
    settings = load_settings()
    if "duration_threshold" in payload:
        with contextlib.suppress(Exception):
            settings["duration_threshold"] = max(3, min(60, int(float(payload["duration_threshold"]))))
    if "min_conf" in payload:
        with contextlib.suppress(Exception):
            settings["min_conf"] = round(min(0.95, max(0.2, float(payload["min_conf"]))), 2)
    for key in ("exclude_sit", "exclude_squat", "exclude_bend", "exclude_photo"):
        if key in payload:
            settings[key] = bool(payload[key])
    save_settings(settings)
    return jsonify(build_state(notice=None))


@app.post("/api/capture/frame")
def api_capture_frame():
    from capture_frames import capture_frame
    settings = load_settings()
    return capture_frame(runtime, UPLOAD_DIR, engine, image_context, settings, decorate,
                         fall_candidates=fall_candidates, observed_posture=observed_posture,
                         persist=lambda event: persist_event(event, settings))


@app.route("/api/upload", methods=["POST"])
def api_upload():
    file = request.files.get("image") or request.files.get("file")
    if file is None or not file.filename:
        return jsonify({"error": "未收到上传文件"}), 400
    settings = load_settings()
    ev_id = "EV-" + uuid4().hex[:10]
    try:
        context = image_context()
    except MediaError as exc:
        return jsonify({"error": str(exc)}), 400

    try:
        url, img, _meta = save_image(file, UPLOAD_DIR)
    except MediaError as exc:
        return jsonify({"error": str(exc)}), 400
    with img:
        result = engine.predict(img)
    events = ensure_events()
    if result["available"]:
        action = result.get("action")
        action_key = action_exclusion(action, settings)
        raw_fallen = [d for d in result["detections"] if classify_fall_label(d["label"])]
        cands = fall_candidates(result["detections"], settings, action)
        best = max(cands, key=lambda d: d["conf"]) if cands else None
        scene_conf = result.get("scene_conf")
        excluded = bool(action_key and not cands and (raw_fallen or (scene_conf or 0) >= .60))
        scene_only = (not excluded and (scene_conf or 0) >= SCENE_THRESHOLD
                      and (best is None or best["conf"] < settings["min_conf"]))
        if excluded:
            conf = 0.0
            posture = "未检出"
            box = None
            note = (
                f"动作判别为“{action['label']}”，命中正常动作排除规则"
                f"（{EXCLUDE_LABELS[action_key]}），未作为倒地提示。"
            )
        elif scene_only:
            conf = 0.0
            posture = "疑似倒地场景"
            box = None
            note = f"整图分类提示疑似跌倒场景，分数 {round(scene_conf * 100)}%。请人工核对具体人员及姿态。"
        elif best:
            conf = best["conf"]
            posture = "倒地"
            box = best["norm"]
            note = f"检测到倒地姿态候选，置信度 {round(conf*100)}%。图片仅提供姿态线索，请人工复核。"
        else:
            conf = 0.0
            posture = "未检出"
            box = None
            note = "未检出倒地姿态候选，请人工核对该图片。"
            if result.get("posture_check"):
                note = "动作复查与初筛结果有分歧，已保留原图。请核对人物是否倒地，必要时人工补报。"
        new_event = {
            "posture_check": result.get("posture_check"),
            "id": ev_id, **context,
            "channel": "本地上传图片", "status": "待复核", "posture": posture,
            "duration_base": 0, "ongoing": False, "conf": conf, "media_type": "image",
            "scene_conf": scene_conf, "excluded": excluded, "action": action,
            "scene": url, "box": box, "keypoints": [], "has_pose": False,
            "tilt_deg": 0, "head_height": 0.0, "drop_speed": 0.0,
            "timeline": [{"t": "单帧", "label": "图片推理", "type": "normal"}],
            "frames": [{"src": url, "label": "上传图片", "time": now_hms()}],
            "history": [], "note": note,
            "observations": observed_posture(result["detections"], action),
            "inference_ms": result["elapsed_ms"],
        }
        runtime["notice"] = f"图片推理耗时 {result['elapsed_ms']} ms。{note}"
        runtime["elapsed_ms"] = result["elapsed_ms"]
    else:
        new_event = {
            "id": ev_id, **context,
            "channel": "本地上传图片", "status": "待复核", "posture": "待模型识别",
            "duration_base": 0, "ongoing": False, "conf": 0.0,
            "scene": url, "box": None, "keypoints": [], "has_pose": False,
            "tilt_deg": 0, "head_height": 0.0, "drop_speed": 0.0,
            "timeline": [{"t": "单帧", "label": "已载入图片", "type": "normal"}],
            "frames": [{"src": url, "label": "上传图片", "time": now_hms()}],
            "history": [],
            "note": f"{result['message']}。图片已载入，暂无姿态识别结果。",
        }
        runtime["notice"] = (
            f"{result['message']}。图片已载入复核区，请检查 {MODEL_PATH.name} 并重启服务，"
            "即可显示检测框与姿态判断。"
        )
    if result["available"]:
        new_event["detections"] = [] if scene_only else cands
    kind = request.form.get("snapshot")
    if kind in ("video", "camera"):
        new_event["capture_kind"] = kind
        new_event["channel"] = "本地视频截帧" if kind == "video" else "摄像头拍照"
        if kind == "camera":
            new_event["time_source"] = "本机拍照时间"
        elif not new_event.get("recorded_at"):
            new_event["time_source"] = "截帧上传时间"
        else:
            new_event["time_source"] = "视频起点及截帧位置"
        if kind == "video":
            try:
                offset = float(request.form.get("offset", ""))
                if 0 <= offset < 8640000:
                    new_event["snapshot_seconds"] = round(offset, 3)
                    new_event["channel"] += f" · {offset:.2f} 秒"
            except ValueError:
                pass
    events.insert(0, new_event)
    runtime["selected"] = new_event["id"]
    persist_event(new_event, settings)
    sync_selected()
    return jsonify(build_state())


_progress = {}
_progress_lock = threading.Lock()


def save_progress(job, data):
    if not job:
        return
    with _progress_lock:
        _progress[job] = (time.monotonic(), data)
        for key, (stamp, _) in list(_progress.items()):
            if time.monotonic() - stamp > 180 or len(_progress) > 32:
                _progress.pop(key)


@app.get("/api/sequence_progress/<job>")
def sequence_progress(job):
    with _progress_lock:
        stamp, data = _progress.get(job, (0, {}))
    return jsonify(data if time.monotonic() - stamp <= 180 else {})


@app.route("/api/upload_sequence", methods=["POST"])
def api_upload_sequence():
    """按用户提供的拍摄顺序和时间间隔复核同一机位的连续图片。"""
    files = request.files.getlist("files")
    if not 2 <= len(files) <= 122:
        return jsonify({"error": "请选择 2–122 张同一机位的时序图片"}), 400
    try:
        interval = float(request.form.get("interval", "1"))
        if interval not in (0.5, 1.0):
            raise ValueError
        context = image_context()
    except (ValueError, MediaError) as exc:
        return jsonify({"error": str(exc) or "相邻图片间隔应为 0.5 秒或 1 秒"}), 400
    if not request.form.get("location", "").strip() or not context["recorded_at"]:
        return jsonify({"error": "时序识别请填写同一测试点位和首张图片记录时间"}), 400
    settings = load_settings()
    job = request.form.get("job", "")[:64]
    progress = {"count": 0, "total": len(files)}
    save_progress(job, progress.copy())
    started = time.perf_counter()
    samples, frames = [], []
    seen_images = set()
    best, best_frame = None, None
    scene_conf, scene_frame = 0.0, None
    base_time = datetime.fromisoformat(context["recorded_at"]) if context["recorded_at"] else None
    for i, file in enumerate(files):
        try:
            url, image, _ = save_image(file, UPLOAD_DIR)
        except MediaError as exc:
            return jsonify({"error": f"第 {i + 1} 张：{exc}"}), 400
        with image:
            signature = (image.size, sha256(image.tobytes()).digest())
            repeat = signature in seen_images
            seen_images.add(signature)
            result = engine.predict(image)
        if not result["available"]:
            return jsonify({"error": result.get("message", "模型不可用")}), 503
        stamp = i * interval
        action = result.get("action")
        action_key = action_exclusion(action, settings)
        raw_fallen = [d for d in result["detections"] if classify_fall_label(d["label"])]
        detections = fall_candidates(result["detections"], settings, action)
        candidate = max(detections, key=lambda d: d["conf"], default=None)
        frame_time = (
            (base_time + timedelta(seconds=stamp)).strftime("%H:%M:%S.%f")[:-3] if base_time else f"+{stamp:g}s"
        )
        frame = {
            "src": url, "label": file.filename, "seconds": stamp, "time": frame_time,
            "analyzed": True, "repeat": repeat, "conf": candidate["conf"] if candidate else 0.0,
            "scene_conf": result.get("scene_conf"), "action": action,
            "action_excluded": bool(action_key and not detections and raw_fallen),
            "detections": detections, "observations": observed_posture(result["detections"], action),
        }
        samples.append({"t": stamp, "repeat": repeat, "detections": result["detections"], "action": action})
        frames.append(frame)
        progress["count"] = i + 1
        if "first" not in progress and stamp > settings["duration_threshold"]:
            track = fall_track(samples, settings, action)
            if track["trigger"] is not None:
                progress["first"] = {
                    "src": url, "time": (base_time + timedelta(seconds=stamp)).isoformat(timespec="milliseconds"),
                    "location": context["location"], "duration": track["duration"],
                    "box": track["path"][-1]["norm"],
                    "processing_ms": round((time.perf_counter() - started) * 1000),
                }
        save_progress(job, progress.copy())
        if candidate and (best is None or candidate["conf"] > best["conf"]):
            best, best_frame = candidate, frame
        if (result.get("scene_conf") or 0) > scene_conf:
            scene_conf, scene_frame = result["scene_conf"], frame
    duration = longest_fall(samples, settings, action)
    excluded_frames = sum(1 for f in frames if f.get("action_excluded"))
    excluded = bool(excluded_frames and not best and excluded_frames >= max(1, len(frames) // 2))
    scene_only = (not excluded and scene_conf >= SCENE_THRESHOLD
                  and (best is None or best["conf"] < settings["min_conf"]))
    evidence = scene_frame if scene_only else best_frame or frames[0]
    posture = "疑似倒地场景" if scene_only else "倒地" if best else "未检出"
    conf = best["conf"] if best and not scene_only else 0.0
    note = (f"已识别 {len(frames)} 张同一测试点位的图片，依据填写的 {interval:g} 秒间隔，"
            f"连续倒地候选持续 {duration:g} 秒。请人工核对图像的实际记录时间。")
    if excluded:
        excluded_label = next((f.get("action", {}).get("label") for f in frames
                               if f.get("action_excluded") and f.get("action")), "正常动作")
        note = (f"动作判别提示为正常动作（{excluded_label}），"
                "命中排除规则，未作为倒地提示。请人工核对原图。")
    if scene_only:
        note += " 整图分类提示疑似场景，持续时间仅根据定位证据计算。"
    elapsed = round((time.perf_counter() - started) * 1000)
    event = {
        "id": "EV-" + uuid4().hex[:10], **context,
        "channel": "本地时序图片", "status": "待复核", "posture": posture,
        "media_type": "sequence", "scene": evidence["src"], "poster": evidence["src"],
        "evidence_frame": evidence["src"], "box": best["norm"] if best and not scene_only else None,
        "detections": [] if scene_only else evidence["detections"],
        "observations": evidence["observations"], "conf": conf, "scene_conf": scene_conf or None,
        "excluded": excluded, "action": evidence.get("action"),
        "fall_samples": samples, "ongoing": False, "frames": frames,
        "first_observed": progress.get("first"),
        "interval": interval, "sequence_span": (len(frames) - 1) * interval,
        "timeline": [
            {
                "t": frame["time"],
                "label": "倒地候选" if frame["conf"] >= settings["min_conf"] else "未达倒地阈值",
                "type": "alert" if frame["conf"] >= settings["min_conf"] else "normal",
            }
            for frame in frames
        ],
        "history": [], "note": note, "inference_ms": elapsed,
    }
    runtime["events"].insert(0, event)
    runtime.update(selected=event["id"], notice=note, elapsed_ms=elapsed)
    persist_event(event, settings)
    sync_selected()
    return jsonify(build_state())


@app.route("/api/reset", methods=["POST"])
def api_reset():
    """清空工作台队列，不恢复任何示例/模拟事件；已产生的记录保留在历史数据库中。"""
    runtime["events"] = []
    runtime["selected"] = None
    runtime["notice"] = None
    runtime["elapsed_ms"] = None
    store.archive_queue()
    sync_selected()
    return jsonify(build_state(notice=None))


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8103"))
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
