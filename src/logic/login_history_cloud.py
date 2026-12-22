"""Durable cloud persistence for the login history (fixes Streamlit Cloud sleep-reset bug).

Problem: Streamlit Community Cloud puts free apps to sleep after 12 hours
without traffic. Waking/redeploying the app reboots it from the Git repo,
wiping the ephemeral filesystem -- so login_history.json (employee login
times) was lost on every wake.

Fix (same pattern as users_cloud.py): mirror the login log to a hidden
"AppLoginHistory" worksheet inside the workers Google Spreadsheet (the
service account already has access via DBClient). The sheet is the source
of truth across restarts; login_history.json stays as a fast local cache.
A tiny meta worksheet ("AppLoginHistoryMeta") stores cleared_before_ts so
an intentional "clear history" is never undone by stale local/cloud rows
resurrecting after a restart.

Entry identity: session_id when present, otherwise username+ts (legacy
rows). Merging is a union: for the same entry the copy with the newest
activity (last_seen_ts / logout_ts) wins, so a logout recorded locally
beats a stale open cloud row and a heartbeat-reopened row beats a stale
auto-closed cloud row.

NOTE: background only, no UI. Failures are logged and retried by the
caller (app.py); login/logout themselves never block on the cloud except
for the explicit clear action.
"""

import json
import os
import threading
import time

WORKSHEET_TITLE = "AppLoginHistory"
META_WORKSHEET_TITLE = "AppLoginHistoryMeta"
HEADER = ["session_id", "username", "display_name", "role", "ts",
          "last_seen_ts", "date", "time", "logout_ts", "logout_date",
          "logout_time", "auto_closed"]

# Serializes pull/push/clear operations inside the process so concurrent
# sessions cannot interleave read-modify-write cycles on the cloud sheet.
LOGIN_CLOUD_LOCK = threading.RLock()

# Shared sync state for app.py (lives in this cached module, NOT in app.py,
# because Streamlit re-executes app.py in a fresh namespace on every rerun;
# values here survive across reruns in the same process).
CLOUD_SYNC_STATE = {
    "initial_done": False,
    "initial_running": False,
    "initial_attempt_ts": 0.0,
    "push_running": False,
    "pending_snapshot": None,
    "pending_cleared_before": 0.0,
    "cleared_before_ts": 0.0,
}
CLOUD_SYNC_LOCK = threading.Lock()

_RETRIES = 3


def _sheet_url():
    """Workers spreadsheet URL, with optional LOGIN_HISTORY_SHEET_URL override."""
    from src.data.db_client import WORKERS_SHEET_URL
    url = WORKERS_SHEET_URL
    try:
        import streamlit as st
        if hasattr(st, "secrets"):
            try:
                url = st.secrets.get("LOGIN_HISTORY_SHEET_URL", url)
            except Exception:
                pass
    except Exception:
        pass
    return os.environ.get("LOGIN_HISTORY_SHEET_URL", url)


def _get_sheet(title, header):
    """Returns the worksheet (created on first use). Raises on failure."""
    from src.data.db_client import DBClient
    db = DBClient()
    client = db.client
    if client is None:
        db.connect()
        client = db.client
    if client is None:
        raise RuntimeError("Google Sheets client unavailable")
    sh = client.open_by_url(_sheet_url())
    try:
        ws = sh.worksheet(title)
    except Exception:
        ws = sh.add_worksheet(title=title, rows=200, cols=len(header))
        ws.update(values=[header], range_name="A1")
    return ws


def _get_log_sheet():
    return _get_sheet(WORKSHEET_TITLE, HEADER)


def _get_meta_sheet():
    return _get_sheet(META_WORKSHEET_TITLE, ["key", "value"])


def _to_float(value):
    try:
        if value is None or value == "":
            return None
        return float(value)
    except Exception:
        return None


def _to_bool(value):
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "y")


def entry_key(entry):
    """Stable identity for a login entry (session_id, else username+ts)."""
    if not isinstance(entry, dict):
        return ""
    sid = str(entry.get("session_id") or "").strip()
    if sid:
        return f"s:{sid}"
    ts = _to_float(entry.get("ts"))
    uname = str(entry.get("username") or "").strip().lower()
    ts_part = repr(ts) if ts is not None else str(entry.get("ts") or "")
    return f"l:{uname}:{ts_part}"


def _activity_ts(entry):
    """Newest activity timestamp of an entry (for picking the freshest copy)."""
    vals = [0.0]
    for field in ("last_seen_ts", "logout_ts", "ts"):
        v = _to_float(entry.get(field)) if isinstance(entry, dict) else None
        if v is not None:
            vals.append(v)
    return max(vals)


def _pick_winner(current, candidate):
    """Returns the fresher of two entries for the same key (fills blanks)."""
    if not isinstance(current, dict):
        return candidate
    cur_act = _activity_ts(current)
    cand_act = _activity_ts(candidate)
    winner, loser = current, candidate
    if cand_act > cur_act:
        winner, loser = candidate, current
    elif cand_act == cur_act:
        # Tie: prefer the copy that knows it logged out.
        if candidate.get("logout_ts") is not None and current.get("logout_ts") is None:
            winner, loser = candidate, current
    merged = dict(winner)
    for k, v in (loser or {}).items():
        if merged.get(k) in (None, "") and v not in (None, ""):
            merged[k] = v
    return merged


def merge_login_logs(first, second, cleared_before_ts=0.0):
    """Union of two login logs, oldest first.

    Entries at or before cleared_before_ts (an intentional history clear)
    are discarded so they cannot resurrect after a restart.
    """
    cleared = _to_float(cleared_before_ts) or 0.0
    by_key = {}
    orderless = []
    for source in (first, second):
        for entry in (source or []):
            if not isinstance(entry, dict) or not entry.get("username"):
                continue
            if cleared > 0:
                ts_val = _to_float(entry.get("ts"))
                if ts_val is not None and ts_val <= cleared:
                    continue
            key = entry_key(entry)
            if not key:
                orderless.append(entry)
            elif key in by_key:
                by_key[key] = _pick_winner(by_key[key], entry)
            else:
                by_key[key] = dict(entry)
    merged = list(by_key.values()) + orderless
    merged.sort(key=lambda e: (_to_float(e.get("ts")) or 0.0,
                               str(e.get("username") or "")))
    return merged


def _entry_to_row(entry):
    def num(v):
        f = _to_float(v)
        return "" if f is None else repr(f)

    return [
        str(entry.get("session_id") or ""),
        str(entry.get("username") or ""),
        str(entry.get("display_name") or ""),
        str(entry.get("role") or ""),
        num(entry.get("ts")),
        num(entry.get("last_seen_ts")),
        str(entry.get("date") or ""),
        str(entry.get("time") or ""),
        num(entry.get("logout_ts")),
        str(entry.get("logout_date") or ""),
        str(entry.get("logout_time") or ""),
        "1" if entry.get("auto_closed") else "0",
    ]


def _row_to_entry(row, idx):
    def col(name):
        i = idx.get(name)
        return str(row[i]).strip() if i is not None and i < len(row) else ""

    entry = {
        "username": col("username"),
        "display_name": col("display_name"),
        "role": col("role"),
        "ts": _to_float(col("ts")),
        "last_seen_ts": _to_float(col("last_seen_ts")),
        "date": col("date"),
        "time": col("time"),
        "logout_ts": _to_float(col("logout_ts")),
        "logout_date": col("logout_date") or None,
        "logout_time": col("logout_time") or None,
        "auto_closed": _to_bool(col("auto_closed")),
    }
    sid = col("session_id")
    if sid:
        entry["session_id"] = sid
    if entry["ts"] is None:
        entry["ts"] = 0.0
    if entry["last_seen_ts"] is None:
        entry.pop("last_seen_ts")
    return entry


def _read_cleared_before_unlocked():
    try:
        ws = _get_meta_sheet()
        values = ws.get_all_values()
    except Exception:
        return 0.0
    for row in values or []:
        if row and str(row[0]).strip() == "cleared_before_ts" and len(row) > 1:
            return _to_float(row[1]) or 0.0
    return 0.0


def _write_cleared_before_unlocked(cleared_before_ts):
    ws = _get_meta_sheet()
    ws.update(values=[["key", "value"],
                      ["cleared_before_ts", repr(float(cleared_before_ts))]],
              range_name="A1")


def _pull_unlocked():
    """Returns (log, cleared_before_ts). Raises on failure."""
    ws = _get_log_sheet()
    values = ws.get_all_values()
    log = []
    if values and len(values) >= 2:
        header = [str(h).strip() for h in values[0]]
        idx = {h: i for i, h in enumerate(header)}
        for row in values[1:]:
            if not row or not any(str(c).strip() for c in row):
                continue
            entry = _row_to_entry(row, idx)
            if entry.get("username"):
                log.append(entry)
    return log, _read_cleared_before_unlocked()


def _write_log_unlocked(entries, old_len=None):
    """Rewrites the cloud sheet with entries (header kept). Raises on failure."""
    ws = _get_log_sheet()
    if old_len is None:
        old_len = len(ws.get_all_values())
    rows = [HEADER] + [_entry_to_row(e) for e in (entries or [])]
    if len(rows) > ws.row_count:
        ws.add_rows(len(rows) - ws.row_count)
    if len(HEADER) > ws.col_count:
        ws.add_cols(len(HEADER) - ws.col_count)
    # Write new rows over the top first, then clear any leftover tail, so a
    # concurrent pull never sees an empty sheet (same trick as push_users).
    ws.update(values=rows, range_name="A1")
    if old_len and old_len > len(rows):
        ws.batch_clear([f"A{len(rows) + 1}:L{old_len}"])


def pull_login_history():
    """Reads the cloud log. Returns (log, cleared_before_ts) or (None, 0.0)."""
    with LOGIN_CLOUD_LOCK:
        try:
            return _pull_unlocked()
        except Exception as e:
            print(f"[LOGIN_CLOUD] pull failed: {e}")
            return None, 0.0


def sync_login_history(local_log, cleared_before_ts=0.0):
    """Pulls the cloud log, merges it with local_log, writes the union back.

    Returns the merged log, or None on failure (caller should retry later).
    Merging before writing guarantees a stale local snapshot can never
    clobber newer cloud entries or resurrect cleared ones.
    """
    with LOGIN_CLOUD_LOCK:
        last_err = None
        for attempt in range(_RETRIES):
            try:
                cloud_log, cloud_cleared = _pull_unlocked()
                marker = max(_to_float(cloud_cleared) or 0.0,
                             _to_float(cleared_before_ts) or 0.0)
                merged = merge_login_logs(local_log or [], cloud_log, marker)
                # Reuse the pulled length so the tail-clear needs no re-read.
                _write_log_unlocked(merged, old_len=len(cloud_log) + 1)
                if marker > 0:
                    _write_cleared_before_unlocked(marker)
                return merged
            except Exception as e:
                last_err = e
                if attempt < _RETRIES - 1:
                    time.sleep(1.5 * (attempt + 1))
        print(f"[LOGIN_CLOUD] sync failed: {last_err}")
        return None


def clear_login_history_cloud(cleared_before_ts):
    """Empties the cloud log and records the clear marker. Returns success."""
    with LOGIN_CLOUD_LOCK:
        last_err = None
        for attempt in range(_RETRIES):
            try:
                _write_log_unlocked([])
                _write_cleared_before_unlocked(float(cleared_before_ts))
                return True
            except Exception as e:
                last_err = e
                if attempt < _RETRIES - 1:
                    time.sleep(1.5 * (attempt + 1))
        print(f"[LOGIN_CLOUD] clear failed: {last_err}")
        return False
