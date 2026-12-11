"""Offline tests for refresh_prices.py (standard library only).

Run from the repo root:  python3 -m unittest discover -s tests
"""
import io, json, os, sys, tempfile, unittest, urllib.error
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import refresh_prices as rp  # noqa: E402

TODAY = date(2026, 12, 12)  # a Saturday


def weekdays(start, end, price=lambda i, d: 100.0 + i, skip=()):
    out, d, i = {}, start, 0
    while d <= end:
        if d.weekday() < 5 and d.isoformat() not in skip:
            out[d.isoformat()] = price(i, d)
            i += 1
        d += timedelta(days=1)
    return out


def yahoo_json(daily, gmtoffset=-18000):
    # Yahoo stamps each bar at the market open (09:30 New York), expressed in UTC.
    ts = [int(datetime.fromisoformat(d + "T14:30:00+00:00").timestamp()) for d in daily]
    return {"chart": {"result": [{"meta": {"gmtoffset": gmtoffset}, "timestamp": ts,
                                  "indicators": {"quote": [{"close": list(daily.values())}],
                                                 "adjclose": [{"adjclose": list(daily.values())}]}}],
                      "error": None}}


def tiingo_json(daily):
    return [{"date": d + "T00:00:00.000Z", "close": v, "adjClose": v} for d, v in daily.items()]


def page(preload):
    return ("<html><script>/*PRELOAD_START*/const PRELOAD=" + json.dumps(preload)
            + ";/*PRELOAD_END*/</script></html>")


class Weekly(unittest.TestCase):
    def test_last_trading_day_of_week_wins_and_holidays_ok(self):
        # Week of 2026-11-23 has Thanksgiving (Thu) and a normal Friday.
        daily = weekdays(date(2026, 11, 16), date(2026, 11, 27), skip={"2026-11-26"})
        w = rp.to_weekly(daily, TODAY)
        self.assertEqual(sorted(w), ["2026-11-16", "2026-11-23"])
        self.assertEqual(w["2026-11-23"], daily["2026-11-27"])

    def test_holiday_friday_uses_thursday(self):
        daily = weekdays(date(2026, 4, 6), date(2026, 4, 9))  # Good-Friday-style short week
        self.assertEqual(rp.to_weekly(daily, TODAY)["2026-04-06"], daily["2026-04-09"])

    def test_current_week_dropped_until_saturday(self):
        daily = weekdays(date(2026, 11, 30), date(2026, 12, 10))
        thursday = date(2026, 12, 10)
        self.assertEqual(sorted(rp.to_weekly(daily, thursday)), ["2026-11-30"])
        self.assertEqual(sorted(rp.to_weekly(daily, date(2026, 12, 12))), ["2026-11-30", "2026-12-07"])


class Parsing(unittest.TestCase):
    def test_yahoo_dates_use_exchange_offset(self):
        daily = {"2026-12-01": 10.0, "2026-12-02": 11.0}
        self.assertEqual(rp.parse_yahoo(yahoo_json(daily)), daily)

    def test_yahoo_error_payload(self):
        j = {"chart": {"result": None, "error": {"code": "Not Found", "description": "No data found"}}}
        with self.assertRaisesRegex(rp.FetchError, "No data found"):
            rp.parse_yahoo(j)

    def test_yahoo_without_adjclose_is_refused(self):
        j = yahoo_json({"2026-12-01": 10.0, "2026-12-02": 11.0})
        del j["chart"]["result"][0]["indicators"]["adjclose"]
        with self.assertRaisesRegex(rp.FetchError, "adjusted"):
            rp.parse_yahoo(j)

    def test_tiingo(self):
        daily = {"2026-12-01": 10.0, "2026-12-02": 11.0}
        self.assertEqual(rp.parse_tiingo(tiingo_json(daily)), daily)
        with self.assertRaisesRegex(rp.FetchError, "Not found"):
            rp.parse_tiingo({"detail": "Not found."})


class Http(unittest.TestCase):
    def _err(self, code):
        return urllib.error.HTTPError("u", code, "x", {}, None)

    def test_retries_429_then_succeeds(self):
        ok = mock.MagicMock()
        ok.__enter__.return_value = io.BytesIO(b'{"a": 1}')
        with mock.patch("urllib.request.urlopen", side_effect=[self._err(429), ok]) as u:
            self.assertEqual(rp.http_json("http://x", sleep=lambda s: None), {"a": 1})
            self.assertEqual(u.call_count, 2)

    def test_connection_reset_while_reading_is_retried(self):
        ok = mock.MagicMock()
        ok.__enter__.return_value = io.BytesIO(b'{"a": 1}')
        with mock.patch("urllib.request.urlopen", side_effect=[ConnectionResetError(), ok]):
            self.assertEqual(rp.http_json("http://x", sleep=lambda s: None), {"a": 1})

    def test_incomplete_read_becomes_fetch_error(self):
        import http.client
        with mock.patch("urllib.request.urlopen", side_effect=http.client.IncompleteRead(b"")):
            with self.assertRaises(rp.FetchError):
                rp.http_json("http://x", sleep=lambda s: None)

    def test_404_not_retried(self):
        with mock.patch("urllib.request.urlopen", side_effect=self._err(404)) as u:
            with self.assertRaises(rp.FetchError):
                rp.http_json("http://x", sleep=lambda s: None)
            self.assertEqual(u.call_count, 1)


class Fallback(unittest.TestCase):
    def test_auto_falls_back_to_tiingo_when_keyed(self):
        daily = {"2026-12-01": 10.0, "2026-12-02": 11.0}
        boom = mock.Mock(side_effect=rp.FetchError("yahoo: 403"))
        with mock.patch.dict(rp.SOURCES, {"yahoo": boom, "tiingo": lambda *a: daily}), \
             mock.patch.dict(os.environ, {"TIINGO_API_KEY": "k"}):
            self.assertEqual(rp.fetch_daily("X", TODAY, TODAY), (daily, "tiingo"))

    def test_auto_without_key_reports_yahoo_error(self):
        boom = mock.Mock(side_effect=rp.FetchError("yahoo: 403"))
        env = {k: v for k, v in os.environ.items() if k != "TIINGO_API_KEY"}
        with mock.patch.dict(rp.SOURCES, {"yahoo": boom}), mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(rp.FetchError, "yahoo: 403"):
                rp.fetch_daily("X", TODAY, TODAY)


class Merge(unittest.TestCase):
    def preload(self, **series):
        dates = sorted({d for s in series.values() for d in s})
        return {"meta": {"asof": "2026-01-01"}, "dates": dates,
                **{t: [s.get(d) for d in dates] for t, s in series.items()}}

    def test_keeps_longer_history_and_other_tickers(self):
        old = {"2026-01-05": 10.0, "2026-01-12": 11.0, "2026-01-19": 12.0}
        new = {"2026-01-12": 11.0, "2026-01-19": 12.0, "2026-01-26": 13.0}
        out, notes = rp.merge(self.preload(A=old, B={"2026-01-05": 5.0, "2026-01-12": 6.0}), {"A": new}, TODAY)
        s = rp.series_of(out)
        self.assertEqual(s["A"], {**old, **new})
        self.assertEqual(s["B"], {"2026-01-05": 5.0, "2026-01-12": 6.0})
        self.assertEqual(notes, {})
        self.assertEqual(out["meta"]["asof"], TODAY.isoformat())

    def test_distribution_rescales_history_without_a_seam(self):
        # First pull: weeks 0..8 flat at 100. Then a 5% distribution goes ex in week 9,
        # which rescales every earlier adjusted close by 0.95. The re-pull covers only
        # weeks 5..11, so weeks 0..4 must be rescaled to join it smoothly.
        wk = [(date(2026, 1, 5) + timedelta(weeks=i)).isoformat() for i in range(12)]
        first = {d: 100.0 for d in wk[:9]}
        repull = {d: (95.0 if i < 9 else 96.0) for i, d in enumerate(wk) if i >= 5}
        out, notes = rp.merge(self.preload(F=first), {"F": repull}, TODAY)
        s = rp.series_of(out)["F"]
        self.assertEqual(sorted(s), wk)
        self.assertTrue(all(s[d] == 95.0 for d in wk[:9]), s)    # no step at the join (week 5)
        self.assertEqual(notes, {})                                # constant ratio: normal, not flagged

    def test_inconsistent_overlap_is_flagged(self):
        wk = [(date(2026, 1, 5) + timedelta(weeks=i)).isoformat() for i in range(6)]
        old = {d: 100.0 for d in wk[:4]}
        new = {wk[2]: 100.0, wk[3]: 50.0, wk[4]: 50.0, wk[5]: 50.0}  # e.g. an unadjusted 2:1 split
        _, notes = rp.merge(self.preload(S=old), {"S": new}, TODAY)
        self.assertIn("disagree", notes["S"])

    def test_full_repull_with_changed_week_is_flagged(self):
        # The Action re-pulls everything, so no stored week lies outside the new pull.
        wk = [(date(2026, 1, 5) + timedelta(weeks=i)).isoformat() for i in range(6)]
        old = {d: 100.0 + i for i, d in enumerate(wk)}
        new = dict(old, **{wk[3]: 95.0})
        out, notes = rp.merge(self.preload(F=old), {"F": new}, TODAY)
        self.assertIn(wk[3], notes["F"])
        self.assertEqual(rp.series_of(out)["F"][wk[3]], 95.0)

    def test_full_repull_after_distribution_not_flagged(self):
        wk = [(date(2026, 1, 5) + timedelta(weeks=i)).isoformat() for i in range(6)]
        old = {d: 100.0 + i for i, d in enumerate(wk)}
        new = {d: round(v * 0.96, 4) for d, v in old.items()}
        _, notes = rp.merge(self.preload(F=old), {"F": new}, TODAY)
        self.assertEqual(notes, {})

    def test_no_overlap_drops_old_with_note(self):
        _, notes = rp.merge(self.preload(A={"2020-01-06": 1.0, "2020-01-13": 1.0}),
                            {"A": {"2026-01-05": 2.0, "2026-01-12": 2.0}}, TODAY)
        self.assertIn("dropped", notes["A"])

    def test_sources_recorded(self):
        out, _ = rp.merge(self.preload(A={"2026-01-05": 1.0}), {"B": {"2026-01-05": 2.0}}, TODAY, {"B": "tiingo"})
        self.assertEqual(out["meta"]["sources"], {"B": "tiingo"})


class Checks(unittest.TestCase):
    def test_flags_big_move_gap_and_stale(self):
        s = {"2026-01-05": 100.0, "2026-01-12": 80.0, "2026-03-02": 81.0}
        ws = rp.check_series(s, TODAY)
        self.assertTrue(any("-20.0%" in w for w in ws), ws)
        self.assertTrue(any("weeks missing" in w for w in ws), ws)
        self.assertTrue(any("days old" in w for w in ws), ws)

    def test_quiet_series_has_no_warnings(self):
        s = {(date(2026, 11, 2) + timedelta(weeks=i)).isoformat(): 100.0 + i for i in range(6)}
        self.assertEqual(rp.check_series(s, TODAY), [])


class Main(unittest.TestCase):
    def run_main(self, argv, preload, sources):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "page.html"
            p.write_text(page(preload))
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.dict(rp.SOURCES, sources), redirect_stdout(out), redirect_stderr(err), \
                 mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(Path(tmp) / "sum.md")}):
                code = rp.main(argv, today=TODAY, html_path=p, sleep=lambda s: None)
            summary = (Path(tmp) / "sum.md").read_text() if (Path(tmp) / "sum.md").exists() else ""
            return code, rp.load_preload(p.read_text()), out.getvalue(), summary

    def test_partial_failure_writes_good_tickers_and_exits_1(self):
        good = weekdays(date(2026, 11, 2), date(2026, 12, 11))
        def yahoo(t, start, today):
            if t == "BAD":
                raise rp.FetchError("yahoo: 404")
            return good
        code, pre, _, summary = self.run_main(["GOOD", "BAD", "--source", "yahoo"],
                                              {"meta": {}, "dates": []}, {"yahoo": yahoo})
        self.assertEqual(code, 1)
        self.assertIn("GOOD", pre)
        self.assertNotIn("BAD", pre)
        self.assertEqual(pre["meta"]["sources"], {"GOOD": "yahoo"})
        self.assertIn("BAD: FAILED", summary)

    def test_arguments_as_the_workflow_sends_them(self):
        good = weekdays(date(2026, 11, 2), date(2026, 12, 11))
        code, pre, _, _ = self.run_main(["--years", "5", "--", "GOOD", "brk.b"], {"meta": {}, "dates": []},
                                        {"yahoo": lambda *a: good})
        self.assertEqual(code, 0)
        self.assertIn("GOOD", pre)
        self.assertIn("BRK.B", pre)

    def test_refresh_all_repulls_from_earliest_stored_date(self):
        seen = {}
        def yahoo(t, start, today):
            seen[t] = start
            return weekdays(date(2026, 11, 2), date(2026, 12, 11))
        stored = {"meta": {}, "dates": ["2015-01-05", "2015-01-12"], "OLD": [1.0, 1.0]}
        code, _, _, _ = self.run_main(["--refresh-all", "--source", "yahoo"], stored, {"yahoo": yahoo})
        self.assertEqual(code, 0)
        self.assertLessEqual(seen["OLD"], date(2015, 1, 5))

    def test_check_mode_fetches_nothing(self):
        boom = mock.Mock(side_effect=AssertionError("should not fetch"))
        stored = {"meta": {}, "dates": ["2026-11-23", "2026-11-30"], "X": [100.0, 70.0]}
        code, _, out, _ = self.run_main(["--check"], stored, {"yahoo": boom, "tiingo": boom})
        self.assertEqual(code, 0)
        self.assertIn("-30.0%", out)


if __name__ == "__main__":
    unittest.main()
