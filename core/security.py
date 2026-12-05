"""Security, privacy, input validation, and secret-protection helpers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import math
import os
import re
import secrets
from datetime import datetime
from pathlib import Path


MAX_BILL_FILE_BYTES = 20 * 1024 * 1024  # 20 MB
MAX_SMS_FILE_BYTES = 5 * 1024 * 1024    # 5 MB
MAX_BACKUP_DB_BYTES = 50 * 1024 * 1024  # 50 MB
MAX_AMOUNT_INR = 100_000_000.0          # 10 Crore INR sanity bound

_ENC_PREFIX = "enc:v1:"

_OTP_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:otp|one[\s\-]?time\s+password|verification\s+code|auth(?:entication)?\s+code)\b", re.I),
    re.compile(r"\b(?:do\s+not\s+share|never\s+share)\s+(?:this|your)?\s*(?:otp|pin|cvv|code)\b", re.I),
    re.compile(r"\b(?:cvv|mpin|ipin|atm\s+pin)\b", re.I),
)


def safe_chmod(path: Path, mode: int) -> None:
    """Apply restrictive POSIX permissions where supported without crashing."""
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def sanitize_text(value: str | None, max_len: int = 300) -> str:
    """Strip NUL/control characters and clamp length."""
    if not value:
        return ""
    cleaned = "".join(
        ch for ch in str(value)
        if ch in ("\n", "\t") or (ord(ch) >= 32 and ord(ch) != 127)
    )
    return cleaned.strip()[:max_len]


def validate_amount(value: float | str) -> float:
    """Validate a finite positive INR amount within safe bounds."""
    num = float(value)
    if not math.isfinite(num) or num <= 0.0 or num > MAX_AMOUNT_INR:
        raise ValueError(f"Amount must be between 0.01 and {MAX_AMOUNT_INR:,.0f} INR.")
    return round(num, 2)


def validate_iso_date(value: str) -> str:
    """Validate YYYY-MM-DD date string."""
    cleaned = (value or "").strip()
    dt = datetime.strptime(cleaned, "%Y-%m-%d")
    return dt.date().isoformat()


def is_sensitive_otp_sms(text: str) -> bool:
    """Return True if an SMS appears to contain an OTP, PIN, or CVV secret."""
    if not text:
        return False
    return any(pat.search(text) for pat in _OTP_PATTERNS)


def sanitize_spreadsheet_cell(value: object) -> object:
    """Prevent CSV/Excel formula injection (=, +, -, @, tab, CR prefixes)."""
    if isinstance(value, (int, float)):
        return value
    text = str(value or "")
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def validate_upload_file(path: Path, max_bytes: int = MAX_BILL_FILE_BYTES) -> Path:
    """Verify a user-selected file exists, is a regular file, and fits size limits."""
    resolved = path.resolve()
    if not resolved.exists() or not resolved.is_file():
        raise FileNotFoundError(f"File not found: {path.name}")
    size = resolved.stat().st_size
    if size <= 0:
        raise ValueError(f"File is empty: {path.name}")
    if size > max_bytes:
        limit_mb = max_bytes // (1024 * 1024)
        raise ValueError(f"File exceeds {limit_mb} MB limit ({path.name}).")
    return resolved


def _get_or_create_device_key(key_dir: Path) -> bytes:
    """Load or generate a 32-byte device-local secret key with 0600 permissions."""
    key_dir.mkdir(parents=True, exist_ok=True)
    safe_chmod(key_dir, 0o700)
    key_file = key_dir / ".device_key"
    if key_file.exists():
        raw = key_file.read_bytes().strip()
        if len(raw) >= 32:
            safe_chmod(key_file, 0o600)
            return raw[:32]
    new_key = secrets.token_bytes(32)
    key_file.write_bytes(new_key)
    safe_chmod(key_file, 0o600)
    return new_key


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    blocks = bytearray()
    counter = 0
    while len(blocks) < length:
        msg = nonce + counter.to_bytes(4, "big")
        blocks.extend(hmac.new(enc_key, msg, hashlib.sha256).digest())
        counter += 1
    return bytes(blocks[:length])


def encrypt_secret(plaintext: str, key_dir: Path) -> str:
    """Authenticated encryption for local secret storage (pure-Python HMAC-SHA256 + stream)."""
    clean = (plaintext or "").strip()
    if not clean:
        return ""
    master = _get_or_create_device_key(key_dir)
    enc_key = hashlib.sha256(master + b"|enc").digest()
    mac_key = hashlib.sha256(master + b"|mac").digest()
    nonce = secrets.token_bytes(16)
    pt_bytes = clean.encode("utf-8")
    stream = _keystream(enc_key, nonce, len(pt_bytes))
    ct = bytes(a ^ b for a, b in zip(pt_bytes, stream))
    tag = hmac.new(mac_key, nonce + ct, hashlib.sha256).digest()
    token = base64.urlsafe_b64encode(nonce + tag + ct).decode("ascii")
    return _ENC_PREFIX + token


def decrypt_secret(stored: str, key_dir: Path) -> str:
    """Decrypt a stored secret; returns legacy plaintext if unprefixed, or '' on tamper."""
    raw = (stored or "").strip()
    if not raw:
        return ""
    if not raw.startswith(_ENC_PREFIX):
        return raw

    try:
        blob = base64.urlsafe_b64decode(raw[len(_ENC_PREFIX):].encode("ascii"))
        if len(blob) < 48:
            return ""
        nonce = blob[:16]
        tag = blob[16:48]
        ct = blob[48:]
        master = _get_or_create_device_key(key_dir)
        enc_key = hashlib.sha256(master + b"|enc").digest()
        mac_key = hashlib.sha256(master + b"|mac").digest()
        expected_tag = hmac.new(mac_key, nonce + ct, hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected_tag):
            return ""
        stream = _keystream(enc_key, nonce, len(ct))
        pt = bytes(a ^ b for a, b in zip(ct, stream))
        return pt.decode("utf-8")
    except Exception:
        return ""
