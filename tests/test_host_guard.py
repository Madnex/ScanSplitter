"""Local mode rejects requests addressed to non-loopback host names (DNS rebinding)."""

from fastapi.testclient import TestClient

from scansplitter.api import _host_name, app


def test_host_name_parsing():
    assert _host_name("localhost:8000") == "localhost"
    assert _host_name("127.0.0.1") == "127.0.0.1"
    assert _host_name("[::1]:8000") == "::1"
    assert _host_name("Evil.Example:80") == "evil.example"


def test_local_mode_rejects_foreign_host(monkeypatch):
    monkeypatch.setenv("SCANSPLITTER_LOCAL_MODE", "1")
    client = TestClient(app)
    assert client.get("/api/capabilities", headers={"host": "evil.example:8000"}).status_code == 400
    assert client.get("/api/capabilities", headers={"host": "localhost:8000"}).status_code == 200
    assert client.get("/api/capabilities", headers={"host": "127.0.0.1:8000"}).status_code == 200


def test_remote_mode_accepts_any_host(monkeypatch):
    monkeypatch.setenv("SCANSPLITTER_LOCAL_MODE", "0")
    client = TestClient(app)
    assert client.get("/api/capabilities", headers={"host": "nas.lan:8000"}).status_code == 200
