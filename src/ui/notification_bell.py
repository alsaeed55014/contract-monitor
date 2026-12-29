# -*- coding: utf-8 -*-
"""Reliable in-app notification bell widget for Web + Android WebView.

The bell is rendered with a small self-contained JS controller injected via
``st.html(..., unsafe_allow_javascript=True)`` (main document execution).
It has two data sources:

* New Android APK: native SharedPreferences inbox (populated by
  NotificationHelper.processSnapshot whenever a native alert fires, even while
  the app is closed). Exposed through ``AndroidBridge.getNotificationInbox()``.
* Web / older APK fallback: notifications passed from Python (current session
  alerts + recent snapshot items) filtered with localStorage read/cleared ids.
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, Iterable, List, Optional

_UI_DIR = os.path.dirname(os.path.abspath(__file__))
_CSS_PATH = os.path.join(_UI_DIR, "notification_bell.css")
_JS_PATH = os.path.join(_UI_DIR, "notification_bell.js")
_ASSET_CACHE: Dict[str, str] = {}


def _read_asset(path: str) -> str:
    if path not in _ASSET_CACHE:
        with open(path, "r", encoding="utf-8") as fh:
            _ASSET_CACHE[path] = fh.read()
    return _ASSET_CACHE[path]


def bell_slot_html() -> str:
    """Placeholder element placed in the banner column (same spot as old bell)."""
    return '<div id="pls-bell-slot" class="pls-bell-slot"></div>'


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _strip_duplicate_title(title: str, body: str) -> str:
    t = _clean_text(title)
    b = _clean_text(body)
    if t and b.startswith(t):
        rest = b[len(t):].lstrip("\r\n")
        if rest or b == t:
            return rest
    return b


def normalize_session_notifications(raw_items: Iterable[Any]) -> List[Dict[str, str]]:
    """Normalize session_state.notifications entries into the widget schema."""
    out: List[Dict[str, str]] = []
    for item in raw_items or []:
        if not isinstance(item, dict):
            continue
        title_ar = _clean_text(item.get("title") or item.get("title_ar"))
        title_en = _clean_text(item.get("title_en")) or title_ar
        body_ar_raw = item.get("msg")
        if body_ar_raw is None:
            body_ar_raw = item.get("body")
        if body_ar_raw is None:
            body_ar_raw = item.get("body_ar")
        body_en_raw = item.get("msg_en")
        if body_en_raw is None:
            body_en_raw = item.get("body_en")
        if body_en_raw is None:
            body_en_raw = body_ar_raw
        out.append({
            "id": _clean_text(item.get("id")),
            "title": title_ar,
            "body": _strip_duplicate_title(title_ar, body_ar_raw),
            "title_en": title_en,
            "body_en": _strip_duplicate_title(title_en, body_en_raw),
            "time": _clean_text(item.get("time")),
            "type": _clean_text(item.get("type")),
        })
    return out


def normalize_snapshot_notifications(raw_items: Iterable[Any]) -> List[Dict[str, str]]:
    """Normalize snapshot recent_workers / recent_customers entries."""
    out: List[Dict[str, str]] = []
    for item in raw_items or []:
        if not isinstance(item, dict):
            continue
        title_ar = _clean_text(item.get("title"))
        title_en = _clean_text(item.get("title_en")) or title_ar
        body_ar = _clean_text(item.get("body"))
        body_en = _clean_text(item.get("body_en")) or body_ar
        out.append({
            "id": _clean_text(item.get("id")),
            "title": title_ar,
            "body": body_ar,
            "title_en": title_en,
            "body_en": body_en,
            "time": _clean_text(item.get("time")),
            "type": _clean_text(item.get("type")),
        })
    return out


def notifications_from_snapshot(snapshot: Optional[Dict[str, Any]]) -> List[Dict[str, str]]:
    """Build newest-first fallback list from a mobile notification snapshot."""
    if not isinstance(snapshot, dict):
        return []
    workers = normalize_snapshot_notifications(snapshot.get("recent_workers") or [])
    customers = normalize_snapshot_notifications(snapshot.get("recent_customers") or [])
    return list(reversed(workers)) + list(reversed(customers))


def build_bell_payload(
    lang: str,
    session_notifications: Optional[Iterable[Any]] = None,
    snapshot_notifications: Optional[Iterable[Any]] = None,
) -> Dict[str, Any]:
    return {
        "lang": "en" if str(lang or "").strip().lower() == "en" else "ar",
        "session": normalize_session_notifications(session_notifications or []),
        "recent": normalize_snapshot_notifications(snapshot_notifications or []),
    }


def _json_for_script(obj: Any) -> str:
    return (
        json.dumps(obj, ensure_ascii=False)
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def render_notification_bell(
    lang: str,
    session_notifications: Optional[Iterable[Any]] = None,
    snapshot_notifications: Optional[Iterable[Any]] = None,
) -> None:
    """Inject the bell CSS + JS controller once per top-banner render."""
    import streamlit as st

    payload = build_bell_payload(lang, session_notifications, snapshot_notifications)
    css = _read_asset(_CSS_PATH)
    js = _read_asset(_JS_PATH)
    st.markdown(f"<style>{css}</style>", unsafe_allow_html=True)
    st.html(
        f"<script>{js}</script>"
        f"<script>window.PLSBell && window.PLSBell._boot({_json_for_script(payload)});</script>",
        unsafe_allow_javascript=True,
    )


def emit_notification_bell_update(
    lang: str,
    session_notifications: Optional[Iterable[Any]] = None,
    snapshot_notifications: Optional[Iterable[Any]] = None,
) -> None:
    """Push fresh fallback data to an already-mounted bell (every monitor tick)."""
    import streamlit as st

    payload = build_bell_payload(lang, session_notifications, snapshot_notifications)
    st.html(
        "<script>(function(){try{var b=window.PLSBell;"
        f"if(b&&typeof b.setData==='function'){{b.setData({_json_for_script(payload)});}}"
        "}catch(e){}})();</script>",
        unsafe_allow_javascript=True,
    )
