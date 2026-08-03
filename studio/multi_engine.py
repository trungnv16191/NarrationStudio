from __future__ import annotations

import json
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any


class MultiEngineOrchestrator:
    def __init__(self, root: Path, ltv: Any) -> None:
        self.root = root
        self.ltv = ltv
        self.jobs_dir = root / "data" / "autosound" / "composite-jobs"
        self.output_dir = root / "output" / "narration-studio"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._threads: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()

    def create(self, text: str, title: str, plan: dict, default_engine: str, language: str) -> dict:
        job_id = "multi-" + str(uuid.uuid4())
        segments = self._segments(text, plan, default_engine)
        job = {"job_id": job_id, "status": "queued", "title": title, "created_at": time.time(),
               "progress": {"current": 0, "total": len(segments), "percent": 0, "message": "Queued"},
               "clean_mp3_path": "", "mix_mp3_path": "", "error_message": "",
               "request": {"engine_id": "multi", "language": language, "mix_policy": "never"},
               "result": {}, "segments": segments, "plan": plan}
        self._save(job)
        self._start(job_id)
        return self.public(job)

    def resume(self, job_id: str) -> dict:
        job = self._load(job_id)
        if not job:
            raise ValueError("Composite job was not found")
        if job.get("status") in {"running", "queued"} and self._threads.get(job_id, None) and self._threads[job_id].is_alive():
            return self.public(job)
        job["status"] = "queued"
        job["error_message"] = ""
        self._save(job)
        self._start(job_id)
        return self.public(job)

    def get(self, job_id: str) -> dict | None:
        job = self._load(job_id)
        return self.public(job) if job else None

    def list(self, limit: int = 100) -> list[dict]:
        jobs = []
        for path in self.jobs_dir.glob("multi-*.json"):
            try:
                jobs.append(self.public(json.loads(path.read_text(encoding="utf-8"))))
            except (OSError, json.JSONDecodeError):
                continue
        jobs.sort(key=lambda item: float(item.get("created_at") or 0), reverse=True)
        return jobs[:limit]

    def delete(self, job_ids: list[str], delete_audio: bool = False) -> dict:
        deleted, deleted_files = [], []
        output_root = self.output_dir.resolve()
        for job_id in job_ids:
            if not job_id.startswith("multi-"):
                continue
            thread = self._threads.get(job_id)
            if thread and thread.is_alive():
                raise ValueError(f"Active generation job cannot be deleted: {job_id}")
            job = self._load(job_id)
            path = self._path(job_id).resolve()
            if not job or path.parent != self.jobs_dir.resolve() or not path.is_file():
                continue
            if delete_audio:
                for raw_path in (job.get("clean_mp3_path"), job.get("mix_mp3_path")):
                    if not raw_path:
                        continue
                    audio_path = Path(str(raw_path)).resolve()
                    if audio_path.is_file() and (audio_path.parent == output_root or output_root in audio_path.parents):
                        audio_path.unlink()
                        deleted_files.append(str(audio_path))
            path.unlink()
            deleted.append(job_id)
        return {"ids": deleted, "deleted_files": deleted_files}

    def public(self, job: dict) -> dict:
        value = dict(job)
        value.pop("plan", None)
        return value

    def _start(self, job_id: str) -> None:
        with self._lock:
            thread = threading.Thread(target=self._run, args=(job_id,), name=job_id, daemon=True)
            self._threads[job_id] = thread
            thread.start()

    def _run(self, job_id: str) -> None:
        job = self._load(job_id)
        if not job:
            return
        try:
            job["status"] = "running"
            self._save(job)
            outputs = []
            total = len(job["segments"])
            for index, segment in enumerate(job["segments"]):
                existing = Path(str(segment.get("output") or ""))
                if existing.is_file() and segment.get("status") == "complete":
                    outputs.append(existing)
                    continue
                segment["status"] = "running"
                job["progress"] = {"current": index, "total": total,
                                   "percent": round(index / max(1, total) * 100, 1),
                                   "message": f"Generating {segment['role_name']} segment {index+1}/{total}"}
                self._save(job)
                child = self.ltv.submit(segment["text"], f"{job['title']} - {index+1:03d}",
                                        segment["engine_id"], job["request"]["language"],
                                        voice=(None if segment.get("voice_mode") == "design"
                                               else segment.get("voice_id") or None),
                                        controls=segment.get("controls") or {})
                segment["child_job_id"] = child["job_id"]
                while True:
                    child = self.ltv.job(child["job_id"])
                    status = str(child.get("status") or "").lower()
                    if status in {"complete", "failed", "cancelled"}:
                        break
                    time.sleep(1.0)
                if status != "complete":
                    segment["status"] = "failed"
                    segment["error"] = child.get("error_message") or f"Child job {status}"
                    raise RuntimeError(f"Segment {index+1} ({segment['role_name']}): {segment['error']}")
                output = Path(str(child.get("clean_mp3_path") or child.get("result", {}).get("clean_mp3") or ""))
                if not output.is_file():
                    raise RuntimeError(f"Segment {index+1} completed without a clean MP3")
                segment.update({"status": "complete", "output": str(output),
                                "review": child.get("result", {}).get("review") or {}})
                segment.pop("error", None)
                outputs.append(output)
                self._save(job)
            final = self._concat(job_id, job["title"], outputs)
            approved = sum(int((s.get("review") or {}).get("approved", 0)) for s in job["segments"])
            reviewed = sum(int((s.get("review") or {}).get("segments", 0)) for s in job["segments"])
            job.update({"status": "complete", "clean_mp3_path": str(final), "mix_mp3_path": "",
                        "progress": {"current": total, "total": total, "percent": 100, "message": "Generation complete."},
                        "result": {"clean_mp3": str(final), "review": {"enabled": True, "segments": reviewed,
                                   "approved": approved, "needs_attention": max(0, reviewed-approved)},
                                   "composite_manifest": str(self._path(job_id))}})
        except Exception as exc:
            job["status"] = "failed"
            job["error_message"] = str(exc)
            job["progress"]["message"] = str(exc)
        self._save(job)

    def _concat(self, job_id: str, title: str, outputs: list[Path]) -> Path:
        if not outputs:
            raise RuntimeError("No segment audio was produced")
        work = self.jobs_dir / job_id
        work.mkdir(parents=True, exist_ok=True)
        concat = work / "concat.txt"
        concat.write_text("\n".join("file '" + str(path).replace("'", "'\\''") + "'" for path in outputs), encoding="utf-8")
        safe = "_".join(part for part in title.lower().replace("-", " ").split() if part.isalnum())[:80] or job_id
        target = self.output_dir / f"{safe}_{job_id[-8:]}.mp3"
        ffmpeg = self.root / "repo" / "ffmpeg" / "ffmpeg.exe"
        result = subprocess.run([str(ffmpeg), "-y", "-f", "concat", "-safe", "0", "-i", str(concat),
                                 "-vn", "-codec:a", "libmp3lame", "-b:a", "192k", str(target)],
                                capture_output=True, text=True, timeout=300)
        if result.returncode:
            raise RuntimeError("FFmpeg concat failed: " + result.stderr[-800:])
        return target

    def _segments(self, text: str, plan: dict, default_engine: str) -> list[dict]:
        cast = {str(item.get("id")): item for item in plan.get("cast") or []}
        narrator = next((item for item in cast.values() if item.get("role") == "narrator"),
                        {"id": "narrator", "name": "Narrator", "engine_id": default_engine})
        dialogues = sorted(plan.get("dialogues") or [], key=lambda item: int(item.get("start", -1)))
        parts, cursor = [], 0
        for dialogue in dialogues:
            start, end = int(dialogue.get("start", -1)), int(dialogue.get("end", -1))
            if start < cursor or end <= start:
                continue
            if start > cursor and text[start - 1] in {'"', '“', '‘'}:
                start -= 1
            if end < len(text) and text[end] in {'"', '”', '’'}:
                end += 1
            if text[cursor:start].strip():
                parts.append((text[cursor:start], narrator))
            actor = cast.get(str(dialogue.get("speaker_id"))) or narrator
            parts.append((text[start:end], actor))
            cursor = end
        if text[cursor:].strip():
            parts.append((text[cursor:], narrator))
        if not parts and text.strip():
            parts = [(text, narrator)]
        parts = [(value, actor) for value, actor in parts if re.search(r"[\w\d]", value, re.UNICODE)]
        return [{"index": i, "text": value.strip(), "role_id": str(actor.get("id") or "narrator"),
                 "role_name": str(actor.get("name") or "Narrator"),
                 "engine_id": str(actor.get("engine_id") or default_engine),
                 "voice_id": str(actor.get("voice_id") or ""),
                 "voice_mode": str(actor.get("voice_mode") or "match"),
                 "status": "pending", "output": "",
                 "controls": self._controls(actor), "child_job_id": "", "review": {}}
                for i, (value, actor) in enumerate(parts)]

    @staticmethod
    def _controls(actor: dict) -> dict:
        expression = max(0.0, min(100.0, float(actor.get("expression", 35) or 35)))
        consistency = str(actor.get("consistency") or "high").lower()
        style = str(actor.get("design_prompt") or actor.get("voice_style") or "natural").strip()
        controls = {"speed": max(0.85, min(1.10, float(actor.get("speed", 0.96) or 0.96)))}
        engine = str(actor.get("engine_id") or "")
        if engine == "chatterbox":
            controls["exaggeration"] = round(0.35 + expression * 0.005, 3)
            controls["cfg_weight"] = {"high": 0.62, "balanced": 0.52, "expressive": 0.42}.get(consistency, 0.52)
        elif engine in {"qwen", "omnivoice"}:
            energy = "restrained" if expression < 30 else "expressive" if expression > 65 else "natural"
            controls["instruct"] = f"{style}. Use {energy} expression with {consistency} voice consistency."
        return controls

    def _path(self, job_id: str) -> Path:
        return self.jobs_dir / f"{job_id}.json"

    def _save(self, job: dict) -> None:
        path = self._path(job["job_id"])
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(path)

    def _load(self, job_id: str) -> dict | None:
        path = self._path(job_id)
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
