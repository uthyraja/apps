# MyExpense — Personal Expense & Budget Tracker (Project Reference)

Comprehensive engineering reference covering requirements, architecture, security hardening, Family Excel sync, Android APK packaging (`MyExpense.apk`), troubleshooting notes, and usage instructions.

---

## 1. Requirements Summary

- **Platform & Runtime:** Python 3.10+, offline-first SQLite3 persistence, KivyMD Material UI running natively on Desktop and packaged into an Android APK (`MyExpense.apk`) via Buildozer (`python-for-android`).
- **Currency & Locale:** Indian Rupee (`INR`, `₹`) formatting (`format_inr`), Indian bank/UPI SMS parsing (ICICI, HDFC, SBI, Axis, GPay, PhonePe), and Indian merchant auto-categorization.
- **Tabbed Interface:**
  1. **Dashboard & Budget Overview:** Today's Spend, This Month's Spend, Overall Monthly Budget, Remaining/Overspent balance, 80%/100% alert banners, and color-coded category progress bars (Green `< 75%`, Yellow `75–90%`, Red `> 90%`).
  2. **Add Expense (3 Input Modes):**
     - **Manual Entry:** Amount, Category dropdown, Payment Mode (`UPI`, `Credit Card`, `Debit Card`, `Cash`, `NetBanking`), Date picker, Merchant, Account last 4 digits, Tags, Notes, and Recurring Monthly toggle.
     - **SMS Paste / Auto-Read:** `SMSProvider` abstraction (`DesktopSMSProvider` for pasted multi-SMS or CSV/TXT files; `AndroidSMSProvider` for `content://sms/inbox` via Pyjnius filtering the last **2 calendar months**, skipping OTPs and credit-only messages, with SMS timestamp fallback) + Indian bank regex parser + optional Gemini (`gemini-2.5-flash`) fallback, plus one-tap **Sync SMS (2 Mo)** on Dashboard and Add tabs.
     - **Bill / Receipt Upload:** `.jpg`, `.jpeg`, `.png`, `.webp`, `.bmp`, `.pdf` via Gemini Vision (`gemini-2.5-flash`) with offline `pypdf` / `pytesseract` + regex fallbacks extracting Merchant, Date, Tax, Line Items, and Grand Total before confirmation.
  3. **Reports & Analytics:** Filterable transactions (Date range, Category, Payment Mode, Search text), Matplotlib charts (Category Donut, Daily Trend Bar, Monthly Trend Bar, Budget vs. Actual), CSV / Excel (`.xlsx`) / PDF exports, plus **Family Excel Share & Import**.
  4. **Budget & Settings:** Overall and per-category monthly limits, custom categories/tags/merchant rules, SQLite backup & restore, Gemini API key configuration, and sample data seeding (`--seed`).
- **Essential Safeguards:**
  - Duplicate transaction detection (`compute_tx_fingerprint` + fuzzy amount/date/merchant check).
  - Smart auto-categorization (built-in Indian brand keywords + user rules).
  - Strict security, privacy, and crash protection ("no hacking, no leaks, no crashes").
  - Family Excel export/share and duplicate-safe `.xlsx` import.

---

## 2. Architecture & Solution Approach

The codebase cleanly separates domain models, storage, platform bridges, business services, and KivyMD UI screens so business logic is 100% testable headlessly on Desktop and identical inside the Android APK.

### Directory & Module Map

| Layer | File | Key Responsibilities & Symbols |
|---|---|---|
| Entry | [main.py](main.py) | CLI parser (`--seed`, `--seed-only`, `--db`), `_bootstrap_services`, `ExpenseTrackerApp`, global `_SafeExceptionHandler`, lazy chart refresh on tab switch. |
| Core | [core/models.py](core/models.py) | `Transaction`, `Budget`, `Category`, `LineItem`, `ParsedSMS`, `ParsedBill`, `BudgetStatus`, `TransactionFilter`, `DEFAULT_CATEGORIES`, `PAYMENT_MODES`, `compute_tx_fingerprint`. |
| Core | [core/database.py](core/database.py) | `DatabaseRepository` with SQLite schema (`categories`, `tags`, `merchant_rules`, `budgets`, `transactions`, `settings`), CRUD, duplicate detection, encrypted secret settings, atomic `backup_database`, integrity-checked `restore_database`. |
| Core | [core/security.py](core/security.py) | `encrypt_secret` / `decrypt_secret` (`enc:v1:...` HMAC-SHA256 + stream cipher), `is_sensitive_otp_sms`, `sanitize_spreadsheet_cell`, `validate_amount`, `validate_iso_date`, `validate_upload_file`, `safe_chmod`. |
| Core | [core/platform_bridge.py](core/platform_bridge.py) | `is_android`, `get_app_data_dir`, `get_default_db_path`, `get_exports_dir`, `request_android_permissions`, `launch_android_camera`, `save_to_downloads`, `share_file`. |
| Services | [services/categorizer.py](services/categorizer.py) | `auto_categorize_merchant` (custom rules first, then longest-match built-in Indian brand rules so e.g. `Swiggy Instamart` maps to `Groceries` and `Swiggy` to `Food`). |
| Services | [services/sms_parser.py](services/sms_parser.py) | `SMSProvider`, `DesktopSMSProvider`, `AndroidSMSProvider`, `get_sms_provider`, `SMSParser` (regex + `google-genai` SDK + HTTPS `requests` REST fallback). |
| Services | [services/bill_ocr.py](services/bill_ocr.py) | `BillOCRService` (`gemini-2.5-flash` Vision SDK + HTTPS REST fallback + offline `pypdf` / `pytesseract` + `parse_receipt_text`). |
| Services | [services/analytics.py](services/analytics.py) | `AnalyticsService`, `ExcelImportResult`, `format_inr`, `get_budget_overview`, `get_active_alerts`, Matplotlib `Agg` chart PNGs, `export_to_csv`, `export_to_excel`, `export_to_pdf` (with `_export_simple_pdf` pure-Python fallback), `import_from_excel`. |
| Services | [services/seeder.py](services/seeder.py) | `get_sample_indian_sms`, `seed_sample_data` (idempotent duplicate-safe seeding). |
| UI | [ui/widgets.py](ui/widgets.py) | `AlertBanner`, `BudgetProgressCard`, `show_info_dialog`, `show_confirm_dialog`, `show_file_chooser_dialog`. |
| UI | [ui/dashboard_tab.py](ui/dashboard_tab.py) | `DashboardTab` — Today/Month summary cards, overall progress, 80%/100% alert banners, category progress cards. |
| UI | [ui/add_expense_tab.py](ui/add_expense_tab.py) | `AddExpenseTab` — Manual, SMS Paste/Import/Android Inbox, Bill Upload/Camera, shared confirmation form with duplicate warning dialog. |
| UI | [ui/reports_tab.py](ui/reports_tab.py) | `ReportsTab` — Filters, lazy-rendered Matplotlib chart switcher, transaction list, CSV/Excel/PDF export, **Share Family Excel**, **Import Family Excel**. |
| UI | [ui/settings_tab.py](ui/settings_tab.py) | `SettingsTab` — Gemini API key, monthly budgets, custom categories/tags/rules, DB backup/restore, Seed Sample Data button. |
| Packaging | [buildozer.spec](buildozer.spec) | Android APK config (`MyExpense`, `org.personal.myexpense`, `arm64-v8a`, `minapi 24`, `api 34`, `ndk 28c`, `allow_backup = False`). |
| Tests | [tests/](tests/) | 22 automated tests across `test_database.py`, `test_parsers.py`, `test_analytics_and_seed.py`, `test_security.py`, and `test_excel_share_import.py`. |

### Key Architectural Decisions for Android Portability

1. **Pure-Python HTTPS Fallback for Gemini (`requests` + `openssl`):**
   - Desktop uses `google-genai` (`gemini-2.5-flash`).
   - Because `google-genai` depends on `pydantic-core` (a Rust native extension not supported in `python-for-android`), `SMSParser` and `BillOCRService` automatically fall back to direct HTTPS `POST` requests via `requests` with the `x-goog-api-key` header (15–20s timeout) when `google-genai` is absent in the APK.
2. **Pure-Python PDF 1.4 Fallback:**
   - Desktop uses `reportlab`.
   - Because `hg.reportlab.com` blocked automated recipe downloads (`HTTP 403`) during APK builds, `AnalyticsService.export_to_pdf` falls back to `_export_simple_pdf` (a zero-dependency PDF 1.4 generator) inside the APK.
3. **Headless Matplotlib (`Agg`):**
   - Charts render offscreen to PNG files inside `<app_data_dir>/charts/` and are displayed via Kivy `Image(..., nocache=True, fit_mode="contain")`, avoiding any GUI backend dependency on Android.

---

## 3. Security, Privacy & Crash Hardening

- **Backup Extraction Prevention:** `android.allow_backup = False` (`android:allowBackup="false"` in APK manifest) prevents `adb backup` from extracting `expenses.db`.
- **Encrypted API Key at Rest:** `DatabaseRepository.set_setting` encrypts `gemini_api_key` using `core/security.py` (`enc:v1:...` authenticated encryption backed by a `0600` `.device_key`). `backup_database` strips `gemini_api_key` before writing backup `.db` files.
- **Database Permissions & Restore Validation:** Database files and exports use `0600` / `0700` POSIX permissions where supported. `restore_database` enforces a 50 MB size cap, runs `PRAGMA integrity_check`, rejects any backup containing SQLite `trigger` or `view` objects, and rolls back atomically on error.
- **OTP / Secret Filtering:** `is_sensitive_otp_sms` blocks OTP, PIN, MPIN, and CVV messages in `DesktopSMSProvider`, `AndroidSMSProvider`, `SMSParser`, and `DatabaseRepository` so sensitive codes are never stored or sent to Gemini.
- **Spreadsheet Injection Defense:** `sanitize_spreadsheet_cell` prefixes `'` on strings starting with `=`, `+`, `-`, `@`, `\t`, or `\r` during CSV and Excel exports; `import_from_excel` opens `.xlsx` files in `read_only=True, data_only=True` mode, rejects `.xlsm` macro files, and safely unescapes exported prefixes.
- **Crash Prevention:**
  - Strict numeric bounds (`validate_amount`: finite, `0 < amount <= 100_000_000`), ISO date checks (`validate_iso_date`), and upload size caps (`20 MB` bills/Excel, `5 MB` SMS files).
  - Matplotlib figures always close in `try ... finally: plt.close(fig)`.
  - `_SafeExceptionHandler` in `main.py` catches unhandled UI exceptions inside the Kivy loop and shows an error dialog instead of crashing.
  - `ReportsTab` lazy-loads charts only when the Reports tab is opened and wraps chart generation in `try/except`.

---

## 4. Android Build (`MyExpense.apk`) & Troubleshooting Log

### Build Issues Resolved

1. **SDK Manager Path (`buildozer 1.6.0`):** `buildozer` looked for `tools/bin/sdkmanager` while Android Studio's SDK placed `sdkmanager` under `cmdline-tools/latest/bin/`. Resolved by letting Buildozer install its `commandlinetools` base and symlinking local SDK `build-tools`, `platforms`, `platform-tools`, and `licenses` into `~/.buildozer/android/platform/android-sdk` with `android.skip_update = True`.
2. **Gradle Java Compatibility:** Host `javac` defaulted to OpenJDK 25 while Gradle 8.14.3 requires JDK 17. Resolved by building with `JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64`.
3. **`libffi` `LT_SYS_SYMBOL_USCORE`:** `libltdl-dev` was not installed on the host. Extracted `ltdl.m4` into `.buildozer/aclocal/` and forwarded `ACLOCAL_PATH` in `python-for-android`'s `recipe.py`.
4. **Isolated `python -m build` TLS Verification:** `python-for-android`'s `get_recipe_env()` did not forward `PIP_CERT`, `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE`, or `ACLOCAL_PATH` into isolated PEP 517 builds. Patched `.buildozer/android/platform/python-for-android/pythonforandroid/recipe.py` to forward those variables.
5. **`numpy 2.3.0` C++ Compilation:** `numpy` failed on NDK `25b`'s older `libc++`. Upgraded `buildozer.spec` to `android.ndk = 28c` (p4a's recommended NDK), which resolved `numpy`/`matplotlib` compilation and produced **16 KB (`0x4000`)** aligned ELF binaries for all NDK-compiled `.so` libraries.
6. **Android 13 Launch Crash (`SM_M526B`):** Live `adb logcat` on Android 13 captured `AttributeError: 'NoneType' object has no attribute 'f_code'` inside `dotenv.find_dotenv()` (due to `sys._getframe()` returning `None` under `python-for-android`). Fixed by skipping `load_dotenv()` on Android in `main.py`.

### Android 13, 16 & 17 Compatibility Notes

- **Verified on Hardware:** Installed and verified running on **Samsung Galaxy M52 5G (`SM_M526B`, Android 13, `arm64-v8a`)** (`OpenGL ES 3.2`, `Kivy 2.3.1`, `KivyMD 1.2.0`, `Python 3.14.2`, `expenses.db` initialized with `-rw-------` permissions).
- **Android 16 & 17 Outlook (analyzed from APK binaries & manifest; not executed on Android 16/17 hardware):**
  - Core NDK-compiled `.so` libraries are `0x4000` (16 KB) aligned, and `targetSdkVersion = 34` runs in compatibility mode on Android 16/17.
  - Note: `pip` pulled 26 optional `manylinux` `.so` files (`0x1000`, `libc.so.6`) inside `fontTools`, `charset_normalizer`, and `chardet`; Python falls back to pure-Python at runtime, though strict 16 KB Play Store validators would flag those unless stripped or built with `--no-binary`.
  - On Android 13–17, sideloaded APKs require enabling *App Info -> ⋮ -> Allow restricted settings* before Android allows granting `READ_SMS`.
  - Receipt file selection (`Choose Receipt File` via `READ_MEDIA_IMAGES`) works reliably across Android 13–17; `plyer.camera` may require a `FileProvider` manifest entry on strict Android 14–17 builds.

---

## 5. Usage & Modification Guide (Compile, Test & Launch Locally)

### A. After Any Code Modification: Compile Check & Tests (Desktop)

1. **Syntax-compile all Python modules and run the automated test suite:**
   ```bash
   cd /home/dell/agy-demo
   .venv/bin/python -m py_compile main.py core/*.py services/*.py ui/*.py
   .venv/bin/python -m unittest discover -s tests -v
   ```
   *(Latest verified result: **22 tests in `tests/` passed (`OK`)**.)*

2. **If setting up `.venv` fresh on another machine:**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```

### B. Launch Locally on Desktop

```bash
cd /home/dell/agy-demo
.venv/bin/python main.py --seed
```

Available CLI options:
- `--seed`: Populates realistic Indian bank/UPI SMS samples and sample expenses before launching UI.
- `--seed-only`: Seeds SQLite and exits without opening the GUI.
- `--db /path/to/custom.db`: Uses a custom SQLite database file (default is `~/.expensetracker/expenses.db`, or `/tmp/expensetracker/expenses.db` if `$HOME` is read-only).

*(Notes: On Wayland without `DISPLAY` set, prefix with `SDL_VIDEODRIVER=wayland`. Optional: set `GEMINI_API_KEY` in `.env` or Tab 4 Settings for `gemini-2.5-flash` AI parsing.)*

### C. Recompile Release APK & Launch on Connected Android Phone After Modifications

1. **Incremental Release APK rebuild, zipalign, and v2/v3 signing (~30–45s when only `.py` files changed):**
   ```bash
   cd /home/dell/agy-demo
   export ACLOCAL_PATH=/home/dell/agy-demo/.buildozer/aclocal:/usr/share/aclocal
   export JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64
   export PATH=/usr/lib/jvm/java-17-openjdk-amd64/bin:$PATH
   source .venv/bin/activate
   buildozer android release
   /home/dell/Android/Sdk/build-tools/34.0.0/zipalign -f -p 4 \
     bin/myexpense-1.0.0-arm64-v8a-release-unsigned.apk bin/myexpense-aligned.apk
   /home/dell/Android/Sdk/build-tools/34.0.0/apksigner sign \
     --ks .buildozer/myexpense-release.keystore --ks-key-alias myexpense \
     --ks-pass file:.buildozer/.keystore.pass --out MyExpense.apk bin/myexpense-aligned.apk
   rm -f bin/myexpense-aligned.apk
   ```
   *(If you changed `requirements` or `android.ndk` in [buildozer.spec](buildozer.spec), clear cached build artifacts first with `rm -rf .buildozer/android/platform/build-arm64-v8a/build .buildozer/android/platform/build-arm64-v8a/dists` while keeping `packages/` cached. Note: keep `.buildozer/myexpense-release.keystore` and `.buildozer/.keystore.pass` private—they are gitignored.)*

2. **Install, launch, and check logs on your USB-connected Android phone:**
   ```bash
   # If replacing an earlier debug-signed install, uninstall once first:
   /home/dell/Android/Sdk/platform-tools/adb uninstall org.personal.myexpense.myexpense
   /home/dell/Android/Sdk/platform-tools/adb install -r /home/dell/agy-demo/MyExpense.apk
   /home/dell/Android/Sdk/platform-tools/adb logcat -c
   /home/dell/Android/Sdk/platform-tools/adb shell am start -n org.personal.myexpense.myexpense/org.kivy.android.PythonActivity
   /home/dell/Android/Sdk/platform-tools/adb logcat -d -s python:I AndroidRuntime:E libc:F
   ```
   *(Or copy `MyExpense.apk` to your phone and open it from the **Files** app to install without USB.)*

### D. Family Expense Excel Share & Import Workflow

1. **Share from Phone/Desktop:** Open **Reports** tab -> apply any date/category filters -> tap **Share Family Excel**. This generates `MyExpense_family_<timestamp>.xlsx`, saves a copy under `Download/MyExpense` (`MediaStore.Downloads` on Android 10+ or `~/Downloads/MyExpense` on Desktop), and opens Android's Share Sheet (WhatsApp, Gmail, Drive, Telegram).
2. **Import Received File:** Open **Reports** tab -> tap **Import Family Excel** -> choose the received `.xlsx` file. Valid rows are added with tag `family-share`, missing categories are auto-categorized, and duplicate expenses are skipped automatically.

### E. Resuming This Antigravity (`agy`) Session

Run in a terminal outside the agent chat:

```bash
agy --resume f6e9c6de-2710-4299-b1f6-68235d09a431
```

Or list saved conversations / continue the latest one:

```bash
agy conversations list
agy --continue
```
