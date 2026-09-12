from ctxproxy.tokens import DEFAULT_CHARS_PER_TOKEN, TokenEstimator, text_of


def test_text_of_flattens_blocks():
    content = [
        {"type": "text", "text": "hello"},
        {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "a.py"}},
        {"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": "body"}]},
    ]
    t = text_of(content)
    assert "hello" in t and "Read" in t and "a.py" in t and "body" in t


def test_estimate_uses_default_ratio_then_calibrates():
    est = TokenEstimator()
    assert est.estimate_text("x" * 360) == 100
    # provider billed 120 tokens for 360 chars -> ratio should move toward 3.0
    r = est.calibrate("m", 360, 120)
    assert 3.0 <= r < DEFAULT_CHARS_PER_TOKEN
    assert est.estimate_text("x" * 360, "m") > 100
    assert est.estimate_text("x" * 360, "other-model") == 100  # per-model


def test_calibration_is_clamped():
    est = TokenEstimator()
    assert est.calibrate("m", 10_000, 1) == 6.0
    est2 = TokenEstimator()
    assert est2.calibrate("m", 1, 10_000) == 2.0


def test_estimate_request_counts_all_parts():
    est = TokenEstimator()
    b = {"model": "m", "system": "s" * 36, "messages": [{"role": "user", "content": "u" * 36}],
         "tools": [{"name": "t", "input_schema": {}}]}
    assert est.estimate_request(b) > 10 + 10 + 4
