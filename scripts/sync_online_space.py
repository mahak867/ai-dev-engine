#!/usr/bin/env python3
"""
Sync APEX online (deploy/hf-space + the apex package) to your private Hugging Face Space.

Run by .github/workflows/deploy-space.yml (workflow_dispatch only), or by hand:

    pip install huggingface_hub
    HF_TOKEN=hf_... python scripts/sync_online_space.py --space mahak867/apex

The Space must already exist (create it yourself, private, Docker SDK: docs/online.md).
This script never creates a Space, never changes its visibility and never uploads .env or keys.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPACE_FILES = ROOT / "deploy" / "hf-space"
PACKAGE = ["pyproject.toml", "LICENSE", "apex"]
SPACE_RE = re.compile(r"^[A-Za-z0-9][\w.-]{0,95}/[A-Za-z0-9][\w.-]{0,95}$")
_SKIP = shutil.ignore_patterns("__pycache__", "*.pyc", ".env", ".env.*", "*.key", "keys.env")


def stage(dest: Path, root: Path = ROOT) -> list[str]:
    """Copy what the Space needs into ``dest``; returns the relative paths, sorted."""
    dest.mkdir(parents=True, exist_ok=True)
    for rel in PACKAGE:
        src = root / rel
        if src.is_dir():
            shutil.copytree(src, dest / rel, ignore=_SKIP)
        elif src.is_file():
            shutil.copy2(src, dest / rel)
    for f in sorted((root / "deploy" / "hf-space").iterdir()):   # Dockerfile, README.md (the Space card), start.sh
        if f.is_file():
            shutil.copy2(f, dest / f.name)
    leaked = [p for p in dest.rglob("*") if p.name == ".env" or p.name.startswith(".env.") or p.name == "keys.env"]
    if leaked:
        raise SystemExit(f"refusing to upload {leaked}")
    return sorted(str(p.relative_to(dest)).replace("\\", "/") for p in dest.rglob("*") if p.is_file())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--space", default=os.environ.get("SPACE", "mahak867/apex"), help="owner/name of the Space")
    args = ap.parse_args()
    if not SPACE_RE.match(args.space):
        print(f"--space should look like owner/name, not {args.space!r}", file=sys.stderr)
        return 2
    token = os.environ.get("HF_TOKEN")
    if not token:
        print("Set HF_TOKEN (a write token from https://huggingface.co/settings/tokens).", file=sys.stderr)
        return 2
    from huggingface_hub import HfApi

    api = HfApi(token=token)
    with tempfile.TemporaryDirectory() as tmp:
        files = stage(Path(tmp))
        print(f"Uploading {len(files)} files to spaces/{args.space}")
        # Space must exist already: the repo lookup fails loudly instead of creating a public one.
        api.repo_info(args.space, repo_type="space")
        api.upload_folder(folder_path=tmp, repo_id=args.space, repo_type="space",
                          commit_message="Deploy APEX online", delete_patterns=["apex/**"])
    owner, name = args.space.split("/", 1)
    print(f"Done. It rebuilds now: https://huggingface.co/spaces/{args.space}")
    print(f"Then: apex online https://{owner.lower()}-{name.lower().replace('_', '-').replace('.', '-')}.hf.space")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
