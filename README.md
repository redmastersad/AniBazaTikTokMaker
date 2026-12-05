# AniBaza TikTok AI Video Generator

**EXCLUSIVELY DEVELOPED FOR ANIBAZA**

A fully automated local AI pipeline for creating short vertical videos (TikTok, YouTube Shorts, Reels) from long video files, tailored specifically for the AniBaza team workflows.

Provide a long video, and the system will output a collection of vertical 9:16 videos featuring integrated subtitles, background blur, and optimal cropping.

## Fonts
Subtitle fonts are bundled in `Assets/Fonts` (Montserrat Black, Russo One, Rubik Mono One, Unbounded, all under the SIL Open Font License) and are embedded into the clips by FFmpeg, so nothing has to be installed in Windows. Custom `.ttf`/`.otf` fonts can be added from the app.

## Features
* **AniBaza Custom AI Director:** Utilizes a local Ollama model, by default the team's Qwen 27B (`qwen-uncensored`, Q4_K_M, 17 GB), to identify the most engaging moments: the episode is read in overlapping parts sized to the model's context (a part is at most 8 minutes and fills at most 65% of it, so a 22-minute episode is 3-4 short calls with live progress; a stalled model is detected and reported instead of waiting forever) by numbered lines (clips always start/end on whole phrases), openings/endings and Whisper junk are skipped, loud emotional sound adds points, the best candidates are ranked against each other, the final clips are spread over the episode (not five from one scene), and cuts snap to pauses and scene changes. Every run leaves a report in `_tmp/analysis_*.json` (candidates, scores and the timing of every model call).
  * The model uses the video card and the RAM together and is slow (about 4 tokens per second on an RTX 5070 12 GB + 32 GB RAM; a 24-minute episode takes roughly 10 minutes of AI time). The Processing screen shows «часть N из M» and the time left. The model is unloaded after each episode so Whisper and FFmpeg get the video memory back.
  * «Память нейросети (контекст)» in Настройки: 16k (default, recommended), 8k for weaker PCs, 32k only for 24 GB of video memory (parts are 8 minutes long, so 32k only costs memory). Old settings with 32k switch to 16k once (on the first start, in settings.json too); analyses waiting in the review that were made with 32k are recalculated once, because the context is part of the saved options. The log shows how much of the model sits on the video card. Any other Ollama model can be picked in «Новая нарезка». `qwen-uncensored` is a local model of the team owner; the same size from the Ollama library is `qwen3.5:27b` (`ollama pull qwen3.5:27b`, offered by `install.bat`). If the chosen model is not installed, the best installed one is used (qwen-uncensored → qwen3.5:27b → qwen2.5:14b → any Qwen → llama3.1 → any) and the log says which. Old settings with `llama3.1` switch to `qwen-uncensored` once, and only if it is installed.
  * If Ollama is not running, has no models at all or there is not enough memory, the job stops with a clear message instead of «no moments found». «Отменить» interrupts a running model request at once.
* **Full Autonomy:** Operates locally without requiring API keys, subscriptions, or recurring costs.
* **High-Precision Transcription:** Employs `faster-whisper (large-v3)` on the GPU for accurate speech-to-text conversion.
* **Smart Jump Cuts:** Automatically cuts out silences > 2.0s without breaking dialogues.
* **Cinematic Subtitles:** Hardcodes modern TikTok-style karaoke subtitles (`Montserrat Black` font) directly onto the video stream.
* **Vertical Format (9:16):** Automatically blurs the background and centers the original video.
* **Watermarks and Logos:** Supports overlaying a custom PNG logo onto the final output.
* **Telegram Bot Integration:** Includes the source code for a Telegram bot, allowing remote processing.

## System Requirements
- **OS:** Windows 10/11
- **GPU:** NVIDIA Graphics Card (6 GB VRAM minimum recommended for CUDA). 
- **For the default Qwen 27B model:** 12 GB VRAM + 32 GB RAM (the model is split between the video card and the RAM). On weaker PCs pick a smaller Ollama model (`llama3.1`, `qwen2.5:14b`) and a smaller context in Настройки.
- **Dependencies:** **Python 3.9+** and **FFmpeg** must be installed on the system.

## Installation (Windows)

1. **Clone the repository:**
   ```bash
   git clone https://github.com/redmastersad/AniBazaTikTokMaker.git
   cd AniBazaTikTokMaker
   ```

2. **Install prerequisite software:**
   - Download and install [Ollama](https://ollama.com/) (required for the AI Director module).
   - Ensure `FFmpeg` is installed and added to the system `PATH`.

3. **Automated Setup:**
   Execute the `install.bat` file. 
   This script creates a virtual environment, downloads the necessary neural network models, installs CUDA dependencies, and configures the environment.

## Usage

**Auto-update:** `run_tiktok_ai.bat` checks GitHub on every start and downloads the newest version of the program files (venv, settings, clips, logins and your own fonts/logos/music stay as they are; new libraries are installed when `requirements.txt` changes). While the window is open, the sidebar shows «Есть обновление» when a newer version is out. Set `ANIBAZA_NO_UPDATE=1` to turn it off; a git checkout is never auto-updated.

**Method 1 (TikTok Studio window):**
Launch `run_tiktok_ai.bat`. The window has six sections:
- **Новая нарезка** — drop episodes (or pick files), choose what the AI should look for, clip length, how many clips per episode, music, silence cutting, anti-copyright filters, the Ollama model and the output folder.
  - **💬 Свои субтитры** on an episode: a ready `.ass/.ssa/.srt/.vtt` file is used instead of Whisper speech recognition (signs, songs and notes in fansub `.ass` are skipped; the text is re-drawn in the clip style). A subtitle file with the same name next to the video is picked up automatically; you can also drop it onto the window.
  - **⏱ Таймкоды вручную** on an episode: one clip per line, `12:30 - 13:15 Название` (title optional). By default the AI still looks for its own moments too (repeats of typed pieces are skipped); untick «Нейросеть тоже ищет моменты» to cut only the typed pieces (then, with subtitles turned off in the style, Whisper is skipped too).
  - **Проверять моменты перед монтажом** (on by default): after the AI search the episode waits in «Обработка» and shows every moment as an editable row: a checkbox, the title, start/end with ±½ s / ±2 s buttons or typed `мин:сек.десятые`, the length, the transcript of the range and two preview frames (start and end). Buttons: «Монтировать выбранные», «Пропустить серию», «Добавить момент» (your own start/end). Edited bounds and titles are what gets rendered. A series waiting for the check does not stop the queue: the next episodes are recognised and analysed meanwhile (the sidebar badge shows «N ждут проверки»), and each confirmed series is cut right away; Whisper, the AI model and ffmpeg run one at a time. Turn the option off to cut right away as before.
  - **Кэш**: the speech recognition of an episode is saved per file (path + size + date) (and Whisper model) in `_tmp/transcripts`, so searching again never runs Whisper twice; the found moments are kept in `_tmp/jobs`, so if you close the program during the check, adding the same episode again brings the moments back without a new AI search (while the options stay the same).
  - **Срезать вшитые сабы**: for episodes with subtitles burned into the picture (they would come out mirrored), cuts the bottom band of the frame (20% by default, adjustable in Настройки).
  - **Умный кадр (следить за лицами)** (on by default): instead of always cropping the centre of the 16:9 picture, the program samples the clip at ~2 fps, finds anime faces (`lbpcascade_animeface.xml` via OpenCV), follows the biggest/most persistent one with a smoothed, speed-limited pan (holds when no face is found, hard step at jump cuts) and moves the 9:16 window accordingly. Falls back to the centre crop when OpenCV is missing or nothing is detected.
  - **Приглушать музыку под речь** (on by default): the music is sidechain-compressed by the dub voice (it ducks while someone speaks) and fades in/out over the clip. Turn it off for a plain mix (the fades stay).
- **Стиль и шрифты** — live 9:16 preview. Drag the subtitles, the AI title, the **hook** and the logo with the mouse (or arrow keys), pick a font or upload your own, change size, letter spacing, case, colours, outline, shadow, animation (pop / bounce / slide up / highlight box / karaoke / none, animated in the preview) and words per screen. The **Хук** element is a big text for the first 2.5 s (pop-in), separate from the title; hidden by default, text = `hook` of the moment if present, otherwise the clip title. TikTok/Shorts button zones are shown. Styles can be saved as presets.
- **Обработка** — progress of transcription, AI search and montage, the moments found by the AI, pause/cancel and a log.
- **Готовые клипы** — all generated clips with AI titles and scores; select the best ones to delete or publish.
  - Click a clip to watch it in the built-in player (prev/next with the arrows or `←`/`→`): title, score, category and why the AI picked it. The title is editable right there or with ✎ on the card; it is saved to `clips.json` and used by the upload templates (the title burned into the picture changes only after a re-render).
  - **↻ Перемонтировать** (card or player): change start, end and title of one clip and render it again with the current style. The file and its `clips.json` entry are replaced, the cached transcript is used; if it is missing the speech is recognised again (a notice is shown). Needs the source episode at its old path. It may run while episodes are being processed (heavy stages take turns). If the old file is busy (player, upload), the program retries for a few seconds; if it stays busy, the new clip is saved next to it as `<name>_новый.mp4`, the entry points to it and the old file is left alone.
- **Публикация** — YouTube Shorts upload queue (Chrome robot) with title/description templates (`{название}`, `{тайтл}`, `{серия}`) and visibility.
- **Настройки** — Whisper model, AI context size, silence threshold, custom music/logos/fonts, **Кодек** (Авто / NVENC / x264: auto uses `h264_nvenc` preset p5 when this FFmpeg has it and falls back to `libx264` if it is missing or the NVENC run fails) and **Качество** (CRF for x264 / CQ+1 for NVENC, 16–28, default 20).
- **Музыка окна** — put any `.mp3`/`.m4a`/`.ogg` into `Assets/AppMusic` and the window plays it on a loop in the background; the «Музыка» button at the bottom of the sidebar turns it on/off (remembered). The folder is not in git and is never touched by the auto-update.

Tests (no FFmpeg run on media): `python -m pytest tests`.

The previous simple window is still available via `run_old_gui.bat`.

**TikTok section in the window (official API):**
The «TikTok» section of `run_tiktok_ai.bat` connects the TikTok account (Client key/secret + sign-in in the browser), takes videos from a folder, from «Готовые клипы» («♪ В TikTok») or from a shared Google Drive folder link (downloaded one by one in file-name order, deleted after upload) and sends them to TikTok one by one, as drafts or direct posts. Google Drive support installs `gdown` on first use.

**Method 3 (TikTok upload from a folder, console):**
`run_tiktok_upload.bat` uploads every `.mp4/.mov/.webm` from a folder to TikTok through the Content Posting API (no browser robot). Drag the folder onto the .bat or type its path. Uploaded videos move to the `Залито в TikTok` subfolder, so the next run only takes new ones; a log is kept in `tiktok_upload_log.txt`.
- Mode 1 sends videos to TikTok drafts (finish them in the TikTok app); mode 2 posts directly with the chosen privacy.
- Caption: `<video>.txt` next to the video, else the AI title from `clips.json`, else the file name, through a template with `{название}`, `{тайтл}`, `{серия}` and hashtags.
- One-time setup at https://developers.tiktok.com: create an app with platform **Desktop**, add the products **Login Kit** and **Content Posting API** (turn on Direct Post), scopes `user.info.basic`, `video.upload`, `video.publish`, redirect URI `http://127.0.0.1:3455/callback/`, add your TikTok account as a test user in Sandbox. Enter the Client key and Client secret on the first run (saved to `tiktok_config.json`) or put them into `.env` as `TIKTOK_CLIENT_KEY` / `TIKTOK_CLIENT_SECRET`.
- Until TikTok audits the app, direct posts are private («только мне») and the account must be private; after the audit public posting works. TikTok also caps posts per account per day (about 15).
- `--relogin` signs in again, `--logout` forgets the TikTok login, `--pause N` sets the pause between videos.

**Method 2 (Telegram Bot):**
1. Obtain a bot token from `@BotFather` on Telegram.
2. Open `bot.py` and assign the token to the `TOKEN` variable: `TOKEN = "YOUR_BOT_TOKEN"`.
3. Launch `run_bot.bat`.
4. Send video files directly to the bot via Telegram chat.

---
*Created exclusively for the **AniBaza** project.*
