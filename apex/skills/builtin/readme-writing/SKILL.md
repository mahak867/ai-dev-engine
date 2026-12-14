---
name: readme-writing
description: Write or improve a project's README and user documentation. Use when a task asks for a README, docs, setup or usage instructions.
license: MIT
metadata:
  agents: DocWriter, Planner
---
# Writing a README people can use

Order the README by what a newcomer needs, in this order:

1. **One sentence** saying what the project does and for whom. No slogans.
2. **Quick start**: the fewest commands that take a fresh machine to a working result, copied
   from a real run. State the language version needed.
3. **Usage**: two or three real examples with their actual output, the common case first.
4. **Configuration**: every environment variable or setting, its default, and whether it is
   required. Never put a real key, password or token in the README; show a placeholder.
5. **How it works** (short) and **project layout** when the repo has more than a few folders.
6. **Development**: how to run the tests and the linter.
7. **License**, and credit for any third-party work the project builds on.

Style:
- Plain words and short sentences. Explain a term the first time you use it.
- Every command must run as written. Mark anything that is planned and not built yet.
- Use headings a reader can scan; keep each section short and move long detail to `docs/`.
- Don't claim numbers (speed, accuracy, users) that the project can't show.
