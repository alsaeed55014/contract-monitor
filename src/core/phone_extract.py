# -*- coding: utf-8 -*-
"""Deterministic mobile-number extraction for notifications.

This module is intentionally local (no network) and side-effect free. It is
used to expose a usable phone action (copy / call / WhatsApp) when a
notification contains a mobile number. Callers are responsible for removing
restricted fields for viewer accounts BEFORE calling these helpers.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, Iterator, List

_AR_DIGITS = "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹"
_ASCII_DIGITS = "01234567890123456789"
_DIGIT_TRANS = str.maketrans(_AR_DIGITS, _ASCII_DIGITS)

# Phone-related labels (Arabic + English). Arabic is normalized before matching
# so hamza/taa-marbuta/yaa variants and diacritics do not break detection.
_PHONE_LABEL_RE = re.compile(
    r"(?:phone|mobile|telephone|whatsapp|contact\s*number|\btel\b|\bcell\b|"
    r"جوال|موبايل|موبيل|هاتف|تليفون|تلفون|واتساب)",
    re.IGNORECASE,
)

# A candidate phone token: optional +/00 prefix followed by 7..15 digits with
# light formatting separators (spaces, dashes, dots, parentheses).
_CANDIDATE_RE = re.compile(r"(?:\+|00)?\d(?:[\s().\-]{0,2}\d){6,14}(?!\d)")

# Fallback for unlabeled body text: only match recognizable mobile patterns
# (05XXXXXXXX, +9665XXXXXXXX, 009665XXXXXXXX) to avoid grabbing salaries, dates,
# IDs or row numbers.
_STRICT_MOBILE_RE = re.compile(
    r"(?<!\d)(?:(?:\+|00)966[\s\-]?5|05)[\s\-]?\d(?:[\s\-]?\d){7}(?!\d)"
)

_FLOAT_SUFFIX_RE = re.compile(r"(?<=\d)\.0(?!\d)")
_DATE_TOKEN_RE = re.compile(
    r"^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}$|^\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}$"
)


def normalize_arabic_digits(value: Any) -> str:
    """Convert Arabic-Indic/Persian digits to ASCII while preserving other chars."""
    if value is None:
        return ""
    return str(value).translate(_DIGIT_TRANS)


def _normalize_label(value: Any) -> str:
    s = normalize_arabic_digits(value).lower()
    s = (
        s.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
        .replace("ة", "ه").replace("ى", "ي")
    )
    return re.sub(r"[\u064B-\u065F\u0670\u0640]", "", s)


def has_phone_label(value: Any) -> bool:
    """True when a line/cell label refers to a phone/mobile/WhatsApp field."""
    raw = str(value or "").strip()
    if not raw:
        return False
    return bool(_PHONE_LABEL_RE.search(raw) or _PHONE_LABEL_RE.search(_normalize_label(raw)))


def normalize_phone_candidate(raw: Any) -> str:
    """Extract and normalize the first valid phone number from a text fragment.

    Returns a copy/dial friendly number (digits, optionally prefixed by ``+``)
    or ``""`` when no plausible phone number exists.
    """
    text = normalize_arabic_digits(raw)
    if not text.strip():
        return ""
    # Spreadsheet cells sometimes expose numeric mobile values as "050... .0".
    text = _FLOAT_SUFFIX_RE.sub("", text)
    for match in _CANDIDATE_RE.finditer(text):
        token = match.group(0).strip()
        if _DATE_TOKEN_RE.match(token):
            continue
        digits = re.sub(r"\D", "", token)
        if not digits or len(digits) < 7 or len(digits) > 17:
            continue
        if set(digits) <= {"0"}:
            continue
        if token.startswith("+") or digits.startswith("00"):
            rest = digits[2:] if digits.startswith("00") else digits
            if len(rest) < 7 or len(rest) > 15:
                continue
            return "+" + rest
        if len(digits) > 15:
            continue
        # Leading zero lost by a numeric spreadsheet cell (Saudi 5XXXXXXXX).
        if len(digits) == 9 and digits.startswith("5"):
            return "0" + digits
        return digits
    return ""


def _strict_mobile_from_text(text: Any) -> str:
    normalized = normalize_arabic_digits(text)
    for match in _STRICT_MOBILE_RE.finditer(normalized):
        phone = normalize_phone_candidate(match.group(0))
        if phone:
            return phone
    return ""


def _iter_detail_cells(details: Any) -> Iterator[Dict[str, Any]]:
    if details is None:
        return
    if isinstance(details, dict):
        if any(k in details for k in ("label", "label_ar", "label_en", "value", "value_en")):
            yield details
            return
        for key, value in details.items():
            yield {"label": str(key or ""), "value": value}
        return
    if not isinstance(details, (list, tuple)):
        return
    for cell in details:
        if isinstance(cell, dict):
            yield cell
        elif isinstance(cell, (list, tuple)) and len(cell) >= 2:
            yield {"label": cell[0], "value": cell[1]}


def extract_phone(
    explicit: Any = "",
    texts: Iterable[Any] = (),
    details: Any = None,
) -> str:
    """Extract a phone number from an explicit field, body texts, or detail cells."""
    phone = normalize_phone_candidate(explicit)
    if phone:
        return phone

    text_list: List[str] = []
    for value in texts or ():
        if value is None:
            continue
        text = str(value).strip()
        if text:
            text_list.append(text)

    # 1) Explicitly labeled lines (or lines marked with 📱) in bodies/titles.
    for text in text_list:
        for line in text.splitlines():
            if "📱" in line or has_phone_label(line):
                phone = _strict_mobile_from_text(line) or normalize_phone_candidate(line)
                if phone:
                    return phone

    # 2) Detail cells whose label is a phone/mobile/WhatsApp field.
    for cell in _iter_detail_cells(details):
        label = cell.get("label") or cell.get("label_ar") or cell.get("key") or ""
        label_en = cell.get("label_en") or ""
        if has_phone_label(label) or has_phone_label(label_en):
            for key in ("value", "value_en"):
                phone = normalize_phone_candidate(cell.get(key))
                if phone:
                    return phone

    # 3) Conservative fallback for unlabeled body text with a recognizable mobile.
    for text in text_list:
        phone = _strict_mobile_from_text(text)
        if phone:
            return phone
    return ""


def extract_phone_from_item(item: Any) -> str:
    """Extract a phone number from a normalized/bilingual notification item."""
    if not isinstance(item, dict):
        return ""
    texts: List[Any] = []
    for key in ("body", "msg", "body_ar", "body_en", "msg_en", "title", "title_en"):
        value = item.get(key)
        if value:
            texts.append(value)
    return extract_phone(
        explicit=item.get("phone"),
        texts=texts,
        details=item.get("details"),
    )
