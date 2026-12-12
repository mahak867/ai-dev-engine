"""
APEX on your own code: read-only access to folders you choose.

* ``folders`` — the allowlist you pick (``apex folders add ~/code``, or the whole
  home folder). Stored next to APEX's data, so on the USB stick it stays on the
  stick.
* ``rules`` — what is never read: system folders, secrets (``.env``, keys,
  ``.ssh``, browser profiles, password stores), git-ignored and binary files.
* ``index`` — an offline SQLite full-text (BM25) index of the allowed text
  files, built incrementally, so ``apex ask`` works with no Wi-Fi.
* ``assist`` — ask, explain, review my changes, commit message: each routed to
  the agent whose role fits, with every answer citing ``path:line``.

Nothing here writes to your files.
"""
