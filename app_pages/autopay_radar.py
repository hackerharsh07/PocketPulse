"""Autopay Reminders tab — daily reminders starting 3 days before due date."""

from __future__ import annotations

from datetime import date, timedelta

import streamlit as st

import db
import ui_state

bundle = ui_state.load_active_bundle()
profile = bundle["profile"]
autopays_df = bundle["autopays_df"]
db_path = bundle["db_path"]

st.caption("All active autopays trigger daily reminders starting **3 days before the due date** (Day 3, Day 2, Day 1, and Due Today).")

# Summary metrics exclusively inside Autopay tab
today = date.today()
active_ap = autopays_df[autopays_df["is_active"]] if not autopays_df.empty else autopays_df
due_soon_total = 0.0
due_soon_count = 0
if not active_ap.empty:
    for _, row in active_ap.iterrows():
        days_left = (date.fromisoformat(str(row["next_due_date"])[:10]) - today).days
        if days_left <= 3:
            due_soon_total += float(row["amount"])
            due_soon_count += 1

m1, m2, m3 = st.columns(3)
m1.metric("Autopay Due (Next 3 Days)", ui_state.format_inr(due_soon_total))
m2.metric("Due Soon Count", f"{due_soon_count} mandate(s)")
m3.metric("Active Mandates", f"{len(active_ap)}")

st.divider()

with st.expander("Add new autopay mandate", icon=":material/add_alert:"):
    categories = db.STUDENT_CATEGORIES.get(profile["student_type"], db.STUDENT_CATEGORIES["Engineering Hosteller"])
    with st.form("add_autopay_form", clear_on_submit=True):
        c1, c2 = st.columns(2)
        with c1:
            ap_name = st.text_input("Service name", placeholder="e.g., Spotify Student")
            ap_amt = st.number_input("Amount (₹)", min_value=1.0, value=99.0, step=10.0)
            ap_cat = st.selectbox("Category", options=categories)
        with c2:
            ap_freq = st.selectbox("Frequency", options=["Monthly", "Weekly", "Quarterly", "Yearly"])
            ap_due = st.date_input("Next due date", value=today + timedelta(days=3))
            ap_app = st.text_input("Payment app", value="GPay UPI Autopay")
        is_trap = st.checkbox("Free-trial trap (auto-converts to paid!)")
        if st.form_submit_button("Save autopay", type="primary", use_container_width=True):
            if ap_name.strip():
                db.add_autopay(
                    profile["id"], ap_name, ap_cat, ap_amt, ap_freq, ap_due.isoformat(),
                    ap_app, is_trial_trap=is_trap, reminder_days_before=3, db_path=db_path
                )
                st.toast(f"Added autopay: {ap_name}", icon=":material/check_circle:")
                st.rerun()

st.subheader("Scheduled Autopays & Daily Reminders")
if autopays_df.empty:
    st.info("No autopay mandates tracked yet.")
else:
    for _, row in autopays_df.iterrows():
        due = date.fromisoformat(str(row["next_due_date"])[:10])
        days_left = (due - today).days
        status_tag = "Due TODAY" if days_left == 0 else (f"Overdue {abs(days_left)}d" if days_left < 0 else f"In {days_left}d")
        rem_note = " • Daily reminder active!" if (bool(row["is_active"]) and days_left <= 3) else ""
        with st.container(border=True):
            c1, c2, c3, c4 = st.columns([3, 2, 1, 1])
            with c1:
                st.markdown(f"**{row['name']}** ({row['payment_app']})")
                st.caption(f"{row['category']} • {row['frequency']} • Next due: {due.isoformat()} ({status_tag}){rem_note}")
            with c2:
                st.metric("Amount", ui_state.format_inr(float(row["amount"])), label_visibility="collapsed")
            with c3:
                if st.button("Mark Paid", key=f"pay_{row['id']}", use_container_width=True):
                    db.mark_autopay_paid(int(row["id"]), db_path)
                    st.toast(f"Marked {row['name']} as paid!", icon=":material/check_circle:")
                    st.rerun()
            with c4:
                if st.button("Delete", key=f"del_ap_{row['id']}", use_container_width=True):
                    db.delete_autopay(int(row["id"]), db_path)
                    st.rerun()
