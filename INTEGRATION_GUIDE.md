# PocketPulse Smart Bill Scanner — Setup & Integration Guide

## 1. Install dependencies (NO Tesseract `.exe` needed!)
Open a terminal inside `D:\Coding\Pocketpulse` and run (use `py`, not `python`):

```powershell
py -m pip install -r requirements_ocr.txt
```

(If you use a virtual environment `.venv`, run `.\.venv\Scripts\python.exe -m pip install -r requirements_ocr.txt` instead.)

## 2. Test immediately (standalone)
```powershell
py -m streamlit run bill_scanner_app.py
```
- Upload any receipt photo (`JPG`/`PNG`/`WEBP`) or PDF invoice.
- Verify the **Raw Detected Text**, edit any scanned item row if needed, and click **Save Bill & Add to Expenses**.
- Switch to the **Expenses** tab and **click any expense row** to open all individual scanned items and their prices (plus tax, discount, photo, and raw OCR text).

## 3. Wire into your existing `D:\Coding\Pocketpulse\streamlit_app.py` / `pages.py`
Keep `bill_scanner.py` and `bill_scanner_page.py` in `D:\Coding\Pocketpulse`.

Add 3 lines at the top of `pages.py`:
```python
from bill_scanner import BillDatabase
from bill_scanner_page import render_bill_scanner_tab, render_expenses_tab

BILL_DB = BillDatabase(db_path="pocketpulse.db", upload_dir="uploads/bills")  # safe: uses pp_* tables
```

Then inside your existing Bill Scanner page function:
```python
render_bill_scanner_tab(BILL_DB)
```

And inside your existing Expenses page function (or as a tab next to your existing ledger):
```python
render_expenses_tab(BILL_DB)
```

> All tables created by `BillDatabase` are prefixed `pp_bills`, `pp_bill_items`, and `pp_expenses`, so pointing `db_path` at your existing SQLite file will **not** overwrite or break any existing tables.

## 4. Optional: Better accuracy on crumpled / handwritten bills
In the **Advanced OCR options** expander on the Scan Bill tab, check **Use Gemini Vision API** and paste a `GEMINI_API_KEY` (needs `py -m pip install google-genai`). Leave unchecked to stay 100% free and offline with RapidOCR.
