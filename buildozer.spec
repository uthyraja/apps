[app]

# Application metadata
title = MyExpense
package.name = myexpense
package.domain = org.personal.myexpense

# Source code location
source.dir = .
source.include_exts = py,png,jpg,jpeg,kv,atlas,ttf,json
source.exclude_dirs = tests,.git,.venv,__pycache__,bin,.buildozer,build

# Versioning
version = 1.0.0

# Python & KivyMD dependencies for python-for-android
# Note: Gemini 2.5 Flash uses the pure-Python HTTPS fallback (`requests` + `openssl`)
# on Android to avoid Rust cross-compilation dependencies (`pydantic-core`).
requirements = python3,kivy,kivymd==1.2.0,sqlite3,openssl,pillow,matplotlib,openpyxl,et_xmlfile,pypdf,requests,urllib3,charset-normalizer,idna,certifi,python-dotenv,pyjnius,plyer,android

# UI orientation
orientation = portrait
fullscreen = 0

# Least-privilege Android permissions & hardened backup policy
android.permissions = INTERNET,READ_SMS,CAMERA,READ_EXTERNAL_STORAGE,WRITE_EXTERNAL_STORAGE,READ_MEDIA_IMAGES
android.allow_backup = False

# Target / Minimum Android SDK (Buildozer-managed SDK)
android.api = 34
android.minapi = 24
android.ndk = 28c
android.archs = arm64-v8a
android.accept_sdk_license = True
android.skip_update = True
android.release_artifact = apk

p4a.branch = master

[buildozer]

log_level = 2
warn_on_root = 1
