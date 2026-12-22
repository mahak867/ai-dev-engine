"""Talk to APEX from anywhere on the laptop: hold a hotkey, speak, let go, hear the answer.

``apex voice listen`` runs a small loop in the terminal (and shows a dot on the APEX tray icon
when it can):

1. Hold the hotkey (Ctrl+Alt+V unless you pick another with ``--hotkey`` or
   ``APEX_VOICE_HOTKEY``) and talk. The default microphone records while the keys are down.
2. On release, ``apex.voice`` turns the speech into text: Groq Whisper online, the whisper.cpp
   server on this laptop offline. In offline mode the audio never leaves the laptop.
3. The text goes to the same chat the desk's bar uses (``apex.desk.chat.Chat``), so APEX
   remembers the conversation. Voice only asks and answers: it never runs jobs, sends or deletes.
4. The answer is printed and spoken with Kokoro (the local Kokoro-FastAPI server APEX's Narrator
   uses), or the system's own voice when Kokoro isn't running. Press the hotkey again to cut it off.

An optional wake word ("hey apex", off by default, ``--wake``) listens without the hotkey. With an
openWakeWord model trained on your phrase (``--wake-model`` or ``APEX_WAKE_MODEL``; needs
``pip install openwakeword``) it runs fully on the laptop. Without one, a loudness gate picks out
short bursts of speech and the local whisper server checks them for the phrase; those clips go
online only if you allow it with ``--wake-cloud``.

Needs ``sounddevice`` (the microphone) and ``pynput`` (the global hotkey); both are imported only
when the loop starts and a missing one gives a clear line, never a traceback.
"""
from __future__ import annotations

import argparse
import difflib
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from apex import voice

DEFAULT_HOTKEY = "ctrl+alt+v"  # Ctrl+Alt+Space belongs to the quick bar
DEFAULT_WAKE_PHRASE = "hey apex"
RATE = 16000
BLOCK_MS = 30
MIN_SPEECH_S = 0.3              # shorter than this is a slipped finger, not a question
MAX_RECORD_S = 60.0             # push-to-talk stops listening after this long
MAX_COMMAND_S = 15.0            # after the wake word, wait this long at most for the question
SPEAK_LIMIT = 800               # characters read aloud; the full answer is printed

_ALIASES = {
    "control": "ctrl", "ctl": "ctrl", "option": "alt", "opt": "alt", "altgr": "alt",
    "win": "cmd", "windows": "cmd", "super": "cmd", "meta": "cmd", "command": "cmd",
    "return": "enter", "escape": "esc", "spacebar": "space", "del": "delete", "pgup": "page_up",
    "pgdn": "page_down", "caps": "caps_lock",
}
_SPECIAL = {
    "ctrl", "alt", "shift", "cmd", "space", "enter", "tab", "esc", "backspace", "delete", "insert",
    "home", "end", "page_up", "page_down", "up", "down", "left", "right", "caps_lock", "pause",
    "scroll_lock", "print_screen", "menu", *(f"f{i}" for i in range(1, 25)),
}
_MODIFIERS = {"ctrl", "alt", "shift", "cmd"}


class VoiceLiveError(RuntimeError):
    """Something the voice loop needs is missing; the message says what to install or start."""


# ── the hotkey ────────────────────────────────────────────────────────────────
def parse_hotkey(combo: str) -> tuple[str, ...]:
    """"Ctrl+Alt+Space" -> ("ctrl", "alt", "space"). Names are case-blind; common aliases work."""
    parts = [p.strip().lower() for p in re.split(r"[+\s]+", combo or "") if p.strip()]
    if not parts:
        raise ValueError("the hotkey is empty; use something like ctrl+alt+space")
    if len(parts) > 4:
        raise ValueError("a hotkey has at most four keys")
    names = []
    for p in parts:
        p = p.strip("<>")
        p = _ALIASES.get(p, p)
        if len(p) != 1 and p not in _SPECIAL:
            raise ValueError(f"unknown key {p!r} in the hotkey {combo!r}")
        if p in names:
            raise ValueError(f"{p!r} appears twice in the hotkey")
        names.append(p)
    if all(n in _MODIFIERS for n in names):
        raise ValueError("a hotkey needs one key that isn't Ctrl, Alt, Shift or Win")
    return tuple(names)


class Combo:
    """Push-to-talk state: "down" once every key of the combo is held, "up" when one is let go."""

    def __init__(self, keys: tuple[str, ...]) -> None:
        self.keys = frozenset(keys)
        self.held: set[str] = set()
        self.active = False

    def press(self, name: str | None) -> str | None:
        if not name:
            return None
        self.held.add(name)
        if not self.active and self.keys <= self.held:
            self.active = True
            return "down"
        return None

    def release(self, name: str | None) -> str | None:
        if not name:
            return None
        self.held.discard(name)
        if self.active and name in self.keys:
            self.active = False
            return "up"
        return None


def key_name(key: Any) -> str | None:
    """A pynput key as one of our names: Key.ctrl_l -> "ctrl", KeyCode('a') -> "a"."""
    name = getattr(key, "name", None)
    if isinstance(name, str):                  # a special key (pynput.keyboard.Key member)
        base = name.lower()
        for mod in ("ctrl", "alt", "shift", "cmd"):
            if base == mod or base.startswith(mod + "_"):
                return mod
        return _ALIASES.get(base, base)
    char = getattr(key, "char", None)
    if isinstance(char, str) and len(char) == 1 and char.isprintable():
        return char.lower()
    vk = getattr(key, "vk", None)              # with Ctrl held, Windows sends a control character
    if isinstance(vk, int) and (48 <= vk <= 57 or 65 <= vk <= 90):
        return chr(vk).lower()
    return None


class Hotkey:
    """A global push-to-talk hotkey through pynput (works while any app has the focus)."""

    def __init__(self, combo: str, on_down: Callable[[], object], on_up: Callable[[], object],
                 keyboard: Any = None) -> None:
        self.combo = Combo(parse_hotkey(combo))
        self.on_down, self.on_up = on_down, on_up
        self._kb = keyboard
        self._listener: Any = None

    def _press(self, key: Any) -> None:
        if self.combo.press(key_name(key)) == "down":
            self.on_down()

    def _release(self, key: Any) -> None:
        if self.combo.release(key_name(key)) == "up":
            self.on_up()

    def start(self) -> None:
        kb = self._kb
        if kb is None:
            try:
                from pynput import keyboard as kb  # type: ignore[no-redef]
            except Exception as e:  # noqa: BLE001 - ImportError, or no display on Linux
                raise VoiceLiveError("the global hotkey needs pynput: pip install pynput "
                                     f"({str(e).splitlines()[0][:80] if str(e) else type(e).__name__})") from e
        self._listener = kb.Listener(on_press=self._press, on_release=self._release)
        self._listener.start()

    def stop(self) -> None:
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:  # noqa: BLE001 - stopping never fails loudly
                pass
            self._listener = None


# ── the microphone ────────────────────────────────────────────────────────────
class Mic:
    """The default microphone as 16 kHz mono 16-bit chunks, handed to ``on_frame`` as they come."""

    def __init__(self, rate: int = RATE, block_ms: int = BLOCK_MS, sd: Any = None) -> None:
        self.rate, self.block = rate, rate * block_ms // 1000
        self._sd = sd
        self._stream: Any = None

    def _module(self) -> Any:
        if self._sd is not None:
            return self._sd
        try:
            import sounddevice as sd  # type: ignore[import-not-found]
        except Exception as e:  # noqa: BLE001 - ImportError or no PortAudio library
            raise VoiceLiveError("the microphone needs sounddevice: pip install sounddevice "
                                 "(it comes with APEX's live extra)") from e
        self._sd = sd
        return sd

    @property
    def is_open(self) -> bool:
        return self._stream is not None

    def open(self, on_frame: Callable[[bytes], object]) -> None:
        if self._stream is not None:
            return
        sd = self._module()

        def callback(indata: Any, frames: int, t: Any, status: Any) -> None:
            on_frame(bytes(indata))

        try:
            stream = sd.RawInputStream(samplerate=self.rate, channels=1, dtype="int16",
                                       blocksize=self.block, callback=callback)
            stream.start()
        except Exception as e:  # noqa: BLE001 - no microphone, or it's busy
            raise VoiceLiveError(f"couldn't open the microphone: {str(e)[:120]}") from e
        self._stream = stream

    def close(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:  # noqa: BLE001
                pass


# ── the wake word ─────────────────────────────────────────────────────────────
@dataclass
class WakeHit:
    rest: str = ""              # anything said after the phrase ("hey apex, what time is it")


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


_SOUNDS = (("ph", "f"), ("ck", "k"), ("x", "ks"), ("q", "k"), ("c", "k"), ("z", "s"),
           ("ey", "A"), ("ay", "A"), ("ei", "A"), ("ai", "A"))


def _sound(word: str) -> str:
    """A rough sound-alike key, so "apecs", "apex" and "hay"/"hey" compare equal."""
    w = word.lower().replace("'", "")
    for a, b in _SOUNDS:
        w = w.replace(a, b)
    return re.sub(r"(.)\1+", r"\1", w)


def _same_word(a: str, b: str, cutoff: float) -> bool:
    return difflib.SequenceMatcher(None, _sound(a), _sound(b)).ratio() >= cutoff


def match_phrase(text: str, phrase: str = DEFAULT_WAKE_PHRASE, cutoff: float = 0.75) -> WakeHit | None:
    """Did ``text`` start with the wake phrase (allowing Whisper's spellings like "hey, Apex!" or
    "hay apecs")? Every word has to sound alike. Returns what came after it, or None."""
    want = _words(phrase)
    tokens = [t for t in re.split(r"[\s,.!?;:]+", text.strip()) if t]
    got = [re.sub(r"[^a-z0-9']", "", t.lower()) for t in tokens]
    n = len(want)
    if not want or len(got) < n:
        return None
    for start in range(min(3, len(got) - n + 1)):            # a stray "um" or "okay" first is fine
        if all(_same_word(g, w, cutoff) for g, w in zip(got[start:start + n], want, strict=True)):
            return WakeHit(" ".join(tokens[start + n:]).strip(" ,.!?"))
    return None


class EnergyWake:
    """No model needed: a loudness gate (``voice.EnergyVAD``) finds short bursts of speech, and
    ``stt`` (a WAV -> text function, local whisper by default) checks each for the phrase."""

    def __init__(self, stt: Callable[[bytes], str], phrase: str = DEFAULT_WAKE_PHRASE, rate: int = RATE,
                 vad: Any = None, max_s: float = 4.0) -> None:
        self.stt, self.phrase, self.rate = stt, phrase, rate
        self.vad = vad or voice.EnergyVAD(rate)
        self.max_bytes = int(max_s * rate) * 2
        self._buf = bytearray()
        self._pre: list[bytes] = []            # a little audio from just before speech started

    def reset(self) -> None:
        self._buf.clear()
        self._pre.clear()

    def feed(self, pcm: bytes) -> WakeHit | None:
        event = self.vad.feed(pcm)
        talking = getattr(self.vad, "talking", False)
        if event == "start":
            self._buf = bytearray(b"".join(self._pre))
        if talking or event in ("start", "end"):
            self._buf += pcm
        else:
            self._pre = (self._pre + [pcm])[-10:]
        if talking and len(self._buf) > self.max_bytes:     # too long to be a wake word: drop it
            self._buf.clear()
            return None
        if event != "end" or not self._buf:
            return None
        clip, self._buf = bytes(self._buf), bytearray()
        try:
            text = self.stt(voice.pcm_to_wav(clip, self.rate))
        except Exception:  # noqa: BLE001 - a failed check is just "not the wake word"
            return None
        return match_phrase(text, self.phrase)


class OpenWakeWord:  # pragma: no cover - needs the optional openwakeword package and a model file
    """openWakeWord (Apache-2.0) with a model trained on your phrase: runs on the CPU, nothing
    leaves the laptop. Train one with openWakeWord's notebook and pass its .onnx or .tflite file."""

    CHUNK = 1280 * 2                            # the model's 80 ms window at 16 kHz, in bytes

    def __init__(self, model_path: str, threshold: float = 0.5) -> None:
        import numpy as np
        from openwakeword.model import Model  # type: ignore[import-not-found]
        framework = "tflite" if model_path.endswith(".tflite") else "onnx"
        self.np, self.model = np, Model(wakeword_models=[model_path], inference_framework=framework)
        self.threshold = threshold
        self._buf = b""

    def reset(self) -> None:
        self._buf = b""
        try:
            self.model.reset()
        except Exception:  # noqa: BLE001
            pass

    def feed(self, pcm: bytes) -> WakeHit | None:
        self._buf += pcm
        hit = None
        while len(self._buf) >= self.CHUNK:
            chunk, self._buf = self._buf[:self.CHUNK], self._buf[self.CHUNK:]
            scores = self.model.predict(self.np.frombuffer(chunk, dtype=self.np.int16))
            if scores and max(scores.values()) >= self.threshold:
                hit = WakeHit("")
        if hit:
            self.reset()
        return hit


def make_wake(phrase: str = DEFAULT_WAKE_PHRASE, model: str | None = None, cloud: bool = False,
              language: str | None = None) -> tuple[Any, str]:
    """The wake detector and a line saying which one: openWakeWord when given a model, else the
    loudness gate checked by the local whisper server (or any engine with ``cloud``)."""
    model = model or os.getenv("APEX_WAKE_MODEL") or None
    if model:
        if not Path(model).is_file():
            raise VoiceLiveError(f"no openWakeWord model at {model}")
        try:
            return OpenWakeWord(model), f"openWakeWord ({Path(model).name}, on this laptop)"
        except ImportError as e:
            raise VoiceLiveError("the wake word model needs openWakeWord: pip install openwakeword") from e

    def stt(wav: bytes) -> str:
        fn = voice.transcribe if cloud else voice.transcribe_local
        return str(fn(wav, language)["text"])

    if not cloud and not voice.local_available():
        raise VoiceLiveError("the wake word needs the local speech model so your audio stays on the laptop: "
                             "start APEX from the USB stick or set APEX_WHISPER_URL, pass --wake-model with an "
                             "openWakeWord model, or allow online checks with --wake-cloud")
    where = "speech engines incl. online" if cloud else "the local speech model"
    return EnergyWake(stt, phrase), f"loudness gate + {where} listening for {phrase!r}"


# ── asking APEX ───────────────────────────────────────────────────────────────
class Asker:
    """Sends what was said to the desk's chat (same model, same memory of the conversation) and
    waits for the whole answer. MCP tools are left out: voice only asks and answers."""

    def __init__(self, model: str = "auto", chat: Any = None, env: Callable[[], dict[str, str]] | None = None,
                 timeout: float = 300.0) -> None:
        if chat is None:
            from apex.desk.chat import Chat
            chat = Chat(model)
        self.chat = chat
        self.env = env or _desk_env()
        self.timeout = timeout

    def ask(self, text: str, on_token: Callable[[str], object] | None = None) -> str:
        while not self.chat.out.empty():        # what's left of a question that timed out
            self.chat.out.get_nowait()
        self.chat.send(text, self.env())
        reply = ""
        deadline = time.monotonic() + self.timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                self.chat.stop()
                raise VoiceLiveError("APEX took too long to answer")
            try:
                piece = self.chat.out.get(timeout=min(left, 1.0))
            except queue.Empty:
                continue
            if piece.kind == "token":
                reply += piece.text
                if on_token:
                    on_token(piece.text)
            elif piece.kind == "error":
                error = piece.text
                self._drain()
                raise VoiceLiveError(error or "the model failed")
            elif piece.kind == "done":
                return (piece.text or reply).strip()

    def _drain(self) -> None:
        """Wait for the chat's closing "done" so the next question finds it free."""
        try:
            while self.chat.out.get(timeout=5).kind != "done":
                pass
        except queue.Empty:
            pass

    def stop(self) -> None:
        self.chat.stop()


def _desk_env() -> Callable[[], dict[str, str]]:
    """The bar's Online / Offline / Auto choice, with the internet checked at most every 30 s."""
    cache: dict[str, Any] = {"at": -1e9, "state": "online"}

    def env() -> dict[str, str]:
        from apex.desk import net, prefs
        p = prefs.load()
        if p.get("mode", "auto") == "auto" and time.monotonic() - cache["at"] > 30:
            cache["state"] = "online" if net.probe(timeout=2.0) is not None else "offline"
            cache["at"] = time.monotonic()
        return prefs.job_env(p, str(cache["state"]))
    return env


# ── speaking ──────────────────────────────────────────────────────────────────
def speakable(text: str, limit: int = SPEAK_LIMIT) -> str:
    """An answer as something worth hearing: code blocks and Markdown left out, cut at a sentence."""
    text = re.sub(r"```.*?(```|$)", " (the code is on screen) ", text, flags=re.S)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)          # [label](link) -> label
    text = re.sub(r"https?://\S+", "a link", text)
    text = re.sub(r"[`*_#>|~]+", " ", text)
    text = re.sub(r"^\s*[-+]\s+", "", text, flags=re.M)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    return (cut[:end + 1] if end > limit // 3 else cut.rsplit(" ", 1)[0] + "...") + " The rest is on screen."


def kokoro_available(timeout: float = 0.5) -> bool:
    """Is Kokoro-FastAPI answering (``APEX_KOKORO_URL``, default http://127.0.0.1:8880)?"""
    import requests
    base = (os.getenv("APEX_KOKORO_URL") or "http://127.0.0.1:8880").rstrip("/")
    try:
        return requests.get(base + "/v1/models", timeout=timeout).status_code < 500
    except requests.RequestException:
        return False


class Speaker:
    """Reads answers aloud: Kokoro (local) first, then the system voice (pyttsx3, Windows' own
    speech, macOS ``say`` or espeak). ``stop`` cuts it off when you press the hotkey again."""

    def __init__(self, enabled: bool = True, kokoro: Callable[[], bool] = kokoro_available,
                 popen: Callable[..., Any] = subprocess.Popen) -> None:
        self.enabled = enabled
        self._kokoro_up = kokoro
        self._popen = popen
        self._proc: Any = None
        self._stopped = threading.Event()

    def engine(self) -> str:
        if not self.enabled:
            return "off"
        if self._kokoro_up():
            return "kokoro"
        return "system" if self._system_command() or _has_pyttsx3() else "none"

    def speak(self, text: str) -> str:
        """Say ``text``; returns which engine spoke ("kokoro", "system", "off" or "none")."""
        if not self.enabled:
            return "off"
        said = speakable(text)
        if not said:
            return "none"
        self._stopped.clear()
        if self._kokoro_up():
            try:
                self._kokoro(said)
                return "kokoro"
            except Exception:  # noqa: BLE001 - Kokoro hiccup: the system voice still answers
                if self._stopped.is_set():
                    return "kokoro"
        return self._system(said)

    def stop(self) -> None:
        self._stopped.set()
        proc = self._proc
        if proc is not None:
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                pass
        try:
            import sounddevice as sd  # type: ignore[import-not-found]
            sd.stop()
        except Exception:  # noqa: BLE001 - nothing playing, or not installed
            pass

    def _kokoro(self, text: str) -> None:
        from apex.specialists import generate
        with tempfile.TemporaryDirectory(prefix="apex-voice-") as tmp:
            dest = generate.tts_kokoro(text, Path(tmp) / "reply.wav")
            self.play(dest)

    def play(self, path: Path) -> None:
        """Play a WAV file and wait until it ends (or ``stop``)."""
        if self._stopped.is_set():
            return
        try:
            import sounddevice as sd  # type: ignore[import-not-found]
            with wave.open(str(path), "rb") as w:
                rate, frames = w.getframerate(), w.readframes(w.getnframes())
                channels, width = w.getnchannels(), w.getsampwidth()
            if width == 2:
                with sd.RawOutputStream(samplerate=rate, channels=channels, dtype="int16") as out:
                    step = rate * channels * 2 // 10                    # 100 ms at a time, so stop is quick
                    for i in range(0, len(frames), step):
                        if self._stopped.is_set():
                            break
                        out.write(frames[i:i + step])
                return
        except ImportError:
            pass
        if sys.platform == "win32":
            import winsound
            winsound.PlaySound(str(path), winsound.SND_FILENAME)
            return
        player = next((p for p in ("afplay", "paplay", "aplay") if shutil.which(p)), None)
        if not player:
            raise VoiceLiveError("nothing to play audio with: pip install sounddevice")
        self._run([player, str(path)])

    def _system_command(self) -> list[str] | None:
        if sys.platform == "win32":
            ps = shutil.which("powershell") or shutil.which("pwsh")
            if ps:
                return [ps, "-NoProfile", "-NonInteractive", "-Command",
                        "Add-Type -AssemblyName System.Speech; "
                        "(New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak([Console]::In.ReadToEnd())"]
            return None
        if sys.platform == "darwin" and shutil.which("say"):
            return ["say", "-f", "-"]
        for prog in ("espeak-ng", "espeak"):
            if shutil.which(prog):
                return [prog, "--stdin"]
        return None

    def _system(self, text: str) -> str:
        cmd = self._system_command()
        if cmd:                     # the text goes in on stdin, never on a command line
            self._run(cmd, text)
            return "system"
        if _has_pyttsx3():
            import pyttsx3  # type: ignore[import-not-found]
            eng = pyttsx3.init()
            eng.say(text)
            eng.runAndWait()
            return "system"
        return "none"

    def _run(self, cmd: list[str], stdin_text: str | None = None) -> None:
        if self._stopped.is_set():
            return
        proc = self._popen(cmd, stdin=subprocess.PIPE if stdin_text is not None else None,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)
        self._proc = proc
        try:
            proc.communicate(stdin_text)
        finally:
            self._proc = None


def _has_pyttsx3() -> bool:
    import importlib.util
    return importlib.util.find_spec("pyttsx3") is not None


# ── the listening indicator ───────────────────────────────────────────────────
STATES = {"idle": "Ready", "listening": "Listening...", "thinking": "Thinking...", "speaking": "Speaking..."}
_DOT = {"listening": (226, 62, 87, 255), "thinking": (240, 180, 41, 255), "speaking": (52, 199, 120, 255)}


class Indicator:
    """Shows what the loop is doing: a line in the terminal, and a coloured dot on the APEX tray
    icon when pystray and Pillow are there (red listening, amber thinking, green speaking)."""

    def __init__(self, out: Callable[[str], object] = print, tray: bool = True,
                 on_quit: Callable[[], object] | None = None) -> None:
        self.out = out
        self.state = "idle"
        self._icon: Any = None
        self._images: dict[str, Any] = {}
        if tray:
            self._start_tray(on_quit)

    def _start_tray(self, on_quit: Callable[[], object] | None) -> None:
        if sys.platform == "darwin":
            return
        try:
            import pystray
            from PIL import ImageDraw

            from apex.desk.tray import icon_image
            base = icon_image()
            self._images["idle"] = base
            for state, colour in _DOT.items():
                img = base.copy()
                s = img.size[0]
                ImageDraw.Draw(img).ellipse((s * 0.58, s * 0.58, s - 2, s - 2), fill=colour, outline="white")
                self._images[state] = img
            menu = pystray.Menu(pystray.MenuItem("Quit voice", lambda *_: on_quit() if on_quit else None))
            self._icon = pystray.Icon("APEX voice", base, "APEX voice: ready", menu)
            threading.Thread(target=self._icon.run, name="apex-voice-tray", daemon=True).start()
        except Exception:  # noqa: BLE001 - optional: the terminal line is enough
            self._icon = None

    def set(self, state: str, detail: str = "") -> None:
        self.state = state
        line = STATES.get(state, state) + (f" {detail}" if detail else "")
        self.out(f"  [{line}]")
        if self._icon is not None:
            try:
                self._icon.icon = self._images.get(state, self._images["idle"])
                self._icon.title = f"APEX voice: {STATES.get(state, state).rstrip('.').lower()}"
            except Exception:  # noqa: BLE001
                pass

    def close(self) -> None:
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception:  # noqa: BLE001
                pass
            self._icon = None


# ── the loop ──────────────────────────────────────────────────────────────────
@dataclass
class Settings:
    hotkey: str = DEFAULT_HOTKEY
    wake: bool = False
    wake_phrase: str = DEFAULT_WAKE_PHRASE
    wake_model: str | None = None
    wake_cloud: bool = False
    language: str | None = None
    model: str = "auto"
    speak: bool = True
    tray: bool = True
    rate: int = RATE


@dataclass
class _Rec:
    on: bool = False
    pcm: bytearray = field(default_factory=bytearray)
    started: float = 0.0
    by: str = ""                # "hotkey" or "wake"


def _spawn(fn: Callable[[], object]) -> None:
    threading.Thread(target=fn, name="apex-voice-turn", daemon=True).start()


class VoiceLoop:
    """Hotkey (and optional wake word) -> microphone -> speech to text -> APEX -> voice."""

    def __init__(self, settings: Settings, *, mic: Any = None, hotkey: Any = None,
                 stt: Callable[[bytes], dict] | None = None, asker: Any = None, speaker: Any = None,
                 indicator: Any = None, wake: Any = None, out: Callable[[str], object] = print,
                 spawn: Callable[[Callable[[], object]], object] = _spawn,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.s = settings
        self.out = out
        self.mic = mic or Mic(settings.rate)
        self.hotkey = hotkey or Hotkey(settings.hotkey, self.on_down, self.on_up)
        self.stt = stt or (lambda wav: voice.transcribe(wav, settings.language))
        self._asker = asker
        self.speaker = speaker or Speaker(settings.speak)
        self.indicator = indicator or Indicator(out, settings.tray, on_quit=self.stop)
        self.wake = wake
        self.spawn, self.clock = spawn, clock
        self.rec = _Rec()
        self.busy = False                       # a question is being answered
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._vad: Any = None                   # ends a question asked after the wake word
        self._frames: queue.Queue[bytes] = queue.Queue()

    @property
    def asker(self) -> Any:
        if self._asker is None:
            self._asker = Asker(self.s.model)
        return self._asker

    # microphone frames (in wake mode from the pump thread, so a slow check never stalls the mic)
    def frame(self, pcm: bytes) -> None:
        then: Callable[[], object] | None = None
        with self._lock:
            if self.rec.on:
                self.rec.pcm += pcm
                if self.rec.by == "wake":
                    ended = self._vad is not None and self._vad.feed(pcm) == "end"
                    if ended or self.clock() - self.rec.started > MAX_COMMAND_S:
                        then = self._finish_wake
                elif self.clock() - self.rec.started > MAX_RECORD_S:
                    then = self.on_up
            elif self.busy or self.wake is None:
                return                          # never listen to APEX's own voice
        if then is not None:
            self.spawn(then)
            return
        if self.rec.on:
            return
        hit = self.wake.feed(pcm)
        if hit is None:
            return
        if hit.rest:                            # "hey apex, what's the time": the question came with it
            self._ask_text(hit.rest)
            return
        with self._lock:
            if self.busy or self.rec.on:
                return
            self.rec = _Rec(True, bytearray(), self.clock(), "wake")
            self._vad = voice.EnergyVAD(self.s.rate, start_ms=60, end_ms=900)
            self._vad.talking = True            # the question follows the phrase: wait for quiet
        self.indicator.set("listening", "(ask your question)")

    def _enqueue(self, pcm: bytes) -> None:
        self._frames.put(pcm)

    def _pump(self) -> None:
        while not self._stop.is_set():
            try:
                pcm = self._frames.get(timeout=0.25)
            except queue.Empty:
                continue
            try:
                self.frame(pcm)
            except Exception as e:  # noqa: BLE001 - one bad chunk never stops listening
                self.out(f"  (voice: {str(e)[:100]})")

    # the hotkey, from pynput's thread
    def on_down(self) -> None:
        self.speaker.stop()                     # pressing again cuts off the answer
        with self._lock:
            if self.busy or self.rec.on:
                return
            self.rec = _Rec(True, bytearray(), self.clock(), "hotkey")
        try:
            self.mic.open(self.frame)
        except VoiceLiveError as e:
            with self._lock:
                self.rec = _Rec()
            self.out(f"  {e}")
            return
        self.indicator.set("listening")

    def on_up(self) -> None:
        with self._lock:
            if not self.rec.on or self.rec.by != "hotkey":
                return
            pcm, self.rec = bytes(self.rec.pcm), _Rec()
            self.busy = True
        if self.wake is None:
            self.mic.close()                    # push-to-talk alone: the mic is open only while held
        self.spawn(lambda: self._turn_pcm(pcm))

    def _finish_wake(self) -> None:
        with self._lock:
            if not self.rec.on or self.rec.by != "wake":
                return
            pcm, self.rec = bytes(self.rec.pcm), _Rec()
            self.busy = True
        self._turn_pcm(pcm)

    # one question and its answer
    def _turn_pcm(self, pcm: bytes) -> None:
        try:
            if len(pcm) < int(MIN_SPEECH_S * self.s.rate) * 2:
                self.out("  (too short; hold the keys while you talk)")
                return
            self.indicator.set("thinking", "(transcribing)")
            try:
                text = str(self.stt(voice.pcm_to_wav(pcm, self.s.rate)).get("text", "")).strip()
            except voice.VoiceError as e:
                self.out(f"  Couldn't hear that: {e}")
                return
            if not text:
                self.out("  (heard nothing)")
                return
            self._answer(text)
        finally:
            self._idle()

    def _ask_text(self, text: str) -> None:
        with self._lock:
            if self.busy:
                return
            self.busy = True
        self.spawn(lambda: self._turn_text(text))

    def _turn_text(self, text: str) -> None:
        try:
            self._answer(text)
        finally:
            self._idle()

    def _answer(self, text: str) -> None:
        self.out(f"  You:  {text}")
        self.indicator.set("thinking")
        try:
            reply = self.asker.ask(text)
        except (VoiceLiveError, RuntimeError) as e:
            self.out(f"  APEX couldn't answer: {e}")
            return
        self.out(f"  APEX: {reply}")
        if self.s.speak and reply:
            self.indicator.set("speaking")
            try:
                if self.speaker.speak(reply) == "none":
                    self.out("  (no voice to speak with: start Kokoro-FastAPI or pip install pyttsx3)")
            except Exception as e:  # noqa: BLE001 - the answer is already on screen
                self.out(f"  (couldn't speak the answer: {str(e)[:100]})")

    def _idle(self) -> None:
        with self._lock:
            self.busy = False
        if self.wake is not None:
            self.wake.reset()
        self.indicator.set("idle")

    # running
    def start(self) -> None:
        self.hotkey.start()
        if self.wake is not None:
            try:
                self.mic.open(self._enqueue)
            except VoiceLiveError:
                self.hotkey.stop()
                raise
            threading.Thread(target=self._pump, name="apex-voice-wake", daemon=True).start()
        self.indicator.set("idle")

    def run(self) -> None:
        """Start and block until Ctrl+C or Quit on the tray icon."""
        self.start()
        try:
            while not self._stop.wait(0.25):
                pass
        except KeyboardInterrupt:
            pass
        finally:
            self.close()

    def stop(self) -> None:
        self._stop.set()

    def close(self) -> None:
        self.hotkey.stop()
        self.mic.close()
        self.speaker.stop()
        self.indicator.close()


# ── apex voice listen ─────────────────────────────────────────────────────────
def build(settings: Settings, out: Callable[[str], object] = print) -> tuple[VoiceLoop, list[str]]:
    """The loop for these settings, and the lines that describe it."""
    parse_hotkey(settings.hotkey)               # a bad hotkey fails before anything opens
    lines = []
    wake = None
    if settings.wake:
        wake, how = make_wake(settings.wake_phrase, settings.wake_model, settings.wake_cloud, settings.language)
        lines.append(f"Wake word: {how}")
    engines = voice.engines()
    names = {"groq": "Groq Whisper (online)", "local": "whisper.cpp on this laptop"}
    lines.append("Speech to text: " + (", then ".join(names[e] for e in engines) if engines else
                                       "none yet (add GROQ_API_KEY, or start APEX from the stick / set APEX_WHISPER_URL)"))
    loop = VoiceLoop(settings, wake=wake, out=out)
    voice_engine = {"kokoro": "Kokoro (on this laptop)", "system": "the system voice", "off": "off (text only)",
                    "none": "none found (answers are printed): start Kokoro-FastAPI or pip install pyttsx3"}
    lines.append("Voice: " + voice_engine[loop.speaker.engine()])
    return loop, lines


def cmd_listen(args: argparse.Namespace) -> None:
    settings = Settings(
        hotkey=args.hotkey or os.getenv("APEX_VOICE_HOTKEY") or DEFAULT_HOTKEY,
        wake=bool(args.wake), wake_phrase=args.wake_phrase or DEFAULT_WAKE_PHRASE,
        wake_model=args.wake_model, wake_cloud=bool(args.wake_cloud), language=args.language,
        model=args.model, speak=not args.no_speak, tray=not args.no_tray)
    try:
        loop, lines = build(settings)
        keys = "+".join(k.capitalize() if len(k) > 1 else k.upper() for k in parse_hotkey(settings.hotkey))
        print(f"  APEX voice  (hold {keys} and talk; Ctrl+C to stop)")
        for line in lines:
            print(f"  {line}")
        loop.run()
    except (VoiceLiveError, ValueError) as e:
        print(f"  {e}")
        sys.exit(2)
    print("  Voice stopped.")


def cmd_voice(args: argparse.Namespace) -> None:
    if getattr(args, "voice_cmd", None) == "listen":
        cmd_listen(args)
        return
    print("  apex voice listen [--wake] [--hotkey ctrl+alt+v]   talk to APEX with a hotkey")
    print("  apex transcribe FILE                                   turn a recording into text")


def register(subparsers: Any) -> None:
    """Adds ``apex voice listen`` to the CLI."""
    vp = subparsers.add_parser("voice", help="Talk to APEX: hold a hotkey, speak, hear the answer")
    vs = vp.add_subparsers(dest="voice_cmd")
    ls = vs.add_parser("listen", help="Push-to-talk on a global hotkey, with an optional wake word")
    ls.add_argument("--hotkey", help=f"keys to hold while talking (default {DEFAULT_HOTKEY}, or APEX_VOICE_HOTKEY)")
    ls.add_argument("--wake", action="store_true", help=f"also listen for a wake word ({DEFAULT_WAKE_PHRASE!r})")
    ls.add_argument("--wake-phrase", default=DEFAULT_WAKE_PHRASE, help="the wake phrase to listen for")
    ls.add_argument("--wake-model", help="an openWakeWord model (.onnx/.tflite) for your phrase (or APEX_WAKE_MODEL)")
    ls.add_argument("--wake-cloud", action="store_true",
                    help="let the wake check use online speech to text when no local model runs")
    ls.add_argument("--language", help="language code like en or hi (default: detect)")
    ls.add_argument("--model", default="auto", help="the chat model (default: auto, like the desk)")
    ls.add_argument("--no-speak", action="store_true", help="print answers without speaking them")
    ls.add_argument("--no-tray", action="store_true", help="no listening dot on the tray icon")
    vp.set_defaults(func=cmd_voice)
