---
name: debugging-checklist
description: A step-by-step way to find the cause of a bug, crash, error message, wrong output or failing test before changing code. Use when fixing a bug or a traceback.
license: MIT
metadata:
  agents: Planner, Coder, Debugger, SelfHealer
---
# Debugging checklist

Work from evidence to a fix, in this order:

1. **Reproduce.** Write down the exact command, input and output. If you can't make it fail, you
   can't know you fixed it.
2. **Read the whole error.** The last line names the error; the deepest frame that is in the
   project's own code (not a library) is usually where to look first.
3. **Shrink it.** Remove input, steps and code until the smallest case still fails.
4. **Form one hypothesis** that explains every symptom, then check it with one experiment: a
   print, an assert, or a tiny test. Change one thing at a time.
5. **Look at what changed.** Recent commits, a new dependency version, a different Python or OS,
   a different working directory or environment variable.
6. **Fix the cause, not the symptom.** A `try/except: pass` or a special case for one input hides
   the bug. Fix the line where the wrong value is made.
7. **Prove it.** Add a test that fails without the fix and passes with it, then run the full suite.

Common causes worth checking early: `None` where a value was expected, off-by-one ranges, a
mutable default argument, text vs bytes, path separators on Windows, time zones, and code that
runs in a different directory than you assume.

In the final answer, state the cause in one sentence and the fix in one sentence.
