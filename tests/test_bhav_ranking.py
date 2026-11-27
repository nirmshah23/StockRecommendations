import csv
import tempfile
import unittest
from datetime import date
from pathlib import Path

from bhavAnalysis.analysis import generate_reports, interpretation_ranking, prepare_report_directory, REPORT_FILENAMES, rsi14
from bhavAnalysis.download_bhavcopy import BhavcopyError


class InterpretationRankingTests(unittest.TestCase):
    def test_wilder_rsi14(self):
        closes = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42,
                  45.84, 46.08, 45.89, 46.03, 45.61, 46.28, 46.28, 46.00]
        self.assertAlmostEqual(rsi14(closes[:15]), 70.464135, places=5)
        self.assertAlmostEqual(rsi14(closes), 66.249619, places=5)
        self.assertEqual(rsi14(closes[:14]), "")
        self.assertEqual(rsi14(list(range(1, 17))), 100)
        self.assertEqual(rsi14(list(range(17, 1, -1))), 0)
        self.assertEqual(rsi14([100] * 15), 50)

    def test_latest_date_rsi_is_independent_of_ranking_window(self):
        from datetime import timedelta
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            start = date(2026, 10, 1)
            for i in range(17):
                day = start + timedelta(days=i)
                rows = []
                for symbol, close in (("UP", 100 + i), ("DOWN", 100 - i), ("STALE", 100 + i)):
                    if symbol == "STALE" and i == 15:
                        continue
                    # RSI still uses closes when delivery percentage is unavailable.
                    delivery = "-" if i == 14 or (i == 5 and symbol == "UP") else 20 + i
                    if i == 14:
                        close = 1000  # This holiday's close would change the RSI.
                    rows.append(f"{symbol},EQ,{day:%d-%b-%Y},{close},{delivery},100,{100 + i}")
                (root / f"sec_bhavdata_full_{day:%d%m%Y}.csv").write_text(
                    "SYMBOL,SERIES,DATE1,CLOSE_PRICE,DELIV_PER,PREV_CLOSE,DELIV_QTY\n" + "\n".join(rows))
            generate_reports(root, start + timedelta(days=15), readings=2)
            with (root / "reports" / "interpretation_ranking_report.csv").open() as handle:
                saved = {row["Symbol"]: row for row in csv.DictReader(handle)}
            self.assertEqual(float(saved["UP"]["RSI14"]), 100)
            self.assertEqual(float(saved["DOWN"]["RSI14"]), 0)
            self.assertEqual(saved["STALE"]["RSI14"], "")
            self.assertEqual([saved["UP"]["Date1"], saved["UP"]["Date2"]],
                             ["2026-10-14", "2026-10-16"])
            self.assertEqual(saved["UP"]["DaysSinceLatestAccumulation"], "0")
            self.assertIn("DaysSinceLatestAccumulation", saved["UP"])
            html = (root / "reports" / "interpretation_ranking_report.html").read_text(encoding="utf-8")
            self.assertIn("<th>RSI14</th>", html)
            self.assertIn("<th>RSI14</th><th>DaysSinceLatestAccumulation</th>", html)

    def test_report_migration_preserves_sources_and_detects_conflicts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "sec_bhavdata_full_16112026.csv"
            source.write_bytes(b"raw data")
            for name in REPORT_FILENAMES:
                (root / name).write_bytes(name.encode())
            reports = prepare_report_directory(root)
            for name in REPORT_FILENAMES:
                self.assertFalse((root / name).exists())
                self.assertEqual((reports / name).read_bytes(), name.encode())
            self.assertEqual(source.read_bytes(), b"raw data")
            self.assertEqual(prepare_report_directory(root), reports)
            (root / "analysis_history.csv").write_bytes(b"different history")
            with self.assertRaises(BhavcopyError):
                prepare_report_directory(root)
            self.assertEqual((root / "analysis_history.csv").read_bytes(), b"different history")
            self.assertEqual((reports / "analysis_history.csv").read_bytes(), b"analysis_history.csv")

    def test_scores_sorting_missing_days_and_series(self):
        dates = ["2026-11-12", "2026-11-13", "2026-11-16"]
        rows = []
        labels = {
            ("ABC", "EQ"): ["Accumulation", "Speculative Trading", "Distribution"],
            ("ABC", "BE"): ["Accumulation", "Accumulation", "Accumulation"],
            ("XYZ", "EQ"): ["Distribution", "Distribution", ""],
            ("OLD", "EQ"): ["Accumulation", None, None],
            ("ZERO", "EQ"): [None, "Speculative Trading", None],
            ("EMPTY", "EQ"): ["", None, None],
        }
        for (symbol, series), interpretations in labels.items():
            for day, label in zip(dates, interpretations):
                if label is not None:
                    rows.append(dict(Date=day, Symbol=symbol, Series=series, Interpretation=label))
        rows.append(dict(Date="2026-11-11", Symbol="OUTSIDE", Series="EQ", Interpretation="Accumulation"))
        fields, ranking, html, diagnostics = interpretation_ranking(rows, dates, date(2026, 11, 16), 10)
        self.assertEqual([(r["Symbol"], r["Series"], r["TotalScore"]) for r in ranking],
                         [("ABC", "BE", 3), ("OLD", "EQ", 1), ("ABC", "EQ", 0),
                          ("ZERO", "EQ", 0), ("XYZ", "EQ", -2)])
        self.assertEqual([ranking[2][f"Score{i}"] for i in (1, 2, 3)], [1, 0, -1])
        self.assertEqual(ranking[1]["ScoredDayCount"], 1)
        self.assertEqual(ranking[1]["MissingDayCount"], 2)
        self.assertEqual(ranking[1]["Score2"], "")
        self.assertEqual(ranking[0]["AvailableDateCount"], 3)
        self.assertEqual(ranking[0]["SMAReadings"], 10)
        self.assertEqual(ranking[0]["Date3"], dates[-1])
        self.assertIn("Score3", fields)
        self.assertIn("<td>-2</td>", html)
        self.assertTrue(any("Excluded EMPTY" in message for message in diagnostics))
        self.assertEqual([(r["AccumulationSum"], r["DistributionSum"], r["SpeculativeTradingDays"])
                          for r in ranking], [(3, 0, 0), (1, 0, 0), (1, -1, 1), (0, 0, 1), (0, -2, 0)])
        for row in ranking:
            self.assertEqual(row["TotalScore"], row["AccumulationSum"] + row["DistributionSum"])
        self.assertIn("<th>AccumulationSum</th><th>DistributionSum</th><th>SpeculativeTradingDays</th>", html)

    def test_days_since_latest_accumulation_uses_report_trading_dates(self):
        dates = ["2026-11-12", "2026-11-13", "2026-11-16"]
        rows = [
            dict(Date=day, Symbol=symbol, Series=series, Interpretation=label)
            for day, symbol, series, label in [
                (dates[0], "ABC", "EQ", "Accumulation"),
                (dates[1], "ABC", "EQ", "Accumulation"),
                (dates[2], "ABC", "EQ", "Distribution"),
                (dates[2], "ABC", "BE", "Accumulation"),
                (dates[0], "MISSING", "EQ", "Accumulation"),
                ("2026-11-11", "NONE", "EQ", "Accumulation"),
                (dates[2], "NONE", "EQ", "Speculative Trading"),
            ]
        ]
        fields, ranking, html, _ = interpretation_ranking(rows, dates, date(2026, 11, 16), 3)
        counts = {(row["Symbol"], row["Series"]): row["DaysSinceLatestAccumulation"]
                  for row in ranking}
        self.assertEqual(counts, {("ABC", "EQ"): 1, ("ABC", "BE"): 0,
                                  ("MISSING", "EQ"): 2, ("NONE", "EQ"): -1})
        self.assertEqual(fields[fields.index("RSI14") + 1], "DaysSinceLatestAccumulation")
        self.assertIn("-1 means no Accumulation in the window", html)

    def test_empty_ranking(self):
        fields, ranking, html, diagnostics = interpretation_ranking([], ["2026-11-16"], date(2026, 11, 16), 1)
        self.assertEqual(ranking, [])
        self.assertIn("TotalScore", fields)
        self.assertIn("No equities", html)
        self.assertEqual(diagnostics, [])

    def test_gap_filling_bounds_cached_metrics_and_thresholds(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def source(day, close, delivery, quantity):
                path = root / f"sec_bhavdata_full_{day:%d%m%Y}.csv"
                path.write_text("SYMBOL,SERIES,DATE1,CLOSE_PRICE,DELIV_PER,PREV_CLOSE,DELIV_QTY\n"
                                f"ABC,EQ,{day:%d-%b-%Y},{close},{delivery},100,{quantity}\n")

            source(date(2026, 11, 11), 100, 20, 100)
            source(date(2026, 11, 12), 110, 30, 200)
            source(date(2026, 11, 13), 120, 40, 300)
            source(date(2026, 11, 16), 130, 50, 400)
            source(date(2026, 11, 17), 10000, 100, 10000)
            # Seed only the latest date, then fill missing history with a larger window.
            generate_reports(root, date(2026, 11, 16), readings=1, days=1)
            history, _ = generate_reports(root, date(2026, 11, 16), readings=3)
            self.assertEqual([row["Date"] for row in history],
                             ["2026-11-12", "2026-11-13", "2026-11-16"])
            self.assertEqual(float(history[-1]["DeliverySMA"]), 30)  # Latest is recalculated.
            cached = history[0]["DeliverySMA"]
            source(date(2026, 11, 12), 999, 30, 200)
            history, _ = generate_reports(root, date(2026, 11, 16), readings=3)
            self.assertEqual(float(history[0]["DeliverySMA"]), cached)
            self.assertEqual(float(history[0]["Close"]), 110)

            def ranking():
                with (root / "reports" / "interpretation_ranking_report.csv").open(newline="", encoding="utf-8") as handle:
                    return list(csv.DictReader(handle))

            saved = ranking()[0]
            self.assertEqual(saved["TotalScore"], "3")
            self.assertEqual(saved["AccumulationSum"], "3")
            self.assertEqual(saved["DistributionSum"], "0")
            self.assertEqual(saved["SpeculativeTradingDays"], "0")
            self.assertEqual(saved["Date1"], "2026-11-12")
            self.assertEqual(saved["Date3"], "2026-11-16")
            generate_reports(root, date(2026, 11, 16), readings=3, price_threshold=10000)
            self.assertEqual(ranking()[0]["TotalScore"], "0")
            self.assertEqual(ranking()[0]["SpeculativeTradingDays"], "3")
            html = (root / "reports" / "interpretation_ranking_report.html").read_text(encoding="utf-8")
            self.assertIn("<td>Speculative Trading</td><td>0</td>", html)


if __name__ == "__main__":
    unittest.main()
