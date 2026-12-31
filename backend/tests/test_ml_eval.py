"""Unit tests for ml/eval/evaluate.py scoring logic."""

from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from ml.eval.evaluate import is_click_correct, score_predictions


def test_is_click_correct_box_and_radius():
    assert is_click_correct(110, 120, {"x": 500, "y": 500}, [100, 100, 150, 150], radius_px=10) is True
    assert is_click_correct(200, 200, {"x": 100, "y": 100}, [100, 100, 150, 150], radius_px=10) is False
    assert is_click_correct(120, 100, {"x": 100, "y": 100}, None, radius_px=30) is True
    assert is_click_correct(200, 100, {"x": 100, "y": 100}, None, radius_px=30) is False


def test_score_predictions_metrics():
    records = [
        {"width": 1280, "height": 720, "action": {"action": "click", "x": 640, "y": 360}, "target_box": None},
        {"width": 1280, "height": 720, "action": {"action": "type_text", "text": "hello"}, "target_box": None},
        {"width": 1280, "height": 720, "action": {"action": "click", "x": 100, "y": 100}, "target_box": None},
    ]
    preds = [
        '{"action":"click","x":645,"y":365}',   # valid + action ok + click ok
        '{"action":"type_text","text":"hello"}', # valid + action ok
        "not valid output",                      # invalid
    ]
    metrics = score_predictions(records, preds, click_radius_px=40)
    assert metrics["total"] == 3
    assert metrics["valid_rate"] == 66.7
    assert metrics["action_acc"] == 66.7
    assert metrics["click_total"] == 2
    assert metrics["click_acc"] == 50.0
