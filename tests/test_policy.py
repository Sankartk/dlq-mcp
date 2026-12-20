from __future__ import annotations

import pytest

from dlq_mcp.policy import (
    MAX_UNTRUSTED_CHARS,
    DryRunLedger,
    PolicyError,
    ReplayLimits,
    check_live_replay_args,
    clean_untrusted,
    confirmation_text,
    sanitise_group,
)


def test_clean_strips_control_and_bidi_characters() -> None:
    dirty = "KeyError\x00: bad\u202e value\u200b\n\nnext"
    assert clean_untrusted(dirty) == "KeyError: bad value next"


def test_clean_caps_length_and_marks_truncation() -> None:
    out = clean_untrusted("x" * 5000)
    assert out is not None and len(out) == MAX_UNTRUSTED_CHARS and out.endswith("…")


def test_clean_passes_none_through() -> None:
    assert clean_untrusted(None) is None


def test_sanitise_group_only_touches_untrusted_fields() -> None:
    g = {"key": "k\u202e", "errorSignature": "a\u202eb", "shape": "s", "count": 3}
    out = sanitise_group(g)
    assert out["errorSignature"] == "ab"
    assert out["key"] == "k\u202e"  # identifiers are passed through unchanged
    assert out["count"] == 3


@pytest.mark.parametrize(("rate", "n"), [(0, 10), (-1, 10), (5.01, 10), (1, 0), (1, 101), (1, -5)])
def test_live_replay_args_out_of_range_are_refused(rate: float, n: int) -> None:
    with pytest.raises(PolicyError):
        check_live_replay_args(ReplayLimits(), rate, n)


def test_live_replay_args_at_the_limits_are_allowed() -> None:
    check_live_replay_args(ReplayLimits(), 5.0, 100)
    check_live_replay_args(ReplayLimits(), 0.1, 1)


def test_ledger_requires_a_dry_run_first() -> None:
    with pytest.raises(PolicyError, match="dry run"):
        DryRunLedger().check("q", "g")


def test_ledger_dry_run_expires() -> None:
    now = [0.0]
    ledger = DryRunLedger(ReplayLimits(dry_run_valid_for_s=60), clock=lambda: now[0])
    ledger.record("q", "g")
    now[0] = 59
    ledger.check("q", "g")
    now[0] = 61
    with pytest.raises(PolicyError, match="too old"):
        ledger.check("q", "g")


def test_ledger_is_per_group_and_single_use() -> None:
    ledger = DryRunLedger()
    ledger.record("q", "g1")
    with pytest.raises(PolicyError):
        ledger.check("q", "g2")
    ledger.consume("q", "g1")
    with pytest.raises(PolicyError):
        ledger.check("q", "g1")


def test_confirmation_text_is_built_from_sanitised_text() -> None:
    text = confirmation_text(
        "q", {"key": "g", "pending": 4, "errorSignature": "evil\u202e" + "y" * 500}, 1.0, 10
    )
    assert "\u202e" not in text and "untrusted" in text and len(text) < 400
