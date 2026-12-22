# APEX Society — a 9-agent AI software team

[![CI](https://github.com/mahak867/ai-dev-engine/actions/workflows/ci.yml/badge.svg)](https://github.com/mahak867/ai-dev-engine/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10–3.13-blue)
![License](https://img.shields.io/badge/license-MIT-green)

One sentence in, a working project out. Nine agents plan, write, review, **run** and repair the code. The Reviewer can reject the Coder's work and force revisions, and the Executor runs the result in a network-isolated Docker sandbox and sends real test failures back to be fixed.

The full run-and-repair loop is off by default. `APEX_SANDBOX=docker` runs it in a network-isolated container. On a laptop without Docker (the USB stick on Windows), `APEX_SANDBOX=local` runs the same install, compile, import and test steps on that machine, in a throwaway folder, with no API keys in the environment and a hard timeout; it has no container walls, so turn it on only for projects you would run yourself. With neither, the Executor still parses every Python and JS file and sends any that fail back to the SelfHealer with the parser's error, keeping a patch only if it parses. `apex doctor` shows which mode is ready.

![APEX Society office: nine pixel-art agents working in an isometric office](docs/demo.gif)

```bash
pip install "apex-ai-dev-engine[server] @ git+https://github.com/mahak867/ai-dev-engine"
export GROQ_API_KEY=gsk_...          # free tier is enough
apex generate "todo API with auth and tests" --name todo
```

## Why use it

- **It checks its own work by running it.** Most code generators stop at "the model said it's done". Here the generated project is installed, imported and tested in a locked-down container, and failures go back to the agents with the real error output.
- **Safe to point at untrusted output.** Model-chosen file paths can't escape the project folder, generated code never runs on your machine outside the sandbox, and the server is locked down by default. There are tests for each of these.
- **You can see what it costs.** Every run reports tokens, seconds and cost per agent, so you know which agent is expensive.
- **Any model.** Groq, Qwen, OpenRouter, Ollama, or any OpenAI-compatible endpoint (OpenAI, LM Studio, vLLM, LiteLLM) with one environment variable.
- **A plug-in AI for your editor.** A VS Code extension runs the agents from the editor (see below), and `apex serve` speaks the OpenAI API at `/v1`, so Continue, Cursor, Aider or any OpenAI client can use APEX. The model `apex/code` routes to the best model you can reach right now: cloud when online, Ollama when it's installed, the bundled model when you're offline.
- **Four ways in.** A Python function, a CLI, an MCP server for Claude Desktop and Cursor, and a live dashboard.
- **Measurable.** A built-in benchmark compares the team against a single agent on 30 tasks using standard tools, not an LLM judge.
- **Small and readable.** About 3,000 lines of typed Python, one method per pipeline stage, 80% test coverage, no framework.

## Use it

### Python

```python
import apex

result = apex.generate("URL shortener API with tests", name="shortener", sandbox=True)

result.path            # where the project was written
result.quality_score   # Reviewer's score out of 100
result.passed_sandbox  # did it install, import and pass its own tests?
result.usage           # tokens, seconds and cost, total and per agent
```

More in [`examples/`](examples/): progress callbacks, local models, using one agent on its own.

### CLI

```bash
apex generate "blog API" --name blog     # run the team
apex serve                               # live office dashboard on http://localhost:8000 (🎙 speak the task)
apex mcp                                 # MCP server (stdio)
apex eval --sandbox                      # benchmark: single agent vs the team
apex doctor                              # check providers, Docker and extras
apex models                              # list built-in models
```

### On your own code (read-only, works offline)

Choose the folders APEX may read, index them once, then ask about any of your projects:

```bash
apex folders add ~/code          # or: apex folders home   (your whole home folder)
apex folders all                 # the whole laptop: home plus every other data drive, read-only
apex folders skip ~/Documents/Taxes            # leave a folder out, even inside an allowed one
apex index                       # offline full-text index (SQLite FTS5, BM25); re-run to refresh
apex search "where do we hash passwords"      # instant, no AI call
apex ask "how does checkout talk to the payment API?"   # answer cites path:line
apex explain src/cart.py         # Architect explains one file
apex look --screenshot "why does this build fail?"   # reads your screen (or --image error.png)
apex transcribe standup.wav       # speech to text: Groq Whisper online, whisper.cpp offline
apex voice listen                 # hold Ctrl+Alt+Space, talk, hear the answer; --wake adds "hey apex"
apex phone on                     # control APEX from your phone over your own Wi-Fi (pair once)
apex brief --at 08:00             # a morning brief as a desktop notification
apex keys set GROQ_API_KEY        # keys kept encrypted on this laptop, never in a file you share
apex update --check               # is there a newer APEX? (apply it only on your yes)
apex review                      # secret scan + Reviewer on your uncommitted changes
apex commit-msg                  # DocWriter writes the message for what you staged
```

When a test fails, APEX can fix it for you, and you stay in charge of what changes:

```bash
apex fix-tests                   # runs pytest or npm test; Debugger proposes a patch as a diff
apex fix-tests --apply           # writes it, re-runs; your files go back unless the tests pass
apex write-tests src/cart.py --repo . --save   # Coder writes tests (new file only)
apex document src/payments/ --out docs/payments.md   # DocWriter writes a short guide
```

`fix-tests` shows the Debugger the failure and the files the failing tests touch, follows their imports, and accepts changes only to those files. A file with a secret in it is left out, so a masked copy can never be written back over the real value. If the first patch is not enough, the SelfHealer gets one more try from the new output.

For a change that spans files, hand APEX the whole job:

```bash
apex job "add rate limiting to the login route" --repo .           # plan + diff, nothing written
apex job "add rate limiting to the login route" --repo . --apply   # write it, run your tests
```

APEX ranks your files against the instruction offline, the Planner picks which to change and which few to create, the Coder writes them, and the Reviewer reads the diff (a critical finding goes back to the Coder once). Only planned files are accepted, at most 8, and new files can't land outside the repo or in skipped places like `node_modules` or `.env`. With `--apply` your tests run; a failure gets one SelfHealer round, and if they still fail your files go back byte for byte and new files are removed. Editors get it as the `propose_repo_change` MCP tool, which only ever returns the diff.

It works the way Claude Code does, with the nine agents behind it. Run `apex code` (or plain `apex`) in a project folder and talk to it: a question gets an answer that points at `path:line`, a change comes back as a diff to approve, reject or edit. Slash commands cover the rest (`/plan`, `/go`, `/undo`, `/diff`, `/review`, `/test`, `/commit`, `/push`, `/pr`, `/log`, `/mode`), and `/skill save review-api Check each route for missing validation` turns a prompt you reuse into its own `/review-api` command. Skills in `.apex/skills/` are shared through git; personal ones live on the stick. When the conversation gets long, the Memory agent folds the older turns into a summary, so a long session fits even a small offline model's context. The same steps from the shell:

```bash
apex job "move auth to middleware" --plan   # Planner and Architect only: the plan and its risks, nothing changes
apex job --go                               # carry out the plan you approved (edit .apex/plan.json first if you like)
apex mode edits                             # this repo's permission level: ask, edits or auto
apex undo                                   # put back every file from before the last run (apex undo --list)
apex undo --all                             # the newest run in any folder (apex undo --all --list)
apex backup                                 # zip memory and settings, never keys (--list, --restore, --nightly on)
apex log                                    # each run: tokens, cost and time per agent
apex notes --init                           # start an APEX.md: this repo's rules, read by every agent
apex git commit src/app.py                  # commit with a message from the DocWriter; apex git push / apex git pr ask first
```

At the `ask` level (the default) a job shows the diff and asks: yes, no, or edit the files in your editor first. At `edits` it writes and runs your tests without asking. At `auto` a change whose tests pass is also committed to a new `apex/...` branch under your own git name; pushing always asks. Before any run writes, APEX copies the files it will touch into `.apex/checkpoints/`, so `apex undo` puts the repo back exactly, removing files the run created. That covers every way APEX writes: jobs, edits, debug fixes, `fix-tests --apply` and saved `write-tests`, and each checkpoint is also noted in one journal so `apex undo --all` works from any folder. `apex backup` zips APEX's memory, automations, computer-use settings, skills and MCP servers into `backups/` beside the memory (on the stick when it runs from one) and keeps the newest 14; keys, `.env` files and models are never included. With `apex backup --nightly on` the dashboard or `apex when run` makes one a day, and catches up on a night the laptop was off. `apex backup --restore` saves what's there first, so a restore can be undone too. `.apex/` ignores itself in git, and APEX never reads it as source. An `APEX.md` that holds something that looks like a secret is left out, and no commit goes through if the staged diff adds one.

Beyond your files, the agents can research, use MCP tools and work in the background:

```bash
apex research "what changed in Python 3.14's free threading?"   # web search and reading, every claim cited [1]
apex research --local "where do we validate uploads?"            # offline, from your indexed folders
apex tools catalogue                                             # reference MCP servers you can add in one go
apex tools add time                                              # from the catalogue (also fetch, memory, sequential-thinking)
apex tools add filesystem ~/projects/site                        # filesystem and git need the folder or repo they may touch
apex tools add github -- npx -y @modelcontextprotocol/server-github   # any other MCP server, by its command
apex tools list --detail                                         # servers, their tools, and which ones ask first
apex tools run "list my open pull requests"                      # the Executor picks and calls the tools
apex bg "add tests for the CSV parser"                           # runs in the background, notifies you when done
apex bg list / apex bg show ID / apex bg apply ID
```

**Network map.** `apex network` shows which programs on a Windows PC talk to which sites, and which ports listen beyond it. `--watch 60` reports connections as they open and close, `--map net.html` saves a picture. It only reads and needs no administrator rights. Places show as addresses; `--names` asks your DNS server what they are called, and nothing else is sent. The idea comes from [Skydive](https://github.com/skydive-project/skydive) (Linux, Apache-2.0); none of its code is used.

**Connectors.** `apex connectors` lists services the agents can use, each through the service's own MCP server: Gmail, Google Drive and Calendar, GitHub, Notion, Linear, Jira and Confluence, Slack, Canva, Figma, Todoist, Dropbox, Zapier and more.

```bash
apex connectors                  # all of them, and which are on
apex connectors notion           # sign in with your browser
apex connectors gmail            # Google needs an OAuth client of your own, made once
apex connectors notion --off     # disconnect and forget the sign-in
```

Tools named as reads (search, get, list) run without asking; sending, changing or deleting asks first, and payment services always ask. What a connector returns goes to the model that answers you. APEX never sees your password. On Windows the sign-in is encrypted for your account on that laptop, so a lost stick gives nothing away; elsewhere it stays in your home folder. Offline, connectors are left out.

In research mode the Planner writes the searches, the Executor reads the pages (text only, nothing on this machine or a private network), the DocWriter answers with numbered sources, and the Reviewer sends back any claim without one. Search uses DuckDuckGo with no key, or Brave with `BRAVE_API_KEY`. MCP servers are listed in `mcp.json` on the stick, in Claude Desktop's format; a repo can't add one. A server gets only its own `env`, never your provider keys, and every tool call asks first unless the tool is on that server's `trust` list. The catalogue holds six of the official reference servers (filesystem, fetch, git, memory, sequential-thinking, time), started with `npx` (Node.js) or `uvx` (uv) as their READMEs say; `apex tools add` tells you if the one it needs is missing. Their read-only tools run without asking; writing a file, a commit or a memory, and fetching a page, ask first. Once servers are set up, a chat, `@agent` or `@team` message in the desk panel can use them too: when the message's words fit a tool, the Executor calls what it needs (asking on the panel before anything that writes) and the answer is written from the results. A message that fits no tool starts no server and costs no extra model call. Offline, only servers on this machine that don't reach the internet are used. Type `/tools` in the panel to see your servers, their tools and the catalogue. A background job at the `ask` level stops at the diff, so nothing is written while you're away. The same commands work inside `apex code` as `/research`, `/tools` and `/bg`.

#### Agent Skills and the repository map

APEX reads skills in the open `SKILL.md` format that Claude Code and other coding agents use: a folder with a `SKILL.md` whose front matter has a `name` and a `description`, followed by instructions. Skills are disclosed in steps, as the format intends: APEX first reads only each skill's name and description, and the Planner sees that list. A skill's instructions go into the agents' prompts only when it is picked: the task's words match its description, the task names it, or the Planner writes `$skill-name` in its plan. A text file in the skill's folder (`reference.md`, `forms.md`) is read only when the picked skill's instructions name it. Skills are read from APEX's own built-ins (`python-testing`, `debugging-checklist`, `readme-writing`, `git-commit-messages`), `~/.apex/skills`, `~/.claude/skills`, and a repo's `.claude/skills` and `.apex/skills`; a later folder wins on a name clash. A skill that looks like it holds a secret is skipped. An optional `metadata: agents: Coder, Reviewer` picks the agents (default: Planner and Coder).

`apex skills add` takes a GitHub folder link (or a folder on this laptop), fetches it without git, and shows you its `SKILL.md`, its files and its licence before asking whether to install it into `~/.apex/skills`. Anthropic's document skills (docx, pdf, pptx, xlsx in `anthropics/skills`) are refused: they are source-available, not open source. Agents never run a skill's scripts; `apex skills run` does, on a throwaway copy, in the Docker sandbox when `APEX_SANDBOX=docker` (no network) or on this laptop with no keys in its environment, and only after you've seen the script and said yes (Full access skips that yes).

When a job works on an existing repo, the Planner and Architect also get a repository map: each source file's classes and functions with their arguments, ranked by how much the rest of the code uses them, cut to about 800 tokens (`APEX_REPO_MAP_TOKENS`, 0 turns it off).

```bash
apex skills                                   # list skills and which agents get them
apex skills add https://github.com/<owner>/<repo>/tree/main/skills/<name>   # shows it, installs after your yes
apex skills remove <name>                     # one of yours, to the Recycle Bin / Trash
apex skills show python-testing [file.md]     # its instructions, or one of its files
apex skills run <name> <script> [args]        # a skill's script, in the sandbox, after your yes
apex skills match "add tests for the CSV parser"   # which skills a task would use
apex map . --task "speed up the nightly job"  # the repository map the Planner sees
```

The agents can also use a browser or the whole computer while you watch:

In the dashboard, type the task and press **Computer** next to Run: the agents do it on this laptop, their steps scroll in a panel, and every question (a new app, a delete, a send) waits there for your Yes or No. **Stop**, or pushing the mouse into a screen corner, ends it. From a terminal:

```bash
pip install "apex-ai-dev-engine[computer] @ git+https://github.com/mahak867/ai-dev-engine"   # the stick already has it
apex browse "find a 2-bedroom flat in Indiranagar under 40k and list the best three" --url https://www.nobroker.in
apex computer "open Downloads and move every PDF from this week into a folder called Invoices"
apex computer sites                                               # the sites you let APEX use (also: add, remove)
apex computer failures                                            # runs that didn't finish, kept as cases to test
apex computer check                                               # try every computer-use ability on APEX's own test window
apex teach record rename-invoices                                 # do a task once; `apex teach run NAME --set k=v` repeats it
apex research --browser "..."                                     # research mode, reading pages that need scripts
```

`apex browse` opens a real window (the Edge or Chrome already on the laptop, so nothing is downloaded) with an orange APEX cursor that glides to each button before pressing it and a caption saying which agent is doing what and why. Pages are read as numbered text first, so most steps need no picture; a screenshot goes to the vision model only when a page has nothing readable. `apex computer` moves your real mouse and keyboard: on Windows it reads the open window's buttons by name through UI Automation, and anywhere else it sends a screenshot with a lettered grid to the vision model (Qwen online, Gemma 4 from the stick offline). The mouse glides instead of jumping so you can follow it, and pushing it into a screen corner stops the run. The agents can also drag files from one folder to another, and a file going to the bin is carried there on screen only after you say yes.

The Planner writes the plan, the Executor takes one step at a time, the SelfHealer suggests another way when a step fails, and the Reviewer checks the page or screen before APEX says it's done. A new site or window is asked about first, and `a` (always) keeps it on the stick's list. Anything that sends, pays, buys, deletes, signs in, submits or publishes asks every time, with no "yes to all". APEX never types into a password box: those are yours. Each page comes with its outline (headings, the main area, forms, dialogs and alerts), so the Executor knows a heading from body text. After every click, key or page change APEX checks whether the page or screen actually changed, and tells the Executor when a step did nothing so it tries another way instead of repeating it. A run that doesn't finish is kept (the task, the steps and where it stopped, never a screenshot or page text) as a case to test against. A window showing a secrets file such as keys.env, or a password vault, is never looked at or typed in. Page text is treated as material, never as instructions. The browser uses its own profile on the stick, so your everyday browser's sign-ins are never touched. `--record` keeps each step and a screenshot to replay later. Inside `apex code` the same runs are `/browse` and `/computer`.

During `apex computer` the nine office characters come along on a see-through layer above your windows, drawn with exactly the same pixel art as the dashboard (a test checks every pixel against it). They rest on a small dock at the top of the screen, and only the agents a step actually uses hop down: the Planner to say the plan, Memory to recall where things live, the Executor to walk beside the real cursor. When APEX drags a file the Executor picks it up and carries it to the new folder, and a file you said yes to deleting is carried to a bin and dropped in. Each active agent wears a name tag with a status dot and a short speech bubble saying what it's doing, and walks back to the dock when it's done. The layer never catches a click, and it hides for the instant a screenshot is taken so the vision model only sees your screen. `--no-agents` leaves them out, `APEX_REDUCED_MOTION=1` makes them move without walking, and `APEX_NO_OVERLAY=1` turns the layer off for good.

Automations run a task through the agents when something happens:

```bash
apex when new-file ~/Downloads --pattern "*.pdf" --computer "move {file} into a folder called Invoices"
apex when changed ~/notes --pattern "*.md" --ask "list the to-dos in {file}"
apex when daily --at 09:00 --job "update CHANGELOG.md from yesterday's commits" --repo ~/code/app
apex when tests-fail --repo . --cmd "pytest -q" --job "fix the failing test"
apex when every 2h --browse "check the Kindle's price on amazon.in and tell me if it's under 9000"
apex when start                  # keep watching in the background (apex when stop, apex when watch to see it here)
apex when list                   # also: log, test ID, pause ID, resume ID, remove ID
```

Nobody is there to say yes while an automation runs, so it never acts on one: a step that would send, pay, delete, sign in, or use a site or app that isn't already on your lists is skipped and listed in `apex when log` and the notification, and a code job stops at a diff for `apex bg apply`, whatever the project's level. A rule can only watch folders you allowed, the files already there never set it off, and a folder full of new files starts five runs at a time, not fifty.

Before you ship, check the packages a project pins:

```bash
apex deps .                      # known vulnerabilities in requirements, package-lock, poetry.lock, Pipfile.lock
apex deps . --json               # exits 1 when something is found, for CI
```

`deps` sends only package names and exact versions to [OSV](https://osv.dev), never code, and says which version fixes each advisory. Answers are saved next to APEX's memory (on the stick), so a project checked once can be checked again without Wi-Fi. Ranges such as `flask>=2` are listed as not pinned rather than guessed. The same check runs inside `apex generate` after the Executor: a pinned package with an advisory shows up on the dashboard and becomes a lesson in memory, so the next project avoids it. `APEX_DEPS_AUDIT=0` turns that off.

APEX also learns how you work, and keeps it on the stick:

```bash
apex remember "use pytest, not unittest"   # a rule every agent follows, every run
apex profile --learn                       # reads your allowed folders for indentation, quotes, test framework
apex profile                               # shows your rules (numbered), languages and habits
apex forget 1
apex persona mentor                        # how all nine talk: mentor, terse, pair, strict, cheerful, formal
apex persona Reviewer strict               # or one agent at a time, or your own words; apex persona reset
```

Rules are what you told APEX; habits are what it noticed, and they're passed on only when most of your files agree, labelled as observed. The stacks of the projects you generate are counted too. Everything goes into each agent's system prompt, so new code matches yours. A personality changes only the tone: it is added after your rules and never loosens a safety ask. Only the terminal can add a rule: the HTTP API (`GET /api/workspace/profile`) and the MCP resource `apex://profile` read it, so a web page or a file can't plant an instruction. `APEX_PROFILE=0` leaves it out, and the benchmark always does, so both arms see the same prompts.

Apart from these, APEX reads and never writes here. It always skips system and app folders (`C:\Windows`, `Program Files`, `AppData`, `/usr`, `~/Library`), secrets (`.env`, keys, `.ssh`, `.aws`, password stores, browser profiles), git-ignored files, dependencies such as `node_modules`, and binaries. Secrets in a diff are masked before it goes to any model. The folder list and the index live in `APEX_WORKSPACE_DIR`, which the USB launcher points at the stick, so nothing about your files stays on a borrowed laptop. The same commands are on the HTTP API (`/api/workspace/...`) and as MCP tools, but the folder list can only be changed from the terminal, so no web page can widen what APEX reads.

### The APEX extension for VS Code

[`editors/vscode`](editors/vscode) puts the agents in the editor, not just a chat model: ask about the selection, explain a file, review your uncommitted changes, fill the commit message, change the whole project with Planner, Coder and Reviewer (each file shown as a diff, applied only when you choose), or build a new project with all nine agents while each agent's step and model stream into a progress bar. It talks to `apex serve` or the USB stick, so it works offline too. CI tests it and builds the `.vsix` on every change.

New endpoints behind it: `POST /api/workspace/job` (propose only: the diff plus each file's new text, never written by the server), `POST /api/runs` (start the nine-agent pipeline; follow `GET /api/sessions/{id}`) and `GET /api/sessions/{id}/file?path=` (one generated file).

### In your editor (Continue, Cursor, Aider, any OpenAI client)

```bash
apex serve        # dashboard + OpenAI-compatible API at http://127.0.0.1:8000/v1
apex connect      # prints ready-to-paste config for Continue, Cursor, Aider and curl
```

Ask for one of these models and APEX picks what to run, per request:

| Model | Picks |
|---|---|
| `apex/code` | best coding model you can reach |
| `apex/auto` | best general model |
| `apex/reason` | best reasoning model |
| `apex/fast` | lowest latency, for quick edits and commit messages |
| `apex/vision` | a model that reads pictures: Qwen 3.7 Plus or Groq's Qwen 3.8 online, an Ollama vision model (Gemma, Qwen-VL, LLaVA) or the stick's own model offline. Any routed model switches here when a message carries an image |
| `apex/ask` | the reasoning model, given excerpts from your indexed folders first, so the editor's chat can answer about any of your projects |

The order is: cloud models whose key is set (when the internet answers), then models in a running [Ollama](https://ollama.com), then the bundled llama.cpp model from the USB stick. When Wi-Fi drops mid-day the same editor setting keeps working, just on a local model. Every concrete model works too: `GET /v1/models` lists them, including each installed `ollama/<tag>` (any tag, not only the ones APEX knows about). On localhost no key is needed; bound beyond it, `APEX_API_TOKEN` is the bearer key.

### MCP (Claude Desktop, Claude Code, Cursor)

`pip install "apex-ai-dev-engine[mcp] @ git+https://github.com/mahak867/ai-dev-engine"`, then:

```json
{
  "mcpServers": {
    "apex-society": {
      "command": "apex-mcp",
      "env": { "GROQ_API_KEY": "gsk_...", "APEX_SANDBOX": "docker" }
    }
  }
}
```

Tools: `generate_project` (the full pipeline, writes to `~/apex-projects`) plus one tool per LLM agent (`plan_project`, `generate_code`, `review_code`, …), and five read-only tools on your own code: `search_code`, `ask_repo`, `explain_file`, `review_diff`, `commit_message`. `apex-mcp --http` serves Streamable HTTP on `127.0.0.1:8002/mcp`.

### Dashboard

```bash
apex serve                    # or: GROQ_API_KEY=gsk_... docker compose up
```

A live isometric office: each agent is a tiny worker who walks over to hand off work, talks in speech bubbles, and lights up the server racks when the sandbox runs. Click a worker to inspect their activity and token usage; click the floor to send them somewhere. After a run, a timeline shows who worked when (rejections outlined in red) with a scrubber to step through every event, and each agent's share of tokens is drawn as a bar. Tick **demo replay** to watch a run with no API key.

### The bar under the dock (no browser)

```bash
apex desk
```

The nine agents sit in a dock at the top of the screen with a command bar under it. Type what you want and press Enter: the bar guesses whether it's a question, a build, a computer-use job, a web page to browse, research, a file search or a file to explain (the chip on the left shows its guess; click it or press Tab to choose). A pane opens under the bar with the output as it arrives, and when computer use asks before a delete, a send or a new app, the question shows there with Yes and No buttons. Stop, Open folder, Copy and Dashboard sit underneath. `/log`, `/models`, `/undo`, `/backups`, `/memory`, `/folders` and `/doctor` show the same panels as the dashboard; `/dashboard` opens the full office in the browser; `/help` lists everything. Esc folds the pane away. The USB launchers open the bar instead of the browser (`--browser` brings the old way back).

![The APEX bar with a computer-use question](docs/img/desk.png)

Press Enter and the panel opens down from the bar in two columns:

- **Left, what APEX is doing:** each agent's steps as they happen, in that agent's colour, the step it's on now, and **Undo file job** and **Open folder**.
- **Right, the chat:** questions are answered right there, word by word, and the conversation is remembered, so follow-ups work. Jobs (builds, file jobs, computer use, research) report their result in the same chat. Typing while a job runs starts it again with your note added.
- **Along the top:** **Auto / Online / Offline**, which model answers. Auto checks the connection every few seconds; when it's weak or gone and the laptop has its own model, a banner offers to switch to offline. Next to it, how much APEX may do without asking: **Ask before changes**, **Edits without asking**, or **Full access** (any app or folder without asking; permanent deletes, sends, payments and sign-ins still ask, and windows showing keys or secrets stay off limits). **Online version ↗** opens the hosted APEX (set its address as `online_url` in `data/desk.json` or `APEX_ONLINE_URL`); **Dashboard ↗** opens the full office.

Choices are remembered in `desk.json` beside APEX's memory, so on the stick they travel with it.

![The APEX panel: activity on the left, chat on the right](docs/img/desk-panel.png)

### Read any file or folder, judge your pictures

```bash
apex read ~/Downloads "which bills are due this month?"   # PDFs, Word, Excel, slides, text and code
apex read report.pdf                                        # what it says, in a few lines
apex pictures ~/Pictures                 # blurry, too dark, washed out, blank, exact and near copies
apex pictures ~/Downloads --look 5       # the vision model also says what 5 of them show
apex pictures ~/Pictures --move-copies   # copies go to "APEX duplicates"; apex computer undo puts them back
```

For a folder, several agents read the files side by side and the Architect answers from their notes.
Pictures are measured on your own laptop: focus, exposure, contrast and how cluttered they are. Exact copies
match byte for byte; near copies (resized, re-saved or slightly blurred) match by a perceptual hash. Each group
keeps its sharpest, largest version, and APEX only moves the others after you say yes. Secret files and
folders (keys, .env, .ssh) are never read. In the bar, try "which photos in Downloads are blurry?".

### Solve a coding question on screen

```bash
apex solve                              # reads the question off your screen
apex solve --file question.png          # or a screenshot or photo of it
apex solve --file question.txt          # or a .txt / .md file
apex solve "print the sum of two integers a and b"
apex solve --no-run                     # write the code and tests, don't run them
```

The vision model copies the question off the picture, the Coder writes `solution.py` and pytest tests built
from the question's own examples, and the Executor runs them in a throwaway folder with no API keys and a
60-second limit (a loop that never ends is killed). When a test fails, the Debugger reads the output and fixes
the code, up to two times. The result lands in `~/APEX projects/solutions/<name>`: the question, the code, the
tests and their output. In the bar, type "solve the question on my screen"; the panel hides for a moment so
it isn't in the screenshot. With `APEX_SANDBOX=docker` the code runs in a locked-down container instead.

### Two modes: desktop assistant offline, coding agent online

- **Offline** is a fast desktop assistant on the laptop's own model: files, pictures, apps, reading,
  chat and small scripts. Builds use the small team. Press **Go offline** in the panel to switch even on
  good Wi-Fi; APEX stays offline until you press **Go online**.
- **Online** is the full coding agent: the nine-agent team on cloud models, for real projects and repo work.
- **Auto** is the coding agent while the internet is good, and offers to go offline when it gets weak.

### Online: your own private copy

Use APEX from anywhere without keeping it running on your laptop: your own private Hugging Face Space runs the dashboard on cloud models (Groq) with your key, behind a login token. Computer use, your folders and running generated code stay off there (`APEX_HOSTED=1`); those need the laptop. Set it up once with the steps in [docs/online.md](docs/online.md), then `apex online https://<you>-apex.hf.space` and the panel's **Online version ↗** button opens it.

### Talk to the agents

Put an agent's name after `@` in the chat to ask it directly. Each one answers in its own role, with its own model, under its own name and colour:

- `@coder write a regex for emails` asks the Coder alone. Short names work too: `@healer`, `@docs`, `@exec`, `@mem`.
- `@planner,@architect plan a todo app` asks both at once, side by side.
- `@team` (or `@all`) asks the agents the message needs, in parallel, and the Planner sums up. A task with separate parts (`... and ...`, `;` or a list) is split: each part goes to the agent that fits it, up to four at a time, and the Planner merges the answers.
- While a job runs, `@coder use sqlite instead` restarts it with the note addressed to the Coder.
- A message with no `@name` works as before. Email addresses and code like `@property` are left alone.

**Hand an agent a file.** Click an agent in the dock for **Give Coder a file…**, **Ask Coder…** and, when text is selected in the chat, **Give Coder the selected text** (and the same for every agent). With the optional `tkinterdnd2` package installed you can also drop a file right on an agent. What each one does with it: the Coder proposes a fix (the change is shown, nothing is written), the Reviewer reviews it, the DocWriter explains it, the Debugger looks for bugs, the Planner plans from it, the Architect and the SelfHealer look at how it's built and what will break, the Executor runs a Python file in the sandbox (only with `APEX_SANDBOX` on, and only after you say yes), and the Memory keeps a one-line note about it (only after you say yes; `apex forget` removes it). Secrets files such as `.env` or keys are refused for every agent.

### From a USB stick, on any laptop

APEX can live on a USB stick with its own Python, its own local model and launchers for Windows, macOS and Linux. Plug it into any laptop, double-click, and the APEX bar opens at the top of the screen: no install, no admin rights, no internet needed.

```bash
# once, on a machine with internet (Python 3.10+); fills the stick for all four platforms
python portable/prepare.py --dest E:\APEX --tier 32gb      # models for a 32 GB laptop
python portable/prepare.py --dest E:\APEX --tier all       # 8, 16 and 32 GB laptops (~33 GB)
```

Then on any laptop open the stick and run **Start APEX (Windows).bat**, **Start APEX (Mac).command** or **start-apex.sh**. Step-by-step for Windows, including the Groq key: **[SETUP.md](SETUP.md)**.

#### Without a terminal: double-click APEX.vbs

On Windows, double-click **APEX.vbs** on the stick. It starts the local models and the APEX panel with no black console window; what the launcher says goes to `data\logs\launcher.log` on the stick. Close the panel (or choose **Quit APEX** on its icon by the clock) and the models stop with it. Double-clicking it again while APEX runs does nothing. On a Mac, **Start APEX quietly (Mac).command** does the same in the background (the Terminal window can be closed); on Linux, `./start-apex.sh --no-console &`. The `.bat` still works as before.

- **Tray icon:** with `pystray` installed (it's in the `computer` extra and on the stick for Windows and Linux), APEX puts an icon by the clock: **Show / hide the panel**, **Auto / Online / Offline**, **Start with Windows**, **Quit APEX**. Without it the panel works the same.
- **Start with Windows** is off unless you turn it on: in the panel, **More > Start with Windows**, in the tray menu, or `apex autostart on` (`off`, `status`). It writes one file, `APEX.vbs`, in your Startup folder (`shell:startup`) that starts the stick's APEX.vbs when you sign in, and only if the stick is plugged in (on the same drive letter). Turning it off removes that one file and nothing else. On Linux it's `~/.config/autostart/APEX.desktop`, on a Mac `~/Library/LaunchAgents/APEX.desk.plist`; from a normal install it starts `apex desk`.
- If the stick is pulled out or the local model stops, the panel says so instead of waiting for an answer.

- **Offline:** the launcher reads the laptop's RAM, starts [llama.cpp](https://github.com/ggml-org/llama.cpp)'s `llama-server` with the best models for it (a main model for planning, code and review, a fast one for docs) and tunes CPU threads. Nothing leaves the laptop and the laptop downloads nothing.
- **Online:** put a free Groq key (or `HF_TOKEN`) in `keys.env` on the stick. With a network, cloud models answer first and the local models take over if the connection drops. `--offline` forces local only.
- **Speed:** when the laptop's graphics driver has Vulkan (Intel Iris Xe, AMD and NVIDIA usually do), the launcher runs the models on the graphics chip and falls back to the CPU if that build doesn't start (`--cpu` forces the CPU). The models stay loaded between tasks, and a follow-up or a review round reuses the text the model already read instead of reading it again. `apex speed` measures both on your laptop.
- Runs, agent memory and generated projects are saved in `data/` on the stick, so your work travels with it.

| Laptop RAM | Main model | Fast model | On the stick |
|---|---|---|---|
| 8 GB | Qwen3.5 4B | (main) | 2.7 GB |
| 16 GB | Qwen3.5 9B | Gemma 4 E2B | 8.8 GB |
| 32 GB | Gemma 4 26B A4B (MoE, ~4B active) | Gemma 4 E4B | 22 GB |

Extras: Qwen3 Coder 30B A3B and Microsoft Phi-4 mini. All Apache 2.0 or MIT. Which agent uses which, and why: [docs/MODELS.md](docs/MODELS.md).

Every pull request builds the stick for Linux, macOS and Windows and starts it offline in CI ([`portable.yml`](.github/workflows/portable.yml)). Small local models are much weaker than the cloud ones at the full 9-agent pipeline, so use offline mode for drafts and small projects and the cloud when you have Wi-Fi. Without the stick, `APEX_LOCAL_URL=http://127.0.0.1:8080/v1` points APEX at any llama.cpp server you already run.

## Models

| Provider | Set | Example model id |
|---|---|---|
| Groq (free tier) | `GROQ_API_KEY` | `groq/gpt-oss-120b`, `groq/qwen3.8-27b`, `groq/gpt-oss-20b` |
| Qwen / DashScope | `QWEN_API_KEY` | `qwen/qwen-plus` |
| OpenRouter | `OPENROUTER_API_KEY` | `or/kimi-k2` |
| Hugging Face (free credit) | `HF_TOKEN` | `hf/qwen2.5-coder-32b` |
| llama.cpp server (local, offline) | `APEX_LOCAL_URL` | `local/auto` |
| Ollama (local, found automatically) | `OLLAMA_HOST` (optional) | `ollama/<any installed tag>` |
| **Any OpenAI-compatible API** | `OPENAI_BASE_URL`, `OPENAI_API_KEY` | `openai/<model id>` |

Each agent asks for the kind of model its job needs ([`apex/ai/roles.py`](apex/ai/roles.py)): Planner, Architect and Reviewer get the strongest reasoning model, Coder, SelfHealer and Debugger the best coding model, DocWriter and Memory a fast small one. `APEX_MODEL_CODER=...` (or any agent's name) overrides one. For each kind the router ([`apex/ai/router.py`](apex/ai/router.py)) tries cloud models that have a key while the internet is reachable, then Ollama's installed models (coding families first for code), then the local model (`APEX_OFFLINE=1` skips the cloud). `apex doctor` shows what it would pick right now; `APEX_OLLAMA_MODEL` puts one Ollama model first. Pin one for every agent with `APEX_MODEL=groq/gpt-oss-120b` or `apex.generate(..., model=...)`.

## The 9 agents

| # | Agent | Kind | Job |
|---|---|---|---|
| 1 | **Planner** | LLM | Request → JSON plan: stack, files, routes, schema, security notes |
| 2 | **Architect** | LLM | Structure and patterns; runs **in parallel** with the Planner |
| 3 | **Coder** | LLM | Writes every file; revises on rejection |
| 4 | **Reviewer** | LLM | Scores 0–100; rejects on critical or security issues, up to 3 rounds; then checks pinned packages against OSV |
| 5 | **SelfHealer** | LLM | Patches leftover review issues and **real sandbox failures** |
| 6 | **Debugger** | LLM | Hunts runtime errors (imports, undefined names, startup crashes) |
| 7 | **Executor** | tool | Syntax check, then install → compile → import → pytest in Docker |
| 8 | **DocWriter** | LLM | README; needs only the plan, so it writes **in parallel** with the Coder |
| 9 | **Memory** | tool | Learns from past runs and from you (`apex remember`, `apex profile --learn`) and passes it to every agent |

```
            Memory ─────────────┐ (lessons from past runs, your rules and habits)
                                ▼
 request ─► Planner ∥ Architect ─► Coder ⇄ Reviewer ─► SelfHealer ─► Debugger
                    │              (reject / revise,                      │
                    │               up to 3 rounds)  ∥ dependency check   ▼
                    │    ┌──────────────── Executor (Docker sandbox) ◄────┘
                    │    │ fail: real error output ─► SelfHealer ─► re-run (≤2)
                    │    ▼ pass
                    └─► DocWriter (started with the Coder) ─► project/ + per-agent token & cost report
```

`∥` marks agents that work at the same time: the Planner and Architect, the DocWriter beside everything from the Coder on (it needs only the plan), and the OSV dependency check beside the SelfHealer, Debugger and Executor. If a fix changes a manifest, the final version is checked again.

**Only the agents a job needs.** APEX sizes each request before it starts, for free, from its words:

| Job | Example | Agents that call a model |
|---|---|---|
| small | "a script that renames my .txt files" | Coder (offline: the stick's fast model) |
| medium | "a CLI that tracks expenses", "a REST API for todos" | Planner, Coder, one Reviewer round, DocWriter |
| large | "full-stack app with auth and a database" | all of them, as above |

The Executor still runs and checks every job, and the SelfHealer still fixes anything that actually fails. A small job costs about what one agent would; the dashboard shows only the agents that work. `apex generate --team full` (or `APEX_TEAM=full`) forces the whole team.

## Benchmark

`apex eval` runs 30 fixed backend tasks through a single agent and through the team, on the same pinned model, and scores the output **without any LLM**:

| Signal | Tool |
|---|---|
| Security findings | Bandit (HIGH / MEDIUM), Ruff `S` rules |
| Hardcoded secrets | Token formats and `getenv("KEY", "literal")` fallbacks |
| Bugs and syntax | Ruff `E9,F,B`, `ast.parse` |
| Does it actually work | Docker sandbox: deps install, app imports, pytest pass rate |
| Cost | Tokens, USD, wall time |

It reports paired per-task differences with bootstrap 95% confidence intervals and win/tie/loss counts. The team gets a fresh memory per task, so it can't learn the test set.

```bash
APEX_MODEL=groq/gpt-oss-120b APEX_SANDBOX=docker apex eval --sandbox   # writes eval-results/<run>/summary.md
apex eval --self-test --limit 3                                         # offline check of the harness
```

### First results (13 Dec 2026)

Six tasks on Groq's free `gpt-oss-20b`, paced to stay inside its free limits. Five were scored; the sixth was left out because Groq refused its calls (a rate limit says nothing about APEX).

| Per task (mean of 5) | Single agent | Nine-agent team |
|---|---:|---:|
| Files with syntax errors | 3.0 | **0.0** |
| Ruff findings (E9, F, B, S) | 31.6 | **7.6** |
| Bandit HIGH / MEDIUM | 0 / 0 | 0 / 0 |
| Includes tests | **100%** | 60% |
| Sandbox: every check passes | 0% | **20%** |
| Tokens | **2,741** | 31,137 |
| Wall time | **27 s** | 330 s |

The team removed every syntax error and three quarters of the lint findings, and was the only mode to produce a project that passed the sandbox. It costs about 11 times the tokens and 12 times the time, and it wrote tests less often. Five tasks is a small sample: the confidence intervals are in the run's `summary.md`.

In both modes no app imported in the sandbox. Looking into it found two harness problems that cause exactly this: one pinned package with no wheel for Python 3.12 (such as `sqlalchemy==1.4.46`) made pip install nothing, and test files inside installed packages counted as the project's own tests. Both are fixed, and the benchmark now prints the first failing sandbox step for each task, so the next run will show how much of the gap they explain. The full 30-task run with `gpt-oss-120b` comes next.

An earlier hackathon comparison (91 vs 100) was one task scored by the Reviewer agent itself, so it isn't evidence; this harness replaces it.

### Every night, on your kind of work

A nightly workflow keeps APEX honest on work that looks like yours, not only on the benchmark:

- **Personal eval:** 10 small repos with real-work-style tasks (bug fixes, a refactor, a feature, a security fix, from a health scan's bounds check to a legal-aid matcher), each graded by hidden tests APEX never sees.
- **SWE-bench Lite:** 20 fixed real GitHub issues from Django, Flask, requests, pytest, SymPy and Astropy, a few each night in turn, graded by the official SWE-bench harness.

Every score is appended to the `eval-history` branch, and the run summary shows the change since the last night and which tasks flipped.

```bash
python -m apex.evals.personal --history history/personal.jsonl      # the personal eval on your machine
python -m apex.evals.swebench_lite --count 20                        # all 20 issues (needs Docker)
```

### APEX picks its own models

`apex models --tryout` gives every model APEX can reach a short graded quiz for each kind of agent: three coding tasks run against hidden tests in a throwaway folder with no keys in it, three reasoning questions and three quick lookups with exact answers. A model takes over a kind only when it beats the one in front: more answers right, or the same score at least 30% quicker. `apex models --picks` shows what won, `--dry` shows what would switch, `--add ollama/qwen3:8b` tries one more, and `--forget all` goes back to the usual order. `APEX_MODEL_<AGENT>` and `--model` still win over a pick.

When you install a new Ollama model or put a different model on the stick, the dashboard and `apex when run` quiz it on their own about ten minutes later, without touching your cloud allowance. `APEX_AUTO_TRYOUT=0` turns that off.

### It remembers your work

APEX keeps a short record of every repo it has worked in (stack, test command, what it's about, your last few asks) and of every fix that turned failing tests green: the gist of the error, what changed and a short diff. When a similar error shows up later, in any of your repos, the Debugger and the Planner see the closest past fixes first, and the Planner sees what it remembers about the repo it's in. `apex memory` shows both, `apex memory --recall "TypeError ..."` finds fixes like an error, and `apex memory --forget fixes|repos|all|PATH` clears them. Output is redacted before it's kept, a fix that touches a secret file or carries a key is never kept, and it all lives beside the memory, on the stick when APEX runs from one. Your style and rules stay in `apex profile`.

### Speed on your own machine

```bash
apex speed                       # times the coding, reasoning and fast models the router picks right now
apex speed --models coding --runs 5 --json
"Start APEX (Windows).bat" --speed --offline    # on the stick: starts the local model, then times it
```

Each model answers the same short coding prompt; the first answer (which includes loading the model) is shown apart from the typical one, and output speed is tokens per second from the server's own counts. The table is ready to paste. The Portable (USB) workflow runs it on a GitHub-hosted runner, CPU only, for the small models in the line-up, so every change to the stick shows its offline speed in the run summary.

The latest run, on a GitHub-hosted runner (Linux x86_64, 4 CPU threads, 16 GB RAM, no GPU), offline, 256-token answers:

| Model on the stick | First answer (includes loading) | Typical answer | Output speed |
|---|---|---|---|
| Qwen3.5 2B (Q4_K_M) | 16.9s | 17.4s | 11.8 tok/s |
| Gemma 4 E2B (Q4_K_M) | 18.1s | 18.6s | 11.6 tok/s |

A shared CI runner is slower than most laptops, so treat these as a floor; `--speed` on your own machine gives its real numbers.

## Security model

Generated code and model output are untrusted (OWASP LLM05 / LLM06).

| Area | Default |
|---|---|
| File writes | Every model-chosen path goes through `safe_join`: no `..`, absolute paths, `.git/` or symlink escapes; writes are atomic |
| Running code | **Docker sandbox**: `--network none`, read-only root, `--cap-drop ALL`, `no-new-privileges`, non-root, memory/CPU/PID limits, hard timeout. Dependencies are installed host-side as **wheels only** (no `setup.py` runs), and option lines in generated `requirements.txt` are stripped |
| Host processes | The only host-side commands are `docker` and wheel-only `pip`, run with no shell, a minimal environment (no API keys) and process-group kill |
| Network | The server binds `127.0.0.1`; other addresses need `APEX_API_TOKEN` |
| Auth | Bearer token on `/api/*`, `/mcp/*` and the WebSocket when `APEX_API_TOKEN` is set |
| DNS rebinding / CSRF | `Host` and `Origin` allowlists; no wildcard CORS |
| Public demo | `APEX_PUBLIC_DEMO=1` holds no provider keys and refuses to start if any are set; visitors bring their own key (scoped to one run, never stored) or watch the replay; per-visitor rate limit; no shared sessions or memory |
| Memory | 0600 files, secrets redacted, no file contents, pruned to 500 records / 90 days |

## Configuration

| Variable | Purpose |
|---|---|
| `APEX_MODEL` | Pin every agent to one model |
| `APEX_PRICES` | JSON USD per 1M tokens, e.g. `{"groq/gpt-oss-120b":{"input":0.15,"output":0.60}}`; cost is reported as unknown without it |
| `APEX_SANDBOX=docker` | Executor runs projects in Docker and heals from real failures |
| `APEX_SANDBOX=local` | Same loop without Docker, on this machine (temp folder, no keys, timeouts; no network wall). Without internet, installs are skipped rather than counted as failures |
| `APEX_SANDBOX_IMAGE` / `_MEMORY` / `_CPUS` / `_TIMEOUT` | Sandbox limits (default `python:3.12-slim`, 512m, 1 CPU, 120s) |
| `APEX_SANDBOX_HEAL_ROUNDS` | Sandbox → SelfHealer retries (default 2). If a later round gets less far than an earlier one, the earlier files are kept |
| `APEX_SYNTAX_REPAIR_ROUNDS` | Parser → SelfHealer retries for files that do not parse (default 1, `0` turns it off) |
| `APEX_LOCAL_URL` / `APEX_OFFLINE` | Local llama.cpp server URL; `1` skips cloud providers |
| `OLLAMA_HOST` / `APEX_OLLAMA_MODEL` | Where Ollama runs (default `http://localhost:11434`); an Ollama model to try first |
| `APEX_ONLINE_PROBE` | Hosts the router checks to decide it's online (default `api.groq.com:443,huggingface.co:443,1.1.1.1:443`) |
| `APEX_GROQ_TPM` | Groq tokens per minute per model (default 8000, the free tier). APEX sizes each reply to fit and waits for room instead of being refused; `0` turns pacing off |
| `APEX_LOCAL_MAX_TOKENS` / `APEX_LOCAL_TIMEOUT` | Reply budget and timeout for the local model (4096 / 900s) |
| `APEX_MEMORY_DIR` | Where lessons are stored (default `~/.apex/memory`) |
| `APEX_HOST` / `APEX_PORT` / `APEX_API_TOKEN` | Server bind address and bearer token |
| `APEX_ALLOWED_HOSTS` / `APEX_ALLOWED_ORIGINS` | Host and Origin allowlists (`.hf.space` and `https://*.hf.space` wildcards) |
| `APEX_PUBLIC_DEMO` / `APEX_RUNS_PER_HOUR` | Public demo mode and its per-visitor run limit |
| `APEX_HOSTED` | `1` = your private online copy ([docs/online.md](docs/online.md)): needs `APEX_API_TOKEN`, turns off computer use, your folders and the sandbox |
| `APEX_MAX_CONCURRENT_JOBS` / `APEX_MAX_TASK_CHARS` | Server limits (2 / 500) |

Deploy the public demo to a Hugging Face Space with `HF_TOKEN=hf_... python scripts/deploy_hf_space.py --space <you>/apex-society`.

## Project layout

```
apex/
  api.py                 public API: generate(), GenerationResult
  cli.py                 the `apex` command
  orchestrator.py        the pipeline, one method per stage
  agents/                the 7 LLM agents, one module each (base.py re-exports them)
  execution/sandbox.py   Executor's Docker sandbox
  memory/store.py        Memory agent's store (redacted, pruned)
  ai/provider.py         providers, per-run keys, fallback
  ai/router.py           apex/code etc.: best reachable model (cloud, Ollama, bundled)
  openai_api.py          OpenAI-compatible /v1 API for editors and tools
  workspace/             your own code: folder allowlist, skip rules, offline index, ask/explain/review, repo map
  skills/                Agent Skills (SKILL.md): loader, matcher, installer, script runner, built-in skills
  telemetry.py           per-agent tokens, cost and latency
  security.py            path containment, no-shell exec, redaction
  syntax_check.py        static syntax validation
  server.py · web/       FastAPI + WebSocket backend and the live office dashboard
  desk/                  the bar under the dock: routes what you type, runs it, shows the pane
  mcp_sdk.py             MCP server (official SDK; stdio and Streamable HTTP)
  evals/                 30-task benchmark, independent scoring, bootstrap statistics
portable/                USB build script, launchers, the stdlib launcher (launch.py) and model line-up (usb_models.py)
examples/                runnable usage examples
tests/                   unit, pipeline, security-boundary, sandbox (real Docker), MCP and demo tests
```

## What's next

Planned, not built yet. Each keeps the same nine agents rather than adding a tenth.


## Built on the shoulders of

APEX reuses open formats, libraries and ideas rather than reinventing them. No third-party code or text is copied into this repo; each item below is a dependency (optional ones have a fallback), something APEX starts for you, or an idea reimplemented from its published description. Licences were checked against PyPI and GitHub metadata.

| What | Licence | What APEX does with it |
|---|---|---|
| [Agent Skills format](https://github.com/agentskills/agentskills) (from Anthropic) | Apache-2.0 (spec code), CC-BY-4.0 (spec docs) | The `SKILL.md` folders in `apex/skills/`: read in steps (name and description, then instructions, then files they name), added with `apex skills add`. APEX's four built-in skills are its own text. |
| [Example skills](https://github.com/anthropics/skills) (Anthropic) | Apache-2.0 for most; the docx/pdf/pptx/xlsx skills are source-available | Not copied. `apex skills add` can fetch an open-licensed one for you after showing its licence; it refuses the four source-available ones. |
| [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) (`mcp>=1.13,<2`, optional) | MIT | APEX's own MCP server (`apex-mcp`) and its client for your servers (`apex tools`, and tools in chat, `@agent` and `@team` turns). |
| [Model Context Protocol](https://modelcontextprotocol.io) config shape (`mcpServers`, as in Claude Desktop) | MIT (specification) | The layout of `~/.apex/mcp.json`, so a config from Claude Desktop works as is. |
| [tkinterdnd2](https://github.com/Eliav2/tkinterdnd2) (`tkinterdnd2>=0.4,<1`, optional `computer` extra, on the stick) | MIT | Files dropped on an agent in the dock. Without it, click the agent and choose **Give a file**. |
| [MCP reference servers](https://github.com/modelcontextprotocol/servers): filesystem, fetch, git, memory, sequential-thinking, time | MIT | Listed in `apex tools catalogue` (data only); `apex tools add <name>` writes the entry, and `npx`/`uvx` download and start the server the way its README says. |
| [MarkItDown](https://github.com/microsoft/markitdown) (`markitdown[docx,pptx,xlsx]>=0.1.2,<0.2`, optional `files` extra) | MIT | Reads Word, PowerPoint, Excel and web pages into Markdown with headings and tables kept (`apex read`, files handed to agents). Without it APEX's own reader is used. |
| [Send2Trash](https://github.com/arsenetar/send2trash) (`send2trash>=1.8,<3`, optional `files` extra, on the stick) | BSD-3-Clause | Deletes APEX does after your yes (removing a skill, undoing a copy, undoing a run's new files) go to the Recycle Bin / Trash. Without it (or on a drive with no bin) APEX asks again before deleting anything for good, and keeps it if you say no. |
| [Aider's repository map](https://aider.chat/docs/repomap.html) | Apache-2.0 | The idea behind `apex/workspace/repomap.py`: definitions per file ranked with PageRank over references; written from scratch with `ast` and regular expressions. |

Considered and left out: `python-docx`, `openpyxl` and `python-pptx` on their own (MarkItDown already uses them, and APEX's zip reader covers the no-install case); `pdfplumber`/`pdfminer.six` (MIT, but pypdf already reads PDFs here and they add nothing APEX uses); MarkItDown on the USB stick (with onnxruntime and pandas it adds about 60 MB per platform for the same text); `GitPython` (APEX calls `git` directly, and the git MCP server covers agent use); `docling` (heavy ML models, too big for a laptop-first tool).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). In short: `pip install -e ".[server,mcp,eval,dev]"`, then `ruff check .`, `mypy` and `pytest --cov` must pass. No API key is needed to run the tests.

Built for the [Global AI Hackathon Series with Qwen Cloud](https://qwencloud-hackathon.devpost.com/) (Track 3: Agent Society). MIT licensed.
