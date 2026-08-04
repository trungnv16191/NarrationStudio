from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
import time
from typing import Any


def _request(url: str, api_key: str, method: str = "GET", payload: dict[str, Any] | None = None,
             timeout: int = 120) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"AI server returned HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Cannot connect to AI server: {exc.reason}") from exc


def list_models(base_url: str, api_key: str) -> list[str]:
    result = _request(base_url.rstrip("/") + "/models", api_key, timeout=20)
    return sorted({str(item.get("id", "")).strip() for item in result.get("data", []) if item.get("id")})


def model_capabilities(model: str) -> dict[str, Any]:
    name = str(model or "").lower()
    reasoning = any(x in name for x in ("thinking", "reasoning", "o1", "o3", "o4"))
    family = "claude" if "claude" in name else "gemini" if "gemini" in name else \
             "openai" if any(x in name for x in ("gpt", "o1", "o3", "o4")) else "openai-compatible"
    return {"family": family, "reasoning": reasoning, "temperature": not reasoning,
            "json_mode": family == "openai" and not reasoning, "structured_output": False,
            "endpoint": "chat/completions",
            "recommended": any(x in name for x in ("gpt-5.6-sol", "claude-opus", "claude-sonnet"))}


def _chat_completion(base_url: str, api_key: str, model: str, messages: list[dict[str, str]],
                     max_tokens: int, temperature: float = 0.2, timeout: int = 240) -> dict[str, Any]:
    payload: dict[str, Any] = {"model": model, "messages": messages, "max_tokens": max_tokens}
    if model_capabilities(model)["temperature"]:
        payload["temperature"] = temperature
    attempts = [payload, {"model": model, "messages": messages, "max_tokens": max_tokens}]
    last_error: Exception | None = None
    for candidate in attempts:
        try:
            return _request(base_url.rstrip("/") + "/chat/completions", api_key, "POST", candidate, timeout=timeout)
        except RuntimeError as exc:
            last_error = exc
            if "HTTP 400" not in str(exc) and "HTTP 422" not in str(exc):
                raise
    raise last_error or RuntimeError("AI model request failed")


def test_model_compatibility(base_url: str, api_key: str, model: str) -> dict[str, Any]:
    started = time.perf_counter()
    caps = model_capabilities(model)
    messages = [{"role": "system", "content": "Return only one JSON object. No markdown."},
                {"role": "user", "content": 'Return JSON with status "ok" and integer value 7.'}]
    try:
        response = _chat_completion(base_url, api_key, model, messages, 120, 0.0, 60)
        choices = response.get("choices") or []
        if not choices:
            raise RuntimeError("Model returned no choices")
        parsed = _json_object(str(choices[0].get("message", {}).get("content", "")))
        valid = str(parsed.get("status", "")).lower() == "ok" and int(parsed.get("value", 0)) == 7
        return {"ok": valid, "grade": "fully-compatible" if valid else "fallback-parser",
                "model": model, "capabilities": caps,
                "latency_ms": round((time.perf_counter() - started) * 1000),
                "message": "Ready for AutoSound analysis" if valid else "JSON validation failed"}
    except Exception as exc:
        return {"ok": False, "grade": "not-compatible", "model": model, "capabilities": caps,
                "latency_ms": round((time.perf_counter() - started) * 1000), "message": str(exc)}


def _json_object(raw: str) -> dict[str, Any]:
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I | re.S).strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        start, end = raw.find("{"), raw.rfind("}")
        if start >= 0 and end > start:
            return json.loads(raw[start:end + 1])
        raise RuntimeError("AI response did not contain a valid JSON sound plan")


def analyze_with_ai(text: str, requested_style: str, density: str, settings: dict[str, Any]) -> dict[str, Any]:
    base_url = str(settings.get("ai_base_url") or "").strip().rstrip("/")
    api_key = str(settings.get("ai_api_key") or "").strip()
    model = str(settings.get("ai_model") or "gpt-5.6-sol").strip()
    if not base_url or not model:
        raise RuntimeError("AI Director endpoint or model is not configured")
    system = """You are an expert podcast sound director and voice casting editor. Analyze an English narration and return ONLY one valid JSON object.
Choose restrained, editorially appropriate background music and sound effects. Never add an SFX merely because a noun appears: it must improve the scene. Avoid sounds over important spoken words. Search queries must be concise English phrases suitable for Freesound, Pixabay, Mixkit, ZapSplat and YouTube Audio Library.
Schema: {"style":"string","suggested_style":"string","style_confidence":0,"style_reason":"string","density":"Low|Medium|High","scenes":[{"title":"short scene title","start_anchor":"exact opening quote","end_anchor":"exact closing quote","purpose":"setup|development|turning_point|climax|resolution","tone":"restrained description"}],"cast":[{"id":"narrator|short_id","name":"Narrator|character name","role":"narrator|character","gender":"male|female|neutral|unknown","age_style":"young|adult|mature|unknown","voice_style":"calm storyteller","speed":0.96,"preferred_engine":"qwen|chatterbox|omnivoice|kokoro|piper"}],"dialogues":[{"speaker_id":"short_id","quote":"exact complete dialogue text as it appears in the script","emotion":"restrained fear","speed":0.94}],"cues":[{"kind":"music|sfx","title":"string","query":"string","anchor":"exact short quote from script, empty only for music","confidence":0,"intensity":"subtle|normal|prominent","duration":null}]}
Rules: always include narrator in cast. Detect only genuine spoken dialogue, including text inside quotation marks or clearly labelled screenplay dialogue. Every dialogue quote must occur verbatim and identify a consistent speaker. Do not classify quoted titles or cited phrases as dialogue. Use restrained emotions and speed 0.85..1.10. Exactly one music cue starting at 0; SFX anchors must occur verbatim in the script; confidence is 0-100. Do not choose dB values: choose only subtle, normal or prominent intensity; the audio engine performs loudness normalization. For Low density use about 0.5-0.9 SFX per narrated minute, Medium 1-1.5, High 2-3, but quality beats quantity."""
    if settings.get("narration_only"):
        system += """
Narration-only override: do not design music or sound effects. Return cues as an empty array. Focus all analysis on narrator delivery, genuine character dialogue, consistent casting, restrained emotion, pacing, and exact source-text quotes."""
    user_task = ("TASK: Analyze the script as an expert podcast sound director using every rule and the exact JSON schema above. "
                 "Return ONLY the completed JSON object; do not ask what to do, explain, or use Markdown.\n"
                 f"Requested style: {requested_style or 'Auto'}\nDensity: {density or 'Low'}\n\nSCRIPT:\n{text}\n\n"
                 "Now perform the TASK and return ONLY one valid JSON object.")
    # This proxy route currently drops system-role content for Claude Opus 4.8.
    # Mirror the schema into the user turn only for that model family.
    if "claude-opus-4-8" in model.lower():
        user_task = system + "\n\n" + user_task
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user_task}]
    response = _chat_completion(base_url, api_key, model, messages, 10000, 0.2, 240)
    choices = response.get("choices") or []
    if not choices:
        raise RuntimeError("AI server returned no choices")
    plan = _json_object(choices[0].get("message", {}).get("content", ""))
    word_count = len(re.findall(r"\b[\w'-]+\b", text))
    estimated_seconds = round(word_count / 145 * 60)
    normalized = []
    music_count = sfx_count = 0
    for raw in plan.get("cues", []):
        kind = "music" if str(raw.get("kind", "")).lower() == "music" else "sfx"
        anchor = "" if kind == "music" else str(raw.get("anchor") or "").strip()
        if kind == "sfx" and (not anchor or anchor.lower() not in text.lower()):
            continue
        if kind == "music":
            music_count += 1
            if music_count > 1:
                continue
            cue_id, time_hint = "music_001", 0
        else:
            sfx_count += 1
            cue_id = f"sfx_{sfx_count:03d}"
            idx = text.lower().find(anchor.lower())
            time_hint = round(len(re.findall(r"\b[\w'-]+\b", text[:max(0, idx)])) / 145 * 60)
        normalized.append({"id": cue_id, "kind": kind, "title": str(raw.get("title") or raw.get("query") or kind).strip(),
                           "query": str(raw.get("query") or raw.get("title") or "").strip(), "anchor": anchor,
                           "time_hint": time_hint, "confidence": max(0, min(100, int(raw.get("confidence", 80)))),
                           "intensity": str(raw.get("intensity") or "normal").lower() if str(raw.get("intensity") or "normal").lower() in {"subtle", "normal", "prominent"} else "normal",
                           "volume_db": -8 if kind == "music" else 0,
                           "duration": raw.get("duration"), "pan": 0.0, "status": "keep", "asset": None})
    if not any(c["kind"] == "music" for c in normalized):
        normalized.insert(0, {"id": "music_001", "kind": "music", "title": f"{plan.get('suggested_style', 'Cinematic')} Bed",
                              "query": "cinematic documentary ambient instrumental no vocals", "anchor": "", "time_hint": 0,
                              "confidence": 75, "volume_db": -8, "duration": None, "pan": 0.0, "status": "keep", "asset": None})
    plan["cues"] = normalized
    plan["word_count"] = word_count
    plan["estimated_seconds"] = estimated_seconds
    plan["density"] = plan.get("density") or density or "Low"
    plan["style"] = plan.get("style") or plan.get("suggested_style") or requested_style or "Cinematic"
    plan["suggested_style"] = plan.get("suggested_style") or plan["style"]
    plan["style_confidence"] = max(0, min(100, int(plan.get("style_confidence", 80))))
    plan["style_reason"] = str(plan.get("style_reason") or "AI-selected for the narration tone")
    cast = [{"id": "narrator", "name": "Narrator", "role": "narrator", "gender": "unknown",
             "age_style": "adult", "voice_style": "natural storyteller", "speed": 0.96, "voice_id": ""}]
    seen = {"narrator"}
    for raw in plan.get("cast", []):
        cid = re.sub(r"[^a-z0-9_]+", "_", str(raw.get("id") or raw.get("name") or "character").lower()).strip("_")
        if not cid or cid in seen or cid == "narrator":
            continue
        seen.add(cid)
        cast.append({"id": cid, "name": str(raw.get("name") or cid.replace("_", " ").title()), "role": "character",
                     "gender": str(raw.get("gender") or "unknown"), "age_style": str(raw.get("age_style") or "unknown"),
                     "voice_style": str(raw.get("voice_style") or "natural character"),
                     "speed": max(0.85, min(1.10, float(raw.get("speed", 0.96)))), "voice_id": "",
                     "engine_id": str(raw.get("preferred_engine") or "chatterbox")})
    dialogues = []
    occupied = []
    for raw in plan.get("dialogues", []):
        quote = str(raw.get("quote") or "").strip()
        speaker = re.sub(r"[^a-z0-9_]+", "_", str(raw.get("speaker_id") or "").lower()).strip("_")
        if not quote or speaker not in seen:
            continue
        match = re.search(re.escape(quote), text, re.I)
        if not match or any(not (match.end() <= a or match.start() >= b) for a, b in occupied):
            continue
        occupied.append((match.start(), match.end()))
        dialogues.append({"id": f"dialogue_{len(dialogues)+1:03d}", "speaker_id": speaker, "quote": text[match.start():match.end()],
                          "emotion": str(raw.get("emotion") or "natural"),
                          "speed": max(0.85, min(1.10, float(raw.get("speed", next(c["speed"] for c in cast if c["id"] == speaker))))),
                          "start": match.start(), "end": match.end()})
    plan["cast"] = cast
    plan["dialogues"] = sorted(dialogues, key=lambda x: x["start"])
    plan["dialogue_mode"] = bool(dialogues)
    scenes = []
    cursor = 0
    for index, raw in enumerate(plan.get("scenes", [])):
        start_anchor = str(raw.get("start_anchor") or "").strip()
        end_anchor = str(raw.get("end_anchor") or "").strip()
        start = text.lower().find(start_anchor.lower(), cursor) if start_anchor else -1
        if start < 0:
            continue
        end_start = text.lower().find(end_anchor.lower(), start) if end_anchor else -1
        end = end_start + len(end_anchor) if end_start >= 0 else len(text)
        if end <= start:
            continue
        scenes.append({"id": f"scene_{len(scenes)+1:03d}", "index": len(scenes),
                       "title": str(raw.get("title") or f"Scene {len(scenes)+1}")[:120],
                       "start": start, "end": end, "start_anchor": text[start:start+len(start_anchor)],
                       "end_anchor": text[end-len(end_anchor):end] if end_anchor else "",
                       "purpose": str(raw.get("purpose") or "development")[:40],
                       "tone": str(raw.get("tone") or "natural")[:120]})
        cursor = end
    if not scenes and text.strip():
        scenes = [{"id": "scene_001", "index": 0, "title": "Full narration", "start": 0,
                   "end": len(text), "start_anchor": text[:80], "end_anchor": text[-80:],
                   "purpose": "development", "tone": str(plan.get("style") or "natural")}]
    plan["scenes"] = scenes
    plan["ai_model"] = model
    plan["analysis_provider"] = "AI Director"
    return plan


def analyze_narration_directions(text: str, settings: dict[str, Any]) -> dict[str, Any]:
    """Ask the configured AI model for conservative paragraph-level narration direction."""
    base_url = str(settings.get("ai_base_url") or "").strip().rstrip("/")
    api_key = str(settings.get("ai_api_key") or "").strip()
    model = str(settings.get("ai_model") or "gpt-5.6-sol").strip()
    if not base_url or not model:
        raise RuntimeError("AI Director endpoint or model is not configured")
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
    indexed = "\n\n".join(f"[{i}] {p}" for i, p in enumerate(paragraphs))
    system = """You are a senior English audiobook director. Read the entire script for narrative arc, not isolated keywords.
Return ONLY valid JSON: {"overall":"short direction","directions":[{"paragraph":0,"pace":"slow|measured|neutral|urgent","pause_ms":550,"intensity":"restrained|normal|heightened","reason":"brief contextual reason"}]}.
Give exactly one entry for every numbered paragraph. Preserve one narrator identity. Direct only subtle pacing suitable for a premium long-form historical documentary: no theatrical overacting. Use slow for solemn revelations, measured for reflective or complex ideas, urgent only for genuine action/climax, otherwise neutral. pause_ms must be 450..850. Decisions must reflect the surrounding paragraphs and overall arc."""
    response = _chat_completion(base_url, api_key, model,
                                [{"role": "system", "content": system},
                                 {"role": "user", "content": indexed}],
                                9000, 0.15, 300)
    choices = response.get("choices") or []
    if not choices:
        raise RuntimeError("AI server returned no narration directions")
    raw = _json_object(str(choices[0].get("message", {}).get("content", "")))
    valid_paces = {"slow", "measured", "neutral", "urgent"}
    directions = []
    seen = set()
    for item in raw.get("directions", []):
        try:
            index = int(item.get("paragraph"))
        except (TypeError, ValueError):
            continue
        if index < 0 or index >= len(paragraphs) or index in seen:
            continue
        seen.add(index)
        pace = str(item.get("pace") or "neutral").lower()
        directions.append({"paragraph": index,
                           "pace": pace if pace in valid_paces else "neutral",
                           "pause_ms": max(450, min(850, int(item.get("pause_ms") or 550))),
                           "intensity": str(item.get("intensity") or "normal")[:30],
                           "reason": str(item.get("reason") or "AI narrative direction")[:240]})
    if len(directions) != len(paragraphs):
        missing = sorted(set(range(len(paragraphs))) - seen)
        raise RuntimeError(f"AI direction plan incomplete: missing {len(missing)} paragraph(s)")
    return {"model": model, "overall": str(raw.get("overall") or "Restrained long-form narration"),
            "paragraph_count": len(paragraphs), "directions": sorted(directions, key=lambda x: x["paragraph"])}


def analyze_narration_directions_local(text: str) -> dict[str, Any]:
    """Create a complete conservative direction plan when no AI endpoint is available."""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
    directions = []
    for index, paragraph in enumerate(paragraphs):
        lowered = paragraph.lower()
        urgent = bool(re.search(r"\b(suddenly|ran|rushed|attack|danger|escape|exploded|shouted)\b", lowered))
        solemn = bool(re.search(r"\b(died|death|grief|lost|memorial|silence|never again)\b", lowered))
        reflective = len(paragraph) > 420 or bool(re.search(r"\b(however|therefore|remember|realized|understood|history)\b", lowered))
        if urgent:
            pace, pause, intensity, reason = "urgent", 450, "heightened", "Action or immediate danger"
        elif solemn:
            pace, pause, intensity, reason = "slow", 750, "restrained", "Solemn or emotionally weighty passage"
        elif reflective:
            pace, pause, intensity, reason = "measured", 650, "restrained", "Reflective or information-dense passage"
        else:
            pace, pause, intensity, reason = "neutral", 550, "normal", "Natural long-form narration"
        directions.append({"paragraph": index, "pace": pace, "pause_ms": pause,
                           "intensity": intensity, "reason": reason})
    return {"model": "Local Direction Rules", "overall": "Consistent, restrained English narration",
            "paragraph_count": len(paragraphs), "directions": directions}


def match_cast_with_ai(cast: list[dict[str, Any]], voices: list[dict[str, Any]], settings: dict[str, Any]) -> dict[str, Any]:
    """Match recurring story characters to installed voices using the configured AI model."""
    base_url = str(settings.get("ai_base_url") or "").strip().rstrip("/")
    api_key = str(settings.get("ai_api_key") or "").strip()
    model = str(settings.get("ai_model") or "gpt-5.6-sol").strip()
    characters = [c for c in cast if c.get("role") in ("narrator", "character")]
    available = [{k: v.get(k, "") for k in ("id", "name", "language", "gender", "age_style", "voice_style", "short_description")}
                 for v in voices if v.get("installed", True)]
    if not characters or not available:
        return {"assignments": [], "ai_model": model}
    system = """You are a meticulous English audio-drama casting director. Match each character to exactly one installed reference voice.
Return ONLY JSON: {"assignments":[{"character_id":"id","voice_name":"exact installed voice name","score":0,"reason":"short concrete reason","design_prompt":"one concise production-ready voice blueprint covering apparent age, pitch, timbre, cadence, accent, energy and acting restraint"}]}.
Treat the narrator as the stable anchor voice. Keep it authoritative and highly consistent; make recurring character voices clearly distinguishable from it and from one another.
Use gender, age, dramatic function, personality and requested voice style. Prefer natural storytelling over exaggerated novelty voices. Avoid assigning the same voice to multiple important characters when alternatives fit. Use only exact voice names from the supplied catalog. Never assign a narrator unless it is included as a character."""
    messages = [{"role": "system", "content": system},
                {"role": "user", "content": "CHARACTERS:\n" + json.dumps(characters, ensure_ascii=False) +
                 "\n\nINSTALLED VOICES:\n" + json.dumps(available, ensure_ascii=False)}]
    response = _chat_completion(base_url, api_key, model, messages, 3000, 0.15, 180)
    choices = response.get("choices") or []
    if not choices:
        raise RuntimeError("AI server returned no casting choices")
    result = _json_object(choices[0].get("message", {}).get("content", ""))
    valid_characters = {str(c.get("id")) for c in characters}
    voice_names = {str(v.get("name")): v for v in available}
    normalized = []
    for item in result.get("assignments", []):
        cid, name = str(item.get("character_id") or ""), str(item.get("voice_name") or "")
        if cid not in valid_characters or name not in voice_names:
            continue
        normalized.append({"character_id": cid, "voice_name": name,
                           "voice_id": voice_names[name].get("id", ""),
                           "score": max(0, min(100, int(item.get("score", 80)))),
                           "reason": str(item.get("reason") or "Best match for the character profile"),
                           "design_prompt": str(item.get("design_prompt") or "Natural, consistent English character voice with restrained acting")})
    return {"assignments": normalized, "ai_model": model}
