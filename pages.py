"""All PocketPulse UI pages merged into one module — structured entry, custom types, full edits & PDF reports."""

from __future__ import annotations

import hashlib
import html
import math
import os
import re
from datetime import date, datetime, timedelta
from typing import Any

import pandas as pd
import streamlit as st

import core
import db
import social_splits
from bill_scanner import BillItem, ParsedBill, item_is_consistent, scan_bill_bytes, scan_raw_text
from bill_scanner_page import _engine_status_bar, _reconciliation_badge, inject_bill_styles

PIE_COLORS = db.DEFAULT_CATEGORY_COLORS


def _safe_color(raw: str | None, idx: int = 0) -> str:
    if isinstance(raw, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", raw.strip()):
        return raw.strip()
    return PIE_COLORS[idx % len(PIE_COLORS)]


def _format_month_label(ym: str) -> str:
    try:
        return f"{date(int(ym[:4]), int(ym[5:7]), 1).strftime('%B %Y')} ({ym})"
    except Exception:
        return ym


def _default_time_slot() -> str:
    hour = datetime.now().hour
    if 5 <= hour < 12:
        return "Morning"
    if 12 <= hour < 17:
        return "Afternoon"
    if 17 <= hour < 21:
        return "Evening"
    return "Late Night"


def _render_svg_donut(
    sector_df: pd.DataFrame,
    total: float,
    color_map: dict[str, str] | None = None,
    center_label: str = "Total",
) -> None:
    """Dependency-free dark/light-mode SVG donut chart fallback."""
    is_dark = st.session_state.get("theme", "dark") == "dark"
    stroke_col = "#111a2e" if is_dark else "#ffffff"
    legend_text = "#e2e8f0" if is_dark else "#0b1530"
    muted_col = "#9aa8c7" if is_dark else "#4a5a7c"
    center_val_col = "#f1f5ff" if is_dark else "#0b1530"

    cmap = color_map or {}
    cx, cy, r_out, r_in = 130, 130, 108, 70
    angle = -math.pi / 2
    slices: list[str] = []
    legend_rows: list[str] = []

    for i, row in sector_df.iterrows():
        val = float(row["Amount"])
        pct = float(row["Share (%)"])
        sector_raw = str(row["Sector"])
        sector_label = html.escape(sector_raw)
        color = _safe_color(cmap.get(sector_raw), i)
        sweep = (val / total) * 2 * math.pi if total > 0 else 0.0

        if len(sector_df) == 1 or sweep >= 2 * math.pi - 1e-6:
            slices.append(
                f'<circle cx="{cx}" cy="{cy}" r="{(r_out + r_in) / 2}" fill="none" '
                f'stroke="{color}" stroke-width="{r_out - r_in}">'
                f'<title>{sector_label}: ₹{val:,.0f} ({pct:.1f}%)</title></circle>'
            )
        else:
            x1_out = cx + r_out * math.cos(angle)
            y1_out = cy + r_out * math.sin(angle)
            end_angle = angle + sweep
            x2_out = cx + r_out * math.cos(end_angle)
            y2_out = cy + r_out * math.sin(end_angle)
            x1_in = cx + r_in * math.cos(end_angle)
            y1_in = cy + r_in * math.sin(end_angle)
            x2_in = cx + r_in * math.cos(angle)
            y2_in = cy + r_in * math.sin(angle)
            large_arc = 1 if sweep > math.pi else 0
            slices.append(
                f'<path d="M {x1_out:.2f} {y1_out:.2f} '
                f'A {r_out} {r_out} 0 {large_arc} 1 {x2_out:.2f} {y2_out:.2f} '
                f'L {x1_in:.2f} {y1_in:.2f} '
                f'A {r_in} {r_in} 0 {large_arc} 0 {x2_in:.2f} {y2_in:.2f} Z" '
                f'fill="{color}" stroke="{stroke_col}" stroke-width="2">'
                f'<title>{sector_label}: ₹{val:,.0f} ({pct:.1f}%)</title></path>'
            )
            angle = end_angle

        legend_rows.append(
            f'<div style="display:flex;align-items:center;justify-content:space-between;'
            f'margin:6px 0;font-size:0.86rem;color:{legend_text};">'
            f'<span><span style="display:inline-block;width:10px;height:10px;'
            f'border-radius:3px;background:{color};margin-right:8px;"></span>'
            f'{sector_label}</span>'
            f'<span style="color:{muted_col};font-variant-numeric:tabular-nums;">₹{val:,.0f} ({pct:.1f}%)</span></div>'
        )

    center_text = (
        f'<text x="{cx}" y="{cy - 6}" text-anchor="middle" fill="{muted_col}" font-size="11" font-weight="600">{html.escape(center_label)}</text>'
        f'<text x="{cx}" y="{cy + 14}" text-anchor="middle" fill="{center_val_col}" font-size="17" font-weight="700">₹{total:,.0f}</text>'
    )
    svg_html = (
        f'<div style="display:flex;flex-direction:column;align-items:center;padding:6px 0;">'
        f'<svg width="260" height="260" viewBox="0 0 260 260">{"".join(slices)}{center_text}</svg>'
        f'<div style="width:100%;margin-top:8px;">{"".join(legend_rows)}</div></div>'
    )
    st.markdown(core._clean_html(svg_html), unsafe_allow_html=True)


def _render_donut_chart(
    sector_view: pd.DataFrame,
    total_amount: float,
    category_colors: dict[str, str] | None = None,
    height: int = 330,
    center_label: str = "Total Spend",
) -> None:
    """Modern fintech donut chart with rounded arc corners and center total label."""
    cmap = category_colors or {}
    palette = [
        _safe_color(cmap.get(str(s)), idx)
        for idx, s in enumerate(sector_view["Sector"])
    ]
    is_dark = st.session_state.get("theme", "dark") == "dark"
    stroke_col = "#111a2e" if is_dark else "#ffffff"
    legend_col = "#cbd5e1" if is_dark else "#0b1530"
    center_lbl_col = "#9aa8c7" if is_dark else "#4a5a7c"
    center_val_col = "#f1f5ff" if is_dark else "#0b1530"

    rendered_altair = False
    try:
        import altair as alt

        records = sector_view.to_dict(orient="records")
        donut = (
            alt.Chart(alt.Data(values=records))
            .mark_arc(innerRadius=68, outerRadius=112, cornerRadius=5, stroke=stroke_col, strokeWidth=2.5)
            .encode(
                theta=alt.Theta(field="Amount", type="quantitative"),
                color=alt.Color(
                    field="Sector",
                    type="nominal",
                    sort=list(sector_view["Sector"]),
                    scale=alt.Scale(range=palette),
                    legend=alt.Legend(
                        title=None,
                        orient="bottom",
                        columns=2,
                        labelColor=legend_col,
                        symbolType="circle",
                        symbolSize=90,
                        labelFontSize=11,
                    ),
                ),
                order=alt.Order(field="Amount", sort="descending"),
                tooltip=[
                    alt.Tooltip("Sector:N", title="Expense Type"),
                    alt.Tooltip("Amount Display:N", title="Spent"),
                    alt.Tooltip("Share Display:N", title="Share"),
                ],
            )
        )
        center_data = alt.Data(values=[{"lbl": center_label, "val": f"₹{total_amount:,.0f}"}])
        center_lbl = (
            alt.Chart(center_data)
            .mark_text(dy=-10, fontSize=11, fontWeight="bold", color=center_lbl_col)
            .encode(text="lbl:N")
        )
        center_val = (
            alt.Chart(center_data)
            .mark_text(dy=10, fontSize=18, fontWeight="bold", color=center_val_col)
            .encode(text="val:N")
        )
        chart = (
            alt.layer(donut, center_lbl, center_val)
            .properties(height=height)
            .configure_view(strokeWidth=0)
            .configure(background="transparent")
        )
        _ = chart.to_dict()
        st.altair_chart(chart, use_container_width=True, theme=None)
        rendered_altair = True
    except Exception:
        rendered_altair = False

    if not rendered_altair:
        _render_svg_donut(sector_view, total_amount, cmap, center_label=center_label)


def _render_daily_spend_bar_chart(daily_series: pd.DataFrame) -> None:
    """Clean rounded-top bar chart for 30-day daily spending."""
    if daily_series.empty or float(daily_series["spend"].sum()) <= 0:
        st.info("No spending data in the last 30 days yet.")
        return

    is_dark = st.session_state.get("theme", "dark") == "dark"
    label_col = "#9aa8c7" if is_dark else "#4a5a7c"
    grid_col = "rgba(148,163,184,0.14)" if is_dark else "rgba(30,50,110,0.12)"
    domain_col = "rgba(148,163,184,0.25)" if is_dark else "rgba(30,50,110,0.22)"

    try:
        import altair as alt

        dt_vals = list(pd.to_datetime(daily_series["date"]))
        raw_labels = [d.strftime("%d %b") for d in dt_vals]
        # Ensure unique ordinal keys even if span ever crosses >1 year
        if len(set(raw_labels)) != len(raw_labels):
            raw_labels = [d.strftime("%d %b '%y") for d in dt_vals]

        records = [
            {
                "date_str": lbl,
                "spend": round(float(s), 2),
                "spend_fmt": f"₹{float(s):,.0f}",
            }
            for lbl, s in zip(raw_labels, daily_series["spend"])
        ]

        n_pts = len(raw_labels)
        if n_pts <= 6:
            tick_vals = list(raw_labels)
        else:
            step = max(1, (n_pts - 1) // 5)
            tick_idxs = list(range(0, n_pts, step))
            if tick_idxs[-1] != n_pts - 1:
                tick_idxs.append(n_pts - 1)
            tick_vals = [raw_labels[i] for i in tick_idxs]

        bar = (
            alt.Chart(alt.Data(values=records))
            .mark_bar(
                cornerRadiusTopLeft=6,
                cornerRadiusTopRight=6,
                color=alt.Gradient(
                    gradient="linear",
                    stops=[
                        alt.GradientStop(color="#3b82f6" if is_dark else "#2563eb", offset=0),
                        alt.GradientStop(color="#22d3ee" if is_dark else "#0891b2", offset=0.55),
                        alt.GradientStop(color="#34d399" if is_dark else "#0d9488", offset=1),
                    ],
                    x1=1, x2=1, y1=1, y2=0,
                ),
            )
            .encode(
                x=alt.X(
                    "date_str:O",
                    title=None,
                    sort=raw_labels,
                    scale=alt.Scale(paddingInner=0.28, paddingOuter=0.12),
                    axis=alt.Axis(
                        values=tick_vals,
                        labelAngle=0,
                        grid=False,
                        labelColor=label_col,
                        domainColor=domain_col,
                        tickColor="transparent",
                    ),
                ),
                y=alt.Y(
                    "spend:Q",
                    title=None,
                    scale=alt.Scale(zero=True),
                    axis=alt.Axis(
                        format="~s",
                        labelExpr="'₹' + datum.label",
                        grid=True,
                        gridColor=grid_col,
                        gridDash=[3, 3],
                        labelColor=label_col,
                        domain=False,
                        tickColor="transparent",
                    ),
                ),
                tooltip=[
                    alt.Tooltip("date_str:N", title="Date"),
                    alt.Tooltip("spend_fmt:N", title="Spent"),
                ],
            )
            .properties(height=280)
            .configure_view(strokeWidth=0)
            .configure(background="transparent")
        )
        _ = bar.to_dict()
        st.altair_chart(bar, use_container_width=True, theme=None)
    except Exception:
        st.bar_chart(daily_series.set_index("date")["spend"], use_container_width=True, color="#22d3ee")


def _render_create_category_popover(
    profile_id: int,
    db_path: str,
    existing_count: int,
    key_prefix: str = "dash_cat",
) -> None:
    """Compact popover button to create a new custom expense type directly from the first interface."""
    with st.popover("New Expense Type", icon=":material/add_circle:", use_container_width=True):
        st.markdown("**Create a Custom Type of Expense**")
        st.caption("It immediately appears in all dropdowns, filters, and PDF charts.")
        default_color = PIE_COLORS[existing_count % len(PIE_COLORS)]
        with st.form(f"{key_prefix}_form", clear_on_submit=True):
            new_name = st.text_input("Type name", placeholder="e.g., Gym & Protein, Laundry, Gifts", key=f"{key_prefix}_name")
            new_color = st.color_picker("Chart / badge color", value=default_color, key=f"{key_prefix}_color")
            if st.form_submit_button("Create Type", type="primary", use_container_width=True):
                try:
                    _, saved_name = db.add_category(profile_id, new_name, new_color, db_path=db_path)
                    st.toast(f"Created expense type: {saved_name}", icon=":material/label:")
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))


def _render_expense_edit_form(
    row_data: dict[str, Any] | pd.Series,
    category_names: list[str],
    db_path: str,
    key_prefix: str,
) -> None:
    """Shared edit & two-step confirmed delete form for any single expense row."""
    exp_id = int(row_data["id"])
    cur_date_raw = str(row_data["date"])[:10]
    try:
        cur_date = date.fromisoformat(cur_date_raw)
    except ValueError:
        cur_date = date.today()

    cur_slot = str(row_data.get("time_of_day", "Afternoon"))
    slot_options = list(db.TIME_SLOTS)
    slot_idx = slot_options.index(cur_slot) if cur_slot in slot_options else 1

    cur_mode = str(row_data.get("payment_mode", "UPI"))
    mode_options = list(db.PAYMENT_MODES)
    mode_idx = mode_options.index(cur_mode) if cur_mode in mode_options else 0

    cur_cat = str(row_data.get("category", category_names[0] if category_names else "Chai & Snacks"))
    cat_options = list(category_names)
    if cur_cat not in cat_options:
        cat_options.append(cur_cat)
    cat_idx = cat_options.index(cur_cat)

    cur_title = str(row_data.get("title", ""))
    cur_amt = float(row_data.get("amount", 0.0))
    cur_impulse = bool(row_data.get("is_impulse", False))
    cur_notes = str(row_data.get("notes", "") or "")

    with st.form(f"{key_prefix}_edit_form"):
        r1c1, r1c2, r1c3 = st.columns(3)
        with r1c1:
            e_date = st.date_input("Date", value=cur_date, key=f"{key_prefix}_date")
        with r1c2:
            e_slot = st.selectbox("Time of Day", options=slot_options, index=slot_idx, key=f"{key_prefix}_slot")
        with r1c3:
            e_mode = st.selectbox("Payment Mode", options=mode_options, index=mode_idx, key=f"{key_prefix}_mode")

        r2c1, r2c2 = st.columns([2.2, 1])
        with r2c1:
            e_title = st.text_input("Title / Description", value=cur_title, key=f"{key_prefix}_title")
        with r2c2:
            e_amt = st.number_input(
                "Amount (₹)",
                min_value=0.01,
                value=max(0.01, cur_amt),
                step=10.0,
                format="%.2f",
                key=f"{key_prefix}_amt",
            )

        r3c1, r3c2 = st.columns([1.25, 1])
        with r3c1:
            e_cat = st.selectbox("Type of Expense", options=cat_options, index=cat_idx, key=f"{key_prefix}_cat")
        with r3c2:
            e_new_cat = st.text_input(
                "Or create new type (optional)",
                placeholder="Overrides dropdown if filled",
                key=f"{key_prefix}_new_cat",
            )

        r4c1, r4c2 = st.columns([2.2, 1.2])
        with r4c1:
            e_notes = st.text_input("Notes (optional)", value=cur_notes, key=f"{key_prefix}_notes")
        with r4c2:
            st.markdown("<div style='height:26px'></div>", unsafe_allow_html=True)
            e_impulse = st.checkbox("Impulse spend?", value=cur_impulse, key=f"{key_prefix}_imp")

        sync_bal = st.checkbox(
            "Adjust wallet balance automatically for amount changes",
            value=True,
            key=f"{key_prefix}_sync",
        )

        if st.form_submit_button("Save Changes", type="primary", use_container_width=True):
            chosen_cat = e_new_cat.strip() if e_new_cat.strip() else e_cat
            if not e_title.strip():
                st.error("Please enter an expense title.")
            elif float(e_amt) <= 0:
                st.error("Amount must be greater than ₹0.")
            else:
                try:
                    updated = db.update_expense(
                        expense_id=exp_id,
                        exp_date=e_date.isoformat(),
                        time_of_day=e_slot,
                        title=e_title,
                        category=chosen_cat,
                        amount=float(e_amt),
                        payment_mode=e_mode,
                        is_impulse=e_impulse,
                        notes=e_notes,
                        adjust_balance=sync_bal,
                        db_path=db_path,
                    )
                    delta = float(updated.get("balance_delta", 0.0))
                    msg = f"Updated '{updated['title']}' ({core.format_inr(updated['amount'])})"
                    if abs(delta) > 0.009:
                        sign = "+" if delta > 0 else "-"
                        msg += f" • Wallet {sign}{core.format_inr(abs(delta))}"
                    st.toast(msg, icon=":material/check_circle:")
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))

    confirm_key = f"{key_prefix}_confirm_del"
    if not st.session_state.get(confirm_key, False):
        if st.button("Delete Expense", key=f"{key_prefix}_del_init", icon=":material/delete:", use_container_width=False):
            st.session_state[confirm_key] = True
            st.rerun()
    else:
        st.warning(f"Delete **{html.escape(cur_title)}** ({core.format_inr(cur_amt)})? This cannot be undone.")
        refund = st.checkbox(
            f"Refund {core.format_inr(cur_amt)} back to wallet balance",
            value=True,
            key=f"{key_prefix}_del_refund",
        )
        dc1, dc2 = st.columns(2)
        with dc1:
            if st.button("Yes, Delete", key=f"{key_prefix}_del_confirm", type="primary", use_container_width=True):
                try:
                    db.delete_expense(exp_id, refund_balance=refund, db_path=db_path)
                    st.session_state[confirm_key] = False
                    st.toast(
                        f"Deleted '{cur_title}'" + (f" • Refunded {core.format_inr(cur_amt)}" if refund else ""),
                        icon=":material/delete_forever:",
                    )
                    if refund:
                        core.trigger_coin_burst(st.session_state, label=f"Refunded {core.format_inr(cur_amt)}")
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))
        with dc2:
            if st.button("Cancel", key=f"{key_prefix}_del_cancel", use_container_width=True):
                st.session_state[confirm_key] = False
                st.rerun()


# ==============================================================================
# Page 1: Overview Dashboard (Fintech Card Layout + Charts + Structured Form)
# ==============================================================================

_QUICK_CHIPS: list[tuple[str, str]] = [
    ("☕ Chai ₹20", "chai 20"),
    ("🥟 Samosa ₹20", "samosa 20"),
    ("🍛 Mess ₹60", "mess 60"),
    ("🛺 Auto ₹50", "auto 50"),
    ("📄 Xerox ₹10", "xerox 10"),
    ("🍕 Zomato ₹250", "zomato 250"),
]


def _log_quick_expense(quick_text: str, profile: dict[str, Any], category_names: list[str], db_path: str) -> bool:
    """Parse a one-line entry ('chai 25', 'zomato 220 cash') and save it. Returns True when saved."""
    parsed = core.parse_quick_expense(quick_text, profile["student_type"], category_names)
    if parsed.amount is None or parsed.amount <= 0:
        st.warning("Include an amount (e.g., `18rs samosa with harsh` or `chai 30`).")
        return False
    auto_note = f"With {parsed.split_with}" if parsed.split_with else ""
    db.add_expense(
        profile_id=profile["id"],
        exp_date=date.today().isoformat(),
        time_of_day=parsed.time_of_day,
        title=parsed.title,
        category=parsed.category,
        amount=parsed.amount,
        payment_mode=parsed.payment_mode,
        is_impulse=parsed.is_impulse,
        notes=auto_note,
        db_path=db_path,
    )
    t_msg = f"Added {core.format_inr(parsed.amount)} — {parsed.title} ({parsed.category} • {parsed.payment_mode})"
    if parsed.split_with:
        t_msg += f" • With {parsed.split_with}"
    st.toast(t_msg, icon=":material/check_circle:")
    core.trigger_coin_burst(st.session_state, label=f"Added {core.format_inr(parsed.amount)}")
    return True


def render_dashboard() -> None:
    bundle = core.load_active_bundle()
    profile = bundle["profile"]
    expenses_df = bundle["expenses_df"]
    category_names = bundle["category_names"]
    category_colors = bundle["category_colors"]
    burn = bundle["burn"]
    forecast = bundle["forecast"]
    db_path = bundle["db_path"]

    # ------------------------------------------------------------------
    # 1) ADD EXPENSE comes first: quick 1-line entry, one-tap chips, detailed form
    # ------------------------------------------------------------------
    with st.container(border=True):
        st.markdown(
            "<div class='pp-addx-marker'></div>"
            "<div class='pp-addx-head'>"
            "<div class='pp-addx-icon'>+</div>"
            "<div><div class='pp-addx-title'>Add an expense</div>"
            "<div class='pp-addx-sub'>Just type it in — item, amount, and who with (optional)</div></div>"
            "</div>",
            unsafe_allow_html=True,
        )
        with st.form("quick_log_form", clear_on_submit=True):
            col_in, col_btn = st.columns([4, 1])
            with col_in:
                quick_text = st.text_input(
                    "Type item and amount",
                    placeholder="e.g., chai 25, zomato 220, xerox 60 cash, 18rs samosa with harsh",
                    label_visibility="collapsed",
                )
            with col_btn:
                q_submitted = st.form_submit_button("+ Add", type="primary", use_container_width=True)

            if q_submitted and quick_text.strip():
                if _log_quick_expense(quick_text, profile, category_names, db_path):
                    st.rerun()

        st.markdown("<div class='pp-chip-label'>One-tap add</div>", unsafe_allow_html=True)
        chip_cols = st.columns(len(_QUICK_CHIPS))
        for idx, (chip_label, chip_text) in enumerate(_QUICK_CHIPS):
            with chip_cols[idx]:
                if st.button(chip_label, key=f"quick_chip_{idx}", use_container_width=True):
                    if _log_quick_expense(chip_text, profile, category_names, db_path):
                        st.rerun()
        st.caption("Didn't come out right? You can always fix it in **Recent Expenses** below.")

        # Structured form kept as a fallback for anyone who prefers filling in fields
        with st.expander("Add expense — detailed form", icon=":material/edit_note:"):
            st.caption("Fill in the fields below, or create your own **Type of Expense** anytime.")
            _render_create_category_popover(profile["id"], db_path, len(category_names), key_prefix="dash_new_cat")
            _render_structured_add_expense_form(profile, category_names, db_path)

    # ------------------------------------------------------------------
    # 2) Reminder / budget alert
    # ------------------------------------------------------------------
    all_reminders = core.get_daily_reminders(bundle)
    front_reminders = [r for r in all_reminders if r["kind"] != "Autopay"]
    if front_reminders:
        top = front_reminders[0]
        is_danger = top.get("severity") == "danger"
        if top["kind"] == "Budget Alert":
            header_lbl = f"{top['kind']} • {top['badge']}"
            tail_txt = f" (As of: {top['due_date']})"
        else:
            header_lbl = f"{top['kind']} Reminder • {top['badge']}"
            tail_txt = f" (Due: {top['due_date']})"
        st.markdown(
            core.render_pulse_alert_html(
                title=str(top["title"]),
                detail=f"{top['detail']}{tail_txt}",
                severity="danger" if is_danger else "warn",
                badge=header_lbl,
            ),
            unsafe_allow_html=True,
        )

    # ------------------------------------------------------------------
    # 3) Hero: runway ring, safe-to-spend today, Pulse score & streak
    # ------------------------------------------------------------------
    st.markdown(core.render_hero_html(bundle), unsafe_allow_html=True)

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Current Balance", core.format_inr(profile["current_balance"]))
    c2.metric("Safe Daily Cap", core.format_inr(forecast.safe_daily_cap))
    c3.metric("Daily Burn (Avg)", core.format_inr(burn.ewma_daily_burn))
    c4.metric("Runway Left", f"{forecast.smart_runway_days} days")

    min_budget = float(profile.get("min_budget") or 0.0)
    if min_budget > 0:
        cur_ym = date.today().strftime("%Y-%m")
        m_spend = (
            float(expenses_df.loc[expenses_df["date"].astype(str).str.slice(0, 7) == cur_ym, "amount"].sum())
            if not expenses_df.empty
            else 0.0
        )
        pct = min(1.0, m_spend / min_budget) if min_budget > 0 else 0.0
        lbl = f"This month: **{core.format_inr(m_spend)}** / alert limit **{core.format_inr(min_budget)}**"
        if m_spend >= min_budget:
            lbl += f" — :red[**Over by {core.format_inr(m_spend - min_budget)}**]"
        else:
            lbl += f" ({core.format_inr(min_budget - m_spend)} left before alert)"
        st.caption(lbl)
        st.progress(pct)

    # ------------------------------------------------------------------
    # 4) Charts (30-Day Cashflow Bar + Category Donut)
    # ------------------------------------------------------------------
    st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)
    ch_l, ch_r = st.columns([1.45, 1], gap="medium")
    with ch_l:
        with st.container(border=True):
            st.markdown(
                "<div class='pp-section-title'>30-Day Cashflow</div>"
                "<div class='pp-section-sub'>Daily variable spending across the last month</div>",
                unsafe_allow_html=True,
            )
            _render_daily_spend_bar_chart(burn.daily_series)
    with ch_r:
        with st.container(border=True):
            st.markdown(
                "<div class='pp-section-title'>Spending Breakdown</div>"
                "<div class='pp-section-sub'>Share of expenses by type</div>",
                unsafe_allow_html=True,
            )
            if expenses_df.empty:
                st.info("Add an expense to see your category breakdown.")
            else:
                sec = (
                    expenses_df.groupby("category", as_index=False)["amount"]
                    .sum()
                    .sort_values("amount", ascending=False)
                    .reset_index(drop=True)
                )
                tot_all = float(sec["amount"].sum())
                sec.columns = ["Sector", "Amount"]
                sec["Share (%)"] = (sec["Amount"] / tot_all * 100.0).round(1) if tot_all > 0 else 0.0
                sec["Amount Display"] = sec["Amount"].apply(lambda v: f"₹{v:,.0f}")
                sec["Share Display"] = sec["Share (%)"].apply(lambda v: f"{v:.1f}%")
                _render_donut_chart(sec.head(6), tot_all, category_colors, height=280, center_label="Total")

    # ------------------------------------------------------------------
    # 5) Recent expenses (edit / quick delete)
    # ------------------------------------------------------------------
    _render_recent_expenses_section(expenses_df, category_names, category_colors, db_path)


def _render_structured_add_expense_form(profile: dict[str, Any], category_names: list[str], db_path: str) -> None:
    with st.container(border=True):
        with st.form("structured_add_expense_form", clear_on_submit=True):
            r1c1, r1c2, r1c3 = st.columns(3)
            with r1c1:
                exp_date = st.date_input("Date", value=date.today())
            with r1c2:
                default_slot = _default_time_slot()
                slot_idx = db.TIME_SLOTS.index(default_slot) if default_slot in db.TIME_SLOTS else 1
                time_slot = st.selectbox("Time of Day", options=db.TIME_SLOTS, index=slot_idx)
            with r1c3:
                pay_mode = st.selectbox("Payment Mode", options=db.PAYMENT_MODES, index=0)

            r2c1, r2c2 = st.columns([2.2, 1])
            with r2c1:
                title = st.text_input(
                    "Expense Title / Description *",
                    placeholder="e.g., Masala dosa at canteen, Gym membership, Lab xerox",
                )
            with r2c2:
                amount = st.number_input(
                    "Amount (₹) *",
                    min_value=0.0,
                    value=None,
                    step=10.0,
                    format="%.2f",
                    placeholder="e.g., 120.00",
                )

            r3c1, r3c2 = st.columns([1.25, 1])
            with r3c1:
                selected_cat = st.selectbox("Type of Expense *", options=category_names)
            with r3c2:
                custom_cat_inline = st.text_input(
                    "Or create new type (optional)",
                    placeholder="e.g., Laundry, Gym, Gifts",
                    help="If filled, PocketPulse saves this new type for future use and logs the expense under it.",
                )

            r4c1, r4c2 = st.columns([2.3, 1.1])
            with r4c1:
                notes = st.text_input("Notes (optional)", placeholder="e.g., Shared with roommate, receipt #42")
            with r4c2:
                st.markdown("<div style='height:26px'></div>", unsafe_allow_html=True)
                is_impulse = st.checkbox("Mark as impulse spend")

            submitted = st.form_submit_button("Add Expense", type="primary", use_container_width=True)
            if submitted:
                if not title.strip():
                    st.warning("Please enter an expense title / description.")
                elif amount is None or float(amount) <= 0:
                    st.warning("Please enter an amount greater than ₹0.")
                else:
                    created_new_type = False
                    final_cat = selected_cat
                    if custom_cat_inline.strip():
                        clean_inline = " ".join(custom_cat_inline.strip().split())
                        existing_lower = {c.lower(): c for c in category_names}
                        if clean_inline.lower() in existing_lower:
                            final_cat = existing_lower[clean_inline.lower()]
                        else:
                            _, final_cat = db.add_category(profile["id"], clean_inline, db_path=db_path)
                            created_new_type = True
                    try:
                        db.add_expense(
                            profile_id=profile["id"],
                            exp_date=exp_date.isoformat(),
                            time_of_day=time_slot,
                            title=title,
                            category=final_cat,
                            amount=float(amount),
                            payment_mode=pay_mode,
                            is_impulse=is_impulse,
                            notes=notes,
                            db_path=db_path,
                        )
                        toast_msg = f"Added {core.format_inr(float(amount))} — {title.strip()} ({final_cat})"
                        if created_new_type:
                            toast_msg += " • Saved new expense type!"
                        st.toast(toast_msg, icon=":material/check_circle:")
                        core.trigger_coin_burst(st.session_state, label=f"Added {core.format_inr(float(amount))}")
                        st.rerun()
                    except ValueError as exc:
                        st.error(str(exc))


def _render_quick_delete_button(exp_id: int, title: str, amount: float, db_path: str, key_prefix: str) -> None:
    """One-click (two-tap) delete, without needing to open a full edit form."""
    with st.popover("🗑️", use_container_width=True):
        st.markdown(f"Delete **{html.escape(title)}** ({core.format_inr(amount)})?")
        refund = st.checkbox("Refund to wallet balance", value=True, key=f"{key_prefix}_qdel_refund")
        if st.button("Yes, delete", key=f"{key_prefix}_qdel_confirm", type="primary", use_container_width=True):
            try:
                db.delete_expense(exp_id, refund_balance=refund, db_path=db_path)
                st.toast(
                    f"Deleted '{title}'" + (f" • Refunded {core.format_inr(amount)}" if refund else ""),
                    icon=":material/delete_forever:",
                )
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))


def _render_recent_expenses_section(
    expenses_df: pd.DataFrame,
    category_names: list[str],
    category_colors: dict[str, str],
    db_path: str,
) -> None:
    st.divider()
    st.subheader("Recent Expenses")
    if expenses_df.empty:
        st.info("No expenses logged yet. Add one above or scan a bill!")
    else:
        st.caption("Use the 🗑️ for a quick delete, or open **Edit details** to change anything. For full search & filters, open **Expenses & Splits**.")
        recent_rows = expenses_df.head(10)
        for idx, (_, row) in enumerate(recent_rows.iterrows()):
            exp_id = int(row["id"])
            cat_name = str(row["category"])
            badge_col = _safe_color(category_colors.get(cat_name))
            slot = str(row.get("time_of_day", ""))
            impulse_tag = " • Impulse" if bool(row.get("is_impulse", False)) else ""
            meta_txt = f"{str(row['date'])[:10]} • {slot} • {cat_name} • {row['payment_mode']}{impulse_tag}"
            row_col, del_col = st.columns([9, 1])
            with row_col:
                st.markdown(
                    core.render_ledger_row_html(
                        title=str(row["title"]),
                        meta=meta_txt,
                        amount_str=f"-₹{float(row['amount']):,.2f}",
                        kind="debit",
                        row_idx=idx,
                    ),
                    unsafe_allow_html=True,
                )
            with del_col:
                _render_quick_delete_button(
                    exp_id, str(row["title"]), float(row["amount"]), db_path, key_prefix=f"dash_exp_{exp_id}"
                )
            with st.expander(f"Edit details  •  #{exp_id} ({row['title']})"):
                st.markdown(
                    core._clean_html(
                        f'<span style="display:inline-block;width:9px;height:9px;border-radius:2px;'
                        f'background:{badge_col};margin-right:6px;"></span>'
                        f'<span style="font-size:0.84rem;color:var(--pp-muted);">Expense ID #{exp_id} • {html.escape(cat_name)}</span>'
                    ),
                    unsafe_allow_html=True,
                )
                _render_expense_edit_form(row, category_names, db_path, key_prefix=f"dash_exp_{exp_id}")


# ==============================================================================
# Page 2: Bill Scanner (auto OCR -> itemized rows -> custom expense type)
# ==============================================================================

_NEW_TYPE_OPTION = "+ Create a new custom type…"
_SAME_AS_BILL = "(same as bill type)"


def _guess_default_type(inferred: str, merchant: str, category_names: list[str]) -> tuple[str, str]:
    lowered = {c.lower(): c for c in category_names}
    if inferred and inferred.lower() in lowered:
        return lowered[inferred.lower()], ""
    suggestion = inferred if inferred and inferred != "Other" else (merchant.strip() or "Scanned Bills")
    return _NEW_TYPE_OPTION, suggestion[:50]


def _scan_items_to_df(items: list[BillItem]) -> pd.DataFrame:
    rows = [
        {
            "Item Name": it.item_name,
            "Qty": float(it.qty),
            "Unit Price (₹)": round(float(it.unit_price), 2),
            "Total Price (₹)": round(float(it.line_total), 2),
            "Type": _SAME_AS_BILL,
            "Check": {"ok": "✓ OK", "fixed": "✎ Auto-corrected"}.get(it.check, "⚠ Please verify"),
        }
        for it in items
    ]
    if not rows:
        rows = [{"Item Name": "", "Qty": 1.0, "Unit Price (₹)": 0.0, "Total Price (₹)": 0.0,
                 "Type": _SAME_AS_BILL, "Check": ""}]
    return pd.DataFrame(rows)


def _rows_to_df(rows: list[dict[str, Any]]) -> pd.DataFrame:
    out = [
        {
            "Item Name": r["item_name"],
            "Qty": float(r["qty"]),
            "Unit Price (₹)": round(float(r["unit_price"]), 2),
            "Total Price (₹)": round(float(r["line_total"]), 2),
            "Type": r["category"] or _SAME_AS_BILL,
            "Check": "✎ Auto-corrected" if r.get("_fixed") else "✓ OK",
        }
        for r in rows
    ]
    return pd.DataFrame(out) if out else _scan_items_to_df([])


def _scan_df_to_rows(df: pd.DataFrame) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if df is None or df.empty:
        return out

    def _num(v: Any, default: float = 0.0) -> float:
        try:
            f = float(v)
            return default if math.isnan(f) else f
        except (TypeError, ValueError):
            return default

    for _, r in df.iterrows():
        name = str(r.get("Item Name") or "").strip()
        if not name or name.lower() == "nan":
            continue
        qty = _num(r.get("Qty"), 1.0) or 1.0
        unit = _num(r.get("Unit Price (₹)"))
        total = _num(r.get("Total Price (₹)"))
        if total <= 0 < unit:
            total = round(qty * unit, 2)
        if unit <= 0 < total:
            unit = round(total / qty, 2)
        typ = r.get("Type")
        typ = "" if (typ is None or (isinstance(typ, float) and math.isnan(typ)) or typ == _SAME_AS_BILL) else str(typ)
        out.append(
            {"item_name": name, "qty": round(qty, 3), "unit_price": round(unit, 2),
             "line_total": round(total, 2), "category": typ}
        )
    return out


def render_bill_scanner() -> None:
    bundle = core.load_active_bundle()
    profile = bundle["profile"]
    bills_df = bundle["bills_df"]
    category_names = bundle["category_names"]
    db_path = bundle["db_path"]

    inject_bill_styles()
    st.caption(
        "Upload or snap a bill — PocketPulse **reads it automatically**, splits it into individual items, "
        "and files every item under an expense type you choose (or a brand-new custom one)."
    )
    _engine_status_bar()

    nonce = st.session_state.get("pp_scan_nonce", 0)

    with st.expander("Advanced: Gemini Vision for handwritten / crumpled bills (optional)"):
        gemini_key = st.text_input("GEMINI_API_KEY", value=os.environ.get("GEMINI_API_KEY", ""), type="password")
        gemini_model = st.text_input("Gemini model", value=os.environ.get("GEMINI_MODEL", "gemini-3.8-flash"))
        prefer_gemini = st.checkbox("Use Gemini instead of offline OCR", value=False, disabled=not gemini_key)

    mode = st.radio(
        "How do you want to add the bill?",
        ["Upload photo / PDF", "Use camera", "Paste receipt text"],
        horizontal=True,
    )
    deep_scan = False
    if mode in ("Upload photo / PDF", "Use camera"):
        deep_scan = st.toggle(
            "Deep multi-pass scan (slower — turn on only for blurry, faded, or long bills)",
            value=False,
            key=f"pp_deep_scan_{nonce}",
        )

    scan_result = None
    file_bytes: bytes | None = None
    filename = ""
    scan_key = ""

    if mode in ("Upload photo / PDF", "Use camera"):
        src = (
            st.file_uploader("Bill image or PDF", type=["png", "jpg", "jpeg", "webp", "bmp", "pdf"], key=f"pp_bill_upload_{nonce}")
            if mode == "Upload photo / PDF"
            else st.camera_input("Snap the bill", key=f"pp_bill_cam_{nonce}")
        )
        if src is not None:
            file_bytes = src.getvalue()
            filename = getattr(src, "name", "") or "camera_bill.jpg"
            digest = hashlib.sha256(file_bytes).hexdigest()[:16]
            mode_tag = "deep" if deep_scan else "fast"
            engine_tag = f"gem_{gemini_model}" if (prefer_gemini and gemini_key) else f"offline_{mode_tag}"
            scan_key = f"pp_scan_{digest}_{engine_tag}"
            if scan_key not in st.session_state:
                with st.spinner("Reading the bill and detecting items…"):
                    try:
                        st.session_state[scan_key] = scan_bill_bytes(
                            file_bytes, filename=filename, gemini_api_key=gemini_key,
                            gemini_model=gemini_model, prefer_gemini=prefer_gemini, deep_scan=deep_scan,
                        )
                    except Exception as exc:
                        st.error(f"Could not read this bill automatically: {exc}")
                        st.info("You can still type the items in manually below.")
                        st.session_state[scan_key] = scan_raw_text("")
            scan_result = st.session_state[scan_key]
    else:
        pasted = st.text_area(
            "Paste receipt text", height=170,
            placeholder="D-MART\nDate: 19/12/2026\nAmul Milk 1L  2  27.00  54.00\nMaggi 4pk  1  56.00  56.00\nGrand Total 110.00",
            key=f"pp_bill_paste_{nonce}",
        )
        if pasted.strip():
            scan_key = f"pp_text_{hashlib.sha256(pasted.encode()).hexdigest()[:12]}"
            if scan_key not in st.session_state:
                st.session_state[scan_key] = scan_raw_text(pasted)
            scan_result = st.session_state[scan_key]
            filename = "pasted_text"

    if scan_result is not None:
        _render_scan_review(scan_result, scan_key, file_bytes, filename, profile, category_names, db_path, nonce)

    st.divider()
    st.subheader("Scanned Bill History")
    if bills_df.empty:
        st.info("No bills scanned yet.")
        return

    counts = db.get_bill_item_counts(profile["id"], db_path)
    for _, b in bills_df.iterrows():
        bid = int(b["id"])
        n_items = counts.get(bid, 0)
        group = str(b.get("group_name", "") or "") or str(b["merchant"])
        label = f"{str(b['bill_date'])[:10]}  •  {group}  •  ₹{float(b['amount']):,.2f}  •  {n_items} item(s)"
        with st.expander(label):
            if n_items:
                items = pd.DataFrame(db.get_bill_items(bid, db_path))[
                    ["item_name", "qty", "unit_price", "line_total", "category"]
                ]
                items.columns = ["Item", "Qty", "Unit Price (₹)", "Total (₹)", "Type"]
                st.dataframe(
                    items, use_container_width=True, hide_index=True,
                    column_config={
                        "Unit Price (₹)": st.column_config.NumberColumn(format="₹%.2f"),
                        "Total (₹)": st.column_config.NumberColumn(format="₹%.2f"),
                    },
                )
            else:
                st.caption("This older bill was saved before item scanning existed, so it has no item list.")
            added = bool(b["added_to_expenses"])
            st.caption(
                f"Merchant: {b['merchant']} • Type: {b['category']} • "
                + ("Logged in Expenses" if added else "Not added to Expenses")
            )
            if st.button("Delete this bill" + (" & its expenses" if added else ""), key=f"del_bill_{bid}"):
                db.delete_bill(bid, delete_expenses=added, refund_balance=True, db_path=db_path)
                st.toast("Bill deleted" + (" and wallet refunded" if added else ""), icon=":material/delete:")
                st.rerun()


def _render_scan_review(
    scan_result: Any, scan_key: str, file_bytes: bytes | None, filename: str,
    profile: dict[str, Any], category_names: list[str], db_path: str, nonce: int,
) -> None:
    for w in scan_result.warnings:
        st.warning(w)
    parsed = scan_result.parsed
    conf = f" · Confidence {int(scan_result.avg_confidence * 100)}%" if scan_result.avg_confidence else ""
    elapsed = f" · {scan_result.scan_seconds:.1f}s" if getattr(scan_result, "scan_seconds", None) is not None else ""
    st.markdown(
        core._clean_html(
            f'<span class="pp-badge pp-info">Engine: {html.escape(scan_result.engine)}{conf}{elapsed}</span>'
            f'<span class="pp-badge pp-info">Lines read: {len(scan_result.lines)}</span>'
            f'<span class="pp-badge pp-info">Items found: {len(parsed.items)}</span>'
        ),
        unsafe_allow_html=True,
    )

    left, right = st.columns([1, 1.4], gap="large")
    with left:
        if scan_result.preview_png:
            st.image(scan_result.preview_png, caption=filename or "Bill", use_container_width=True)
        with st.expander("Raw text read from the bill", expanded=not parsed.items):
            st.code(scan_result.raw_text or "(no text detected)", language="text")

    with right:
        st.markdown("#### Bill details (editable)")
        merchant = st.text_input("Store / Merchant", value=parsed.merchant_name, key=f"m_{scan_key}")
        try:
            init_date = date.fromisoformat(parsed.bill_date)
        except ValueError:
            init_date = date.today()
        c_d, c_p = st.columns(2)
        bill_dt = c_d.date_input("Bill date", value=init_date, key=f"d_{scan_key}")
        pay_mode = c_p.selectbox("Payment mode", db.PAYMENT_MODES, key=f"pm_{scan_key}")

        st.markdown("**File the items under…**")
        default_choice, suggestion = _guess_default_type(parsed.category, parsed.merchant_name, category_names)
        options = list(category_names) + [_NEW_TYPE_OPTION]
        t_sel, t_new = st.columns([1.2, 1])
        chosen = t_sel.selectbox("Expense type for this bill", options, index=options.index(default_choice), key=f"ty_{scan_key}")
        new_type_name = ""
        if chosen == _NEW_TYPE_OPTION:
            new_type_name = t_new.text_input(
                "Custom type name", value=suggestion, max_chars=50, key=f"nt_{scan_key}",
                help="This new type is created automatically and shows up everywhere (filters, reports, PDF).",
            ).strip()
        bill_type = new_type_name if chosen == _NEW_TYPE_OPTION else chosen

        group_name = st.text_input(
            "Name for this purchase (shown on every item)",
            value=parsed.merchant_name, key=f"gn_{scan_key}",
            help="e.g. 'Weekly groceries'. Saved in each item's notes and in bill history.",
        )

        t1, t2, t3, t4 = st.columns(4)
        tax = t1.number_input("Tax / GST (₹)", min_value=0.0, value=float(parsed.tax_amount), step=1.0, key=f"tx_{scan_key}")
        disc = t2.number_input("Discount (₹)", min_value=0.0, value=float(parsed.discount_amount), step=1.0, key=f"ds_{scan_key}")
        rnd = t3.number_input("Round off (₹)", value=float(parsed.round_off), step=0.1, key=f"ro_{scan_key}")
        total = t4.number_input("Bill total (₹)", min_value=0.0, value=float(parsed.total_amount), step=1.0, key=f"gt_{scan_key}")

    st.markdown("#### Scanned items — edit, add or delete rows. Pick a different type per item if you like.")
    type_opts = [_SAME_AS_BILL] + list(category_names)
    if bill_type and bill_type not in category_names:
        type_opts.append(bill_type)
    base_key, ver_key = f"base_{scan_key}", f"ver_{scan_key}"
    if base_key not in st.session_state:
        st.session_state[base_key] = _scan_items_to_df(parsed.items)
    ver = st.session_state.get(ver_key, 0)
    edited = st.data_editor(
        st.session_state[base_key], key=f"items_{scan_key}_{ver}",
        num_rows="dynamic", use_container_width=True, hide_index=True,
        column_config={
            "Item Name": st.column_config.TextColumn("Item Name", width="large"),
            "Qty": st.column_config.NumberColumn("Qty", min_value=0.01, step=0.5, format="%.2f"),
            "Unit Price (₹)": st.column_config.NumberColumn(format="₹%.2f", min_value=0.0),
            "Total Price (₹)": st.column_config.NumberColumn(format="₹%.2f", min_value=0.0),
            "Type": st.column_config.SelectboxColumn("Type", options=type_opts, default=_SAME_AS_BILL),
            "Check": st.column_config.TextColumn("Scan check", disabled=True, width="small"),
        },
    )
    rows = _scan_df_to_rows(edited)

    problems = [(n, r) for n, r in enumerate(rows, start=1) if not item_is_consistent(r["qty"], r["unit_price"], r["line_total"])]
    if problems:
        lines_md = "\n".join(
            f"- Row {n} **{html.escape(r['item_name'])}**: {r['qty']:g} × ₹{r['unit_price']:,.2f} "
            f"= ₹{r['qty'] * r['unit_price']:,.2f}, but the amount says ₹{r['line_total']:,.2f}"
            for n, r in problems[:12]
        )
        st.warning(
            f"**{len(problems)} row(s) don't add up (Qty × Rate ≠ Amount).** Compare with your bill and correct "
            f"Qty, Rate or Amount in the table:\n\n{lines_md}",
            icon=":material/rule:",
        )
        if st.button("Set Amount = Qty × Rate for these rows", key=f"fixrows_{scan_key}_{ver}"):
            fixed_rows = []
            bad_idx = {n for n, _ in problems}
            for n, r in enumerate(rows, start=1):
                r2 = dict(r)
                if n in bad_idx and r["qty"] > 0 and r["unit_price"] > 0:
                    r2["line_total"] = round(r["qty"] * r["unit_price"], 2)
                    r2["_fixed"] = True
                fixed_rows.append(r2)
            st.session_state[base_key] = _rows_to_df(fixed_rows)
            st.session_state[ver_key] = ver + 1
            st.rerun()

    live = ParsedBill(
        merchant_name=merchant.strip() or "Unknown Merchant", bill_date=bill_dt.isoformat(),
        subtotal=round(sum(r["line_total"] for r in rows), 2), tax_amount=float(tax),
        discount_amount=float(disc), round_off=float(rnd), total_amount=float(total),
        items=[BillItem(r["item_name"], r["qty"], r["unit_price"], r["line_total"]) for r in rows],
        total_detected=bool(parsed.total_detected or abs(float(total) - float(parsed.total_amount)) > 0.005),
    )
    live.refresh_totals()
    _reconciliation_badge(live.reconciliation_status, live.reconciliation_note)

    save_mode = st.radio(
        "Log in Expenses as",
        ["Each item as its own expense", "One expense for the whole bill"],
        horizontal=True, key=f"sm_{scan_key}",
    )
    if not parsed.total_detected and abs(float(total) - float(parsed.total_amount)) <= 0.005:
        st.info("The bill's total wasn't readable — enter the **Bill total** from your paper bill above so PocketPulse can verify the items add up.", icon=":material/info:")
    final_total = live.total_amount if live.total_amount > 0 else live.items_sum
    st.caption(
        f"{len(rows)} item(s) • items sum ₹{live.items_sum:,.2f} • bill total ₹{final_total:,.2f} "
        f"• ₹{final_total:,.2f} will be deducted from your wallet."
    )

    if st.button("Save Bill & Add to Expenses", type="primary", use_container_width=True, key=f"save_{scan_key}"):
        if not bill_type:
            st.error("Please enter a name for the custom expense type.")
        elif final_total <= 0:
            st.error("Bill total must be greater than ₹0 — add items or enter the total.")
        else:
            try:
                res = db.add_scanned_bill(
                    profile_id=profile["id"], bill_date=bill_dt.isoformat(), merchant=merchant,
                    group_name=group_name, default_category=bill_type, items=rows,
                    total_amount=final_total, tax_amount=float(tax), discount_amount=float(disc),
                    round_off=float(rnd), filename=filename, raw_text=scan_result.raw_text,
                    ocr_engine=scan_result.engine, time_of_day=_default_time_slot(),
                    payment_mode=pay_mode, split_items=save_mode.startswith("Each"), db_path=db_path,
                )
            except ValueError as exc:
                st.error(str(exc))
                return
            st.session_state["pp_scan_nonce"] = nonce + 1
            st.toast(f"Saved '{res['group']}' — {res['expenses_logged']} expense(s), ₹{res['total']:,.2f}", icon=":material/receipt_long:")
            core.trigger_coin_burst(st.session_state, label=f"Bill saved! {res['expenses_logged']} item(s) • ₹{res['total']:,.0f}")
            st.rerun()


# ==============================================================================
# Page 3: Coupons & Expiry
# ==============================================================================

def render_coupons() -> None:
    bundle = core.load_active_bundle()
    profile = bundle["profile"]
    coupons_df = bundle["coupons_df"]
    db_path = bundle["db_path"]

    st.caption(
        "Never waste a student discount! PocketPulse reminds you **every day starting 3 days before expiry** "
        "(3 days, 2 days, 1 day left, and expiry day)."
    )

    today = date.today()
    if not coupons_df.empty:
        active_c = coupons_df[coupons_df["status"] == "Active"]
        expiring_soon = [
            (row, (date.fromisoformat(str(row["expiry_date"])[:10]) - today).days)
            for _, row in active_c.iterrows()
            if (date.fromisoformat(str(row["expiry_date"])[:10]) - today).days <= 3
        ]
        if expiring_soon:
            has_urgent = any(d <= 0 for _, d in expiring_soon)
            st.markdown(
                core.render_pulse_alert_html(
                    title=f"{len(expiring_soon)} coupon(s) expiring soon!",
                    detail="Daily 3-2-1 countdown is active — use them before they expire.",
                    severity="danger" if has_urgent else "warn",
                    badge="3-2-1 DAY ALERT",
                ),
                unsafe_allow_html=True,
            )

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
        for idx, (_, row) in enumerate(coupons_df.iterrows()):
            exp = date.fromisoformat(str(row["expiry_date"])[:10])
            days_left = (exp - today).days
            status = str(row["status"])
            if status == "Active" and days_left <= 3:
                badge = f"EXPIRED ({abs(days_left)}d ago)" if days_left < 0 else ("EXPIRES TODAY" if days_left == 0 else f"{days_left} day(s) left")
                row_kind = "debit" if days_left <= 0 else "pending"
            else:
                badge, row_kind = status, "credit"
            meta_txt = f"{row['discount_info']} • Expires: {exp.isoformat()}" + (f" • {row['notes']}" if row["notes"] else "")
            with st.container(border=True):
                c1, c2, c3 = st.columns([4.4, 1.3, 1.3], vertical_alignment="center")
                with c1:
                    st.markdown(
                        core.render_ledger_row_html(
                            title=f"{row['code']} — {row['platform']}",
                            meta=meta_txt, amount_str=badge, kind=row_kind, row_idx=idx,
                        ),
                        unsafe_allow_html=True,
                    )
                with c2:
                    if status == "Active" and st.button("Mark Used", key=f"use_c_{row['id']}", use_container_width=True):
                        db.update_coupon_status(int(row["id"]), "Used", db_path)
                        core.trigger_coin_burst(st.session_state, label=f"Used {row['code']}!")
                        st.rerun()
                with c3:
                    if st.button("Delete", key=f"del_c_{row['id']}", use_container_width=True):
                        db.delete_coupon(int(row["id"]), db_path)
                        st.rerun()


# ==============================================================================
# Page 4: Autopay Reminders
# ==============================================================================

def render_autopay_radar() -> None:
    bundle = core.load_active_bundle()
    profile = bundle["profile"]
    autopays_df = bundle["autopays_df"]
    categories = bundle["category_names"]
    db_path = bundle["db_path"]

    st.caption(
        "All active autopays trigger daily reminders starting **3 days before the due date** "
        "(Day 3, Day 2, Day 1, and Due Today)."
    )

    today = date.today()
    active_ap = autopays_df[autopays_df["is_active"]] if not autopays_df.empty else autopays_df
    due_soon_total = 0.0
    due_soon_count = 0
    due_urgent = False
    if not active_ap.empty:
        for _, row in active_ap.iterrows():
            days_left = (date.fromisoformat(str(row["next_due_date"])[:10]) - today).days
            if days_left <= 3:
                due_soon_total += float(row["amount"])
                due_soon_count += 1
                if days_left <= 0:
                    due_urgent = True

    if due_soon_count > 0:
        st.markdown(
            core.render_pulse_alert_html(
                title=f"{due_soon_count} autopay mandate(s) due within 3 days ({core.format_inr(due_soon_total)})",
                detail="Review or cancel trial traps before the debit executes.",
                severity="danger" if due_urgent else "warn",
                badge="AUTOPAY ALERT",
            ),
            unsafe_allow_html=True,
        )

    m1, m2, m3 = st.columns(3)
    m1.metric("Autopay Due (Next 3 Days)", core.format_inr(due_soon_total))
    m2.metric("Due Soon Count", f"{due_soon_count} mandate(s)")
    m3.metric("Active Mandates", f"{len(active_ap)}")

    st.divider()

    with st.expander("Add new autopay mandate", icon=":material/add_alert:"):
        with st.form("add_autopay_form", clear_on_submit=True):
            c1, c2 = st.columns(2)
            with c1:
                ap_name = st.text_input("Service name", placeholder="e.g., Spotify Student")
                ap_amt = st.number_input("Amount (₹)", min_value=1.0, value=99.0, step=10.0)
                ap_cat = st.selectbox("Type of Expense", options=categories)
            with c2:
                ap_freq = st.selectbox("Frequency", options=["Monthly", "Weekly", "Quarterly", "Yearly"])
                ap_due = st.date_input("Next due date", value=today + timedelta(days=3))
                ap_app = st.text_input("Payment app", value="GPay UPI Autopay")
            is_trap = st.checkbox("Free-trial trap (auto-converts to paid!)")
            if st.form_submit_button("Save autopay", type="primary", use_container_width=True):
                if ap_name.strip():
                    db.add_autopay(
                        profile["id"], ap_name, ap_cat, ap_amt, ap_freq,
                        ap_due.isoformat(), ap_app, is_trial_trap=is_trap,
                        reminder_days_before=3, db_path=db_path,
                    )
                    st.toast(f"Added autopay: {ap_name}", icon=":material/check_circle:")
                    st.rerun()

    st.subheader("Scheduled Autopays & Daily Reminders")
    if autopays_df.empty:
        st.info("No autopay mandates tracked yet.")
    else:
        for idx, (_, row) in enumerate(autopays_df.iterrows()):
            due = date.fromisoformat(str(row["next_due_date"])[:10])
            days_left = (due - today).days
            is_active = bool(row["is_active"])
            status_tag = "Due TODAY" if days_left == 0 else (f"Overdue {abs(days_left)}d" if days_left < 0 else f"In {days_left}d")
            rem_note = " • Daily reminder active" if (is_active and days_left <= 3) else ("" if is_active else " • Paused")
            trap_note = " • Trial trap" if bool(row.get("is_trial_trap", False)) else ""
            row_kind = "debit" if (is_active and days_left <= 0) else ("pending" if (is_active and days_left <= 3) else "credit")
            with st.container(border=True):
                c1, c2, c3 = st.columns([4.6, 1.2, 1.1], vertical_alignment="center")
                with c1:
                    st.markdown(
                        core.render_ledger_row_html(
                            title=f"{row['name']} ({row['payment_app']})",
                            meta=f"{row['category']} • {row['frequency']} • Next due: {due.isoformat()} ({status_tag}){rem_note}{trap_note}",
                            amount_str=core.format_inr(float(row["amount"])),
                            kind=row_kind, row_idx=idx,
                        ),
                        unsafe_allow_html=True,
                    )
                with c2:
                    if st.button("Mark Paid", key=f"pay_{row['id']}", use_container_width=True):
                        db.mark_autopay_paid(int(row["id"]), db_path)
                        st.toast(f"Marked {row['name']} as paid!", icon=":material/check_circle:")
                        core.trigger_coin_burst(st.session_state, label=f"Paid {row['name']} • {core.format_inr(float(row['amount']))}")
                        st.rerun()
                with c3:
                    if st.button("Delete", key=f"del_ap_{row['id']}", use_container_width=True):
                        db.delete_autopay(int(row["id"]), db_path)
                        st.rerun()


# ==============================================================================
# Page 5: Monthly Report (Branded PDF Download + Modern Donut Chart)
# ==============================================================================

def render_monthly_report() -> None:
    bundle = core.load_active_bundle()
    profile = bundle["profile"]
    expenses_df = bundle["expenses_df"]
    category_colors = bundle["category_colors"]

    if expenses_df.empty:
        st.info("No expenses found yet to generate a monthly report.")
        return

    df = expenses_df.copy()
    df["month"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m")
    months = sorted(df["month"].unique(), reverse=True)

    selected_month = st.selectbox("Select Month", options=months, index=0, format_func=_format_month_label)
    month_df = df[df["month"] == selected_month].sort_values("date", ascending=True).copy()
    total_expense = float(month_df["amount"].sum())
    budget = float(profile.get("monthly_budget", 0.0))
    budget_used_pct = (total_expense / budget * 100.0) if budget > 0 else 0.0

    sector_totals = (
        month_df.groupby("category", as_index=False)["amount"]
        .sum()
        .sort_values("amount", ascending=False)
        .reset_index(drop=True)
    )
    top_sector = str(sector_totals.iloc[0]["category"]) if not sector_totals.empty else "—"

    k1, k2, k3, k4 = st.columns(4)
    k1.metric(f"Total Expenses ({selected_month})", core.format_inr(total_expense))
    k2.metric("Monthly Budget Used", f"{budget_used_pct:.1f}%")
    k3.metric("Transactions", f"{len(month_df)}")
    k4.metric("Top Expense Type", top_sector)

    alert_limit = float(profile.get("min_budget") or 0.0)
    if alert_limit > 0:
        if total_expense >= alert_limit:
            over_amt = total_expense - alert_limit
            extra_txt = f" (over by {core.format_inr(over_amt)})" if over_amt > 0.5 else " (limit reached)"
            st.markdown(
                core.render_pulse_alert_html(
                    title="Monthly Spending Alert Limit Reached",
                    detail=f"Spent {core.format_inr(total_expense)} vs alert limit {core.format_inr(alert_limit)}{extra_txt}.",
                    severity="danger", badge="BUDGET ALERT",
                ),
                unsafe_allow_html=True,
            )
        else:
            st.caption(f"Spending alert limit: **{core.format_inr(alert_limit)}** ({core.format_inr(alert_limit - total_expense)} below alert).")

    st.divider()

    col_table, col_pie = st.columns([1.25, 1], gap="medium")

    with col_table:
        with st.container(border=True):
            st.markdown("<div class='pp-section-title'>Expenses List</div><div class='pp-section-sub'>Itemized entries for the selected month</div>", unsafe_allow_html=True)
            display_df = month_df[["date", "time_of_day", "title", "category", "payment_mode", "amount"]].copy()
            display_df.columns = ["Date", "Time", "Expense", "Type / Sector", "Mode", "Amount (₹)"]

            total_row = pd.DataFrame([{"Date": "", "Time": "", "Expense": "TOTAL", "Type / Sector": "", "Mode": "", "Amount (₹)": round(total_expense, 2)}])
            report_df = pd.concat([display_df, total_row], ignore_index=True)
            st.dataframe(
                report_df, use_container_width=True, hide_index=True,
                column_config={"Amount (₹)": st.column_config.NumberColumn(format="₹%.2f")},
            )

            pdf_bytes = core.build_monthly_report_pdf(
                profile=profile, month_df=month_df, selected_month=selected_month, category_colors=category_colors,
            )
            st.download_button(
                "Download Monthly Report (PDF)", data=pdf_bytes,
                file_name=f"pocketpulse_report_{selected_month}.pdf", mime="application/pdf",
                type="primary", use_container_width=True,
            )
            csv_data = report_df.to_csv(index=False).encode("utf-8")
            st.download_button(
                "Export Raw Data (CSV)", data=csv_data,
                file_name=f"pocketpulse_report_{selected_month}.csv", mime="text/csv",
                use_container_width=True,
            )

    with col_pie:
        with st.container(border=True):
            st.markdown("<div class='pp-section-title'>Expenses by Sector</div><div class='pp-section-sub'>Category distribution donut chart</div>", unsafe_allow_html=True)
            sector_view = sector_totals.copy()
            sector_view.columns = ["Sector", "Amount"]
            sector_view["Share (%)"] = (sector_view["Amount"] / total_expense * 100.0).round(1) if total_expense > 0 else 0.0
            sector_view["Amount Display"] = sector_view["Amount"].apply(lambda v: f"₹{v:,.0f}")
            sector_view["Share Display"] = sector_view["Share (%)"].apply(lambda v: f"{v:.1f}%")

            _render_donut_chart(sector_view, total_expense, category_colors, height=340, center_label="Month Total")

            summary_view = sector_view[["Sector", "Amount Display", "Share Display"]].copy()
            summary_view.columns = ["Expense Type", "Spent", "Share"]
            st.dataframe(summary_view, use_container_width=True, hide_index=True)


# ==============================================================================
# Page 6: Runway Predictor (Smooth Gradient Area + Line Chart)
# ==============================================================================

def render_predictor_lab() -> None:
    bundle = core.load_active_bundle()
    profile = bundle["profile"]
    burn = bundle["burn"]
    autopays_df = bundle["autopays_df"]
    expenses_df = bundle["expenses_df"]
    dna = bundle["dna"]
    owed_to_me = float(bundle.get("owed_to_me", 0.0))
    next_allowance = date.fromisoformat(profile["next_allowance_date"])

    base_forecast = core.simulate_runway(
        current_balance=float(profile["current_balance"]),
        burn=burn,
        autopays_df=autopays_df,
        next_allowance_date=next_allowance,
    )

    st.subheader("💡 Ways to save money")
    st.caption("Tap a card to test it. Your changes are combined and the chart updates live.")

    opportunities = core.build_savings_opportunities(
        profile=profile,
        burn=burn,
        forecast=base_forecast,
        autopays_df=autopays_df,
        expenses_df=expenses_df,
        owed_to_me=owed_to_me,
        next_allowance_date=next_allowance,
    )

    applied_keys: set[str] = set()
    if opportunities:
        cards_cols = st.columns(len(opportunities))
        for col, opp in zip(cards_cols, opportunities):
            state_key = f"predictor_applied_{opp['key']}"
            with col:
                with st.container(border=True):
                    st.markdown(f"**{opp['icon']} {opp['title']}**")
                    st.caption(opp["detail"])
                    st.markdown(
                        f"<span class='pp-pill' style='color:var(--pp-accent);'>"
                        f"+{opp['extra_days']} day(s)</span>",
                        unsafe_allow_html=True,
                    )
                    is_on = st.toggle(
                        "Applied" if st.session_state.get(state_key) else "Apply",
                        value=bool(st.session_state.get(state_key, False)),
                        key=state_key,
                    )
                    if is_on:
                        applied_keys.add(opp["key"])
    else:
        st.info("No specific savings opportunities detected yet — add some expenses and autopays first.")

    applied_opps = [o for o in opportunities if o["key"] in applied_keys]

    with st.expander("Fine-tune manually (optional)", icon=":material/tune:"):
        c1, c2 = st.columns(2)
        with c1:
            daily_cut = st.slider("Cut extra daily variable spend by (₹/day)", 0, 300, 0, 10)
        with c2:
            extra_cash = st.slider("Add extra cash / savings (₹)", 0, 5000, 0, 100)

    combined_daily_cut = float(daily_cut) + sum(float(o.get("cut_amount", 0.0)) for o in applied_opps)
    combined_extra_cash = float(extra_cash) + sum(
        float(o.get("amount", o.get("save_amount", 0.0)))
        for o in applied_opps
        if o["kind"] in ("collect_udhaar",)
    )
    combined_skip_ids = {int(o["autopay_id"]) for o in applied_opps if o["kind"] == "skip_autopay"}

    sim = core.simulate_runway(
        current_balance=float(profile["current_balance"]),
        burn=burn,
        autopays_df=autopays_df,
        next_allowance_date=next_allowance,
        daily_cut=combined_daily_cut,
        extra_cash=combined_extra_cash,
        skip_autopay_ids=combined_skip_ids,
    )

    if applied_opps:
        total_saved = sum(float(o.get("save_amount", 0.0)) for o in applied_opps)
        extra_days_gained = max(0, sim.smart_runway_days - base_forecast.smart_runway_days)
        comp_l, comp_r = st.columns(2)
        with comp_l:
            with st.container(border=True):
                st.markdown("**If nothing changes**")
                st.markdown(f"<div style='font-size:1.4rem;font-weight:700;'>{base_forecast.smart_runway_days} days</div>", unsafe_allow_html=True)
                if base_forecast.crash_date:
                    st.caption(f"Broke on {base_forecast.crash_date.strftime('%d %b')}")
        with comp_r:
            with st.container(border=True):
                st.markdown("**With your changes**")
                st.markdown(f"<div style='font-size:1.4rem;font-weight:700;color:var(--pp-accent);'>{sim.smart_runway_days} days (+{extra_days_gained})</div>", unsafe_allow_html=True)
                if sim.crash_date:
                    st.caption(f"Lasts until {sim.crash_date.strftime('%d %b')}")
                else:
                    st.caption("Lasts through the full forecast window")
        st.success(
            f"Applying these changes frees up {core.format_inr(total_saved)} and buys you "
            f"**+{extra_days_gained} extra day(s)** of runway, at a safe budget of "
            f"{core.format_inr(sim.safe_daily_cap)}/day until your next pocket money.",
            icon=":material/savings:",
        )

    m1, m2, m3 = st.columns(3)
    m1.metric("Simulated Runway", f"{sim.smart_runway_days} days")
    m2.metric("Safe Daily Cap", core.format_inr(sim.safe_daily_cap))
    m3.metric("Projected at Allowance", core.format_inr(sim.projected_balance_at_allowance))

    with st.container(border=True):
        st.markdown(
            "<div class='pp-section-title'>Projected Balance Curve</div>"
            "<div class='pp-section-sub'>Smart projection (with autopays & weekend trends) vs. naive daily average</div>",
            unsafe_allow_html=True,
        )
        is_dark = st.session_state.get("theme", "dark") == "dark"
        label_col = "#9aa8c7" if is_dark else "#4a5a7c"
        grid_col = "rgba(148,163,184,0.14)" if is_dark else "rgba(30,50,110,0.12)"
        domain_col = "rgba(148,163,184,0.25)" if is_dark else "rgba(30,50,110,0.22)"
        naive_col = "#9aa8c7" if is_dark else "#4a5a7c"

        try:
            import altair as alt

            curve = sim.daily_curve.copy()
            dt_vals = pd.to_datetime(curve["date"])
            smart_vals = [round(float(v), 2) for v in curve["Smart Projected (₹)"]]
            naive_vals = [round(float(v), 2) for v in curve["Naive Avg (₹)"]]
            autopay_vals = (
                curve["Autopay Item"].tolist()
                if "Autopay Item" in curve.columns
                else [""] * len(curve)
            )
            y_max = max(100.0, max(smart_vals + naive_vals, default=0.0) * 1.08)

            records = [
                {
                    "date_iso": d.strftime("%Y-%m-%dT00:00:00"),
                    "date_str": d.strftime("%d %b"),
                    "smart_bal": sv,
                    "naive_bal": nv,
                    "smart_fmt": f"₹{sv:,.0f}",
                    "naive_fmt": f"₹{nv:,.0f}",
                    "autopay_item": str(ap) if ap else "None",
                }
                for d, sv, nv, ap in zip(dt_vals, smart_vals, naive_vals, autopay_vals)
            ]

            base = alt.Chart(alt.Data(values=records)).encode(
                x=alt.X(
                    "date_iso:T",
                    title=None,
                    axis=alt.Axis(
                        format="%d %b",
                        tickCount=6,
                        grid=False,
                        labelColor=label_col,
                        domainColor=domain_col,
                        tickColor="transparent",
                    ),
                )
            )

            area_smart = base.mark_area(
                line={"color": "#22d3ee" if is_dark else "#0891b2", "width": 2.8},
                color=alt.Gradient(
                    gradient="linear",
                    stops=[
                        alt.GradientStop(color="rgba(34, 211, 238, 0.38)" if is_dark else "rgba(8, 145, 178, 0.30)", offset=0),
                        alt.GradientStop(color="rgba(59, 130, 246, 0.02)", offset=1),
                    ],
                    x1=0, x2=0, y1=0, y2=1,
                ),
            ).encode(
                y=alt.Y(
                    "smart_bal:Q",
                    title=None,
                    scale=alt.Scale(domain=[0, y_max]),
                    axis=alt.Axis(
                        format="~s",
                        labelExpr="'₹' + datum.label",
                        grid=True,
                        gridColor=grid_col,
                        gridDash=[3, 3],
                        labelColor=label_col,
                        domain=False,
                        tickColor="transparent",
                    ),
                ),
                tooltip=[
                    alt.Tooltip("date_str:N", title="Date"),
                    alt.Tooltip("smart_fmt:N", title="Smart Projected"),
                    alt.Tooltip("naive_fmt:N", title="Naive Avg"),
                    alt.Tooltip("autopay_item:N", title="Autopay Due"),
                ],
            )

            line_naive = base.mark_line(
                color=naive_col,
                strokeDash=[5, 4],
                strokeWidth=2,
            ).encode(
                y=alt.Y("naive_bal:Q", scale=alt.Scale(domain=[0, y_max])),
                tooltip=[
                    alt.Tooltip("date_str:N", title="Date"),
                    alt.Tooltip("smart_fmt:N", title="Smart Projected"),
                    alt.Tooltip("naive_fmt:N", title="Naive Avg"),
                ],
            )

            chart = (
                alt.layer(area_smart, line_naive)
                .properties(height=340)
                .configure_view(strokeWidth=0)
                .configure(background="transparent")
            )
            _ = chart.to_dict()
            st.altair_chart(chart, use_container_width=True, theme=None)
        except Exception:
            chart_df = sim.daily_curve.set_index("date")[["Smart Projected (₹)", "Naive Avg (₹)"]]
            st.line_chart(chart_df, use_container_width=True)

    st.subheader("Spend DNA Insights")
    sev_map = {
        "error": ("danger", "ACTION NEEDED"),
        "warning": ("warn", "TRIM SPEND"),
        "success": ("ok", "ON TRACK"),
    }
    for tip in dna["tips"]:
        sev, badge = sev_map.get(str(tip.get("severity", "")), ("ok", "INSIGHT"))
        st.markdown(
            core.render_pulse_alert_html(
                title=str(tip["title"]),
                detail=str(tip["detail"]),
                severity=sev,
                badge=badge,
            ),
            unsafe_allow_html=True,
        )


# ==============================================================================
# Page 7: Expenses & Splits (Full Edit/Delete + Custom Expense Types Manager)
# ==============================================================================

def render_ledger_udhaar() -> None:
    bundle = core.load_active_bundle()
    profile = bundle["profile"]
    expenses_df = bundle["expenses_df"]
    categories = bundle["categories"]
    category_names = bundle["category_names"]
    udhaar_df = bundle["udhaar_df"]
    db_path = bundle["db_path"]

    tab_exp, tab_types, tab_splits, tab_groups = st.tabs(
        ["Expense Ledger", "Expense Types", "Social Ledger (IOUs)", "Group Splits (Simplify)"]
    )

    with tab_exp:
        st.caption("Filter your expenses below, then pick **any expense** to edit every detail or delete it with automatic wallet balance sync.")

        if expenses_df.empty:
            st.info("No expenses recorded yet. Head to **Overview** to add your first expense!")
        else:
            all_df = expenses_df.copy()
            all_df["month"] = pd.to_datetime(all_df["date"]).dt.strftime("%Y-%m")
            month_opts = ["All Months"] + sorted(all_df["month"].unique(), reverse=True)
            type_opts = ["All Types"] + category_names
            mode_opts = ["All Modes"] + list(db.PAYMENT_MODES)

            fc1, fc2, fc3, fc4 = st.columns([1.1, 1.2, 1.0, 1.5])
            with fc1:
                f_month = st.selectbox("Month", options=month_opts, index=0, key="led_f_month")
            with fc2:
                f_type = st.selectbox("Type of Expense", options=type_opts, index=0, key="led_f_type")
            with fc3:
                f_mode = st.selectbox("Payment Mode", options=mode_opts, index=0, key="led_f_mode")
            with fc4:
                f_query = st.text_input("Search title or notes", placeholder="e.g., chai, zomato, xerox", key="led_f_search")

            filtered = all_df.copy()
            if f_month != "All Months":
                filtered = filtered[filtered["month"] == f_month]
            if f_type != "All Types":
                filtered = filtered[filtered["category"].str.lower() == f_type.lower()]
            if f_mode != "All Modes":
                filtered = filtered[filtered["payment_mode"] == f_mode]
            if f_query.strip():
                q_low = f_query.strip().lower()
                mask = (
                    filtered["title"].fillna("").str.lower().str.contains(q_low, regex=False)
                    | filtered["notes"].fillna("").str.lower().str.contains(q_low, regex=False)
                    | filtered["category"].fillna("").str.lower().str.contains(q_low, regex=False)
                )
                filtered = filtered[mask]

            f_total = float(filtered["amount"].sum()) if not filtered.empty else 0.0
            f_avg = (f_total / len(filtered)) if not filtered.empty else 0.0
            sm1, sm2, sm3 = st.columns(3)
            sm1.metric("Matching Entries", f"{len(filtered)}")
            sm2.metric("Filtered Total", core.format_inr(f_total))
            sm3.metric("Average / Entry", core.format_inr(f_avg))

            if filtered.empty:
                st.info("No expenses match the selected filters.")
            else:
                view_df = filtered[
                    ["id", "date", "time_of_day", "title", "category", "payment_mode", "is_impulse", "amount", "notes"]
                ].copy()
                view_df.columns = ["ID", "Date", "Time", "Expense", "Type", "Mode", "Impulse", "Amount (₹)", "Notes"]
                st.dataframe(
                    view_df, use_container_width=True, hide_index=True,
                    column_config={"Amount (₹)": st.column_config.NumberColumn(format="₹%.2f")},
                )

                with st.expander("Animated Ledger Preview (latest 8 matching)", expanded=False):
                    for idx, (_, r) in enumerate(filtered.head(8).iterrows()):
                        imp = " • Impulse" if bool(r.get("is_impulse", False)) else ""
                        st.markdown(
                            core.render_ledger_row_html(
                                title=str(r["title"]),
                                meta=f"{str(r['date'])[:10]} • {r['time_of_day']} • {r['category']} • {r['payment_mode']}{imp}",
                                amount_str=f"-₹{float(r['amount']):,.2f}",
                                kind="debit", row_idx=idx,
                            ),
                            unsafe_allow_html=True,
                        )

                st.download_button(
                    "Export Filtered Expenses CSV",
                    data=filtered.drop(columns=["month"]).to_csv(index=False).encode("utf-8"),
                    file_name="pocketpulse_expenses.csv", mime="text/csv",
                )

                st.divider()
                st.subheader("Edit or Delete Any Expense")
                row_map = {int(r["id"]): r for _, r in filtered.iterrows()}
                option_ids = list(row_map.keys())
                selected_exp_id = st.selectbox(
                    "Choose an expense to modify",
                    options=option_ids,
                    format_func=lambda eid: (
                        f"#{eid}  |  {str(row_map[eid]['date'])[:10]}  |  "
                        f"{row_map[eid]['title']}  |  {row_map[eid]['category']}  |  "
                        f"₹{float(row_map[eid]['amount']):,.2f}"
                    ),
                    key="led_selected_exp_id",
                )
                with st.container(border=True):
                    _render_expense_edit_form(
                        row_map[selected_exp_id], category_names, db_path,
                        key_prefix=f"led_exp_{selected_exp_id}",
                    )

    with tab_types:
        st.caption("Create, rename, recolor, or safely delete **Types of Expense**. Changes automatically apply across Overview, Bill Scanner, Autopay, Ledger, and Monthly PDF Reports.")

        with st.container(border=True):
            st.markdown("**Create New Expense Type**")
            with st.form("mgr_add_cat_form", clear_on_submit=True):
                cc1, cc2, cc3 = st.columns([2.6, 0.9, 1.2])
                with cc1:
                    new_t_name = st.text_input("Type name", placeholder="e.g., Gym & Protein, Laundry, Freelance Tools, Family Gifts", label_visibility="collapsed")
                with cc2:
                    new_t_color = st.color_picker("Color", value=PIE_COLORS[len(categories) % len(PIE_COLORS)], label_visibility="collapsed")
                with cc3:
                    add_t_sub = st.form_submit_button("Add Type", type="primary", use_container_width=True)
                if add_t_sub:
                    try:
                        _, created = db.add_category(profile["id"], new_t_name, new_t_color, db_path=db_path)
                        st.toast(f"Created expense type: {created}", icon=":material/label:")
                        st.rerun()
                    except ValueError as exc:
                        st.error(str(exc))

        st.subheader(f"Active Expense Types ({len(categories)})")
        for cat in categories:
            cat_id = int(cat["id"])
            c_name = str(cat["name"])
            c_color = _safe_color(str(cat["color"]))
            tag = "Default" if cat["is_default"] else "Custom"
            exp_cnt = int(cat["expense_count"])
            tot_amt = float(cat["total_spent"])
            other_links = int(cat["autopay_count"]) + int(cat["bill_count"])

            with st.container(border=True):
                top_l, top_r = st.columns([3.5, 1.5])
                with top_l:
                    st.markdown(
                        core._clean_html(
                            f'<span style="display:inline-block;width:13px;height:13px;border-radius:3px;'
                            f'background:{c_color};margin-right:8px;vertical-align:middle;"></span>'
                            f'<strong>{html.escape(c_name)}</strong>'
                            f'<span class="pp-pill">{tag}</span>'
                        ),
                        unsafe_allow_html=True,
                    )
                    st.caption(
                        f"{exp_cnt} expense(s) • Total: {core.format_inr(tot_amt)}"
                        + (f" • {other_links} linked autopay/bill record(s)" if other_links else "")
                    )
                with top_r:
                    st.markdown(f"<div style='text-align:right;font-weight:600;padding-top:4px;'>{core.format_inr(tot_amt)}</div>", unsafe_allow_html=True)

                e_col, d_col = st.columns(2)
                with e_col:
                    with st.expander("Rename / Change Color"):
                        with st.form(f"ren_cat_{cat_id}"):
                            r_name = st.text_input("New name", value=c_name, key=f"ren_n_{cat_id}")
                            r_color = st.color_picker("Badge & chart color", value=c_color, key=f"ren_c_{cat_id}")
                            if st.form_submit_button("Save Type", use_container_width=True):
                                try:
                                    moved = db.rename_category(profile["id"], c_name, r_name, r_color, db_path=db_path)
                                    st.toast(f"Updated '{r_name.strip()}' ({moved} expense(s) updated)", icon=":material/check_circle:")
                                    st.rerun()
                                except ValueError as exc:
                                    st.error(str(exc))

                with d_col:
                    with st.expander("Delete & Reassign"):
                        targets = [n for n in category_names if n.lower() != c_name.lower()]
                        if not targets:
                            st.info("You must keep at least one expense type.")
                        else:
                            with st.form(f"del_cat_{cat_id}"):
                                st.caption(f"Any existing records under **{html.escape(c_name)}** will be safely moved to the chosen replacement.")
                                target = st.selectbox("Reassign records to", options=targets, key=f"del_t_{cat_id}")
                                if st.form_submit_button("Delete Type", type="primary", use_container_width=True):
                                    try:
                                        moved = db.delete_category(profile["id"], c_name, target, db_path=db_path)
                                        st.toast(f"Deleted '{c_name}' • Moved {moved} expense(s) to '{target}'", icon=":material/delete:")
                                        st.rerun()
                                    except ValueError as exc:
                                        st.error(str(exc))

    with tab_splits:
        social_splits.render_social_ledger_tab(profile, udhaar_df, db_path)

    with tab_groups:
        social_splits.render_group_splits_tab(profile, db_path)

# Verified: Altair theme=None & axis labelExpr applied.
