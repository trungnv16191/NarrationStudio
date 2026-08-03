from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import urllib.parse
import os
from pathlib import Path
from typing import Any

ROOT = Path(os.environ.get("LTV_ROOT", Path(__file__).resolve().parents[2])).resolve()
FFMPEG = ROOT / "ffmpeg" / "ffmpeg.exe"
_bundled_probe = ROOT / "ffmpeg" / "ffprobe.exe"
FFPROBE = str(_bundled_probe) if _bundled_probe.is_file() else (shutil.which("ffprobe") or "ffprobe")
PROCESSED = ROOT / "data" / "autosound" / "processed"


def probe_duration(path: Path) -> float:
    run = subprocess.run([str(FFPROBE), "-v", "error", "-show_entries", "format=duration",
                          "-of", "json", str(path)], capture_output=True, text=True, timeout=30)
    if run.returncode:
        raise RuntimeError("FFprobe could not read the selected SFX")
    return max(0.0, float(json.loads(run.stdout)["format"]["duration"]))


def _profile(cue: dict[str, Any]) -> dict[str, Any]:
    text = (str(cue.get("title", "")) + " " + str(cue.get("query", ""))).lower()
    impulse = ("arrow", "gun", "shot", "impact", "door", "slam", "whoosh", "hit", "explosion", "blast")
    ambience = ("rain", "wind", "forest", "ocean", "crowd", "battle ambience", "room tone", "fire")
    environmental = ("thunder", "gallop", "horse", "footstep", "march", "cheer")
    if any(x in text for x in impulse):
        return {"name": "Impulse", "target": 2.2, "maximum": 3.5, "fade_in": 0.04, "fade_out": 0.65, "level": -2}
    if any(x in text for x in ambience):
        return {"name": "Ambience", "target": 10.0, "maximum": 16.0, "fade_in": 0.5, "fade_out": 1.5, "level": -6}
    if any(x in text for x in environmental):
        return {"name": "Environment", "target": 6.0, "maximum": 9.0, "fade_in": 0.15, "fade_out": 1.2, "level": -3}
    return {"name": "General", "target": 4.0, "maximum": 7.0, "fade_in": 0.1, "fade_out": 1.0, "level": 0}


def _initial_silence_end(path: Path) -> float:
    run = subprocess.run([str(FFMPEG), "-hide_banner", "-i", str(path), "-af",
                          "silencedetect=noise=-42dB:d=0.25", "-f", "null", "NUL"],
                         capture_output=True, text=True, timeout=90)
    match = re.search(r"silence_end:\s*([0-9.]+)", run.stderr)
    return max(0.0, float(match.group(1)) - 0.08) if match else 0.0


def process_sfx(cue: dict[str, Any], project_key: str) -> dict[str, Any]:
    asset = dict(cue.get("asset") or {})
    source = Path(asset.get("original_path") or asset.get("local_path") or "")
    if not source.is_file():
        raise ValueError("Download or import the SFX before processing it")
    original_duration = probe_duration(source)
    profile = _profile(cue)
    requested = float(cue.get("duration") or profile["target"])
    used = min(original_duration, profile["maximum"], max(0.45, requested))
    start = min(_initial_silence_end(source), max(0.0, original_duration - used))
    fade_in = min(profile["fade_in"], used * 0.15)
    fade_out = min(profile["fade_out"], used * 0.35)
    digest = hashlib.sha256((str(source.resolve()) + str(source.stat().st_mtime_ns) + str(used) + str(start)).encode()).hexdigest()[:10]
    folder = PROCESSED / re.sub(r"[^a-zA-Z0-9_-]+", "_", str(project_key or "draft"))
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{cue.get('id','sfx')}_{digest}.wav"
    filters = ["highpass=f=80", "equalizer=f=2500:t=q:w=1.2:g=-3",
               "loudnorm=I=-24:LRA=7:TP=-3", f"afade=t=in:st=0:d={fade_in:.3f}",
               f"afade=t=out:st={max(0.0, used-fade_out):.3f}:d={fade_out:.3f}"]
    run = subprocess.run([str(FFMPEG), "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.3f}",
                          "-t", f"{used:.3f}", "-i", str(source), "-af", ",".join(filters),
                          "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(target)],
                         capture_output=True, text=True, timeout=120)
    if run.returncode or not target.is_file():
        raise RuntimeError("Smart SFX processing failed: " + run.stderr[-300:])
    asset.update({"original_path": str(source), "local_path": str(target),
                  "preview_url": "/file?path=" + urllib.parse.quote(str(target)),
                  "original_duration": round(original_duration, 2), "used_duration": round(probe_duration(target), 2),
                  "trim_start": round(start, 2), "fade_in": round(fade_in, 2), "fade_out": round(fade_out, 2),
                  "sfx_profile": profile["name"], "voice_safe": True, "processed": True})
    cue["duration"] = round(asset["used_duration"], 2)
    # Files are already normalized to -24 LUFS above. Applying the old -23 to
    # -28 dB attenuation a second time made SFX effectively inaudible. Keep a
    # deterministic voice-safe base level; the UI intensity control adds a
    # small, non-cumulative offset to this value.
    cue["sfx_base_volume_db"] = profile["level"]
    cue["volume_db"] = profile["level"]
    cue["asset"] = asset
    return cue


def process_plan_sfx(plan: dict[str, Any], project_key: str) -> dict[str, Any]:
    for cue in plan.get("cues", []):
        if cue.get("kind") == "sfx" and cue.get("status", "keep") == "keep" and cue.get("asset"):
            process_sfx(cue, project_key)
    return plan
