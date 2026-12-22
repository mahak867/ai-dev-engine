# Specialists: one agent per kind of task

APEX routes each kind of work to its own specialist, backed by the best free or open-source model
or tool for it. Local first; an online free tier when nothing local is ready; a paid service only
after you say yes to its price.

```
apex specialists              # what is ready on this computer and what the rest need
apex specialists --json       # the same, with setup hints
```

| Kind | Specialist | Local (free) | Online | Status |
|---|---|---|---|---|
| coding | Coder | APEX's own team (`apex generate`, `apex job`, `apex code`) | same team, free tiers | ready |
| photo_edit | Retoucher | Pillow (+ rembg for backgrounds); GIMP, Krita; Photoshop via COM if installed | - | **works now** |
| video_edit | Editor | ffmpeg; Kdenlive / Shotcut (their melt), Blender; After Effects if installed | - | **works now** (needs ffmpeg) |
| vector | Illustrator | Inkscape (`apex vector`) | - | needs Inkscape |
| layout | Typesetter | Scribus (`apex layout`) | - | needs Scribus |
| raw_develop | Developer | RawTherapee, darktable (`apex raw`) | - | needs one of them |
| audio_edit | Sound editor | ffmpeg; Audacity through mod-script-pipe (`apex audio`) | - | **works now** (needs ffmpeg) |
| captions | Captioner | faster-whisper, or the stick's whisper.cpp, + ffmpeg | Groq Whisper (free tier) | works with any one engine |
| speech_to_text | Listener | whisper.cpp | Groq Whisper | as `apex transcribe` |
| text_to_speech | Narrator | Kokoro 82M via Kokoro-FastAPI | Groq TTS (free tier) | needs a server or a key |
| translate | Translator | the local model | Groq / Qwen free tiers | needs a model |
| motion | Animator | the coding model writes SVG / CSS / Lottie, then a check | same, online | needs a model |
| image | Illustrator | stable-diffusion.cpp + FLUX.2 klein 4B; any OpenAI-style images server | OpenAI images (**paid, asks first**) | needs setup |
| video | Director | **not possible on a laptop iGPU** (LTX-2.5 is 22B) | a video API you configure (**paid, asks first**) | needs setup |
| assets | Librarian | - | Openverse, Wikimedia Commons (no key) | ready when online |

## Open-source apps in place of Adobe

`apex oss` lists the pick for each Adobe app and whether it is installed. APEX writes each app's
command or script from your words (no model call), shows it, and runs it only with `--run` and your
yes. Results are new files; the source is never touched.

| Adobe | Open-source pick | Licence | How APEX drives it |
|---|---|---|---|
| Photoshop | GIMP 3, Krita | GPL-3.0 | `apex photo script FILE "..." --app gimp\|krita` (python-fu batch, kritarunner) |
| Premiere Pro | Kdenlive, Shotcut | GPL-3.0 | `apex video script EDIT --app kdenlive\|shotcut`: MLT XML rendered by the melt each one ships |
| After Effects | Blender | GPL-2.0+ | `apex video script EDIT --app blender`: headless `blender -b -P` |
| Illustrator | Inkscape | GPL-2.0+ | `apex vector logo.svg "pdf with text outlined, crop to the drawing"` |
| InDesign | Scribus | GPL-2.0+ | `apex layout story.md --image cover.jpg --paper a5`: PDF plus an .sla to keep editing |
| Lightroom | RawTherapee, darktable | GPL-3.0 | `apex raw shoot/ "+0.5 ev, warmer, lift shadows, sharpen"` (a .pp3 APEX writes); `--app darktable --style NAME` |
| Audition | Audacity (+ ffmpeg) | GPL-3.0 | `apex audio talk.wav "denoise, cut long pauses, podcast loudness, fade out 3s"`; `--app audacity` sends the same steps through mod-script-pipe |

Picked for active maintenance, a real scripting or batch interface, Windows builds and a free licence.
Not picked: Photopea (closed source), OpenShot (no scripting outside its GUI on Windows), Natron (last
stable release 2.5.0 in 2022), Ardour (Windows installers are paid). darktable takes your saved styles
and .xmp edits rather than single settings, so plain-word develops go to RawTherapee by default.
Audacity's Noise Reduction needs a noise sample picked by ear, so `--app audacity` leaves denoise to ffmpeg.

## Editing photos and videos (no Adobe needed)

```
apex edit shop.jpg "crop to 1:1, brighter by 15%, add 'SALE' at the bottom, save as webp"
apex edit photos/ "resize to 1080 wide, convert to jpg quality 85"        # batch: a folder or a glob
apex edit talk.mp4 "cut from 1:05 to 1:20, 1.5x speed, add music bed.mp3, burn captions"
apex edit talk.mp4 "keep the first 30 seconds, make a gif"
apex edit talk.mp4 "extract the audio as mp3" --dry-run                   # show the plan, change nothing
```

`apex edit FILE "..."` is a media edit when FILE is a picture, video, folder or glob; `apex edit
--path ...` is still the code edit. `apex media-edit` is the same command under its own name.

How it works: the instruction becomes a list of operations from a fixed menu (`apex/media/plan.py`).
Common phrasings are read by rules with **no model call** (fast, offline, no tokens); anything else
goes to the model, and its answer is validated the same way: unknown operations, wrong types and
out-of-range values are refused. Each operation then runs on a copy.

- Photo operations: resize, crop (box, size or aspect like 16:9), rotate, flip, brightness,
  contrast, saturation, sharpness, grayscale, auto_contrast, blur, remove_background (rembg; skipped
  with a note when not installed), text overlay, convert (format and quality).
- Video operations: trim, cut (remove a section), concat, speed (0.25x to 4x, pitch kept), resize,
  mute, extract_audio, add_music (mix or replace), burn_captions (an SRT/VTT/ASS file, or made by the
  Captioner), gif, convert (mp4, webm, mov, mkv). ffmpeg runs without a shell and with a time limit.

**Originals are never overwritten.** Results go to `apex-out/` beside the input (or `--out`), under
names that don't exist yet (`shop-edit.webp`, `shop-edit-2.webp`). Each run is noted in APEX's undo
journal first, so `apex undo --all` takes the results away. Secrets files and system, app and
browser-profile folders are refused, as everywhere in APEX.

## Named presets

Say a preset's name instead of the steps, alone or with more steps after it: `apex media-edit photo.jpg --preset cinematic`,
`apex oss audio talk.wav --preset podcast`, or just "podcast preset then fade out 3s". `apex oss presets [kind]` lists
them with what each does.

| Kind | Presets |
|---|---|
| photo | web-small, instagram-square, instagram-portrait, story, thumbnail, punchy, soft, product-shot, print-300, cinematic, golden-hour, film-fade, moody, bw-classic, bleach-bypass, portrait-retouch, high-key |
| video | youtube-1080, youtube-4k, reel, instagram-feed, square, vlog, podcast-video, cinematic-grade, teal-orange, vintage, moody, bw, highlight-reel |
| raw | natural, landscape, portrait, night, bw-film, vintage, archive-tiff, web-2048 |
| audio | podcast, voiceover, audiobook, music-streaming, broadcast, interview-cleanup, phone-call |
| vector | web-svg, print-pdf, png-2x, icon-set, favicon, social-card, eps-print |
| layout | a4-report, letter-report, newsletter, magazine, a5-booklet, poster-a3, slides-a4 |

What each app now does from plain words:

- **Inkscape:** export to SVG, PDF, PNG, EPS; set size or DPI; text to paths; one object by its id ("only the object logo"); a whole icon set in one go.
- **RawTherapee / darktable:** exposure, contrast, saturation, white balance, sharpening, noise reduction, lens correction, dehaze, local contrast, vignette; JPEG, PNG or 16-bit TIFF.
- **Audacity / ffmpeg:** trim, fades, denoise, rumble cut, low-pass, bass and treble, de-ess, compress, limit to a peak, loudness in LUFS, mono, sample rate.
- **Scribus:** paper (A3, A4, A5, Letter), columns, font size, landscape, from the layout presets.
- **Video (Kdenlive, Shotcut, Blender, or the built-in timeline):** every timeline step, plus the video presets for YouTube, reels, podcasts and looks.

## Photoshop and After Effects

```
apex edit poster.psd "add a soft glow to the title layer and export a PNG" --app photoshop
apex edit clip.mp4 "make a 1080p comp with a lower-third that reads 'Sample'" --app aftereffects
apex edit poster.psd --app photoshop --recipe ps-soft-glow                 # replay a saved recipe
```

APEX writes ExtendScript with the coding model (with each app's known pitfalls in the prompt), puts
`APEX_INPUT` and `APEX_OUTPUT_DIR` at the top, **shows you the whole script and runs it only after
your yes**. Scripts that delete, run programs, open files or save over the open document are flagged
before you decide. Photoshop runs through COM (`Photoshop.Application` + `DoJavaScript`, needs
`pywin32`); After Effects through `AfterFX.exe -r script.jsx` (set `APEX_AFTERFX_EXE` if it isn't in
the default folder). Windows only.

**"Training" APEX on an app:** add `--save-recipe NAME` and a script that worked is kept as an Agent
Skill in `~/.apex/skills/ps-NAME/` (or `ae-NAME/`): a `SKILL.md` the agents can read and a
`recipe.jsx` that replays with no model call. `apex specialists --recipes` lists them.

## Making things

```
apex make captions --file talk.mp4 --format vtt --burn
apex make translate --file talk.srt --to Hindi --glossary "APEX=APEX; Coder=Coder"
apex make translate "Ship it on Friday" --to Arabic
apex make motion "a loading spinner in purple #5350D1" --format svg        # svg | css | lottie
apex make speech "Welcome to Hotscan" --voice af_heart
apex make transcript --file voice-note.m4a
apex make image "a watercolor lighthouse at dusk"
apex make video "waves at sunset, slow pan" --seconds 5                    # online, paid: asks first
```

- **Captions** ask the speech engine for timed segments, cut long recordings into 10-minute pieces
  and stitch the times back. SRT or VTT; `--burn` also writes a captioned copy of the video.
- **Translation** keeps Markdown, numbers and code; a glossary pins names and terms, and any term the
  model didn't use is reported. Subtitle files keep their timing.
- **Motion** output is checked: SVG must parse, animate, and hold no script or remote file; CSS pages
  need `@keyframes` and no JavaScript; Lottie needs `v, fr, ip, op, w, h, layers`. One retry with the
  problems listed. `pip install cairosvg` adds a PNG of the first SVG frame; Lottie files come with a
  `preview.html` that plays them with lottie-web from cdnjs.
- **Image generation** locally: get the stable-diffusion.cpp release, then set `APEX_SD_BIN`,
  `APEX_SD_MODEL` (FLUX.2 klein 4B GGUF, Apache-2.0), `APEX_SD_VAE` and `APEX_SD_TEXT_ENCODER`
  (optional `APEX_SD_STEPS`, `APEX_SD_ARGS`). Expect minutes per picture on CPU + iGPU. Or point
  `APEX_IMAGE_URL` at any OpenAI-style images server.
- **Video generation** is online only and always paid: set `APEX_VIDEO_API_URL`, `APEX_VIDEO_API_KEY`
  and `APEX_VIDEO_PRICE_PER_SEC` (default 0.08). The client submits, polls and downloads; APEX shows
  the estimated price and asks before every clip.
- **Speech**: run Kokoro-FastAPI (`APEX_KOKORO_URL`, default `http://127.0.0.1:8880`), or add
  `GROQ_API_KEY` (`APEX_GROQ_TTS_MODEL`, `APEX_GROQ_TTS_VOICE` choose the model and voice).

## Free assets with credits

```
apex assets search "mountain sunrise"                    # Openverse + Wikimedia Commons
apex assets get "mountain sunrise" --pick 1,3 --out site/img
apex assets get "rain ambience" --type audio --commercial
```

Each download gets a sidecar `<file>.json` (licence, version, author, source page, attribution line),
a line in `assets.jsonl` and a refreshed `ATTRIBUTION.txt`. Only CC0, public domain, CC BY and
CC BY-SA are taken (share-alike is noted); NonCommercial, NoDerivatives and unreadable licences are
refused unless you pass `--allow-nonfree`. Files come only from public https addresses. Wikimedia asks
for a contact in the User-Agent: set `APEX_CONTACT` to add one.

## For agents

```python
from apex import specialists
specialists.ask("photo_edit", "crop to 16:9", file="hero.jpg")
specialists.ask("captions", file="talk.mp4", fmt="srt", burn=True)
specialists.ask("translate", "Hello", to="Tamil")
```

`ask` raises `NeedsSetup` (with how to set one up) or `PaidNeedsYes` (nothing was spent; ask the
user, then call again with `allow_paid=True`).

## Licences

Everything vendored here is APEX's own MIT code. Programs and packages are called, not copied:
Pillow (MIT-CMU), rembg (MIT), faster-whisper (MIT), cairosvg (LGPL, optional), ffmpeg (LGPL/GPL,
separate program), stable-diffusion.cpp (MIT, separate program), Kokoro (Apache-2.0, separate
server), lottie-web (MIT, loaded by the preview page only).
