"""Run APEX across many kinds of tasks and report which ones crash.

This is not a quality score (that is ``run_eval``). It checks that each kind of
request finishes cleanly: building a CLI, an API or a web page, fixing a bug in an
existing repo, answering questions about a folder, writing tests and docs,
reading a picture or a recording, the terminal session, the dashboard's API, and
the commands that need no model at all.

    python -m apex.evals.task_matrix --work /tmp/matrix
    python -m apex.evals.task_matrix --only generate-cli,ask --json out.json

A case fails when APEX prints a Python traceback, runs past its time limit, or
exits with an error where it should have succeeded. Cases marked ``graceful`` may
exit with an error (a feature the machine lacks, such as a vision model), as long
as they say so plainly instead of crashing.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
import wave
import zlib
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

TRACEBACK = "Traceback (most recent call last)"
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


@dataclass
class Case:
    name: str
    kind: str
    args: list[str]
    expect: str = "ok"            # "ok" or "graceful"
    stdin: str | None = None
    timeout: int = 900
    needs_model: bool = True
    check: Callable[[Path, str], str | None] | None = field(default=None, repr=False)


@dataclass
class Result:
    name: str
    kind: str
    command: str
    exit_code: int | None
    seconds: float
    verdict: str                  # passed, graceful, failed, crashed, timed_out
    reason: str = ""
    tail: str = ""


# ── fixtures ──────────────────────────────────────────────────────────────────
BUGGY_CALC = '''"""Tiny calculator used by the task matrix."""


def add(a, b):
    return a - b


def mean(values):
    return sum(values) / len(values)
'''

CALC_TESTS = '''from calc import add, mean


def test_add():
    assert add(2, 3) == 5


def test_mean():
    assert mean([1, 2, 3]) == 2
'''


def _png(path: Path, w: int = 64, h: int = 32) -> None:
    """A small picture with a red left half and a blue right half, no Pillow needed."""
    rows = b"".join(
        b"\x00" + b"".join((b"\xd0\x20\x20" if x < w // 2 else b"\x20\x40\xd0") for x in range(w))
        for _ in range(h)
    )

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def _wav(path: Path, seconds: float = 1.0) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * int(16000 * seconds))


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=APEX matrix", "-c", "user.email=matrix@example.invalid", *args],
                   cwd=repo, check=True, capture_output=True)


def make_fixtures(work: Path) -> dict[str, Path]:
    proj = work / "proj"
    proj.mkdir(parents=True, exist_ok=True)
    (proj / "calc.py").write_text(BUGGY_CALC, encoding="utf-8")
    (proj / "tests").mkdir(exist_ok=True)
    (proj / "tests" / "test_calc.py").write_text(CALC_TESTS, encoding="utf-8")
    (proj / "pytest.ini").write_text("[pytest]\npythonpath = .\n", encoding="utf-8")
    (proj / "README.md").write_text("# calc\n\nA tiny calculator.\n", encoding="utf-8")
    if not (proj / ".git").exists():
        _git(proj, "init", "-q")
        _git(proj, "add", "-A")
        _git(proj, "commit", "-q", "-m", "Start")
    # A staged change, for review and commit-msg.
    (proj / "calc.py").write_text(BUGGY_CALC + '\n\ndef double(x):\n    return x * 2\n', encoding="utf-8")
    _git(proj, "add", "calc.py")
    picture = work / "halves.png"
    _png(picture)
    sound = work / "silence.wav"
    _wav(sound)
    return {"proj": proj, "picture": picture, "sound": sound, "out": work / "out"}


# ── checks on what a case left behind ─────────────────────────────────────────
def _has_files(sub: str, *suffixes: str) -> Callable[[Path, str], str | None]:
    def check(work: Path, _out: str) -> str | None:
        root = work / "out" / sub
        files = [p for p in root.rglob("*") if p.is_file()] if root.exists() else []
        if not files:
            return f"no files were written to out/{sub}"
        if suffixes and not any(p.suffix in suffixes for p in files):
            return f"no {'/'.join(suffixes)} file in out/{sub}"
        return None
    return check


def _calc_intact(work: Path, _out: str) -> str | None:
    """An edit may fix calc.py, but must not throw away its functions."""
    text = (work / "proj" / "calc.py").read_text(encoding="utf-8", errors="replace")
    gone = [name for name in ("def add", "def mean") if name not in text]
    return f"calc.py lost {', '.join(gone)}" if gone else None


def _says_something(work: Path, out: str) -> str | None:
    return None if len(out.strip()) >= 20 else "printed almost nothing"


# ── the cases ─────────────────────────────────────────────────────────────────
def cases(fx: dict[str, Path]) -> list[Case]:
    proj, out = str(fx["proj"]), str(fx["out"])
    calc = str(fx["proj"] / "calc.py")
    return [
        # Commands that need no model.
        Case("doctor", "setup", ["doctor"], needs_model=False, timeout=120),
        Case("models-list", "setup", ["models", "list"], needs_model=False, timeout=60),
        Case("tools-list", "setup", ["tools", "list"], needs_model=False, timeout=60),
        Case("list-sessions", "setup", ["list"], needs_model=False, timeout=60),
        Case("computer-apps", "computer", ["computer", "apps"], needs_model=False, timeout=60),
        Case("computer-sites", "computer", ["computer", "sites"], needs_model=False, timeout=60),
        Case("notes-init", "repo", ["notes", "--init", "--repo", proj], needs_model=False, timeout=60),
        Case("deps", "repo", ["deps", proj], needs_model=False, timeout=120),
        Case("mode", "repo", ["mode", "--repo", proj], needs_model=False, timeout=60),
        Case("undo-list", "repo", ["undo", "--list", "--repo", proj], needs_model=False, timeout=60),
        Case("log", "repo", ["log", "--repo", proj], needs_model=False, timeout=60),
        Case("remember", "memory", ["remember", "I prefer pytest over unittest"], needs_model=False, timeout=60),
        Case("when-list", "automation", ["when"], needs_model=False, timeout=60),
        Case("folders-add", "files", ["folders", "add", proj], needs_model=False, timeout=60),
        Case("index", "files", ["index"], needs_model=False, timeout=300),
        Case("search", "files", ["search", "mean of values"], needs_model=False, timeout=120),
        Case("generate-dry-run", "build", ["generate", "a to-do list web page", "--name", "dry",
                                          "--output", out, "--dry-run"], needs_model=False, timeout=120),
        # Building something new.
        Case("generate-cli", "build", ["generate", "a Python command-line tool that counts the words in a text file",
                                      "--name", "wordcount", "--output", out, "--no-review"],
             check=_has_files("wordcount", ".py")),
        Case("generate-api", "build", ["generate", "a FastAPI REST API for a to-do list with create, list and delete",
                                      "--name", "todo_api", "--output", out, "--no-review"],
             check=_has_files("todo_api", ".py")),
        Case("generate-web", "build", ["generate", "a single HTML page with a counter button and a reset button",
                                      "--name", "counter", "--output", out, "--no-review"],
             check=_has_files("counter", ".html", ".js")),
        Case("generate-data", "build", ["generate", "a Python script that reads a CSV of sales and prints the total per month",
                                       "--name", "sales", "--output", out, "--no-review"],
             check=_has_files("sales", ".py")),
        # Working on an existing repo.
        Case("edit-debug", "repo", ["edit", "--path", calc, "--debug", "add(2, 3) returns -1 instead of 5"],
             check=_calc_intact),
        Case("edit-file", "repo", ["edit", "--path", calc, "--edit", "make mean() return 0 for an empty list"],
             check=_calc_intact),
        Case("audit", "repo", ["audit", "--path", proj]),
        Case("explain", "repo", ["explain", calc], check=_says_something),
        Case("review-staged", "repo", ["review", proj, "--staged"], check=_says_something),
        Case("commit-msg", "repo", ["commit-msg", proj], check=_says_something),
        Case("fix-tests", "repo", ["fix-tests", proj, "--cmd", f"{shlex.quote(sys.executable)} -m pytest -q"]),
        Case("write-tests", "repo", ["write-tests", calc, "--repo", proj]),
        Case("document", "repo", ["document", calc]),
        Case("job-plan", "repo", ["job", "add a multiply function with a test", "--repo", proj, "--plan"]),
        # Questions and research.
        Case("ask", "questions", ["ask", "what does the mean function do and what happens with an empty list?"],
             check=_says_something),
        Case("research-local", "questions", ["research", "which functions does the calculator have?", "--local"],
             check=_says_something),
        Case("code-session", "questions", ["code", proj], stdin="/help\nwhat does add do?\n/exit\n", timeout=600),
        # Pictures and sound (the stick may not carry these models: a plain message is fine).
        Case("look-image", "vision", ["look", "what colours are in this picture?", "--image", str(fx["picture"])],
             expect="graceful"),
        Case("transcribe", "voice", ["transcribe", str(fx["sound"])], expect="graceful"),
        # Browsing with no display: may lack a browser, must not crash.
        Case("browse-headless", "computer", ["browse", "what is the main heading on this page?",
                                             "--url", "https://example.com", "--headless", "--no-agents",
                                             "--max-steps", "4"], expect="graceful", timeout=600),
    ]


# ── running ───────────────────────────────────────────────────────────────────
def _tail(text: str, lines: int = 25) -> str:
    return "\n".join(text.rstrip().splitlines()[-lines:])


def run_case(case: Case, apex: list[str], work: Path, env: dict[str, str]) -> Result:
    cmd = [*apex, *case.args]
    shown = " ".join(shlex.quote(a) for a in ["apex", *case.args])
    start = time.monotonic()
    try:
        p = subprocess.run(cmd, input=case.stdin, stdin=None if case.stdin is not None else subprocess.DEVNULL,
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=case.timeout, env=env, cwd=work)
    except subprocess.TimeoutExpired as e:
        raw = e.stdout or b""
        out = _ANSI.sub("", raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw)
        return Result(case.name, case.kind, shown, None, time.monotonic() - start, "timed_out",
                      f"still running after {case.timeout}s", _tail(out))
    secs = time.monotonic() - start
    out = _ANSI.sub("", (p.stdout or "") + ("\n" + p.stderr if p.stderr else ""))
    if TRACEBACK in out:
        first = next((ln for ln in reversed(out.splitlines()) if ln and not ln.startswith(" ")), "")
        return Result(case.name, case.kind, shown, p.returncode, secs, "crashed", first[:200], _tail(out, 40))
    if p.returncode != 0:
        verdict = "graceful" if case.expect == "graceful" else "failed"
        last = next((ln for ln in reversed(out.splitlines()) if ln.strip()), "")
        return Result(case.name, case.kind, shown, p.returncode, secs, verdict, last[:200], _tail(out))
    if case.check:
        problem = case.check(work, out)
        if problem:
            return Result(case.name, case.kind, shown, 0, secs, "failed", problem, _tail(out))
    return Result(case.name, case.kind, shown, 0, secs, "passed", "", _tail(out, 8))


def _http(url: str, body: dict | None = None, timeout: float = 30) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}


def run_dashboard_case(apex: list[str], work: Path, env: dict[str, str], port: int, timeout: int) -> Result:
    """Start `apex serve`, start a run through the API the dashboard uses, and wait for its files."""
    shown = f"apex serve --port {port} + POST /api/runs"
    start = time.monotonic()
    log = work / "serve.log"
    with open(log, "w", encoding="utf-8") as fh:
        server = subprocess.Popen([*apex, "serve", "--port", str(port)], stdout=fh, stderr=subprocess.STDOUT,
                                  stdin=subprocess.DEVNULL, env=env, cwd=work)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(60):
            try:
                if _http(base + "/api/health", timeout=3)[0] == 200:
                    break
            except OSError:
                pass
            if server.poll() is not None:
                break
            time.sleep(1)
        else:
            return Result("dashboard-run", "dashboard", shown, None, time.monotonic() - start, "failed",
                          "the server did not answer /api/health", _tail(log.read_text("utf-8", "replace")))
        if server.poll() is not None:
            return Result("dashboard-run", "dashboard", shown, server.returncode, time.monotonic() - start,
                          "crashed", "the server stopped", _tail(log.read_text("utf-8", "replace"), 40))
        code, started = _http(base + "/api/runs", {"task": "a Python script that prints the first ten square numbers"})
        if code != 202:
            return Result("dashboard-run", "dashboard", shown, code, time.monotonic() - start, "failed",
                          f"POST /api/runs answered {code}: {started}", "")
        sid = started["session_id"]
        status = ""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            _, sess = _http(f"{base}/api/sessions/{sid}")
            status = str(sess.get("status", ""))
            if status not in ("", "queued", "running", "starting"):
                break
            time.sleep(5)
        text = log.read_text("utf-8", "replace")
        secs = time.monotonic() - start
        if TRACEBACK in text:
            return Result("dashboard-run", "dashboard", shown, None, secs, "crashed",
                          "the server printed a traceback", _tail(text, 40))
        if status in ("", "queued", "running", "starting"):
            return Result("dashboard-run", "dashboard", shown, None, secs, "timed_out",
                          f"run still {status or 'unknown'} after {timeout}s", _tail(text))
        _, files = _http(f"{base}/api/sessions/{sid}/files")
        names = files.get("files") if isinstance(files, dict) else None
        if status not in ("done", "complete", "completed", "finished") or not names:
            return Result("dashboard-run", "dashboard", shown, None, secs, "failed",
                          f"run ended {status!r} with {len(names or [])} files", _tail(text))
        return Result("dashboard-run", "dashboard", shown, 0, secs, "passed", f"{len(names)} files", "")
    finally:
        server.terminate()
        try:
            server.wait(timeout=20)
        except subprocess.TimeoutExpired:
            server.kill()


def summary_markdown(results: list[Result]) -> str:
    icon = {"passed": "✅", "graceful": "➖", "failed": "❌", "crashed": "💥", "timed_out": "⏱️"}
    bad = [r for r in results if r.verdict in ("failed", "crashed", "timed_out")]
    lines = [f"## APEX task matrix: {len(results) - len(bad)} of {len(results)} cases finished cleanly", "",
             "| | Case | Kind | Seconds | Note |", "|---|---|---|---:|---|"]
    for r in results:
        note = r.reason.replace("|", "\\|")
        lines.append(f"| {icon.get(r.verdict, '?')} | `{r.name}` | {r.kind} | {r.seconds:.0f} | {note} |")
    for r in bad:
        lines += ["", f"### {r.name} ({r.verdict})", "", f"`{r.command}`", "", "```", r.tail, "```"]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--work", default="matrix-work", help="Folder for the fixtures and the output")
    ap.add_argument("--apex", default=f"{shlex.quote(sys.executable)} -m apex",
                    help="How to run APEX (default: this Python's -m apex)")
    ap.add_argument("--only", help="Comma-separated case names or kinds")
    ap.add_argument("--skip", help="Comma-separated case names or kinds to leave out")
    ap.add_argument("--no-model", action="store_true", help="Run only the cases that need no model")
    ap.add_argument("--dashboard", action="store_true", help="Also start `apex serve` and run a task through its API")
    ap.add_argument("--port", type=int, default=8011)
    ap.add_argument("--json", help="Write every result here")
    args = ap.parse_args(argv)

    work = Path(args.work).resolve()
    work.mkdir(parents=True, exist_ok=True)
    fx = make_fixtures(work)
    env = dict(os.environ)
    env.setdefault("HOME", str(work / "home"))
    env.setdefault("APEX_MEMORY_DIR", str(work / "memory"))
    env.setdefault("PYTHONIOENCODING", "utf-8")
    # Cases run inside the work folder, so make this copy of APEX importable from there.
    root = str(Path(__file__).resolve().parents[2])
    env["PYTHONPATH"] = os.pathsep.join(x for x in (root, env.get("PYTHONPATH", "")) if x)
    apex = shlex.split(args.apex)

    picked = cases(fx)
    if args.only:
        want = {w.strip() for w in args.only.split(",") if w.strip()}
        picked = [c for c in picked if c.name in want or c.kind in want]
    if args.skip:
        drop = {w.strip() for w in args.skip.split(",") if w.strip()}
        picked = [c for c in picked if c.name not in drop and c.kind not in drop]
    if args.no_model:
        picked = [c for c in picked if not c.needs_model]

    results: list[Result] = []
    for case in picked:
        print(f"→ {case.name}", flush=True)
        r = run_case(case, apex, work, env)
        print(f"  {r.verdict} in {r.seconds:.0f}s {r.reason}", flush=True)
        results.append(r)
    if args.dashboard and not args.no_model:
        print("→ dashboard-run", flush=True)
        r = run_dashboard_case(apex, work, env, args.port, timeout=1500)
        print(f"  {r.verdict} in {r.seconds:.0f}s {r.reason}", flush=True)
        results.append(r)

    md = summary_markdown(results)
    print(md)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(md)
    if args.json:
        Path(args.json).write_text(json.dumps([asdict(r) for r in results], indent=2), encoding="utf-8")
    return 1 if any(r.verdict in ("failed", "crashed", "timed_out") for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
