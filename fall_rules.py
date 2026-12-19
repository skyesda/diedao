"""订单03 跌倒识别业务规则：姿态标签归类、正常动作排除、候选筛选与持续轨迹计算。

本模块仅包含纯函数，不依赖 Flask、模型或文件系统，便于单元测试与复用。
"""
from __future__ import annotations

FALL_LABELS = {
    "fall",
    "fallen",
    "falling",
    "fall down",
    "person fallen",
    "lying",
    "lying down",
    "laying",
    "laying down",
    "lie down",
    "倒地",
    "跌倒",
    "晕倒",
    "躺卧",
    "卧姿",
}
EXCLUDE_LABELS = {
    "exclude_sit": "坐地休息",
    "exclude_squat": "蹲下系鞋带 / 拾物",
    "exclude_bend": "弯腰整理物品",
    "exclude_photo": "下蹲拍照",
}
# 动作判别器（CLIP）输出的正常动作类别与排除规则的对应关系。
ACTION_EXCLUSIONS = {
    "坐下": "exclude_sit",
    "蹲下": "exclude_squat",
    "系鞋带": "exclude_squat",
    "弯腰": "exclude_bend",
    "拍照下蹲": "exclude_photo",
}
ACTION_LABELS = ("坐下", "蹲下", "系鞋带", "弯腰", "拍照下蹲", "躺卧休息", "站立或行走")
# 动作判别线性分数低于该值时，才允许按正常动作排除弱倒地框；高分倒地仍交人工复核。
ACTION_EXCLUDE_SCORE = 0.25


def classify_fall_label(label: str) -> str | None:
    """将模型检测标签归类为“倒地”，非倒地或易混姿态返回 None。"""
    low = " ".join(label.lower().replace("_", " ").replace("-", " ").split())
    if fall_exclusion(low):
        return None
    return "倒地" if low in FALL_LABELS else None


def fall_exclusion(label: str) -> str | None:
    """将检测器类别映射到正常动作排除键，未命中返回 None。"""
    low = label.lower()
    if any(word in low for word in ("photo", "拍照")):
        return "exclude_photo"
    if any(word in low for word in ("sitting", "sit", "坐")):
        return "exclude_sit"
    if any(word in low for word in ("squat", "crouch", "蹲")):
        return "exclude_squat"
    if any(word in low for word in ("bend", "弯腰")):
        return "exclude_bend"
    return None


def action_exclusion(action, settings):
    """动作判别器给出正常动作且规则启用时，返回对应排除键。"""
    if not isinstance(action, dict):
        return None
    label = action.get("label")
    score = action.get("score")
    key = ACTION_EXCLUSIONS.get(label)
    if key and settings.get(key, False) and isinstance(score, (int, float)) and score < ACTION_EXCLUDE_SCORE:
        return key
    return None


def fall_candidates(detections, settings, action=None):
    """筛选当前画面可作为倒地提示依据的检测框。

    命中正常动作排除规则时只保留高置信定位框（>= 0.80）供人工复核；
    其余情况剔除被更高分易混姿态框覆盖的倒地候选。
    """
    positives = [d for d in detections if classify_fall_label(d["label"])]
    exclusions = [d for d in detections if settings.get(fall_exclusion(d["label"]), False)]
    if action_exclusion(action, settings):
        return [d for d in positives if d["conf"] >= 0.80]
    return [
        d
        for d in positives
        if not any(other["conf"] >= d["conf"] and box_iou(other["norm"], d["norm"]) >= 0.60 for other in exclusions)
    ]


def observed_posture(detections, action=None):
    """汇总动作判别与目标检测给出的姿态观察项，用于前端展示。"""
    observations = []
    label = action.get("label") if isinstance(action, dict) else None
    if label in ACTION_LABELS:
        observations.append({"label": label, "conf": None, "source": "动作判别"})
    for detection in detections:
        raw = detection["label"].lower()
        key = fall_exclusion(raw)
        if key:
            text = EXCLUDE_LABELS[key]
        elif raw in {"standing", "stand", "站立"}:
            text = "站立"
        else:
            continue
        if any(item["label"] == text for item in observations):
            continue
        observations.append({"label": text, "conf": detection["conf"], "source": "目标检测"})
    return observations


def box_iou(box, other):
    """计算两个归一化框 [x1, y1, x2, y2] 的交并比。"""
    intersection = max(0, min(box[2], other[2]) - max(box[0], other[0])) * max(
        0, min(box[3], other[3]) - max(box[1], other[1])
    )
    area = (box[2] - box[0]) * (box[3] - box[1])
    other_area = (other[2] - other[0]) * (other[3] - other[1])
    return intersection / max(area + other_area - intersection, 1e-9)


def fall_track(samples, settings, action=None):
    """相邻帧一对一匹配，优先保留最早跨过时长门槛的轨迹，避免闪现的高分框抢走证据。"""
    previous = []
    best = dict(duration=0.0, start=None, end=None, trigger=None, path=[])
    previous_time = None
    for index, sample in enumerate(samples):
        stamp = sample["t"]
        if previous_time is None or not 0 < stamp - previous_time <= 1.1:
            previous = []
        frame_action = sample.get("action") or action
        candidates = (
            []
            if sample.get("repeat")
            else [
                d
                for d in fall_candidates(sample["detections"], settings, frame_action)
                if d["conf"] >= settings["min_conf"]
            ]
        )
        pairs = sorted(
            (
                (box_iou(d["norm"], old["path"][-1]["norm"]), i, j)
                for i, d in enumerate(candidates)
                for j, old in enumerate(previous)
            ),
            reverse=True,
        )
        links, used = {}, set()
        for overlap, i, j in pairs:
            if overlap < 0.25:
                break
            if i not in links and j not in used:
                links[i] = previous[j]
                used.add(j)
        current = []
        for i, d in enumerate(candidates):
            prior = links.get(i, dict(start=index, path=[], trigger=None))
            duration = round(stamp - samples[prior["start"]]["t"], 3)
            trigger = prior["trigger"]
            if trigger is None and duration > settings["duration_threshold"]:
                trigger = index
            track = dict(start=prior["start"], end=index, trigger=trigger, duration=duration,
                         path=prior["path"] + [d])
            current.append(track)
            if (best["trigger"] is None and (trigger is not None or not best["path"]
                                             or duration > best["duration"])) or (
                trigger is not None and trigger == best["trigger"] and duration > best["duration"]
            ):
                best = track
        previous, previous_time = current, stamp
    return best


def longest_fall(samples, settings, action=None):
    """返回时序样本中最长连续倒地轨迹的持续时间（秒）。"""
    return fall_track(samples, settings, action)["duration"]
