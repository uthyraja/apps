"""Tab 4: Budget & Settings screen (Budgets, Categories, Tags, Backup/Restore, Gemini API Key)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from kivy.metrics import dp
from kivymd.uix.boxlayout import MDBoxLayout
from kivymd.uix.button import MDFlatButton, MDIconButton, MDRaisedButton
from kivymd.uix.card import MDCard
from kivymd.uix.gridlayout import MDGridLayout
from kivymd.uix.label import MDLabel
from kivymd.uix.menu import MDDropdownMenu
from kivymd.uix.scrollview import MDScrollView
from kivymd.uix.textfield import MDTextField

from core.database import DatabaseRepository
from core.models import TOTAL_BUDGET_KEY, current_month_iso
from core.platform_bridge import get_exports_dir
from services.seeder import seed_sample_data
from ui.widgets import COLOR_CARD_BG, show_file_chooser_dialog, show_info_dialog


class SettingsTab(MDBoxLayout):
    """Manage budgets, custom categories, merchant rules, tags, DB backups, and Gemini API key."""

    def __init__(
        self,
        db: DatabaseRepository,
        on_settings_changed=None,
        defer_load: bool = True,
        **kwargs,
    ) -> None:
        super().__init__(orientation="vertical", padding=dp(12), spacing=dp(8), **kwargs)
        self.db = db
        self.on_settings_changed = on_settings_changed
        self._budget_inputs: dict[str, MDTextField] = {}
        self._rule_cat_menu: MDDropdownMenu | None = None
        self._rule_target_category = "Food"
        self._dirty = True

        self.scroll = MDScrollView()
        self.container = MDBoxLayout(
            orientation="vertical",
            spacing=dp(12),
            padding=(0, 0, 0, dp(24)),
            size_hint_y=None,
            adaptive_height=True,
        )
        self.scroll.add_widget(self.container)
        self.add_widget(self.scroll)

        if not defer_load:
            self.refresh()

    def mark_dirty(self) -> None:
        self._dirty = True

    def refresh_if_needed(self) -> None:
        if self._dirty:
            self.refresh()

    def refresh(self) -> None:
        self._dirty = False
        self.container.clear_widgets()
        self._budget_inputs.clear()

        self._build_gemini_card()
        self._build_budgets_card()
        self._build_categories_and_tags_card()
        self._build_merchant_rules_card()
        self._build_backup_and_seed_card()

    def _build_gemini_card(self) -> None:
        card = self._make_card("Gemini AI & OCR Configuration")
        current_key = self.db.get_setting("gemini_api_key", "")
        self.api_key_field = MDTextField(
            hint_text="Google Gemini API Key (gemini-2.5-flash)",
            text=current_key,
            password=True,
            mode="rectangle",
        )
        card.add_widget(self.api_key_field)

        status_text = (
            "Status: Gemini API Key configured (Vision OCR + AI SMS fallback active)."
            if current_key
            else "Status: Offline Mode (Regex SMS & Tesseract/pypdf fallback active)."
        )
        card.add_widget(
            MDLabel(text=status_text, font_style="Caption", theme_text_color="Secondary", adaptive_height=True)
        )

        btn_row = MDGridLayout(cols=2, spacing=dp(8), size_hint_y=None, height=dp(42))
        btn_row.add_widget(MDRaisedButton(text="Save API Key", on_release=lambda *_: self._save_api_key()))
        btn_row.add_widget(MDFlatButton(text="Clear Key", on_release=lambda *_: self._clear_api_key()))
        card.add_widget(btn_row)
        self.container.add_widget(card)

    def _build_budgets_card(self) -> None:
        month = current_month_iso()
        card = self._make_card(f"Monthly Budgets ({month}) - INR ₹")
        budgets = self.db.list_budgets(month)

        overall_field = MDTextField(
            hint_text="Overall Monthly Budget (INR)",
            text=f"{budgets.get(TOTAL_BUDGET_KEY, 50000.0):.0f}",
            input_filter="float",
            mode="rectangle",
        )
        self._budget_inputs[TOTAL_BUDGET_KEY] = overall_field
        card.add_widget(overall_field)

        for cat in self.db.list_categories():
            field = MDTextField(
                hint_text=f"{cat.name} Limit (INR)",
                text=f"{budgets.get(cat.name, 0.0):.0f}",
                input_filter="float",
                mode="rectangle",
            )
            self._budget_inputs[cat.name] = field
            card.add_widget(field)

        card.add_widget(
            MDRaisedButton(
                text="Save All Budgets",
                on_release=lambda *_: self._save_budgets(),
            )
        )
        self.container.add_widget(card)

    def _build_categories_and_tags_card(self) -> None:
        card = self._make_card("Custom Categories & Tags")

        add_cat_row = MDBoxLayout(orientation="horizontal", spacing=dp(8), size_hint_y=None, height=dp(56))
        self.new_cat_field = MDTextField(hint_text="New Custom Category", mode="rectangle")
        add_cat_row.add_widget(self.new_cat_field)
        add_cat_row.add_widget(
            MDRaisedButton(
                text="Add",
                size_hint_x=None,
                width=dp(84),
                on_release=lambda *_: self._add_category(),
            )
        )
        card.add_widget(add_cat_row)

        custom_cats = [c for c in self.db.list_categories() if not c.is_default]
        if custom_cats:
            for c in custom_cats:
                row = MDBoxLayout(orientation="horizontal", size_hint_y=None, height=dp(36))
                row.add_widget(MDLabel(text=f"Custom Category: {c.name}", font_style="Body2"))
                row.add_widget(
                    MDIconButton(
                        icon="delete-outline",
                        on_release=lambda _x, name=c.name: self._delete_category(name),
                    )
                )
                card.add_widget(row)

        add_tag_row = MDBoxLayout(orientation="horizontal", spacing=dp(8), size_hint_y=None, height=dp(56))
        self.new_tag_field = MDTextField(hint_text="New Tag (e.g., reimbursable)", mode="rectangle")
        add_tag_row.add_widget(self.new_tag_field)
        add_tag_row.add_widget(
            MDRaisedButton(
                text="Add",
                size_hint_x=None,
                width=dp(84),
                on_release=lambda *_: self._add_tag(),
            )
        )
        card.add_widget(add_tag_row)

        tags = self.db.list_tags()
        if tags:
            card.add_widget(
                MDLabel(
                    text="Saved Tags: " + ", ".join(f"#{t}" for t in tags),
                    font_style="Caption",
                    theme_text_color="Secondary",
                    adaptive_height=True,
                )
            )
        self.container.add_widget(card)

    def _build_merchant_rules_card(self) -> None:
        card = self._make_card("Smart Auto-Categorization Rules")
        card.add_widget(
            MDLabel(
                text="Map custom merchant keywords (e.g. 'zepto' -> Groceries). Built-in Indian brand rules are always active.",
                font_style="Caption",
                theme_text_color="Secondary",
                adaptive_height=True,
            )
        )

        self.rule_kw_field = MDTextField(hint_text="Merchant Keyword (lowercase)", mode="rectangle")
        card.add_widget(self.rule_kw_field)

        row = MDGridLayout(cols=2, spacing=dp(8), size_hint_y=None, height=dp(44))
        self.rule_cat_btn = MDFlatButton(
            text=f"Category: {self._rule_target_category}",
            on_release=lambda *_: self._open_rule_cat_menu(),
        )
        row.add_widget(self.rule_cat_btn)
        row.add_widget(MDRaisedButton(text="Save Rule", on_release=lambda *_: self._save_rule()))
        card.add_widget(row)

        rules = self.db.list_merchant_rules()
        for kw, cat in sorted(rules.items()):
            r_row = MDBoxLayout(orientation="horizontal", size_hint_y=None, height=dp(34))
            r_row.add_widget(MDLabel(text=f"'{kw}' -> {cat}", font_style="Body2"))
            r_row.add_widget(
                MDIconButton(
                    icon="delete-outline",
                    on_release=lambda _x, k=kw: self._delete_rule(k),
                )
            )
            card.add_widget(r_row)

        self.container.add_widget(card)

    def _build_backup_and_seed_card(self) -> None:
        card = self._make_card("Database Backup, Restore & Sample Data")
        card.add_widget(
            MDLabel(
                text=f"Active SQLite DB: {self.db.db_path}",
                font_style="Caption",
                theme_text_color="Secondary",
                adaptive_height=True,
            )
        )

        btn_grid = MDGridLayout(cols=2, spacing=dp(8), size_hint_y=None, height=dp(94))
        btn_grid.add_widget(MDRaisedButton(text="Backup SQLite DB", on_release=lambda *_: self._backup_db()))
        btn_grid.add_widget(MDFlatButton(text="Restore SQLite DB", on_release=lambda *_: self._choose_restore_file()))
        btn_grid.add_widget(MDRaisedButton(text="Seed Sample Data", on_release=lambda *_: self._seed_data()))
        card.add_widget(btn_grid)
        self.container.add_widget(card)

    @staticmethod
    def _make_card(title: str) -> MDCard:
        card = MDCard(
            orientation="vertical",
            padding=dp(12),
            spacing=dp(8),
            radius=[dp(10)],
            md_bg_color=COLOR_CARD_BG,
            elevation=1,
            size_hint_y=None,
            adaptive_height=True,
        )
        card.add_widget(MDLabel(text=title, font_style="Subtitle1", bold=True, adaptive_height=True))
        return card

    # ------------------------------------------------------------------
    # Handlers
    # ------------------------------------------------------------------
    def _notify_parent(self) -> None:
        if self.on_settings_changed:
            self.on_settings_changed()

    def _save_api_key(self) -> None:
        key = self.api_key_field.text.strip()
        self.db.set_setting("gemini_api_key", key)
        self.refresh()
        self._notify_parent()
        show_info_dialog("Saved", "Gemini API key updated.")

    def _clear_api_key(self) -> None:
        self.db.set_setting("gemini_api_key", "")
        self.refresh()
        self._notify_parent()
        show_info_dialog("Cleared", "Gemini API key removed; offline fallbacks remain active.")

    def _save_budgets(self) -> None:
        month = current_month_iso()
        try:
            for key, field in self._budget_inputs.items():
                val = float((field.text or "0").strip() or 0.0)
                if val < 0:
                    raise ValueError(f"Budget for {key} cannot be negative.")
                self.db.set_budget(key, val, month=month, update_default_template=True)
        except ValueError as exc:
            show_info_dialog("Invalid Budget", str(exc))
            return

        self._notify_parent()
        show_info_dialog("Budgets Saved", f"Updated monthly budgets for {month}.")

    def _add_category(self) -> None:
        name = self.new_cat_field.text.strip()
        if not name:
            return
        try:
            self.db.add_category(name)
            self.refresh()
            self._notify_parent()
        except Exception as exc:
            show_info_dialog("Category Error", str(exc))

    def _delete_category(self, name: str) -> None:
        self.db.delete_category(name)
        self.refresh()
        self._notify_parent()

    def _add_tag(self) -> None:
        name = self.new_tag_field.text.strip()
        if not name:
            return
        self.db.add_tag(name)
        self.refresh()

    def _open_rule_cat_menu(self) -> None:
        cats = [c.name for c in self.db.list_categories()]
        items = [
            {
                "text": c,
                "viewclass": "OneLineListItem",
                "on_release": lambda x=c: self._select_rule_cat(x),
            }
            for c in cats
        ]
        self._rule_cat_menu = MDDropdownMenu(caller=self.rule_cat_btn, items=items, width_mult=4)
        self._rule_cat_menu.open()

    def _select_rule_cat(self, cat: str) -> None:
        self._rule_target_category = cat
        self.rule_cat_btn.text = f"Category: {cat}"
        if self._rule_cat_menu:
            self._rule_cat_menu.dismiss()

    def _save_rule(self) -> None:
        kw = self.rule_kw_field.text.strip()
        if not kw:
            return
        self.db.add_merchant_rule(kw, self._rule_target_category)
        self.refresh()

    def _delete_rule(self, kw: str) -> None:
        self.db.delete_merchant_rule(kw)
        self.refresh()

    def _backup_db(self) -> None:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = get_exports_dir() / f"expenses_backup_{stamp}.db"
        self.db.backup_database(dest)
        show_info_dialog("Backup Created", f"SQLite backup saved to:\n{dest}")

    def _choose_restore_file(self) -> None:
        show_file_chooser_dialog(
            title="Select SQLite Backup (.db)",
            filters=["*.db", "*.sqlite", "*.sqlite3"],
            on_select=self._restore_db,
            start_path=get_exports_dir(),
        )

    def _restore_db(self, path: Path) -> None:
        try:
            self.db.restore_database(path)
            self.refresh()
            self._notify_parent()
            show_info_dialog("Restore Complete", f"Restored database from:\n{path}")
        except Exception as exc:
            show_info_dialog("Restore Failed", str(exc))

    def _seed_data(self) -> None:
        added = seed_sample_data(self.db)
        self.refresh()
        self._notify_parent()
        show_info_dialog(
            "Sample Data Seeded",
            f"Inserted {added} sample transaction(s) from Indian bank SMS & receipts.",
        )
