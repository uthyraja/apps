"""Realistic Indian bank SMS samples and dummy expense seeder for testing."""

from __future__ import annotations

from datetime import date, timedelta

from core.database import DatabaseRepository
from core.models import Transaction, current_month_iso
from services.sms_parser import SMSParser


def get_sample_indian_sms(ref_date: date | None = None) -> list[str]:
    """Return realistic Indian bank & UPI SMS alerts using recent dates."""
    base = ref_date or date.today()
    d0 = base.strftime("%d-%m-%y")
    d1 = max(base.replace(day=1), base - timedelta(days=1)).strftime("%d-%b-%Y")
    d2 = max(base.replace(day=1), base - timedelta(days=2)).strftime("%d/%m/%y")
    d3 = max(base.replace(day=1), base - timedelta(days=3)).strftime("%d-%m-%Y")
    d4 = max(base.replace(day=1), base - timedelta(days=4)).strftime("%d-%b-%y")

    return [
        f"ICICI Bank Acct XX4821 debited for Rs 485.00 on {d0}; SWIGGY credited. Info: UPI/4321987654/SWIGGY. Call 18002662 if not done by you.",
        f"HDFC Bank: Rs 2,450.00 spent on Credit Card ending 9104 at BIGBASKET BANGALORE on {d1}. Avl Lmt Rs 1,24,550.",
        f"Dear UPI user A/C X3319 debited by Rs. 1,200.00 on date {d2} trf to HPCL PETROL PUMP Refno 434011223344. If not u, call 1800111109 -SBI",
        f"Paid Rs 799.00 to AIRTEL BROADBAND via PhonePe UPI from A/c XX7712 on {d3}. UPI Ref: 433918273645.",
        f"Axis Bank Credit Card XX6502 spent INR 3,190.00 at AMAZON PAY INDIA on {d4}. Avbl Bal: INR 89,400.",
        f"GPay Alert: INR 340.00 paid to UBER INDIA SYSTEMS on {d0} via A/c **4821 VPA uber@axisbank.",
    ]


def seed_sample_data(db: DatabaseRepository, include_sms: bool = True) -> int:
    """Populate realistic sample expenses and budgets for the current month.

    Skips duplicate entries automatically so running multiple times is safe.
    Returns the number of newly inserted transactions.
    """
    today = date.today()
    month = current_month_iso()

    # Ensure budgets are set cleanly for the current month so alerts/colors demonstrate nicely
    budget_map = {
        "__TOTAL__": 35000.0,
        "Food": 5000.0,
        "Groceries": 6000.0,
        "Fuel": 3000.0,
        "Utilities": 4000.0,
        "Shopping": 5000.0,
        "Travel": 4000.0,
        "Medical": 2500.0,
        "Entertainment": 2500.0,
        "Others": 3000.0,
    }
    for cat_name, limit_amt in budget_map.items():
        db.set_budget(cat_name, limit_amt, month=month, update_default_template=True)

    categories = [c.name for c in db.list_categories()]
    rules = db.list_merchant_rules()
    parser = SMSParser(custom_rules=rules, available_categories=categories)

    candidates: list[Transaction] = []

    if include_sms:
        for sms in get_sample_indian_sms(today):
            parsed = parser.parse(sms, use_gemini=False)
            if parsed.amount is not None:
                candidates.append(
                    Transaction(
                        amount=parsed.amount,
                        category=parsed.suggested_category,
                        payment_mode=parsed.payment_mode,
                        tx_date=parsed.tx_date,
                        merchant=parsed.merchant,
                        notes="Seeded from sample bank SMS",
                        source="sms",
                        account_last4=parsed.account_last4,
                        tags=["seeded", "sms-import"],
                        raw_source_text=parsed.raw_text,
                    )
                )

    def day_in_month(offset: int) -> str:
        d = max(today.replace(day=1), today - timedelta(days=offset))
        return d.isoformat()

    manual_samples = [
        Transaction(
            amount=4350.00,
            category="Food",
            payment_mode="UPI",
            tx_date=day_in_month(1),
            merchant="Zomato Dining",
            notes="Team lunch & dinner orders",
            tags=["dining"],
            source="manual",
        ),
        Transaction(
            amount=3280.00,
            category="Groceries",
            payment_mode="Credit Card",
            tx_date=day_in_month(2),
            merchant="DMart",
            notes="Monthly household staples",
            account_last4="9104",
            tags=["household"],
            source="bill",
            tax_amount=156.00,
        ),
        Transaction(
            amount=1650.00,
            category="Fuel",
            payment_mode="UPI",
            tx_date=day_in_month(3),
            merchant="Shell Fuel Station",
            notes="Full tank petrol",
            tags=["commute"],
            source="manual",
        ),
        Transaction(
            amount=2150.00,
            category="Utilities",
            payment_mode="NetBanking",
            tx_date=day_in_month(4),
            merchant="BESCOM Electricity",
            notes="Monthly electricity bill",
            is_recurring=True,
            tags=["bills", "monthly"],
            source="manual",
        ),
        Transaction(
            amount=2250.00,
            category="Medical",
            payment_mode="UPI",
            tx_date=day_in_month(2),
            merchant="Apollo Pharmacy",
            notes="Vitamins & prescription meds",
            tags=["health"],
            source="bill",
            tax_amount=108.00,
        ),
        Transaction(
            amount=649.00,
            category="Entertainment",
            payment_mode="Credit Card",
            tx_date=day_in_month(5),
            merchant="Netflix India",
            notes="Monthly streaming subscription",
            is_recurring=True,
            account_last4="9104",
            tags=["subscription"],
            source="manual",
        ),
        Transaction(
            amount=1890.00,
            category="Entertainment",
            payment_mode="UPI",
            tx_date=today.isoformat(),
            merchant="BookMyShow PVR",
            notes="Weekend movie tickets & snacks",
            tags=["weekend"],
            source="manual",
        ),
    ]
    candidates.extend(manual_samples)

    inserted = 0
    for tx in candidates:
        existing = db.find_duplicate_transactions(tx.amount, tx.tx_date, tx.merchant)
        if not existing:
            db.add_transaction(tx)
            inserted += 1
    return inserted
