"""低清画面使用实验室录像适配权重。高清场景仅在定位不足时调用第二检测器。"""
import threading
import time
from pathlib import Path

from yolo_engine import FallEngine


class DualFallEngine:
    def __init__(self, weights, scene, adapted):
        self.primary = FallEngine(weights, scene)
        self.low = FallEngine(adapted, scene)
        # 两种检测器共用同一组场景、动作及关键点模型，节约显存。
        self.low.scene_engine = self.primary.scene_engine
        self.low.pose_engine = self.primary.pose_engine
        self.low._check_lock = self.primary._check_lock
        self.low._load_verifier = self._share_verifier
        self._lock = threading.RLock()
        self._last = 0.
        self._error = ""

    def _share_verifier(self):
        if not self.primary._model:
            self.primary.load()
        verifier = self.primary._load_verifier()
        self.low._verifier = verifier
        self.low._check_error = self.primary._check_error
        return verifier

    def status(self, auto_load=True):
        with self._lock:
            s = self.primary.status(auto_load)
            extra = self.low.status(auto_load)
            s["adapted_model"] = extra["weights"]
            s["adapted_loaded"] = extra["loaded"]
            if extra["loaded"]:
                s["weights_name"] += " + " + self.low.weights_path.name + " (分辨率复核)"
            s["degraded"] = bool(s["degraded"] or extra["degraded"] or not extra["loaded"] or self._error)
            s["error"] = " ".join(x for x in (s.get("error"), extra.get("error"), self._error) if x)
            s["last_elapsed_ms"] = self._last
            return s

    @staticmethod
    def _localized(result, minimum):
        return any(d["label"].lower()=="fallen" and d["conf"] >= minimum
                   for d in result["detections"])

    @classmethod
    def select(cls, first, second, minimum):
        if not second.get("available") or second.get("degraded"):
            return first
        if cls._localized(second,minimum):
            return second
        # 中等场景提示仍需另一个检测器支持。强提示保留给人核对，不计为定位。
        if (first.get("scene_conf") or 0) < .98:
            return dict(first, scene_conf=None, posture_check=dict(
                label="缺少定位支持", raw_scene=first.get("scene_conf"),
                raw_candidates=[d for d in first["detections"] if d["label"].lower()=="fallen"]))
        return first

    def predict(self, image, conf=None, iou=None):
        if isinstance(image,(str,Path)):
            from PIL import Image
            with Image.open(image) as opened:
                return self.predict(opened.convert("RGB"), conf, iou)
        started=time.perf_counter()
        with self._lock:
            small=image.width*image.height < 384**2
            result=None
            minimum=max(.25,conf or 0)
            if not small:
                result=self.primary.predict(image,conf,iou)
            needs_extra=(small or (result.get("available") and not result.get("degraded")
                         and (result.get("scene_conf")or 0)>=.90 and not self._localized(result,minimum)))
            if needs_extra:
                try:
                    adapted=self.low.predict(image,conf,iou)
                    if not adapted.get("available") or adapted.get("degraded"):
                        raise RuntimeError(adapted.get("message") or "低清复核未就绪")
                    self._error=""
                    result=adapted if small else self.select(result,adapted,minimum)
                except Exception as exc:
                    self._error="低清模型不可用，已回退原模型。"+str(exc)
                    if result is None:
                        result=self.primary.predict(image,conf,iou)
                    result["degraded"]=True
            self._last=round((time.perf_counter()-started)*1000,1)
            result["elapsed_ms"]=self._last
            return result

