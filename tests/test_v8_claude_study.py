"""Offline checks for the Claude Code benchmark. Never invoke the CLI in tests."""

import json
from unittest.mock import Mock

import pytest

from benchmarks.v8 import claude_study as study


def test_subscription_rejects_api_override(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake")
    with pytest.raises(RuntimeError, match="overrides"):
        study.subscription()


def test_subscription_requires_claude_login(monkeypatch):
    for k in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(
        study.subprocess,
        "check_output",
        lambda *a, **kw: b'{"loggedIn":true,"authMethod":"api_key"}',
    )
    with pytest.raises(RuntimeError, match="subscription"):
        study.subscription()


def test_cli_receives_only_prompt_and_images(monkeypatch):
    model = "claude-sonnet-5-5"
    output = [
        {"type": "system", "subtype": "init", "apiKeySource": "none"},
        {"type": "result", "modelUsage": {model: {}}, "result": "{}"},
    ]
    command = Mock(return_value=Mock(returncode=0, stdout="\n".join(map(json.dumps, output))))
    monkeypatch.setattr(study.subprocess, "run", command)
    assert study.infer(model, "overview", [("grid", b"png")]) == "{}"
    args = command.call_args.args[0]
    assert args[args.index("--tools") + 1] == ""
    assert "--restricted" in args and "--strict-mcp-config" in args
    content = json.loads(command.call_args.kwargs["input"])["message"]["content"]
    assert [c.get("text") for c in content] == ["overview", "grid", None]
    assert content[-1]["source"]["data"] == "cG5n"


def test_reuse_only_identical_validated_calls(monkeypatch, tmp_path):
    infer = Mock(side_effect=["{}", '{"prints":[]}', '{"prints":[]}'])
    monkeypatch.setattr(study, "infer", infer)
    call = study.call_adapter(tmp_path)

    def overview(model):
        return call(
            "overview",
            model,
            "prompt",
            [("overview", b"png")],
            None,
            None,
            lambda r: study.gz.parse_overview(r, 100, 100),
        )

    with pytest.raises(study.gz.GridZoomError):
        overview("anthropic/claude-haiku-5.5")
    assert not overview("anthropic/claude-haiku-5.5")[1].cached
    assert overview("anthropic/claude-haiku-5.5")[1].cached
    assert not overview("anthropic/claude-opus-5.5")[1].cached
    assert infer.call_count == 3
