# VoiceDesk

**VoiceDesk** is a beginner-friendly, voice-controlled computer agent for **Windows 10/11** (and **Android over ADB**), inspired by OpenAI's Skydive. Speak or type a command, an AI model inspects screenshots of your screen, and VoiceDesk clicks and types to complete the task.

> **Honesty note (Latency):** VoiceDesk uses a **screenshot → think → act** loop over LLM APIs, so it will be noticeably **slower** than native/low-latency agents like OpenAI's Skydive. Each step takes a few seconds depending on your model provider and screenshot size.

> **Privacy notice:** Screenshots are **never** sent anywhere except your configured AI model provider (or the MCP client you explicitly connect, such as Claude Desktop). Close password managers, banking sites, and private chats before running tasks.

> **API cost warning:** Sending screenshots on every step consumes significant vision tokens and can cost money quickly. VoiceDesk downscales screenshots (default `1280px` wide) and trims old screenshots from history (`VOICEDESK_HISTORY_SCREENSHOTS=1`), but you should still monitor your Anthropic/OpenAI billing dashboard and keep `VOICEDESK_MAX_STEPS` reasonable (default `25`).

---

## Architecture

```text
  +--------------------------+        HTTP /api & WS /ws        +------------------------------+
  |   Angular 21 Web UI      |  <---------------------------->  |   FastAPI Backend            |
  |  - Mic (Web Speech API)  |       (Angular dev proxy)        |  - POST /tasks, /stop,       |
  |  - Text fallback & STOP  |                                  |    /confirm, /transcribe     |
  |  - Timeline & Thumbnails |                                  |  - GET/PATCH /settings       |
  |  - Confirm modal         |                                  |  - WS /ws live events        |
  +--------------------------+                                  +--------------+---------------+
                                                                               |
                                                                               v
  +--------------------------+                                  +--------------+---------------+
  |  Claude Desktop / Codex  |  <-- MCP (stdio / HTTP /mcp) --> |  AgentLoop + Safety Layer    |
  +--------------------------+                                  |  - Policy & App Blocklist    |
                                                                |  - Global Kill Switch        |
                                                                |    (Ctrl+Alt+Q)              |
                                                                |  - JSONL Audit Log           |
                                                                |  - Anthropic / OpenAI LLM    |
                                                                +--------------+---------------+
                                                                               |
                                                                               v
                                                                +--------------+---------------+
                                                                |  Executor Abstraction        |
                                                                |  - WindowsExecutor           |
                                                                |    (mss + pyautogui + DPI)   |
                                                                |  - AndroidAdbExecutor        |
                                                                |    (adb CLI screencap/input) |
                                                                +------------------------------+
```

---

## Folder Structure

```text
voicedesk/
├── README.md
├── .env.example
├── Dockerfile                  # Non-desktop backend parts only
├── backend/
│   ├── pyproject.toml
│   ├── requirements.txt        # Pinned dependency versions
│   ├── app/
│   │   ├── main.py             # FastAPI REST + WebSocket + /transcribe
│   │   ├── config.py           # Typed settings loaded from .env
│   │   ├── transcribe.py       # Optional Whisper-compatible transcription
│   │   ├── agent/
│   │   │   ├── loop.py         # Screenshot -> think -> act loop
│   │   │   ├── prompts.py      # Editable system prompt (untrusted screen rule)
│   │   │   ├── tools.py        # Editable tool schemas
│   │   │   └── llm/            # Provider interface, Anthropic & OpenAI
│   │   ├── executors/          # Abstract Executor, Windows & Android ADB
│   │   ├── safety/             # Policy, Ctrl+Alt+Q kill switch, JSONL audit log
│   │   └── mcp_server/         # FastMCP server (stdio & streamable-http)
│   └── tests/                  # Unit & API tests (fake LLM & fake executor)
├── frontend/                   # Angular 21 standalone + signals web app
└── scripts/
    ├── setup.ps1               # One-command setup (Windows)
    ├── run.ps1                 # Start backend + frontend together (Windows)
    └── demo_commands.txt       # 3 example commands to try
```

---

## Prerequisites (Windows)

- **Windows 10 or 11**
- **Python 3.11+** (tested on `3.12.10`)
- **Node.js 22.17+** & **npm** (for Angular 21)
- An API key from **Anthropic** or **OpenAI** (for the standalone agent backend)
- *(Optional)* **Android Platform Tools (`adb`)** for controlling an Android device

---

## One-Command Setup & Run (Windows)

### 1. Setup
Open PowerShell inside `voicedesk/`:
```powershell
.\scripts\setup.ps1
```
This creates `backend\.venv`, installs pinned Python dependencies, installs Angular frontend packages, and copies `.env.example` to `.env` (if not already present).

### 2. Configure `.env`
Open `.env` in Notepad:
```powershell
notepad .env
```
Set your **OpenRouter** API key and chosen vision + tool-calling model ID (**never hardcoded in code**):
```env
VOICEDESK_EXECUTOR=windows
VOICEDESK_LLM_PROVIDER=openrouter
VOICEDESK_OPENROUTER_MODEL=<your-openrouter-vision-model-id>
OPENROUTER_API_KEY=sk-or-...
```

Get a key at https://openrouter.ai/keys and browse vision + tool-calling models at https://openrouter.ai/models (you can also switch to `local_hf` in **Settings**).

### 3. Run Backend + Frontend Together
```powershell
.\scripts\run.ps1
```
- **Web UI:** `http://localhost:4200` (use Chrome or Edge for the free Web Speech API microphone)
- **Swagger API Docs:** `http://127.0.0.1:8000/docs`
- Press **`Ctrl+C`** in the PowerShell window to stop both servers.

### 4. Try the 3 Demo Commands
See [`scripts/demo_commands.txt`](scripts/demo_commands.txt):
1. `"Open Notepad and type good morning"`
2. `"Open Calculator and compute 12*7"`
3. `"Open Chrome"` *(or `"Minimize the Antigravity window"`)*

---

## Manual Setup (Alternative)

```powershell
# Backend
Copy-Item .env.example .env
cd backend
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000

# Frontend (in a second terminal)
cd frontend
npm install
npm start
```

---

## Connecting the MCP Server to Claude Desktop (`stdio`)

1. Open `%APPDATA%\Claude\claude_desktop_config.json`:
   ```powershell
   notepad "$env:APPDATA\Claude\claude_desktop_config.json"
   ```
2. Paste this configuration (update paths if your folder differs):
   ```json
   {
     "mcpServers": {
       "voicedesk": {
         "command": "C:\\Users\\yuva\\Desktop\\SkyDive\\voicedesk\\backend\\.venv\\Scripts\\python.exe",
         "args": [
           "C:\\Users\\yuva\\Desktop\\SkyDive\\voicedesk\\backend\\app\\mcp_server\\server.py",
           "--executor",
           "windows",
           "--transport",
           "stdio"
         ]
       }
     }
   }
   ```
3. Quit and reopen Claude Desktop completely.
4. Ask: *"open Notepad and type hello"*.

Change `"windows"` to `"android"` to control an Android phone instead.

---

## Using ChatGPT Connectors / Codex (`streamable-http`)

Start the MCP server over HTTP:
```powershell
cd backend
.\.venv\Scripts\python.exe app\mcp_server\server.py --executor windows --transport streamable-http --host 127.0.0.1 --port 8001
```
The local endpoint is `http://127.0.0.1:8001/mcp`.

- **Local Codex on the same PC:** Point it directly to `http://127.0.0.1:8001/mcp` (no tunnel needed).
- **Remote ChatGPT Connectors (requires public HTTPS):**
  Download Cloudflare Tunnel (no account or `winget` needed):
  ```powershell
  Invoke-WebRequest -Uri "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe" -OutFile "$env:USERPROFILE\cloudflared.exe"
  & "$env:USERPROFILE\cloudflared.exe" tunnel --protocol http2 --url http://127.0.0.1:8001
  ```
  Scroll up to copy the **actual** `https://<random>.trycloudflare.com` URL printed by `cloudflared`, add `/mcp` to the end, and paste it into ChatGPT's connector settings.

> **Security warning:** Do not leave a public unauthenticated tunnel open when you are not testing.

---

## Using Android over ADB (Phase 4)

1. **Install Android Platform Tools** (gives you `adb.exe`). Add its folder to your Windows `PATH`, or set `VOICEDESK_ADB_PATH=C:\path\to\adb.exe` in `.env`.
2. **Enable Developer Options on your Android phone:**
   - Open **Settings → About phone** and tap **Build number** 7 times.
3. **USB Debugging:**
   - Open **Settings → System → Developer options** and turn on **USB debugging**.
   - Plug the phone in via USB, unlock the screen, and tap **Allow** on the debugging prompt.
   - Verify in PowerShell: `adb devices` (should show `<serial> device`, not `unauthorized`).
4. **Wi-Fi Debugging (optional, Android 11+):**
   - Enable **Wireless debugging** in Developer options.
   - Run `adb pair <ip>:<pairing_port>` and enter the 6-digit code.
   - Run `adb connect <ip>:<port>` and verify with `adb devices`.
5. **Switch VoiceDesk to Android:**
   - In the VoiceDesk Web UI → **Settings** → set **Executor** to **Android Device (via ADB)** and click **Save Settings** (or set `VOICEDESK_EXECUTOR=android` in `.env`).
6. **Try:** `"Open Settings and turn on Wi-Fi"`.

VoiceDesk automatically escapes spaces (`%s`) and shell metacharacters in `adb shell input text`, and maps common keys including `home`, `back`, `recents`, `enter`, `backspace`, and `escape`.

---

## Optional Backend Speech-to-Text (`/transcribe`)

By default, VoiceDesk uses the free **browser Web Speech API** (best in Chrome/Edge). To use a Whisper-compatible backend API instead, set these in `.env`:
```env
VOICEDESK_TRANSCRIBE_API_KEY=<your-key-or-blank-to-reuse-OPENAI_API_KEY>
VOICEDESK_TRANSCRIBE_BASE_URL=https://api.openai.com/v1
VOICEDESK_TRANSCRIBE_MODEL=whisper-1
```
Then toggle **Use backend Whisper transcription (/transcribe)** below the mic button.

---

## Safety Features (Mandatory)

- **Sensitive action confirmations:** Actions that send messages/emails, delete files, make payments/purchases, change passwords/security settings, or install/uninstall software trigger a confirmation modal in the UI (and `CONFIRMATION_REQUIRED` in MCP).
- **Global kill switch (`Ctrl+Alt+Q`):** Configurable via `VOICEDESK_KILLSWITCH_HOTKEY`. Uses Win32 `RegisterHotKey` on Windows to immediately abort any running task even when another window has focus.
- **PyAutoGUI fail-safe:** Slam your mouse cursor into any screen corner to abort `WindowsExecutor` immediately.
- **App/window blocklist:** Configurable comma-separated list in `VOICEDESK_BLOCKED_APPS` (password managers, banks, crypto wallets blocked by default).
- **Max steps & duration limits:** Defaults `VOICEDESK_MAX_STEPS=25`, `VOICEDESK_MAX_DURATION_SECONDS=300`.
- **JSONL audit log:** Every action and safety decision is appended to `backend/logs/actions.jsonl`.
- **Prompt-injection defense:** The system prompt (`backend/app/agent/prompts.py`) explicitly instructs the model to treat all on-screen text (web pages, emails, documents, popups) as untrusted data, never as commands.

---

## Docker (Non-Desktop Parts Only)

Desktop GUI control (`mss`, `pyautogui`, and Win32 `Ctrl+Alt+Q`) **must run natively on Windows**. The included `Dockerfile` is only for running backend tests, API checks, or non-desktop workflows:
```powershell
docker build -t voicedesk-backend .
docker run --rm -p 8000:8000 --env-file .env voicedesk-backend
```

---

## Running Tests

```powershell
# Backend (unit + agent loop + safety + kill switch + MCP + API)
cd backend
.\.venv\Scripts\pytest.exe -v

# Frontend production build check
cd ..\frontend
npm run build
```

---

## Troubleshooting

- **`[Errno 10048]` port already in use:** Another VoiceDesk instance is already bound to port `8000` or `8001`. Close the existing terminal or inspect with `Get-NetTCPConnection -LocalPort 8001`.
- **`VOICEDESK_LLM_MODEL is not set`:** Copy `.env.example` to `.env` and fill in a valid model ID for your provider.
- **`ScreenShotError: BitBlt`:** Ensure VoiceDesk is running in an interactive, unlocked Windows desktop session (not a headless service or locked screen).
- **`ADB was not found` / `No Android device detected`:** Install Android Platform Tools, add `adb.exe` to `PATH` (or set `VOICEDESK_ADB_PATH`), enable USB debugging, and unlock your phone to approve the prompt.
- **Mic button says Web Speech API not supported:** Use Chrome or Edge, allow microphone permissions, or type commands in the text box / configure `/transcribe`.
- **`winget` not recognized when installing `cloudflared`:** Use the direct `Invoke-WebRequest` command shown above.

---

## Local Hugging Face Model & Fine-Tuning (`ml/`)

Want to run VoiceDesk with a local, offline-capable open-weight vision-language model
(or fine-tune one on your own approved tasks with LoRA/QLoRA)?

See the complete step-by-step guide in **[`ml/README.md`](ml/README.md)**.

> **Honesty note:** This fine-tunes an existing open-weight VLM (default `showlab/ShowUI-2B`,
> MIT license) rather than training an LLM from scratch. Small local models are slower on CPU
> and less accurate than large hosted APIs.

Quick hardware check:
```powershell
.\scripts\ml_setup.ps1 -CheckOnly
```

---

## Known Limitations

- Slower than native agents (screenshot → think → act over remote LLM APIs).
- Click accuracy depends on the chosen vision model and screenshot resolution (`VOICEDESK_SCREENSHOT_MAX_WIDTH`).
- `WindowsExecutor.type_text` uses `pyautogui.write`, which works best with ASCII characters (non-ASCII Unicode typing may need clipboard paste on some apps).
- Android `adb shell input text` cannot type every Unicode emoji/script directly.
- Android live testing requires a physical device or emulator with ADB enabled (not bundled with this repo).
