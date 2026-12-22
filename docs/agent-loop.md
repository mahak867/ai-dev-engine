# Agent loop and edit blocks

APEX's coding agents used to work in one shot. The Planner picked files up front, the Coder rewrote
each one whole, and nobody read a second file, ran a command or saw an error while working. Two
pieces change that.

## 1. SEARCH/REPLACE edit blocks (`apex/workspace/edits.py`)

The Coder now writes only what changes:

```
calc.py
<<<<<<< SEARCH
def add(a, b):
    return a - b
=======
def add(a, b):
    return a + b
>>>>>>> REPLACE
```

* **Matching order:** exact first. Then line by line ignoring trailing whitespace. Then ignoring
  indentation, in which case the new lines are re-indented to fit the file. Then fuzzy, using
  `difflib` with a ratio of at least 0.9 over windows of the same length.
* **Refusals:** a SEARCH that matches two places is refused. So is one that matches nothing; that
  error names the nearest lines and how alike they are, so the model can copy the real text.
* **Checks:** every touched Python file is parsed after the edit. An edit that breaks the syntax is
  refused with the parser's message, unless the file was already broken before. A change that would
  put a secret into a file is refused too.
* **New files:** an empty SEARCH creates a new file, or appends to an existing one. A new file can
  also come as a fenced block with `# file: path` on its first line.
* **Old answers still work:** whole-file answers are still accepted, so older prompts and small
  models keep working (`patch_from_reply`).
* **Writing:** `write()` makes a checkpoint first (`apex undo` puts the files back). It stays inside
  the repo and refuses secret files.

Where edit blocks are used:

* **`apex job`:** the Coder answers in edit blocks for existing files and whole files for new
  ones. A block that doesn't apply goes back to the Coder once, with the exact reason.
* **`apex fix-tests`:** the Debugger may answer in edit blocks for long files.

## 2. The agent loop (`apex/workspace/loop.py`)

```
apex agent "make the failing cart test pass"
apex agent "where is the session cookie set?" --plan      # read-only
apex agent "..." --level auto --steps 40 --cmd "pytest -q"
```

The model takes one action per turn, sees the result, and picks the next action. Its tools:

| Tool | What it does |
|---|---|
| `read_file` | Numbered lines, 400 at a time. Secret and binary files are never shown. |
| `list_files` | The repo's files, skipping what the rules skip. |
| `grep` | ripgrep when it's installed, Python otherwise. Hits in secret files are dropped. |
| `edit` | SEARCH/REPLACE through `edits.py`, with the syntax check and a checkpoint per step. |
| `write_file` | New files, or replacing an existing file under 150 lines. |
| `run` | One command, argv only. There is no shell, so no pipes or `&&`. |
| `run_tests` | The project's test command, or the one from `--cmd`. |
| `todo` | A live checklist, kept in `.apex/todo.json`. |
| `done` | Finish. If files changed, the tests run now. |

**Two protocols**

* **Native tool calls.** `LLMProvider.complete_with_tools()` works with any OpenAI-compatible
  server that takes `tools`: Groq, Qwen, OpenRouter, Together, Mistral, OpenAI (`openai/<id>`),
  llama.cpp's `llama-server --jinja` (the stick), and Ollama's `/v1` endpoint.
* **Text protocol.** Used for any model without tool calls. Each reply holds exactly one fenced
  block whose language names the action (```` ```read_file ````, ```` ```edit ````, …), the way
  mini-swe-agent works. If a native call fails, the loop switches to text mode and keeps the steps
  it has already taken.

**Permission levels**

| Level | Edits | Test command and look-only commands | Other commands | Deletes, pushes, installs, network, sudo |
|---|---|---|---|---|
| ask | each one asks (with the diff) | ask | ask | ask |
| edits | allowed | allowed | ask | ask |
| auto / full | allowed | allowed | allowed | ask |

When nobody is there to answer, the step simply isn't run. A command that names a secrets file
(`.env`, keys) is refused at every level. Commands get no API keys in their environment, have a
hard timeout (`APEX_LOOP_CMD_TIMEOUT`, 120 s), and their output is redacted.

**When the loop stops**

* The model calls `done`.
* The tests pass, when the goal is fixing tests.
* It reaches the step cap (30, `--steps` / `APEX_LOOP_STEPS`) or the token budget (250k,
  `APEX_LOOP_TOKENS`).
* It makes no progress: the same action three times running, or three replies with no action.

**Lint and test rounds.** Each edit is syntax-checked. JS/TS files go through `apex/syntax_check.py`,
and when ruff is installed, Python files get its error-only rules. At `done`, the tests run. If they
fail, the failure goes back to the model, up to 3 rounds. The loop stops early when the number of
failing tests doesn't go down.

**Context.** The last 3 tool results stay whole and older ones shrink to their first line. Once the
conversation passes 75% of the model's window, the middle is folded into a summary by the Memory
agent's prompt. The window comes from the model table or the local server, or from `APEX_LOOP_CTX`.

## 3. Wired into jobs and fix-tests (`APEX_LOOP`)

| `APEX_LOOP` | `apex job --apply` / `fix-tests --apply` |
|---|---|
| `1` (default) | The old path runs first: one-shot Coder or Debugger, then the SelfHealer. If the tests still fail, the agent loop gets up to 12 steps (`APEX_LOOP_RESCUE_STEPS`) to make them pass before anything is reverted. |
| `primary` | The loop does the Coder's work from the start. `job` still plans first. |
| `0` | The old pipeline only, exactly as before. |

In the rescue, the loop runs at the `edits` level. It can edit files and run the test command;
anything else would need a yes, and nobody is asked, so it doesn't run. If the tests still fail,
every file is put back byte for byte, the loop's new files are removed, and its checkpoints are
dropped.

## Credits

The edit-block format and the loop design come from public documentation and READMEs. No code was
copied.

* Aider (Apache-2.0): the SEARCH/REPLACE edit format.
* mini-swe-agent and SWE-agent (MIT): the one-action-per-turn text protocol.
* OpenHands (MIT): condensing context.
* Claude Code and Codex CLI (Apache-2.0): the tool set and permission modes.
