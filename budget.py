"""
Simple personal budgeting tool.

Commands:
    python budget.py summary [--month YYYY-MM]
        Show income, expenses by category, 50/30/20 split, and surplus.

    python budget.py calendar [--month YYYY-MM] [--html]
        Show a calendar of when payments/income are due this month.
        With --html, also writes calendar_YYYY-MM.html you can open in a browser.

    python budget.py import <path-to-westpac-csv>
        Read a Westpac CSV export, match transactions to your budget
        categories by keyword, and store them so summary/calendar reflect
        actual progress. Safe to run repeatedly / with overlapping exports
        - duplicate transactions are skipped automatically.

    python budget.py list
        Print all configured income and expense items for reference.

Edit budget_config.json to change amounts, due dates, categories, groups
(needs/wants/savings) and the keywords used to match bank transactions.
"""

import argparse
import calendar
import csv
import json
import os
import sys
from datetime import datetime, date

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
    value = value.strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Could not parse date: {value!r}")


def looks_like_header(row):
    # A header row won't parse as a date in the first column.
    if not row:
        return False
    try:
        parse_date(row[0])
        return False
    except ValueError:
        return True


def parse_westpac_rows(reader):
    """Returns a list of dicts: {date, amount, description} from already-read CSV rows.

    Handles two common export shapes:
      - No header row: Date, Amount, Description, Balance
      - Header row present: columns matched by name (Date / Amount or
        Debit+Credit / Description-like columns, which are concatenated).
    """
    if not reader:
        return []

    transactions = []

    if looks_like_header(reader[0]):
        header = [h.strip().lower() for h in reader[0]]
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
            if not row or len(row) <= date_col:
                continue
            try:
                tx_date = parse_date(row[date_col])
            except ValueError:
                continue

            if amount_col is not None:
                amt = float(row[amount_col].replace(",", "") or 0)
            elif debit_col is not None or credit_col is not None:
                debit = row[debit_col].strip() if debit_col is not None and debit_col < len(row) else ""
                credit = row[credit_col].strip() if credit_col is not None and credit_col < len(row) else ""
                if debit:
                    amt = -abs(float(debit.replace(",", "")))
                elif credit:
                    amt = abs(float(credit.replace(",", "")))
                else:
                    amt = 0.0
            else:
                raise ValueError(f"Could not find an Amount column (header: {header})")

            desc = " ".join(row[i].strip() for i in desc_cols if i < len(row) and row[i].strip())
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
                amt = float(row[1].replace(",", ""))
            except ValueError:
                continue
            desc = row[2].strip() if len(row) > 2 else ""
            transactions.append({"date": tx_date.isoformat(), "amount": amt, "description": desc})

    return transactions


def parse_westpac_csv(path):
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        reader = list(csv.reader(f))
    return parse_westpac_rows(reader)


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


def import_csv(path):
    new_txns = parse_westpac_csv(path)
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


def txns_for_month(log, year, month):
    out = []
    for t in log:
        d = date.fromisoformat(t["date"])
        if d.year == year and d.month == month:
            out.append(t)
    return out


# ------------------------------------------------------------- due dates ---

def due_date_for(day_of_month, year, month):
    if not day_of_month:
        return None
    last_day = calendar.monthrange(year, month)[1]
    day = min(day_of_month, last_day)
    return date(year, month, day)


# ------------------------------------------------------------- summary -----

def build_report(config, log, year, month):
    month_txns = txns_for_month(log, year, month)

    expenses = config["expenses"]
    income_items = config["income"]

    expense_rows = []
    for item in expenses:
        matched = [t for t in month_txns if t["amount"] < 0 and match_category(t["description"], expenses) is item]
        actual = sum(-t["amount"] for t in matched)
        due = due_date_for(item.get("due_day", 0), year, month)
        expense_rows.append({
            "category": item["category"],
            "subcategory": item["subcategory"],
            "group": item["group"],
            "budgeted": item["amount"],
            "actual": actual,
            "due": due,
            "paid": actual > 0,
        })

    income_rows = []
    for item in income_items:
        matched = [t for t in month_txns if t["amount"] > 0 and match_income(t["description"], income_items) is item]
        actual = sum(t["amount"] for t in matched)
        due = due_date_for(item.get("day_of_month", 0), year, month)
        income_rows.append({
            "source": item["source"],
            "budgeted": item["amount"],
            "actual": actual,
            "due": due,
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


def print_summary(config, log, year, month):
    r = build_report(config, log, year, month)
    month_name = date(year, month, 1).strftime("%B %Y")

    print(f"\n=== Budget Summary: {month_name} ===\n")

    print("-- Income --")
    for row in r["income_rows"]:
        status = "received" if row["received"] else "expected"
        due_str = f" (due {row['due']:%d %b})" if row["due"] else ""
        print(f"  {row['source']:<28} budgeted {fmt(row['budgeted']):>12}  actual {fmt(row['actual']):>12}  [{status}]{due_str}")

    print("\n-- Expenses --")
    current_cat = None
    for row in sorted(r["expense_rows"], key=lambda x: (x["category"], x["subcategory"])):
        if row["category"] != current_cat:
            current_cat = row["category"]
            print(f"  {current_cat}:")
        status = "paid" if row["paid"] else "unpaid"
        due_str = f" (due {row['due']:%d %b})" if row["due"] else ""
        print(f"    {row['subcategory']:<26} budgeted {fmt(row['budgeted']):>12}  actual {fmt(row['actual']):>12}  [{status}]{due_str}")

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

def build_calendar_events(config, log, year, month):
    r = build_report(config, log, year, month)
    events = {}  # day -> list of (label, amount, kind, done)

    for row in r["income_rows"]:
        if row["due"]:
            events.setdefault(row["due"].day, []).append(
                (row["source"], row["budgeted"], "in", row["received"]))

    for row in r["expense_rows"]:
        if row["due"]:
            events.setdefault(row["due"].day, []).append(
                (f"{row['category']} - {row['subcategory']}", row["budgeted"], "out", row["paid"]))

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
body {{ font-family: Arial, sans-serif; margin: 2rem; }}
h1 {{ font-size: 1.3rem; }}
table {{ border-collapse: collapse; width: 100%; table-layout: fixed; }}
th, td {{ border: 1px solid #ccc; vertical-align: top; padding: 4px; height: 90px; }}
th {{ background: #f0f0f0; }}
.daynum {{ font-weight: bold; font-size: 0.85rem; }}
.empty {{ background: #fafafa; }}
.event {{ font-size: 0.7rem; margin-top: 2px; padding: 2px 3px; border-radius: 3px; }}
.event.out {{ background: #fde2e2; }}
.event.in {{ background: #e2f7e2; }}
.event.done {{ opacity: 0.5; text-decoration: line-through; }}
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
    print("\n-- Income --")
    for item in config["income"]:
        print(f"  {item['source']:<28} {fmt(item['amount']):>12}  day {item.get('day_of_month', '-')}")

    print("\n-- Expenses --")
    for item in config["expenses"]:
        print(f"  [{item['group']:<7}] {item['category']:<28} {item['subcategory']:<24} "
              f"{fmt(item['amount']):>10}  due day {item.get('due_day', '-')}")
    print()


# ------------------------------------------------------------------- main --

def parse_month_arg(value):
    if value:
        y, m = value.split("-")
        return int(y), int(m)
    today = date.today()
    return today.year, today.month


def main():
    parser = argparse.ArgumentParser(description="Simple personal budgeting tool")
    sub = parser.add_subparsers(dest="command", required=True)

    p_summary = sub.add_parser("summary", help="Show budget summary and surplus")
    p_summary.add_argument("--month", help="YYYY-MM (default: current month)")

    p_cal = sub.add_parser("calendar", help="Show payment calendar")
    p_cal.add_argument("--month", help="YYYY-MM (default: current month)")
    p_cal.add_argument("--html", action="store_true", help="Also write an HTML calendar file")

    p_import = sub.add_parser("import", help="Import a Westpac CSV export")
    p_import.add_argument("csv_path")

    sub.add_parser("list", help="List configured income/expense items")

    args = parser.parse_args()
    config = load_config()

    if args.command == "list":
        print_list(config)
        return

    if args.command == "import":
        import_csv(args.csv_path)
        return

    year, month = parse_month_arg(getattr(args, "month", None))
    log = load_log()

    if args.command == "summary":
        print_summary(config, log, year, month)
    elif args.command == "calendar":
        print_calendar(config, log, year, month)
        if args.html:
            out_path = os.path.join(BASE_DIR, f"calendar_{year}-{month:02d}.html")
            write_html_calendar(config, log, year, month, out_path)


if __name__ == "__main__":
    sys.exit(main())
