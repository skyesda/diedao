"""订单03 业务规则纯函数测试，不加载任何模型权重。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fall_rules import (  # noqa: E402
    ACTION_EXCLUDE_SCORE,
    action_exclusion,
    box_iou,
    classify_fall_label,
    fall_candidates,
    fall_exclusion,
    fall_track,
    longest_fall,
    observed_posture,
)

SETTINGS = {
    "duration_threshold": 3,
    "min_conf": 0.25,
    "exclude_sit": True,
    "exclude_squat": True,
    "exclude_bend": True,
    "exclude_photo": True,
}


def det(label: str, conf: float, norm=(0.2, 0.4, 0.6, 0.8)) -> dict:
    return {"label": label, "conf": conf, "norm": list(norm)}


def test_classify_fall_label() -> None:
    assert classify_fall_label("Fallen") == "倒地"
    assert classify_fall_label("fall_down") == "倒地"
    assert classify_fall_label("倒地") == "倒地"
    assert classify_fall_label("sitting") is None
    assert classify_fall_label("standing") is None
    assert classify_fall_label("person") is None


def test_fall_exclusion_mapping() -> None:
    assert fall_exclusion("Sitting") == "exclude_sit"
    assert fall_exclusion("squat") == "exclude_squat"
    assert fall_exclusion("bending") == "exclude_bend"
    assert fall_exclusion("photo") == "exclude_photo"
    assert fall_exclusion("fallen") is None


def test_action_exclusion_requires_enabled_rule_and_low_score() -> None:
    action = {"label": "蹲下", "score": 0.1, "gap": 0.9}
    assert action_exclusion(action, SETTINGS) == "exclude_squat"
    assert action_exclusion(action, {**SETTINGS, "exclude_squat": False}) is None
    assert action_exclusion({"label": "躺卧休息", "score": -2.0}, SETTINGS) is None
    assert action_exclusion({"label": "蹲下", "score": ACTION_EXCLUDE_SCORE + 0.01}, SETTINGS) is None
    assert action_exclusion(None, SETTINGS) is None


def test_fall_candidates_excludes_weak_box_for_normal_action() -> None:
    detections = [det("fallen", 0.5), det("standing", 0.8)]
    action = {"label": "坐下", "score": -0.6, "gap": 1.2}
    assert fall_candidates(detections, SETTINGS, action) == []


def test_fall_candidates_keeps_high_conf_box_for_review() -> None:
    detections = [det("fallen", 0.88), det("standing", 0.5)]
    action = {"label": "蹲下", "score": -0.5, "gap": 1.0}
    candidates = fall_candidates(detections, SETTINGS, action)
    assert [c["conf"] for c in candidates] == [0.88]


def test_fall_candidates_drops_box_overlapped_by_enabled_exclusion() -> None:
    detections = [det("fallen", 0.45), det("sitting", 0.7)]
    assert fall_candidates(detections, SETTINGS) == []
    assert len(fall_candidates(detections, {**SETTINGS, "exclude_sit": False})) == 1


def test_observed_posture_merges_action_and_detection() -> None:
    observations = observed_posture([det("sitting", 0.8), det("standing", 0.9)], {"label": "坐下"})
    labels = [item["label"] for item in observations]
    assert labels == ["坐下", "坐地休息", "站立"]
    assert observations[0]["source"] == "动作判别"
    assert observations[1]["conf"] == 0.8


def test_box_iou_bounds() -> None:
    assert box_iou([0, 0, 1, 1], [0, 0, 1, 1]) == 1.0
    assert box_iou([0, 0, 0.5, 0.5], [0.5, 0.5, 1, 1]) == 0.0


def test_fall_track_accumulates_duration_and_trigger() -> None:
    samples = [
        {"t": 0.0, "detections": [det("fallen", 0.8)], "action": {"label": "倒地姿态", "score": 0.8}},
        {"t": 1.0, "detections": [det("fallen", 0.82)], "action": {"label": "倒地姿态", "score": 0.85}},
        {"t": 2.0, "detections": [det("fallen", 0.83)], "action": {"label": "倒地姿态", "score": 0.9}},
        {"t": 3.0, "detections": [det("fallen", 0.81)], "action": {"label": "倒地姿态", "score": 0.9}},
        {"t": 4.0, "detections": [det("fallen", 0.84)], "action": {"label": "倒地姿态", "score": 0.9}},
    ]
    track = fall_track(samples, SETTINGS)
    assert track["start"] == 0
    assert track["end"] == 4
    assert track["duration"] == 4.0
    assert track["trigger"] is not None
    assert longest_fall(samples, SETTINGS) == 4.0


def test_fall_track_breaks_on_gap_and_repeat() -> None:
    samples = [
        {"t": 0.0, "detections": [det("fallen", 0.8)]},
        {"t": 5.0, "detections": [det("fallen", 0.8)]},
        {"t": 6.0, "detections": [det("fallen", 0.8)], "repeat": True},
    ]
    track = fall_track(samples, SETTINGS)
    assert track["duration"] == 0.0
