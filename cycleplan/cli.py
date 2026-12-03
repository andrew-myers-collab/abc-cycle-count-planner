"""Command line interface for cycleplan."""
import argparse
import csv
import datetime as dt
import os
import sys
import tempfile
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from . import core, sample

CLASS_COLS = ["rank", "item", "warehouse", "annual_value", "cum_share", "class"]
PLAN_COLS = CLASS_COLS + ["base_freq", "score", "multiplier", "freq", "interval_days", "reasons"]
SCHEDULE_COLS = ["date", "item", "warehouse", "class", "freq", "priority_reason"]
DEMO_START, DEMO_WEEKS, DEMO_CAPACITY = "2026-03-02", 8, 6


class Parser(argparse.ArgumentParser):
    def error(self, message):
        sys.stderr.write("error: %s\n" % message)
        raise SystemExit(2)


def cut_value(text):
    try:
        value = Decimal(text)
    except InvalidOperation:
        value = None
    if value is None or not value.is_finite():
        raise argparse.ArgumentTypeError("not a number: %s" % text)
    return value


def parse_freq(text):
    freq = dict(core.DEFAULT_FREQ)
    for part in text.split(","):
        name, _, number = part.partition("=")
        name = name.strip().upper()
        if name not in freq or not number.strip().isdigit() or int(number) < 1:
            raise core.UsageError("bad --freq entry '%s'; use A=12,B=4,C=1" % part)
        freq[name] = int(number)
    return freq


def positive_int(text):
    if not text.isdigit() or int(text) < 1:
        raise argparse.ArgumentTypeError("must be a positive integer: %s" % text)
    return int(text)


def build_parser():
    parser = Parser(prog="cycleplan", allow_abbrev=False,
                    description="ABC classification and cycle count planning.")
    sub = parser.add_subparsers(dest="command", required=True, parser_class=Parser)

    def common(p, items=True):
        if items:
            p.add_argument("--items", required=True, metavar="FILE")
        p.add_argument("--format", choices=["text", "csv", "md"], default="text")
        p.add_argument("--out", metavar="DIR")

    def cuts(p):
        p.add_argument("--a-cut", type=cut_value, default=Decimal("0.80"))
        p.add_argument("--b-cut", type=cut_value, default=Decimal("0.95"))

    def planning(p):
        p.add_argument("--findings", action="extend", nargs="+", default=[], metavar="FILE")
        p.add_argument("--freq", default="A=12,B=4,C=1")
        p.add_argument("--max-freq", type=positive_int, default=52)
        cuts(p)

    p = sub.add_parser("classify", allow_abbrev=False)
    common(p)
    cuts(p)
    p = sub.add_parser("plan", allow_abbrev=False)
    common(p)
    planning(p)
    p = sub.add_parser("schedule", allow_abbrev=False)
    common(p)
    planning(p)
    p.add_argument("--start", required=True, metavar="YYYY-MM-DD")
    p.add_argument("--weeks", type=positive_int, default=12)
    p.add_argument("--capacity", type=positive_int, required=True)
    p = sub.add_parser("generate-sample", allow_abbrev=False)
    p.add_argument("--out", required=True, metavar="DIR")
    p = sub.add_parser("demo", allow_abbrev=False)
    p.add_argument("--out", metavar="DIR")
    return parser


def public(rows, cols):
    return [{c: r[c] for c in cols} for r in rows]


def render(cols, rows, fmt):
    """Return the table as text, CSV, or Markdown."""
    cells = [[str(r[c]) for c in cols] for r in rows]
    if fmt == "csv":
        import io
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(cols)
        writer.writerows(cells)
        return buf.getvalue()
    if fmt == "md":
        lines = ["| " + " | ".join(cols) + " |", "|" + "|".join(" --- " for _ in cols) + "|"]
        lines += ["| " + " | ".join(c.replace("|", "\\|") for c in row) + " |" for row in cells]
        return "\n".join(lines) + "\n"
    widths = [max([len(c)] + [len(row[i]) for row in cells]) for i, c in enumerate(cols)]
    fmt_row = lambda row: "  ".join(v.ljust(w) for v, w in zip(row, widths)).rstrip()
    return "\n".join([fmt_row(cols)] + [fmt_row(r) for r in cells]) + "\n"


def write_csv(out_dir, name, cols, rows):
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, name), "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(cols)
        writer.writerows([[r[c] for c in cols] for r in rows])


def check_cuts(a_cut, b_cut):
    if not (0 < a_cut < b_cut <= 1):
        raise core.UsageError("cut values must satisfy 0 < a-cut < b-cut <= 1")


def run_plan(args, checks):
    """Load, classify, and plan. Return (items, plan rows)."""
    check_cuts(args.a_cut, args.b_cut)
    freq = parse_freq(args.freq)
    items, known = core.load_items(args.items, checks)
    classes = core.classify(items, args.a_cut, args.b_cut, checks)
    scores = core.score_findings(args.findings, known, checks)
    return items, core.build_plan(classes, scores, freq, args.max_freq, checks)


def finish(checks):
    for c in checks:
        sys.stderr.write("%s %s: %s\n" % (c.code, c.level, c.text))
    return 1 if any(c.code in core.ERROR_CODES for c in checks) else 0


def cmd_classify(args, checks):
    check_cuts(args.a_cut, args.b_cut)
    items, _ = core.load_items(args.items, checks)
    rows = public(core.classify(items, args.a_cut, args.b_cut, checks), CLASS_COLS)
    sys.stdout.write(render(CLASS_COLS, rows, args.format))
    if args.out:
        write_csv(args.out, "classification.csv", CLASS_COLS, rows)


def cmd_plan(args, checks):
    _, plan = run_plan(args, checks)
    rows = public(plan, PLAN_COLS)
    sys.stdout.write(render(PLAN_COLS, rows, args.format))
    if args.out:
        write_csv(args.out, "plan.csv", PLAN_COLS, rows)


def make_schedule(args, checks):
    start = core.to_date(args.start)
    if start is None:
        raise core.UsageError("bad --start '%s'; use YYYY-MM-DD" % args.start)
    items, plan = run_plan(args, checks)
    rows, backlog = core.build_schedule(plan, items, start, args.weeks, args.capacity, checks)
    return plan, rows, backlog


def cmd_schedule(args, checks):
    _, rows, _ = make_schedule(args, checks)
    sys.stdout.write(render(SCHEDULE_COLS, rows, args.format))
    if args.out:
        write_csv(args.out, "schedule.csv", SCHEDULE_COLS, rows)


def percent(part, total):
    if total == 0:
        return "0.0"
    return str((part * 100 / total).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def cmd_demo(args, checks):
    with tempfile.TemporaryDirectory() as tmp:
        sample.generate(tmp)
        ns = argparse.Namespace(
            items=os.path.join(tmp, "items.csv"),
            findings=[os.path.join(tmp, "findings_run1.csv"), os.path.join(tmp, "findings_run2.csv")],
            freq="A=12,B=4,C=1", max_freq=52, a_cut=Decimal("0.80"), b_cut=Decimal("0.95"),
            start=DEMO_START, weeks=DEMO_WEEKS, capacity=DEMO_CAPACITY)
        plan, rows, backlog = make_schedule(ns, checks)
    total = sum((p["_value"] for p in plan), Decimal(0))
    out = []
    for cls in "ABC":
        mine = [p for p in plan if p["class"] == cls]
        share = percent(sum((p["_value"] for p in mine), Decimal(0)), total)
        out.append("%s %d items %s%% of value" % (cls, len(mine), share))
    out.append("")
    out.append("Uplifted items:")
    for p in sorted((p for p in plan if p["multiplier"] > 1), key=lambda p: (p["item"], p["warehouse"])):
        out.append("%s/%s: class %s, score %d, freq %d -> %d, interval %d days" % (
            p["item"], p["warehouse"], p["class"], p["score"], p["base_freq"], p["freq"], p["interval_days"]))
    out.append("")
    out.append("First 10 schedule rows:")
    sys.stdout.write("\n".join(out) + "\n" + render(SCHEDULE_COLS, rows[:10], "text") + "\n")
    sys.stdout.write("Scheduled %d counts over %d weeks; backlog at end: %d\n" % (len(rows), DEMO_WEEKS, backlog))
    if args.out:
        write_csv(args.out, "classification.csv", CLASS_COLS, public(plan, CLASS_COLS))
        write_csv(args.out, "plan.csv", PLAN_COLS, public(plan, PLAN_COLS))
        write_csv(args.out, "schedule.csv", SCHEDULE_COLS, rows)


def main(argv=None):
    args = build_parser().parse_args(argv)
    checks = []
    try:
        if args.command == "generate-sample":
            sample.generate(args.out)
            sys.stdout.write("Wrote sample files to %s\n" % args.out)
            return 0
        {"classify": cmd_classify, "plan": cmd_plan, "schedule": cmd_schedule, "demo": cmd_demo}[args.command](args, checks)
    except core.UsageError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 2
    return finish(checks)
