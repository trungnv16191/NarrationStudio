# Narration Studio

Narration Studio turns a script into a directed, consistent multi-voice production. It adds project/run organization, AI script direction, cast planning, Voice Bible reuse, Qwen VoiceDesign voices, resumable generation, and review tools on top of [LocalText2Voice](https://github.com/estebanstifli/LocalText2Voice).

## Windows quick install

Requirements:

- Windows 10 or 11, 64-bit.
- Python 3.11 or newer available through `py` or `python`.
- Internet access for installation and model downloads.
- NVIDIA GPU is strongly recommended for Qwen3 TTS; CPU mode is possible but slow.
- At least 25 GB free for the application and one large TTS model. Keep more free space when installing several engines.

Steps:

1. Open the latest GitHub Release and download its **Source code (zip)**, or use **Code > Download ZIP** on the repository page.
2. Extract the ZIP to a temporary folder.
3. Double-click `Install.cmd`.
4. Choose a dedicated folder such as `D:\NarrationStudio`.
5. Start the application from the desktop shortcut.
6. Open the engine settings and install `Qwen3 TTS VoiceDesign 1.7B` when designed character voices are required.

The installer downloads the pinned upstream LocalText2Voice source, applies this project's tested integration, creates a private virtual environment, installs dependencies, and starts the local web application at <http://127.0.0.1:8776/>.

## Storage policy

Application-controlled content is redirected below the selected installation folder:

| Content | Location |
| --- | --- |
| Source and virtual environment | `repo` |
| Models and Hugging Face cache | `data\huggingface`, `data\models` |
| Torch/CUDA and Python caches | `data` |
| Temporary files and logs | `data\temp`, `data\logs` |
| Projects and generated audio | `projects`, `output` |

Windows itself and an already-installed Python interpreter can still read system files from `C:\Windows` and the Python installation folder. A desktop shortcut and, when enabled, a Task Scheduler registration are Windows metadata and may be stored by Windows on drive C. Narration Studio does not intentionally store models, projects, audio, caches, or temporary application data there.

## Recommended voice workflow

- Narrator-only scripts may use Chatterbox Turbo with one locked reference identity.
- Scripts containing dialogue default the whole cast, including the narrator, to Qwen VoiceDesign.
- VoiceDesign creates identities directly from each design prompt; it does not require a Base voice identity or reference recording.
- Voice Bible entries are scoped to a project so recurring roles stay consistent across that project's production runs.

## Diagnostics

From PowerShell in the installation folder:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\runtime\Doctor.ps1
```

Logs are stored under `data\logs`. The local API is healthy when <http://127.0.0.1:8776/api/status> returns a response.

## Watchdog (optional)

To enable automatic startup and recovery, install with:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Install-NarrationStudio.ps1 -InstallDir D:\NarrationStudio -EnableWatchdog
```

The watchdog starts without opening extra browser tabs. Opening the desktop shortcut later reuses the already-running server.

## Updating

Download the newer release and run its `Install.cmd` against the same installation folder. The installer replaces application code while preserving `data`, `projects`, and `output`. Back up important projects before a major upgrade.

## Security and privacy

The application server binds to `127.0.0.1`, not the local network. Local TTS engines process scripts on the machine. Configured cloud AI or TTS providers receive only the content sent to those providers. Never commit API keys, generated projects, reference recordings, or model weights.

## Version and upstream

This release is Narration Studio 2.4.2 and pins LocalText2Voice commit `cb22d3c09ae4f9c9b265462855f07279a5944dc5` for reproducible installation. LocalText2Voice is an independent MIT-licensed upstream project. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for component and model licensing notes.

### RTX performance profile

On NVIDIA GPUs with at least 8 GB VRAM, the installer enables CUDA for Chatterbox and Faster Whisper, uses float16 review, and sets the tested 500-character Chatterbox chunk size. The adaptive sentence-safe policy accepts larger experimental limits, but 500 is the verified quality/performance sweet spot on an RTX 3060 12 GB; 800 completed with tail artifacts and was slower. EngineHost and its workers start at Above Normal Windows priority. Generation remains single-job because competing TTS jobs on one GPU reduce reliability and can exhaust VRAM.
