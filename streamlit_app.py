"""PocketPulse — Student Expense Tracker, Custom Types, Editable Ledger & PDF Monthly Reports."""

from __future__ import annotations

from collections import deque
from datetime import date
from pathlib import Path

import streamlit as st

import core
import db
import pages

APP_DIR = Path(__file__).resolve().parent
_LOGO_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".ico", ".svg"}


def _find_logo_path() -> Path | None:
    """Locate the PocketPulse logo, including 'Pocketpulse logo_2.jpeg' and common variants."""
    found = core.find_logo_path()
    if found and found.is_file():
        return found

    candidates = (
        "assets/pocketpulse_logo.png",
        "pocketpulse_logo.png",
        "assets/Pocketpulse logo_2.jpeg",
        "Pocketpulse logo_2.jpeg",
        "assets/Pocketpulse logo.jpeg",
        "Pocketpulse logo.jpeg",
        "assets/pocketpulse_logo.jpeg",
        "pocketpulse_logo.jpeg",
        "assets/pocketpulse_logo.jpg",
        "pocketpulse_logo.jpg",
        "assets/logo.jpeg",
        "logo.jpeg",
        "assets/logo.jpg",
        "logo.jpg",
        "assets/favicon.png",
        "favicon.png",
        "assets/favicon.ico",
        "favicon.ico",
    )
    bases = (APP_DIR, Path.cwd())
    for base in bases:
        for rel in candidates:
            p = base / rel
            if p.is_file():
                return p

    # Case-insensitive fallback scan for any image file containing "logo"
    for base in bases:
        for folder in (base / "assets", base):
            if not folder.is_dir():
                continue
            files = sorted(
                p for p in folder.iterdir()
                if p.is_file() and p.suffix.lower() in _LOGO_EXTS
            )
            for p in files:
                low = p.name.lower()
                if "pocketpulse" in low and "logo" in low:
                    return p
            for p in files:
                if "logo" in p.name.lower():
                    return p
    return None


def _build_tab_icon(logo_path: Path | None, size: int = 128):
    """Return a clean square RGBA PIL.Image for the browser tab favicon."""
    if not logo_path or not logo_path.is_file():
        return ":material/account_balance_wallet:"

    if logo_path.suffix.lower() == ".svg":
        return str(logo_path)

    try:
        from PIL import Image
    except ImportError:
        return str(logo_path)

    try:
        with Image.open(logo_path) as raw:
            img = raw.convert("RGBA")

        # Strip outer near-black background from opaque JPEGs without touching the navy wallet
        if img.getchannel("A").getextrema() == (255, 255):
            w0, h0 = img.size
            scale = min(1.0, 192 / max(w0, h0))
            if scale < 1.0:
                img = img.resize(
                    (max(1, int(round(w0 * scale))), max(1, int(round(h0 * scale)))),
                    Image.Resampling.LANCZOS,
                )
            w, h = img.size
            px = img.load()
            corners = (px[0, 0], px[w - 1, 0], px[0, h - 1], px[w - 1, h - 1])
            if all(max(c[0], c[1], c[2]) <= 24 for c in corners):
                visited = bytearray(w * h)
                q: deque[tuple[int, int]] = deque()

                def _try_push(x: int, y: int) -> None:
                    idx = y * w + x
                    if visited[idx]:
                        return
                    r, g, b, _ = px[x, y]
                    if max(r, g, b) <= 24:
                        visited[idx] = 1
                        q.append((x, y))

                for x in range(w):
                    _try_push(x, 0)
                    _try_push(x, h - 1)
                for y in range(h):
                    _try_push(0, y)
                    _try_push(w - 1, y)

                while q:
                    cx, cy = q.popleft()
                    r, g, b, _ = px[cx, cy]
                    px[cx, cy] = (r, g, b, 0)
                    if cx > 0:
                        _try_push(cx - 1, cy)
                    if cx + 1 < w:
                        _try_push(cx + 1, cy)
                    if cy > 0:
                        _try_push(cx, cy - 1)
                    if cy + 1 < h:
                        _try_push(cx, cy + 1)

        bbox = img.getbbox()
        if bbox:
            img = img.crop(bbox)

        cw, ch = img.size
        pad = int(round(max(cw, ch) * 0.06))
        side = max(cw, ch) + 2 * pad
        canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        canvas.paste(img, ((side - cw) // 2, (side - ch) // 2), img)
        return canvas.resize((size, size), Image.Resampling.LANCZOS)
    except Exception:
        return str(logo_path)


LOGO_PATH = _find_logo_path()
PAGE_ICON = _build_tab_icon(LOGO_PATH)

st.set_page_config(
    page_title="PocketPulse — Student Money Tracker",
    page_icon=PAGE_ICON,
    layout="wide",
)

core.ensure_session_initialized()
is_dark = st.session_state.get("theme", "dark") == "dark"
st.markdown(
    core.build_pocketpulse_css(dark_mode=is_dark, native_base=core.detect_native_base()),
    unsafe_allow_html=True,
)
st.markdown(core.build_sidebar_toggle_css(LOGO_PATH), unsafe_allow_html=True)

# Render & consume any queued celebratory coin burst right after st.rerun()
burst_html = core.render_coin_burst_html(st.session_state)
if burst_html:
    st.markdown(burst_html, unsafe_allow_html=True)

db_path = core.get_db_path()
profiles = db.list_profiles(db_path)
profile_map = {p["id"]: p for p in profiles}

profile_ids = [p["id"] for p in profiles]
current_idx = (
    profile_ids.index(st.session_state.active_profile_id)
    if st.session_state.active_profile_id in profile_ids
    else 0
)
auth_user = st.session_state.get("auth_user")
active = core.apply_login_name(profile_map[profile_ids[current_idx]])


def _account_container():
    try:
        return st.container(key="pp_account")  # keyed container -> fixed to the top-right via CSS
    except TypeError:  # older Streamlit without container keys
        return st.container()


# ---- Top-right account chip: user details + login / logout + profile switcher ----
with _account_container():
    chip_name = str((auth_user or {}).get("display_name") or active["name"]).split()[0]
    with st.popover(chip_name, icon=":material/account_circle:"):
        st.markdown(
            core.render_account_card_html(
                name=active["name"],
                subtitle=f"{active['student_type']} • {active['college_or_school']}",
                auth_user=auth_user,
            ),
            unsafe_allow_html=True,
        )
        if auth_user:
            if st.button("Log out", use_container_width=True, key="btn_logout", icon=":material/logout:"):
                st.session_state.auth_user = None
                st.rerun()
        else:
            st.caption("Guest mode — login only if you want your data saved safely.")
            if st.button("Login / Save Data (Optional)", icon=":material/login:", use_container_width=True, type="primary", key="btn_login"):
                core.open_login_dialog()
        st.divider()
        selected_id = st.selectbox(
            "Student profile",
            options=profile_ids,
            index=current_idx,
            format_func=lambda pid: (
                core.apply_login_name(profile_map[pid])["name"]
                if pid == st.session_state.active_profile_id
                else profile_map[pid]["name"]
            ),
            key="persona_selector",
        )
        if selected_id != st.session_state.active_profile_id:
            st.session_state.active_profile_id = selected_id
            st.rerun()
        if st.button("New profile", icon=":material/person_add:", use_container_width=True, key="btn_new_profile"):
            core.open_new_profile_dialog()

with st.sidebar:
    st.markdown(
        core.render_brand_logo_html(
            logo_path=LOGO_PATH,
            size=48,
            show_wordmark=True,
            tagline="Smart student money tracker",
            show_logo=False,  # the logo itself is the floating top-left sidebar button
        ),
        unsafe_allow_html=True,
    )
    st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)

    st.markdown("<div class='pp-theme-toggle'>", unsafe_allow_html=True)
    is_dark_now = st.session_state.get("theme", "dark") == "dark"
    toggle_label = ":material/light_mode: Switch to Light mode" if is_dark_now else ":material/dark_mode: Switch to Dark mode"
    if st.button(toggle_label, key="btn_theme_toggle", use_container_width=True):
        st.session_state.theme = "light" if is_dark_now else "dark"
        st.rerun()
    st.markdown("</div>", unsafe_allow_html=True)


    with st.expander("Wallet setup", icon=":material/tune:"):
        with st.form("wallet_update_form"):
            new_bal = st.number_input(
                "Current balance (₹)",
                min_value=0.0,
                value=float(active["current_balance"]),
                step=50.0,
                key="sidebar_balance",
            )
            new_budget = st.number_input(
                "Monthly budget (₹)",
                min_value=100.0,
                value=float(active["monthly_budget"]),
                step=100.0,
                key="sidebar_budget",
            )
            new_min_budget = st.number_input(
                "Minimum spend alert limit (₹)",
                min_value=0.0,
                value=float(active.get("min_budget") or 0.0),
                step=100.0,
                key="sidebar_min_budget",
                help="Triggers a Budget Alert once monthly spend crosses this limit. Set 0 to disable.",
            )
            new_allow_date = st.date_input(
                "Next pocket money date",
                value=date.fromisoformat(active["next_allowance_date"]),
                key="sidebar_allow_date",
            )
            new_allow_amt = st.number_input(
                "Expected amount (₹)",
                min_value=0.0,
                value=float(active["next_allowance_amount"]),
                step=100.0,
                key="sidebar_allow_amt",
            )
            if st.form_submit_button("Save wallet", type="primary", use_container_width=True):
                db.update_profile_wallet(
                    active["id"],
                    new_bal,
                    new_budget,
                    new_allow_date.isoformat(),
                    new_allow_amt,
                    min_budget=new_min_budget,
                    db_path=db_path,
                )
                st.toast("Wallet updated", icon=":material/check_circle:")
                st.rerun()

PAGE_SUBTITLES = {
    "Overview": "Balance, safe daily cap, alerts & recent spend",
    "Scan Bills": "Auto-OCR bills, split items & file by expense type",
    "Coupons & Expiry": "3-2-1 day expiry alerts so discounts never go unused",
    "Autopay Reminders": "Track mandates & free-trial traps before debits hit",
    "Monthly Report": "Sector charts, budget usage & PDF export",
    "Runway Predictor": "Simulate daily cuts & extra cash on your survival runway",
    "Expenses & Splits": "Search, edit, custom types & friend split ledger",
}

page = st.navigation(
    [
        st.Page(pages.render_dashboard, title="Overview", icon=":material/home:", url_path="overview", default=True),
        st.Page(pages.render_bill_scanner, title="Scan Bills", icon=":material/document_scanner:", url_path="scan-bills"),
        st.Page(pages.render_coupons, title="Coupons & Expiry", icon=":material/confirmation_number:", url_path="coupons"),
        st.Page(pages.render_autopay_radar, title="Autopay Reminders", icon=":material/notifications_active:", url_path="autopay"),
        st.Page(pages.render_monthly_report, title="Monthly Report", icon=":material/pie_chart:", url_path="monthly-report"),
        st.Page(pages.render_predictor_lab, title="Runway Predictor", icon=":material/timeline:", url_path="runway-predictor"),
        st.Page(pages.render_ledger_udhaar, title="Expenses & Splits", icon=":material/receipt_long:", url_path="expenses-splits"),
    ],
    position="sidebar",
)

st.markdown(
    core.render_page_header_html(
        page.title,
        subtitle=PAGE_SUBTITLES.get(page.title, "Smart student money tracker"),
        logo_path=LOGO_PATH,
    ),
    unsafe_allow_html=True,
)
with st.sidebar:
    core.render_sidebar_toggle_script()

page.run()
