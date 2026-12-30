from __future__ import annotations

import unittest

from pydantic import ValidationError

from market_data.summary import (
    CURATED_TIMEZONES,
    DEFAULT_MARKET_TIMEZONE,
    DEFAULT_TIMEZONE_SLUG,
    RAW_TIMEFRAMES,
    RAW_TO_SUMMARY_TIMEFRAMES,
    SUMMARY_TIMEFRAMES,
    SUMMARY_TO_RAW_TIMEFRAME,
    TIMEFRAME_SPECS,
    SummaryAssignment,
    get_timeframe_spec,
    normalize_market_timezone,
    normalize_raw_timeframe,
    normalize_summary_timeframe,
    resolve_market_timezone,
    resolve_summary_assignments,
    slug_to_timezone,
    timezone_display_label,
    timezone_to_slug,
    validate_summary_assignment,
)


class TestSummaryTimeframesContract(unittest.TestCase):
    def test_canonical_round_trip_and_aliases(self) -> None:
        self.assertEqual(RAW_TIMEFRAMES, ("1Tick", "1Sec", "1Min"))
        self.assertEqual(
            SUMMARY_TIMEFRAMES,
            (
                "5Sec",
                "10Sec",
                "15Sec",
                "30Sec",
                "5Min",
                "10Min",
                "15Min",
                "30Min",
                "1Hour",
                "1Day",
                "1Week",
                "1Month",
            ),
        )

        for raw in RAW_TIMEFRAMES:
            self.assertEqual(normalize_raw_timeframe(raw), raw)
            self.assertEqual(normalize_raw_timeframe(raw.lower()), raw)
            self.assertEqual(normalize_raw_timeframe(f"  {raw.upper()}  "), raw)

        for raw_alias, expected_raw in (
            ("1t", "1Tick"),
            ("1tick", "1Tick"),
            ("1s", "1Sec"),
            ("1sec", "1Sec"),
            ("1m", "1Min"),
            ("1min", "1Min"),
        ):
            self.assertEqual(normalize_raw_timeframe(raw_alias), expected_raw)

        for summary in SUMMARY_TIMEFRAMES:
            self.assertEqual(normalize_summary_timeframe(summary), summary)
            self.assertEqual(normalize_summary_timeframe(summary.lower()), summary)
            spec = get_timeframe_spec(summary)
            self.assertEqual(spec.name, summary)
            self.assertEqual(spec.source_timeframe, SUMMARY_TO_RAW_TIMEFRAME[summary])

        for alias, expected in (
            ("5s", "5Sec"),
            ("5sec", "5Sec"),
            ("10s", "10Sec"),
            ("15s", "15Sec"),
            ("30s", "30Sec"),
            ("5m", "5Min"),
            ("5min", "5Min"),
            ("10m", "10Min"),
            ("15m", "15Min"),
            ("30m", "30Min"),
            ("1h", "1Hour"),
            ("1hr", "1Hour"),
            ("1hour", "1Hour"),
            ("1d", "1Day"),
            ("1day", "1Day"),
            ("1w", "1Week"),
            ("1wk", "1Week"),
            ("1week", "1Week"),
            ("1mo", "1Month"),
            ("1mon", "1Month"),
            ("1month", "1Month"),
        ):
            self.assertEqual(normalize_summary_timeframe(alias), expected)

    def test_timeframe_specs_lineage_and_sidecar_keys(self) -> None:
        self.assertEqual(RAW_TO_SUMMARY_TIMEFRAMES["1Tick"], ())
        self.assertEqual(
            RAW_TO_SUMMARY_TIMEFRAMES["1Sec"],
            ("5Sec", "10Sec", "15Sec", "30Sec"),
        )
        self.assertEqual(
            RAW_TO_SUMMARY_TIMEFRAMES["1Min"],
            ("5Min", "10Min", "15Min", "30Min", "1Hour", "1Day", "1Week", "1Month"),
        )
        self.assertEqual(tuple(TIMEFRAME_SPECS.keys()), SUMMARY_TIMEFRAMES)

        for tf in ("5Sec", "10Sec", "15Sec", "30Sec"):
            spec = TIMEFRAME_SPECS[tf]
            self.assertEqual(spec.kind, "subminute")
            self.assertIsNotNone(spec.bucket_us)
            self.assertEqual(spec.sidecar_join_keys, ("symbol", "started_at_utc", "session"))

        for tf in ("5Min", "10Min", "15Min", "30Min", "1Hour"):
            spec = TIMEFRAME_SPECS[tf]
            self.assertEqual(spec.kind, "intraday")
            self.assertIsNotNone(spec.bucket_us)
            self.assertEqual(spec.sidecar_join_keys, ("symbol", "started_at_utc", "session"))

        for tf, expected_kind in (("1Day", "daily"), ("1Week", "weekly"), ("1Month", "monthly")):
            spec = get_timeframe_spec(tf)
            self.assertEqual(spec.kind, expected_kind)
            self.assertIsNone(spec.bucket_us)
            self.assertEqual(spec.sidecar_join_keys, ("symbol", "date", "session"))

    def test_valid_summary_assignments_and_deduplication(self) -> None:
        a = validate_summary_assignment("1s", ["5s", "15Sec", "5Sec"])
        self.assertEqual(a.source_timeframe, "1Sec")
        self.assertEqual(a.target_timeframes, ("5Sec", "15Sec"))

        resolved = resolve_summary_assignments(
            {
                "1m": ["1h", "1d", "1wk", "1mo"],
                "1s": ["5s", "30s"],
            }
        )
        self.assertEqual(len(resolved), 2)
        # Canonical RAW_TIMEFRAMES ordering: 1Sec before 1Min
        self.assertEqual(resolved[0].source_timeframe, "1Sec")
        self.assertEqual(resolved[0].target_timeframes, ("5Sec", "30Sec"))
        self.assertEqual(resolved[1].source_timeframe, "1Min")
        self.assertEqual(
            resolved[1].target_timeframes, ("1Hour", "1Day", "1Week", "1Month")
        )

    def test_reject_invalid_assignments_and_chaining(self) -> None:
        # 1Tick has empty allowed-summary set
        with self.assertRaises((ValidationError, ValueError)) as ctx_tick:
            validate_summary_assignment("1Tick", ["5Sec"])
        self.assertIn("1Tick", str(ctx_tick.exception))

        # Summary-to-summary chaining rejected
        with self.assertRaises((ValidationError, ValueError)) as ctx_chain:
            validate_summary_assignment("5Min", ["1Hour"])
        self.assertIn("chaining", str(ctx_chain.exception).lower())

        # Cross-source mismatches rejected with allowed targets listed
        with self.assertRaises((ValidationError, ValueError)) as ctx_sec_min:
            validate_summary_assignment("1Sec", ["5Min"])
        self.assertIn("5Sec", str(ctx_sec_min.exception))

        with self.assertRaises((ValidationError, ValueError)) as ctx_min_sec:
            validate_summary_assignment("1Min", ["5Sec"])
        self.assertIn("5Min", str(ctx_min_sec.exception))

        # Empty targets rejected
        with self.assertRaises((ValidationError, ValueError)):
            validate_summary_assignment("1Min", [])

        # Unknown raw / summary timeframes
        with self.assertRaises(ValueError) as ctx_unknown_raw:
            normalize_raw_timeframe("2Min")
        self.assertIn("1Min", str(ctx_unknown_raw.exception))

        with self.assertRaises(ValueError) as ctx_unknown_sum:
            normalize_summary_timeframe("2Hour")
        self.assertIn("1Hour", str(ctx_unknown_sum.exception))

        # Empty mapping or duplicate raw source after alias normalization
        with self.assertRaises(ValueError):
            resolve_summary_assignments({})
        with self.assertRaises(ValueError):
            resolve_summary_assignments({"1Min": ["1Day"], "1m": ["1Hour"]})

        # Extra fields forbidden on SummaryAssignment
        with self.assertRaises(ValidationError):
            SummaryAssignment.model_validate(
                {"source_timeframe": "1Min", "target_timeframes": ["1Day"], "extra": 1}
            )


class TestMarketTimezonesContract(unittest.TestCase):
    def test_defaults_and_curated_slugs_and_aliases(self) -> None:
        self.assertEqual(DEFAULT_MARKET_TIMEZONE, "America/New_York")
        self.assertEqual(DEFAULT_TIMEZONE_SLUG, "new_york")
        self.assertEqual(len(CURATED_TIMEZONES), 6)

        cases = [
            ("new_york", "America/New_York", "new_york"),
            ("ET", "America/New_York", "new_york"),
            ("us_eastern", "America/New_York", "new_york"),
            ("ny", "America/New_York", "new_york"),
            ("america/new_york", "America/New_York", "new_york"),
            ("tokyo", "Asia/Tokyo", "tokyo"),
            ("jst", "Asia/Tokyo", "tokyo"),
            ("jp", "Asia/Tokyo", "tokyo"),
            ("Asia/Tokyo", "Asia/Tokyo", "tokyo"),
            ("taipei", "Asia/Taipei", "taipei"),
            ("tpe", "Asia/Taipei", "taipei"),
            ("tw", "Asia/Taipei", "taipei"),
            ("Asia/Taipei", "Asia/Taipei", "taipei"),
            ("hong_kong", "Asia/Hong_Kong", "hong_kong"),
            ("hkt", "Asia/Hong_Kong", "hong_kong"),
            ("hk", "Asia/Hong_Kong", "hong_kong"),
            ("Asia/Hong_Kong", "Asia/Hong_Kong", "hong_kong"),
            ("london", "Europe/London", "london"),
            ("uk", "Europe/London", "london"),
            ("lon", "Europe/London", "london"),
            ("Europe/London", "Europe/London", "london"),
            ("utc", "UTC", "utc"),
            ("GMT", "UTC", "utc"),
            ("z", "UTC", "utc"),
        ]
        for raw, expected_iana, expected_slug in cases:
            self.assertEqual(normalize_market_timezone(raw), expected_iana)
            self.assertEqual(timezone_to_slug(raw), expected_slug)
            self.assertEqual(slug_to_timezone(expected_slug), expected_iana)
            info = resolve_market_timezone(raw)
            self.assertEqual(info.iana_name, expected_iana)
            self.assertEqual(info.slug, expected_slug)
            self.assertEqual(timezone_display_label(raw), info.display_label)

    def test_extensible_iana_zoneinfo_round_trip(self) -> None:
        for iana in (
            "America/Chicago",
            "Europe/Berlin",
            "Australia/Sydney",
            "America/Argentina/Buenos_Aires",
        ):
            self.assertEqual(normalize_market_timezone(iana), iana)
            self.assertEqual(normalize_market_timezone(iana.lower()), iana)
            slug = timezone_to_slug(iana)
            self.assertNotIn("/", slug)
            self.assertEqual(slug_to_timezone(slug), iana)
            self.assertEqual(normalize_market_timezone(slug), iana)
            info = resolve_market_timezone(iana)
            self.assertEqual(info.iana_name, iana)
            self.assertEqual(info.slug, slug)
            self.assertIn(iana, info.display_label)

    def test_invalid_timezones_and_slugs_fail_fast(self) -> None:
        for bad in ("", "   ", "Mars/Olympus", "Not_A_Zone"):
            with self.assertRaises(ValueError):
                normalize_market_timezone(bad)
            with self.assertRaises(ValueError):
                timezone_to_slug(bad)

        for bad_slug in ("", "America/New_York", "../utc", "mars__olympus"):
            with self.assertRaises(ValueError):
                slug_to_timezone(bad_slug)


if __name__ == "__main__":
    unittest.main()
