# Changelog

## 2.4.4 - 2026-08-04

- Add a Claude Opus 4.8 prompt adapter for OpenAI-compatible proxies that drop system-role content.
- Repeat the analysis task explicitly in the user turn so long-script requests return the required JSON plan.

## 2.4.3 - 2026-08-04

- Rehydrate saved Project Voice Bible assignments when opening a production.
- Keep the global engine and narrator selector synchronized for single-narrator projects.

## 2.4.2 - 2026-08-03

- Make background launch silent by default; a browser opens only with the explicit `-OpenBrowser` option.
- Change the watchdog to monitor TCP port 8776 directly and restart the hidden server without opening a browser.

## 2.4.1 - 2026-08-03

- Make the Chatterbox chunk limit effective instead of silently capping every request at 300 characters.
- Set the verified RTX 3060 quality/performance default to 500 characters while allowing larger experimental values.
- Preserve CUDA/float16 review when Quality First is applied instead of reverting Faster Whisper to CPU/int8.

## 2.4.0 - 2026-08-03

- Add an automatic RTX performance profile for NVIDIA GPUs with at least 8 GB VRAM.
- Run Faster Whisper review on CUDA float16 when supported.
- Resolve CUDA runtime DLLs from installed local engine dependencies without writing system paths.
- Increase the tested Chatterbox chunk size from 200 to 300 characters to reduce per-segment overhead.
- Start EngineHost and voice workers at Above Normal Windows priority.

## 2.3.2 - 2026-08-03

- Allow a manually selected fixed Chatterbox narrator in dialogue projects.
- Keep Qwen VoiceDesign as the automatic default without overriding explicit per-role choices.
- Refresh casting modes and installed voices correctly when a role's engine changes.
- Support mixed casts such as Chatterbox narrator plus Qwen-designed characters.

## 2.3.1 - 2026-08-03

- Delete multi-engine generation-history entries through the same UI as regular jobs.
- Preserve rendered audio unless **Delete MP3 files too** is explicitly selected.
- Reject deletion of an active multi-engine generation job.

## 2.3.0 - 2026-08-03

- Add a dedicated Project manager for all child Productions.
- Open a specific Production from its Project without silently selecting the latest one.
- Delete individual Productions while preserving the Project Voice Bible and generated audio.
- Add Production status, word count, output state, updated time, and responsive management cards.

## 2.2.1 - 2026-08-03

- Make in-place installation merge Studio files correctly without nesting directories.
- Add no-launch and no-shortcut modes for unattended installation and diagnostics.

## 2.2.0 - 2026-08-03

- Establish Narration Studio as an independently versioned distribution.
- Add Project-first home page and multiple Production Runs per project.
- Add AI script direction, cast planning, Voice Bible, resume, retry, and review workflow.
- Add Qwen3 TTS VoiceDesign 1.7B without a base voice identity.
- Route dialogue casts, including the narrator, to designed Qwen voices by default.
- Add a drive-contained Windows bootstrap installer, launcher, diagnostics, and optional watchdog.
- Pin and attribute the tested LocalText2Voice upstream revision.
- Fix Qwen Base cloning transcript validation.
