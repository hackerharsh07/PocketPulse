"""Bill Scanner — upload/capture a bill, auto-extract details, auto-log to expenses & view history."""

from __future__ import annotations

from datetime import date

import streamlit as st

import db
import nlp_parser
import ui_state

bundle = ui_state.load_active_bundle()
profile = bundle["profile"]
bills_df = bundle["bills_df"]
db_path = bundle["db_path"]
categories = db.STUDENT_CATEGORIES.get(profile["student_type"], db.STUDENT_CATEGORIES["Engineering Hosteller"])

st.caption("Upload a bill image or paste receipt text. PocketPulse extracts the merchant & total, **automatically adds it to your expenses**, and keeps a full **bill history**.")

col_up, col_cam = st.columns(2)
with col_up:
    uploaded = st.file_uploader("Upload bill image (JPG/PNG/TXT)", type=["png", "jpg", "jpeg", "txt"])
with col_cam:
    camera_img = st.camera_input("Or snap a bill photo")

active_file = uploaded or camera_img
extracted_text = ""
filename = ""

if active_file is not None:
    filename = getattr(active_file, "name", "camera_bill.jpg")
    if filename.lower().endswith(".txt"):
        extracted_text = active_file.getvalue().decode("utf-8", errors="ignore")
    else:
        st.image(active_file, caption=f"Preview: {filename}", width=280)
        try:
            import pytesseract
            from PIL import Image
            img = Image.open(active_file)
            extracted_text = pytesseract.image_to_string(img)
        except Exception:
            st.info("Tip: Install `pytesseract` + Tesseract OCR for automatic image text reading, or paste/edit the bill text below.")

raw_text = st.text_area(
    "Extracted / pasted bill text",
    value=extracted_text,
    height=110,
    placeholder="Example:\nCampus Canteen\nMasala Dosa: Rs 65\nCold Coffee: Rs 45\nTotal: Rs 110.00",
)

parsed = nlp_parser.parse_bill_text(raw_text, profile["student_type"], categories) if raw_text.strip() else {
    "merchant": "",
    "amount": 0.0,
    "bill_date": date.today().isoformat(),
    "category": categories[0],
}

with st.form("confirm_bill_form", clear_on_submit=True):
    st.subheader("Verify & Auto-Log Bill")
    c1, c2 = st.columns(2)
    with c1:
        merchant = st.text_input("Merchant / Store", value=parsed["merchant"], placeholder="e.g., Campus Xerox")
        amount = st.number_input("Total Amount (₹)", min_value=0.0, value=float(parsed["amount"]), step=10.0)
    with c2:
        try:
            default_bill_date = date.fromisoformat(parsed["bill_date"])
        except ValueError:
            default_bill_date = date.today()
        bill_date = st.date_input("Bill Date", value=default_bill_date)
        category = st.selectbox("Category / Sector", options=categories, index=categories.index(parsed["category"]) if parsed["category"] in categories else 0)
    auto_add = st.checkbox("Automatically add this bill to my Expenses & deduct from wallet balance", value=True)
    if st.form_submit_button("Save Bill & Track", type="primary", use_container_width=True):
        if not merchant.strip() or amount <= 0:
            st.error("Please enter a valid merchant name and amount > 0.")
        else:
            db.add_bill_and_expense(
                profile_id=profile["id"],
                bill_date=bill_date.isoformat(),
                merchant=merchant,
                category=category,
                amount=amount,
                filename=filename,
                raw_text=raw_text,
                auto_add_expense=auto_add,
                db_path=db_path,
            )
            st.toast(f"Bill saved ({merchant} — ₹{amount:,.0f})!" + (" Added to expenses." if auto_add else ""), icon=":material/receipt_long:")
            st.rerun()

st.divider()
st.subheader("Scanned Bill History")
if bills_df.empty:
    st.info("No bills scanned yet.")
else:
    st.dataframe(
        bills_df[["bill_date", "merchant", "category", "amount", "filename", "added_to_expenses"]],
        use_container_width=True,
        hide_index=True,
    )
