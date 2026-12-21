"""Runway Predictor — interactive cashflow simulation & Student Spend DNA."""

from __future__ import annotations

from datetime import date

import streamlit as st

import predictor
import ui_state

bundle = ui_state.load_active_bundle()
profile = bundle["profile"]
burn = bundle["burn"]
autopays_df = bundle["autopays_df"]
dna = bundle["dna"]

st.caption("Simulate how daily cuts or extra pocket money extend your survival runway.")

c1, c2 = st.columns(2)
with c1:
    daily_cut = st.slider("Cut daily variable spend by (₹/day)", 0, 300, 0, 10)
with c2:
    extra_cash = st.slider("Add extra cash / savings (₹)", 0, 5000, 0, 100)

sim = predictor.simulate_runway(
    current_balance=float(profile["current_balance"]),
    burn=burn,
    autopays_df=autopays_df,
    next_allowance_date=date.fromisoformat(profile["next_allowance_date"]),
    daily_cut=float(daily_cut),
    extra_cash=float(extra_cash),
)

m1, m2, m3 = st.columns(3)
m1.metric("Simulated Runway", f"{sim.smart_runway_days} days")
m2.metric("Safe Daily Cap", ui_state.format_inr(sim.safe_daily_cap))
m3.metric("Projected at Allowance", ui_state.format_inr(sim.projected_balance_at_allowance))

chart_df = sim.daily_curve.set_index("date")[["Smart Projected (₹)", "Naive Avg (₹)"]]
st.line_chart(chart_df, use_container_width=True)

st.subheader("Spend DNA Insights")
for tip in dna["tips"]:
    st.info(f"**{tip['title']}** — {tip['detail']}")
