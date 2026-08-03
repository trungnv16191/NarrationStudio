# Detailed installation notes

## Before installation

Update the NVIDIA driver when GPU synthesis will be used. Confirm the target drive has enough free space and that Python reports version 3.11 or newer.

```powershell
py -3 --version
```

Do not select a drive root such as `D:\`; choose a dedicated folder. Models can consume several gigabytes and must not be committed to Git.

## What the installer changes

The installer creates files only below the selected application folder, plus a desktop shortcut. The optional watchdog adds a per-machine scheduled-task registration. It does not install Python globally, alter the system `PATH`, or copy model data into the repository.

## First launch checklist

1. Confirm the status card says **Ready**.
2. Configure the preferred AI director API and use its test action once.
3. Install one TTS engine first; Qwen VoiceDesign 1.7B is recommended for dialogue projects.
4. Create a Project, then create a Production Run inside it.
5. Open a script, run Voice Direction, review the cast, and generate narration.

## Common failures

- **Python not found:** install 64-bit Python 3.11+ and enable the Python launcher.
- **Qwen is slow or runs out of memory:** close other GPU applications, use a smaller model, or render shorter blocks.
- **Port 8776 is busy:** stop the other Narration Studio process and start again.
- **Model download interrupted:** restart installation from engine settings; Hugging Face resumes cached downloads.
- **No audio output:** run `runtime\Doctor.ps1`, then inspect `data\logs`.

