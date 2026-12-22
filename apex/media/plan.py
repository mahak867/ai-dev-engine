"""Plain words -> a checked list of edit operations.

An instruction ("crop to 16:9, make it brighter and add 'Sale' at the bottom") becomes a JSON list
of operations from a fixed menu, each with typed, range-checked arguments. Simple instructions are
understood by a small rule parser with no model call at all (it saves tokens and works offline);
anything it can't fully read goes to the model, whose answer is validated the same way. Nothing
off the menu ever runs.
"""
from __future__ import annotations

import difflib
import json
import re
from typing import Any

from apex.ai import jsonout
from apex.specialists.common import llm_text

# A parameter spec: (type, required, low, high) for numbers; (str, required, choices|None).
Spec = dict[str, dict[str, tuple]]


class PlanError(ValueError):
    """The instruction couldn't be turned into valid operations."""


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        m = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*%?\s*", v)
        if m:
            return float(m.group(1))
    return None


def timecode(v: Any) -> float | None:
    """Seconds from 12, 12.5, "12s", "1:05" or "00:01:05.5"."""
    n = _num(v)
    if n is not None:
        return n
    if not isinstance(v, str):
        return None
    s = v.strip().lower().rstrip("s")
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return float(s)
    parts = s.split(":")
    if 2 <= len(parts) <= 3 and all(re.fullmatch(r"\d+(?:\.\d+)?", p) for p in parts):
        out = 0.0
        for p in parts:
            out = out * 60 + float(p)
        return out
    return None


def validate(ops: Any, spec: Spec) -> list[dict[str, Any]]:
    """Check every op against ``spec``; returns clean copies or raises PlanError."""
    if isinstance(ops, dict):
        ops = ops.get("ops") or ops.get("operations") or []
    if not isinstance(ops, list) or not ops:
        raise PlanError("no operations")
    if len(ops) > 20:
        raise PlanError("more than 20 operations in one edit")
    clean: list[dict[str, Any]] = []
    for i, raw in enumerate(ops, 1):
        if not isinstance(raw, dict):
            raise PlanError(f"operation {i} is not an object")
        name = str(raw.get("op") or raw.get("type") or "").strip().lower()
        if name not in spec:
            raise PlanError(f"operation {i}: unknown op {name!r}; allowed: {', '.join(spec)}")
        out: dict[str, Any] = {"op": name}
        for key, rule in spec[name].items():
            kind, required = rule[0], rule[1]
            val = raw.get(key)
            if val is None or val == "":
                if required:
                    raise PlanError(f"operation {i} ({name}) needs {key}")
                continue
            if kind in (int, float, "time"):
                n = timecode(val) if kind == "time" else _num(val)
                if n is None:
                    raise PlanError(f"operation {i} ({name}): {key} must be a number")
                lo, hi = rule[2], rule[3]
                if (lo is not None and n < lo) or (hi is not None and n > hi):
                    raise PlanError(f"operation {i} ({name}): {key}={n:g} is outside {lo}..{hi}")
                out[key] = int(round(n)) if kind is int else n
            elif kind is bool:
                out[key] = val if isinstance(val, bool) else str(val).lower() in ("1", "true", "yes")
            elif kind is list:
                if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                    raise PlanError(f"operation {i} ({name}): {key} must be a list of paths")
                out[key] = val[:20]
            else:
                s = str(val).strip()
                choices = rule[2] if len(rule) > 2 else None
                if choices:
                    s = s.lower()
                    if s not in choices:
                        raise PlanError(f"operation {i} ({name}): {key} must be one of {', '.join(choices)}")
                if len(s) > 500:
                    raise PlanError(f"operation {i} ({name}): {key} is too long")
                out[key] = s
        clean.append(out)
    return clean


def describe_spec(spec: Spec) -> str:
    lines = []
    for name, params in spec.items():
        bits = []
        for k, rule in params.items():
            t = rule[0]
            tn = {int: "int", float: "number", bool: "bool", list: "list of paths", "time": "seconds or mm:ss"}.get(t, "text")
            if t is str and len(rule) > 2 and rule[2]:
                tn = "|".join(rule[2])
            rng = f" {rule[2]}..{rule[3]}" if t in (int, float, "time") and (rule[2] is not None or rule[3] is not None) else ""
            bits.append(f"{k}{'' if rule[1] else '?'}: {tn}{rng}")
        lines.append(f"- {name}: {', '.join(bits) if bits else '(no arguments)'}")
    return "\n".join(lines)


def split_clauses(text: str) -> list[str]:
    """Split on commas, semicolons, "and", "then" outside quotes."""
    text = re.sub(r"\bblack and white\b", "black-and-white", text, flags=re.I)
    parts, buf, quote = [], "", ""
    for i, ch in enumerate(text):
        prev, nxt = (text[i - 1] if i else " "), (text[i + 1] if i + 1 < len(text) else " ")
        if ch == '"' and (not quote or quote == ch):
            quote = "" if quote else ch
        elif ch == "'" and not quote and not prev.isalnum():
            quote = ch                                     # an opening quote, not the one in "don't"
        elif ch == "'" and quote == ch and not nxt.isalnum():
            quote = ""
        if not quote and ch in ",;\n":
            parts.append(buf)
            buf = ""
            continue
        buf += ch
    parts.append(buf)
    out = []
    for p in parts:
        quoted = re.findall(r"\"[^\"]*\"|(?<![\w])'[^']*'(?![\w])", p)
        masked = p
        for n, q in enumerate(quoted):
            masked = masked.replace(q, f"\x00{n}\x00", 1)
        for piece in re.split(r"\s+(?:and then|then|and|also|plus)\s+", masked, flags=re.I):
            for n, q in enumerate(quoted):
                piece = piece.replace(f"\x00{n}\x00", q)
            out.append(piece)
    return [c.strip(" .") for c in out if c.strip(" .")]


# Words the rule parsers know, so a typo ("brightr", "contrsty", "titel") still reads offline.
VOCAB = frozenset("""
resize scale shrink enlarge crop square rotate clockwise counter flip mirror vertical horizontal upside
brighter brighten brightness lighter darker darken contrast saturation saturated saturate vivid vibrant
colorful colourful sharpen sharper sharpness grayscale greyscale black white monochrome blur remove
background transparent caption overlay write convert export quality width wide height tall percent
degrees seconds minutes speed faster slower motion trim keep first last delete mute audio sound extract
music track subtitle subtitles captions burn title titles lower third fade transition dissolve wipe
grade warm warmer cooler cinematic vintage vignette smooth skin cutout subject silence silences filler
fillers loudness volume duck ducking highlight portrait landscape vertical square watermark text bottom
center centre right left little slightly please picture photo image video clip everything layers
bright light dark color colour colors colours sharp crisp blurry smaller bigger larger louder quieter
voice could would should there their about after before again photos images videos pictures colder
subtle strong gentle heavy softer stronger""".split())  # noqa: SIM905 - a word list reads better as text


def fix_typos(text: str, vocab: frozenset[str] = VOCAB) -> str:
    """Correct misspelt edit words outside quotes ("brightr" -> "brighter"); other words stay."""
    def one(m: re.Match[str]) -> str:
        w = m.group(0)
        low = w.lower()
        if len(low) < 5 or low in vocab:
            return w
        hits = [h for h in difflib.get_close_matches(low, vocab, n=3, cutoff=0.8)
                if h[0] == low[0] and abs(len(h) - len(low)) <= 1]
        return hits[0] if hits else w
    parts = re.split(r"(\"[^\"]*\"|(?<![\w])'[^']*'(?![\w]))", text or "")
    return "".join(p if i % 2 else re.sub(r"[A-Za-z]+", one, p) for i, p in enumerate(parts))


def _cant(what: str, spec: Spec, dropped: list[str]) -> PlanError:
    asked = f" ({', '.join(dropped[:4])})" if dropped else ""
    return PlanError(f"that isn't an edit APEX can make to {what}{asked}. It can: {', '.join(spec)}. "
                     "Ask for one of those in plain words")


def plan(instruction: str, spec: Spec, rule_parser, what: str, model: str | None = None,
         context: str = "") -> tuple[list[dict[str, Any]], str]:
    """(ops, how) where how is "rules" (no model call) or "model"."""
    instruction = (instruction or "").strip()
    if not instruction:
        raise PlanError("say what to change")
    ops = rule_parser(instruction)
    if ops:
        return validate(ops, spec), "rules"
    system = (f"You turn a request to edit {what} into JSON operations. Use ONLY these ops:\n"
              f"{describe_spec(spec)}\n"
              'Answer with one JSON object {"ops": [{"op": "...", ...}, ...]} in the order to apply them, '
              "nothing else. Leave out anything the menu can't do; never invent ops or file paths.")
    user = (f"{context}\n" if context else "") + f"Request: {instruction}"
    try:
        raw = llm_text(system, user, model=model, max_tokens=1200)
    except Exception as e:  # noqa: BLE001 - every provider failed
        raise PlanError(f"the rules didn't cover this and no model answered ({str(e)[:160]}). "
                        "Try simpler words like 'resize to 800 wide, rotate 90'") from e
    obj = jsonout.parse_object(raw, want=("ops",))
    if not obj:
        try:
            obj = {"ops": json.loads(raw)}
        except ValueError as e:
            raise _cant(what, spec, []) from e
    got = (obj.get("ops") or obj.get("operations") or []) if isinstance(obj, dict) else obj
    if not isinstance(got, list):
        raise _cant(what, spec, [])
    # The model was told to leave out what the menu can't do; anything it invented anyway is
    # dropped here (and named), and the rest still runs.
    known = [o for o in got if isinstance(o, dict) and str(o.get("op") or o.get("type") or "").strip().lower() in spec]
    dropped = [str(o.get("op") or o.get("type") or "?") if isinstance(o, dict) else "?" for o in got
               if not (isinstance(o, dict) and o in known)]
    if not known:
        raise _cant(what, spec, dropped)
    how = "model" + (f"; left out what it can't do: {', '.join(dropped[:4])}" if dropped else "")
    return validate(known, spec), how
