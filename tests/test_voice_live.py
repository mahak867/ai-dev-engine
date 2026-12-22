"""apex voice listen: hotkey, wake word, asking and speaking, with every device mocked."""
from __future__ import annotations

import argparse
import math
import queue
import struct
import types

import pytest

from apex import voice, voice_live
from apex.desk.chat import Piece
from apex.voice_live import Combo, Settings, VoiceLoop, WakeHit


def tone(ms: int, amp: int = 6000, rate: int = 16000) -> bytes:
    n = rate * ms // 1000
    return struct.pack(f"<{n}h", *(int(amp * math.sin(i / 5)) for i in range(n)))


def quiet(ms: int, rate: int = 16000) -> bytes:
    return b"\x00\x00" * (rate * ms // 1000)


# ── hotkey parsing and the push-to-talk state ─────────────────────────────────
def test_parse_hotkey_default_and_aliases():
    assert voice_live.parse_hotkey("Ctrl+Alt+Space") == ("ctrl", "alt", "space")
    assert voice_live.parse_hotkey("control + option + k") == ("ctrl", "alt", "k")
    assert voice_live.parse_hotkey("<win>+F9") == ("cmd", "f9")


@pytest.mark.parametrize("bad", ["", "ctrl+alt", "ctrl+bogus", "a+a", "ctrl+alt+shift+cmd+x"])
def test_parse_hotkey_rejects(bad):
    with pytest.raises(ValueError):
        voice_live.parse_hotkey(bad)


def test_combo_down_and_up():
    c = Combo(("ctrl", "alt", "space"))
    assert c.press("ctrl") is None
    assert c.press("alt") is None
    assert c.press("space") == "down"
    assert c.press("space") is None              # key repeat while held
    assert c.release("shift") is None
    assert c.release("alt") == "up"
    assert c.release("ctrl") is None
    assert c.press(None) is None


def test_key_name_from_pynput_like_keys():
    kn = voice_live.key_name
    assert kn(types.SimpleNamespace(name="ctrl_l")) == "ctrl"
    assert kn(types.SimpleNamespace(name="alt_gr")) == "alt"
    assert kn(types.SimpleNamespace(name="space")) == "space"
    assert kn(types.SimpleNamespace(char="K", vk=75)) == "k"
    assert kn(types.SimpleNamespace(char="\x0b", vk=75)) == "k"      # Ctrl+K on Windows
    assert kn(types.SimpleNamespace(char=None, vk=None)) is None


def test_hotkey_with_fake_keyboard_library():
    events = []

    class Listener:
        def __init__(self, on_press, on_release):
            self.on_press, self.on_release, self.stopped = on_press, on_release, False

        def start(self):
            pass

        def stop(self):
            self.stopped = True

    kb = types.SimpleNamespace(Listener=Listener)
    hk = voice_live.Hotkey("ctrl+alt+space", lambda: events.append("down"), lambda: events.append("up"), keyboard=kb)
    hk.start()
    lis = hk._listener
    for name in ("ctrl_l", "alt_l", "space"):
        lis.on_press(types.SimpleNamespace(name=name))
    lis.on_release(types.SimpleNamespace(name="space"))
    hk.stop()
    assert events == ["down", "up"] and lis.stopped


def test_hotkey_without_pynput_says_what_to_install(monkeypatch):
    import builtins
    real = builtins.__import__

    def fake(name, *a, **k):
        if name.startswith("pynput"):
            raise ImportError("No module named 'pynput'")
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake)
    with pytest.raises(voice_live.VoiceLiveError, match="pip install pynput"):
        voice_live.Hotkey("ctrl+alt+space", lambda: None, lambda: None).start()


# ── the microphone (a fake sounddevice) ───────────────────────────────────────
class FakeStream:
    def __init__(self, callback, **kw):
        self.callback, self.kw, self.started, self.closed = callback, kw, False, False

    def start(self):
        self.started = True

    def stop(self):
        pass

    def close(self):
        self.closed = True


def test_mic_opens_a_16k_mono_stream_and_passes_frames():
    made = []

    def raw(**kw):
        s = FakeStream(**kw)
        made.append(s)
        return s

    got = []
    mic = voice_live.Mic(sd=types.SimpleNamespace(RawInputStream=raw))
    mic.open(got.append)
    s = made[0]
    assert s.kw["samplerate"] == 16000 and s.kw["channels"] == 1 and s.kw["dtype"] == "int16"
    s.callback(memoryview(b"\x01\x02"), 1, None, None)
    assert got == [b"\x01\x02"] and mic.is_open
    mic.close()
    assert s.closed and not mic.is_open


def test_mic_without_a_device_is_a_clear_error():
    def raw(**kw):
        raise OSError("no default input device")

    with pytest.raises(voice_live.VoiceLiveError, match="microphone"):
        voice_live.Mic(sd=types.SimpleNamespace(RawInputStream=raw)).open(lambda b: None)


# ── wake word ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("text,rest", [
    ("Hey Apex!", ""),
    ("hey, apex. What's the weather?", "What's the weather"),
    ("hay apecs open my notes", "open my notes"),
    ("um hey apex", ""),
])
def test_match_phrase_hits(text, rest):
    hit = voice_live.match_phrase(text)
    assert hit is not None and hit.rest == rest


@pytest.mark.parametrize("text", ["", "hello there", "the apex of the mountain is high", "hey"])
def test_match_phrase_misses(text):
    assert voice_live.match_phrase(text) is None


def test_energy_wake_checks_a_burst_of_speech():
    heard = []

    def stt(wav):
        heard.append(wav)
        return "Hey Apex, what time is it?"

    w = voice_live.EnergyWake(stt)
    hits = [w.feed(c) for c in [quiet(30)] * 20 + [tone(30)] * 15 + [quiet(30)] * 20]
    found = [h for h in hits if h]
    assert len(found) == 1 and found[0].rest == "what time is it"
    assert heard and heard[0][:4] == b"RIFF"


def test_energy_wake_ignores_a_failed_check():
    def stt(wav):
        raise voice.VoiceError("down")

    w = voice_live.EnergyWake(stt)
    assert not any(w.feed(c) for c in [quiet(30)] * 20 + [tone(30)] * 15 + [quiet(30)] * 20)


def test_make_wake_keeps_audio_local_unless_allowed(monkeypatch):
    monkeypatch.delenv("APEX_WAKE_MODEL", raising=False)
    monkeypatch.setattr(voice, "local_available", lambda ttl=10.0: False)
    with pytest.raises(voice_live.VoiceLiveError, match="stays on the laptop"):
        voice_live.make_wake()
    det, how = voice_live.make_wake(cloud=True)
    assert isinstance(det, voice_live.EnergyWake) and "online" in how


def test_make_wake_uses_local_whisper(monkeypatch):
    monkeypatch.delenv("APEX_WAKE_MODEL", raising=False)
    monkeypatch.setattr(voice, "local_available", lambda ttl=10.0: True)
    calls = []
    monkeypatch.setattr(voice, "transcribe_local", lambda d, lang=None: calls.append(d) or {"text": "hey apex"})
    monkeypatch.setattr(voice, "transcribe", lambda *a, **k: pytest.fail("must not go online"))
    det, how = voice_live.make_wake()
    assert "local" in how and det.stt(b"RIFF") == "hey apex" and calls


def test_make_wake_model_missing_file(tmp_path):
    with pytest.raises(voice_live.VoiceLiveError, match="no openWakeWord model"):
        voice_live.make_wake(model=str(tmp_path / "nope.onnx"))


def test_make_wake_model_without_openwakeword(tmp_path, monkeypatch):
    model = tmp_path / "hey_apex.onnx"
    model.write_bytes(b"x")

    def boom(*a, **k):
        raise ImportError("No module named 'openwakeword'")

    monkeypatch.setattr(voice_live, "OpenWakeWord", boom)
    with pytest.raises(voice_live.VoiceLiveError, match="pip install openwakeword"):
        voice_live.make_wake(model=str(model))


# ── voice.py additions ────────────────────────────────────────────────────────
def test_pcm_to_wav_is_a_wav():
    wav = voice.pcm_to_wav(quiet(100))
    assert voice.audio_type(wav) == "wav" and len(wav) == 44 + 3200


def test_transcribe_local_never_goes_online(monkeypatch):
    monkeypatch.setattr(voice, "local_available", lambda ttl=10.0: True)
    monkeypatch.setattr(voice, "_local", lambda d, ext, lang: " hello ")
    monkeypatch.setattr(voice, "_groq", lambda *a: pytest.fail("must stay local"))
    assert voice.transcribe_local(voice.pcm_to_wav(quiet(50))) == {"text": "hello", "engine": "local"}
    monkeypatch.setattr(voice, "local_available", lambda ttl=10.0: False)
    with pytest.raises(voice.VoiceError, match="no local speech model"):
        voice.transcribe_local(voice.pcm_to_wav(quiet(50)))
    with pytest.raises(voice.VoiceError):
        voice.transcribe_local(b"")


# ── asking APEX through the desk chat ─────────────────────────────────────────
class FakeChat:
    def __init__(self, pieces):
        self.pieces, self.sent, self.out, self.stopped = pieces, [], queue.Queue(), False

    def send(self, text, env=None):
        self.sent.append((text, env))
        for p in self.pieces:
            self.out.put(p)

    def stop(self):
        self.stopped = True


def test_asker_collects_the_streamed_answer():
    chat = FakeChat([Piece("token", "Hel"), Piece("token", "lo"), Piece("done", "Hello")])
    tokens = []
    a = voice_live.Asker(chat=chat, env=lambda: {"APEX_OFFLINE": "1"})
    assert a.ask("hi", on_token=tokens.append) == "Hello"
    assert chat.sent == [("hi", {"APEX_OFFLINE": "1"})] and tokens == ["Hel", "lo"]


def test_asker_raises_the_chat_error():
    chat = FakeChat([Piece("error", "no model"), Piece("done", "")])
    with pytest.raises(voice_live.VoiceLiveError, match="no model"):
        voice_live.Asker(chat=chat, env=dict).ask("hi")
    assert chat.out.empty()


def test_asker_times_out():
    chat = FakeChat([])
    with pytest.raises(voice_live.VoiceLiveError, match="too long"):
        voice_live.Asker(chat=chat, env=dict, timeout=0.05).ask("hi")
    assert chat.stopped


# ── speaking ──────────────────────────────────────────────────────────────────
def test_speakable_drops_code_and_markdown():
    s = voice_live.speakable("**Yes.** Run this:\n```py\nprint(1)\n```\nSee [docs](https://x.y) or https://a.b")
    assert "print" not in s and "*" not in s and "docs" in s and "https" not in s
    assert "code is on screen" in s


def test_speakable_cuts_long_answers_at_a_sentence():
    s = voice_live.speakable("This is a sentence. " * 100, limit=200)
    assert len(s) < 260 and s.endswith("The rest is on screen.")


class FakeProc:
    def __init__(self, cmd, **kw):
        self.cmd, self.kw, self.input, self.terminated = cmd, kw, None, False

    def communicate(self, data=None):
        self.input = data

    def terminate(self):
        self.terminated = True


def test_speaker_falls_back_to_the_system_voice(monkeypatch):
    procs = []

    def popen(cmd, **kw):
        procs.append(FakeProc(cmd, **kw))
        return procs[-1]

    sp = voice_live.Speaker(kokoro=lambda: False, popen=popen)
    monkeypatch.setattr(sp, "_system_command", lambda: ["say", "-f", "-"])
    assert sp.speak("Hello **there**; rm -rf /") == "system"
    assert procs[0].cmd == ["say", "-f", "-"]                  # the text never goes on a command line
    assert "Hello" in procs[0].input and "*" not in procs[0].input


def test_speaker_uses_kokoro_when_running(monkeypatch):
    sp = voice_live.Speaker(kokoro=lambda: True, popen=lambda *a, **k: pytest.fail("no system voice"))
    said = []
    monkeypatch.setattr(sp, "_kokoro", said.append)
    assert sp.speak("Hi there.") == "kokoro" and said == ["Hi there."]


def test_speaker_kokoro_failure_uses_system(monkeypatch):
    sp = voice_live.Speaker(kokoro=lambda: True, popen=FakeProc)

    def bad(text):
        raise RuntimeError("kokoro down")

    monkeypatch.setattr(sp, "_kokoro", bad)
    monkeypatch.setattr(sp, "_system_command", lambda: ["espeak", "--stdin"])
    assert sp.speak("Hi.") == "system"


def test_speaker_kokoro_writes_wav_and_plays(monkeypatch, tmp_path):
    from apex.specialists import generate

    def tts(text, dest, voice=""):
        dest.write_bytes(voice_live.voice.pcm_to_wav(quiet(10)))
        return dest

    monkeypatch.setattr(generate, "tts_kokoro", tts)
    sp = voice_live.Speaker(kokoro=lambda: True)
    played = []
    monkeypatch.setattr(sp, "play", lambda p: played.append(p.suffix))
    assert sp.speak("Hello.") == "kokoro" and played == [".wav"]


def test_speaker_off_and_engine_names(monkeypatch):
    assert voice_live.Speaker(enabled=False).speak("hi") == "off"
    assert voice_live.Speaker(enabled=False).engine() == "off"
    sp = voice_live.Speaker(kokoro=lambda: False)
    monkeypatch.setattr(sp, "_system_command", lambda: None)
    monkeypatch.setattr(voice_live, "_has_pyttsx3", lambda: False)
    assert sp.engine() == "none" and sp.speak("hi") == "none"


def test_speaker_stop_terminates_the_voice():
    sp = voice_live.Speaker(kokoro=lambda: False)
    proc = FakeProc(["say"])
    sp._proc = proc
    sp.stop()
    assert proc.terminated


# ── the loop, end to end with fakes ───────────────────────────────────────────
class FakeMic:
    def __init__(self):
        self.opened, self.closed, self.cb = 0, 0, None

    def open(self, cb):
        self.opened += 1
        self.cb = cb

    def close(self):
        self.closed += 1


class FakeIndicator:
    def __init__(self):
        self.states = []

    def set(self, state, detail=""):
        self.states.append(state)

    def close(self):
        pass


class FakeAsker:
    def __init__(self, reply="It's sunny."):
        self.asked, self.reply = [], reply

    def ask(self, text, on_token=None):
        self.asked.append(text)
        return self.reply


class FakeSpeaker:
    def __init__(self):
        self.said, self.stops = [], 0

    def speak(self, text):
        self.said.append(text)
        return "kokoro"

    def stop(self):
        self.stops += 1

    def engine(self):
        return "kokoro"


class FakeHotkey:
    def __init__(self):
        self.started = self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


def make_loop(stt_text="what's the weather", wake=None, **kw):
    out = []
    loop = VoiceLoop(Settings(tray=False), mic=FakeMic(), hotkey=FakeHotkey(),
                     stt=lambda wav: {"text": stt_text, "engine": "local"}, asker=FakeAsker(),
                     speaker=FakeSpeaker(), indicator=FakeIndicator(), wake=wake, out=out.append,
                     spawn=lambda fn: fn(), **kw)
    return loop, out


def test_push_to_talk_round_trip():
    loop, out = make_loop()
    loop.on_down()
    assert loop.mic.opened == 1 and loop.indicator.states[-1] == "listening"
    loop.frame(tone(600))
    loop.on_up()
    assert loop.mic.closed == 1
    assert loop.asker.asked == ["what's the weather"]
    assert loop.speaker.said == ["It's sunny."]
    assert loop.indicator.states[-4:] == ["thinking", "thinking", "speaking", "idle"]
    assert not loop.busy and any("APEX: It's sunny." in line for line in out)


def test_push_to_talk_too_short():
    loop, out = make_loop()
    loop.on_down()
    loop.frame(tone(100))
    loop.on_up()
    assert loop.asker.asked == [] and any("too short" in line for line in out)


def test_push_to_talk_stt_error_is_a_line():
    loop, out = make_loop()
    loop.stt = lambda wav: (_ for _ in ()).throw(voice.VoiceError("no speech model"))
    loop.on_down()
    loop.frame(tone(500))
    loop.on_up()
    assert loop.asker.asked == [] and any("no speech model" in line for line in out) and not loop.busy


def test_pressing_again_cuts_off_the_answer_and_busy_ignores():
    loop, _ = make_loop()
    loop.busy = True
    loop.on_down()
    assert loop.speaker.stops == 1 and loop.mic.opened == 0


def test_no_speak_prints_only():
    loop, _ = make_loop()
    loop.s.speak = False
    loop.on_down()
    loop.frame(tone(500))
    loop.on_up()
    assert loop.speaker.said == [] and loop.asker.asked


def test_mic_error_on_press_is_reported():
    loop, out = make_loop()

    def bad(cb):
        raise voice_live.VoiceLiveError("couldn't open the microphone: busy")

    loop.mic.open = bad
    loop.on_down()
    assert not loop.rec.on and any("microphone" in line for line in out)


def test_wake_with_question_in_one_breath():
    class Wake:
        def feed(self, pcm):
            return WakeHit("what time is it")

        def reset(self):
            pass

    loop, _ = make_loop(wake=Wake())
    loop.frame(tone(30))
    assert loop.asker.asked == ["what time is it"]


def test_wake_then_question_until_quiet():
    class Wake:
        fired = False

        def feed(self, pcm):
            if not self.fired:
                self.fired = True
                return WakeHit("")
            return None

        def reset(self):
            pass

    loop, _ = make_loop(stt_text="open my notes", wake=Wake())
    loop.frame(tone(30))                          # the wake word
    assert loop.rec.on and loop.rec.by == "wake"
    for _ in range(20):
        loop.frame(tone(30))                      # the question
    for _ in range(40):
        loop.frame(quiet(30))                     # then quiet ends it
    assert loop.asker.asked == ["open my notes"] and not loop.rec.on


def test_wake_is_deaf_while_answering():
    class Wake:
        def feed(self, pcm):
            raise AssertionError("must not listen while busy")

        def reset(self):
            pass

    loop, _ = make_loop(wake=Wake())
    loop.busy = True
    loop.frame(tone(30))


def test_start_and_close_with_wake_opens_the_mic_once():
    class Wake:
        def feed(self, pcm):
            return None

        def reset(self):
            pass

    loop, _ = make_loop(wake=Wake())
    loop.start()
    assert loop.hotkey.started and loop.mic.opened == 1
    loop.on_down()                                # shares the open stream
    loop.frame(tone(500))
    loop.on_up()
    assert loop.mic.closed == 0                   # wake mode keeps listening
    loop.stop()
    loop.close()
    assert loop.hotkey.stopped and loop.mic.closed == 1


# ── the command line ──────────────────────────────────────────────────────────
def parser():
    p = argparse.ArgumentParser()
    voice_live.register(p.add_subparsers(dest="cmd"))
    return p


def test_register_parses_listen():
    a = parser().parse_args(["voice", "listen", "--wake", "--hotkey", "ctrl+shift+v", "--no-tray"])
    assert a.func is voice_live.cmd_voice and a.voice_cmd == "listen"
    assert a.wake and a.hotkey == "ctrl+shift+v" and a.no_tray and a.wake_phrase == "hey apex"


def test_cmd_voice_without_subcommand_prints_help(capsys):
    a = parser().parse_args(["voice"])
    a.func(a)
    assert "apex voice listen" in capsys.readouterr().out


def test_cmd_listen_bad_hotkey_exits(capsys):
    a = parser().parse_args(["voice", "listen", "--hotkey", "ctrl+nope", "--no-tray"])
    with pytest.raises(SystemExit) as e:
        a.func(a)
    assert e.value.code == 2 and "unknown key" in capsys.readouterr().out


def test_cmd_listen_runs_the_loop(monkeypatch, capsys):
    ran = []

    class Loop:
        def run(self):
            ran.append(True)

    monkeypatch.setattr(voice_live, "build", lambda s, out=print: (Loop(), ["Voice: test"]))
    monkeypatch.setenv("APEX_VOICE_HOTKEY", "ctrl+alt+j")
    a = parser().parse_args(["voice", "listen", "--no-tray"])
    a.func(a)
    text = capsys.readouterr().out
    assert ran and "Ctrl+Alt+J" in text and "Voice: test" in text


def test_build_describes_engines(monkeypatch):
    monkeypatch.setattr(voice, "engines", lambda: ["local"])
    monkeypatch.setattr(voice_live, "kokoro_available", lambda timeout=0.5: False)
    monkeypatch.setattr(voice_live.Speaker, "engine", lambda self: "system")
    loop, lines = voice_live.build(Settings(tray=False))
    assert any("whisper.cpp" in line for line in lines) and any("system voice" in line for line in lines)
    assert loop.wake is None
