# Contributing

Use Python 3.11 or newer. From a checkout, run

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
python -m pytest -q
ctxproxy eval --out /tmp/ctxproxy-eval.json
```

The default suite uses in-process HTTP. Where loopback sockets are available, also run `CTXPROXY_TEST_TCP=1 python -m pytest -q tests/test_proxy.py`. Neither test mode requires a provider key.

For a bug, include the Python version, policy, thresholds and a minimal synthetic conversation. See [security guidance](SECURITY.md) before sharing logs. Submit focused pull requests with regression tests. Preserve user text, tool pairing, thinking blocks and cache markers. For compression changes, compare both baselines at the same thresholds and report prompt size, recall, prefix changes and latency. Mention any regressions. A string-presence check alone cannot establish task success.

The [MIT license](LICENSE) covers this project.
