"""Run every APEX feature through the stick's own launcher, offline, on a throwaway folder.

    python .github/scripts/stick_features.py <stick>

Each line goes through "Start APEX (Windows).bat --offline --apex ..." (or start-apex.sh),
so it uses the stick's Python, packages, local model and data folder, the way the user's
laptop does. A step passes when it exits 0 and prints what it should.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

# A Windows console is cp1252: APEX's agent marks and model answers must not crash this script's own prints.
for _stream in (sys.stdout, sys.stderr):
    _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]

stick = Path(sys.argv[1]).resolve()
win = os.name == "nt"
launcher = stick / ("Start APEX (Windows).bat" if win else "start-apex.sh")
py = stick / "runtime" / ("win-x64/python/python.exe" if win else "linux-x64/python/bin/python3")
# Not the system temp folder: on Windows that is inside AppData, which APEX refuses to read
# or change on purpose. A plain folder next to where the test runs, like a user's own folder.
(Path.cwd() / "stick-test-work").mkdir(exist_ok=True)
work = Path(tempfile.mkdtemp(prefix="apex-stick-", dir=Path.cwd() / "stick-test-work"))


def apex(*args: str, timeout: int = 600) -> tuple[int, str]:
    cmd = (["cmd", "/c", "call", str(launcher)] if win else ["sh", str(launcher)]) + ["--offline", "--apex", *args]
    p = subprocess.run(cmd, cwd=work, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout)
    return p.returncode, (p.stdout + p.stderr)


# throwaway things to work on
(work / "dl").mkdir()
for n in ("bill1.pdf", "bill2.pdf"):
    (work / "dl" / n).write_bytes(b"%PDF-1.4\n%%EOF\n")
(work / "dl" / "note.txt").write_text("Pay the rent on Friday.\n", encoding="utf-8")
(work / "pics").mkdir()
subprocess.run([str(py), "-c", (
    "import random,sys;from PIL import Image,ImageFilter;random.seed(1);d=sys.argv[1];"
    "im=Image.new('RGB',(160,160));im.putdata([(random.randrange(256),)*3 for _ in range(160*160)]);"
    "im.save(d+'/a.png');im.save(d+'/a_copy.png');im.filter(ImageFilter.GaussianBlur(6)).save(d+'/soft.png')"),
    str(work / "pics")], check=True,
    # the bare runtime Python doesn't know the stick's packages; the launcher adds them, so do the same here
    env={**os.environ, "PYTHONPATH": str(py.parents[1] / "site")})
repo = work / "repo"
repo.mkdir()
(repo / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
for g in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"]):
    subprocess.run(["git", *g], cwd=repo, check=True)
(repo / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")

checks = [
    ("doctor",              ["doctor"],                                  ""),
    ("mode shows offline",  ["mode"],                                    ""),
    ("read a text file",    ["read", str(work / "dl" / "note.txt")],     "rent"),
    ("read a folder",       ["read", str(work / "dl")],                  "note.txt"),
    ("judge pictures",      ["pictures", str(work / "pics")],            "a_copy.png"),
    ("ask the local model", ["ask", "Reply with the word ready."],       ""),
    ("explain a file",      ["explain", str(repo / "calc.py")],          ""),
    ("review one file",     ["review", str(repo / "calc.py")],           ""),
    ("solve a question",    ["solve", "write a function that reverses a string", "--no-run",
                             "--output", str(work / "solved")],          ""),
    ("skills",              ["skills", "list"],                          ""),
    ("memory",              ["remember", "I use tabs"],                  ""),
    ("undo history",        ["undo", "--list"],                          ""),
    ("automations",         ["when"],                                    ""),
    ("autostart status",    ["autostart", "status"],                     ""),
    ("online button",       ["online"],                                  ""),
    ("file job is planned and waits for a yes",
                            ["computer", f"move all pdf files in {work / 'dl'} into a new folder called receipts"],
                            "receipts"),
]
failed = 0
for name, args, want in checks:
    code, out = apex(*args)
    ok_code = code == 0 or (args[0] == "computer" and "nothing changed" in out)
    ok = ok_code and (want.lower() in out.lower())
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name}")
    if not ok:
        lines = out.strip().splitlines()
        said = [x for x in lines if any(w in x for w in ("Mode:", "model", "Model", "port"))][:10]
        print("      exit", code, "\n      launcher: " + "\n      launcher: ".join(said))
        print("      " + "\n      ".join(lines[-8:]))
        log = stick / "data" / "logs" / "llama-server.log"
        if log.exists():
            tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
            print("      llama-server.log: " + "\n      llama-server.log: ".join(tail))

# the file job must not have moved anything without a yes
moved = (work / "dl" / "receipts").exists()
print(f"{'FAIL' if moved else 'PASS'}  nothing moved without a yes")
failed += moved
# the desktop panel's toolkit loads with the stick's Python
code = subprocess.run([str(py), "-c", "import tkinter; r = tkinter.Tk(); r.update(); r.destroy()"]).returncode
print(f"{'PASS' if code == 0 else 'FAIL'}  the desktop panel's window toolkit opens")
failed += code != 0
print(f"\n{len(checks) + 2 - failed} of {len(checks) + 2} passed")
sys.exit(1 if failed else 0)
