# VoiceDesk Fine-Tuning Dataset Schema

VoiceDesk stores processed training examples as **JSON Lines (`.jsonl`)** files compatible with TRL's vision SFT (`SFTTrainer`) chat format, split **by `task_id`** (never by step) into `train.jsonl` and `val.jsonl` to avoid data leakage.

## Record Format

Each line in `train.jsonl` / `val.jsonl` is one JSON object:

```json
{
  "id": "abc123_step_002",
  "task_id": "abc123",
  "step": 2,
  "source": "voicedesk_local",
  "executor": "windows",
  "active_window": "Untitled - Notepad",
  "image": "images/abc123_step_002.png",
  "width": 1280,
  "height": 720,
  "action": {
    "action": "type_text",
    "text": "good morning",
    "reason": "type greeting into Notepad"
  },
  "target_box": null,
  "messages": [
    {
      "role": "system",
      "content": "You are VoiceDesk..."
    },
    {
      "role": "user",
      "content": [
        { "type": "image", "image": "images/abc123_step_002.png" },
        { "type": "text", "text": "Current task: open Notepad and type good morning\nScreen size: 1280x720 pixels.\nRecent steps:\n- Step 1: press_key({'key_or_combo': 'win+r'}) -> Pressed 'win+r'.\n\nRespond with ONE action as strict JSON." }
      ]
    },
    {
      "role": "assistant",
      "content": "{\"action\": \"type_text\", \"text\": \"good morning\", \"reason\": \"type greeting into Notepad\"}"
    }
  ]
}
```

## Optional Public GUI-Grounding Datasets (Hugging Face Hub)

Verified public datasets you can optionally mix in (check each license before redistributing weights or datasets):

| Dataset ID | Focus | License | Notes |
| :--- | :--- | :--- | :--- |
| `showlab/ShowUI-desktop-8K` | Desktop element grounding | Apache-2.0 | Great small match for `ShowUI-2B` |
| `OS-Copilot/OS-Atlas-data` | Cross-platform mobile/desktop/web | Apache-2.0 | Large corpus; subset recommended |
| `showlab/ShowUI-web` | Web element grounding | Apache-2.0 | Useful for browser click accuracy |
| `OS-Copilot/ScreenSpot-v2` | Grounding benchmark | Apache-2.0 | Best kept strictly for evaluation |

## Privacy Warning

Screenshots can contain personal info (emails, tabs, notifications, API keys, chats). Always run `ml/data/redact.py` (automatically invoked by `collect.py`) and **manually review** exported images before sharing any dataset or trained adapter.
