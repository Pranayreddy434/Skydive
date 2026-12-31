"""Optional Whisper-compatible speech-to-text endpoint helper."""

from __future__ import annotations

import httpx

from app.config import Settings


class TranscriptionConfigError(RuntimeError):
    """Raised when backend audio transcription is not configured in `.env`."""


class TranscriptionError(RuntimeError):
    """Raised when the Whisper-compatible transcription request fails."""


def is_transcription_configured(settings: Settings) -> bool:
    """Return True if a Whisper-compatible transcription API is configured."""
    api_key = settings.transcribe_api_key.strip()
    model = settings.transcribe_model.strip()
    return bool(api_key and model)


async def transcribe_audio(
    audio_bytes: bytes,
    filename: str,
    content_type: str,
    settings: Settings,
) -> str:
    """Send recorded audio bytes to a Whisper-compatible `/audio/transcriptions` API."""
    api_key = settings.transcribe_api_key.strip()
    model = settings.transcribe_model.strip()
    base_url = settings.transcribe_base_url.strip().rstrip("/") or "https://api.openai.com/v1"

    if not api_key or not model:
        raise TranscriptionConfigError(
            "Backend transcription is not configured. Use the browser Web Speech API "
            "(default), or set VOICEDESK_TRANSCRIBE_API_KEY and VOICEDESK_TRANSCRIBE_MODEL in .env."
        )

    url = f"{base_url}/audio/transcriptions"
    headers = {"Authorization": f"Bearer {api_key}"}
    files = {"file": (filename or "recording.webm", audio_bytes, content_type or "audio/webm")}
    data = {"model": model}

    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(url, headers=headers, files=files, data=data)
    except httpx.HTTPError as exc:
        raise TranscriptionError(f"Transcription network error: {exc}") from exc

    if resp.status_code >= 400:
        raise TranscriptionError(
            f"Transcription API error ({resp.status_code}): {resp.text[:300]}"
        )

    payload = resp.json()
    return str(payload.get("text", "")).strip()
