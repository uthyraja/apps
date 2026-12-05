"""SQLite3 repository layer for transactions, budgets, categories, tags, and settings."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from core.models import (
    DEFAULT_CATEGORIES,
    TOTAL_BUDGET_KEY,
    Budget,
    Category,
    LineItem,
    Transaction,
    TransactionFilter,
    compute_tx_fingerprint,
    current_month_iso,
)
from core.platform_bridge import get_default_db_path
from core.security import (
    MAX_BACKUP_DB_BYTES,
    decrypt_secret,
    encrypt_secret,
    is_sensitive_otp_sms,
    safe_chmod,
    sanitize_text,
    validate_amount,
    validate_iso_date,
    validate_upload_file,
)

DEFAULT_TEMPLATE_MONTH = "default"
SENSITIVE_SETTING_KEYS = frozenset({"gemini_api_key"})


class DatabaseRepository:
    """Clean SQLite3 repository shared identically across Desktop and Android."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else get_default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        safe_chmod(self.db_path.parent, 0o700)
        self.initialize()
        safe_chmod(self.db_path, 0o600)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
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

    def initialize(self) -> None:
        """Create schema tables and seed default categories/settings if missing."""
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS categories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    icon TEXT NOT NULL DEFAULT 'tag',
                    color_hex TEXT NOT NULL DEFAULT '#546E7A',
                    is_default INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS tags (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE
                );

                CREATE TABLE IF NOT EXISTS merchant_rules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    keyword TEXT NOT NULL UNIQUE,
                    category_name TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS budgets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    month TEXT NOT NULL,
                    category_name TEXT NOT NULL,
                    limit_amount REAL NOT NULL,
                    UNIQUE(month, category_name)
                );

                CREATE TABLE IF NOT EXISTS transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    amount REAL NOT NULL,
                    category TEXT NOT NULL,
                    payment_mode TEXT NOT NULL,
                    tx_date TEXT NOT NULL,
                    merchant TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    is_recurring INTEGER NOT NULL DEFAULT 0,
                    recurrence_interval TEXT NOT NULL DEFAULT 'monthly',
                    source TEXT NOT NULL DEFAULT 'manual',
                    account_last4 TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    tax_amount REAL NOT NULL DEFAULT 0.0,
                    line_items_json TEXT NOT NULL DEFAULT '[]',
                    raw_source_text TEXT NOT NULL DEFAULT '',
                    fingerprint TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_tx_date ON transactions(tx_date);
                CREATE INDEX IF NOT EXISTS idx_tx_category ON transactions(category);
                CREATE INDEX IF NOT EXISTS idx_tx_fingerprint ON transactions(fingerprint);

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )

            for name, icon, color_hex in DEFAULT_CATEGORIES:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO categories (name, icon, color_hex, is_default)
                    VALUES (?, ?, ?, 1)
                    """,
                    (name, icon, color_hex),
                )

            # Seed sensible default monthly budget template if none exists yet
            existing_default = conn.execute(
                "SELECT 1 FROM budgets WHERE month = ? AND category_name = ?",
                (DEFAULT_TEMPLATE_MONTH, TOTAL_BUDGET_KEY),
            ).fetchone()
            if not existing_default:
                default_limits = {
                    TOTAL_BUDGET_KEY: 50000.0,
                    "Food": 8000.0,
                    "Groceries": 8000.0,
                    "Fuel": 4000.0,
                    "Utilities": 5000.0,
                    "Shopping": 7000.0,
                    "Travel": 6000.0,
                    "Medical": 3000.0,
                    "Entertainment": 4000.0,
                    "Others": 5000.0,
                }
                for cat_name, limit_val in default_limits.items():
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO budgets (month, category_name, limit_amount)
                        VALUES (?, ?, ?)
                        """,
                        (DEFAULT_TEMPLATE_MONTH, cat_name, limit_val),
                    )

    # ------------------------------------------------------------------
    # Transaction CRUD & Duplicate Detection
    # ------------------------------------------------------------------
    def _row_to_transaction(self, row: sqlite3.Row) -> Transaction:
        tags_raw = json.loads(row["tags_json"] or "[]")
        items_raw = json.loads(row["line_items_json"] or "[]")
        return Transaction(
            id=row["id"],
            amount=float(row["amount"]),
            category=row["category"],
            payment_mode=row["payment_mode"],
            tx_date=row["tx_date"],
            merchant=row["merchant"],
            notes=row["notes"],
            is_recurring=bool(row["is_recurring"]),
            recurrence_interval=row["recurrence_interval"],
            source=row["source"],
            account_last4=row["account_last4"],
            tags=[str(t) for t in tags_raw],
            tax_amount=float(row["tax_amount"] or 0.0),
            line_items=[LineItem.from_dict(item) for item in items_raw],
            raw_source_text=row["raw_source_text"],
            fingerprint=row["fingerprint"],
            created_at=row["created_at"],
        )

    def add_transaction(self, tx: Transaction) -> int:
        """Persist a new transaction and return its row ID."""
        tx.amount = validate_amount(tx.amount)
        tx.tx_date = validate_iso_date(tx.tx_date)
        tx.merchant = sanitize_text(tx.merchant, max_len=120)
        tx.notes = sanitize_text(tx.notes, max_len=500)
        tx.account_last4 = sanitize_text(tx.account_last4, max_len=4)
        safe_raw = "" if is_sensitive_otp_sms(tx.raw_source_text) else sanitize_text(tx.raw_source_text, max_len=1500)
        tx.raw_source_text = safe_raw
        tx.fingerprint = compute_tx_fingerprint(tx.amount, tx.tx_date, tx.merchant)
        with self._connect() as conn:
            for tag_name in tx.tags:
                clean_tag = sanitize_text(tag_name, max_len=40)
                if clean_tag:
                    conn.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (clean_tag,))

            cursor = conn.execute(
                """
                INSERT INTO transactions (
                    amount, category, payment_mode, tx_date, merchant, notes,
                    is_recurring, recurrence_interval, source, account_last4,
                    tags_json, tax_amount, line_items_json, raw_source_text,
                    fingerprint, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tx.amount,
                    sanitize_text(tx.category, max_len=60) or "Others",
                    sanitize_text(tx.payment_mode, max_len=40) or "UPI",
                    tx.tx_date,
                    tx.merchant,
                    tx.notes,
                    1 if tx.is_recurring else 0,
                    sanitize_text(tx.recurrence_interval, max_len=20) or "monthly",
                    sanitize_text(tx.source, max_len=20) or "manual",
                    tx.account_last4,
                    json.dumps([sanitize_text(t, max_len=40) for t in tx.tags if sanitize_text(t, max_len=40)]),
                    max(0.0, round(float(tx.tax_amount or 0.0), 2)),
                    json.dumps([item.to_dict() for item in tx.line_items[:100]]),
                    tx.raw_source_text,
                    tx.fingerprint,
                    tx.created_at,
                ),
            )
            tx.id = int(cursor.lastrowid)
            return tx.id

    def update_transaction(self, tx: Transaction) -> bool:
        """Update an existing transaction by ID."""
        if tx.id is None:
            raise ValueError("Cannot update transaction without an ID.")
        tx.amount = validate_amount(tx.amount)
        tx.tx_date = validate_iso_date(tx.tx_date)
        tx.merchant = sanitize_text(tx.merchant, max_len=120)
        tx.notes = sanitize_text(tx.notes, max_len=500)
        tx.account_last4 = sanitize_text(tx.account_last4, max_len=4)
        tx.raw_source_text = (
            "" if is_sensitive_otp_sms(tx.raw_source_text) else sanitize_text(tx.raw_source_text, max_len=1500)
        )
        tx.fingerprint = compute_tx_fingerprint(tx.amount, tx.tx_date, tx.merchant)
        with self._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE transactions
                SET amount = ?, category = ?, payment_mode = ?, tx_date = ?,
                    merchant = ?, notes = ?, is_recurring = ?, recurrence_interval = ?,
                    source = ?, account_last4 = ?, tags_json = ?, tax_amount = ?,
                    line_items_json = ?, raw_source_text = ?, fingerprint = ?
                WHERE id = ?
                """,
                (
                    tx.amount,
                    sanitize_text(tx.category, max_len=60) or "Others",
                    sanitize_text(tx.payment_mode, max_len=40) or "UPI",
                    tx.tx_date,
                    tx.merchant,
                    tx.notes,
                    1 if tx.is_recurring else 0,
                    sanitize_text(tx.recurrence_interval, max_len=20) or "monthly",
                    sanitize_text(tx.source, max_len=20) or "manual",
                    tx.account_last4,
                    json.dumps([sanitize_text(t, max_len=40) for t in tx.tags if sanitize_text(t, max_len=40)]),
                    max(0.0, round(float(tx.tax_amount or 0.0), 2)),
                    json.dumps([item.to_dict() for item in tx.line_items[:100]]),
                    tx.raw_source_text,
                    tx.fingerprint,
                    tx.id,
                ),
            )
            return cursor.rowcount > 0

    def update_transaction_category(
        self,
        tx_id: int,
        category: str,
        save_merchant_rule: bool = False,
    ) -> Transaction | None:
        """Update only a transaction's category while preserving its duplicate fingerprint."""
        tx = self.get_transaction(tx_id)
        if tx is None:
            return None
        clean_cat = sanitize_text(category, max_len=60) or "Others"
        with self._connect() as conn:
            conn.execute(
                "UPDATE transactions SET category = ? WHERE id = ?",
                (clean_cat, tx_id),
            )
        if save_merchant_rule and tx.merchant.strip():
            self.add_merchant_rule(tx.merchant.strip(), clean_cat)
        return self.get_transaction(tx_id)

    def delete_transaction(self, tx_id: int) -> bool:
        """Delete a transaction by ID."""
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))
            return cursor.rowcount > 0

    def get_transaction(self, tx_id: int) -> Transaction | None:
        """Fetch a single transaction by ID."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
            return self._row_to_transaction(row) if row else None

    def list_transactions(self, filters: TransactionFilter | None = None) -> list[Transaction]:
        """List transactions ordered newest first, optionally filtered."""
        clauses: list[str] = []
        params: list[object] = []

        if filters:
            if filters.start_date:
                clauses.append("tx_date >= ?")
                params.append(filters.start_date)
            if filters.end_date:
                clauses.append("tx_date <= ?")
                params.append(filters.end_date)
            if filters.category and filters.category != "All":
                clauses.append("category = ?")
                params.append(filters.category)
            if filters.payment_mode and filters.payment_mode != "All":
                clauses.append("payment_mode = ?")
                params.append(filters.payment_mode)
            if filters.search_text:
                pattern = f"%{filters.search_text.strip()}%"
                clauses.append("(merchant LIKE ? OR notes LIKE ? OR category LIKE ? OR tags_json LIKE ?)")
                params.extend([pattern, pattern, pattern, pattern])
            if filters.tag and filters.tag != "All":
                clauses.append("tags_json LIKE ?")
                params.append(f'%"{filters.tag}"%')

        sql = "SELECT * FROM transactions"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY tx_date DESC, id DESC"

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [self._row_to_transaction(row) for row in rows]

    def find_duplicate_transactions(
        self,
        amount: float,
        tx_date: str,
        merchant: str,
        raw_source_text: str = "",
    ) -> list[Transaction]:
        """Return existing transactions matching the same amount, date, merchant, or raw SMS text."""
        fingerprint = compute_tx_fingerprint(amount, tx_date, merchant)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM transactions WHERE fingerprint = ? ORDER BY id DESC",
                (fingerprint,),
            ).fetchall()
            if rows:
                return [self._row_to_transaction(row) for row in rows]

            safe_raw = sanitize_text(raw_source_text, max_len=1500) if raw_source_text else ""
            if safe_raw:
                raw_rows = conn.execute(
                    """
                    SELECT * FROM transactions
                    WHERE ABS(amount - ?) < 0.01 AND tx_date = ? AND raw_source_text = ?
                    ORDER BY id DESC
                    """,
                    (float(amount), tx_date.strip(), safe_raw),
                ).fetchall()
                if raw_rows:
                    return [self._row_to_transaction(row) for row in raw_rows]

            # Secondary fuzzy check: exact amount and date, where merchant substrings overlap
            norm_m = " ".join((merchant or "").strip().lower().split())
            if not norm_m:
                return []
            candidates = conn.execute(
                "SELECT * FROM transactions WHERE ABS(amount - ?) < 0.01 AND tx_date = ?",
                (float(amount), tx_date.strip()),
            ).fetchall()
            matches: list[Transaction] = []
            for row in candidates:
                existing_m = " ".join((row["merchant"] or "").strip().lower().split())
                if existing_m and (norm_m in existing_m or existing_m in norm_m):
                    matches.append(self._row_to_transaction(row))
            return matches

    # ------------------------------------------------------------------
    # Categories, Tags & Custom Merchant Rules
    # ------------------------------------------------------------------
    def list_categories(self) -> list[Category]:
        """Return all categories ordered with defaults first, then custom alphabetically."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM categories ORDER BY is_default DESC, id ASC"
            ).fetchall()
            return [
                Category(
                    id=row["id"],
                    name=row["name"],
                    icon=row["icon"],
                    color_hex=row["color_hex"],
                    is_default=bool(row["is_default"]),
                )
                for row in rows
            ]

    def add_category(
        self,
        name: str,
        icon: str = "tag",
        color_hex: str = "#546E7A",
    ) -> Category:
        """Create a new custom category."""
        clean = name.strip()
        if not clean:
            raise ValueError("Category name cannot be empty.")
        with self._connect() as conn:
            cursor = conn.execute(
                "INSERT INTO categories (name, icon, color_hex, is_default) VALUES (?, ?, ?, 0)",
                (clean, icon, color_hex),
            )
            return Category(
                id=int(cursor.lastrowid),
                name=clean,
                icon=icon,
                color_hex=color_hex,
                is_default=False,
            )

    def delete_category(self, name: str) -> bool:
        """Delete a non-default custom category."""
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM categories WHERE name = ? AND is_default = 0",
                (name.strip(),),
            )
            return cursor.rowcount > 0

    def list_tags(self) -> list[str]:
        """Return all saved tags alphabetically."""
        with self._connect() as conn:
            rows = conn.execute("SELECT name FROM tags ORDER BY LOWER(name) ASC").fetchall()
            return [row["name"] for row in rows]

    def add_tag(self, name: str) -> str:
        """Add a tag if not already present."""
        clean = name.strip()
        if not clean:
            raise ValueError("Tag cannot be empty.")
        with self._connect() as conn:
            conn.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (clean,))
        return clean

    def delete_tag(self, name: str) -> bool:
        """Delete a tag by name."""
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM tags WHERE name = ?", (name.strip(),))
            return cursor.rowcount > 0

    def list_merchant_rules(self) -> dict[str, str]:
        """Return custom keyword -> category mappings."""
        with self._connect() as conn:
            rows = conn.execute("SELECT keyword, category_name FROM merchant_rules").fetchall()
            return {row["keyword"].lower(): row["category_name"] for row in rows}

    def add_merchant_rule(self, keyword: str, category_name: str) -> None:
        """Add or update a custom merchant keyword -> category rule."""
        clean_kw = keyword.strip().lower()
        if not clean_kw:
            raise ValueError("Merchant keyword cannot be empty.")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO merchant_rules (keyword, category_name)
                VALUES (?, ?)
                ON CONFLICT(keyword) DO UPDATE SET category_name = excluded.category_name
                """,
                (clean_kw, category_name.strip()),
            )

    def delete_merchant_rule(self, keyword: str) -> bool:
        """Delete a custom merchant rule."""
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM merchant_rules WHERE keyword = ?",
                (keyword.strip().lower(),),
            )
            return cursor.rowcount > 0

    # ------------------------------------------------------------------
    # Budgets
    # ------------------------------------------------------------------
    def set_budget(
        self,
        category_name: str,
        limit_amount: float,
        month: str | None = None,
        update_default_template: bool = True,
    ) -> Budget:
        """Set monthly limit for a category or TOTAL_BUDGET_KEY."""
        target_month = month or current_month_iso()
        amount = round(float(limit_amount), 2)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO budgets (month, category_name, limit_amount)
                VALUES (?, ?, ?)
                ON CONFLICT(month, category_name)
                DO UPDATE SET limit_amount = excluded.limit_amount
                """,
                (target_month, category_name, amount),
            )
            if update_default_template and target_month != DEFAULT_TEMPLATE_MONTH:
                conn.execute(
                    """
                    INSERT INTO budgets (month, category_name, limit_amount)
                    VALUES (?, ?, ?)
                    ON CONFLICT(month, category_name)
                    DO UPDATE SET limit_amount = excluded.limit_amount
                    """,
                    (DEFAULT_TEMPLATE_MONTH, category_name, amount),
                )
            row = conn.execute(
                "SELECT * FROM budgets WHERE month = ? AND category_name = ?",
                (target_month, category_name),
            ).fetchone()
            return Budget(
                id=row["id"],
                month=row["month"],
                category_name=row["category_name"],
                limit_amount=float(row["limit_amount"]),
            )

    def get_budget(self, category_name: str, month: str | None = None) -> float:
        """Get monthly budget limit for category_name (falling back to default template)."""
        target_month = month or current_month_iso()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT limit_amount FROM budgets WHERE month = ? AND category_name = ?",
                (target_month, category_name),
            ).fetchone()
            if row is not None:
                return float(row["limit_amount"])
            fallback = conn.execute(
                "SELECT limit_amount FROM budgets WHERE month = ? AND category_name = ?",
                (DEFAULT_TEMPLATE_MONTH, category_name),
            ).fetchone()
            return float(fallback["limit_amount"]) if fallback is not None else 0.0

    def list_budgets(self, month: str | None = None) -> dict[str, float]:
        """Return effective budget limits for the given month merged with default template."""
        target_month = month or current_month_iso()
        with self._connect() as conn:
            defaults = conn.execute(
                "SELECT category_name, limit_amount FROM budgets WHERE month = ?",
                (DEFAULT_TEMPLATE_MONTH,),
            ).fetchall()
            merged: dict[str, float] = {
                row["category_name"]: float(row["limit_amount"]) for row in defaults
            }
            specific = conn.execute(
                "SELECT category_name, limit_amount FROM budgets WHERE month = ?",
                (target_month,),
            ).fetchall()
            for row in specific:
                merged[row["category_name"]] = float(row["limit_amount"])
            return merged

    # ------------------------------------------------------------------
    # App Settings (with encrypted secret storage)
    # ------------------------------------------------------------------
    def get_setting(self, key: str, default: str = "") -> str:
        """Retrieve a persistent setting value, decrypting sensitive keys."""
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            if not row:
                return default
            raw_val = row["value"]
        if key in SENSITIVE_SETTING_KEYS:
            return decrypt_secret(raw_val, self.db_path.parent) or default
        return raw_val

    def set_setting(self, key: str, value: str) -> None:
        """Persist an application setting, encrypting sensitive keys at rest."""
        stored = value
        if key in SENSITIVE_SETTING_KEYS:
            stored = encrypt_secret(value, self.db_path.parent) if value else ""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value)
                VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, stored),
            )

    # ------------------------------------------------------------------
    # Backup & Restore (API keys stripped from backups; restore integrity-checked)
    # ------------------------------------------------------------------
    def backup_database(self, dest_path: str | Path) -> Path:
        """Create an atomic SQLite backup copy without sensitive API keys."""
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        src_conn = sqlite3.connect(str(self.db_path))
        dst_conn = sqlite3.connect(str(dest))
        try:
            src_conn.backup(dst_conn)
            for secret_key in SENSITIVE_SETTING_KEYS:
                dst_conn.execute("DELETE FROM settings WHERE key = ?", (secret_key,))
            dst_conn.commit()
        finally:
            dst_conn.close()
            src_conn.close()
        safe_chmod(dest, 0o600)
        return dest

    def restore_database(self, src_path: str | Path) -> None:
        """Validate a SQLite backup file (schema, integrity, no triggers/views) and restore."""
        src = validate_upload_file(Path(src_path), max_bytes=MAX_BACKUP_DB_BYTES)

        check_conn = sqlite3.connect(str(src))
        try:
            integrity = check_conn.execute("PRAGMA integrity_check;").fetchone()
            if not integrity or str(integrity[0]).lower() != "ok":
                raise ValueError("SQLite backup failed integrity check.")

            unsafe_objects = check_conn.execute(
                "SELECT type, name FROM sqlite_master WHERE type IN ('trigger', 'view')"
            ).fetchall()
            if unsafe_objects:
                raise ValueError("Rejected backup containing disallowed triggers or views.")

            tables = {
                row[0]
                for row in check_conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            required = {"transactions", "budgets", "categories", "settings"}
            if not required.issubset(tables):
                missing = sorted(required - tables)
                raise ValueError(f"Invalid expense database backup; missing tables: {missing}")
        finally:
            check_conn.close()

        # Preserve current encrypted API key and rollback snapshot on failure
        saved_api_key = self.get_setting("gemini_api_key", "")
        tmp_restore = self.db_path.with_suffix(".restore_tmp")
        rollback_copy = self.db_path.with_suffix(".rollback_tmp")
        shutil.copy2(self.db_path, rollback_copy)
        try:
            shutil.copy2(src, tmp_restore)
            os.replace(tmp_restore, self.db_path)
            safe_chmod(self.db_path, 0o600)
            self.initialize()
            if saved_api_key and not self.get_setting("gemini_api_key", ""):
                self.set_setting("gemini_api_key", saved_api_key)
        except Exception:
            if rollback_copy.exists():
                os.replace(rollback_copy, self.db_path)
            raise
        finally:
            for extra in (tmp_restore, rollback_copy):
                if extra.exists():
                    extra.unlink(missing_ok=True)
