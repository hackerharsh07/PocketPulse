"""PocketPulse core logic — parser, runway predictor, reminder engine, PDF report builder, and UI helpers."""

from __future__ import annotations

import base64
import calendar
import html
import io
import mimetypes
import os
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

import numpy as np
import pandas as pd
import streamlit as st

import db

APP_DIR = Path(__file__).resolve().parent

# ==============================================================================
# 1. Expense & Scanned Bill Text Parsing (formerly nlp_parser.py)
# ==============================================================================

KEYWORD_CATEGORY_MAP: list[tuple[tuple[str, ...], str, bool]] = [
    (("zomato", "swiggy", "pizza", "burger", "maggi", "zepto", "blinkit", "midnight"), "Late Night Food", True),
    (("chai", "tea", "coffee", "tapri", "samosa", "vada", "puff", "snacks", "ice cream", "momos"), "Chai & Snacks", False),
    (("mess", "canteen", "thali", "lunch", "dinner", "breakfast", "dosa", "poha"), "Mess & Canteen", False),
    (("xerox", "print", "bind", "manual", "book", "stationery", "pen", "notebook", "coaching", "lab"), "Xerox & Lab/Books", False),
    (("auto", "rickshaw", "bus", "metro", "cab", "uber", "ola", "petrol", "fuel", "train"), "Auto & Travel", False),
    (("wifi", "wi-fi", "hostel", "rent", "electricity"), "Hostel & Wi-Fi", False),
    (("spotify", "netflix", "prime", "youtube", "jio", "airtel", "recharge", "chatgpt", "claude"), "Subscriptions & Apps", False),
    (("fest", "movie", "party", "club", "outing", "hangout", "game"), "Fest & Social", True),
]

SCHOOL_CATEGORY_FALLBACK = {
    "Mess & Canteen": "School Canteen",
    "Chai & Snacks": "Snacks & Cold Coffee",
    "Late Night Food": "Snacks & Cold Coffee",
    "Xerox & Lab/Books": "Books & Stationery",
    "Auto & Travel": "Bus / Auto Travel",
    "Fest & Social": "Games & Hangouts",
}

_NON_PERSON_WITH_WORDS = {
    "cheese", "butter", "milk", "extra", "sugar", "ice", "rice", "roti", "naan",
    "dal", "sauce", "dip", "fries", "coke", "pepsi", "tea", "coffee", "water",
    "chutney", "salad", "topping", "addon", "delivery", "tip", "tax", "gst",
    "discount", "coupon", "cash", "upi", "card", "friend", "friends", "family",
    "gpay", "phonepe", "paytm", "paneer", "egg", "eggs", "chicken", "veg",
}

_CURRENCY_PREFIX_RE = re.compile(
    r"(?:₹|\brs\.?\s*|\binr\s+|\brupees?\s+)(\d+(?:,\d{3})*(?:\.\d{1,2})?)(?=\s|$|[,;./\-])",
    flags=re.IGNORECASE,
)
_CURRENCY_SUFFIX_RE = re.compile(
    r"(?<![\w.])(\d+(?:,\d{3})*(?:\.\d{1,2})?)\s*(?:rs\.?|rupees?|inr|/-|₹)(?=\s|$|[,;.])",
    flags=re.IGNORECASE,
)
_STANDALONE_NUM_RE = re.compile(
    r"(?<![\w₹.])(\d+(?:,\d{3})*(?:\.\d{1,2})?)(?![\w])"
)
_UNIT_FOLLOW_RE = re.compile(
    r"^\s*(?:pk|pack|packs|pcs|pc|kg|g|gm|gms|ml|l|ltr|x|person|people|mins?|hr|hrs)\b",
    re.IGNORECASE,
)


def _kw_match(text: str, kw: str) -> bool:
    return bool(re.search(r"\b" + re.escape(kw) + r"\b", text, flags=re.IGNORECASE))


@dataclass(frozen=True)
class ParsedExpense:
    title: str
    amount: float | None
    category: str
    payment_mode: str
    time_of_day: str
    is_impulse: bool
    split_with: str | None = None


def parse_quick_expense(text: str, student_type: str, available_categories: list[str]) -> ParsedExpense:
    """Parse natural 1-line expense entries like '18rs samosa with harsh' or 'chai 30 cash'."""
    raw = " ".join(text.strip().split())
    lower = raw.lower()

    amount: float | None = None
    amt_span: tuple[int, int] | None = None

    m = _CURRENCY_PREFIX_RE.search(raw) or _CURRENCY_SUFFIX_RE.search(raw)
    if m:
        amount = float(m.group(1).replace(",", ""))
        amt_span = m.span()
    else:
        candidates = []
        for cand in _STANDALONE_NUM_RE.finditer(raw):
            after = raw[cand.end():cand.end() + 12]
            if _UNIT_FOLLOW_RE.match(after):
                continue
            candidates.append(cand)
        if not candidates:
            candidates = list(_STANDALONE_NUM_RE.finditer(raw))
        if candidates:
            pick = candidates[-1]
            amount = float(pick.group(1).replace(",", ""))
            amt_span = pick.span()

    cleaned_title = (raw[:amt_span[0]] + " " + raw[amt_span[1]:]).strip() if amt_span is not None else raw

    payment_mode = "UPI"
    if re.search(r"\bcash\b", lower):
        payment_mode = "Cash"
        cleaned_title = re.sub(r"\b(?:by|via|in)?\s*cash\b", " ", cleaned_title, flags=re.IGNORECASE)
    elif re.search(r"\b(?:card|debit|credit)\b", lower):
        payment_mode = "Card"
        cleaned_title = re.sub(r"\b(?:by|via|on)?\s*(?:debit|credit)?\s*card\b", " ", cleaned_title, flags=re.IGNORECASE)
    elif re.search(r"\b(?:upi|gpay|phonepe|paytm)\b", lower):
        payment_mode = "UPI"
        cleaned_title = re.sub(r"\b(?:by|via|on)?\s*(?:upi|gpay|phonepe|paytm)\b", " ", cleaned_title, flags=re.IGNORECASE)

    split_with: str | None = None
    with_match = re.search(
        r"\bwith\s+([A-Za-z][A-Za-z.'-]*(?:\s+(?:and|&)\s+[A-Za-z][A-Za-z.'-]*)?)\s*$",
        cleaned_title.strip(" -–,"),
        flags=re.IGNORECASE,
    )
    if with_match:
        who_raw = with_match.group(1).strip()
        first_word = who_raw.split()[0].lower()
        if first_word not in _NON_PERSON_WITH_WORDS:
            split_with = " ".join(
                w.lower() if w.lower() in ("and", "&") else (w[0].upper() + w[1:])
                for w in who_raw.split()
            )
            cleaned_title = cleaned_title[:with_match.start()].strip()

    time_of_day = "Afternoon"
    if any(_kw_match(lower, k) for k in ("morning", "breakfast", "poha")):
        time_of_day = "Morning"
    elif any(_kw_match(lower, k) for k in ("night", "midnight", "late", "zomato", "swiggy", "maggi", "tonight")):
        time_of_day = "Late Night"
    elif any(_kw_match(lower, k) for k in ("evening", "dinner", "movie", "snacks", "snack")):
        time_of_day = "Evening"

    stripped_slot = re.sub(
        r"\b(?:late\s+night|midnight|morning|afternoon|evening|tonight)\b",
        " ",
        cleaned_title,
        flags=re.IGNORECASE,
    )
    stripped_slot = " ".join(stripped_slot.split()).strip(" -–,")
    if stripped_slot:
        cleaned_title = stripped_slot

    cleaned_title = re.sub(r"\b(?:spent|paid|bought)\b", " ", cleaned_title, flags=re.IGNORECASE)
    cleaned_title = " ".join(cleaned_title.split()).strip(" -–,:;.")
    cleaned_title = re.sub(r"^(?:for|at|on|of)\s+", "", cleaned_title, flags=re.IGNORECASE).strip(" -–,:;.")
    cleaned_title = re.sub(r"\s+(?:for|at|on|of)$", "", cleaned_title, flags=re.IGNORECASE).strip(" -–,:;.")

    matched_cat = available_categories[0] if available_categories else "Chai & Snacks"
    is_impulse = False
    keyword_matched = False
    for keywords, cat, impulse_flag in KEYWORD_CATEGORY_MAP:
        if any(_kw_match(lower, kw) for kw in keywords):
            if student_type == "School Student":
                cat = SCHOOL_CATEGORY_FALLBACK.get(cat, cat)
            if cat in available_categories:
                matched_cat = cat
                keyword_matched = True
            else:
                for cand in available_categories:
                    if any(part in cand.lower() for part in cat.lower().split()):
                        matched_cat = cand
                        keyword_matched = True
                        break
            is_impulse = impulse_flag
            break

    if available_categories:
        for cand in available_categories:
            if len(cand) >= 3 and _kw_match(lower, cand):
                matched_cat = cand
                keyword_matched = True
                break

    if not keyword_matched and not available_categories:
        matched_cat = "Chai & Snacks"

    title = cleaned_title.strip() or raw or "Quick expense"
    title = title[0].upper() + title[1:] if len(title) > 1 else title.upper()
    return ParsedExpense(
        title=title,
        amount=amount,
        category=matched_cat,
        payment_mode=payment_mode,
        time_of_day=time_of_day,
        is_impulse=is_impulse,
        split_with=split_with,
    )


def parse_bill_text(raw_text: str, student_type: str, available_categories: list[str]) -> dict[str, Any]:
    """Extract merchant, total amount, date, and category from OCR/pasted bill text."""
    lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
    merchant = lines[0][:40] if lines else "Campus Store"

    amount = 0.0
    total_patterns = [
        r"(?:grand\s*total|total\s*amount|net\s*payable|total|amount)\s*[:\-=]?\s*(?:₹|rs\.?|inr)?\s*(\d+(?:,\d{3})*(?:\.\d{1,2})?)",
        r"(?:₹|rs\.?)\s*(\d+(?:,\d{3})*(?:\.\d{1,2})?)",
    ]
    for pat in total_patterns:
        matches = re.findall(pat, raw_text, flags=re.IGNORECASE)
        if matches:
            nums = [float(m.replace(",", "")) for m in matches]
            amount = max(nums)
            break

    bill_date = date.today().isoformat()
    date_match = re.search(r"(\d{4}-\d{2}-\d{2})", raw_text)
    if date_match:
        bill_date = date_match.group(1)

    parsed = parse_quick_expense(raw_text, student_type, available_categories)
    return {
        "merchant": merchant,
        "amount": amount,
        "bill_date": bill_date,
        "category": parsed.category,
    }


# ==============================================================================
# 2. Burn Rate, Runway Forecasting & Spend DNA (formerly predictor.py)
# ==============================================================================

@dataclass(frozen=True)
class BurnStats:
    simple_daily_avg: float
    ewma_daily_burn: float
    weekday_avg: float
    weekend_avg: float
    weekend_multiplier: float
    total_30d_spend: float
    active_days: int
    daily_series: pd.DataFrame


@dataclass(frozen=True)
class RunwayForecast:
    naive_days: int
    smart_runway_days: int
    survives_full_horizon: bool
    crash_date: date | None
    days_to_allowance: int
    upcoming_autopay_before_allowance: float
    upcoming_7d: float
    safe_daily_cap: float
    projected_balance_at_allowance: float
    risk_level: str
    daily_curve: pd.DataFrame


def compute_daily_burn(expenses_df: pd.DataFrame, reference_date: date | None = None) -> BurnStats:
    today = reference_date or date.today()
    window_start = today - timedelta(days=29)
    date_index = pd.date_range(window_start, today, freq="D")

    if expenses_df.empty:
        empty_series = pd.DataFrame({"date": date_index.date, "spend": 0.0})
        return BurnStats(0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0, empty_series)

    df = expenses_df.copy()
    df["parsed_date"] = pd.to_datetime(df["date"]).dt.date
    recent = df[(df["parsed_date"] >= window_start) & (df["parsed_date"] <= today)]

    if recent.empty:
        empty_series = pd.DataFrame({"date": date_index.date, "spend": 0.0})
        return BurnStats(0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0, empty_series)

    first_day = max(window_start, min(recent["parsed_date"]))
    active_range = pd.date_range(first_day, today, freq="D")
    daily_grouped = recent.groupby("parsed_date")["amount"].sum()
    daily_vals = pd.Series([float(daily_grouped.get(d.date(), 0.0)) for d in active_range], index=active_range)

    simple_avg = float(daily_vals.mean())
    ewma_burn = float(daily_vals.ewm(halflife=7, min_periods=1).mean().iloc[-1])
    blended_burn = 0.65 * ewma_burn + 0.35 * simple_avg

    weekday_mask = active_range.weekday < 5
    weekend_mask = active_range.weekday >= 5
    weekday_avg = float(daily_vals[weekday_mask].mean()) if weekday_mask.any() else simple_avg
    weekend_avg = float(daily_vals[weekend_mask].mean()) if weekend_mask.any() else simple_avg

    weekend_mult = (
        float(np.clip(weekend_avg / weekday_avg, 0.7, 2.2))
        if weekday_avg > 1.0 and weekend_mask.any()
        else 1.0
    )
    full_series = pd.DataFrame(
        {"date": date_index.date, "spend": [float(daily_grouped.get(d.date(), 0.0)) for d in date_index]}
    )

    return BurnStats(
        simple_daily_avg=round(simple_avg, 2),
        ewma_daily_burn=round(blended_burn, 2),
        weekday_avg=round(weekday_avg, 2),
        weekend_avg=round(weekend_avg, 2),
        weekend_multiplier=round(weekend_mult, 2),
        total_30d_spend=round(float(recent["amount"].sum()), 2),
        active_days=len(active_range),
        daily_series=full_series,
    )


def _expand_autopay_occurrences(
    autopays_df: pd.DataFrame,
    start_date: date,
    horizon_days: int,
    skip_autopay_ids: set[int] | None = None,
) -> dict[date, list[tuple[str, float]]]:
    schedule: dict[date, list[tuple[str, float]]] = {}
    if autopays_df.empty:
        return schedule
    skip_ids = skip_autopay_ids or set()
    end_date = start_date + timedelta(days=horizon_days)
    step_map = {"Weekly": 7, "Monthly": 30, "Quarterly": 90, "Yearly": 365}

    for _, row in autopays_df.iterrows():
        if not bool(row.get("is_active", True)):
            continue
        if int(row["id"]) in skip_ids:
            continue
        due = date.fromisoformat(str(row["next_due_date"])[:10])
        step = step_map.get(str(row.get("frequency", "Monthly")), 30)
        amount = float(row["amount"])
        name = str(row["name"])
        if due < start_date:
            schedule.setdefault(start_date, []).append((f"{name} (Overdue)", amount))
            due = due + timedelta(days=step)
        while due <= end_date:
            if due >= start_date:
                schedule.setdefault(due, []).append((name, amount))
            due = due + timedelta(days=step)
    return schedule


def simulate_runway(
    current_balance: float,
    burn: BurnStats,
    autopays_df: pd.DataFrame,
    next_allowance_date: date,
    reference_date: date | None = None,
    horizon_days: int = 60,
    skip_autopay_ids: set[int] | None = None,
    daily_cut: float = 0.0,
    extra_cash: float = 0.0,
) -> RunwayForecast:
    today = reference_date or date.today()
    effective_balance = max(0.0, float(current_balance) + float(extra_cash))
    base_burn = max(0.0, burn.ewma_daily_burn - float(daily_cut))
    norm_factor = 7.0 / (5.0 + 2.0 * burn.weekend_multiplier)
    weekday_burn = base_burn * norm_factor
    weekend_burn = base_burn * norm_factor * burn.weekend_multiplier

    naive_rate = max(burn.simple_daily_avg - float(daily_cut), 0.0)
    naive_days = int(effective_balance // naive_rate) if naive_rate > 0 else horizon_days
    autopay_calendar = _expand_autopay_occurrences(autopays_df, today, horizon_days, skip_autopay_ids)

    days_to_allowance = max(1, (next_allowance_date - today).days)
    upcoming_before_allowance = sum(
        sum(a for _, a in items) for d, items in autopay_calendar.items() if today <= d < next_allowance_date
    )
    upcoming_7d = sum(
        sum(a for _, a in items) for d, items in autopay_calendar.items() if today <= d <= today + timedelta(days=7)
    )

    running_smart = effective_balance
    running_naive = effective_balance
    smart_runway_days = horizon_days
    survives_full = True
    crash_date: date | None = None
    projected_at_allowance = effective_balance

    rows: list[dict[str, Any]] = []
    for offset in range(horizon_days + 1):
        sim_date = today + timedelta(days=offset)
        day_autopays = autopay_calendar.get(sim_date, [])
        autopay_amt = sum(a for _, a in day_autopays)
        autopay_lbl = ", ".join(f"{n} (₹{a:.0f})" for n, a in day_autopays)
        if offset > 0:
            daily_var = weekend_burn if sim_date.weekday() >= 5 else weekday_burn
            running_smart -= daily_var + autopay_amt
            running_naive -= naive_rate
        else:
            running_smart -= autopay_amt
        if sim_date == next_allowance_date:
            projected_at_allowance = running_smart
        if survives_full and running_smart <= 0:
            survives_full = False
            smart_runway_days = offset
            crash_date = sim_date
        rows.append(
            {
                "date": sim_date.isoformat(),
                "Smart Projected (₹)": round(max(0.0, running_smart), 0),
                "Naive Avg (₹)": round(max(0.0, running_naive), 0),
                "Autopay Due (₹)": round(autopay_amt, 0),
                "Autopay Item": autopay_lbl,
            }
        )

    if next_allowance_date > today + timedelta(days=horizon_days):
        projected_at_allowance = running_smart

    spendable_cash = effective_balance - upcoming_before_allowance
    safe_daily_cap = max(0.0, spendable_cash / days_to_allowance)
    if smart_runway_days < min(5, days_to_allowance) or spendable_cash < 0:
        risk_level = "Critical"
    elif smart_runway_days < days_to_allowance or safe_daily_cap < (base_burn * 0.85):
        risk_level = "Watch"
    else:
        risk_level = "Healthy"

    return RunwayForecast(
        naive_days=naive_days,
        smart_runway_days=smart_runway_days,
        survives_full_horizon=survives_full,
        crash_date=crash_date,
        days_to_allowance=days_to_allowance,
        upcoming_autopay_before_allowance=round(upcoming_before_allowance, 2),
        upcoming_7d=round(upcoming_7d, 2),
        safe_daily_cap=round(safe_daily_cap, 0),
        projected_balance_at_allowance=round(projected_at_allowance, 0),
        risk_level=risk_level,
        daily_curve=pd.DataFrame(rows),
    )


def analyze_student_dna(
    expenses_df: pd.DataFrame,
    autopays_df: pd.DataFrame,
    forecast: RunwayForecast,
    burn: BurnStats,
) -> dict[str, Any]:
    total_spend = float(expenses_df["amount"].sum()) if not expenses_df.empty else 0.0
    if not expenses_df.empty:
        micro_df = expenses_df[expenses_df["amount"] <= 100.0]
        micro_total, micro_count = float(micro_df["amount"].sum()), int(len(micro_df))
        micro_pct = (micro_total / total_spend * 100.0) if total_spend > 0 else 0.0
        night_df = expenses_df[(expenses_df["time_of_day"] == "Late Night") | (expenses_df["is_impulse"])]
        night_total = float(night_df["amount"].sum())
        night_pct = (night_total / total_spend * 100.0) if total_spend > 0 else 0.0
    else:
        micro_total, micro_count, micro_pct, night_total, night_pct = 0.0, 0, 0.0, 0.0, 0.0

    active_ap = autopays_df[autopays_df["is_active"]] if not autopays_df.empty else autopays_df
    traps = active_ap[active_ap["is_trial_trap"]] if not active_ap.empty else active_ap
    trap_total = float(traps["amount"].sum()) if not traps.empty else 0.0

    freq_mult = {"Weekly": 52, "Monthly": 12, "Quarterly": 4, "Yearly": 1}
    annual_sub_cost = (
        sum(float(r["amount"]) * freq_mult.get(str(r["frequency"]), 12) for _, r in active_ap.iterrows())
        if not active_ap.empty
        else 0.0
    )

    tips: list[dict[str, str]] = []
    if trap_total > 0 and burn.ewma_daily_burn > 0:
        gain_days = int(round(trap_total / max(burn.ewma_daily_burn, 1.0)))
        tips.append(
            {
                "severity": "error",
                "title": f"Trial-to-Paid Trap Detected (₹{trap_total:,.0f})",
                "detail": f"Canceling active free-trial traps frees ₹{trap_total:,.0f} immediately (+{gain_days} extra survival days).",
            }
        )
    if forecast.safe_daily_cap < burn.ewma_daily_burn and burn.ewma_daily_burn > 0:
        cut_needed = burn.ewma_daily_burn - forecast.safe_daily_cap
        tips.append(
            {
                "severity": "warning",
                "title": f"Trim daily spend by ₹{cut_needed:,.0f}/day",
                "detail": f"Current burn is ₹{burn.ewma_daily_burn:,.0f}/day, while safe cap before next allowance is ₹{forecast.safe_daily_cap:,.0f}/day.",
            }
        )
    if not tips:
        tips.append(
            {
                "severity": "success",
                "title": "Runway looks healthy!",
                "detail": "Your current balance comfortably covers upcoming daily spend.",
            }
        )

    return {
        "micro_total": round(micro_total, 0),
        "micro_count": micro_count,
        "micro_pct": round(micro_pct, 1),
        "night_total": round(night_total, 0),
        "night_pct": round(night_pct, 1),
        "trap_total": round(trap_total, 0),
        "trap_count": int(len(traps)) if not traps.empty else 0,
        "annual_sub_cost": round(annual_sub_cost, 0),
        "tips": tips,
    }


def build_savings_opportunities(
    *,
    profile: dict[str, Any],
    burn: BurnStats,
    forecast: RunwayForecast,
    autopays_df: pd.DataFrame,
    expenses_df: pd.DataFrame,
    owed_to_me: float,
    next_allowance_date: date,
) -> list[dict[str, Any]]:
    """Build 'tap to apply' money-saving cards for the Runway Predictor: each shows
    rupees saved and the extra survival days it buys, computed via simulate_runway."""
    base_days = forecast.smart_runway_days
    current_balance = float(profile["current_balance"])
    opportunities: list[dict[str, Any]] = []

    def _gain(**kwargs: Any) -> int:
        sim = simulate_runway(
            current_balance=current_balance,
            burn=burn,
            autopays_df=autopays_df,
            next_allowance_date=next_allowance_date,
            **kwargs,
        )
        return max(0, sim.smart_runway_days - base_days)

    # 1) Cancel active free-trial / subscription traps
    if not autopays_df.empty:
        active_ap = autopays_df[autopays_df["is_active"]]
        traps = active_ap[active_ap["is_trial_trap"]] if not active_ap.empty else active_ap
        for _, row in traps.sort_values("amount", ascending=False).head(2).iterrows():
            ap_id = int(row["id"])
            amt = float(row["amount"])
            name = str(row["name"])
            due = str(row.get("next_due_date", ""))[:10]
            gain_days = _gain(skip_autopay_ids={ap_id})
            opportunities.append(
                {
                    "key": f"skip_ap_{ap_id}",
                    "icon": "🤖",
                    "title": f"Cancel {name} trial/subscription",
                    "detail": f"Saves {format_inr(amt)} on {due}",
                    "save_amount": amt,
                    "extra_days": gain_days,
                    "kind": "skip_autopay",
                    "autopay_id": ap_id,
                }
            )

    # 2) Trim daily variable spend
    if burn.ewma_daily_burn > 10:
        cut = round(min(50.0, max(10.0, burn.ewma_daily_burn * 0.2)), -1) or 10.0
        gain_days = _gain(daily_cut=cut)
        opportunities.append(
            {
                "key": "cut_daily",
                "icon": "🧋",
                "title": f"Spend {format_inr(cut)} less/day",
                "detail": "Skip one small extra purchase a day (chai, snacks, delivery fees)",
                "save_amount": cut,
                "extra_days": gain_days,
                "kind": "cut_daily",
                "cut_amount": cut,
            }
        )

    # 3) Collect money owed to you (udhaar)
    if owed_to_me > 0:
        gain_days = _gain(extra_cash=owed_to_me)
        opportunities.append(
            {
                "key": "collect_udhaar",
                "icon": "🤝",
                "title": "Collect udhaar from friends",
                "detail": f"Friends owe you {format_inr(owed_to_me)}",
                "save_amount": owed_to_me,
                "extra_days": gain_days,
                "kind": "collect_udhaar",
                "amount": owed_to_me,
            }
        )

    # 4) Biggest non-essential spend category — suggest trimming it
    if not expenses_df.empty:
        cat_sums = expenses_df.groupby("category")["amount"].sum().sort_values(ascending=False)
        if not cat_sums.empty:
            top_cat = str(cat_sums.index[0])
            top_amt = float(cat_sums.iloc[0])
            # Rough daily-equivalent saving if the category spend were halved over the 30-day window
            per_day_save = round(top_amt / 60.0, -1) or 10.0
            if per_day_save >= 5 and not any(o["kind"] == "cut_daily" and o.get("cut_amount") == per_day_save for o in opportunities):
                gain_days = _gain(daily_cut=per_day_save)
                opportunities.append(
                    {
                        "key": f"trim_cat_{top_cat}",
                        "icon": "📉",
                        "title": f"Cut {top_cat} spend in half",
                        "detail": f"Your biggest category — {format_inr(top_amt)} in the last 30 days",
                        "save_amount": per_day_save,
                        "extra_days": gain_days,
                        "kind": "cut_daily",
                        "cut_amount": per_day_save,
                    }
                )

    opportunities.sort(key=lambda o: o["extra_days"], reverse=True)
    return opportunities[:5]


# ==============================================================================
# 3. Session State, Daily 3-2-1 Reminder Engine & UI Helpers (formerly ui_state.py)
# ==============================================================================

def get_db_path() -> str:
    return str(st.session_state.get("db_path", db.DEFAULT_DB_PATH))


def ensure_session_initialized() -> None:
    db_path = get_db_path()
    db.init_db(db_path)
    if "active_profile_id" not in st.session_state:
        profiles = db.list_profiles(db_path)
        st.session_state.active_profile_id = profiles[0]["id"] if profiles else 1
    if "auth_user" not in st.session_state:
        st.session_state.auth_user = None
    if "login_prompt_dismissed" not in st.session_state:
        st.session_state.login_prompt_dismissed = False
    if "theme" not in st.session_state:
        st.session_state.theme = "dark"


def apply_login_name(profile: dict[str, Any]) -> dict[str, Any]:
    """When someone is logged in, greet them by the name they signed in with (display only, DB untouched)."""
    user = st.session_state.get("auth_user")
    shown = str((user or {}).get("display_name") or "").strip()
    if not shown:
        return profile
    out = dict(profile)
    out["name"] = shown
    return out


def load_active_bundle() -> dict[str, Any]:
    db_path = get_db_path()
    profile_id = int(st.session_state.active_profile_id)
    profile = apply_login_name(db.get_profile(profile_id, db_path))
    categories = db.list_categories(profile_id, db_path)
    category_names = [c["name"] for c in categories] if categories else list(
        db.STUDENT_CATEGORIES.get(profile["student_type"], db.STUDENT_CATEGORIES["Engineering Hosteller"])
    )
    category_colors = {c["name"]: c["color"] for c in categories}
    expenses_df = db.get_expenses_df(profile_id, db_path)
    autopays_df = db.get_autopays_df(profile_id, db_path)
    udhaar_df = db.get_udhaar_df(profile_id, db_path)
    coupons_df = db.get_coupons_df(profile_id, db_path)
    bills_df = db.get_bills_df(profile_id, db_path)

    burn = compute_daily_burn(expenses_df)
    next_allowance = date.fromisoformat(profile["next_allowance_date"])
    forecast = simulate_runway(
        current_balance=float(profile["current_balance"]),
        burn=burn,
        autopays_df=autopays_df,
        next_allowance_date=next_allowance,
    )
    dna = analyze_student_dna(expenses_df, autopays_df, forecast, burn)

    pending_udhaar = udhaar_df[udhaar_df["status"] == "Pending"] if not udhaar_df.empty else pd.DataFrame()
    owed_to_me = (
        float(pending_udhaar[pending_udhaar["direction"] == "owed_to_me"]["amount"].sum())
        if not pending_udhaar.empty
        else 0.0
    )
    i_owe = (
        float(pending_udhaar[pending_udhaar["direction"] == "i_owe"]["amount"].sum())
        if not pending_udhaar.empty
        else 0.0
    )

    return {
        "db_path": db_path,
        "profile": profile,
        "categories": categories,
        "category_names": category_names,
        "category_colors": category_colors,
        "expenses_df": expenses_df,
        "autopays_df": autopays_df,
        "udhaar_df": udhaar_df,
        "coupons_df": coupons_df,
        "bills_df": bills_df,
        "burn": burn,
        "forecast": forecast,
        "dna": dna,
        "owed_to_me": owed_to_me,
        "i_owe": i_owe,
        "net_udhaar": owed_to_me - i_owe,
    }


def _daily_countdown_label(days_left: int) -> str:
    if days_left < 0:
        return f"Overdue by {abs(days_left)} day(s)"
    if days_left == 0:
        return "Due TODAY! (Final reminder)"
    if days_left == 1:
        return "1 day left — Daily reminder (Day 1)"
    if days_left == 2:
        return "2 days left — Daily reminder (Day 2)"
    if days_left == 3:
        return "3 days left — Daily reminder (Day 3)"
    return f"In {days_left} days"


def get_daily_reminders(bundle: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect budget alerts plus ALL daily reminders starting 3 days before due date."""
    today = date.today()
    reminders: list[dict[str, Any]] = []

    profile = bundle.get("profile") or {}
    min_budget = float(profile.get("min_budget") or 0.0)
    if min_budget > 0:
        expenses_df = bundle.get("expenses_df")
        cur_ym = today.strftime("%Y-%m")
        month_spend = 0.0
        if expenses_df is not None and not expenses_df.empty:
            exp_ym = expenses_df["date"].astype(str).str.slice(0, 7)
            month_spend = float(expenses_df.loc[exp_ym == cur_ym, "amount"].sum())
        if month_spend >= min_budget:
            over_amt = month_spend - min_budget
            detail_msg = (
                f"Spent {format_inr(month_spend)} this month (alert limit {format_inr(min_budget)}"
                + (f", over by {format_inr(over_amt)}" if over_amt > 0.5 else ", limit reached")
                + ")."
            )
            reminders.append(
                {
                    "kind": "Budget Alert",
                    "title": "Monthly Spending Limit Crossed!",
                    "detail": detail_msg,
                    "days_left": -999,
                    "due_date": today.isoformat(),
                    "badge": "OVER LIMIT" if over_amt > 0.5 else "LIMIT REACHED",
                    "severity": "danger",
                }
            )
        elif month_spend >= min_budget * 0.85:
            left_amt = min_budget - month_spend
            reminders.append(
                {
                    "kind": "Budget Alert",
                    "title": "Approaching Your Spending Alert Limit",
                    "detail": (
                        f"Spent {format_inr(month_spend)} of {format_inr(min_budget)} "
                        f"({format_inr(left_amt)} buffer left)."
                    ),
                    "days_left": -500,
                    "due_date": today.isoformat(),
                    "badge": "NEAR LIMIT",
                    "severity": "warn",
                }
            )

    autopays_df = bundle["autopays_df"]
    if not autopays_df.empty:
        for _, row in autopays_df.iterrows():
            if not bool(row["is_active"]):
                continue
            due = date.fromisoformat(str(row["next_due_date"])[:10])
            days_left = (due - today).days
            if days_left <= 3:
                reminders.append(
                    {
                        "kind": "Autopay",
                        "title": str(row["name"]),
                        "detail": f"₹{float(row['amount']):,.0f} via {row['payment_app']}",
                        "days_left": days_left,
                        "due_date": due.isoformat(),
                        "badge": _daily_countdown_label(days_left),
                    }
                )

    coupons_df = bundle["coupons_df"]
    if not coupons_df.empty:
        for _, row in coupons_df.iterrows():
            if str(row["status"]) != "Active":
                continue
            exp = date.fromisoformat(str(row["expiry_date"])[:10])
            days_left = (exp - today).days
            if days_left <= 3:
                reminders.append(
                    {
                        "kind": "Coupon",
                        "title": f"{row['code']} ({row['platform']})",
                        "detail": str(row["discount_info"]),
                        "days_left": days_left,
                        "due_date": exp.isoformat(),
                        "badge": _daily_countdown_label(days_left),
                    }
                )

    udhaar_df = bundle["udhaar_df"]
    if not udhaar_df.empty:
        for _, row in udhaar_df.iterrows():
            if str(row["status"]) != "Pending":
                continue
            due = date.fromisoformat(str(row["due_date"])[:10])
            days_left = (due - today).days
            if days_left <= 3:
                who = str(row["person_name"])
                direction = "to receive from" if row["direction"] == "owed_to_me" else "to pay"
                reminders.append(
                    {
                        "kind": "Split",
                        "title": who,
                        "detail": f"₹{float(row['amount']):,.0f} {direction} ({row['description']})",
                        "days_left": days_left,
                        "due_date": due.isoformat(),
                        "badge": _daily_countdown_label(days_left),
                    }
                )

    reminders.sort(key=lambda r: r["days_left"])
    return reminders


def format_inr(value: float) -> str:
    return f"₹{value:,.0f}"


def inject_sidebar_animations() -> None:
    """Apply unified theme-aware CSS for logo, sidebar nav, alerts, ledger rows, and coin bursts."""
    is_dark = st.session_state.get("theme", "dark") == "dark"
    st.markdown(build_pocketpulse_css(dark_mode=is_dark), unsafe_allow_html=True)


@st.dialog("Save your data (Optional Login)")
def open_login_dialog() -> None:
    """Optional Phone OTP or Google verification dialog."""
    st.markdown(
        render_brand_logo_html(size=46, show_wordmark=True, tagline="Backup & sync your wallet"),
        unsafe_allow_html=True,
    )
    st.caption(
        "Logging in is completely optional. Sign in only if you want your expenses, "
        "bills, and coupons backed up so your data is never lost."
    )
    tab_phone, tab_google = st.tabs(["Phone OTP", "Google Verification"])

    with tab_phone:
        phone = st.text_input("Mobile number", placeholder="+91 98765 43210", key="login_phone_input")
        if st.button("Send OTP", key="btn_send_otp", use_container_width=True):
            if len(phone.strip()) >= 10:
                st.session_state.demo_otp_sent = True
                st.info("Demo OTP sent: **123456**")
            else:
                st.error("Please enter a valid 10-digit mobile number.")
        if st.session_state.get("demo_otp_sent"):
            otp = st.text_input("Enter 6-digit OTP", max_chars=6, key="login_otp_input")
            name = st.text_input("Your name", placeholder="e.g., Aarav", key="login_phone_name")
            if st.button("Verify & Save Data", type="primary", key="btn_verify_otp", use_container_width=True):
                if otp.strip() == "123456":
                    user = db.upsert_user("phone", phone.strip(), name or "Student", get_db_path())
                    db.link_profile_to_user(int(st.session_state.active_profile_id), int(user["id"]), get_db_path())
                    st.session_state.auth_user = user
                    st.session_state.demo_otp_sent = False
                    st.toast("Logged in via Phone! Your data is now backed up.", icon=":material/verified_user:")
                    st.rerun()
                else:
                    st.error("Invalid OTP. Use demo code 123456.")

    with tab_google:
        g_email = st.text_input("Google email", placeholder="student@gmail.com", key="login_google_email")
        g_name = st.text_input("Display name", placeholder="e.g., Aarav Joshi", key="login_google_name")
        if st.button("Continue with Google", type="primary", key="btn_google_login", use_container_width=True):
            if "@" in g_email and "." in g_email:
                user = db.upsert_user("google", g_email.strip(), g_name or g_email.split("@")[0], get_db_path())
                db.link_profile_to_user(int(st.session_state.active_profile_id), int(user["id"]), get_db_path())
                st.session_state.auth_user = user
                st.toast("Verified with Google! Your data is now backed up.", icon=":material/verified_user:")
                st.rerun()
            else:
                st.error("Please enter a valid Google email address.")

    st.divider()
    if st.button("Continue as Guest (Skip Login)", use_container_width=True):
        st.session_state.login_prompt_dismissed = True
        st.rerun()


@st.dialog("Create student profile")
def open_new_profile_dialog() -> None:
    with st.form("create_profile_form"):
        name = st.text_input("Profile name", placeholder="e.g., Rohan (SY Mech)")
        student_type = st.segmented_control(
            "Student category",
            options=list(db.STUDENT_CATEGORIES.keys()),
            default="Engineering Hosteller",
        )
        college = st.text_input("College or school", placeholder="e.g., WCE Sangli")
        c1, c2 = st.columns(2)
        with c1:
            balance = st.number_input("Current balance (₹)", min_value=0.0, value=3000.0, step=100.0)
            budget = st.number_input("Monthly target budget (₹)", min_value=500.0, value=5000.0, step=250.0)
            min_budget = st.number_input(
                "Minimum spend alert limit (₹)",
                min_value=0.0,
                value=0.0,
                step=250.0,
                help="Optional — shows a Budget Alert once monthly spend reaches this amount. Set 0 to disable.",
            )
        with c2:
            next_date = st.date_input("Next pocket money date", value=date.today() + timedelta(days=15))
            next_amt = st.number_input("Expected allowance (₹)", min_value=0.0, value=5000.0, step=250.0)

        submitted = st.form_submit_button("Create profile", type="primary", use_container_width=True)
        if submitted:
            if not name.strip():
                st.error("Please enter a profile name.")
                return
            try:
                user_id = st.session_state.auth_user["id"] if st.session_state.get("auth_user") else None
                new_id = db.create_profile(
                    name=name,
                    student_type=student_type or "Engineering Hosteller",
                    college_or_school=college or "Campus",
                    current_balance=balance,
                    monthly_budget=budget,
                    next_allowance_date=next_date.isoformat(),
                    next_allowance_amount=next_amt,
                    user_id=user_id,
                    min_budget=min_budget,
                    db_path=get_db_path(),
                )
                st.session_state.active_profile_id = new_id
                st.toast(f"Switched to {name}", icon=":material/person_add:")
                st.rerun()
            except Exception as exc:
                st.error(f"Could not create profile: {exc}")


# ==============================================================================
# 4. Monthly Report PDF Generator (Pure ReportLab — Zero matplotlib / OS deps)
# ==============================================================================

_FONT_CACHE: dict[str, Any] = {}


def _resolve_pdf_fonts() -> tuple[str, str, str]:
    if _FONT_CACHE:
        return _FONT_CACHE["regular"], _FONT_CACHE["bold"], _FONT_CACHE["currency"]

    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    candidates = [
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
         "/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-BoldOblique.ttf"),
        ("/usr/share/fonts/dejavu/DejaVuSans.ttf", "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
         "/usr/share/fonts/dejavu/DejaVuSans-Oblique.ttf", "/usr/share/fonts/dejavu/DejaVuSans-BoldOblique.ttf"),
        ("/usr/share/fonts/TTF/DejaVuSans.ttf", "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
         "/usr/share/fonts/TTF/DejaVuSans-Oblique.ttf", "/usr/share/fonts/TTF/DejaVuSans-BoldOblique.ttf"),
        (r"C:\Windows\Fonts\DejaVuSans.ttf", r"C:\Windows\Fonts\DejaVuSans-Bold.ttf", "", ""),
    ]

    for reg_path, bold_path, obl_path, bold_obl_path in candidates:
        if os.path.exists(reg_path) and os.path.exists(bold_path):
            try:
                pdfmetrics.registerFont(TTFont("PPDejaVu", reg_path))
                pdfmetrics.registerFont(TTFont("PPDejaVu-Bold", bold_path))
                italic_name = "PPDejaVu"
                bi_name = "PPDejaVu-Bold"
                if obl_path and os.path.exists(obl_path):
                    pdfmetrics.registerFont(TTFont("PPDejaVu-Italic", obl_path))
                    italic_name = "PPDejaVu-Italic"
                if bold_obl_path and os.path.exists(bold_obl_path):
                    pdfmetrics.registerFont(TTFont("PPDejaVu-BoldItalic", bold_obl_path))
                    bi_name = "PPDejaVu-BoldItalic"
                pdfmetrics.registerFontFamily(
                    "PPDejaVu",
                    normal="PPDejaVu",
                    bold="PPDejaVu-Bold",
                    italic=italic_name,
                    boldItalic=bi_name,
                )
                _FONT_CACHE.update({"regular": "PPDejaVu", "bold": "PPDejaVu-Bold", "currency": "₹"})
                return "PPDejaVu", "PPDejaVu-Bold", "₹"
            except Exception:
                continue

    _FONT_CACHE.update({"regular": "Helvetica", "bold": "Helvetica-Bold", "currency": "Rs. "})
    return "Helvetica", "Helvetica-Bold", "Rs. "


def _safe_hex_color(raw: str | None, fallback: str = "#6366f1") -> str:
    if isinstance(raw, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", raw.strip()):
        return raw.strip()
    return fallback


def build_monthly_report_pdf(
    profile: dict[str, Any],
    month_df: pd.DataFrame,
    selected_month: str,
    category_colors: dict[str, str] | None = None,
) -> bytes:
    """Build a polished A4 multi-page monthly expense report PDF using pure ReportLab."""
    from reportlab.graphics.charts.barcharts import VerticalBarChart
    from reportlab.graphics.charts.piecharts import Pie
    from reportlab.graphics.shapes import Drawing, Rect, String
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfgen import canvas as pdf_canvas
    from reportlab.platypus import (
        BaseDocTemplate,
        Frame,
        KeepTogether,
        PageTemplate,
        Paragraph,
        Spacer,
        Table,
        TableStyle,
    )

    body_font, bold_font, curr = _resolve_pdf_fonts()
    color_map = category_colors or {}

    def fmt_money(val: float, decimals: bool = False) -> str:
        sign = "-" if val < 0 else ""
        if decimals:
            return f"{sign}{curr}{abs(val):,.2f}"
        return f"{sign}{curr}{abs(val):,.0f}"

    def truncate(txt: str, limit: int) -> str:
        return txt if len(txt) <= limit else txt[: limit - 1].rstrip() + "…"

    def hex_col(code: str) -> colors.Color:
        return colors.HexColor(_safe_hex_color(code))

    try:
        year_num, month_num = (int(selected_month[:4]), int(selected_month[5:7]))
        month_label = date(year_num, month_num, 1).strftime("%B %Y")
        days_in_month = calendar.monthrange(year_num, month_num)[1]
    except Exception:
        today = date.today()
        year_num, month_num = today.year, today.month
        month_label = selected_month
        days_in_month = 31

    page_w, page_h = A4
    margin_lr = 34.0
    content_w = page_w - 2 * margin_lr

    budget = max(0.0, float(profile.get("monthly_budget", 0.0)))
    cur_balance = float(profile.get("current_balance", 0.0))
    total_spend = float(month_df["amount"].sum()) if not month_df.empty else 0.0
    tx_count = int(len(month_df))
    remaining = budget - total_spend
    used_pct = (total_spend / budget * 100.0) if budget > 0 else 0.0

    today = date.today()
    elapsed_days = max(1, today.day) if (year_num == today.year and month_num == today.month) else max(1, days_in_month)
    avg_daily = total_spend / elapsed_days

    if not month_df.empty:
        sector_df = (
            month_df.groupby("category", as_index=False)["amount"]
            .agg(Total="sum", Entries="count")
            .sort_values("Total", ascending=False)
            .reset_index(drop=True)
        )
        sector_df["Share"] = (sector_df["Total"] / total_spend * 100.0) if total_spend > 0 else 0.0
        sector_df["Avg"] = sector_df["Total"] / sector_df["Entries"]
        top_cat = str(sector_df.iloc[0]["category"])
        top_cat_pct = float(sector_df.iloc[0]["Share"])

        impulse_mask = month_df["is_impulse"].astype(bool) if "is_impulse" in month_df.columns else pd.Series(False, index=month_df.index)
        impulse_total = float(month_df.loc[impulse_mask, "amount"].sum())
        planned_total = total_spend - impulse_total
        impulse_pct = (impulse_total / total_spend * 100.0) if total_spend > 0 else 0.0

        mode_df = (
            month_df.groupby("payment_mode", as_index=False)["amount"]
            .agg(Total="sum", Entries="count")
            .sort_values("Total", ascending=False)
            .reset_index(drop=True)
        )
        mode_df["Share"] = (mode_df["Total"] / total_spend * 100.0) if total_spend > 0 else 0.0
    else:
        sector_df = pd.DataFrame(columns=["category", "Total", "Entries", "Share", "Avg"])
        mode_df = pd.DataFrame(columns=["payment_mode", "Total", "Entries", "Share"])
        top_cat, top_cat_pct = "—", 0.0
        impulse_total, planned_total, impulse_pct = 0.0, 0.0, 0.0

    NAVY = hex_col("#0f172a")
    INDIGO = hex_col("#4f46e5")
    INDIGO_LIGHT = hex_col("#eef2ff")
    SLATE_DARK = hex_col("#1e293b")
    SLATE_MID = hex_col("#475569")
    SLATE_MUTED = hex_col("#64748b")
    BORDER = hex_col("#e2e8f0")
    BG_SOFT = hex_col("#f8fafc")
    EMERALD = hex_col("#059669")
    EMERALD_BG = hex_col("#ecfdf5")
    AMBER = hex_col("#d97706")
    ROSE = hex_col("#e11d48")
    ROSE_BG = hex_col("#fff1f2")
    WHITE = colors.white

    status_color = EMERALD if used_pct < 80 else (AMBER if used_pct <= 100 else ROSE)
    status_text = (
        "Under Budget — On Track"
        if used_pct < 80
        else ("Approaching Monthly Limit" if used_pct <= 100 else "Over Monthly Budget")
    )

    class _NumberedCanvas(pdf_canvas.Canvas):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._saved_page_states: list[dict[str, Any]] = []

        def showPage(self) -> None:
            self._saved_page_states.append(dict(self.__dict__))
            self._startPage()

        def save(self) -> None:
            total_pages = len(self._saved_page_states)
            for state in self._saved_page_states:
                self.__dict__.update(state)
                self._draw_chrome(total_pages)
                super().showPage()
            super().save()

        def _draw_chrome(self, total_pages: int) -> None:
            self.saveState()
            if self._pageNumber > 1:
                self.setStrokeColor(BORDER)
                self.setLineWidth(0.6)
                self.line(margin_lr, page_h - 26, page_w - margin_lr, page_h - 26)
                self.setFont(bold_font, 7.5)
                self.setFillColor(INDIGO)
                self.drawString(margin_lr, page_h - 21, "POCKETPULSE")
                self.setFont(body_font, 7.5)
                self.setFillColor(SLATE_MUTED)
                self.drawString(margin_lr + 62, page_h - 21, f"Monthly Report  •  {month_label}")
                self.drawRightString(page_w - margin_lr, page_h - 21, truncate(str(profile.get("name", "")), 40))

            self.setStrokeColor(BORDER)
            self.setLineWidth(0.6)
            self.line(margin_lr, 30, page_w - margin_lr, 30)
            self.setFont(body_font, 7.5)
            self.setFillColor(SLATE_MUTED)
            self.drawString(
                margin_lr,
                18,
                f"PocketPulse  •  Generated on {datetime.now().strftime('%d %b %Y, %I:%M %p')}",
            )
            self.drawRightString(page_w - margin_lr, 18, f"Page {self._pageNumber} of {total_pages}")
            self.restoreState()

    st_eyebrow = ParagraphStyle("eyebrow", fontName=bold_font, fontSize=8, textColor=hex_col("#a5b4fc"), leading=10)
    st_hero = ParagraphStyle("hero", fontName=bold_font, fontSize=18, textColor=WHITE, leading=22)
    st_hero_sub = ParagraphStyle("hero_sub", fontName=body_font, fontSize=9.5, textColor=hex_col("#cbd5e1"), leading=13)
    st_meta_r = ParagraphStyle("meta_r", fontName=body_font, fontSize=8.2, textColor=hex_col("#e2e8f0"), leading=12, alignment=TA_RIGHT)
    st_meta_rb = ParagraphStyle("meta_rb", fontName=bold_font, fontSize=9.5, textColor=WHITE, leading=13, alignment=TA_RIGHT)

    st_section = ParagraphStyle("section", fontName=bold_font, fontSize=10.5, textColor=SLATE_DARK, leading=14, spaceAfter=4)
    st_kpi_lbl = ParagraphStyle("kpi_lbl", fontName=bold_font, fontSize=7.2, textColor=SLATE_MUTED, leading=9, alignment=TA_LEFT)
    st_kpi_val = ParagraphStyle("kpi_val", fontName=bold_font, fontSize=13, textColor=SLATE_DARK, leading=16, alignment=TA_LEFT)
    st_kpi_sub = ParagraphStyle("kpi_sub", fontName=body_font, fontSize=7.2, textColor=SLATE_MID, leading=9.5, alignment=TA_LEFT)

    st_cell = ParagraphStyle("cell", fontName=body_font, fontSize=7.8, textColor=SLATE_DARK, leading=10.2)
    st_cell_muted = ParagraphStyle("cell_m", fontName=body_font, fontSize=7.2, textColor=SLATE_MUTED, leading=9.2)
    st_cell_b = ParagraphStyle("cell_b", fontName=bold_font, fontSize=8.0, textColor=SLATE_DARK, leading=10.4)
    st_cell_r = ParagraphStyle("cell_r", fontName=body_font, fontSize=7.8, textColor=SLATE_DARK, leading=10.2, alignment=TA_RIGHT)
    st_cell_rb = ParagraphStyle("cell_rb", fontName=bold_font, fontSize=8.0, textColor=SLATE_DARK, leading=10.4, alignment=TA_RIGHT)
    st_th = ParagraphStyle("th", fontName=bold_font, fontSize=7.6, textColor=WHITE, leading=9.8)
    st_th_r = ParagraphStyle("th_r", fontName=bold_font, fontSize=7.6, textColor=WHITE, leading=9.8, alignment=TA_RIGHT)
    st_th_c = ParagraphStyle("th_c", fontName=bold_font, fontSize=7.6, textColor=WHITE, leading=9.8, alignment=TA_CENTER)
    st_cell_c = ParagraphStyle("cell_c", fontName=body_font, fontSize=7.6, textColor=SLATE_DARK, leading=10, alignment=TA_CENTER)

    story: list[Any] = []

    logo_path = find_logo_path()
    logo_flow = None
    if logo_path and logo_path.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}:
        try:
            from reportlab.platypus import Image as RLImage
            logo_flow = RLImage(str(logo_path), width=40, height=40, kind="proportional")
        except Exception:
            logo_flow = None

    banner_left = [
        Paragraph("POCKETPULSE  •  STUDENT MONEY TRACKER", st_eyebrow),
        Spacer(1, 2),
        Paragraph("Monthly Expense Report", st_hero),
        Paragraph(f"{xml_escape(month_label)} ({xml_escape(selected_month)})", st_hero_sub),
    ]
    banner_right = [
        Paragraph(xml_escape(str(profile.get("name", "Student Profile"))), st_meta_rb),
        Paragraph(xml_escape(str(profile.get("student_type", ""))), st_meta_r),
        Paragraph(xml_escape(str(profile.get("college_or_school", ""))), st_meta_r),
        Spacer(1, 2),
        Paragraph(f"Wallet Balance: <b>{xml_escape(fmt_money(cur_balance))}</b>", st_meta_r),
    ]
    if logo_flow is not None:
        banner = Table(
            [[logo_flow, banner_left, banner_right]],
            colWidths=[54, content_w * 0.57 - 54, content_w * 0.43],
        )
        banner.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), NAVY),
                    ("LINEBELOW", (0, 0), (-1, -1), 3.0, INDIGO),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("ALIGN", (0, 0), (0, 0), "CENTER"),
                    ("LEFTPADDING", (0, 0), (0, 0), 12),
                    ("RIGHTPADDING", (0, 0), (0, 0), 4),
                    ("LEFTPADDING", (1, 0), (1, 0), 6),
                    ("RIGHTPADDING", (2, 0), (2, 0), 16),
                    ("TOPPADDING", (0, 0), (-1, -1), 13),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 13),
                ]
            )
        )
    else:
        banner = Table([[banner_left, banner_right]], colWidths=[content_w * 0.57, content_w * 0.43])
        banner.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), NAVY),
                    ("LINEBELOW", (0, 0), (-1, -1), 3.0, INDIGO),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("LEFTPADDING", (0, 0), (0, 0), 16),
                    ("RIGHTPADDING", (1, 0), (1, 0), 16),
                    ("TOPPADDING", (0, 0), (-1, -1), 13),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 13),
                ]
            )
        )
    story.append(banner)
    story.append(Spacer(1, 10))

    def _kpi_card(label: str, value: str, sub: str, accent: colors.Color, val_color: colors.Color = SLATE_DARK) -> Table:
        v_style = ParagraphStyle("kv_tmp", parent=st_kpi_val, textColor=val_color)
        t = Table(
            [
                [Paragraph(xml_escape(label.upper()), st_kpi_lbl)],
                [Paragraph(xml_escape(value), v_style)],
                [Paragraph(xml_escape(sub), st_kpi_sub)],
            ],
            colWidths=[(content_w - 18) / 4],
        )
        t.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), BG_SOFT),
                    ("BOX", (0, 0), (-1, -1), 0.6, BORDER),
                    ("LINEABOVE", (0, 0), (-1, 0), 2.5, accent),
                    ("LEFTPADDING", (0, 0), (-1, -1), 9),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                    ("TOPPADDING", (0, 0), (0, 0), 7),
                    ("BOTTOMPADDING", (0, 0), (0, 0), 1),
                    ("TOPPADDING", (0, 1), (0, 1), 1),
                    ("BOTTOMPADDING", (0, 1), (0, 1), 2),
                    ("TOPPADDING", (0, 2), (0, 2), 0),
                    ("BOTTOMPADDING", (0, 2), (0, 2), 7),
                ]
            )
        )
        return t

    card_w = (content_w - 18) / 4
    rem_label = "Budget Remaining" if remaining >= 0 else "Over Budget By"
    rem_color = EMERALD if remaining >= 0 else ROSE
    kpi_row = Table(
        [
            [
                _kpi_card("Total Spent", fmt_money(total_spend), f"{tx_count} transaction(s)", INDIGO),
                "",
                _kpi_card("Monthly Budget", fmt_money(budget), "Target limit", SLATE_MID),
                "",
                _kpi_card(rem_label, fmt_money(abs(remaining)), "vs. monthly limit", rem_color, rem_color),
                "",
                _kpi_card("Budget Used", f"{used_pct:.1f}%", status_text.split(" — ")[0], status_color, status_color),
            ]
        ],
        colWidths=[card_w, 6, card_w, 6, card_w, 6, card_w],
    )
    kpi_row.setStyle(
        TableStyle(
            [
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    story.append(kpi_row)
    story.append(Spacer(1, 8))

    insight_strip = Table(
        [
            [
                Paragraph(f"<b>Avg Daily Spend:</b> {xml_escape(fmt_money(avg_daily))}/day", st_cell),
                Paragraph(
                    f"<b>Top Expense Type:</b> {xml_escape(truncate(top_cat, 22))}"
                    + (f" ({top_cat_pct:.1f}%)" if tx_count > 0 else ""),
                    st_cell,
                ),
                Paragraph(f"<b>Impulse Spend:</b> {xml_escape(fmt_money(impulse_total))} ({impulse_pct:.1f}%)", st_cell),
            ]
        ],
        colWidths=[content_w * 0.30, content_w * 0.40, content_w * 0.30],
    )
    insight_strip.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), INDIGO_LIGHT),
                ("BOX", (0, 0), (-1, -1), 0.5, hex_col("#c7d2fe")),
                ("LEFTPADDING", (0, 0), (-1, -1), 10),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(insight_strip)
    story.append(Spacer(1, 8))

    bar_d = Drawing(content_w, 34)
    bar_d.add(String(0, 22, f"Budget Utilization  •  {status_text}", fontName=bold_font, fontSize=8.3, fillColor=SLATE_DARK))
    bar_d.add(String(content_w, 22, f"{fmt_money(total_spend)} / {fmt_money(budget)} ({used_pct:.1f}%)", fontName=bold_font, fontSize=8.0, fillColor=status_color, textAnchor="end"))
    track_y, track_h = 8, 9
    bar_d.add(Rect(0, track_y, content_w, track_h, rx=4, ry=4, fillColor=BORDER, strokeColor=None))
    fill_frac = min(1.0, max(0.0, used_pct / 100.0)) if budget > 0 else 0.0
    if fill_frac > 0:
        bar_d.add(Rect(0, track_y, max(8, content_w * fill_frac), track_h, rx=4, ry=4, fillColor=status_color, strokeColor=None))
    bar_d.add(String(0, 0, "0%", fontName=body_font, fontSize=6.2, fillColor=SLATE_MUTED))
    bar_d.add(String(content_w * 0.5, 0, "50%", fontName=body_font, fontSize=6.2, fillColor=SLATE_MUTED, textAnchor="middle"))
    bar_d.add(String(content_w, 0, "100%", fontName=body_font, fontSize=6.2, fillColor=SLATE_MUTED, textAnchor="end"))
    story.append(bar_d)
    story.append(Spacer(1, 10))

    if month_df.empty:
        empty_box = Table(
            [[Paragraph(f"<b>No expenses recorded for {xml_escape(month_label)}.</b><br/>Add expenses in PocketPulse and export again to see charts and itemized entries.", st_cell)]],
            colWidths=[content_w],
        )
        empty_box.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), BG_SOFT),
                    ("BOX", (0, 0), (-1, -1), 0.7, BORDER),
                    ("PADDING", (0, 0), (-1, -1), 16),
                ]
            )
        )
        story.append(empty_box)
        buf = io.BytesIO()
        doc = BaseDocTemplate(
            buf, pagesize=A4, leftMargin=margin_lr, rightMargin=margin_lr,
            topMargin=32, bottomMargin=40, title=f"PocketPulse Report - {selected_month}", author="PocketPulse",
        )
        frame = Frame(margin_lr, 38, content_w, page_h - 70, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, id="main_empty")
        doc.addPageTemplates([PageTemplate(id="pp_empty", frames=[frame])])
        doc.build(story, canvasmaker=_NumberedCanvas)
        return buf.getvalue()

    left_w = 248.0
    gap_w = 10.0
    right_w = content_w - left_w - gap_w

    if len(sector_df) > 7:
        top7 = sector_df.iloc[:7].copy()
        other_sum = float(sector_df.iloc[7:]["Total"].sum())
        other_share = (other_sum / total_spend * 100.0) if total_spend > 0 else 0.0
        pie_rows = [
            (str(r["category"]), float(r["Total"]), float(r["Share"]), _safe_hex_color(color_map.get(str(r["category"])), db.DEFAULT_CATEGORY_COLORS[i % len(db.DEFAULT_CATEGORY_COLORS)]))
            for i, r in top7.iterrows()
        ]
        pie_rows.append(("Other", other_sum, other_share, "#94a3b8"))
    else:
        pie_rows = [
            (str(r["category"]), float(r["Total"]), float(r["Share"]), _safe_hex_color(color_map.get(str(r["category"])), db.DEFAULT_CATEGORY_COLORS[i % len(db.DEFAULT_CATEGORY_COLORS)]))
            for i, r in sector_df.iterrows()
        ]

    pie_legend_h = len(pie_rows) * 12 + 8
    pie_h = 132 + pie_legend_h
    pie_d = Drawing(left_w - 14, pie_h)
    pie = Pie()
    pie.x = (left_w - 14 - 116) / 2
    pie.y = pie_legend_h + 10
    pie.width = 116
    pie.height = 116
    pie.data = [p[1] for p in pie_rows]
    pie.labels = None
    pie.sideLabels = 0
    pie.startAngle = 90
    pie.direction = "clockwise"
    pie.slices.strokeColor = WHITE
    pie.slices.strokeWidth = 1.4 if len(pie_rows) > 1 else 0
    for idx, (_, _, _, hex_c) in enumerate(pie_rows):
        pie.slices[idx].fillColor = hex_col(hex_c)
    pie_d.add(pie)

    ly = pie_legend_h - 4
    for label, val, pct, hex_c in pie_rows:
        pie_d.add(Rect(4, ly - 1, 7, 7, rx=1.5, ry=1.5, fillColor=hex_col(hex_c), strokeColor=None))
        pie_d.add(String(15, ly, truncate(label, 20), fontName=body_font, fontSize=7.0, fillColor=SLATE_DARK))
        pie_d.add(String(left_w - 18, ly, f"{fmt_money(val)} ({pct:.1f}%)", fontName=bold_font, fontSize=6.8, fillColor=SLATE_MID, textAnchor="end"))
        ly -= 12

    daily_series = [0.0] * days_in_month
    tmp_dates = pd.to_datetime(month_df["date"], errors="coerce")
    for dt_val, amt_val in zip(tmp_dates, month_df["amount"].astype(float)):
        if pd.notna(dt_val) and 1 <= dt_val.day <= days_in_month:
            daily_series[dt_val.day - 1] += amt_val

    peak_day_idx = int(np.argmax(daily_series))
    peak_amt = daily_series[peak_day_idx]
    active_spend_days = sum(1 for v in daily_series if v > 0)

    bar_chart_h = pie_h
    bc_d = Drawing(right_w - 14, bar_chart_h)
    bc = VerticalBarChart()
    bc.x = 34
    bc.y = 32
    bc.width = right_w - 54
    bc.height = bar_chart_h - 52
    bc.data = [daily_series]
    bc.barWidth = max(2.2, (bc.width / max(days_in_month, 1)) * 0.68)
    bc.groupSpacing = 1.0
    bc.barSpacing = 0.0
    bc.bars[0].fillColor = INDIGO
    bc.bars[0].strokeColor = None
    bc.valueAxis.valueMin = 0
    y_max = max(100.0, float(np.ceil(max(daily_series) / 100.0) * 100.0))
    bc.valueAxis.valueMax = y_max
    bc.valueAxis.valueStep = max(50.0, y_max / 4.0)
    bc.valueAxis.strokeColor = BORDER
    bc.valueAxis.strokeWidth = 0.5
    bc.valueAxis.gridStrokeColor = BORDER
    bc.valueAxis.gridStrokeWidth = 0.4
    bc.valueAxis.visibleGrid = 1
    bc.valueAxis.labels.fontName = body_font
    bc.valueAxis.labels.fontSize = 6.3
    bc.valueAxis.labels.fillColor = SLATE_MUTED
    bc.valueAxis.labels.boxAnchor = "e"
    bc.valueAxis.labelTextFormat = lambda v: f"{curr}{int(v)}" if v > 0 else "0"

    x_labels = [str(d_i) if (d_i == 1 or d_i == days_in_month or (d_i % 5 == 0 and (days_in_month - d_i) >= 3)) else "" for d_i in range(1, days_in_month + 1)]
    bc.categoryAxis.categoryNames = x_labels
    bc.categoryAxis.strokeColor = BORDER
    bc.categoryAxis.strokeWidth = 0.6
    bc.categoryAxis.labels.fontName = body_font
    bc.categoryAxis.labels.fontSize = 6.2
    bc.categoryAxis.labels.fillColor = SLATE_MUTED
    bc.categoryAxis.tickDown = 2
    bc_d.add(bc)
    bc_d.add(
        String(
            (right_w - 14) / 2,
            10,
            f"Peak day: Day {peak_day_idx + 1} ({fmt_money(peak_amt)})  •  Active days: {active_spend_days}/{days_in_month}",
            fontName=body_font, fontSize=6.8, fillColor=SLATE_MID, textAnchor="middle",
        )
    )

    pie_panel = Table([[Paragraph("Spending by Expense Type", st_section)], [pie_d]], colWidths=[left_w])
    pie_panel.setStyle(
        TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), WHITE), ("BOX", (0, 0), (-1, -1), 0.7, BORDER),
            ("LINEBELOW", (0, 0), (0, 0), 0.5, BORDER), ("LEFTPADDING", (0, 0), (-1, -1), 7),
            ("RIGHTPADDING", (0, 0), (-1, -1), 7), ("TOPPADDING", (0, 0), (0, 0), 7),
            ("BOTTOMPADDING", (0, 0), (0, 0), 4), ("TOPPADDING", (0, 1), (0, 1), 4),
            ("BOTTOMPADDING", (0, 1), (0, 1), 6),
        ])
    )
    bar_panel = Table([[Paragraph("Daily Spending Trend", st_section)], [bc_d]], colWidths=[right_w])
    bar_panel.setStyle(
        TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), WHITE), ("BOX", (0, 0), (-1, -1), 0.7, BORDER),
            ("LINEBELOW", (0, 0), (0, 0), 0.5, BORDER), ("LEFTPADDING", (0, 0), (-1, -1), 7),
            ("RIGHTPADDING", (0, 0), (-1, -1), 7), ("TOPPADDING", (0, 0), (0, 0), 7),
            ("BOTTOMPADDING", (0, 0), (0, 0), 4), ("TOPPADDING", (0, 1), (0, 1), 4),
            ("BOTTOMPADDING", (0, 1), (0, 1), 6),
        ])
    )
    charts_grid = Table([[pie_panel, "", bar_panel]], colWidths=[left_w, gap_w, right_w])
    charts_grid.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story.append(charts_grid)
    story.append(Spacer(1, 12))

    story.append(Paragraph("Expense Type Breakdown", st_section))
    cat_data: list[list[Any]] = [
        [Paragraph("Type", st_th), Paragraph("Entries", st_th_c), Paragraph("Total Spent", st_th_r), Paragraph("Share", st_th_r), Paragraph("Avg / Entry", st_th_r)]
    ]
    for i, r in sector_df.iterrows():
        c_name = str(r["category"])
        c_hex = _safe_hex_color(color_map.get(c_name), db.DEFAULT_CATEGORY_COLORS[i % len(db.DEFAULT_CATEGORY_COLORS)])
        swatch = f'<font color="{c_hex}">■</font>&nbsp; {xml_escape(c_name)}'
        cat_data.append([
            Paragraph(swatch, st_cell), Paragraph(str(int(r["Entries"])), st_cell_c),
            Paragraph(xml_escape(fmt_money(float(r["Total"]), decimals=True)), st_cell_r),
            Paragraph(f"{float(r['Share']):.1f}%", st_cell_r),
            Paragraph(xml_escape(fmt_money(float(r["Avg"]), decimals=True)), st_cell_r),
        ])
    cat_data.append([
        Paragraph("TOTAL", st_cell_b),
        Paragraph(str(tx_count), ParagraphStyle("tc", parent=st_cell_c, fontName=bold_font)),
        Paragraph(xml_escape(fmt_money(total_spend, decimals=True)), st_cell_rb),
        Paragraph("100.0%", st_cell_rb),
        Paragraph(xml_escape(fmt_money(total_spend / max(tx_count, 1), decimals=True)), st_cell_rb),
    ])
    cat_table = Table(cat_data, colWidths=[content_w * 0.42, content_w * 0.11, content_w * 0.17, content_w * 0.13, content_w * 0.17], repeatRows=1)
    cat_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), INDIGO), ("ROWBACKGROUNDS", (0, 1), (-1, -2), [WHITE, BG_SOFT]),
        ("BACKGROUND", (0, -1), (-1, -1), INDIGO_LIGHT), ("LINEABOVE", (0, -1), (-1, -1), 1.0, INDIGO),
        ("GRID", (0, 0), (-1, -1), 0.4, BORDER), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 4.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5),
    ]))
    story.append(cat_table)
    story.append(Spacer(1, 10))

    mode_w = content_w * 0.56
    split_w = content_w * 0.42
    mid_gap = content_w - mode_w - split_w

    mode_rows = [[Paragraph("Payment Mode", st_th), Paragraph("Entries", st_th_c), Paragraph("Spent", st_th_r), Paragraph("Share", st_th_r)]]
    for _, r in mode_df.iterrows():
        mode_rows.append([
            Paragraph(xml_escape(str(r["payment_mode"])), st_cell), Paragraph(str(int(r["Entries"])), st_cell_c),
            Paragraph(xml_escape(fmt_money(float(r["Total"]), decimals=True)), st_cell_r),
            Paragraph(f"{float(r['Share']):.1f}%", st_cell_r),
        ])
    mode_tbl = Table(mode_rows, colWidths=[mode_w * 0.36, mode_w * 0.16, mode_w * 0.28, mode_w * 0.20])
    mode_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), NAVY), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, BG_SOFT]),
        ("GRID", (0, 0), (-1, -1), 0.4, BORDER), ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7), ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))

    planned_pct = (planned_total / total_spend * 100.0) if total_spend > 0 else 0.0
    split_rows = [
        [Paragraph("Spend Behaviour", st_th), Paragraph("Amount", st_th_r), Paragraph("Share", st_th_r)],
        [Paragraph('<font color="#059669">■</font>&nbsp; Planned', st_cell), Paragraph(xml_escape(fmt_money(planned_total, decimals=True)), st_cell_r), Paragraph(f"{planned_pct:.1f}%", st_cell_r)],
        [Paragraph('<font color="#e11d48">■</font>&nbsp; Impulse', st_cell), Paragraph(xml_escape(fmt_money(impulse_total, decimals=True)), st_cell_r), Paragraph(f"{impulse_pct:.1f}%", st_cell_r)],
    ]
    split_tbl = Table(split_rows, colWidths=[split_w * 0.44, split_w * 0.34, split_w * 0.22])
    split_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), NAVY), ("BACKGROUND", (0, 1), (-1, 1), EMERALD_BG),
        ("BACKGROUND", (0, 2), (-1, 2), ROSE_BG), ("GRID", (0, 0), (-1, -1), 0.4, BORDER),
        ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))

    sub_grid = Table([[Paragraph("Payment Mode Breakdown", st_section), "", Paragraph("Planned vs. Impulse", st_section)], [mode_tbl, "", split_tbl]], colWidths=[mode_w, mid_gap, split_w])
    sub_grid.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 2), ("VALIGN", (0, 1), (-1, 1), "TOP")]))
    story.append(KeepTogether([sub_grid, Spacer(1, 14)]))

    ledger_heading = Paragraph(f"Complete Expense Ledger ({tx_count} entries)", st_section)
    ledger_sorted = month_df.sort_values(["date", "id"] if "id" in month_df.columns else ["date"], ascending=True)
    ledger_rows: list[list[Any]] = [
        [Paragraph("Date", st_th), Paragraph("Time", st_th), Paragraph("Expense Title &amp; Notes", st_th), Paragraph("Expense Type", st_th), Paragraph("Mode", st_th_c), Paragraph("Amount", st_th_r)]
    ]
    for _, row in ledger_sorted.iterrows():
        exp_date = str(row.get("date", ""))[:10]
        slot = str(row.get("time_of_day", ""))
        title_raw = str(row.get("title", "")).strip()
        notes_raw = str(row.get("notes", "") or "").strip()
        is_imp = bool(row.get("is_impulse", False))
        cat_raw = str(row.get("category", ""))
        mode_raw = str(row.get("payment_mode", ""))
        amt_val = float(row.get("amount", 0.0))

        title_html = xml_escape(title_raw)
        if is_imp:
            title_html += '  <font color="#e11d48" size="6.5">[Impulse]</font>'
        if notes_raw:
            title_html += f'<br/><font color="#64748b" size="6.8">{xml_escape(notes_raw)}</font>'

        cat_hex = _safe_hex_color(color_map.get(cat_raw), "#6366f1")
        cat_html = f'<font color="{cat_hex}">■</font>&nbsp; {xml_escape(cat_raw)}'

        ledger_rows.append([
            Paragraph(xml_escape(exp_date), st_cell_muted), Paragraph(xml_escape(slot), st_cell_muted),
            Paragraph(title_html, st_cell), Paragraph(cat_html, st_cell),
            Paragraph(xml_escape(mode_raw), st_cell_c), Paragraph(xml_escape(fmt_money(amt_val, decimals=True)), st_cell_r),
        ])

    ledger_rows.append([
        Paragraph("", st_cell_b), Paragraph("", st_cell_b),
        Paragraph(f"TOTAL ({tx_count} transactions)", st_cell_b),
        Paragraph("", st_cell_b), Paragraph("", st_cell_b),
        Paragraph(xml_escape(fmt_money(total_spend, decimals=True)), st_cell_rb),
    ])

    ledger_table = Table(ledger_rows, colWidths=[57, 50, 192, 108, 44, content_w - 451], repeatRows=1)
    ledger_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), NAVY), ("ROWBACKGROUNDS", (0, 1), (-1, -2), [WHITE, BG_SOFT]),
        ("BACKGROUND", (0, -1), (-1, -1), INDIGO_LIGHT), ("LINEABOVE", (0, -1), (-1, -1), 1.2, INDIGO),
        ("GRID", (0, 0), (-1, -1), 0.35, BORDER), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5),
    ]))
    story.append(ledger_heading)
    story.append(ledger_table)

    buf = io.BytesIO()
    doc = BaseDocTemplate(
        buf, pagesize=A4, leftMargin=margin_lr, rightMargin=margin_lr, topMargin=32, bottomMargin=40,
        title=f"PocketPulse Monthly Report - {month_label}", author="PocketPulse",
        subject=f"Expense Report for {profile.get('name', 'Student')}",
    )
    frame = Frame(margin_lr, 38, content_w, page_h - 70, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, id="main")
    doc.addPageTemplates([PageTemplate(id="pp_page", frames=[frame])])
    doc.build(story, canvasmaker=_NumberedCanvas)
    return buf.getvalue()


# ==============================================================================
# 5. Brand Logo, Unified Fintech Dark-Mode CSS & Animation Helpers
# ==============================================================================

def _clean_html(raw: str) -> str:
    """Collapse indentation/newlines so Streamlit never renders HTML as a code block."""
    return re.sub(r">\s+<", "><", " ".join(raw.split()))


def find_logo_path(candidates: tuple[str, ...] = (
    "assets/pocketpulse_logo.png",
    "assets/logo.png",
    "assets/pocketpulse_logo.svg",
    "assets/logo.svg",
    "pocketpulse_logo.png",
    "logo.png",
)) -> Path | None:
    """Locate the PocketPulse logo relative to core.py's directory (or CWD fallback)."""
    for base in (APP_DIR, Path.cwd()):
        for rel in candidates:
            p = base / rel
            if p.is_file():
                return p
    return None


def _image_to_data_uri(image_path: Path | None) -> str | None:
    if not image_path or not image_path.is_file():
        return None
    mime_type, _ = mimetypes.guess_type(image_path.name)
    if image_path.suffix.lower() == ".svg":
        mime_type = "image/svg+xml"
    mime_type = mime_type or "image/png"
    b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
    return f"data:{mime_type};base64,{b64}"


_DARK_PALETTE = """
    color-scheme: dark;
    --pp-bg-app: #0a0e1a;
    --pp-bg-app-2: #0d1426;
    --pp-bg-sidebar: #0b1120;
    --pp-bg-card: #111a2e;
    --pp-bg-card-2: #15213a;
    --pp-bg-elev: #1a2744;
    --pp-bg-input: #0d1628;
    --pp-border: rgba(120, 150, 255, 0.15);
    --pp-border-hover: rgba(52, 211, 153, 0.55);
    --pp-border-input: rgba(120, 150, 255, 0.28);
    --pp-text: #f1f5ff;
    --pp-muted: #9aa8c7;
    --pp-accent: #34d399;
    --pp-accent-soft: rgba(52, 211, 153, 0.14);
    --pp-accent-2: #22d3ee;
    --pp-blue: #3b82f6;
    --pp-indigo: #818cf8;
    --pp-purple: #a78bfa;
    --pp-gold: #fbbf24;
    --pp-danger: #fb7185;
    --pp-ok-text: #6ee7b7;
    --pp-warn-text: #fcd34d;
    --pp-bad-text: #fda4af;
    --pp-info-text: #a5b4fc;
    --pp-debit: #fb7185;
    --pp-credit: #34d399;
    --pp-pending: #fbbf24;
    --pp-grad: linear-gradient(135deg, #3b82f6 0%, #22d3ee 55%, #34d399 100%);
    --pp-grad-text: linear-gradient(90deg, #22d3ee, #34d399);
    --pp-shadow: 0 8px 28px rgba(0, 0, 0, 0.35), inset 0 1px 0 rgba(255, 255, 255, 0.03);
    --pp-shadow-hover: 0 14px 38px rgba(34, 211, 238, 0.14), 0 0 0 1px rgba(52, 211, 153, 0.25);
    --pp-alert-danger-bg: rgba(251, 113, 133, 0.11);
    --pp-alert-warn-bg: rgba(251, 191, 36, 0.10);
    --pp-alert-ok-bg: rgba(52, 211, 153, 0.10);
    --pp-orb-1: rgba(59, 130, 246, 0.26);
    --pp-orb-2: rgba(34, 211, 238, 0.16);
    --pp-orb-3: rgba(167, 139, 250, 0.20);
    --pp-ring-track: rgba(148, 163, 184, 0.16);
    --pp-scroll: rgba(148, 163, 184, 0.28);
"""

_LIGHT_PALETTE = """
    color-scheme: light;
    --pp-bg-app: #eef2fb;
    --pp-bg-app-2: #f6f9ff;
    --pp-bg-sidebar: #ffffff;
    --pp-bg-card: #ffffff;
    --pp-bg-card-2: #f6f8ff;
    --pp-bg-elev: #e9effb;
    --pp-bg-input: #ffffff;
    --pp-border: rgba(30, 50, 110, 0.15);
    --pp-border-hover: rgba(13, 148, 136, 0.60);
    --pp-border-input: rgba(30, 50, 110, 0.38);
    --pp-text: #0b1530;
    --pp-muted: #4a5a7c;
    --pp-accent: #0d9488;
    --pp-accent-soft: rgba(13, 148, 136, 0.12);
    --pp-accent-2: #0284c7;
    --pp-blue: #2563eb;
    --pp-indigo: #4f46e5;
    --pp-purple: #7c3aed;
    --pp-gold: #b45309;
    --pp-danger: #e11d48;
    --pp-ok-text: #047857;
    --pp-warn-text: #92400e;
    --pp-bad-text: #be123c;
    --pp-info-text: #4338ca;
    --pp-debit: #e11d48;
    --pp-credit: #047857;
    --pp-pending: #b45309;
    --pp-grad: linear-gradient(135deg, #2563eb 0%, #0891b2 55%, #0d9488 100%);
    --pp-grad-text: linear-gradient(90deg, #2563eb, #0d9488);
    --pp-shadow: 0 8px 26px rgba(30, 50, 110, 0.10), 0 1px 3px rgba(30, 50, 110, 0.07);
    --pp-shadow-hover: 0 14px 34px rgba(37, 99, 235, 0.16), 0 0 0 1px rgba(13, 148, 136, 0.30);
    --pp-alert-danger-bg: rgba(225, 29, 72, 0.08);
    --pp-alert-warn-bg: rgba(217, 119, 6, 0.10);
    --pp-alert-ok-bg: rgba(13, 148, 136, 0.09);
    --pp-orb-1: rgba(99, 102, 241, 0.20);
    --pp-orb-2: rgba(6, 182, 212, 0.18);
    --pp-orb-3: rgba(244, 114, 182, 0.14);
    --pp-ring-track: rgba(30, 50, 110, 0.12);
    --pp-scroll: rgba(30, 50, 110, 0.25);
"""

# Streamlit's canvas-based dataframe cannot be themed with CSS variables. When Streamlit's own base theme
# differs from the PocketPulse mode the user picked, the grid is colour-flipped (applied exactly once).
_FLIP_NATIVE_CSS = """
[data-testid="stDataFrame"] {
    filter: invert(0.93) hue-rotate(180deg);
}
"""


_CSS_TEMPLATE = r'''<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800;900&display=swap');

:root {
    __PALETTE__
}

@property --pp-angle {
    syntax: '<angle>';
    initial-value: 0deg;
    inherits: false;
}

/* ===== Global Surface, Typography & Aurora Background ===== */
html, body, [class*="css"] {
    font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif !important;
    font-feature-settings: 'cv11', 'ss01';
}

.stApp {
    background:
        radial-gradient(1100px 520px at 8% -8%, var(--pp-orb-1), transparent 62%),
        radial-gradient(900px 480px at 100% 0%, var(--pp-orb-3), transparent 58%),
        linear-gradient(180deg, var(--pp-bg-app) 0%, var(--pp-bg-app-2) 100%) !important;
    color: var(--pp-text) !important;
    isolation: isolate;
}

/* Slowly drifting aurora orbs behind everything */
.stApp::before {
    content: "";
    position: fixed;
    inset: -20%;
    z-index: -1;
    pointer-events: none;
    background:
        radial-gradient(34% 34% at 18% 28%, var(--pp-orb-1), transparent 70%),
        radial-gradient(30% 30% at 82% 22%, var(--pp-orb-2), transparent 70%),
        radial-gradient(36% 36% at 58% 88%, var(--pp-orb-3), transparent 70%);
    filter: blur(36px);
    animation: pp-aurora 26s ease-in-out infinite alternate;
}

.stApp, .stApp p, .stApp li, .stApp label, .stApp h1, .stApp h2, .stApp h3,
.stApp h4, .stApp h5, .stApp h6, .stApp summary, .stApp td, .stApp th {
    color: var(--pp-text);
}

.stApp h1, .stApp h2, .stApp h3 {
    letter-spacing: -0.02em !important;
    font-weight: 800 !important;
}

.stApp a { color: var(--pp-accent-2); }
.stApp hr { border-color: var(--pp-border) !important; }

[data-testid="stCaptionContainer"],
[data-testid="stCaptionContainer"] p,
.stApp small {
    color: var(--pp-muted) !important;
}

[data-testid="stWidgetLabel"] p,
[data-testid="stWidgetLabel"] label,
.stApp label p {
    color: var(--pp-text) !important;
    font-weight: 600 !important;
    font-size: 0.86rem !important;
}

[data-testid="stCheckbox"] label p,
[data-testid="stRadio"] label p,
[data-testid="stToggle"] label p {
    font-weight: 500 !important;
}

.stApp code {
    background: var(--pp-bg-elev) !important;
    color: var(--pp-accent) !important;
    border-radius: 6px;
}

/* Scrollbars */
* { scrollbar-width: thin; scrollbar-color: var(--pp-scroll) transparent; }
::-webkit-scrollbar { width: 9px; height: 9px; }
::-webkit-scrollbar-thumb { background: var(--pp-scroll); border-radius: 99px; }

.main .block-container,
[data-testid="stMainBlockContainer"] {
    padding-top: 1.4rem !important;
    max-width: 1220px !important;
    animation: pp-fade-up 0.45s cubic-bezier(0.22, 1, 0.36, 1);
}

/* Staggered entrance for every block on a page */
[data-testid="stMainBlockContainer"] > [data-testid="stVerticalBlock"] > [data-testid="stElementContainer"],
[data-testid="stMainBlockContainer"] > [data-testid="stVerticalBlock"] > [data-testid="stLayoutWrapper"] {
    animation: pp-fade-up 0.55s cubic-bezier(0.22, 1, 0.36, 1) backwards;
}
[data-testid="stMainBlockContainer"] > [data-testid="stVerticalBlock"] > *:nth-child(1) { animation-delay: 0ms; }
[data-testid="stMainBlockContainer"] > [data-testid="stVerticalBlock"] > *:nth-child(2) { animation-delay: 60ms; }
[data-testid="stMainBlockContainer"] > [data-testid="stVerticalBlock"] > *:nth-child(3) { animation-delay: 120ms; }
[data-testid="stMainBlockContainer"] > [data-testid="stVerticalBlock"] > *:nth-child(4) { animation-delay: 180ms; }
[data-testid="stMainBlockContainer"] > [data-testid="stVerticalBlock"] > *:nth-child(5) { animation-delay: 240ms; }
[data-testid="stMainBlockContainer"] > [data-testid="stVerticalBlock"] > *:nth-child(6) { animation-delay: 300ms; }
[data-testid="stMainBlockContainer"] > [data-testid="stVerticalBlock"] > *:nth-child(n+7) { animation-delay: 360ms; }

/* ===== Sidebar ===== */
section[data-testid="stSidebar"] {
    background:
        linear-gradient(180deg, var(--pp-bg-sidebar) 0%, var(--pp-bg-card-2) 100%) !important;
    border-right: 1px solid var(--pp-border) !important;
}

section[data-testid="stSidebar"] [data-testid="stSidebarNav"] a,
section[data-testid="stSidebar"] [data-testid="stSidebarNavLink"] {
    border-radius: 12px !important;
    margin: 3px 8px !important;
    padding: 9px 14px !important;
    font-size: 0.90rem !important;
    font-weight: 500 !important;
    color: var(--pp-muted) !important;
    border: 1px solid transparent !important;
    transition: all 0.22s cubic-bezier(0.22, 1, 0.36, 1) !important;
}

section[data-testid="stSidebar"] [data-testid="stSidebarNav"] a *,
section[data-testid="stSidebar"] [data-testid="stSidebarNavLink"] * {
    color: inherit !important;
}

section[data-testid="stSidebar"] [data-testid="stSidebarNav"] a:hover,
section[data-testid="stSidebar"] [data-testid="stSidebarNavLink"]:hover {
    color: var(--pp-text) !important;
    background: var(--pp-bg-elev) !important;
    transform: translateX(4px) !important;
}

section[data-testid="stSidebar"] [data-testid="stSidebarNav"] a[aria-current="page"],
section[data-testid="stSidebar"] [data-testid="stSidebarNavLink"][aria-current="page"] {
    color: var(--pp-accent) !important;
    background: linear-gradient(90deg, var(--pp-accent-soft), transparent) !important;
    border: 1px solid var(--pp-border-hover) !important;
    font-weight: 700 !important;
    box-shadow: inset 3px 0 0 var(--pp-accent);
}

/* ===== Cards & Bordered Containers ===== */
[data-testid="stVerticalBlockBorderWrapper"] {
    background: var(--pp-bg-card) !important;
    border: 1px solid var(--pp-border) !important;
    border-radius: 20px !important;
    padding: 0.3rem !important;
    box-shadow: var(--pp-shadow) !important;
    transition: transform 0.25s cubic-bezier(0.22, 1, 0.36, 1), box-shadow 0.25s ease, border-color 0.25s ease;
}

[data-testid="stVerticalBlockBorderWrapper"]:hover {
    border-color: var(--pp-border-hover) !important;
}

/* Nested bordered containers stay calm (no double glow) */
[data-testid="stVerticalBlockBorderWrapper"] [data-testid="stVerticalBlockBorderWrapper"] {
    background: var(--pp-bg-card-2) !important;
    box-shadow: none !important;
}

[data-testid="stMetric"] {
    position: relative;
    overflow: hidden;
    background: var(--pp-bg-card) !important;
    border: 1px solid var(--pp-border) !important;
    border-radius: 18px !important;
    padding: 1.05rem 1.2rem !important;
    box-shadow: var(--pp-shadow) !important;
    transition: transform 0.25s cubic-bezier(0.22, 1, 0.36, 1), box-shadow 0.25s ease, border-color 0.25s ease !important;
    animation: pp-fade-up 0.5s ease backwards;
}

[data-testid="stMetric"]::before {
    content: "";
    position: absolute;
    left: 0; top: 0; right: 0;
    height: 3px;
    background: var(--pp-grad);
    background-size: 200% 100%;
    animation: pp-grad-slide 5s linear infinite;
    opacity: 0.9;
}

[data-testid="stMetric"]:hover {
    transform: translateY(-4px);
    border-color: var(--pp-border-hover) !important;
    box-shadow: var(--pp-shadow-hover) !important;
}

[data-testid="stColumn"]:nth-child(2) [data-testid="stMetric"]::before { animation-delay: -1.2s; }
[data-testid="stColumn"]:nth-child(3) [data-testid="stMetric"]::before { animation-delay: -2.4s; }
[data-testid="stColumn"]:nth-child(4) [data-testid="stMetric"]::before { animation-delay: -3.6s; }

[data-testid="stMetricLabel"],
[data-testid="stMetricLabel"] p {
    font-size: 0.74rem !important;
    font-weight: 700 !important;
    text-transform: uppercase !important;
    letter-spacing: 0.55px !important;
    color: var(--pp-muted) !important;
}

[data-testid="stMetricValue"],
[data-testid="stMetricValue"] div {
    font-size: 1.7rem !important;
    font-weight: 800 !important;
    font-variant-numeric: tabular-nums !important;
    color: var(--pp-text) !important;
    letter-spacing: -0.025em !important;
}

/* ===== Buttons ===== */
.stButton > button,
.stDownloadButton > button,
.stFormSubmitButton > button,
[data-testid="stPopover"] > button {
    position: relative;
    overflow: hidden;
    border-radius: 12px !important;
    font-weight: 700 !important;
    background: var(--pp-bg-elev) !important;
    color: var(--pp-text) !important;
    border: 1px solid var(--pp-border) !important;
    transition: transform 0.18s ease, box-shadow 0.25s ease, border-color 0.2s ease, background 0.2s ease !important;
}

.stButton > button *,
.stDownloadButton > button *,
.stFormSubmitButton > button *,
[data-testid="stPopover"] > button * {
    color: inherit !important;
}

.stButton > button:hover,
.stDownloadButton > button:hover,
.stFormSubmitButton > button:hover,
[data-testid="stPopover"] > button:hover {
    border-color: var(--pp-border-hover) !important;
    transform: translateY(-2px);
    box-shadow: 0 8px 20px rgba(34, 211, 238, 0.14) !important;
}

.stButton > button:active,
.stFormSubmitButton > button:active {
    transform: translateY(0) scale(0.97) !important;
}

.stButton > button[kind="primary"],
.stDownloadButton > button[kind="primary"],
.stFormSubmitButton > button[kind="primary"],
button[data-testid="stBaseButton-primary"],
button[data-testid="stBaseButton-primaryFormSubmit"] {
    background: var(--pp-grad) !important;
    background-size: 220% 220% !important;
    animation: pp-grad-pan 6s ease infinite;
    border: none !important;
    color: #ffffff !important;
    box-shadow: 0 6px 18px rgba(37, 99, 235, 0.32) !important;
}

.stButton > button[kind="primary"] *,
.stFormSubmitButton > button[kind="primary"] *,
button[data-testid="stBaseButton-primary"] *,
button[data-testid="stBaseButton-primaryFormSubmit"] * {
    color: #ffffff !important;
}

.stButton > button[kind="primary"]:hover,
.stDownloadButton > button[kind="primary"]:hover,
.stFormSubmitButton > button[kind="primary"]:hover,
button[data-testid="stBaseButton-primary"]:hover,
button[data-testid="stBaseButton-primaryFormSubmit"]:hover {
    box-shadow: 0 10px 28px rgba(34, 211, 238, 0.42) !important;
}

/* Shimmer sweep on primary buttons */
.stButton > button[kind="primary"]::after,
.stFormSubmitButton > button[kind="primary"]::after,
button[data-testid="stBaseButton-primary"]::after,
button[data-testid="stBaseButton-primaryFormSubmit"]::after {
    content: "";
    position: absolute;
    top: 0; left: -80%;
    width: 50%; height: 100%;
    background: linear-gradient(100deg, transparent, rgba(255, 255, 255, 0.38), transparent);
    transform: skewX(-20deg);
    animation: pp-sheen 3.8s ease-in-out infinite;
    pointer-events: none;
}

/* ===== Inputs, Selects, Date pickers ===== */
div[data-baseweb="input"],
div[data-baseweb="base-input"],
div[data-baseweb="textarea"],
div[data-baseweb="select"] > div,
[data-testid="stDateInput"] div[data-baseweb="input"],
[data-testid="stNumberInput"] div[data-baseweb="input"] {
    background: var(--pp-bg-input) !important;
    border: 1px solid var(--pp-border-input) !important;
    border-radius: 12px !important;
    color: var(--pp-text) !important;
    transition: border-color 0.2s ease, box-shadow 0.25s ease !important;
}

div[data-baseweb="input"]:focus-within,
div[data-baseweb="textarea"]:focus-within,
div[data-baseweb="select"] > div:focus-within {
    border-color: var(--pp-accent-2) !important;
    box-shadow: 0 0 0 3px var(--pp-accent-soft), 0 0 18px rgba(34, 211, 238, 0.18) !important;
}

div[data-baseweb="input"] > div,
div[data-baseweb="base-input"] > div {
    background: transparent !important;
}

input, textarea {
    color: var(--pp-text) !important;
    -webkit-text-fill-color: var(--pp-text) !important;
    caret-color: var(--pp-accent-2) !important;
    background: transparent !important;
}

input::placeholder, textarea::placeholder {
    color: var(--pp-muted) !important;
    -webkit-text-fill-color: var(--pp-muted) !important;
    opacity: 0.8 !important;
}

div[data-baseweb="select"] span,
div[data-baseweb="select"] div,
div[data-baseweb="select"] input {
    color: var(--pp-text) !important;
    -webkit-text-fill-color: var(--pp-text) !important;
}

div[data-baseweb="select"] svg,
div[data-baseweb="input"] svg { fill: var(--pp-muted) !important; color: var(--pp-muted) !important; }

[data-testid="stNumberInputStepUp"],
[data-testid="stNumberInputStepDown"] {
    background: var(--pp-bg-elev) !important;
    color: var(--pp-text) !important;
}

/* Dropdown menus / popovers / calendars (rendered in portals) */
div[data-baseweb="popover"] > div,
div[data-baseweb="menu"],
ul[role="listbox"],
[data-testid="stPopoverBody"],
div[data-baseweb="calendar"] {
    background: var(--pp-bg-card) !important;
    color: var(--pp-text) !important;
    border: 1px solid var(--pp-border) !important;
    border-radius: 14px !important;
    box-shadow: var(--pp-shadow) !important;
}

li[role="option"] {
    color: var(--pp-text) !important;
    background: transparent !important;
}

li[role="option"]:hover,
li[role="option"][aria-selected="true"] {
    background: var(--pp-accent-soft) !important;
}

div[data-baseweb="calendar"] * { color: var(--pp-text); }
div[data-baseweb="calendar"] [aria-selected="true"],
div[data-baseweb="calendar"] [aria-selected="true"] * { color: #ffffff !important; }

/* Checkbox / radio / toggle accents */
[data-testid="stCheckbox"] span[data-baseweb="checkbox"] > div:first-child {
    border-color: var(--pp-muted) !important;
}

/* ===== Tabs ===== */
.stTabs [data-baseweb="tab-list"] {
    gap: 6px !important;
    background: var(--pp-bg-card) !important;
    border: 1px solid var(--pp-border) !important;
    border-radius: 16px !important;
    padding: 5px !important;
    box-shadow: var(--pp-shadow);
}

.stTabs [data-baseweb="tab"] {
    border-radius: 11px !important;
    font-weight: 600 !important;
    font-size: 0.86rem !important;
    padding: 7px 16px !important;
    color: var(--pp-muted) !important;
    transition: all 0.2s ease !important;
}

.stTabs [data-baseweb="tab"] p { color: inherit !important; }
.stTabs [data-baseweb="tab"]:hover { color: var(--pp-text) !important; background: var(--pp-bg-elev) !important; }

.stTabs [aria-selected="true"] {
    background: var(--pp-grad) !important;
    color: #ffffff !important;
    box-shadow: 0 4px 14px rgba(37, 99, 235, 0.30);
}

.stTabs [data-baseweb="tab-highlight"],
.stTabs [data-baseweb="tab-border"] { display: none !important; }

/* ===== Expanders ===== */
[data-testid="stExpander"] {
    background: var(--pp-bg-card) !important;
    border: 1px solid var(--pp-border) !important;
    border-radius: 16px !important;
    overflow: hidden;
    transition: border-color 0.2s ease, box-shadow 0.2s ease;
}

[data-testid="stExpander"]:hover { border-color: var(--pp-border-hover) !important; }

[data-testid="stExpander"] details,
[data-testid="stExpander"] summary {
    background: transparent !important;
    color: var(--pp-text) !important;
}

[data-testid="stExpander"] summary:hover { background: var(--pp-accent-soft) !important; }
[data-testid="stExpander"] summary * { color: var(--pp-text) !important; }
[data-testid="stExpander"] summary svg { fill: var(--pp-muted) !important; }

[data-testid="stForm"] {
    border: 1px solid var(--pp-border) !important;
    border-radius: 16px !important;
    background: transparent !important;
}

/* ===== Streamlit alerts / toasts / progress / uploader / dataframes ===== */
[data-testid="stAlert"],
[data-testid="stAlertContainer"] {
    border-radius: 14px !important;
    border: 1px solid var(--pp-border) !important;
    background: var(--pp-accent-soft) !important;
}

[data-testid="stAlert"] *,
[data-testid="stAlertContainer"] * { color: var(--pp-text) !important; }

[data-testid="stAlert"]:has([data-testid="stAlertContentWarning"]),
[data-testid="stAlertContainer"]:has([data-testid="stAlertContentWarning"]) {
    background: var(--pp-alert-warn-bg) !important;
    border-color: rgba(251, 191, 36, 0.40) !important;
}
[data-testid="stAlert"]:has([data-testid="stAlertContentError"]),
[data-testid="stAlertContainer"]:has([data-testid="stAlertContentError"]) {
    background: var(--pp-alert-danger-bg) !important;
    border-color: rgba(251, 113, 133, 0.45) !important;
}
[data-testid="stAlert"]:has([data-testid="stAlertContentSuccess"]),
[data-testid="stAlertContainer"]:has([data-testid="stAlertContentSuccess"]) {
    background: var(--pp-alert-ok-bg) !important;
    border-color: rgba(52, 211, 153, 0.40) !important;
}

[data-testid="stToast"],
[data-testid="stToastContainer"] > div {
    background: var(--pp-bg-card) !important;
    color: var(--pp-text) !important;
    border: 1px solid var(--pp-border-hover) !important;
    border-radius: 14px !important;
    box-shadow: var(--pp-shadow-hover) !important;
}
[data-testid="stToast"] * { color: var(--pp-text) !important; }

[data-testid="stProgress"] > div > div { background: var(--pp-bg-elev) !important; border-radius: 99px !important; height: 10px !important; }
[data-testid="stProgress"] > div > div > div {
    background: var(--pp-grad) !important;
    background-size: 200% 100% !important;
    border-radius: 99px !important;
    animation: pp-grad-slide 3s linear infinite;
    box-shadow: 0 0 14px rgba(34, 211, 238, 0.45);
}

[data-testid="stFileUploaderDropzone"] {
    background: var(--pp-bg-card-2) !important;
    border: 2px dashed var(--pp-border-hover) !important;
    border-radius: 18px !important;
    transition: background 0.2s ease, transform 0.2s ease;
}
[data-testid="stFileUploaderDropzone"]:hover { background: var(--pp-accent-soft) !important; transform: scale(1.005); }
[data-testid="stFileUploaderDropzone"] * { color: var(--pp-text) !important; }
[data-testid="stFileUploaderDropzone"] small { color: var(--pp-muted) !important; }

[data-testid="stDataFrame"],
[data-testid="stTable"] {
    border: 1px solid var(--pp-border) !important;
    border-radius: 14px !important;
    overflow: hidden !important;
}
[data-testid="stTable"] td, [data-testid="stTable"] th { color: var(--pp-text) !important; }

div[role="dialog"] {
    background: var(--pp-bg-card) !important;
    color: var(--pp-text) !important;
    border: 1px solid var(--pp-border) !important;
    border-radius: 22px !important;
}

/* ===== Reusable Card & Section Titles ===== */
.pp-card {
    background: var(--pp-bg-card);
    border: 1px solid var(--pp-border);
    border-radius: 18px;
    padding: 1.1rem 1.25rem;
    box-shadow: var(--pp-shadow);
    margin-bottom: 0.9rem;
    color: var(--pp-text);
    transition: transform 0.25s ease, border-color 0.25s ease, box-shadow 0.25s ease;
}
.pp-card:hover { border-color: var(--pp-border-hover); box-shadow: var(--pp-shadow-hover); }

.pp-section-title {
    font-size: 1.05rem;
    font-weight: 800;
    color: var(--pp-text);
    letter-spacing: -0.015em;
    margin-bottom: 0.15rem;
}

.pp-section-sub {
    font-size: 0.82rem;
    color: var(--pp-muted);
    margin-bottom: 0.8rem;
}

/* ===== Legacy Reminder Card & Pill Compatibility ===== */
.pp-reminder-card {
    background: var(--pp-alert-warn-bg);
    border: 1px solid rgba(251, 191, 36, 0.45);
    border-radius: 16px;
    padding: 14px 18px;
    margin-bottom: 16px;
}
.pp-reminder-card-danger {
    background: var(--pp-alert-danger-bg);
    border: 1px solid rgba(251, 113, 133, 0.5);
    border-radius: 16px;
    padding: 14px 18px;
    margin-bottom: 16px;
}
.pp-reminder-badge, .pp-reminder-badge-danger {
    display: inline-block;
    padding: 2px 10px;
    border-radius: 999px;
    font-size: 0.72rem;
    font-weight: 700;
    margin-bottom: 4px;
}
.pp-reminder-badge { background: rgba(251, 191, 36, 0.2); color: var(--pp-warn-text); }
.pp-reminder-badge-danger { background: rgba(251, 113, 133, 0.22); color: var(--pp-bad-text); }

.pp-pill {
    display: inline-block;
    padding: 2px 9px;
    border-radius: 999px;
    font-size: 0.72rem;
    font-weight: 600;
    color: var(--pp-muted);
    background: var(--pp-bg-elev);
    border: 1px solid var(--pp-border);
    margin-left: 6px;
    vertical-align: middle;
}

/* ===== Logo ===== */
.pp-brand { display: inline-flex; align-items: center; gap: 12px; text-decoration: none; }

.pp-logo-shell {
    position: relative;
    flex-shrink: 0;
    border-radius: 15px;
    padding: 2.5px;
    display: grid;
    place-items: center;
    background: conic-gradient(from var(--pp-angle), #22d3ee, #34d399, #3b82f6, #a78bfa, #22d3ee);
    animation: pp-spin 6s linear infinite, pp-logo-halo 2.8s ease-in-out infinite;
}

.pp-logo-inner {
    width: 100%; height: 100%;
    border-radius: 13px;
    overflow: hidden;
    background: #0b1220;
    display: grid;
    place-items: center;
}

.pp-logo-img, .pp-logo-svg { width: 100%; height: 100%; object-fit: cover; display: block; }

.pp-pulse-line {
    stroke-dasharray: 120;
    stroke-dashoffset: 120;
    animation: pp-ecg-draw 2.4s ease-in-out infinite;
}

.pp-wordmark { display: flex; flex-direction: column; line-height: 1.15; }
.pp-brand-name { font-size: 1.24rem; font-weight: 900; letter-spacing: -0.025em; color: var(--pp-text); }
.pp-brand-name span {
    background: var(--pp-grad-text);
    -webkit-background-clip: text;
    background-clip: text;
    -webkit-text-fill-color: transparent;
    color: transparent;
}
.pp-brand-tag { font-size: 0.74rem; color: var(--pp-muted); }

/* ===== Header strip ===== */
.pp-header-bar {
    position: relative;
    overflow: hidden;
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 12px;
    background: var(--pp-bg-card);
    border: 1px solid var(--pp-border);
    border-radius: 20px;
    padding: 0.9rem 1.3rem;
    margin-bottom: 1.1rem;
    box-shadow: var(--pp-shadow);
    animation: pp-fade-up 0.45s ease-out backwards;
}

.pp-header-bar::after {
    content: "";
    position: absolute;
    left: 0; right: 0; bottom: 0;
    height: 2px;
    background: var(--pp-grad);
    background-size: 200% 100%;
    animation: pp-grad-slide 5s linear infinite;
}

.pp-page-pill {
    font-size: 0.72rem;
    font-weight: 800;
    text-transform: uppercase;
    letter-spacing: 0.7px;
    color: var(--pp-accent);
    background: var(--pp-accent-soft);
    border: 1px solid var(--pp-border-hover);
    border-radius: 999px;
    padding: 6px 14px;
    white-space: nowrap;
}

/* ===== Ledger rows ===== */
.pp-ledger-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    background: var(--pp-bg-card);
    border: 1px solid var(--pp-border);
    border-radius: 14px;
    padding: 0.80rem 1.05rem;
    margin-bottom: 0.50rem;
    opacity: 0;
    animation: pp-slide-in 0.42s cubic-bezier(0.22, 1, 0.36, 1) forwards;
    animation-delay: calc(var(--row-idx, 0) * 55ms);
    transition: transform 0.2s ease, border-color 0.2s ease, background 0.2s ease, box-shadow 0.2s ease;
}

.pp-ledger-row:hover {
    background: var(--pp-bg-card-2);
    border-color: var(--pp-border-hover);
    transform: translateX(5px);
    box-shadow: var(--pp-shadow-hover);
}

.pp-ledger-row.is-debit { border-left: 4px solid var(--pp-debit); }
.pp-ledger-row.is-pending { border-left: 4px solid var(--pp-pending); }
.pp-ledger-row.is-credit { border-left: 4px solid var(--pp-credit); }

.pp-ledger-info { min-width: 0; flex: 1; }
.pp-ledger-title { font-size: 0.93rem; font-weight: 700; color: var(--pp-text); overflow-wrap: anywhere; }
.pp-ledger-meta { font-size: 0.76rem; color: var(--pp-muted); margin-top: 2px; overflow-wrap: anywhere; }
.pp-ledger-amt { font-size: 0.97rem; font-weight: 800; font-variant-numeric: tabular-nums; color: var(--pp-text); white-space: nowrap; }
.pp-ledger-row.is-debit .pp-ledger-amt { color: var(--pp-debit); }
.pp-ledger-row.is-credit .pp-ledger-amt { color: var(--pp-credit); }
.pp-ledger-row.is-pending .pp-ledger-amt { color: var(--pp-pending); }

/* ===== Alerts ===== */
.pp-alert {
    display: flex;
    align-items: flex-start;
    gap: 12px;
    border-radius: 18px;
    padding: 0.95rem 1.15rem;
    margin-bottom: 0.95rem;
    font-size: 0.89rem;
    color: var(--pp-text);
    border: 1px solid var(--pp-border);
    animation: pp-fade-up 0.5s ease backwards;
}
.pp-alert-body { flex: 1; min-width: 0; }
.pp-alert-badge {
    display: inline-block;
    border-radius: 999px;
    padding: 2px 10px;
    font-size: 0.68rem;
    font-weight: 800;
    letter-spacing: 0.5px;
    text-transform: uppercase;
    margin-bottom: 4px;
}
.pp-alert-title { font-size: 0.96rem; font-weight: 800; color: var(--pp-text); line-height: 1.25; }
.pp-alert-detail { font-size: 0.83rem; color: var(--pp-muted); margin-top: 2px; line-height: 1.4; }
.pp-alert-dot { width: 10px; height: 10px; margin-top: 6px; border-radius: 50%; flex-shrink: 0; animation: pp-dot-pulse 1.6s ease-in-out infinite; }

.pp-alert.danger { background: var(--pp-alert-danger-bg); border-color: rgba(251, 113, 133, 0.45); }
.pp-alert.danger .pp-alert-dot { background: var(--pp-danger); box-shadow: 0 0 0 0 rgba(251, 113, 133, 0.6); }
.pp-alert.danger .pp-alert-badge { background: rgba(251, 113, 133, 0.18); color: var(--pp-bad-text); }

.pp-alert.warn { background: var(--pp-alert-warn-bg); border-color: rgba(251, 191, 36, 0.45); }
.pp-alert.warn .pp-alert-dot { background: var(--pp-gold); }
.pp-alert.warn .pp-alert-badge { background: rgba(251, 191, 36, 0.20); color: var(--pp-warn-text); }

.pp-alert.ok { background: var(--pp-alert-ok-bg); border-color: rgba(52, 211, 153, 0.40); }
.pp-alert.ok .pp-alert-dot { background: var(--pp-accent); }
.pp-alert.ok .pp-alert-badge { background: rgba(52, 211, 153, 0.18); color: var(--pp-ok-text); }

/* ===== Add-expense hero card (animated gradient border) ===== */
[data-testid="stVerticalBlockBorderWrapper"]:has(.pp-addx-marker) {
    position: relative;
    border: 1px solid transparent !important;
    background:
        radial-gradient(600px 220px at 0% 0%, var(--pp-accent-soft), transparent 70%),
        var(--pp-bg-card) !important;
    box-shadow: 0 14px 44px rgba(34, 211, 238, 0.12), var(--pp-shadow) !important;
}

[data-testid="stVerticalBlockBorderWrapper"]:has(.pp-addx-marker)::before {
    content: "";
    position: absolute;
    inset: 0;
    padding: 2px;
    border-radius: inherit;
    background: conic-gradient(from var(--pp-angle), #22d3ee, #34d399, #3b82f6, #a78bfa, #22d3ee);
    -webkit-mask: linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0);
    -webkit-mask-composite: xor;
    mask: linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0);
    mask-composite: exclude;
    animation: pp-spin 7s linear infinite;
    pointer-events: none;
}

.pp-addx-head { display: flex; align-items: center; gap: 12px; margin-bottom: 0.2rem; }
.pp-addx-icon {
    width: 40px; height: 40px;
    border-radius: 13px;
    display: grid; place-items: center;
    font-size: 1.35rem; font-weight: 900; color: #ffffff;
    background: var(--pp-grad);
    box-shadow: 0 6px 18px rgba(37, 99, 235, 0.38);
    animation: pp-float 3.2s ease-in-out infinite;
}
.pp-addx-title { font-size: 1.18rem; font-weight: 900; letter-spacing: -0.02em; color: var(--pp-text); }
.pp-addx-sub { font-size: 0.82rem; color: var(--pp-muted); }

.pp-chip-label { font-size: 0.74rem; font-weight: 700; letter-spacing: 0.5px; text-transform: uppercase; color: var(--pp-muted); margin: 0.2rem 0 0.35rem; }

/* ===== Hero: runway ring + Pulse score ===== */
.pp-hero {
    position: relative;
    overflow: hidden;
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 26px;
    padding: 1.4rem 1.6rem;
    margin: 0.4rem 0 1rem;
    border-radius: 22px;
    background:
        radial-gradient(520px 240px at 100% 0%, var(--pp-hero-glow, var(--pp-accent-soft)), transparent 70%),
        var(--pp-bg-card);
    border: 1px solid var(--pp-hero-border, var(--pp-border));
    box-shadow: var(--pp-shadow);
    animation: pp-fade-up 0.6s cubic-bezier(0.22, 1, 0.36, 1) backwards;
}
.pp-hero.is-ok     { --pp-hero-glow: rgba(52, 211, 153, 0.16); --pp-hero-border: rgba(52, 211, 153, 0.35); }
.pp-hero.is-warn   { --pp-hero-glow: rgba(251, 191, 36, 0.16); --pp-hero-border: rgba(251, 191, 36, 0.40); }
.pp-hero.is-danger { --pp-hero-glow: rgba(251, 113, 133, 0.18); --pp-hero-border: rgba(251, 113, 133, 0.45); }

.pp-ring { position: relative; width: 156px; height: 156px; flex-shrink: 0; }
.pp-ring svg { width: 100%; height: 100%; transform: rotate(-90deg); overflow: visible; }
.pp-ring .pp-ring-track { stroke: var(--pp-ring-track); }
.pp-ring .pp-ring-bar {
    stroke-dasharray: var(--c);
    stroke-dashoffset: var(--c);
    stroke-linecap: round;
    filter: drop-shadow(0 0 7px var(--pp-ring-glow, rgba(34, 211, 238, 0.55)));
    animation: pp-ring-fill 1.6s cubic-bezier(0.22, 1, 0.36, 1) 0.25s forwards;
}
.pp-hero.is-ok .pp-ring { --pp-ring-glow: rgba(52, 211, 153, 0.6); }
.pp-hero.is-warn .pp-ring { --pp-ring-glow: rgba(251, 191, 36, 0.6); }
.pp-hero.is-danger .pp-ring { --pp-ring-glow: rgba(251, 113, 133, 0.6); }

.pp-ring-center {
    position: absolute; inset: 0;
    display: flex; flex-direction: column; align-items: center; justify-content: center;
    text-align: center;
}
.pp-ring-num { font-size: 2.7rem; font-weight: 900; line-height: 1; letter-spacing: -0.04em; color: var(--pp-text); animation: pp-pop 0.7s cubic-bezier(0.34, 1.56, 0.64, 1) 0.3s both; }
.pp-ring-lbl { font-size: 0.70rem; font-weight: 700; color: var(--pp-muted); margin-top: 4px; letter-spacing: 0.3px; }
.pp-ring-sub { font-size: 0.64rem; color: var(--pp-muted); opacity: 0.85; }

.pp-hero-main { flex: 1; min-width: 260px; }
.pp-hero-emoji {
    display: inline-grid; place-items: center;
    width: 44px; height: 44px; border-radius: 14px;
    font-size: 1.5rem;
    background: var(--pp-bg-elev);
    margin-bottom: 0.55rem;
    animation: pp-float 3s ease-in-out infinite;
}
.pp-hero-headline { font-size: 1.12rem; font-weight: 800; line-height: 1.35; color: var(--pp-text); letter-spacing: -0.01em; }
.pp-hero-detail { font-size: 0.86rem; color: var(--pp-muted); margin-top: 0.3rem; line-height: 1.45; }

.pp-hero-stats { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; margin-top: 0.95rem; }
.pp-stat {
    background: var(--pp-bg-card-2);
    border: 1px solid var(--pp-border);
    border-radius: 14px;
    padding: 0.62rem 0.8rem;
    transition: transform 0.2s ease, border-color 0.2s ease;
}
.pp-stat:hover { transform: translateY(-3px); border-color: var(--pp-border-hover); }
.pp-stat-lbl { font-size: 0.68rem; font-weight: 700; letter-spacing: 0.4px; text-transform: uppercase; color: var(--pp-muted); }
.pp-stat-val { font-size: 1.3rem; font-weight: 900; font-variant-numeric: tabular-nums; letter-spacing: -0.02em; color: var(--pp-text); line-height: 1.25; }
.pp-stat-val small { font-size: 0.74rem; font-weight: 700; color: var(--pp-muted); margin-left: 3px; }
.pp-stat-val.good { color: var(--pp-ok-text); }
.pp-stat-val.mid  { color: var(--pp-warn-text); }
.pp-stat-val.bad  { color: var(--pp-bad-text); }
.pp-flame { display: inline-block; animation: pp-flame 1.2s ease-in-out infinite; transform-origin: 50% 90%; }

/* ===== Coin Burst Celebration Overlay ===== */
.pp-burst-overlay {
    position: fixed; top: 15%; left: 50%;
    transform: translateX(-50%);
    pointer-events: none;
    z-index: 999999;
    display: flex; align-items: center; justify-content: center;
}
.pp-burst-toast {
    background: var(--pp-bg-card);
    color: var(--pp-text);
    border: 1.5px solid var(--pp-gold);
    border-radius: 999px;
    padding: 0.5rem 1.15rem;
    font-size: 0.9rem;
    font-weight: 800;
    white-space: nowrap;
    box-shadow: 0 12px 32px rgba(0, 0, 0, 0.35), 0 0 30px rgba(251, 191, 36, 0.35);
    animation: pp-toast-pop 1.65s cubic-bezier(0.22, 1, 0.36, 1) forwards;
}
.pp-coin {
    position: absolute;
    width: 20px; height: 20px;
    border-radius: 50%;
    background: radial-gradient(circle at 35% 35%, #fef08a, #f59e0b 65%, #b45309);
    border: 1.5px solid #fef3c7;
    box-shadow: 0 2px 6px rgba(0, 0, 0, 0.35);
    color: #78350f;
    font-size: 10.5px; font-weight: 900;
    display: grid; place-items: center;
    opacity: 0;
    animation: pp-coin-fly 1.15s cubic-bezier(0.16, 1, 0.3, 1) forwards;
    animation-delay: var(--delay, 0ms);
}

/* ===== Keyframes ===== */
@keyframes pp-fade-up   { from { opacity: 0; transform: translateY(14px); } to { opacity: 1; transform: translateY(0); } }
@keyframes pp-slide-in  { from { opacity: 0; transform: translateX(-18px); } to { opacity: 1; transform: translateX(0); } }
@keyframes pp-pop       { from { opacity: 0; transform: scale(0.5); } to { opacity: 1; transform: scale(1); } }
@keyframes pp-float     { 0%, 100% { transform: translateY(0); } 50% { transform: translateY(-4px); } }
@keyframes pp-spin      { to { --pp-angle: 360deg; } }
@keyframes pp-aurora    {
    0%   { transform: translate3d(-3%, -2%, 0) scale(1); }
    50%  { transform: translate3d(4%, 3%, 0) scale(1.08); }
    100% { transform: translate3d(-2%, 5%, 0) scale(1.02); }
}
@keyframes pp-grad-slide { from { background-position: 0% 0; } to { background-position: 200% 0; } }
@keyframes pp-grad-pan   { 0%, 100% { background-position: 0% 50%; } 50% { background-position: 100% 50%; } }
@keyframes pp-sheen      { 0%, 55% { left: -80%; } 100% { left: 150%; } }
@keyframes pp-ring-fill  { to { stroke-dashoffset: var(--off); } }
@keyframes pp-flame      { 0%, 100% { transform: scale(1) rotate(-3deg); } 50% { transform: scale(1.18) rotate(4deg); } }
@keyframes pp-logo-halo  { 0%, 100% { box-shadow: 0 0 0 0 rgba(34, 211, 238, 0.40); } 50% { box-shadow: 0 0 0 8px rgba(34, 211, 238, 0); } }
@keyframes pp-ecg-draw   { 0% { stroke-dashoffset: 120; opacity: 0.55; } 50% { stroke-dashoffset: 0; opacity: 1; } 100% { stroke-dashoffset: -120; opacity: 0.55; } }
@keyframes pp-dot-pulse  { 0%, 100% { transform: scale(1); opacity: 1; } 50% { transform: scale(1.4); opacity: 0.45; } }
@keyframes pp-coin-fly   {
    0%   { opacity: 0; transform: translate(0, 0) rotate(0deg) scale(0.4); }
    15%  { opacity: 1; }
    100% { opacity: 0; transform: translate(var(--dx), var(--dy)) rotate(var(--rot)) scale(0.85); }
}
@keyframes pp-toast-pop  {
    0%   { opacity: 0; transform: translateY(10px) scale(0.92); }
    18%  { opacity: 1; transform: translateY(0) scale(1); }
    78%  { opacity: 1; transform: translateY(0) scale(1); }
    100% { opacity: 0; transform: translateY(-12px) scale(0.96); }
}

/* ===== Hide default Streamlit chrome ===== */
#MainMenu,
footer,
header[data-testid="stHeader"],
div[data-testid="stToolbar"],
div[data-testid="stDecoration"],
div[data-testid="stStatusWidget"],
a[href*="streamlit.io/cloud"],
.stAppDeployButton,
[data-testid="stAppDeployButton"],
[data-testid="viewerBadge_container"],
#stDecoration {
    display: none !important;
    visibility: hidden !important;
    height: 0 !important;
}

/* ===== Theme toggle pill ===== */
.pp-theme-toggle div[data-testid="stButton"] > button {
    border-radius: 999px !important;
    border: 1px solid var(--pp-border-hover) !important;
    background: var(--pp-bg-elev) !important;
    color: var(--pp-text) !important;
    font-weight: 700 !important;
}

/* ===== Responsive ===== */
@media (max-width: 720px) {
    .pp-hero { padding: 1.1rem 1.1rem; gap: 16px; justify-content: center; }
    .pp-hero-stats { grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 7px; }
    .pp-stat-val { font-size: 1.05rem; }
    .pp-ring { width: 132px; height: 132px; }
    .pp-ring-num { font-size: 2.3rem; }
    [data-testid="stMetricValue"], [data-testid="stMetricValue"] div { font-size: 1.4rem !important; }
}

@media (prefers-reduced-motion: reduce) {
    .stApp::before,
    .main .block-container,
    [data-testid="stMainBlockContainer"],
    [data-testid="stMainBlockContainer"] > [data-testid="stVerticalBlock"] > *,
    section[data-testid="stSidebar"] [data-testid="stSidebarNav"] a,
    [data-testid="stMetric"],
    [data-testid="stMetric"]::before,
    [data-testid="stProgress"] > div > div > div,
    [data-testid="stVerticalBlockBorderWrapper"]:has(.pp-addx-marker)::before,
    button[data-testid="stBaseButton-primary"],
    button[data-testid="stBaseButton-primary"]::after,
    button[data-testid="stBaseButton-primaryFormSubmit"],
    button[data-testid="stBaseButton-primaryFormSubmit"]::after,
    .pp-card, .pp-header-bar, .pp-header-bar::after, .pp-logo-shell, .pp-pulse-line,
    .pp-ledger-row, .pp-alert, .pp-alert-dot, .pp-burst-toast, .pp-coin,
    .pp-hero, .pp-ring-num, .pp-hero-emoji, .pp-addx-icon, .pp-flame {
        animation: none !important;
        opacity: 1 !important;
        transform: none !important;
    }
    .pp-ring .pp-ring-bar { animation: none !important; stroke-dashoffset: var(--off) !important; }
}

/* ===== More native widgets that default to the dark base ===== */
[data-testid="stCode"], [data-testid="stCode"] pre, .stApp pre {
    background: var(--pp-bg-elev) !important;
    color: var(--pp-text) !important;
    border: 1px solid var(--pp-border);
    border-radius: 12px;
}
[data-testid="stCode"] code, .stApp pre code { background: transparent !important; color: var(--pp-text) !important; }
[data-testid="stJson"], [data-testid="stJson"] * { background: var(--pp-bg-elev) !important; color: var(--pp-text) !important; }

button[data-testid^="stBaseButton-secondary"],
button[data-testid^="stBaseButton-pills"],
button[data-testid^="stBaseButton-segmented"],
button[data-testid="stBaseButton-minimal"] {
    background: var(--pp-bg-elev) !important;
    color: var(--pp-text) !important;
    border: 1px solid var(--pp-border) !important;
}
button[data-testid^="stBaseButton-pillsActive"],
button[data-testid^="stBaseButton-segmented_controlActive"] {
    background: var(--pp-grad) !important;
    color: #ffffff !important;
    border: none !important;
}
button[data-testid^="stBaseButton-"] p, button[data-testid^="stBaseButton-"] span { color: inherit !important; }

ul[data-testid="stSelectboxVirtualDropdown"],
ul[data-testid="stSelectboxVirtualDropdown"] li,
li[role="option"] *,
div[data-baseweb="menu"] * { color: var(--pp-text) !important; }
ul[data-testid="stSelectboxVirtualDropdown"] { background: var(--pp-bg-card) !important; }

[data-testid="stTooltipContent"], div[data-baseweb="tooltip"] > div {
    background: var(--pp-bg-card) !important;
    color: var(--pp-text) !important;
    border: 1px solid var(--pp-border) !important;
}
span[data-baseweb="tag"] { background: var(--pp-accent-soft) !important; }
span[data-baseweb="tag"] * { color: var(--pp-text) !important; }
[data-testid="stSlider"] [data-testid="stTickBarMin"], [data-testid="stSlider"] [data-testid="stTickBarMax"] { color: var(--pp-muted) !important; }
[data-testid="stSidebarContent"], [data-testid="stSidebarUserContent"], [data-testid="stSidebarHeader"] { background: transparent !important; }
[data-testid="stBottom"], [data-testid="stBottomBlockContainer"] { background: transparent !important; }
[data-testid="stStatus"], [data-testid="stStatusWidget"] details { background: var(--pp-bg-card) !important; border-color: var(--pp-border) !important; }
[data-testid="stImage"] img { border-radius: 14px; }
.stApp [data-testid="stMarkdownContainer"] table { border-color: var(--pp-border) !important; }
.stApp [data-testid="stMarkdownContainer"] th { background: var(--pp-bg-elev) !important; }
.stApp [data-testid="stMarkdownContainer"] td, .stApp [data-testid="stMarkdownContainer"] th { border-color: var(--pp-border) !important; }

/* ===== Checkboxes, radios, disabled fields: never blank/dark boxes in light mode ===== */
label[data-baseweb="checkbox"] > span:first-child,
[data-testid="stCheckbox"] label > span:first-child {
    background: var(--pp-bg-input) !important;
    border: 2px solid var(--pp-muted) !important;
    border-radius: 6px !important;
}
label[data-baseweb="checkbox"]:has(input:checked) > span:first-child,
[data-testid="stCheckbox"] label:has(input:checked) > span:first-child {
    background: var(--pp-grad) !important;
    border-color: transparent !important;
}
label[data-baseweb="radio"] > div:first-child {
    background: var(--pp-bg-input) !important;
    border: 2px solid var(--pp-muted) !important;
}
label[data-baseweb="radio"]:has(input:checked) > div:first-child {
    background: var(--pp-accent) !important;
    border-color: var(--pp-accent) !important;
}
input:disabled, textarea:disabled {
    opacity: 0.75 !important;
    -webkit-text-fill-color: var(--pp-muted) !important;
}
div[data-baseweb="input"]:has(input:disabled),
div[data-baseweb="select"][aria-disabled="true"] > div {
    background: var(--pp-bg-elev) !important;
}
[data-testid="stForm"] { background: var(--pp-bg-card-2) !important; }

/* ===== Account chip (top-right) ===== */
.st-key-pp_account {
    position: fixed;
    top: 12px;
    right: 18px;
    z-index: 1000001;
    width: max-content !important;
}
.st-key-pp_account button {
    border-radius: 999px !important;
    padding: 5px 16px 5px 8px !important;
    background: var(--pp-bg-card) !important;
    border: 1.5px solid var(--pp-border-hover) !important;
    box-shadow: var(--pp-shadow) !important;
    font-weight: 800 !important;
    color: var(--pp-text) !important;
    min-height: 46px;
}
.st-key-pp_account button:hover { box-shadow: var(--pp-shadow-hover) !important; transform: translateY(-1px); }
.st-key-pp_account button svg { color: var(--pp-accent) !important; fill: var(--pp-accent) !important; }
[data-testid="stPopoverBody"] { min-width: 320px; }

.pp-acct-card { display: flex; align-items: center; gap: 12px; margin-bottom: 0.5rem; }
.pp-acct-avatar {
    width: 48px; height: 48px; flex-shrink: 0;
    border-radius: 50%;
    display: grid; place-items: center;
    font-size: 1.3rem; font-weight: 900; color: #ffffff;
    background: var(--pp-grad);
    box-shadow: 0 6px 16px rgba(37, 99, 235, 0.35);
}
.pp-acct-name { font-size: 1.02rem; font-weight: 800; color: var(--pp-text); line-height: 1.2; }
.pp-acct-sub { font-size: 0.78rem; color: var(--pp-muted); margin-top: 2px; }
.pp-acct-status {
    display: inline-block; margin-top: 5px;
    font-size: 0.68rem; font-weight: 800; letter-spacing: 0.4px; text-transform: uppercase;
    padding: 2px 10px; border-radius: 999px;
    background: var(--pp-accent-soft); color: var(--pp-ok-text);
    border: 1px solid var(--pp-border-hover);
}
.pp-acct-status.guest { background: var(--pp-alert-warn-bg); color: var(--pp-warn-text); border-color: rgba(251, 191, 36, 0.45); }
@media (max-width: 720px) { .st-key-pp_account { right: 10px; top: 10px; } }
__LIGHT_ONLY__
</style>
'''


def detect_native_base() -> str | None:
    """Streamlit's own active base theme ('light'/'dark'), or None when it cannot be determined."""
    try:
        t = st.context.theme.type  # Streamlit >= 1.46: reflects what the browser is actually showing
        if t in ("light", "dark"):
            return t
    except Exception:
        pass
    try:
        b = st.get_option("theme.base")
        if b in ("light", "dark"):
            return b
    except Exception:
        pass
    return None


def build_pocketpulse_css(dark_mode: bool = True, native_base: str | None = None) -> str:
    """PocketPulse neon-fintech theme: navy/aurora dark mode and a high-contrast light mode."""
    palette = _DARK_PALETTE if dark_mode else _LIGHT_PALETTE
    target = "dark" if dark_mode else "light"
    flip = _FLIP_NATIVE_CSS if (native_base in ("light", "dark") and native_base != target) else ""
    return _CSS_TEMPLATE.replace("__PALETTE__", palette).replace("__LIGHT_ONLY__", flip)


def _logo_toggle_data_uri(logo_path: Path | None) -> str | None:
    """Small (96px) PNG data-URI of the logo for the floating sidebar toggle."""
    if not logo_path or not Path(logo_path).is_file():
        return None
    try:
        from PIL import Image

        with Image.open(logo_path) as raw:
            img = raw.convert("RGB")
        img.thumbnail((96, 96))
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return _image_to_data_uri(Path(logo_path))


def build_sidebar_toggle_css(logo_path: Path | None = None) -> str:
    """Floating top-left logo button (it opens/closes the sidebar) + layout tweaks that go with it."""
    uri = _logo_toggle_data_uri(logo_path)
    face = f"background: #0b1220 url({uri}) center / cover no-repeat;" if uri else "background: #0b1220;"
    fallback_glyph = "" if uri else '#pp-sidebar-toggle::after { content: "P"; position: absolute; inset: 0; display: grid; place-items: center; color: #34d399; font-weight: 900; font-size: 1.3rem; }'
    return f"""<style>
#pp-sidebar-toggle {{
    position: fixed;
    top: 12px;
    left: 14px;
    width: 48px;
    height: 48px;
    z-index: 1000002;
    padding: 0;
    border: 0;
    border-radius: 16px;
    cursor: pointer;
    background: conic-gradient(from var(--pp-angle), #22d3ee, #34d399, #3b82f6, #a78bfa, #22d3ee);
    animation: pp-spin 6s linear infinite;
    box-shadow: 0 6px 20px rgba(34, 211, 238, 0.35);
    transition: transform 0.2s cubic-bezier(0.34, 1.56, 0.64, 1), box-shadow 0.2s ease;
}}
#pp-sidebar-toggle::before {{
    content: "";
    position: absolute;
    inset: 2.5px;
    border-radius: 13.5px;
    {face}
}}
{fallback_glyph}
#pp-sidebar-toggle:hover {{ transform: scale(1.09) rotate(-3deg); box-shadow: 0 10px 28px rgba(34, 211, 238, 0.55); }}
#pp-sidebar-toggle:active {{ transform: scale(0.93); }}
#pp-sidebar-toggle:focus-visible {{ outline: 3px solid var(--pp-accent-2); outline-offset: 3px; }}

/* Room for the logo button: sidebar header and (when the sidebar is closed) the top of the page */
section[data-testid="stSidebar"] [data-testid="stSidebarHeader"] {{ min-height: 70px; }}
[data-testid="stMainBlockContainer"] {{ padding-top: 4.9rem !important; }}
</style>"""


def render_sidebar_toggle_script() -> None:
    """Creates the floating logo button in the host page; clicking it clicks Streamlit's own sidebar control."""
    script = """<script>
(function () {
  try {
    var doc = window.parent.document;
    var btn = doc.getElementById('pp-sidebar-toggle');
    if (!btn) {
      btn = doc.createElement('button');
      btn.id = 'pp-sidebar-toggle';
      btn.type = 'button';
      btn.setAttribute('aria-label', 'Show or hide the sidebar');
      btn.title = 'Show / hide sidebar';
      doc.body.appendChild(btn);
    }
    btn.onclick = function () {
      var sb = doc.querySelector('section[data-testid="stSidebar"]');
      var open = !sb || sb.getAttribute('aria-expanded') !== 'false';
      var closeSels = ['[data-testid="stSidebarCollapseButton"] button', '[data-testid="stSidebarCollapseButton"]'];
      var openSels = ['[data-testid="stExpandSidebarButton"]', '[data-testid="stSidebarCollapsedControl"] button',
                      '[data-testid="stSidebarCollapsedControl"]', '[data-testid="collapsedControl"] button',
                      '[data-testid="collapsedControl"]'];
      var order = (open ? closeSels.concat(openSels) : openSels.concat(closeSels));
      for (var i = 0; i < order.length; i++) {
        var el = doc.querySelector(order[i]);
        if (el) { el.click(); return; }
      }
    };
  } catch (e) { /* host page not reachable: native sidebar arrow still works */ }
})();
</script>"""
    if hasattr(st, "iframe"):  # newer Streamlit (components.v1.html is being retired)
        st.iframe(script, height=1)
    else:
        import streamlit.components.v1 as components

        components.html(script, height=0)


def render_brand_logo_html(
    logo_path: Path | None = None,
    size: int = 48,
    show_wordmark: bool = True,
    tagline: str = "Smart student money tracker",
    show_logo: bool = True,
) -> str:
    """PocketPulse logo (custom image if found, otherwise animated wallet + pulse SVG)."""
    resolved = logo_path if logo_path is not None else find_logo_path()
    data_uri = _image_to_data_uri(resolved)

    if data_uri:
        media = f'<img src="{data_uri}" alt="PocketPulse logo" class="pp-logo-img" />'
    else:
        media = (
            '<svg class="pp-logo-svg" viewBox="0 0 100 100" xmlns="http://www.w3.org/2000/svg">'
            '<rect x="16" y="27" width="68" height="46" rx="12" fill="#0f172a" stroke="#34d399" stroke-width="4"/>'
            '<path d="M16 41 H84" stroke="#06b6d4" stroke-width="2.5" opacity="0.5"/>'
            '<circle cx="72" cy="34" r="2.8" fill="#fbbf24"/>'
            '<path class="pp-pulse-line" d="M24 58 H37 L44 44 L51 67 L58 51 L63 58 H76" '
            'fill="none" stroke="#34d399" stroke-width="4.5" stroke-linecap="round" stroke-linejoin="round"/>'
            '</svg>'
        )

    wordmark = ""
    if show_wordmark:
        wordmark = (
            '<div class="pp-wordmark">'
            '<div class="pp-brand-name">Pocket<span>Pulse</span></div>'
            f'<div class="pp-brand-tag">{html.escape(tagline)}</div>'
            '</div>'
        )

    shell = (
        f'<div class="pp-logo-shell" style="width:{int(size)}px;height:{int(size)}px;">'
        f'<div class="pp-logo-inner">{media}</div>'
        f'</div>'
        if show_logo
        else ""
    )
    return _clean_html(f'<div class="pp-brand">{shell}{wordmark}</div>')


def render_page_header_html(
    page_label: str,
    subtitle: str = "Track, scan, split & save smarter",
    logo_path: Path | None = None,
) -> str:
    """Consistent branded header strip across all 7 PocketPulse pages."""
    return _clean_html(
        f'<div class="pp-header-bar">'
        f'{render_brand_logo_html(logo_path=logo_path, size=44, show_wordmark=True, tagline=subtitle)}'
        f'<span class="pp-page-pill">{html.escape(page_label)}</span>'
        f'</div>'
    )


def compute_logging_streak(expenses_df: pd.DataFrame, today: date | None = None) -> int:
    """Consecutive days (ending today, or yesterday if nothing is logged yet today) with >=1 expense logged."""
    if expenses_df is None or expenses_df.empty:
        return 0
    today = today or date.today()
    logged = {str(d)[:10] for d in expenses_df["date"]}
    cursor = today if today.isoformat() in logged else today - timedelta(days=1)
    streak = 0
    while cursor.isoformat() in logged:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def compute_pulse_score(bundle: dict[str, Any], today: date | None = None) -> dict[str, Any]:
    """0-100 money-health score from runway (50), budget pace (30) and impulse control (20)."""
    today = today or date.today()
    profile = bundle["profile"]
    forecast = bundle["forecast"]
    expenses_df = bundle["expenses_df"]

    horizon = max(1, int(forecast.days_to_allowance))
    runway = 1.0 if forecast.survives_full_horizon else min(1.0, forecast.smart_runway_days / horizon)

    budget = max(1.0, float(profile.get("monthly_budget") or 1.0))
    month_spend = 0.0
    impulse_share = 0.0
    if expenses_df is not None and not expenses_df.empty:
        ym = today.strftime("%Y-%m")
        in_month = expenses_df[expenses_df["date"].astype(str).str.slice(0, 7) == ym]
        month_spend = float(in_month["amount"].sum())
        cutoff = (today - timedelta(days=29)).isoformat()
        last30 = expenses_df[expenses_df["date"].astype(str).str.slice(0, 10) >= cutoff]
        total30 = float(last30["amount"].sum())
        if total30 > 0 and "is_impulse" in last30.columns:
            impulse_share = float(last30.loc[last30["is_impulse"].astype(bool), "amount"].sum()) / total30

    days_in_month = calendar.monthrange(today.year, today.month)[1]
    month_progress = today.day / days_in_month
    overshoot = month_spend / budget - month_progress
    budget_comp = max(0.0, min(1.0, 1.0 - max(0.0, overshoot) * 2.0))
    impulse_comp = max(0.0, min(1.0, 1.0 - impulse_share * 1.5))

    score = int(round(50 * runway + 30 * budget_comp + 20 * impulse_comp))
    score = max(0, min(100, score))
    if score >= 75:
        label, tone = "Strong", "good"
    elif score >= 50:
        label, tone = "Steady", "mid"
    else:
        label, tone = "At risk", "bad"
    return {"score": score, "label": label, "tone": tone}


def render_hero_html(bundle: dict[str, Any]) -> str:
    """Animated runway ring + friendly status + Safe-today / Pulse-score / Streak stats."""
    profile = bundle["profile"]
    forecast = bundle["forecast"]
    expenses_df = bundle["expenses_df"]
    today = date.today()

    horizon = max(1, int(forecast.days_to_allowance))
    days_left = horizon if forecast.survives_full_horizon else max(0, int(forecast.smart_runway_days))
    days_left = min(days_left, horizon)
    frac = max(0.0, min(1.0, days_left / horizon))

    risk = forecast.risk_level
    state = {"Critical": "danger", "Watch": "warn"}.get(risk, "ok")
    emoji = {"danger": "😬", "warn": "🤔", "ok": "😎"}[state]
    grad = {
        "ok": ("#22d3ee", "#34d399"),
        "warn": ("#fbbf24", "#fb923c"),
        "danger": ("#fb7185", "#f472b6"),
    }[state]

    first_name = str(profile.get("name", "there")).split()[0]
    if state == "ok":
        headline = f"You're cruising, {html.escape(first_name)}."
        detail = (
            f"Your balance lasts until payday ({horizon} days away). "
            f"Stay under {format_inr(forecast.safe_daily_cap)}/day and you'll finish with "
            f"about {format_inr(forecast.projected_balance_at_allowance)} spare."
        )
    else:
        when = forecast.crash_date.strftime("%d %b") if forecast.crash_date else "soon"
        tone_word = "Tight stretch" if state == "warn" else "Heads up"
        headline = f"{tone_word}, {html.escape(first_name)}. At this pace you run out on {when}."
        detail = (
            f"That is {days_left} day(s) of money for {horizon} days to payday. "
            f"Keep spending under {format_inr(forecast.safe_daily_cap)}/day to make it."
        )

    spent_today = 0.0
    if expenses_df is not None and not expenses_df.empty:
        spent_today = float(
            expenses_df.loc[expenses_df["date"].astype(str).str.slice(0, 10) == today.isoformat(), "amount"].sum()
        )
    safe_today = max(0.0, float(forecast.safe_daily_cap) - spent_today)
    safe_cls = "good" if safe_today > 0 else "bad"

    pulse = compute_pulse_score(bundle, today)
    streak = compute_logging_streak(expenses_df, today)
    streak_html = (
        f'<span class="pp-flame">🔥</span> {streak}<small>day{"s" if streak != 1 else ""}</small>'
        if streak > 0
        else '0<small>log one today!</small>'
    )

    radius = 62
    circ = 2 * 3.14159265 * radius
    off = circ * (1 - frac)

    return _clean_html(
        f'''
        <div class="pp-hero is-{state}">
          <div class="pp-ring" style="--c:{circ:.1f};--off:{off:.1f};">
            <svg viewBox="0 0 156 156">
              <defs>
                <linearGradient id="pp-ring-grad" x1="0%" y1="0%" x2="100%" y2="100%">
                  <stop offset="0%" stop-color="{grad[0]}"/>
                  <stop offset="100%" stop-color="{grad[1]}"/>
                </linearGradient>
              </defs>
              <circle class="pp-ring-track" cx="78" cy="78" r="{radius}" fill="none" stroke-width="13"/>
              <circle class="pp-ring-bar" cx="78" cy="78" r="{radius}" fill="none" stroke="url(#pp-ring-grad)" stroke-width="13"/>
            </svg>
            <div class="pp-ring-center">
              <div class="pp-ring-num">{days_left}</div>
              <div class="pp-ring-lbl">days of money left</div>
              <div class="pp-ring-sub">of {horizon} to payday</div>
            </div>
          </div>
          <div class="pp-hero-main">
            <div class="pp-hero-emoji">{emoji}</div>
            <div class="pp-hero-headline">{headline}</div>
            <div class="pp-hero-detail">{html.escape(detail)}</div>
            <div class="pp-hero-stats">
              <div class="pp-stat"><div class="pp-stat-lbl">Safe to spend today</div>
                <div class="pp-stat-val {safe_cls}">{html.escape(format_inr(safe_today))}</div></div>
              <div class="pp-stat"><div class="pp-stat-lbl">Pulse score</div>
                <div class="pp-stat-val {pulse["tone"]}">{pulse["score"]}<small>/100 · {pulse["label"]}</small></div></div>
              <div class="pp-stat"><div class="pp-stat-lbl">Logging streak</div>
                <div class="pp-stat-val">{streak_html}</div></div>
            </div>
          </div>
        </div>
        '''
    )


def render_account_card_html(name: str, subtitle: str, auth_user: dict[str, Any] | None) -> str:
    """User details card shown inside the top-right account popover."""
    shown = str((auth_user or {}).get("display_name") or name or "Student")
    initial = html.escape(shown.strip()[:1].upper() or "S")
    if auth_user:
        provider = str(auth_user.get("auth_provider", "")).title()
        status = f'<span class="pp-acct-status">Synced · {html.escape(provider)}</span>'
    else:
        status = '<span class="pp-acct-status guest">Guest mode</span>'
    return _clean_html(
        f'<div class="pp-acct-card">'
        f'<div class="pp-acct-avatar">{initial}</div>'
        f'<div><div class="pp-acct-name">{html.escape(shown)}</div>'
        f'<div class="pp-acct-sub">{html.escape(subtitle)}</div>{status}</div>'
        f'</div>'
    )


def render_ledger_row_html(
    title: str,
    meta: str,
    amount_str: str,
    kind: str = "debit",
    row_idx: int = 0,
) -> str:
    """Clean fintech ledger row."""
    safe_kind = kind if kind in {"debit", "credit", "pending"} else "debit"
    return _clean_html(
        f'<div class="pp-ledger-row is-{safe_kind}" style="--row-idx:{int(row_idx)};">'
        f'<div class="pp-ledger-info">'
        f'<div class="pp-ledger-title">{html.escape(title)}</div>'
        f'<div class="pp-ledger-meta">{html.escape(meta)}</div>'
        f'</div>'
        f'<div class="pp-ledger-amt">{html.escape(amount_str)}</div>'
        f'</div>'
    )


def render_pulse_alert_html(
    title: str,
    detail: str,
    severity: str = "warn",
    badge: str = "",
) -> str:
    """Sleek budget runway, autopay, split, or 3-day coupon expiry alert."""
    sev = severity if severity in {"danger", "warn", "ok"} else "warn"
    badge_html = f'<div class="pp-alert-badge">{html.escape(badge)}</div>' if badge else ""
    return _clean_html(
        f'<div class="pp-alert {sev}">'
        f'<span class="pp-alert-dot"></span>'
        f'<div class="pp-alert-body">'
        f'{badge_html}'
        f'<div class="pp-alert-title">{html.escape(title)}</div>'
        f'<div class="pp-alert-detail">{html.escape(detail)}</div>'
        f'</div>'
        f'</div>'
    )


def trigger_coin_burst(st_session_state: Any, label: str = "Expense logged!") -> None:
    st_session_state["pp_coin_burst"] = {"id": uuid.uuid4().hex, "label": label}


def render_coin_burst_html(st_session_state: Any) -> str:
    burst = st_session_state.pop("pp_coin_burst", None)
    if not burst:
        return ""

    vectors = [
        (-115, -78, -190, 0), (-78, -112, 160, 35), (-30, -128, -120, 65),
        (26, -122, 180, 20), (74, -108, 220, 55), (115, -72, -160, 85),
        (-98, -18, 130, 105), (98, -22, -150, 75), (-46, 36, 110, 125), (50, 32, -110, 115),
    ]
    coins = "".join(
        f'<span class="pp-coin" style="--dx:{dx}px;--dy:{dy}px;--rot:{rot}deg;--delay:{delay}ms;">₹</span>'
        for dx, dy, rot, delay in vectors
    )
    burst_id = html.escape(str(burst["id"]))
    return _clean_html(
        f'<div id="pp-burst-{burst_id}" class="pp-burst-overlay" data-burst="{burst_id}" aria-hidden="true">'
        f'{coins}'
        f'<div class="pp-burst-toast">✨ {html.escape(str(burst["label"]))}</div>'
        f'</div>'
    )


# ==============================================================================
# 6. Polite Social Ledger Reminder Links (WhatsApp & Email)
# ==============================================================================

def build_polite_reminder_message(
    person_name: str,
    amount: float,
    description: str,
    direction: str = "owed_to_me",
    tone: str = "Casual & Friendly",
    sender_name: str = "",
) -> str:
    amt_txt = f"₹{float(amount):,.2f}"
    who = person_name.strip() or "hey"
    desc = description.strip() or "our recent split"
    signoff = f" — {sender_name.strip()}" if sender_name.strip() else ""

    if direction == "i_owe":
        if tone == "Short & Sweet":
            return f"Hey {who}, quick note that I still owe you {amt_txt} for {desc}. Will clear it soon!{signoff}"
        if tone == "Professional":
            return (
                f"Hi {who}, just a quick confirmation that I have {amt_txt} pending towards you "
                f"for {desc}. I will settle this shortly. Thanks!{signoff}"
            )
        return (
            f"Hey {who}! Just keeping track so I don't forget — I owe you {amt_txt} for {desc}. "
            f"Will send it over soon!{signoff}"
        )

    if tone == "Short & Sweet":
        return f"Hey {who}! Friendly nudge on {amt_txt} for {desc} whenever you get a moment. Thanks!{signoff}"
    if tone == "Professional":
        return (
            f"Hi {who}, hope you're doing well. This is a polite reminder regarding the pending "
            f"balance of {amt_txt} for {desc}. Please let me know once convenient to settle. Thanks!{signoff}"
        )
    return (
        f"Hey {who}! Hope your day is going well 😊 Just a gentle nudge about {amt_txt} "
        f"for {desc}. No rush at all — whenever you get a chance!{signoff}"
    )


def build_whatsapp_url(phone: str, message: str) -> str:
    from urllib.parse import quote
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 10:
        digits = "91" + digits
    encoded = quote(message)
    return f"https://wa.me/{digits}?text={encoded}" if digits else f"https://wa.me/?text={encoded}"


def build_mailto_url(email: str, subject: str, body: str) -> str:
    from urllib.parse import quote
    return f"mailto:{(email or '').strip()}?subject={quote(subject)}&body={quote(body)}"


# ==============================================================================
# 7. Itemized Receipt Splitting & Debt Simplification (Min Transfers)
# ==============================================================================

def compute_group_balances(
    members: list[str],
    bills: list[dict[str, Any]],
) -> tuple[dict[str, float], dict[str, float], dict[str, float]]:
    paid: dict[str, float] = {m: 0.0 for m in members}
    share: dict[str, float] = {m: 0.0 for m in members}

    for b in bills:
        payer = str(b.get("paid_by", "")).strip()
        tax_mult = 1.0 + max(0.0, float(b.get("tax_pct", 0.0) or 0.0)) / 100.0
        bill_total = 0.0
        for it in b.get("items", []):
            amt = float(it.get("amount", 0.0) or 0.0)
            consumers = [c for c in it.get("consumers", []) if c in share]
            if amt <= 0 or not consumers:
                continue
            item_with_tax = amt * tax_mult
            bill_total += item_with_tax
            per_head = item_with_tax / len(consumers)
            for c in consumers:
                share[c] += per_head
        payments = {str(k): float(v or 0.0) for k, v in (b.get("payments") or {}).items() if str(k) in paid}
        pay_sum = sum(payments.values())
        if payments and pay_sum > 0:
            # Several people paid: scale to the exact computed bill total so rounding never skews balances
            for name, amt in payments.items():
                paid[name] += bill_total * (amt / pay_sum)
        elif payer in paid:
            paid[payer] += bill_total

    net = {m: round(round(paid[m], 2) - round(share[m], 2), 2) for m in members}
    paid = {m: round(paid[m], 2) for m in members}
    share = {m: round(share[m], 2) for m in members}
    return paid, share, net


def simplify_debts(net_balances: dict[str, float]) -> list[tuple[str, str, float]]:
    debtors = [[p, round(-b, 2)] for p, b in net_balances.items() if b < -0.01]
    creditors = [[p, round(b, 2)] for p, b in net_balances.items() if b > 0.01]
    debtors.sort(key=lambda x: x[1], reverse=True)
    creditors.sort(key=lambda x: x[1], reverse=True)

    transfers: list[tuple[str, str, float]] = []
    i, j = 0, 0
    while i < len(debtors) and j < len(creditors):
        d_name, d_amt = debtors[i]
        c_name, c_amt = creditors[j]
        settle = round(min(d_amt, c_amt), 2)
        if settle > 0.01:
            transfers.append((d_name, c_name, settle))
        debtors[i][1] = round(d_amt - settle, 2)
        creditors[j][1] = round(c_amt - settle, 2)
        if debtors[i][1] <= 0.01:
            i += 1
        if creditors[j][1] <= 0.01:
            j += 1
    return transfers