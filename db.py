"""SQLite persistence, custom expense categories, atomic edits, and demo seeding for PocketPulse."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "pocketpulse.db"

DEFAULT_CATEGORY_COLORS: list[str] = [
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
    "#22c55e",
    "#06b6d4",
]

STUDENT_CATEGORIES: dict[str, list[str]] = {
    "Engineering Hosteller": [
        "Mess & Canteen",
        "Chai & Snacks",
        "Late Night Food",
        "Xerox & Lab/Books",
        "Auto & Travel",
        "Hostel & Wi-Fi",
        "Fest & Social",
        "Subscriptions & Apps",
        "Shopping & Gear",
    ],
    "Engineering Day Scholar": [
        "College Canteen",
        "Bus / Metro / Fuel",
        "Chai & Snacks",
        "Xerox & Lab/Books",
        "Late Night Food",
        "Fest & Social",
        "Subscriptions & Apps",
        "Mobile & Data",
        "Shopping & Gear",
    ],
    "School Student": [
        "School Canteen",
        "Coaching & Tuition",
        "Books & Stationery",
        "Bus / Auto Travel",
        "Snacks & Cold Coffee",
        "Subscriptions & Apps",
        "Games & Hangouts",
        "School Events",
    ],
}

PAYMENT_MODES = ["UPI", "Cash", "Card", "Autopay"]
TIME_SLOTS = ["Morning", "Afternoon", "Evening", "Late Night"]


@contextmanager
def get_connection(db_path: Path | str = DEFAULT_DB_PATH) -> Iterator[sqlite3.Connection]:
    """Open a SQLite connection, commit/rollback transaction, and always close."""
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _seed_profile_categories(conn: sqlite3.Connection, profile_id: int, student_type: str) -> None:
    """Ensure a profile has its persona defaults plus any historical category names."""
    today_iso = date.today().isoformat()
    defaults = STUDENT_CATEGORIES.get(student_type, STUDENT_CATEGORIES["Engineering Hosteller"])

    for idx, cat_name in enumerate(defaults):
        color = DEFAULT_CATEGORY_COLORS[idx % len(DEFAULT_CATEGORY_COLORS)]
        conn.execute(
            """
            INSERT OR IGNORE INTO categories (profile_id, name, color, is_default, created_at)
            VALUES (?, ?, ?, 1, ?)
            """,
            (profile_id, cat_name, color, today_iso),
        )

    # Migrate any distinct custom category strings already used in expenses, autopays, or bills
    existing_rows = conn.execute(
        """
        SELECT DISTINCT TRIM(category) AS cat FROM expenses WHERE profile_id = ? AND TRIM(category) != ''
        UNION
        SELECT DISTINCT TRIM(category) AS cat FROM autopays WHERE profile_id = ? AND TRIM(category) != ''
        UNION
        SELECT DISTINCT TRIM(category) AS cat FROM bills WHERE profile_id = ? AND TRIM(category) != ''
        """,
        (profile_id, profile_id, profile_id),
    ).fetchall()
    cur_count = conn.execute(
        "SELECT COUNT(*) FROM categories WHERE profile_id = ?", (profile_id,)
    ).fetchone()[0]
    for offset, row in enumerate(existing_rows):
        cat_name = str(row["cat"]).strip()
        if not cat_name:
            continue
        color = DEFAULT_CATEGORY_COLORS[(cur_count + offset) % len(DEFAULT_CATEGORY_COLORS)]
        conn.execute(
            """
            INSERT OR IGNORE INTO categories (profile_id, name, color, is_default, created_at)
            VALUES (?, ?, ?, 0, ?)
            """,
            (profile_id, cat_name, color, today_iso),
        )


def init_db(db_path: Path | str = DEFAULT_DB_PATH) -> None:
    """Create database tables if missing, migrate older DBs, and seed demo personas once."""
    with get_connection(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                auth_provider TEXT NOT NULL CHECK(auth_provider IN ('phone', 'google')),
                identifier TEXT NOT NULL UNIQUE,
                display_name TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS profiles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                name TEXT NOT NULL UNIQUE,
                student_type TEXT NOT NULL,
                college_or_school TEXT NOT NULL,
                current_balance REAL NOT NULL DEFAULT 0.0,
                monthly_budget REAL NOT NULL DEFAULT 5000.0,
                min_budget REAL NOT NULL DEFAULT 0.0,
                next_allowance_date TEXT NOT NULL,
                next_allowance_amount REAL NOT NULL DEFAULT 5000.0,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                color TEXT NOT NULL DEFAULT '#6366f1',
                is_default INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                UNIQUE(profile_id, name COLLATE NOCASE),
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS expenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_id INTEGER NOT NULL,
                date TEXT NOT NULL,
                time_of_day TEXT NOT NULL DEFAULT 'Afternoon',
                title TEXT NOT NULL,
                category TEXT NOT NULL,
                amount REAL NOT NULL,
                payment_mode TEXT NOT NULL DEFAULT 'UPI',
                is_impulse INTEGER NOT NULL DEFAULT 0,
                notes TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS autopays (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                amount REAL NOT NULL,
                frequency TEXT NOT NULL DEFAULT 'Monthly',
                next_due_date TEXT NOT NULL,
                payment_app TEXT NOT NULL DEFAULT 'GPay UPI Autopay',
                is_trial_trap INTEGER NOT NULL DEFAULT 0,
                is_active INTEGER NOT NULL DEFAULT 1,
                reminder_days_before INTEGER NOT NULL DEFAULT 3,
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS udhaar (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_id INTEGER NOT NULL,
                person_name TEXT NOT NULL,
                description TEXT NOT NULL,
                amount REAL NOT NULL,
                direction TEXT NOT NULL CHECK(direction IN ('owed_to_me', 'i_owe')),
                due_date TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'Pending' CHECK(status IN ('Pending', 'Settled')),
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS coupons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_id INTEGER NOT NULL,
                code TEXT NOT NULL,
                platform TEXT NOT NULL,
                discount_info TEXT NOT NULL,
                expiry_date TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'Active' CHECK(status IN ('Active', 'Used', 'Expired')),
                notes TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS bills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_id INTEGER NOT NULL,
                bill_date TEXT NOT NULL,
                merchant TEXT NOT NULL,
                category TEXT NOT NULL,
                amount REAL NOT NULL,
                filename TEXT NOT NULL DEFAULT '',
                raw_text TEXT NOT NULL DEFAULT '',
                added_to_expenses INTEGER NOT NULL DEFAULT 0,
                expense_id INTEGER,
                created_at TEXT NOT NULL,
                FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
            );
            """
        )

        # Ensure user_id column exists if upgrading from an older DB
        cols = [r[1] for r in conn.execute("PRAGMA table_info(profiles)").fetchall()]
        if "user_id" not in cols:
            conn.execute("ALTER TABLE profiles ADD COLUMN user_id INTEGER")
        if "min_budget" not in cols:
            conn.execute("ALTER TABLE profiles ADD COLUMN min_budget REAL NOT NULL DEFAULT 0.0")

        # --- Itemized bill scanning migrations (safe to run on existing DBs) ---
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS bill_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bill_id INTEGER NOT NULL,
                expense_id INTEGER,
                line_order INTEGER NOT NULL DEFAULT 0,
                item_name TEXT NOT NULL,
                qty REAL NOT NULL DEFAULT 1,
                unit_price REAL NOT NULL DEFAULT 0,
                line_total REAL NOT NULL DEFAULT 0,
                category TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (bill_id) REFERENCES bills(id) ON DELETE CASCADE
            );
            """
        )
        bill_cols = {r[1] for r in conn.execute("PRAGMA table_info(bills)").fetchall()}
        for col, ddl in [
            ("group_name", "TEXT NOT NULL DEFAULT ''"),
            ("tax_amount", "REAL NOT NULL DEFAULT 0"),
            ("discount_amount", "REAL NOT NULL DEFAULT 0"),
            ("round_off", "REAL NOT NULL DEFAULT 0"),
            ("ocr_engine", "TEXT NOT NULL DEFAULT ''"),
        ]:
            if col not in bill_cols:
                conn.execute(f"ALTER TABLE bills ADD COLUMN {col} {ddl}")
        exp_cols = {r[1] for r in conn.execute("PRAGMA table_info(expenses)").fetchall()}
        if "bill_id" not in exp_cols:
            conn.execute("ALTER TABLE expenses ADD COLUMN bill_id INTEGER")

        existing = conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0]
        if existing == 0:
            _seed_demo_personas(conn, date.today())

        # Migrate/seed categories table for every profile
        prof_rows = conn.execute("SELECT id, student_type FROM profiles").fetchall()
        for pr in prof_rows:
            _seed_profile_categories(conn, int(pr["id"]), str(pr["student_type"]))


def _seed_demo_personas(conn: sqlite3.Connection, today: date) -> None:
    """Populate realistic Engineering Hosteller & School Student personas."""
    cur = conn.execute(
        """
        INSERT INTO profiles (
            name, student_type, college_or_school, current_balance,
            monthly_budget, next_allowance_date, next_allowance_amount
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "Aarav (B.Tech CSE Hosteller)",
            "Engineering Hosteller",
            "WCE Sangli — Hostel Block B",
            3450.0,
            6500.0,
            (today + timedelta(days=18)).isoformat(),
            6000.0,
        ),
    )
    aarav_id = int(cur.lastrowid)
    _seed_profile_categories(conn, aarav_id, "Engineering Hosteller")

    aarav_expenses = [
        (0, "Morning", "Tapri ginger chai & poha", "Chai & Snacks", 45.0, "UPI", 0, "Before 9 AM lecture"),
        (0, "Afternoon", "Lab manual print & spiral bind", "Xerox & Lab/Books", 85.0, "UPI", 0, "OS practical file"),
        (1, "Late Night", "Zomato paneer roll + coke", "Late Night Food", 235.0, "UPI", 1, "Assignment crunch"),
        (1, "Evening", "Canteen cold coffee with squad", "Chai & Snacks", 90.0, "UPI", 1, ""),
        (2, "Afternoon", "Mess extra dahi & sweet", "Mess & Canteen", 40.0, "Cash", 0, ""),
        (2, "Evening", "Auto to Vishrambag station", "Auto & Travel", 50.0, "UPI", 0, ""),
        (3, "Late Night", "Midnight Maggi + biscuits", "Late Night Food", 75.0, "UPI", 1, "Hostel night canteen"),
        (4, "Morning", "Chai & samosa", "Chai & Snacks", 30.0, "UPI", 0, ""),
        (4, "Afternoon", "Previous year question bank xerox", "Xerox & Lab/Books", 65.0, "Cash", 0, ""),
        (5, "Evening", "WCE TechFest club registration", "Fest & Social", 350.0, "UPI", 0, "Hackathon team tee"),
        (6, "Evening", "Domino's group split share", "Late Night Food", 290.0, "UPI", 1, "Weekend treat"),
        (7, "Afternoon", "Bus pass top-up", "Auto & Travel", 180.0, "UPI", 0, ""),
        (8, "Morning", "Tapri chai x2", "Chai & Snacks", 30.0, "UPI", 0, ""),
        (9, "Afternoon", "Canteen masala dosa", "Mess & Canteen", 65.0, "UPI", 0, ""),
        (10, "Late Night", "Swiggy burger combo", "Late Night Food", 260.0, "UPI", 1, "Coding night"),
        (11, "Afternoon", "DSA notebook & pens", "Xerox & Lab/Books", 110.0, "Cash", 0, ""),
        (12, "Evening", "Badminton shuttlecocks split", "Fest & Social", 140.0, "UPI", 0, ""),
        (13, "Evening", "Weekend movie ticket", "Fest & Social", 220.0, "UPI", 1, ""),
        (14, "Morning", "Chai & vada pav", "Chai & Snacks", 35.0, "UPI", 0, ""),
        (15, "Afternoon", "Canteen thali", "Mess & Canteen", 80.0, "UPI", 0, ""),
        (16, "Late Night", "Zepto snacks & energy drink", "Late Night Food", 195.0, "UPI", 1, ""),
        (18, "Afternoon", "USB-C cable replacement", "Shopping & Gear", 320.0, "UPI", 0, ""),
        (20, "Evening", "Canteen sandwich + juice", "Mess & Canteen", 95.0, "UPI", 0, ""),
        (21, "Afternoon", "Chai & bun maska", "Chai & Snacks", 40.0, "UPI", 0, ""),
        (23, "Evening", "Mini project PCB components", "Xerox & Lab/Books", 410.0, "UPI", 0, "ECE lab"),
        (25, "Afternoon", "Mess monthly guest coupon", "Mess & Canteen", 120.0, "Cash", 0, ""),
    ]
    for offset, slot, title, cat, amt, mode, impulse, notes in aarav_expenses:
        conn.execute(
            """
            INSERT INTO expenses (
                profile_id, date, time_of_day, title, category, amount, payment_mode, is_impulse, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (aarav_id, (today - timedelta(days=offset)).isoformat(), slot, title, cat, amt, mode, impulse, notes),
        )

    aarav_autopays = [
        ("Spotify Student", "Subscriptions & Apps", 59.0, "Monthly", 1, "GPay UPI Autopay", 0, 1, 3),
        ("Hostel Wi-Fi Plan", "Hostel & Wi-Fi", 499.0, "Monthly", 2, "PhonePe Autopay", 0, 1, 3),
        ("AI Pro Coding Trial (Converts!)", "Subscriptions & Apps", 1650.0, "Monthly", 3, "GPay UPI Autopay", 1, 1, 3),
        ("Jio 5G Student Pack", "Subscriptions & Apps", 299.0, "Monthly", 6, "Paytm Autopay", 0, 1, 3),
        ("Mess Extra Coupon Bill", "Mess & Canteen", 850.0, "Monthly", 11, "GPay UPI Autopay", 0, 1, 3),
    ]
    for name, cat, amt, freq, due_offset, app, trap, active, rem in aarav_autopays:
        conn.execute(
            """
            INSERT INTO autopays (
                profile_id, name, category, amount, frequency, next_due_date,
                payment_app, is_trial_trap, is_active, reminder_days_before
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (aarav_id, name, cat, amt, freq, (today + timedelta(days=due_offset)).isoformat(), app, trap, active, rem),
        )

    aarav_udhaar = [
        ("Rohan (Room 204)", "Domino's weekend split", 320.0, "owed_to_me", 3, "Pending"),
        ("Sneha (Lab Partner)", "OS lab record binding", 150.0, "owed_to_me", 5, "Pending"),
        ("Raju Tapri Bhai", "Chai-bun weekly tab", 180.0, "i_owe", 2, "Pending"),
    ]
    for person, desc, amt, direction, due_off, status in aarav_udhaar:
        conn.execute(
            """
            INSERT INTO udhaar (profile_id, person_name, description, amount, direction, due_date, status)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (aarav_id, person, desc, amt, direction, (today + timedelta(days=due_off)).isoformat(), status),
        )

    aarav_coupons = [
        ("ZOMATO100", "Zomato", "₹100 off above ₹249", 2, "Active", "Valid on night orders"),
        ("MYNTRA250", "Myntra", "₹250 off on student gear", 3, "Active", "Campus fashion sale"),
        ("AMAZON50", "Amazon Pay", "₹50 cashback on recharge", 1, "Active", "Min ₹200 recharge"),
    ]
    for code, platform, disc, exp_off, status, notes in aarav_coupons:
        conn.execute(
            """
            INSERT INTO coupons (profile_id, code, platform, discount_info, expiry_date, status, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (aarav_id, code, platform, disc, (today + timedelta(days=exp_off)).isoformat(), status, notes),
        )

    conn.execute(
        """
        INSERT INTO bills (profile_id, bill_date, merchant, category, amount, filename, raw_text, added_to_expenses, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
        """,
        (
            aarav_id,
            (today - timedelta(days=1)).isoformat(),
            "Campus Xerox & Print Shop",
            "Xerox & Lab/Books",
            85.0,
            "os_lab_bill.jpg",
            "Campus Xerox\nLab Manual Print: Rs 60\nSpiral Binding: Rs 25\nTotal: Rs 85.00",
            today.isoformat(),
        ),
    )

    cur2 = conn.execute(
        """
        INSERT INTO profiles (
            name, student_type, college_or_school, current_balance,
            monthly_budget, next_allowance_date, next_allowance_amount
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "Diya (Class 11 JEE Prep)",
            "School Student",
            "City Junior College & Coaching",
            1280.0,
            2500.0,
            (today + timedelta(days=12)).isoformat(),
            2000.0,
        ),
    )
    diya_id = int(cur2.lastrowid)
    _seed_profile_categories(conn, diya_id, "School Student")

    diya_expenses = [
        (0, "Afternoon", "School canteen samosa & juice", "School Canteen", 45.0, "Cash", 0, ""),
        (1, "Evening", "Coaching test series printout", "Books & Stationery", 60.0, "UPI", 0, ""),
        (2, "Morning", "Auto to coaching class", "Bus / Auto Travel", 40.0, "Cash", 0, ""),
        (3, "Evening", "Cold coffee with friends", "Snacks & Cold Coffee", 110.0, "UPI", 1, "After mock test"),
        (5, "Afternoon", "HC Verma Physics Part 2", "Books & Stationery", 380.0, "UPI", 0, ""),
        (6, "Evening", "Ice cream & momos", "Snacks & Cold Coffee", 130.0, "UPI", 1, "Weekend"),
        (8, "Morning", "Auto to school", "Bus / Auto Travel", 40.0, "Cash", 0, ""),
        (10, "Afternoon", "Gel pens + graph sheets", "Books & Stationery", 75.0, "Cash", 0, ""),
        (12, "Evening", "School canteen sandwich", "School Canteen", 50.0, "Cash", 0, ""),
        (14, "Evening", "Movie & popcorn split", "Games & Hangouts", 240.0, "UPI", 1, ""),
    ]
    for offset, slot, title, cat, amt, mode, impulse, notes in diya_expenses:
        conn.execute(
            """
            INSERT INTO expenses (
                profile_id, date, time_of_day, title, category, amount, payment_mode, is_impulse, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (diya_id, (today - timedelta(days=offset)).isoformat(), slot, title, cat, amt, mode, impulse, notes),
        )

    diya_autopays = [
        ("Coaching Doubt App Pro", "Coaching & Tuition", 399.0, "Monthly", 2, "GPay UPI Autopay", 0, 1, 3),
        ("YouTube Music Student", "Subscriptions & Apps", 79.0, "Monthly", 5, "PhonePe Autopay", 0, 1, 3),
        ("Quiz Flashcard Free Trial", "Subscriptions & Apps", 499.0, "Monthly", 3, "GPay UPI Autopay", 1, 1, 3),
    ]
    for name, cat, amt, freq, due_offset, app, trap, active, rem in diya_autopays:
        conn.execute(
            """
            INSERT INTO autopays (
                profile_id, name, category, amount, frequency, next_due_date,
                payment_app, is_trial_trap, is_active, reminder_days_before
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (diya_id, name, cat, amt, freq, (today + timedelta(days=due_offset)).isoformat(), app, trap, active, rem),
        )

    conn.execute(
        """
        INSERT INTO udhaar (profile_id, person_name, description, amount, direction, due_date, status)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (diya_id, "Ananya", "Physics module xerox share", 90.0, "owed_to_me", (today + timedelta(days=3)).isoformat(), "Pending"),
    )


# --- Custom Expense Categories / Types ---
def list_categories(profile_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> list[dict[str, Any]]:
    """Return all expense types for a profile along with usage counts and spend totals."""
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                c.id,
                c.profile_id,
                c.name,
                c.color,
                c.is_default,
                c.created_at,
                COALESCE(e.cnt, 0) AS expense_count,
                COALESCE(e.total, 0.0) AS total_spent,
                COALESCE(a.cnt, 0) AS autopay_count,
                COALESCE(b.cnt, 0) AS bill_count
            FROM categories c
            LEFT JOIN (
                SELECT category, COUNT(*) AS cnt, SUM(amount) AS total
                FROM expenses
                WHERE profile_id = ?
                GROUP BY category
            ) e ON LOWER(e.category) = LOWER(c.name)
            LEFT JOIN (
                SELECT category, COUNT(*) AS cnt
                FROM autopays
                WHERE profile_id = ?
                GROUP BY category
            ) a ON LOWER(a.category) = LOWER(c.name)
            LEFT JOIN (
                SELECT category, COUNT(*) AS cnt
                FROM bills
                WHERE profile_id = ?
                GROUP BY category
            ) b ON LOWER(b.category) = LOWER(c.name)
            WHERE c.profile_id = ?
            ORDER BY c.is_default DESC, c.id ASC
            """,
            (profile_id, profile_id, profile_id, profile_id),
        ).fetchall()
        result: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["is_default"] = bool(item["is_default"])
            item["expense_count"] = int(item["expense_count"])
            item["total_spent"] = float(item["total_spent"])
            item["autopay_count"] = int(item["autopay_count"])
            item["bill_count"] = int(item["bill_count"])
            result.append(item)
        return result


def get_category_names(profile_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> list[str]:
    cats = list_categories(profile_id, db_path)
    if cats:
        return [c["name"] for c in cats]
    prof = get_profile(profile_id, db_path)
    return list(STUDENT_CATEGORIES.get(prof["student_type"], STUDENT_CATEGORIES["Engineering Hosteller"]))


def get_category_color_map(profile_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, str]:
    return {c["name"]: c["color"] for c in list_categories(profile_id, db_path)}


def add_category(
    profile_id: int,
    name: str,
    color: str | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> tuple[int, str]:
    """Create a custom expense type for a profile (case-insensitive unique)."""
    clean_name = " ".join(name.strip().split())
    if not clean_name:
        raise ValueError("Expense type name cannot be empty.")
    if len(clean_name) > 50:
        raise ValueError("Expense type name must be 50 characters or fewer.")

    with get_connection(db_path) as conn:
        existing = conn.execute(
            "SELECT id, name FROM categories WHERE profile_id = ? AND LOWER(name) = LOWER(?)",
            (profile_id, clean_name),
        ).fetchone()
        if existing is not None:
            raise ValueError(f"Expense type '{existing['name']}' already exists.")

        if not color or not color.startswith("#") or len(color) != 7:
            cnt = conn.execute(
                "SELECT COUNT(*) FROM categories WHERE profile_id = ?", (profile_id,)
            ).fetchone()[0]
            color = DEFAULT_CATEGORY_COLORS[int(cnt) % len(DEFAULT_CATEGORY_COLORS)]

        cur = conn.execute(
            """
            INSERT INTO categories (profile_id, name, color, is_default, created_at)
            VALUES (?, ?, ?, 0, ?)
            """,
            (profile_id, clean_name, color.lower(), date.today().isoformat()),
        )
        return int(cur.lastrowid), clean_name


def rename_category(
    profile_id: int,
    old_name: str,
    new_name: str,
    new_color: str | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """Rename an expense type and/or change its color, cascading across expenses, autopays, and bills."""
    clean_old = old_name.strip()
    clean_new = " ".join(new_name.strip().split())
    if not clean_new:
        raise ValueError("New expense type name cannot be empty.")
    if len(clean_new) > 50:
        raise ValueError("Expense type name must be 50 characters or fewer.")

    with get_connection(db_path) as conn:
        current = conn.execute(
            "SELECT id, name, color FROM categories WHERE profile_id = ? AND LOWER(name) = LOWER(?)",
            (profile_id, clean_old),
        ).fetchone()
        if current is None:
            raise ValueError(f"Expense type '{clean_old}' was not found.")

        clash = conn.execute(
            "SELECT id, name FROM categories WHERE profile_id = ? AND LOWER(name) = LOWER(?) AND id != ?",
            (profile_id, clean_new, int(current["id"])),
        ).fetchone()
        if clash is not None:
            raise ValueError(f"Another expense type named '{clash['name']}' already exists.")

        final_color = new_color.lower() if (new_color and new_color.startswith("#") and len(new_color) == 7) else str(current["color"])
        conn.execute(
            "UPDATE categories SET name = ?, color = ? WHERE id = ?",
            (clean_new, final_color, int(current["id"])),
        )
        exp_res = conn.execute(
            "UPDATE expenses SET category = ? WHERE profile_id = ? AND LOWER(category) = LOWER(?)",
            (clean_new, profile_id, str(current["name"])),
        )
        conn.execute(
            "UPDATE autopays SET category = ? WHERE profile_id = ? AND LOWER(category) = LOWER(?)",
            (clean_new, profile_id, str(current["name"])),
        )
        conn.execute(
            "UPDATE bills SET category = ? WHERE profile_id = ? AND LOWER(category) = LOWER(?)",
            (clean_new, profile_id, str(current["name"])),
        )
        conn.execute(
            "UPDATE bill_items SET category = ? WHERE LOWER(category) = LOWER(?) AND bill_id IN "
            "(SELECT id FROM bills WHERE profile_id = ?)",
            (clean_new, str(current["name"]), profile_id),
        )
        return int(exp_res.rowcount)


def delete_category(
    profile_id: int,
    name: str,
    reassign_to: str,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """Delete an expense type after reassigning any linked expenses, autopays, and bills."""
    clean_name = name.strip()
    clean_target = reassign_to.strip()
    if clean_name.lower() == clean_target.lower():
        raise ValueError("Choose a different expense type to reassign existing records.")

    with get_connection(db_path) as conn:
        total_cats = conn.execute(
            "SELECT COUNT(*) FROM categories WHERE profile_id = ?", (profile_id,)
        ).fetchone()[0]
        if int(total_cats) <= 1:
            raise ValueError("You must keep at least one expense type.")

        src = conn.execute(
            "SELECT id, name FROM categories WHERE profile_id = ? AND LOWER(name) = LOWER(?)",
            (profile_id, clean_name),
        ).fetchone()
        if src is None:
            raise ValueError(f"Expense type '{clean_name}' was not found.")

        dst = conn.execute(
            "SELECT id, name FROM categories WHERE profile_id = ? AND LOWER(name) = LOWER(?)",
            (profile_id, clean_target),
        ).fetchone()
        if dst is None:
            raise ValueError(f"Replacement type '{clean_target}' was not found.")

        exp_res = conn.execute(
            "UPDATE expenses SET category = ? WHERE profile_id = ? AND LOWER(category) = LOWER(?)",
            (str(dst["name"]), profile_id, str(src["name"])),
        )
        conn.execute(
            "UPDATE autopays SET category = ? WHERE profile_id = ? AND LOWER(category) = LOWER(?)",
            (str(dst["name"]), profile_id, str(src["name"])),
        )
        conn.execute(
            "UPDATE bills SET category = ? WHERE profile_id = ? AND LOWER(category) = LOWER(?)",
            (str(dst["name"]), profile_id, str(src["name"])),
        )
        conn.execute(
            "UPDATE bill_items SET category = ? WHERE LOWER(category) = LOWER(?) AND bill_id IN "
            "(SELECT id FROM bills WHERE profile_id = ?)",
            (str(dst["name"]), str(src["name"]), profile_id),
        )
        conn.execute("DELETE FROM categories WHERE id = ?", (int(src["id"]),))
        return int(exp_res.rowcount)


# --- Auth / Users ---
def upsert_user(
    auth_provider: str,
    identifier: str,
    display_name: str,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Create or retrieve a verified user account (phone or Google)."""
    clean_id = identifier.strip().lower()
    with get_connection(db_path) as conn:
        row = conn.execute("SELECT * FROM users WHERE identifier = ?", (clean_id,)).fetchone()
        if row is not None:
            new_name = display_name.strip()
            if new_name and new_name != str(row["display_name"]):
                conn.execute("UPDATE users SET display_name = ? WHERE id = ?", (new_name, int(row["id"])))
                row = conn.execute("SELECT * FROM users WHERE id = ?", (int(row["id"]),)).fetchone()
            return dict(row)
        cur = conn.execute(
            """
            INSERT INTO users (auth_provider, identifier, display_name, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (auth_provider, clean_id, display_name.strip() or clean_id, date.today().isoformat()),
        )
        new_row = conn.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(new_row)


def link_profile_to_user(profile_id: int, user_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> None:
    """Associate a profile with a logged-in user so data stays backed up."""
    with get_connection(db_path) as conn:
        conn.execute("UPDATE profiles SET user_id = ? WHERE id = ?", (user_id, profile_id))


# --- Profiles ---
def list_profiles(db_path: Path | str = DEFAULT_DB_PATH) -> list[dict[str, Any]]:
    with get_connection(db_path) as conn:
        rows = conn.execute("SELECT * FROM profiles ORDER BY id").fetchall()
        return [dict(r) for r in rows]


def get_profile(profile_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, Any]:
    with get_connection(db_path) as conn:
        row = conn.execute("SELECT * FROM profiles WHERE id = ?", (profile_id,)).fetchone()
        if row is None:
            raise ValueError(f"Profile {profile_id} not found")
        return dict(row)


def create_profile(
    name: str,
    student_type: str,
    college_or_school: str,
    current_balance: float,
    monthly_budget: float,
    next_allowance_date: str,
    next_allowance_amount: float,
    user_id: int | None = None,
    min_budget: float = 0.0,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    with get_connection(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO profiles (
                user_id, name, student_type, college_or_school, current_balance,
                monthly_budget, min_budget, next_allowance_date, next_allowance_amount
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                name.strip(),
                student_type,
                college_or_school.strip(),
                float(current_balance),
                float(monthly_budget),
                max(0.0, float(min_budget or 0.0)),
                next_allowance_date,
                float(next_allowance_amount),
            ),
        )
        new_id = int(cur.lastrowid)
        _seed_profile_categories(conn, new_id, student_type)
        return new_id


def update_profile_wallet(
    profile_id: int,
    current_balance: float,
    monthly_budget: float,
    next_allowance_date: str,
    next_allowance_amount: float,
    min_budget: float | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    with get_connection(db_path) as conn:
        if min_budget is None:
            conn.execute(
                """
                UPDATE profiles
                SET current_balance = ?, monthly_budget = ?, next_allowance_date = ?, next_allowance_amount = ?
                WHERE id = ?
                """,
                (float(current_balance), float(monthly_budget), next_allowance_date, float(next_allowance_amount), profile_id),
            )
        else:
            conn.execute(
                """
                UPDATE profiles
                SET current_balance = ?, monthly_budget = ?, min_budget = ?, next_allowance_date = ?, next_allowance_amount = ?
                WHERE id = ?
                """,
                (
                    float(current_balance),
                    float(monthly_budget),
                    max(0.0, float(min_budget)),
                    next_allowance_date,
                    float(next_allowance_amount),
                    profile_id,
                ),
            )


def get_monthly_spend(
    profile_id: int,
    year_month: str | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> float:
    ym = year_month or date.today().strftime("%Y-%m")
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(amount), 0.0) FROM expenses WHERE profile_id = ? AND substr(date, 1, 7) = ?",
            (profile_id, ym),
        ).fetchone()
        return float(row[0] or 0.0) if row else 0.0


# --- Expenses ---
def get_expenses_df(profile_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> pd.DataFrame:
    with get_connection(db_path) as conn:
        df = pd.read_sql_query(
            "SELECT * FROM expenses WHERE profile_id = ? ORDER BY date DESC, id DESC",
            conn,
            params=(profile_id,),
        )
    if df.empty:
        return pd.DataFrame(
            columns=["id", "profile_id", "date", "time_of_day", "title", "category", "amount", "payment_mode", "is_impulse", "notes", "bill_id"]
        )
    df["amount"] = df["amount"].astype(float)
    df["is_impulse"] = df["is_impulse"].astype(bool)
    return df


def get_expense(expense_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, Any] | None:
    with get_connection(db_path) as conn:
        row = conn.execute("SELECT * FROM expenses WHERE id = ?", (int(expense_id),)).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["amount"] = float(item["amount"])
        item["is_impulse"] = bool(item["is_impulse"])
        return item


def add_expense(
    profile_id: int,
    exp_date: str,
    time_of_day: str,
    title: str,
    category: str,
    amount: float,
    payment_mode: str = "UPI",
    is_impulse: bool = False,
    notes: str = "",
    deduct_from_balance: bool = True,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    clean_title = title.strip()
    clean_cat = " ".join(category.strip().split())
    amt = float(amount)
    if not clean_title:
        raise ValueError("Expense title cannot be empty.")
    if amt <= 0:
        raise ValueError("Expense amount must be greater than zero.")
    if not clean_cat:
        raise ValueError("Expense type cannot be empty.")

    with get_connection(db_path) as conn:
        # Ensure category exists in categories table for this profile
        cat_row = conn.execute(
            "SELECT name FROM categories WHERE profile_id = ? AND LOWER(name) = LOWER(?)",
            (profile_id, clean_cat),
        ).fetchone()
        if cat_row is not None:
            canonical_cat = str(cat_row["name"])
        else:
            cnt = conn.execute(
                "SELECT COUNT(*) FROM categories WHERE profile_id = ?", (profile_id,)
            ).fetchone()[0]
            color = DEFAULT_CATEGORY_COLORS[int(cnt) % len(DEFAULT_CATEGORY_COLORS)]
            conn.execute(
                """
                INSERT INTO categories (profile_id, name, color, is_default, created_at)
                VALUES (?, ?, ?, 0, ?)
                """,
                (profile_id, clean_cat, color, date.today().isoformat()),
            )
            canonical_cat = clean_cat

        cur = conn.execute(
            """
            INSERT INTO expenses (
                profile_id, date, time_of_day, title, category, amount, payment_mode, is_impulse, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                profile_id,
                str(exp_date)[:10],
                time_of_day,
                clean_title,
                canonical_cat,
                amt,
                payment_mode,
                1 if is_impulse else 0,
                notes.strip(),
            ),
        )
        if deduct_from_balance:
            conn.execute(
                "UPDATE profiles SET current_balance = MAX(0.0, current_balance - ?) WHERE id = ?",
                (amt, profile_id),
            )
        return int(cur.lastrowid)


def update_expense(
    expense_id: int,
    exp_date: str,
    time_of_day: str,
    title: str,
    category: str,
    amount: float,
    payment_mode: str,
    is_impulse: bool = False,
    notes: str = "",
    adjust_balance: bool = True,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Update an expense row in place (preserving ID & bill links) and sync wallet balance."""
    clean_title = title.strip()
    clean_cat = " ".join(category.strip().split())
    new_amt = float(amount)
    if not clean_title:
        raise ValueError("Expense title cannot be empty.")
    if new_amt <= 0:
        raise ValueError("Expense amount must be greater than zero.")
    if not clean_cat:
        raise ValueError("Expense type cannot be empty.")

    with get_connection(db_path) as conn:
        old_row = conn.execute("SELECT * FROM expenses WHERE id = ?", (int(expense_id),)).fetchone()
        if old_row is None:
            raise ValueError(f"Expense #{expense_id} not found.")

        profile_id = int(old_row["profile_id"])
        old_amt = float(old_row["amount"])

        # Resolve or create category
        cat_row = conn.execute(
            "SELECT name FROM categories WHERE profile_id = ? AND LOWER(name) = LOWER(?)",
            (profile_id, clean_cat),
        ).fetchone()
        if cat_row is not None:
            canonical_cat = str(cat_row["name"])
        else:
            cnt = conn.execute(
                "SELECT COUNT(*) FROM categories WHERE profile_id = ?", (profile_id,)
            ).fetchone()[0]
            color = DEFAULT_CATEGORY_COLORS[int(cnt) % len(DEFAULT_CATEGORY_COLORS)]
            conn.execute(
                """
                INSERT INTO categories (profile_id, name, color, is_default, created_at)
                VALUES (?, ?, ?, 0, ?)
                """,
                (profile_id, clean_cat, color, date.today().isoformat()),
            )
            canonical_cat = clean_cat

        conn.execute(
            """
            UPDATE expenses
            SET date = ?, time_of_day = ?, title = ?, category = ?, amount = ?,
                payment_mode = ?, is_impulse = ?, notes = ?
            WHERE id = ?
            """,
            (
                str(exp_date)[:10],
                time_of_day,
                clean_title,
                canonical_cat,
                new_amt,
                payment_mode,
                1 if is_impulse else 0,
                notes.strip(),
                int(expense_id),
            ),
        )

        # Keep linked bill record aligned if one exists
        conn.execute(
            "UPDATE bills SET bill_date = ?, category = ?, amount = ? WHERE expense_id = ?",
            (str(exp_date)[:10], canonical_cat, new_amt, int(expense_id)),
        )

        balance_delta = round(old_amt - new_amt, 2)
        if adjust_balance and abs(balance_delta) > 1e-9:
            conn.execute(
                "UPDATE profiles SET current_balance = MAX(0.0, current_balance + ?) WHERE id = ?",
                (balance_delta, profile_id),
            )

        updated = dict(conn.execute("SELECT * FROM expenses WHERE id = ?", (int(expense_id),)).fetchone())
        updated["amount"] = float(updated["amount"])
        updated["is_impulse"] = bool(updated["is_impulse"])
        updated["balance_delta"] = balance_delta if adjust_balance else 0.0
        return updated


def delete_expense(
    expense_id: int,
    refund_balance: bool = True,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Delete an expense by ID, unlink any bill reference, and optionally refund wallet balance."""
    with get_connection(db_path) as conn:
        old_row = conn.execute("SELECT * FROM expenses WHERE id = ?", (int(expense_id),)).fetchone()
        if old_row is None:
            raise ValueError(f"Expense #{expense_id} not found.")

        old_dict = dict(old_row)
        old_amt = float(old_dict["amount"])
        profile_id = int(old_dict["profile_id"])

        conn.execute(
            "UPDATE bills SET expense_id = NULL, added_to_expenses = 0 WHERE expense_id = ?",
            (int(expense_id),),
        )
        conn.execute("DELETE FROM expenses WHERE id = ?", (int(expense_id),))

        if refund_balance and old_amt > 0:
            conn.execute(
                "UPDATE profiles SET current_balance = MAX(0.0, current_balance + ?) WHERE id = ?",
                (old_amt, profile_id),
            )
        old_dict["amount"] = old_amt
        old_dict["refunded"] = old_amt if refund_balance else 0.0
        return old_dict


def replace_expenses_from_editor(
    profile_id: int,
    edited_df: pd.DataFrame,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    """Legacy bulk replacement helper retained for backward compatibility."""
    with get_connection(db_path) as conn:
        conn.execute("DELETE FROM expenses WHERE profile_id = ?", (profile_id,))
        for _, row in edited_df.iterrows():
            title = str(row.get("title", "")).strip()
            amount = float(row.get("amount", 0.0) or 0.0)
            if not title or amount <= 0:
                continue
            exp_date = str(row.get("date", date.today().isoformat()))[:10]
            slot = str(row.get("time_of_day", "Afternoon"))
            category = str(row.get("category", "Chai & Snacks")).strip() or "Chai & Snacks"
            mode = str(row.get("payment_mode", "UPI"))
            impulse = 1 if bool(row.get("is_impulse", False)) else 0
            notes = str(row.get("notes", "") or "")
            conn.execute(
                """
                INSERT INTO expenses (
                    profile_id, date, time_of_day, title, category, amount, payment_mode, is_impulse, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (profile_id, exp_date, slot, title, category, amount, mode, impulse, notes),
            )


# --- Autopays ---
def get_autopays_df(profile_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> pd.DataFrame:
    with get_connection(db_path) as conn:
        df = pd.read_sql_query(
            "SELECT * FROM autopays WHERE profile_id = ? ORDER BY next_due_date ASC, id ASC",
            conn,
            params=(profile_id,),
        )
    if df.empty:
        return pd.DataFrame(
            columns=[
                "id", "profile_id", "name", "category", "amount", "frequency",
                "next_due_date", "payment_app", "is_trial_trap", "is_active", "reminder_days_before",
            ]
        )
    df["amount"] = df["amount"].astype(float)
    df["is_trial_trap"] = df["is_trial_trap"].astype(bool)
    df["is_active"] = df["is_active"].astype(bool)
    return df


def add_autopay(
    profile_id: int,
    name: str,
    category: str,
    amount: float,
    frequency: str,
    next_due_date: str,
    payment_app: str,
    is_trial_trap: bool = False,
    reminder_days_before: int = 3,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    with get_connection(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO autopays (
                profile_id, name, category, amount, frequency, next_due_date,
                payment_app, is_trial_trap, is_active, reminder_days_before
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                profile_id,
                name.strip(),
                category,
                float(amount),
                frequency,
                next_due_date,
                payment_app,
                1 if is_trial_trap else 0,
                max(3, int(reminder_days_before)),
            ),
        )
        return int(cur.lastrowid)


def toggle_autopay_active(autopay_id: int, is_active: bool, db_path: Path | str = DEFAULT_DB_PATH) -> None:
    with get_connection(db_path) as conn:
        conn.execute("UPDATE autopays SET is_active = ? WHERE id = ?", (1 if is_active else 0, autopay_id))


def delete_autopay(autopay_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> None:
    with get_connection(db_path) as conn:
        conn.execute("DELETE FROM autopays WHERE id = ?", (autopay_id,))


def _advance_due_date(current_iso: str, frequency: str) -> str:
    dt = date.fromisoformat(current_iso)
    if frequency == "Weekly":
        return (dt + timedelta(days=7)).isoformat()
    if frequency == "Quarterly":
        return (dt + timedelta(days=90)).isoformat()
    if frequency == "Yearly":
        return (dt + timedelta(days=365)).isoformat()
    return (dt + timedelta(days=30)).isoformat()


def mark_autopay_paid(autopay_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, Any]:
    with get_connection(db_path) as conn:
        row = conn.execute("SELECT * FROM autopays WHERE id = ?", (autopay_id,)).fetchone()
        if row is None:
            raise ValueError(f"Autopay {autopay_id} not found")
        ap = dict(row)
        today_iso = date.today().isoformat()
        next_due = _advance_due_date(ap["next_due_date"], ap["frequency"])
        conn.execute(
            """
            INSERT INTO expenses (
                profile_id, date, time_of_day, title, category, amount, payment_mode, is_impulse, notes
            ) VALUES (?, ?, 'Morning', ?, ?, ?, 'Autopay', 0, ?)
            """,
            (
                ap["profile_id"],
                today_iso,
                f"Autopay: {ap['name']}",
                ap["category"],
                float(ap["amount"]),
                f"Auto-paid via {ap['payment_app']}",
            ),
        )
        conn.execute(
            "UPDATE profiles SET current_balance = MAX(0.0, current_balance - ?) WHERE id = ?",
            (float(ap["amount"]), ap["profile_id"]),
        )
        conn.execute("UPDATE autopays SET next_due_date = ? WHERE id = ?", (next_due, autopay_id))
        ap["next_due_date"] = next_due
        return ap


def snooze_autopay(autopay_id: int, days: int = 3, db_path: Path | str = DEFAULT_DB_PATH) -> str:
    with get_connection(db_path) as conn:
        row = conn.execute("SELECT next_due_date FROM autopays WHERE id = ?", (autopay_id,)).fetchone()
        if row is None:
            raise ValueError(f"Autopay {autopay_id} not found")
        new_due = (date.fromisoformat(row["next_due_date"]) + timedelta(days=days)).isoformat()
        conn.execute("UPDATE autopays SET next_due_date = ? WHERE id = ?", (new_due, autopay_id))
        return new_due


# --- Udhaar / Splits ---
def get_udhaar_df(profile_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> pd.DataFrame:
    with get_connection(db_path) as conn:
        df = pd.read_sql_query(
            "SELECT * FROM udhaar WHERE profile_id = ? ORDER BY status ASC, due_date ASC",
            conn,
            params=(profile_id,),
        )
    if df.empty:
        return pd.DataFrame(
            columns=["id", "profile_id", "person_name", "description", "amount", "direction", "due_date", "status"]
        )
    df["amount"] = df["amount"].astype(float)
    return df


def add_udhaar(
    profile_id: int,
    person_name: str,
    description: str,
    amount: float,
    direction: str,
    due_date: str,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    with get_connection(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO udhaar (profile_id, person_name, description, amount, direction, due_date, status)
            VALUES (?, ?, ?, ?, ?, ?, 'Pending')
            """,
            (profile_id, person_name.strip(), description.strip(), float(amount), direction, due_date),
        )
        return int(cur.lastrowid)


def settle_udhaar(udhaar_id: int, adjust_balance: bool = True, db_path: Path | str = DEFAULT_DB_PATH) -> None:
    with get_connection(db_path) as conn:
        row = conn.execute("SELECT * FROM udhaar WHERE id = ?", (udhaar_id,)).fetchone()
        if row is None or row["status"] == "Settled":
            return
        conn.execute("UPDATE udhaar SET status = 'Settled' WHERE id = ?", (udhaar_id,))
        if adjust_balance:
            delta = float(row["amount"]) if row["direction"] == "owed_to_me" else -float(row["amount"])
            conn.execute(
                "UPDATE profiles SET current_balance = MAX(0.0, current_balance + ?) WHERE id = ?",
                (delta, row["profile_id"]),
            )


# --- Coupons ---
def get_coupons_df(profile_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> pd.DataFrame:
    with get_connection(db_path) as conn:
        df = pd.read_sql_query(
            "SELECT * FROM coupons WHERE profile_id = ? ORDER BY status ASC, expiry_date ASC",
            conn,
            params=(profile_id,),
        )
    if df.empty:
        return pd.DataFrame(
            columns=["id", "profile_id", "code", "platform", "discount_info", "expiry_date", "status", "notes"]
        )
    return df


def add_coupon(
    profile_id: int,
    code: str,
    platform: str,
    discount_info: str,
    expiry_date: str,
    notes: str = "",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    with get_connection(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO coupons (profile_id, code, platform, discount_info, expiry_date, status, notes)
            VALUES (?, ?, ?, ?, ?, 'Active', ?)
            """,
            (profile_id, code.strip().upper(), platform.strip(), discount_info.strip(), expiry_date, notes.strip()),
        )
        return int(cur.lastrowid)


def update_coupon_status(coupon_id: int, status: str, db_path: Path | str = DEFAULT_DB_PATH) -> None:
    with get_connection(db_path) as conn:
        conn.execute("UPDATE coupons SET status = ? WHERE id = ?", (status, coupon_id))


def delete_coupon(coupon_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> None:
    with get_connection(db_path) as conn:
        conn.execute("DELETE FROM coupons WHERE id = ?", (coupon_id,))


# --- Scanned Bills ---
def get_bills_df(profile_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> pd.DataFrame:
    with get_connection(db_path) as conn:
        df = pd.read_sql_query(
            "SELECT * FROM bills WHERE profile_id = ? ORDER BY bill_date DESC, id DESC",
            conn,
            params=(profile_id,),
        )
    if df.empty:
        return pd.DataFrame(
            columns=[
                "id", "profile_id", "bill_date", "merchant", "category",
                "amount", "filename", "raw_text", "added_to_expenses", "expense_id", "created_at",
            ]
        )
    df["amount"] = df["amount"].astype(float)
    df["added_to_expenses"] = df["added_to_expenses"].astype(bool)
    return df


def add_bill_and_expense(
    profile_id: int,
    bill_date: str,
    merchant: str,
    category: str,
    amount: float,
    filename: str = "",
    raw_text: str = "",
    auto_add_expense: bool = True,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """Save scanned bill to history and optionally auto-log it to expenses."""
    expense_id = None
    with get_connection(db_path) as conn:
        if auto_add_expense:
            exp_cur = conn.execute(
                """
                INSERT INTO expenses (
                    profile_id, date, time_of_day, title, category, amount, payment_mode, is_impulse, notes
                ) VALUES (?, ?, 'Afternoon', ?, ?, ?, 'UPI', 0, ?)
                """,
                (
                    profile_id,
                    bill_date,
                    f"Bill: {merchant.strip()}",
                    category,
                    float(amount),
                    f"Auto-added from scanned bill ({filename})" if filename else "Auto-added from scanned bill",
                ),
            )
            expense_id = int(exp_cur.lastrowid)
            conn.execute(
                "UPDATE profiles SET current_balance = MAX(0.0, current_balance - ?) WHERE id = ?",
                (float(amount), profile_id),
            )
        cur = conn.execute(
            """
            INSERT INTO bills (
                profile_id, bill_date, merchant, category, amount, filename,
                raw_text, added_to_expenses, expense_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                profile_id,
                bill_date,
                merchant.strip(),
                category,
                float(amount),
                filename,
                raw_text,
                1 if auto_add_expense else 0,
                expense_id,
                date.today().isoformat(),
            ),
        )
        return int(cur.lastrowid)


# --- Itemized scanned bills ---
def _resolve_category(conn: sqlite3.Connection, profile_id: int, name: str) -> str:
    """Return the canonical category name, creating a new custom type if it doesn't exist yet."""
    clean = " ".join(str(name).strip().split())[:50]
    if not clean:
        raise ValueError("Expense type cannot be empty.")
    row = conn.execute(
        "SELECT name FROM categories WHERE profile_id = ? AND LOWER(name) = LOWER(?)",
        (profile_id, clean),
    ).fetchone()
    if row is not None:
        return str(row["name"])
    cnt = conn.execute("SELECT COUNT(*) FROM categories WHERE profile_id = ?", (profile_id,)).fetchone()[0]
    color = DEFAULT_CATEGORY_COLORS[int(cnt) % len(DEFAULT_CATEGORY_COLORS)]
    conn.execute(
        "INSERT INTO categories (profile_id, name, color, is_default, created_at) VALUES (?, ?, ?, 0, ?)",
        (profile_id, clean, color, date.today().isoformat()),
    )
    return clean


def add_scanned_bill(
    profile_id: int,
    bill_date: str,
    merchant: str,
    group_name: str,
    default_category: str,
    items: list[dict[str, Any]],
    total_amount: float,
    tax_amount: float = 0.0,
    discount_amount: float = 0.0,
    round_off: float = 0.0,
    filename: str = "",
    raw_text: str = "",
    ocr_engine: str = "",
    time_of_day: str = "Afternoon",
    payment_mode: str = "UPI",
    split_items: bool = True,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Save a scanned bill with every item, and log it in Expenses.

    split_items=True  -> one expense row per item (titled with the item name, filed under the
                         item's type; unknown types are created automatically as custom types),
                         plus one "taxes & charges" row so the wallet deduction equals the bill total.
    split_items=False -> a single expense for the bill total.
    Each item row carries the bill's custom ``group_name`` in its notes.
    """
    merchant = merchant.strip() or "Unknown Merchant"
    group = " ".join(group_name.strip().split()) or merchant
    total = round(float(total_amount), 2)
    clean_items = [
        it for it in items
        if str(it.get("item_name", "")).strip() and float(it.get("line_total", 0) or 0) > 0
    ]
    items_sum = round(sum(float(it["line_total"]) for it in clean_items), 2)
    if total <= 0:
        total = items_sum
    if total <= 0:
        raise ValueError("Bill total must be greater than zero.")

    with get_connection(db_path) as conn:
        default_cat = _resolve_category(conn, profile_id, default_category or "Shopping & Gear")
        cur = conn.execute(
            """
            INSERT INTO bills (
                profile_id, bill_date, merchant, category, amount, filename, raw_text,
                added_to_expenses, expense_id, created_at,
                group_name, tax_amount, discount_amount, round_off, ocr_engine
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, NULL, ?, ?, ?, ?, ?, ?)
            """,
            (
                profile_id, str(bill_date)[:10], merchant, default_cat, total, filename, raw_text,
                date.today().isoformat(), group, float(tax_amount), float(discount_amount),
                float(round_off), ocr_engine,
            ),
        )
        bill_id = int(cur.lastrowid)

        def _insert_expense(title: str, cat: str, amt: float, notes: str) -> int:
            c = conn.execute(
                """
                INSERT INTO expenses (
                    profile_id, date, time_of_day, title, category, amount,
                    payment_mode, is_impulse, notes, bill_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (profile_id, str(bill_date)[:10], time_of_day, title, cat, round(amt, 2),
                 payment_mode, notes, bill_id),
            )
            return int(c.lastrowid)

        logged = 0
        if split_items and clean_items:
            # If items add up to MORE than the bill total (discount), spread the discount across items.
            scale = total / items_sum if items_sum > total + 0.01 else 1.0
            running = 0.0
            for idx, it in enumerate(clean_items, start=1):
                cat = _resolve_category(conn, profile_id, it.get("category") or default_cat)
                qty = float(it.get("qty", 1) or 1)
                amt = round(float(it["line_total"]) * scale, 2)
                running += amt
                qty_txt = f" ×{qty:g}" if abs(qty - 1.0) > 1e-9 else ""
                exp_id = _insert_expense(
                    f"{str(it['item_name']).strip()}{qty_txt}", cat, amt, f"Bill: {group} ({merchant})"
                )
                logged += 1
                conn.execute(
                    """
                    INSERT INTO bill_items
                        (bill_id, expense_id, line_order, item_name, qty, unit_price, line_total, category)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (bill_id, exp_id, idx, str(it["item_name"]).strip(), qty,
                     float(it.get("unit_price", 0) or 0), float(it["line_total"]), cat),
                )
            remainder = round(total - running, 2)
            if remainder > 0.009:
                _insert_expense(f"Taxes & charges — {group}", default_cat, remainder, f"Bill: {group} ({merchant})")
                logged += 1
        else:
            exp_id = _insert_expense(f"Bill: {group}", default_cat, total, f"Scanned bill ({merchant})")
            logged = 1
            for idx, it in enumerate(clean_items, start=1):
                conn.execute(
                    """
                    INSERT INTO bill_items
                        (bill_id, expense_id, line_order, item_name, qty, unit_price, line_total, category)
                    VALUES (?, NULL, ?, ?, ?, ?, ?, ?)
                    """,
                    (bill_id, idx, str(it["item_name"]).strip(), float(it.get("qty", 1) or 1),
                     float(it.get("unit_price", 0) or 0), float(it["line_total"]),
                     it.get("category") or default_cat),
                )
            conn.execute("UPDATE bills SET expense_id = ? WHERE id = ?", (exp_id, bill_id))

        conn.execute(
            "UPDATE profiles SET current_balance = MAX(0.0, current_balance - ?) WHERE id = ?",
            (total, profile_id),
        )
    return {"bill_id": bill_id, "expenses_logged": logged, "total": total, "group": group}


def get_bill_items(bill_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> list[dict[str, Any]]:
    with get_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM bill_items WHERE bill_id = ? ORDER BY line_order, id", (int(bill_id),)
        ).fetchall()
        return [dict(r) for r in rows]


def get_bill_item_counts(profile_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> dict[int, int]:
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT bi.bill_id, COUNT(*) AS n FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id WHERE b.profile_id = ? GROUP BY bi.bill_id
            """,
            (profile_id,),
        ).fetchall()
        return {int(r["bill_id"]): int(r["n"]) for r in rows}


def delete_bill(bill_id: int, delete_expenses: bool = True, refund_balance: bool = True,
                db_path: Path | str = DEFAULT_DB_PATH) -> None:
    """Delete a scanned bill, its items, and (optionally) its logged expenses + wallet refund."""
    with get_connection(db_path) as conn:
        bill = conn.execute("SELECT * FROM bills WHERE id = ?", (int(bill_id),)).fetchone()
        if bill is None:
            raise ValueError(f"Bill #{bill_id} not found.")
        if delete_expenses:
            refunded = conn.execute(
                "SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE bill_id = ?", (int(bill_id),)
            ).fetchone()[0]
            conn.execute("DELETE FROM expenses WHERE bill_id = ?", (int(bill_id),))
            if refund_balance and float(refunded) > 0:
                conn.execute(
                    "UPDATE profiles SET current_balance = current_balance + ? WHERE id = ?",
                    (float(refunded), int(bill["profile_id"])),
                )
        else:
            conn.execute("UPDATE expenses SET bill_id = NULL WHERE bill_id = ?", (int(bill_id),))
        conn.execute("DELETE FROM bill_items WHERE bill_id = ?", (int(bill_id),))
        conn.execute("DELETE FROM bills WHERE id = ?", (int(bill_id),))


# ==============================================================================
# 8. Lightweight Social Ledger (Partial Repayments, Favor Offsets, Reminders)
# ==============================================================================

def _ensure_social_and_split_tables(conn: sqlite3.Connection) -> None:
    """Safely migrate existing DBs to support Social Ledger & Group Itemized Splits."""
    # Ensure extra columns on udhaar
    u_cols = {r[1] for r in conn.execute("PRAGMA table_info(udhaar)").fetchall()}
    for col, ddl in [
        ("phone", "TEXT NOT NULL DEFAULT ''"),
        ("email", "TEXT NOT NULL DEFAULT ''"),
        ("last_reminded_at", "TEXT NOT NULL DEFAULT ''"),
    ]:
        if col not in u_cols:
            conn.execute(f"ALTER TABLE udhaar ADD COLUMN {col} {ddl}")

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS udhaar_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            udhaar_id INTEGER NOT NULL,
            event_type TEXT NOT NULL CHECK(event_type IN ('repayment', 'favor_offset')),
            amount REAL NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            FOREIGN KEY (udhaar_id) REFERENCES udhaar(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS split_groups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            profile_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            members_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS split_bills (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            group_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            paid_by TEXT NOT NULL,
            bill_date TEXT NOT NULL,
            tax_pct REAL NOT NULL DEFAULT 0.0,
            total_amount REAL NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (group_id) REFERENCES split_groups(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS split_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            split_bill_id INTEGER NOT NULL,
            item_name TEXT NOT NULL,
            amount REAL NOT NULL,
            consumers_json TEXT NOT NULL,
            FOREIGN KEY (split_bill_id) REFERENCES split_bills(id) ON DELETE CASCADE
        );
        """
    )
    # Migration: per-member amounts paid for a bill (multiple payers). Empty = `paid_by` paid it all.
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(split_bills)").fetchall()}
    if "payments_json" not in cols:
        conn.execute("ALTER TABLE split_bills ADD COLUMN payments_json TEXT NOT NULL DEFAULT ''")
    if "bill_time" not in cols:
        conn.execute("ALTER TABLE split_bills ADD COLUMN bill_time TEXT NOT NULL DEFAULT ''")


def ensure_extended_schema(db_path: Path | str = DEFAULT_DB_PATH) -> None:
    """Public helper to ensure social ledger & group split tables exist."""
    with get_connection(db_path) as conn:
        _ensure_social_and_split_tables(conn)


def add_udhaar_v2(
    profile_id: int,
    person_name: str,
    description: str,
    amount: float,
    direction: str,
    due_date: str,
    phone: str = "",
    email: str = "",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    with get_connection(db_path) as conn:
        _ensure_social_and_split_tables(conn)
        cur = conn.execute(
            """
            INSERT INTO udhaar (
                profile_id, person_name, description, amount, direction,
                due_date, status, phone, email, last_reminded_at
            )
            VALUES (?, ?, ?, ?, ?, ?, 'Pending', ?, ?, '')
            """,
            (
                profile_id,
                person_name.strip(),
                description.strip(),
                round(float(amount), 2),
                direction,
                due_date,
                phone.strip(),
                email.strip(),
            ),
        )
        return int(cur.lastrowid)


def get_udhaar_events(udhaar_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> list[dict[str, Any]]:
    with get_connection(db_path) as conn:
        _ensure_social_and_split_tables(conn)
        rows = conn.execute(
            "SELECT * FROM udhaar_events WHERE udhaar_id = ? ORDER BY id DESC",
            (int(udhaar_id),),
        ).fetchall()
        return [dict(r) for r in rows]


def get_udhaar_paid_map(profile_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> dict[int, float]:
    """Return {udhaar_id: total_repaid_or_offset_amount} for all entries in a profile."""
    with get_connection(db_path) as conn:
        _ensure_social_and_split_tables(conn)
        rows = conn.execute(
            """
            SELECT e.udhaar_id, COALESCE(SUM(e.amount), 0.0) AS total_paid
            FROM udhaar_events e
            JOIN udhaar u ON u.id = e.udhaar_id
            WHERE u.profile_id = ?
            GROUP BY e.udhaar_id
            """,
            (int(profile_id),),
        ).fetchall()
        return {int(r["udhaar_id"]): round(float(r["total_paid"]), 2) for r in rows}


def record_udhaar_event(
    udhaar_id: int,
    event_type: str,
    amount: float,
    note: str = "",
    adjust_balance: bool = True,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Record a partial cash repayment or non-cash favor offset (e.g., movie tickets).

    Auto-marks the udhaar entry as 'Settled' once remaining balance reaches 0.
    """
    if event_type not in ("repayment", "favor_offset"):
        raise ValueError("Invalid event type.")
    amt = round(float(amount), 2)
    if amt <= 0:
        raise ValueError("Amount must be greater than zero.")

    with get_connection(db_path) as conn:
        _ensure_social_and_split_tables(conn)
        row = conn.execute("SELECT * FROM udhaar WHERE id = ?", (int(udhaar_id),)).fetchone()
        if row is None:
            raise ValueError(f"Split #{udhaar_id} not found.")
        orig_amt = float(row["amount"])
        already_paid = float(
            conn.execute(
                "SELECT COALESCE(SUM(amount), 0.0) FROM udhaar_events WHERE udhaar_id = ?",
                (int(udhaar_id),),
            ).fetchone()[0]
        )
        remaining_before = max(0.0, round(orig_amt - already_paid, 2))
        applied = min(amt, remaining_before) if remaining_before > 0 else amt

        conn.execute(
            """
            INSERT INTO udhaar_events (udhaar_id, event_type, amount, note, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (int(udhaar_id), event_type, applied, note.strip(), date.today().isoformat()),
        )

        # Only adjust wallet balance for actual cash repayments, NOT non-cash favor offsets
        if adjust_balance and event_type == "repayment":
            delta = applied if row["direction"] == "owed_to_me" else -applied
            conn.execute(
                "UPDATE profiles SET current_balance = MAX(0.0, current_balance + ?) WHERE id = ?",
                (delta, int(row["profile_id"])),
            )

        remaining_after = round(max(0.0, remaining_before - applied), 2)
        new_status = "Settled" if remaining_after <= 0.01 else "Pending"
        conn.execute(
            "UPDATE udhaar SET status = ? WHERE id = ?",
            (new_status, int(udhaar_id)),
        )
        return {
            "applied": applied,
            "remaining": remaining_after,
            "status": new_status,
            "event_type": event_type,
        }


def update_udhaar_contact(
    udhaar_id: int,
    phone: str = "",
    email: str = "",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    with get_connection(db_path) as conn:
        _ensure_social_and_split_tables(conn)
        conn.execute(
            "UPDATE udhaar SET phone = ?, email = ? WHERE id = ?",
            (phone.strip(), email.strip(), int(udhaar_id)),
        )


def mark_udhaar_reminded(udhaar_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> None:
    with get_connection(db_path) as conn:
        _ensure_social_and_split_tables(conn)
        conn.execute(
            "UPDATE udhaar SET last_reminded_at = ? WHERE id = ?",
            (date.today().isoformat(), int(udhaar_id)),
        )


def delete_udhaar(udhaar_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> None:
    with get_connection(db_path) as conn:
        _ensure_social_and_split_tables(conn)
        conn.execute("DELETE FROM udhaar_events WHERE udhaar_id = ?", (int(udhaar_id),))
        conn.execute("DELETE FROM udhaar WHERE id = ?", (int(udhaar_id),))


# ==============================================================================
# 9. Group Itemized Receipt Splitting & Debt Simplification
# ==============================================================================

def create_split_group(
    profile_id: int,
    name: str,
    members: list[str],
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    import json
    clean_members = []
    seen = set()
    for m in members:
        nm = " ".join(str(m).strip().split())
        if nm and nm.lower() not in seen:
            clean_members.append(nm)
            seen.add(nm.lower())
    if len(clean_members) < 2:
        raise ValueError("Add at least 2 members to create a split group.")
    with get_connection(db_path) as conn:
        _ensure_social_and_split_tables(conn)
        cur = conn.execute(
            """
            INSERT INTO split_groups (profile_id, name, members_json, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (int(profile_id), name.strip(), json.dumps(clean_members), date.today().isoformat()),
        )
        return int(cur.lastrowid)


def list_split_groups(profile_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> list[dict[str, Any]]:
    import json
    with get_connection(db_path) as conn:
        _ensure_social_and_split_tables(conn)
        rows = conn.execute(
            "SELECT * FROM split_groups WHERE profile_id = ? ORDER BY id DESC",
            (int(profile_id),),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["members"] = json.loads(d["members_json"])
            except Exception:
                d["members"] = []
            out.append(d)
        return out


def delete_split_group(group_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> None:
    with get_connection(db_path) as conn:
        _ensure_social_and_split_tables(conn)
        conn.execute("DELETE FROM split_groups WHERE id = ?", (int(group_id),))


def add_split_bill(
    group_id: int,
    title: str,
    paid_by: str,
    bill_date: str,
    items: list[dict[str, Any]],
    tax_pct: float = 0.0,
    db_path: Path | str = DEFAULT_DB_PATH,
    payments: dict[str, float] | None = None,
) -> int:
    import json
    clean_items = []
    subtotal = 0.0
    for it in items:
        name = str(it.get("item_name", "")).strip()
        amt = round(float(it.get("amount", 0.0) or 0.0), 2)
        consumers = [str(c).strip() for c in it.get("consumers", []) if str(c).strip()]
        if name and amt > 0 and consumers:
            clean_items.append({"item_name": name, "amount": amt, "consumers": consumers})
            subtotal += amt
    if not clean_items:
        raise ValueError("Add at least one valid item with an amount > 0 and at least one consumer.")

    total_amount = round(subtotal * (1.0 + max(0.0, float(tax_pct)) / 100.0), 2)
    clean_payments = {
        str(k).strip(): round(float(v), 2)
        for k, v in (payments or {}).items()
        if str(k).strip() and float(v or 0.0) > 0
    }
    if clean_payments:
        paid_by = max(clean_payments, key=lambda k: clean_payments[k])  # main payer, for display
    with get_connection(db_path) as conn:
        _ensure_social_and_split_tables(conn)
        cur = conn.execute(
            """
            INSERT INTO split_bills (group_id, title, paid_by, bill_date, tax_pct, total_amount, created_at, payments_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(group_id),
                title.strip() or "Group Bill",
                paid_by.strip(),
                str(bill_date)[:10],
                round(float(tax_pct), 2),
                total_amount,
                date.today().isoformat(),
                json.dumps(clean_payments) if clean_payments else "",
            ),
        )
        sb_id = int(cur.lastrowid)
        for it in clean_items:
            conn.execute(
                """
                INSERT INTO split_items (split_bill_id, item_name, amount, consumers_json)
                VALUES (?, ?, ?, ?)
                """,
                (sb_id, it["item_name"], it["amount"], json.dumps(it["consumers"])),
            )
        return sb_id


def add_group_expense(
    group_id: int,
    item_name: str,
    paid_by: str,
    amount: float,
    members: list[str],
    when: "datetime | None" = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """Simple group expense: one item, one payer, one amount, split equally between all members."""
    import json
    from datetime import datetime as _dt

    name = str(item_name).strip()
    amt = round(float(amount or 0.0), 2)
    consumers = [str(m).strip() for m in members if str(m).strip()]
    if not name:
        raise ValueError("Enter what the expense was for.")
    if amt <= 0:
        raise ValueError("Amount must be greater than 0.")
    if not consumers:
        raise ValueError("This group has no members.")
    when = when or _dt.now()
    with get_connection(db_path) as conn:
        _ensure_social_and_split_tables(conn)
        cur = conn.execute(
            """
            INSERT INTO split_bills (group_id, title, paid_by, bill_date, tax_pct, total_amount, created_at, payments_json, bill_time)
            VALUES (?, ?, ?, ?, 0.0, ?, ?, '', ?)
            """,
            (
                int(group_id),
                name,
                str(paid_by).strip(),
                when.strftime("%Y-%m-%d"),
                amt,
                when.strftime("%Y-%m-%d"),
                when.strftime("%H:%M"),
            ),
        )
        sb_id = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO split_items (split_bill_id, item_name, amount, consumers_json) VALUES (?, ?, ?, ?)",
            (sb_id, name, amt, json.dumps(consumers)),
        )
        return sb_id


def list_split_bills(group_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> list[dict[str, Any]]:
    import json
    with get_connection(db_path) as conn:
        _ensure_social_and_split_tables(conn)
        bills = conn.execute(
            "SELECT * FROM split_bills WHERE group_id = ? ORDER BY bill_date DESC, id DESC",
            (int(group_id),),
        ).fetchall()
        out = []
        for b in bills:
            bd = dict(b)
            items = conn.execute(
                "SELECT * FROM split_items WHERE split_bill_id = ? ORDER BY id ASC",
                (int(bd["id"]),),
            ).fetchall()
            parsed_items = []
            for it in items:
                itd = dict(it)
                try:
                    itd["consumers"] = json.loads(itd["consumers_json"])
                except Exception:
                    itd["consumers"] = []
                parsed_items.append(itd)
            bd["items"] = parsed_items
            try:
                bd["payments"] = json.loads(bd.get("payments_json") or "") or {}
            except Exception:
                bd["payments"] = {}
            out.append(bd)
        return out


def delete_split_bill(split_bill_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> None:
    with get_connection(db_path) as conn:
        _ensure_social_and_split_tables(conn)
        conn.execute("DELETE FROM split_items WHERE split_bill_id = ?", (int(split_bill_id),))
        conn.execute("DELETE FROM split_bills WHERE id = ?", (int(split_bill_id),))
