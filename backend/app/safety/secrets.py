"""Secure local secret storage for API keys (Windows DPAPI, never returned to browser)."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
from ctypes import wintypes
from pathlib import Path

logger = logging.getLogger(__name__)


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi_protect(raw: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_buf = ctypes.create_string_buffer(raw, len(raw))
    in_blob = _DATA_BLOB(len(raw), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()
    if not crypt32.CryptProtectData(ctypes.byref(in_blob), "VoiceDesk", None, None, None, 0, ctypes.byref(out_blob)):
        raise OSError("DPAPI CryptProtectData failed.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(enc: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_buf = ctypes.create_string_buffer(enc, len(enc))
    in_blob = _DATA_BLOB(len(enc), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()
    if not crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)):
        raise OSError("DPAPI CryptUnprotectData failed.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def save_secret(value: str, path: str | Path) -> str:
    """Encrypt and save a secret string to `path` (uses Windows DPAPI when available)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = value.strip().encode("utf-8")
    if sys.platform == "win32":
        blob = _dpapi_protect(raw)
        target.write_bytes(blob)
        return "dpapi"
    target.write_bytes(raw)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return "file_0600"


def load_secret(path: str | Path) -> str:
    """Load and decrypt a secret string from `path`, or return empty string if missing."""
    target = Path(path)
    if not target.is_file():
        return ""
    try:
        data = target.read_bytes()
        if not data:
            return ""
        if sys.platform == "win32":
            return _dpapi_unprotect(data).decode("utf-8").strip()
        return data.decode("utf-8").strip()
    except Exception:
        logger.warning("Could not decrypt secret from %s", target, exc_info=True)
        return ""


def upsert_env_var(env_path: str | Path, key: str, value: str) -> None:
    """Set or update a single non-secret key in a `.env` file."""
    target = Path(env_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    clean_val = value.strip().replace("\n", "").replace("\r", "")
    lines = target.read_text(encoding="utf-8").splitlines() if target.is_file() else []
    prefix = f"{key}="
    updated = False
    new_lines: list[str] = []
    for line in lines:
        if line.startswith(prefix):
            new_lines.append(f"{key}={clean_val}")
            updated = True
        else:
            new_lines.append(line)
    if not updated:
        new_lines.append(f"{key}={clean_val}")
    target.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
