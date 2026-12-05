"""Domain models and value objects for the Personal Expense & Budget Tracker."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any


DEFAULT_CATEGORIES: list[tuple[str, str, str]] = [
    ("Food", "silverware-fork-knife", "#E53935"),
    ("Groceries", "cart", "#43A047"),
    ("Fuel", "gas-station", "#FB8C00"),
    ("Utilities", "flash", "#1E88E5"),
    ("Shopping", "shopping", "#8E24AA"),
    ("Travel", "airplane", "#00897B"),
    ("Medical", "medical-bag", "#D81B60"),
    ("Entertainment", "movie-open", "#5E35B1"),
    ("Others", "dots-horizontal-circle", "#546E7A"),
]

PAYMENT_MODES: tuple[str, ...] = (
    "UPI",
    "Credit Card",
    "Debit Card",
    "Cash",
    "NetBanking",
)

TOTAL_BUDGET_KEY = "__TOTAL__"


def today_iso() -> str:
    """Return today's date in YYYY-MM-DD format."""
    return date.today().isoformat()


def current_month_iso() -> str:
    """Return the current month in YYYY-MM format."""
    return date.today().strftime("%Y-%m")


def normalize_merchant(merchant: str) -> str:
    """Normalize a merchant string for matching and duplicate detection."""
    cleaned = " ".join((merchant or "").strip().lower().split())
    return cleaned


def compute_tx_fingerprint(amount: float, tx_date: str, merchant: str) -> str:
    """Build a deterministic fingerprint from amount, date, and normalized merchant."""
    norm_merchant = normalize_merchant(merchant)
    return f"{round(float(amount), 2):.2f}|{tx_date.strip()}|{norm_merchant}"


@dataclass(slots=True)
class Category:
    """Expense category metadata."""

    name: str
    icon: str = "tag"
    color_hex: str = "#546E7A"
    is_default: bool = False
    id: int | None = None


@dataclass(slots=True)
class LineItem:
    """Individual item parsed from a bill or receipt."""

    description: str
    quantity: float = 1.0
    unit_price: float = 0.0
    total_price: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "description": self.description,
            "quantity": self.quantity,
            "unit_price": self.unit_price,
            "total_price": self.total_price,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "LineItem":
        return cls(
            description=str(data.get("description", "")).strip(),
            quantity=float(data.get("quantity", 1.0) or 1.0),
            unit_price=float(data.get("unit_price", 0.0) or 0.0),
            total_price=float(data.get("total_price", 0.0) or 0.0),
        )


@dataclass(slots=True)
class Transaction:
    """Financial expense record."""

    amount: float
    category: str
    payment_mode: str
    tx_date: str
    merchant: str = ""
    notes: str = ""
    is_recurring: bool = False
    recurrence_interval: str = "monthly"
    source: str = "manual"  # manual | sms | bill
    account_last4: str = ""
    tags: list[str] = field(default_factory=list)
    tax_amount: float = 0.0
    line_items: list[LineItem] = field(default_factory=list)
    raw_source_text: str = ""
    fingerprint: str = ""
    created_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    id: int | None = None

    def __post_init__(self) -> None:
        self.amount = round(float(self.amount), 2)
        self.tax_amount = round(float(self.tax_amount or 0.0), 2)
        if not self.tx_date:
            self.tx_date = today_iso()
        if not self.fingerprint:
            self.fingerprint = compute_tx_fingerprint(self.amount, self.tx_date, self.merchant)


@dataclass(slots=True)
class Budget:
    """Monthly spending limit for total spend or a specific category."""

    month: str
    category_name: str  # TOTAL_BUDGET_KEY for overall budget, else category name
    limit_amount: float
    id: int | None = None


@dataclass(slots=True)
class ParsedSMS:
    """Structured result extracted from a bank/UPI SMS alert."""

    amount: float | None = None
    merchant: str = ""
    tx_date: str = ""
    account_last4: str = ""
    payment_mode: str = "UPI"
    suggested_category: str = "Others"
    raw_text: str = ""
    confidence: float = 0.0
    parser_used: str = "regex"


@dataclass(slots=True)
class ParsedBill:
    """Structured result extracted from a receipt image or PDF."""

    merchant: str = ""
    tx_date: str = ""
    tax_amount: float = 0.0
    grand_total: float | None = None
    line_items: list[LineItem] = field(default_factory=list)
    suggested_category: str = "Others"
    raw_text: str = ""
    parser_used: str = "regex"


@dataclass(slots=True)
class BudgetStatus:
    """Budget utilization metrics for dashboard progress bars and alerts."""

    category: str
    limit_amount: float
    spent_amount: float
    remaining_amount: float
    percentage: float
    status_color: str  # "green" | "yellow" | "red"
    alert_level: str   # "ok" | "warning_80" | "exceeded_100"


@dataclass(slots=True)
class TransactionFilter:
    """Query criteria for filtering transactions in reports."""

    start_date: str | None = None
    end_date: str | None = None
    category: str | None = None
    payment_mode: str | None = None
    search_text: str | None = None
    tag: str | None = None
