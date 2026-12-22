"""Connectors, against a fake service on this machine: metadata, registration, sign-in page and tokens."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from apex.tools import connect, mcp_client

pytest.importorskip("httpx")


@pytest.fixture(autouse=True)
def own_store(tmp_path, monkeypatch):
    monkeypatch.setenv("APEX_MEMORY_DIR", str(tmp_path / ".apex" / "memory"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("APEX_OFFLINE", raising=False)


@pytest.fixture
def service():
    seen: dict = {"codes": {}, "forms": [], "issuer": None, "refuse": False}

    class H(BaseHTTPRequestHandler):
        def reply(self, data, code=200):
            body = json.dumps(data).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/.well-known/oauth-protected-resource/mcp":
                return self.reply({"resource": base + "/mcp", "authorization_servers": [base + "/"],
                                   "scopes_supported": ["read"]})
            if self.path == "/.well-known/oauth-authorization-server":
                return self.reply({"issuer": seen["issuer"] or base, "authorization_endpoint": base + "/authorize",
                                   "token_endpoint": base + "/token", "registration_endpoint": base + "/register",
                                   "token_endpoint_auth_methods_supported": ["none"]})
            self.reply({}, 404)

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"])).decode()
            if self.path == "/register":
                seen["registered"] = json.loads(body)
                return self.reply({"client_id": "made-here", "token_endpoint_auth_method": "none"}, 201)
            form = {k: v[0] for k, v in parse_qs(body).items()}
            seen["forms"].append(form)
            if seen["refuse"]:
                return self.reply({"error": "invalid_grant"}, 400)
            if form["grant_type"] == "authorization_code":
                made = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=")
                if seen["codes"].get(form["code"]) != made.decode():
                    return self.reply({"error": "invalid_grant"}, 400)
            self.reply({"access_token": f"access-{len(seen['forms'])}", "refresh_token": "again", "expires_in": 3600})

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    base = f"http://127.0.0.1:{srv.server_port}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    seen["base"] = base
    yield seen
    srv.shutdown()
    srv.server_close()


def browser(seen, **change):
    """Someone who signs in and says yes: the page sends them back with a code."""
    def go(url):
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        seen["asked"] = q
        seen["codes"]["the-code"] = q["code_challenge"]
        back = {"code": "the-code", "state": q["state"], **change}
        with urllib.request.urlopen(q["redirect_uri"] + "?" + urlencode(back)) as r:
            assert b"APEX" in r.read()
    return go


def conn(seen, **kw):
    return connect.Connector("fake", "A fake", seen["base"] + "/mcp", **kw)


def test_signing_in_registers_apex_and_keeps_the_token(service):
    c = conn(service)
    connect.sign_in(c, open_browser=browser(service), port=0)
    assert service["registered"]["client_name"] == "APEX"
    assert service["asked"]["code_challenge_method"] == "S256" and service["asked"]["scope"] == "read"
    assert service["asked"]["resource"] == c.url == service["forms"][0]["resource"]
    assert connect.bearer("fake", c.url) == "access-1" and len(service["forms"]) == 1
    if os.name == "nt":
        assert b"access-1" not in connect.store_path().read_bytes()      # encrypted for this Windows account
    else:
        assert connect.store_path().stat().st_mode & 0o077 == 0


def test_a_run_out_token_is_renewed_quietly_and_a_dead_one_says_what_to_do(service):
    c = conn(service)
    connect.sign_in(c, open_browser=browser(service), port=0)
    old = connect._load()["fake"]
    connect._keep("fake", {**old, "until": 1})
    assert connect.bearer("fake", c.url) == "access-2"
    assert service["forms"][-1]["grant_type"] == "refresh_token"
    assert connect.bearer("fake", c.url) == "access-2" and len(service["forms"]) == 2      # kept
    connect._keep("fake", {**old, "until": 1})
    service["refuse"] = True
    with pytest.raises(connect.SignInNeeded, match="apex connectors fake"):
        connect.bearer("fake", c.url)


def test_a_token_only_goes_to_the_address_it_was_made_for(service):
    c = conn(service)
    connect.use_token(c, "secret")
    assert connect.bearer("fake", c.url) == "secret"
    with pytest.raises(connect.SignInNeeded):
        connect.bearer("fake", "https://elsewhere.example/mcp")
    connect.forget("fake")
    with pytest.raises(connect.SignInNeeded):
        connect.bearer("fake", c.url)


def test_an_answer_with_the_wrong_state_is_not_taken(service):
    def forged(url):
        with pytest.raises(urllib.error.HTTPError):
            browser(service, state="guess")(url)
    with pytest.raises(ValueError, match="Nobody finished"):
        connect.sign_in(conn(service), open_browser=forged, port=0, wait=0.3)
    assert connect._load() == {}


def test_saying_no_connects_nothing(service):
    with pytest.raises(ValueError, match="access_denied"):
        connect.sign_in(conn(service), open_browser=browser(service, code="", error="access_denied"), port=0)
    assert connect._load() == {}


def test_details_naming_another_issuer_are_refused(service):
    service["issuer"] = "https://evil.example"
    with pytest.raises(ValueError, match="different issuer"):
        connect.sign_in(conn(service), open_browser=browser(service), port=0)


def test_your_own_app_is_asked_for_once(service):
    c = conn(service, how="app", app="group")
    with pytest.raises(ValueError, match="app of your own"):
        connect.sign_in(c, open_browser=browser(service), port=0)
    connect.sign_in(c, open_browser=browser(service), app=("my-id", "my-secret"), port=0)
    assert service["forms"][-1]["client_id"] == "my-id" and service["forms"][-1]["client_secret"] == "my-secret"
    assert connect.saved_app(c)
    connect.sign_in(c, open_browser=browser(service), port=0)
    assert service["forms"][-1]["client_id"] == "my-id" and "registered" not in service


def test_the_list_is_safe_and_shows_what_is_connected():
    for c in connect.CONNECTORS.values():
        assert c.url.startswith("https://") and c.how in ("open", "browser", "app", "token")
        assert c.help or c.how in ("open", "browser")
    gmail = mcp_client.Server("gmail", url="x", trust=list(connect.CONNECTORS["gmail"].trust))
    assert gmail.trusted("search_threads") and gmail.trusted("get_message")
    for tool in ("send_message", "reply", "forward", "create_draft", "trash_thread", "create_filter"):
        assert not gmail.trusted(tool)
    drive = mcp_client.Server("d", url="x", trust=list(connect.CONNECTORS["google-drive"].trust))
    assert drive.trusted("read_file_content")
    assert not drive.trusted("share_file") and not drive.trusted("request_access")
    assert "trust" not in connect.entry(connect.CONNECTORS["stripe"])
    mcp_client.add_entry("context7", connect.entry(connect.CONNECTORS["context7"]))
    mcp_client.add_entry("notion", connect.entry(connect.CONNECTORS["notion"]))
    rows = {line.split()[0]: line for line in connect.describe().splitlines() if line.startswith("  ")}
    assert "connected" in rows["context7"] and "sign in here" in rows["notion"] and "connected" not in rows["gmail"]


def test_the_desk_lists_them_or_connects_the_one_you_name():
    from apex.desk import route
    assert route.plan("/connectors").argv == ["connectors"]
    assert route.plan("/connectors notion").argv == ["connectors", "notion"]
    assert route.plan("/connectors notion --off").argv == ["connectors", "notion", "--off"]


def test_connecting_and_disconnecting_from_the_terminal(monkeypatch, capsys):
    from apex import cli
    parse = cli._build_parser().parse_args
    monkeypatch.setattr(mcp_client, "list_tools", lambda name, fresh=False: [{"name": "a", "trusted": True}])
    cli.cmd_connectors(parse(["connectors", "deepwiki"]))
    assert "deepwiki: 1 tools, 0 of them ask" in capsys.readouterr().out
    assert mcp_client.servers()["deepwiki"].connector == ""
    cli.cmd_connectors(parse(["connectors", "deepwiki", "--off"]))
    assert mcp_client.servers() == {}
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    with pytest.raises(SystemExit):                          # a key is typed in a terminal, never piped or a flag
        cli.cmd_connectors(parse(["connectors", "github"]))
    if os.name == "nt":
        with open(os.devnull) as nul:                        # says it's a terminal, and nobody is there
            monkeypatch.setattr("sys.stdin", nul)
            assert nul.isatty() and not cli._real_terminal()
    monkeypatch.setenv("APEX_OFFLINE", "1")
    with pytest.raises(SystemExit):
        cli.cmd_connectors(parse(["connectors", "deepwiki"]))
    assert mcp_client.servers() == {}
