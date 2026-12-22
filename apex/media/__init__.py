"""APEX edits media itself: photos (``photo.py``, Pillow), video (``video.py``, ffmpeg), and drives
Photoshop and After Effects through their scripting when you have them (``apps.py``).

Every edit starts as plain words, becomes a checked list of operations (``plan.py``) and writes to an
output folder; originals are never overwritten. See docs/specialists.md.
"""
