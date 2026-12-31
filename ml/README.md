# VoiceDesk Local Hugging Face Model & Fine-Tuning Guide

> **Honesty note:** This pipeline **fine-tunes an existing open-weight vision-language model**
> using LoRA/QLoRA — it does **not** train an LLM from scratch. A small local model (2B–7B)
> will generally be less accurate than large hosted models (like Claude or GPT), and CPU-only
> inference is noticeably slow.

> **Privacy warning:** Screenshots captured during task recording can contain private info
> (emails, notifications, open tabs, API keys, chats). All raw recordings stay strictly local
> and are never uploaded anywhere. Always run `ml/data/redact.py` (automatic in `collect.py`)
> and **manually review** your dataset before sharing a dataset or trained adapter.

---

## 1. Check Your Hardware

```powershell
cd c:\Users\yuva\Desktop\SkyDive\voicedesk
.\scripts\ml_setup.ps1 -CheckOnly
```

On this project's machine (`Windows 10`, `4 CPU cores`, `7.9 GB RAM`, **no CUDA GPU**),
local fine-tuning is **not** practical. Use **Google Colab (free T4 15 GB VRAM)** or
**Kaggle (T4 x2)** with [`notebooks/finetune_colab.ipynb`](notebooks/finetune_colab.ipynb),
then bring the trained adapter back to Windows.

### Verified Hugging Face Model Candidates

| Model ID | Params | License | ~VRAM (4-bit) | Native Click Coords |
| :--- | :---: | :---: | :---: | :--- |
| **`showlab/ShowUI-2B`** *(default)* | ~2B | **MIT** | ~2.5–4 GB | Yes |
| `OS-Copilot/OS-Atlas-Base-4B` | ~4B | Apache 2.0 | ~4–5 GB | Yes (`0–1000` normalized) |
| `ByteDance-Seed/UI-TARS-1.5-7B` | ~7B | Apache 2.0 | ~6–8 GB | Yes |
| `Hcompany/Holo1.5-7B` | ~7B | Apache 2.0 | ~6–8 GB | Yes (`Click(x, y)`) |

*(To run offline after downloading once, set `HF_HUB_OFFLINE=1` in your environment.)*

---

## 2. Optional: Install Local ML Dependencies

ML packages live in `ml/requirements-ml.txt` so `backend/requirements.txt` stays small:

```powershell
.\scripts\ml_setup.ps1
```

*(Downloads ~2–4 GB including PyTorch/transformers. On an NVIDIA GPU PC, install a CUDA-enabled
PyTorch build first from https://pytorch.org/get-started/locally/.)*

---

## 3. Use the Local Model Before Fine-Tuning

Edit `.env`:
```env
VOICEDESK_LLM_PROVIDER=local_hf
VOICEDESK_LOCAL_MODEL_ID=showlab/ShowUI-2B
VOICEDESK_LOCAL_ADAPTER_PATH=
VOICEDESK_LOCAL_QUANT=none     # use 4bit on CUDA GPU; none on CPU
VOICEDESK_LOCAL_DEVICE=cpu     # use auto or cuda on GPU
VOICEDESK_LOCAL_MAX_NEW_TOKENS=256
```

Restart VoiceDesk (`.\scripts\run.ps1`). The model loads lazily once on the first task,
stays cached in memory, and logs load time and per-step latency. All actions still pass
through VoiceDesk's safety policy, blocklist, confirmations, and `Ctrl+Alt+Q` kill switch.

---

## 4. Collect Training Data from Your Own Usage (Opt-In)

Recording is **OFF by default**. To turn it on, set in `.env`:
```env
VOICEDESK_RECORD_TRAINING_DATA=true
VOICEDESK_RECORD_DIR=ml/data/raw
```

Run normal tasks (using OpenAI, Claude, or local). Then:
```powershell
# 1. Inspect recorded runs
backend\.venv\Scripts\python.exe ml\data\review.py list

# 2. Mark good runs (only "completed" + "good" runs are exported!)
backend\.venv\Scripts\python.exe ml\data\review.py mark <task_id> good
backend\.venv\Scripts\python.exe ml\data\review.py mark <bad_task_id> bad

# 3. Export redacted train/val JSONL (split by task, never by step)
backend\.venv\Scripts\python.exe ml\data\collect.py --raw-dir ml\data\raw --out-dir ml\data\processed

# Optionally blur/mask sensitive screen regions (e.g. taskbar or top bar):
# --redact-region "0,0.92,1,1" --redact-mode blur

# 4. Validate images, coordinates, schema & split leakage
backend\.venv\Scripts\python.exe ml\data\validate.py --dataset-dir ml\data\processed
```

See [`data/schema.md`](data/schema.md) for the exact TRL vision-SFT format and optional
public Apache-2.0 datasets (`showlab/ShowUI-desktop-8K`, `OS-Copilot/OS-Atlas-data`,
`showlab/ShowUI-web`).

---

## 5. Fine-Tune with LoRA / QLoRA

### Option A — Google Colab / Kaggle (Recommended if no local GPU)
1. Open [`notebooks/finetune_colab.ipynb`](notebooks/finetune_colab.ipynb) in Colab (`T4 GPU`) or Kaggle (`GPU T4 x2`).
2. Upload your `ml/` folder (with `ml/data/processed`).
3. Run cells 1 → 9. Start with `ml/configs/train_smoke.yaml` (3 steps) to confirm everything works in minutes, then switch to `ml/configs/train_lora.yaml`.
4. Download `<run-name>_adapter.zip` (or grab it from Google Drive) and unzip into `voicedesk/ml/outputs/<run-name>/`.

### Option B — Local GPU
```powershell
# Quick smoke test (3 steps)
.\scripts\ml_train.ps1 -Config ml\configs\train_smoke.yaml

# Full training run
.\scripts\ml_train.ps1 -Config ml\configs\train_lora.yaml
```

Final adapter + `metadata.json` + auto-filled `MODEL_CARD.md` + `metrics.csv` are saved under
`ml/outputs/<run-name>/`.

*(Optional)* Merge adapter into base weights for slightly faster inference (needs ~4–16 GB extra disk):
```powershell
backend\.venv\Scripts\python.exe ml\train\merge_adapter.py --base-model showlab/ShowUI-2B --adapter ml\outputs\<run-name>\adapter --out ml\outputs\<run-name>\merged
```

---

## 6. Evaluate Base vs Fine-Tuned

```powershell
# Offline validation set comparison (valid-output rate, action accuracy, click accuracy)
.\scripts\ml_eval.ps1

# Optional 10-task live sandbox benchmark against running VoiceDesk backend
backend\.venv\Scripts\python.exe ml\eval\live_benchmark.py --provider local_hf --model showlab/ShowUI-2B
```

---

## 7. Plug Your Adapter into VoiceDesk

Edit `.env` and restart `.\scripts\run.ps1`:
```env
VOICEDESK_LLM_PROVIDER=local_hf
VOICEDESK_LOCAL_MODEL_ID=showlab/ShowUI-2B
VOICEDESK_LOCAL_ADAPTER_PATH=ml/outputs/<run-name>/adapter
```

---

## 8. Realistic Expectations

- **Data needed:** Start with **200–500 clean, diverse examples** to see measurable improvements on your own common apps/workflows; **1,000+** gives much steadier click accuracy.
- **Estimated QLoRA training time (3 epochs, ~500 examples, 2B model):**
  - Free Colab **T4 (15 GB):** ~15–30 minutes
  - **RTX 3090 / 4090 (24 GB):** ~5–12 minutes
  - **CPU only:** Not recommended (hours to days)
- **Disk & VRAM:**
  - Base model cache: ~4–5 GB (2B) / ~14–16 GB (7B)
  - Checkpoints + adapter: ~2–8 GB extra (adapters themselves are small: ~50–250 MB)
  - 4-bit QLoRA training VRAM: ~6–8 GB (2B) / ~12–16 GB (7B)

---

## 9. Licensing

- **`showlab/ShowUI-2B`:** MIT License (allows personal & commercial use and redistribution with notice).
- **`OS-Copilot/OS-Atlas-Base-4B` / `UI-TARS-1.5-7B` / `Holo1.5-7B`:** Apache-2.0.
- **Public datasets listed in `data/schema.md`:** Apache-2.0 (verify the dataset card before mixing in anything else — some aggregated sets like `wave-ui` contain mixed AGPL/custom subsets!).
- **Your trained adapter:** Derived from the base model + your training data. If you share an adapter publicly, preserve upstream license notices and make sure zero private screenshots/data influenced or are bundled with it.

---

## 10. Troubleshooting

- **CUDA Out of Memory (OOM):** In `ml/configs/train_lora.yaml`, lower `max_image_width` (`640`), `max_image_height` (`360`), `max_seq_length` (`512`), `lora_r` (`8`), keep `per_device_train_batch_size: 1`, `use_4bit: true`, and `gradient_checkpointing: true`.
- **`bitsandbytes` error on CPU:** Set `VOICEDESK_LOCAL_QUANT=none` and `VOICEDESK_LOCAL_DEVICE=cpu`.
- **Offline mode fails:** Run once while online to cache the model from Hugging Face Hub, then set `HF_HUB_OFFLINE=1`.
- **Malformed JSON outputs:** The parser supports JSON, ShowUI dicts, `Click(x,y)`, and UI-TARS syntax, and automatically retries once before failing safely.
