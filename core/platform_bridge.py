"""Platform abstraction layer for Desktop (Linux/macOS/Windows) and Android (Pyjnius/Plyer).

Keeping platform-specific hooks isolated here ensures the core business logic and
SQLite layer remain 100% portable and easy to package into an Android APK via Buildozer.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Callable

from core.security import safe_chmod


def is_android() -> bool:
    """Return True when running inside python-for-android / Buildozer APK."""
    return hasattr(sys, "getandroidapilevel") or "ANDROID_ARGUMENT" in os.environ


def get_app_data_dir(app_name: str = "ExpenseTracker") -> Path:
    """Return a writable, persistent application data directory on Desktop or Android."""
    env_override = os.environ.get("EXPENSE_TRACKER_DATA_DIR", "").strip()
    if env_override:
        path = Path(env_override)
        path.mkdir(parents=True, exist_ok=True)
        return path

    if is_android():
        try:
            from android.storage import app_storage_path  # type: ignore

            base = Path(app_storage_path())
        except Exception:
            base = Path(os.environ.get("ANDROID_PRIVATE", "."))
        path = base / app_name
    else:
        xdg = os.environ.get("XDG_DATA_HOME")
        if xdg:
            path = Path(xdg) / app_name.lower()
        else:
            path = Path.home() / f".{app_name.lower()}"

    try:
        path.mkdir(parents=True, exist_ok=True)
        safe_chmod(path, 0o700)
        return path
    except OSError:
        fallback = Path(tempfile.gettempdir()) / app_name.lower()
        fallback.mkdir(parents=True, exist_ok=True)
        safe_chmod(fallback, 0o700)
        return fallback


def get_default_db_path() -> Path:
    """Return the default SQLite database path."""
    return get_app_data_dir() / "expenses.db"


def get_exports_dir() -> Path:
    """Return the directory where CSV/Excel/PDF exports and backups are saved."""
    exports = get_app_data_dir() / "exports"
    exports.mkdir(parents=True, exist_ok=True)
    return exports


def has_android_permission(permission: str) -> bool:
    """Return True if the specified Android runtime permission is already granted."""
    if not is_android():
        return True
    try:
        from android.permissions import check_permission  # type: ignore

        return bool(check_permission(permission))
    except Exception:
        return False


def request_android_permissions(
    permissions: list[str] | None = None,
    callback: Callable[[list[str], list[bool]], None] | None = None,
) -> bool:
    """Request runtime Android permissions (SMS, Camera, Storage) when on Android.

    Note: `callback(permissions, grant_results)` may be invoked on a Java thread;
    UI callers should dispatch UI work via `Clock.schedule_once`.
    """
    if not is_android():
        if callback:
            callback(permissions or [], [True for _ in (permissions or [])])
        return True
    perms = permissions or [
        "android.permission.READ_SMS",
        "android.permission.CAMERA",
        "android.permission.READ_EXTERNAL_STORAGE",
        "android.permission.WRITE_EXTERNAL_STORAGE",
    ]
    try:
        from android.permissions import request_permissions  # type: ignore

        if callback is not None:
            request_permissions(perms, callback)
        else:
            request_permissions(perms)
        return True
    except Exception:
        return False


def launch_android_camera(
    output_path: str | None,
    on_result: Callable[[str | None], None],
) -> tuple[bool, str]:
    """Hook placeholder for Android Camera intent (via plyer or pyjnius).

    On Desktop, returns (False, message) so the UI prompts the user to use the file chooser.
    On Android, triggers native camera capture and invokes `on_result(filepath)`.
    """
    if not is_android():
        return (
            False,
            "Camera capture is available on Android builds; please choose an image/PDF file on Desktop.",
        )

    captures_dir = get_app_data_dir() / "captures"
    captures_dir.mkdir(parents=True, exist_ok=True)
    safe_chmod(captures_dir, 0o700)
    target_path = (
        output_path
        if output_path and os.path.isabs(output_path)
        else str(captures_dir / f"receipt_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jpg")
    )

    request_android_permissions(["android.permission.CAMERA"])
    try:
        from plyer import camera  # type: ignore

        camera.take_picture(filename=target_path, on_complete=on_result)
        return True, "Camera launched."
    except Exception as exc:
        return False, f"Android camera intent unavailable: {exc}"


def save_to_downloads(src_path: Path, mime_type: str = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet") -> tuple[Path, str | None]:
    """Copy an exported file to a user-accessible Downloads folder.

    Returns (saved_path_or_original, optional_android_content_uri_str).
    """
    if not is_android():
        downloads = Path.home() / "Downloads" / "MyExpense"
        try:
            downloads.mkdir(parents=True, exist_ok=True)
            dest = downloads / src_path.name
            shutil.copy2(src_path, dest)
            safe_chmod(dest, 0o600)
            return dest, None
        except OSError:
            return src_path, None

    # Android: prefer MediaStore.Downloads on API 29+ (no legacy storage perm required)
    try:
        from jnius import autoclass  # type: ignore

        BuildVersion = autoclass("android.os.Build$VERSION")
        PythonActivity = autoclass("org.kivy.android.PythonActivity")
        activity = PythonActivity.mActivity
        resolver = activity.getContentResolver()

        if BuildVersion.SDK_INT >= 29:
            ContentValues = autoclass("android.content.ContentValues")
            MediaStoreDownloads = autoclass("android.provider.MediaStore$Downloads")
            MediaColumns = autoclass("android.provider.MediaStore$MediaColumns")

            values = ContentValues()
            values.put(MediaColumns.DISPLAY_NAME, src_path.name)
            values.put(MediaColumns.MIME_TYPE, mime_type)
            values.put(MediaColumns.RELATIVE_PATH, "Download/MyExpense")

            uri = resolver.insert(MediaStoreDownloads.EXTERNAL_CONTENT_URI, values)
            if uri is not None:
                out_stream = resolver.openOutputStream(uri)
                try:
                    data = src_path.read_bytes()
                    out_stream.write(data)
                    out_stream.flush()
                finally:
                    out_stream.close()
                return Path("/sdcard/Download/MyExpense") / src_path.name, str(uri.toString())
    except Exception:
        pass

    # Fallback: legacy public Downloads directory
    try:
        request_android_permissions(["android.permission.WRITE_EXTERNAL_STORAGE"])
        from jnius import autoclass  # type: ignore

        Environment = autoclass("android.os.Environment")
        dl_dir = Path(
            Environment.getExternalStoragePublicDirectory(
                Environment.DIRECTORY_DOWNLOADS
            ).getAbsolutePath()
        ) / "MyExpense"
        dl_dir.mkdir(parents=True, exist_ok=True)
        dest = dl_dir / src_path.name
        shutil.copy2(src_path, dest)
        return dest, None
    except Exception:
        return src_path, None


def share_file(
    file_path: Path,
    mime_type: str = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    chooser_title: str = "Share Family Expenses (Excel)",
) -> tuple[bool, str]:
    """Save file to Downloads and launch Android Share Sheet when on Android."""
    saved_path, content_uri = save_to_downloads(file_path, mime_type=mime_type)

    if not is_android():
        return True, f"Saved to Downloads:\n{saved_path}"

    try:
        from jnius import autoclass  # type: ignore

        Intent = autoclass("android.content.Intent")
        PythonActivity = autoclass("org.kivy.android.PythonActivity")
        Uri = autoclass("android.net.Uri")
        String = autoclass("java.lang.String")
        activity = PythonActivity.mActivity

        if not content_uri:
            # Avoid FileUriExposedException on Android 7+ if MediaStore URI wasn't created
            StrictMode = autoclass("android.os.StrictMode")
            VmPolicyBuilder = autoclass("android.os.StrictMode$VmPolicy$Builder")
            StrictMode.setVmPolicy(VmPolicyBuilder().build())
            File = autoclass("java.io.File")
            uri_obj = Uri.fromFile(File(str(saved_path)))
        else:
            uri_obj = Uri.parse(content_uri)

        send_intent = Intent(Intent.ACTION_SEND)
        send_intent.setType(mime_type)
        send_intent.putExtra(Intent.EXTRA_STREAM, uri_obj)
        send_intent.putExtra(Intent.EXTRA_SUBJECT, String("MyExpense Family Expense Sheet"))
        send_intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)

        chooser = Intent.createChooser(send_intent, String(chooser_title))
        activity.startActivity(chooser)
        return True, f"Saved to {saved_path} and opened share sheet."
    except Exception as exc:
        return True, f"Saved to {saved_path}\n(Share sheet unavailable: {exc})"
