"""apex network: programs and the places they talk to, read from Windows' own tables."""
import sys

import pytest

from apex.tools import network


def conn(program, remote, rport=443, state=5, local="192.168.1.5", lport=50000, pid=10):
    return {"pid": pid, "program": program, "state": state, "local": local, "lport": lport,
            "remote": remote, "rport": rport}


RAW = {"tcp": [conn("chrome", "140.82.112.3"), conn("chrome", "140.82.112.3", lport=50001),
               conn("python", "127.0.0.1", 8678), conn("printer", "192.168.1.9", 9100),
               conn("", "2606:4700::1111", pid=77),
               conn("node", "0.0.0.0", 0, state=2, local="0.0.0.0", lport=3000),
               conn("ollama", "0.0.0.0", 0, state=2, local="127.0.0.1", lport=11434)],
       "dns": [{"name": "github.com", "address": "140.82.112.3"}],
       "adapters": [{"name": "Wi-Fi", "address": "192.168.1.5", "gateway": "192.168.1.1"}]}


def test_connections_become_links_with_names_and_places():
    pic = network.read(RAW)
    assert pic.links[network.Link("chrome", "github.com", 443, "internet")] == 2
    assert network.Link("printer", "192.168.1.9", 9100, "home network") in pic.links
    assert network.Link("process 77", "2606:4700::1111", 443, "internet") in pic.links
    assert pic.open_ports == [("node", 3000)]            # ollama only answers this PC
    out = network.text(pic)
    assert "github.com:443  x2" in out and "router 192.168.1.1" in out and "8678" not in out
    assert "8678" in network.text(pic, everything=True)


def test_an_empty_answer_is_a_quiet_network():
    out = network.text(network.read({"tcp": None, "dns": None, "adapters": None}))
    assert "Internet: nothing right now" in out


def test_names_are_looked_up_only_for_bare_addresses():
    asked = []

    def lookup(address):
        asked.append(address)
        if address != "192.168.1.9":
            raise OSError("no such host")
        return "printer.lan"

    pic = network.with_names(network.read(RAW), lookup)
    assert network.Link("printer", "printer.lan", 9100, "home network") in pic.links
    assert sorted(asked) == ["192.168.1.9", "2606:4700::1111"]       # not github.com, not this PC


def test_watch_reports_what_opened_and_closed():
    now = [0.0]
    later = {**RAW, "tcp": [conn("curl", "1.1.1.1")]}
    answers = iter([RAW, later])
    seen = list(network.watch(3, 3, source=lambda: next(answers), clock=lambda: now[0],
                              sleep=lambda s: now.__setitem__(0, now[0] + s)))
    assert ("opened", network.Link("curl", "1.1.1.1", 443, "internet")) in seen
    assert ("closed", network.Link("chrome", "github.com", 443, "internet")) in seen


def test_the_map_is_one_offline_page_and_escapes_names(tmp_path):
    raw = {**RAW, "tcp": [conn("<script>x", "140.82.112.3")]}
    page = network.save_map(network.read(raw), tmp_path / "a" / "map.html").read_text(encoding="utf-8")
    assert "github.com" in page and "<script" not in page and "src=" not in page


@pytest.mark.skipif(sys.platform == "win32", reason="says so only where it can't run")
def test_other_systems_are_told_plainly():
    with pytest.raises(RuntimeError, match="Windows only"):
        network.snapshot()
