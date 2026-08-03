from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(os.environ.get("LTV_ROOT", Path(__file__).resolve().parents[2])).resolve()
SOURCE = ROOT / "data" / "autosound" / "cache" / "ltv-source"
RUNTIME = ROOT / "runtimes" / "python311"
DEPENDENCIES = ROOT / "data" / "engine-deps"

sys.path.insert(0, str(SOURCE))
os.environ.update({
    "HF_HOME": str(ROOT / "data" / "models" / "hf-cache"),
    "HUGGINGFACE_HUB_CACHE": str(ROOT / "data" / "models" / "hf-cache"),
    "TRANSFORMERS_CACHE": str(ROOT / "data" / "models" / "hf-cache"),
    "TORCH_HOME": str(ROOT / "data" / "models" / "torch-cache"),
    "TMP": str(ROOT / "data" / "autosound" / "cache" / "temp"),
    "TEMP": str(ROOT / "data" / "autosound" / "cache" / "temp"),
})

from app.tts.python_runtime_manager import PythonRuntimeManager
from app.tts.qwen_manager import QwenManager
from app.tts.omnivoice_manager import OmniVoiceManager


def progress(current: int, total: int, message: str) -> None:
    percent = round(current / total * 100) if total else 0
    print(f"[{percent:3d}%] {message}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("engine", choices=("qwen", "omnivoice"))
    args = parser.parse_args()
    runtime = PythonRuntimeManager(runtime_dir=RUNTIME, timeout_seconds=3600)
    if args.engine == "qwen":
        manager = QwenManager(
            install_dir=ROOT / "data" / "models" / "qwen",
            python_runtime=runtime,
            dependencies_root=DEPENDENCIES,
            timeout_seconds=3600,
        )
    else:
        manager = OmniVoiceManager(
            install_dir=ROOT / "data" / "models" / "omnivoice",
            python_runtime=runtime,
            dependencies_root=DEPENDENCIES,
            timeout_seconds=3600,
        )
    path = manager.install(device="auto", progress_callback=progress)
    print(f"INSTALLED {args.engine}: {path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
