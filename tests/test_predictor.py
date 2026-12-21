"""Unit tests for PocketPulse runway prediction, autopay scheduling, and quick parser."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pandas as pd

import db
import nlp_parser
import predictor


def test_quick_expense_parser_engineering() -> None:
    cats = db.STUDENT_CATEGORIES["Engineering Hosteller"]
    parsed = nlp_parser.parse_quick_expense("zomato paneer roll 240 night", "Engineering Hosteller", cats)
    assert parsed.amount == 240.0
    assert parsed.category == "Late Night Food"
    assert parsed.time_of_day == "Late Night"
    assert parsed.is_impulse is True
    assert parsed.payment_mode == "UPI"

    cash_parsed = nlp_parser.parse_quick_expense("tapri chai 25 cash", "Engineering Hosteller", cats)
    assert cash_parsed.amount == 25.0
    assert cash_parsed.category == "Chai & Snacks"
    assert cash_parsed.payment_mode == "Cash"


def test_autopay_shortens_smart_runway_vs_naive() -> None:
    today = date(2026, 12, 18)
    expenses_df = pd.DataFrame(
        [
            {"date": (today - timedelta(days=i)).isoformat(), "amount": 100.0, "time_of_day": "Afternoon", "is_impulse": False}
            for i in range(10)
        ]
    )
    autopays_df = pd.DataFrame(
        [
            {
                "id": 1,
                "name": "AI Pro Trial",
                "amount": 1200.0,
                "frequency": "Monthly",
                "next_due_date": (today + timedelta(days=2)).isoformat(),
                "is_trial_trap": True,
                "is_active": True,
            }
        ]
    )

    burn = predictor.compute_daily_burn(expenses_df, reference_date=today)
    assert burn.simple_daily_avg == 100.0

    # Balance 1500: naive says 15 days; smart deducts ₹1200 on day 2 so balance crashes around day 3
    forecast = predictor.simulate_runway(
        current_balance=1500.0,
        burn=burn,
        autopays_df=autopays_df,
        next_allowance_date=today + timedelta(days=15),
        reference_date=today,
        horizon_days=30,
    )
    assert forecast.naive_days == 15
    assert forecast.smart_runway_days < forecast.naive_days
    assert forecast.smart_runway_days <= 4
    assert forecast.risk_level == "Critical"

    # Canceling the trial trap extends runway back to ~15 days
    sim = predictor.simulate_runway(
        current_balance=1500.0,
        burn=burn,
        autopays_df=autopays_df,
        next_allowance_date=today + timedelta(days=15),
        reference_date=today,
        horizon_days=30,
        skip_autopay_ids={1},
    )
    assert sim.smart_runway_days >= 14


def test_db_seed_and_autopay_mark_paid(tmp_path: Path) -> None:
    test_db = tmp_path / "test_pp.db"
    db.init_db(test_db)
    profiles = db.list_profiles(test_db)
    assert len(profiles) == 2

    pid = profiles[0]["id"]
    initial_bal = float(profiles[0]["current_balance"])
    autopays = db.get_autopays_df(pid, test_db)
    first_ap = autopays.iloc[0]
    old_due = first_ap["next_due_date"]

    db.mark_autopay_paid(int(first_ap["id"]), db_path=test_db)

    updated_profile = db.get_profile(pid, test_db)
    assert updated_profile["current_balance"] == max(0.0, initial_bal - float(first_ap["amount"]))

    updated_ap = db.get_autopays_df(pid, test_db)
    new_due = updated_ap[updated_ap["id"] == first_ap["id"]].iloc[0]["next_due_date"]
    assert new_due > old_due
