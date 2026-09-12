import pytest

from ctxproxy.pricing import Usage, blended_input_rate, input_cost_usd, price_for


def test_price_lookup_tolerates_suffixes_and_falls_back():
    assert price_for("claude-opus-5").input == 5.0
    assert price_for("claude-opus-5-20260401").input == 5.0
    assert price_for("anthropic.claude-sonnet-5-v1").input == 2.0
    assert price_for("unknown-model") == price_for("claude-sonnet-5")
    assert price_for(None) == price_for("claude-sonnet-5")


def test_usage_math():
    u = Usage.from_api({"input_tokens": 100, "cache_read_input_tokens": 900, "cache_creation_input_tokens": 0, "output_tokens": 5})
    assert u.prompt_tokens == 1000
    assert u.cache_hit_ratio == pytest.approx(0.9)
    # sonnet 5: 100 * $2 + 900 * $0.2 per 1M
    assert input_cost_usd("claude-sonnet-5", u) == pytest.approx((100 * 2.0 + 900 * 0.2) / 1e6)
    # blended rate is far below full input price when the cache is hot
    assert blended_input_rate("claude-sonnet-5", u) < 2.0 / 1e6 * 0.4


def test_usage_merge_takes_max_of_each_field():
    a = Usage(input_tokens=10)
    a.merge(Usage(output_tokens=7))
    a.merge(Usage(output_tokens=3, cache_read_input_tokens=5))
    assert (a.input_tokens, a.output_tokens, a.cache_read_input_tokens) == (10, 7, 5)
