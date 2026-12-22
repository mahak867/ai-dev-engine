"""Plain words -> checked layer operations -> changes to a layered document.

The menu (``SPEC``) is fixed; ``apex.media.plan.validate`` checks every argument's type and range,
and nothing off the menu ever runs. Common phrasings are read by ``parse_rules`` with no model
call; anything else goes to the model through ``apex.media.plan.plan`` and is validated the same
way. Each op adds layers (or a document-wide change) so the stack stays editable.
"""
from __future__ import annotations

import re
from typing import Any

import numpy as np

from apex.media import plan as planmod
from apex.media.layers import adjust, blend, masks, retouch
from apex.media.layers.document import POSITIONS, Document, Layer

ON = ("all", "subject", "background", "shadows", "midtones", "highlights", "skin")
MODES = blend.MODES
MAX_SIDE = 12000
_TARGET: dict[str, tuple] = {"on": (str, False, ON), "color_range": (str, False, None),
                             "opacity": (float, False, 0, 100), "blend": (str, False, MODES)}
_BOX: dict[str, tuple] = {"left": (int, False, 0, MAX_SIDE), "top": (int, False, 0, MAX_SIDE),
                          "right": (int, False, 1, MAX_SIDE), "bottom": (int, False, 1, MAX_SIDE)}


def _adj(**params: tuple) -> dict[str, tuple]:
    return {**params, **_TARGET}


SPEC: planmod.Spec = {
    "cutout": {"method": (str, False, ("auto", "rembg", "grabcut")), **_BOX},
    "background": {"style": (str, True, ("gradient", "solid", "blur", "transparent", "darken", "desaturate")),
                   "color": (str, False, None), "color2": (str, False, None), "angle": (float, False, -360, 360),
                   "shape": (str, False, ("linear", "radial")), "amount": (float, False, 0, 100)},
    "curves": _adj(preset=(str, False, tuple(adjust.CURVE_PRESETS)), points=(str, False, None),
                   channel=(str, False, ("rgb", "red", "green", "blue")),
                   shadows=(float, False, -100, 100), midtones=(float, False, -100, 100),
                   highlights=(float, False, -100, 100), contrast=(float, False, -100, 100)),
    "levels": _adj(black=(int, False, 0, 254), white=(int, False, 1, 255), gamma=(float, False, 0.1, 9.99),
                   out_black=(int, False, 0, 255), out_white=(int, False, 0, 255)),
    "hue_sat": _adj(hue=(float, False, -180, 180), saturation=(float, False, -100, 100),
                    lightness=(float, False, -100, 100)),
    "vibrance": _adj(vibrance=(float, False, -100, 100), saturation=(float, False, -100, 100)),
    "exposure": _adj(stops=(float, False, -5, 5), offset=(float, False, -0.5, 0.5), gamma=(float, False, 0.1, 9.99)),
    "brightness_contrast": _adj(brightness=(float, False, -150, 150), contrast=(float, False, -50, 100)),
    "color_balance": _adj(tone=(str, False, ("shadows", "midtones", "highlights")),
                          cyan_red=(float, False, -100, 100), magenta_green=(float, False, -100, 100),
                          yellow_blue=(float, False, -100, 100), preserve=(bool, False)),
    "photo_filter": _adj(color=(str, False, None), density=(float, False, 1, 100), preserve=(bool, False)),
    "black_white": _adj(),
    "look": _adj(name=(str, True, adjust.LOOKS), amount=(float, False, 0, 100)),
    "lut": _adj(path=(str, True, None), amount=(float, False, 0, 100)),
    "vignette": {"amount": (float, False, 0, 100), "softness": (float, False, 0, 100), "color": (str, False, None)},
    "text": {"text": (str, True, None), "position": (str, False, POSITIONS), "size": (int, False, 6, 2000),
             "color": (str, False, None), "font": (str, False, None), "shadow": (bool, False)},
    "heal": {"x": (int, True, 0, MAX_SIDE), "y": (int, True, 0, MAX_SIDE), "radius": (int, False, 1, 2000)},
    "remove_object": {"left": (int, True, 0, MAX_SIDE), "top": (int, True, 0, MAX_SIDE),
                      "right": (int, True, 1, MAX_SIDE), "bottom": (int, True, 1, MAX_SIDE)},
    "smooth_skin": {"amount": (float, False, 0, 100), "on": (str, False, ON)},
    "dodge": {"amount": (float, False, 0, 100), "on": (str, False, ON), **_BOX},
    "burn": {"amount": (float, False, 0, 100), "on": (str, False, ON), **_BOX},
    "clarity": _adj(amount=(float, False, 0, 100)),
    "relight": {"angle": (float, False, -360, 360), "strength": (float, False, 0, 100),
                "warmth": (float, False, -100, 100), "on": (str, False, ON)},
    "blur": _adj(radius=(float, False, 0.5, 200)),
    "upscale": {"factor": (float, True, 1, 4), "method": (str, False, ("auto", "classical"))},
    "crop": {"aspect": (str, True, None)},
    "resize": {"width": (int, False, 1, MAX_SIDE), "height": (int, False, 1, MAX_SIDE),
               "scale": (float, False, 0.01, 4)},
    "generative_fill": {"prompt": (str, True, None), "left": (int, True, 0, MAX_SIDE), "top": (int, True, 0, MAX_SIDE),
                        "right": (int, True, 1, MAX_SIDE), "bottom": (int, True, 1, MAX_SIDE)},
    "ps_action": {"name": (str, True, None), "set": (str, True, None), "file": (str, False, None)},
    "export": {"format": (str, True, ("psd", "png", "jpg", "webp", "tiff"))},
}
ADJUSTMENTS = ("curves", "levels", "hue_sat", "vibrance", "exposure", "brightness_contrast", "color_balance",
               "photo_filter", "black_white", "look", "lut", "clarity", "blur")
APP_ONLY = ("generative_fill", "ps_action")
DOC_OPS = ("upscale", "crop", "resize")


# ── the rule parser ──────────────────────────────────────────────────────────
_SUBJECT = r"(?:subject|person|people|product|object|model|portrait|him|her|them|it|car|dog|cat|figure|item)"
_COLOURS = r"(?:#[0-9a-f]{6}|[a-z]+(?:\s+[a-z]+)?)"
SOFT = {"soft": ("#efe3f6", "#fdf6ec"), "pastel": ("#e6ecfa", "#fbeff4"), "warm": ("#f3c9a5", "#fff2df"),
        "cool": ("#b8cbe6", "#eef4fb"), "dark": ("#141418", "#3a3a46"), "studio": ("#9a9aa2", "#e7e7ea"),
        "sunset": ("#f6a46b", "#7b5ea7")}
EXTRA_COLOURS = {"peach": "#ffcba4", "lilac": "#c8a2c8", "cream": "#fff7e3", "mint": "#c8f0dc", "sand": "#e8d8b8",
                 "charcoal": "#36454f", "navy": "#1d2a50", "sky blue": "#87ceeb", "off white": "#f7f5f0",
                 "off-white": "#f7f5f0", "dusty pink": "#d8a7b1", "warm grey": "#a69e94"}


def colour_word(word: str) -> str | None:
    w = (word or "").strip().lower()
    if not w:
        return None
    if w in EXTRA_COLOURS:
        return EXTRA_COLOURS[w]
    try:
        from PIL import ImageColor
        ImageColor.getrgb(w.replace(" ", ""))
        return w.replace(" ", "")
    except (ValueError, ImportError):
        return None


def _amount(low: str, default: float, strong: float, gentle: float) -> float:
    m = re.search(r"(\d+(?:\.\d+)?)\s*%", low)
    if m:
        return float(m.group(1))
    if re.search(r"\b(a lot|strong|heavy|much|really|very|dramatic)", low):
        return strong
    if re.search(r"\b(a bit|slight|slightly|subtle|touch|little|gentle|soft)\b", low):
        return gentle
    return default


def _on(low: str) -> dict[str, str]:
    m = re.search(r"\b(?:on|to|in|of|only)\s+the\s+(subject|background|shadows|midtones|highlights|skin)\b", low)
    if m:
        return {"on": m.group(1)}
    m = re.search(r"\bon\s+(?:the\s+)?" + _SUBJECT + r"\b", low)
    return {"on": "subject"} if m else {}


def _colour_range(low: str) -> str | None:
    """"on the reds", "only the blues": the colours an adjustment is limited to (Photoshop's Color Range)."""
    m = re.search(r"\b(?:on|in|to|of|only)\s+(?:the\s+)?(red|orange|yellow|green|blue|cyan|magenta|purple|pink)s\b", low)
    return m.group(1) if m else None


def _numbers(text: str) -> list[int]:
    return [int(float(n)) for n in re.findall(r"-?\d+(?:\.\d+)?", text)]


def _clause(c: str) -> list[dict[str, Any]] | None:
    low = c.lower().strip()
    on = _on(low)
    m = re.search(r"""\b(?:run|play)\b.*?\baction\s+["']([^"']+)["']\s+(?:from|in)\s+(?:the\s+)?(?:set\s+)?["']([^"']+)["']""", c, re.I)
    if m:   # before the looks: an action called 'Vintage' is your action, not APEX's vintage look
        return [{"op": "ps_action", "name": m.group(1), "set": m.group(2)}]
    if re.search(r"\b(?:export|save|write)\b.*\bpsd\b|\bas\s+(?:a\s+)?psd\b|^psd$", low):
        return [{"op": "export", "format": "psd"}]
    m = re.search(r"\b(?:export|save|convert)\b.*?\b(png|jpe?g|webp|tiff?)\b", low)
    if m:
        return [{"op": "export", "format": m.group(1).replace("jpeg", "jpg").replace("tif", "tiff").replace("tifff", "tiff")}]
    if re.search(r"\b(remove|delete|drop|erase)\b.*\bbackground\b|\btransparent background\b", low):
        return [{"op": "cutout"}, {"op": "background", "style": "transparent"}]
    if re.search(r"\b(cut ?out|isolate|extract|select|mask(?: out)?)\b.*\b" + _SUBJECT + r"\b"
                 r"|\bselect subject\b|\bcut ?out\b$", low):
        return [{"op": "cutout"}]
    if "background" in low or re.search(r"\b(?:put|place|set|drop)\b.*\bon\s+(?:a|an)\b", low):
        if re.search(r"\b(blur|bokeh|out of focus|defocus)", low):
            r = _numbers(low)
            return [{"op": "background", "style": "blur", "amount": float(r[0]) if r else 50.0}]
        if re.search(r"\b(darken|darker|dim)\b", low):
            return [{"op": "background", "style": "darken", "amount": _amount(low, 40, 70, 20)}]
        if re.search(r"\b(desaturat|grey|gray|black and white|black-and-white|mono)", low) and "gradient" not in low:
            return [{"op": "background", "style": "desaturate", "amount": _amount(low, 100, 100, 50)}]
        if "gradient" in low:
            op: dict[str, Any] = {"op": "background", "style": "gradient"}
            m = re.search(r"\bfrom\s+(" + _COLOURS + r")\s+to\s+(" + _COLOURS + r")\b", low)
            if m and colour_word(m.group(1)) and colour_word(m.group(2)):
                top, bottom = colour_word(m.group(1)), colour_word(m.group(2))
                op.update(color=bottom, color2=top)
            else:
                mood = next((k for k in SOFT if re.search(rf"\b{k}\b", low)), "soft")
                op.update(color=SOFT[mood][0], color2=SOFT[mood][1])
            if "radial" in low or "spotlight" in low:
                op["shape"] = "radial"
                op["color"], op["color2"] = op["color2"], op["color"]
            return [op]
        words = re.findall(r"\b([a-z]+(?:[ -][a-z]+)?|#[0-9a-f]{6})\s+(?:backdrop|background)\b", low)
        for w in words:
            for cand in (w, w.split()[-1] if " " in w else w):
                col = colour_word(cand)
                if col:
                    return [{"op": "background", "style": "solid", "color": col}]
        m = re.search(r"\bon\s+(?:a|an)\s+(" + _COLOURS + r")\b", low)
        if m and colour_word(m.group(1)):
            return [{"op": "background", "style": "solid", "color": colour_word(m.group(1))}]
    if re.search(r"\bwarm(?:er|th| it up| up|ing| tone| tones)?\b", low) and "gradient" not in low:
        return [{"op": "photo_filter", "color": "warm", "density": _amount(low, 25, 45, 12), **on}]
    if re.search(r"\b(cool(?:er| it down| down| tone| tones)?|colder)\b", low):
        return [{"op": "photo_filter", "color": "cool", "density": _amount(low, 22, 40, 10), **on}]
    if "vignette" in low:
        return [{"op": "vignette", "amount": _amount(low, 35, 65, 20)}]
    m = re.search(r"""\b(?:add|put|write|overlay|caption|title|type)\b.*?["'\u2018\u201c]([^"'\u2019\u201d]+)["'\u2019\u201d](.*)""", c, re.I)
    if m:
        rest = m.group(2).lower()
        pos = next((p for p in sorted(POSITIONS, key=len, reverse=True)
                    if p in rest.replace(" ", "-") or p.replace("-", " ") in rest or
                    (p == "center" and ("middle" in rest or "centre" in rest))), None)
        op = {"op": "text", "text": m.group(1).strip()}
        if pos:
            op["position"] = pos          # none given: APEX places it where it covers the subject least
        cm = re.search(r"\b(?:in\s+)?(white|black|red|green|blue|yellow|orange|purple|pink|gold|gray|grey|"
                       r"#[0-9a-f]{6})\b", rest)
        if cm:
            op["color"] = cm.group(1)
        sz = re.search(r"\b(\d+)\s*(?:px|pt)\b", rest)
        if sz:
            op["size"] = int(sz.group(1))
        return [op]
    if re.search(r"\b(teal.and.orange|teal-orange|orange.and.teal|cinematic|blockbuster)\b", low):
        return [{"op": "look", "name": "teal-orange", **on}]
    if re.search(r"\bbleach(?:.bypass)?\b", low):
        return [{"op": "look", "name": "bleach", **on}]
    if re.search(r"\b(film look|faded film|film fade|vintage|retro|analog|analogue)\b", low):
        return [{"op": "look", "name": "film-fade", **on}]
    m = re.search(r"\b(?:lut|look)\b.*?([^\s'\"]+\.cube)\b", c, re.I)
    if m:
        return [{"op": "lut", "path": m.group(1), **on}]
    if re.search(r"\b(black.and.white|b&w|monochrome|greyscale|grayscale)\b", low):
        return [{"op": "black_white", **on}]
    if re.search(r"\b(smooth|soften|retouch)\w*\b.*\bskin\b|\bskin\b.*\b(smooth|soft)", low):
        return [{"op": "smooth_skin", "amount": _amount(low, 45, 70, 25)}]
    if re.search(r"\bdodge.and.burn\b|\bdodge\s*&\s*burn\b", low):
        return [{"op": "dodge", "amount": _amount(low, 30, 55, 15)}, {"op": "burn", "amount": _amount(low, 30, 55, 15)}]
    if re.search(r"\bdodge\b", low):
        return [{"op": "dodge", "amount": _amount(low, 30, 55, 15), **on}]
    if re.search(r"\bburn\b", low) and "burn in" not in low:
        return [{"op": "burn", "amount": _amount(low, 30, 55, 15), **({"on": "background"} if "edge" in low else on)}]
    if re.search(r"\b(clarity|local contrast|more detail|crisper|crisp|sharpen|sharper|structure)\b", low):
        return [{"op": "clarity", "amount": _amount(low, 40, 70, 20), **on}]
    if re.search(r"\b(relight|light (?:it )?from|rim light|key light)\b", low):
        ang = 0.0 if "right" in low else 180.0 if "left" in low else 90.0 if re.search(r"\b(top|above)\b", low) \
            else 270.0 if re.search(r"\b(below|bottom)\b", low) else 45.0
        return [{"op": "relight", "angle": ang, "strength": _amount(low, 50, 80, 25)}]
    m = re.search(r"\b(?:upscale|enlarge|super.?res)\w*\b(?:\D*(\d(?:\.\d+)?)\s*[x×])?", low) or \
        re.search(r"\b(\d(?:\.\d+)?)\s*[x×]\s*(?:bigger|larger|upscale)", low)
    if m:
        f = float(m.group(1)) if m.group(1) else 2.0
        return [{"op": "upscale", "factor": min(4.0, max(1.0, f))}]
    m = re.search(r"\b(?:remove|erase|delete|get rid of)\b.*?\b(?:at|in|box)\b[^\d]*([\d\s,.x-]+)", low)
    if m and len(_numbers(m.group(1))) >= 4:
        bx = _numbers(m.group(1))[:4]
        return [{"op": "remove_object", "left": bx[0], "top": bx[1], "right": bx[2], "bottom": bx[3]}]
    m = re.search(r"\b(?:heal|spot|blemish|remove (?:the )?(?:spot|blemish|dust))\b.*?\bat\b[^\d]*([\d\s,.-]+)", low)
    if m and len(_numbers(m.group(1))) >= 2:
        n = _numbers(m.group(1))
        op = {"op": "heal", "x": n[0], "y": n[1]}
        rr = re.search(r"\bradius\D*(\d+)", low)
        if rr or len(n) >= 3:
            op["radius"] = int(rr.group(1)) if rr else n[2]
        return [op]
    m = re.search(r"""\b(?:generative fill|generate|gen fill)\b.*?["'\u2018\u201c]([^"'\u2019\u201d]+)["'\u2019\u201d].*?\b(?:at|in|box)\b([\d\s,.-]+)""", c, re.I)
    if m and len(_numbers(m.group(2))) >= 4:
        bx = _numbers(m.group(2))[:4]
        return [{"op": "generative_fill", "prompt": m.group(1), "left": bx[0], "top": bx[1], "right": bx[2],
                 "bottom": bx[3]}]
    m = re.search(r"\bcrop\b.*?(\d+)\s*[:/]\s*(\d+)", low)
    if m:
        return [{"op": "crop", "aspect": f"{m.group(1)}:{m.group(2)}"}]
    if re.search(r"\bcrop\b.*\bsquare\b|\bsquare\b.*\bcrop\b", low):
        return [{"op": "crop", "aspect": "1:1"}]
    m = re.search(r"\b(?:resize|scale|shrink)\b.*?(\d+(?:\.\d+)?)\s*%", low)
    if m:
        return [{"op": "resize", "scale": float(m.group(1)) / 100}]
    m = re.search(r"\b(?:resize|scale|shrink)\b.*?(\d+)\s*(?:px)?\s*(wide|width)", low)
    if m:
        return [{"op": "resize", "width": int(m.group(1))}]
    if re.search(r"\b(lift|brighten|open up|raise)\b.*\bshadows?\b", low):
        return [{"op": "curves", "shadows": _amount(low, 40, 70, 20), "on": "shadows"}]
    if re.search(r"\b(recover|tame|darken|pull down|lower)\b.*\bhighlights?\b", low):
        return [{"op": "curves", "highlights": -_amount(low, 40, 70, 20), "on": "highlights"}]
    if re.search(r"\b(crush|deepen|darken)\b.*\b(blacks?|shadows?)\b", low):
        return [{"op": "curves", "shadows": -_amount(low, 35, 60, 15)}]
    m = re.search(r"\bexposure\b\D*?([+-]?\d+(?:\.\d+)?)", low)
    if m:
        return [{"op": "exposure", "stops": max(-5.0, min(5.0, float(m.group(1)))), **on}]
    if re.search(r"\b(brighter|brighten|lighter|lighten)\b", low):
        return [{"op": "exposure", "stops": round(_amount(low, 40, 80, 20) / 80, 2), **on}]
    if re.search(r"\b(darker|darken|dimmer)\b", low):
        return [{"op": "exposure", "stops": -round(_amount(low, 40, 80, 20) / 80, 2), **on}]
    if re.search(r"\b(s.curve)\b", low):
        return [{"op": "curves", "preset": "s-curve", **on}]
    if re.search(r"\b(matte|faded|fade)\b", low):
        return [{"op": "curves", "preset": "fade", **on}]
    if "contrast" in low:
        if re.search(r"\b(less|lower|reduce|softer|flatter)\b", low):
            return [{"op": "brightness_contrast", "contrast": -_amount(low, 25, 45, 12), **on}]
        return [{"op": "curves", "preset": "strong-s" if re.search(r"\b(a lot|strong|punch)", low) else "s-curve", **on}]
    if re.search(r"\b(desaturat|less saturat|muted|mute the colou?rs|washed)", low):
        return [{"op": "hue_sat", "saturation": -_amount(low, 40, 70, 20), **on}]
    if re.search(r"\b(vibran|saturat|vivid|more colou?r|colou?rful|pop)", low):
        return [{"op": "vibrance", "vibrance": _amount(low, 40, 70, 20), **on}]
    m = re.search(r"\bhue\b\D*?([+-]?\d+)", low)
    if m:
        return [{"op": "hue_sat", "hue": float(m.group(1)), **on}]
    if re.search(r"\blevels?\b", low) and re.search(r"\bauto\b", low):
        return [{"op": "levels", "black": 8, "white": 247}]
    return None


def parse_rules(instruction: str) -> list[dict[str, Any]] | None:
    """Ops for instructions made only of phrases this knows; None if any clause is unknown."""
    ops: list[dict[str, Any]] = []
    # phrases whose "and" is not a new step
    text = re.sub(r"\b(teal|orange|dodge|black|salt)\s+and\s+(orange|teal|burn|white|pepper)\b", r"\1-and-\2",
                  planmod.fix_typos(instruction), flags=re.I)
    # coordinates ("at 188,158" or "box 10,20,200,300") are one thing, not new steps
    text = re.sub(r"(\b(?:at|box|in|around|radius)\s+)(\d+(?:\s*,\s*\d+){1,3})",
                  lambda m: m.group(1) + re.sub(r"\s*,\s*", " ", m.group(2)), text, flags=re.I)
    for c in planmod.split_clauses(text):
        got = _clause(c)
        if got is None:
            return None
        cr = _colour_range(c.lower())
        for o in got:
            if cr and "color_range" in SPEC.get(o["op"], {}):
                o.setdefault("color_range", cr)
        ops += got
    if any(o["op"] == "background" and o["style"] != "darken" for o in ops) and not any(o["op"] == "cutout" for o in ops):
        ops.insert(next(i for i, o in enumerate(ops) if o["op"] == "background"), {"op": "cutout"})
    return ops or None


def plan(instruction: str, model: str | None = None) -> tuple[list[dict[str, Any]], str]:
    return planmod.plan(instruction, SPEC, parse_rules, "a photo with Photoshop-style layers (adjustment layers, "
                        "masks, cut-outs, retouching, text)", model=model,
                        context="Coordinates are pixels from the top-left. Prefer adjustment layers over baked edits.")


def validate(ops: Any) -> list[dict[str, Any]]:
    return planmod.validate(ops, SPEC)


# ── applying ops to a document ───────────────────────────────────────────────
def _below(doc: Document) -> np.ndarray:
    c, _a = doc.render()
    return c


def ensure_subject(doc: Document, notes: list[str], method: str = "auto",
                   rect: tuple[int, int, int, int] | None = None) -> np.ndarray:
    if "subject" not in doc.masks or rect is not None:
        base = doc.find("Background")
        rgb = (base.pixels[..., :3] if base is not None and base.pixels is not None else _below(doc))
        m, how = masks.subject_mask(rgb, notes, method=method, rect=rect)
        doc.masks["subject"] = m
        doc.notes.append(f"subject selection: {how}")
    return doc.masks["subject"]


def target_mask(doc: Document, op: dict[str, Any], notes: list[str], default: str = "all") -> np.ndarray | None:
    on = op.get("on") or default
    m: np.ndarray | None = None
    if on in ("subject", "background", "skin"):
        s = ensure_subject(doc, notes)
        m = s if on == "subject" else (1 - s) if on == "background" else masks.skin(_below(doc)) * np.clip(s * 1.2, 0, 1)
    elif on in ("shadows", "midtones", "highlights"):
        m = masks.luminosity(_below(doc), on)
    if op.get("color_range"):
        cr = masks.colour_range(_below(doc), op["color_range"])
        m = cr if m is None else m * cr
    if all(op.get(k) is not None for k in ("left", "top", "right", "bottom")):
        bx = masks.rect_mask(doc.width, doc.height, (op["left"], op["top"], op["right"], op["bottom"]),
                             feather=max(2.0, min(doc.width, doc.height) / 60))
        m = bx if m is None else m * bx
    return None if m is None else np.clip(m, 0, 1).astype(np.float32)


_ADJ_NAMES = {"curves": "Curves", "levels": "Levels", "hue_sat": "Hue/Saturation", "vibrance": "Vibrance",
              "exposure": "Exposure", "brightness_contrast": "Brightness/Contrast", "color_balance": "Colour Balance",
              "photo_filter": "Photo Filter", "black_white": "Black & White", "lut": "Colour Lookup",
              "clarity": "Clarity", "blur": "Blur", "skin_smooth": "Skin smoothing", "relight": "Relight"}


def _add_adjustment(doc: Document, kind: str, params: dict[str, Any], op: dict[str, Any], notes: list[str],
                    name: str = "", default_on: str = "all", index: int | None = None, note: str = "") -> Layer:
    m = target_mask(doc, op, notes, default_on)
    nice = name or _ADJ_NAMES.get(kind, kind)
    on = op.get("on") or default_on
    if on != "all":
        nice += f" ({on})"
    if op.get("color_range"):
        nice += f" ({op['color_range']} range)"
    layer = Layer(nice, "adjustment", params={"type": kind, **params}, mask=m,
                  opacity=float(op.get("opacity", 100)), blend=op.get("blend") or "normal", note=note)
    return doc.add(layer, index=index, keep_text_on_top=index is None)


def _subject_layer(doc: Document) -> Layer | None:
    return next((x for x in doc.layers if x.params.get("role") == "subject"), None)


def apply_op(doc: Document, op: dict[str, Any], notes: list[str]) -> None:
    """Change ``doc`` by one validated op (adds layers; never edits the Background pixels)."""
    name = op["op"]
    params = {k: v for k, v in op.items() if k not in ("op", "on", "color_range", "opacity", "blend",
                                                        "left", "top", "right", "bottom")}
    doc.history.append(dict(op))
    if name == "cutout":
        rect = tuple(op[k] for k in ("left", "top", "right", "bottom")) if op.get("right") else None
        subj = ensure_subject(doc, notes, op.get("method") or "auto", rect)  # type: ignore[arg-type]
        if _subject_layer(doc) is not None:
            _subject_layer(doc).mask = subj  # type: ignore[union-attr]
            return
        base = doc.find("Background")
        pixels = base.pixels.copy() if base is not None and base.pixels is not None else None
        if pixels is None:
            c, a = doc.render()
            pixels = np.concatenate([c, a[..., None]], -1)
        layer = Layer("Subject", "pixel", pixels=pixels, mask=subj, params={"role": "subject"},
                      note=doc.notes[-1] if doc.notes else "")
        doc.add(layer, index=max(0, doc.index_of("Background")) + 1)
        return
    if name == "background":
        subj_layer = _subject_layer(doc)
        if subj_layer is None:
            apply_op(doc, {"op": "cutout"}, notes)
            doc.history.pop()
            subj_layer = _subject_layer(doc)
        idx = doc.layers.index(subj_layer) if subj_layer is not None else len(doc.layers)
        style = op["style"]
        if style == "transparent":
            bg = doc.find("Background")
            if bg is not None:
                bg.visible = False
            return
        if style in ("gradient", "solid"):
            p = {"type": "solid" if style == "solid" else op.get("shape") or "linear",
                 "color": op.get("color") or ("white" if style == "solid" else SOFT["soft"][0]),
                 "color2": op.get("color2") or SOFT["soft"][1], "angle": op.get("angle", 90)}
            label = "Backdrop gradient" if style == "gradient" else "Backdrop colour"
            doc.add(Layer(label, "fill", params=p), index=idx)
            return
        amt = float(op.get("amount", 50))
        if style == "blur":
            r = max(1.0, amt / 100 * min(doc.width, doc.height) / 25)
            doc.add(Layer("Background blur", "adjustment", params={"type": "blur", "radius": round(r, 1)}), index=idx)
        elif style == "darken":
            doc.add(Layer("Background darker", "adjustment",
                          params={"type": "exposure", "stops": -round(amt / 50, 2)}), index=idx)
        else:
            doc.add(Layer("Background grey", "adjustment", params={"type": "hue_sat", "saturation": -amt}), index=idx)
        return
    if name in ("curves", "levels", "hue_sat", "vibrance", "exposure", "brightness_contrast", "color_balance",
                "photo_filter", "black_white", "clarity", "blur"):
        _add_adjustment(doc, name, params, op, notes)
        return
    if name == "look":
        _add_adjustment(doc, "lut", {"look": op["name"], "amount": op.get("amount", 100)}, op, notes,
                        name=f"Look: {op['name']}")
        return
    if name == "lut":
        from apex.specialists.common import check_input
        path = check_input(op["path"])
        if path.suffix.lower() != ".cube":
            raise planmod.PlanError("a LUT is a .cube file")
        adjust.read_cube(path)  # refuse a broken file now, not at render time
        _add_adjustment(doc, "lut", {"path": str(path), "amount": op.get("amount", 100)}, op, notes,
                        name=f"Look: {path.stem}")
        return
    if name == "vignette":
        soft = float(op.get("softness", 60)) / 100
        m = masks.radial(doc.width, doc.height, inner=0.75 - 0.35 * soft, softness=0.25 + 0.6 * soft)
        doc.add(Layer("Vignette", "fill", params={"type": "solid", "color": op.get("color") or "black"},
                      mask=m, opacity=float(op.get("amount", 45))), keep_text_on_top=True)
        return
    if name == "text":
        p = {k: op[k] for k in ("text", "position", "size", "color", "font", "shadow") if k in op}
        if "position" not in p:
            p["position"] = place_text(doc, p, notes)
        p.setdefault("size", max(12, doc.height // (8 if p["position"] in ("top", "center", "bottom") else 12)))
        doc.add(Layer(f"Text: {op['text'][:30]}", "text", params=p))
        return
    if name in ("heal", "remove_object"):
        if name == "heal":
            r = int(op.get("radius") or max(6, min(doc.width, doc.height) // 40))
            area = masks.circle_mask(doc.width, doc.height, op["x"], op["y"], r)
            label = f"Heal at {op['x']},{op['y']}"
            geo: dict[str, Any] = {"shape": "circle", "box": [op["x"] - r, op["y"] - r, op["x"] + r, op["y"] + r]}
        else:
            if op["right"] <= op["left"] or op["bottom"] <= op["top"]:
                raise planmod.PlanError("the box to remove is empty")
            area = masks.rect_mask(doc.width, doc.height, (op["left"], op["top"], op["right"], op["bottom"]))
            label = "Object removed"
            geo = {"shape": "rect", "box": [op["left"], op["top"], op["right"], op["bottom"]]}
        c, _a = doc.render()
        healed, how = retouch.inpaint(c, area, notes)
        grow = adjust.gaussian(area, max(1.5, min(doc.width, doc.height) / 300))
        mask = np.clip(grow * 2.5, 0, 1)
        pixels = np.concatenate([healed, np.ones((doc.height, doc.width, 1), np.float32)], -1)
        doc.add(Layer(label, "pixel", pixels=pixels, mask=mask, note=how, params={"role": "retouch", **geo}),
                keep_text_on_top=True)
        notes.append(f"{label.lower()}: {how}")
        return
    if name == "smooth_skin":
        _add_adjustment(doc, "skin_smooth", {"amount": op.get("amount", 45)}, op, notes, default_on="skin",
                        name="Skin smoothing", note="frequency separation")
        return
    if name in ("dodge", "burn"):
        stops = float(op.get("amount", 30)) / 100 * (1.0 if name == "dodge" else -1.0)
        default_on = "subject" if name == "dodge" else "background"
        _add_adjustment(doc, "exposure", {"stops": round(stops, 3)}, op, notes, default_on=default_on,
                        name="Dodge" if name == "dodge" else "Burn")
        return
    if name == "relight":
        ensure_subject(doc, notes)
        _add_adjustment(doc, "relight", {k: op[k] for k in ("angle", "strength", "warmth") if k in op}, op, notes,
                        name="Relight", note="classical relight (light map + rim), not AI")
        notes.append("relight is classical (a light map in soft light plus a rim light), not an AI relight")
        return
    if name in DOC_OPS:
        _doc_op(doc, op, notes)
        return
    if name == "generative_fill":
        doc.add(Layer(f"Generative Fill: {op['prompt'][:30]}", "app",
                      params={"app": "photoshop", **params, "box": [op["left"], op["top"], op["right"], op["bottom"]]},
                      note="runs only in Photoshop, after your yes; it spends your Adobe generative credits"),
                keep_text_on_top=True)
        notes.append("Generative Fill is a Photoshop step: APEX shows it in the layers and the Photoshop script runs "
                     "it only after your yes (it spends your Adobe generative credits)")
        return
    if name == "ps_action":
        doc.add(Layer(f"Action: {op['name']}", "app", params={"app": "photoshop", **params},
                      note="runs in Photoshop only"), keep_text_on_top=True)
        return
    if name == "export":
        return
    raise planmod.PlanError(f"unknown op {name}")


def place_text(doc: Document, p: dict[str, Any], notes: list[str]) -> str:
    """The position where the words cover the subject (or the busiest detail) least."""
    from apex.media.layers.document import Layer as L
    from apex.media.layers.document import text_rgba
    guard = doc.masks.get("subject")
    if guard is None:
        lv = adjust.luminance(_below(doc))
        guard = np.abs(lv - adjust.gaussian(lv, 3)) * 8
    best, cost = "top", float("inf")
    for i, pos in enumerate(("top", "bottom", "top-left", "top-right", "bottom-left", "bottom-right", "center")):
        size = max(12, doc.height // (8 if pos in ("top", "center", "bottom") else 12))
        cover = text_rgba(L("t", "text", params={**p, "position": pos, "size": p.get("size", size),
                                                  "shadow": False}), doc.width, doc.height)[..., 3]
        c = float((cover * guard).sum() / max(1.0, cover.sum())) + i * 0.01   # ties: the usual title spots
        if c < cost:
            best, cost = pos, c
    return best


def _doc_op(doc: Document, op: dict[str, Any], notes: list[str]) -> None:
    from PIL import Image

    def resample(size: tuple[int, int]):
        def fn(arr: np.ndarray) -> np.ndarray:
            chans = [np.asarray(Image.fromarray(arr[..., k].astype(np.float32), "F").resize(size, Image.Resampling.LANCZOS))
                     for k in range(arr.shape[-1])]
            return np.clip(np.stack(chans, -1), 0, 1).astype(np.float32)
        return fn
    name = op["op"]
    if name == "crop":
        from apex.media.photo import _aspect_box
        lft, t, r, b = _aspect_box(doc.width, doc.height, op["aspect"])
        doc.transform(lambda arr: arr[t:b, lft:r].copy(), (r - lft, b - t))
        return
    if name == "resize":
        w, h = doc.width, doc.height
        if op.get("scale"):
            size = (max(1, round(w * op["scale"])), max(1, round(h * op["scale"])))
        elif op.get("width"):
            size = (op["width"], max(1, round(h * op["width"] / w)))
        elif op.get("height"):
            size = (max(1, round(w * op["height"] / h)), op["height"])
        else:
            raise planmod.PlanError("resize needs width, height or scale")
        doc.transform(resample(size), size, text_scale=size[0] / w)
        return
    # upscale: the photo layers through Real-ESRGAN when set up, masks and the rest by Lanczos
    f = float(op["factor"])
    size = (round(doc.width * f), round(doc.height * f))
    if max(size) > MAX_SIDE:
        raise planmod.PlanError(f"{size[0]}x{size[1]} is bigger than APEX's {MAX_SIDE}px limit")
    hows = set()
    for x in doc.walk():
        if x.pixels is not None:
            x.pixels, how = retouch.upscale(x.pixels, f, notes, allow_ai=op.get("method") != "classical")
            x.pixels = x.pixels[: size[1], : size[0]]
            if x.pixels.shape[:2] != (size[1], size[0]):
                x.pixels = resample(size)(x.pixels)
            hows.add(how)
    fn = resample(size)
    for x in doc.walk():
        if x.mask is not None:
            x.mask = fn(x.mask[..., None])[..., 0]
        if x.kind == "text" and x.params.get("size"):
            x.params["size"] = int(round(x.params["size"] * f))
    doc.masks = {k: fn(m[..., None])[..., 0] for k, m in doc.masks.items()}
    doc.width, doc.height = size
    notes.append("upscaled " + " / ".join(sorted(hows)))


def apply_ops(doc: Document, ops: list[dict[str, Any]], notes: list[str]) -> Document:
    for op in ops:
        apply_op(doc, op, notes)
    return doc
