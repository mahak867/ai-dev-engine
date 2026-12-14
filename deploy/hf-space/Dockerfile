# APEX online: your own private copy on a Hugging Face Space (Docker SDK).
# Built by Hugging Face from the folder that .github/workflows/deploy-space.yml syncs:
# this Dockerfile, README.md, start.sh, pyproject.toml, LICENSE and the apex package.
#
# Secrets you add on the Space (Settings > Variables and secrets), never in this file:
#   GROQ_API_KEY    the cloud models APEX uses
#   APEX_API_TOKEN  the login token: without it the server refuses to start
FROM python:3.12-slim

# APEX_HOSTED=1 turns off everything that touches the machine it runs on: computer use,
# your folders, running generated code. Hugging Face serves the app on port 7860.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    APEX_HOSTED=1 APEX_HOST=0.0.0.0 APEX_PORT=7860 APEX_TRUST_PROXY=1 \
    APEX_ALLOWED_HOSTS=localhost,127.0.0.1,.hf.space \
    APEX_ALLOWED_ORIGINS=https://*.hf.space,http://localhost:7860 \
    APEX_FRAME_ANCESTORS=https://huggingface.co \
    APEX_MAX_CONCURRENT_JOBS=2 APEX_MAX_TASK_CHARS=4000 \
    HOME=/home/user PATH=/home/user/.local/bin:$PATH \
    APEX_RUNS_DIR=/home/user/runs APEX_MEMORY_DIR=/home/user/.apex/memory

# Hugging Face runs Docker Spaces as uid 1000; never as root.
RUN useradd -m -u 1000 user
USER user
WORKDIR /home/user/app

# Only the dashboard's extra ([server]); no computer-use or desktop packages.
COPY --chown=user pyproject.toml LICENSE README.md ./
COPY --chown=user apex ./apex
RUN pip install --user ".[server]"
COPY --chown=user start.sh ./

EXPOSE 7860
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:7860/api/health')" || exit 1
CMD ["sh", "start.sh"]
