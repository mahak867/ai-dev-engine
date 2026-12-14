# APEX online: your own private copy

The **Online version ↗** button on the APEX panel opens your own copy of the APEX dashboard,
running on a private Hugging Face Space instead of your laptop. It uses cloud models (Groq)
with your key and asks for a login token, so only you can use it.

What it does: the full dashboard (`apex serve`): builds with the nine agents, the live office,
the timeline, ZIP downloads, and the OpenAI-compatible `/v1` endpoint for editors.

What it never does: anything that touches the machine it runs on. Computer use, browser use,
your folders (`/api/workspace`) and running generated code in a sandbox are off there
(`APEX_HOSTED=1`). Use APEX on your laptop for those.

The steps below are yours to do: they use your accounts and your keys. Nothing in this
repository creates the Space or holds a key.

## 1. Create the Space (huggingface.co, once)

1. Sign in at https://huggingface.co as **mahak867**.
2. Open https://huggingface.co/new-space and fill in:
   - Owner: `mahak867`, Space name: `apex`
   - License: MIT
   - SDK: **Docker**, template: **Blank**
   - Hardware: **CPU basic** (free)
   - Visibility: **Private**
3. Press **Create Space**. Leave it empty; the deploy workflow fills it.

## 2. Add its two secrets (huggingface.co, once)

On the Space: **Settings > Variables and secrets > New secret**.

| Name | Value |
|---|---|
| `GROQ_API_KEY` | Your Groq key from https://console.groq.com/keys |
| `APEX_API_TOKEN` | A long random login token. Make one on your laptop with `python -c "import secrets;print(secrets.token_urlsafe(32))"` and keep it in your password manager |

Without `APEX_API_TOKEN` the Space refuses to start. Use **secrets**, not variables: secrets
are hidden from anyone who can see the Space's settings.

## 3. Let GitHub deploy to it (once)

1. On https://huggingface.co/settings/tokens press **Create new token**. Choose
   **Fine-grained**, and under repositories give **write** access to `spaces/mahak867/apex` only.
   Copy the token.
2. On GitHub, in `mahak867/ai-dev-engine`: **Settings > Secrets and variables > Actions >
   New repository secret**. Name `HF_TOKEN`, value the token you just copied.

## 4. Deploy (each time you want the latest APEX online)

On GitHub: **Actions > Deploy online version (Hugging Face Space) > Run workflow**, keep
`mahak867/apex`, and press **Run workflow**. It takes about a minute and only runs when you
press it (it has no push or schedule trigger). Hugging Face then builds the Space, which takes a
few more minutes; the Space page shows **Running** when it's ready.

By hand instead: `pip install huggingface_hub`, then
`HF_TOKEN=hf_... python scripts/sync_online_space.py --space mahak867/apex`.

## 5. Point the button at it (on your laptop, once)

```bash
apex online https://mahak867-apex.hf.space
```

Or type `/online https://mahak867-apex.hf.space` in the APEX bar (it's listed under **More**).
`apex online` on its own shows the address; `apex online --clear` forgets it; `--open` opens it.
Only `https://` addresses are accepted.

## 6. First visit

Press **Online version ↗**. Because the Space is private, Hugging Face may ask you to sign in
first. Then APEX asks for your login token: paste the `APEX_API_TOKEN` value. It is kept in
that browser, so you're asked once per browser. A wrong token makes it ask again.

Open the `https://mahak867-apex.hf.space` address itself (what the button opens) rather than the
Space's page on huggingface.co, which shows the app in a frame where the token prompt may not appear.

## Good to know

- **Sleeping:** a free Space sleeps after a while without visits. The next visit wakes it in
  about a minute.
- **Nothing is kept for long:** builds and memory live in the Space until it restarts or
  sleeps. Download each build as a ZIP.
- **Cost:** CPU basic is free; models use your Groq key's free tier.
- **Updating:** run the workflow again (step 4).
- **Changing the token:** edit the `APEX_API_TOKEN` secret; the Space restarts. Browsers with
  the old one are asked again.
- **"invalid host":** only `*.hf.space` addresses are accepted. For a custom domain, add a Space
  variable `APEX_ALLOWED_HOSTS=localhost,127.0.0.1,.hf.space,your.domain` and
  `APEX_ALLOWED_ORIGINS=https://*.hf.space,https://your.domain`.

## How it's built

- `deploy/hf-space/`: the Space's `Dockerfile` (python 3.12 slim, runs as uid 1000, installs
  only `.[server]`), `README.md` (the Space card: `sdk: docker`, `app_port: 7860`) and
  `start.sh` (checks the secrets, then `apex serve --host 0.0.0.0 --port 7860`).
- `APEX_HOSTED=1` (in `apex/web_security.py`): the server refuses to start without
  `APEX_API_TOKEN`, accepts `*.hf.space` hosts, and answers 403 to `/api/computer`,
  `/api/workspace`, `/api/files`, `/api/shell` and `/api/sandbox` whatever the token. The
  sandbox is off and the nightly backup doesn't run.
- `.github/workflows/deploy-space.yml` + `scripts/sync_online_space.py`: copy
  `deploy/hf-space`, `pyproject.toml`, `LICENSE` and `apex/` to the Space. They never create
  the Space, change its visibility or upload `.env` files.

The public demo (no keys, visitors bring their own) is separate: `scripts/deploy_hf_space.py`
with the card in `deploy/hf-demo/`.
