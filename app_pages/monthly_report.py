"""Monthly Report — expenses list with total and an interactive pie chart across sectors."""

from __future__ import annotations

import html
import math

import pandas as pd
import streamlit as st

import ui_state

COLORS = [
    "#6366f1",
    "#38bdf8",
    "#10b981",
    "#f59e0b",
    "#f43f5e",
    "#a855f7",
    "#14b8a6",
    "#fb923c",
    "#eab308",
    "#ec4899",
]


def _render_svg_pie(sector_df: pd.DataFrame, total: float) -> None:
    """Dependency-free dark-mode SVG pie chart fallback."""
    cx, cy, r = 130, 130, 105
    angle = -math.pi / 2
    slices: list[str] = []
    legend_rows: list[str] = []

    for i, row in sector_df.iterrows():
        val = float(row["Amount"])
        pct = float(row["Share (%)"])
        sector_label = html.escape(str(row["Sector"]))
        color = COLORS[i % len(COLORS)]
        sweep = (val / total) * 2 * math.pi if total > 0 else 0.0

        if len(sector_df) == 1 or sweep >= 2 * math.pi - 1e-6:
            slices.append(
                f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="{color}">'
                f'<title>{sector_label}: ₹{val:,.0f} ({pct:.1f}%)</title></circle>'
            )
        else:
            x1 = cx + r * math.cos(angle)
            y1 = cy + r * math.sin(angle)
            end_angle = angle + sweep
            x2 = cx + r * math.cos(end_angle)
            y2 = cy + r * math.sin(end_angle)
            large_arc = 1 if sweep > math.pi else 0
            slices.append(
                f'<path d="M {cx} {cy} L {x1:.2f} {y1:.2f} '
                f'A {r} {r} 0 {large_arc} 1 {x2:.2f} {y2:.2f} Z" '
                f'fill="{color}" stroke="#0e1117" stroke-width="2">'
                f'<title>{sector_label}: ₹{val:,.0f} ({pct:.1f}%)</title></path>'
            )
            angle = end_angle

        legend_rows.append(
            f'<div style="display:flex;align-items:center;justify-content:space-between;'
            f'margin:6px 0;font-size:0.9rem;color:#e2e8f0;">'
            f'<span><span style="display:inline-block;width:11px;height:11px;'
            f'border-radius:3px;background:{color};margin-right:8px;"></span>'
            f'{sector_label}</span>'
            f'<span style="color:#94a3b8;">₹{val:,.0f} ({pct:.1f}%)</span></div>'
        )

    svg_html = (
        f'<div style="display:flex;flex-direction:column;align-items:center;padding:8px 0;">'
        f'<svg width="260" height="260" viewBox="0 0 260 260">{"".join(slices)}</svg>'
        f'<div style="width:100%;margin-top:10px;">{"".join(legend_rows)}</div></div>'
    )
    st.markdown(svg_html, unsafe_allow_html=True)


bundle = ui_state.load_active_bundle()
expenses_df = bundle["expenses_df"]

if expenses_df.empty:
    st.info("No expenses found yet to generate a monthly report.")
    st.stop()

df = expenses_df.copy()
df["month"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m")
months = sorted(df["month"].unique(), reverse=True)

selected_month = st.selectbox("Select Month", options=months, index=0)
month_df = df[df["month"] == selected_month].sort_values("date", ascending=True).copy()
total_expense = float(month_df["amount"].sum())

st.metric(f"Total Expenses ({selected_month})", ui_state.format_inr(total_expense))

st.divider()

col_table, col_pie = st.columns([1.2, 1])

with col_table:
    st.subheader("Expenses List")
    display_df = month_df[["date", "title", "category", "amount"]].copy()
    display_df.columns = ["Date", "Expense", "Sector / Category", "Amount (₹)"]

    total_row = pd.DataFrame(
        [{"Date": "", "Expense": "TOTAL", "Sector / Category": "", "Amount (₹)": round(total_expense, 2)}]
    )
    report_df = pd.concat([display_df, total_row], ignore_index=True)
    st.dataframe(
        report_df,
        use_container_width=True,
        hide_index=True,
        column_config={"Amount (₹)": st.column_config.NumberColumn(format="₹%.2f")},
    )

    csv_data = report_df.to_csv(index=False).encode("utf-8")
    st.download_button(
        "Download Monthly Report (CSV)",
        data=csv_data,
        file_name=f"pocketpulse_report_{selected_month}.csv",
        mime="text/csv",
        use_container_width=True,
    )

with col_pie:
    st.subheader("Expenses by Sector")
    sector_totals = (
        month_df.groupby("category", as_index=False)["amount"]
        .sum()
        .sort_values("amount", ascending=False)
        .reset_index(drop=True)
    )
    sector_totals.columns = ["Sector", "Amount"]
    sector_totals["Share (%)"] = (
        (sector_totals["Amount"] / total_expense * 100.0).round(1) if total_expense > 0 else 0.0
    )
    sector_totals["Amount Display"] = sector_totals["Amount"].apply(lambda v: f"₹{v:,.0f}")
    sector_totals["Share Display"] = sector_totals["Share (%)"].apply(lambda v: f"{v:.1f}%")

    palette = (COLORS * ((len(sector_totals) // len(COLORS)) + 1))[: len(sector_totals)]
    rendered_altair = False

    try:
        import altair as alt

        records = sector_totals.to_dict(orient="records")
        chart = (
            alt.Chart(alt.Data(values=records))
            .mark_arc(innerRadius=0, outerRadius=125, stroke="#0e1117", strokeWidth=2)
            .encode(
                theta=alt.Theta(field="Amount", type="quantitative"),
                color=alt.Color(
                    field="Sector",
                    type="nominal",
                    sort=list(sector_totals["Sector"]),
                    scale=alt.Scale(range=palette),
                    legend=alt.Legend(
                        title="Sector",
                        orient="bottom",
                        columns=2,
                        labelColor="#e2e8f0",
                        titleColor="#f8fafc",
                    ),
                ),
                order=alt.Order(field="Amount", sort="descending"),
                tooltip=[
                    alt.Tooltip("Sector:N", title="Sector"),
                    alt.Tooltip("Amount Display:N", title="Spent"),
                    alt.Tooltip("Share Display:N", title="Share"),
                ],
            )
            .properties(height=360)
            .configure_view(strokeWidth=0)
            .configure(background="transparent")
        )
        # Verify serialization works with the installed altair/pandas versions before rendering
        _ = chart.to_dict()
        st.altair_chart(chart, use_container_width=True)
        rendered_altair = True
    except Exception:
        rendered_altair = False

    if not rendered_altair:
        _render_svg_pie(sector_totals, total_expense)

    summary_view = sector_totals[["Sector", "Amount Display", "Share Display"]].copy()
    summary_view.columns = ["Sector", "Spent", "Share"]
    st.dataframe(summary_view, use_container_width=True, hide_index=True)
