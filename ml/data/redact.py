"""Privacy redaction helpers for VoiceDesk training datasets.

Masks/blurs configurable rectangular screen regions and redacts obvious secrets
(emails, phone numbers, API keys, Bearer tokens, and long digit strings) from
task text, history, and optional OCR text.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable

from PIL import Image, ImageDraw, ImageFilter

# Text secret patterns ordered from most specific to most general
_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("[REDACTED_API_KEY]", re.compile(r"\b(?:sk-ant-[A-Za-z0-9\-_]{10,}|sk-(?:proj-)?[A-Za-z0-9\-_]{16,}|ghp_[A-Za-z0-9]{20,}|hf_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z\-_]{20,})\b")),
    ("[REDACTED_TOKEN]", re.compile(r"(?i)bearer\s+[A-Za-z0-9\-_\.=]{16,}")),
    ("[REDACTED_EMAIL]", re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")),
    ("[REDACTED_PHONE]", re.compile(r"(?<!\w)(?:\+?\d{1,3}[\s\-]?)?(?:\(\d{2,4}\)|\d{2,4})[\s\-]\d{3,4}[\s\-]\d{4}(?!\w)")),
    ("[REDACTED_DIGITS]", re.compile(r"\b(?:\d[\s\-]?){9,19}\b")),
]


def redact_text(text: str) -> tuple[str, int]:
    """Redact obvious secrets from `text`. Returns `(cleaned_text, replacements_count)`."""
    if not text:
        return "", 0
    cleaned = text
    total = 0
    for placeholder, pattern in _SECRET_PATTERNS:
        cleaned, count = pattern.subn(placeholder, cleaned)
        total += count
    return cleaned, total


def parse_region(region: str | dict | list | tuple) -> tuple[float, float, float, float]:
    """Parse a region `[x1, y1, x2, y2]` (normalized 0..1 or pixel coords)."""
    if isinstance(region, str):
        parts = [float(p.strip()) for p in region.split(",") if p.strip()]
    elif isinstance(region, dict):
        parts = [float(region["x1"]), float(region["y1"]), float(region["x2"]), float(region["y2"])]
    else:
        parts = [float(v) for v in region]
    if len(parts) != 4:
        raise ValueError(f"Region must have 4 coordinates (x1,y1,x2,y2), got: {region!r}")
    return parts[0], parts[1], parts[2], parts[3]


def redact_image(
    src_path: str | Path,
    dst_path: str | Path,
    *,
    regions: Iterable[tuple[float, float, float, float]] = (),
    mode: str = "blur",
    blur_radius: int = 16,
) -> Path:
    """Copy `src_path` to `dst_path`, blurring or blacking out `regions`."""
    img = Image.open(src_path).convert("RGB")
    w, h = img.size
    draw = ImageDraw.Draw(img)

    for rx1, ry1, rx2, ry2 in regions:
        # Treat values <= 1.0 across all four coords as normalized fractions
        if max(abs(rx1), abs(ry1), abs(rx2), abs(ry2)) <= 1.0:
            box = (int(rx1 * w), int(ry1 * h), int(rx2 * w), int(ry2 * h))
        else:
            box = (int(rx1), int(ry1), int(rx2), int(ry2))

        x1 = max(0, min(w - 1, box[0]))
        y1 = max(0, min(h - 1, box[1]))
        x2 = max(x1 + 1, min(w, box[2]))
        y2 = max(y1 + 1, min(h, box[3]))

        if mode == "mask":
            draw.rectangle((x1, y1, x2, y2), fill=(0, 0, 0))
        else:
            crop = img.crop((x1, y1, x2, y2)).filter(ImageFilter.GaussianBlur(radius=blur_radius))
            img.paste(crop, (x1, y1))

    out = Path(dst_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, format="PNG")
    return out
