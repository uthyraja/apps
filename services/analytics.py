"""Budget calculations, alerts, Matplotlib chart generation, and CSV/Excel/PDF exports."""

from __future__ import annotations

import csv
import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from core.database import DatabaseRepository
from core.models import (
    PAYMENT_MODES,
    TOTAL_BUDGET_KEY,
    BudgetStatus,
    Transaction,
    TransactionFilter,
    current_month_iso,
    today_iso,
)
from core.security import (
    MAX_BILL_FILE_BYTES,
    safe_chmod,
    sanitize_spreadsheet_cell,
    sanitize_text,
    validate_amount,
    validate_iso_date,
    validate_upload_file,
)
from services.categorizer import auto_categorize_merchant


@dataclass(slots=True)
class ExcelImportResult:
    """Summary returned after importing a shared family Excel (.xlsx) expense file."""

    added_count: int
    skipped_duplicates: int
    skipped_invalid: int
    total_amount_added: float


def format_inr(amount: float) -> str:
    """Format an amount in Indian Rupee notation (e.g., ₹12,345.00)."""
    val_raw = float(amount)
    if not math.isfinite(val_raw):
        return "₹0.00"
    neg = val_raw < 0
    val = abs(val_raw)
    whole, dec = f"{val:.2f}".split(".")
    if len(whole) > 3:
        last3 = whole[-3:]
        rest = whole[:-3]
        groups = []
        while len(rest) > 2:
            groups.insert(0, rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.insert(0, rest)
        formatted_whole = ",".join(groups) + "," + last3
    else:
        formatted_whole = whole
    sign = "-" if neg else ""
    return f"{sign}₹{formatted_whole}.{dec}"


def _month_date_bounds(month: str) -> tuple[str, str]:
    year, mon = map(int, month.split("-"))
    start = date(year, mon, 1)
    if mon == 12:
        next_month = date(year + 1, 1, 1)
    else:
        next_month = date(year, mon + 1, 1)
    end = date.fromordinal(next_month.toordinal() - 1)
    return start.isoformat(), end.isoformat()


class AnalyticsService:
    """Computes budget summaries, alerts, visualizations, and exports."""

    def __init__(self, db: DatabaseRepository) -> None:
        self.db = db
        self._pyplot = None

    def get_today_spend(self, ref_date: str | None = None) -> float:
        target = ref_date or today_iso()
        txs = self.db.list_transactions(TransactionFilter(start_date=target, end_date=target))
        return round(sum(tx.amount for tx in txs), 2)

    def get_month_transactions(
        self,
        month: str | None = None,
        category: str | None = None,
    ) -> list[Transaction]:
        target_month = month or current_month_iso()
        start_d, end_d = _month_date_bounds(target_month)
        return self.db.list_transactions(
            TransactionFilter(
                start_date=start_d,
                end_date=end_d,
                category=category or "All",
            )
        )

    def get_month_date_bounds(self, month: str | None = None) -> tuple[str, str]:
        """Return (YYYY-MM-01, YYYY-MM-last_day) bounds for `month`."""
        return _month_date_bounds(month or current_month_iso())

    def get_period_transactions(
        self,
        start_date: str,
        end_date: str,
        category: str | None = None,
    ) -> list[Transaction]:
        """Return transactions between `start_date` and `end_date`, optionally filtered by `category`."""
        return self.db.list_transactions(
            TransactionFilter(
                start_date=start_date,
                end_date=end_date,
                category=category or "All",
            )
        )

    def get_month_spend(self, month: str | None = None) -> float:
        txs = self.get_month_transactions(month)
        return round(sum(tx.amount for tx in txs), 2)

    @staticmethod
    def _classify_status(spent: float, limit_amount: float) -> tuple[float, str, str]:
        if limit_amount <= 0:
            pct = 100.0 if spent > 0 else 0.0
        else:
            pct = round((spent / limit_amount) * 100.0, 1)

        if pct > 90.0:
            color = "red"
        elif pct >= 75.0:
            color = "yellow"
        else:
            color = "green"

        if pct >= 100.0 and (limit_amount > 0 or spent > 0):
            alert = "exceeded_100"
        elif pct >= 80.0 and limit_amount > 0:
            alert = "warning_80"
        else:
            alert = "ok"

        return pct, color, alert

    def _build_budget_overview(
        self,
        txs: list[Transaction],
        budgets: dict[str, float],
        overall_label: str,
        limit_multiplier: int = 1,
    ) -> tuple[BudgetStatus, list[BudgetStatus]]:
        spent_by_cat: dict[str, float] = defaultdict(float)
        total_spent = 0.0
        for tx in txs:
            spent_by_cat[tx.category] += tx.amount
            total_spent += tx.amount
        total_spent = round(total_spent, 2)

        scale = max(1, int(limit_multiplier))
        total_limit = budgets.get(TOTAL_BUDGET_KEY, 0.0) * scale
        tot_pct, tot_color, tot_alert = self._classify_status(total_spent, total_limit)
        overall = BudgetStatus(
            category=overall_label,
            limit_amount=round(total_limit, 2),
            spent_amount=total_spent,
            remaining_amount=round(total_limit - total_spent, 2),
            percentage=tot_pct,
            status_color=tot_color,
            alert_level=tot_alert,
        )

        categories = [cat.name for cat in self.db.list_categories()]
        for cat_name in spent_by_cat:
            if cat_name not in categories:
                categories.append(cat_name)

        per_category: list[BudgetStatus] = []
        for cat_name in categories:
            limit_val = round(budgets.get(cat_name, 0.0) * scale, 2)
            spent_val = round(spent_by_cat.get(cat_name, 0.0), 2)
            pct, color, alert = self._classify_status(spent_val, limit_val)
            per_category.append(
                BudgetStatus(
                    category=cat_name,
                    limit_amount=limit_val,
                    spent_amount=spent_val,
                    remaining_amount=round(limit_val - spent_val, 2),
                    percentage=pct,
                    status_color=color,
                    alert_level=alert,
                )
            )
        return overall, per_category

    def get_budget_overview(self, month: str | None = None) -> tuple[BudgetStatus, list[BudgetStatus]]:
        """Return overall monthly BudgetStatus and per-category BudgetStatus list."""
        target_month = month or current_month_iso()
        budgets = self.db.list_budgets(target_month)
        txs = self.get_month_transactions(target_month)
        return self._build_budget_overview(
            txs,
            budgets,
            overall_label="Overall Monthly Budget",
            limit_multiplier=1,
        )

    def get_period_overview(
        self,
        start_date: str,
        end_date: str,
    ) -> tuple[BudgetStatus, list[BudgetStatus]]:
        """Return BudgetStatus summary for an arbitrary inclusive date range."""
        start_d = date.fromisoformat(validate_iso_date(start_date))
        end_d = date.fromisoformat(validate_iso_date(end_date))
        if end_d < start_d:
            raise ValueError("End date must be on or after start date.")
        months_spanned = max(1, (end_d.year - start_d.year) * 12 + (end_d.month - start_d.month) + 1)
        budgets = self.db.list_budgets(end_d.strftime("%Y-%m"))
        txs = self.get_period_transactions(start_d.isoformat(), end_d.isoformat())
        return self._build_budget_overview(
            txs,
            budgets,
            overall_label=f"Period Budget ({months_spanned} mo)" if months_spanned > 1 else "Overall Monthly Budget",
            limit_multiplier=months_spanned,
        )

    def get_active_alerts(
        self,
        month: str | None = None,
        overview: tuple[BudgetStatus, list[BudgetStatus]] | None = None,
    ) -> list[dict[str, str]]:
        """Return alert messages for overall/category budgets crossing 80% or 100%."""
        overall, per_cat = overview if overview is not None else self.get_budget_overview(month)
        alerts: list[dict[str, str]] = []

        for item in [overall, *per_cat]:
            if item.limit_amount <= 0:
                continue
            if item.alert_level == "exceeded_100":
                alerts.append(
                    {
                        "level": "critical",
                        "category": item.category,
                        "message": (
                            f"{item.category} exceeded 100% of monthly limit "
                            f"({format_inr(item.spent_amount)} / {format_inr(item.limit_amount)}, {item.percentage:.0f}%)."
                        ),
                    }
                )
            elif item.alert_level == "warning_80":
                alerts.append(
                    {
                        "level": "warning",
                        "category": item.category,
                        "message": (
                            f"{item.category} reached {item.percentage:.0f}% of monthly limit "
                            f"({format_inr(item.spent_amount)} / {format_inr(item.limit_amount)})."
                        ),
                    }
                )
        return alerts

    def get_category_breakdown(self, transactions: list[Transaction]) -> dict[str, float]:
        totals: dict[str, float] = defaultdict(float)
        for tx in transactions:
            totals[tx.category] += tx.amount
        return {
            k: round(v, 2)
            for k, v in sorted(totals.items(), key=lambda kv: kv[1], reverse=True)
            if v > 0
        }

    def get_spending_trend(
        self,
        transactions: list[Transaction],
        mode: str = "daily",
    ) -> list[tuple[str, float]]:
        buckets: dict[str, float] = defaultdict(float)
        for tx in transactions:
            key = tx.tx_date[:7] if mode == "monthly" else tx.tx_date
            buckets[key] += tx.amount
        return [(k, round(buckets[k], 2)) for k in sorted(buckets.keys())]

    # ------------------------------------------------------------------
    # Matplotlib Charts (headless Agg backend -> PNG for Kivy/Android)
    # ------------------------------------------------------------------
    def _get_pyplot(self):
        if self._pyplot is not None:
            return self._pyplot
        import logging
        import os

        for logger_name in ("matplotlib", "matplotlib.font_manager", "PIL"):
            logging.getLogger(logger_name).setLevel(logging.WARNING)

        mpl_dir = self.db.db_path.parent / "mplconfig"
        mpl_dir.mkdir(parents=True, exist_ok=True)
        os.environ.setdefault("MPLCONFIGDIR", str(mpl_dir))

        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        self._pyplot = plt
        return plt

    def generate_category_pie_chart(
        self,
        transactions: list[Transaction],
        output_path: str | Path,
    ) -> Path:
        """Render Category-wise Expense Donut Chart to PNG."""
        plt = self._get_pyplot()
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        breakdown = self.get_category_breakdown(transactions)
        fig, ax = plt.subplots(figsize=(6.4, 4.2), dpi=130)
        try:
            if not breakdown:
                ax.text(0.5, 0.5, "No expense data for selected filters", ha="center", va="center", fontsize=12)
                ax.axis("off")
            else:
                cat_colors = {c.name: c.color_hex for c in self.db.list_categories()}
                labels = list(breakdown.keys())
                values = list(breakdown.values())
                colors = [cat_colors.get(lbl, "#607D8B") for lbl in labels]

                wedges, texts, autotexts = ax.pie(
                    values,
                    labels=labels,
                    colors=colors,
                    autopct=lambda pct: f"{pct:.1f}%" if pct >= 4 else "",
                    pctdistance=0.78,
                    startangle=140,
                    wedgeprops={"width": 0.45, "edgecolor": "white", "linewidth": 1.5},
                    textprops={"fontsize": 8.5},
                )
                for autotext in autotexts:
                    autotext.set_color("white")
                    autotext.set_weight("bold")
                total_val = sum(values)
                ax.text(0, 0, f"Total\n{format_inr(total_val)}", ha="center", va="center", fontsize=9.5, fontweight="bold")
                ax.set_title("Category-wise Expense Breakdown", fontsize=11, fontweight="bold", pad=10)

            fig.tight_layout()
            fig.savefig(out, bbox_inches="tight", facecolor="white")
        finally:
            plt.close(fig)
        return out

    def generate_spending_trend_chart(
        self,
        transactions: list[Transaction],
        output_path: str | Path,
        mode: str = "daily",
    ) -> Path:
        """Render Daily or Monthly Spending Trend Bar Chart to PNG."""
        plt = self._get_pyplot()
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        series = self.get_spending_trend(transactions, mode=mode)
        fig, ax = plt.subplots(figsize=(6.8, 4.0), dpi=130)
        try:
            if not series:
                ax.text(0.5, 0.5, "No spending trend data available", ha="center", va="center", fontsize=12)
                ax.axis("off")
            else:
                labels = [pt[0][5:] if mode == "daily" and len(pt[0]) == 10 else pt[0] for pt in series]
                values = [pt[1] for pt in series]
                bars = ax.bar(labels, values, color="#1E88E5", edgecolor="#1565C0", width=0.6)
                ax.set_ylabel("Amount (INR)")
                title = "Monthly Spending Trend" if mode == "monthly" else "Daily Spending Trend"
                ax.set_title(title, fontsize=11, fontweight="bold", pad=10)
                ax.grid(axis="y", linestyle="--", alpha=0.35)
                ax.tick_params(axis="x", rotation=35, labelsize=8)
                for bar in bars:
                    h = bar.get_height()
                    if h > 0:
                        ax.annotate(
                            f"{int(round(h))}",
                            xy=(bar.get_x() + bar.get_width() / 2, h),
                            xytext=(0, 3),
                            textcoords="offset points",
                            ha="center",
                            va="bottom",
                            fontsize=7.5,
                        )

            fig.tight_layout()
            fig.savefig(out, bbox_inches="tight", facecolor="white")
        finally:
            plt.close(fig)
        return out

    def generate_budget_vs_actual_chart(
        self,
        output_path: str | Path,
        month: str | None = None,
    ) -> Path:
        """Render Budget vs. Actual Comparison grouped bar chart to PNG."""
        plt = self._get_pyplot()
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        target_month = month or current_month_iso()
        _, statuses = self.get_budget_overview(target_month)
        active = [s for s in statuses if s.limit_amount > 0 or s.spent_amount > 0]

        fig, ax = plt.subplots(figsize=(7.0, 4.2), dpi=130)
        try:
            if not active:
                ax.text(0.5, 0.5, "No budget or expense data available", ha="center", va="center", fontsize=12)
                ax.axis("off")
            else:
                labels = [s.category for s in active]
                budgets = [s.limit_amount for s in active]
                actuals = [s.spent_amount for s in active]
                x = list(range(len(labels)))
                width = 0.36

                ax.bar([i - width / 2 for i in x], budgets, width, label="Budget", color="#90CAF9")
                actual_colors = [
                    "#E53935" if s.status_color == "red" else "#FB8C00" if s.status_color == "yellow" else "#43A047"
                    for s in active
                ]
                ax.bar([i + width / 2 for i in x], actuals, width, label="Actual", color=actual_colors)

                ax.set_xticks(x)
                ax.set_xticklabels(labels, rotation=30, ha="right", fontsize=8.5)
                ax.set_ylabel("Amount (INR)")
                ax.set_title(f"Budget vs. Actual ({target_month})", fontsize=11, fontweight="bold", pad=10)
                ax.legend()
                ax.grid(axis="y", linestyle="--", alpha=0.35)

            fig.tight_layout()
            fig.savefig(out, bbox_inches="tight", facecolor="white")
        finally:
            plt.close(fig)
        return out

    # ------------------------------------------------------------------
    # CSV / Excel / PDF Exports
    # ------------------------------------------------------------------
    def export_to_csv(
        self,
        transactions: list[Transaction],
        output_path: str | Path,
    ) -> Path:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        headers = [
            "ID",
            "Date",
            "Merchant",
            "Category",
            "Amount (INR)",
            "Tax (INR)",
            "Payment Mode",
            "Account Last4",
            "Source",
            "Recurring",
            "Tags",
            "Notes",
        ]
        with out.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(headers)
            for tx in transactions:
                writer.writerow(
                    [
                        tx.id or "",
                        tx.tx_date,
                        sanitize_spreadsheet_cell(tx.merchant),
                        sanitize_spreadsheet_cell(tx.category),
                        f"{tx.amount:.2f}",
                        f"{tx.tax_amount:.2f}",
                        sanitize_spreadsheet_cell(tx.payment_mode),
                        sanitize_spreadsheet_cell(tx.account_last4),
                        sanitize_spreadsheet_cell(tx.source),
                        "Yes" if tx.is_recurring else "No",
                        sanitize_spreadsheet_cell(", ".join(tx.tags)),
                        sanitize_spreadsheet_cell(tx.notes),
                    ]
                )
        safe_chmod(out, 0o600)
        return out

    def export_to_excel(
        self,
        transactions: list[Transaction],
        output_path: str | Path,
    ) -> Path:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill

        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        wb = Workbook()
        ws = wb.active
        ws.title = "Transactions"

        headers = [
            "ID",
            "Date",
            "Merchant",
            "Category",
            "Amount (INR)",
            "Tax (INR)",
            "Payment Mode",
            "Account Last4",
            "Source",
            "Recurring",
            "Tags",
            "Notes",
        ]
        ws.append(headers)
        header_fill = PatternFill(start_color="1E88E5", end_color="1E88E5", fill_type="solid")
        header_font = Font(bold=True, color="FFFFFF")
        for cell in ws[1]:
            cell.fill = header_fill
            cell.font = header_font

        for tx in transactions:
            ws.append(
                [
                    tx.id or "",
                    tx.tx_date,
                    sanitize_spreadsheet_cell(tx.merchant),
                    sanitize_spreadsheet_cell(tx.category),
                    float(tx.amount),
                    float(tx.tax_amount),
                    sanitize_spreadsheet_cell(tx.payment_mode),
                    sanitize_spreadsheet_cell(tx.account_last4),
                    sanitize_spreadsheet_cell(tx.source),
                    "Yes" if tx.is_recurring else "No",
                    sanitize_spreadsheet_cell(", ".join(tx.tags)),
                    sanitize_spreadsheet_cell(tx.notes),
                ]
            )

        summary_ws = wb.create_sheet("Category Summary")
        summary_ws.append(["Category", "Total Spent (INR)"])
        for cell in summary_ws[1]:
            cell.fill = header_fill
            cell.font = header_font
        for cat, amt in self.get_category_breakdown(transactions).items():
            summary_ws.append([sanitize_spreadsheet_cell(cat), amt])

        wb.save(out)
        safe_chmod(out, 0o600)
        return out

    def export_to_pdf(
        self,
        transactions: list[Transaction],
        output_path: str | Path,
        title: str = "Expense Report",
    ) -> Path:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            from reportlab.lib import colors
            from reportlab.lib.pagesizes import A4
            from reportlab.lib.styles import getSampleStyleSheet
            from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
        except ImportError:
            return self._export_simple_pdf(transactions, out, title)

        doc = SimpleDocTemplate(str(out), pagesize=A4)
        styles = getSampleStyleSheet()
        story = [
            Paragraph(title, styles["Title"]),
            Paragraph(
                f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')} | "
                f"Transactions: {len(transactions)} | "
                f"Total: INR {sum(tx.amount for tx in transactions):,.2f}",
                styles["Normal"],
            ),
            Spacer(1, 14),
        ]

        rows = [["Date", "Merchant", "Category", "Mode", "Amount (INR)"]]
        for tx in transactions:
            rows.append(
                [
                    tx.tx_date,
                    (tx.merchant or "-")[:28],
                    tx.category,
                    tx.payment_mode,
                    f"{tx.amount:,.2f}",
                ]
            )

        table = Table(rows, repeatRows=1, colWidths=[72, 165, 90, 80, 85])
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E88E5")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                    ("ALIGN", (4, 1), (4, -1), "RIGHT"),
                    ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F5F7FA")]),
                ]
            )
        )
        story.append(table)
        doc.build(story)
        safe_chmod(out, 0o600)
        return out

    @staticmethod
    def _export_simple_pdf(transactions: list[Transaction], out: Path, title: str) -> Path:
        """Pure-Python PDF 1.4 fallback when reportlab is omitted (e.g., Android APK)."""
        def pdf_esc(s: str) -> str:
            ascii_s = s.encode("latin-1", "replace").decode("latin-1")
            return ascii_s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

        lines = [
            title,
            f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')} | Count: {len(transactions)} | Total: INR {sum(t.amount for t in transactions):,.2f}",
            "-" * 78,
            f"{'Date':<12} {'Merchant':<26} {'Category':<14} {'Mode':<12} {'INR':>10}",
            "-" * 78,
        ]
        for tx in transactions[:120]:
            lines.append(
                f"{tx.tx_date:<12} {(tx.merchant or '-')[:25]:<26} {tx.category[:13]:<14} {tx.payment_mode[:11]:<12} {tx.amount:>10,.2f}"
            )

        # Split into pages of 45 lines
        pages_lines = [lines[i:i + 45] for i in range(0, len(lines), 45)] or [[title]]
        objects: list[bytes] = []

        # Obj 1: Catalog, Obj 2: Pages placeholder, Obj 3: Font
        objects.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
        objects.append(b"")  # placeholder for Pages
        objects.append(b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>\nendobj\n")

        page_ids: list[int] = []
        next_id = 4
        for page_chunk in pages_lines:
            content_cmds = ["BT", "/F1 9 Tf", "40 790 Td", "15 TL"]
            for ln in page_chunk:
                content_cmds.append(f"({pdf_esc(ln)}) Tj T*")
            content_cmds.append("ET")
            stream_bytes = "\n".join(content_cmds).encode("latin-1")
            content_id = next_id
            page_id = next_id + 1
            next_id += 2
            page_ids.append(page_id)
            objects.append(
                f"{content_id} 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
                + stream_bytes
                + b"\nendstream\nendobj\n"
            )
            objects.append(
                f"{page_id} 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>\nendobj\n".encode("ascii")
            )

        kids = " ".join(f"{pid} 0 R" for pid in page_ids)
        objects[1] = f"2 0 obj\n<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>\nendobj\n".encode("ascii")

        buf = bytearray(b"%PDF-1.4\n")
        offsets = [0]
        for obj in objects:
            offsets.append(len(buf))
            buf.extend(obj)
        xref_pos = len(buf)
        buf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
        for off in offsets[1:]:
            buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
        buf.extend(
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
        )
        out.write_bytes(bytes(buf))
        safe_chmod(out, 0o600)
        return out

    # ------------------------------------------------------------------
    # Family Expense Excel Import (.xlsx)
    # ------------------------------------------------------------------
    @staticmethod
    def _unescape_spreadsheet_text(raw: object) -> str:
        if raw is None:
            return ""
        text = str(raw).strip()
        if len(text) >= 2 and text[0] == "'" and text[1] in ("=", "+", "-", "@", "\t", "\r"):
            text = text[1:]
        return sanitize_text(text, max_len=500)

    @staticmethod
    def _parse_excel_date(raw: object) -> str:
        if isinstance(raw, datetime):
            return raw.date().isoformat()
        if isinstance(raw, date):
            return raw.isoformat()
        text = str(raw or "").strip()
        if not text:
            return today_iso()
        for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d-%b-%Y", "%d-%m-%y", "%d/%m/%y"):
            try:
                return datetime.strptime(text[:10] if fmt == "%Y-%m-%d" else text, fmt).date().isoformat()
            except ValueError:
                continue
        return validate_iso_date(text[:10])

    def import_from_excel(
        self,
        file_path: str | Path,
        skip_duplicates: bool = True,
        member_label: str = "",
    ) -> ExcelImportResult:
        """Import expenses from a shared family `.xlsx` workbook safely."""
        from openpyxl import load_workbook

        path = validate_upload_file(Path(file_path), max_bytes=MAX_BILL_FILE_BYTES)
        if path.suffix.lower() != ".xlsx":
            raise ValueError("Only standard .xlsx Excel files can be imported (macros disabled).")

        wb = load_workbook(filename=str(path), read_only=True, data_only=True)
        try:
            ws = wb["Transactions"] if "Transactions" in wb.sheetnames else wb.active
            rows_iter = ws.iter_rows(values_only=True)
            header_row = next(rows_iter, None)
            if not header_row:
                raise ValueError("The Excel sheet is empty.")

            col_index: dict[str, int] = {}
            for idx, col in enumerate(header_row):
                norm = str(col or "").strip().lower()
                if norm:
                    col_index[norm] = idx

            def find_col(*aliases: str) -> int | None:
                for alias in aliases:
                    if alias in col_index:
                        return col_index[alias]
                return None

            idx_date = find_col("date", "tx_date", "transaction date")
            idx_merchant = find_col("merchant", "description", "payee", "item", "title")
            idx_cat = find_col("category", "cat")
            idx_amt = find_col("amount (inr)", "amount", "inr", "total", "spent")
            idx_tax = find_col("tax (inr)", "tax")
            idx_mode = find_col("payment mode", "mode", "payment_mode", "method")
            idx_acct = find_col("account last4", "account", "last4")
            idx_rec = find_col("recurring", "is_recurring")
            idx_tags = find_col("tags", "tag")
            idx_notes = find_col("notes", "note", "remarks")

            if idx_amt is None:
                raise ValueError("Missing required 'Amount' or 'Amount (INR)' column in Excel file.")

            existing_categories = [c.name for c in self.db.list_categories()]
            rules = self.db.list_merchant_rules()

            added_count = 0
            skipped_duplicates = 0
            skipped_invalid = 0
            total_amount_added = 0.0

            def cell(row: tuple, idx: int | None) -> object:
                if idx is None or idx >= len(row):
                    return None
                return row[idx]

            for row in rows_iter:
                if not row or all(v is None or str(v).strip() == "" for v in row):
                    continue
                try:
                    raw_amt = cell(row, idx_amt)
                    if isinstance(raw_amt, str):
                        raw_amt = raw_amt.replace("₹", "").replace(",", "").strip()
                    amount = validate_amount(raw_amt)
                    tx_date = self._parse_excel_date(cell(row, idx_date))
                except Exception:
                    skipped_invalid += 1
                    continue

                merchant = self._unescape_spreadsheet_text(cell(row, idx_merchant))[:120]
                notes = self._unescape_spreadsheet_text(cell(row, idx_notes))
                if member_label:
                    clean_member = sanitize_text(member_label, max_len=40)
                    notes = f"[{clean_member}] {notes}".strip()

                raw_cat = self._unescape_spreadsheet_text(cell(row, idx_cat))[:60]
                if raw_cat in existing_categories:
                    category = raw_cat
                elif raw_cat:
                    # Keep clean family custom category or map via auto-categorizer
                    try:
                        self.db.add_category(raw_cat)
                        existing_categories.append(raw_cat)
                        category = raw_cat
                    except Exception:
                        category = "Others"
                else:
                    category = auto_categorize_merchant(
                        merchant=merchant,
                        raw_text=notes,
                        custom_rules=rules,
                        available_categories=existing_categories,
                    )

                raw_mode = self._unescape_spreadsheet_text(cell(row, idx_mode))
                payment_mode = raw_mode if raw_mode in PAYMENT_MODES else "UPI"

                acct = self._unescape_spreadsheet_text(cell(row, idx_acct))[-4:]
                rec_raw = str(cell(row, idx_rec) or "").strip().lower()
                is_recurring = rec_raw in {"yes", "true", "1", "y"}

                raw_tags = self._unescape_spreadsheet_text(cell(row, idx_tags))
                tags = [t.strip() for t in raw_tags.split(",") if t.strip()]
                if "family-share" not in tags:
                    tags.append("family-share")

                try:
                    tax_val = float(cell(row, idx_tax) or 0.0)
                    tax_amount = round(max(0.0, tax_val), 2) if math.isfinite(tax_val) else 0.0
                except Exception:
                    tax_amount = 0.0

                if skip_duplicates and self.db.find_duplicate_transactions(amount, tx_date, merchant):
                    skipped_duplicates += 1
                    continue

                self.db.add_transaction(
                    Transaction(
                        amount=amount,
                        category=category,
                        payment_mode=payment_mode,
                        tx_date=tx_date,
                        merchant=merchant,
                        notes=notes,
                        is_recurring=is_recurring,
                        source="family_excel",
                        account_last4=acct,
                        tags=tags,
                        tax_amount=tax_amount,
                    )
                )
                added_count += 1
                total_amount_added += amount

            return ExcelImportResult(
                added_count=added_count,
                skipped_duplicates=skipped_duplicates,
                skipped_invalid=skipped_invalid,
                total_amount_added=round(total_amount_added, 2),
            )
        finally:
            wb.close()
