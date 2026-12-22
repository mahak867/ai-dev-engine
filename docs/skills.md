# Skills in APEX

APEX loads and runs Claude-style skills: folders that hold a `SKILL.md` file in the open
Agent Skills format (agentskills.io), the same format Claude Code uses. A skill you already
use with Claude Code works in APEX unchanged.

## Where skills come from

From lowest to highest priority (when two share a name, the later one wins):

1. Built in: `apex/skills/builtin`
2. Yours: `~/.apex/skills` (next to APEX's memory, so it stays on the USB stick)
3. Claude Code's own: `~/.claude/skills`
4. The repo's: `.claude/skills` and `.apex/skills`

APEX also reads `AGENTS.md` and `CLAUDE.md` at the repo root as project notes, beside `APEX.md`.
The first of `APEX.md`, `AGENTS.md`, `CLAUDE.md` and `.apex/notes.md` that exists is used.

## What APEX reads from SKILL.md

Front matter:
- Format fields: `name`, `description`, `license`, `compatibility`, `allowed-tools`, `metadata`
- Claude Code fields: `when_to_use`, `disable-model-invocation`, `user-invocable`, `argument-hint`,
  `arguments`, `paths`, `context`, `model`
- APEX's own field: `metadata.agents`, which picks the agents a skill is for (Planner and Coder by
  default)

Unknown keys are ignored. If `name` doesn't match the folder name, the skill still loads, with a
warning.

Limits:
- A skill folder can list up to 500 files, up to 5 path levels deep.
- `SKILL.md` can be up to 64 KB (Unslop's is 33.5 KB).
- Skill text in one agent's prompt: 24,000 characters online and 8,000 offline. Set
  `APEX_SKILL_BUDGET` to change it.

## Progressive disclosure

1. **Listing.** Every agent sees a "Skills available" list: each skill's name and description,
   plus `when_to_use`. Each entry is cut at 1,536 characters. When there are more than 20
   skills, the agent sees the 20 that best match the task.
2. **Instructions.** A skill's body loads only when the skill is picked. That happens in four
   ways:
   - The model replies with `use_skill: <name> [arguments]`.
   - You type `/<name> args` in `apex code`.
   - The task's words match the skill. Offline models rely on this.
   - The Planner writes `$name` in its plan.
3. **Files.** On activation, the model sees the skill's file list with sizes. It reads a file
   with `read_skill_file: <name> <path> [offset]`. Reads stay inside the skill folder, follow no
   links and skip files that look like they hold secrets. Offline, the files that the body names
   are inlined instead.

This is a plain-text protocol, so it works the same with a cloud model and with a small local
model.

`$ARGUMENTS`, `$ARGUMENTS[N]`, `$N` (counted from 0), named `arguments` and `${CLAUDE_SKILL_DIR}`
are filled in the same way Claude Code fills them.

## Scripts and commands: never without a yes

- **Scripts** (`scripts/*.py|sh|ps1|js|mjs`). A script runs when you type `apex skills run`, or
  when a model asks with `run_skill_script: <name> <script> [args]`. Either way, it goes through
  APEX's sandbox:
  - It runs on a throwaway copy of the skill folder.
  - In Docker it has no network. Locally it runs with no API keys in its environment.
  - It is stopped after a timeout.
  - It needs your yes each time (`full` permission mode skips that yes, as it does elsewhere).
  - If nobody is there to say yes, as in an orchestrator run, it doesn't run, and the model is
    told to suggest `apex skills run`.
  - At most 8 KB of output goes back to the model.
- **`` !`cmd` `` lines** (Claude Code's dynamic context). These never run silently, even in
  `full` mode. Each one is shown and asked like a script. If you say no, or nobody can be asked,
  it is replaced with `[command not run: ...]`.

`allowed-tools` is read and shown, but APEX still asks before running anything.

## Commands

```
apex skills                      # list what's installed
apex skills catalogue [--json]   # curated permissive skills to add
apex skills add <name|github-link|folder>
apex skills import [folder]      # copy ~/.claude/skills (or a folder of skills) into yours
apex skills show <name> [file]
apex skills match <task>
apex skills use <name> [request] # answer with that skill active; files on demand, scripts with a yes
apex skills run <name> <script> [args]
apex skills remove <name>
```

## The catalogue

`apex/skills/catalogue.py` holds data only: name, repo, path, licence and a one-line purpose. No
third-party skill text is kept in APEX's repo. Each skill is fetched when you run
`apex skills add <name>`, and you see its `SKILL.md` and licence before anything is installed.

| Skill | From | Licence |
|---|---|---|
| frontend-design, webapp-testing, mcp-builder, skill-creator | anthropics/skills | Apache-2.0 |
| docx, pdf, pptx, xlsx | anthropics/skills | Apache-2.0 (their LICENSE.txt files and the repo README, checked 21 Dec 2026) |
| systematic-debugging, test-driven-development, writing-plans, executing-plans, verification-before-completion, requesting-code-review, brainstorming | obra/superpowers | MIT |
| impeccable | pbakaus/impeccable | Apache-2.0; its scripts run with `IMPECCABLE_OFFLINE=1 DO_NOT_TRACK=1` |
| unslop | heydamir/unslop | CC-BY-4.0; credit kept: "Unslop by Damir Sokolovsky (@heydamir)" |
| hallmark | Nutlope/hallmark | MIT |

APEX used to refuse Anthropic's document skills as "source-available". They are Apache-2.0 now,
so they install like any other skill.

Skills from GitHub whose licence doesn't allow use and sharing are refused. That covers
proprietary, "all rights reserved", source-available, non-commercial and no-derivatives terms.
Skills from your own folders are allowed, with a note.

The installed folder gets an `.apex-skill.json` file that records the source, the licence, any
credit line and the variables its scripts get. The credit line is shown with the skill.
