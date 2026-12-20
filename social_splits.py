"""PocketPulse — Social Ledger ("I'll Pay You Back Later") & Group Itemized Splits."""

from __future__ import annotations

import html
from datetime import date, timedelta
from typing import Any

import pandas as pd
import streamlit as st

import core
import db


def _inject_social_styles() -> None:
    """Scoped emerald-accent styles for Social Ledger & Group Splits (light/dark aware)."""
    css = """<style>
.pp-sl-row-wrap .pp-ledger-row {
    background: transparent;
    border-top: none;
    border-right: none;
    border-bottom: none;
    border-radius: 10px;
    padding: 0.42rem 0.65rem 0.42rem 0.85rem;
    margin-bottom: 0.35rem;
}
.pp-sl-row-wrap .pp-ledger-row:hover {
    background: rgba(16, 185, 129, 0.06);
    transform: translateX(2px);
}
.pp-sl-header-flex {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 10px;
    margin-bottom: 0.65rem;
}
.pp-sl-badges {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 6px;
    margin: 0.25rem 0 0.65rem 0;
}
.pp-sl-pill {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 2px 10px;
    border-radius: 999px;
    font-size: 0.71rem;
    font-weight: 600;
    letter-spacing: 0.2px;
    background: var(--pp-bg-elev);
    border: 1px solid var(--pp-border);
    color: var(--pp-muted);
    white-space: nowrap;
}
.pp-sl-pill-emerald {
    background: rgba(16, 185, 129, 0.12);
    border-color: rgba(16, 185, 129, 0.34);
    color: var(--pp-accent);
}
.pp-sl-pill-warn {
    background: rgba(245, 158, 11, 0.12);
    border-color: rgba(245, 158, 11, 0.34);
    color: var(--pp-warn-text);
}
.pp-sl-pill-danger {
    background: rgba(244, 63, 94, 0.12);
    border-color: rgba(244, 63, 94, 0.34);
    color: var(--pp-bad-text);
}
.pp-sl-prog-wrap {
    margin: 0.35rem 0 0.75rem 0;
}
.pp-sl-prog-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 0.76rem;
    color: var(--pp-muted);
    margin-bottom: 5px;
}
.pp-sl-prog-head strong {
    color: var(--pp-accent);
    font-variant-numeric: tabular-nums;
}
.pp-sl-prog-track {
    width: 100%;
    height: 7px;
    border-radius: 999px;
    background: rgba(148, 163, 184, 0.16);
    overflow: hidden;
}
.pp-sl-prog-fill {
    height: 100%;
    border-radius: 999px;
    background: linear-gradient(90deg, #3b82f6, #22d3ee, #34d399);
    transition: width 0.35s ease;
}
.pp-sl-ev-row {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 12px;
    padding: 0.55rem 0.75rem;
    margin-bottom: 0.4rem;
    border-radius: 12px;
    background: var(--pp-bg-elev);
    border: 1px solid var(--pp-border);
    border-left: 3px solid #10b981;
}
.pp-sl-ev-row.is-favor {
    border-left-color: #34d399;
}
.pp-sl-ev-main {
    min-width: 0;
    flex: 1;
}
.pp-sl-ev-title {
    font-size: 0.82rem;
    font-weight: 600;
    color: var(--pp-text);
}
.pp-sl-ev-meta {
    font-size: 0.74rem;
    color: var(--pp-muted);
    margin-top: 2px;
    overflow-wrap: anywhere;
}
.pp-sl-ev-amt {
    font-size: 0.84rem;
    font-weight: 700;
    color: var(--pp-accent);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
}
.pp-sl-stat-strip {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(135px, 1fr));
    gap: 10px;
    margin: 0.35rem 0 0.25rem 0;
}
.pp-sl-stat-chip {
    background: var(--pp-bg-elev);
    border: 1px solid var(--pp-border);
    border-radius: 13px;
    padding: 0.6rem 0.85rem;
}
.pp-sl-stat-lbl {
    font-size: 0.68rem;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.45px;
    color: var(--pp-muted);
}
.pp-sl-stat-val {
    font-size: 1.05rem;
    font-weight: 700;
    color: var(--pp-text);
    font-variant-numeric: tabular-nums;
    margin-top: 2px;
}
.pp-sl-stat-val.is-emerald {
    color: var(--pp-accent);
}
</style>"""
    st.markdown(core._clean_html(css), unsafe_allow_html=True)


def _render_emerald_progress(left_label: str, right_label: str, fraction: float) -> None:
    """Crisp rounded emerald progress bar matching matte dark-mode cards."""
    pct = max(0.0, min(100.0, fraction * 100.0))
    markup = (
        f'<div class="pp-sl-prog-wrap">'
        f'<div class="pp-sl-prog-head">'
        f'<span>{html.escape(left_label)}</span>'
        f'<strong>{html.escape(right_label)}</strong>'
        f'</div>'
        f'<div class="pp-sl-prog-track">'
        f'<div class="pp-sl-prog-fill" style="width:{pct:.1f}%;"></div>'
        f'</div>'
        f'</div>'
    )
    st.markdown(core._clean_html(markup), unsafe_allow_html=True)


def _render_group_net_chart(members: list[str], net_map: dict[str, float]) -> None:
    """Rounded-corner net balance bar chart (emerald = gets back, rose = owes)."""
    is_dark = st.session_state.get("theme", "dark") == "dark"
    label_color = "#9aa8c7" if is_dark else "#4a5a7c"
    grid_color = "rgba(148,163,184,0.12)" if is_dark else "rgba(15,23,42,0.09)"
    zero_color = "rgba(148,163,184,0.35)" if is_dark else "rgba(15,23,42,0.28)"

    chart_rows = []
    for m in members:
        val = round(float(net_map.get(m, 0.0)), 2)
        if val > 0.01:
            status = "Gets back"
        elif val < -0.01:
            status = "Owes"
        else:
            status = "Settled"
        chart_rows.append(
            {
                "Member": m,
                "Net": val,
                "Status": status,
                "Net Display": f"{'+' if val >= 0 else '-'}₹{abs(val):,.2f}",
            }
        )

    try:
        import altair as alt

        chart_df = pd.DataFrame(chart_rows)
        bars = (
            alt.Chart(chart_df)
            .mark_bar(cornerRadius=6)
            .encode(
                x=alt.X(
                    "Member:N",
                    sort=None,
                    title=None,
                    axis=alt.Axis(
                        labelAngle=0,
                        labelColor=label_color,
                        domainColor=zero_color,
                        tickColor="transparent",
                        labelFontWeight="bold",
                    ),
                ),
                y=alt.Y(
                    "Net:Q",
                    title=None,
                    axis=alt.Axis(
                        format="~s",
                        labelExpr="datum.value < 0 ? '-₹' + format(abs(datum.value), '~s') : '₹' + format(abs(datum.value), '~s')",
                        grid=True,
                        gridColor=grid_color,
                        gridDash=[3, 3],
                        labelColor=label_color,
                        domain=False,
                        tickColor="transparent",
                    ),
                ),
                color=alt.Color(
                    "Status:N",
                    scale=alt.Scale(
                        domain=["Gets back", "Settled", "Owes"],
                        range=["#10b981", "#64748b", "#f43f5e"],
                    ),
                    legend=None,
                ),
                tooltip=[
                    alt.Tooltip("Member:N", title="Member"),
                    alt.Tooltip("Net Display:N", title="Net Balance"),
                    alt.Tooltip("Status:N", title="Status"),
                ],
            )
        )
        zero_rule = (
            alt.Chart(pd.DataFrame({"y": [0]}))
            .mark_rule(color=zero_color, strokeWidth=1.2)
            .encode(y="y:Q")
        )
        chart = (
            alt.layer(bars, zero_rule)
            .properties(height=230)
            .configure_view(strokeWidth=0)
            .configure(background="transparent")
        )
        _ = chart.to_dict()
        st.altair_chart(chart, use_container_width=True, theme=None)
    except Exception:
        max_abs = max((abs(r["Net"]) for r in chart_rows), default=1.0) or 1.0
        rows_html = []
        for r in chart_rows:
            pct = min(100.0, abs(r["Net"]) / max_abs * 100.0)
            bar_color = "#10b981" if r["Net"] > 0.01 else ("#f43f5e" if r["Net"] < -0.01 else "#64748b")
            rows_html.append(
                f'<div style="display:flex;align-items:center;gap:10px;margin:8px 0;">'
                f'<div style="width:92px;font-size:0.84rem;font-weight:600;color:var(--pp-text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">{html.escape(r["Member"])}</div>'
                f'<div style="flex:1;height:10px;background:rgba(148,163,184,0.14);border-radius:999px;overflow:hidden;">'
                f'<div style="width:{pct:.1f}%;height:100%;background:{bar_color};border-radius:999px;"></div></div>'
                f'<div style="width:96px;text-align:right;font-size:0.82rem;font-weight:700;font-variant-numeric:tabular-nums;color:{bar_color};">{html.escape(r["Net Display"])}</div>'
                f'</div>'
            )
        st.markdown(core._clean_html("".join(rows_html)), unsafe_allow_html=True)


def render_social_ledger_tab(profile: dict[str, Any], udhaar_df: pd.DataFrame, db_path: str) -> None:
    """Lightweight Social Ledger with partial repayments, non-cash favor offsets & polite reminders."""
    _inject_social_styles()
    db.ensure_extended_schema(db_path)
    profile_id = int(profile["id"])
    sender_name = str(profile.get("name", "")).split("(")[0].strip()

    st.caption(
        "Track informal IOUs without the awkwardness — log **partial repayments**, "
        "clear balances with **non-cash favors** (e.g., *'you paid for movie tickets'*), "
        "and send **polite, customizable WhatsApp or Email reminders**."
    )

    paid_map = db.get_udhaar_paid_map(profile_id, db_path)
    today_u = date.today()

    # Compute net remaining totals & summary counts
    pending_to_receive = 0.0
    pending_i_owe = 0.0
    due_soon_count = 0
    urgent_split = False
    pending_count = 0
    settled_count = 0
    total_original_amt = 0.0
    total_cleared_amt = 0.0

    if not udhaar_df.empty:
        for _, r in udhaar_df.iterrows():
            uid = int(r["id"])
            orig = float(r["amount"])
            total_original_amt += orig
            if str(r["status"]) != "Pending":
                settled_count += 1
                total_cleared_amt += orig
                continue
            pending_count += 1
            paid_so_far = float(paid_map.get(uid, 0.0))
            total_cleared_amt += min(orig, paid_so_far)
            rem = max(0.0, round(orig - paid_so_far, 2))
            if r["direction"] == "owed_to_me":
                pending_to_receive += rem
            else:
                pending_i_owe += rem
            d_left = (date.fromisoformat(str(r["due_date"])[:10]) - today_u).days
            if d_left <= 3:
                due_soon_count += 1
                if d_left <= 0:
                    urgent_split = True

    k1, k2, k3 = st.columns(3)
    k1.metric("Remaining Owed to You", f"₹{pending_to_receive:,.2f}")
    k2.metric("Remaining You Owe", f"₹{pending_i_owe:,.2f}")
    net = pending_to_receive - pending_i_owe
    k3.metric("Net Social Balance", f"{'+' if net >= 0 else '-'}₹{abs(net):,.2f}")

    if not udhaar_df.empty and total_original_amt > 0:
        with st.container(border=True):
            st.markdown(
                core._clean_html(
                    f'<div class="pp-sl-header-flex">'
                    f'<div>'
                    f'<div class="pp-section-title">Settlement Progress</div>'
                    f'<div class="pp-section-sub" style="margin-bottom:0;">Cleared across all recorded IOUs & partial payments</div>'
                    f'</div>'
                    f'<div class="pp-sl-badges" style="margin:0;">'
                    f'<span class="pp-sl-pill pp-sl-pill-emerald">{settled_count} Settled</span>'
                    f'<span class="pp-sl-pill">{pending_count} Pending</span>'
                    f'</div>'
                    f'</div>'
                ),
                unsafe_allow_html=True,
            )
            cleared_frac = min(1.0, total_cleared_amt / total_original_amt)
            _render_emerald_progress(
                f"₹{total_cleared_amt:,.2f} cleared of ₹{total_original_amt:,.2f}",
                f"{cleared_frac * 100:.0f}%",
                cleared_frac,
            )

    if due_soon_count > 0:
        st.markdown(
            core.render_pulse_alert_html(
                title=f"{due_soon_count} friend split(s) due within 3 days",
                detail="Daily reminders stay active until each pending balance is cleared.",
                severity="danger" if urgent_split else "warn",
                badge="SPLIT REMINDER",
            ),
            unsafe_allow_html=True,
        )

    # Add new IOU / split
    with st.expander("Add Friend Split / IOU", icon=":material/group_add:"):
        with st.form("add_udhaar_v2_form", clear_on_submit=True):
            c1, c2 = st.columns(2)
            with c1:
                person = st.text_input("Person name *", placeholder="e.g., Rohan, Sister, Colleague")
                desc = st.text_input("What was it for?", placeholder="e.g., Coffee & sandwich, Uber ride")
                phone = st.text_input("WhatsApp phone (optional)", placeholder="e.g., 9876543210")
            with c2:
                amt = st.number_input("Amount (₹) *", min_value=1.0, value=150.0, step=10.0)
                direction = st.selectbox(
                    "Direction",
                    options=["owed_to_me", "i_owe"],
                    format_func=lambda x: "They owe me" if x == "owed_to_me" else "I owe them",
                )
                email = st.text_input("Email (optional)", placeholder="e.g., friend@example.com")
            due = st.date_input("Target settle date", value=today_u + timedelta(days=3))
            if st.form_submit_button("Add to Social Ledger", type="primary", use_container_width=True):
                if not person.strip():
                    st.error("Please enter the person's name.")
                else:
                    db.add_udhaar_v2(
                        profile_id, person, desc or "Shared expense", amt,
                        direction, due.isoformat(), phone=phone, email=email, db_path=db_path
                    )
                    st.toast(f"Added ₹{amt:,.0f} with {person.strip()}!", icon=":material/check_circle:")
                    st.rerun()

    if udhaar_df.empty:
        st.info("No informal splits recorded yet. Add one above!")
        return

    hdr_l, hdr_r = st.columns([3.4, 1.3], vertical_alignment="center")
    with hdr_l:
        st.markdown(
            "<div class='pp-section-title' style='margin-top:0.35rem;'>Friend Ledger</div>"
            "<div class='pp-section-sub' style='margin-bottom:0.2rem;'>Manage partial repayments, favor offsets & gentle nudges</div>",
            unsafe_allow_html=True,
        )
    with hdr_r:
        show_settled = st.toggle("Show settled items", value=True, key="pp_sl_show_settled")

    for idx, (_, row) in enumerate(udhaar_df.iterrows()):
        status_str = str(row["status"])
        if not show_settled and status_str == "Settled":
            continue

        uid = int(row["id"])
        is_owed = row["direction"] == "owed_to_me"
        direction_lbl = "Owes you" if is_owed else "You owe"
        orig_amt = float(row["amount"])
        paid_so_far = float(paid_map.get(uid, 0.0))
        rem_amt = max(0.0, round(orig_amt - paid_so_far, 2))
        due_d = date.fromisoformat(str(row["due_date"])[:10])
        days_left = (due_d - today_u).days
        sign = "+" if is_owed else "-"
        phone_val = str(row.get("phone", "") or "")
        email_val = str(row.get("email", "") or "")
        last_rem = str(row.get("last_reminded_at", "") or "")

        if status_str == "Pending":
            if days_left < 0:
                due_tag = f"Overdue {abs(days_left)}d"
                row_kind = "debit"
                due_pill_cls = "pp-sl-pill-danger"
            elif days_left == 0:
                due_tag = "Due TODAY"
                row_kind = "debit"
                due_pill_cls = "pp-sl-pill-danger"
            elif days_left <= 3:
                due_tag = f"{days_left}d left"
                row_kind = "pending"
                due_pill_cls = "pp-sl-pill-warn"
            else:
                due_tag = f"In {days_left}d"
                row_kind = "credit" if is_owed else "debit"
                due_pill_cls = "pp-sl-pill-emerald" if is_owed else "pp-sl-pill"
        else:
            due_tag = "Settled"
            row_kind = "credit"
            due_pill_cls = "pp-sl-pill-emerald"

        partial_note = f" • Paid ₹{paid_so_far:,.2f} of ₹{orig_amt:,.2f}" if paid_so_far > 0 else ""
        rem_display = rem_amt if status_str == "Pending" else orig_amt

        pills = [f'<span class="pp-sl-pill {due_pill_cls}">{html.escape(due_tag)}</span>']
        if status_str == "Pending" and paid_so_far > 0:
            pills.append('<span class="pp-sl-pill pp-sl-pill-emerald">Partial Paid</span>')
        if phone_val:
            pills.append('<span class="pp-sl-pill">WhatsApp Ready</span>')
        if email_val:
            pills.append('<span class="pp-sl-pill">Email Ready</span>')
        if last_rem:
            pills.append(f'<span class="pp-sl-pill">Reminded {html.escape(last_rem)}</span>')

        with st.container(border=True):
            row_html = core.render_ledger_row_html(
                title=f"{row['person_name']} — {direction_lbl}",
                meta=f"{row['description']} • Due: {due_d.isoformat()} ({due_tag}){partial_note} • {status_str}",
                amount_str=f"{sign}₹{rem_display:,.2f}" + (" left" if (status_str == "Pending" and paid_so_far > 0) else ""),
                kind=row_kind,
                row_idx=idx,
            )
            st.markdown(
                core._clean_html(
                    f'<div class="pp-sl-row-wrap">{row_html}</div>'
                    f'<div class="pp-sl-badges">{"".join(pills)}</div>'
                ),
                unsafe_allow_html=True,
            )

            if status_str == "Pending" and orig_amt > 0 and paid_so_far > 0:
                frac = min(1.0, paid_so_far / orig_amt)
                _render_emerald_progress(
                    f"Repaid ₹{paid_so_far:,.2f} • ₹{rem_amt:,.2f} remaining",
                    f"{frac * 100:.0f}%",
                    frac,
                )

            # Action popovers
            if status_str == "Pending":
                ac1, ac2, ac3 = st.columns(3)
                with ac1:
                    with st.popover("Log Partial / Offset", icon=":material/payments:", use_container_width=True):
                        ev_type = st.radio(
                            "Type",
                            ["repayment", "favor_offset"],
                            format_func=lambda x: "Cash / UPI Repayment" if x == "repayment" else "Non-cash Favor Offset",
                            key=f"sl_evt_{uid}",
                        )
                        ev_amt = st.number_input(
                            "Amount (₹)",
                            min_value=0.01,
                            max_value=max(0.01, rem_amt),
                            value=max(0.01, rem_amt),
                            step=10.0,
                            key=f"sl_eva_{uid}",
                        )
                        default_note = (
                            "Paid back via UPI"
                            if ev_type == "repayment"
                            else "e.g., You paid for movie tickets, we're even!"
                        )
                        ev_note = st.text_input("Note", placeholder=default_note, key=f"sl_evn_{uid}")
                        adj_bal = st.checkbox(
                            "Adjust wallet balance (for cash/UPI)",
                            value=True,
                            disabled=(ev_type == "favor_offset"),
                            key=f"sl_evb_{uid}",
                        )
                        if st.button("Save Entry", type="primary", key=f"sl_evs_{uid}", use_container_width=True):
                            res = db.record_udhaar_event(
                                uid, ev_type, ev_amt, note=ev_note,
                                adjust_balance=(adj_bal and ev_type == "repayment"),
                                db_path=db_path,
                            )
                            st.toast(
                                f"Logged {ev_type.replace('_', ' ')} ₹{res['applied']:,.2f} • {res['status']}",
                                icon=":material/check_circle:",
                            )
                            if res["status"] == "Settled":
                                core.trigger_coin_burst(st.session_state, label=f"Settled with {row['person_name']}!")
                            st.rerun()

                with ac2:
                    with st.popover("Polite Reminder", icon=":material/send:", use_container_width=True):
                        st.markdown("**Customize & Send Reminder**")
                        tone = st.selectbox(
                            "Tone",
                            ["Casual & Friendly", "Short & Sweet", "Professional"],
                            key=f"sl_tone_{uid}",
                        )
                        draft_msg = core.build_polite_reminder_message(
                            person_name=str(row["person_name"]),
                            amount=rem_amt,
                            description=str(row["description"]),
                            direction=str(row["direction"]),
                            tone=tone,
                            sender_name=sender_name,
                        )
                        custom_msg = st.text_area("Message", value=draft_msg, height=95, key=f"sl_msg_{uid}")
                        c_ph, c_em = st.columns(2)
                        edit_phone = c_ph.text_input("WhatsApp #", value=phone_val, key=f"sl_ph_{uid}")
                        edit_email = c_em.text_input("Email", value=email_val, key=f"sl_em_{uid}")
                        if last_rem:
                            st.caption(f"Last reminded on: {last_rem}")

                        wa_url = core.build_whatsapp_url(edit_phone, custom_msg)
                        mail_url = core.build_mailto_url(
                            edit_email,
                            subject=f"Quick note: {row['description']} (₹{rem_amt:,.2f})",
                            body=custom_msg,
                        )
                        lk1, lk2 = st.columns(2)
                        lk1.link_button("WhatsApp", wa_url, use_container_width=True)
                        lk2.link_button("Email", mail_url, use_container_width=True)
                        if st.button("Save Contact & Mark Reminded", key=f"sl_mr_{uid}", use_container_width=True):
                            db.update_udhaar_contact(uid, edit_phone, edit_email, db_path=db_path)
                            db.mark_udhaar_reminded(uid, db_path=db_path)
                            st.toast("Saved contact & logged reminder date.", icon=":material/check_circle:")
                            st.rerun()

                with ac3:
                    if st.button("Settle Full", key=f"set_full_{uid}", use_container_width=True, type="primary"):
                        db.record_udhaar_event(
                            uid, "repayment", rem_amt, note="Settled in full",
                            adjust_balance=True, db_path=db_path
                        )
                        st.toast(f"Settled with {row['person_name']}!", icon=":material/check_circle:")
                        core.trigger_coin_burst(st.session_state, label=f"Settled with {row['person_name']}!")
                        st.rerun()

            # History & Delete
            events = db.get_udhaar_events(uid, db_path)
            if events or status_str == "Settled":
                with st.expander(f"History & Actions ({len(events)} event(s))"):
                    if events:
                        ev_cards = []
                        for ev in events:
                            is_favor = ev["event_type"] == "favor_offset"
                            tag = "Favor Offset" if is_favor else "Cash / UPI Repayment"
                            note_txt = str(ev.get("note") or "").strip()
                            meta_parts = [str(ev["created_at"])]
                            if note_txt:
                                meta_parts.append(note_txt)
                            ev_cards.append(
                                f'<div class="pp-sl-ev-row {"is-favor" if is_favor else ""}">'
                                f'<div class="pp-sl-ev-main">'
                                f'<div class="pp-sl-ev-title">{html.escape(tag)}</div>'
                                f'<div class="pp-sl-ev-meta">{html.escape(" • ".join(meta_parts))}</div>'
                                f'</div>'
                                f'<div class="pp-sl-ev-amt">₹{float(ev["amount"]):,.2f}</div>'
                                f'</div>'
                            )
                        st.markdown(core._clean_html("".join(ev_cards)), unsafe_allow_html=True)
                    if st.button("Delete Entry", key=f"del_u_{uid}", icon=":material/delete:"):
                        db.delete_udhaar(uid, db_path)
                        st.rerun()


def render_group_splits_tab(profile: dict[str, Any], db_path: str) -> None:
    """Itemized receipt splitting paired with debt simplification (minimizes total transfers)."""
    _inject_social_styles()
    db.ensure_extended_schema(db_path)
    profile_id = int(profile["id"])

    st.caption(
        "No more spreadsheet chaos during trips, hostel stays, or shared flats. "
        "Assign **each item only to the people who shared it**, and let PocketPulse "
        "**simplify debts into the fewest possible transfers**."
    )

    groups = db.list_split_groups(profile_id, db_path)

    with st.expander("Create New Group (Trip / Flat / Hostel)", icon=":material/groups:"):
        with st.form("create_split_group_form", clear_on_submit=True):
            g_name = st.text_input("Group name *", placeholder="e.g., Goa Trip 2026, Room 204 Flatmates")
            g_members = st.text_input(
                "Members (comma-separated) *",
                placeholder="e.g., Harsh, Rohan, Sneha, Amit",
            )
            if st.form_submit_button("Create Group", type="primary", use_container_width=True):
                members = [m.strip() for m in g_members.split(",") if m.strip()]
                if not g_name.strip():
                    st.error("Please enter a group name.")
                else:
                    try:
                        gid = db.create_split_group(profile_id, g_name, members, db_path)
                        st.session_state["pp_active_group_id"] = gid
                        st.toast(f"Created group '{g_name.strip()}'!", icon=":material/check_circle:")
                        st.rerun()
                    except ValueError as exc:
                        st.error(str(exc))

    if not groups:
        st.info("Create a group above (e.g., **Room 204** or **Goa Trip**) to start splitting uneven bills.")
        return

    group_map = {int(g["id"]): g for g in groups}
    g_ids = list(group_map.keys())
    cur_gid = st.session_state.get("pp_active_group_id", g_ids[0])
    if cur_gid not in g_ids:
        cur_gid = g_ids[0]

    sel_gid = st.selectbox(
        "Active Group",
        options=g_ids,
        index=g_ids.index(cur_gid),
        format_func=lambda i: f"{group_map[i]['name']} ({', '.join(group_map[i]['members'])})",
        key="pp_split_group_selector",
    )
    active_group = group_map[sel_gid]
    members: list[str] = active_group["members"]
    bills = db.list_split_bills(sel_gid, db_path)

    total_group_spend = sum(float(b["total_amount"]) for b in bills)
    paid_map, share_map, net_map = core.compute_group_balances(members, bills) if bills else ({}, {}, {})
    transfers = core.simplify_debts(net_map) if bills else []

    with st.container(border=True):
        member_pills = "".join(
            f'<span class="pp-sl-pill pp-sl-pill-emerald">{html.escape(m)}</span>'
            for m in members
        )
        st.markdown(
            core._clean_html(
                f'<div class="pp-sl-header-flex">'
                f'<div>'
                f'<div class="pp-section-title">{html.escape(str(active_group["name"]))}</div>'
                f'<div class="pp-section-sub" style="margin-bottom:0;">Active group overview & itemized settlement</div>'
                f'</div>'
                f'<div class="pp-sl-badges" style="margin:0;">{member_pills}</div>'
                f'</div>'
                f'<div class="pp-sl-stat-strip">'
                f'<div class="pp-sl-stat-chip"><div class="pp-sl-stat-lbl">Group Total</div><div class="pp-sl-stat-val">₹{total_group_spend:,.2f}</div></div>'
                f'<div class="pp-sl-stat-chip"><div class="pp-sl-stat-lbl">Members</div><div class="pp-sl-stat-val">{len(members)}</div></div>'
                f'<div class="pp-sl-stat-chip"><div class="pp-sl-stat-lbl">Bills Logged</div><div class="pp-sl-stat-val">{len(bills)}</div></div>'
                f'<div class="pp-sl-stat-chip"><div class="pp-sl-stat-lbl">Min Transfers</div><div class="pp-sl-stat-val is-emerald">{len(transfers)}</div></div>'
                f'</div>'
            ),
            unsafe_allow_html=True,
        )

    # Add an itemized bill
    with st.expander("Add Itemized Bill to Group", icon=":material/receipt_long:", expanded=(len(bills) == 0)):
        bc1, bc2, bc3, bc4 = st.columns([2, 1.2, 1.1, 0.9])
        b_title = bc1.text_input("Bill / Merchant", placeholder="e.g., D-Mart Groceries, Cafe Dinner", key=f"gb_t_{sel_gid}")
        b_payer = bc2.selectbox("Paid by", options=members, key=f"gb_p_{sel_gid}")
        b_date = bc3.date_input("Date", value=date.today(), key=f"gb_d_{sel_gid}")
        b_tax = bc4.number_input("Tax / GST (%)", min_value=0.0, max_value=50.0, value=0.0, step=1.0, key=f"gb_tx_{sel_gid}")

        st.markdown("**Items (check who shared each item)**")
        init_df = pd.DataFrame(
            [{"Item": "", "Price (₹)": 0.0, **{m: True for m in members}}]
        )
        col_cfg: dict[str, Any] = {
            "Item": st.column_config.TextColumn("Item Name", width="medium"),
            "Price (₹)": st.column_config.NumberColumn("Price (₹)", min_value=0.0, step=10.0, format="₹%.2f"),
        }
        for m in members:
            col_cfg[m] = st.column_config.CheckboxColumn(m, default=True)

        edited = st.data_editor(
            init_df,
            num_rows="dynamic",
            use_container_width=True,
            hide_index=True,
            column_config=col_cfg,
            key=f"gb_ed_{sel_gid}",
        )

        # --- Live bill total (items + tax) from the grid above ---
        calc_items: list[dict[str, Any]] = []
        for _, r in edited.iterrows():
            iname = str(r.get("Item") or "").strip()
            try:
                iprice = float(r.get("Price (₹)") or 0.0)
            except Exception:
                iprice = 0.0
            consumers = [m for m in members if bool(r.get(m, False))]
            if iname and iprice > 0 and consumers:
                calc_items.append({"item_name": iname, "amount": iprice, "consumers": consumers})
        bill_total_live = round(sum(i["amount"] for i in calc_items) * (1.0 + float(b_tax) / 100.0), 2)

        # --- Who paid how much? ---
        ver = int(st.session_state.get(f"gb_ver_{sel_gid}", 0))
        st.markdown("**Amount paid (₹) — who paid how much?**")
        st.caption(
            "Enter what each person actually paid. Leave everything at 0 to treat the "
            "**Paid by** person above as having paid the full bill."
        )
        pay_cols = st.columns(min(4, max(1, len(members))))
        pay_inputs: dict[str, float] = {}
        for i, m in enumerate(members):
            with pay_cols[i % len(pay_cols)]:
                pay_inputs[m] = float(
                    st.number_input(
                        f"{m} paid",
                        min_value=0.0,
                        value=0.0,
                        step=10.0,
                        format="%.2f",
                        key=f"gb_pay_{sel_gid}_{ver}_{m}",
                    )
                )
        paid_entered = round(sum(pay_inputs.values()), 2)
        remaining = round(bill_total_live - paid_entered, 2)
        if paid_entered > 0:
            tone = "pp-sl-pill-emerald" if abs(remaining) < 0.5 else "pp-sl-pill-warn"
            status_txt = (
                "Fully covered"
                if abs(remaining) < 0.5
                else (f"₹{remaining:,.2f} still unpaid" if remaining > 0 else f"₹{abs(remaining):,.2f} extra paid")
            )
        else:
            tone, status_txt = "", f"{b_payer} pays the full bill"
        st.markdown(
            core._clean_html(
                f'<div class="pp-sl-badges">'
                f'<span class="pp-sl-pill">Bill total ₹{bill_total_live:,.2f}</span>'
                f'<span class="pp-sl-pill">Paid entered ₹{paid_entered:,.2f}</span>'
                f'<span class="pp-sl-pill {tone}">{html.escape(status_txt)}</span>'
                f'</div>'
            ),
            unsafe_allow_html=True,
        )

        if st.button("Save Itemized Bill", type="primary", use_container_width=True, key=f"gb_save_{sel_gid}"):
            if not calc_items:
                st.error("Add at least one item with a price > 0 and at least one person checked.")
            elif paid_entered > 0 and abs(remaining) >= 0.5:
                st.error(
                    f"Amounts paid (₹{paid_entered:,.2f}) must add up to the bill total "
                    f"(₹{bill_total_live:,.2f}). Adjust the paid amounts or leave all at 0."
                )
            else:
                db.add_split_bill(
                    sel_gid, b_title or "Group Bill", b_payer, b_date.isoformat(),
                    calc_items, tax_pct=b_tax, db_path=db_path,
                    payments=pay_inputs if paid_entered > 0 else None,
                )
                st.session_state[f"gb_ver_{sel_gid}"] = ver + 1  # fresh (zeroed) paid inputs next time
                st.toast(f"Saved bill with {len(calc_items)} item(s)!", icon=":material/check_circle:")
                st.rerun()

    if not bills:
        st.info("No bills added to this group yet.")
        return

    st.divider()
    col_bal, col_tx = st.columns([1.25, 1], gap="medium")

    with col_bal:
        with st.container(border=True):
            st.markdown(
                "<div class='pp-section-title'>Member Balances</div>"
                "<div class='pp-section-sub'>Emerald gets money back • Rose owes the group</div>",
                unsafe_allow_html=True,
            )
            _render_group_net_chart(members, net_map)

            bal_rows = []
            for m in members:
                net_v = net_map[m]
                bal_rows.append(
                    {
                        "Member": m,
                        "Paid (₹)": paid_map[m],
                        "Fair Share (₹)": share_map[m],
                        "Net (₹)": net_v,
                        "Status": "Gets back" if net_v > 0.01 else ("Owes" if net_v < -0.01 else "Settled"),
                    }
                )
            st.dataframe(
                pd.DataFrame(bal_rows),
                use_container_width=True,
                hide_index=True,
                column_config={
                    "Paid (₹)": st.column_config.NumberColumn(format="₹%.2f"),
                    "Fair Share (₹)": st.column_config.NumberColumn(format="₹%.2f"),
                    "Net (₹)": st.column_config.NumberColumn(format="%+.2f"),
                },
            )

    with col_tx:
        with st.container(border=True):
            pill_html = (
                f'<span class="pp-sl-pill pp-sl-pill-emerald">{len(transfers)} transfer(s)</span>'
                if transfers
                else '<span class="pp-sl-pill pp-sl-pill-emerald">Settled</span>'
            )
            st.markdown(
                core._clean_html(
                    f'<div class="pp-sl-header-flex">'
                    f'<div>'
                    f'<div class="pp-section-title">Simplified Settlement Plan</div>'
                    f'<div class="pp-section-sub" style="margin-bottom:0;">Fewest transfers to clear the entire group</div>'
                    f'</div>'
                    f'{pill_html}'
                    f'</div>'
                ),
                unsafe_allow_html=True,
            )
            if not transfers:
                st.markdown(
                    core.render_pulse_alert_html(
                        title="Everyone is already settled up!",
                        detail="All member balances net out to ₹0.00 — zero transfers needed.",
                        severity="ok",
                        badge="ALL CLEAR",
                    ),
                    unsafe_allow_html=True,
                )
            else:
                for idx, (debtor, creditor, amt) in enumerate(transfers):
                    st.markdown(
                        core.render_ledger_row_html(
                            title=f"{debtor}  →  {creditor}",
                            meta="One simplified transfer settles this share",
                            amount_str=f"₹{amt:,.2f}",
                            kind="pending",
                            row_idx=idx,
                        ),
                        unsafe_allow_html=True,
                    )

    st.divider()
    st.markdown(
        core._clean_html(
            f'<div class="pp-sl-header-flex">'
            f'<div>'
            f'<div class="pp-section-title">Bills in {html.escape(str(active_group["name"]))}</div>'
            f'<div class="pp-section-sub" style="margin-bottom:0;">Expand any receipt to view itemized splits per person</div>'
            f'</div>'
            f'<div class="pp-sl-badges" style="margin:0;">'
            f'<span class="pp-sl-pill">{len(bills)} bill(s)</span>'
            f'<span class="pp-sl-pill pp-sl-pill-emerald">₹{total_group_spend:,.2f} total</span>'
            f'</div>'
            f'</div>'
        ),
        unsafe_allow_html=True,
    )

    for b in bills:
        bid = int(b["id"])
        pay_map = b.get("payments") or {}
        payer_txt = (
            ", ".join(f"{k} ₹{float(v):,.0f}" for k, v in pay_map.items())
            if len(pay_map) > 1
            else str(b["paid_by"])
        )
        lbl = f"{b['bill_date']}  •  {b['title']}  •  Paid by {payer_txt}  •  ₹{float(b['total_amount']):,.2f}"
        with st.expander(lbl):
            tax_pill = (
                f'<span class="pp-sl-pill pp-sl-pill-emerald">Tax {float(b["tax_pct"]):.1f}% included</span>'
                if b.get("tax_pct")
                else '<span class="pp-sl-pill">No tax added</span>'
            )
            if len(pay_map) > 1:
                payer_pills = "".join(
                    f'<span class="pp-sl-pill">{html.escape(str(k))} paid ₹{float(v):,.2f}</span>'
                    for k, v in pay_map.items()
                )
            else:
                payer_pills = f'<span class="pp-sl-pill">Paid by {html.escape(str(b["paid_by"]))}</span>'
            st.markdown(
                core._clean_html(
                    f'<div class="pp-sl-badges" style="margin-top:0;">'
                    f'{payer_pills}'
                    f'<span class="pp-sl-pill">{len(b["items"])} item(s)</span>'
                    f'{tax_pill}'
                    f'</div>'
                ),
                unsafe_allow_html=True,
            )
            it_rows = [
                {
                    "Item": it["item_name"],
                    "Amount (₹)": float(it["amount"]),
                    "Shared By": ", ".join(it["consumers"]),
                    "Per Person (₹)": round(float(it["amount"]) / max(1, len(it["consumers"])), 2),
                }
                for it in b["items"]
            ]
            st.dataframe(
                pd.DataFrame(it_rows),
                use_container_width=True,
                hide_index=True,
                column_config={
                    "Amount (₹)": st.column_config.NumberColumn(format="₹%.2f"),
                    "Per Person (₹)": st.column_config.NumberColumn(format="₹%.2f"),
                },
            )
            if b.get("tax_pct"):
                st.caption(f"Includes {float(b['tax_pct']):.1f}% tax distributed proportionally.")
            if st.button("Delete Bill", key=f"del_sb_{bid}", icon=":material/delete:"):
                db.delete_split_bill(bid, db_path)
                st.rerun()

    st.divider()
    if st.button(f"Delete Group '{active_group['name']}'", key=f"del_grp_{sel_gid}", icon=":material/delete_forever:"):
        db.delete_split_group(sel_gid, db_path)
        st.session_state.pop("pp_active_group_id", None)
        st.rerun()