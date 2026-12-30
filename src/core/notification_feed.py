# -*- coding: utf-8 -*-
"""Persistent shared notification feed for web and mobile bell widgets.

Every new worker/customer row is converted once into a bilingual notification
record (with full table-row details) and stored in ``notification_state.json``.
All users read this same persistent feed, while each user's read/deleted ids
are isolated in their own scoped browser storage / Android preferences. This
means:

* Notifications survive logout/login, account switching, Streamlit reruns and
  process restarts (until the user manually deletes them).
* Clearing or deleting an alert for one account never hides/removes it for any
  other account.
* Viewer accounts still receive a role-sanitized copy via the bell layer; the
  raw feed is never sent straight to a viewer without filtering.

The feed intentionally stores stable row-based ids (``w_<row>_<sig>`` /
``c_<row>_<sig>``) matching the Android notification snapshot so the bell can
de-duplicate native inbox items and server feed items cleanly.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

try:
    from src.core.notification_l10n import (
        build_customer_notification_texts,
        build_row_details,
        build_worker_notification_texts,
    )
    from src.core.phone_extract import extract_phones_from_item
except ImportError:
    from core.notification_l10n import (
        build_customer_notification_texts,
        build_row_details,
        build_worker_notification_texts,
    )
    from core.phone_extract import extract_phones_from_item

FEED_VERSION = 2
MAX_FEED_ITEMS = 100
MAX_INITIAL_SEED_ITEMS = 5

_FEED_LOCK = threading.RLock()
_MEMORY_FALLBACK: Dict[str, Dict[str, Any]] = {}

_FLAGS = {
    "مصر": "🇪🇬", "مصري": "🇪🇬", "egypt": "🇪🇬",
    "السودان": "🇸🇩", "سوداني": "🇸🇩", "sudan": "🇸🇩",
    "باكستان": "🇵🇰", "باكستاني": "🇵🇰", "pakistan": "🇵🇰",
    "الهند": "🇮🇳", "هندي": "🇮🇳", "india": "🇮🇳",
    "اليمن": "🇾🇪", "يمني": "🇾🇪", "yemen": "🇾🇪",
    "بنجلاديش": "🇧🇩", "بنجالي": "🇧🇩", "bangladesh": "🇧🇩",
    "الفلبين": "🇵🇭", "فلبيني": "🇵🇭", "فلبينية": "🇵🇭",
    "philippines": "🇵🇭", "filipino": "🇵🇭",
    "كينيا": "🇰🇪", "كيني": "🇰🇪", "kenya": "🇰🇪",
    "أوغندا": "🇺🇬", "أوغندي": "🇺🇬", "uganda": "🇺🇬",
    "إثيوبيا": "🇪🇹", "إثيوبي": "🇪🇹", "ethiopia": "🇪🇹",
    "نيبال": "🇳🇵", "نيبالي": "🇳🇵", "nepal": "🇳🇵",
    "إندونيسيا": "🇮🇩", "إندونيسي": "🇮🇩", "indonesia": "🇮🇩",
}


def _now_saudi(now: Optional[datetime] = None) -> datetime:
    if now is not None:
        return now
    return datetime.now(timezone.utc) + timedelta(hours=3)


def _get_flag(nat_name: Any) -> str:
    nat_low = str(nat_name or "").lower().strip()
    for key, value in _FLAGS.items():
        if key in nat_low:
            return value
    return "🏁"


def _row_val(row_dict: Dict[str, Any], keywords: List[str], default: str = "---") -> str:
    for key, value in row_dict.items():
        key_clean = str(key).lower().strip()
        if any(kw.lower() in key_clean for kw in keywords):
            text = str(value).strip()
            if text and text.lower() not in ("nan", "none"):
                return text
    return default


def build_worker_feed_item(
    row_dict: Dict[str, Any],
    row_num: int,
    time_text: str,
    created_ts: int,
) -> Dict[str, Any]:
    """Build one persistent bilingual worker notification from a staff row."""
    rd = row_dict if isinstance(row_dict, dict) else {}
    name = _row_val(rd, ["الاسم الكامل", "Full Name", "الاسم", "Name"])
    nat = _row_val(rd, ["الجنسية", "Nationality"])
    job = _row_val(rd, ["نوع العمل", "الوظيفة", "Which job", "Job"])
    loc = _row_val(rd, ["المدينة", "Location", "City"])
    phone = _row_val(rd, ["رقم الجوال", "Phone", "Mobile", "الهاتف"])
    age = _row_val(rd, ["العمر", "Age"])
    religion = _row_val(rd, ["الديانة", "Religion"])
    flag = _get_flag(nat)

    # Keep the exact neutral (non-viewer) payload. Viewer filtering is applied
    # later per request in notification_bell.py / notification_bell.js.
    texts = build_worker_notification_texts(
        name=name,
        nat=nat,
        job=job,
        loc=loc,
        phone=phone,
        age=age,
        religion=religion,
        flag=flag,
        compact=False,
        is_viewer=False,
    )
    sig = hashlib.md5(
        f"w|{row_num}|{name}|{phone}".encode("utf-8", errors="ignore")
    ).hexdigest()[:12]
    details = build_row_details(rd, is_viewer=False)
    item = {
        "id": f"w_{row_num}_{sig}",
        "title": texts["title_ar"],
        "msg": f"{texts['title_ar']}\n{texts['body_ar']}",
        "title_en": texts["title_en"],
        "msg_en": f"{texts['title_en']}\n{texts['body_en']}",
        "time": time_text,
        "type": "worker",
        "created_ts": int(created_ts),
        "details": details,
    }
    phone_values = extract_phones_from_item({
        "phone": phone,
        "body": texts["body_ar"],
        "body_en": texts["body_en"],
        "details": details,
    })
    if phone_values:
        item["phone"] = phone_values[0]
        item["phones"] = phone_values
    return item


def build_customer_feed_item(
    row_dict: Dict[str, Any],
    row_num: int,
    time_text: str,
    created_ts: int,
) -> Dict[str, Any]:
    """Build one persistent bilingual customer-request notification."""
    rd = row_dict if isinstance(row_dict, dict) else {}
    company = _row_val(rd, ["اسم الشركه", "المؤسسة", "Company", "الشركة", "شركه"])
    pic = _row_val(
        rd,
        ["المسئول", "Contact Person", "Person in charge", "المسؤول"],
        "",
    )
    phone = _row_val(
        rd,
        ["رقم الجوال", "الموبيل", "Phone", "Mobile", "الهاتف", "الجوال"],
        "",
    )
    category = _row_val(rd, ["الفئة المطلوبة", "الجنس", "Gender", "الفئة"], "---")
    nat = _row_val(rd, ["الجنسية المطلوبة", "الجنسية", "Nationality"], "---")
    loc = _row_val(rd, ["موقع العمل", "الموقع", "Location", "المدينة"], "---")
    salary = _row_val(rd, ["الراتب المتوقع", "الراتب", "Salary", "Expected salary"], "---")
    exp = _row_val(rd, ["الخبرة", "Experience"], "---")
    contract = _row_val(rd, ["نوع العقد", "Contract Type"], "---")
    flag = _get_flag(nat)

    texts = build_customer_notification_texts(
        company=company,
        pic=pic,
        phone=phone,
        category=category,
        nat=nat,
        loc=loc,
        salary=salary,
        exp=exp,
        contract=contract,
        flag=flag,
        compact=False,
        is_viewer=False,
    )
    sig = hashlib.md5(
        f"c|{row_num}|{company}|{phone}".encode("utf-8", errors="ignore")
    ).hexdigest()[:12]
    details = build_row_details(rd, is_viewer=False)
    item = {
        "id": f"c_{row_num}_{sig}",
        "title": texts["title_ar"],
        "msg": f"{texts['title_ar']}\n{texts['body_ar']}",
        "title_en": texts["title_en"],
        "msg_en": f"{texts['title_en']}\n{texts['body_en']}",
        "time": time_text,
        "type": "customer",
        "created_ts": int(created_ts),
        "details": details,
    }
    phone_values = extract_phones_from_item({
        "phone": phone,
        "body": texts["body_ar"],
        "body_en": texts["body_en"],
        "details": details,
    })
    if phone_values:
        item["phone"] = phone_values[0]
        item["phones"] = phone_values
    return item


def _tail_items(
    df,
    kind: str,
    tail_n: int,
    time_text: str,
    created_ts: int,
) -> List[Dict[str, Any]]:
    if df is None or getattr(df, "empty", True) or tail_n <= 0:
        return []
    try:
        total = len(df)
    except Exception:
        return []
    if total <= 0:
        return []
    tail_n = max(0, min(int(tail_n), total))
    if tail_n <= 0:
        return []
    start_idx = total - tail_n
    items: List[Dict[str, Any]] = []
    tail_df = df.iloc[start_idx:]
    builder = build_worker_feed_item if kind == "worker" else build_customer_feed_item
    for offset, (_, row) in enumerate(tail_df.iterrows()):
        row_num = start_idx + offset + 1
        row_dict = row.to_dict() if hasattr(row, "to_dict") else dict(row)
        items.append(builder(row_dict, row_num, time_text, created_ts))
    return items


def _append_unique(
    feed: List[Dict[str, Any]],
    items: List[Dict[str, Any]],
) -> List[str]:
    existing_ids = {
        str(item.get("id", "") or "")
        for item in feed
        if isinstance(item, dict)
    }
    added: List[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        item_id = str(item.get("id", "") or "")
        if not item_id or item_id in existing_ids:
            continue
        feed.append(item)
        existing_ids.add(item_id)
        added.append(item_id)
    return added


def _read_state(state_file: str) -> Dict[str, Any]:
    try:
        if os.path.exists(state_file):
            with open(state_file, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                return loaded
    except Exception:
        pass
    fallback = _MEMORY_FALLBACK.get(os.path.abspath(state_file))
    if isinstance(fallback, dict):
        return dict(fallback)
    return {}


def _write_state(state_file: str, state: Dict[str, Any]) -> None:
    abs_path = os.path.abspath(state_file)
    try:
        parent = os.path.dirname(abs_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_file = f"{state_file}.tmp.{os.getpid()}.{threading.get_ident()}.{time.time_ns()}"
        with open(tmp_file, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False)
        os.replace(tmp_file, state_file)
        _MEMORY_FALLBACK.pop(abs_path, None)
    except Exception:
        # Writable disk expected in production; keep an in-process copy so
        # concurrent sessions still share the feed if a write ever fails.
        _MEMORY_FALLBACK[abs_path] = json.loads(json.dumps(state, ensure_ascii=False))


def _feed_from_state(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    raw_feed = state.get("feed")
    if not isinstance(raw_feed, list):
        return []
    feed: List[Dict[str, Any]] = []
    for item in raw_feed:
        if isinstance(item, dict) and str(item.get("id", "") or "").strip():
            feed.append(item)
    return feed


def get_notification_feed(state_file: str) -> List[Dict[str, Any]]:
    with _FEED_LOCK:
        state = _read_state(state_file)
        return _feed_from_state(state)


def update_notification_feed(
    state_file: str,
    df_workers,
    df_customers,
    now: Optional[datetime] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Update the shared persistent feed from live sheet data.

    Returns ``(feed, added_ids)`` where ``feed`` is chronological (oldest
    first, matching previous ``session_state.notifications`` order) and
    ``added_ids`` lists notifications newly added by this call.
    """
    with _FEED_LOCK:
        state = _read_state(state_file)
        now_dt = _now_saudi(now)
        time_text = now_dt.strftime("%H:%M")
        try:
            created_ts = int(now_dt.timestamp())
        except Exception:
            created_ts = int(time.time())

        current_worker_count = (
            len(df_workers)
            if df_workers is not None and not getattr(df_workers, "empty", True)
            else 0
        )
        current_cust_count = (
            len(df_customers)
            if df_customers is not None and not getattr(df_customers, "empty", True)
            else 0
        )

        feed = _feed_from_state(state)
        was_initialized = state.get("feed_version") == FEED_VERSION
        added: List[str] = []
        dirty = not was_initialized

        if not was_initialized:
            # One-time migration from older watermark-only state files:
            # expose the most recent record of each type (plus any rows added
            # after the old global watermark) so every account immediately
            # has the latest notification instead of an empty bell.
            old_worker = state.get("worker_count")
            old_cust = state.get("cust_count")

            def _seed_count(current: int, old_value: Any) -> int:
                if current <= 0:
                    return 0
                seed = 1
                try:
                    if isinstance(old_value, (int, float)) and old_value >= 0:
                        seed = max(1, current - int(old_value))
                except Exception:
                    seed = 1
                return max(1, min(seed, MAX_INITIAL_SEED_ITEMS, MAX_FEED_ITEMS, current))

            seed_workers = _seed_count(current_worker_count, old_worker)
            seed_customers = _seed_count(current_cust_count, old_cust)
            added.extend(_append_unique(
                feed,
                _tail_items(df_workers, "worker", seed_workers, time_text, created_ts),
            ))
            added.extend(_append_unique(
                feed,
                _tail_items(df_customers, "customer", seed_customers, time_text, created_ts),
            ))
        else:
            old_worker = state.get("worker_count")
            old_cust = state.get("cust_count")

            try:
                worker_delta = (
                    current_worker_count - int(old_worker)
                    if isinstance(old_worker, (int, float)) and old_worker >= 0
                    else 0
                )
            except Exception:
                worker_delta = 0
            try:
                cust_delta = (
                    current_cust_count - int(old_cust)
                    if isinstance(old_cust, (int, float)) and old_cust >= 0
                    else 0
                )
            except Exception:
                cust_delta = 0

            if worker_delta > 0:
                added.extend(_append_unique(
                    feed,
                    _tail_items(
                        df_workers,
                        "worker",
                        min(worker_delta, MAX_FEED_ITEMS),
                        time_text,
                        created_ts,
                    ),
                ))
            if cust_delta > 0:
                added.extend(_append_unique(
                    feed,
                    _tail_items(
                        df_customers,
                        "customer",
                        min(cust_delta, MAX_FEED_ITEMS),
                        time_text,
                        created_ts,
                    ),
                ))

        if len(feed) > MAX_FEED_ITEMS:
            feed = feed[-MAX_FEED_ITEMS:]
            dirty = True

        if (
            state.get("worker_count") != current_worker_count
            or state.get("cust_count") != current_cust_count
        ):
            dirty = True

        if added:
            dirty = True

        if dirty:
            state["feed"] = feed
            state["feed_version"] = FEED_VERSION
            state["worker_count"] = current_worker_count
            state["cust_count"] = current_cust_count
            state["last_check"] = now_dt.isoformat()
            _write_state(state_file, state)
        else:
            state["feed"] = feed

        return feed, added
