"""Personal Expense & Budget Tracker — KivyMD Entry Point (Desktop & Android)."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def _parse_cli_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Offline-First Personal Expense & Budget Tracker")
    parser.add_argument(
        "--seed",
        action="store_true",
        help="Populate realistic Indian bank SMS samples and dummy expenses on startup.",
    )
    parser.add_argument(
        "--seed-only",
        action="store_true",
        help="Seed sample data into SQLite and exit without starting the GUI.",
    )
    parser.add_argument(
        "--db",
        type=str,
        default=None,
        help="Optional custom path to SQLite database file.",
    )
    args, remaining = parser.parse_known_args()
    # Prevent Kivy from choking on custom CLI flags
    sys.argv = [sys.argv[0], *remaining]
    return args


def _bootstrap_services(db_path: str | None, seed: bool) -> tuple:
    from core.database import DatabaseRepository
    from core.platform_bridge import is_android
    from services.analytics import AnalyticsService
    from services.seeder import seed_sample_data

    if not is_android():
        try:
            from dotenv import load_dotenv

            load_dotenv()
        except Exception:
            pass

    db = DatabaseRepository(db_path=db_path)

    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_key and not db.get_setting("gemini_api_key", ""):
        db.set_setting("gemini_api_key", env_key)

    if seed:
        inserted = seed_sample_data(db)
        print(f"[seed] Added {inserted} sample transaction(s) to {db.db_path}")

    analytics = AnalyticsService(db)
    return db, analytics


def run_gui(db, analytics) -> None:
    from core.platform_bridge import get_app_data_dir, is_android

    if not is_android() and "KIVY_HOME" not in os.environ:
        default_kivy_home = Path.home() / ".kivy"
        if not default_kivy_home.exists():
            try:
                default_kivy_home.mkdir(parents=True, exist_ok=True)
            except OSError:
                kivy_dir = get_app_data_dir() / "kivy"
                kivy_dir.mkdir(parents=True, exist_ok=True)
                os.environ["KIVY_HOME"] = str(kivy_dir)

    from kivy.base import ExceptionHandler, ExceptionManager
    from kivy.core.window import Window
    from kivymd.app import MDApp
    from kivymd.uix.bottomnavigation import MDBottomNavigation, MDBottomNavigationItem
    from kivymd.uix.boxlayout import MDBoxLayout
    from kivymd.uix.screen import MDScreen
    from kivymd.uix.toolbar import MDTopAppBar

    from ui.add_expense_tab import AddExpenseTab
    from ui.dashboard_tab import DashboardTab
    from ui.reports_tab import ReportsTab
    from ui.settings_tab import SettingsTab
    from ui.widgets import show_info_dialog

    class _SafeExceptionHandler(ExceptionHandler):
        def handle_exception(self, inst):
            try:
                show_info_dialog(
                    "Unexpected Error",
                    "An action could not be completed safely. Your saved data remains intact.",
                )
            except Exception:
                pass
            return ExceptionManager.PASS

    ExceptionManager.add_handler(_SafeExceptionHandler())

    if not is_android():
        Window.size = (960, 740)
        Window.minimum_width = 400
        Window.minimum_height = 600

    class ExpenseTrackerApp(MDApp):
        def build(self):
            from kivy.clock import Clock

            self.title = "MyExpense (INR)"
            self.theme_cls.theme_style = "Light"
            self.theme_cls.primary_palette = "Blue"
            self.theme_cls.accent_palette = "Teal"

            root_screen = MDScreen()
            layout = MDBoxLayout(orientation="vertical")

            top_bar = MDTopAppBar(
                title="MyExpense",
                elevation=2,
            )
            layout.add_widget(top_bar)

            self.nav = MDBottomNavigation(transition_duration=0.05)

            self.dashboard_tab = DashboardTab(
                db=db,
                analytics=analytics,
                on_quick_add=lambda: self.nav.switch_tab("add_expense"),
                on_data_changed=self._on_data_changed,
                on_open_category_reports=self._open_month_category_in_reports,
            )
            self.add_tab = AddExpenseTab(
                db=db,
                analytics=analytics,
                on_expense_saved=self._on_data_changed,
            )
            self.reports_tab = ReportsTab(
                db=db,
                analytics=analytics,
                on_data_changed=self._on_data_changed,
                defer_load=True,
            )
            self.settings_tab = SettingsTab(
                db=db,
                on_settings_changed=self._on_data_changed,
                defer_load=True,
            )

            tab_specs = (
                ("dashboard", "Dashboard", "view-dashboard", self.dashboard_tab),
                ("add_expense", "Add", "plus-circle", self.add_tab),
                ("reports", "Reports", "chart-bar", self.reports_tab),
                ("settings", "Settings", "cog", self.settings_tab),
            )

            for name, text, icon, widget in tab_specs:
                item = MDBottomNavigationItem(name=name, text=text, icon=icon)
                item.add_widget(widget)
                self.nav.add_widget(item)

            self._clock = Clock
            self.nav.bind(on_switch_tabs=self._on_tab_switch)
            layout.add_widget(self.nav)
            root_screen.add_widget(layout)
            return root_screen

        def _active_tab_name(self) -> str:
            try:
                return self.nav.ids.tab_manager.current
            except Exception:
                return "dashboard"

        def _on_data_changed(self) -> None:
            active = self._active_tab_name()
            self.add_tab.refresh_sync_label()

            if active == "dashboard":
                self.dashboard_tab.refresh()
            else:
                self.dashboard_tab.mark_dirty()

            if active == "reports":
                self.reports_tab.refresh(render_chart=False)
            else:
                self.reports_tab.mark_dirty()

            if active != "settings":
                self.settings_tab.mark_dirty()

        def _open_month_category_in_reports(
            self,
            start_date: str,
            end_date: str,
            category: str | None,
        ) -> None:
            self.reports_tab.apply_date_range_filter(start_date, end_date, category)
            self.nav.switch_tab("reports")

        def _on_tab_switch(self, _instance, _item, tab_name: str) -> None:
            if tab_name == "dashboard":
                self._clock.schedule_once(lambda _dt: self.dashboard_tab.refresh_if_needed(), 0)
            elif tab_name == "add_expense":
                self.add_tab.refresh_sync_label()
            elif tab_name == "reports":
                self._clock.schedule_once(lambda _dt: self.reports_tab.refresh_if_needed(render_chart=True), 0)
            elif tab_name == "settings":
                self._clock.schedule_once(lambda _dt: self.settings_tab.refresh_if_needed(), 0)

    ExpenseTrackerApp().run()


def main() -> None:
    args = _parse_cli_args()
    db, analytics = _bootstrap_services(
        db_path=args.db,
        seed=bool(args.seed or args.seed_only),
    )
    if args.seed_only:
        return
    run_gui(db, analytics)


if __name__ == "__main__":
    main()
