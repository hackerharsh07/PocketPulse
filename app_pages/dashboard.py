"""Overview dashboard — clean front page with ONLY 1 upcoming reminder and NO autopay due section."""

from __future__ import annotations

from datetime import date

import streamlit as st

import db
import nlp_parser
import ui_state

bundle = ui_state.load_active_bundle()
profile = bundle["profile"]
expenses_df = bundle["expenses_df"]
burn = bundle["burn"]
forecast = bundle["forecast"]
db_path = bundle["db_path"]

# Show ONLY 1 upcoming reminder on the main interface (prefers non-autopay or single next urgent item)
all_reminders = ui_state.get_daily_reminders(bundle)
# Exclude autopay due from main front interface per user request
front_reminders = [r for r in all_reminders if r["kind"] != "Autopay"]
if front_reminders:
    top = front_reminders[0]
    st.markdown(
        f"""
        <div class="pp-reminder-card">
            <div class="pp-reminder-badge">{top['kind']} Reminder • {top['badge']}</div>
            <div style="font-size: 1.05rem; font-weight: 600; color: #f8fafc;">{top['title']}</div>
            <div style="font-size: 0.9rem; color: #cbd5e1;">{top['detail']} (Due: {top['due_date']})</div>
        </div>
        """,
        unsafe_allow_html=True,
    )

# Key Wallet Metrics (NO autopay due metric on front page)
c1, c2, c3, c4 = st.columns(4)
c1.metric("Current Balance", ui_state.format_inr(profile["current_balance"]))
c2.metric("Safe Daily Cap", ui_state.format_inr(forecast.safe_daily_cap))
c3.metric("Daily Burn (Avg)", ui_state.format_inr(burn.ewma_daily_burn))
c4.metric("Runway Left", f"{forecast.smart_runway_days} days")

st.divider()

# Zero-friction 1-line quick expense logger
st.subheader("Quick Log Expense")
categories = db.STUDENT_CATEGORIES.get(profile["student_type"], db.STUDENT_CATEGORIES["Engineering Hosteller"])
with st.form("quick_log_form", clear_on_submit=True):
    col_in, col_btn = st.columns([4, 1])
    with col_in:
        quick_text = st.text_input(
            "Type in one line",
            placeholder="e.g., chai 30 cash  |  zomato paneer roll 240 late night",
            label_visibility="collapsed",
        )
    with col_btn:
        submitted = st.form_submit_button("Add Expense", type="primary", use_container_width=True)

    if submitted and quick_text.strip():
        parsed = nlp_parser.parse_quick_expense(quick_text, profile["student_type"], categories)
        if parsed.amount is None or parsed.amount <= 0:
            st.warning("Include an amount (e.g., `chai 30`).")
        else:
            db.add_expense(
                profile_id=profile["id"],
                exp_date=date.today().isoformat(),
                time_of_day=parsed.time_of_day,
                title=parsed.title,
                category=parsed.category,
                amount=parsed.amount,
                payment_mode=parsed.payment_mode,
                is_impulse=parsed.is_impulse,
                db_path=db_path,
            )
            st.toast(f"Added ₹{parsed.amount:,.0f} — {parsed.title} ({parsed.category})", icon=":material/check_circle:")
            st.rerun()

# Recent Expenses Preview
st.subheader("Recent Expenses")
if expenses_df.empty:
    st.info("No expenses logged yet. Add one above or scan a bill!")
else:
    preview = expenses_df.head(8)[["date", "title", "category", "amount", "payment_mode"]]
    st.dataframe(preview, use_container_width=True, hide_index=True)
