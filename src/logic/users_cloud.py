"""Durable cloud persistence for app users (fixes Streamlit Cloud sleep-reset bug).

Problem: Streamlit Community Cloud puts free apps to sleep after inactivity.
Waking the app reboots it from the Git repo, wiping the ephemeral filesystem.
Users are therefore mirrored to a hidden "AppUsers" worksheet inside the
workers Google Spreadsheet (the service account already has access to it via
DBClient). Local users.json stays as a fast cache; the sheet is the source
of truth across restarts. Avatars are synced too: uploads are compressed to a
small JPEG, and oversized legacy photos are shrunk before writing (Sheets
cells are limited to 50k characters).

NOTE: background only, no UI. The permissions page shows no banner/backup.
"""

import json
import threading
import time

WORKSHEET_TITLE = "AppUsers"
HEADER = ["username", "password", "role", "first_name_ar", "father_name_ar",
          "first_name_en", "father_name_en", "permissions", "updated_at", "avatar", "plain_password"]

# Google Sheets cell limit is 50,000 characters. Avatars are compressed on
# upload, and oversized legacy avatars are shrunk before syncing so they never
# break the whole users sync.
MAX_AVATAR_CHARS = 45000

# Serializes pull/push operations inside the process so concurrent sessions
# cannot interleave read-modify-write cycles on the users database.
USERS_LOCK = threading.RLock()


def _get_sheet():
    """Returns the AppUsers worksheet (created on first use). Raises on failure."""
    from src.data.db_client import DBClient, WORKERS_SHEET_URL
    import os
    # Optional override: dedicated spreadsheet for users (secret or env var)
    url = WORKERS_SHEET_URL
    try:
        import streamlit as st
        if hasattr(st, "secrets"):
            try:
                url = st.secrets.get("USERS_SHEET_URL", url)
            except Exception:
                pass
    except Exception:
        pass
    url = os.environ.get("USERS_SHEET_URL", url)
    db = DBClient()
    client = db.client
    if client is None:
        # الربط الكسول: إنشاء الاتصال عند أول استخدام فعلي (بعد إزالة connect() من __new__)
        db.connect()
        client = db.client
    if client is None:
        raise RuntimeError("Google Sheets client unavailable")
    sh = client.open_by_url(url)
    try:
        ws = sh.worksheet(WORKSHEET_TITLE)
    except Exception:
        ws = sh.add_worksheet(title=WORKSHEET_TITLE, rows=200, cols=len(HEADER))
        ws.update(values=[HEADER], range_name="A1")
    return ws


def pull_users():
    """Reads users from the cloud sheet. Returns dict or None on any failure."""
    with USERS_LOCK:
        try:
            ws = _get_sheet()
            values = ws.get_all_values()
            if not values or len(values) < 2:
                return {}
            header = [str(h).strip() for h in values[0]]
            idx = {h: i for i, h in enumerate(header)}
            users = {}
            for row in values[1:]:
                if not row or not str(row[0]).strip():
                    continue
                uname = str(row[0]).strip().lower()
                # Ignore duplicate leftover rows (first occurrence is the newest
                # because push_users writes new rows from the top then clears the tail).
                if uname in users:
                    continue

                def col(name):
                    i = idx.get(name)
                    return str(row[i]).strip() if i is not None and i < len(row) else ""

                try:
                    perms = json.loads(col("permissions") or "[]")
                    if not isinstance(perms, list):
                        perms = []
                except Exception:
                    perms = []
                users[uname] = {
                    "password": col("password"),
                    "role": col("role") or "viewer",
                    "first_name_ar": col("first_name_ar"),
                    "father_name_ar": col("father_name_ar"),
                    "first_name_en": col("first_name_en"),
                    "father_name_en": col("father_name_en"),
                    "permissions": perms,
                    "username": uname,
                }
                avatar = col("avatar")
                if avatar:
                    users[uname]["avatar"] = avatar
                plain_pw = col("plain_password")
                if plain_pw:
                    users[uname]["plain_password"] = plain_pw
            return users
        except Exception as e:
            print(f"[USERS_CLOUD] pull failed: {e}")
            return None


def _avatar_for_cloud(avatar):
    """Return an avatar that fits a Sheets cell, shrinking legacy oversized
    photos (kept in users.json) to a small JPEG before syncing."""
    avatar = str(avatar or "")
    if not avatar or len(avatar) <= MAX_AVATAR_CHARS:
        return avatar
    try:
        import base64
        import io
        from PIL import Image
        if not avatar.startswith("data:image/"):
            return ""
        _header, b64 = avatar.split(",", 1)
        img = Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB")
        w, h = img.size
        side = min(w, h)
        img = img.crop(((w - side) // 2, (h - side) // 2,
                        (w + side) // 2, (h + side) // 2))
        img = img.resize((256, 256), Image.LANCZOS)
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=78, optimize=True)
        compact = "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("utf-8")
        return compact if len(compact) <= MAX_AVATAR_CHARS else ""
    except Exception as e:
        print(f"[USERS_CLOUD] avatar compress skipped: {e}")
        return ""


def push_users(users):
    """Writes users (including compressed avatars) to the cloud sheet.

    New rows are written over the top of the sheet first and any leftover old
    rows are cleared afterwards (instead of clear-then-write), so a concurrent
    pull never sees an empty sheet. Retries transient API errors. Raises on
    final failure so callers can roll back instead of silently losing a change.
    """
    from datetime import datetime as _dt
    try:
        import pytz
        now_s = _dt.now(pytz.timezone("Asia/Riyadh")).strftime("%Y-%m-%d %H:%M")
    except Exception:
        now_s = _dt.now().strftime("%Y-%m-%d %H:%M")
    rows = [HEADER]
    for uname, u in (users or {}).items():
        if not isinstance(u, dict):
            continue
        avatar = _avatar_for_cloud(u.get("avatar"))
        rows.append([
            str(uname).lower().strip(),
            str(u.get("password", "")),
            str(u.get("role", "viewer")),
            str(u.get("first_name_ar", "")),
            str(u.get("father_name_ar", "")),
            str(u.get("first_name_en", "")),
            str(u.get("father_name_en", "")),
            json.dumps(u.get("permissions", []), ensure_ascii=False),
            now_s,
            avatar,
            str(u.get("plain_password", "")),
        ])

    with USERS_LOCK:
        last_err = None
        for attempt in range(3):
            try:
                ws = _get_sheet()
                old_values = ws.get_all_values()
                old_len = len(old_values)
                if len(rows) > ws.row_count:
                    ws.add_rows(len(rows) - ws.row_count)
                if len(HEADER) > ws.col_count:
                    ws.add_cols(len(HEADER) - ws.col_count)
                ws.update(values=rows, range_name="A1")
                if old_len > len(rows):
                    ws.batch_clear([f"A{len(rows) + 1}:K{old_len}"])
                return True
            except Exception as e:
                last_err = e
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
        print(f"[USERS_CLOUD] push failed: {last_err}")
        raise last_err
