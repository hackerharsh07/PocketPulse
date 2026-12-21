"""Coupon Code Tracker with expiry dates and 3-day, 2-day, 1-day daily reminders."""

from __future__ import annotations

from datetime import date, timedelta

import streamlit as st

import db
import ui_state

bundle = ui_state.load_active_bundle()
profile = bundle["profile"]
coupons_df = bundle["coupons_df"]
db_path = bundle["db_path"]

st.caption("Never waste a student discount! PocketPulse reminds you **every day starting 3 days before expiry** (3 days, 2 days, 1 day left, and expiry day).")

today = date.today()

# Highlight urgent expiring coupons (3, 2, 1 days)
if not coupons_df.empty:
    active_c = coupons_df[coupons_df["status"] == "Active"]
    expiring_soon = []
    for _, row in active_c.iterrows():
        days_left = (date.fromisoformat(str(row["expiry_date"])[:10]) - today).days
        if days_left <= 3:
            expiring_soon.append((row, days_left))
    if expiring_soon:
        st.warning(f"You have **{len(expiring_soon)}** coupon(s) expiring within 3 days! Check them below.", icon=":material/alarm:")

with st.expander("Add new coupon code", icon=":material/add_circle:"):
    with st.form("add_coupon_form", clear_on_submit=True):
        c1, c2 = st.columns(2)
        with c1:
            code = st.text_input("Coupon code", placeholder="e.g., ZOMATO100")
            platform = st.text_input("Platform / Store", placeholder="e.g., Zomato, Swiggy, Myntra")
        with c2:
            discount = st.text_input("Discount details", placeholder="e.g., ₹100 off above ₹249")
            expiry = st.date_input("Expiry date", value=today + timedelta(days=3))
        notes = st.text_input("Notes (optional)", placeholder="Valid on student account only")
        if st.form_submit_button("Save coupon", type="primary", use_container_width=True):
            if code.strip() and platform.strip():
                db.add_coupon(profile["id"], code, platform, discount or "Discount", expiry.isoformat(), notes, db_path)
                st.toast(f"Saved coupon {code.upper()} with 3-2-1 day reminders!", icon=":material/confirmation_number:")
                st.rerun()
            else:
                st.error("Please enter both coupon code and platform.")

st.subheader("Your Coupons")
if coupons_df.empty:
    st.info("No coupons saved yet. Add one above!")
else:
    for _, row in coupons_df.iterrows():
        exp = date.fromisoformat(str(row["expiry_date"])[:10])
        days_left = (exp - today).days
        status = str(row["status"])
        if status == "Active" and days_left <= 3:
            badge = "EXPIRES TODAY" if days_left == 0 else (f"EXPIRED ({abs(days_left)}d ago)" if days_left < 0 else f"⏰ {days_left} day(s) left — Daily reminder")
        else:
            badge = status
        with st.container(border=True):
            c1, c2, c3 = st.columns([4, 1.5, 1.5])
            with c1:
                st.markdown(f"**`{row['code']}`** — {row['platform']}  •  *{badge}*")
                st.caption(f"{row['discount_info']} • Expires: {exp.isoformat()}" + (f" • {row['notes']}" if row["notes"] else ""))
            with c2:
                if status == "Active" and st.button("Mark Used", key=f"use_c_{row['id']}", use_container_width=True):
                    db.update_coupon_status(int(row["id"]), "Used", db_path)
                    st.rerun()
            with c3:
                if st.button("Delete", key=f"del_c_{row['id']}", use_container_width=True):
                    db.delete_coupon(int(row["id"]), db_path)
                    st.rerun()
