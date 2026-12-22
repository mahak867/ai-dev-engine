"""Translation with APEX's own model cascade (the local model offline, Groq/Qwen free tiers online).

A glossary pins how names and terms are translated (``term = translation`` lines or a JSON
object); after translating, APEX checks each pinned term made it into the result and reports any
that didn't. Subtitle files (SRT/VTT) keep their timing: only the spoken lines are translated.
Long text goes in paragraph-sized pieces so a small local model's window is never overrun.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from apex.ai import jsonout
from apex.specialists.common import check_input, llm_text, note_new_files, output_dir, unique_path

CHUNK_CHARS = 2500


def load_glossary(spec: str | None) -> dict[str, str]:
    """A glossary from a file (JSON or ``a = b`` lines) or inline ``a=b; c=d``."""
    if not spec:
        return {}
    p = Path(spec).expanduser()
    text = check_input(p).read_text(encoding="utf-8") if p.is_file() else spec
    text = text.strip()
    if text.startswith("{"):
        data = json.loads(text)
        return {str(k): str(v) for k, v in data.items()}
    out: dict[str, str] = {}
    for line in re.split(r"[\n;]", text):
        if "=" in line:
            k, v = line.split("=", 1)
            if k.strip() and v.strip():
                out[k.strip()] = v.strip()
    return out


def _chunks(text: str) -> list[str]:
    paras, out, cur = text.split("\n\n"), [], ""
    for p in paras:
        if cur and len(cur) + len(p) + 2 > CHUNK_CHARS:
            out.append(cur)
            cur = p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        out.append(cur)
    return out


def _system(target: str, glossary: dict[str, str], source: str | None) -> str:
    g = "".join(f"\n- {k} -> {v}" for k, v in glossary.items())
    return (f"You are a professional translator. Translate {'from ' + source + ' ' if source else ''}into {target}. "
            "Keep the meaning, tone, line breaks, Markdown, numbers, URLs and code exactly. "
            "Answer with the translation only, no notes."
            + (f"\nAlways translate these terms exactly like this:{g}" if g else ""))


def translate_text(text: str, target: str, glossary: dict[str, str] | None = None, source: str | None = None,
                   model: str | None = None) -> dict[str, Any]:
    glossary = glossary or {}
    if not text.strip():
        raise ValueError("nothing to translate")
    parts = [llm_text(_system(target, glossary, source), c, model=model, max_tokens=4096).strip()
             for c in _chunks(text)]
    out = "\n\n".join(re.sub(r"^```\w*\n|\n```$", "", p) for p in parts)
    missed = [f"{k} -> {v}" for k, v in glossary.items()
              if k.lower() in text.lower() and v.lower() not in out.lower()]
    return {"text": out, "glossary_missed": missed}


def translate_subtitles(text: str, target: str, glossary: dict[str, str] | None = None,
                        source: str | None = None, model: str | None = None, vtt: bool = False) -> dict[str, Any]:
    from apex.specialists.captions import parse_subtitles, to_srt, to_vtt
    segs = parse_subtitles(text)
    if not segs:
        raise ValueError("no subtitle cues found")
    glossary = glossary or {}
    sys_prompt = _system(target, glossary, source) + (
        '\nYou get a JSON object {"lines": [...]}. Answer with {"lines": [...]} holding the same number '
        "of lines, each translated, in order.")
    done: list[str] = []
    for i in range(0, len(segs), 40):
        batch = [s["text"] for s in segs[i:i + 40]]
        raw = llm_text(sys_prompt, json.dumps({"lines": batch}, ensure_ascii=False), model=model)
        lines = jsonout.parse_object(raw, want=("lines",)).get("lines")
        if not isinstance(lines, list) or len(lines) != len(batch):
            raise ValueError("the model returned a different number of subtitle lines; try again or a bigger model")
        done += [str(x) for x in lines]
    out_segs = [{**s, "text": t} for s, t in zip(segs, done, strict=True)]
    joined = " ".join(done).lower()
    missed = [f"{k} -> {v}" for k, v in glossary.items() if k.lower() in text.lower() and v.lower() not in joined]
    return {"text": to_vtt(out_segs) if vtt else to_srt(out_segs), "glossary_missed": missed}


def translate(target: str, text: str | None = None, file: str | None = None, glossary: str | dict | None = None,
              source: str | None = None, out: str | None = None, model: str | None = None) -> dict[str, Any]:
    """Translate text, or a file into ``<name>.<lang>.<ext>`` in the output folder."""
    gl = glossary if isinstance(glossary, dict) else load_glossary(glossary)
    if file:
        p = check_input(file)
        body = p.read_text(encoding="utf-8")
        ext = p.suffix.lower()
        res = (translate_subtitles(body, target, gl, source, model, vtt=ext == ".vtt") if ext in (".srt", ".vtt")
               else translate_text(body, target, gl, source, model))
        folder = output_dir(out, near=p)
        lang = re.sub(r"[^\w-]", "", target.lower())[:12] or "translated"
        dest = unique_path(folder, f"{p.stem}.{lang}", ext or ".txt")
        note_new_files(folder, [dest], f"translate {p.name} to {target}")
        dest.write_text(res["text"], encoding="utf-8")
        res["file"] = str(dest)
        return res
    if text is None:
        raise ValueError("give text or a file to translate")
    return translate_text(text, target, gl, source, model)
