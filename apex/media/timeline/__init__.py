"""Timeline-based video editing from plain words (see docs/video-editing.md).

``engine.edit(["talk.mp4", "broll.mp4"], "cut the silences, add a dissolve between shots, put the
title 'Day One' on, duck the music under the voice, warm grade, burn captions")`` turns the words into
checked ops, records them in a timeline document (``.apexcut``), renders one ffmpeg filter graph and
writes everything to an output folder. Originals are never touched.
"""
from apex.media.timeline.model import TRANSITIONS, Captions, Clip, Grade, Music, Overlay, Timeline, Title

__all__ = ["TRANSITIONS", "Captions", "Clip", "Grade", "Music", "Overlay", "Timeline", "Title"]
