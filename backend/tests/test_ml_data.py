"""Unit tests for Phase 2 ML data pipeline (recorder, redact, review, collect, validate)."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

from PIL import Image

# Ensure repo root (parent of `ml/`) is importable
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from ml.data.collect import build_dataset
from ml.data.recorder import TrainingRecorder
from ml.data.redact import redact_image, redact_text
from ml.data.review import mark_run
from ml.data.validate import validate_dataset


def _make_png(w: int = 320, h: int = 180) -> bytes:
    img = Image.new("RGB", (w, h), color=(120, 180, 240))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_redact_text_removes_secrets():
    sample = "Email me at alice@example.com or call +1 555-234-5678 key sk-proj-1234567890abcdefghijklmnop acct 123456789012"
    cleaned, count = redact_text(sample)
    assert count >= 4
    assert "alice@example.com" not in cleaned
    assert "sk-proj-" not in cleaned
    assert "123456789012" not in cleaned


def test_redact_image_masks_region(tmp_path: Path):
    src = tmp_path / "src.png"
    dst = tmp_path / "dst.png"
    src.write_bytes(_make_png(100, 100))
    redact_image(src, dst, regions=[(0.0, 0.0, 0.5, 0.5)], mode="mask")
    out_img = Image.open(dst)
    assert out_img.getpixel((10, 10)) == (0, 0, 0)
    assert out_img.getpixel((80, 80)) == (120, 180, 240)


def test_record_review_collect_and_validate_task_split(tmp_path: Path):
    raw_dir = tmp_path / "raw"
    out_dir = tmp_path / "processed"
    rec = TrainingRecorder(raw_dir)
    png = _make_png(640, 360)

    # Create 3 completed tasks and 1 failed task
    for idx, (tid, status, review) in enumerate(
        [
            ("task_a", "completed", "good"),
            ("task_b", "completed", "good"),
            ("task_c", "completed", "bad"),
            ("task_d", "failed", "good"),
        ]
    ):
        rec.record_step(
            task_id=tid,
            task_text=f"send note {idx} to test@example.com",
            executor="windows",
            step=1,
            screenshot_bytes=png,
            width=640,
            height=360,
            active_window="Notepad",
            history_summary=[],
            action_name="click",
            action_args={"x": 100, "y": 120, "reason": "focus box"},
            result_text="Clicked (100, 120).",
            status="ok",
        )
        rec.finalize_run(
            task_id=tid,
            task_text=f"send note {idx}",
            executor="windows",
            status=status,
            summary="ok",
            steps_count=1,
        )
        mark_run(raw_dir, tid, review)

    meta = build_dataset(raw_dir, out_dir, val_ratio=0.5, seed=7)
    # Only task_a and task_b (completed + good) should be exported
    assert meta["train_examples"] == 1
    assert meta["val_examples"] == 1
    assert set(meta["train_tasks"]) | set(meta["val_tasks"]) == {"task_a", "task_b"}
    assert not (set(meta["train_tasks"]) & set(meta["val_tasks"]))
    assert meta["redaction_replacements"] >= 2

    report = validate_dataset(out_dir)
    assert report["valid"] is True
    assert report["errors"] == []
    assert report["action_counts"] == {"click": 2}
    # Ensure email was redacted in exported JSONL
    train_text = (out_dir / "train.jsonl").read_text(encoding="utf-8")
    assert "test@example.com" not in train_text
    assert "[REDACTED_EMAIL]" in train_text


def test_validate_catches_out_of_bounds_coords(tmp_path: Path):
    ds = tmp_path / "ds"
    (ds / "images").mkdir(parents=True)
    (ds / "images" / "a.png").write_bytes(_make_png(100, 100))
    bad_row = {
        "id": "bad1",
        "task_id": "t1",
        "image": "images/a.png",
        "width": 100,
        "height": 100,
        "action": {"action": "click", "x": 500, "y": 50},
        "messages": [{"role": "user", "content": "x"}, {"role": "assistant", "content": "y"}],
    }
    (ds / "train.jsonl").write_text(json.dumps(bad_row) + "\n", encoding="utf-8")
    (ds / "val.jsonl").write_text("", encoding="utf-8")

    report = validate_dataset(ds)
    assert report["valid"] is False
    assert any("out of bounds" in e for e in report["errors"])
