# AutoSound Director

AutoSound Director analyzes English narration scripts, proposes a production
style, finds local or CC0/Public Domain audio, lets the user review every cue,
and exports LocalText2Voice `{{play}}` / `{{stop}}` markup.

## Start

On a new Windows computer, download this repository and double-click:

`Install AutoSound Director.cmd`

Choose a drive and folder. The installer downloads and verifies the official
LocalText2Voice Windows installer, adds AutoSound Director, creates all data
folders beneath the selected location, and places an AutoSound Director
shortcut on the Desktop.

After installation, double-click:

`<install folder>\tools\autosound\Start AutoSound Director.cmd`

or the windowless one-click launcher:

`<install folder>\tools\autosound\AutoSound Director.vbs`

The launcher starts a local-only server at `http://127.0.0.1:8776` and opens the
interface in the default browser. Closing the terminal window stops the server.

## Storage

All persistent files are under the folder selected during installation:

- Application: `tools\autosound`
- Database/cache/logs/projects: `data\autosound`
- Downloaded music: `music\background\auto`
- Downloaded SFX: `music\sfx\auto`
- Exported markup: `data\*_auto_audio.txt`

The launcher redirects Python bytecode and temporary files to the AutoSound
cache on G.

## Workflow

1. Open or paste an English script.
2. Leave Style on Auto, or select a style manually.
3. Click Analyze & Add Sound.
4. For one-click mode, press **Auto Create MP3**. The app analyzes, downloads,
   generates with Chatterbox, runs Faster Whisper review, and renders the mix.
5. For guided mode, press **Review Sound Plan**, preview/replace cues, then press
   **Generate Complete Podcast**.
6. Listen to both the clean narration and final podcast mix in the result dialog.

The launcher leaves an AutoSound icon in the Windows system tray. Double-click
the icon to open the interface, or right-click it to start the voice engine,
stop it and free GPU memory, or stop everything. LocalText2Voice runs headlessly
on port 8765.

## Safety and licenses

- Online discovery uses the Openverse Audio API.
- CC0-only mode requests CC0 and Public Domain assets.
- CC0 + attribution mode additionally allows CC BY and writes credits.
- Every downloaded asset is stored with source, creator, license, and SHA-256.
- Downloads are limited to 60 MB per asset.
- Media and output paths are restricted to the selected LocalText2Voice folder.
- EngineHost `LOCALAPPDATA`, `APPDATA`, model caches, temp files, project data,
  narration, and final mixes are redirected to that folder.
- Review before download is the recommended default.

## Current director behavior

The local semantic director works offline and recognizes common documentary,
historical, mystery, horror, cinematic, inspirational, relaxed, and explainer
patterns. It uses exact source-text anchors so Faster Whisper can align events
inside LocalText2Voice. Online search is optional; the local library is always
searched first.
