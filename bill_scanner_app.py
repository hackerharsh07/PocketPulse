"""
Standalone PocketPulse Bill Scanner & Itemized Expenses App
Run inside D:\Coding\Pocketpulse:
    py -m streamlit run bill_scanner_app.py
"""

import streamlit as st
from bill_scanner import BillDatabase
from bill_scanner_page import render_bill_scanner_tab, render_expenses_tab

st.set_page_config(
    page_title="PocketPulse — Smart Bill Scanner",
    page_icon="🧾",
    layout="wide",
)

# Default standalone DB (or pass your existing PocketPulse SQLite file, e.g. "pocketpulse.db")
db = BillDatabase(db_path="pocketpulse_bills.db", upload_dir="uploads/bills")

st.title("PocketPulse — Auto Bill Scanner & Expenses")
tab_scan, tab_exp = st.tabs(["Scan Bill", "Expenses (Click to View Items)"])

with tab_scan:
    render_bill_scanner_tab(db)

with tab_exp:
    render_expenses_tab(db)
