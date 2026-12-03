"""Core logic: load items, classify, score findings, build the schedule."""
import csv
import datetime as dt
import os
import re
from collections import namedtuple
from decimal import Decimal, ROUND_HALF_UP

ITEM_COLS = ["item", "warehouse", "description", "annual_units", "unit_cost", "last_count_date"]
FINDING_COLS = ["rule", "severity", "item", "warehouse", "status"]
DEFAULT_FREQ = {"A": 12, "B": 4, "C": 1}
CLASS_ORDER = {"A": 0, "B": 1, "C": 2}
WEIGHTS = {"high": 3, "medium": 2, "low": 1}
ERROR_CODES = ("ABC001", "ABC005")

Check = namedtuple("Check", "code level text")
Item = namedtuple("Item", "item warehouse units cost last value")


class UsageError(Exception):
    """Bad option, unreadable file, or missing column. Exit code 2."""


def key_of(item, warehouse):
    return (item.strip().upper(), warehouse.strip().upper())


def to_decimal(text):
    try:
        value = Decimal(text.strip())
    except Exception:
        return None
    return value if value.is_finite() else None


def to_date(text):
    text = text.strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return None
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        return None


def read_rows(path, required):
    """Read a UTF-8 CSV file. Return a list of dicts. Raise UsageError on a problem."""
    try:
        with open(path, newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            names = [n.strip() for n in (reader.fieldnames or [])]
            missing = [c for c in required if c not in names]
            if missing:
                raise UsageError("%s: missing column(s): %s" % (path, ", ".join(missing)))
            reader.fieldnames = names
            return [{k: (v or "") for k, v in row.items() if k is not None} for row in reader]
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        raise UsageError("cannot read %s: %s" % (path, exc))


def load_items(path, checks):
    """Return (valid items, set of all keys seen). Add ABC001 and ABC005 checks."""
    items, seen = [], set()
    for line, row in enumerate(read_rows(path, ITEM_COLS), start=2):
        key = key_of(row["item"], row["warehouse"])
        label = "%s/%s (line %d)" % (key[0], key[1], line)
        duplicate = key in seen
        seen.add(key)
        if duplicate:
            checks.append(Check("ABC005", "ERROR", "duplicate key %s; row ignored" % label))
            continue
        units = to_decimal(row["annual_units"])
        cost = to_decimal(row["unit_cost"])
        blank_date = row["last_count_date"].strip() == ""
        last = None if blank_date else to_date(row["last_count_date"])
        problems = []
        if units is None or units < 0:
            problems.append("annual_units")
        if cost is None or cost < 0:
            problems.append("unit_cost")
        if not blank_date and last is None:
            problems.append("last_count_date")
        if problems:
            checks.append(Check("ABC001", "ERROR", "bad %s for %s; item skipped" % (", ".join(problems), label)))
            continue
        items.append(Item(key[0], key[1], units, cost, last, units * cost))
    return items, seen


def money(value):
    return str(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def classify(items, a_cut, b_cut, checks):
    """Return classification rows (dicts), best value first."""
    ordered = sorted(items, key=lambda i: (-i.value, i.item, i.warehouse))
    total = sum((i.value for i in ordered), Decimal(0))
    rows, running = [], Decimal(0)
    for rank, it in enumerate(ordered, start=1):
        if total == 0:
            cls, cum_share = "C", Decimal("0.0000")
        else:
            before = running / total
            cls = "A" if before < a_cut else "B" if before < b_cut else "C"
            cum_share = ((running + it.value) / total).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        if it.value == 0:
            checks.append(Check("ABC002", "WARN", "annual value is 0 for %s/%s; class C" % (it.item, it.warehouse)))
        running += it.value
        rows.append({"rank": rank, "item": it.item, "warehouse": it.warehouse,
                     "annual_value": money(it.value), "cum_share": str(cum_share), "class": cls,
                     "_value": it.value})
    return rows


def multiplier_for(score):
    return 1 if score == 0 else 2 if score <= 3 else 4


def score_findings(paths, known_keys, checks):
    """Return {key: (score, set of rules)}. Each row counts once."""
    result = {}
    for path in paths:
        for line, row in enumerate(read_rows(path, FINDING_COLS), start=2):
            key = key_of(row["item"], row["warehouse"])
            if key not in known_keys:
                checks.append(Check("ABC003", "WARN", "%s line %d: %s/%s not in items; ignored" % (os.path.basename(path), line, key[0], key[1])))
                continue
            severity = row["severity"].strip().lower()
            weight = WEIGHTS.get(severity)
            if weight is None:
                weight = 1
                checks.append(Check("ABC004", "WARN", "%s line %d: unknown severity '%s' for %s/%s; weight 1" % (os.path.basename(path), line, row["severity"].strip(), key[0], key[1])))
            if row["status"].strip().upper() == "UNEXPLAINED":
                weight += 1
            score, rules = result.get(key, (0, set()))
            if row["rule"].strip():
                rules = rules | {row["rule"].strip()}
            result[key] = (score + weight, rules)
    return result


def build_plan(classes, scores, freq, max_freq, checks):
    """Add frequency columns to the classification rows."""
    rows = []
    for row in classes:
        score, rules = scores.get((row["item"], row["warehouse"]), (0, set()))
        mult = multiplier_for(score)
        base = freq[row["class"]]
        final = min(max_freq, base * mult)
        out = dict(row)
        out.update({"base_freq": base, "score": score, "multiplier": mult, "freq": final,
                    "interval_days": 365 // final, "reasons": ";".join(sorted(rules))})
        if mult > 1:
            checks.append(Check("PLN003", "INFO", "%s/%s multiplier x%d (score %d); rules: %s" % (
                row["item"], row["warehouse"], mult, score, ", ".join(sorted(rules)) or "none")))
        rows.append(out)
    return rows


def build_schedule(plan, items, start, weeks, capacity, checks):
    """Return (schedule rows, backlog count). Deterministic."""
    last = {(i.item, i.warehouse): i.last for i in items}
    due = {}
    for p in plan:
        k = (p["item"], p["warehouse"])
        due[k] = start if last[k] is None else last[k] + dt.timedelta(days=p["interval_days"])
        if due[k] < start:
            checks.append(Check("PLN001", "WARN", "%s/%s overdue at start (due %s)" % (k[0], k[1], due[k])))
    rows = []
    horizon = weeks * 7
    for offset in range(horizon):
        day = start + dt.timedelta(days=offset)
        if day.weekday() >= 5:
            continue
        ready = [p for p in plan if due[(p["item"], p["warehouse"])] <= day]
        ready.sort(key=lambda p: (-(day - due[(p["item"], p["warehouse"])]).days, -p["multiplier"],
                                  CLASS_ORDER[p["class"]], p["item"], p["warehouse"]))
        for p in ready[:capacity]:
            k = (p["item"], p["warehouse"])
            late = (day - due[k]).days
            if late > 0:
                reason = "overdue %dd" % late
            elif p["multiplier"] > 1:
                reason = "uplift x%d (score %d)" % (p["multiplier"], p["score"])
            else:
                reason = "class %s" % p["class"]
            rows.append({"date": day.isoformat(), "item": p["item"], "warehouse": p["warehouse"],
                         "class": p["class"], "freq": p["freq"], "priority_reason": reason})
            due[k] = day + dt.timedelta(days=p["interval_days"])
    end = start + dt.timedelta(days=horizon - 1)
    backlog = sum(1 for d in due.values() if d <= end)
    if backlog:
        checks.append(Check("PLN002", "WARN", "%d item(s) still due at end of horizon (%s) and not scheduled" % (backlog, end)))
    rows.sort(key=lambda r: (r["date"], r["item"], r["warehouse"]))
    return rows, backlog
