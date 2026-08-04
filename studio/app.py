from __future__ import annotations

import json
import mimetypes
import os
import re
import sqlite3
import subprocess
import threading
import urllib.parse
import webbrowser
import wave
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
import sys
import time

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from core import ROOT, analyze, db, download_asset, export_project, find_candidates, import_manual_asset, render_markup
from ai_director import (analyze_narration_directions, analyze_narration_directions_local, analyze_with_ai, list_models,
                         match_cast_with_ai, test_model_compatibility)
from providers import source_status
from smart_sfx import process_plan_sfx, process_sfx
from ltv_client import client as ltv
from multi_engine import MultiEngineOrchestrator

WEB_DIR = APP_DIR / "web"
HOST, PORT = "127.0.0.1", 8776
NARRATION_ONLY = os.environ.get("AUTOSOUND_NARRATION_ONLY", "1").strip().lower() not in {"0", "false", "no"}
ACTIVE_JOB = ROOT / "data" / "autosound" / "active_job.json"
AUTOSOUND_SETTINGS = ROOT / "data" / "autosound" / "settings.json"
BROWSER_PROFILE = ROOT / "data" / "autosound" / "browser-profile"
BROWSER_CACHE = ROOT / "data" / "autosound" / "browser-cache"
SOURCE_URLS = {
    "pixabay": "https://pixabay.com/sound-effects/",
    "mixkit": "https://mixkit.co/free-sound-effects/",
    "zapsplat": "https://www.zapsplat.com/login/",
    "youtube_audio_library": "https://www.youtube.com/audiolibrary",
}

VOICE_GALLERY_DB = ROOT / "data" / "voice-gallery" / "voice-gallery.sqlite3"
LTV_JOBS_DB = ROOT / "data" / "appdata" / "local" / "LocalText2Voice" / "server" / "local_server_jobs.sqlite3"
MULTI = MultiEngineOrchestrator(ROOT, ltv)


def _safe_chatterbox_voices(voices: list[dict]) -> list[dict]:
    """Only expose reference clips long enough for Chatterbox conditioning."""
    paths: dict[str, str] = {}
    if VOICE_GALLERY_DB.is_file():
        with sqlite3.connect(VOICE_GALLERY_DB) as conn:
            for row in conn.execute("SELECT id, ref_audio_path, installed_path, preview_path FROM voice_gallery_voices WHERE engine='chatterbox'"):
                paths[str(row[0])] = str(row[1] or row[2] or row[3] or "")
    safe = []
    for raw in voices:
        voice = dict(raw)
        path = Path(paths.get(str(voice.get("id")), ""))
        seconds = 0.0
        try:
            with wave.open(str(path), "rb") as wav:
                seconds = wav.getnframes() / float(wav.getframerate())
        except Exception:
            pass
        voice["reference_seconds"] = round(seconds, 2)
        voice["chatterbox_compatible"] = seconds > 5.0
        if voice["chatterbox_compatible"]:
            safe.append(voice)
    return safe


def _configured_chatterbox_voice() -> dict | None:
    """Expose the active Chatterbox reference as a first-class Studio profile."""
    chatterbox = dict(ltv.settings().get("chatterbox") or {})
    raw_path = str(chatterbox.get("reference_audio_path") or "").strip()
    if not raw_path:
        return None
    path = Path(raw_path)
    if not path.is_absolute():
        path = ROOT / path
    try:
        resolved = path.resolve()
    except OSError:
        return None
    if not resolved.is_file() or (ROOT.resolve() not in resolved.parents and resolved != ROOT.resolve()):
        return None
    seconds = 0.0
    try:
        with wave.open(str(resolved), "rb") as wav:
            seconds = wav.getnframes() / float(wav.getframerate())
    except Exception:
        return None
    if seconds <= 5.0:
        return None
    return {
        "id": "chatterbox_configured_reference",
        "name": "Configured Reference — " + resolved.stem.replace("_", " ").replace("-", " "),
        "engine": "chatterbox",
        "language": str(chatterbox.get("language") or "en"),
        "reference_audio_path": str(resolved),
        "preview_path": str(resolved),
        "reference_seconds": round(seconds, 2),
        "chatterbox_compatible": True,
        "profile_source": "LocalText2Voice settings",
        "exaggeration": float(chatterbox.get("exaggeration", 0.5)),
        "cfg_weight": float(chatterbox.get("cfg_weight", 0.5)),
    }


def _engine_voices(engine: str) -> list[dict]:
    voices = ltv.request("GET", "/voices", query={"engine_id": engine, "installed_only": "true"})
    if not isinstance(voices, list):
        voices = voices.get("voices", [])
    if engine != "chatterbox":
        return voices
    safe = _safe_chatterbox_voices(voices)
    configured = _configured_chatterbox_voice()
    if configured and not any(str(item.get("id")) == configured["id"] for item in safe):
        safe.insert(0, configured)
    return safe


def _repair_cast_voices(plan: dict, engine: str) -> list[str]:
    if engine != "chatterbox":
        return []
    voices = _engine_voices(engine)
    valid = {str(v.get("name")) for v in voices}
    cast = plan.get("cast") or []
    invalid = [c for c in cast if c.get("role") == "character" and str(c.get("voice_id") or "") not in valid]
    if not invalid:
        return []
    try:
        assignments = match_cast_with_ai(invalid, voices, _load_autosound_settings()).get("assignments", [])
    except Exception:
        assignments = []
    by_id = {str(a.get("character_id")): str(a.get("voice_name") or "") for a in assignments}
    used = {str(c.get("voice_id")) for c in cast if str(c.get("voice_id")) in valid}
    available = [str(v.get("name")) for v in voices if str(v.get("name")) not in used]
    changes = []
    for character in invalid:
        old = str(character.get("voice_id") or "Unassigned")
        new = by_id.get(str(character.get("id")))
        if new not in valid:
            new = available.pop(0) if available else (next(iter(valid), ""))
        if not new:
            raise ValueError("No Chatterbox reference voice longer than 5 seconds is available")
        character["voice_id"] = new
        changes.append(f"{character.get('name', 'Character')}: {old} -> {new}")
    return changes


ENGINE_CAPABILITIES = {
    "chatterbox": {"label": "Chatterbox Turbo", "voice_type": "reference", "voice_design": False,
                    "clone": True, "long_form": True, "minimum_reference_seconds": 5},
    "qwen": {"label": "Qwen3 TTS", "voice_type": "designed", "voice_design": True,
             "clone": False, "long_form": False, "minimum_reference_seconds": 0},
    "omnivoice": {"label": "OmniVoice", "voice_type": "designed", "voice_design": True,
                  "clone": False, "long_form": False, "minimum_reference_seconds": 0},
    "kokoro": {"label": "Kokoro", "voice_type": "preset", "voice_design": False,
               "clone": False, "long_form": True, "minimum_reference_seconds": 0},
    "piper": {"label": "Piper", "voice_type": "preset", "voice_design": False,
              "clone": False, "long_form": True, "minimum_reference_seconds": 0},
}


def _validate_cast(plan: dict, engine: str) -> dict:
    capabilities = ENGINE_CAPABILITIES.get(engine, {"label": engine, "voice_type": "unknown",
                                                     "voice_design": False, "long_form": False})
    voices = _engine_voices(engine)
    names = {str(v.get("name") or "") for v in voices}
    ids = {str(v.get("id") or "") for v in voices}
    valid = names | ids
    cast = plan.get("cast") or []
    errors, warnings, members = [], [], []
    narrator = next((c for c in cast if c.get("role") == "narrator"), None)
    if narrator is None:
        errors.append("Narrator is missing from the cast")
    used: dict[str, str] = {}
    for member in cast:
        name = str(member.get("name") or member.get("id") or "Character")
        voice = str(member.get("voice_id") or "").strip()
        mode = str(member.get("voice_mode") or "match")
        member_errors = []
        if mode == "design":
            if not capabilities.get("voice_design"):
                member_errors.append(f"{capabilities.get('label', engine)} does not support direct voice design")
            if not str(member.get("design_prompt") or "").strip():
                member_errors.append("Voice design prompt is empty")
        elif not voice:
            member_errors.append("No installed voice selected")
        elif voice not in valid:
            member_errors.append("Selected voice is not installed or is incompatible with this engine")
        if voice and voice in used and member.get("role") == "character":
            warnings.append(f"{name} and {used[voice]} use the same voice: {voice}")
        elif voice:
            used[voice] = name
        errors.extend(f"{name}: {message}" for message in member_errors)
        members.append({"id": member.get("id"), "name": name, "voice": voice, "mode": mode,
                        "ready": not member_errors, "issues": member_errors})
    cast_ids = {str(c.get("id")) for c in cast}
    for dialogue in plan.get("dialogues") or []:
        if str(dialogue.get("speaker_id") or "") not in cast_ids:
            errors.append(f"Dialogue {dialogue.get('id', '')}: speaker is not present in the cast")
    if not capabilities.get("long_form"):
        warnings.append(f"{capabilities.get('label', engine)} is intended for voice design/sampling; Chatterbox is recommended for final long-form generation")
    return {"ready": not errors, "engine": engine, "capabilities": capabilities,
            "installed_voice_count": len(voices), "members": members,
            "errors": errors, "warnings": warnings}


def _voice_preview(engine: str, voice_name: str) -> dict:
    candidates: list[Path] = []
    if engine == "chatterbox":
        configured = _configured_chatterbox_voice()
        if configured and voice_name in {str(configured.get("name")), str(configured.get("id"))}:
            candidates.append(Path(str(configured["reference_audio_path"])))
    if VOICE_GALLERY_DB.is_file():
        with sqlite3.connect(VOICE_GALLERY_DB) as conn:
            rows = conn.execute("""SELECT ref_audio_path,installed_path,preview_path
                                   FROM voice_gallery_voices
                                   WHERE engine=? AND (name=? OR id=?)""",
                                (engine, voice_name, voice_name)).fetchall()
        for row in rows:
            candidates.extend(Path(str(value)) for value in row if value)
    for voice in _engine_voices(engine):
        if str(voice.get("name") or voice.get("id") or "") == voice_name:
            candidates.extend(Path(str(voice.get(key))) for key in
                              ("reference_audio_path", "ref_audio_path", "installed_path", "preview_path", "audio_path") if voice.get(key))
    path = next((item.resolve() for item in candidates if item.is_file()), None)
    if path is None or (ROOT.resolve() not in path.parents and path != ROOT.resolve()):
        raise ValueError("No safe local preview is available for this voice")
    return {"ok": True, "engine": engine, "voice": voice_name, "path": str(path),
            "url": "/file?path=" + urllib.parse.quote(str(path))}


def _browser_executable() -> Path:
    candidates = [
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Microsoft/Edge/Application/msedge.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise RuntimeError("Chrome or Microsoft Edge was not found")


def _open_source_browser(source_id: str, target_url: str = "") -> dict:
    base = SOURCE_URLS.get(source_id)
    if not base:
        raise ValueError("Unknown audio source")
    base_host = urllib.parse.urlparse(base).hostname
    target = urllib.parse.urlparse(target_url)
    url = target_url if target.scheme == "https" and target.hostname == base_host else base
    BROWSER_PROFILE.mkdir(parents=True, exist_ok=True)
    BROWSER_CACHE.mkdir(parents=True, exist_ok=True)
    browser = _browser_executable()
    subprocess.Popen([str(browser), f"--user-data-dir={BROWSER_PROFILE}", "--profile-directory=Default",
                      f"--disk-cache-dir={BROWSER_CACHE}", "--no-first-run", "--no-default-browser-check", url])
    return {"ok": True, "source": source_id, "profile": str(BROWSER_PROFILE)}


def _load_autosound_settings():
    defaults = {"default_style": "Auto", "density": "Low", "license_mode": "CC0 only",
                "narration_only": NARRATION_ONLY,
                "music_auto": False, "sfx_auto": False, "review_before_download": True,
                "music_level": -8, "sfx_intensity": 35, "idle_gpu_minutes": 15,
                "auto_engine_switch": True, "generation_mode": "Quality First",
                "ai_enabled": True, "ai_base_url": "http://localhost:8317/v1",
                "ai_api_key": "", "ai_model": "gpt-5.6-sol", "ai_fallback": True,
                "freesound_token": "", "candidates_per_source": 8,
                "source_local": True, "source_freesound": True, "source_openverse": True,
                "source_pixabay": True, "source_mixkit": True, "source_zapsplat": False,
                "source_youtube_audio_library": False}
    if AUTOSOUND_SETTINGS.is_file():
        try:
            defaults.update(json.loads(AUTOSOUND_SETTINGS.read_text(encoding="utf-8")))
        except Exception:
            pass
    if NARRATION_ONLY:
        defaults.update({
            "narration_only": True,
            "music_auto": False,
            "sfx_auto": False,
            "source_local": False,
            "source_freesound": False,
            "source_openverse": False,
            "source_pixabay": False,
            "source_mixkit": False,
            "source_zapsplat": False,
            "source_youtube_audio_library": False,
        })
    return defaults


def _narration_only_plan(plan: dict) -> dict:
    """Keep script direction and casting while disabling every audio-layer cue."""
    if not NARRATION_ONLY:
        return plan
    plan["cues"] = []
    plan["production_mode"] = "narration_only"
    plan["music_enabled"] = False
    plan["sfx_enabled"] = False
    return plan


def _character_key(value: str) -> str:
    return "_".join(re.findall(r"[a-z0-9]+", value.casefold())) or "character"


def _voice_bible_rows(project_id: int = 0) -> list[dict]:
    if not project_id:
        return []
    with db() as conn:
        return [dict(row) for row in conn.execute(
            "SELECT * FROM project_cast WHERE project_id=? ORDER BY role DESC, display_name",
            (project_id,),
        )]


def _apply_voice_bible(plan: dict, default_engine: str = "chatterbox", project_id: int = 0) -> dict:
    bible = {row["character_key"]: row for row in _voice_bible_rows(project_id)}
    for member in plan.get("cast") or []:
        key = _character_key(str(member.get("name") or member.get("id") or ""))
        saved = bible.get(key)
        member.setdefault("engine_id", default_engine)
        if not saved:
            continue
        for target, source in (("engine_id", "engine_id"), ("voice_id", "voice_id"),
                               ("voice_mode", "voice_mode"), ("design_prompt", "design_prompt"),
                               ("voice_style", "voice_style")):
            if saved.get(source):
                member[target] = saved[source]
        member["project_cast_match"] = True
        member["voice_bible_match"] = True
    return plan


def _apply_cast_policy(plan: dict, default_engine: str) -> dict:
    """Use Chatterbox only for single-narrator work; dialogue uses designed cast voices."""
    cast = plan.get("cast") or []
    has_dialogue = bool(plan.get("dialogues"))
    configured = _configured_chatterbox_voice()
    if has_dialogue:
        for member in cast:
            if str(member.get("engine_id") or default_engine) == "chatterbox" or not member.get("engine_id"):
                member["engine_id"] = "qwen"
                member["voice_id"] = ""
                member["casting_policy"] = "dialogue-designed-cast"
            if str(member.get("engine_id") or default_engine) == "qwen":
                member["voice_mode"] = "design"
                member["voice_id"] = ""
                member["casting_policy"] = "dialogue-designed-cast"
    elif default_engine == "chatterbox":
        narrator = next((member for member in cast if member.get("role") == "narrator"), None)
        if narrator and configured:
            narrator["engine_id"] = "chatterbox"
            narrator["voice_mode"] = "match"
            narrator["voice_id"] = configured["name"]
            narrator["casting_policy"] = "fixed-narrator-reference"
    return plan


def _save_voice_bible(cast: list[dict], default_engine: str, project_id: int = 0) -> int:
    if not project_id:
        return 0
    saved = 0
    with db() as conn:
        for member in cast:
            name = str(member.get("name") or member.get("id") or "").strip()
            voice = str(member.get("voice_id") or "").strip()
            mode = str(member.get("voice_mode") or "match")
            design = str(member.get("design_prompt") or "").strip()
            if not name or (mode != "design" and not voice) or (mode == "design" and not design):
                continue
            conn.execute("""INSERT INTO project_cast(project_id,character_key,display_name,role,engine_id,voice_id,voice_mode,
                         design_prompt,gender,age_style,voice_style,notes,updated_at)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP)
                         ON CONFLICT(project_id,character_key) DO UPDATE SET display_name=excluded.display_name,role=excluded.role,
                         engine_id=excluded.engine_id,voice_id=excluded.voice_id,voice_mode=excluded.voice_mode,
                         design_prompt=excluded.design_prompt,gender=excluded.gender,age_style=excluded.age_style,
                         voice_style=excluded.voice_style,notes=excluded.notes,updated_at=CURRENT_TIMESTAMP""",
                         (project_id, _character_key(name), name, str(member.get("role") or "character"),
                          str(member.get("engine_id") or default_engine), voice,
                          str(member.get("voice_mode") or "match"), str(member.get("design_prompt") or ""),
                          str(member.get("gender") or "unknown"), str(member.get("age_style") or "unknown"),
                          str(member.get("voice_style") or ""), str(member.get("notes") or "")))
            saved += 1
    return saved


def _prepare_multi_cast(plan: dict, default_engine: str, project_id: int = 0) -> list[str]:
    """Fill missing per-role voices using installed voices and the configured casting AI."""
    changes = []
    members = plan.get("cast") or []
    dialogue_project = bool(plan.get("dialogues"))
    for member in members:
        member.setdefault("engine_id", default_engine)
        # Dialogue analysis defaults to Qwen, but an explicit fixed Chatterbox
        # narrator is a supported manual override in a multi-engine cast.
        fixed_narrator = (
            member.get("role") == "narrator"
            and str(member.get("voice_mode") or "match") != "design"
            and bool(str(member.get("voice_id") or "").strip())
        )
        if (dialogue_project and str(member.get("engine_id") or default_engine) == "chatterbox"
                and not fixed_narrator):
            member["engine_id"] = "qwen"
            member["voice_id"] = ""
            changes.append(f"{member.get('name', 'Role')}: Chatterbox fixed voice -> Qwen designed cast")
        if (dialogue_project and str(member.get("engine_id") or default_engine) == "qwen"
                and not str(member.get("voice_id") or "").strip()):
            member["voice_mode"] = "design"
            member["voice_id"] = ""
    for engine in sorted({str(m.get("engine_id") or default_engine) for m in members}):
        pending = [m for m in members
                   if str(m.get("engine_id") or default_engine) == engine
                   and str(m.get("voice_mode") or "match") != "design"
                   and not str(m.get("voice_id") or "").strip()]
        if not pending:
            continue
        voices = _engine_voices(engine)
        if not voices:
            fallback_engine = next((candidate for candidate in ("kokoro", "qwen", "omnivoice", "piper")
                                    if candidate != engine and _engine_voices(candidate)), "")
            if fallback_engine:
                for member in pending:
                    member["engine_id"] = fallback_engine
                engine = fallback_engine
                voices = _engine_voices(engine)
        try:
            assignments = match_cast_with_ai(pending, voices, _load_autosound_settings()).get("assignments") or []
        except Exception:
            assignments = []
        assigned = {str(item.get("character_id")): str(item.get("voice_name") or "") for item in assignments}
        available = [str(v.get("name") or v.get("id") or "") for v in voices if str(v.get("name") or v.get("id") or "")]
        for member in pending:
            voice = assigned.get(str(member.get("id")))
            if voice not in available:
                voice = available.pop(0) if available else ""
            if not voice:
                raise ValueError(f"No installed {engine} voice is available for {member.get('name', 'character')}")
            member["voice_id"] = voice
            changes.append(f"{member.get('name')}: {engine}/{voice}")
    _save_voice_bible(members, default_engine, project_id)
    return changes


def _validate_multi_cast(plan: dict, default_engine: str) -> dict:
    errors, warnings, members = [], [], []
    for member in plan.get("cast") or []:
        engine = str(member.get("engine_id") or default_engine)
        voice = str(member.get("voice_id") or "")
        voices = _engine_voices(engine)
        valid = {str(item.get("name") or item.get("id") or "") for item in voices}
        issues = []
        mode = str(member.get("voice_mode") or "match")
        design = str(member.get("design_prompt") or "").strip()
        if mode == "design" and not design:
            issues.append("Voice design instruction is missing")
        elif mode == "design":
            voice = ""
        elif not voice:
            issues.append("No voice selected; AI will assign one during generation")
        elif voice not in valid:
            issues.append(f"Voice is not installed for {engine}")
        errors.extend(
            f"{member.get('name', 'Role')}: {issue}"
            for issue in issues
            if "not installed" in issue or "instruction is missing" in issue
        )
        warnings.extend(f"{member.get('name', 'Role')}: {issue}" for issue in issues if "AI will" in issue)
        members.append({"id": member.get("id"), "name": member.get("name"), "engine": engine,
                        "voice": voice,
                        "ready": not any("not installed" in issue or "instruction is missing" in issue
                                         for issue in issues),
                        "issues": issues})
    return {"ready": not errors, "engine": "multi", "capabilities": {"multi_engine": True},
            "installed_voice_count": sum(len(_engine_voices(engine)) for engine in
                                         {str(m.get("engine_id") or default_engine) for m in plan.get("cast") or []}),
            "members": members, "errors": errors, "warnings": warnings}


def _audio_library():
    known_assets = {
        "horse_gallop_dirt_mixkit_77.mp3": {"title": "Horse fast gallop in the dirt", "creator": "Mixkit", "license": "Mixkit Free License", "source_url": "https://mixkit.co/free-sound-effects/horse/"},
        "arrow_shot_mixkit_2771.mp3": {"title": "Arrow shot through air", "creator": "Mixkit", "license": "Mixkit Free License", "source_url": "https://mixkit.co/free-sound-effects/medieval-battle/"},
        "arrow_whizz_battle_mixkit_2767.mp3": {"title": "Arrow whizz in battle", "creator": "Mixkit", "license": "Mixkit Free License", "source_url": "https://mixkit.co/free-sound-effects/medieval-battle/"},
    }
    records = {}
    with db() as conn:
        for row in conn.execute("SELECT * FROM assets ORDER BY created_at DESC"):
            records[str(Path(row["local_path"]).resolve()).lower()] = dict(row)
    result = []
    for kind, base in (("music", ROOT / "music" / "background"), ("sfx", ROOT / "music" / "sfx")):
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if path.suffix.lower() not in (".mp3", ".wav", ".ogg", ".flac", ".m4a"):
                continue
            meta = records.get(str(path.resolve()).lower(), {})
            known = known_assets.get(path.name.lower(), {})
            result.append({"kind": kind, "path": str(path), "size": path.stat().st_size,
                           "title": meta.get("title") or known.get("title") or path.stem.replace("_", " ").title(),
                           "creator": meta.get("creator") or known.get("creator") or "Local library",
                           "license": meta.get("license") or known.get("license") or "Local / verify",
                           "source_url": meta.get("source_url") or known.get("source_url") or "",
                           "downloaded": bool(meta or known), "auto_managed": "auto" in [x.lower() for x in path.parts],
                           "preview_url": "/file?path=" + urllib.parse.quote(str(path))})
    return sorted(result, key=lambda x: (x["kind"], x["title"].lower()))


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB_DIR), **kwargs)

    def end_headers(self):
        # AutoSound is a local application that is updated in place. Prevent an
        # old HTML shell from being combined with a newer JavaScript bundle.
        parsed_path = urllib.parse.urlparse(self.path).path
        if parsed_path == "/" or parsed_path.endswith((".html", ".js", ".css")) or parsed_path.startswith(
            ("/project/", "/library", "/downloads", "/history", "/settings")
        ):
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
        super().end_headers()

    def log_message(self, fmt, *args):
        (ROOT / "data" / "autosound" / "logs").mkdir(parents=True, exist_ok=True)
        with (ROOT / "data" / "autosound" / "logs" / "server.log").open("a", encoding="utf-8") as fp:
            fp.write((fmt % args) + "\n")

    def _json(self, value, status=200):
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        size = int(self.headers.get("Content-Length", "0"))
        return json.loads(self.rfile.read(size) or b"{}")

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/status":
            with db() as conn:
                asset_count = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
            return self._json({"ready": True, "root": str(ROOT), "asset_count": asset_count,
                               "version": "2.4.4", "license_mode": "CC0 only"})
        if parsed.path == "/api/voice-bible":
            q = urllib.parse.parse_qs(parsed.query)
            project_id = int(q.get("project_id", ["0"])[0] or 0)
            return self._json({"project_id": project_id, "characters": _voice_bible_rows(project_id)})
        if parsed.path == "/api/ltv/status":
            status = ltv.status()
            settings = _load_autosound_settings()
            status["gpu_manager"] = {
                "auto_switch": bool(settings.get("auto_engine_switch", True)),
                "idle_minutes": float(settings.get("idle_gpu_minutes", 15)),
                "generation_mode": settings.get("generation_mode", "Quality First"),
                "active_jobs": len(ltv.active_jobs()) if status.get("online") else 0,
            }
            return self._json(status)
        if parsed.path == "/api/ltv/job":
            q = urllib.parse.parse_qs(parsed.query)
            job_id = q.get("id", [""])[0]
            result = MULTI.get(job_id) if job_id.startswith("multi-") else ltv.job(job_id)
            if result is None:
                return self._json({"error": "Job not found"}, 404)
            ACTIVE_JOB.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            return self._json(result)
        if parsed.path == "/api/ltv/active":
            try:
                active_jobs = ltv.active_jobs()
                if active_jobs:
                    active = active_jobs[0]
                    ACTIVE_JOB.write_text(json.dumps(active, ensure_ascii=False, indent=2), encoding="utf-8")
                    return self._json(active)
            except Exception:
                pass
            if not ACTIVE_JOB.is_file():
                return self._json({})
            return self._json(json.loads(ACTIVE_JOB.read_text(encoding="utf-8")))
        if parsed.path == "/api/library":
            return self._json({"items": _audio_library()})
        if parsed.path == "/api/downloads":
            return self._json({"items": [x for x in _audio_library() if x["downloaded"]]})
        if parsed.path == "/api/history":
            with db() as conn:
                projects = [dict(row) for row in conn.execute("""SELECT p.id,p.title,p.output_path,p.created_at,p.updated_at,
                    count(r.id) AS run_count,coalesce(sum(length(r.source_text)),0) AS char_count,
                    max(CASE WHEN length(coalesce(r.plan_json,''))>2 THEN 1 ELSE 0 END) AS has_plan
                    FROM projects p LEFT JOIN runs r ON r.project_id=p.id
                    GROUP BY p.id ORDER BY p.updated_at DESC,p.id DESC LIMIT 100""")]
            try:
                jobs = ltv.jobs(100) if ltv.health() else []
            except Exception:
                jobs = []
            # Composite manifests use Unix timestamps while EngineHost may return ISO dates.
            # Keep both histories visible without assuming a shared date representation.
            jobs = (MULTI.list(100) + jobs)[:100]
            return self._json({"projects": projects, "jobs": jobs})
        if parsed.path == "/api/project/productions":
            q = urllib.parse.parse_qs(parsed.query)
            project_id = int(q.get("id", ["0"])[0] or 0)
            with db() as conn:
                project = conn.execute(
                    "SELECT id,title,created_at,updated_at FROM projects WHERE id=?",
                    (project_id,),
                ).fetchone()
                productions = [dict(item) for item in conn.execute(
                    """SELECT id,title,length(source_text) AS char_count,output_path,
                              CASE WHEN length(coalesce(plan_json,''))>2 THEN 1 ELSE 0 END AS has_plan,
                              created_at,updated_at
                       FROM runs WHERE project_id=? ORDER BY updated_at DESC,id DESC""",
                    (project_id,),
                )]
            if not project:
                return self._json({"error": "Project not found"}, 404)
            return self._json({"project": dict(project), "productions": productions})
        if parsed.path == "/api/project":
            q = urllib.parse.parse_qs(parsed.query)
            project_id = int(q.get("id", ["0"])[0] or 0)
            run_id = int(q.get("run_id", ["0"])[0] or 0)
            with db() as conn:
                project = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
                runs = [dict(item) for item in conn.execute(
                    "SELECT id,title,output_path,created_at,updated_at FROM runs WHERE project_id=? ORDER BY id",
                    (project_id,),
                )]
                row = (conn.execute("SELECT * FROM runs WHERE id=? AND project_id=?", (run_id, project_id)).fetchone()
                       if run_id else conn.execute(
                           "SELECT * FROM runs WHERE project_id=? ORDER BY updated_at DESC,id DESC LIMIT 1",
                           (project_id,),
                       ).fetchone())
            if not project:
                return self._json({"error": "Project not found"}, 404)
            item = dict(row) if row else {"id": 0, "project_id": project_id, "title": "Run 1",
                                          "source_text": "", "plan_json": "{}", "draft_json": "{}"}
            item["run_id"] = int(item.get("id") or 0)
            item["id"] = project_id
            item["project_id"] = project_id
            item["project_title"] = project["title"]
            item["run_title"] = item.get("title") or "Run 1"
            item["title"] = project["title"]
            item["runs"] = runs
            for key in ("plan_json", "draft_json"):
                try:
                    item[key] = json.loads(item.get(key) or "{}")
                except Exception:
                    item[key] = {}
            plan = item["plan_json"]
            draft = item["draft_json"]
            default_engine = str(draft.get("voice_engine") or plan.get("engine_id") or "chatterbox")
            _apply_voice_bible(plan, default_engine, project_id)
            narrator = next((member for member in plan.get("cast") or []
                             if member.get("role") == "narrator"), None)
            if narrator and str(narrator.get("voice_id") or "").strip():
                narrator_engine = str(narrator.get("engine_id") or default_engine)
                draft["narrator_voice"] = str(narrator["voice_id"])
                # A single-narrator production uses the project narrator's
                # engine globally. Dialogue projects may keep a mixed cast.
                has_character_cast = any(member.get("role") == "character"
                                         for member in plan.get("cast") or [])
                if not has_character_cast:
                    draft["voice_engine"] = narrator_engine
                    plan["engine_id"] = narrator_engine
            return self._json(item)
        if parsed.path == "/api/settings":
            settings = _load_autosound_settings()
            settings["ai_api_key_set"] = bool(settings.get("ai_api_key"))
            settings["ai_api_key"] = ""
            settings["freesound_token_set"] = bool(settings.get("freesound_token"))
            settings["freesound_token"] = ""
            settings["sources"] = source_status(_load_autosound_settings())
            return self._json(settings)
        if parsed.path == "/api/sources":
            return self._json({"sources": source_status(_load_autosound_settings())})
        if parsed.path == "/api/ai/models":
            settings = _load_autosound_settings()
            return self._json({"models": list_models(settings.get("ai_base_url", ""), settings.get("ai_api_key", "")),
                               "selected": settings.get("ai_model", "gpt-5.6-sol")})
        if parsed.path == "/api/ltv/voices":
            q = urllib.parse.parse_qs(parsed.query)
            engine = q.get("engine", ["chatterbox"])[0]
            return self._json({"voices": _engine_voices(engine)})
        if parsed.path == "/api/search":
            q = urllib.parse.parse_qs(parsed.query)
            query = q.get("q", [""])[0]
            kind = q.get("kind", ["sfx"])[0]
            license_mode = q.get("license", ["CC0 only"])[0]
            return self._json({"results": find_candidates(query, kind, license_mode, _load_autosound_settings())})
        if parsed.path == "/media":
            q = urllib.parse.parse_qs(parsed.query)
            candidate = Path(q.get("path", [""])[0]).resolve()
            music_root = (ROOT / "music").resolve()
            try:
                candidate.relative_to(music_root)
            except ValueError:
                return self._json({"error": "Media path rejected"}, 403)
            if not candidate.is_file():
                return self._json({"error": "Media file not found"}, 404)
            data = candidate.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(candidate.name)[0] or "audio/mpeg")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if parsed.path == "/file":
            q = urllib.parse.parse_qs(parsed.query)
            candidate = Path(q.get("path", [""])[0]).resolve()
            try:
                candidate.relative_to(ROOT.resolve())
            except ValueError:
                return self._json({"error": "File path rejected"}, 403)
            if not candidate.is_file():
                return self._json({"error": "File not found"}, 404)
            data = candidate.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(candidate.name)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition", f'inline; filename="{candidate.name}"')
            self.end_headers()
            self.wfile.write(data)
            return
        if parsed.path == "/" or parsed.path.startswith(("/project/", "/library", "/downloads", "/history", "/settings")):
            self.path = "/index.html"
        return super().do_GET()

    def do_POST(self):
        try:
            if self.path == "/api/analyze":
                body = self._body()
                project_id = int(body.get("project_id") or 0)
                settings = _load_autosound_settings()
                if settings.get("ai_enabled"):
                    try:
                        plan = analyze_with_ai(body.get("text", ""), body.get("style", "Auto"), body.get("density", "Low"), settings)
                        if body.get("smart_direction"):
                            try:
                                plan["narration_direction"] = analyze_narration_directions(body.get("text", ""), settings)
                            except Exception as direction_exc:
                                plan["narration_direction"] = analyze_narration_directions_local(body.get("text", ""))
                                plan["narration_direction_warning"] = str(direction_exc)
                        engine = str(body.get("engine") or "chatterbox")
                        return self._json(_narration_only_plan(_apply_cast_policy(_apply_voice_bible(plan, engine, project_id), engine)))
                    except Exception as exc:
                        if not settings.get("ai_fallback", True):
                            raise
                        plan = analyze(body.get("text", ""), body.get("style", "Auto"), body.get("density", "Low"))
                        plan["analysis_provider"] = "Rules fallback"
                        plan["ai_warning"] = str(exc)
                        if body.get("smart_direction"):
                            plan["narration_direction"] = analyze_narration_directions_local(body.get("text", ""))
                        engine = str(body.get("engine") or "chatterbox")
                        return self._json(_narration_only_plan(_apply_cast_policy(_apply_voice_bible(plan, engine, project_id), engine)))
                engine = str(body.get("engine") or "chatterbox")
                plan = analyze(body.get("text", ""), body.get("style", "Auto"), body.get("density", "Low"))
                return self._json(_narration_only_plan(_apply_cast_policy(_apply_voice_bible(plan, engine, project_id), engine)))
            if self.path == "/api/ai/compatibility":
                body = self._body()
                settings = _load_autosound_settings()
                return self._json(test_model_compatibility(
                    str(body.get("base_url") or settings.get("ai_base_url") or ""),
                    str(body.get("api_key") or settings.get("ai_api_key") or ""),
                    str(body.get("model") or settings.get("ai_model") or "")))
            if self.path == "/api/direction/analyze":
                body = self._body()
                settings = _load_autosound_settings()
                text = str(body.get("text") or "")
                if settings.get("ai_enabled"):
                    try:
                        return self._json(analyze_narration_directions(text, settings))
                    except Exception:
                        pass
                return self._json(analyze_narration_directions_local(text))
            if self.path == "/api/direction/preview":
                body = self._body()
                return self._json({"markup": render_markup(str(body.get("text") or ""), body.get("plan") or {})})
            if self.path == "/api/cast/match":
                body = self._body()
                engine = str(body.get("engine") or "chatterbox")
                voices = _engine_voices(engine)
                return self._json(match_cast_with_ai(body.get("cast") or [], voices, _load_autosound_settings()))
            if self.path == "/api/cast/validate":
                body = self._body()
                plan = body.get("plan") or {}
                default_engine = str(body.get("engine") or "chatterbox")
                engines = {str(member.get("engine_id") or default_engine) for member in plan.get("cast") or []}
                return self._json(_validate_multi_cast(plan, default_engine) if len(engines) > 1 else _validate_cast(plan, default_engine))
            if self.path == "/api/voice/preview":
                body = self._body()
                return self._json(_voice_preview(str(body.get("engine") or "chatterbox"),
                                                 str(body.get("voice") or "")))
            if self.path == "/api/project/create":
                body = self._body()
                title = str(body.get("title") or "").strip()[:200]
                if not title:
                    raise ValueError("Enter a project name")
                with db() as conn:
                    cur = conn.execute("""INSERT INTO projects(title,source_path,output_path,plan_json,source_text,draft_json,updated_at)
                                          VALUES(?,?,?,?,?,?,CURRENT_TIMESTAMP)""",
                                       (title, "", "", "{}", "", "{}"))
                    project_id = cur.lastrowid
                return self._json({"ok": True, "project_id": project_id, "title": title, "runs": []})
            if self.path == "/api/project/save":
                body = self._body()
                project_id = int(body.get("project_id") or body.get("id") or 0)
                run_id = int(body.get("run_id") or 0)
                project_title = str(body.get("project_title") or body.get("title") or "Untitled Project").strip()[:200]
                run_title = str(body.get("run_title") or "Run 1").strip()[:200]
                text = str(body.get("text") or "")
                plan_json = json.dumps(body.get("plan") or {}, ensure_ascii=False)
                draft_json = json.dumps(body.get("draft") or {}, ensure_ascii=False)
                with db() as conn:
                    if project_id and conn.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
                        conn.execute("UPDATE projects SET title=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                                     (project_title, project_id))
                    else:
                        cur = conn.execute("""INSERT INTO projects(title,source_path,output_path,plan_json,source_text,draft_json,updated_at)
                                              VALUES(?,?,?,?,?,?,CURRENT_TIMESTAMP)""",
                                           (project_title, "", "", "{}", "", "{}"))
                        project_id = cur.lastrowid
                    if run_id and conn.execute("SELECT 1 FROM runs WHERE id=? AND project_id=?", (run_id, project_id)).fetchone():
                        existing_text = str(conn.execute("SELECT source_text FROM runs WHERE id=?", (run_id,)).fetchone()[0] or "")
                        if not text.strip() and existing_text.strip() and body.get("plan"):
                            text = existing_text
                        conn.execute("""UPDATE runs SET title=?,source_text=?,plan_json=?,draft_json=?,
                                      updated_at=CURRENT_TIMESTAMP WHERE id=? AND project_id=?""",
                                     (run_title, text, plan_json, draft_json, run_id, project_id))
                    else:
                        cur = conn.execute("""INSERT INTO runs(project_id,title,source_text,plan_json,draft_json,updated_at)
                                              VALUES(?,?,?,?,?,CURRENT_TIMESTAMP)""",
                                           (project_id, run_title, text, plan_json, draft_json))
                        run_id = cur.lastrowid
                plan = body.get("plan") or {}
                bible_saved = _save_voice_bible(
                    plan.get("cast") or [],
                    str((body.get("draft") or {}).get("voice_engine") or plan.get("engine_id") or "chatterbox"),
                    project_id,
                )
                return self._json({"ok": True, "id": project_id, "project_id": project_id,
                                   "run_id": run_id, "project_cast_saved": bible_saved})
            if self.path == "/api/voice-bible/save":
                body = self._body()
                project_id = int(body.get("project_id") or 0)
                return self._json({"ok": True, "saved": _save_voice_bible(
                    body.get("characters") or [], str(body.get("engine") or "chatterbox"), project_id)})
            if self.path == "/api/voice-bible/delete":
                body = self._body()
                key = _character_key(str(body.get("character_key") or body.get("name") or ""))
                project_id = int(body.get("project_id") or 0)
                with db() as conn:
                    deleted = conn.execute("DELETE FROM project_cast WHERE project_id=? AND character_key=?",
                                           (project_id, key)).rowcount
                return self._json({"ok": True, "deleted": deleted})
            if self.path == "/api/projects/delete":
                body = self._body()
                ids = sorted({int(x) for x in body.get("ids", []) if str(x).isdigit() and int(x) > 0})
                if not ids:
                    raise ValueError("No projects selected")
                placeholders = ",".join("?" for _ in ids)
                with db() as conn:
                    existing = [row[0] for row in conn.execute(f"SELECT id FROM projects WHERE id IN ({placeholders})", ids)]
                    conn.execute(f"DELETE FROM runs WHERE project_id IN ({placeholders})", ids)
                    conn.execute(f"DELETE FROM project_cast WHERE project_id IN ({placeholders})", ids)
                    conn.execute(f"DELETE FROM projects WHERE id IN ({placeholders})", ids)
                return self._json({"ok": True, "deleted": len(existing), "ids": existing,
                                   "note": "Generated audio files were kept"})
            if self.path == "/api/productions/delete":
                body = self._body()
                project_id = int(body.get("project_id") or 0)
                ids = sorted({int(x) for x in body.get("ids", []) if str(x).isdigit() and int(x) > 0})
                if not project_id or not ids:
                    raise ValueError("No productions selected")
                placeholders = ",".join("?" for _ in ids)
                params = [project_id, *ids]
                with db() as conn:
                    existing = [row[0] for row in conn.execute(
                        f"SELECT id FROM runs WHERE project_id=? AND id IN ({placeholders})", params
                    )]
                    if existing:
                        found = ",".join("?" for _ in existing)
                        conn.execute(
                            f"DELETE FROM runs WHERE project_id=? AND id IN ({found})",
                            [project_id, *existing],
                        )
                        conn.execute("UPDATE projects SET updated_at=CURRENT_TIMESTAMP WHERE id=?", (project_id,))
                return self._json({"ok": True, "deleted": len(existing), "ids": existing,
                                   "note": "Generated audio files were kept"})
            if self.path == "/api/jobs/delete":
                body = self._body()
                ids = [str(value).strip() for value in body.get("ids", []) if str(value).strip()]
                if not ids:
                    raise ValueError("No generation jobs selected")
                active_ids = {str(job.get("job_id")) for job in ltv.active_jobs()}
                if any(job_id in active_ids for job_id in ids):
                    raise ValueError("Active generation jobs cannot be deleted")
                delete_audio = bool(body.get("delete_audio", False))
                composite = MULTI.delete(ids, delete_audio)
                rows, found = [], []
                if LTV_JOBS_DB.is_file():
                    placeholders = ",".join("?" for _ in ids)
                    with sqlite3.connect(LTV_JOBS_DB, timeout=15) as conn:
                        rows = conn.execute(
                            f"SELECT job_id,clean_mp3_path,mix_mp3_path FROM server_jobs WHERE job_id IN ({placeholders})",
                            ids,
                        ).fetchall()
                        found = [str(row[0]) for row in rows]
                        if found:
                            found_placeholders = ",".join("?" for _ in found)
                            conn.execute(f"DELETE FROM server_jobs WHERE job_id IN ({found_placeholders})", found)
                deleted_files = list(composite["deleted_files"])
                if delete_audio:
                    output_root = (ROOT / "output").resolve()
                    for row in rows:
                        for raw_path in row[1:]:
                            if not raw_path:
                                continue
                            path = Path(str(raw_path)).resolve()
                            if path.is_file() and (path.parent == output_root or output_root in path.parents):
                                path.unlink()
                                deleted_files.append(str(path))
                deleted_ids = list(dict.fromkeys([*composite["ids"], *found]))
                return self._json({"ok": True, "deleted": len(deleted_ids), "ids": deleted_ids,
                                   "deleted_files": deleted_files, "audio_kept": not delete_audio})
            if self.path == "/api/download":
                if NARRATION_ONLY:
                    raise ValueError("Music and SFX are disabled in narration-only mode")
                body = self._body()
                return self._json(download_asset(body["asset"], body.get("kind", "sfx")))
            if self.path == "/api/sfx/process":
                if NARRATION_ONLY:
                    raise ValueError("SFX processing is disabled in narration-only mode")
                body = self._body()
                cue = body.get("cue") or {}
                if cue.get("kind") != "sfx":
                    raise ValueError("Smart processing is available for SFX cues only")
                if cue.get("asset") and not cue["asset"].get("local_path"):
                    cue["asset"] = download_asset(cue["asset"], "sfx")
                return self._json(process_sfx(cue, str(body.get("project_id") or "draft")))
            if self.path == "/api/source/open":
                if NARRATION_ONLY:
                    raise ValueError("Audio sources are disabled in narration-only mode")
                body = self._body()
                return self._json(_open_source_browser(str(body.get("source") or ""), str(body.get("url") or "")))
            if self.path.startswith("/api/import-audio"):
                if NARRATION_ONLY:
                    raise ValueError("Audio import is disabled in narration-only mode")
                parsed = urllib.parse.urlparse(self.path)
                q = urllib.parse.parse_qs(parsed.query)
                size = int(self.headers.get("Content-Length", "0"))
                if size > 100 * 1024 * 1024:
                    raise ValueError("Imported file is larger than 100 MB")
                meta_raw = urllib.parse.unquote(q.get("meta", ["{}"])[0])
                metadata = json.loads(meta_raw)
                filename = urllib.parse.unquote(q.get("filename", ["audio.mp3"])[0])
                return self._json(import_manual_asset(self.rfile.read(size), filename, q.get("kind", ["sfx"])[0], metadata))
            if self.path == "/api/export":
                body = self._body()
                plan = _narration_only_plan(body["plan"])
                plan["engine_id"] = body.get("engine", plan.get("engine_id", "chatterbox"))
                cast_health = _validate_cast(plan, plan["engine_id"])
                if not cast_health["ready"]:
                    raise ValueError("Cast validation failed: " + "; ".join(cast_health["errors"]))
                cast_repairs = []
                if not NARRATION_ONLY:
                    for cue in plan.get("cues", []):
                        if cue.get("status", "keep") == "keep" and cue.get("asset") and not cue["asset"].get("local_path"):
                            cue["asset"] = download_asset(cue["asset"], cue.get("kind", "sfx"))
                    process_plan_sfx(plan, str(body.get("project_id") or "draft"))
                exported = export_project(body.get("title", "AutoSound Project"), body["text"], plan,
                                          body.get("project_id"), body.get("run_id"))
                exported["processed_plan"] = plan
                exported["cast_repairs"] = cast_repairs
                return self._json(exported)
            if self.path == "/api/ltv/start":
                ltv.ensure_host()
                return self._json(ltv.status())
            if self.path == "/api/ltv/preload":
                body = self._body()
                engine = body.get("engine", "chatterbox")
                settings = _load_autosound_settings()
                switched = ltv.prepare_engine(engine, bool(settings.get("auto_engine_switch", True)))
                return self._json({"engine": ltv.preload(engine), "switch": switched})
            if self.path == "/api/ltv/unload":
                body = self._body()
                engine = body.get("engine", "chatterbox")
                return self._json(ltv.unload_all_idle() if engine == "all" else ltv.unload(engine))
            if self.path == "/api/generate":
                body = self._body()
                plan = _narration_only_plan(body["plan"])
                plan["engine_id"] = body.get("engine", "chatterbox")
                cast_repairs = _prepare_multi_cast(plan, plan["engine_id"], int(body.get("project_id") or 0))
                engines = {str(member.get("engine_id") or plan["engine_id"]) for member in plan.get("cast") or []}
                if len(engines) > 1:
                    job = MULTI.create(body["text"], body.get("title", "Narration Project"), plan,
                                       plan["engine_id"], body.get("language", "en"))
                    ACTIVE_JOB.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
                    return self._json({"job": job, "exported": {}, "processed_plan": plan,
                                       "cast_repairs": cast_repairs, "engine_switch": {"target": "multi"},
                                       "quality_profile": {"mode": "Quality First"}})
                cast_health = _validate_cast(plan, plan["engine_id"])
                if not cast_health["ready"]:
                    raise ValueError("Cast validation failed: " + "; ".join(cast_health["errors"]))
                if not NARRATION_ONLY:
                    for cue in plan.get("cues", []):
                        if cue.get("status", "keep") == "keep" and cue.get("asset") and not cue["asset"].get("local_path"):
                            cue["asset"] = download_asset(cue["asset"], cue.get("kind", "sfx"))
                    process_plan_sfx(plan, str(body.get("project_id") or "draft"))
                exported = export_project(body.get("title", "AutoSound Project"), body["text"], plan,
                                          body.get("project_id"), body.get("run_id"))
                markup = Path(exported["markup"]).read_text(encoding="utf-8")
                settings = _load_autosound_settings()
                quality_profile = (ltv.apply_quality_first_profile(
                                       tail_autocut=body.get("engine", "chatterbox") == "chatterbox")
                                   if settings.get("generation_mode", "Quality First") == "Quality First"
                                   else {"mode": settings.get("generation_mode")})
                engine_switch = ltv.prepare_engine(body.get("engine", "chatterbox"),
                                                   bool(settings.get("auto_engine_switch", True)))
                narrator = next((member for member in plan.get("cast") or []
                                   if member.get("role") == "narrator"), {})
                job = ltv.submit(markup, body.get("title", "AutoSound Project"),
                                 body.get("engine", "chatterbox"), body.get("language", "en"),
                                 voice=(None if str(narrator.get("voice_mode") or "match") == "design"
                                        else str(narrator.get("voice_id") or "") or None),
                                 controls=MULTI._controls(narrator))
                ACTIVE_JOB.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
                return self._json({"job": job, "exported": exported, "processed_plan": plan,
                                   "cast_repairs": cast_repairs, "engine_switch": engine_switch,
                                   "quality_profile": quality_profile})
            if self.path == "/api/ltv/cancel":
                body = self._body()
                return self._json(ltv.cancel(body["job_id"]))
            if self.path == "/api/ltv/resume":
                body = self._body()
                return self._json(MULTI.resume(str(body.get("job_id") or "")))
            if self.path == "/api/open-folder":
                body = self._body()
                path = Path(body.get("path", str(ROOT / "data"))).resolve()
                if ROOT.resolve() not in path.parents and path != ROOT.resolve():
                    return self._json({"error": "Path rejected"}, 403)
                subprocess.Popen(["explorer.exe", "/select,", str(path)] if path.is_file() else ["explorer.exe", str(path)])
                return self._json({"ok": True})
            if self.path == "/api/settings":
                body = self._body()
                allowed = {"default_style", "density", "license_mode", "music_auto", "sfx_auto",
                           "review_before_download", "music_level", "sfx_intensity", "idle_gpu_minutes",
                           "auto_engine_switch", "generation_mode",
                           "ai_enabled", "ai_base_url", "ai_api_key", "ai_model", "ai_fallback",
                           "voice_engine", "voice_language", "narration_mode", "narrator_voice",
                           "narrator_speed", "narrator_expression", "narrator_consistency",
                           "lock_narrator", "smart_direction"}
                allowed.update({"freesound_token", "candidates_per_source", "source_local", "source_freesound",
                                "source_openverse", "source_pixabay", "source_mixkit", "source_zapsplat",
                                "source_youtube_audio_library"})
                current = _load_autosound_settings()
                updates = {k: v for k, v in body.items() if k in allowed}
                if not updates.get("ai_api_key"):
                    updates.pop("ai_api_key", None)
                if not updates.get("freesound_token"):
                    updates.pop("freesound_token", None)
                current.update(updates)
                AUTOSOUND_SETTINGS.parent.mkdir(parents=True, exist_ok=True)
                AUTOSOUND_SETTINGS.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
                safe = dict(current)
                safe["ai_api_key_set"] = bool(current.get("ai_api_key"))
                safe["freesound_token_set"] = bool(current.get("freesound_token"))
                safe["ai_api_key"] = ""
                safe["freesound_token"] = ""
                return self._json(safe)
            if self.path == "/api/library/delete":
                body = self._body()
                path = Path(body.get("path", "")).resolve()
                allowed_roots = [(ROOT / "music" / "background" / "auto").resolve(), (ROOT / "music" / "sfx" / "auto").resolve()]
                if not any(root == path.parent or root in path.parents for root in allowed_roots):
                    return self._json({"error": "Only AutoSound-managed assets can be deleted"}, 403)
                if path.is_file():
                    path.unlink()
                with db() as conn:
                    conn.execute("DELETE FROM assets WHERE lower(local_path)=lower(?)", (str(path),))
                return self._json({"ok": True})
            return self._json({"error": "Unknown endpoint"}, 404)
        except Exception as exc:
            return self._json({"error": str(exc)}, 500)


def main():
    db().close()
    def gpu_idle_loop():
        while True:
            try:
                settings = _load_autosound_settings()
                ltv.idle_maintenance(float(settings.get("idle_gpu_minutes", 15)))
            except Exception:
                pass
            time.sleep(30)

    threading.Thread(target=gpu_idle_loop, name="autosound-gpu-idle", daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    threading.Timer(0.8, lambda: webbrowser.open(f"http://{HOST}:{PORT}")).start()
    print(f"AutoSound Director running at http://{HOST}:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
