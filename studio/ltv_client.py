from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(os.environ.get("LTV_ROOT", Path(__file__).resolve().parents[2])).resolve()
CONFIG = ROOT / "config.json"
if not CONFIG.is_file() and (ROOT / "repo" / "config.json").is_file():
    CONFIG = ROOT / "repo" / "config.json"
HOST_EXE = ROOT / "LocalText2VoiceEngineHost.exe"
SOURCE_HOST = ROOT / "repo" / "engine_host.py"
SOURCE_PYTHON = ROOT / "repo" / ".venv" / "Scripts" / "python.exe"
LOG_DIR = ROOT / "data" / "autosound" / "logs"
CACHE_DIR = ROOT / "data" / "autosound" / "cache"


class LTVError(RuntimeError):
    pass


class LTVClient:
    def __init__(self) -> None:
        self._process: subprocess.Popen[Any] | None = None
        self._lock = threading.Lock()
        self._activity_lock = threading.Lock()
        self._last_engine_activity = time.monotonic()

    def touch_engine_activity(self) -> None:
        with self._activity_lock:
            self._last_engine_activity = time.monotonic()

    def active_jobs(self) -> list[dict[str, Any]]:
        if not self.health():
            return []
        try:
            jobs = self.jobs(30)
            if isinstance(jobs, dict):
                jobs = jobs.get("jobs", [])
            return [job for job in jobs if str(job.get("status", "")).lower() in
                    ("queued", "running", "processing")]
        except Exception:
            return [{"status": "unknown"}]

    def settings(self) -> dict[str, Any]:
        return json.loads(CONFIG.read_text(encoding="utf-8"))

    def server_settings(self) -> dict[str, Any]:
        return dict(self.settings().get("local_server") or {})

    def apply_quality_first_profile(self, tail_autocut: bool = False) -> dict[str, Any]:
        """Enforce conservative settings without reducing model precision or review."""
        cfg = self.settings()
        changes: dict[str, Any] = {}
        chunks = dict(cfg.get("engine_chunk_sizes") or {})
        chatterbox_chunk = int(chunks.get("chatterbox") or 200)
        safe_chunk = max(300, min(chatterbox_chunk, 500))
        if chunks.get("chatterbox") != safe_chunk:
            chunks["chatterbox"] = safe_chunk
            cfg["engine_chunk_sizes"] = chunks
            changes["chatterbox_chunk"] = safe_chunk
        review = dict(cfg.get("review") or {})
        quality_review = {
            "enabled": True,
            "auto_verify_after_generation": True,
            "model": "small",
            "device": str(review.get("device") or "cpu"),
            "compute_type": str(review.get("compute_type") or "int8"),
            "beam_size": 1,
            "approve_threshold": max(93.0, float(review.get("approve_threshold", 0) or 0)),
            "max_retries": max(1, int(review.get("max_retries", 0) or 0)),
            "tail_analysis_enabled": True,
        }
        for key, value in quality_review.items():
            if review.get(key) != value:
                review[key] = value
                changes[f"review.{key}"] = value
        # Chatterbox can add a short conditioning tail; enable the reviewer's
        # safety-margin trim only for explicitly requested Chatterbox jobs.
        if review.get("tail_autocut_enabled") is not tail_autocut:
            review["tail_autocut_enabled"] = tail_autocut
            changes["review.tail_autocut_enabled"] = tail_autocut
        cfg["review"] = review
        # Master the clean narration as well as the podcast mix. Without this,
        # raw TTS can be roughly 10 LU quieter than the normalized final mix.
        if cfg.get("normalize_audio") is not True:
            cfg["normalize_audio"] = True
            changes["normalize_audio"] = True
        if cfg.get("podcast_normalize") is not True:
            cfg["podcast_normalize"] = True
            changes["podcast_normalize"] = True
        if changes:
            temp = CONFIG.with_suffix(".quality-first.tmp")
            temp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temp, CONFIG)
        return {"mode": "Quality First", "changes": changes,
                "chatterbox_chunk": safe_chunk, "review": quality_review}

    def base_url(self) -> str:
        cfg = self.server_settings()
        host = str(cfg.get("host") or "127.0.0.1")
        if host in ("0.0.0.0", "::"):
            host = "127.0.0.1"
        return f"http://{host}:{int(cfg.get('port') or 8765)}"

    def headers(self) -> dict[str, str]:
        token = str(self.server_settings().get("auth_token") or "").strip()
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        return headers

    def health(self, timeout: float = 0.8) -> bool:
        try:
            with urllib.request.urlopen(self.base_url() + "/health", timeout=timeout) as response:
                return response.status == 200
        except Exception:
            return False

    def ensure_host(self, timeout: float = 25.0) -> None:
        if self.health():
            return
        with self._lock:
            if self.health():
                return
            if HOST_EXE.is_file():
                command = [str(HOST_EXE)]
                working_dir = ROOT
            elif SOURCE_HOST.is_file() and SOURCE_PYTHON.is_file():
                command = [str(SOURCE_PYTHON), str(SOURCE_HOST)]
                working_dir = ROOT / "repo"
            else:
                raise LTVError("No packaged or source LocalText2Voice EngineHost was found")
            if self._process is None or self._process.poll() is not None:
                LOG_DIR.mkdir(parents=True, exist_ok=True)
                CACHE_DIR.mkdir(parents=True, exist_ok=True)
                env = os.environ.copy()
                env.update({
                    "LTV_ROOT": str(ROOT),
                    "LOCALTEXT2VOICE_ASSETS_BASE_DIR": str(ROOT),
                    "HF_HOME": str(ROOT / "data" / "models" / "hf-cache"),
                    "HUGGINGFACE_HUB_CACHE": str(ROOT / "data" / "models" / "hf-cache"),
                    "TRANSFORMERS_CACHE": str(ROOT / "data" / "models" / "hf-cache"),
                    "TORCH_HOME": str(ROOT / "data" / "models" / "torch-cache"),
                    "PYTHONPYCACHEPREFIX": str(CACHE_DIR / "pycache"),
                    "TMP": str(CACHE_DIR / "temp"),
                    "TEMP": str(CACHE_DIR / "temp"),
                    "LOCALAPPDATA": str(ROOT / "data" / "appdata" / "local"),
                    "APPDATA": str(ROOT / "data" / "appdata" / "roaming"),
                })
                for key in ("TEMP", "LOCALAPPDATA", "APPDATA"):
                    Path(env[key]).mkdir(parents=True, exist_ok=True)
                flags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
                if hasattr(subprocess, "ABOVE_NORMAL_PRIORITY_CLASS"):
                    flags |= subprocess.ABOVE_NORMAL_PRIORITY_CLASS
                self._process = subprocess.Popen(
                    command, cwd=str(working_dir), env=env,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=flags,
                )
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if self.health():
                    return
                if self._process is not None and self._process.poll() is not None:
                    raise LTVError(f"EngineHost exited with code {self._process.returncode}")
                time.sleep(0.2)
            raise LTVError("LocalText2Voice EngineHost did not become ready in time")

    def request(self, method: str, path: str, payload: dict[str, Any] | None = None,
                query: dict[str, Any] | None = None, timeout: float = 45.0,
                ensure: bool = True) -> Any:
        if ensure:
            self.ensure_host()
        url = self.base_url() + path
        if query:
            url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, headers=self.headers(), method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                raw = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise LTVError(f"LocalText2Voice HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise LTVError(f"Cannot contact LocalText2Voice EngineHost: {exc.reason}") from exc
        return json.loads(raw) if raw else {}

    def status(self) -> dict[str, Any]:
        if not self.health():
            return {"online": False, "engine": "chatterbox", "loaded": False}
        info = self.request("GET", "/info", ensure=False)
        try:
            memory = self.request("GET", "/engines/memory", ensure=False)
        except Exception:
            memory = {}
        return {"online": True, "info": info, "memory": memory,
                "engine": self.settings().get("tts_engine", "chatterbox")}

    def preload(self, engine: str = "chatterbox") -> Any:
        cfg = self.settings()
        language = cfg.get("language") or "en"
        voice = None
        result = self.request("POST", f"/engines/{urllib.parse.quote(engine)}/preload",
                              {"engine_id": engine, "voice": voice, "language": language}, timeout=300)
        self.touch_engine_activity()
        return result

    def unload(self, engine: str = "chatterbox", force: bool = False) -> Any:
        if not force:
            active = self.active_jobs()
            if active:
                raise LTVError(f"Cannot stop the voice engine while {len(active)} generation job(s) are active")
        return self.request("POST", f"/engines/{urllib.parse.quote(engine)}/unload", {}, timeout=60)

    def loaded_engines(self) -> list[str]:
        status = self.status()
        return [str(engine) for engine, details in (status.get("memory") or {}).items()
                if bool((details or {}).get("loaded"))]

    def prepare_engine(self, engine: str, auto_switch: bool = True) -> dict[str, Any]:
        """Free only idle, competing engines before a new generation starts."""
        if self.active_jobs():
            raise LTVError("Another generation job is active; engine switching is locked")
        unloaded: list[str] = []
        if auto_switch:
            for loaded in self.loaded_engines():
                if loaded != engine:
                    self.unload(loaded)
                    unloaded.append(loaded)
        self.touch_engine_activity()
        return {"target": engine, "unloaded": unloaded, "loaded": self.loaded_engines()}

    def unload_all_idle(self) -> dict[str, Any]:
        if self.active_jobs():
            return {"unloaded": [], "skipped": "generation-active"}
        unloaded: list[str] = []
        for engine in self.loaded_engines():
            self.unload(engine)
            unloaded.append(engine)
        return {"unloaded": unloaded, "skipped": ""}

    def idle_maintenance(self, idle_minutes: float) -> dict[str, Any]:
        if self.active_jobs():
            self.touch_engine_activity()
            return {"unloaded": [], "skipped": "generation-active"}
        if idle_minutes <= 0:
            return {"unloaded": [], "skipped": "disabled"}
        with self._activity_lock:
            idle_seconds = time.monotonic() - self._last_engine_activity
        if idle_seconds < idle_minutes * 60:
            return {"unloaded": [], "skipped": "idle-timer",
                    "remaining_seconds": round(idle_minutes * 60 - idle_seconds)}
        return self.unload_all_idle()

    def submit(self, text: str, title: str, engine: str = "chatterbox",
               language: str = "en", voice: str | None = None,
               controls: dict[str, Any] | None = None) -> dict[str, Any]:
        requested_language = str(language).strip().lower()
        if engine == "qwen":
            language = {"en": "English", "en-us": "English", "en-gb": "English"}.get(requested_language, language)
        elif engine == "kokoro":
            language = {"en": "en-us", "english": "en-us", "en-gb": "en-gb"}.get(requested_language, language)
        payload = {
            "text": text, "title": title, "engine_id": engine, "language": language,
            "mix_policy": "never", "export_mode": "single", "split_mode": "chapters",
            "review_policy": "default",
        }
        if voice:
            payload["voice"] = voice
        for key in ("speed", "instruct", "exaggeration", "cfg_weight",
                    "reference_audio_path", "reference_text"):
            if controls and controls.get(key) not in (None, ""):
                payload[key] = controls[key]
        result = self.request("POST", "/jobs", payload, timeout=90)
        self.touch_engine_activity()
        return result

    def job(self, job_id: str) -> dict[str, Any]:
        return self.request("GET", f"/jobs/{urllib.parse.quote(job_id)}", timeout=30)

    def jobs(self, limit: int = 15) -> Any:
        return self.request("GET", "/jobs", query={"limit": limit}, timeout=30)

    def cancel(self, job_id: str) -> Any:
        return self.request("POST", f"/jobs/{urllib.parse.quote(job_id)}/cancel", {}, timeout=30)


client = LTVClient()
