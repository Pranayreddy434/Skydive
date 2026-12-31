"""Privacy mode helpers: password-field screenshot masking and local-only app routing."""

from __future__ import annotations

import io
import json
import logging
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from typing import Iterable

from PIL import Image, ImageDraw

logger = logging.getLogger(__name__)

_BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")
# UIAutomation property ID for IsPassword (PropertyId.IsPasswordProperty == 30019)
_UIA_IS_PASSWORD_PROPERTY_ID = 30019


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


def _extract_rect(ctrl: object) -> tuple[int, int, int, int] | None:
    rect = getattr(ctrl, "BoundingRectangle", None)
    if rect is None:
        return None
    x1, y1, x2, y2 = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    if x2 > x1 + 2 and y2 > y1 + 2:
        return (x1, y1, x2, y2)
    return None


def query_password_regions_direct(
    fg: object,
    auto: object,
    *,
    timeout_seconds: float = 2.0,
) -> tuple[list[tuple[int, int, int, int]], bool]:
    """Query password fields directly with a time limit (no arbitrary node count cap).

    Prefers native COM `IUIAutomationElement.FindAll` with an `IsPassword=True`
    property condition (importing `_AutomationClient` from `uiautomation.uiautomation`)
    so pages with 2000+ controls finish quickly. Falls back to a time-bounded full
    traversal. Logs which search path ran and elapsed milliseconds. Fails closed
    (`scan_ok=False`) on timeout or any real control-read error.
    """
    t0 = time.monotonic()
    if fg is None:
        logger.info("Password scan path=empty_foreground elapsed=%.1fms ok=True count=0", (time.monotonic() - t0) * 1000.0)
        return [], True

    deadline = t0 + max(0.0, float(timeout_seconds))
    if timeout_seconds <= 0.0:
        logger.warning("Password scan path=timeout_before_start elapsed=0.0ms ok=False")
        return [], False

    # Fast path 1: injectable or native FindAllPasswordControls helper
    direct_fn = getattr(fg, "FindAllPasswordControls", None)
    if callable(direct_fn):
        try:
            matches = direct_fn()
            elapsed = (time.monotonic() - t0) * 1000.0
            if time.monotonic() > deadline:
                logger.warning("Password scan path=direct_helper elapsed=%.1fms ok=False reason=timeout", elapsed)
                return [], False
            regions: list[tuple[int, int, int, int]] = []
            for m in matches or []:
                rect = _extract_rect(m)
                if rect is not None:
                    regions.append(rect)
            logger.info("Password scan path=direct_helper elapsed=%.1fms ok=True count=%d", elapsed, len(regions))
            return regions, True
        except Exception:
            elapsed = (time.monotonic() - t0) * 1000.0
            logger.warning("Password scan path=direct_helper elapsed=%.1fms ok=False reason=error", elapsed, exc_info=True)
            return [], False

    # Fast path 2: native `uiautomation` COM IUIAutomation.CreatePropertyCondition + FindAll
    # `_AutomationClient` is NOT exported on top-level `uiautomation`; import from `uiautomation.uiautomation`.
    client_getter = getattr(auto, "_AutomationClient", None)
    if client_getter is None and getattr(auto, "__name__", "") == "uiautomation":
        try:
            from uiautomation.uiautomation import _AutomationClient as client_getter  # type: ignore[no-redef]
        except Exception:
            client_getter = None

    el_com = getattr(fg, "Element", None)
    if client_getter is not None and el_com is not None:
        try:
            prop_id = getattr(getattr(auto, "PropertyId", None), "IsPasswordProperty", _UIA_IS_PASSWORD_PROPERTY_ID)
            uia_client = client_getter.instance().IUIAutomation
            cond = uia_client.CreatePropertyCondition(prop_id, True)
            arr = el_com.FindAll(4, cond)  # TreeScope_Descendants = 4
            elapsed = (time.monotonic() - t0) * 1000.0
            if time.monotonic() > deadline:
                logger.warning("Password scan path=com_findall elapsed=%.1fms ok=False reason=timeout", elapsed)
                return [], False
            regions = []
            if arr is not None:
                for i in range(arr.Length):
                    if time.monotonic() > deadline:
                        logger.warning("Password scan path=com_findall elapsed=%.1fms ok=False reason=timeout_iter", (time.monotonic() - t0) * 1000.0)
                        return regions, False
                    elem = arr.GetElement(i)
                    r = elem.CurrentBoundingRectangle
                    if r.right > r.left + 2 and r.bottom > r.top + 2:
                        regions.append((int(r.left), int(r.top), int(r.right), int(r.bottom)))
            logger.info("Password scan path=com_findall elapsed=%.1fms ok=True count=%d", (time.monotonic() - t0) * 1000.0, len(regions))
            return regions, True
        except Exception:
            elapsed = (time.monotonic() - t0) * 1000.0
            logger.warning("Password scan path=com_findall elapsed=%.1fms ok=False reason=error", elapsed, exc_info=True)
            return [], False

    # Fallback: full traversal with NO node count cap, bounded ONLY by time limit
    regions = []
    stack = [fg]
    while stack:
        if time.monotonic() > deadline:
            logger.warning("Password scan path=dfs_fallback elapsed=%.1fms ok=False reason=timeout", (time.monotonic() - t0) * 1000.0)
            return regions, False
        ctrl = stack.pop()
        try:
            if bool(ctrl.IsPassword):
                rect = _extract_rect(ctrl)
                if rect is not None:
                    regions.append(rect)
            children = ctrl.GetChildren()
            if children:
                stack.extend(children)
        except Exception:
            logger.warning("Password scan path=dfs_fallback elapsed=%.1fms ok=False reason=error", (time.monotonic() - t0) * 1000.0, exc_info=True)
            return regions, False
    logger.info("Password scan path=dfs_fallback elapsed=%.1fms ok=True count=%d", (time.monotonic() - t0) * 1000.0, len(regions))
    return regions, True


def detect_password_regions_uia_result(
    *,
    uia_module: object | None = None,
    timeout_seconds: float = 2.0,
) -> tuple[list[tuple[int, int, int, int]], bool]:
    """Find password input rects in the foreground window using a direct UIA query.

    Returns `(regions, scan_ok)`:
    - `scan_ok=True, regions=[]` means the entire scan succeeded and no password fields exist.
    - `scan_ok=False` means detection FAILED, timed out, or could not read a control;
      callers MUST fail closed (route to local model or refuse to send the unmasked screenshot).
    """
    if sys.platform != "win32" and uia_module is None:
        return [], False
    try:
        auto = uia_module
        if auto is None:
            import uiautomation as auto  # type: ignore[no-redef]

        init_ctx = getattr(auto, "UIAutomationInitializerInThread", None)
        if init_ctx is not None:
            with init_ctx():
                return query_password_regions_direct(
                    auto.GetForegroundControl(), auto, timeout_seconds=timeout_seconds
                )
        return query_password_regions_direct(
            auto.GetForegroundControl(), auto, timeout_seconds=timeout_seconds
        )
    except Exception:
        logger.warning("In-process UIA password field detection failed (fail-closed)", exc_info=True)
        return [], False


def detect_password_regions_uia(timeout: float = 2.0) -> list[tuple[int, int, int, int]]:
    """Compatibility wrapper returning password rects (empty on failure)."""
    regions, _ = detect_password_regions_uia_result()
    return regions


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
