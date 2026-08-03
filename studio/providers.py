from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
import ssl
from typing import Any

try:
    import certifi
    SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    SSL_CONTEXT = ssl.create_default_context()


def _tokens(value: str) -> set[str]:
    stop = {"the", "and", "for", "with", "from", "sound", "effect", "audio"}
    return {x for x in re.findall(r"[a-z0-9]+", value.lower()) if len(x) > 2 and x not in stop}


def freesound_candidates(query: str, token: str, license_mode: str, limit: int = 8) -> list[dict[str, Any]]:
    if not token:
        return []
    license_filter = 'license:"Creative Commons 0"' if license_mode == "CC0 only" else \
        'license:("Creative Commons 0" OR "Attribution")'
    params = urllib.parse.urlencode({
        "query": query,
        "filter": f"{license_filter} is_explicit:false",
        "fields": "id,name,tags,username,license,url,previews,duration,num_downloads,avg_rating,type,score",
        "page_size": min(30, max(3, limit)),
        "sort": "score",
    })
    req = urllib.request.Request("https://freesound.org/apiv2/search/?" + params,
                                 headers={"Authorization": f"Token {token}", "User-Agent": "AutoSoundDirector/2.1"})
    try:
        with urllib.request.urlopen(req, timeout=25, context=SSL_CONTEXT) as response:
            payload = json.load(response)
    except Exception:
        return []
    q = _tokens(query)
    rows = []
    for item in payload.get("results", []):
        previews = item.get("previews") or {}
        preview = previews.get("preview-hq-mp3") or previews.get("preview-lq-mp3") or ""
        if not preview:
            continue
        tags = " ".join(item.get("tags") or [])
        overlap = len(q & _tokens(str(item.get("name", "")) + " " + tags))
        popularity = min(8, int(item.get("num_downloads") or 0) // 1000)
        rating = min(5, round(float(item.get("avg_rating") or 0)))
        rows.append({"provider": "Freesound", "provider_id": item.get("id"),
                     "title": item.get("name") or "Freesound audio", "creator": item.get("username") or "Unknown",
                     "license": item.get("license") or "Unknown", "source_url": item.get("url") or "",
                     "preview_url": preview, "download_url": preview, "local_path": "",
                     "duration": item.get("duration"), "score": min(98, 63 + overlap * 7 + popularity + rating),
                     "automatic": True})
    return sorted(rows, key=lambda x: x["score"], reverse=True)[:limit]


def assisted_candidates(query: str, kind: str, enabled: dict[str, bool]) -> list[dict[str, Any]]:
    q = urllib.parse.quote_plus(query)
    slug = re.sub(r"[^a-z0-9]+", "-", query.lower()).strip("-")
    sources = [
        ("Pixabay", f"https://pixabay.com/sound-effects/search/{urllib.parse.quote(query)}/", "Pixabay Content License"),
        ("Mixkit", f"https://mixkit.co/free-sound-effects/?q={q}", "Mixkit Free License"),
        ("ZapSplat", f"https://www.zapsplat.com/?s={q}&post_type=music", "Verify item license"),
        ("YouTube Audio Library", "https://www.youtube.com/audiolibrary", "YouTube Audio Library / verify attribution"),
    ]
    rows = []
    for i, (provider, url, license_name) in enumerate(sources):
        key = provider.lower().replace(" ", "_")
        if not enabled.get(key, False):
            continue
        rows.append({"provider": provider, "title": f"Search {provider}: {query}", "creator": "Choose on source site",
                     "license": license_name, "source_url": url, "preview_url": "", "download_url": "",
                     "local_path": "", "score": 58 - i, "automatic": False, "assisted": True,
                     "query": query, "kind": kind, "slug": slug})
    return rows


def source_status(settings: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"id": "local", "name": "Local Library", "mode": "Automatic", "status": "Ready", "enabled": settings.get("source_local", True)},
        {"id": "freesound", "name": "Freesound", "mode": "Automatic", "status": "Connected" if settings.get("freesound_token") else "Token required", "enabled": settings.get("source_freesound", True)},
        {"id": "openverse", "name": "Openverse", "mode": "Automatic", "status": "Ready", "enabled": settings.get("source_openverse", True)},
        {"id": "pixabay", "name": "Pixabay", "mode": "Assisted", "status": "Persistent browser", "enabled": settings.get("source_pixabay", True), "can_open": True},
        {"id": "mixkit", "name": "Mixkit", "mode": "Assisted", "status": "Persistent browser", "enabled": settings.get("source_mixkit", True), "can_open": True},
        {"id": "zapsplat", "name": "ZapSplat", "mode": "Assisted", "status": "Login once", "enabled": settings.get("source_zapsplat", False), "can_open": True},
        {"id": "youtube_audio_library", "name": "YouTube Audio Library", "mode": "Assisted", "status": "Login once", "enabled": settings.get("source_youtube_audio_library", False), "can_open": True},
    ]
