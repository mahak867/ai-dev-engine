---
name: git-commit-messages
description: Write clear git commit messages and pull request descriptions. Use when a task commits a change, writes a commit message, or describes a pull request.
license: MIT
metadata:
  agents: Planner, Coder, DocWriter
---
# Commit messages and pull request descriptions

A commit message:
- **Subject line**: at most about 60 characters, imperative mood ("Add rate limit to login",
  not "Added" or "Adds"), no full stop at the end.
- A blank line, then a **body** when the why isn't obvious: what was wrong or missing, why this
  approach, and anything a reviewer should check. Wrap at about 72 characters.
- One logical change per commit. Formatting-only changes go in their own commit.
- Mention the issue it closes (`Fixes #12`) when there is one.
- Never paste secrets, tokens, internal URLs or large logs into a message.

A pull request description:
- **Before**: what the user saw or couldn't do.
- **After**: what changes for them.
- **How**: the main idea of the change and where to look first.
- **Testing**: the commands run and their result; say plainly what was not tested.

Keep both factual: describe what the code does, not how hard it was to write.
