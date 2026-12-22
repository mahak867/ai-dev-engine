"""Activating a skill: its instructions on demand, its files on request, its scripts with a yes.

Models see only each skill's name and description (``index_block``). A model picks one by writing a
line in its reply; APEX answers that line and asks the model again, up to a few rounds:

    use_skill: <name> [arguments]          the SKILL.md body (arguments substituted) and its file list
    read_skill_file: <name> <path> [offset]   one text file of the skill, inside its folder
    run_skill_script: <name> <script> [args]  one of its scripts, through the sandbox, after a yes

This is a plain-text protocol on purpose: it works the same with a cloud model and with a small local
model that has no tool calls. ``/<name> args`` typed by you in ``apex code`` activates a skill too
(``apex/workspace/skills.py``).

A skill's ``!`cmd` `` lines (Claude Code's dynamic context) are never run silently: each is shown and
asked like a script, and replaced with ``[command not run: ...]`` when there is nobody to ask or you
say no. ``$ARGUMENTS``, ``$ARGUMENTS[N]``/``$N`` and named ``arguments`` are substituted as in Claude
Code; ``${CLAUDE_SKILL_DIR}`` becomes the skill's folder.
"""
from __future__ import annotations

import re
import shlex
from collections.abc import Callable

from apex.skills import AgentSkill, manifest, read_budget

ACTIONS = ("use_skill", "read_skill_file", "run_skill_script")
_DIRECTIVE = re.compile(r"^\s*[`*>]*\s*(use_skill|read_skill_file|run_skill_script)\s*:\s*(.*?)\s*[`*]*\s*$",
                        re.M)
_DYNAMIC = re.compile(r"!`([^`\n]+)`")
MAX_ROUNDS = 4
MAX_REQUESTS = 4                 # requests answered from one reply

Lookup = Callable[[str], "AgentSkill | None"]
Confirm = Callable[[str], bool]


def requests(reply: str) -> list[tuple[str, str]]:
    """The skill requests in a model's reply, in order: ``[(action, rest-of-line)]``."""
    return [(m.group(1), m.group(2)) for m in _DIRECTIVE.finditer(reply or "")]


def strip_requests(reply: str) -> str:
    return _DIRECTIVE.sub("", reply or "").strip()


def _split(text: str) -> list[str]:
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def substitute(skill: AgentSkill, text: str, args: str = "") -> str:
    """``$ARGUMENTS`` and friends, and ``${CLAUDE_SKILL_DIR}``, as Claude Code fills them in."""
    folder = str(skill.path.parent)
    text = text.replace("${CLAUDE_SKILL_DIR}", folder).replace("${SKILL_DIR}", folder)
    args = " ".join(args.split())
    had = "$ARGUMENTS" in text
    words = _split(args) if args else []
    text = re.sub(r"\$ARGUMENTS\[(\d+)\]", lambda m: words[int(m.group(1))] if int(m.group(1)) < len(words) else "",
                  text)
    text = text.replace("$ARGUMENTS", args)
    if words:
        text = re.sub(r"(?<![\w$\\])\$(\d)(?!\d)", lambda m: words[int(m.group(1))] if int(m.group(1)) < len(words)
                      else m.group(0), text)
        for i, name in enumerate(skill.arguments):
            if i < len(words) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                text = re.sub(rf"\${re.escape(name)}(?![A-Za-z0-9_])", words[i].replace("\\", "\\\\"), text)
    if args and not had:
        text = f"{text}\n\nARGUMENTS: {args}"
    return text


def dynamic_commands(text: str) -> list[str]:
    """The ``!`cmd` `` lines of a skill body."""
    return [m.group(1).strip() for m in _DYNAMIC.finditer(text)]


def expand_commands(skill: AgentSkill, text: str, confirm: Confirm | None = None, runner=None) -> str:
    """Each ``!`cmd` `` replaced by its output after a yes, or by a note that it didn't run."""
    from apex.skills import scripts

    def one(m: re.Match) -> str:
        cmd = m.group(1).strip()
        try:
            out = scripts.run_command(skill, cmd, confirm=confirm, runner=runner)
        except (OSError, ValueError) as e:
            return f"[command not run: `{cmd}` ({e})]"
        if not out.ran:
            return f"[command not run: `{cmd}`]"
        return scripts.cut(out.output.rstrip(), 4_000) or f"[`{cmd}` printed nothing]"
    return _DYNAMIC.sub(one, text)


def activation_text(skill: AgentSkill, args: str = "", *, confirm: Confirm | None = None, runner=None,
                    budget: int | None = None) -> str:
    """What a model gets when a skill is activated: its instructions and the list of its files."""
    budget = read_budget() if budget is None else budget
    body = expand_commands(skill, substitute(skill, skill.body, args), confirm, runner)
    if len(body) > budget:
        body = body[:budget].rsplit("\n", 1)[0] + "\n[... cut to fit]"
    files = manifest(skill)
    credit = str(skill.sidecar().get("credit") or "")
    out = f"## Skill: {skill.name} (active)\n{skill.description}\n\n{body}"
    if files:
        out += f"\n\n{files}"
    if credit:
        out += f"\n\n(Credit: {credit})"
    return out


def handle(action: str, rest: str, lookup: Lookup, *, confirm: Confirm | None = None, runner=None,
           active: set[str] | None = None) -> str:
    """APEX's answer to one request line."""
    words = _split(rest)
    if not words:
        return f"{action}: say which skill."
    name = words[0].strip().lstrip("/$").lower()
    skill = lookup(name)
    if skill is None:
        return f"There is no skill called {name}."
    if action == "use_skill":
        if not skill.model_invocable:
            return f"{name} is used only when the user types /{name}."
        if active is not None:
            active.add(name)
        return activation_text(skill, rest[len(words[0]):].strip(), confirm=confirm, runner=runner)
    if action == "read_skill_file":
        if len(words) < 2:
            return f"read_skill_file: name the file, e.g. read_skill_file: {name} {(skill.text_files or ['x.md'])[0]}"
        offset = int(words[2]) if len(words) > 2 and words[2].isdigit() else 0
        try:
            text = skill.read_file(words[1], limit=read_budget(), offset=offset)
        except (ValueError, OSError) as e:
            return f"{name}/{words[1]}: {e}"
        return f"### {name}/{words[1]}" + (f" (from {offset})" if offset else "") + f"\n{text}"
    # run_skill_script
    from apex.skills import scripts
    if len(words) < 2:
        return f"run_skill_script: name the script. {name}'s scripts: {', '.join(skill.scripts) or 'none'}."
    if confirm is None:
        return (f"{name}/{words[1]} was not run: nobody is here to say yes. The user can run it with "
                f"`apex skills run {name} {words[1]}`.")
    try:
        out = scripts.run(skill, words[1], words[2:], confirm=confirm, runner=runner)
    except (ValueError, OSError) as e:
        return f"{name}/{words[1]}: {e}"
    if not out.ran:
        return f"{name}/{words[1]} was not run ({out.note})."
    tail = f" ({out.note})" if out.note else ""
    return (f"### Output of {name}/{words[1]} (exit code {out.code}{tail})\n"
            f"{scripts.cut(out.output.rstrip()) or '(no output)'}")


def resolve(messages: list[dict], reply: str, complete: Callable[[list[dict]], str], lookup: Lookup, *,
            confirm: Confirm | None = None, runner=None, rounds: int = MAX_ROUNDS,
            on_request: Callable[[str, str], None] | None = None) -> str:
    """Answer a reply's skill requests and ask the model again, until it answers the request itself.

    Returns the model's final reply with any leftover request lines removed."""
    msgs = list(messages)
    active: set[str] = set()
    for _ in range(max(0, rounds)):
        reqs = requests(reply)
        if not reqs:
            break
        answers = []
        for action, rest in reqs[:MAX_REQUESTS]:
            if on_request:
                on_request(action, rest)
            answers.append(handle(action, rest, lookup, confirm=confirm, runner=runner, active=active))
        msgs = msgs + [{"role": "assistant", "content": reply},
                       {"role": "user", "content": "\n\n".join(answers) +
                        "\n\nNow carry on with the original request. Ask for another file only if you need it."}]
        reply = complete(msgs)
    if not requests(reply):
        return reply
    left = strip_requests(reply)
    return left or "(The model kept asking for skill files and didn't answer.)"
