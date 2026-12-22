# Video editing: timelines from plain words

APEX edits video the way an editor does: on a timeline. You say what you want in ordinary words;
APEX turns that into checked operations, builds a timeline (main track, B-roll, titles, captions,
music), and renders it with one ffmpeg run. The edit is saved as a small `.apexcut` document, so
you can keep adding to it, undo steps, re-render it, or open it in Premiere, Resolve, Final Cut,
Shotcut, Kdenlive, After Effects or Blender.

Your original files are never changed. Everything goes into an `apex-out` folder beside the first
file (or `--out`).

```text
apex video render talk.mp4 shot2.mp4 "cut the silences, add a dissolve between shots,
    put the title 'Day One' on, add music bed.wav, duck the music under the voice,
    warm grade, burn captions"
```

That one line gives you `apex-out/talk-edit.mp4`, `talk-edit.apexcut`, and three pictures:
a frame strip of the source, a frame strip of the result, and a picture of the timeline.

## Commands

| Command | What it does |
| --- | --- |
| `apex video plan FILES "words"` | Shows the operations and the timeline it would make. Renders nothing. |
| `apex video preview FILES "words"` | Same, plus a fast low-resolution render (small size, ultrafast encode) and frame strips. |
| `apex video render FILES "words"` | Full render. |
| `apex video auto FILES [--fillers --scenes --highlight 30 --beats song.mp3 --transition dissolve --captions --loudness -14]` | Automatic edit with no words needed. Cuts silences unless `--no-silences`. |
| `apex video export EDIT.apexcut [--format fcp7\|fcpxml\|edl\|mlt\|srt\|ass]` | Writes files that pro editors open (all of them by default). |
| `apex video script EDIT.apexcut --app aftereffects\|premiere\|resolve\|blender\|melt` | Writes a script that rebuilds the edit inside that app, shows it, and runs it only after you say yes. |
| `apex video undo EDIT.apexcut [--steps N]` | Drops the last N operations and re-renders. |

FILES are videos or pictures in order. Pass an `.apexcut` instead to continue an edit:

```text
apex video render apex-out/talk-edit.apexcut "add a lower third 'Mahak' 'Builder' at 2"
```

`apex edit video.mp4 "..."` still works as before. When the old one-step editor can't read a
request but the timeline editor can (say "cut the silences and add a dissolve"), it hands the job
to the timeline editor and tells you where the `.apexcut` went.

## How a request becomes an edit

1. **Rules first.** Each clause ("warm grade", "put the title 'Day One' on", "duck the music") is
   read by a rule parser. No model call, no network.
2. **Model only when needed.** If any clause can't be read, the whole request goes to the model
   APEX is already set up with, which must answer with operations from the menu below. The answer is
   validated (names, types, ranges, allowed values). Anything not on the menu is refused, so nothing
   off the menu ever runs.
3. **Resolve.** Operations that look at the media (silences, shot changes, words, beats, loudness)
   do that analysis once and store what they found inside the operation. Replaying the log always
   gives the same timeline, without analysing again.
4. **Build and render.** The timeline becomes one ffmpeg filter graph, written to a file and run
   as an argument list (no shell), with the working folder set so subtitle and LUT paths need no
   escaping.

## The operation menu

| Operation | Example words | Notes |
| --- | --- | --- |
| `add_clip` | "add clip2.mp4", "add photo.png for 4 seconds" | Pictures become stills. |
| `trim` / `cut` | "trim the first 2 seconds", "cut 3 to 5" | Program time. |
| `cut_silences` | "cut the silences", "remove dead air" | silencedetect, keeps a 0.2 s margin, drops pieces under 0.3 s. |
| `remove_fillers` | "remove the ums", "cut fillers and repeats" | Needs word timings (see Captions). |
| `split_scenes` | "split at shot changes" | PySceneDetect if installed, else ffmpeg scene score. |
| `highlight` | "make a 30 second highlight reel" | Loudest, busiest parts, kept in order. |
| `beat_cuts` | "cut to the beat of song.mp3" | Built-in beat tracker; joins land on beats. |
| `transition` | "add a dissolve between shots", "wipe left", "dip to black" | dissolve, dip_to_black/white, wipe_*, slide_*, smooth_*, circle, zoom, blur, pixelize, radial. |
| `broll` | "put broll.mp4 over at 2 for 3 seconds" | Track V2, cutaway over the main track. |
| `title` | "title 'Day One'", "lower third 'Mahak' 'Builder' at 2", "end card 'Thanks'" | Track T. |
| `music` | "add music bed.mp3 at 30%" | Fades in and out. |
| `duck` | "duck the music under the voice" | sidechaincompress keyed by the voice, 12 dB by default. |
| `loudness` | "normalise to -14 LUFS" | loudnorm. |
| `grade` | "warm grade", "teal and orange", "black and white" | warm, cool, teal_orange, cinematic, bw, vintage, punchy, moody, bright, faded. |
| `lut` | "apply look.cube" | lut3d with a `.cube` file. |
| `adjust` | "brighter", "more contrast", "less saturation" | eq. |
| `ken_burns` | "ken burns on the photos" | zoompan, in/out/left/right. |
| `captions` | "burn captions", "karaoke captions" | ASS subtitles with word highlight. |
| `fade` | "fade in and out" | From and to black, audio too. |
| `speed` | "speed up 2x" | Per clip or all. |
| `format` | "make it vertical", "square", "720p" | Fills or pads to the new shape. |
| `volume` | "voice louder" | Main track level. |

## Automatic editing (no extra installs)

- **Silences:** ffmpeg `silencedetect`; margin and minimum length are adjustable (`--margin`).
- **Shot changes:** ffmpeg `select='gt(scene,0.3)'`; PySceneDetect is used if you have it.
- **Fillers and repeats:** word timings from faster-whisper (`word_timestamps=True`) when it is
  installed; otherwise APEX's existing captions path, with words spread over each line. "um", "uh",
  "erm", "you know"... and repeated 1-3 word runs ("we went we went") are cut.
- **Highlight reel:** ffmpeg `ebur128` loudness plus shot changes, picks the best parts up to the
  target length and keeps them in order.
- **Beat-synced cuts:** a small built-in tracker (onset envelope, autocorrelation tempo, phase
  comb, beat tracking) in plain Python with numpy if present. librosa is used if installed.

## Exports for pro editors

| Format | File | Opens in |
| --- | --- | --- |
| `fcp7` | `.xml` (xmeml v5) | Premiere Pro, DaVinci Resolve, Final Cut 7 |
| `fcpxml` | `.fcpxml` (1.10) | Final Cut Pro, DaVinci Resolve |
| `edl` | `.edl` (CMX3600) | Almost every editor (main track and dissolves only) |
| `mlt` | `.mlt` | Shotcut, Kdenlive; render with `melt edit.mlt -consumer avformat:out.mp4` |
| `srt` / `ass` | captions and titles | Any player or editor |

Transitions are placed centred on the cut in the XML formats and starting on the cut in the EDL,
which matches how the overlap is rendered.

## Driving the apps

`apex video script` turns the timeline into a script for the app. APEX shows you the script and
the command, and runs it only after you say yes.

- **After Effects:** an ExtendScript (`.jsx`) that builds a comp with the clips, transitions
  (opacity or Linear Wipe), B-roll, a grade adjustment layer, text titles and lower thirds, captions
  and music with ducking keyframes, adds it to the render queue and saves `apex-edit.aep`; plus the
  `aerender` command to render it headless. The script is checked to be ES3-safe with the same
  checks APEX uses for Photoshop (`apex.media.apps.es3_problems`, `escape_regex_slashes`).
- **Premiere Pro:** an ExtendScript that imports the media, makes a sequence, places the clips and
  adds Cross Dissolves. The `.xml` export is the universal path (File > Import).
- **DaVinci Resolve:** a Python script using `DaVinciResolveScript` that imports the FCPXML as a
  timeline (or appends clips), and can queue a render. Resolve's free version limits external
  Python scripting (it needs Studio); in the free version, import the `.fcpxml` by hand.
- **Blender:** a Video Sequence Editor script, tolerant of Blender 4.x and 5.x API changes
  (`strips`/`sequences`, `input1`/`seq1`, `length`/`frame_end`), with crossfades, wipes, text
  strips and music volume keyframes. Runs headless: `blender -b -P NAME-blender.py -- --render out.mp4`.
- **melt:** renders the MLT export directly.

Screen control (`apex/computer`) is only offered as a fallback when an app can't be scripted.

## The `.apexcut` document

JSON with: the source files and what was probed about them, the op log (each op with its
`resolved` analysis), cached word timings, and the time of each step. Undo drops the last op and
replays the log. Re-render or export any time without analysing again.

## Credits

Ideas, not code:

- [MakeMyClip/editor](https://github.com/MakeMyClip/editor) (MIT): a typed operation catalogue the
  model must pick from, validated before anything runs.
- [DaKev/cutagent](https://github.com/DaKev/cutagent) (MIT): plain words to a cut list, applied as
  one ffmpeg pass.
- [auto-editor](https://github.com/wyattblue/auto-editor) (public domain / Unlicense): silence
  cutting with margins and minimum clip length.

Optional libraries used when present, never required or vendored: PySceneDetect (BSD-3),
faster-whisper (MIT), librosa (ISC), numpy (BSD-3), Pillow (MIT-CMU). ffmpeg, melt and Blender are
run as separate programs; no GPL or AGPL code is included in APEX.
