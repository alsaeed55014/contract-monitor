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


def normalize_phone_candidates(raw: Any) -> List[str]:
    """Extract and normalize every valid phone number from a text fragment.

    Returns copy/dial friendly numbers (digits, optionally prefixed by ``+``)
    in the order they appear in the text.
    """
    text = normalize_arabic_digits(raw)
    if not text.strip():
        return []
    # Spreadsheet cells sometimes expose numeric mobile values as "050... .0".
    text = _FLOAT_SUFFIX_RE.sub("", text)
    out: List[str] = []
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
            out.append("+" + rest)
            continue
        if len(digits) > 15:
            continue
        # Leading zero lost by a numeric spreadsheet cell (Saudi 5XXXXXXXX).
        if len(digits) == 9 and digits.startswith("5"):
            out.append("0" + digits)
            continue
        out.append(digits)
    return out


def normalize_phone_candidate(raw: Any) -> str:
    """Extract and normalize the first valid phone number from a text fragment."""
    candidates = normalize_phone_candidates(raw)
    return candidates[0] if candidates else ""


def _phone_dedupe_key(phone: Any) -> str:
    """Canonical digits used to dedupe e.g. 050... and +96650... for WhatsApp."""
    digits = re.sub(r"\D", "", normalize_arabic_digits(phone))
    if digits.startswith("00"):
        digits = digits[2:]
    if len(digits) == 10 and digits.startswith("05"):
        return "966" + digits[1:]
    if len(digits) == 9 and digits.startswith("5"):
        return "966" + digits
    return digits


def _add_unique_phone(out: List[str], seen: set, phone: Any) -> None:
    value = normalize_phone_candidate(phone) or str(phone or "").strip()
    if not value:
        return
    key = _phone_dedupe_key(value)
    if not key or key in seen:
        return
    seen.add(key)
    out.append(value)


def _strict_mobiles_from_text(text: Any) -> List[str]:
    normalized = normalize_arabic_digits(text)
    out: List[str] = []
    for match in _STRICT_MOBILE_RE.finditer(normalized):
        phone = normalize_phone_candidate(match.group(0))
        if phone:
            out.append(phone)
    return out


def _strict_mobile_from_text(text: Any) -> str:
    mobiles = _strict_mobiles_from_text(text)
    return mobiles[0] if mobiles else ""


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


def extract_phones(
    explicit: Any = "",
    texts: Iterable[Any] = (),
    details: Any = None,
) -> List[str]:
    """Extract all unique phone numbers from an explicit field, bodies, details."""
    out: List[str] = []
    seen: set = set()

    def add_candidates(raw: Any) -> None:
        for candidate in normalize_phone_candidates(raw):
            _add_unique_phone(out, seen, candidate)

    # 1) Explicit field(s) — may itself contain more than one number.
    add_candidates(explicit)

    text_list: List[str] = []
    for value in texts or ():
        if value is None:
            continue
        text = str(value).strip()
        if text:
            text_list.append(text)

    # 2) Explicitly labeled lines (or lines marked with 📱) in bodies/titles.
    for text in text_list:
        for line in text.splitlines():
            if "📱" in line or has_phone_label(line):
                for candidate in _strict_mobiles_from_text(line):
                    _add_unique_phone(out, seen, candidate)
                add_candidates(line)

    # 3) Detail cells whose label is a phone/mobile/WhatsApp field.
    for cell in _iter_detail_cells(details):
        label = cell.get("label") or cell.get("label_ar") or cell.get("key") or ""
        label_en = cell.get("label_en") or ""
        if has_phone_label(label) or has_phone_label(label_en):
            for key in ("value", "value_en"):
                add_candidates(cell.get(key))

    # 4) Conservative fallbacks for recognizable mobiles in unlabeled values.
    for text in text_list:
        for candidate in _strict_mobiles_from_text(text):
            _add_unique_phone(out, seen, candidate)
    for cell in _iter_detail_cells(details):
        for key in ("value", "value_en"):
            for candidate in _strict_mobiles_from_text(cell.get(key)):
                _add_unique_phone(out, seen, candidate)

    return out


def extract_phone(
    explicit: Any = "",
    texts: Iterable[Any] = (),
    details: Any = None,
) -> str:
    """Extract the primary phone number from an explicit field, bodies, or details."""
    phones = extract_phones(explicit=explicit, texts=texts, details=details)
    return phones[0] if phones else ""


def extract_phones_from_item(item: Any) -> List[str]:
    """Extract all unique phone numbers from a normalized/bilingual notification item."""
    if not isinstance(item, dict):
        return []
    out: List[str] = []
    seen: set = set()

    def add_raw(raw: Any) -> None:
        for candidate in normalize_phone_candidates(raw):
            _add_unique_phone(out, seen, candidate)

    for key in ("phones", "phone"):
        raw = item.get(key)
        if isinstance(raw, (list, tuple)):
            for value in raw:
                add_raw(value)
        elif raw:
            add_raw(raw)

    texts: List[Any] = []
    for key in ("body", "msg", "body_ar", "body_en", "msg_en", "title", "title_en"):
        value = item.get(key)
        if value:
            texts.append(value)
    for candidate in extract_phones(texts=texts, details=item.get("details")):
        _add_unique_phone(out, seen, candidate)
    return out


def extract_phone_from_item(item: Any) -> str:
    """Extract the primary phone number from a normalized/bilingual notification item."""
    phones = extract_phones_from_item(item)
    return phones[0] if phones else ""
