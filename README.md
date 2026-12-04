# abc-cycle-count-planner

[![ci](https://github.com/andrew-myers-collab/abc-cycle-count-planner/actions/workflows/ci.yml/badge.svg)](https://github.com/andrew-myers-collab/abc-cycle-count-planner/actions/workflows/ci.yml)

Cycle counting works best when valuable items are counted often and items that keep showing stock differences are counted even more often. This tool classifies items A, B, or C by annual value, raises the count frequency of items that have reconciliation findings, and builds a day-by-day count schedule within a daily capacity. It reads the `findings.csv` file that the sibling `inventory-reconciler` project writes.

The tool never decides a count result. It only proposes which items to count and when. Counts follow the site procedure.

## Quick start

Python 3.12 or later. Standard library only. No install step. Synthetic input files are committed in `samples/`.

```
python -m cycleplan demo
python -m cycleplan generate-sample --out samples   # fresh copy; the committed copy is in samples/
python -m cycleplan classify --items samples/items.csv
python -m cycleplan plan --items samples/items.csv --findings samples/findings_run1.csv samples/findings_run2.csv
python -m cycleplan schedule --items samples/items.csv --findings samples/findings_run1.csv samples/findings_run2.csv --start 2026-03-02 --weeks 8 --capacity 6
python -m unittest discover -s tests -t .
```

Common options: `--format text|csv|md` (default `text`) and `--out DIR` (also write `classification.csv`, `plan.csv`, or `schedule.csv`). `plan` and `schedule` also accept `--freq A=12,B=4,C=1`, `--max-freq 52`, `--a-cut 0.80`, and `--b-cut 0.95`. `--findings` takes one or more files. Messages and checks go to stderr, so `--format csv` output on stdout stays clean.

## Sample output

Output of `python -m cycleplan demo` (stdout; the sample data is generated with a fixed seed):

```
A 10 items 80.4% of value
B 15 items 14.8% of value
C 35 items 4.9% of value

Uplifted items:
DEMO-1005/W1: class B, score 3, freq 4 -> 8, interval 45 days
DEMO-1011/W1: class B, score 4, freq 4 -> 16, interval 22 days
DEMO-1017/W1: class A, score 4, freq 12 -> 48, interval 7 days
DEMO-1028/W2: class C, score 2, freq 1 -> 2, interval 182 days
DEMO-1031/W2: class B, score 4, freq 4 -> 16, interval 22 days
DEMO-1037/W2: class B, score 2, freq 4 -> 8, interval 45 days
DEMO-1042/W2: class C, score 5, freq 1 -> 4, interval 91 days
DEMO-1053/W1: class C, score 2, freq 1 -> 2, interval 182 days
DEMO-1055/W1: class A, score 1, freq 12 -> 24, interval 15 days
DEMO-1059/W1: class A, score 3, freq 12 -> 24, interval 15 days

First 10 schedule rows:
date        item       warehouse  class  freq  priority_reason
2026-03-02  DEMO-1021  W2         A      12    overdue 39d
2026-03-02  DEMO-1022  W2         B      4     class B
2026-03-02  DEMO-1045  W1         C      1     overdue 36d
2026-03-02  DEMO-1046  W1         B      4     overdue 11d
2026-03-02  DEMO-1049  W1         C      1     class C
2026-03-03  DEMO-1055  W1         A      24    uplift x2 (score 1)
2026-03-09  DEMO-1011  W1         B      16    overdue 1d
2026-03-09  DEMO-1017  W1         A      48    overdue 1d
2026-03-09  DEMO-1056  W1         A      12    overdue 2d
2026-03-10  DEMO-1012  W1         A      12    class A

Scheduled 46 counts over 8 weeks; backlog at end: 2
```

Check messages (for example `ABC003 WARN`, `PLN002 WARN`) go to stderr.

## File formats

UTF-8 CSV with a header row. Dates are `YYYY-MM-DD`. Quantities and costs are `decimal.Decimal`.

- `items.csv`: `item, warehouse, description, annual_units, unit_cost, last_count_date`. Example: `DEMO-1001,W1,Demo widget,5200,2.40,2026-01-12`. A blank `last_count_date` means never counted.
- `findings*.csv`: the `inventory-reconciler` format. Each file is one run. Only `rule`, `severity`, `item`, `warehouse`, and `status` are read.
- Key = item and warehouse, trimmed and upper-cased. Description is free text.
- `classification.csv`: `rank, item, warehouse, annual_value, cum_share, class`. `plan.csv` adds `base_freq, score, multiplier, freq, interval_days, reasons`. `schedule.csv`: `date, item, warehouse, class, freq, priority_reason`.

## ABC algorithm

1. `annual_value = annual_units * unit_cost`.
2. Sort by value descending, then item, then warehouse. Rank from 1.
3. For the item at rank r, `cum_before` = (sum of values of ranks 1 to r-1) / total.
4. Class A if `cum_before < a-cut`, else B if `cum_before < b-cut`, else C. If the total is 0, every item is C.

The item that crosses a cut stays in the higher class. Example with values 60 and 40 and `--a-cut 0.5`: item 1 has `cum_before` 0, so it is class A, although its cumulative share reaches 0.60. Item 2 has `cum_before` 0.60, which is not below 0.5, so it is class B. The printed `cum_share` includes the item's own value (4 decimals, round half up).

## Frequency and score

Each finding row adds a weight. Each row counts once, over all findings files.

| Severity | Weight | Extra |
| --- | --- | --- |
| high | 3 | +1 if status is `UNEXPLAINED` |
| medium | 2 | +1 if status is `UNEXPLAINED` |
| low | 1 | +1 if status is `UNEXPLAINED` |
| other | 1 (check `ABC004`) | +1 if status is `UNEXPLAINED` |

Score 0 gives multiplier 1. Score 1 to 3 gives 2. Score 4 or more gives 4. `freq = min(max-freq, base_freq * multiplier)` and `interval_days = floor(365 / freq)`. Examples: 12 gives 30 days, 4 gives 91, 1 gives 365, 24 gives 15, 48 gives 7.

## Schedule algorithm

1. `next_due` = `last_count_date + interval_days`. If the date is blank, `next_due` = start. `next_due < start` means overdue (`PLN001`).
2. For each workday from `--start` through `weeks * 7` calendar days (Monday to Friday only), take items with `next_due <= day`, sort them by priority, take the first `capacity`, and set `next_due = day + interval_days`. Items not taken carry forward.
3. Priority order: days overdue (more first), multiplier (higher first), class A before B before C, item, warehouse.
4. `priority_reason` is `overdue Nd`, `uplift xM (score S)`, or `class X`, whichever applies first in that order.

The schedule has no randomness. The CSV is sorted by date, item, warehouse.

## Checks

`ABC001` ERROR bad number or date (item skipped). `ABC002` WARN value is 0. `ABC003` WARN finding key not in `items.csv` (ignored). `ABC004` WARN unknown severity. `ABC005` ERROR duplicate key (later row ignored). `PLN001` WARN overdue at start. `PLN002` WARN items still due at the end of the horizon. `PLN003` INFO item with multiplier above 1 and the finding rules behind it. Exit codes: 0 done; 1 at least one ERROR check; 2 usage error, unreadable file, missing column, or bad option (`error: <text>` on stderr).

## Relation to inventory-reconciler

The `inventory-reconciler` project compares warehouse and ERP quantities and writes `findings.csv`. This tool reads that file as input and does not change it. Run the reconciler on different dates and pass each result as one `--findings` file.

## Design notes

- All value math uses `Decimal`. The source has no `float(`.
- The sample generator uses `random.Random(42)`. `planted.json` lists the planted items with expected classes, scores, and frequencies. The tests check them.
- `schedule` also accepts `--max-freq`, `--a-cut`, and `--b-cut` so it can build the same plan as `plan`.
- Rows in `schedule.csv` are sorted by date, then item, then warehouse. Priority only decides which items fit in a day.

## Limits

- Reads CSV files only. No live system, count entry, or variance posting.
- Item-level plans only. No lot or bin plans, no location routes, no labor planning by person, no statistical sampling.
- Workdays are Monday to Friday. No holidays, shifts, or labor rules.
- ABC (Pareto) classification and cycle counting are general inventory practice. No standard edition applies, so none is cited.

All data in this repository is synthetic.

## License

MIT. See [LICENSE](LICENSE).
