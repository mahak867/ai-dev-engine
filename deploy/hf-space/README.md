---
title: APEX
colorFrom: indigo
colorTo: purple
sdk: docker
app_port: 7860
pinned: false
license: mit
short_description: My private APEX online, on cloud models
---

# APEX online

Keep this Space **private**. It is your own copy of the APEX dashboard (`apex serve`), running
on cloud models (Groq) with your key, so you can use APEX without keeping it running on your laptop.

- Asks for a login token on first visit: the `APEX_API_TOKEN` secret of this Space.
- Needs the `GROQ_API_KEY` secret for its models.
- Never touches the machine it runs on: computer use, your folders and running generated code
  are off here (`APEX_HOSTED=1`). Use APEX on your laptop for those.
- What it builds lives in the Space until it restarts; download each build as a ZIP.

Deployed from https://github.com/mahak867/ai-dev-engine with the "Deploy online version"
workflow. Setup steps: `docs/online.md` in that repository.
