import io
import math
from datetime import date

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

import budget as bg

st.set_page_config(page_title="Budget Tracker", layout="wide")

# iPad/mobile polish: iOS Safari auto-zooms the page when a focused input's
# font is under 16px, which is jarring on a form this input-heavy - and tighten
# side padding on narrow viewports so content isn't squeezed against the edge.
st.markdown("""
<style>
input, textarea, select { font-size: 16px !important; }
@media (max-width: 820px) {
  .block-container { padding-left: 1rem; padding-right: 1rem; }
}
</style>
""", unsafe_allow_html=True)


def clean_str(val):
    """Blank cells in a newly-added data_editor row can be None or NaN
    (not an empty string), so str(val).strip() alone isn't enough."""
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return ""
    s = str(val).strip()
    return "" if s.lower() == "nan" else s


def clean_num(val, cast, default=0):
    s = clean_str(val)
    if not s:
        return default
    try:
        return cast(val)
    except (TypeError, ValueError):
        return default

# Always read fresh from disk - every save handler below writes to disk then
# calls st.rerun(), so there's no need to cache these in session_state (and
# caching them meant edits made outside this session, e.g. by editing
# budget_config.json directly or in another tab, were invisible until the
# whole Streamlit process was restarted).
config = bg.load_config()
log = bg.load_log()

# ------------------------------------------------------------- sidebar -----

st.sidebar.title("Budget Tracker")

st.sidebar.subheader("Pay period")
offset = st.sidebar.selectbox(
    "Fortnight",
    list(range(-4, 9)),
    index=4,  # offset 0
    format_func=lambda o: (
        lambda s, e: f"{'This period: ' if o == 0 else ''}{s:%d %b} - {e:%d %b %Y}"
    )(*bg.get_period_bounds(config, offset=o)),
)
period_start, period_end = bg.get_period_bounds(config, offset=offset)

st.sidebar.divider()
st.sidebar.subheader("Import Westpac statement")
uploaded_files = st.sidebar.file_uploader(
    "Drop CSV or XLSX exports", type=["csv", "xlsx"], accept_multiple_files=True
)
if uploaded_files and st.sidebar.button("Import"):
    total_added, total_dupes = 0, 0
    for uf in uploaded_files:
        try:
            if uf.name.lower().endswith(".xlsx"):
                rows = bg.read_xlsx_rows(io.BytesIO(uf.getvalue()))
            else:
                rows = bg.read_csv_rows_from_text(uf.getvalue().decode("utf-8-sig"))
            new_txns = bg.parse_westpac_rows(rows)
        except ValueError as e:
            st.sidebar.error(f"{uf.name}: {e}")
            continue
        log, added, dupes = bg.import_transactions(new_txns, log=log)
        total_added += added
        total_dupes += dupes
    bg.save_log(log)
    st.sidebar.success(f"Imported {total_added} new transaction(s), {total_dupes} duplicate(s) skipped.")
    st.rerun()

# ------------------------------------------------------------------ tabs ---

tab_summary, tab_calendar, tab_config, tab_transactions = st.tabs(
    ["Summary", "Calendar", "Edit Budget", "Transactions"]
)

# --------------------------------------------------------------- Summary ---

with tab_summary:
    report = bg.build_report(config, log, period_start, period_end)
    st.header(f"Pay Period: {period_start:%d %b} - {period_end:%d %b %Y}")

    planned_surplus = report["planned_income"] - report["planned_expenses"]
    cash_surplus_so_far = report["received_income"] - report["paid_expenses"]
    still_due = report["planned_expenses"] - report["paid_expenses"]

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Planned income", bg.fmt(report["planned_income"]))
    c2.metric("Planned expenses", bg.fmt(report["planned_expenses"]))
    c3.metric("Planned surplus", bg.fmt(planned_surplus),
              delta=None if planned_surplus >= 0 else "over budget")
    c4.metric("Cash surplus so far", bg.fmt(cash_surplus_so_far))

    c5, c6, c7 = st.columns(3)
    c5.metric("Received so far", bg.fmt(report["received_income"]))
    c6.metric("Paid so far", bg.fmt(report["paid_expenses"]))
    c7.metric("Still to be paid out", bg.fmt(still_due))

    st.subheader("50/30/20 Check")
    g_cols = st.columns(3)
    for col, g in zip(g_cols, bg.GROUP_ORDER):
        target_amt = report["planned_income"] * bg.GROUP_TARGETS[g]
        actual_amt = report["group_totals"][g]
        pct = (actual_amt / report["planned_income"]) if report["planned_income"] else 0
        with col:
            st.markdown(f"**{g.capitalize()}** — target {bg.GROUP_TARGETS[g]*100:.0f}% ({bg.fmt(target_amt)})")
            st.progress(min(pct, 1.0), text=f"{bg.fmt(actual_amt)} ({pct*100:.1f}%)")
            diff = actual_amt - target_amt
            if diff > 0:
                st.caption(f"Over target by {bg.fmt(diff)}")
            else:
                st.caption(f"Under target by {bg.fmt(abs(diff))}")

    st.subheader("Income")
    income_df = pd.DataFrame([
        {
            "Source": r["source"],
            "Budgeted": round(r["budgeted"], 2),
            "Actual": round(r["actual"], 2),
            "Status": "Received" if r["received"] else "Expected",
            "Due": ", ".join(d.strftime("%d %b") for d in r["occurrences"]) or "-",
        }
        for r in report["income_rows"]
    ])
    st.dataframe(income_df, hide_index=True, width='stretch')

    st.subheader("Expenses")
    expense_df = pd.DataFrame([
        {
            "Type": r["type"].capitalize(),
            "Category": r["category"],
            "Subcategory": r["subcategory"],
            "Group": r["group"],
            "Budgeted": round(r["budgeted"], 2),
            "Actual": round(r["actual"], 2),
            "Status": "Paid" if r["paid"] else "Unpaid",
            "Due": ", ".join(d.strftime("%d %b") for d in r["occurrences"]) or "-",
            "Payoff": (f"{r['installment_count']} payments, done {r['payoff_date']:%d %b %Y}"
                       if r["installment_count"] and r["payoff_date"] else "-"),
        }
        for r in sorted(report["expense_rows"], key=lambda x: (x["type"] != "fixed", -x["budgeted"]))
    ])
    st.dataframe(expense_df, hide_index=True, width='stretch')

    st.subheader("Fill in your variable budget")
    st.caption("How much do you want to allow per fortnight for each of these? Left blank ($0) until you set them.")
    variable_items = [e for e in config["expenses"] if bg.is_variable(e)]
    if variable_items:
        v_cols = st.columns(2)
        new_amounts = {}
        for i, item in enumerate(variable_items):
            key = (item["category"], item["subcategory"])
            with v_cols[i % 2]:
                label = item["subcategory"] if item["subcategory"] != item["category"] else item["category"]
                new_amounts[key] = st.number_input(
                    label, min_value=0.0, step=10.0, value=float(item["amount"]),
                    help=item.get("description", ""), key=f"var_{item['category']}_{item['subcategory']}",
                )
        if st.button("Save variable budget"):
            for e in config["expenses"]:
                if bg.is_variable(e):
                    e["amount"] = new_amounts[(e["category"], e["subcategory"])]
            bg.save_config(config)
            st.success("Saved.")
            st.rerun()
    else:
        st.caption("No variable expenses configured yet - add one in Edit Budget.")

    st.subheader("Expected amounts for this period")
    st.caption("Fixed payments due this period, pre-filled with their usual amount. "
               "Edit a row to expect something different this time (e.g. a bigger payday).")

    expect_rows = []
    for r in report["income_rows"]:
        item = next(i for i in config["income"] if i["source"] == r["source"])
        for d in r["occurrences"]:
            expect_rows.append({
                "kind": "income", "name": r["source"], "date": d.isoformat(),
                "expected": bg.occurrence_amount(item, d),
            })
    for r in report["expense_rows"]:
        if r["type"] == "variable":
            continue
        item = next(i for i in config["expenses"]
                    if i["subcategory"] == r["subcategory"] and i["category"] == r["category"])
        for d in r["occurrences"]:
            expect_rows.append({
                "kind": "expense", "name": r["subcategory"], "date": d.isoformat(),
                "expected": bg.occurrence_amount(item, d),
            })

    if expect_rows:
        expect_df = pd.DataFrame(expect_rows)
        expect_edited = st.data_editor(
            expect_df, hide_index=True, width='stretch', key="expect_editor",
            disabled=["kind", "name", "date"],
            column_config={"expected": st.column_config.NumberColumn("Expected amount", format="$%.2f")},
        )
        if st.button("Save expected amounts"):
            for _, row in expect_edited.iterrows():
                bg.set_expected_amount(config, row["kind"], row["name"], row["date"], float(row["expected"]))
            bg.save_config(config)
            st.success("Saved.")
            st.rerun()
    else:
        st.caption("No fixed payments due this period.")

# -------------------------------------------------------------- Calendar ---

with tab_calendar:
    cal_col1, cal_col2 = st.columns(2)
    years = list(range(date.today().year - 1, date.today().year + 2))
    cal_year = cal_col1.selectbox("Year", years, index=years.index(period_start.year), key="cal_year")
    cal_month = cal_col2.selectbox(
        "Month", list(range(1, 13)), index=period_start.month - 1,
        format_func=lambda m: date(2000, m, 1).strftime("%B"), key="cal_month",
    )
    html = bg.render_html_calendar(config, log, cal_year, cal_month)
    components.html(html, height=650, scrolling=True)

# ---------------------------------------------------------- Edit Budget ---

with tab_config:
    st.header("Edit Budget")
    st.caption(
        "Each item recurs either every N days from an anchor date (fortnightly rent, "
        "a loan repaid every ~29 days, etc - fill in anchor_date + interval_days) or "
        "on a fixed day of the month (fill in due_day only, leave the other two blank/0). "
        "For a payment plan that pays itself off (a purchase, a debt), also fill in "
        "total_amount - `amount` becomes what you can afford per occurrence, and it stops "
        "recurring once total_amount is covered. Keywords are comma-separated words matched "
        "against bank transaction descriptions. Variable items (no due date, a flat per-period "
        "allowance) are quicker to edit from the Summary tab."
    )

    st.subheader("Pay cycle")
    pc1, pc2 = st.columns(2)
    pay_anchor = pc1.text_input("First payday (pay_anchor, YYYY-MM-DD)", value=config.get("pay_anchor", ""))
    pay_interval = pc2.number_input(
        "Pay interval (days)", value=int(config.get("pay_interval_days", 14)), step=1, min_value=1)

    st.subheader("Income")
    income_edit_df = pd.DataFrame([
        {
            "source": i["source"],
            "amount": i["amount"],
            "anchor_date": i.get("anchor_date", ""),
            "interval_days": i.get("interval_days", 0),
            "due_day": i.get("due_day", 0),
            "keywords": ", ".join(i.get("keywords", [])),
        }
        for i in config["income"]
    ])
    income_edited = st.data_editor(income_edit_df, num_rows="dynamic", width='stretch', key="income_editor")

    st.subheader("Expenses")
    st.caption("Type Fixed for anything with a due date (rent, loans, subscriptions). "
               "Type Variable for a flat per-period allowance with no due date (groceries, entertainment) - "
               "just fill in `amount` and leave the recurrence/total_amount columns at 0/blank.")
    expense_edit_df = pd.DataFrame([
        {
            "type": e.get("type", "fixed"),
            "category": e["category"],
            "subcategory": e["subcategory"],
            "group": e["group"],
            "amount": e["amount"],
            "total_amount": e.get("total_amount", 0),
            "anchor_date": e.get("anchor_date", ""),
            "interval_days": e.get("interval_days", 0),
            "due_day": e.get("due_day", 0),
            "keywords": ", ".join(e.get("keywords", [])),
            "description": e.get("description", ""),
        }
        for e in config["expenses"]
    ])
    expense_edited = st.data_editor(
        expense_edit_df, num_rows="dynamic", width='stretch', key="expense_editor",
        column_config={
            "type": st.column_config.SelectboxColumn(options=["fixed", "variable"]),
            "group": st.column_config.SelectboxColumn(options=["needs", "wants", "savings"]),
            "total_amount": st.column_config.NumberColumn(
                "total_amount", help="Leave 0 for an expense that recurs forever"),
        },
    )

    if st.button("Save changes", type="primary"):
        old_income_by_source = {i["source"]: i for i in config["income"]}
        old_expense_by_key = {(e["category"], e["subcategory"]): e for e in config["expenses"]}

        def recurrence_fields(row):
            interval = max(0, clean_num(row["interval_days"], int, 0))
            anchor = clean_str(row["anchor_date"])
            if interval and anchor:
                return {"anchor_date": anchor, "interval_days": interval}
            due_day = clean_num(row["due_day"], int, 0)
            return {"due_day": due_day if 0 <= due_day <= 31 else 0}

        new_income = []
        for _, row in income_edited.iterrows():
            source = clean_str(row["source"])
            if not source:
                continue
            old = old_income_by_source.get(source, {})
            new_income.append({
                "source": source,
                "amount": clean_num(row["amount"], float, 0.0),
                **recurrence_fields(row),
                "keywords": [k.strip() for k in clean_str(row["keywords"]).split(",") if k.strip()],
                "overrides": old.get("overrides", {}),
            })

        new_expenses = []
        for _, row in expense_edited.iterrows():
            category = clean_str(row["category"])
            if not category:
                continue
            subcategory = clean_str(row["subcategory"]) or category
            old = old_expense_by_key.get((category, subcategory), {})
            item_type = clean_str(row.get("type")) or "fixed"
            if item_type not in ("fixed", "variable"):
                item_type = "fixed"
            group = clean_str(row["group"]) or "needs"
            if group not in bg.GROUP_ORDER:
                group = "needs"
            new_item = {
                "type": item_type,
                "category": category,
                "subcategory": subcategory,
                "group": group,
                "amount": clean_num(row["amount"], float, 0.0),
                **recurrence_fields(row),
                "keywords": [k.strip() for k in clean_str(row["keywords"]).split(",") if k.strip()],
                "overrides": old.get("overrides", {}),
            }
            description = clean_str(row.get("description"))
            if description:
                new_item["description"] = description
            total_amount = clean_num(row.get("total_amount"), float, 0.0)
            if total_amount > 0:
                new_item["total_amount"] = total_amount
            new_expenses.append(new_item)

        bg.save_config({
            "pay_anchor": pay_anchor.strip(),
            "pay_interval_days": int(pay_interval),
            "income": new_income,
            "expenses": new_expenses,
        })
        st.success("Saved.")
        st.rerun()

# --------------------------------------------------------- Transactions ---

with tab_transactions:
    st.header("Imported Transactions")
    if not log:
        st.info("No transactions imported yet. Use the sidebar to drop in a Westpac export.")
    else:
        rows = []
        for t in sorted(log, key=lambda x: x["date"], reverse=True):
            if t["amount"] < 0:
                m = bg.match_category(t["description"], config["expenses"])
                matched = f"{m['category']} - {m['subcategory']}" if m else "UNMATCHED"
            else:
                m = bg.match_income(t["description"], config["income"])
                matched = m["source"] if m else "UNMATCHED"
            rows.append({
                "Date": t["date"],
                "Amount": t["amount"],
                "Description": t["description"],
                "Matched to": matched,
            })
        df = pd.DataFrame(rows)
        st.dataframe(df, hide_index=True, width='stretch')

        unmatched_count = (df["Matched to"] == "UNMATCHED").sum()
        if unmatched_count:
            st.warning(f"{unmatched_count} transaction(s) didn't match any budget item. "
                       "Add the relevant keyword in the Edit Budget tab.")

        if st.button("Clear all imported transactions"):
            bg.save_log([])
            st.rerun()
