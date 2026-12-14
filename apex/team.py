"""How big a job is, and which of the nine agents it needs.

A one-line script doesn't need an Architect, three review rounds and a separate pass that hunts
for bugs nobody has seen yet. Running the whole team on it made small asks about eleven times as
expensive as one agent and, offline, slow enough to wait minutes for a few lines.

``plan(request)`` sizes the request from its words and returns the team for it:

  * small  (a script, a function, one file): the Coder writes it, the Executor checks it and the
    SelfHealer fixes only what actually fails. Offline it uses the stick's fast model.
  * medium (a CLI, an API, a tool with a few files): adds the Planner, one Reviewer round and the
    DocWriter.
  * large  (a full-stack app, auth, a database, a dashboard): the whole team, as before.

Nothing here calls a model, so sizing is free and instant. ``APEX_TEAM`` (or ``apex generate
--team``) forces a size: small, medium, large, or full (the same as large).
"""
from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass

SIZES = ("small", "medium", "large")

# Words that mean a job spans several layers or needs real design.
_LARGE = (
    r"full[- ]?stack", r"front[- ]?end", r"back[- ]?end", r"\bauth(entication)?\b", r"\blog ?in\b", r"sign[- ]?up",
    r"\bdatabase\b", r"\bpostgres", r"\bmongo", r"\bdashboard\b", r"\badmin\b", r"\bpayments?\b", r"\bstripe\b",
    r"\breact\b", r"\bnext\.?js\b", r"\bvue\b", r"\bangular\b", r"\bsvelte\b", r"micro-?services?",
    r"\bdocker(file)?\b", r"\bdeploy", r"\bwebsocket", r"real[- ]?time", r"\bsaas\b", r"\be-?commerce\b",
    r"\bmulti[- ]?(user|tenant|page)", r"\broles?\b", r"\bjwt\b", r"\boauth\b", r"\bweb ?app\b", r"\bplatform\b",
)
# Words that mean a job is a few lines in one file.
_SMALL = (
    r"\bscript\b", r"\bfunction\b", r"\bone[- ]liner\b", r"\bsnippet\b", r"\bregex\b", r"\bsingle file\b",
    r"\bone file\b", r"\bsmall\b", r"\bsimple\b", r"\bquick\b", r"\bhello world\b", r"\bhelper\b",
    r"\bconvert\b", r"\brename\b", r"\bparse\b", r"\bcalculat", r"\bfibonacci\b", r"\bprime\b",
    r"\bcounts?\b", r"\bsingle (?:html |web )?page\b(?![- ]app)", r"\bhtml page\b", r"\bone page\b",
)

# Words that mean the result is a page someone opens in a browser.
_WEB_PAGE = r"\bhtml\b|\bweb ?page\b|\bsingle page\b|\bbrowser\b|\bbuttons?\b|\blanding page\b"


@dataclass(frozen=True)
class Team:
    size: str
    reason: str
    planner: bool = True
    architect: bool = True
    review_rounds: int = 3        # 0 skips the Reviewer
    proactive_heal: bool = True   # SelfHealer looks for problems before anything has failed
    proactive_debug: bool = True  # Debugger does the same for runtime errors
    docwriter: bool = True        # False: a short README from a template, no model call
    fast_coder: bool = False      # offline, the Coder uses the stick's fast model
    min_files: int = 3            # fewer than this from the Coder suggests its output broke

    @property
    def agents(self) -> list[str]:
        """The agents that will call a model, in pipeline order."""
        names = [("Planner", self.planner), ("Architect", self.architect), ("Coder", True),
                 ("Reviewer", self.review_rounds > 0), ("SelfHealer", self.proactive_heal),
                 ("Debugger", self.proactive_debug), ("DocWriter", self.docwriter)]
        return [n for n, on in names if on]

    def to_dict(self) -> dict:
        return {**asdict(self), "agents": self.agents}


def _hits(patterns: tuple[str, ...], text: str) -> list[str]:
    return [m.group(0) for p in patterns if (m := re.search(p, text))]


def size_of(request: str) -> tuple[str, str]:
    """("small" | "medium" | "large", why) from the words of the request alone."""
    text = request.lower()
    words = len(text.split())
    large, small = _hits(_LARGE, text), _hits(_SMALL, text)
    if len(large) >= 2 or words > 80:
        why = f"mentions {', '.join(large[:3])}" if len(large) >= 2 else f"a long request ({words} words)"
        return "large", why
    if small and not large and words <= 40:
        return "small", f"asks for a {small[0]} ({words} words)"
    if large:
        return "medium", f"mentions {large[0]}"
    return "medium", f"{words} words, no sign of a multi-part app"


def for_size(size: str, reason: str = "") -> Team:
    if size == "small":
        return Team("small", reason, planner=False, architect=False, review_rounds=0, proactive_heal=False,
                    proactive_debug=False, docwriter=False, fast_coder=True, min_files=1)
    if size == "medium":
        return Team("medium", reason, planner=True, architect=False, review_rounds=1, proactive_heal=False,
                    proactive_debug=False, docwriter=True, min_files=2)
    return Team("large", reason or "whole team")


def plan(request: str, override: str | None = None) -> Team:
    """The team for this request. ``override`` (or APEX_TEAM) forces a size."""
    forced = (override or os.getenv("APEX_TEAM") or "").strip().lower()
    if forced == "full":
        forced = "large"
    if forced in SIZES:
        return for_size(forced, "chosen by you")
    return for_size(*size_of(request))


SMALL_PLAN = ("Small task: write the fewest files that do it well. Usually one source file, plus a test "
              "file, and requirements.txt only if it needs packages. No frontend, no server, no Docker.")
WEB_PAGE_PLAN = ("Small task: one web page that opens straight from the file. Write index.html, with its CSS "
                 "and JavaScript inline or in style.css and script.js beside it. No server, no build step, "
                 "no framework, no package.json, no Python.")


def wants_web_page(request: str) -> bool:
    """True when the request asks for a page to open in a browser, not a server or a script."""
    return bool(re.search(_WEB_PAGE, request.lower()))


def small_plan(request: str) -> str:
    """The plan a small job gets instead of a Planner call: a page or a script."""
    return WEB_PAGE_PLAN if wants_web_page(request) else SMALL_PLAN


def missing_deliverable(request: str, files: list[str]) -> str | None:
    """What the request plainly asked for that the files don't include, or None.

    A request for a web page that ends with no .html file isn't done, however many other
    files pass their checks: the overnight stick run reported such a build as ready.
    """
    if _hits(_LARGE, request.lower()):
        return None   # a React or full-stack app has no plain .html page to look for
    if wants_web_page(request) and not any(f.lower().endswith((".html", ".htm")) for f in files):
        return "HTML page"
    return None


def readme(name: str, request: str, files: list[str]) -> str:
    """The README a small job gets instead of a DocWriter call."""
    main = next((f for f in files if f.endswith(".py") and not f.startswith("test")), files[0] if files else "")
    run = f"\n## Run\n\n```\npython {main}\n```\n" if main.endswith(".py") else ""
    tests = "\n## Test\n\n```\npython -m pytest\n```\n" if any("test" in f for f in files) else ""
    listing = "\n".join(f"- `{f}`" for f in files)
    return f"# {name}\n\n{request.strip()}\n\n## Files\n\n{listing}\n{run}{tests}"
