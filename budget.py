"""
Simple personal budgeting tool, organised around fortnightly pay periods.

Commands:
    python budget.py summary [--offset N]
        Show income, expenses, 50/30/20 split, and surplus for a pay period.
        --offset 0 (default) = the period containing today, 1 = next period,
        -1 = previous period, etc. Periods are computed from pay_anchor /
        pay_interval_days in budget_config.json.

    python budget.py calendar [--month YYYY-MM] [--html]
        Show a calendar of when payments/income are due in a given month.
        With --html, also writes calendar_YYYY-MM.html you can open in a browser.

    python budget.py import <path-to-westpac-export>
        Read a Westpac CSV or XLSX export, match transactions to your budget
        items by keyword, and store them so summary/calendar reflect actual
        progress. Safe to run repeatedly / with overlapping exports -
        duplicate transactions are skipped automatically.

    python budget.py list
        Print all configured income and expense items for reference.

Edit budget_config.json to change amounts, recurrence, categories, groups
(needs/wants/savings) and the keywords used to match bank transactions.
Each item recurs either:
  - every `interval_days` days from `anchor_date` (use this for anything
    that isn't paid on a fixed calendar day - fortnightly rent, a loan
    repaid every ~29 days, etc), or
  - on `due_day` (1-31) every calendar month.
"""

import argparse
import calendar
import csv
import io
import json
import math
import os
import sys
from datetime import datetime, date, timedelta

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "budget_config.json")
LOG_PATH = os.path.join(BASE_DIR, "data", "transactions_log.json")

GROUP_TARGETS = {"needs": 0.50, "wants": 0.30, "savings": 0.20}
GROUP_ORDER = ["needs", "wants", "savings"]


# ---------------------------------------------------------------- config ---

def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def save_config(config):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)


def load_log():
    if not os.path.exists(LOG_PATH):
        return []
    with open(LOG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def save_log(transactions):
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    with open(LOG_PATH, "w", encoding="utf-8") as f:
        json.dump(transactions, f, indent=2, default=str)


# ------------------------------------------------------------- pay periods -

def get_period_bounds(config, ref_date=None, offset=0):
    """Return (start, end) inclusive dates for the pay period at `offset`
    periods from the one containing `ref_date` (default: today)."""
    anchor = date.fromisoformat(config["pay_anchor"])
    interval = config["pay_interval_days"] or 14
    ref_date = ref_date or date.today()

    periods_since_anchor = (ref_date - anchor).days // interval
    start = anchor + timedelta(days=(periods_since_anchor + offset) * interval)
    end = start + timedelta(days=interval - 1)
    return start, end


# ------------------------------------------------------------- CSV import --

DATE_FORMATS = ["%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d", "%d-%m-%Y", "%m/%d/%Y"]

DATE_ALIASES = ["date", "transaction date", "posting date"]
DESC_ALIASES = ["description", "narrative", "details", "memo", "payee",
                "particulars", "reference", "description 1", "description 2",
                "description 3"]
AMOUNT_ALIASES = ["amount"]
DEBIT_ALIASES = ["debit amount", "debit"]
CREDIT_ALIASES = ["credit amount", "credit"]


def parse_date(value):
    if isinstance(value, (datetime, date)):
        return value.date() if isinstance(value, datetime) else value
    value = str(value).strip()
    try:
        return datetime.fromisoformat(value).date()
    except ValueError:
        pass
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Could not parse date: {value!r}")


def looks_like_header(row):
    # A header row won't parse as a date in the first column.
    if not row or row[0] is None:
        return True
    try:
        parse_date(row[0])
        return False
    except ValueError:
        return True


def cell_to_str(value):
    if value is None:
        return ""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)


def read_csv_rows(path):
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        return list(csv.reader(f))


def read_csv_rows_from_text(text):
    return list(csv.reader(io.StringIO(text)))


def read_xlsx_rows(path_or_stream):
    import openpyxl
    wb = openpyxl.load_workbook(path_or_stream, data_only=True, read_only=True)
    ws = wb[wb.sheetnames[0]]
    rows = [[cell_to_str(c) for c in row] for row in ws.iter_rows(values_only=True)]
    wb.close()
    return rows


def parse_westpac_rows(reader):
    """Returns a list of dicts: {date, amount, description} from already-read rows.

    Handles two common export shapes:
      - No header row: Date, Amount, Description, Balance
      - Header row present: columns matched by name (Date / Amount or
        Debit+Credit / Description-like columns, which are concatenated).
    """
    if not reader:
        return []

    transactions = []

    if looks_like_header(reader[0]):
        header = [str(h).strip().lower() for h in reader[0]]
        rows = reader[1:]

        def find_col(aliases):
            for i, h in enumerate(header):
                if h in aliases:
                    return i
            return None

        date_col = find_col(DATE_ALIASES)
        amount_col = find_col(AMOUNT_ALIASES)
        debit_col = find_col(DEBIT_ALIASES)
        credit_col = find_col(CREDIT_ALIASES)
        desc_cols = [i for i, h in enumerate(header) if h in DESC_ALIASES]

        if date_col is None:
            raise ValueError(f"Could not find a Date column (header: {header})")

        for row in rows:
            if not row or len(row) <= date_col or not str(row[date_col]).strip():
                continue
            try:
                tx_date = parse_date(row[date_col])
            except ValueError:
                continue

            if amount_col is not None:
                raw = str(row[amount_col]).replace(",", "").strip()
                amt = float(raw) if raw else 0.0
            elif debit_col is not None or credit_col is not None:
                debit = str(row[debit_col]).strip() if debit_col is not None and debit_col < len(row) else ""
                credit = str(row[credit_col]).strip() if credit_col is not None and credit_col < len(row) else ""
                debit = "" if debit.lower() in ("", "none", "nan") else debit
                credit = "" if credit.lower() in ("", "none", "nan") else credit
                if debit:
                    amt = -abs(float(debit.replace(",", "")))
                elif credit:
                    amt = abs(float(credit.replace(",", "")))
                else:
                    amt = 0.0
            else:
                raise ValueError(f"Could not find an Amount column (header: {header})")

            desc = " ".join(str(row[i]).strip() for i in desc_cols if i < len(row) and str(row[i]).strip())
            transactions.append({"date": tx_date.isoformat(), "amount": amt, "description": desc})
    else:
        # No header: assume Date, Amount, Description, [Balance]
        for row in reader:
            if len(row) < 3:
                continue
            try:
                tx_date = parse_date(row[0])
            except ValueError:
                continue
            try:
                amt = float(str(row[1]).replace(",", ""))
            except ValueError:
                continue
            desc = str(row[2]).strip() if len(row) > 2 else ""
            transactions.append({"date": tx_date.isoformat(), "amount": amt, "description": desc})

    return transactions


def parse_westpac_file(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".xlsx":
        rows = read_xlsx_rows(path)
    else:
        rows = read_csv_rows(path)
    return parse_westpac_rows(rows)


def import_transactions(new_txns, log=None):
    """Merge new_txns into the transaction log, skipping duplicates.

    Returns (updated_log, added_count, duplicate_count).
    """
    if log is None:
        log = load_log()
    existing = {(t["date"], round(t["amount"], 2), t["description"]) for t in log}

    added = 0
    for t in new_txns:
        key = (t["date"], round(t["amount"], 2), t["description"])
        if key in existing:
            continue
        log.append(t)
        existing.add(key)
        added += 1

    return log, added, len(new_txns) - added


def import_file(path):
    new_txns = parse_westpac_file(path)
    log, added, duplicates = import_transactions(new_txns)
    save_log(log)
    print(f"Imported {added} new transaction(s) from {os.path.basename(path)} "
          f"({duplicates} duplicate(s) skipped).")


# ------------------------------------------------------------- matching ----

def match_category(description, expenses):
    desc = description.upper()
    best = None
    best_len = 0
    for item in expenses:
        for kw in item.get("keywords", []):
            kw = kw.upper().strip()
            if kw and kw in desc and len(kw) > best_len:
                best = item
                best_len = len(kw)
    return best


def match_income(description, income_items):
    desc = description.upper()
    best = None
    best_len = 0
    for item in income_items:
        for kw in item.get("keywords", []):
            kw = kw.upper().strip()
            if kw and kw in desc and len(kw) > best_len:
                best = item
                best_len = len(kw)
    return best


def txns_in_range(log, start, end):
    out = []
    for t in log:
        d = date.fromisoformat(t["date"])
        if start <= d <= end:
            out.append(t)
    return out


# ------------------------------------------------------------- due dates ---

def due_date_in_month(due_day, year, month):
    if not due_day:
        return None
    last_day = calendar.monthrange(year, month)[1]
    day = min(due_day, last_day)
    return date(year, month, day)


def installment_count(item):
    """Number of payments to clear `total_amount` at `amount` per occurrence,
    or None if the item recurs indefinitely (no total_amount set) or the
    per-occurrence amount isn't set yet (can't compute a payoff without it)."""
    total = item.get("total_amount")
    amount = item.get("amount") or 0
    if not total or not amount:
        return None
    return math.ceil(total / amount)


def months_between(a, b):
    return (b.year - a.year) * 12 + (b.month - a.month)


def payoff_date(item):
    """Date of the final installment, or None if the item has no total_amount
    or is missing the anchor_date needed to count installments."""
    count = installment_count(item)
    if count is None:
        return None
    interval = item.get("interval_days")
    if interval:
        anchor = date.fromisoformat(item["anchor_date"])
        return anchor + timedelta(days=(count - 1) * interval)
    anchor_str = item.get("anchor_date")
    if not anchor_str:
        return None
    anchor = date.fromisoformat(anchor_str)
    y, m = anchor.year, anchor.month
    for _ in range(count - 1):
        m += 1
        if m > 12:
            m = 1
            y += 1
    return due_date_in_month(item.get("due_day", anchor.day), y, m)


def occurrences_in_range(item, start, end):
    """All due dates for `item` that fall within [start, end] inclusive.

    If `total_amount` is set, recurrence stops once enough installments of
    `amount` have been generated to cover it (a payment plan that finishes,
    rather than recurring forever).
    """
    max_index = None
    count = installment_count(item)
    if count is not None:
        max_index = count - 1

    interval = item.get("interval_days")
    if interval and interval > 0:
        anchor = date.fromisoformat(item["anchor_date"])
        if anchor >= start:
            first = anchor
        else:
            n = (start - anchor).days // interval
            first = anchor + timedelta(days=n * interval)
            while first < start:
                first += timedelta(days=interval)
        occurrences = []
        d = first
        while d <= end:
            if d >= anchor:
                index = (d - anchor).days // interval
                if max_index is None or index <= max_index:
                    occurrences.append(d)
            d += timedelta(days=interval)
        return occurrences

    due_day = item.get("due_day", 0)
    if not due_day:
        return []
    anchor = date.fromisoformat(item["anchor_date"]) if item.get("anchor_date") else None
    occurrences = []
    y, m = start.year, start.month
    while date(y, m, 1) <= end:
        d = due_date_in_month(due_day, y, m)
        if d and start <= d <= end and (anchor is None or d >= anchor):
            index = months_between(anchor, d) if anchor else None
            if max_index is None or anchor is None or (index is not None and 0 <= index <= max_index):
                occurrences.append(d)
        m += 1
        if m > 12:
            m = 1
            y += 1
    return occurrences


def next_occurrence(item, after):
    """First due date on or after `after`. Looks up to 2 years ahead."""
    hits = occurrences_in_range(item, after, after + timedelta(days=730))
    return hits[0] if hits else None


def is_variable(item):
    return item.get("type") == "variable"


def occurrence_amount(item, d):
    """The expected amount for a specific occurrence date, honouring any
    manual override (e.g. a bigger-than-usual pay for a specific payday)."""
    override = item.get("overrides", {}).get(d.isoformat())
    return override if override is not None else item["amount"]


# ------------------------------------------------------------- summary -----

def build_report(config, log, start, end):
    """Build a report for the date range [start, end] inclusive.

    Fixed items (recurring, with a due date) are budgeted per-occurrence
    within the range. Variable items (groceries, entertainment - no fixed
    due date) are budgeted as a single flat allowance per report call.
    """
    range_txns = txns_in_range(log, start, end)

    expenses = config["expenses"]
    income_items = config["income"]

    expense_rows = []
    for item in expenses:
        if is_variable(item):
            occurrences = []
            budgeted = item["amount"]
        else:
            occurrences = occurrences_in_range(item, start, end)
            budgeted = sum(occurrence_amount(item, d) for d in occurrences)
        matched = [t for t in range_txns if t["amount"] < 0 and match_category(t["description"], expenses) is item]
        actual = sum(-t["amount"] for t in matched)
        expense_rows.append({
            "category": item["category"],
            "subcategory": item["subcategory"],
            "group": item["group"],
            "type": item.get("type", "fixed"),
            "budgeted": budgeted,
            "actual": actual,
            "occurrences": occurrences,
            "paid": actual > 0,
            "installment_count": installment_count(item),
            "payoff_date": payoff_date(item),
        })

    income_rows = []
    for item in income_items:
        occurrences = occurrences_in_range(item, start, end)
        budgeted = sum(occurrence_amount(item, d) for d in occurrences)
        matched = [t for t in range_txns if t["amount"] > 0 and match_income(t["description"], income_items) is item]
        actual = sum(t["amount"] for t in matched)
        income_rows.append({
            "source": item["source"],
            "budgeted": budgeted,
            "actual": actual,
            "occurrences": occurrences,
            "received": actual > 0,
        })

    planned_income = sum(r["budgeted"] for r in income_rows)
    planned_expenses = sum(r["budgeted"] for r in expense_rows)
    received_income = sum(r["actual"] for r in income_rows)
    paid_expenses = sum(r["actual"] for r in expense_rows)

    group_totals = {g: 0.0 for g in GROUP_ORDER}
    for r in expense_rows:
        group_totals[r["group"]] += r["budgeted"]

    return {
        "expense_rows": expense_rows,
        "income_rows": income_rows,
        "planned_income": planned_income,
        "planned_expenses": planned_expenses,
        "received_income": received_income,
        "paid_expenses": paid_expenses,
        "group_totals": group_totals,
    }


def fmt(amount):
    return f"${amount:,.2f}"


def print_summary(config, log, start, end):
    r = build_report(config, log, start, end)
    print(f"\n=== Budget Summary: {start:%d %b} - {end:%d %b %Y} ===\n")

    print("-- Income --")
    for row in r["income_rows"]:
        status = "received" if row["received"] else "expected"
        due_str = ", ".join(d.strftime("%d %b") for d in row["occurrences"]) or "-"
        print(f"  {row['source']:<28} budgeted {fmt(row['budgeted']):>12}  actual {fmt(row['actual']):>12}  [{status}] due {due_str}")

    print("\n-- Expenses --")
    current_cat = None
    for row in sorted(r["expense_rows"], key=lambda x: (x["category"], x["subcategory"])):
        if row["category"] != current_cat:
            current_cat = row["category"]
            print(f"  {current_cat}:")
        status = "paid" if row["paid"] else "unpaid"
        due_str = ", ".join(d.strftime("%d %b") for d in row["occurrences"]) or "-"
        print(f"    {row['subcategory']:<26} budgeted {fmt(row['budgeted']):>12}  actual {fmt(row['actual']):>12}  [{status}] due {due_str}")

    print("\n-- 50/30/20 Check (against planned income) --")
    for g in GROUP_ORDER:
        target_amt = r["planned_income"] * GROUP_TARGETS[g]
        actual_amt = r["group_totals"][g]
        pct = (actual_amt / r["planned_income"] * 100) if r["planned_income"] else 0
        diff = actual_amt - target_amt
        flag = "OVER" if diff > 0 else "under"
        print(f"  {g.capitalize():<8} target {GROUP_TARGETS[g]*100:>3.0f}% ({fmt(target_amt):>10})  "
              f"budgeted {fmt(actual_amt):>10} ({pct:4.1f}%)  {flag} by {fmt(abs(diff))}")

    print("\n-- Surplus --")
    planned_surplus = r["planned_income"] - r["planned_expenses"]
    cash_surplus_so_far = r["received_income"] - r["paid_expenses"]
    still_due = r["planned_expenses"] - r["paid_expenses"]
    print(f"  Planned income:        {fmt(r['planned_income'])}")
    print(f"  Planned expenses:      {fmt(r['planned_expenses'])}")
    print(f"  Planned surplus:       {fmt(planned_surplus)}")
    print(f"  Received so far:       {fmt(r['received_income'])}")
    print(f"  Paid so far:           {fmt(r['paid_expenses'])}")
    print(f"  Cash surplus so far:   {fmt(cash_surplus_so_far)}")
    print(f"  Still to be paid out:  {fmt(still_due)}")
    print()


# ------------------------------------------------------------- calendar ----

def occurrence_settled(item, log, d, matcher, all_items, window_days=4, positive=True):
    """Whether a transaction matching `item` landed within `window_days` of
    occurrence date `d` - used to mark a specific calendar occurrence as
    done, rather than just "something matched somewhere this month"."""
    nearby = txns_in_range(log, d - timedelta(days=window_days), d + timedelta(days=window_days))
    for t in nearby:
        if (t["amount"] > 0) != positive:
            continue
        if matcher(t["description"], all_items) is item:
            return True
    return False


def build_calendar_events(config, log, year, month):
    month_start = date(year, month, 1)
    month_end = date(year, month, calendar.monthrange(year, month)[1])
    events = {}  # day -> list of (label, amount, kind, done)

    for item in config["income"]:
        for d in occurrences_in_range(item, month_start, month_end):
            done = occurrence_settled(item, log, d, match_income, config["income"], positive=True)
            events.setdefault(d.day, []).append((item["source"], occurrence_amount(item, d), "in", done))

    for item in config["expenses"]:
        if is_variable(item):
            continue  # no fixed due date - shown in the period summary instead
        for d in occurrences_in_range(item, month_start, month_end):
            done = occurrence_settled(item, log, d, match_category, config["expenses"], positive=False)
            events.setdefault(d.day, []).append(
                (f"{item['category']} - {item['subcategory']}", occurrence_amount(item, d), "out", done))

    return events


def print_calendar(config, log, year, month):
    events = build_calendar_events(config, log, year, month)
    cal = calendar.monthcalendar(year, month)
    month_name = date(year, month, 1).strftime("%B %Y")

    print(f"\n=== Calendar: {month_name} ===\n")
    days_header = "  ".join(f"{d:^3}" for d in ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"])
    print(days_header)

    for week in cal:
        line = "  ".join(f"{d:^3}" if d else "   " for d in week)
        print(line)
        for d in week:
            if d and d in events:
                for label, amount, kind, done in events[d]:
                    arrow = "IN " if kind == "in" else "OUT"
                    mark = "[x]" if done else "[ ]"
                    print(f"    {d:>2} [{arrow}] {label:<32} {fmt(amount):>10} {mark}")
    print()


def render_html_calendar(config, log, year, month):
    events = build_calendar_events(config, log, year, month)
    cal = calendar.monthcalendar(year, month)
    month_name = date(year, month, 1).strftime("%B %Y")

    cell_html = []
    for week in cal:
        row_html = "<tr>"
        for d in week:
            if not d:
                row_html += "<td class='empty'></td>"
                continue
            day_events = events.get(d, [])
            ev_html = ""
            for label, amount, kind, done in day_events:
                cls = "in" if kind == "in" else "out"
                cls += " done" if done else ""
                arrow = "↓ in" if kind == "in" else "↑ out"
                ev_html += f"<div class='event {cls}'>{arrow} {label}<br>${amount:,.2f}</div>"
            row_html += f"<td><div class='daynum'>{d}</div>{ev_html}</td>"
        row_html += "</tr>"
        cell_html.append(row_html)

    html = f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Budget Calendar - {month_name}</title>
<style>
body {{ font-family: Arial, sans-serif; margin: 2rem; color: #1F2A2E; }}
h1 {{ font-size: 1.3rem; color: #E04050; font-weight: bold; }}
table {{ border-collapse: collapse; width: 100%; table-layout: fixed; }}
th, td {{ border: 1px solid #5F9B9C; vertical-align: top; padding: 4px; height: 90px; }}
th {{ background: #40E0D0; color: #1F2A2E; }}
.daynum {{ font-weight: bold; font-size: 0.85rem; color: #5F9B9C; }}
.empty {{ background: #fafafa; }}
.event {{ font-size: 0.7rem; margin-top: 2px; padding: 2px 3px; border-radius: 3px; border: 1px solid rgba(0,0,0,0.15); }}
.event.out {{ background: #DCC1C2; }}
.event.in {{ background: #C1DCDB; }}
.event.done {{ opacity: 0.55; text-decoration: line-through; }}
</style></head>
<body>
<h1>Budget Calendar - {month_name}</h1>
<table>
<tr><th>Mon</th><th>Tue</th><th>Wed</th><th>Thu</th><th>Fri</th><th>Sat</th><th>Sun</th></tr>
{''.join(cell_html)}
</table>
</body></html>"""

    return html


def write_html_calendar(config, log, year, month, out_path):
    html = render_html_calendar(config, log, year, month)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"Wrote {out_path}")


# --------------------------------------------------------------- listing ---

def print_list(config):
    today = date.today()

    print("\n-- Income --")
    for item in config["income"]:
        nxt = next_occurrence(item, today)
        print(f"  {item['source']:<28} {fmt(item['amount']):>12}  next {nxt}")

    print("\n-- Expenses --")
    for item in config["expenses"]:
        if is_variable(item):
            when = "variable / per period"
        else:
            when = f"next {next_occurrence(item, today)}"
            count = installment_count(item)
            if count is not None:
                when += f"  ({count} payments, paid off {payoff_date(item)})"
        print(f"  [{item.get('type', 'fixed'):<8}][{item['group']:<7}] {item['category']:<18} "
              f"{item['subcategory']:<26} {fmt(item['amount']):>10}  {when}")
    print()


def set_expected_amount(config, kind, name, on_date, amount):
    items = config["income"] if kind == "income" else config["expenses"]
    key_field = "source" if kind == "income" else "subcategory"
    match = next((it for it in items if it.get(key_field, "").lower() == name.lower()), None)
    if not match:
        raise ValueError(f"No {kind} item with {key_field} matching {name!r}")
    match.setdefault("overrides", {})[on_date] = amount
    return match


# ------------------------------------------------------------------- main --

def main():
    parser = argparse.ArgumentParser(description="Simple personal budgeting tool")
    sub = parser.add_subparsers(dest="command", required=True)

    p_summary = sub.add_parser("summary", help="Show budget summary for a pay period")
    p_summary.add_argument("--offset", type=int, default=0,
                            help="Pay periods from the current one (0=current, 1=next, -1=previous)")

    p_cal = sub.add_parser("calendar", help="Show payment calendar for a month")
    p_cal.add_argument("--month", help="YYYY-MM (default: current month)")
    p_cal.add_argument("--html", action="store_true", help="Also write an HTML calendar file")

    p_import = sub.add_parser("import", help="Import a Westpac CSV or XLSX export")
    p_import.add_argument("file_path")

    sub.add_parser("list", help="List configured income/expense items")

    p_expect = sub.add_parser("expect", help="Override the expected amount for one occurrence")
    p_expect.add_argument("--kind", choices=["income", "expense"], required=True)
    p_expect.add_argument("--name", required=True, help="Income source or expense subcategory, exact match")
    p_expect.add_argument("--date", required=True, help="YYYY-MM-DD of the specific occurrence")
    p_expect.add_argument("--amount", type=float, required=True)

    args = parser.parse_args()
    config = load_config()

    if args.command == "list":
        print_list(config)
        return

    if args.command == "import":
        import_file(args.file_path)
        return

    if args.command == "expect":
        set_expected_amount(config, args.kind, args.name, args.date, args.amount)
        save_config(config)
        print(f"Set expected {args.kind} amount for {args.name!r} on {args.date} to {fmt(args.amount)}")
        return

    log = load_log()

    if args.command == "summary":
        start, end = get_period_bounds(config, offset=args.offset)
        print_summary(config, log, start, end)
    elif args.command == "calendar":
        if args.month:
            year, month = (int(x) for x in args.month.split("-"))
        else:
            today = date.today()
            year, month = today.year, today.month
        print_calendar(config, log, year, month)
        if args.html:
            out_path = os.path.join(BASE_DIR, f"calendar_{year}-{month:02d}.html")
            write_html_calendar(config, log, year, month, out_path)


if __name__ == "__main__":
    sys.exit(main())
