"""What the command bar does with what you typed: which mode, and which ``apex`` command.

Nothing here touches the screen or runs anything, so it is quick and easy to test. A guess is
only a guess: the chip on the bar shows it before you press Enter, and you can change it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Mode:
    key: str
    label: str
    agent: str        # who steps up on the dock while it runs
    hint: str         # the bar's placeholder for this mode


MODES: dict[str, Mode] = {m.key: m for m in (
    Mode("ask", "Ask", "Planner", "Ask anything about code, your projects or your files"),
    Mode("build", "Build", "Coder", "Describe what to build: the nine agents write and test it"),
    Mode("computer", "Computer", "Executor", "Tell APEX what to do on this laptop; it asks before risky steps"),
    Mode("browser", "Browser", "Executor", "Tell APEX what to do on a website"),
    Mode("research", "Research", "Reviewer", "What should APEX look into? It reads sources and cites them"),
    Mode("files", "Files", "Memory", "Search the folders you've given APEX"),
    Mode("explain", "Explain", "DocWriter", "A file to explain, for example src/app.py"),
    Mode("read", "Read", "DocWriter", "A file or folder and what you want to know, e.g. Downloads: which bills are due?"),
    Mode("solve", "Solve", "Coder", "A coding question on screen (or typed): APEX writes, tests and fixes the code"),
    Mode("pictures", "Pictures", "Reviewer", "A folder of photos: which are blurry, too dark, or copies of each other"),
)}
ORDER = list(MODES)

# The rest of the dashboard, a slash away. Each one only reads; nothing here changes files.
TOOLS: dict[str, tuple[list[str], str]] = {
    "/log": (["log"], "What APEX did recently"),
    "/models": (["models"], "The models APEX can use"),
    "/picks": (["models", "--picks"], "The models APEX picked for each kind of job"),
    "/doctor": (["doctor"], "Check that everything APEX needs is ready"),
    "/undo": (["undo", "--all", "--list"], "Changes APEX can undo"),
    "/backups": (["backup", "--list"], "Backups of APEX's memory and settings"),
    "/memory": (["memory"], "What APEX remembers about your repos and fixes"),
    "/folders": (["folders", "list"], "The folders APEX can search"),
    "/when": (["when"], "Automations that start on their own"),
    "/sessions": (["list"], "Past builds"),
    "/tools": (["tools", "list", "--detail"], "Your MCP servers and their tools, and the catalogue to add from"),
    "/connectors": (["connectors"], "Services the agents can use: Gmail, Drive, Notion, GitHub and more"),
    "/brief": (["brief", "--now"], "Your morning brief"),
    "/skills": (["skills", "list"], "Agent Skills the agents use when a task fits"),
}
DASHBOARD = "/dashboard"
HELP = "/help"
ONLINE = "/online"   # /online shows the online version's address, /online https://... sets it

_BUILD_VERBS = r"(?:build|make|create|generate|write|code|scaffold)"
_BUILD_THINGS = (r"(?:app|application|script|tool|page|website|site|api|program|cli|function|bot|game|"
                 r"dashboard|extension|server|service|library|module|component|class|calculator|tracker)")
_DOMAIN = r"\b[\w-]+\.(?:com|org|net|io|in|dev|xyz|ai|co|edu|gov|app|me)\b"
_COMPUTER_VERBS = (r"(?:open|click|move|drag|delete|remove|rename|organi[sz]e|tidy|clean up|close|minimi[sz]e|"
                   r"maximi[sz]e|launch|start|type|copy|paste|empty|sort|zip|unzip|install|uninstall)")
_READ_VERBS = (r"(?:read|summari[sz]e|go through|look through|look at|what(?:'s| is) in|tell me about|"
               r"understand|check|describe|which|what)")
_PATHLIKE = r"(?:~[\\/]\S+|[A-Za-z]:[\\/]\S*|/\S+|\S+\.(?:pdf|docx?|xlsx?|pptx?|csv|txt|md|png|jpe?g|webp|py|js|ts|json))"
_FOLDER_WORDS = r"\b(?:downloads|desktop|documents|pictures|photos|videos|music)\b"
_PICTURE_THINGS = r"\b(?:photos?|pictures?|pics|images?|screenshots?)\b"
_PICTURE_JUDGING = (r"\b(?:blurr?y|blur|sharp|dark|bright|washed|duplicates?|dupes?|copies|copy of|same|identical|"
                    r"good|bad|best|worst|clean|cluttered|busy|quality|exposed)\b")
_SOLVE_THINGS = (r"\b(?:on (?:my |the )?screen|questions?|problems?|exercises?|challenges?|puzzles?|leetcode|"
                 r"hackerrank|codeforces|kata|this|that|it)\b")
_PLACES = (r"\b(?:folder|downloads|desktop|documents|pictures|explorer|finder|recycle bin|bin|notepad|settings|"
           r"window|screen|my laptop|my computer|wallpaper|taskbar)\b")


@dataclass
class Plan:
    """What pressing Enter will do."""
    mode: str                          # a MODES key, "tool", "dashboard" or "help"
    argv: list[str] = field(default_factory=list)   # after ``python -m apex``
    title: str = ""                    # one line shown above the output
    error: str = ""                    # set when there is nothing to run


def guess(text: str) -> str:
    """The mode the words point to. Questions are the default."""
    t = " ".join(text.lower().split())
    if not t:
        return "ask"
    if re.match(rf"^(?:please\s+)?{_BUILD_VERBS}\b(?:\s+me)?\s+(?:a|an|the|my|some)?\s*(?:[\w-]+\s+){{0,4}}{_BUILD_THINGS}s?\b", t):
        return "build"
    if re.match(r"^explain\s+\S*[./\\]\S*", t):
        return "explain"
    if re.match(r"^(?:research|look into|find out|dig into|compare)\b", t) or "with sources" in t:
        return "research"
    if re.search(r"https?://", t) or re.search(_DOMAIN, t) or re.search(
            r"\b(?:website|web page|in the browser|on the web|go to|browse|google for|log ?in to)\b", t):
        return "browser"
    verb = re.match(r"^(?:please\s+)?(?:can you\s+)?(solve|answer|do)\b", t)
    if verb and verb.group(1) == "solve" and (re.search(_SOLVE_THINGS, t) or len(t) >= 60):
        return "solve"                    # "solve the question on my screen", or a typed-out problem
    if verb and re.search(_SOLVE_THINGS, t) and re.search(r"\bon (?:my |the )?screen\b|\b(?:coding|programming)\b", t):
        return "solve"                    # "answer the coding question on my screen"
    if re.search(_PICTURE_THINGS, t) and re.search(_PICTURE_JUDGING, t):
        return "pictures"                 # "which photos in Downloads are blurry?"
    if re.match(rf"^(?:please\s+)?{_COMPUTER_VERBS}\b", t) and (re.search(_PLACES, t) or re.search(
            r"\b(?:file|files|app|program|pdf|pdfs|photos|screenshot)\b", t)):
        return "computer"
    if re.search(_PLACES, t) and re.match(rf"^(?:please\s+)?{_COMPUTER_VERBS}\b", t):
        return "computer"
    if re.search(r"\b(?:put|move|copy|sort|organi[sz]e|rename|delete|zip)\b", t) and re.search(_PLACES, t):
        return "computer"                 # "find the PDFs in Downloads and put them in a folder"
    if re.match(rf"^(?:please\s+)?{_READ_VERBS}\b", t) and (re.search(_PATHLIKE, text) or re.search(_FOLDER_WORDS, t)):
        return "read"
    if re.match(r"^(?:find|search|where(?:'s| is))\b.*\b(?:file|files|notes?|code|function|in my)\b", t):
        return "files"
    return "ask"


def plan(text: str, chosen: str | None = None, *, projects: Path | None = None) -> Plan:
    """The command for what was typed, in ``chosen`` mode or the guessed one."""
    text = " ".join(text.split())
    if text.startswith("/"):
        word, _, rest = text.partition(" ")
        word = word.lower()
        if word == DASHBOARD:
            return Plan("dashboard", title="Opening the full dashboard in your browser")
        if word == HELP:
            return Plan("help", title="What the bar can do")
        if word in TOOLS:
            argv, title = TOOLS[word]
            if word == "/connectors" and rest:            # /connectors notion, /connectors notion --off
                return Plan("tool", [*argv, *rest.split()[:2]], f"Connector: {rest}")
            return Plan("tool", list(argv), title)
        if word == ONLINE:
            return Plan("tool", ["online", *rest.split()[:1]], "The online version's address")
        named = word[1:]
        if named in MODES:
            return plan(rest, named, projects=projects) if rest else Plan(named, error=MODES[named].hint)
        return Plan("help", error=f"{word} isn't a command. Type /help to see them.")
    if not text:
        return Plan(chosen or "ask", error="Type something first.")
    mode = chosen if chosen in MODES else guess(text)
    title = f"{MODES[mode].label}: {text}"
    if mode == "ask":
        return Plan(mode, ["ask", text], title)
    if mode == "build":
        out = projects or default_projects()
        return Plan(mode, ["generate", text, "--output", str(out)], title)
    if mode == "computer":
        return Plan(mode, ["computer", text], title)
    if mode == "browser":
        return Plan(mode, ["browse", text], title)
    if mode == "research":
        return Plan(mode, ["research", text], title)
    if mode == "files":
        return Plan(mode, ["search", text], title)
    if mode == "read":
        target = read_target(text)
        if not target:
            return Plan(mode, error="Name a file or folder to read, for example: Downloads: which bills are due?")
        return Plan(mode, ["read", target, text], title)
    if mode == "solve":
        if re.search(r"\bon (?:my |the )?screen\b", text.lower()) or len(text) < 60:
            return Plan(mode, ["solve"], title)       # read it off the screen
        return Plan(mode, ["solve", text], title)
    if mode == "pictures":
        target = read_target(text)
        if not target:
            from apex.computer.files import known_folder
            pics = known_folder("pictures")
            target = str(pics) if pics else ""
        if not target:
            return Plan(mode, error="Name the folder, for example: Downloads: which photos are blurry?")
        argv = ["pictures", target]
        if re.search(r"\b(?:move|put|set aside|separate|clean up|tidy)\b", text.lower()):
            argv.append("--move-copies")
        return Plan(mode, argv, title)
    path = re.sub(r"^explain\s+", "", text, flags=re.IGNORECASE).strip().strip('"\'')
    return Plan(mode, ["explain", path], title)


def read_target(text: str) -> str:
    """The file or folder named in what was typed: a path, or Downloads, Desktop and the like."""
    m = re.search(_PATHLIKE, text)
    if m:
        return m.group(0).rstrip(".,:;?!\"'")
    m = re.search(_FOLDER_WORDS, text.lower())
    if m:
        from apex.computer.files import known_folder
        folder = known_folder(m.group(0))
        return str(folder) if folder else ""
    return ""


def default_projects() -> Path:
    """Where builds from the bar go: a folder you can find, not a hidden one."""
    return Path.home() / "APEX projects"


def help_text() -> str:
    lines = ["Type and press Enter. The chip on the left shows what APEX will do; click it to change.", ""]
    lines += [f"  {m.label:<9} {m.hint}" for m in MODES.values()]
    lines += ["", "Start with a slash to pick for yourself, for example /build a word counter.", ""]
    lines += [f"  {k:<11} {v[1]}" for k, v in TOOLS.items()]
    lines += [f"  {DASHBOARD:<11} The full dashboard, in your browser",
              f"  {ONLINE:<11} Show or set the online version's address: /online https://you-apex.hf.space", "",
              "Keys: Enter runs, Tab changes the mode, Esc folds the pane away."]
    return "\n".join(lines)
