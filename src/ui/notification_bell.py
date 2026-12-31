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
import re
from typing import Any, Dict, Iterable, List, Optional

try:
    from src.core.phone_extract import extract_phones_from_item, has_phone_label
except ImportError:
    from core.phone_extract import extract_phones_from_item, has_phone_label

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


def _arabic_l10n_helper(name: str):
    """Lazy import of shared local Arabic display helpers (no network)."""
    try:
        try:
            import src.core.arabic_l10n as _mod
        except ImportError:
            import core.arabic_l10n as _mod
        return getattr(_mod, name, None)
    except Exception:
        return None


def _strip_duplicate_title(title: str, body: str) -> str:
    t = _clean_text(title)
    b = _clean_text(body)
    if t and b.startswith(t):
        rest = b[len(t):].lstrip("\r\n")
        if rest or b == t:
            return rest
    return b


_VIEWER_HIDDEN_LINE_RE = re.compile(
    r"^(?:الشركة|المؤسسة|اسم المنشأة|company|institution|employer|establishment)"
    r"(?:\s|:|：|$)",
    re.IGNORECASE,
)

_VIEWER_PHONE_LINE_RE = re.compile(
    r"^(?:الجوال|جوال|رقم الجوال|الموبايل|موبايل|الموبيل|هاتف|الهاتف|رقم الهاتف|"
    r"تليفون|التليفون|تلفون|التلفون|واتساب|الواتساب|رقم الواتساب|"
    r"phone|mobile|telephone|whatsapp|contact\s*number|\btel\b|\bcell\b)"
    r"(?:\s|:|：|$)",
    re.IGNORECASE,
)

_VIEWER_HIDDEN_DETAIL_RE = re.compile(
    r"(?:company|institution|employer|establishment|sponsor|mobile|phone|telephone|whatsapp|"
    r"contact number|\btel\b|"
    r"شركه|شركة|مؤسسه|مؤسسة|منشاه|منشأة|كفيل|الكفيل|صاحب العمل|جوال|الجوال|موبايل|الموبايل|"
    r"موبيل|الموبيل|هاتف|الهاتف|تليفون|التليفون|تلفون|التلفون|واتساب)",
    re.IGNORECASE,
)


def _redact_viewer_body(body: str, allow_phone: bool = False) -> str:
    """Remove company/customer-mobile lines for viewers; keep worker mobile."""
    text = _clean_text(body)
    if not text:
        return ""
    kept: List[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if "🏢" in stripped:
            continue
        if not allow_phone and ("📱" in stripped or _VIEWER_PHONE_LINE_RE.match(stripped)):
            continue
        if _VIEWER_HIDDEN_LINE_RE.match(stripped):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def _is_restricted_detail_label(label: str) -> bool:
    raw = _clean_text(label)
    if not raw:
        return False
    normalized = (
        raw.lower()
        .replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
        .replace("ة", "ه").replace("ى", "ي")
    )
    return bool(
        _VIEWER_HIDDEN_DETAIL_RE.search(raw)
        or _VIEWER_HIDDEN_DETAIL_RE.search(normalized)
    )


def _sanitize_details(
    raw_details: Any,
    viewer: bool = False,
    allow_phone: bool = False,
) -> List[Dict[str, str]]:
    """Normalize detail cells and hide restricted fields for viewers.

    ``allow_phone`` keeps phone/mobile detail cells for viewers on worker
    notifications (while company/customer fields stay hidden).
    """
    if isinstance(raw_details, dict):
        cells: Iterable[Any] = [
            {"label": k, "value": v} for k, v in raw_details.items()
        ]
    elif isinstance(raw_details, (list, tuple)):
        cells = raw_details
    else:
        return []

    out: List[Dict[str, str]] = []
    for cell in cells:
        if isinstance(cell, dict):
            label = _clean_text(cell.get("label") or cell.get("label_ar") or cell.get("key"))
            label_en = _clean_text(cell.get("label_en")) or label
            value = _clean_text(cell.get("value"))
            value_en = _clean_text(cell.get("value_en")) or value
        elif isinstance(cell, (list, tuple)) and len(cell) >= 2:
            label = _clean_text(cell[0])
            label_en = label
            value = _clean_text(cell[1])
            value_en = value
        else:
            continue
        if not label or not value:
            continue
        if viewer and (
            _is_restricted_detail_label(label)
            or _is_restricted_detail_label(label_en)
        ):
            is_phone_label = has_phone_label(label) or has_phone_label(label_en)
            if not (allow_phone and is_phone_label):
                continue
        # Localize the Arabic display columns (also upgrades notifications that
        # were persisted before local Arabic normalization existed).  The
        # English columns (label_en / value_en) are preserved as-is.
        to_ar_label = _arabic_l10n_helper("to_arabic_label")
        to_ar_value = _arabic_l10n_helper("to_arabic_value")
        if callable(to_ar_label):
            try:
                label = to_ar_label(label) or label
            except Exception:
                pass
        if callable(to_ar_value):
            try:
                value = to_ar_value(value, label=label_en or label, use_online_fallback=True) or value
            except Exception:
                pass
        out.append({
            "label": label,
            "label_en": label_en,
            "value": value,
            "value_en": value_en,
        })
    return out


def normalize_session_notifications(
    raw_items: Iterable[Any],
    viewer: bool = False,
) -> List[Dict[str, Any]]:
    """Normalize session_state.notifications entries into the widget schema."""
    out: List[Dict[str, Any]] = []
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
        body_ar = _strip_duplicate_title(title_ar, body_ar_raw)
        body_en = _strip_duplicate_title(title_en, body_en_raw)
        to_ar_body = _arabic_l10n_helper("localize_arabic_body")
        if callable(to_ar_body):
            try:
                body_ar = to_ar_body(body_ar, use_online_fallback=True)
            except Exception:
                pass
        item_type = _clean_text(item.get("type")).lower()
        if not item_type:
            _id_low = _clean_text(item.get("id")).lower()
            if _id_low.startswith("w_"):
                item_type = "worker"
            elif _id_low.startswith("c_"):
                item_type = "customer"
        allow_viewer_phone = bool(viewer and item_type == "worker")
        details = _sanitize_details(
            item.get("details"),
            viewer=viewer,
            allow_phone=allow_viewer_phone,
        )
        phones = []
        if viewer:
            body_ar = _redact_viewer_body(body_ar, allow_phone=allow_viewer_phone)
            body_en = _redact_viewer_body(body_en, allow_phone=allow_viewer_phone)
        if not viewer or allow_viewer_phone:
            phones = extract_phones_from_item({
                "phones": item.get("phones"),
                "phone": item.get("phone"),
                "title": title_ar,
                "title_en": title_en,
                "body": body_ar,
                "body_en": body_en,
                "details": details,
            })
        normalized = {
            "id": _clean_text(item.get("id")),
            "title": title_ar,
            "body": body_ar,
            "title_en": title_en,
            "body_en": body_en,
            "time": _clean_text(item.get("time")),
            "type": _clean_text(item.get("type")),
            "details": details,
        }
        if phones:
            normalized["phone"] = phones[0]
            normalized["phones"] = phones
        out.append(normalized)
    return out


def normalize_snapshot_notifications(
    raw_items: Iterable[Any],
    viewer: bool = False,
) -> List[Dict[str, Any]]:
    """Normalize snapshot recent_workers / recent_customers entries."""
    out: List[Dict[str, Any]] = []
    for item in raw_items or []:
        if not isinstance(item, dict):
            continue
        title_ar = _clean_text(item.get("title"))
        title_en = _clean_text(item.get("title_en")) or title_ar
        body_ar = _clean_text(item.get("body"))
        body_en = _clean_text(item.get("body_en")) or body_ar
        to_ar_body = _arabic_l10n_helper("localize_arabic_body")
        if callable(to_ar_body):
            try:
                body_ar = to_ar_body(body_ar, use_online_fallback=True)
            except Exception:
                pass
        item_type = _clean_text(item.get("type")).lower()
        if not item_type:
            _id_low = _clean_text(item.get("id")).lower()
            if _id_low.startswith("w_"):
                item_type = "worker"
            elif _id_low.startswith("c_"):
                item_type = "customer"
        allow_viewer_phone = bool(viewer and item_type == "worker")
        details = _sanitize_details(
            item.get("details"),
            viewer=viewer,
            allow_phone=allow_viewer_phone,
        )
        phones = []
        if viewer:
            body_ar = _redact_viewer_body(body_ar, allow_phone=allow_viewer_phone)
            body_en = _redact_viewer_body(body_en, allow_phone=allow_viewer_phone)
        if not viewer or allow_viewer_phone:
            phones = extract_phones_from_item({
                "phones": item.get("phones"),
                "phone": item.get("phone"),
                "title": title_ar,
                "title_en": title_en,
                "body": body_ar,
                "body_en": body_en,
                "details": details,
            })
        normalized = {
            "id": _clean_text(item.get("id")),
            "title": title_ar,
            "body": body_ar,
            "title_en": title_en,
            "body_en": body_en,
            "time": _clean_text(item.get("time")),
            "type": _clean_text(item.get("type")),
            "details": details,
        }
        if phones:
            normalized["phone"] = phones[0]
            normalized["phones"] = phones
        out.append(normalized)
    return out


def notifications_from_snapshot(
    snapshot: Optional[Dict[str, Any]],
    viewer: bool = False,
) -> List[Dict[str, str]]:
    """Build newest-first fallback list from a mobile notification snapshot."""
    if not isinstance(snapshot, dict):
        return []
    workers = normalize_snapshot_notifications(snapshot.get("recent_workers") or [], viewer=viewer)
    customers = normalize_snapshot_notifications(snapshot.get("recent_customers") or [], viewer=viewer)
    return list(reversed(workers)) + list(reversed(customers))


def build_bell_payload(
    lang: str,
    session_notifications: Optional[Iterable[Any]] = None,
    snapshot_notifications: Optional[Iterable[Any]] = None,
    is_viewer: bool = False,
    user_scope: str = "",
) -> Dict[str, Any]:
    return {
        "lang": "en" if str(lang or "").strip().lower() == "en" else "ar",
        "viewer": bool(is_viewer),
        "scope": _clean_text(user_scope).lower(),
        "session": normalize_session_notifications(session_notifications or [], viewer=is_viewer),
        "recent": normalize_snapshot_notifications(snapshot_notifications or [], viewer=is_viewer),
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
    is_viewer: bool = False,
    user_scope: str = "",
) -> None:
    """Inject the bell CSS + JS controller once per top-banner render."""
    import streamlit as st

    payload = build_bell_payload(
        lang,
        session_notifications,
        snapshot_notifications,
        is_viewer=is_viewer,
        user_scope=user_scope,
    )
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
    is_viewer: bool = False,
    user_scope: str = "",
) -> None:
    """Push fresh fallback data to an already-mounted bell (every monitor tick)."""
    import streamlit as st

    payload = build_bell_payload(
        lang,
        session_notifications,
        snapshot_notifications,
        is_viewer=is_viewer,
        user_scope=user_scope,
    )
    st.html(
        "<script>(function(){try{var b=window.PLSBell;"
        f"if(b&&typeof b.setData==='function'){{b.setData({_json_for_script(payload)});}}"
        "}catch(e){}})();</script>",
        unsafe_allow_javascript=True,
    )
