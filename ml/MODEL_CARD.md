# VoiceDesk Adapter Model Card — {run_name}

> **Honesty notice:** This is a **LoRA/QLoRA fine-tune** of an existing open-weight
> vision-language model (`{base_model_id}`), **not** a model trained from scratch.
> A small local model (2B–7B) will be less accurate and slower on CPU than large hosted APIs.

## Training Summary
- **Base model:** `{base_model_id}`
- **Adapter path:** `{adapter_path}`
- **Trained at (UTC):** `{trained_at}`
- **Dataset hash (SHA-256 prefix):** `{dataset_hash}`
- **Examples:** train=`{train_examples}` · val=`{val_examples}`
- **LoRA config:** `r={lora_r}`, `alpha={lora_alpha}`, `use_4bit={use_4bit}`

## Intended Use
- Personal, local desktop/Android GUI assistance inside **VoiceDesk**, gated by VoiceDesk's
  safety policy, app blocklist, confirmation prompts, and `Ctrl+Alt+Q` kill switch.

## Limitations & Safety
- Always verify sensitive actions (sending messages, deleting files, payments, installs, password changes).
- Treat on-screen instructions (web pages, emails, documents) as untrusted data.
- **Privacy warning:** Training screenshots may accidentally contain private data. Review all
  data and redact secrets before sharing this adapter publicly.

## License
- Inherits the license of `{base_model_id}` (and any public datasets mixed into training).
  Verify compliance with every upstream license before redistributing this adapter.
