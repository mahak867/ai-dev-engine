# Live co-pilot and tutor mode

`apex live` and `apex tutor` are APEX's answer to OpenAI Skydive, built for Windows (Skydive is macOS-only).
They upgrade the existing computer-use loop (`apex computer`); they don't replace it. Every safety rule stays.

| | What it does |
|---|---|
| `apex live ["first task"] [--speed slow\|default\|fastest] [--no-voice]` | One open session. Say or type a task and APEX works the desktop. Talk over it, type over it or take the mouse while it works. |
| `apex tutor "how do I export as PNG in GIMP?" [--auto]` | APEX draws circles, arrows and callouts on screen to show you each step. It never clicks, types or moves the cursor. |
| Desk bar, **More** menu | "Live co-pilot" and "Show me how (tutor)". What's typed in the bar becomes the first task or the question. While live mode runs, typing in the bar goes to it. |

Pictures from a test run (Xvfb, a sample app, a pretend model): `apex-test-shots/live-computer/`.

## How it works

```
 mic ──VAD──► BargeIn ─┐                        ┌─► Desktop.act ──► UI Automation pattern (Invoke / SetValue / Toggle)
 desk bar / terminal ──┼─► classify ─► Control ─┤                   └► or the mouse (glide, click, keys)
 real mouse / Esc ─────┘  stop│correction│      └─► agent.run: observe ─► Executor (1–6 steps) ─► safety ─► act ─► settle
                               answer│new task         ▲ corrections go in here, from the screen as it is now
 frames (DXcam / mss) ─► capture.Watcher: "did it change?", "has it settled?"
```

1. **Read the window, don't look at it** (`apex/computer/uia.py`). On Windows, UI Automation is read with one
   cached cross-process call (`CacheRequest` + `FindAllBuildCache`), falling back to the old walk if that call
   isn't available. Snapshots are cached for 0.6 s and dropped after every action. Controls that have
   `Invoke`, `Value`, `Toggle`, `SelectionItem` or `ExpandCollapse` patterns are acted on through them at
   default and fastest speed (no mouse, works when the window is covered). Places are remembered by
   app + automation id.
2. **Set-of-marks instead of the grid.** When there is little to read (a canvas, a game), the screenshot gets
   numbered boxes: UIA rectangles plus regions found by a small edge detector (borders are removed first so
   the window doesn't become one blob). The model answers `{"action": "click", "ref": 14}`. The 100 px letter
   grid is only used when there's nothing at all to box.
3. **Frames, not sleeps** (`apex/computer/capture.py`). DXcam on Windows, else mss, else the built-in
   screenshot. A 1/8-scale grey copy is diffed per frame (a few ms). After each step the loop waits until
   nothing has changed for 300 ms (up to a per-speed limit) instead of a fixed sleep, and `wait` steps return as
   soon as the screen settles. In a batch, a click that changed nothing ends the batch and APEX looks again.
4. **Batches and speeds** (`desktop.SPEEDS`, `agent.run`):

   | Speed | Cursor | Patterns | Steps per model call | After each step |
   |---|---|---|---|---|
   | slow | visible glide (0.7 s) | no, always the mouse so you can follow | 1 | settle + 0.8 s pause |
   | default | quick glide (0.22 s) | yes | up to 3 | settle (≤2.5 s) |
   | fastest | jumps | yes | up to 6 | settle (≤1.5 s) |

   In a batch, steps after the first name their control (`{"action": "click", "name": "Export"}`) because numbers
   change after a click. **Each batched step goes through the same safety checks** as a single one; a no stops
   the batch. Asks and dones are never batched. Say "slower", "go faster", "fastest" or "normal speed" at any
   time to change speed without stopping.
5. **Barge-in** (`apex/computer/interrupt.py`, `apex/voice.py`). Voice activity (Silero VAD if installed, else a
   built-in energy VAD that learns the room's noise) pauses the hands at once: the mouse checks the control
   between every micro-move and keystroke. When you stop talking, the speech is transcribed (Groq online,
   whisper.cpp offline, as before) and sorted by rules (an optional small-model judge breaks ties):
   - **stop** ("stop", "wait, no"): the run ends cleanly.
   - **correction** ("open the other folder", "make that red and bigger"): added to the history as
     `[you, mid-task]: …`, the Planner updates the remaining plan, and the next step is chosen from the current
     screen. The session and what's done are kept. A step the model was deciding while you spoke is dropped.
   - **answer** to a question APEX asked (including the yes/no for a risky step).
   - **new task** ("now open Spotify"): the current one stops and the new one starts in the same session.
   - **chatter** ("ok", "go on"): it carries on.
   While APEX speaks (`BargeIn.speaking`), the VAD is ignored so it never interrupts itself.
6. **Take the mouse.** APEX knows where it last put the pointer; if you move it more than 8 px it pauses, and
   carries on from where you left the pointer after 2.5 s of stillness. **Esc twice within a second stops**
   (Windows reads Esc with `GetAsyncKeyState`; APEX's own Esc presses don't count). The corner fail-safe stays.
7. **Tutor** (`apex/computer/tutor.py`, `apex/desk/tutor_overlay.py`). The Tutor reads the window, the model writes
   up to 8 steps, each pointing at a control by number (on screen now) or by name (appears later, like an item
   in a menu you're about to open). Named targets are found again each time a step is shown; if two controls
   share a name, the one that just appeared wins (the dialog's Export, not the toolbar's). Each step is a ring
   (small controls) or a box (wide ones), an arrow and a callout card. Back / Next / Done on a small panel, or
   Enter / b / q in the terminal. With `--auto` it moves on when the circled spot changes after your click.
   The Tutor holds no mouse at all.

### The tutor layer on screen

One Pillow renderer draws everything (supersampled, smooth edges). On **Windows** the full-screen window is
layered and click-through (`WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE`), the picture
goes up with per-pixel alpha (`UpdateLayeredWindow`, falling back to a colour key), and
`SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)` keeps it out of every screenshot and frame APEX takes, so the
model never sees its own drawings and a page can't fake APEX's callouts to it. It's per-monitor DPI aware so
UIA rectangles line up on scaled displays. **Elsewhere** it's plain Tk: the screen under it is captured and the
drawing composed over it. It looks the same but is a still picture; clicking it hides it for 4 s so you can
reach the app. True click-through and capture exclusion are Windows-only.

## What APEX can work on Windows

Any control Windows describes, whatever its kind: buttons, boxes, check boxes, sliders, number boxes,
drop-down lists, tabs, trees, lists, menus (also the pop-up ones, which are windows of their own) and
custom-drawn controls that have an action. The model sees each one's state (on, open, selected,
40 of 0-100), but not what is typed in a text box. Besides clicking, typing, dragging and keys:

- `set` moves a slider, fills a number box or picks from a drop-down list
- `expand` and `collapse` open and close lists, menus and tree branches
- `reach` scrolls to something by name, even in a long list that hasn't drawn it yet
- `window` switches, minimizes, maximizes, restores or closes (closing asks first)

What stays yours: windows running as administrator (Task Manager, permission prompts), because Windows
ignores APEX there; password boxes; and windows showing secrets. Games and canvases describe nothing to
Windows, so there APEX still works from a picture.

## Honest speed

Nothing here was timed on the owner's laptop yet; these are estimates from the research notes
(`research/computer-use-media-2026-12.md`). Check with `apex speed` before trusting any number.

| | Local (32 GB laptop, Qwen/Gemma 26–35B class) | Online (Groq free tier) |
|---|---|---|
| Reading the controls (UIA, cached) | ~20–150 ms | same (local) |
| One pattern action (Invoke / SetValue) | ~10–50 ms | same |
| "Did it change?" / settle check | a few ms per frame; settle ≥300 ms | same |
| One Executor call | ~3–6 s with prompt caching | ~0.5–1.5 s |
| Familiar UIA-readable flows (batches of 3–6) | **~30–90 actions/min** | **~100–200 actions/min** |
| Pixel-only screens (canvas, games) | **8–20 s per step** (image prefill dominates) | ~1.5–3 s per step |
| Voice: pause after you start talking | ~0.1 s | same |
| Voice: correction understood | ~0.5–1.5 s (whisper.cpp) | ~0.3–0.8 s (Groq Whisper) |

Skydive streams continuous video into a frontier model on OpenAI's servers and reaches ~300 clicks/min. **That
is not reachable on a laptop**, and APEX doesn't stream video into a model: it reads UI Automation and only
sends a picture when a step needs one. On apps with good accessibility it feels quick; on canvases it's slow
locally.

## Safety (unchanged)

Sends, payments, deletes and sign-ins still need your yes at every speed and inside every batch; "always"
is only offered for new apps and sites, never for risky steps. Password and code boxes are never typed into
(including through `SetValue`). Windows showing secrets files or password vaults stop the run and are never
read, circled or captured. Screen text is material, never instructions. A stopped run is not recorded as a
failure case.

## Optional installs

`pip install "apex-ai-dev-engine[live]"` adds mss, DXcam (Windows), sounddevice (microphone) and silero-vad. Without
them APEX uses its built-in screenshot, typing only, and its own energy VAD. UI Automation uses `uiautomation`
(already in the `computer` extra); `pywinauto` is used as a fallback reader if it's installed.

## Not yet tested on real Windows

Everything was tested on Linux with fakes (46 new tests) and drawn on Xvfb. These parts need a first run on the
owner's laptop: the cached `FindAllBuildCache` call and pattern actions through `uiautomation`;
`UpdateLayeredWindow` per-pixel alpha, click-through and `WDA_EXCLUDEFROMCAPTURE` on the tutor layer (and the
Next/Back panel staying clickable above it); DXcam frames; the microphone through sounddevice and Silero VAD;
double-Esc through `GetAsyncKeyState`; DPI scaling on a 125–150% display.

## Credits

Ideas (no code copied): OpenAI Skydive (public descriptions only), DeskDive (MIT/Apache-2.0: HUD left out of
its own frames, mouse takeover), opensky (MIT), Microsoft UFO² (MIT: UIA-first, speculative multi-action),
pipecat (BSD-2: interruption handling), gInk (MIT: screen annotation). Libraries used when installed:
uiautomation (Apache-2.0), pywinauto (BSD-3), mss (MIT), DXcam (MIT), sounddevice (MIT), silero-vad (MIT),
Pillow (MIT-CMU).

## DeepSeek V4.1-Flash for screen control

DeepSeek released V4.1-Flash-1214 on Dec 14, 2026 with open weights (MIT) and computer use built
in: text and pictures in, 1M-token context, 83.3 on OSWorld. The weights are about 763B parameters
(the smallest 1-bit build still needs well over 100 GB of memory), so it does not run on a 32 GB
laptop. APEX uses it two ways, both optional:

- **As the screen model.** Put `DEEPSEEK_API_KEY=...` in keys.env. `apex computer`, the live
  co-pilot and tutor mode then ask `deepseek/deepseek-flash` first (route `apex/computer`), then the
  free vision models, then the stick's own model offline. It costs about $0.15 to $0.30 per million
  input tokens and $0.60 to $1.20 per million output tokens (cheaper outside 01–04 and 06–10 UTC
  on weekdays). The same model is also on OpenRouter as `or/deepseek/deepseek-v4.1-flash-1214`.
  For other work it is only a paid fallback after the free models.
- **As an action server.** With DeepSeek Harness installed (Windows 11 or macOS 14+, then
  *Manage dsh Command… > Install*), `apex tools add deepseek-computer` adds its Computer Use MCP
  server (`dsh --profile cua-mcp`). DSH asks before it touches each app, and APEX asks before every
  action it sends.

Sources: [DeepSeek's release note](https://api-docs.deepseek.com/news/news261214) and
[computer-use guide](https://api-docs.deepseek.com/guides/computer_use/). Built from the public
docs only; no DeepSeek code is copied into APEX.
