import json

from ctxproxy import attribution


def test_transcript_lookup(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    d = tmp_path / "projects" / "-Users-me-Projects-my-app"
    d.mkdir(parents=True)
    lines = [
        {"type": "mode", "sessionId": "abc"},
        {"type": "user", "cwd": "/Users/me/Projects/my-app", "sessionId": "abc",
         "message": {"role": "user", "content": "<system-reminder>ignored</system-reminder>"}},
        {"type": "user", "cwd": "/Users/me/Projects/my-app", "sessionId": "abc",
         "message": {"role": "user", "content": "Fix the flaky login test"}},
    ]
    (d / "abc.jsonl").write_text("\n".join(json.dumps(l) for l in lines))
    attribution._cache.clear()
    assert attribution.labels("abc", {"messages": []}) == ("my-app", "Fix the flaky login test")


def test_request_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    attribution._cache.clear()
    body = {"system": "x\n - Primary working directory: /srv/repo/web\n",
            "messages": [{"role": "user", "content": [{"type": "text", "text": "<system-reminder>a</system-reminder>\nAdd dark mode"}]}]}
    assert attribution.labels("nope", body) == ("web", "Add dark mode")
    assert attribution.labels("nope", {"messages": []}) == (None, None)
