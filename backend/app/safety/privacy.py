"""Privacy mode helpers: password-field screenshot masking and local-only app routing."""

from __future__ import annotations

import io
import json
import logging
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from typing import Iterable

from PIL import Image, ImageDraw

logger = logging.getLogger(__name__)

_BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


def is_local_only_app(active_window: str, local_only_apps: Iterable[str]) -> bool:
    """Return True if `active_window` matches any configured local-only app substring."""
    if not active_window:
        return False
    lowered = active_window.lower()
    for entry in local_only_apps:
        cleaned = (entry or "").strip().lower()
        if cleaned and cleaned in lowered:
            return True
    return False


def detect_password_regions_uia(timeout: float = 2.0) -> list[tuple[int, int, int, int]]:
    """Find password input bounding rectangles in the foreground window via Windows UIA."""
    if sys.platform != "win32":
        return []
    ps_script = (
        "Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes,WindowsBase; "
        "$fg = [System.Windows.Automation.AutomationElement]::FocusedElement; "
        "$win = [System.Windows.Automation.AutomationElement]::RootElement; "
        "if ($null -ne $fg) { "
        "  $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker; "
        "  $cur = $fg; while ($null -ne $cur) { $p = $walker.GetParent($cur); "
        "    if ($null -eq $p -or $p.Current.ClassName -eq '#32769') { $win = $cur; break }; $cur = $p } "
        "}; "
        "$cond = New-Object System.Windows.Automation.PropertyCondition("
        "[System.Windows.Automation.AutomationElement]::IsPasswordProperty, $true); "
        "$items = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond); "
        "$out = @(); "
        "foreach ($el in $items) { "
        "  $r = $el.Current.BoundingRectangle; "
        "  if ($r.Width -gt 2 -and $r.Height -gt 2) { "
        "    $out += ,@([int]$r.Left, [int]$r.Top, [int]$r.Right, [int]$r.Bottom) } "
        "}; "
        "$out | ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        raw = (proc.stdout or "").strip()
        if proc.returncode != 0 or not raw:
            return []
        parsed = json.loads(raw)
        if not isinstance(parsed, list):
            return []
        # Single rect comes back as [x1, y1, x2, y2]; multiple as [[...], [...]]
        if len(parsed) == 4 and all(isinstance(v, (int, float)) for v in parsed):
            parsed = [parsed]
        regions: list[tuple[int, int, int, int]] = []
        for item in parsed:
            if isinstance(item, list) and len(item) == 4:
                x1, y1, x2, y2 = (int(item[0]), int(item[1]), int(item[2]), int(item[3]))
                if x2 > x1 and y2 > y1:
                    regions.append((x1, y1, x2, y2))
        return regions
    except Exception:
        logger.debug("Windows UIA password field detection failed", exc_info=True)
        return []


def detect_password_regions_android_xml(xml_text: str) -> list[tuple[int, int, int, int]]:
    """Extract bounding rectangles for `password="true"` nodes from `uiautomator dump` XML."""
    idx = xml_text.find("<hierarchy")
    if idx < 0:
        idx = xml_text.find("<?xml")
    if idx < 0:
        return []
    try:
        root = ET.fromstring(xml_text[idx:].strip())
    except ET.ParseError:
        return []

    regions: list[tuple[int, int, int, int]] = []
    for node in root.iter("node"):
        if node.attrib.get("password", "").lower() != "true":
            continue
        m = _BOUNDS_RE.match(node.attrib.get("bounds", ""))
        if not m:
            continue
        x1, y1, x2, y2 = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
        if x2 > x1 and y2 > y1:
            regions.append((x1, y1, x2, y2))
    return regions


def mask_image_regions(
    png_bytes: bytes,
    regions: list[tuple[int, int, int, int]],
    *,
    origin_x: int = 0,
    origin_y: int = 0,
    raw_width: int = 0,
    raw_height: int = 0,
) -> bytes:
    """Redact `(x1, y1, x2, y2)` rectangles with solid dark boxes before leaving the device.

    Regions are specified in physical screen coordinates; they are shifted by
    `(origin_x, origin_y)` and scaled down to match the PNG image dimensions.
    """
    if not regions:
        return png_bytes
    try:
        img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
        rw = raw_width if raw_width > 0 else img.width
        rh = raw_height if raw_height > 0 else img.height
        sx = img.width / float(rw)
        sy = img.height / float(rh)

        draw = ImageDraw.Draw(img)
        masked_any = False
        for x1, y1, x2, y2 in regions:
            lx1 = max(0, min(img.width - 1, int(round((x1 - origin_x) * sx))))
            ly1 = max(0, min(img.height - 1, int(round((y1 - origin_y) * sy))))
            lx2 = max(0, min(img.width - 1, int(round((x2 - origin_x) * sx))))
            ly2 = max(0, min(img.height - 1, int(round((y2 - origin_y) * sy))))
            if lx2 <= lx1 or ly2 <= ly1:
                continue
            draw.rectangle([lx1, ly1, lx2, ly2], fill=(15, 23, 42), outline=(239, 68, 68), width=2)
            if (lx2 - lx1) >= 60 and (ly2 - ly1) >= 16:
                draw.text((lx1 + 6, ly1 + 2), "PASSWORD MASKED", fill=(248, 113, 113))
            masked_any = True

        if not masked_any:
            return png_bytes
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    except Exception:
        logger.debug("Password field masking failed", exc_info=True)
        return png_bytes
