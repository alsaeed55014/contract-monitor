# -*- coding: utf-8 -*-
"""
Mobile persistent session tokens, live Admin revocation validation, and
per-device notification snapshot builder for the Android WebView app.

Security model:
- Mobile session tokens are HMAC-SHA256 signed payloads bound to:
    (username, password_hash_fingerprint)
- Whenever a mobile user reconnects OR every 20 seconds during active/background
  monitoring, the server validates the user against the latest AppUsers sheet
  (with a lightweight process-wide 20s cache to stay well under Sheets quotas).
- If an Admin deletes the user OR changes their password, the token fingerprint
  no longer matches and the session is immediately revoked on the mobile device.
- Transient Google Sheets network errors do NOT falsely kick out valid users.
"""

import base64
import hashlib
import hmac
import json
import os
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

try:
    from src.core.notification_l10n import (
        build_customer_notification_texts,
        build_row_details,
        build_worker_notification_texts,
        is_viewer_role,
        translate_notification_value,
    )
    from src.core.phone_extract import extract_phones_from_item
except ImportError:
    from core.notification_l10n import (
        build_customer_notification_texts,
        build_row_details,
        build_worker_notification_texts,
        is_viewer_role,
        translate_notification_value,
    )
    from core.phone_extract import extract_phones_from_item

_MOBILE_SECRET_DEFAULT = "alsaeed_philippine_labor_supply_mobile_auth_v1_2026"
_CLOUD_USERS_LOCK = threading.Lock()
_CLOUD_USERS_CACHE: Dict[str, Any] = {
    "users": None,
    "fetched_at": 0.0,
}
_APP_VERSION_CACHE: Optional[Dict[str, str]] = None
_APP_VERSION_LOCK = threading.Lock()

_FLAGS = {
    "مصر": "🇪🇬", "مصري": "🇪🇬", "egypt": "🇪🇬",
    "السودان": "🇸🇩", "سوداني": "🇸🇩", "sudan": "🇸🇩",
    "باكستان": "🇵🇰", "باكستاني": "🇵🇰", "pakistan": "🇵🇰",
    "الهند": "🇮🇳", "هندي": "🇮🇳", "india": "🇮🇳",
    "اليمن": "🇾🇪", "يمني": "🇾🇪", "yemen": "🇾🇪",
    "بنجلاديش": "🇧🇩", "بنجالي": "🇧🇩", "bangladesh": "🇧🇩",
    "الفلبين": "🇵🇭", "فلبيني": "🇵🇭", "فلبينية": "🇵🇭", "philippines": "🇵🇭", "filipino": "🇵🇭",
    "كينيا": "🇰🇪", "كيني": "🇰🇪", "kenya": "🇰🇪",
    "أوغندا": "🇺🇬", "أوغندي": "🇺🇬", "uganda": "🇺🇬",
    "إثيوبيا": "🇪🇹", "إثيوبي": "🇪🇹", "ethiopia": "🇪🇹",
    "نيبال": "🇳🇵", "نيبالي": "🇳🇵", "nepal": "🇳🇵",
    "إندونيسيا": "🇮🇩", "إندونيسي": "🇮🇩", "indonesia": "🇮🇩",
}


def _get_mobile_secret() -> bytes:
    """Resolve HMAC secret consistently across restarts."""
    secret = os.environ.get("MOBILE_SESSION_SECRET", "")
    if not secret:
        try:
            import streamlit as st
            if hasattr(st, "secrets") and "MOBILE_SESSION_SECRET" in st.secrets:
                secret = str(st.secrets["MOBILE_SESSION_SECRET"])
        except Exception:
            pass
    if not secret:
        secret = _MOBILE_SECRET_DEFAULT
    return secret.encode("utf-8")


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(encoded: str) -> bytes:
    pad = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode(encoded + pad)


def create_mobile_token(username: str, password_hash: str) -> str:
    """Generate a URL-safe HMAC-signed persistent session token bound to username + password hash."""
    uname = str(username or "").strip().lower()
    pw_fp = str(password_hash or "").strip()[:24]
    if not uname or not pw_fp:
        return ""
    payload_bytes = json.dumps({"u": uname, "ph": pw_fp, "v": 1}, separators=(",", ":")).encode("utf-8")
    payload_b64 = _b64url_encode(payload_bytes)
    sig = hmac.new(_get_mobile_secret(), payload_b64.encode("ascii"), hashlib.sha256).hexdigest()[:32]
    return f"{payload_b64}.{sig}"


def parse_mobile_token(token: str) -> Optional[Dict[str, Any]]:
    """Verify HMAC signature and decode token payload, or return None if invalid."""
    if not token or "." not in token:
        return None
    try:
        payload_b64, sig = str(token).strip().split(".", 1)
        expected_sig = hmac.new(_get_mobile_secret(), payload_b64.encode("ascii"), hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(sig, expected_sig):
            return None
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        if not isinstance(payload, dict):
            return None
        uname = str(payload.get("u", "")).strip().lower()
        pw_fp = str(payload.get("ph", "")).strip()
        if not uname or not pw_fp:
            return None
        return {"u": uname, "ph": pw_fp}
    except Exception:
        return None


def invalidate_cloud_users_cache() -> None:
    """Clear the short cloud-users cache immediately after Admin edits/deletes a user."""
    with _CLOUD_USERS_LOCK:
        _CLOUD_USERS_CACHE["users"] = None
        _CLOUD_USERS_CACHE["fetched_at"] = 0.0


def _refresh_users_snapshot(auth_manager, force: bool = False, max_age_sec: float = 20.0) -> Tuple[Optional[Dict[str, Any]], bool]:
    """Return (users_dict, is_authoritative_cloud).

    Uses a process-wide 20s cache so concurrent foreground/background mobile monitors
    share a single Google Sheets read. Also syncs auth_manager.users in memory.
    """
    now = time.time()
    if not force:
        with _CLOUD_USERS_LOCK:
            cached = _CLOUD_USERS_CACHE.get("users")
            fetched_at = float(_CLOUD_USERS_CACHE.get("fetched_at") or 0.0)
            if isinstance(cached, dict) and (now - fetched_at) < max_age_sec:
                return cached, True

    cloud = None
    try:
        from src.logic.users_cloud import pull_users
        cloud = pull_users()
    except Exception as e:
        print(f"[MOBILE_AUTH] cloud pull error: {e}")

    if isinstance(cloud, dict) and len(cloud) > 0:
        # Preserve default admin fallback only if AuthManager defines it and sheet lacks admin
        merged = dict(cloud)
        if auth_manager is not None and hasattr(auth_manager, "_build_cloud_merged"):
            try:
                merged, _ = auth_manager._build_cloud_merged(cloud)
            except Exception:
                pass
        with _CLOUD_USERS_LOCK:
            _CLOUD_USERS_CACHE["users"] = merged
            _CLOUD_USERS_CACHE["fetched_at"] = time.time()
        if auth_manager is not None:
            try:
                auth_manager.users = dict(merged)
                auth_manager._cloud_loaded = True
            except Exception:
                pass
        return merged, True

    # Cloud temporarily unreachable: fall back to auth_manager's local memory without revoking
    if auth_manager is not None and isinstance(getattr(auth_manager, "users", None), dict) and auth_manager.users:
        return dict(auth_manager.users), False
    return None, False


def _lookup_user(users: Dict[str, Any], username: str) -> Optional[Dict[str, Any]]:
    target = str(username or "").strip().lower()
    if not target or not isinstance(users, dict):
        return None
    if target in users and isinstance(users[target], dict):
        return users[target]
    for k, v in users.items():
        if str(k).strip().lower() == target and isinstance(v, dict):
            return v
    return None


def verify_mobile_token(
    token: str,
    auth_manager,
    force_cloud: bool = True,
    max_age_sec: float = 20.0,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Validate a mobile persistent session token against the live user database.

    Returns:
        (user_dict, None) if valid.
        (None, "deleted" | "password_changed" | "invalid") if revoked or invalid.
        (None, "transient_error") if user store could not be loaded at all.
    """
    parsed = parse_mobile_token(token)
    if not parsed:
        return None, "invalid"

    uname = parsed["u"]
    token_ph = parsed["ph"]

    users, is_cloud = _refresh_users_snapshot(auth_manager, force=force_cloud, max_age_sec=max_age_sec)
    if not users:
        return None, "transient_error"

    record = _lookup_user(users, uname)
    if record is None:
        # Double-check freshly against cloud before revoking if we used cache
        if not force_cloud and is_cloud:
            users2, is_cloud2 = _refresh_users_snapshot(auth_manager, force=True)
            if users2 and is_cloud2:
                record = _lookup_user(users2, uname)
        if record is None:
            return None, "deleted"

    current_pw_hash = str(record.get("password", "") or "").strip()
    if current_pw_hash[:24] != token_ph:
        return None, "password_changed"

    user_copy = dict(record)
    user_copy["username"] = uname
    return user_copy, None


def validate_active_session(
    username: str,
    session_pw_hash: str,
    auth_manager,
    max_age_sec: float = 20.0,
) -> Tuple[bool, Optional[str], Optional[Dict[str, Any]]]:
    """Check whether a currently logged-in user is still valid in cloud AppUsers.

    Returns:
        (True, None, latest_user_or_none) if valid or if cloud is transiently unreachable.
        (False, "deleted" | "password_changed", None) if revoked by Admin.
    """
    uname = str(username or "").strip().lower()
    if not uname:
        return False, "deleted", None

    users, is_cloud = _refresh_users_snapshot(auth_manager, force=False, max_age_sec=max_age_sec)
    if not users or not is_cloud:
        # Never falsely log out users during transient Google Sheets outages
        return True, None, None

    record = _lookup_user(users, uname)
    if record is None:
        return False, "deleted", None

    current_pw_hash = str(record.get("password", "") or "").strip()
    expected = str(session_pw_hash or "").strip()
    if expected and current_pw_hash != expected:
        return False, "password_changed", None

    user_copy = dict(record)
    user_copy["username"] = uname
    return True, None, user_copy


def _get_flag(nat_name: str) -> str:
    nat_low = str(nat_name or "").lower().strip()
    for k, v in _FLAGS.items():
        if k in nat_low:
            return v
    return "🏁"


def _row_val(row_dict: Dict[str, Any], keywords: List[str], default: str = "---") -> str:
    for k, v in row_dict.items():
        k_clean = str(k).lower().strip()
        if any(kw.lower() in k_clean for kw in keywords):
            s = str(v).strip()
            if s and s.lower() not in ("nan", "none"):
                return s
    return default


def get_web_app_version() -> Dict[str, str]:
    """Compute a deterministic fingerprint of the deployed web app code (app.py + src/).

    Cached once per server process:
    - Identical across Streamlit Cloud sleep/wake cycles when code has NOT changed
      (so users never get false update notifications).
    - Changes automatically on EVERY web code update pushed to GitHub & deployed,
      triggering an instant update alert on logged-in mobile devices.
    """
    global _APP_VERSION_CACHE
    with _APP_VERSION_LOCK:
        if _APP_VERSION_CACHE is not None:
            return dict(_APP_VERSION_CACHE)

        base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

        # 1. Deterministic hash of web runtime code (app.py + src/**/*.py)
        hasher = hashlib.sha256()
        files_to_hash: List[str] = []
        app_py = os.path.join(base_dir, "app.py")
        if os.path.isfile(app_py):
            files_to_hash.append(app_py)
        src_dir = os.path.join(base_dir, "src")
        if os.path.isdir(src_dir):
            for dp, dnames, fnames in os.walk(src_dir):
                dnames[:] = sorted(d for d in dnames if d != "__pycache__")
                for fn in sorted(fnames):
                    if fn.endswith(".py"):
                        files_to_hash.append(os.path.join(dp, fn))
        for fp in files_to_hash:
            try:
                rel = os.path.relpath(fp, base_dir).replace("\\", "/")
                hasher.update(rel.encode("utf-8"))
                with open(fp, "rb") as f:
                    hasher.update(f.read())
            except Exception:
                pass
        code_sig = hasher.hexdigest()[:12]

        # 2. Best-effort git commit subject for human-readable update note (only if web code changed)
        commit_msg = ""
        commit_date = ""
        try:
            res = subprocess.run(
                ["git", "log", "-1", "--pretty=%s||%ci", "--", "app.py", "src"],
                cwd=base_dir,
                capture_output=True,
                text=True,
                timeout=3,
            )
            if res.returncode == 0 and res.stdout.strip():
                parts = res.stdout.strip().split("||", 1)
                commit_msg = parts[0].strip()[:120]
                if len(parts) > 1:
                    commit_date = parts[1].strip()[:16]
        except Exception:
            pass

        info = {
            "id": f"web_{code_sig}",
            "summary": commit_msg,
            "summary_en": translate_notification_value(commit_msg, default="") if commit_msg else "",
            "updated_at": commit_date,
        }
        _APP_VERSION_CACHE = info
        return dict(info)


def _saudi_time_hm() -> str:
    """Current Saudi Arabia (UTC+3, no DST) time as HH:MM."""
    return (datetime.now(timezone.utc) + timedelta(hours=3)).strftime("%H:%M")


def build_notification_snapshot(
    db_client,
    tail_limit: int = 5,
    lang: str = "ar",
    role: Any = "admin",
) -> Dict[str, Any]:
    """Build a compact JSON-serializable notification snapshot for Android devices.

    Each Android device compares row_index against its own saved watermark so every
    logged-in employee reliably receives every new worker & customer request alert
    without server-disk state conflicts. Also includes live web app version info so
    mobile users receive an instant notification whenever the web app is updated.

    Each worker/customer item carries both Arabic (title/body) and English
    (title_en/body_en) payloads so the Android app can render notifications in the
    currently selected UI language (``lang`` is also sent in the snapshot).

    When ``role`` is ``viewer``, customer/company names and customer mobile
    numbers are omitted from Arabic and English payloads; worker mobile numbers
    stay visible so viewers can copy them (used by the WebView bell too).
    """
    snapshot_lang = "en" if str(lang or "").strip().lower() == "en" else "ar"
    viewer = is_viewer_role(role)
    snap_time = _saudi_time_hm()
    snapshot: Dict[str, Any] = {
        "worker_count": -1,
        "cust_count": -1,
        "recent_workers": [],
        "recent_customers": [],
        "app_version": get_web_app_version(),
        "lang": snapshot_lang,
        "ts": int(time.time()),
    }
    if db_client is None:
        return snapshot

    # 1. Workers sheet
    try:
        df_workers = db_client.fetch_data(is_notif_check=True)
        w_count = len(df_workers) if df_workers is not None and not df_workers.empty else 0
        snapshot["worker_count"] = w_count
        if w_count > 0:
            start_idx = max(0, w_count - tail_limit)
            tail_df = df_workers.iloc[start_idx:]
            for offset, (_, row) in enumerate(tail_df.iterrows()):
                row_num = start_idx + offset + 1
                rd = row.to_dict()
                name = _row_val(rd, ["الاسم الكامل", "Full Name", "الاسم", "Name"])
                nat = _row_val(rd, ["الجنسية", "Nationality"])
                job = _row_val(rd, ["نوع العمل", "الوظيفة", "Which job", "Job"])
                loc = _row_val(rd, ["المدينة", "Location", "City"])
                phone = _row_val(rd, ["رقم الجوال", "Phone", "Mobile", "الهاتف"])
                flag = _get_flag(nat)
                texts = build_worker_notification_texts(
                    name=name,
                    nat=nat,
                    job=job,
                    loc=loc,
                    phone=phone,
                    flag=flag,
                    compact=True,
                    is_viewer=viewer,
                )
                sig = hashlib.md5(f"w|{row_num}|{name}|{phone}".encode("utf-8", errors="ignore")).hexdigest()[:12]
                details = build_row_details(rd, is_viewer=viewer, allow_viewer_phone=True)
                item_payload = {
                    "row_index": row_num,
                    "id": f"w_{row_num}_{sig}",
                    "title": texts["title_ar"],
                    "body": texts["body_ar"],
                    "title_en": texts["title_en"],
                    "body_en": texts["body_en"],
                    "type": "worker",
                    "time": snap_time,
                    "details": details,
                }
                phone_values = extract_phones_from_item({
                    "phone": phone,
                    "body": texts["body_ar"],
                    "body_en": texts["body_en"],
                    "details": details,
                })
                if phone_values:
                    item_payload["phone"] = phone_values[0]
                    item_payload["phones"] = phone_values
                snapshot["recent_workers"].append(item_payload)
    except Exception as e:
        print(f"[MOBILE_NOTIF] workers snapshot failed: {e}")

    # 2. Customer requests sheet
    try:
        df_cust = db_client.fetch_customer_requests(is_notif_check=True)
        c_count = len(df_cust) if df_cust is not None and not df_cust.empty else 0
        snapshot["cust_count"] = c_count
        if c_count > 0:
            start_idx = max(0, c_count - tail_limit)
            tail_df = df_cust.iloc[start_idx:]
            for offset, (_, row) in enumerate(tail_df.iterrows()):
                row_num = start_idx + offset + 1
                rd = row.to_dict()
                company = _row_val(rd, ["اسم الشركه", "المؤسسة", "Company", "الشركة", "شركه"])
                phone = _row_val(rd, ["رقم الجوال", "الموبيل", "Phone", "Mobile", "الهاتف", "الجوال"], "")
                nat = _row_val(rd, ["الجنسية المطلوبة", "الجنسية", "Nationality"])
                loc = _row_val(rd, ["موقع العمل", "الموقع", "Location", "المدينة"])
                salary = _row_val(rd, ["الراتب المتوقع", "الراتب", "Salary"])
                flag = _get_flag(nat)
                texts = build_customer_notification_texts(
                    company=company,
                    phone=phone,
                    nat=nat,
                    loc=loc,
                    salary=salary,
                    flag=flag,
                    compact=True,
                    is_viewer=viewer,
                )
                sig = hashlib.md5(f"c|{row_num}|{company}|{phone}".encode("utf-8", errors="ignore")).hexdigest()[:12]
                details = build_row_details(rd, is_viewer=viewer)
                item_payload = {
                    "row_index": row_num,
                    "id": f"c_{row_num}_{sig}",
                    "title": texts["title_ar"],
                    "body": texts["body_ar"],
                    "title_en": texts["title_en"],
                    "body_en": texts["body_en"],
                    "type": "customer",
                    "time": snap_time,
                    "details": details,
                }
                if not viewer:
                    phone_values = extract_phones_from_item({
                        "phone": phone,
                        "body": texts["body_ar"],
                        "body_en": texts["body_en"],
                        "details": details,
                    })
                    if phone_values:
                        item_payload["phone"] = phone_values[0]
                        item_payload["phones"] = phone_values
                snapshot["recent_customers"].append(item_payload)
    except Exception as e:
        print(f"[MOBILE_NOTIF] customers snapshot failed: {e}")

    return snapshot
