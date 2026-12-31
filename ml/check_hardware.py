"""Inspect local hardware (OS, RAM, GPU, VRAM, CUDA, disk) and recommend a local VLM setup.

Run with:
    python ml/check_hardware.py
"""

from __future__ import annotations

import ctypes
import os
import platform
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class HardwareReport:
    os_name: str
    os_release: str
    python_version: str
    cpu_cores: int
    ram_gb: float
    free_disk_gb: float
    gpu_name: str
    vram_gb: float
    cuda_available: bool
    cuda_version: str


def _get_ram_gb() -> float:
    """Return total physical RAM in GB without requiring psutil."""
    try:
        if sys.platform == "win32":
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return round(stat.ullTotalPhys / (1024 ** 3), 1)
        elif hasattr(os, "sysconf"):
            pages = os.sysconf("SC_PHYS_PAGES")
            page_size = os.sysconf("SC_PAGE_SIZE")
            return round((pages * page_size) / (1024 ** 3), 1)
    except Exception:
        pass
    return 0.0


def _get_gpu_via_torch() -> tuple[str, float, bool, str] | None:
    try:
        import torch  # type: ignore

        if torch.cuda.is_available():
            props = torch.cuda.get_device_properties(0)
            vram = round(props.total_memory / (1024 ** 3), 1)
            cuda_ver = str(getattr(torch.version, "cuda", "") or "unknown")
            return props.name, vram, True, cuda_ver
        return "", 0.0, False, ""
    except Exception:
        return None


def _get_gpu_via_nvidia_smi() -> tuple[str, float, bool, str] | None:
    nvidia_smi = shutil.which("nvidia-smi")
    if not nvidia_smi:
        return None
    try:
        proc = subprocess.run(
            [nvidia_smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        first_line = proc.stdout.strip().splitlines()[0]
        parts = [p.strip() for p in first_line.split(",")]
        name = parts[0]
        vram_mb = float(parts[1]) if len(parts) > 1 else 0.0
        # Check CUDA version line from standard `nvidia-smi` header
        cuda_ver = "driver-detected"
        hdr = subprocess.run([nvidia_smi], capture_output=True, text=True, timeout=10, check=False)
        for token in (hdr.stdout or "").split():
            if token == "Version:":
                continue
        if "CUDA Version:" in (hdr.stdout or ""):
            after = hdr.stdout.split("CUDA Version:", 1)[1].strip()
            cuda_ver = after.split()[0]
        return name, round(vram_mb / 1024.0, 1), True, cuda_ver
    except Exception:
        return None


def collect_hardware_report(target_dir: Path | None = None) -> HardwareReport:
    """Gather OS, RAM, disk, GPU, VRAM, and CUDA facts safely."""
    disk_path = target_dir or Path(__file__).resolve().parents[1]
    usage = shutil.disk_usage(disk_path)
    free_disk_gb = round(usage.free / (1024 ** 3), 1)

    gpu_info = _get_gpu_via_torch()
    if gpu_info is None or not gpu_info[2]:
        smi_info = _get_gpu_via_nvidia_smi()
        if smi_info is not None:
            gpu_info = smi_info
    if gpu_info is None:
        gpu_info = ("None detected", 0.0, False, "")

    gpu_name, vram_gb, cuda_available, cuda_version = gpu_info
    if not gpu_name:
        gpu_name = "None detected"

    return HardwareReport(
        os_name=platform.system(),
        os_release=platform.release(),
        python_version=platform.python_version(),
        cpu_cores=os.cpu_count() or 1,
        ram_gb=_get_ram_gb(),
        free_disk_gb=free_disk_gb,
        gpu_name=gpu_name,
        vram_gb=vram_gb,
        cuda_available=cuda_available,
        cuda_version=cuda_version,
    )


def recommend(report: HardwareReport) -> dict[str, Any]:
    """Recommend model size, quantization, and training target for this machine."""
    if not report.cuda_available or report.vram_gb < 6.0:
        return {
            "tier": "no_suitable_gpu",
            "local_inference": "CPU only (very slow — 2B-3B model in 4-bit/fp16 is feasible only for testing)",
            "training_target": "Use Google Colab (free T4 15GB VRAM) or Kaggle (T4 x2 / P100) with ml/notebooks/finetune_colab.ipynb",
            "recommended_size": "2B–3B parameters (for Colab/Kaggle QLoRA or lightweight local tests)",
            "quantization": "4bit (on Colab/Kaggle GPU) or none/cpu fallback",
            "can_train_locally": False,
        }
    if report.vram_gb < 10.0:
        return {
            "tier": "entry_gpu_6_10gb",
            "local_inference": "2B–4B VLM in 4-bit (QLoRA/NF4)",
            "training_target": "Local QLoRA possible for 2B–4B with batch_size=1 & gradient checkpointing (or faster on Colab T4)",
            "recommended_size": "2B–4B parameters",
            "quantization": "4bit",
            "can_train_locally": True,
        }
    if report.vram_gb < 18.0:
        return {
            "tier": "mid_gpu_10_18gb",
            "local_inference": "3B–7B VLM in 4-bit (comfortable) or 2B–3B in 8-bit/16-bit",
            "training_target": "Local QLoRA (4-bit) works well for 3B–7B with gradient checkpointing",
            "recommended_size": "3B–7B parameters",
            "quantization": "4bit",
            "can_train_locally": True,
        }
    if report.vram_gb < 32.0:
        return {
            "tier": "high_gpu_18_32gb",
            "local_inference": "7B–8B VLM in 8-bit or bf16, or larger models in 4-bit",
            "training_target": "Local QLoRA/LoRA works smoothly for 7B–8B models",
            "recommended_size": "7B–8B parameters",
            "quantization": "4bit (training) / 8bit or none (inference)",
            "can_train_locally": True,
        }
    return {
        "tier": "workstation_gpu_32gb_plus",
        "local_inference": "7B–32B VLM in 16-bit (bf16) or 4-bit/8-bit",
        "training_target": "Local LoRA in bf16 or QLoRA for larger VLMs",
        "recommended_size": "7B–32B parameters",
        "quantization": "none (bf16) or 4bit",
        "can_train_locally": True,
    }


def main() -> None:
    report = collect_hardware_report()
    rec = recommend(report)

    print("=== VoiceDesk ML Hardware Check ===")
    print(f"OS:            {report.os_name} {report.os_release}")
    print(f"Python:        {report.python_version}")
    print(f"CPU cores:     {report.cpu_cores}")
    print(f"System RAM:    {report.ram_gb} GB")
    print(f"Free disk:     {report.free_disk_gb} GB")
    print(f"GPU:           {report.gpu_name}")
    print(f"VRAM:          {report.vram_gb} GB")
    print(f"CUDA ready:    {report.cuda_available}" + (f" (CUDA {report.cuda_version})" if report.cuda_version else ""))
    print()
    print("=== Recommendation ===")
    print(f"Tier:             {rec['tier']}")
    print(f"Model size:       {rec['recommended_size']}")
    print(f"Precision/Quant:  {rec['quantization']}")
    print(f"Local inference:  {rec['local_inference']}")
    print(f"Training target:  {rec['training_target']}")

    if report.free_disk_gb < 25.0:
        print()
        print("WARNING: Less than 25 GB free disk space. Model downloads + checkpoints typically need 25-50 GB.")
    if not rec["can_train_locally"]:
        print()
        print("NOTE: No suitable CUDA GPU detected for local fine-tuning.")
        print("      Use ml/notebooks/finetune_colab.ipynb on Google Colab or Kaggle instead.")


if __name__ == "__main__":
    main()
