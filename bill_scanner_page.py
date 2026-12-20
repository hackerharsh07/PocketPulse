"""
PocketPulse Streamlit UI components for:
  1. Smart Bill Scanner (auto OCR -> editable items -> save to SQLite)
  2. Click-to-View Itemized Expenses Tab (click any expense row -> see all scanned items & prices)

Drop into D:\Coding\Pocketpulse and import from pages.py / streamlit_app.py.
"""

from __future__ import annotations

import hashlib
import os
from datetime import date, datetime
from typing import Any, Dict, List, Optional

import pandas as pd
import streamlit as st

from bill_scanner import (
    BillDatabase,
    BillItem,
    CATEGORIES,
    ParsedBill,
    ScanResult,
    detect_available_engines,
    scan_bill_bytes,
    scan_raw_text,
)


def inject_bill_styles() -> None:
    st.markdown(
        """
        <style>
        .pp-badge {
            display: inline-block;
            padding: 3px 10px;
            border-radius: 999px;
            font-size: 0.78rem;
            font-weight: 600;
            margin-right: 6px;
            margin-bottom: 4px;
            border: 1px solid var(--pp-border);
        }
        .pp-ok {
            background: rgba(16, 185, 129, 0.16);
            color: var(--pp-ok-text);
            border-color: rgba(52, 211, 153, 0.45);
        }
        .pp-warn {
            background: rgba(245, 158, 11, 0.16);
            color: var(--pp-warn-text);
            border-color: rgba(251, 191, 36, 0.45);
        }
        .pp-bad {
            background: rgba(239, 68, 68, 0.16);
            color: var(--pp-bad-text);
            border-color: rgba(251, 113, 133, 0.45);
        }
        .pp-info {
            background: rgba(99, 102, 241, 0.16);
            color: var(--pp-info-text);
            border-color: rgba(129, 140, 248, 0.45);
        }
        .pp-card {
            padding: 14px 16px;
            border-radius: 12px;
            background: var(--pp-bg-card);
            border: 1px solid var(--pp-border);
            color: var(--pp-text);
            margin-bottom: 12px;
        }
        .pp-kpi-label {
            font-size: 0.80rem;
            opacity: 0.72;
            margin-bottom: 2px;
        }
        .pp-kpi-val {
            font-size: 1.55rem;
            font-weight: 700;
            line-height: 1.2;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def _engine_status_bar() -> Dict[str, bool]:
    eng = detect_available_engines()
    pills = []
    pills.append(
        '<span class="pp-badge pp-ok">RapidOCR Ready</span>'
        if eng["rapidocr"]
        else '<span class="pp-badge pp-bad">RapidOCR Missing</span>'
    )
    pills.append(
        '<span class="pp-badge pp-ok">PDF Ready</span>'
        if eng["pdf_digital"]
        else '<span class="pp-badge pp-warn">PDF Lib Missing</span>'
    )
    if eng["tesseract"]:
        pills.append('<span class="pp-badge pp-ok">Tesseract Backup</span>')
    if eng["gemini_sdk"]:
        pills.append('<span class="pp-badge pp-info">Gemini Vision Supported</span>')
    st.markdown("".join(pills), unsafe_allow_html=True)
    if not eng["rapidocr"] and not eng["tesseract"]:
        st.error(
            "No offline OCR engine is installed yet. Run this in your terminal:\n\n"
            "`py -m pip install rapidocr onnxruntime pillow pypdfium2`"
        )
    return eng


def _items_to_df(items: List[BillItem]) -> pd.DataFrame:
    if not items:
        return pd.DataFrame(
            [{"Item Name": "", "Qty": 1.0, "Unit Price (₹)": 0.0, "Total Price (₹)": 0.0}]
        )
    return pd.DataFrame(
        [
            {
                "Item Name": it.item_name,
                "Qty": float(it.qty),
                "Unit Price (₹)": round(float(it.unit_price), 2),
                "Total Price (₹)": round(float(it.line_total), 2),
            }
            for it in items
        ]
    )


def _df_to_items(df: pd.DataFrame) -> List[BillItem]:
    items: List[BillItem] = []
    if df is None or df.empty:
        return items
    for _, row in df.iterrows():
        name = str(row.get("Item Name") or "").strip()
        if not name or name.lower() == "nan":
            continue
        try:
            qty = float(row.get("Qty") or 1.0)
        except Exception:
            qty = 1.0
        try:
            unit_p = float(row.get("Unit Price (₹)") or 0.0)
        except Exception:
            unit_p = 0.0
        try:
            tot_p = float(row.get("Total Price (₹)") or 0.0)
        except Exception:
            tot_p = 0.0
        if tot_p == 0.0 and unit_p > 0:
            tot_p = round(qty * unit_p, 2)
        if unit_p == 0.0 and tot_p > 0 and qty > 0:
            unit_p = round(tot_p / qty, 2)
        items.append(
            BillItem(
                item_name=name,
                qty=round(qty, 3),
                unit_price=round(unit_p, 2),
                line_total=round(tot_p, 2),
            )
        )
    return items


def _reconciliation_badge(status: str, note: str) -> None:
    cls = {"exact": "pp-ok", "close": "pp-warn", "mismatch": "pp-bad", "no_items": "pp-warn"}.get(
        status, "pp-info"
    )
    icon = {"exact": "Match", "close": "Close", "mismatch": "Check", "no_items": "Manual"}.get(
        status, "Info"
    )
    st.markdown(f'<span class="pp-badge {cls}">{icon}: {note}</span>', unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Tab 1: Smart Bill Scanner
# ---------------------------------------------------------------------------

def render_bill_scanner_tab(db: BillDatabase) -> None:
    inject_bill_styles()
    st.subheader("Scan Bill & Extract Every Item")
    st.caption(
        "Upload a receipt photo or PDF — text is detected automatically, split into individual items "
        "with prices, and saved straight to your Expenses tab."
    )
    _engine_status_bar()

    # Optional Gemini Vision settings tucked cleanly into an expander
    gemini_key = os.environ.get("GEMINI_API_KEY", "")
    prefer_gemini = False
    gemini_model = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")
    with st.expander("Advanced OCR options (optional Gemini Vision AI for handwritten/crumpled bills)"):
        prefer_gemini = st.checkbox(
            "Use Gemini Vision API instead of offline RapidOCR",
            value=bool(gemini_key),
            help="Leave unchecked to run 100% free offline RapidOCR on your PC.",
        )
        c1, c2 = st.columns([2, 1])
        gemini_key = c1.text_input("GEMINI_API_KEY", value=gemini_key, type="password")
        gemini_model = c2.text_input("Model", value=gemini_model)

    mode = st.radio(
        "Input mode",
        ["Upload Bill Photo / PDF", "Paste Raw Receipt Text"],
        horizontal=True,
        label_visibility="collapsed",
    )

    scan_result: Optional[ScanResult] = None
    file_bytes: Optional[bytes] = None
    filename: Optional[str] = None
    scan_key: Optional[str] = None

    if mode == "Upload Bill Photo / PDF":
        uploaded = st.file_uploader(
            "Upload receipt (JPG, PNG, WEBP, or PDF)",
            type=["png", "jpg", "jpeg", "webp", "bmp", "pdf"],
            key="pp_bill_uploader",
        )
        deep_scan = st.toggle(
            "Deep multi-pass scan (slower, best for blurry/long bills)",
            value=False,
            key="pp_standalone_deep_scan",
        )
        if uploaded is not None:
            file_bytes = uploaded.getvalue()
            filename = uploaded.name
            digest = hashlib.sha256(file_bytes).hexdigest()[:16]
            mode_tag = "deep" if deep_scan else "fast"
            engine_tag = f"gem_{gemini_model}" if (prefer_gemini and gemini_key) else f"offline_{mode_tag}"
            scan_key = f"pp_scan_{digest}_{engine_tag}"

            if scan_key not in st.session_state:
                with st.spinner("Scanning bill text and detecting individual items..."):
                    try:
                        st.session_state[scan_key] = scan_bill_bytes(
                            file_bytes,
                            filename=filename,
                            gemini_api_key=gemini_key,
                            gemini_model=gemini_model,
                            prefer_gemini=prefer_gemini,
                            deep_scan=deep_scan,
                        )
                    except Exception as exc:
                        st.error(f"Could not scan bill: {exc}")
                        return
            scan_result = st.session_state[scan_key]
    else:
        pasted = st.text_area(
            "Paste receipt text",
            height=180,
            placeholder=(
                "HOTEL ANNAPURNA\nDate: 19/12/2026\n"
                "Masala Dosa  2  80.00  160.00\n"
                "Cold Coffee  1  120.00  120.00\n"
                "Grand Total  280.00"
            ),
        )
        if st.button("Parse Pasted Text", type="primary") and pasted.strip():
            scan_key = f"pp_text_{hashlib.sha256(pasted.encode()).hexdigest()[:12]}"
            st.session_state[scan_key] = scan_raw_text(pasted)
            st.session_state["pp_last_text_key"] = scan_key
        active_k = st.session_state.get("pp_last_text_key")
        if active_k and active_k in st.session_state and pasted.strip():
            scan_result = st.session_state[active_k]
            scan_key = active_k

    if scan_result is None:
        return

    for warn in scan_result.warnings:
        st.warning(warn)

    parsed = scan_result.parsed
    conf_txt = f" · Confidence: {int(scan_result.avg_confidence * 100)}%" if scan_result.avg_confidence else ""
    time_txt = f" · {scan_result.scan_seconds:.1f}s" if getattr(scan_result, "scan_seconds", None) is not None else ""
    st.markdown(
        f'<span class="pp-badge pp-info">Engine: {scan_result.engine}{conf_txt}{time_txt}</span>'
        f'<span class="pp-badge pp-info">Lines Detected: {len(scan_result.lines)}</span>'
        f'<span class="pp-badge pp-info">Items Found: {len(parsed.items)}</span>',
        unsafe_allow_html=True,
    )

    col_left, col_right = st.columns([1, 1.35], gap="large")
    with col_left:
        if scan_result.preview_png:
            st.image(scan_result.preview_png, caption=filename or "Bill Preview", use_container_width=True)
        with st.expander("Raw Detected Text (every line scanned)", expanded=(len(parsed.items) == 0)):
            st.code(scan_result.raw_text or "(no text detected)", language="text")

    with col_right:
        st.markdown("#### Bill Summary (editable before saving)")
        merchant_name = st.text_input("Store / Merchant Name", value=parsed.merchant_name, key=f"m_{scan_key}")
        c_dt, c_cat = st.columns(2)
        try:
            init_date = datetime.strptime(parsed.bill_date, "%Y-%m-%d").date()
        except Exception:
            init_date = date.today()
        bill_dt = c_dt.date_input("Bill Date", value=init_date, key=f"d_{scan_key}")
        cat_idx = CATEGORIES.index(parsed.category) if parsed.category in CATEGORIES else CATEGORIES.index("Other")
        category = c_cat.selectbox("Category", CATEGORIES, index=cat_idx, key=f"c_{scan_key}")

        t1, t2, t3, t4 = st.columns(4)
        tax_amt = t1.number_input("Tax / GST (₹)", min_value=0.0, value=float(parsed.tax_amount), step=1.0, key=f"tx_{scan_key}")
        disc_amt = t2.number_input("Discount (₹)", min_value=0.0, value=float(parsed.discount_amount), step=1.0, key=f"ds_{scan_key}")
        round_off = t3.number_input("Round Off (₹)", value=float(parsed.round_off), step=0.1, key=f"ro_{scan_key}")
        total_amt = t4.number_input("Bill Total (₹)", min_value=0.0, value=float(parsed.total_amount), step=1.0, key=f"gt_{scan_key}")
        notes = st.text_input("Notes (optional)", placeholder="e.g. Hostel groceries split", key=f"nt_{scan_key}")

    st.markdown("#### Individual Scanned Items (edit, add, or delete rows before saving)")
    edited_df = st.data_editor(
        _items_to_df(parsed.items),
        key=f"items_ed_{scan_key}",
        num_rows="dynamic",
        use_container_width=True,
        hide_index=True,
        column_config={
            "Item Name": st.column_config.TextColumn("Item Name", width="large"),
            "Qty": st.column_config.NumberColumn("Qty", min_value=0.01, step=0.5, format="%.2f"),
            "Unit Price (₹)": st.column_config.NumberColumn("Unit Price (₹)", min_value=0.0, step=1.0, format="₹%.2f"),
            "Total Price (₹)": st.column_config.NumberColumn("Total Price (₹)", min_value=0.0, step=1.0, format="₹%.2f"),
        },
    )

    clean_items = _df_to_items(edited_df)
    live_bill = ParsedBill(
        merchant_name=merchant_name.strip() or "Unknown Merchant",
        bill_date=bill_dt.isoformat(),
        category=category,
        subtotal=round(sum(it.line_total for it in clean_items), 2),
        tax_amount=round(tax_amt, 2),
        discount_amount=round(disc_amt, 2),
        round_off=round(round_off, 2),
        total_amount=round(total_amt, 2),
        items=clean_items,
    )
    live_bill.refresh_totals()

    b_col1, b_col2 = st.columns([2, 1])
    with b_col1:
        _reconciliation_badge(live_bill.reconciliation_status, live_bill.reconciliation_note)
        st.caption(
            f"Items sum: **₹{live_bill.items_sum:,.2f}** | Tax: ₹{tax_amt:,.2f} | "
            f"Discount: -₹{disc_amt:,.2f} | Round off: ₹{round_off:+.2f} | "
            f"Bill Total: **₹{live_bill.total_amount:,.2f}**"
        )
    with b_col2:
        if st.button("Save Bill & Add to Expenses", type="primary", use_container_width=True, key=f"save_{scan_key}"):
            bill_id, expense_id = db.save_scanned_bill(
                live_bill,
                file_bytes=file_bytes,
                filename=filename,
                raw_text=scan_result.raw_text,
                ocr_engine=scan_result.engine,
                notes=notes,
            )
            st.success(
                f"Added **{live_bill.merchant_name}** (₹{live_bill.total_amount:,.2f}) "
                f"with **{len(clean_items)} scanned item(s)** to the Expenses tab!"
            )
            st.session_state["pp_highlight_expense_id"] = expense_id


# ---------------------------------------------------------------------------
# Itemized detail renderer (used both in modal dialog AND inline fallback)
# ---------------------------------------------------------------------------

def _render_bill_detail_body(db: BillDatabase, expense: Dict[str, Any], key_prefix: str = "dlg") -> None:
    bill_id = expense.get("bill_id")
    bill = db.get_bill_details(bill_id) if bill_id is not None else None

    st.markdown(
        f"""
        <div class="pp-card">
          <div style="display:flex; justify-content:space-between; align-items:flex-start; flex-wrap:wrap; gap:8px;">
            <div>
              <div style="font-size:1.25rem; font-weight:700;">{expense['merchant_name']}</div>
              <div style="opacity:0.75; font-size:0.88rem;">
                {expense['expense_date']} &nbsp;·&nbsp; {expense['category']}
                {f" &nbsp;·&nbsp; Scanned via {bill['ocr_engine']}" if bill and bill.get("ocr_engine") else " &nbsp;·&nbsp; Manual entry"}
              </div>
            </div>
            <div style="font-size:1.4rem; font-weight:700; color:var(--pp-ok-text);">
              ₹{float(expense['total_amount']):,.2f}
            </div>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if expense.get("notes"):
        st.caption(f"Notes: {expense['notes']}")

    if bill is None:
        st.info("This expense was added manually without a scanned bill image.")
    else:
        items = bill.get("items", [])
        st.markdown(f"#### Scanned Items ({len(items)})")
        if items:
            items_df = pd.DataFrame(
                [
                    {
                        "Item": it["item_name"],
                        "Qty": float(it["qty"]),
                        "Unit Price (₹)": round(float(it["unit_price"]), 2),
                        "Price (₹)": round(float(it["line_total"]), 2),
                    }
                    for it in items
                ]
            )
            st.dataframe(
                items_df,
                use_container_width=True,
                hide_index=True,
                column_config={
                    "Qty": st.column_config.NumberColumn("Qty", format="%.2f"),
                    "Unit Price (₹)": st.column_config.NumberColumn("Unit Price (₹)", format="₹%.2f"),
                    "Price (₹)": st.column_config.NumberColumn("Price (₹)", format="₹%.2f"),
                },
            )
        else:
            st.warning("No individual line items were stored for this bill.")

        # Bill totals breakdown
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Items Subtotal", f"₹{float(bill['subtotal']):,.2f}")
        c2.metric("Tax / GST", f"₹{float(bill['tax_amount']):,.2f}")
        c3.metric("Discount", f"-₹{float(bill['discount_amount']):,.2f}")
        c4.metric("Grand Total", f"₹{float(bill['total_amount']):,.2f}")

        # Edit items option
        with st.expander("Edit Scanned Items"):
            ed_items = st.data_editor(
                _items_to_df([
                    BillItem(it["item_name"], it["qty"], it["unit_price"], it["line_total"])
                    for it in items
                ]),
                num_rows="dynamic",
                use_container_width=True,
                hide_index=True,
                key=f"{key_prefix}_edit_{bill['id']}",
            )
            recalc = st.checkbox("Recalculate bill total from edited items", value=False, key=f"{key_prefix}_rc_{bill['id']}")
            if st.button("Save Item Changes", key=f"{key_prefix}_save_{bill['id']}"):
                db.update_bill_items(bill["id"], _df_to_items(ed_items), recalculate_total=recalc)
                st.success("Items updated!")
                st.rerun()

        if bill.get("image_path") and os.path.isfile(bill["image_path"]):
            with st.expander("Original Scanned Bill Photo"):
                if bill["image_path"].lower().endswith(".pdf"):
                    with open(bill["image_path"], "rb") as pf:
                        st.download_button(
                            "Download Original PDF Bill",
                            pf.read(),
                            file_name=os.path.basename(bill["image_path"]),
                            mime="application/pdf",
                            key=f"{key_prefix}_dl_{bill['id']}",
                        )
                else:
                    st.image(bill["image_path"], use_container_width=True)

        with st.expander("Raw OCR Detected Text"):
            st.code(bill.get("raw_text") or "(no raw text saved)", language="text")

    st.divider()
    if st.button("Delete Expense", type="secondary", key=f"{key_prefix}_del_{expense['id']}"):
        db.delete_expense(expense["id"])
        st.session_state.pop("pp_selected_expense_id", None)
        st.session_state.pop("pp_last_modal_key", None)
        st.rerun()


# Register popup dialog if Streamlit version supports @st.dialog
if hasattr(st, "dialog"):
    @st.dialog("Scanned Bill Details", width="large")
    def _show_bill_dialog(db: BillDatabase, expense: Dict[str, Any]) -> None:
        _render_bill_detail_body(db, expense, key_prefix="dlg")
else:
    _show_bill_dialog = None


# ---------------------------------------------------------------------------
# Tab 2: Expenses Tab (click any row to inspect individual scanned items)
# ---------------------------------------------------------------------------

def render_expenses_tab(db: BillDatabase) -> None:
    inject_bill_styles()
    st.subheader("Expenses")
    st.caption("Click any expense row below to view all individual scanned items and their prices.")

    stats = db.get_summary_stats()
    k1, k2, k3, k4 = st.columns(4)
    for col, label, val in [
        (k1, "Total Spent", f"₹{stats['total_spent']:,.2f}"),
        (k2, "Total Expenses", str(stats["expense_count"])),
        (k3, "Bills Scanned", str(stats["bill_count"])),
        (k4, "Individual Items Logged", str(stats["item_count"])),
    ]:
        col.markdown(
            f'<div class="pp-card"><div class="pp-kpi-label">{label}</div>'
            f'<div class="pp-kpi-val">{val}</div></div>',
            unsafe_allow_html=True,
        )

    f1, f2, f3 = st.columns([2, 1.1, 0.9])
    search = f1.text_input("Search store, note, or scanned item name", placeholder="e.g. D-Mart, Maggi, Dolo 650...")
    cat_filter = f2.selectbox("Category", ["All"] + CATEGORIES, key="pp_exp_cat_filter")
    use_popup = f3.checkbox("Popup view", value=(_show_bill_dialog is not None), disabled=(_show_bill_dialog is None))

    with st.expander("+ Add Manual Expense (no bill scan)"):
        mc1, mc2, mc3, mc4 = st.columns([2, 1, 1, 1])
        m_name = mc1.text_input("Name / Merchant", key="man_name")
        m_date = mc2.date_input("Date", value=date.today(), key="man_date")
        m_cat = mc3.selectbox("Category", CATEGORIES, key="man_cat")
        m_amt = mc4.number_input("Amount (₹)", min_value=0.0, step=10.0, key="man_amt")
        m_note = st.text_input("Notes", key="man_note")
        if st.button("Add Manual Expense") and m_name.strip() and m_amt > 0:
            db.save_manual_expense(m_name, m_date.isoformat(), m_cat, m_amt, m_note)
            st.success(f"Added {m_name} (₹{m_amt:,.2f}).")
            st.rerun()

    expenses = db.list_expenses(search=search, category=cat_filter)
    if not expenses:
        st.info("No expenses yet. Scan a bill in the **Scan Bill** tab or add a manual expense above.")
        return

    display_df = pd.DataFrame(
        [
            {
                "Date": e["expense_date"],
                "Merchant / Name": e["merchant_name"],
                "Category": e["category"],
                "Scanned Items": int(e["item_count"]) if e["bill_id"] is not None else 0,
                "Amount (₹)": round(float(e["total_amount"]), 2),
                "Source": "Bill Scan" if e["bill_id"] is not None else "Manual",
            }
            for e in expenses
        ]
    )

    event = st.dataframe(
        display_df,
        key="pp_expenses_table",
        use_container_width=True,
        hide_index=True,
        on_select="rerun",
        selection_mode="single-row",
        column_config={
            "Amount (₹)": st.column_config.NumberColumn("Amount (₹)", format="₹%.2f"),
            "Scanned Items": st.column_config.NumberColumn("Items", format="%d"),
        },
    )

    sel_rows = event.selection.rows if event and hasattr(event, "selection") else []
    selected_expense: Optional[Dict[str, Any]] = None
    if sel_rows:
        idx = sel_rows[0]
        if 0 <= idx < len(expenses):
            selected_expense = expenses[idx]
            st.session_state["pp_selected_expense_id"] = selected_expense["id"]

    if selected_expense is not None:
        if use_popup and _show_bill_dialog is not None:
            # Guard so dismissing the modal doesn't endlessly reopen on unrelated reruns
            trigger_token = (selected_expense["id"], search, cat_filter)
            if st.session_state.get("pp_last_modal_token") != trigger_token:
                st.session_state["pp_last_modal_token"] = trigger_token
                _show_bill_dialog(db, selected_expense)
            # Also render compact inline preview below with explicit reopen button
            st.markdown("---")
            _render_bill_detail_body(db, selected_expense, key_prefix="inline")
        else:
            st.markdown("---")
            _render_bill_detail_body(db, selected_expense, key_prefix="inline")
    else:
        st.session_state.pop("pp_last_modal_token", None)
