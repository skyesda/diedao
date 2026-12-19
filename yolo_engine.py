"""上传图片和视频抽帧共用的 YOLO 推理引擎。"""
from __future__ import annotations

import contextlib
import threading
import time
from pathlib import Path

import numpy as np


def _to_numpy(value):
    if hasattr(value, "cpu"):
        value = value.cpu()
    if hasattr(value, "numpy"):
        value = value.numpy()
    return np.asarray(value)


class YoloEngine:
    """线程安全的 ultralytics YOLO 封装，延迟加载模型，兼容 detect / pose 任务。"""

    def __init__(
        self,
        weights_path,
        default_conf: float = 0.25,
        default_iou: float = 0.45,
        imgsz: int = 640,
        secondary_imgsz: int | None = None,
        secondary_conf: float = 0.4,
    ):
        self.weights_path = Path(weights_path)
        self.default_conf = default_conf
        self.default_iou = default_iou
        self.imgsz = imgsz
        self.secondary_imgsz = secondary_imgsz
        self.secondary_conf = secondary_conf
        self._model = None
        self._lock = threading.Lock()
        self._predict_lock = threading.Lock()
        self._warmed_up = False
        self._last_ms = 0.0
        self._error = ""
        self._device = "cpu"
        self._device_label = "cpu"

    @property
    def weights_exists(self) -> bool:
        return self.weights_path.exists()

    def load(self):
        if self._model is not None:
            return self._model
        if not self.weights_exists:
            self._error = f"未找到权重文件 {self.weights_path.name}"
            return None
        with self._lock:
            if self._model is not None:
                return self._model
            try:
                import torch
                from ultralytics import YOLO

                self._device = 0 if torch.cuda.is_available() else "cpu"
                self._device_label = "cuda" if torch.cuda.is_available() else "cpu"
                model = YOLO(str(self.weights_path))
                with contextlib.suppress(Exception):
                    model.to(self._device)
                self._error = ""
                self._warmup(model)
                self._model = model
            except Exception as exc:  # pragma: no cover - 环境异常时给出可见提示
                self._error = f"模型加载失败：{exc}"
        return self._model

    def _warmup(self, model):
        """首帧预热：避免第一次请求承担 CUDA 初始化与 cuDNN 选核耗时。"""
        try:
            dummy = np.zeros((320, 320, 3), dtype=np.uint8)
            model.predict(source=dummy, imgsz=self.imgsz, conf=0.99, iou=0.45, device=self._device, verbose=False)
            self._warmed_up = True
        except Exception:
            self._warmed_up = False

    def status(self, auto_load: bool = True) -> dict:
        if auto_load and self._model is None and self.weights_exists:
            self.load()
        names = {}
        if self._model is not None:
            names = {int(k): str(v) for k, v in (getattr(self._model, "names", {}) or {}).items()}
        return {
            "loaded": self._model is not None,
            "weights": str(self.weights_path),
            "weights_name": self.weights_path.name,
            "weights_exists": self.weights_exists,
            "device": self._device_label,
            "device_id": self._device,
            "warmed_up": self._warmed_up,
            "last_elapsed_ms": self._last_ms,
            "classes": names,
            "imgsz": self.imgsz,
            "secondary_imgsz": self.secondary_imgsz,
            "candidate_conf": self.default_conf,
            "error": self._error,
        }

    def predict(self, image, conf: float | None = None, iou: float | None = None) -> dict:
        """对 PIL.Image / 路径做单图推理，返回与模型无关的标准结构。"""
        model = self.load()
        if model is None:
            return {
                "available": False,
                "message": self._error or "权重文件不存在",
                "detections": [],
                "elapsed_ms": 0.0,
                "width": None,
                "height": None,
            }

        from PIL import Image

        if isinstance(image, (str, Path)):
            image = Image.open(image)
        image = image.convert("RGB")
        width, height = image.size
        conf = self.default_conf if conf is None else conf
        iou = self.default_iou if iou is None else iou

        started = time.perf_counter()
        # ultralytics 推理过程中包含原地缓冲复用，串行化保护避免并发上传互相干扰
        with self._predict_lock:
            results = list(
                model.predict(source=image, imgsz=self.imgsz, conf=conf, iou=iou, device=self._device, verbose=False)
            )
            if self.secondary_imgsz and self.secondary_imgsz != self.imgsz:
                results.extend(
                    model.predict(
                        source=image,
                        imgsz=self.secondary_imgsz,
                        conf=max(conf, self.secondary_conf),
                        iou=iou,
                        device=self._device,
                        verbose=False,
                    )
                )
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        self._last_ms = round(elapsed_ms, 1)

        detections = []
        probabilities = {}
        for result in results:
            names = getattr(model, "names", {}) or {}
            if getattr(result, "probs", None) is not None:
                probabilities = {
                    str(names.get(i, i)): float(score) for i, score in enumerate(_to_numpy(result.probs.data))
                }
            boxes = getattr(result, "boxes", None)
            keypoints = getattr(result, "keypoints", None)
            if boxes is not None and len(boxes) > 0:
                xyxy = _to_numpy(boxes.xyxy)
                confs = _to_numpy(boxes.conf)
                clss = _to_numpy(boxes.cls).astype(int)
                kps_xy = kps_conf = None
                if keypoints is not None and getattr(keypoints, "data", None) is not None:
                    kps_data = _to_numpy(keypoints.data)
                    if kps_data.ndim == 3 and len(kps_data) == len(xyxy):
                        kps_xy = kps_data[:, :, :2]
                        kps_conf = kps_data[:, :, 2] if kps_data.shape[2] >= 3 else None
                for idx in range(len(xyxy)):
                    x1, y1, x2, y2 = [float(v) for v in xyxy[idx][:4]]
                    class_id = int(clss[idx])
                    item = {
                        "class_id": class_id,
                        "label": str(names.get(class_id, class_id)),
                        "conf": float(confs[idx]),
                        "xyxy": [round(x1, 1), round(y1, 1), round(x2, 1), round(y2, 1)],
                        "norm": [
                            round(x1 / width, 4),
                            round(y1 / height, 4),
                            round(x2 / width, 4),
                            round(y2 / height, 4),
                        ],
                    }
                    if kps_xy is not None:
                        pts = []
                        for j in range(kps_xy.shape[1]):
                            kx = round(float(kps_xy[idx, j, 0]) / width, 4)
                            ky = round(float(kps_xy[idx, j, 1]) / height, 4)
                            kc = round(float(kps_conf[idx, j]), 3) if kps_conf is not None else 1.0
                            pts.append([kx, ky, kc])
                        item["keypoints"] = pts
                    detections.append(item)

        if self.secondary_imgsz:
            kept = []
            for candidate in sorted(detections, key=lambda d: d["conf"], reverse=True):
                if all(
                    candidate["class_id"] != item["class_id"] or _overlap(candidate["norm"], item["norm"]) < 0.5
                    for item in kept
                ):
                    kept.append(candidate)
            detections = kept

        return {
            "available": True,
            "message": "",
            "detections": detections,
            "elapsed_ms": round(elapsed_ms, 1),
            "width": width,
            "height": height,
            "conf": conf,
            "iou": iou,
            "probabilities": probabilities,
        }


def _overlap(a, b):
    intersection = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    return intersection / max(
        (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - intersection,
        1e-9,
    )


class FallEngine(YoloEngine):
    """检测器提供定位；分类器提供独立的整图疑似跌倒提示。"""

    def __init__(self, weights_path, scene_path):
        super().__init__(weights_path, default_conf=0.2, imgsz=512, secondary_imgsz=640, secondary_conf=0.4)
        self.scene_engine = YoloEngine(scene_path, imgsz=224)
        self.pose_engine = YoloEngine(
            self.weights_path.parent.parent / "weights" / "yolo11n-pose.pt", default_conf=0.28, imgsz=512
        )
        self._scene_error = ""
        self._verifier = None
        self._check_lock = threading.RLock()
        self._check_error = ""

    def _load_verifier(self):
        with self._check_lock:
            if self._verifier is None and not self._check_error:
                try:
                    from posture_verifier import PostureVerifier

                    self._verifier = PostureVerifier(self.weights_path.parent, self._device)
                except Exception as exc:
                    self._check_error = str(exc)
        return self._verifier

    def status(self, auto_load=True):
        status = super().status(auto_load)
        scene = self.scene_engine.status(auto_load)
        pose = self.pose_engine.status(auto_load)
        if auto_load and status["loaded"]:
            self._load_verifier()
        status["scene_model"] = scene
        status["pose_model"] = pose
        status["action_model"] = {
            "loaded": self._verifier is not None,
            "labels": sorted(set(self._verifier.labels)) if self._verifier else [],
        }
        status["scene_model_error"] = self._scene_error
        status["degraded"] = bool(
            not scene["loaded"]
            or not pose["loaded"]
            or self._scene_error
            or self._verifier is None
            or self._check_error
        )
        if not pose["loaded"]:
            status["error"] = (status["error"] + " 人体关键点复核不可用：" + pose["error"]).strip()
        if self._check_error:
            status["error"] = (status["error"] + " 动作复查不可用：" + self._check_error).strip()
        if scene["loaded"]:
            status["weights_name"] += " + " + scene["weights_name"]
        if self._verifier:
            status["weights_name"] += " + posture_gate.json (CLIP v2)"
        if pose["loaded"]:
            status["weights_name"] += " + " + pose["weights_name"] + " (v2)"
        return status

    def predict(self, image, conf=None, iou=None):
        started = time.perf_counter()
        result = super().predict(image, conf, iou)
        if not result["available"]:
            return result
        try:
            scene = self.scene_engine.predict(image)
            self._scene_error = scene.get("message", "") if not scene["available"] else ""
            result["scene_conf"] = scene.get("probabilities", {}).get("fall")
        except Exception as exc:
            self._scene_error = str(exc)
            result["scene_conf"] = None
        scene_score = result["scene_conf"]
        if scene_score is not None:
            # 半身特写中，边缘被截断的上身容易被误认为倒地。只拦截整图强烈反对的弱框。
            result["detections"] = [d for d in result["detections"] if not self._conflicting_closeup(d, scene_score)]
            # 中等场景分仅用于发起镜像查找，不能作为一次定位或持续时间。
            if scene_score >= 0.75 and not any(
                d["label"].lower() == "fallen" and d["conf"] >= 0.25 for d in result["detections"]
            ):
                try:
                    extra = self._mirror_search(image, conf, iou)
                    result["detections"].extend(d for d in extra if scene_score >= 0.90 or d["conf"] >= 0.45)
                except Exception as exc:
                    self._scene_error = f"补充定位失败：{exc}"
        fallen = [d for d in result["detections"] if d["label"].lower() == "fallen"]
        verifier = self._load_verifier()
        if verifier:
            with self._check_lock:
                try:
                    observation = verifier.check(image)
                    result["action"] = {
                        "label": observation[0],
                        "score": round(float(observation[1]), 3),
                        "gap": round(float(observation[2]), 3),
                    }
                    if fallen or (scene_score or 0) >= 0.60:
                        self._check_posture(image, result, fallen, observation)
                        if "posture_check" not in result:
                            self._check_skeleton(image, result, fallen)
                    self._check_error = ""
                except Exception as exc:
                    # 复核失败时保留原始推理线索，状态接口提示降级。
                    self._check_error = str(exc)
        result["degraded"] = bool(self._check_error or self._scene_error)
        self._last_ms = round((time.perf_counter() - started) * 1000, 1)
        result["elapsed_ms"] = self._last_ms
        return result

    @staticmethod
    def _upright(person, width, height):
        """只在多个可信关节支持直立躯干时给出反证。遮挡或关键点缺失时不推断站姿。"""
        pts = person.get("keypoints", [])
        if len(pts) < 17 or person["conf"] < 0.5:
            return False

        def center(indices):
            found = [(pts[i][0] * width, pts[i][1] * height) for i in indices if pts[i][2] >= 0.45]
            if found:
                return tuple(sum(axis) / len(found) for axis in zip(*found, strict=True))

        head, shoulder = center(range(5)), center((5, 6))
        hip, knee, ankle = center((11, 12)), center((13, 14)), center((15, 16))
        x, y, r, b = person["norm"]
        h, w = (b - y) * height, (r - x) * width
        if h < 32 or h < w * 0.95 or not shoulder:
            return False
        if hip:
            dx, dy = hip[0] - shoulder[0], hip[1] - shoulder[1]
            if dy < max(h * 0.19, abs(dx) * 1.15):
                return False
            below = any(p and p[1] > hip[1] + 0.09 * h for p in (knee, ankle))
            return bool(below or (head and head[1] < shoulder[1] - 0.05 * h and dy > 0.26 * h))
        return bool(
            head and h > 1.45 * w and head[1] < shoulder[1] - 0.06 * h and ankle and ankle[1] - shoulder[1] > 0.48 * h
        )

    def _check_skeleton(self, image, result, fallen):
        pose = self.pose_engine.predict(image)
        if not pose["available"]:
            raise RuntimeError(pose["message"])
        people = pose["detections"]
        if not people:
            return
        upright = [d for d in people if self._upright(d, pose["width"], pose["height"])]
        if not upright:
            return
        low_detail = pose["width"] * pose["height"] < 384**2
        all_upright = len(upright) == len(people)
        # 高清特写中的人可能靠墙或被另一人搀扶。保留强整图线索供人工复核。
        strong_scene = not low_detail and (result.get("scene_conf") or 0) >= 0.98
        # 逐框匹配，同一画面里的站立者不能消除另一名倒地者。
        rejected = []
        secondary = None
        for box in fallen:
            rect = box["norm"]
            person = max(people, key=lambda d: _overlap(d["norm"], rect))
            if strong_scene and box["conf"] >= 0.60:
                continue
            if person in upright and _overlap(person["norm"], rect) >= 0.42:
                rejected.append(box)
            elif low_detail and all_upright and box["conf"] < 0.65:
                # 全景中只有直立者时，换方向查找横卧人体，避免把地垫、桌椅当成第二人。
                if secondary is None:
                    secondary = self._sideways_people(image)
                if not any(_overlap(rect, other) >= 0.20 for other in secondary):
                    rejected.append(box)
        remaining = [d for d in fallen if d not in rejected]
        clear_scene = all_upright and not remaining and not strong_scene
        if not rejected and not clear_scene:
            return
        result["posture_check"] = {
            "label": "人体位置与姿态复核",
            "raw_scene": result.get("scene_conf"),
            "raw_candidates": rejected,
        }
        result["detections"] = [d for d in result["detections"] if d not in rejected]
        if clear_scene:
            result["scene_conf"] = None

    def _sideways_people(self, image):
        """只返回侧转复核的人体框。反向映射后用于核对，不新增倒地框或抬高分数。"""
        from PIL import Image

        if isinstance(image, (str, Path)):
            with Image.open(image) as source:
                return self._sideways_people(source.convert("RGB"))
        found = []
        for turn in (Image.Transpose.ROTATE_90, Image.Transpose.ROTATE_270):
            with image.transpose(turn) as rotated:
                pose = self.pose_engine.predict(rotated, conf=0.20)
            if not pose["available"]:
                raise RuntimeError(pose["message"])
            for body in pose["detections"]:
                x, y, r, b = body["norm"]
                found.append([1 - b, x, 1 - y, r] if turn == Image.Transpose.ROTATE_90 else [y, 1 - r, b, 1 - x])
        return found

    def _check_posture(self, image, result, fallen, observation=None):
        strongest = max(fallen, key=lambda d: d["conf"], default=None)
        # 整图判断不能覆盖另一名倒地者，多个分离候选时保留定位结果。
        if strongest and any(_overlap(strongest["norm"], d["norm"]) < 0.25 for d in fallen):
            return
        label, score, gap = observation if observation is not None else self._verifier.check(image)
        box_conf = strongest["conf"] if strongest else 0
        contradicted = self._verifier.contradicts(label, score, gap, box_conf)
        upright = [d for d in result["detections"] if d["label"].lower() in ("standing", "sitting")]
        # 整图只有弱证据，定位检测器明确看到站姿或坐姿时，不用场景分覆写定位。
        if box_conf < 0.25 and (result.get("scene_conf") or 0) < 0.97 and label != "倒地姿态":
            contradicted |= any(d["conf"] >= 0.40 for d in upright)
        # 同一人出现冲突类别，防止坐姿框已排除、整图分类又把它判回倒地。
        if strongest and box_conf < 0.50 and score < 0:
            contradicted |= any(
                d["conf"] >= max(0.60, box_conf + 0.20) and _overlap(d["norm"], strongest["norm"]) >= 0.65
                for d in upright
            )
        # 低置信框只在局部和全图都支持正常动作时排除，避免蹲姿与侧卧混淆。
        if not contradicted and box_conf < 0.60 and score < -0.30 and gap >= 0.30:
            ordinary = {"站立或行走", "坐下", "拍照下蹲", "弯腰", "系鞋带", "蹲下"}
            if label in ordinary and strongest and hasattr(image, "crop"):
                x, y, r, b = strongest["xyxy"]
                dx, dy = (r - x) * 0.20, (b - y) * 0.20
                rect = (max(0, x - dx), max(0, y - dy), min(image.width, r + dx), min(image.height, b + dy))
                with image.crop(rect) as patch:
                    local_label, _, local_gap = self._verifier.check(patch)
                contradicted = local_label in ordinary and local_gap >= 1
            elif not strongest and label in {"系鞋带", "拍照下蹲", "站立或行走"}:
                contradicted = True
        if not contradicted:
            return
        result["posture_check"] = {"label": label, "raw_scene": result.get("scene_conf"), "raw_candidates": fallen}
        result["detections"] = [d for d in result["detections"] if d not in fallen]
        result["scene_conf"] = None

    @staticmethod
    def _conflicting_closeup(detection, scene_score):
        if detection["label"].lower() != "fallen" or scene_score >= 0.10 or detection["conf"] >= 0.70:
            return False
        x1, y1, x2, y2 = detection["norm"]
        return y2 - y1 >= 0.80 and x2 - x1 >= 0.40 and (y1 <= 0.03 or y2 >= 0.97)

    def _mirror_search(self, image, conf, iou):
        """仅补充检测器实际检出的倒地框，分类分数不参与定位或计时。"""
        from PIL import Image, ImageOps

        if isinstance(image, (str, Path)):
            with Image.open(image) as source:
                return self._mirror_search(source.convert("RGB"), conf, iou)
        with ImageOps.mirror(image.convert("RGB")) as flipped, self._predict_lock:
            results = self._model.predict(
                source=flipped,
                imgsz=640,
                conf=max(conf or 0, 0.25),
                iou=self.default_iou if iou is None else iou,
                device=self._device,
                verbose=False,
            )
        extra = []
        for frame in results:
            for x1, y1, x2, y2, score, label in _to_numpy(frame.boxes.data):
                name = self._model.names[int(label)]
                if name.lower() != "fallen":
                    continue
                pixels = [image.width - float(x2), float(y1), image.width - float(x1), float(y2)]
                extra.append(
                    {
                        "label": name,
                        "class_id": int(label),
                        "conf": float(score),
                        "source_model": self.weights_path.name + "（镜像复查）",
                        "xyxy": [round(v, 1) for v in pixels],
                        "norm": [round(v / dim, 4) for v, dim in zip(pixels, image.size * 2, strict=True)],
                    }
                )
        return extra
