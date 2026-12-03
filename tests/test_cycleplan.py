import contextlib
import csv
import datetime as dt
import io
import json
import os
import re
import shutil
import tempfile
import unittest
from decimal import Decimal as D

from cycleplan import cli, core, sample

HEAD = ["rule", "name", "severity", "item", "warehouse", "lot", "status",
        "wms_qty", "erp_qty", "drift", "explained", "residual", "message"]
START = dt.date(2026, 3, 2)  # a Monday
CUTS = (D("0.80"), D("0.95"))


def run(*argv):
    """Run the CLI. Return (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(list(argv))
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.reader(handle))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def items_file(self, rows, name="items.csv"):
        """rows: (item, warehouse, units, cost, last_count_date)."""
        path = os.path.join(self.tmp, name)
        with open(path, "w", newline="", encoding="utf-8") as handle:
            w = csv.writer(handle)
            w.writerow(["item", "warehouse", "description", "annual_units", "unit_cost", "last_count_date"])
            for r in rows:
                w.writerow([r[0], r[1], "desc", r[2], r[3], r[4]])
        return path

    def findings_file(self, rows, name="f1.csv"):
        """rows: (rule, severity, item, warehouse, status)."""
        path = os.path.join(self.tmp, name)
        with open(path, "w", newline="", encoding="utf-8") as handle:
            w = csv.writer(handle)
            w.writerow(HEAD)
            for rule, sev, item, wh, status in rows:
                w.writerow([rule, "n", sev, item, wh, "", status, "1", "2", "-1", "0", "-1", "m"])
        return path

    def pipeline(self, item_rows, finds=(), start=START, weeks=2, capacity=5,
                 freq="A=12,B=4,C=1", max_freq=52, cuts=CUTS):
        checks = []
        items, known = core.load_items(self.items_file(item_rows), checks)
        classes = core.classify(items, cuts[0], cuts[1], checks)
        paths = [self.findings_file(rows, "f%d.csv" % i) for i, rows in enumerate(finds)]
        scores = core.score_findings(paths, known, checks)
        plan = core.build_plan(classes, scores, cli.parse_freq(freq), max_freq, checks)
        rows, backlog = core.build_schedule(plan, items, start, weeks, capacity, checks)
        return {"classes": classes, "plan": plan, "rows": rows, "backlog": backlog, "checks": checks}

    def codes(self, result):
        return [c.code for c in result["checks"]]

    @staticmethod
    def by_item(rows):
        return {r["item"]: r for r in rows}


class ClassifyTests(Base):
    def test_value_sort_and_tiebreak(self):
        res = self.pipeline([("B", "W2", 10, "1", ""), ("B", "W1", 10, "1", ""),
                             ("A", "W1", 10, "1", ""), ("Z", "W1", 20, "1", "")])
        order = [(r["item"], r["warehouse"]) for r in res["classes"]]
        self.assertEqual(order, [("Z", "W1"), ("A", "W1"), ("B", "W1"), ("B", "W2")])
        self.assertEqual([r["rank"] for r in res["classes"]], [1, 2, 3, 4])

    def test_cut_item_stays_high_class(self):
        res = self.pipeline([("X", "W1", 60, "1", ""), ("Y", "W1", 40, "1", "")], cuts=(D("0.5"), D("0.95")))
        self.assertEqual([r["class"] for r in res["classes"]], ["A", "B"])
        self.assertEqual(res["classes"][0]["cum_share"], "0.6000")

    def test_cum_share_rounding(self):
        res = self.pipeline([("X", "W1", 10001, "1", ""), ("Y", "W1", 9999, "1", "")])
        self.assertEqual([r["cum_share"] for r in res["classes"]], ["0.5001", "1.0000"])

    def test_zero_total_all_c(self):
        res = self.pipeline([("X", "W1", 0, "1", ""), ("Y", "W1", 5, "0", "")])
        self.assertEqual([r["class"] for r in res["classes"]], ["C", "C"])
        self.assertEqual([r["cum_share"] for r in res["classes"]], ["0.0000", "0.0000"])

    def test_custom_cuts(self):
        rows = [("X", "W1", 50, "1", ""), ("Y", "W1", 30, "1", ""), ("Z", "W1", 20, "1", "")]
        res = self.pipeline(rows, cuts=(D("0.5"), D("0.8")))
        self.assertEqual([r["class"] for r in res["classes"]], ["A", "B", "C"])
        res = self.pipeline(rows)
        self.assertEqual([r["class"] for r in res["classes"]], ["A", "A", "B"])

    def test_bad_cuts_exit_2(self):
        path = self.items_file([("X", "W1", 1, "1", "")])
        for a, b in (("0.9", "0.5"), ("0", "0.5"), ("0.5", "1.5"), ("0.5", "0.5"), ("abc", "0.9")):
            code, _, err = run("classify", "--items", path, "--a-cut", a, "--b-cut", b)
            self.assertEqual(code, 2, (a, b))
            self.assertTrue(err.startswith("error: "), err)
        self.assertEqual(run("classify", "--items", path, "--a-cut", "0.5", "--b-cut", "1")[0], 0)


class ScoreTests(Base):
    ITEMS = [("X", "W1", 10, "1", ""), ("Y", "W1", 10, "1", ""), ("Z", "W1", 10, "1", "")]

    def scores(self, *runs):
        checks = []
        _, known = core.load_items(self.items_file(self.ITEMS), checks)
        paths = [self.findings_file(r, "s%d.csv" % i) for i, r in enumerate(runs)]
        return core.score_findings(paths, known, checks), checks

    def test_weights_by_severity(self):
        scores, _ = self.scores([("R1", "high", "X", "W1", "EXPLAINED"), ("R1", "medium", "Y", "W1", "EXPLAINED"),
                                 ("R1", "low", "Z", "W1", "EXPLAINED")])
        self.assertEqual([scores[(i, "W1")][0] for i in "XYZ"], [3, 2, 1])

    def test_unexplained_adds_one(self):
        scores, _ = self.scores([("R1", "high", "X", "W1", "UNEXPLAINED"), ("R1", "medium", "Y", "W1", "EXPLAINED_PENDING"),
                                 ("R1", "low", "Z", "W1", "unexplained")])
        self.assertEqual([scores[(i, "W1")][0] for i in "XYZ"], [4, 2, 2])

    def test_multiplier_bands(self):
        self.assertEqual([core.multiplier_for(s) for s in (0, 1, 3, 4, 9)], [1, 2, 2, 4, 4])

    def test_max_freq_cap(self):
        rows = [("R1", "high", "X", "W1", "UNEXPLAINED")]
        res = self.pipeline([("X", "W1", 10, "1", "")], finds=[rows])
        self.assertEqual((res["plan"][0]["freq"], res["plan"][0]["interval_days"]), (48, 7))
        res = self.pipeline([("X", "W1", 10, "1", "")], finds=[rows], max_freq=24)
        self.assertEqual((res["plan"][0]["freq"], res["plan"][0]["interval_days"]), (24, 15))

    def test_interval_days_floor(self):
        rows = [("A", "W1", 800, "1", ""), ("B", "W1", 150, "1", ""), ("C", "W1", 50, "1", "")]
        res = self.pipeline(rows)
        self.assertEqual([r["interval_days"] for r in res["plan"]], [30, 91, 365])
        res = self.pipeline(rows, freq="A=48,B=24,C=1")
        self.assertEqual([r["interval_days"] for r in res["plan"]], [7, 15, 365])

    def test_two_runs_sum(self):
        scores, _ = self.scores([("R1", "high", "X", "W1", "UNEXPLAINED")], [("R2", "low", "X", "W1", "EXPLAINED")])
        self.assertEqual(scores[("X", "W1")], (5, {"R1", "R2"}))

    def test_unknown_severity_abc004(self):
        scores, checks = self.scores([("R1", "critical", "X", "W1", "UNEXPLAINED")])
        self.assertEqual(scores[("X", "W1")][0], 2)  # weight 1 plus 1 unexplained
        self.assertEqual([c.code for c in checks], ["ABC004"])

    def test_unknown_item_abc003(self):
        scores, checks = self.scores([("R1", "high", "NOPE", "W1", "UNEXPLAINED"), ("R1", "low", " x ", " w1", "EXPLAINED")])
        self.assertEqual(list(scores), [("X", "W1")])
        self.assertEqual([c.code for c in checks], ["ABC003"])


class ScheduleTests(Base):
    def blanks(self, n, units=10):
        return [("I%02d" % i, "W1", units, "1", "") for i in range(n)]

    def test_skips_weekends(self):
        res = self.pipeline(self.blanks(10), start=dt.date(2026, 3, 6), weeks=1, capacity=1)
        days = sorted({r["date"] for r in res["rows"]})
        self.assertEqual(days, ["2026-03-06", "2026-03-09", "2026-03-10", "2026-03-11", "2026-03-12"])
        self.assertTrue(all(dt.date.fromisoformat(d).weekday() < 5 for d in days))

    def test_capacity_respected(self):
        res = self.pipeline(self.blanks(10), capacity=3)
        counts = {}
        for r in res["rows"]:
            counts[r["date"]] = counts.get(r["date"], 0) + 1
        self.assertEqual(counts["2026-03-02"], 3)
        self.assertTrue(max(counts.values()) <= 3)

    def test_carry_forward(self):
        res = self.pipeline(self.blanks(4), capacity=2)
        first = [r for r in res["rows"] if r["date"] == "2026-03-02"]
        second = [r for r in res["rows"] if r["date"] == "2026-03-03"]
        self.assertEqual(len(first), 2)
        self.assertEqual(len(second), 2)
        self.assertEqual({r["priority_reason"] for r in second}, {"overdue 1d"})
        self.assertEqual(len({r["item"] for r in first + second}), 4)

    def test_priority_overdue_first(self):
        res = self.pipeline([("HI", "W1", 1000, "1", ""), ("LO", "W1", 1, "1", "2025-01-01")], capacity=1)
        row = res["rows"][0]
        self.assertEqual((row["date"], row["item"], row["class"]), ("2026-03-02", "LO", "C"))
        self.assertEqual(row["priority_reason"], "overdue 60d")

    def test_priority_tiebreak_class(self):
        rows = [("C1", "W1", 50, "1", ""), ("A1", "W1", 800, "1", ""), ("B1", "W1", 150, "1", "")]
        res = self.pipeline(rows, capacity=1)
        self.assertEqual([r["item"] for r in res["rows"][:3]], ["A1", "B1", "C1"])
        self.assertEqual(res["rows"][0]["priority_reason"], "class A")

    def test_priority_multiplier_before_class(self):
        finds = [[("R1", "high", "LOWC", "W1", "UNEXPLAINED")]]
        res = self.pipeline([("HIA", "W1", 1000, "1", ""), ("LOWC", "W1", 1, "1", "")], finds=finds, capacity=1)
        self.assertEqual((res["rows"][0]["item"], res["rows"][0]["priority_reason"]), ("LOWC", "uplift x4 (score 4)"))

    def test_never_counted_due_at_start(self):
        res = self.pipeline([("X", "W1", 10, "1", "")], capacity=1)
        self.assertEqual(res["rows"][0]["date"], "2026-03-02")
        self.assertNotIn("PLN001", self.codes(res))

    def test_repeat_after_interval(self):
        res = self.pipeline([("X", "W1", 10, "1", "")], weeks=6, capacity=1)
        self.assertEqual([r["date"] for r in res["rows"]], ["2026-03-02", "2026-04-01"])

    def test_horizon_end(self):
        finds = [[("R1", "high", "X", "W1", "UNEXPLAINED")]]
        res = self.pipeline([("X", "W1", 10, "1", "")], finds=finds, weeks=1, capacity=1)
        self.assertEqual(res["plan"][0]["interval_days"], 7)
        self.assertEqual([r["date"] for r in res["rows"]], ["2026-03-02"])  # next due 03-09 is outside
        res = self.pipeline(self.blanks(30), weeks=2, capacity=30)
        self.assertTrue(max(r["date"] for r in res["rows"]) <= "2026-03-15")

    def test_pln001(self):
        res = self.pipeline([("X", "W1", 10, "1", "2025-01-01"), ("Y", "W1", 10, "1", ""), ("Z", "W1", 10, "1", "2026-03-01")])
        texts = [c.text for c in res["checks"] if c.code == "PLN001"]
        self.assertEqual(len(texts), 1)
        self.assertIn("X/W1", texts[0])

    def test_pln002(self):
        res = self.pipeline(self.blanks(7), start=dt.date(2026, 3, 6), weeks=1, capacity=1)
        self.assertEqual(res["backlog"], 2)
        msg = [c.text for c in res["checks"] if c.code == "PLN002"]
        self.assertEqual(len(msg), 1)
        self.assertTrue(msg[0].startswith("2 item"))
        res = self.pipeline(self.blanks(2), capacity=5)
        self.assertEqual(res["backlog"], 0)
        self.assertNotIn("PLN002", self.codes(res))

    def test_pln003_reasons(self):
        finds = [[("REC002", "low", "X", "W1", "EXPLAINED"), ("REC001", "low", "X", "W1", "EXPLAINED")]]
        res = self.pipeline([("X", "W1", 10, "1", ""), ("Y", "W1", 10, "1", "")], finds=finds)
        texts = [c.text for c in res["checks"] if c.code == "PLN003"]
        self.assertEqual(len(texts), 1)
        self.assertIn("rules: REC001, REC002", texts[0])
        self.assertEqual(res["plan"][0]["reasons"], "REC001;REC002")


class DataCheckTests(Base):
    def load(self, rows):
        checks = []
        items, _ = core.load_items(self.items_file(rows), checks)
        return items, [(c.code, c.level) for c in checks]

    def test_abc001_negative(self):
        items, checks = self.load([("X", "W1", -5, "1", ""), ("Y", "W1", 5, "-1", ""), ("Z", "W1", 5, "1", "")])
        self.assertEqual(checks, [("ABC001", "ERROR")] * 2)
        self.assertEqual([i.item for i in items], ["Z"])

    def test_abc001_non_numeric(self):
        _, checks = self.load([("X", "W1", "abc", "1", ""), ("Y", "W1", "5", "NaN", ""), ("Z", "W1", "", "1", "")])
        self.assertEqual(checks, [("ABC001", "ERROR")] * 3)

    def test_abc001_bad_date(self):
        _, checks = self.load([("X", "W1", 5, "1", "2026-13-45"), ("Y", "W1", 5, "1", "03/01/2026")])
        self.assertEqual(checks, [("ABC001", "ERROR")] * 2)

    def test_abc002(self):
        res = self.pipeline([("X", "W1", 0, "5", ""), ("Y", "W1", 5, "1", "")])
        self.assertEqual([c.level for c in res["checks"] if c.code == "ABC002"], ["WARN"])
        self.assertEqual(res["classes"][-1]["class"], "C")

    def test_abc005(self):
        _, checks = self.load([("DEMO-1", "W1", 5, "1", ""), (" demo-1 ", "w1", 9, "1", "")])
        self.assertEqual(checks, [("ABC005", "ERROR")])


class OutputTests(Base):
    def setUp(self):
        super().setUp()
        self.items = self.items_file([("A1", "W1", 800, "1", ""), ("B1", "W1", 150, "1", "2026-01-05"),
                                      ("C1", "W2", 50, "1", "")])

    def test_classification_csv_columns(self):
        out = os.path.join(self.tmp, "o")
        self.assertEqual(run("classify", "--items", self.items, "--out", out)[0], 0)
        rows = read_csv(os.path.join(out, "classification.csv"))
        self.assertEqual(rows[0], ["rank", "item", "warehouse", "annual_value", "cum_share", "class"])
        self.assertEqual(rows[1], ["1", "A1", "W1", "800.00", "0.8000", "A"])

    def test_plan_csv_columns(self):
        out = os.path.join(self.tmp, "o")
        self.assertEqual(run("plan", "--items", self.items, "--out", out)[0], 0)
        rows = read_csv(os.path.join(out, "plan.csv"))
        self.assertEqual(rows[0], ["rank", "item", "warehouse", "annual_value", "cum_share", "class",
                                   "base_freq", "score", "multiplier", "freq", "interval_days", "reasons"])
        self.assertEqual(rows[1][6:], ["12", "0", "1", "12", "30", ""])

    def test_schedule_csv_sorted(self):
        out = os.path.join(self.tmp, "o")
        code, _, _ = run("schedule", "--items", self.items, "--start", "2026-03-02", "--weeks", "8",
                         "--capacity", "1", "--out", out)
        self.assertEqual(code, 0)
        rows = read_csv(os.path.join(out, "schedule.csv"))
        self.assertEqual(rows[0], ["date", "item", "warehouse", "class", "freq", "priority_reason"])
        keys = [(r[0], r[1], r[2]) for r in rows[1:]]
        self.assertTrue(len(keys) > 3)
        self.assertEqual(keys, sorted(keys))

    def test_formats(self):
        _, csv_out, _ = run("classify", "--items", self.items, "--format", "csv")
        self.assertTrue(csv_out.startswith("rank,item,warehouse"))
        _, md_out, _ = run("classify", "--items", self.items, "--format", "md")
        self.assertTrue(md_out.startswith("| rank | item |"))
        self.assertEqual(run("classify", "--items", self.items, "--format", "xml")[0], 2)


class CliTests(Base):
    def test_exit_0(self):
        path = self.items_file([("X", "W1", 5, "1", "")])
        self.assertEqual(run("classify", "--items", path)[0], 0)

    def test_exit_1_dup_key(self):
        sample.generate(self.tmp)
        code, _, err = run("plan", "--items", os.path.join(self.tmp, "items_bad.csv"))
        self.assertEqual(code, 1)
        self.assertIn("ABC005 ERROR", err)
        path = self.items_file([("X", "W1", -1, "1", "")], "neg.csv")
        self.assertEqual(run("classify", "--items", path)[0], 1)

    def test_exit_2_missing_column(self):
        path = os.path.join(self.tmp, "bad.csv")
        with open(path, "w") as handle:
            handle.write("item,warehouse,annual_units\nX,W1,5\n")
        code, _, err = run("classify", "--items", path)
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("error: "))
        self.assertIn("unit_cost", err)
        good = self.items_file([("X", "W1", 5, "1", "")])
        bad_find = os.path.join(self.tmp, "f.csv")
        with open(bad_find, "w") as handle:
            handle.write("rule,item\nR1,X\n")
        self.assertEqual(run("plan", "--items", good, "--findings", bad_find)[0], 2)

    def test_exit_2_other_errors(self):
        good = self.items_file([("X", "W1", 5, "1", "")])
        self.assertEqual(run("classify", "--items", os.path.join(self.tmp, "nope.csv"))[0], 2)
        self.assertEqual(run("schedule", "--items", good, "--start", "2026-02-30", "--capacity", "1")[0], 2)
        self.assertEqual(run("schedule", "--items", good, "--start", "2026-03-02", "--capacity", "0")[0], 2)
        self.assertEqual(run("plan", "--items", good, "--freq", "A=0")[0], 2)
        self.assertEqual(run("plan", "--items", good, "--freq", "D=3")[0], 2)
        self.assertEqual(run("nonsense")[0], 2)

    def test_findings_two_files(self):
        items = self.items_file([("X", "W1", 5, "1", "")])
        f1 = self.findings_file([("R1", "high", "X", "W1", "EXPLAINED")], "a.csv")
        f2 = self.findings_file([("R2", "low", "X", "W1", "EXPLAINED")], "b.csv")
        _, out, _ = run("plan", "--items", items, "--findings", f1, f2, "--format", "csv")
        self.assertEqual(out.splitlines()[1].split(",")[7], "4")  # score 3 + 1
        _, out, _ = run("plan", "--items", items, "--findings", f1, "--findings", f2, "--format", "csv")
        self.assertEqual(out.splitlines()[1].split(",")[7], "4")

    def test_generate_sample_files(self):
        self.assertEqual(run("generate-sample", "--out", self.tmp)[0], 0)
        for name in ("items.csv", "findings_run1.csv", "findings_run2.csv", "items_bad.csv", "planted.json"):
            self.assertTrue(os.path.exists(os.path.join(self.tmp, name)), name)
        self.assertEqual(len(read_csv(os.path.join(self.tmp, "items.csv"))), 61)
        self.assertEqual(len(read_csv(os.path.join(self.tmp, "findings_run1.csv"))), 13)
        self.assertEqual(len(read_csv(os.path.join(self.tmp, "findings_run2.csv"))), 7)
        self.assertEqual({r[1] for r in read_csv(os.path.join(self.tmp, "items.csv"))[1:]}, {"W1", "W2"})

    def test_planted_match(self):
        sample.generate(self.tmp)
        with open(os.path.join(self.tmp, "planted.json"), encoding="utf-8") as handle:
            planted = json.load(handle)
        out = os.path.join(self.tmp, "o")
        code, _, _ = run("plan", "--items", os.path.join(self.tmp, "items.csv"),
                         "--findings", os.path.join(self.tmp, "findings_run1.csv"),
                         os.path.join(self.tmp, "findings_run2.csv"), "--out", out)
        self.assertEqual(code, 0)
        rows = read_csv(os.path.join(out, "plan.csv"))[1:]
        got = {"%s/%s" % (r[1], r[2]): (r[5], int(r[7]), int(r[9])) for r in rows}
        for key, exp in planted["expected"].items():
            self.assertEqual(got[key], (exp["class"], exp["score"], exp["freq"]), key)
        self.assertIn("DEMO-1042/W2", planted["expected"])
        self.assertEqual(planted["expected"]["DEMO-1042/W2"], {"class": "C", "score": 5, "freq": 4})
        counts = {c: sum(1 for r in rows if r[5] == c) for c in "ABC"}
        self.assertEqual(counts, {"A": 10, "B": 15, "C": 35})
        never = [r for r in read_csv(os.path.join(self.tmp, "items.csv"))[1:] if r[5] == ""]
        self.assertEqual(sorted("%s/%s" % (r[0], r[1]) for r in never), sorted(planted["never_counted"]))
        _, _, err = run("plan", "--items", os.path.join(self.tmp, "items.csv"),
                        "--findings", os.path.join(self.tmp, "findings_run1.csv"))
        for code in ("ABC002", "ABC003", "ABC004"):
            self.assertIn(code, err)

    def test_demo_deterministic(self):
        d1, d2 = os.path.join(self.tmp, "d1"), os.path.join(self.tmp, "d2")
        code1, out1, _ = run("demo", "--out", d1)
        code2, out2, _ = run("demo", "--out", d2)
        self.assertEqual((code1, code2), (0, 0))
        self.assertEqual(out1, out2)
        for name in ("classification.csv", "plan.csv", "schedule.csv"):
            with open(os.path.join(d1, name), "rb") as a, open(os.path.join(d2, name), "rb") as b:
                self.assertEqual(a.read(), b.read(), name)

    def test_demo_output(self):
        code, out, _ = run("demo")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"(?m)^A 10 items \d+\.\d% of value$")
        self.assertRegex(out, r"(?m)^B 15 items ")
        self.assertRegex(out, r"(?m)^C 35 items ")
        self.assertIn("DEMO-1042/W2: class C, score 5, freq 1 -> 4, interval 91 days", out)
        self.assertRegex(out.splitlines()[-1], r"^Scheduled \d+ counts over 8 weeks; backlog at end: \d+$")
        self.assertEqual(len(re.findall(r"(?m)^2026-\d\d-\d\d ", out)), 10)

    def test_samples_match_generator(self):
        sample.generate(self.tmp)
        root = os.path.join(os.path.dirname(__file__), "..", "samples")
        names = sorted(os.listdir(self.tmp))
        self.assertEqual(sorted(os.listdir(root)), names)
        for name in names:
            with open(os.path.join(root, name), "rb") as a, open(os.path.join(self.tmp, name), "rb") as b:
                self.assertEqual(a.read().splitlines(), b.read().splitlines(), name)  # splitlines ignores CRLF

    def test_no_float_in_source(self):
        root = os.path.join(os.path.dirname(__file__), "..", "cycleplan")
        for name in os.listdir(root):
            if name.endswith(".py"):
                with open(os.path.join(root, name), encoding="utf-8") as handle:
                    self.assertNotIn("float(", handle.read(), name)


if __name__ == "__main__":
    unittest.main()
