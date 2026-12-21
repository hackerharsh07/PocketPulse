"""Expenses editor & friend splits (udhaar) with daily 3-2-1 reminders."""

from __future__ import annotations

from datetime import date, timedelta

import streamlit as st

import db
import ui_state

bundle = ui_state.load_active_bundle()
profile = bundle["profile"]
expenses_df = bundle["expenses_df"]
udhaar_df = bundle["udhaar_df"]
db_path = bundle["db_path"]

tab_exp, tab_splits = st.tabs(["Expense Ledger", "Friend Splits (Udhaar)"])

with tab_exp:
    st.caption("Edit, add, or delete rows below and click **Save Changes**.")
    if not expenses_df.empty:
        editable = expenses_df[["date", "time_of_day", "title", "category", "amount", "payment_mode", "is_impulse", "notes"]].copy()
        edited = st.data_editor(editable, num_rows="dynamic", use_container_width=True, key="exp_editor")
        if st.button("Save Changes", type="primary"):
            db.replace_expenses_from_editor(profile["id"], edited, db_path)
            st.toast("Expense ledger saved!", icon=":material/check_circle:")
            st.rerun()
        st.download_button(
            "Export Expenses CSV",
            data=expenses_df.to_csv(index=False).encode("utf-8"),
            file_name="pocketpulse_expenses.csv",
            mime="text/csv",
        )
    else:
        st.info("No expenses yet.")

with tab_splits:
    st.caption("Pending splits automatically remind you **every day starting 3 days before the due date**.")
    with st.expander("Add friend split / udhaar", icon=":material/group_add:"):
        with st.form("add_udhaar_form", clear_on_submit=True):
            c1, c2 = st.columns(2)
            with c1:
                person = st.text_input("Person name", placeholder="e.g., Rohan")
                desc = st.text_input("Description", placeholder="e.g., Dinner split")
            with c2:
                amt = st.number_input("Amount (₹)", min_value=1.0, value=100.0, step=10.0)
                direction = st.selectbox("Type", options=["owed_to_me", "i_owe"], format_func=lambda x: "They owe me" if x == "owed_to_me" else "I owe them")
            due = st.date_input("Due date", value=date.today() + timedelta(days=3))
            if st.form_submit_button("Add Split", type="primary", use_container_width=True):
                if person.strip():
                    db.add_udhaar(profile["id"], person, desc, amt, direction, due.isoformat(), db_path)
                    st.toast("Split added!", icon=":material/check_circle:")
                    st.rerun()

    if udhaar_df.empty:
        st.info("No splits recorded.")
    else:
        for _, row in udhaar_df.iterrows():
            direction_lbl = "Owes you" if row["direction"] == "owed_to_me" else "You owe"
            with st.container(border=True):
                c1, c2, c3 = st.columns([4, 1.5, 1.5])
                with c1:
                    st.markdown(f"**{row['person_name']}** — {direction_lbl} {ui_state.format_inr(float(row['amount']))}")
                    st.caption(f"{row['description']} • Due: {row['due_date']} • Status: {row['status']}")
                with c2:
                    if row["status"] == "Pending" and st.button("Settle", key=f"set_{row['id']}", use_container_width=True):
                        db.settle_udhaar(int(row["id"]), adjust_balance=True, db_path=db_path)
                        st.toast("Settled!", icon=":material/check_circle:")
                        st.rerun()
                with c3:
                    st.write("")
