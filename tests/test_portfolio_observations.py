import hashlib
from pathlib import Path

import pytest

from portfolio_observations import (
    MAX_EVIDENCE_CHARS,
    normalize_observation,
)


ROOT = Path(__file__).parents[1]
MIGRATION = ROOT / "migrations" / "058_create_portfolio_observations.sql"


def _raw(**overrides):
    value = {
        "fund_key": "North Star Ventures",
        "startup_key": "Acme Robotics",
        "presence_status": "observed",
        "review_status": "unreviewed",
        "source_url": "https://example.com/portfolio#acme",
        "evidence_quote": "Acme Robotics appears in the portfolio.",
        "first_seen": "2026-10-01T10:00:00+02:00",
        "last_seen": "2026-10-02T10:00:00+02:00",
        "last_checked": "2026-10-03T10:00:00+02:00",
    }
    value.update(overrides)
    return value


def test_normalization_is_deterministic_and_observation_key_is_idempotent():
    first = normalize_observation(_raw())
    second = normalize_observation(
        _raw(source_url="HTTPS://EXAMPLE.COM:443/a/../portfolio#acme")
    )

    assert first == second
    assert first["observation_key"] == second["observation_key"]
    assert first["source_url"] == "https://example.com/portfolio"


def test_equivalent_urls_canonicalize_default_ports_dot_segments_and_encoding():
    canonical = normalize_observation(
        _raw(source_url="https://example.com/~investor/portfolio?tag=~")
    )
    equivalent = normalize_observation(
        _raw(source_url="HTTPS://EXAMPLE.COM:443/a/../%7Einvestor/portfolio?tag=%7e#ignored")
    )

    assert equivalent["source_url"] == canonical["source_url"]
    assert equivalent["observation_key"] == canonical["observation_key"]


def test_canonicalization_preserves_empty_segments_and_is_idempotent():
    raw_url = "https://example.com/a//./b/../c"
    first = normalize_observation(_raw(source_url=raw_url))
    second = normalize_observation(_raw(source_url=first["source_url"]))

    assert first["source_url"] == "https://example.com/a//c"
    assert second == first


def test_distinct_empty_segments_do_not_collide():
    single = normalize_observation(_raw(source_url="https://example.com/a/b"))
    doubled = normalize_observation(_raw(source_url="https://example.com/a//b"))

    assert single["source_url"] != doubled["source_url"]
    assert single["observation_key"] != doubled["observation_key"]


@pytest.mark.parametrize(
    "source_url",
    [
        "https://example.com/%",
        "https://example.com/%zz",
        "https://example.com:bad/path",
        "https://example.com:65536/path",
        "https://user:pass@example.com/path",
        "https://[not-an-ip]/path",
        "https://example.com/path with spaces",
        "ftp://example.com/path",
    ],
)
def test_malformed_or_unsupported_urls_are_rejected(source_url):
    with pytest.raises(ValueError, match="source_url"):
        normalize_observation(_raw(source_url=source_url))


def test_absent_is_a_portfolio_observation_not_an_exit_signal():
    result = normalize_observation(_raw(presence_status="absent"))

    assert result["presence_status"] == "absent"
    assert "exit" not in result
    assert result["review_status"] == "unreviewed"


def test_not_observed_is_distinct_from_explicit_absence():
    absent = normalize_observation(_raw(presence_status="absent"))
    not_observed = normalize_observation(_raw(presence_status="not_observed"))

    assert absent["observation_key"] != not_observed["observation_key"]
    assert absent["presence_status"] != not_observed["presence_status"]


def test_timestamps_are_utc_aware_and_monotonic():
    result = normalize_observation(_raw())

    assert result["first_seen"] == "2026-10-01T08:00:00Z"
    assert result["last_seen"] == "2026-10-02T08:00:00Z"
    assert result["last_checked"] == "2026-10-03T08:00:00Z"

    precise = normalize_observation(
        _raw(
            first_seen="2026-10-01T10:00:00.123456+02:00",
            last_seen="2026-10-02T10:00:00.654321+02:00",
            last_checked="2026-10-03T10:00:00.999999+02:00",
        )
    )
    assert precise["first_seen"] == "2026-10-01T08:00:00.123456Z"
    assert precise["last_seen"] == "2026-10-02T08:00:00.654321Z"
    assert precise["last_checked"] == "2026-10-03T08:00:00.999999Z"

    with pytest.raises(ValueError, match="timezone"):
        normalize_observation(_raw(first_seen="2026-10-01T10:00:00"))
    with pytest.raises(ValueError, match="chronolog"):
        normalize_observation(_raw(last_seen="2026-09-30T10:00:00+02:00"))


def test_evidence_is_bounded_and_hashed():
    quote = "A" * MAX_EVIDENCE_CHARS
    result = normalize_observation(_raw(evidence_quote=quote))

    assert len(result["evidence_quote"]) == MAX_EVIDENCE_CHARS
    assert result["evidence_hash"] == hashlib.sha256(quote.encode()).hexdigest()

    exact_quote = "  Exact\n citation\twith spacing  "
    exact = normalize_observation(_raw(evidence_quote=exact_quote))
    assert exact["evidence_quote"] == exact_quote
    assert exact["evidence_hash"] == hashlib.sha256(exact_quote.encode()).hexdigest()
    with pytest.raises(ValueError, match="preuve"):
        normalize_observation(_raw(evidence_quote="A" * (MAX_EVIDENCE_CHARS + 1)))


def test_invalid_status_review_and_url_are_rejected():
    with pytest.raises(ValueError, match="presence_status"):
        normalize_observation(_raw(presence_status="exited"))
    with pytest.raises(ValueError, match="review_status"):
        normalize_observation(_raw(review_status="approved"))
    with pytest.raises(ValueError, match="URL"):
        normalize_observation(_raw(source_url="javascript:alert(1)"))


def test_migration_is_a_rls_on_zero_policy_sidecar_only():
    sql = MIGRATION.read_text()
    lowered = sql.lower()

    assert "create table portfolio_observations" in lowered
    assert "alter table portfolio_observations enable row level security" in lowered
    assert "create policy" not in lowered
    assert "funding_rounds" not in lowered
    assert "acquisitions" not in lowered
    for required in (
        "fund_key", "startup_key", "presence_status", "review_status",
        "first_seen", "last_seen", "last_checked", "source_url",
        "evidence_quote", "evidence_hash", "observation_key",
    ):
        assert required in lowered
    assert "char_length(btrim(evidence_quote)) between 1 and 2000" in lowered
    assert "presence_status in ('observed', 'absent', 'not_observed')" in lowered
    assert "review_status in ('unreviewed', 'reviewed', 'accepted', 'rejected')" in lowered
    assert "-- 058:" in lowered
    assert "source_url <> btrim(source_url)" not in lowered
    assert "char_length(source_url) between 1 and 4096" in lowered
    assert "evidence_hash = encode(digest" not in lowered
    assert "writer contract" in lowered
