from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import urllib.parse
import urllib.request
from dataclasses import dataclass, asdict
from pathlib import Path
import os
from typing import Any
from providers import SSL_CONTEXT, assisted_candidates, freesound_candidates

ROOT = Path(os.environ.get("LTV_ROOT", Path(__file__).resolve().parents[2])).resolve()
DATA = ROOT / "data" / "autosound"
CACHE = DATA / "cache"
PROJECTS = DATA / "projects"
DB_PATH = DATA / "database" / "autosound.db"
MUSIC_DIR = ROOT / "music" / "background" / "auto"
SFX_DIR = ROOT / "music" / "sfx" / "auto"

for folder in (CACHE, PROJECTS, DB_PATH.parent, MUSIC_DIR, SFX_DIR):
    folder.mkdir(parents=True, exist_ok=True)


STYLE_PROFILES = {
    "Historical Documentary": {
        "keywords": ("empire", "century", "battle", "roman", "war", "king", "army", "history", "ancient"),
        "music": "dark historical documentary ambient instrumental no vocals",
        "music_db": -31,
        "density": "Low",
        "reason": "historical narration, conflict and a serious documentary tone",
    },
    "Mystery Documentary": {
        "keywords": ("mystery", "unknown", "secret", "vanished", "unexplained", "clue", "investigation"),
        "music": "subtle mystery documentary ambient instrumental no vocals",
        "music_db": -32,
        "density": "Low",
        "reason": "investigative language and unresolved events",
    },
    "Horror": {
        "keywords": ("horror", "ghost", "blood", "scream", "haunted", "demon", "corpse", "terrifying"),
        "music": "dark horror tension drone ambient no vocals",
        "music_db": -32,
        "density": "Medium",
        "reason": "fear, danger and supernatural imagery",
    },
    "Cinematic": {
        "keywords": ("journey", "hero", "destiny", "victory", "epic", "adventure", "world", "dramatic"),
        "music": "cinematic atmospheric instrumental underscore no vocals",
        "music_db": -31,
        "density": "Medium",
        "reason": "a dramatic narrative arc and visual language",
    },
    "Inspirational": {
        "keywords": ("success", "hope", "future", "dream", "overcome", "inspire", "achievement", "change"),
        "music": "inspiring warm documentary instrumental no vocals",
        "music_db": -32,
        "density": "Low",
        "reason": "positive progress, hope and achievement",
    },
    "Relaxed": {
        "keywords": ("calm", "peaceful", "relax", "gentle", "quiet", "sleep", "meditation", "nature"),
        "music": "calm minimal ambient instrumental no vocals",
        "music_db": -33,
        "density": "Low",
        "reason": "calm pacing and low-intensity language",
    },
    "News & Explainer": {
        "keywords": ("report", "data", "research", "according", "percent", "analysis", "today", "study"),
        "music": "minimal modern news documentary bed instrumental",
        "music_db": -33,
        "density": "Low",
        "reason": "fact-led explanatory narration",
    },
}

SFX_RULES = [
    (r"\b(thunder|thunderstorm)\b", "distant thunder rumble", "thunder"),
    (r"\b(gallop(?:ed|ing)?|horsemen|horses?|cavalry)\b", "horse cavalry galloping on dirt", "horse gallop"),
    (r"\b(volley of arrows|arrows? (?:flew|whizzed|rained)|loosed a volley)\b", "multiple arrows whizzing through air battle", "arrow volley"),
    (r"\b(an arrow|single arrow|shot an arrow|arrow struck)\b", "single arrow shot through air", "single arrow"),
    (r"\b(door (?:opened|closed|slammed)|opened the door|closed the door)\b", "wooden door open close", "door"),
    (r"\b(footsteps?|walked|walking|approached)\b", "subtle footsteps", "footsteps"),
    (r"\b(rain(?:ed|ing)?|downpour)\b", "gentle rain ambience", "rain"),
    (r"\b(wind|windy|howling wind)\b", "wind ambience", "wind"),
    (r"\b(fire|flames|burning|campfire)\b", "fire crackling ambience", "fire"),
    (r"\b(explosion|exploded|blast)\b", "distant cinematic explosion", "explosion"),
    (r"\b(gunshot|gunfire|fired the gun)\b", "single distant gunshot", "gunshot"),
    (r"\b(crowd|cheering|applause)\b", "distant crowd reaction", "crowd"),
    (r"\b(ocean|waves|shore|sea)\b", "gentle ocean waves ambience", "ocean"),
    (r"\b(forest|birds|jungle)\b", "subtle forest ambience birds", "forest"),
]


@dataclass
class Cue:
    id: str
    kind: str
    title: str
    query: str
    anchor: str
    time_hint: int
    confidence: int
    volume_db: int
    duration: int | None = None
    pan: float = 0.0
    status: str = "keep"
    asset: dict[str, Any] | None = None


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS assets (
      id INTEGER PRIMARY KEY, sha256 TEXT UNIQUE, title TEXT, creator TEXT,
      license TEXT, source_url TEXT, local_path TEXT, kind TEXT,
      query TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS preferences (
      key TEXT PRIMARY KEY, value TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS projects (
      id INTEGER PRIMARY KEY, title TEXT, source_path TEXT, output_path TEXT,
      plan_json TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS voice_bible (
      character_key TEXT PRIMARY KEY, display_name TEXT NOT NULL, role TEXT NOT NULL,
      engine_id TEXT NOT NULL, voice_id TEXT NOT NULL, voice_mode TEXT NOT NULL DEFAULT 'match',
      design_prompt TEXT NOT NULL DEFAULT '', gender TEXT NOT NULL DEFAULT 'unknown',
      age_style TEXT NOT NULL DEFAULT 'unknown', voice_style TEXT NOT NULL DEFAULT '',
      notes TEXT NOT NULL DEFAULT '', updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS runs (
      id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, title TEXT NOT NULL DEFAULT 'Run 1',
      source_text TEXT NOT NULL DEFAULT '', plan_json TEXT NOT NULL DEFAULT '{}',
      draft_json TEXT NOT NULL DEFAULT '{}', output_path TEXT NOT NULL DEFAULT '',
      created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
      FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_runs_project ON runs(project_id, updated_at DESC, id DESC);
    CREATE TABLE IF NOT EXISTS project_cast (
      project_id INTEGER NOT NULL, character_key TEXT NOT NULL, display_name TEXT NOT NULL,
      role TEXT NOT NULL, engine_id TEXT NOT NULL, voice_id TEXT NOT NULL DEFAULT '',
      voice_mode TEXT NOT NULL DEFAULT 'match', design_prompt TEXT NOT NULL DEFAULT '',
      gender TEXT NOT NULL DEFAULT 'unknown', age_style TEXT NOT NULL DEFAULT 'unknown',
      voice_style TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
      updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
      PRIMARY KEY(project_id, character_key),
      FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
    );
    """)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(projects)")}
    for name, definition in (("source_text", "TEXT DEFAULT ''"), ("draft_json", "TEXT DEFAULT '{}'"),
                             ("updated_at", "TEXT DEFAULT ''")):
        if name not in columns:
            conn.execute(f"ALTER TABLE projects ADD COLUMN {name} {definition}")
    migrated = conn.execute("SELECT value FROM preferences WHERE key='schema_v2_runs'").fetchone()
    if not migrated:
        conn.execute("""INSERT INTO runs(project_id,title,source_text,plan_json,draft_json,output_path,created_at,updated_at)
                        SELECT id,'Run 1',coalesce(source_text,''),coalesce(plan_json,'{}'),
                               coalesce(draft_json,'{}'),coalesce(output_path,''),created_at,
                               CASE WHEN coalesce(updated_at,'')='' THEN created_at ELSE updated_at END
                        FROM projects
                        WHERE NOT EXISTS(SELECT 1 FROM runs WHERE runs.project_id=projects.id)""")
        conn.execute("INSERT OR REPLACE INTO preferences(key,value) VALUES('schema_v2_runs','1')")
    return conn


def sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text.strip()) if s.strip()]


def suggest_style(text: str) -> tuple[str, int, str]:
    low = text.lower()
    scores = {name: sum(low.count(k) for k in profile["keywords"]) for name, profile in STYLE_PROFILES.items()}
    best = max(scores, key=scores.get)
    top = scores[best]
    if top == 0:
        best = "Cinematic"
    confidence = min(97, 72 + top * 4)
    return best, confidence, STYLE_PROFILES[best]["reason"]


def estimate_seconds_before(text: str, anchor: str, words_per_minute: int = 145) -> int:
    idx = text.lower().find(anchor.lower())
    before = text[:idx] if idx >= 0 else ""
    return round(len(re.findall(r"\b[\w'-]+\b", before)) / words_per_minute * 60)


def anchor_for_match(sentence: str, start: int, end: int) -> str:
    words = list(re.finditer(r"\S+", sentence))
    picked = []
    for word in words:
        if word.end() >= start - 16 and word.start() <= end + 24:
            picked.append(word.group(0))
    anchor = " ".join(picked[:8]).strip(" ,.;:!?\"'")
    return anchor or sentence[:60]


def analyze(text: str, requested_style: str = "Auto", density: str = "Low") -> dict[str, Any]:
    # Existing LTV commands are invisible to the director. This allows a project
    # to be re-analysed without treating file paths and command attributes as prose.
    clean_text = re.sub(r"\{\{.*?\}\}", "", text, flags=re.S)
    suggested, confidence, reason = suggest_style(clean_text)
    style = suggested if requested_style in ("", "Auto") else requested_style
    profile = STYLE_PROFILES.get(style, STYLE_PROFILES["Cinematic"])
    density = density or profile["density"]
    limits = {"Low": 2, "Medium": 4, "High": 7}
    word_count = len(re.findall(r"\b[\w'-]+\b", clean_text))
    minutes = max(1.0, word_count / 145)
    max_sfx = max(1, round(minutes * limits.get(density, 2)))
    found: list[Cue] = []
    last_time = -99
    cue_num = 1
    for sentence in sentences(clean_text):
        for pattern, query, title in SFX_RULES:
            match = re.search(pattern, sentence, re.I)
            if not match:
                continue
            anchor = anchor_for_match(sentence, match.start(), match.end())
            time_hint = estimate_seconds_before(clean_text, anchor)
            if time_hint - last_time < (6 if density == "High" else 9):
                continue
            volume = -17 if any(x in title for x in ("volley", "explosion")) else -20
            duration = 7 if any(x in title for x in ("horse", "rain", "wind", "fire", "ocean", "forest")) else None
            found.append(Cue(f"sfx_{cue_num:03d}", "sfx", title.title(), query, anchor, time_hint,
                             88 + min(8, len(match.group(0)) // 3), volume, duration))
            cue_num += 1
            last_time = time_hint
            break
        if len(found) >= max_sfx:
            break
    music = Cue("music_001", "music", style + " Bed", profile["music"], "", 0,
                confidence, profile["music_db"])
    return {
        "style": style,
        "suggested_style": suggested,
        "style_confidence": confidence,
        "style_reason": reason,
        "density": density,
        "word_count": word_count,
        "estimated_seconds": round(minutes * 60),
        "cast": [{"id": "narrator", "name": "Narrator", "role": "narrator", "gender": "unknown",
                  "age_style": "adult", "voice_style": "natural storyteller", "speed": 0.96, "voice_id": ""}],
        "dialogues": [],
        "dialogue_mode": False,
        "cues": [asdict(music)] + [asdict(x) for x in found],
    }


def _tokens(value: str) -> set[str]:
    stop = {"a", "an", "the", "and", "or", "on", "in", "of", "for", "no", "with", "through"}
    return {x for x in re.findall(r"[a-z0-9]+", value.lower()) if len(x) > 2 and x not in stop}


def local_candidates(query: str, kind: str, limit: int = 8) -> list[dict[str, Any]]:
    folders = [MUSIC_DIR, ROOT / "music" / "background"] if kind == "music" else [SFX_DIR, ROOT / "music" / "sfx"]
    q = _tokens(query)
    rows = []
    seen = set()
    with db() as conn:
        for item in conn.execute("SELECT * FROM assets WHERE kind=? ORDER BY created_at DESC", (kind,)):
            path = Path(item["local_path"])
            if not path.is_file() or path in seen:
                continue
            seen.add(path)
            overlap = len(q & _tokens((item["title"] or "") + " " + (item["query"] or "")))
            rows.append({"provider": item["creator"] or "Local Library", "title": item["title"] or path.stem,
                         "creator": item["creator"] or "Unknown", "license": item["license"] or "Verify",
                         "source_url": item["source_url"] or "", "preview_url": "/file?path=" + urllib.parse.quote(str(path)),
                         "download_url": "", "local_path": str(path), "score": min(97, 66 + overlap * 10),
                         "automatic": True})
    for folder in folders:
        if not folder.exists():
            continue
        for path in folder.rglob("*"):
            if path.suffix.lower() not in (".mp3", ".wav", ".ogg", ".flac") or path in seen:
                continue
            seen.add(path)
            overlap = len(q & _tokens(path.stem))
            score = 55 + overlap * 12
            rows.append({
                "provider": "Local Library", "title": path.stem.replace("_", " ").title(),
                "creator": "Local", "license": "local/verify", "source_url": "",
                "preview_url": "/media?path=" + urllib.parse.quote(str(path)),
                "download_url": "", "local_path": str(path), "score": min(95, score),
            })
    return sorted(rows, key=lambda x: x["score"], reverse=True)[:limit]


def openverse_candidates(query: str, license_mode: str = "CC0 only", limit: int = 8) -> list[dict[str, Any]]:
    licenses = "cc0,pdm" if license_mode == "CC0 only" else "cc0,pdm,by"
    params = urllib.parse.urlencode({"q": query, "license": licenses, "page_size": min(limit, 20)})
    req = urllib.request.Request("https://api.openverse.org/v1/audio/?" + params,
                                 headers={"User-Agent": "AutoSoundDirector/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=18, context=SSL_CONTEXT) as response:
            payload = json.load(response)
    except Exception:
        return []
    rows = []
    q = _tokens(query)
    for item in payload.get("results", []):
        direct = item.get("url") or ""
        if not direct:
            continue
        title = item.get("title") or "Untitled audio"
        raw_tags = item.get("tags") or []
        tags = [tag.get("name", "") if isinstance(tag, dict) else str(tag) for tag in raw_tags]
        overlap = len(q & _tokens(title + " " + " ".join(tags)))
        rows.append({
            "provider": "Openverse", "title": title, "creator": item.get("creator") or "Unknown",
            "license": (item.get("license") or "unknown").upper(),
            "source_url": item.get("foreign_landing_url") or item.get("detail_url") or "",
            "preview_url": direct, "download_url": direct, "local_path": "",
            "score": min(98, 64 + overlap * 7),
        })
    return sorted(rows, key=lambda x: x["score"], reverse=True)[:limit]


def find_candidates(query: str, kind: str, license_mode: str = "CC0 only", settings: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    settings = settings or {}
    limit = max(3, min(20, int(settings.get("candidates_per_source", 8))))
    local = local_candidates(query, kind, 6) if settings.get("source_local", True) else []
    remote = openverse_candidates(query, license_mode, limit) if settings.get("source_openverse", True) else []
    freesound = freesound_candidates(query, str(settings.get("freesound_token") or ""), license_mode, limit) \
        if settings.get("source_freesound", True) else []
    if kind == "music" and not remote:
        mood_words = [x for x in re.findall(r"[a-z]+", query.lower()) if x not in ("historical", "documentary", "instrumental", "vocals", "background", "no")]
        fallback_query = " ".join(mood_words[:3] + ["ambient", "music"])
        remote = openverse_candidates(fallback_query, license_mode, 8)
    if not any(item.get("preview_url") for item in local + freesound + remote):
        words = [x for x in re.findall(r"[a-z]+", query.lower()) if len(x) > 3]
        if kind == "music":
            moods = [x for x in words if x in {"dark", "tension", "mystery", "calm", "inspiring", "cinematic",
                                                "historical", "epic", "war", "documentary", "ominous", "dramatic"}]
            expressive = [x for x in moods if x not in {"historical", "documentary", "cinematic"}]
            fallback_query = " ".join((expressive[:2] or moods[:1] or words[:1]) + ["ambient", "music"])
        else:
            fallback_query = " ".join(words[:4])
        if settings.get("source_freesound", True):
            freesound = freesound_candidates(fallback_query, str(settings.get("freesound_token") or ""), license_mode, limit)
        if settings.get("source_openverse", True):
            remote = openverse_candidates(fallback_query, license_mode, limit)
    # AI-written SFX searches are often descriptive (for example "distant metal
    # scrape tunnel"), while audio libraries index short literal event names.
    # Retry a couple of compact event phrases before giving up.
    if kind == "sfx" and not any(item.get("preview_url") for item in local + freesound + remote):
        modifiers = {"distant", "heavy", "quiet", "loud", "soft", "dark", "echoing",
                     "approaching", "background", "sudden", "deep", "close", "nearby"}
        event_words = [x for x in re.findall(r"[a-z]+", query.lower()) if len(x) > 2 and x not in modifiers]
        variants = []
        if len(event_words) >= 2:
            variants.extend((" ".join(event_words[-2:]), " ".join(event_words[:2])))
        variants.extend(reversed(event_words))
        for compact_query in dict.fromkeys(x for x in variants if x and x != fallback_query):
            compact_freesound = freesound_candidates(compact_query, str(settings.get("freesound_token") or ""), license_mode, limit) \
                if settings.get("source_freesound", True) else []
            compact_remote = openverse_candidates(compact_query, license_mode, limit) \
                if settings.get("source_openverse", True) else []
            if compact_freesound or compact_remote:
                freesound, remote = compact_freesound, compact_remote
                break
    # Prefer a reasonably matching cached/local asset over a slightly better
    # remote result: it is instant, reproducible, and carries no new license risk.
    def ranking(item: dict[str, Any]) -> float:
        score = float(item.get("score", 0)) + (24 if item.get("provider") == "Local Library" else 0)
        duration = float(item.get("duration") or 0)
        if kind == "sfx" and duration:
            score += 14 if duration <= 12 else 6 if duration <= 25 else -8 if duration <= 60 else -24
        return score
    automatic = sorted(local + freesound + remote,
                  key=ranking,
                  reverse=True)[:max(10, limit)]
    enabled = {name: settings.get("source_" + name, False) for name in
               ("pixabay", "mixkit", "zapsplat", "youtube_audio_library")}
    return automatic + assisted_candidates(query, kind, enabled)


def safe_name(value: str) -> str:
    name = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")[:70]
    return name or "audio_asset"


def download_asset(asset: dict[str, Any], kind: str) -> dict[str, Any]:
    if asset.get("local_path"):
        return asset
    url = asset.get("download_url") or asset.get("preview_url")
    if not url or not url.lower().startswith(("http://", "https://")):
        raise ValueError("No downloadable audio URL")
    parsed = urllib.parse.urlparse(url)
    ext = Path(parsed.path).suffix.lower()
    if ext not in (".mp3", ".wav", ".ogg", ".flac", ".m4a"):
        ext = ".mp3"
    target_dir = MUSIC_DIR if kind == "music" else SFX_DIR
    target = target_dir / (safe_name(asset.get("title", "audio")) + ext)
    req = urllib.request.Request(url, headers={"User-Agent": "AutoSoundDirector/1.0"})
    with urllib.request.urlopen(req, timeout=45, context=SSL_CONTEXT) as response:
        data = response.read(60 * 1024 * 1024 + 1)
    if len(data) > 60 * 1024 * 1024:
        raise ValueError("Audio asset is larger than the 60 MB safety limit")
    target.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    result = dict(asset)
    result["local_path"] = str(target)
    result["preview_url"] = "/media?path=" + urllib.parse.quote(str(target))
    with db() as conn:
        conn.execute("""INSERT OR REPLACE INTO assets
          (sha256,title,creator,license,source_url,local_path,kind,query)
          VALUES (?,?,?,?,?,?,?,?)""",
          (digest, asset.get("title"), asset.get("creator"), asset.get("license"),
           asset.get("source_url"), str(target), kind, asset.get("query", "")))
    return result


def import_manual_asset(data: bytes, filename: str, kind: str, metadata: dict[str, Any]) -> dict[str, Any]:
    if not data or len(data) > 100 * 1024 * 1024:
        raise ValueError("Imported audio must be between 1 byte and 100 MB")
    ext = Path(filename).suffix.lower()
    if ext not in (".mp3", ".wav", ".ogg", ".flac", ".m4a"):
        raise ValueError("Choose an MP3, WAV, OGG, FLAC or M4A audio file")
    signatures = {".wav": data[:4] == b"RIFF", ".ogg": data[:4] == b"OggS", ".flac": data[:4] == b"fLaC",
                  ".m4a": b"ftyp" in data[:32], ".mp3": data[:3] == b"ID3" or (len(data) > 1 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0)}
    if not signatures.get(ext, False):
        raise ValueError("The selected file does not appear to be valid audio")
    provider = safe_name(str(metadata.get("provider") or "manual"))
    target_dir = DATA / "downloads" / provider
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / (safe_name(str(metadata.get("title") or Path(filename).stem)) + ext)
    digest = hashlib.sha256(data).hexdigest()
    if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() != digest:
        target = target.with_stem(target.stem + "_" + digest[:8])
    target.write_bytes(data)
    result = {"provider": metadata.get("provider") or "Manual import",
              "title": metadata.get("title") or Path(filename).stem.replace("_", " ").title(),
              "creator": metadata.get("creator") or "Unknown", "license": metadata.get("license") or "Verify before publishing",
              "source_url": metadata.get("source_url") or "", "preview_url": "/file?path=" + urllib.parse.quote(str(target)),
              "download_url": "", "local_path": str(target), "score": int(metadata.get("score") or 80),
              "automatic": False, "query": metadata.get("query") or ""}
    with db() as conn:
        conn.execute("""INSERT OR REPLACE INTO assets
          (sha256,title,creator,license,source_url,local_path,kind,query) VALUES (?,?,?,?,?,?,?,?)""",
          (digest, result["title"], result["creator"], result["license"], result["source_url"],
           str(target), kind, result["query"]))
    return result


def relative_audio_path(path: str) -> str:
    p = Path(path).resolve()
    try:
        return p.relative_to(ROOT).as_posix()
    except ValueError as exc:
        raise ValueError(f"Audio files must be stored under {ROOT}") from exc


def render_dialogue_markup(text: str, plan: dict[str, Any]) -> str:
    rendered = text.strip()
    cast = {str(c.get("id")): c for c in plan.get("cast", [])}
    dialogues = sorted(plan.get("dialogues", []), key=lambda x: int(x.get("start", -1)), reverse=True)
    for dialogue in dialogues:
        quote = str(dialogue.get("quote") or "")
        if not quote:
            continue
        start = int(dialogue.get("start", -1))
        end = int(dialogue.get("end", -1))
        if start < 0 or end <= start or rendered[start:end].lower() != quote.lower():
            matches = list(re.finditer(re.escape(quote), rendered, re.I))
            if not matches:
                continue
            start, end = matches[-1].span()
        actor = cast.get(str(dialogue.get("speaker_id")), {})
        voice = str(actor.get("voice_id") or "").strip()
        speed = max(0.85, min(1.10, float(dialogue.get("speed", actor.get("speed", 0.96)))))
        voice_cmd = '{{voice "' + voice.replace('"', '') + '"}}\n' if voice else ""
        design_cmd = ""
        if actor.get("voice_mode") == "design":
            engine = str(plan.get("engine_id") or "chatterbox")
            if engine == "qwen":
                instruction = str(actor.get("design_prompt") or actor.get("voice_style") or "Natural restrained character voice")
                design_cmd = '{{cmd\n"instruct": ' + json.dumps(instruction, ensure_ascii=False) + '\n}}\n'
            elif engine == "omnivoice":
                items = []
                gender = str(actor.get("gender") or "").lower()
                if gender in ("male", "female"):
                    items.append(gender)
                age = str(actor.get("age_style") or "").lower().replace("_", " ")
                age = {"adult": "young adult", "mature": "middle-aged", "ancient": "elderly"}.get(age, age)
                if age in ("child", "teenager", "young adult", "middle-aged", "elderly"):
                    items.append(age)
                style = (str(actor.get("design_prompt") or "") + " " + str(actor.get("voice_style") or "")).lower()
                items.append("low pitch" if any(x in style for x in ("deep", "low pitch", "dark")) else "high pitch" if "high pitch" in style else "moderate pitch")
                if "whisper" in style:
                    items.append("whisper")
                instruction = ", ".join(items)
                design_cmd = '{{cmd\n"instruct": ' + json.dumps(instruction, ensure_ascii=False) + '\n}}\n'
        prefix = "{{pause 300ms}}\n" + voice_cmd + design_cmd + f"{{{{speed {speed:.2f}}}}}\n"
        suffix = "\n{{speed.normal}}\n{{voice.narrator}}\n{{pause 400ms}}"
        rendered = rendered[:start] + prefix + rendered[start:end] + suffix + rendered[end:]
    return rendered


def render_smart_narration_markup(text: str, plan: dict[str, Any]) -> str:
    """Apply conservative narrator pacing without changing voice identity.

    Chatterbox does not consume prose acting instructions directly, so Smart
    Direction is expressed with supported LTV speed and pause commands. The
    ranges are intentionally narrow to preserve long-form voice quality.
    """
    narrator = next((c for c in plan.get("cast", []) if c.get("role") == "narrator"), {})
    base_speed = max(0.90, min(1.02, float(narrator.get("speed", 0.96))))
    voice = str(narrator.get("voice_id") or "").strip().replace('"', "")
    prefix = (f'{{{{voice "{voice}"}}}}\n' if voice else "") + f"{{{{speed {base_speed:.2f}}}}}\n"
    if str(plan.get("narration_mode") or "").lower() != "smart" or narrator.get("smart_direction") is False:
        return prefix + text
    direction_plan = plan.get("narration_direction") or {}
    direction_map = {int(item.get("paragraph")): item for item in direction_plan.get("directions", [])
                     if str(item.get("paragraph", "")).isdigit()}
    if not direction_map:
        return prefix + text
    pace_offset = {"slow": -0.03, "measured": -0.015, "neutral": 0.0, "urgent": 0.02}
    chatterbox_expression = {
        "restrained": (0.52, 0.45),
        "normal": (0.60, 0.40),
        "heightened": (0.68, 0.36),
    }
    engine = str(plan.get("engine_id") or "chatterbox").lower()
    paragraphs = re.split(r"(\n\s*\n)", text.strip())
    rendered = []
    paragraph_index = 0
    for part in paragraphs:
        if not part.strip() or re.fullmatch(r"\n\s*\n", part):
            rendered.append(part)
            continue
        # Dialogue markup already contains its own per-character direction.
        if "{{voice " in part or "{{voice.narrator}}" in part:
            rendered.append(part)
            paragraph_index += 1
            continue
        direction = direction_map.get(paragraph_index, {})
        speed = max(0.90, min(1.02, base_speed + pace_offset.get(str(direction.get("pace") or "neutral"), 0.0)))
        pause = max(450, min(850, int(direction.get("pause_ms") or 550)))
        intensity = str(direction.get("intensity") or "normal").lower()
        expression_cmd = ""
        if engine == "chatterbox":
            exaggeration, cfg_weight = chatterbox_expression.get(intensity, chatterbox_expression["normal"])
            expression_cmd = ("{{cmd\n"
                              f'"exaggeration": {exaggeration:.2f},\n'
                              f'"cfg_weight": {cfg_weight:.2f}\n'
                              "}}\n")
        rendered.append(f"{{{{pause {pause}ms}}}}\n{expression_cmd}{{{{speed {speed:.2f}}}}}\n{part}\n{{{{speed {base_speed:.2f}}}}}")
        paragraph_index += 1
    return prefix + "".join(rendered)


def render_markup(text: str, plan: dict[str, Any]) -> str:
    rendered = render_dialogue_markup(text, plan)
    rendered = render_smart_narration_markup(rendered, plan)
    cues = [c for c in plan.get("cues", []) if c.get("status", "keep") == "keep" and c.get("asset")]
    music = next((c for c in cues if c.get("kind") == "music"), None)
    events = [c for c in cues if c.get("kind") == "sfx"]
    for cue in sorted(events, key=lambda x: len(x.get("anchor", "")), reverse=True):
        anchor = cue.get("anchor", "")
        path = relative_audio_path(cue["asset"]["local_path"])
        attrs = [f'id="{cue["id"]}"', "track=sfx", f'volume={int(cue.get("volume_db", -20))}db']
        if cue.get("duration"):
            attrs.append(f'duration={int(cue["duration"])}')
            attrs.extend(("fade_in=0.3", "fade_out=1"))
        if cue.get("pan"):
            attrs.append(f'pan={float(cue["pan"]):.2f}')
        command = '{{play "' + path + '" ' + " ".join(attrs) + '}}'
        match = re.search(re.escape(anchor), rendered, re.I)
        if match:
            rendered = rendered[:match.start()] + command + rendered[match.start():]
    if music:
        path = relative_audio_path(music["asset"]["local_path"])
        volume = int(music.get("volume_db", -31))
        start = '{{play "' + path + '" id="music_001" track=music loop=true volume=' + str(volume) + 'db fade_in=3 duck_on_voice=8db}}'
        rendered = start + "\n\n" + rendered + "\n\n{{stop id=\"music_001\" fade_out=3}}"
    return rendered + "\n"


def export_project(title: str, text: str, plan: dict[str, Any], project_id: int | None = None,
                   run_id: int | None = None) -> dict[str, Any]:
    slug = safe_name(title or "autosound_project")
    project_dir = PROJECTS / slug
    project_dir.mkdir(parents=True, exist_ok=True)
    markup = render_markup(text, plan)
    txt_path = ROOT / "data" / f"{slug}_auto_audio.txt"
    plan_path = project_dir / "sound_plan.json"
    credits_path = project_dir / "credits.txt"
    txt_path.write_text(markup, encoding="utf-8")
    plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    credit_lines = ["AutoSound Director asset credits", ""]
    for cue in plan.get("cues", []):
        asset = cue.get("asset") or {}
        if asset:
            credit_lines.extend([
                asset.get("title", "Untitled"),
                f"Creator: {asset.get('creator', 'Unknown')}",
                f"License: {asset.get('license', 'Unknown')}",
                f"Source: {asset.get('source_url', '')}", ""
            ])
    credits_path.write_text("\n".join(credit_lines), encoding="utf-8")
    with db() as conn:
        if project_id and run_id:
            conn.execute("""UPDATE runs SET title=?,source_text=?,output_path=?,plan_json=?,
                            updated_at=CURRENT_TIMESTAMP WHERE id=? AND project_id=?""",
                         (title, text, str(txt_path), json.dumps(plan, ensure_ascii=False), run_id, project_id))
            conn.execute("UPDATE projects SET updated_at=CURRENT_TIMESTAMP WHERE id=?", (project_id,))
        else:
            cur = conn.execute("""INSERT INTO projects(title,source_path,output_path,plan_json,source_text,draft_json,updated_at)
                                  VALUES(?,?,?,?,?,?,CURRENT_TIMESTAMP)""",
                               (title, "", "", "{}", "", "{}"))
            project_id = cur.lastrowid
            cur = conn.execute("""INSERT INTO runs(project_id,title,source_text,output_path,plan_json,draft_json,updated_at)
                                  VALUES(?,?,?,?,?,?,CURRENT_TIMESTAMP)""",
                               (project_id, "Run 1", text, str(txt_path), json.dumps(plan, ensure_ascii=False), "{}"))
            run_id = cur.lastrowid
    return {"markup": str(txt_path), "plan": str(plan_path), "credits": str(credits_path),
            "project_id": project_id, "run_id": run_id}
