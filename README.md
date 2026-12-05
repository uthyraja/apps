# Personal Expense & Budget Tracker (Offline-First, INR ₹)

A modular, offline-first **Personal Expense & Budget Tracker** built with **Python 3.10+**, **KivyMD**, and **SQLite3**, architected for seamless desktop execution and packaged as **MyExpense.apk** via **Buildozer**.

> For the full engineering reference (architecture, security hardening, Family Excel sync, Android 13/16/17 notes, and APK build troubleshooting), see [PROJECT_REFERENCE.md](PROJECT_REFERENCE.md).

## Architecture

- [core/models.py](core/models.py): Domain dataclasses (`Transaction`, `Budget`, `Category`, `LineItem`, `ParsedSMS`, `ParsedBill`, `BudgetStatus`, `TransactionFilter`).
- [core/database.py](core/database.py): SQLite3 repository layer with CRUD, duplicate fingerprint detection, custom categories/tags/rules, and atomic `sqlite3.backup()` / restore.
- [core/platform_bridge.py](core/platform_bridge.py): Desktop vs. Android path resolution, runtime permission hooks, and Android Camera intent bridge (`plyer` / `pyjnius`).
- [services/categorizer.py](services/categorizer.py): Smart merchant auto-categorization (Swiggy/Zomato -> Food, BESCOM/Airtel -> Utilities, HPCL/Shell -> Fuel, etc.) + custom user rules.
- [services/sms_parser.py](services/sms_parser.py): Abstract `SMSProvider` (`DesktopSMSProvider` for pasted text & CSV/TXT files; `AndroidSMSProvider` for `android.provider.Telephony.Sms` via Pyjnius) + Indian bank/UPI regex parser + `google-genai` (`gemini-2.5-flash`) fallback.
- [services/bill_ocr.py](services/bill_ocr.py): Receipt `.jpg`/`.png`/`.pdf` parser using `google-genai` (`gemini-2.5-flash`) Vision with offline `pypdf` / `pytesseract` + regex fallbacks.
- [services/analytics.py](services/analytics.py): Monthly budget status (`Green < 75%`, `Yellow 75–90%`, `Red > 90%`), 80%/100% alert banners, headless Matplotlib PNG charts, and CSV / Excel (`.xlsx`) / PDF exports.
- [services/seeder.py](services/seeder.py): Realistic Indian bank/UPI SMS samples and sample expenses.
- [ui/](ui/): Modular KivyMD screens (`DashboardTab`, `AddExpenseTab`, `ReportsTab`, `SettingsTab`, `widgets.py`).
- [main.py](main.py): App entry point with `--seed`, `--seed-only`, and `--db` flags.

## Running Locally on Desktop

1. **Create and activate a virtual environment (Python 3.10+):**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```

2. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```
   *(Optional for offline image OCR without Gemini: install the system `tesseract-ocr` binary, e.g. `sudo apt install tesseract-ocr` on Ubuntu/Debian.)*

3. **Run with sample Indian bank SMS & expense data:**
   ```bash
   python main.py --seed
   ```
   Or launch with a clean database:
   ```bash
   python main.py
   ```
   You can also seed without opening the GUI:
   ```bash
   python main.py --seed-only
   ```

4. **Optional Gemini AI Configuration:**
   - Set `GEMINI_API_KEY` in your environment or `.env` file, **or** enter it inside **Tab 4: Settings -> Gemini AI & OCR Configuration**.
   - Without an API key, all features work offline using deterministic Indian bank/UPI regexes, `pypdf`, and `pytesseract` (if installed).

## Running Automated Tests

```bash
python3 -m unittest discover -s tests -v
```

## Packaging for Android APK (Buildozer)

A ready-to-customize [buildozer.spec](buildozer.spec) template is included in the repository root.

1. On Ubuntu/WSL2 with Android SDK/NDK prerequisites installed:
   ```bash
   pip install buildozer cython
   buildozer android debug
   ```
2. The compiled APK will be generated in `bin/`.
3. On Android, `core/platform_bridge.py` and `services/sms_parser.py` automatically switch to `app_storage_path()`, `READ_SMS` (`content://sms/inbox`), and `CAMERA` runtime permissions.
# apps
