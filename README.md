# Budgeting tool

No dependencies — just Python 3 standard library.

## 1. Edit your numbers

Open `budget_config.json`:
- `income`: your invoices/pay. `day_of_month` is when it's expected. `keywords` are words matched (case-insensitive) against bank transaction descriptions to detect when it's been received.
- `expenses`: one entry per line item (rent, electricity, groceries, etc.), already pre-filled with the categories you listed. Edit `amount`, `due_day` (0 = no fixed date, e.g. groceries/fuel/dining), `group` (`needs`/`wants`/`savings` for the 50/30/20 check), and `keywords` for matching Westpac transactions.

## 2. Commands

```
python budget.py list                          # print your configured items
python budget.py summary --month 2026-07        # income, expenses, 50/30/20, surplus
python budget.py calendar --month 2026-07        # text calendar of due dates
python budget.py calendar --month 2026-07 --html # also writes calendar_2026-07.html
python budget.py import path\to\westpac_export.csv
```

`--month` defaults to the current month if omitted.

## 3. Importing Westpac CSVs

Just export a CSV from Westpac (any date range, even overlapping ones) and run
`import` on it whenever you like. Transactions are matched to your budget
categories by the `keywords` list and stored in `data/transactions_log.json`.
Re-importing the same or an overlapping file is safe — duplicate transactions
(same date + amount + description) are skipped automatically, so you can drop
in a fresh export weekly/monthly without double-counting.

The importer auto-detects both common Westpac export shapes (with or without
a header row, `Amount` column or separate `Debit`/`Credit` columns). If a
particular export doesn't parse, check the column names against the aliases
near the top of `budget.py` (`DATE_ALIASES`, `AMOUNT_ALIASES`, etc.) and add
your variant.

## 4. Improving auto-matching

If `summary` shows something as still "unpaid" that you know you paid, it
usually means the transaction description didn't contain any of that item's
`keywords`. Add the missing word/merchant name to the relevant `keywords`
list in `budget_config.json` and re-run `summary` — no need to re-import.
