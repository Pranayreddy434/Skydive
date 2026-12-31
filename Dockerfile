# VoiceDesk Backend Dockerfile (NON-DESKTOP parts only)
#
# IMPORTANT:
#   Windows desktop control (mss screenshots, pyautogui mouse/keyboard, and the
#   Win32 Ctrl+Alt+Q global kill switch) MUST run natively on your Windows host.
#   Use this container only for:
#     - running the automated test suite
#     - developing/running the FastAPI API server or Android/remote workflows
#       without local Windows GUI access.

FROM python:3.12-slim

WORKDIR /app/backend

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Install minimal system libs needed by Pillow/wheels
RUN apt-get update \
    && apt-get install -y --no-install-recommends libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/ ./

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
