# StreamClip

A local Windows app that turns live Twitch streams, YouTube videos, Twitch recordings and MP4 files into captioned vertical clips.

## Install on Windows

Install Python 3.12, Git, FFmpeg and Deno first. Deno supports YouTube extraction.

```powershell
winget install Python.Python.3.12
winget install Git.Git
winget install Gyan.FFmpeg
winget install DenoLand.Deno
```

Reopen PowerShell after installation, then clone and set up StreamClip.

```powershell
git clone https://github.com/Troyyfcc67/StreamClip.git
cd StreamClip
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item config.example.toml config.toml
.\.venv\Scripts\python.exe run.py doctor
.\.venv\Scripts\python.exe run.py app
```

The repository is private. Sign in to GitHub with an account that has access when Git prompts.

The first transcription downloads the Whisper speech model. Keep internet access available for this step. The Windows desktop interface uses Microsoft Edge WebView2. Install the WebView2 Runtime from Microsoft if the desktop window cannot start.

## Configure AI

Set an OpenRouter key or a Gemini key in your Windows environment, then restart StreamClip.

```powershell
setx OPENROUTER_API_KEY "YOUR_KEY"
# Optional backup provider
setx GEMINI_API_KEY "YOUR_KEY"
```

Configure provider URLs, models, language and clip settings in config.toml. Model availability and provider quotas can change. Use **Channels > Test AI judge** to check your configured models. Without an available AI provider, clips can still be transcribed and rendered for manual review. AI moment selection needs a working provider.

Dashboard settings are stored in settings.json and override config.toml.

## Clip a live Twitch stream

1. Open **Channels** and add a Twitch channel name.
2. Open **Live**, select the channel and wait for **Recording**.
3. Chat spikes and the speech scanner can trigger clips automatically.
4. Select **Clip now** for a manual capture after at least 20 seconds are buffered.
5. Review completed clips under **My clips**.

**Pause preview** pauses viewing while recording and clip processing continue. Keep the app and PC running.

## Clip YouTube videos or Twitch recordings

1. Select **Find Viral Clips** and paste a video or VOD URL.
2. Optionally set a time range, creator name, clip count and AI brief.
3. Choose **Find Viral Moments** to review suggestions, then **Make Short** or **Make Top…**.
4. Choose **Auto-Scan & Clip Now** to queue the process directly.

YouTube shows analysis progress as the app reads the transcript, selects moments and renders clips. Some videos require sign-in or may be unavailable to the downloader. The app displays the download error. Long-video analysis may sample transcript sections or use audio-energy candidates when AI selection is unavailable.

## Clip a local MP4

Open **Find Viral Clips**, choose an MP4, optionally set the time range and clip count, and select **Create clips from MP4**. The app keeps the complete uploaded recording available from its generated clips. Long recordings first produce candidate windows from audio energy.

## Edit clips

Open **My clips > Edit & Post**.

- Change the title, caption and hashtags.
- Adjust start and end, then watch the retained source footage.
- Select **Position gameplay & camera** to crop the source and move or resize each layer on the vertical canvas. Drag the inside corner handle or enter gameplay width and height.
- Choose a music track, preview it and set its volume. You can upload your own audio or select **No background music**.
- Keep or remove automatic funny effects. **Sound Effects** lets you add and remove manual cues.
- **Zoom Cuts** adds temporary full-screen facecam or gameplay sections.
- Select **Save & re-render** to export the edits.

**Style & Captions** controls the default layout, captions, title appearance and sponsor overlay for future clips.

## Export and optional publishing

Download clips individually or download approved clips as a ZIP. Publishing is optional and starts disabled in the example configuration.

For Facebook and Instagram, configure your own Page and Instagram IDs and set META_PAGE_TOKEN. YouTube publishing uses your own Desktop OAuth client_secret.json and the command below.

```powershell
.\.venv\Scripts\python.exe run.py youtube-auth
```

TikTok publishing requires a compatible access token. Enable only configured platforms. **Post now** publishes publicly to the selected accounts. Auto-post settings apply to live captures and imported recordings.

Instagram publishing may upload the clip to a temporary public file host so Meta can retrieve it.

## Storage and retention

Recordings are buffered in buffer/. Finished clips and edit metadata live in clips/. The example deletes finished clips after two hours. Set **Delete clips after** to 0 to keep them indefinitely. Full uploaded MP4 recordings can consume substantial disk space.

Credentials, local configuration, recordings and packaged builds are excluded by .gitignore. Use your own API keys and account details.

## Other commands

```powershell
.\.venv\Scripts\python.exe run.py web
.\.venv\Scripts\python.exe run.py watch --no-browser
.\.venv\Scripts\python.exe run.py demo path/to/video.mp4
```

## Build the desktop executable

```powershell
.\.venv\Scripts\python.exe -m pip install pyinstaller
.\.venv\Scripts\python.exe -m PyInstaller StreamClip.spec
```

The result is dist/StreamClip/StreamClip.exe. Keep the entire output directory together. Copy config.example.toml to config.toml beside the executable and configure it before launching. FFmpeg and Deno must remain available on PATH.

## Troubleshooting

- Run **doctor** for missing dependencies and disk space checks.
- Check **Recording** and the activity log if a live channel produces no clips.
- Verify API keys and model names with **Test AI judge**.
- Wait for background rendering to finish before editing the same clip.
- A private or restricted video may need downloader authentication. A failed download appears in the analysis view.
- Only clip content you have permission to use and follow the destination platform rules.
