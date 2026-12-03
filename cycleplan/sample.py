"""Synthetic sample data. All names and numbers are fake. Fixed seed 42."""
import csv
import datetime as dt
import json
import os
import random
from decimal import Decimal

START = dt.date(2026, 3, 2)  # the demo start date
COSTS = [Decimal(c) for c in ("0.35", "0.80", "1.25", "2.40", "4.75", "9.90")]
BASE_INTERVAL = {"A": 30, "B": 91, "C": 365}
NEVER_COUNTED = (18, 35)  # ranks
OVERDUE = (6, 14, 28)
ZERO_VALUE = 60
FIND_HEADER = ["rule", "name", "severity", "item", "warehouse", "lot", "status",
               "wms_qty", "erp_qty", "drift", "explained", "residual", "message"]

# rank -> (expected score, expected freq). Set by hand from the finding rows below.
PLANTED = {40: (5, 4), 5: (4, 48), 8: (3, 24), 12: (2, 8), 15: (4, 16), 20: (3, 8),
           22: (4, 16), 3: (1, 24), 30: (2, 2), 45: (2, 2), 2: (0, 12)}

# (rank, rule, severity, status) per run. Rank 40 becomes DEMO-1042 in W2.
RUN1 = [(40, "REC001", "high", "UNEXPLAINED"), (5, "REC002", "medium", "UNEXPLAINED"),
        (5, "REC004", "low", "EXPLAINED"), (12, "REC001", "low", "EXPLAINED"),
        (15, "REC003", "medium", "EXPLAINED_PENDING"), (15, "REC003", "low", "UNEXPLAINED"),
        (30, "REC002", "low", "UNEXPLAINED"), (8, "REC001", "medium", "EXPLAINED"),
        (8, "REC005", "critical", "EXPLAINED"),  # unknown severity
        (20, "REC001", "low", "EXPLAINED"), (20, "REC004", "low", "EXPLAINED"),
        (None, "REC001", "high", "UNEXPLAINED")]  # unknown item
RUN2 = [(40, "REC001", "low", "EXPLAINED"), (12, "REC002", "low", "EXPLAINED"),
        (20, "REC002", "low", "EXPLAINED"), (22, "REC003", "high", "UNEXPLAINED"),
        (3, "REC001", "low", "EXPLAINED"), (45, "REC004", "medium", "EXPLAINED")]


def design_values():
    """Return 60 annual values (rank 1 first): Pareto-like, last one is 0."""
    a = [int(Decimal(240000) * Decimal(r) ** Decimal("-0.9")) for r in range(1, 11)]
    b = [int(Decimal(15000) * Decimal("0.93") ** k) for k in range(15)]
    c = [int(Decimal(4800) * Decimal("0.9") ** k) for k in range(34)]
    return a + b + c + [0]


def class_of_rank(rank):
    return "A" if rank <= 10 else "B" if rank <= 25 else "C"


def write(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def generate(out_dir):
    rng = random.Random(42)
    os.makedirs(out_dir, exist_ok=True)
    ids = ["DEMO-%d" % (1001 + i) for i in range(60)]
    rng.shuffle(ids)
    swap = ids.index("DEMO-1042")
    ids[39], ids[swap] = ids[swap], ids[39]  # rank 40 is DEMO-1042
    wh = {r: rng.choice(["W1", "W2"]) for r in range(1, 61)}
    wh[40] = "W2"
    who = lambda r: (ids[r - 1], wh[r])
    items = []
    for rank, value in enumerate(design_values(), start=1):
        cost = rng.choice([c for c in COSTS if value >= 20 * c]) if value else Decimal("1.50")
        units = max(1, int((value / cost).to_integral_value())) if value else 0
        cls = class_of_rank(rank)
        interval = 365 // PLANTED[rank][1] if rank in PLANTED else BASE_INTERVAL[cls]
        if rank in NEVER_COUNTED:
            last = ""
        elif rank in OVERDUE:
            last = (START - dt.timedelta(days=BASE_INTERVAL[cls] + rng.randint(5, 40))).isoformat()
        else:
            last = (START - dt.timedelta(days=rng.randint(1, interval - 1))).isoformat()
        items.append([ids[rank - 1], wh[rank], "Demo item %s" % ids[rank - 1][5:], units, str(cost), last])
    items.sort(key=lambda r: (r[0], r[1]))
    header = ["item", "warehouse", "description", "annual_units", "unit_cost", "last_count_date"]
    write(os.path.join(out_dir, "items.csv"), header, items)
    write(os.path.join(out_dir, "items_bad.csv"), header, items + [items[0]])  # duplicate key

    def finding_rows(spec):
        rows = []
        for rank, rule, severity, status in spec:
            item, ware = ("DEMO-9999", "W1") if rank is None else who(rank)
            drift = "-3" if status == "UNEXPLAINED" else "-1"
            rows.append([rule, "Demo rule %s" % rule[-3:], severity, item, ware, "", status,
                         "97", "100", drift, "0" if status == "UNEXPLAINED" else "-2", "-1" if status == "UNEXPLAINED" else "0",
                         "Synthetic finding"])
        return rows
    write(os.path.join(out_dir, "findings_run1.csv"), FIND_HEADER, finding_rows(RUN1))
    write(os.path.join(out_dir, "findings_run2.csv"), FIND_HEADER, finding_rows(RUN2))

    expected = {"%s/%s" % who(r): {"class": class_of_rank(r), "score": s, "freq": f}
                for r, (s, f) in sorted(PLANTED.items())}
    planted = {
        "expected": expected,
        "never_counted": ["%s/%s" % who(r) for r in NEVER_COUNTED],
        "overdue_at_start": ["%s/%s" % who(r) for r in OVERDUE],
        "zero_value": "%s/%s" % who(ZERO_VALUE),
        "duplicate_key_file": "items_bad.csv",
    }
    with open(os.path.join(out_dir, "planted.json"), "w", encoding="utf-8", newline="\n") as handle:
        json.dump(planted, handle, indent=2, sort_keys=True)
        handle.write("\n")
