"""Reusable KivyMD widgets, color themes, dialogs, and file chooser helpers."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from kivy.clock import Clock
from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.filechooser import FileChooserListView
from kivymd.uix.boxlayout import MDBoxLayout
from kivymd.uix.button import MDFlatButton, MDRaisedButton
from kivymd.uix.card import MDCard
from kivymd.uix.dialog import MDDialog
from kivymd.uix.gridlayout import MDGridLayout
from kivymd.uix.label import MDLabel
from kivymd.uix.progressbar import MDProgressBar
from kivymd.uix.scrollview import MDScrollView
from kivymd.uix.selectioncontrol import MDCheckbox

from core.models import BudgetStatus, Transaction
from services.analytics import format_inr


COLOR_GREEN = (0.18, 0.65, 0.28, 1)
COLOR_YELLOW = (0.95, 0.62, 0.05, 1)
COLOR_RED = (0.85, 0.18, 0.18, 1)
COLOR_PRIMARY = (0.12, 0.53, 0.90, 1)
COLOR_CARD_BG = (0.98, 0.98, 0.99, 1)
COLOR_ALERT_WARN_BG = (1.0, 0.95, 0.82, 1)
COLOR_ALERT_CRIT_BG = (1.0, 0.89, 0.89, 1)


def status_rgba(status_color: str) -> tuple[float, float, float, float]:
    if status_color == "red":
        return COLOR_RED
    if status_color == "yellow":
        return COLOR_YELLOW
    return COLOR_GREEN


def show_info_dialog(title: str, text: str) -> MDDialog:
    """Display a modal information dialog."""
    dialog: MDDialog | None = None

    def _close(*_args) -> None:
        if dialog:
            dialog.dismiss()

    dialog = MDDialog(
        title=title,
        text=text,
        buttons=[MDRaisedButton(text="OK", on_release=_close)],
    )
    dialog.open()
    return dialog


def show_confirm_dialog(
    title: str,
    text: str,
    on_confirm: Callable[[], None],
    confirm_text: str = "Confirm",
    cancel_text: str = "Cancel",
) -> MDDialog:
    """Display a modal confirmation dialog."""
    dialog: MDDialog | None = None

    def _cancel(*_args) -> None:
        if dialog:
            dialog.dismiss()

    def _confirm(*_args) -> None:
        if dialog:
            dialog.dismiss()
        on_confirm()

    dialog = MDDialog(
        title=title,
        text=text,
        buttons=[
            MDFlatButton(text=cancel_text, on_release=_cancel),
            MDRaisedButton(text=confirm_text, on_release=_confirm),
        ],
    )
    dialog.open()
    return dialog


def show_file_chooser_dialog(
    title: str,
    filters: list[str],
    on_select: Callable[[Path], None],
    start_path: str | Path | None = None,
) -> MDDialog:
    """Display a cross-platform Kivy FileChooser dialog."""
    root = BoxLayout(orientation="vertical", size_hint_y=None, height=dp(360), spacing=dp(8))
    chooser = FileChooserListView(
        path=str(start_path or Path.home()),
        filters=filters,
        dirselect=False,
    )
    root.add_widget(chooser)
    dialog: MDDialog | None = None

    def _cancel(*_args) -> None:
        if dialog:
            dialog.dismiss()

    def _choose(*_args) -> None:
        if chooser.selection:
            selected = Path(chooser.selection[0])
            if dialog:
                dialog.dismiss()
            on_select(selected)

    dialog = MDDialog(
        title=title,
        type="custom",
        content_cls=root,
        buttons=[
            MDFlatButton(text="Cancel", on_release=_cancel),
            MDRaisedButton(text="Select", on_release=_choose),
        ],
    )
    dialog.open()
    return dialog


def show_category_picker_dialog(
    db,
    tx: Transaction,
    on_updated: Callable[[Transaction], None] | None = None,
) -> MDDialog:
    """Display a modal category picker for an existing transaction."""
    dialog: MDDialog | None = None
    has_merchant = bool(tx.merchant and len(tx.merchant.strip()) >= 2)
    generic_merchants = {"upi", "bank", "card", "atm", "cash", "others"}
    default_remember = bool(
        tx.merchant
        and len(tx.merchant.strip()) >= 3
        and tx.merchant.strip().lower() not in generic_merchants
    )

    content_height = dp(310 if has_merchant else 270)
    root = MDBoxLayout(
        orientation="vertical",
        spacing=dp(8),
        size_hint_y=None,
        height=content_height,
    )
    desc = tx.merchant or tx.category
    root.add_widget(
        MDLabel(
            text=f"{desc} • {format_inr(tx.amount)} • {tx.tx_date}",
            font_style="Subtitle2",
            bold=True,
            size_hint_y=None,
            height=dp(26),
        )
    )

    remember_chk: MDCheckbox | None = None
    if has_merchant:
        rem_row = MDBoxLayout(
            orientation="horizontal",
            spacing=dp(6),
            size_hint_y=None,
            height=dp(34),
        )
        remember_chk = MDCheckbox(
            active=default_remember,
            size_hint=(None, None),
            size=(dp(32), dp(32)),
        )
        rem_row.add_widget(remember_chk)
        rem_row.add_widget(
            MDLabel(
                text=f"Remember for '{tx.merchant.strip()[:24]}'",
                font_style="Caption",
                theme_text_color="Secondary",
            )
        )
        root.add_widget(rem_row)

    scroll = MDScrollView()
    grid = MDGridLayout(
        cols=2,
        spacing=dp(8),
        padding=(dp(2), dp(4)),
        size_hint_y=None,
        adaptive_height=True,
    )

    def _pick(cat_name: str) -> None:
        if dialog:
            dialog.dismiss()
        if tx.id is None:
            return
        save_rule = bool(remember_chk and remember_chk.active)
        updated = db.update_transaction_category(
            tx.id,
            cat_name,
            save_merchant_rule=save_rule,
        )
        if updated and on_updated:
            on_updated(updated)

    for cat in db.list_categories():
        if cat.name == tx.category:
            btn = MDRaisedButton(
                text=cat.name,
                md_bg_color=COLOR_PRIMARY,
                size_hint_x=1,
                on_release=lambda _x, cname=cat.name: _pick(cname),
            )
        else:
            btn = MDFlatButton(
                text=cat.name,
                size_hint_x=1,
                on_release=lambda _x, cname=cat.name: _pick(cname),
            )
        grid.add_widget(btn)

    scroll.add_widget(grid)
    root.add_widget(scroll)

    def _cancel(*_args) -> None:
        if dialog:
            dialog.dismiss()

    dialog = MDDialog(
        title="Modify Category",
        type="custom",
        content_cls=root,
        buttons=[MDFlatButton(text="Cancel", on_release=_cancel)],
    )
    dialog.open()
    return dialog


def show_transaction_list_dialog(
    db,
    title: str,
    transactions: list[Transaction],
    empty_message: str = "No expenses found for this selection.",
    on_data_changed: Callable[[], None] | None = None,
    reload_transactions: Callable[[], list[Transaction]] | None = None,
    footer_action: tuple[str, Callable[[], None]] | None = None,
) -> MDDialog:
    """Display a scrollable list of expenses where each transaction's category is editable."""
    dialog: MDDialog | None = None
    current_txs = list(transactions)

    root = MDBoxLayout(
        orientation="vertical",
        spacing=dp(8),
        size_hint_y=None,
        height=dp(380),
    )
    summary_label = MDLabel(
        text="",
        font_style="Subtitle2",
        bold=True,
        size_hint_y=None,
        height=dp(24),
    )
    root.add_widget(summary_label)

    scroll = MDScrollView()
    list_box = MDBoxLayout(
        orientation="vertical",
        spacing=dp(6),
        padding=(0, dp(4)),
        size_hint_y=None,
        adaptive_height=True,
    )
    scroll.add_widget(list_box)
    root.add_widget(scroll)

    def _handle_updated(updated_tx: Transaction) -> None:
        nonlocal current_txs
        if reload_transactions:
            current_txs = list(reload_transactions())
        else:
            current_txs = [
                updated_tx if t.id == updated_tx.id else t
                for t in current_txs
            ]
        _render_rows(reset_limit=False)
        if on_data_changed:
            on_data_changed()

    page_size = 25
    visible_limit = page_size

    def _build_row(tx: Transaction) -> MDCard:
        row_card = MDCard(
            orientation="horizontal",
            padding=dp(8),
            spacing=dp(6),
            radius=[dp(8)],
            md_bg_color=COLOR_CARD_BG,
            elevation=1,
            size_hint_y=None,
            adaptive_height=True,
        )
        info = MDBoxLayout(
            orientation="vertical",
            spacing=dp(2),
            size_hint_y=None,
            adaptive_height=True,
        )
        info.add_widget(
            MDLabel(
                text=tx.merchant or tx.category,
                font_style="Subtitle2",
                bold=True,
                adaptive_height=True,
            )
        )
        acct = f" (**{tx.account_last4})" if tx.account_last4 else ""
        info.add_widget(
            MDLabel(
                text=f"{tx.tx_date} • {tx.payment_mode}{acct} • {format_inr(tx.amount)}",
                font_style="Caption",
                theme_text_color="Secondary",
                adaptive_height=True,
            )
        )
        row_card.add_widget(info)

        cat_btn = MDRaisedButton(
            text=tx.category,
            md_bg_color=COLOR_PRIMARY,
            size_hint=(None, None),
            height=dp(32),
            on_release=lambda _x, target_tx=tx: show_category_picker_dialog(
                db,
                target_tx,
                on_updated=_handle_updated,
            ),
        )
        row_card.add_widget(cat_btn)
        return row_card

    def _load_more(*_args) -> None:
        nonlocal visible_limit
        visible_limit += page_size
        _render_rows(reset_limit=False)

    def _render_rows(reset_limit: bool = True) -> None:
        nonlocal visible_limit
        if reset_limit:
            visible_limit = page_size
        list_box.clear_widgets()
        total = sum(t.amount for t in current_txs)
        shown = min(len(current_txs), visible_limit)
        if len(current_txs) > page_size:
            summary_label.text = (
                f"Showing {shown} of {len(current_txs)} | Total: {format_inr(total)}"
            )
        else:
            summary_label.text = f"{len(current_txs)} expense(s) | Total: {format_inr(total)}"

        if not current_txs:
            list_box.add_widget(
                MDLabel(
                    text=empty_message,
                    theme_text_color="Secondary",
                    halign="center",
                    adaptive_height=True,
                )
            )
            return

        for tx in current_txs[:visible_limit]:
            list_box.add_widget(_build_row(tx))

        remaining = len(current_txs) - visible_limit
        if remaining > 0:
            list_box.add_widget(
                MDFlatButton(
                    text=f"Load More ({remaining} remaining)",
                    on_release=_load_more,
                )
            )

    _render_rows()

    def _close(*_args) -> None:
        if dialog:
            dialog.dismiss()

    buttons: list[MDFlatButton | MDRaisedButton] = [
        MDFlatButton(text="Close", on_release=_close),
    ]
    if footer_action is not None:
        action_label, action_cb = footer_action

        def _on_footer(*_args) -> None:
            if dialog:
                dialog.dismiss()
            action_cb()

        buttons.append(MDRaisedButton(text=action_label, on_release=_on_footer))

    dialog = MDDialog(
        title=title,
        type="custom",
        content_cls=root,
        buttons=buttons,
    )
    dialog.open()
    return dialog


def show_sms_sync_result_dialog(
    db,
    title: str,
    summary_text: str,
    added_txs: list[Transaction],
    on_data_changed: Callable[[], None] | None = None,
) -> MDDialog:
    """Display SMS sync summary and let user modify categories for newly synced expenses."""
    if not added_txs:
        return show_info_dialog(title, summary_text)

    dialog: MDDialog | None = None
    synced_ids = [t.id for t in added_txs if t.id is not None]

    def _close(*_args) -> None:
        if dialog:
            dialog.dismiss()

    def _review_categories(*_args) -> None:
        if dialog:
            dialog.dismiss()
        show_transaction_list_dialog(
            db,
            title=f"Modify Synced Categories ({len(added_txs)} New)",
            transactions=added_txs,
            on_data_changed=on_data_changed,
            reload_transactions=lambda: [
                t for tid in synced_ids if (t := db.get_transaction(tid)) is not None
            ],
        )

    dialog = MDDialog(
        title=title,
        text=summary_text + "\n\nTap 'Modify Categories' to adjust any category now.",
        buttons=[
            MDFlatButton(text="OK", on_release=_close),
            MDRaisedButton(text="Modify Categories", on_release=_review_categories),
        ],
    )
    dialog.open()
    return dialog


def trigger_android_sms_sync(
    db,
    on_synced: Callable[[str], None] | None = None,
    months_back: int | None = None,
    on_data_changed: Callable[[], None] | None = None,
) -> None:
    """Sync bank/UPI SMS on Android (2 months on first sync, then 1 month) with permission prompt."""
    from core.platform_bridge import (
        has_android_permission,
        is_android,
        request_android_permissions,
    )
    from services.sms_parser import resolve_sms_sync_months, sync_android_sms_for_months

    if not is_android():
        show_info_dialog(
            "Desktop Mode",
            "Direct Android SMS inbox sync (`android.provider.Telephony.Sms`) runs on Android APK builds. "
            "On Desktop, use Add -> SMS Parse to paste SMS alerts or import a CSV/TXT file.",
        )
        return

    def _run_sync() -> None:
        try:
            effective_months = (
                months_back if months_back is not None else resolve_sms_sync_months(db)
            )
            added_txs: list[Transaction] = []
            scanned, added, skipped = sync_android_sms_for_months(
                db,
                months_back=effective_months,
                limit=300,
                added_txs=added_txs,
            )
            window_label = (
                "first sync: last 2 months"
                if effective_months >= 2
                else "current 1 month"
            )
            msg = (
                f"Scanned {scanned} transaction SMS ({window_label}):\n"
                f"• Added: {added} new expense(s)\n"
                f"• Skipped duplicates: {skipped}"
            )
            if on_synced:
                on_synced(msg)
            if on_data_changed:
                on_data_changed()
            show_sms_sync_result_dialog(
                db,
                title=f"{effective_months}-Month SMS Sync Complete",
                summary_text=msg,
                added_txs=added_txs,
                on_data_changed=on_data_changed,
            )
        except Exception as exc:
            show_info_dialog("Android SMS Sync", str(exc))

    if not has_android_permission("android.permission.READ_SMS"):
        def _on_perm(_perms, grants) -> None:
            if grants and all(grants):
                Clock.schedule_once(lambda _dt: _run_sync(), 0.1)
            else:
                Clock.schedule_once(
                    lambda _dt: show_info_dialog(
                        "SMS Permission Needed",
                        "SMS permission was not granted. On sideloaded APKs (Android 13+), open "
                        "Phone Settings -> Apps -> MyExpense -> 3-dots menu -> Allow restricted settings, "
                        "then grant SMS permission.",
                    ),
                    0.1,
                )

        request_android_permissions(["android.permission.READ_SMS"], callback=_on_perm)
        return

    _run_sync()


class AlertBanner(MDCard):
    """Colored in-app budget alert banner."""

    def __init__(self, level: str, message: str, **kwargs) -> None:
        bg = COLOR_ALERT_CRIT_BG if level == "critical" else COLOR_ALERT_WARN_BG
        text_col = COLOR_RED if level == "critical" else (0.55, 0.35, 0.0, 1)
        prefix = "BUDGET EXCEEDED" if level == "critical" else "BUDGET WARNING"
        super().__init__(
            orientation="vertical",
            padding=dp(10),
            radius=[dp(8)],
            md_bg_color=bg,
            size_hint_y=None,
            adaptive_height=True,
            **kwargs,
        )
        self.add_widget(
            MDLabel(
                text=f"{prefix}: {message}",
                theme_text_color="Custom",
                text_color=text_col,
                font_style="Body2",
                bold=True,
                adaptive_height=True,
            )
        )


class BudgetProgressCard(MDCard):
    """Card displaying a category's budget limit, spend, remaining balance, and progress bar."""

    def __init__(
        self,
        status: BudgetStatus,
        on_release: Callable | None = None,
        **kwargs,
    ) -> None:
        if on_release is not None:
            kwargs["on_release"] = on_release
        super().__init__(
            orientation="vertical",
            padding=dp(12),
            spacing=dp(6),
            radius=[dp(10)],
            md_bg_color=COLOR_CARD_BG,
            elevation=1,
            size_hint_y=None,
            adaptive_height=True,
            **kwargs,
        )
        rgba = status_rgba(status.status_color)

        top_row = MDBoxLayout(orientation="horizontal", size_hint_y=None, height=dp(24))
        cat_title = f"{status.category}  ›" if on_release is not None else status.category
        top_row.add_widget(
            MDLabel(
                text=cat_title,
                font_style="Subtitle1",
                bold=True,
                halign="left",
            )
        )
        top_row.add_widget(
            MDLabel(
                text=f"{status.percentage:.1f}%",
                theme_text_color="Custom",
                text_color=rgba,
                font_style="Subtitle2",
                bold=True,
                halign="right",
                size_hint_x=0.35,
            )
        )
        self.add_widget(top_row)

        bar = MDProgressBar(
            value=min(max(status.percentage, 0.0), 100.0),
            color=rgba,
            size_hint_y=None,
            height=dp(8),
        )
        self.add_widget(bar)

        rem_label = (
            f"Remaining: {format_inr(status.remaining_amount)}"
            if status.remaining_amount >= 0
            else f"Over by: {format_inr(abs(status.remaining_amount))}"
        )
        bottom_row = MDBoxLayout(orientation="horizontal", size_hint_y=None, height=dp(20))
        bottom_row.add_widget(
            MDLabel(
                text=f"Spent: {format_inr(status.spent_amount)} / {format_inr(status.limit_amount)}",
                font_style="Caption",
                theme_text_color="Secondary",
            )
        )
        bottom_row.add_widget(
            MDLabel(
                text=rem_label,
                font_style="Caption",
                theme_text_color="Custom",
                text_color=rgba,
                halign="right",
                size_hint_x=0.45,
            )
        )
        self.add_widget(bottom_row)
