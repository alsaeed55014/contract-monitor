"""
src/utils/search_utils.py
=========================
Shared normalization & matching helpers for phone-number queries and
Arabic/bilingual multi-word text searches across Order Processing,
Customer Database (WhatsApp Marketing), and SmartSearchEngine.
"""

import re
from src.utils.phone_utils import split_phone_numbers

# Invisible / directional Unicode control characters frequently injected when
# copying phone numbers or Arabic names from WhatsApp, iOS/Android Contacts, or web pages.
INVISIBLE_BIDI_RE = re.compile(r'[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\u061c]')

# Arabic diacritics (tashkeel), superscript alef, and tatweel (kashida)
ARABIC_MARKS_RE = re.compile(r'[\u064b-\u065f\u0670\u0640]')

_UNICODE_DIGITS_MAP = str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹', '01234567890123456789')
_ARABIC_CHAR_MAP = str.maketrans({
    'أ': 'ا',
    'إ': 'ا',
    'آ': 'ا',
    'ٱ': 'ا',
    'ة': 'ه',
    'ى': 'ي',
})


def strip_search_noise(text) -> str:
    """Remove invisible/Bidi characters and normalize Unicode spaces."""
    if text is None:
        return ""
    s = str(text)
    if s.lower() in ("nan", "none", "null"):
        return ""
    s = INVISIBLE_BIDI_RE.sub("", s)
    s = s.replace("\u00a0", " ").replace("\u2007", " ").replace("\u202f", " ")
    return " ".join(s.split()).strip()


def normalize_search_text(text) -> str:
    """Normalize Arabic/English text for resilient matching:
    - strips invisible Bidi characters, Arabic diacritics (tashkeel), and tatweel
    - unifies Alef variants (أ/إ/آ/ٱ -> ا), Taa Marbuta (ة -> ه), Alef Maksura (ى -> ي)
    - converts Arabic/Persian digits to Western digits and lowercases
    """
    s = strip_search_noise(text).translate(_UNICODE_DIGITS_MAP)
    if not s:
        return ""
    s = ARABIC_MARKS_RE.sub("", s)
    s = s.translate(_ARABIC_CHAR_MAP)
    return " ".join(s.lower().split())


def is_phone_search_query(query) -> bool:
    """Return True when a search query is a phone number, even with +966, spaces,
    dashes, parentheses, Arabic numerals, or invisible WhatsApp Bidi markers."""
    s = strip_search_noise(query).translate(_UNICODE_DIGITS_MAP)
    if not s:
        return False
    clean = re.sub(r'[\s\+\-\(\)\.\u00a0/\\]+', '', s)
    return clean.isdigit() and len(clean) >= 5


def normalize_phone_for_search(text) -> str:
    """Normalize phone numbers for matching (+966 55 515 5457 / 0555155457 -> 555155457)."""
    s = strip_search_noise(text).translate(_UNICODE_DIGITS_MAP)
    if not s:
        return ""
    # Strip trailing Excel/Google Sheets float suffix (.0) when entire cell is numeric
    s = re.sub(r'(?<=\d)\.0(?!\d)', '', s)
    digits = re.sub(r'\D', '', s)
    if not digits:
        return ""
    if digits.startswith('00'):
        digits = digits[2:]
    if digits.startswith('966'):
        digits = digits[3:]
    while digits.startswith('0'):
        digits = digits[1:]
    return digits


def phone_matches_query(cell_value, query) -> bool:
    """Match a phone cell (single, formatted, concatenated, or multi-number) against query."""
    q_norm = normalize_phone_for_search(query)
    q_digits = re.sub(r'\D', '', strip_search_noise(query).translate(_UNICODE_DIGITS_MAP))
    if not q_norm and not q_digits:
        return False

    cell_str = strip_search_noise(cell_value)
    if not cell_str:
        return False

    # 1) Check full normalized cell and raw digits
    cell_norm = normalize_phone_for_search(cell_str)
    if q_norm and q_norm in cell_norm:
        return True
    cell_digits = re.sub(r'\D', '', re.sub(r'(?<=\d)\.0(?!\d)', '', cell_str.translate(_UNICODE_DIGITS_MAP)))
    if q_digits and len(q_digits) >= 5 and q_digits in cell_digits:
        return True

    # 2) Check each split number inside multi-number or concatenated fields
    try:
        for cand in split_phone_numbers(cell_str):
            c_norm = normalize_phone_for_search(cand)
            if q_norm and q_norm in c_norm:
                return True
    except Exception:
        pass

    return False


def build_search_bundles(query: str, translator=None) -> list[list[str]]:
    """Analyze a query into word bundles with Bidi-noise removal and reliable fallback."""
    clean_q = strip_search_noise(query)
    if not clean_q:
        return []

    bundles = []
    if translator is not None:
        try:
            bundles = translator.analyze_query(clean_q) or []
        except Exception:
            bundles = []

    if not bundles:
        tokens = [tok for tok in re.split(r'[\s,،/\\|&+]+', clean_q) if len(tok) >= 2]
        bundles = [[tok] for tok in tokens] if tokens else [[clean_q]]

    return bundles


def _term_variants(syn: str) -> list[str]:
    """Generate safe Arabic normalized variants (including optional 'ال' prefix stripping)."""
    norm = normalize_search_text(syn)
    if not norm:
        return []
    variants = [norm]
    # Handle definite article mismatch: e.g., searching "العنزي" against "عنزي"
    if " " not in norm and norm.startswith("ال") and len(norm) > 4:
        variants.append(norm[2:])
    return variants


def bundles_match_text(query_bundles: list[list[str]], raw_search_text: str) -> bool:
    """Return True when EVERY bundle has at least one synonym matching normalized row text."""
    if not query_bundles:
        return True

    norm_text = normalize_search_text(raw_search_text)
    if not norm_text:
        return False
    norm_text_nospace = re.sub(r'[\s\-]+', '', norm_text)

    for bundle in query_bundles:
        bundle_terms = [t for syn in bundle for t in _term_variants(syn)]
        if not bundle_terms:
            continue
        matched = False
        for term in bundle_terms:
            if term in norm_text:
                matched = True
                break
            # Support spacing differences in compound names (e.g. "عبدالله" vs "عبد الله")
            term_nospace = re.sub(r'[\s\-]+', '', term)
            if len(term_nospace) >= 5 and term_nospace in norm_text_nospace:
                matched = True
                break
        if not matched:
            return False

    return True


def build_phone_searchable_tokens(raw_phone) -> str:
    """Produce normalized digit variants of a phone field for mixed text+phone queries."""
    s = strip_search_noise(raw_phone).translate(_UNICODE_DIGITS_MAP)
    if not s:
        return ""
    tokens = [s]
    s_no_dot = re.sub(r'(?<=\d)\.0(?!\d)', '', s)
    digits = re.sub(r'\D', '', s_no_dot)
    if digits:
        tokens.append(digits)
    norm = normalize_phone_for_search(s)
    if norm:
        tokens.append(norm)
        if len(norm) == 9 and norm.startswith("5"):
            tokens.append("0" + norm)
            tokens.append("966" + norm)
    return " ".join(dict.fromkeys(tokens))
