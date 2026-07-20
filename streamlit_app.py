import io
import csv
from datetime import date

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

import budget as bg

st.set_page_config(page_title="Budget Tracker", layout="wide")

if "config" not in st.session_state:
    st.session_state.config = bg.load_config()
if "log" not in st.session_state:
    st.session_state.log = bg.load_log()

config = st.session_state.config
log = st.session_state.log

# ------------------------------------------------------------- sidebar -----

st.sidebar.title("Budget Tracker")

today = date.today()
years = list(range(today.year - 1, today.year + 2))
sel_year = st.sidebar.selectbox("Year", years, index=years.index(today.year))
sel_month = st.sidebar.selectbox(
    "Month", list(range(1, 13)), index=today.month - 1,
    format_func=lambda m: date(2000, m, 1).strftime("%B"),
)

st.sidebar.divider()
st.sidebar.subheader("Import Westpac CSV")
uploaded_files = st.sidebar.file_uploader(
    "Drop one or more CSV exports", type="csv", accept_multiple_files=True
)
if uploaded_files and st.sidebar.button("Import"):
    total_added, total_dupes = 0, 0
    for uf in uploaded_files:
        text = uf.getvalue().decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(text)))
        try:
            new_txns = bg.parse_westpac_rows(rows)
        except ValueError as e:
            st.sidebar.error(f"{uf.name}: {e}")
            continue
        log, added, dupes = bg.import_transactions(new_txns, log=st.session_state.log)
        st.session_state.log = log
        total_added += added
        total_dupes += dupes
    bg.save_log(st.session_state.log)
    log = st.session_state.log
    st.sidebar.success(f"Imported {total_added} new transaction(s), {total_dupes} duplicate(s) skipped.")

# ------------------------------------------------------------------ tabs ---

tab_summary, tab_calendar, tab_config, tab_transactions = st.tabs(
    ["Summary", "Calendar", "Edit Budget", "Transactions"]
)

# --------------------------------------------------------------- Summary ---

with tab_summary:
    report = bg.build_report(config, log, sel_year, sel_month)
    month_name = date(sel_year, sel_month, 1).strftime("%B %Y")
    st.header(f"{month_name} Summary")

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
            "Budgeted": r["budgeted"],
            "Actual": r["actual"],
            "Status": "Received" if r["received"] else "Expected",
            "Due": r["due"].strftime("%d %b") if r["due"] else "-",
        }
        for r in report["income_rows"]
    ])
    st.dataframe(income_df, hide_index=True, width='stretch')

    st.subheader("Expenses")
    expense_df = pd.DataFrame([
        {
            "Category": r["category"],
            "Subcategory": r["subcategory"],
            "Group": r["group"],
            "Budgeted": r["budgeted"],
            "Actual": r["actual"],
            "Status": "Paid" if r["paid"] else "Unpaid",
            "Due": r["due"].strftime("%d %b") if r["due"] else "-",
        }
        for r in sorted(report["expense_rows"], key=lambda x: (x["category"], x["subcategory"]))
    ])
    st.dataframe(expense_df, hide_index=True, width='stretch')

# -------------------------------------------------------------- Calendar ---

with tab_calendar:
    st.header(f"{date(sel_year, sel_month, 1).strftime('%B %Y')} Calendar")
    html = bg.render_html_calendar(config, log, sel_year, sel_month)
    components.html(html, height=650, scrolling=True)

# ---------------------------------------------------------- Edit Budget ---

with tab_config:
    st.header("Edit Budget")
    st.caption("Edit amounts, due dates, groups and keywords, then Save. "
               "Keywords are comma-separated words matched against bank transaction "
               "descriptions to detect when an item has been paid/received.")

    st.subheader("Income")
    income_edit_df = pd.DataFrame([
        {
            "source": i["source"],
            "amount": i["amount"],
            "day_of_month": i.get("day_of_month", 0),
            "keywords": ", ".join(i.get("keywords", [])),
        }
        for i in config["income"]
    ])
    income_edited = st.data_editor(income_edit_df, num_rows="dynamic", width='stretch', key="income_editor")

    st.subheader("Expenses")
    expense_edit_df = pd.DataFrame([
        {
            "category": e["category"],
            "subcategory": e["subcategory"],
            "group": e["group"],
            "amount": e["amount"],
            "due_day": e.get("due_day", 0),
            "keywords": ", ".join(e.get("keywords", [])),
        }
        for e in config["expenses"]
    ])
    expense_edited = st.data_editor(
        expense_edit_df, num_rows="dynamic", width='stretch', key="expense_editor",
        column_config={
            "group": st.column_config.SelectboxColumn(options=["needs", "wants", "savings"]),
        },
    )

    if st.button("Save changes", type="primary"):
        new_income = []
        for _, row in income_edited.iterrows():
            if not str(row["source"]).strip():
                continue
            new_income.append({
                "source": row["source"],
                "amount": float(row["amount"] or 0),
                "day_of_month": int(row["day_of_month"] or 0),
                "keywords": [k.strip() for k in str(row["keywords"]).split(",") if k.strip()],
            })

        new_expenses = []
        for _, row in expense_edited.iterrows():
            if not str(row["category"]).strip():
                continue
            new_expenses.append({
                "category": row["category"],
                "subcategory": row["subcategory"],
                "group": row["group"],
                "amount": float(row["amount"] or 0),
                "due_day": int(row["due_day"] or 0),
                "keywords": [k.strip() for k in str(row["keywords"]).split(",") if k.strip()],
            })

        st.session_state.config = {"income": new_income, "expenses": new_expenses}
        bg.save_config(st.session_state.config)
        st.success("Saved. Switch tabs or rerun to see updated numbers.")
        st.rerun()

# --------------------------------------------------------- Transactions ---

with tab_transactions:
    st.header("Imported Transactions")
    if not log:
        st.info("No transactions imported yet. Use the sidebar to drop in a Westpac CSV.")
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
            st.session_state.log = []
            bg.save_log([])
            st.rerun()
