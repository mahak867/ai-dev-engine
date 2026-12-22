# The chat panel

The panel under the bar: what APEX is doing on the left, the conversation on the right, and a row of
settings along the top. The dock, the agent sprites and how they move, and the bar itself are not part
of this and did not change.

## What changed

- **Markdown is rendered.** Answers from APEX and from the agents show headings, bold, tinted inline
  code, lists with a hanging indent, quotes, links and tables instead of raw `#`, `**` and backticks.
- **Code blocks** sit in their own dark block with the language on the left and **Copy** on the right
  ("Copied" for a moment after a click). Long lines scroll sideways instead of wrapping; a block taller
  than 18 lines scrolls inside itself. When Pygments is installed the code is coloured with five muted
  colours; without it the code is plain. Wide tables get the same kind of block.
- **Streaming without flicker.** While an answer comes in, finished blocks are drawn once and never
  again; only the paragraph still being written is redrawn (at most every 60 ms). An open code fence
  shows as plain mono lines until its closing fence arrives, then becomes a code block.
- **Messages.** No bubbles or avatars. Each turn has an author line (agent colour dot, name, time in
  muted text). Your own messages sit on a slightly lighter card. One-line statuses (mode changed,
  "I'm still answering") are a single secondary line with no author; errors are red text.
- **Scrolling.** The chat follows new text only while you're at the end. Scroll up to read and a
  **New messages** button appears instead of the view jumping.
- **Thinking.** One quiet line at the bottom right counts the seconds ("Thinking · 3 s",
  "Answering · 6 s"). Nothing pulses.
- **Empty chat.** "What should APEX do?" and three suggestion cards: two put an example in the bar to
  edit and send, the third shows `/help`. Before any agent has worked, the activity column says what
  it is for.
- **Copy chat** (under the chat) copies the whole conversation as Markdown, the answers as they were written.
- **Controls.** Every button is a quiet text button that takes a raised fill on hover; Tab reaches it,
  Space or Enter presses it, and keyboard focus shows a violet ring. The connection and permission
  pills carry a real status dot instead of a `●` character. **Dashboard** and **Online version** moved
  into **More** (its first two items) to keep the top row calm. Questions that need a yes (file jobs,
  tool calls, hand-overs) show in a card above the buttons with **Yes** as the one off-white button.
- **Only useful buttons.** Stop, Copy chat, New chat, Undo file job and Open folder each show only while
  they can do something, always in the same order.
- **Activity column.** Hours and minutes in mono, the agent's colour dot, the agent's name, then what it's doing,
  with wrapped lines lined up under the text.

Everything that was there still works: Auto / Online / Offline, the connection and permission pills,
More (Dashboard, Online version, /help, the online address, start at login, reduce motion), Dock (on the
bar), Stop, Copy chat, New chat, Undo file job, Open folder, the weak-internet offer, @agent chats, hand-overs and
tool-call questions.

## Look

| Role | Colour |
|---|---|
| Panel surface | `#141415` |
| Your messages, cards, menus | `#19191b` |
| Hover, thumb | `#232325` |
| Inline code text | `#cfcdf8` |
| Code blocks | `#0f0f10` |
| Hairlines | `#252525` |
| Text: primary / secondary / muted | `#ededed` / `#a1a1a6` / `#85858b` |
| Done / failed / warning dot | `#4cc38a` / `#e5484d` / `#c9a24a` |
| Accent (selection, focus ring, APEX dot) | `#5350D1`, solid, never a gradient |
| Link text | `#8f8cf0` (the accent lifted so text stays readable on the dark surface) |

Agent colours appear only as 8 px dots, never on text or surfaces. Type sizes are in pixels: body 14,
author lines and controls 12, headings 17 / 15 / 14 semibold, code 13 mono. Two weights only. Spacing
is on a 4 px grid: 16 px panel padding, 20 px between turns, 8 px between paragraphs.

Fonts: Segoe UI Variable Text (or Segoe UI) and Cascadia Mono (or Consolas) on Windows; SF Pro Text and
SF Mono (or Menlo) on macOS; Inter and DejaVu Sans Mono on Linux when installed. Headings use
Segoe UI Semibold where it exists, otherwise the UI face in bold.

Motion: hover fades take 120 ms and the segmented control slides; both are instant with **More >
Reduce motion** or `APEX_REDUCED_MOTION=1`.

## Code

- `apex/desk/md.py`: the Markdown parser and layout (pure, tested in `tests/test_desk_md.py`), and the
  Tk side: `View` (tags and insertion), `Stream` (one message being written), `CodeBlock`, `ThinScroll`.
- `apex/desk/ui.py`: the panel's layout, `TextButton`, `Chip`, the restyled `Segmented`, and the
  methods that write turns (`_begin`, `_say_you`, `_say_apex`, `_note`, `_section`, `_flush`).
- `apex/desk/chat.py`: `transcript()` for Copy.

No new dependency. Pygments (BSD-2) is used only if it's already installed.

## Credits

The style rules come from two design skill sets, summarised in our own words in the research notes:
Unslop by Damir Sokolovsky (CC-BY-4.0) and Impeccable by Paul Bakaus (Apache-2.0). No text, code or
token tables were copied from either.

## Screenshots

`/mnt/project-files/apex-test-shots/chat-remake/` on the build machine: the same conversation before
and after, the empty state, an answer mid-stream, an @agent pair answering, a question card with the
weak-internet offer, and the More menu.
