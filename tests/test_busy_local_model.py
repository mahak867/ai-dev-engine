"""A local model too busy to answer the health check is slow, not missing."""
import socket

from apex.ai import provider


def test_a_busy_server_counts_and_a_missing_one_does_not(monkeypatch):
    monkeypatch.setattr(provider, "_local_probe", {})
    with socket.socket() as busy:                       # takes the call, never answers
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        assert provider.local_available(f"http://127.0.0.1:{busy.getsockname()[1]}/v1") is True
    with socket.socket() as gone:
        gone.bind(("127.0.0.1", 0))
        port = gone.getsockname()[1]
    assert provider.local_available(f"http://127.0.0.1:{port}/v1") is False
