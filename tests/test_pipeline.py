import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from monitor import series as S  # noqa: E402
from monitor import units as U  # noqa: E402
from monitor.build import _full  # noqa: E402
from monitor.sources.chain import levels  # noqa: E402
from monitor.validate import Report, diff_pct  # noqa: E402


class Units(unittest.TestCase):
    def test_navax(self):
        self.assertEqual(U.navax_to_avax(1_000_000_000), 1.0)
        self.assertEqual(U.navax_to_avax("2000000000000000"), 2_000_000.0)
        self.assertAlmostEqual(U.navax_to_avax(187577580156450300), 187577580.1564503, places=6)

    def test_wei(self):
        self.assertEqual(U.wei_to_avax(10 ** 18), 1.0)
        self.assertEqual(U.wei_to_avax("0xde0b6b3a7640000"), 1.0)
        # exact for values past float integer precision
        self.assertEqual(U.wei_to_avax(5227618376885193000000000), 5227618.376885193)

    def test_wei_to_navax(self):
        self.assertEqual(U.wei_to_navax(7_500_000_150), 7.50000015)
        self.assertEqual(U.wei_to_navax("0x1bf08eb00"), 7.5)

    def test_hex(self):
        self.assertEqual(U.hex_to_int("0x62bfc04"), 103545860)
        with self.assertRaises(ValueError):
            U.hex_to_int("123")

    def test_token_decimals(self):
        self.assertEqual(U.token_amount(232421698549146, 6), 232421698.549146)
        self.assertEqual(U.token_amount("0x0f4240", 6), 1.0)
        self.assertEqual(U.token_amount(10 ** 18, 18), 1.0)
        with self.assertRaises(ValueError):
            U.token_amount(1, -1)


class Series(unittest.TestCase):
    def test_last_complete_day(self):
        now = datetime(2026, 12, 19, 0, 0, 1, tzinfo=timezone.utc)
        self.assertEqual(S.last_complete_day(now), "2026-12-18")
        now = datetime(2026, 12, 19, 23, 59, 59, tzinfo=timezone.utc)
        self.assertEqual(S.last_complete_day(now), "2026-12-18")

    def test_utc_day_seconds_and_ms(self):
        self.assertEqual(S.utc_day(1797552000), "2026-12-18")
        self.assertEqual(S.utc_day(1797552000000), "2026-12-18")
        self.assertEqual(S.utc_day(1797638399), "2026-12-18")

    def test_cut_excludes_incomplete_day(self):
        s = {"2026-12-17": 1, "2026-12-18": 2, "2026-12-19": 3}
        self.assertEqual(S.cut(s, "2026-12-18"), {"2026-12-17": 1, "2026-12-18": 2})

    def test_gaps_and_fill(self):
        p = {"2026-01-01": 1, "2026-01-03": 3, "2026-01-05": 5}
        q = {"2026-01-02": 20}
        self.assertEqual(S.gaps(p), ["2026-01-02", "2026-01-04"])
        f, filled, missing = S.fill_gaps(p, q)
        self.assertEqual(filled, ["2026-01-02"])
        self.assertEqual(missing, ["2026-01-04"])
        self.assertEqual(f["2026-01-02"], 20)

    def test_diff_cumulative_skips_gaps(self):
        c = {"2026-01-01": 10, "2026-01-02": 15, "2026-01-04": 30}
        self.assertEqual(S.diff_cumulative(c), {"2026-01-02": 5})

    def test_weekly_only_complete_weeks(self):
        # 2026-12-07 is a Monday. 7 full days + a partial week.
        s = {S.add_days("2026-12-07", i): 1 for i in range(10)}
        w = S.weekly(s)
        self.assertEqual(w, {"2026-12-07": 7})
        self.assertEqual(S.weekly(s, "mean"), {"2026-12-07": 1})

    def test_window(self):
        s = {S.add_days("2026-01-01", i): i for i in range(10)}
        self.assertEqual(S.window_sum(s, "2026-01-10", 3), 7 + 8 + 9)
        self.assertIsNone(S.window_sum(s, "2026-01-02", 5))  # incomplete window -> None, never a partial sum
        self.assertEqual(S.window_mean(s, "2026-01-10", 2), 8.5)

    def test_ratio_of_sums_not_mean_of_ratios(self):
        num = {"a": 1.0, "b": 100.0}
        den = {"a": 1.0, "b": 1000.0}
        self.assertAlmostEqual(S.ratio_of_sums(num, den, ["a", "b"]), 101 / 1001)

    def test_pct_change(self):
        self.assertEqual(S.pct_change(110, 100), 10.0)
        self.assertIsNone(S.pct_change(1, 0))
        self.assertIsNone(S.pct_change(None, 1))

    def test_jumps(self):
        s = {"2026-01-01": 100, "2026-01-02": 1500, "2026-01-03": 1400}
        self.assertEqual([j[0] for j in S.jumps(s)], ["2026-01-02"])

    def test_cumulative(self):
        self.assertEqual(S.cumulative({"b": 2, "a": 1}), {"a": 1, "b": 3})


class Validation(unittest.TestCase):
    def test_diff_pct(self):
        self.assertEqual(diff_pct(100, 100), 0.0)
        self.assertAlmostEqual(diff_pct(99, 100), 1.0)
        self.assertIsNone(diff_pct(None, 1))

    def test_compare_series_fails_on_missing_or_over(self):
        r = Report("2026-01-02")
        r.compare_series("x", "x", {"a": 100, "b": 100}, {"a": 100.5, "b": 100}, ["a", "b"], tol_pct=1.0)
        self.assertFalse(r.failed())
        r.compare_series("y", "y", {"a": 100}, {"a": 103}, ["a"], tol_pct=1.0)
        self.assertTrue(r.failed())
        r2 = Report("2026-01-02")
        r2.compare_series("z", "z", {"a": 1}, {}, ["a"], tol_pct=1.0)
        self.assertTrue(r2.failed())

    def test_soft_check_never_fails(self):
        r = Report("2026-01-02")
        r.reconcile("s", "s", 1, 2, tol_pct=1.0, hard=False)
        self.assertFalse(r.failed())
        self.assertEqual(r.checks[0]["status"], "warn")

    def test_recent_jump_fails(self):
        r = Report("2026-01-10")
        r.flag_jumps("t", {"2026-01-08": 100, "2026-01-09": 5000})
        self.assertTrue(r.failed())


    def test_skipped_is_a_note(self):
        r = Report("2026-01-02")
        r.skipped("g", "g", "HTTP 429")
        self.assertFalse(r.failed())
        self.assertEqual(r.checks[0]["status"], "warn")


class TokenLevels(unittest.TestCase):
    def test_day_level_comes_from_next_boundary(self):
        # The state cached under day N is read at the block before N's first block: the end of N-1.
        cache = {"2026-12-17": [100, {"phar_supply": str(5 * 10 ** 18)}],
                 "2026-12-18": [200, {"phar_supply": str(7 * 10 ** 18)}]}
        lv = levels(cache, ["2026-12-16", "2026-12-17", "2026-12-18"])
        self.assertEqual(lv["2026-12-16"]["phar_supply"], 5.0)
        self.assertEqual(lv["2026-12-17"]["phar_supply"], 7.0)
        self.assertNotIn("2026-12-18", lv)  # its boundary (2026-12-19) is not cached yet

    def test_exact_18_decimals(self):
        cache = {"2026-01-02": [1, {"x": "563957071123456789012345678"}]}
        self.assertEqual(levels(cache, ["2026-01-01"])["2026-01-01"]["x"], 563957071.1234568)


class FullSeries(unittest.TestCase):
    def test_zero_before_launch_fail_on_gap(self):
        r = Report("2026-01-05")
        s = _full({"2026-01-03": 5.0, "2026-01-05": 7.0}, "2026-01-01", "2026-01-05", "v", r)
        self.assertEqual(s["2026-01-01"], 0.0)  # before the first day: the deployment did not exist
        self.assertIsNone(s["2026-01-04"])
        self.assertTrue(r.failed())  # 2026-01-04 missing after launch

    def test_complete(self):
        r = Report("2026-01-03")
        s = _full({"2026-01-02": 1.0, "2026-01-03": 2.0}, "2026-01-01", "2026-01-03", "v", r)
        self.assertEqual(list(s.values()), [0.0, 1.0, 2.0])
        self.assertFalse(r.failed())


class V3Tvl(unittest.TestCase):
    def test_carry_forward_keeps_quiet_pools(self):
        from monitor.sources.indexer import carry_forward
        got = carry_forward([("2026-01-01", "a", 5.0), ("2026-01-01", "b", 1.0), ("2026-01-03", "b", 0.0)], "2026-01-03")
        self.assertEqual([sum(got[d].values()) for d in sorted(got)], [6.0, 6.0, 5.0])

    def test_zero_priced_pool_is_filled_or_reported(self):
        from monitor.build import EUROP_EURC, v3_tvl
        pools = {"d1": {"a": 10.0, EUROP_EURC: 3.0}, "d2": {"a": 10.0, EUROP_EURC: 0.0}, "d3": {"a": 10.0, EUROP_EURC: 0.0}}
        s, filled, unfilled = v3_tvl(pools, {"d1": {"EUROP": 9.0, "EURC": 9.0}, "d2": {"EUROP": 1.0, "EURC": 2.0}})
        self.assertEqual((s, filled, unfilled), ({"d1": 13.0, "d2": 13.0, "d3": 10.0}, ["d2"], ["d3"]))


class DlmmDecode(unittest.TestCase):
    def test_volume_and_fees_from_packed_amounts(self):
        from monitor.sources import chain as C

        def word(x, y):  # bytes32 with X in the low 128 bits and Y in the high 128 bits
            return format(x | (y << 128), "064x")

        # swap 1: 2 WAVAX in, 20 USDC out (price 10), fee 0.002 WAVAX; swap 2: 30 USDC in, 3 WAVAX out, fee 0.03 USDC
        logs = [{"data": "0x" + "0" * 64 + word(2 * 10**18, 0) + word(0, 20 * 10**6) + "0" * 64 + word(2 * 10**15, 0) + "0" * 64},
                {"data": "0x" + "0" * 64 + word(0, 30 * 10**6) + word(3 * 10**18, 0) + "0" * 64 + word(0, 3 * 10**4) + "0" * 64}]
        orig = C._logs
        C._logs = lambda *a, **k: logs
        try:
            vol, fees = C.dlmm_day("0xpool", 18, 6, 1, 2)
        finally:
            C._logs = orig
        self.assertAlmostEqual(vol, 2 * 10 + 30)
        self.assertAlmostEqual(fees, 0.002 * 10 + 0.03)


if __name__ == "__main__":
    unittest.main()
