"""A short list of MCP servers worth adding, so ``apex tools add <name>`` needs no command line.

Data only: the entries are the reference servers in github.com/modelcontextprotocol/servers
(MIT), started the way their READMEs say, plus DeepSeek Harness's computer-use server, started the
way DeepSeek's computer-use guide says, and a few widely used servers their makers publish
(Microsoft's Playwright, Brave Search, Docker's MCP Toolkit, Postgres MCP Pro), each started the way
its own README says. APEX doesn't ship or copy them: ``npx`` (Node.js) or ``uvx`` (uv) downloads the
server the first time it starts, then runs it from their cache.

A server that wants a key (``secret``) gets it from the encrypted sign-in store in
:mod:`apex.tools.connect` as it starts, never from ``mcp.json``.

``trust`` lists the tools that only read, which run without asking; everything else (writing a
file, a commit, storing a memory, fetching a web page) asks you first.
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Entry:
    name: str
    what: str
    runner: str                     # npx | uvx | dsh | docker (an app you install yourself)
    package: str
    extra: tuple[str, ...] = ()     # the server's own flags, after the package
    needs: str = ""                 # folder | repo: the argument the user must give
    network: bool = False           # the server itself reaches the internet
    trust: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    readme: str = ""
    secret: str = ""                # the variable that holds its key, kept in the encrypted store
    secret_help: str = ""           # where to get that key


REPO = "https://github.com/modelcontextprotocol/servers/tree/main/src"

CATALOGUE: dict[str, Entry] = {e.name: e for e in (
    Entry("filesystem", "Read, search and (with your yes) write files, only inside the folder you name",
          "npx", "@modelcontextprotocol/server-filesystem", needs="folder",
          trust=("read_*", "list_*", "directory_tree", "search_files", "get_file_info"),
          readme=f"{REPO}/filesystem"),
    Entry("fetch", "Fetch a web page and turn it into Markdown for the agents",
          "uvx", "mcp-server-fetch", network=True, readme=f"{REPO}/fetch"),
    Entry("git", "Status, diffs, log and (with your yes) commits in one git repo",
          "uvx", "mcp-server-git", needs="repo",
          trust=("git_status", "git_diff*", "git_log", "git_show", "git_branch"), readme=f"{REPO}/git"),
    Entry("memory", "A knowledge graph the agents can keep notes in, stored next to APEX's memory",
          "npx", "@modelcontextprotocol/server-memory",
          trust=("read_graph", "search_nodes", "open_nodes"), readme=f"{REPO}/memory"),
    Entry("sequential-thinking", "Lets an agent think through a hard problem step by step",
          "npx", "@modelcontextprotocol/server-sequential-thinking",
          trust=("sequentialthinking",), readme=f"{REPO}/sequentialthinking"),
    Entry("time", "The current time and time-zone conversions",
          "uvx", "mcp-server-time", trust=("get_current_time", "convert_time", "get_time_ago"), readme=f"{REPO}/time"),
    # DeepSeek Harness's own Computer Use server (Windows 11 x64 / macOS 14+). Not downloaded by
    # APEX: you install the DeepSeek Harness app and its dsh command. DSH asks before it touches each
    # app (DSH_CUA_CONSENT=elicit), and APEX asks before every action too (no trusted tools).
    Entry("deepseek-computer", "DeepSeek's computer-use server: sees and drives your screen (each app asks first)",
          "dsh", "--profile cua-mcp", env={"DSH_CUA_CONSENT": "elicit"},
          readme="https://api-docs.deepseek.com/guides/computer_use/"),
    # Microsoft's browser server: it reads pages from their accessibility tree. Looking reads only;
    # clicking, typing and going to a page ask first.
    Entry("playwright", "Microsoft's browser control: open pages, read them, click and type (each action asks)",
          "npx", "@playwright/mcp@latest", network=True,
          trust=("browser_snapshot", "browser_take_screenshot", "browser_console_messages",
                 "browser_network_requests"),
          readme="https://github.com/microsoft/playwright-mcp"),
    Entry("brave-search", "Brave Search: web, news, image and local results (needs a free Brave key)",
          "npx", "@brave/brave-search-mcp-server", extra=("--transport", "stdio"), network=True,
          secret="BRAVE_API_KEY", secret_help="Get a key: https://api-dashboard.search.brave.com/app/keys",
          readme="https://github.com/brave/brave-search-mcp-server"),
    # Postgres MCP Pro in restricted mode: SQL is read-only, and running any SQL still asks.
    Entry("postgres", "A Postgres database: schemas, read-only SQL, query plans and health checks",
          "uvx", "postgres-mcp", extra=("--access-mode=restricted",),
          trust=("list_schemas", "list_objects", "get_object_details", "get_top_queries",
                 "analyze_workload_indexes", "analyze_query_indexes", "analyze_db_health"),
          secret="DATABASE_URI", secret_help="Paste the connection address: postgresql://user:password@host:5432/db",
          readme="https://github.com/crystaldba/postgres-mcp"),
    # Docker's own gateway (Docker Desktop's MCP Toolkit): the servers you turn on there, each in a
    # container. Every call asks, since they can be anything.
    Entry("docker", "Docker's MCP Toolkit: every server you turned on in Docker Desktop, each in a container",
          "docker", "mcp gateway run", network=True, readme="https://github.com/docker/mcp-gateway"),
)}

INSTALL_HINT = {
    "npx": "Node.js isn't installed (no npx). Get the LTS from https://nodejs.org, then run this again.",
    "uvx": "uv isn't installed (no uvx). Install it: pip install uv (or see https://docs.astral.sh/uv/), "
           "then run this again.",
    "dsh": "The dsh command isn't installed. Get DeepSeek Harness from https://www.deepseek.com/en/harness "
           "(Windows 11 or macOS 14+), open it, choose Manage dsh Command... > Install, check with "
           "dsh --version, then run this again.",
    "docker": "Docker isn't installed (no docker). Get Docker Desktop 4.59 or newer from "
              "https://www.docker.com/products/docker-desktop/, turn on its MCP Toolkit, then run this again.",
}


def missing_runner(entry: Entry) -> str:
    """Why this server can't start on this machine, or "" when its runner is there."""
    return "" if shutil.which(entry.runner) else INSTALL_HINT[entry.runner]


def build(name: str, target: str = "") -> dict[str, Any]:
    """The ``mcpServers`` entry for a catalogue server, as its README starts it."""
    entry = CATALOGUE.get(name)
    if entry is None:
        raise ValueError(f"{name} isn't in the catalogue. See: apex tools catalogue")
    if entry.runner == "npx":
        args = ["-y", entry.package]
    elif entry.runner in ("dsh", "docker"):
        args = entry.package.split()
    else:
        args = [entry.package]
    args += list(entry.extra)
    env = dict(entry.env)
    if entry.needs:
        if not target:
            kind = "a folder" if entry.needs == "folder" else "a git repo folder"
            raise ValueError(f"{name} needs {kind}: apex tools add {name} <path>")
        p = Path(target).expanduser().resolve()
        if not p.is_dir():
            raise ValueError(f"No folder at {p}.")
        if entry.needs == "repo" and not (p / ".git").exists():
            raise ValueError(f"{p} isn't a git repo (no .git in it).")
        from apex.workspace import rules
        if rules.is_system_path(p) or p == Path.home().resolve() or p.parent == p:
            raise ValueError(f"Name a project folder, not {p}: the server can touch everything under it.")
        args += [str(p)] if entry.needs == "folder" else ["--repository", str(p)]
    elif target:
        raise ValueError(f"{name} takes no folder.")
    if name == "memory":
        from apex.memory.store import default_memory_dir
        env["MEMORY_FILE_PATH"] = str(Path(default_memory_dir()).expanduser().parent / "mcp-memory.jsonl")
    command = entry.runner
    if entry.runner == "dsh" and os.name == "nt":
        command, args = "cmd", ["/c", "dsh", *args]     # dsh is a .cmd shim on Windows (DeepSeek's docs)
    cfg: dict[str, Any] = {"command": command, "args": args}
    if env:
        cfg["env"] = env
    if entry.trust:
        cfg["trust"] = list(entry.trust)
    if entry.network:
        cfg["network"] = True
    return cfg


def rows() -> list[dict[str, Any]]:
    """The catalogue for display: name, what it does, its runner and whether that runner is here."""
    return [{"name": e.name, "what": e.what, "runner": e.runner, "ready": not missing_runner(e),
             "needs": e.needs, "network": e.network, "readme": e.readme, "secret": e.secret,
             "secret_help": e.secret_help} for e in CATALOGUE.values()]


def offline() -> bool:
    return os.environ.get("APEX_OFFLINE", "").strip() not in ("", "0")
