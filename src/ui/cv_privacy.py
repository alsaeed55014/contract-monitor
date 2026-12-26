import io
import os
import re
import json
import base64
import hashlib
import streamlit as st
from PIL import Image, ImageDraw, ImageFilter, ImageOps
import pdfplumber
import numpy as np

try:
    from src.core.i18n import t
except ImportError:
    from core.i18n import t

try:
    from src.core.activity_tracker import track_current_action
except Exception:
    def track_current_action(*args, **kwargs):
        return None

# python-docx (Word) support — optional, falls back gracefully
try:
    from docx import Document as DocxDocument
    DOCX_AVAILABLE = True
except ImportError:
    DocxDocument = None
    DOCX_AVAILABLE = False

# reportlab is available in this environment and used to render extracted
# docx text into a PDF so it can be cleaned & merged like a normal CV PDF.
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import cm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet

# PyMuPDF (fitz) is optional: guard the import
try:
    import fitz  # PyMuPDF
    FITZ_AVAILABLE = True
except ImportError:
    fitz = None
    FITZ_AVAILABLE = False

# Arabic text shaping & RTL support
try:
    import arabic_reshaper
    from bidi.algorithm import get_display
    BIDI_AVAILABLE = True
except ImportError:
    BIDI_AVAILABLE = False

try:
    from deep_translator import GoogleTranslator
    TRANSLATOR_AVAILABLE = True
except ImportError:
    TRANSLATOR_AVAILABLE = False

# Application Base Directory
BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# ── Background Template Keys ─────────────────────────────────────────────────
BG_KEYS = [
    'cv_bg_bytes', 'cv_bg_ext', 'cv_bg_name',
    'cv_bg_header_px', 'cv_bg_footer_px',
    'cv_bg_left_cm', 'cv_bg_right_cm',
    'cv_bg_cv_scale', 'cv_bg_cv_align',
]

# ── Persistent Letterhead Storage ────────────────────────────────────────────
# The chosen background is saved on disk so it stays active after closing and
# reopening the app (and across browser sessions), until "حذف الخلفية" is clicked.
CV_BG_DIR = os.path.join(BASE_DIR, "cv_background")
CV_BG_DATA_FILE = os.path.join(CV_BG_DIR, "letterhead.bin")
CV_BG_META_FILE = os.path.join(CV_BG_DIR, "letterhead.json")
_CV_BG_SETTING_KEYS = (
    'cv_bg_header_px', 'cv_bg_footer_px',
    'cv_bg_left_cm', 'cv_bg_right_cm',
    'cv_bg_cv_scale', 'cv_bg_cv_align',
)
_CV_BG_OUTPUT_KEYS = [
    'cv_merged_img_bytes', 'cv_merged_pdf_bytes', 'cv_merged_page_images',
    'cv_extracted_img_bytes', 'cv_extracted_pdf_bytes', 'cv_extracted_page_images',
]
_CV_BG_CLEAR_KEYS = BG_KEYS + list(_CV_BG_SETTING_KEYS) + _CV_BG_OUTPUT_KEYS + ['cv_bg_saved_sig']

# All CV-derived state (source file, cleaned text, merged/extracted outputs).
# Must be cleared whenever the uploaded CV changes or is removed, so results
# from a previous CV can never be reused for a different one. The letterhead
# background (BG_KEYS) is intentionally NOT part of this list.
CV_STATE_KEYS = [
    'cv_active_signature', 'cv_last_file_name', 'cv_file_name', 'cv_file_ext', 'cv_is_pdf',
    'cv_original_text', 'cv_cleaned_text', 'cv_phones_count', 'cv_emails_count',
    'cv_labels_count', 'cv_pdf_bytes', 'cv_cleaned_pdf_bytes',
    'cv_image_bytes', 'cv_cleaned_image_bytes', 'cv_image_boxes', 'cv_image_boxes_per_frame',
    'cv_detected_phones', 'cv_detected_emails', 'cv_ocr_done', 'cv_ocr_arabic_failed',
    'cv_merged_img_bytes', 'cv_merged_pdf_bytes', 'cv_merged_page_images',
    'cv_extracted_img_bytes', 'cv_extracted_pdf_bytes', 'cv_extracted_page_images',
]


def _cv_clear_cv_state():
    """Drop all state derived from the previously uploaded CV, keeping the background."""
    for k in CV_STATE_KEYS:
        st.session_state.pop(k, None)


def _cv_bg_signature():
    """Fingerprint of the active background file + its margin/display settings."""
    bg_bytes = st.session_state.get('cv_bg_bytes')
    if not bg_bytes:
        return None
    return {
        "name": st.session_state.get('cv_bg_name', ''),
        "ext": st.session_state.get('cv_bg_ext', ''),
        "size": len(bg_bytes),
        "sha1": hashlib.sha1(bg_bytes).hexdigest(),
        "settings": {k: st.session_state.get(k) for k in _CV_BG_SETTING_KEYS},
    }


def _cv_bg_load_persisted():
    """Load the disk-saved letterhead into session_state once per browser session."""
    if st.session_state.get('cv_bg_loaded_from_disk'):
        return
    st.session_state.cv_bg_loaded_from_disk = True
    if 'cv_bg_bytes' in st.session_state:
        return
    if not (os.path.isfile(CV_BG_DATA_FILE) and os.path.isfile(CV_BG_META_FILE)):
        return
    try:
        with open(CV_BG_META_FILE, 'r', encoding='utf-8') as f:
            meta = json.load(f)
        with open(CV_BG_DATA_FILE, 'rb') as f:
            raw = f.read()
        if not raw:
            return
        st.session_state.cv_bg_bytes = raw
        st.session_state.cv_bg_name = meta.get('name') or 'letterhead'
        st.session_state.cv_bg_ext = meta.get('ext') or 'pdf'
        settings = meta.get('settings') or {}
        for k, default in (
            ('cv_bg_header_px', 195), ('cv_bg_footer_px', 225),
            ('cv_bg_left_cm', 1.0), ('cv_bg_right_cm', 1.0),
            ('cv_bg_cv_scale', 1.0), ('cv_bg_cv_align', 'center'),
        ):
            st.session_state[k] = settings.get(k, default)
        st.session_state.cv_bg_saved_sig = meta.get('signature') or _cv_bg_signature()
    except Exception:
        # Ignore a damaged store; the UI stays usable and can accept a new upload.
        for k in _CV_BG_CLEAR_KEYS:
            st.session_state.pop(k, None)


def _cv_bg_save_persisted():
    """Write the active letterhead + settings to disk only when they change."""
    sig = _cv_bg_signature()
    if sig is None:
        return
    if (st.session_state.get('cv_bg_saved_sig') == sig
            and os.path.isfile(CV_BG_DATA_FILE)
            and os.path.isfile(CV_BG_META_FILE)):
        return
    try:
        os.makedirs(CV_BG_DIR, exist_ok=True)
        tmp_data = CV_BG_DATA_FILE + '.tmp'
        with open(tmp_data, 'wb') as f:
            f.write(st.session_state.cv_bg_bytes)
        os.replace(tmp_data, CV_BG_DATA_FILE)
        tmp_meta = CV_BG_META_FILE + '.tmp'
        with open(tmp_meta, 'w', encoding='utf-8') as f:
            json.dump(
                {"signature": sig, "settings": sig["settings"], "name": sig["name"], "ext": sig["ext"]},
                f, ensure_ascii=False, indent=2,
            )
        os.replace(tmp_meta, CV_BG_META_FILE)
        st.session_state.cv_bg_saved_sig = sig
    except OSError:
        st.warning("⚠️ " + ("تعذر حفظ الخلفية بشكل دائم على القرص." if st.session_state.get('lang') == 'ar' else "Could not persist the background to disk."))


def _cv_bg_clear_persisted():
    """Remove the saved letterhead from disk (only called by the remove button)."""
    for path in (CV_BG_DATA_FILE, CV_BG_META_FILE, CV_BG_DATA_FILE + '.tmp', CV_BG_META_FILE + '.tmp'):
        try:
            if os.path.isfile(path):
                os.remove(path)
        except OSError:
            pass
    st.session_state.cv_bg_saved_sig = None
    st.session_state.cv_bg_loaded_from_disk = True


# Supported Image Extensions
IMAGE_EXTS = ["jpg", "jpeg", "png", "webp", "bmp", "tiff", "jfif"]

# Supported Word Document Extensions (.doc binary and .docx Office Open XML)
DOC_EXTS = ["doc", "docx"]

# --- Patterns for Sensitive Data Detection ---
# Tolerates OCR quirks around '@' / '.' and invisible bidi marks in emails.
_EMAIL_BODY_PATTERN = (
    r'[A-Za-z0-9._%+\u200b-\u200f-]+[ \t]*@[ \t]*'
    r'[A-Za-z0-9\u200b-\u200f-]+(?:[ \t]*\.[ \t]*|[ \t]+)[A-Za-z]{2,}'
)
EMAIL_PATTERN = _EMAIL_BODY_PATTERN
_EMAIL_SEARCH_RE = re.compile(_EMAIL_BODY_PATTERN, re.IGNORECASE)

_OCR_INVISIBLE_RE = re.compile(r'[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]')


def _strip_ocr_invisible(text):
    """Remove bidi/zero-width characters that break contact-pattern matching."""
    return _OCR_INVISIBLE_RE.sub('', str(text or ''))


def _find_emails_in_text(text):
    """Return all email addresses in *text*, tolerating OCR spacing/bidi marks."""
    clean = _strip_ocr_invisible(text)
    return [m.group(0) for m in _EMAIL_SEARCH_RE.finditer(clean)]


def _find_phones_in_text(text):
    """Return all phone numbers in *text* using the shared OCR-friendly patterns."""
    clean = _strip_ocr_invisible(text)
    found = []
    for pattern in PHONE_PATTERNS:
        for match in re.findall(pattern, clean):
            if match not in found:
                found.append(match)
    return found

PHONE_PATTERNS = [
    # International with country code: +966547125873, +966 54 712 5873, +63 9...
    r'\+\d{1,4}[\s\-.\u200b]?\(?\d{1,4}\)?[\s\-.\u200b]?\d{2,4}[\s\-.\u200b]?\d{2,4}[\s\-.\u200b]?\d{2,4}',
    r'\+\d{7,15}',
    # Saudi mobile: 056 036 2968 / 0560362968 / 056-036-2968 / 05... (also OCR/typo O5...)
    r'05\d{2}[\s\-.\u200b]?\d{3}[\s\-.\u200b]?\d{3}',
    r'05\d{8}',
    r'\b[Oo]5\d{2}[\s\-.\u200b]?\d{3}[\s\-.\u200b]?\d{3}\b',
    r'\b[Oo]5\d{8}\b',
    # General continuous 9 to 15 digit numbers (handles international without +)
    r'(?:\+|00)?\d{9,14}',
    # Parentheses format: (+966) 56 036 2968
    r'\(\+?\d{1,4}\)[\s\-.\u200b]?\d{2,4}[\s\-.\u200b]?\d{2,4}[\s\-.\u200b]?\d{2,4}',
    # General spaced format: 56 036 2968
    r'\d{2,3}[\s\-.\u200b]\d{3}[\s\-.\u200b]\d{4}',
    # OCR-friendly spaced format with 3-digit groups: 554 978 543
    r'\d{3}[\s\-.\u200b]\d{3}[\s\-.\u200b]\d{3}',
    # International without +: 966 554 978 543
    r'\d{3}[\s\-.\u200b]\d{3}[\s\-.\u200b]\d{3}[\s\-.\u200b]\d{3}',
]

LABEL_PATTERNS = [
    r'\bEmail\s*:', r'\bEmail\b', r'\bE-mail\s*:', r'\bE-mail\b',
    r'\bMobile\s+No\s*\.\s*', r'\bMobile\s+No\b', r'\bMobile\s*:', r'\bMobile\b',
    r'\bPhone\s*:', r'\bPhone\b', r'\bTel\s*:', r'\bTel\b',
    r'\bContact\s*:', r'\bContact\s+No\s*:',
]


# ── Background Template Helpers ───────────────────────────────────────────────

def _pdf_page_to_image(pdf_bytes, dpi=150, page_index=0):
    """Render one page of a PDF to a PIL Image at the given DPI (default: first page)."""
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        if len(doc) == 0:
            return Image.new("RGB", (1, 1), "white")
        idx = max(0, min(int(page_index), len(doc) - 1))
        page = doc[idx]
        mat = fitz.Matrix(dpi / 72, dpi / 72)
        pix = page.get_pixmap(matrix=mat, alpha=False)
        return Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
    finally:
        doc.close()


def _pdf_page_count(pdf_bytes):
    """Return the number of pages in a PDF (0 when fitz is unavailable/unreadable)."""
    if not FITZ_AVAILABLE:
        return 0
    doc = None
    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        return len(doc)
    except Exception:
        return 0
    finally:
        if doc is not None:
            doc.close()


def _pdf_all_pages_to_images(pdf_bytes, dpi=150):
    """Render ALL pages of a PDF to PIL Images (one image per page, in order)."""
    if not FITZ_AVAILABLE:
        return []
    doc = None
    images = []
    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        mat = fitz.Matrix(dpi / 72, dpi / 72)
        for page in doc:
            pix = page.get_pixmap(matrix=mat, alpha=False)
            images.append(Image.frombytes("RGB", [pix.width, pix.height], pix.samples))
    except Exception as e:
        print(f"Error rendering PDF pages: {e}")
    finally:
        if doc is not None:
            doc.close()
    return images


def _pdf_all_pages_to_png_bytes(pdf_bytes, dpi=150):
    """Render ALL pages of a PDF to a list of PNG byte strings (one per page)."""
    png_list = []
    for img in _pdf_all_pages_to_images(pdf_bytes, dpi=dpi):
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        png_list.append(buf.getvalue())
    return png_list


def _image_frame_count(img_bytes):
    """Return the number of frames/pages in an image (e.g. multi-page TIFF), at least 1."""
    try:
        img = Image.open(io.BytesIO(img_bytes))
        return max(1, int(getattr(img, "n_frames", 1) or 1))
    except Exception:
        return 1


def _image_all_frames(img_bytes):
    """Return every frame/page of an image as PIL images (multi-page TIFF → all pages)."""
    img = Image.open(io.BytesIO(img_bytes))
    # Read the frame count BEFORE any transpose: ImageOps.exif_transpose()
    # collapses a multi-frame image to a single frame.
    n_frames = max(1, int(getattr(img, "n_frames", 1) or 1))
    frames = []
    for i in range(n_frames):
        try:
            img.seek(i)
        except EOFError:
            break
        frame = img.copy()
        try:
            frame = ImageOps.exif_transpose(frame)
        except Exception:
            pass
        if frame.mode not in ("RGB", "RGBA"):
            frame = frame.convert("RGB")
        frames.append(frame)
    if not frames:
        frames = [img.convert("RGB")]
    return frames


def _pil_images_to_png_list_and_pdf(page_images):
    """
    Convert a list of PIL page images to (png_bytes_list, pdf_bytes).
    The PDF contains ALL pages; the PNG list has one PNG per page.
    """
    png_list = []
    for img in page_images:
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG")
        png_list.append(buf.getvalue())
    pdf_buf = io.BytesIO()
    if page_images:
        first = page_images[0].convert("RGB")
        rest = [im.convert("RGB") for im in page_images[1:]]
        if rest:
            first.save(pdf_buf, format="PDF", save_all=True, append_images=rest)
        else:
            first.save(pdf_buf, format="PDF")
    return png_list, pdf_buf.getvalue()


def _detect_header_footer_height(bg_img: Image.Image):
    """
    Auto-detect header & footer heights (in pixels) from a letterhead image
    by scanning for the last 'non-white' row from the top/bottom.
    Uses a whiteness threshold to find where the design ends.
    Returns (header_px, footer_px).
    """
    arr = np.array(bg_img.convert("RGB"))
    h, w = arr.shape[:2]

    def row_is_content(row):
        """True if the row has at least one pixel darker than threshold."""
        return bool(np.any(row < 220))

    # Scan from top → find last 'content' row in top 35% of page
    header_px = 0
    for y in range(int(h * 0.35)):
        if row_is_content(arr[y]):
            header_px = y + 1

    # Scan from bottom → find last 'content' row in bottom 25% of page
    footer_px = 0
    for y in range(h - 1, int(h * 0.75), -1):
        if row_is_content(arr[y]):
            footer_px = (h - y)

    # Add a comfortable safety margin
    header_px = int(header_px * 1.05) + 10
    footer_px = int(footer_px * 1.05) + 10

    return max(header_px, 20), max(footer_px, 20)


def _detect_horizontal_line_position(bg_img: Image.Image):
    """
    Detect the horizontal separator line below the letterhead header.
    Returns the y-position (pixels) just below the line, or None if not found.

    The previous implementation summed booleans across the 3 RGB channels
    instead of across the row's pixels, so its ``> width * 0.6`` test could
    never be true and it always returned None. It also must not mistake a
    solid coloured header/footer band for a thin rule, hence the run-length
    check.
    """
    import numpy as np
    arr = np.array(bg_img.convert("RGB")).astype(np.float32)
    h, w = arr.shape[:2]
    search_h = max(1, int(h * 0.4))
    lum = arr[:search_h, :, 0] * 0.299 + arr[:search_h, :, 1] * 0.587 + arr[:search_h, :, 2] * 0.114
    dark = lum < 200
    is_dark_row = dark.mean(axis=1) > 0.6

    y = 0
    while y < search_h:
        if not is_dark_row[y]:
            y += 1
            continue
        start = y
        while y < search_h and is_dark_row[y]:
            y += 1
        run_len = y - start
        if run_len > 12:
            # Solid header band (e.g. coloured letterhead banner), not a rule.
            continue
        mid = (start + y - 1) // 2
        cols = np.where(dark[mid])[0]
        if len(cols) == 0:
            continue
        max_gap = int(np.max(np.diff(cols))) if len(cols) > 1 else 0
        if max_gap < 50:
            return y  # position just below the line

    return None


def _calculate_content_area(bg_img: Image.Image, header_px, footer_px, line_y=None, left_cm=1.0, right_cm=1.0):
    """
    Calculate the optimal content area for placing the CV.
    If a horizontal line is detected, use it to determine margins.
    Returns (content_top, content_bottom, content_width, margin_sides_px).
    """
    w, h = bg_img.size  # PIL Image.size = (width, height); no .shape attribute

    # If line is detected, use it as the starting point
    if line_y is not None:
        content_top = line_y + int(h * 0.05)  # 5% of page height below the line
    else:
        content_top = header_px

    content_bottom = h - footer_px

    # Calculate 5 cm in pixels (assuming 150 DPI, 1 cm ≈ 59 pixels)
    cm_to_px = 59
    margin_bottom = 5 * cm_to_px  # 5 cm

    # Adjust content_bottom to leave 5 cm margin before footer
    content_bottom = min(content_bottom, h - footer_px - margin_bottom)

    # Convert cm to pixels for side margins
    left_margin_px = int(left_cm * cm_to_px)
    right_margin_px = int(right_cm * cm_to_px)

    # Content width (full width minus margins)
    content_width = w - (left_margin_px + right_margin_px)

    return content_top, content_bottom, content_width, left_margin_px


def _merge_one_cv_page_on_background(cv_img, bg_template, header_px, footer_px,
                                     left_cm=1.0, right_cm=1.0,
                                     cv_scale=1.0, cv_align='center'):
    """Overlay a single CV page image onto a fresh copy of the letterhead template."""
    bg_w, bg_h = bg_template.size

    # ── Define safe content area on the background ───────────────────────────
    content_top = header_px
    content_bottom = bg_h - footer_px
    content_h = content_bottom - content_top

    # Apply side margins from cm to pixels
    cm_to_px = 59
    left_margin_px = int(left_cm * cm_to_px)
    right_margin_px = int(right_cm * cm_to_px)
    content_w = bg_w - (left_margin_px + right_margin_px)

    if content_h <= 0:
        content_h = max(bg_h // 2, 100)
        content_top = header_px

    # ── Scale CV to fit inside safe content area ──────────────────────────────
    cv_w, cv_h = cv_img.size
    fit_scale = min(content_w / cv_w, content_h / cv_h)
    scale = fit_scale * cv_scale
    new_w = int(cv_w * scale)
    new_h = int(cv_h * scale)

    # When aligning RIGHT and user asked to enlarge (cv_scale > 1.0),
    # let the CV expand to fill more of the available width so it is not
    # left small/narrow on the left side. Cap at content_w so it stays
    # inside the safe area, but keep the right-edge anchor.
    if cv_align == 'right' and cv_scale > 1.0 and new_w < content_w:
        # Try to grow width to fill content area while respecting height
        max_w_by_height = int(cv_w * (content_h / cv_h))
        new_w = min(max_w_by_height, content_w)
        new_h = int(cv_h * (new_w / cv_w))

    # Clamp so the CV never overflows the safe content area horizontally/vertically
    if new_w > content_w:
        new_w = content_w
        new_h = int(cv_h * (new_w / cv_w))
    if new_h > content_h:
        new_h = content_h
        new_w = int(cv_w * (new_h / cv_h))

    cv_scaled = cv_img.resize((max(1, new_w), max(1, new_h)), Image.LANCZOS)

    # Position the CV horizontally according to cv_align.
    # RIGHT: anchor at right edge of content area (leaves gap on left if smaller).
    # LEFT:  anchor at left edge.
    # CENTER: centre in content area.
    if cv_align == 'right':
        paste_x = left_margin_px + content_w - new_w
    elif cv_align == 'left':
        paste_x = left_margin_px
    else:  # center
        paste_x = left_margin_px + (content_w - new_w) // 2
    paste_y = content_top

    # ── Compose ──────────────────────────────────────────────────────────────
    merged = bg_template.copy()
    if cv_scaled.mode == "RGBA":
        merged.paste(cv_scaled, (paste_x, paste_y), cv_scaled)
    else:
        merged.paste(cv_scaled.convert("RGBA"), (paste_x, paste_y))
    return merged


def _merge_cv_on_background_pages(cv_bytes, bg_bytes, bg_ext,
                                  header_px, footer_px,
                                  cv_is_pdf=False,
                                  left_cm=1.0, right_cm=1.0,
                                  cv_scale=1.0, cv_align='center'):
    """
    Overlay EVERY page of the CV onto the letterhead background (one output
    page per CV page). The letterhead itself uses its first page as template.

    Returns: (page_png_bytes_list, merged_pdf_bytes_with_all_pages)
    """
    # ── Load background template (first page) ────────────────────────────────
    if bg_ext == 'pdf':
        bg_img = _pdf_page_to_image(bg_bytes, dpi=150)
    else:
        bg_img = Image.open(io.BytesIO(bg_bytes)).convert("RGB")

    # ── Load ALL CV pages ────────────────────────────────────────────────────
    if cv_is_pdf and FITZ_AVAILABLE:
        cv_images = _pdf_all_pages_to_images(cv_bytes, dpi=150)
        cv_images = [im.convert("RGBA") for im in cv_images]
    else:
        cv_images = [frm.convert("RGBA") for frm in _image_all_frames(cv_bytes)]
    if not cv_images:
        cv_images = [Image.open(io.BytesIO(cv_bytes)).convert("RGBA")]

    merged_images = [
        _merge_one_cv_page_on_background(
            cv_img, bg_img, header_px, footer_px,
            left_cm=left_cm, right_cm=right_cm,
            cv_scale=cv_scale, cv_align=cv_align,
        )
        for cv_img in cv_images
    ]

    png_list, pdf_bytes = _pil_images_to_png_list_and_pdf(merged_images)
    return png_list, pdf_bytes


def merge_cv_on_background(cv_bytes, bg_bytes, bg_ext,
                            header_px, footer_px,
                            cv_is_pdf=False,
                            left_cm=1.0, right_cm=1.0,
                            cv_scale=1.0, cv_align='center'):
    """
    Overlay a CV (image or PDF) onto a background letterhead image,
    respecting header_px and footer_px safe zones.

    cv_scale: multiplier applied to the fitted scale (1.0 = fit to content area,
              >1.0 = enlarge, <1.0 = shrink). Width is the primary driver.
    cv_align: horizontal placement of the scaled CV ('left', 'center', 'right').

    ALL pages of a multi-page CV are merged (one output page per CV page).
    Returns: merged_image_bytes (PNG of the FIRST page, for compatibility),
             merged_pdf_bytes (PDF containing ALL pages)
    """
    png_list, pdf_bytes = _merge_cv_on_background_pages(
        cv_bytes, bg_bytes, bg_ext, header_px, footer_px, cv_is_pdf=cv_is_pdf,
        left_cm=left_cm, right_cm=right_cm, cv_scale=cv_scale, cv_align=cv_align,
    )
    return (png_list[0] if png_list else b""), pdf_bytes


def _render_background_uploader(is_ar: bool):
    """
    Renders the background template upload section.
    Returns True when a valid background has been stored in session_state.
    """
    _cv_bg_load_persisted()

    st.markdown("---")
    st.subheader("🖼️ " + ("رفع خلفية الورقة المؤسسية" if is_ar else "Upload Letterhead Background"))
    st.caption(
        "ارفع ورقة الشركة (PDF أو صورة) لتظهر السيرة الذاتية المنظفة فوقها مع مراعاة الترويسة والذيل. تبقى الخلفية محفوظة بعد إغلاق التطبيق حتى تضغط «حذف الخلفية»." if is_ar else
        "Upload a company letterhead (PDF or image) to overlay the cleaned CV on it, respecting header & footer. It stays saved after closing the app until you click 'Remove background'."
    )

    bg_uploader_col, bg_preview_col = st.columns([1, 1])

    # Clear the file_uploader widget selection after "Remove background":
    # widget state can only be removed before the widget is instantiated.
    if st.session_state.pop('cv_bg_reset_uploader', False):
        st.session_state.pop('cv_bg_uploader', None)

    with bg_uploader_col:
        bg_file = st.file_uploader(
            "📂 " + ("اختر ورقة الخلفية (PDF / صورة)" if is_ar else "Choose letterhead file (PDF / image)"),
            type=["pdf"] + IMAGE_EXTS,
            key="cv_bg_uploader",
            help="PDF أو JPG أو PNG..." if is_ar else "PDF or JPG or PNG..."
        )

        if bg_file is None and "cv_bg_bytes" in st.session_state:
            st.success(
                "✅ " + (f"الخلفية الحالية: {st.session_state.cv_bg_name} — محفوظة دائماً حتى تضغط «حذف الخلفية»." if is_ar else
                         f"Active background: {st.session_state.cv_bg_name} — saved until you click 'Remove background'.")
            )

        if bg_file is not None:
            raw = bg_file.getvalue()
            new_name = bg_file.name
            ext = new_name.split(".")[-1].lower()
            if st.session_state.get("cv_bg_name") != new_name or st.session_state.get("cv_bg_bytes") != raw:
                for k in _CV_BG_CLEAR_KEYS:
                    st.session_state.pop(k, None)
                st.session_state.cv_bg_bytes = raw
                st.session_state.cv_bg_ext = ext
                st.session_state.cv_bg_name = new_name

                # Auto-detect margins
                try:
                    if ext == "pdf" and FITZ_AVAILABLE:
                        bg_pil = _pdf_page_to_image(raw, dpi=72)
                    else:
                        bg_pil = Image.open(io.BytesIO(raw)).convert("RGB")
                    h_px, f_px = _detect_header_footer_height(bg_pil)
                    # Convert from 72-DPI preview to 150-DPI render coords
                    scale_factor = 150 / 72 if ext == "pdf" else 1.0
                    header_val = min(int(h_px * scale_factor), 1000)
                    footer_val = min(int(f_px * scale_factor), 1000)
                    st.session_state.cv_bg_header_px = header_val
                    st.session_state.cv_bg_footer_px = footer_val
                    # Set default side margins to 1 cm
                    st.session_state.cv_bg_left_cm = 1.0
                    st.session_state.cv_bg_right_cm = 1.0
                except Exception:
                    st.session_state.cv_bg_header_px = 195
                    st.session_state.cv_bg_footer_px = 225
                    st.session_state.cv_bg_left_cm = 1.0
                    st.session_state.cv_bg_right_cm = 1.0

        # Manual margin controls (shown when a background is loaded)
        if "cv_bg_bytes" in st.session_state:
            st.markdown("**⚙️ " + ("ضبط الهوامش" if is_ar else "Adjust margins") + "**")

            # Vertical margins (Header & Footer)
            m_col1, m_col2 = st.columns(2)
            with m_col1:
                header_val = int(st.session_state.get("cv_bg_header_px", 195))
                header_val = min(header_val, 1000)  # Clamp to max
                st.session_state.cv_bg_header_px = st.number_input(
                    "↕️ " + ("الترويسة (بالبكسل)" if is_ar else "Header (px)"),
                    min_value=0, max_value=1000,
                    value=header_val,
                    step=5, key="cv_bg_header_input"
                )
            with m_col2:
                footer_val = int(st.session_state.get("cv_bg_footer_px", 225))
                footer_val = min(footer_val, 1000)  # Clamp to max
                st.session_state.cv_bg_footer_px = st.number_input(
                    "↕️ " + ("الذيل (بالبكسل)" if is_ar else "Footer (px)"),
                    min_value=0, max_value=1000,
                    value=footer_val,
                    step=5, key="cv_bg_footer_input"
                )

            # Horizontal margins (Left & Right in cm)
            st.markdown("**" + ("الهوامش الجانبية" if is_ar else "Side margins") + "**")
            h_col1, h_col2 = st.columns(2)
            with h_col1:
                left_cm = st.session_state.get("cv_bg_left_cm", 1.0)
                st.session_state.cv_bg_left_cm = st.number_input(
                    "⬅️ " + ("يسار (سم)" if is_ar else "Left (cm)"),
                    min_value=0.0, max_value=10.0,
                    value=left_cm,
                    step=0.1, key="cv_bg_left_cm_input"
                )
            with h_col2:
                right_cm = st.session_state.get("cv_bg_right_cm", 1.0)
                st.session_state.cv_bg_right_cm = st.number_input(
                    "➡️ " + ("يمين (سم)" if is_ar else "Right (cm)"),
                    min_value=0.0, max_value=10.0,
                    value=right_cm,
                    step=0.1, key="cv_bg_right_cm_input"
                )
            st.caption(
                "ℹ️ " + ("القيمة الافتراضية لكل من اليمين واليسار: 1 سم" if is_ar else "Default for both Right and Left: 1 cm")
            )

            # CV display size & alignment on the background
            st.markdown("**" + ("حجم السيرة الذاتية على الخلفية" if is_ar else "CV display size on background") + "**")
            s_col1, s_col2 = st.columns(2)
            with s_col1:
                cv_scale_val = st.session_state.get("cv_bg_cv_scale", 1.0)
                st.session_state.cv_bg_cv_scale = st.slider(
                    "📏 " + ("عرض السيرة (نسبة من عرض الورقة)" if is_ar else "CV width (% of sheet width)"),
                    min_value=0.5, max_value=2.0,
                    value=cv_scale_val,
                    step=0.05,
                    help="1.00 = تعبئة عرض المنطقة المخصصة. زِد القيمة لتكبير السيرة إذا ظهرت صغيرة." if is_ar else "1.00 = fill the reserved content width. Increase if the CV appears too small/narrow.",
                    key="cv_bg_cv_scale_input"
                )
            with s_col2:
                cv_align_val = st.session_state.get("cv_bg_cv_align", "center")
                st.session_state.cv_bg_cv_align = st.selectbox(
                    "📐 " + ("محاذاة السيرة أفقياً" if is_ar else "CV horizontal alignment"),
                    options=["center", "right", "left"],
                    index=["center", "right", "left"].index(cv_align_val) if cv_align_val in ["center", "right", "left"] else 0,
                    format_func=lambda x: ("وسط" if x == "center" else ("يمين" if x == "right" else "يسار")) if is_ar else ("Center" if x == "center" else ("Right" if x == "right" else "Left")),
                    key="cv_bg_cv_align_input"
                )

            # Show auto-detection info
            st.caption("ℹ️ " + ("سيتم كشف الخط الأفقي تلقائياً وتحديد المنطقة المحجوزة (5 سم قبل الذيل)" if is_ar else "Horizontal line will be auto-detected with 5cm margin before footer"))

            if st.button(
                "🗑️ " + ("حذف الخلفية" if is_ar else "Remove background"),
                key="cv_bg_remove_btn"
            ):
                for k in _CV_BG_CLEAR_KEYS:
                    st.session_state.pop(k, None)
                st.session_state.cv_bg_reset_uploader = True
                _cv_bg_clear_persisted()
                st.rerun()

    with bg_preview_col:
        if "cv_bg_bytes" in st.session_state:
            st.caption("🔍 " + ("معاينة الخلفية" if is_ar else "Background preview"))
            bg_bytes = st.session_state.cv_bg_bytes
            bg_ext = st.session_state.cv_bg_ext
            if bg_ext == "pdf" and FITZ_AVAILABLE:
                preview_img = _pdf_page_to_image(bg_bytes, dpi=72)
                preview_buf = io.BytesIO()
                preview_img.save(preview_buf, format="PNG")
                st.image(preview_buf.getvalue(), use_container_width=True)
            else:
                st.image(bg_bytes, use_container_width=True)

            # Show safe-area overlay indicators
            h_px = st.session_state.get("cv_bg_header_px", 160)
            f_px = st.session_state.get("cv_bg_footer_px", 80)
            st.caption(
                f"📐 " + ("منطقة الترويسة المحجوزة" if is_ar else "Reserved header zone") +
                f": {h_px}px  |  " +
                ("الذيل" if is_ar else "Footer") + f": {f_px}px"
            )

    _cv_bg_save_persisted()
    return "cv_bg_bytes" in st.session_state


_PUA_BULLET_RX = re.compile(r'[\uf0b7\uf0a7\uf0d8\uf076\uf0fc\u25aa\u25ab\u25cf\u25cb\u25c6\u25c7\u27a2\u27a4\u2713\u2714\u00b7]')
_PUA_ICON_STRIP_RX = re.compile(r'[\ue000-\uf8ff\u25a0-\u25a3\ufffd]')
_EMOJI_STRIP_RX = re.compile(r'[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0E\uFE0F]')
_ZERO_WIDTH_RX = re.compile(r'[\u200b\u200c\u200d\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]')


def _clean_render_text(text: str) -> str:
    """Normalize PDF PUA bullets and strip unsupported glyphs before Pillow rendering."""
    if not text:
        return ""
    s = str(text).replace('\xa0', ' ')
    s = _PUA_BULLET_RX.sub('•', s)
    s = _PUA_ICON_STRIP_RX.sub('', s)
    s = _EMOJI_STRIP_RX.sub('', s)
    s = _ZERO_WIDTH_RX.sub('', s)
    return s


def prepare_arabic_text(text: str) -> str:
    """Reshape and reorder Arabic text for correct RTL display in Pillow.

    Preserves English/Latin text unchanged when no Arabic characters exist,
    and avoids double-reordering when paired with Pillow's BASIC layout engine.
    """
    clean = _clean_render_text(text)
    if not clean:
        return ""

    has_ar = any('\u0600' <= c <= '\u06FF' or '\u0750' <= c <= '\u077F' for c in clean)

    # No Arabic characters — return as-is (English, numbers, symbols unaffected)
    if not has_ar:
        return clean

    # Arabic present: use BiDi reshaping when libraries are available
    if BIDI_AVAILABLE:
        try:
            reshaped = arabic_reshaper.reshape(clean)
            return get_display(reshaped, base_dir='R')
        except Exception:
            pass

    # Fallback: libraries unavailable on server — reverse word order for RTL
    words = clean.split()
    if words:
        return ' '.join(reversed(words))
    return clean


def wrap_arabic_text(text: str, font, max_width: int, draw: ImageDraw.ImageDraw) -> list:
    """Break text into lines that fit within max_width when rendered in RTL."""
    if not text:
        return []
    words = text.split()
    lines = []
    curr = []
    for w in words:
        trial = " ".join(curr + [w])
        prep = prepare_arabic_text(trial)
        bbox = draw.textbbox((0, 0), prep, font=font)
        w_px = bbox[2] - bbox[0]
        if w_px <= max_width or not curr:
            curr.append(w)
        else:
            lines.append(" ".join(curr))
            curr = [w]
    if curr:
        lines.append(" ".join(curr))
    return lines


def _load_ttf_basic(path: str, size: int):
    """Load a TrueType font with BASIC layout so python-bidi is never double-reversed by Libraqm."""
    from PIL import ImageFont
    layout_basic = getattr(getattr(ImageFont, "Layout", None), "BASIC", getattr(ImageFont, "LAYOUT_BASIC", 0))
    try:
        return ImageFont.truetype(path, size, layout_engine=layout_basic)
    except TypeError:
        return ImageFont.truetype(path, size)


def _resolve_arabic_font_paths():
    """Locate regular and bold bilingual (Arabic + Latin) TrueType font files."""
    fonts_dir = os.path.join(BASE_DIR, "fonts")
    win_fonts = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    font_paths = [
        # 1. Bundled Arial (full Arabic + Presentation Forms + Latin + Punctuation)
        os.path.join(fonts_dir, "arial.ttf"),
        os.path.join(fonts_dir, "arialbd.ttf"),
        # 2. Windows system bilingual fonts
        os.path.join(win_fonts, "tahoma.ttf"),
        os.path.join(win_fonts, "tahomabd.ttf"),
        os.path.join(win_fonts, "arial.ttf"),
        os.path.join(win_fonts, "arialbd.ttf"),
        os.path.join(win_fonts, "segoeui.ttf"),
        # 3. Linux system bilingual fonts (Latin + Arabic)
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
        # 4. Arabic-only fallback only if no bilingual font is available
        "/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf",
    ]
    reg_path = None
    bold_path = None
    for p in font_paths:
        if not os.path.exists(p):
            continue
        try:
            _load_ttf_basic(p, 17)
        except Exception:
            continue
        lp = os.path.basename(p).lower()
        is_bold = ("bd" in lp or "bold" in lp)
        if not reg_path and not is_bold:
            reg_path = p
        elif not bold_path and is_bold:
            bold_path = p
        if reg_path and bold_path:
            break
    if not reg_path and bold_path:
        reg_path = bold_path
    if not bold_path and reg_path:
        bold_path = reg_path
    return reg_path, bold_path


def _get_arabic_fonts():
    """Load bilingual (Arabic + Latin/English) TrueType fonts across Windows and Linux."""
    reg_path, bold_path = _resolve_arabic_font_paths()
    from PIL import ImageFont
    try:
        title_font = _load_ttf_basic(bold_path, 30) if bold_path else ImageFont.load_default()
        header_font = _load_ttf_basic(bold_path, 21) if bold_path else ImageFont.load_default()
        body_font = _load_ttf_basic(reg_path, 17) if reg_path else ImageFont.load_default()
        small_font = _load_ttf_basic(reg_path, 14) if reg_path else ImageFont.load_default()
    except Exception:
        title_font = ImageFont.load_default()
        header_font = ImageFont.load_default()
        body_font = ImageFont.load_default()
        small_font = ImageFont.load_default()

    return title_font, header_font, body_font, small_font


def _get_cv_template_fonts(scale: float = 1.0):
    """Load scaled regular/bold fonts for the RTL two-column Arabic CV template."""
    reg_path, bold_path = _resolve_arabic_font_paths()
    from PIL import ImageFont

    def _mk(path, px, floor_px=10):
        sz = max(floor_px, int(round(px * scale)))
        if path:
            try:
                return _load_ttf_basic(path, sz)
            except Exception:
                pass
        return ImageFont.load_default()

    return {
        'reg_path': reg_path,
        'bold_path': bold_path,
        'name': _mk(bold_path, 48, 22),
        'bar': _mk(bold_path, 22, 13),
        'bar_side': _mk(bold_path, 20, 12),
        'subhead': _mk(bold_path, 18.5, 12),
        'body': _mk(reg_path, 17.5, 11),
        'small': _mk(reg_path, 15, 10),
        'side_bold': _mk(bold_path, 16.5, 11),
        'side_body': _mk(reg_path, 16, 10),
    }


def _fit_single_line_font(text: str, bold_path: str, max_width: int, draw: ImageDraw.ImageDraw,
                          max_px: int = 46, min_px: int = 20):
    """Return the largest bold font in [min_px, max_px] where *text* fits in *max_width*."""
    from PIL import ImageFont
    prep = prepare_arabic_text(text)
    if not bold_path:
        return ImageFont.load_default()
    for sz in range(max(min_px, int(max_px)), max(12, int(min_px)) - 1, -2):
        try:
            f = _load_ttf_basic(bold_path, sz)
            bbox = draw.textbbox((0, 0), prep, font=f)
            if (bbox[2] - bbox[0]) <= max_width:
                return f
        except Exception:
            continue
    try:
        return _load_ttf_basic(bold_path, max(12, int(min_px)))
    except Exception:
        return ImageFont.load_default()


def _detect_face_skin_box(pil_img):
    """Locate the main face on a CV page using a skin-colour mask.

    Returns ``((fx1, fy1, fx2, fy2), head_w, head_cx)`` or ``None`` when no
    plausible face region exists. Only the upper part of the skin component is
    used to estimate the head width/centre so neck, shoulders and arms do not
    skew the photo crop.
    """
    try:
        arr = np.array(pil_img.convert("RGB")).astype(np.float32)
        h, w = arr.shape[:2]
        if w < 40 or h < 40:
            return None
        R, G, B = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
        mx = np.maximum(np.maximum(R, G), B)
        mn = np.minimum(np.minimum(R, G), B)
        Cr = 128.0 + 0.5 * R - 0.4187 * G - 0.0813 * B
        Cb = 128.0 - 0.1687 * R - 0.3313 * G + 0.5 * B
        skin = (
            (R > 95) & (G > 40) & (B > 20) & ((mx - mn) > 15) &
            (np.abs(R - G) > 15) & (R > G) & (R > B) &
            (Cr >= 133) & (Cr <= 180) & (Cb >= 77) & (Cb <= 130)
        )
        # Faces on CVs are in the upper half of the page.
        skin[int(h * 0.62):, :] = False
        if float(skin.mean()) < 0.00015:
            return None
        bs = max(6, min(10, w // 100))
        gh, gw = h // bs, w // bs
        if gh < 4 or gw < 4:
            return None
        dens = skin[:gh * bs, :gw * bs].reshape(gh, bs, gw, bs).mean(axis=(1, 3))
        active = dens > 0.22
        seen = np.zeros_like(active)
        best = None
        for y in range(gh):
            for x in range(gw):
                if not active[y, x] or seen[y, x]:
                    continue
                stack = [(y, x)]
                seen[y, x] = True
                minx = maxx = x
                miny = maxy = y
                n = 0
                while stack:
                    cy, cx = stack.pop()
                    n += 1
                    if cx < minx:
                        minx = cx
                    if cx > maxx:
                        maxx = cx
                    if cy < miny:
                        miny = cy
                    if cy > maxy:
                        maxy = cy
                    for dy in (-1, 0, 1):
                        ny = cy + dy
                        if ny < 0 or ny >= gh:
                            continue
                        for dx in (-1, 0, 1):
                            nx = cx + dx
                            if nx < 0 or nx >= gw:
                                continue
                            if active[ny, nx] and not seen[ny, nx]:
                                seen[ny, nx] = True
                                stack.append((ny, nx))
                bw = (maxx - minx + 1) * bs
                bh = (maxy - miny + 1) * bs
                if bw < max(24, w * 0.03) or bh < max(30, h * 0.035):
                    continue
                aspect = bw / float(bh)
                if not (0.35 <= aspect <= 2.2):
                    continue
                if (maxy + 1) * bs > h * 0.68:
                    continue
                area = n * bs * bs
                if best is None or area > best[0]:
                    best = (area, minx * bs, miny * bs, (maxx + 1) * bs, (maxy + 1) * bs)
        if best is None:
            return None
        _, fx1, fy1, fx2, fy2 = best
        sub = skin[fy1:fy2, fx1:fx2]
        comp_h = max(1, sub.shape[0])
        widths = []
        centers = []
        top_rows = sub[:max(1, int(comp_h * 0.4))]
        for r in range(top_rows.shape[0]):
            xs = np.where(top_rows[r])[0]
            if len(xs) >= 3:
                widths.append(int(xs.max() - xs.min() + 1))
                centers.append((float(xs.min()) + float(xs.max())) / 2.0 + fx1)
        if widths:
            head_w = float(np.percentile(widths, 85))
            head_cx = float(np.median(centers))
        else:
            head_w = max(1.0, (fx2 - fx1) * 0.55)
            head_cx = (fx1 + fx2) / 2.0
        return (fx1, fy1, fx2, fy2), head_w, head_cx
    except Exception:
        return None


def _photo_box_around_face(pil_img, face_info):
    """Expand a detected face into the rectangular CV photo surrounding it."""
    try:
        face_box, head_w, head_cx = face_info
        fx1, fy1, fx2, fy2 = face_box
        w, h = pil_img.size
        comp_h = max(1, fy2 - fy1)
        box_w = int(round(head_w * 3.0))
        box_w = max(box_w, int((fx2 - fx1) * 1.6), 40)
        box_w = min(box_w, int(w * 0.55))
        x_left = int(round(head_cx - box_w / 2.0))
        x_left = max(0, min(x_left, max(0, w - box_w)))
        x_right = min(w, x_left + box_w)
        if x_right - x_left < 30:
            return None

        mid_y = int((fy1 + fy2) / 2)
        top_limit = max(0, fy1 - int(max(comp_h, head_w) * 1.4))
        bottom_limit = min(h - 1, fy2 + int(max(comp_h, head_w) * 1.4))
        top = max(0, int(fy1 - head_w * 0.65))
        bottom = min(h, int(fy2 + head_w * 0.65))
        try:
            gray = np.array(pil_img.convert("L")).astype(np.float32)
            row_std = gray[:, x_left:x_right].std(axis=1)
            thr = 10.0
            if 0 <= mid_y < h:
                t = mid_y
                while t > top_limit and row_std[t - 1] > thr:
                    t -= 1
                b = mid_y
                while b < bottom_limit and row_std[b + 1] > thr:
                    b += 1
                if (b + 1 - t) >= comp_h * 0.55:
                    top, bottom = t, min(h, b + 1)
        except Exception:
            pass

        if bottom <= top or (bottom - top) < max(30, comp_h * 0.55):
            top = max(0, int(fy1 - head_w * 0.65))
            bottom = min(h, int(fy2 + head_w * 0.65))
        if bottom <= top:
            return None
        aspect = (x_right - x_left) / float(bottom - top)
        if not (0.4 <= aspect <= 2.4):
            target_h = int(round((x_right - x_left) / 0.9))
            cy = int((fy1 + fy2) / 2)
            top = max(0, min(top, cy - target_h // 2))
            bottom = min(h, top + target_h)
        if bottom - top < 30:
            return None
        return (x_left, int(top), x_right, int(bottom))
    except Exception:
        return None


def _extract_profile_image(cv_bytes, is_pdf=False):
    """
    Extract profile picture from CV (PDF or Image).
    Returns PNG bytes of cropped/extracted profile photo or None.

    For scanned CV PDFs the whole page is often a single embedded raster image;
    such full-page scans must NOT be mistaken for the profile photo. Embedded
    photo-only images (Word/designed CVs) are used first, then the profile photo
    is located around the detected face on the first pages/frames.
    """
    # 1. If PDF, inspect embedded image objects first (profile photo is on page 1)
    if is_pdf and FITZ_AVAILABLE:
        doc = None
        try:
            doc = fitz.open(stream=cv_bytes, filetype="pdf")
            for page_idx in range(min(len(doc), 2)):
                page = doc[page_idx]
                try:
                    page_rect = page.rect
                    page_area = float(page_rect.width * page_rect.height) or 1.0
                except Exception:
                    page_rect = None
                    page_area = 1.0
                for img_info in page.get_images(full=True):
                    xref = img_info[0]
                    try:
                        # Skip images displayed over most of the page (full page scans)
                        if page_rect is not None:
                            try:
                                rects = page.get_image_rects(xref)
                            except Exception:
                                rects = []
                            if rects:
                                disp_area = max(
                                    max(0.0, r.width) * max(0.0, r.height) for r in rects
                                )
                                if disp_area > page_area * 0.65:
                                    continue
                        base_img = doc.extract_image(xref)
                    except Exception:
                        continue
                    raw_data = base_img.get("image")
                    if not raw_data:
                        continue
                    try:
                        cand = Image.open(io.BytesIO(raw_data))
                        try:
                            cand = ImageOps.exif_transpose(cand)
                        except Exception:
                            pass
                        cand = cand.convert("RGB")
                        cw, ch = cand.size
                        if 70 <= cw <= 1600 and 70 <= ch <= 1600:
                            aspect = cw / ch
                            if 0.5 <= aspect <= 2.0:
                                arr = np.array(cand)
                                if float(arr.std()) > 20:
                                    out = io.BytesIO()
                                    cand.save(out, format="PNG")
                                    return out.getvalue()
                    except Exception:
                        pass
        except Exception as e:
            print(f"Error in PDF profile extraction: {e}")
        finally:
            if doc is not None and not doc.is_closed:
                doc.close()

    # 2. Render PDF page(s) / image frames and locate the photo around the face
    try:
        if is_pdf and FITZ_AVAILABLE:
            doc = fitz.open(stream=cv_bytes, filetype="pdf")
            try:
                page_images = [_pdf_page_to_image(cv_bytes, dpi=150, page_index=pi)
                               for pi in range(min(len(doc), 2))]
            finally:
                doc.close()
        else:
            page_images = [im.convert("RGB") for im in _image_all_frames(cv_bytes)[:2]]
    except Exception as e:
        print(f"Error in image profile extraction: {e}")
        return None

    # 2a. Preferred: detect the face and crop the rectangular photo around it
    # (works regardless of whether the photo sits on a coloured sidebar or a
    # plain white page, and never grabs nearby header text).
    for pil_img in page_images:
        try:
            face_info = _detect_face_skin_box(pil_img)
            if not face_info:
                continue
            box = _photo_box_around_face(pil_img, face_info)
            if box:
                out = io.BytesIO()
                pil_img.crop(box).save(out, format="PNG")
                return out.getvalue()
        except Exception as e:
            print(f"Error detecting face photo region: {e}")

    # 2b. Fallback: variance-based region detection (e.g. greyscale photos)
    best_overall = None
    best_overall_area = 0
    for pil_img in page_images:
        try:
            pil_img = pil_img.convert("RGB")
            w, h = pil_img.size
            arr = np.array(pil_img)
            # Ignore the outer letterhead/scan border when searching for the photo
            search_h = int(h * 0.38)

            def detect_box(x_start, x_end):
                x_start = max(0, min(int(x_start), w - 1))
                x_end = max(x_start + 1, min(int(x_end), w))
                row_stds = [arr[y, x_start:x_end].std() for y in range(search_h)]
                in_photo = False
                best_run = (0, 0)
                cur_start = 0
                for y, s in enumerate(row_stds):
                    if s > 30:
                        if not in_photo:
                            in_photo = True
                            cur_start = y
                    else:
                        if in_photo:
                            in_photo = False
                            if (y - cur_start) > (best_run[1] - best_run[0]):
                                best_run = (cur_start, y)
                if in_photo and (search_h - cur_start) > (best_run[1] - best_run[0]):
                    best_run = (cur_start, search_h)
                y1, y2 = best_run
                if y2 - y1 < 50:
                    return None
                photo_slice = arr[y1:y2, x_start:x_end]
                col_stds = [photo_slice[:, x].std() for x in range(x_end - x_start)]
                x_in = False
                x_run = (0, 0)
                cx_start = 0
                for x, s in enumerate(col_stds):
                    if s > 20:
                        if not x_in:
                            x_in = True
                            cx_start = x
                    else:
                        if x_in:
                            x_in = False
                            if (x - cx_start) > (x_run[1] - x_run[0]):
                                x_run = (cx_start, x)
                if x_in and (len(col_stds) - cx_start) > (x_run[1] - x_run[0]):
                    x_run = (cx_start, len(col_stds))
                return (x_start + x_run[0], y1, x_start + x_run[1], y2)

            # Check Top-Left (English CV), Top-Right (Arabic CV), and Top-Center
            candidate_boxes = [
                detect_box(0, int(w * 0.45)),
                detect_box(int(w * 0.55), w),
                detect_box(int(w * 0.3), int(w * 0.7)),
            ]
            for box in candidate_boxes:
                if box and (box[2] - box[0] >= 50) and (box[3] - box[1] >= 50):
                    bw = box[2] - box[0]
                    bh = box[3] - box[1]
                    aspect = bw / float(bh)
                    # A portrait / square-ish photo, never a full-width text band
                    if not (0.45 <= aspect <= 2.2):
                        continue
                    if bh > h * 0.55 or bw > w * 0.65:
                        continue
                    area = bw * bh
                    if area > best_overall_area:
                        best_overall_area = area
                        best_overall = pil_img.crop(box)
        except Exception as e:
            print(f"Error detecting profile photo region: {e}")
            continue

    if best_overall:
        out = io.BytesIO()
        best_overall.save(out, format="PNG")
        return out.getvalue()

    return None


MANUAL_TRANSLATION_MAP = {
    # Headers
    'curriculum vitae': 'سيرة ذاتية', 'resume': 'سيرة ذاتية',
    'applicant': 'المتقدمة للعمل',
    'profile summary': 'النبذة التعريفية والملخص المهني',
    'core skills': 'المهارات والقدرات الأساسية',
    'work experience': 'الخبرات المهنية وسجل العمل',
    'education': 'المؤهلات العلمية والدراسية',
    'information': 'البيانات الشخصية',
    'personal information': 'البيانات الشخصية',
    'languages': 'اللغات المتقنة',
    'duties & responsibilities': 'المهام والمسؤوليات الرئيسية',
    'duties and responsibilities': 'المهام والمسؤوليات الرئيسية',

    # Job titles
    'domestic helper': 'عاملة منزلية',
    'quality assurance': 'ضمان ومراقبة الجودة',
    'service crew': 'طاقم خدمة عملاء ومطاعم',
    'factory worker': 'عاملة إنتاج ومصانع',
    'housemaid': 'عاملة منزلية',
    'housekeeper': 'مدبرة منزل',
    'caregiver': 'مقدمة رعاية',
    'nanny': 'جليسة أطفال',

    # Complete Sentences and duties
    'dedicated and hardworking professional with experience in quality assurance, food service, and factory production environments':
        'مهنية متميزة ومجتهدة تتمتع بخبرة عملية في مجالات ضمان الجودة، وخدمات الأغذية، وبيئات الإنتاج الصناعي.',
    'skilled in quality inspection, production procedures, food handling, workplace safety, teamwork, and maintaining cleanliness and productivity standards':
        'ماهرة في فحص ومراقبة الجودة، وإجراءات خطوط الإنتاج، والتعامل الآمن مع الأغذية، والسلامة المهنية، والعمل الجماعي، والحفاظ على أعلى معايير النظافة والإنتاجية.',
    'adaptable, detail-oriented, and capable of working efficiently in fast-paced environments while following company policies and operational procedures':
        'سريعة التكيف، دقيقة في التفاصيل، وقادرة على العمل بكفاءة عالية في بيئات العمل سريعة الوتيرة مع الالتزام التام بالتعليمات والسياسات التشغيلية.',
    'performed daily household cleaning, organizing, and general housekeeping tasks':
        'القيام بأعمال التنظيف اليومي الشامل للمنزل والترتيب والتنظيم والواجبات المنزلية العامة.',
    'maintained cleanliness and sanitation of bedrooms, bathrooms, kitchen, and living areas':
        'المحافظة على نظافة وتعقيم غرف النوم والحمامات والمطبخ وصالات المعيشة بأعلى درجات العناية.',
    'prepared daily meals and assisted with food preparation according to household preferences':
        'إعداد وتحضير الوجبات اليومية والمساعدة في الطهي وتجهيز الأطعمة وفقاً لتفضيلات ورغبات الأسرة.',
    'washed, dried, folded, and organized clothes and household linens':
        'غسيل وتجفيف وكي وطي وترتيب الملابس والمفروشات المنزلية بعناية ودقة.',
    'conducted quality checking and inspection of products according to established standards':
        'إجراء فحص واختبار جودة المنتجات والتأكد من مطابقتها للمعايير والمواصفات المعتمدة.',
    'monitored product quality and identified defects, inconsistencies, and production issues':
        'مراقبة جودة المنتجات على خطوط الإنتاج ورصد أي عيوب أو ملاحظات والعمل على معالجتها.',
    'ensured products met company specifications before distribution or release':
        'التأكد من مطابقة المنتجات لكافة مواصفات الجودة قبل التعبئة والتوزيع.',
    'assisted in maintaining accurate quality inspection records and reports':
        'المساعدة في توثيق وحفظ سجلات وتقارير الفحص المخبري وفحص الجودة بدقة.',
    'followed workplace safety, sanitation, and quality control procedures':
        'الالتزام الصارم بإجراءات السلامة والصحة المهنية وضوابط النظافة ومراقبة الجودة.',
    'provided courteous and efficient customer service during daily operations':
        'تقديم خدمة عملاء راقية وسريعة ومهذبة وتلبية طلبات الزبائن بكفاءة واحترافية.',
    'assisted customers with orders and ensured accurate food and beverage preparation':
        'مساعدة العملاء في تسجيل الطلبات وضمان تحضير الأطعمة والمشروبات بالدقة المطلوبة.',
    'handled food according to proper hygiene and sanitation procedures':
        'التعامل مع المنتجات الغذائية طبقاً لأعلى اشتراطات النظافة والتعقيم وسلامة الغذاء.',
    'maintained cleanliness of dining, service, and work areas':
        'المحافظة على نظافة صالات تناول الطعام وأماكن الخدمة ومحطات العمل باستمرار.',
    'assisted with cashiering, order taking, and payment transactions when assigned':
        'المساعدة في استقبال المدفوعات والتعامل مع الكاشير وتسجيل المعاملات المالية بدقة.',
    'replenished supplies and maintained proper organization of service areas':
        'تجديد وتعبئة المستلزمات والمواد الاستهلاكية والحفاظ على ترتيب مناطق العمل.',
    'performed assigned production tasks in a chicken dressing and food processing environment':
        'تنفيذ مهام الإنتاج والتجهيز المكلفة بها في بيئة معالجة وتعبئة الدواجن والصناعات الغذائية.',
    'assisted with food preparation, processing, packing, and product handling':
        'المساعدة في إعداد وتجهيز وتعبئة وتغليف المنتجات الغذائية والتعامل معها بحرص.',
    'followed proper food safety, hygiene, sanitation, and workplace safety procedures':
        'اتباع المعايير الصحية الصارمة لسلامة الأغذية والتعقيم وإجراءات السلامة في بيئة العمل.',
    'conducted visual checking of products to identify defects or quality concerns':
        'الفحص البصري الدقيق للمنتجات لرصد أي عيوب أو ملاحظات وضمان خروجها بأفضل جودة.',
    'maintained cleanliness and proper sanitation of workstations and equipment':
        'تنظيف وتعقيم محطات العمل والآلات والأدوات المستخدمة بانتظام لمنع أي تلوث.',
    'followed production schedules, work instructions, and company standards':
        'الالتزام بجداول العمل والإنتاج والتعليمات التشغيلية المعتمدة لدى المنشأة.',
    'worked efficiently with production team members to meet daily output requirements':
        'العمل بتعاون وانسجام مع فريق الإنتاج لتحقيق المستهدفات والإنتاجية اليومية المطلوبة.',

    # Skills
    'quality assurance': 'ضمان الجودة',
    'quality inspection': 'فحص ومراقبة الجودة',
    'production operations': 'عمليات وتشغيل خطوط الإنتاج',
    'food handling': 'التعامل الآمن مع الأغذية',
    'product checking': 'فحص المنتجات والمطابقة',
    'pralice checking': 'فحص المنتجات والمطابقة',
    'quality control': 'مراقبة الجودة والاشتراطات',
    'workplace safety': 'السلامة والصحة المهنية',
    'sanitation standards': 'معايير النظافة والتعقيم',
    'production support': 'دعم ومساندة الإنتاج',
    'inventory assistance': 'المساعدة في إدارة المخزون',
    'customer service': 'خدمة العملاء والضيافة',
    'team collaboration': 'العمل الجماعي والتعاون',
    'time management': 'إدارة وتنظيم الوقت',
    'workplace organization': 'ترتيب وتنظيم بيئة العمل',
    'safety compliance': 'الامتثال لمعايير السلامة',

    # Personal info
    'date of birth': 'تاريخ الميلاد',
    'address': 'العنوان والإقامة',
    'marital status': 'الحالة الاجتماعية',
    'single': 'عزباء',
    'married': 'متزوجة',
    'filipino': 'الفلبينية',
    'english': 'الإنجليزية',
    'arabic': 'العربية',
    'high school': 'المرحلة الثانوية',
    'secondary education': 'التعليم الثانوي',
    'educational level': 'المستوى التعليمي',
    'philippines': 'الفلبين',
    'riyadh, saudi arabia': 'الرياض، المملكة العربية السعودية',
    'mohammed aldohaish': 'محمد الدهيش',
    'january': 'يناير', 'february': 'فبراير', 'march': 'مارس',
    'april': 'أبريل', 'may': 'مايو', 'june': 'يونيو',
    'july': 'يوليو', 'august': 'أغسطس', 'september': 'سبتمبر',
    'october': 'أكتوبر', 'november': 'نوفمبر', 'december': 'ديسمبر',
    'present': 'حتى الآن',
    'years': 'سنوات', 'year': 'سنة', 'months': 'أشهر', 'month': 'شهر',

    # Prepositions, verbs, linking words
    'skilled in': 'ماهرة في',
    'capable of': 'قادرة على',
    'working efficiently': 'العمل بكفاءة',
    'fast-paced': 'سريعة الوتيرة',
    'following': 'اتباع',
    'operational': 'التشغيلية',
    'policies': 'السياسات',
    'procedures': 'الإجراءات',
    'environments': 'البيئات',
    'adaptable': 'سريعة التكيف',
    'detail-oriented': 'دقيقة في التفاصيل',
    'and': 'و',
    'with': 'مع',
    'in': 'في',
    'of': 'من',
    'for': 'لـ',
    'to': 'إلى',
    'while': 'مع',
    'during': 'خلال',
    'daily': 'يومياً',
    'general': 'عامة',
    'tasks': 'المهام',
    'cleanliness': 'النظافة',
    'sanitation': 'التعقيم',
    'bedrooms': 'غرف النوم',
    'bathrooms': 'الحمامات',
    'kitchen': 'المطبخ',
    'living areas': 'صالات المعيشة',

    # Barista / coffee & hospitality (offline fallback vocabulary)
    'barista': 'باريستا',
    'coffee': 'قهوة',
    'coffee shop': 'مقهى',
    'cafe': 'مقهى',
    'espresso': 'إسبريسو',
    'espresso preparation': 'تحضير الإسبريسو',
    'coffee preparation': 'تحضير القهوة',
    'espresso machine operation': 'تشغيل ماكينة الإسبريسو',
    'espresso machines': 'ماكينات الإسبريسو',
    'coffee machines': 'ماكينات القهوة',
    'coffee machine': 'ماكينة القهوة',
    'coffee grinders': 'مطاحن القهوة',
    'coffee grinder': 'مطحنة القهوة',
    'grinder calibration': 'معايرة المطحنة',
    'coffee grinder calibration': 'معايرة مطحنة القهوة',
    'machine operation': 'تشغيل الماكينة',
    'beverage quality': 'جودة المشروبات',
    'latte making': 'صنع اللاتيه',
    'beverage presentation': 'تقديم المشروبات',
    'beverages': 'المشروبات',
    'beverage': 'المشروبات',
    'hot beverages': 'المشروبات الساخنة',
    'cold beverages': 'المشروبات الباردة',
    'hot coffee': 'القهوة الساخنة',
    'cold coffee': 'القهوة الباردة',
    'specialty coffee': 'القهوة المختصة',
    'espresso-based drinks': 'مشروبات الإسبريسو',
    'iced latte': 'لاتيه مثلج',
    'caramel latte': 'لاتيه بالكراميل',
    'cappuccino': 'كابتشينو',
    'latte': 'لاتيه',
    'latte art': 'فن اللاتيه',
    'milk steaming': 'تبخير الحليب',
    'steaming': 'التبخير',
    'frothing': 'الرغوة',
    'prepared': 'قام بتحضير',
    'maintained': 'حافظ على',
    'operated': 'شغّل',
    'provided': 'قدّم',
    'ensured': 'ضمن',
    'served': 'قدّم',
    'delivered': 'قدّم',
    'dedicated': 'متفانٍ في عمله',
    'customer-focused': 'يركز على خدمة العملاء',
    'customer satisfaction': 'رضا العملاء',
    'hygiene': 'النظافة',
    'hygiene standards': 'معايير النظافة',
    'food safety': 'سلامة الغذاء',
    'workspace': 'مكان العمل',
    'equipment': 'المعدات',
    'efficient': 'بكفاءة',
    'effectively': 'بكفاءة',
    'safely': 'بأمان',
    'friendly': 'ودودة',
    'attentive': 'منتبهة',
    'welcoming': 'ترحيبية',
    'basic': 'أساسية',
    'native': 'اللغة الأم',
    'references': 'المراجع',
    'available upon request': 'متاح عند الطلب',
    'secondary school certificate': 'شهادة الثانوية العامة',
    'bangladesh': 'بنغلادش',
    'bangladeshi': 'بنغلاديشي',
    'nov': 'نوفمبر', 'feb': 'فبراير', 'mar': 'مارس', 'apr': 'أبريل',
    'jun': 'يونيو', 'jul': 'يوليو', 'aug': 'أغسطس', 'sep': 'سبتمبر',
    'sept': 'سبتمبر', 'oct': 'أكتوبر', 'dec': 'ديسمبر',

    # Other common CV trades
    'cleaning': 'التنظيف',
    'cleaner': 'عامل نظافة',
    'driver': 'سائق',
    'delivery driver': 'سائق توصيل',
    'delivery': 'التوصيل',
    'cook': 'طاهي',
    'chef': 'طاهي',
    'cashier': 'كاشير',
    'security guard': 'حارس أمن',
    'warehouse': 'المستودع',
    'construction': 'البناء',
    'painter': 'دهّان',
    'electrician': 'كهربائي',
    'plumber': 'سبّاك',
    'technician': 'فني',
    'salesman': 'بائع',
    'waiter': 'مقدم طعام',
    'hospitality': 'الضيافة',

    # Section headings & common CV terms (offline fallback)
    'work experiences': 'الخبرات المهنية وسجل العمل',
    'education qualification': 'المؤهلات العلمية والدراسية',
    'education qualifications': 'المؤهلات العلمية والدراسية',
    'educational qualification': 'المؤهلات العلمية والدراسية',
    'educational qualifications': 'المؤهلات العلمية والدراسية',
    'additional qualification': 'مؤهلات إضافية',
    'additional qualifications': 'مؤهلات إضافية',
    'personal skills': 'المهارات الشخصية',
    'strengths': 'نقاط القوة',
    'srengths': 'نقاط القوة',
    'strength': 'نقاط القوة',
    'languages known': 'اللغات المتقنة',
    'language': 'اللغة',
    'speaking': 'التحدث',
    'personal profile': 'الملف الشخصي',
    'hobbies': 'الهوايات والاهتمامات',
    'hobby': 'الهواية',
    'declaration': 'الإقرار',
    'objective': 'الهدف الوظيفي',
    'responsibilities': 'المسؤوليات',
    'experience certificate': 'شهادة خبرة',
    'marksheet': 'كشف الدرجات',
    'marks sheet': 'كشف الدرجات',
    'subjects': 'المواد',
    'max. marks': 'الدرجة العظمى',
    'marks obtained': 'الدرجات الحاصلة عليها',
    'nationality': 'الجنسية',
    'indian': 'هندي',
    'india': 'الهند',
    'kashmir': 'كشمير',
    'kashimr india': 'كشمير، الهند',
    'present address': 'العنوان الحالي',
    'english': 'الإنجليزية',
    'hindi': 'الهندية',
    'arabic': 'العربية',
    'cricket': 'الكريكيت',
    'fishing': 'صيد الأسماك',
    'fishiing': 'صيد الأسماك',
    'driving': 'القيادة',
    'diriving': 'القيادة',
    'outdoor refreshment': 'الترفيه في الهواء الطلق',
    # Common CV phrases / OCR corrections (offline fallback)
    'working as a barista &incharge in java time': 'العمل كباريستا ومسؤول في مقهى جافا تايم',
    'may duties for': 'مهامي الموكلة إليّ من',
    'total stratification of my superior': 'الرضا التام لمسؤولي',
    'total satisfaction of my superior': 'الرضا التام لمسؤولي',
    'contact number': 'رقم التواصل',
    'phone number': 'رقم الهاتف',
    'email address': 'البريد الإلكتروني',
    'permanent address': 'العنوان الدائم',
    'father name': 'اسم الأب',
    'mother name': 'اسم الأم',
    'name of father': 'اسم الأب',
    'name of mother': 'اسم الأم',
    'name of spouse': 'اسم الزوج / الزوجة',
    'legal guardian': 'الوصي القانوني',
    'surname': 'اسم العائلة',
    'given name': 'الاسم الأول',
    'given names': 'الأسماء الأولى',
    'sex': 'الجنس',
    'type': 'النوع',
    'country code': 'رمز الدولة',
    'passport no': 'رقم الجواز',
    'passport number': 'رقم الجواز',
    'old passport no': 'رقم الجواز القديم',
    'old passport': 'الجواز القديم',
    'file no': 'رقم الملف',
    'signature': 'التوقيع',
    'note': 'ملاحظة',
    'marks': 'الدرجات',
    'max marks': 'الدرجة العظمى',
    'legend of grades': 'دليل التقديرات',
    'head office': 'المكتب الرئيسي',
    'controller of examiner': 'مراقب الامتحانات',
    'professional computer institute': 'معهد الحاسوب المهني',
    'vocational computer education society': 'جمعية تعليم الحاسوب المهنية',
    'national computer literacy programme': 'البرنامج الوطني لمحو الأمية الحاسوبية',
    'a non-profit human resource development organisation registered': 'منظمة تنمية الموارد البشرية غير الربحية المسجلة',
    'place of birth': 'مكان الميلاد',
    'place of issue': 'مكان الإصدار',
    'date of issue': 'تاريخ الإصدار',
    'date of expiry': 'تاريخ الانتهاء',
    # Passport page labels (bilingual scanned passports)
    'republic of india': 'جمهورية الهند',
    'country code / passport no': 'رمز الدولة / رقم الجواز',
    'given name(s)': 'الاسم الأول',
    'nationality / sex': 'الجنسية / الجنس',
    'name of father / legal guardian': 'اسم الأب / الوصي القانوني',
    'old passport no. with date and place of issue': 'رقم الجواز القديم مع تاريخ ومكان الإصدار',
    'date': 'التاريخ',
    # OCR fragments from scanned marksheets
    '(regd. under trust act. 1977 ja': 'مسجل بموجب قانون الائتمان لعام 1977',
    '(regd. under trust act. 1977': 'مسجل بموجب قانون الائتمان لعام 1977',
    'regd. under trust act. 1977': 'مسجل بموجب قانون الائتمان لعام 1977',
    # Common hospitality / sidebar / award terms (offline fallback)
    'achievements & awards': 'الإنجازات والشهادات',
    'achievements and awards': 'الإنجازات والشهادات',
    'fast learner': 'سريع التعلم',
    'communication': 'مهارات التواصل',
    'hard working': 'الجد والاجتهاد في العمل',
    'hardworking': 'الجد والاجتهاد في العمل',
    'relationship development': 'بناء وتطوير العلاقات',
    'award on': 'تاريخ المنح',
    'issued on': 'تاريخ الإصدار',
    'certificate number': 'رقم الشهادة',
    'junior high school': 'المرحلة المتوسطة',
    'senior high school': 'المرحلة الثانوية',
    'housekeeping': 'التدبير الفندقي والنظافة',
    'foodserver': 'مقدم طعام',
    'junior barista': 'باريستا مبتدئ',
    'juniorbarista': 'باريستا مبتدئ',
    'food safety for catering': 'سلامة الغذاء للتموين والضيافة',
    'principle of health and safety': 'مبادئ الصحة والسلامة',
}


# Shared multi-provider translation service (src/core/file_translator.py):
# clients5 -> GTX -> MyMemory -> deep_translator, 12s timeouts, error-page
# detection. Reused here instead of a bespoke per-line urllib call with a 5s
# timeout whose failures were swallowed, silently leaving English behind
# whenever Google throttled/timed out (shared server IPs get 429 quickly).
_TRANSLATION_SERVICE = None
_TRANSLATION_CACHE = {}
_LAST_TRANSLATION_STATS = {"total": 0, "online_ok": 0, "failed": 0}


def _get_translation_service():
    """Return the shared TranslationService singleton, or None if unavailable."""
    global _TRANSLATION_SERVICE
    if _TRANSLATION_SERVICE is not None:
        return _TRANSLATION_SERVICE
    try:
        try:
            from src.core.file_translator import TranslationService
        except ImportError:
            from core.file_translator import TranslationService
    except Exception:
        try:
            from ..core.file_translator import TranslationService
        except Exception:
            return None
    try:
        _TRANSLATION_SERVICE = TranslationService(source_lang="auto", target_lang="ar")
    except Exception:
        return None
    return _TRANSLATION_SERVICE


def _translate_online_gtx(text: str) -> str:
    """Translate via the Google GTX endpoint (kept for backward compatibility)."""
    service = _get_translation_service()
    if service is None or not str(text).strip():
        return ""
    try:
        return service._call_gtx(str(text).strip(), service.source_lang, service.target_lang) or ""
    except Exception:
        return ""


def _has_latin_letters(text: str) -> bool:
    return any('a' <= c <= 'z' or 'A' <= c <= 'Z' for c in str(text or ""))


def _online_translation_ok(source: str, result) -> bool:
    """True only when a provider returned a genuinely different, non-error result."""
    if result is None:
        return False
    res = str(result).strip()
    src = str(source).strip()
    if not res or res == src:
        return False
    low = res.lower()
    if any(sig in low for sig in ("translation error", "too many requests", "<html", "<!doctype", "|||split|||")):
        return False
    # A whole mega-chunk wrongly assigned to one line on split failure
    if len(res) > len(src) * 4 + 100:
        return False
    # Providers that fail return the source text; a Latin-only "translation"
    # of Latin source text means nothing was actually translated.
    if _has_latin_letters(src) and not any('\u0600' <= c <= '\u06FF' for c in res):
        return False
    return True


_ABBREV_TRANSLATION_FIXES = (
    (re.compile(r'\bRegd\b\.?', re.IGNORECASE), 'مسجل'),
    (re.compile(r'\bGovt\b\.?', re.IGNORECASE), 'حكومة'),
    (re.compile(r'&\s*XAMINER\b', re.IGNORECASE), 'الممتحن'),
    (re.compile(r'\b(?:CONTROLLE|CONTROLLER)\b', re.IGNORECASE), 'المراقب'),
    (re.compile(r'(?<=[-–—]\s)الحاضر\s*$'), 'حتى الآن'),
    (re.compile(r'^الجائزة\s+في\s*:'), 'تاريخ المنح:'),
    (re.compile(r'^صدر\s+بتاريخ\s*:'), 'تاريخ الإصدار:'),
)


def _polish_translation(text):
    """Clean leftover English OCR abbreviations from an Arabic translation."""
    s = str(text or '')
    for pattern, replacement in _ABBREV_TRANSLATION_FIXES:
        s = pattern.sub(replacement, s)
    s = re.sub(r'\(\s+', '(', s)
    s = re.sub(r'\s+\)', ')', s)
    s = re.sub(r'\s{2,}', ' ', s).strip()
    return s


def _manual_fallback_translate(clean: str) -> str:
    """Last-resort term-by-term replacement using MANUAL_TRANSLATION_MAP (offline)."""
    processed = clean
    for eng_term in sorted(MANUAL_TRANSLATION_MAP.keys(), key=len, reverse=True):
        pattern = re.compile(rf'\b{re.escape(eng_term)}\b', re.IGNORECASE)
        processed = pattern.sub(MANUAL_TRANSLATION_MAP[eng_term], processed)

    # Clean residual punctuation or dangling English words
    processed = re.sub(r'\b(and|with|in|of|for|to|the|at|by|from|yrs|yr|years|year)\b', '', processed, flags=re.IGNORECASE)
    processed = re.sub(r'\s{2,}', ' ', processed).strip()
    return processed


def translate_lines_to_arabic(lines: list) -> list:
    """Translate lines to Arabic: manual map -> one batched online pass -> manual fallback.

    The whole CV is sent through TranslationService.translate_batch_fast in a
    handful of requests instead of one fragile request per line, and successes
    are cached so Streamlit reruns do not re-hit the provider. Lines that
    still cannot be translated online fall back to the manual map and are
    counted in _LAST_TRANSLATION_STATS so the UI can warn the user instead of
    silently rendering raw English.
    """
    global _LAST_TRANSLATION_STATS
    inputs = [str(l) for l in (lines or []) if str(l).strip()]
    results = [None] * len(inputs)
    pending_idx = []
    for i, raw in enumerate(inputs):
        clean = raw.strip()
        key = clean.lower().rstrip('.:;,')
        if key in MANUAL_TRANSLATION_MAP:
            results[i] = MANUAL_TRANSLATION_MAP[key]
        elif not _has_latin_letters(clean):
            results[i] = clean
        elif (sum(1 for c in clean if '\u0600' <= c <= '\u06FF') >= 4 and
              sum(1 for c in clean if '\u0600' <= c <= '\u06FF') >
              sum(1 for c in clean if 'a' <= c.lower() <= 'z') * 1.5):
            # Already Arabic-dominant (e.g. Arabic OCR with a stray Latin
            # token): keep as-is instead of sending Arabic→Arabic.
            results[i] = clean
        elif clean in _TRANSLATION_CACHE:
            results[i] = _TRANSLATION_CACHE[clean]
        else:
            pending_idx.append(i)

    online_ok = 0
    failed = 0
    if pending_idx:
        pending_texts = [inputs[i].strip() for i in pending_idx]
        service = _get_translation_service()
        translated_map = {}
        if service is not None:
            # Auto-detect treats a whole bulk request as Arabic when even a few
            # OCR lines contain Arabic script, returns the chunk unchanged and
            # leaves the English lines untranslated. Keep the bulk batch
            # pure-Latin and translate Arabic/Latin mixed lines separately.
            arabic_idx = [
                pos for pos, txt in enumerate(pending_texts)
                if any('\u0600' <= c <= '\u06FF' for c in txt)
            ]
            arabic_set = set(arabic_idx)
            latin_idx = [pos for pos in range(len(pending_texts)) if pos not in arabic_set]

            def _call_single(pos):
                text = pending_texts[pos]
                try:
                    res = service._translate_piece(text)
                except Exception:
                    res = None
                if _online_translation_ok(text, res):
                    return res
                # Mixed Arabic/Latin lines (bilingual certificates/tables)
                # make auto-detect return the source unchanged; force the
                # English side as source so the English words get translated.
                for _fn in (service._call_clients5, service._call_gtx):
                    try:
                        res_en = _fn(text, "en", "ar")
                    except Exception:
                        res_en = None
                    if _online_translation_ok(text, res_en):
                        return res_en
                return res

            if latin_idx:
                latin_texts = [pending_texts[pos] for pos in latin_idx]
                batch_res = None
                try:
                    batch_res = service.translate_batch_fast(latin_texts)
                except Exception:
                    batch_res = None
                if batch_res:
                    for j, pos in enumerate(latin_idx):
                        res = batch_res[j] if j < len(batch_res) else None
                        if _online_translation_ok(latin_texts[j], res):
                            translated_map[pos] = str(res).strip()

            retry_positions = [pos for pos in range(len(pending_texts)) if pos not in translated_map]
            if retry_positions and (translated_map or not latin_idx):
                # Retry leftovers individually when a provider is demonstrably
                # reachable (or when only mixed lines exist, via one probe):
                # protects off-line servers from dozens of 12s provider
                # timeouts, while recovering lines dropped by a bad batch.
                from concurrent.futures import ThreadPoolExecutor
                ordered = [pos for pos in arabic_idx if pos in retry_positions]
                ordered += [pos for pos in retry_positions if pos not in arabic_set]
                if not translated_map:
                    probe = ordered[0]
                    res = _call_single(probe)
                    if _online_translation_ok(pending_texts[probe], res):
                        translated_map[probe] = str(res).strip()
                        ordered = ordered[1:]
                    else:
                        ordered = []
                if ordered:
                    with ThreadPoolExecutor(max_workers=min(4, len(ordered))) as pool:
                        for pos, res in zip(ordered, pool.map(_call_single, ordered)):
                            if _online_translation_ok(pending_texts[pos], res):
                                translated_map[pos] = str(res).strip()

        for pos, idx in enumerate(pending_idx):
            if pos in translated_map:
                text_ar = _polish_translation(translated_map[pos])
                results[idx] = text_ar
                _TRANSLATION_CACHE[inputs[idx].strip()] = text_ar
                online_ok += 1
            else:
                fallback = _polish_translation(_manual_fallback_translate(inputs[idx].strip()))
                results[idx] = fallback
                if _has_latin_letters(fallback):
                    failed += 1

    _LAST_TRANSLATION_STATS = {"total": len(pending_idx), "online_ok": online_ok, "failed": failed}
    return [r if r is not None else "" for r in results]


def translate_sentence_to_arabic(text: str) -> str:
    """Translate an English sentence or phrase into natural Arabic without leaving raw English words."""
    clean = str(text or "").strip()
    if not clean:
        return ""

    # Direct match in manual dictionary (case-insensitive)
    clean_lower = clean.lower().rstrip('.:;,')
    if clean_lower in MANUAL_TRANSLATION_MAP:
        return MANUAL_TRANSLATION_MAP[clean_lower]
    if not _has_latin_letters(clean):
        return clean

    translated = translate_lines_to_arabic([clean])
    return translated[0] if translated else clean


def translate_or_format_to_arabic(lines: list) -> list:
    """Helper to translate list of strings to Arabic (one batched online pass)."""
    if not lines:
        return []
    return translate_lines_to_arabic([l for l in lines if str(l).strip()])


_CV_PLACEHOLDER_RE = re.compile(r'\[\s*(?:PHONE|EMAIL)\s*REMOVED\s*\]', re.IGNORECASE)
_CV_JUNK_PATTERNS = [
    r'ocr\.space', r'get your own.*api', r'testing only',
    r'not for production', r'freekey', r'^\s*https?://\S+\s*$',
    r'^\s*[-_=]{3,}\s*$',
]
_CV_SECTION_TITLES = {
    'general': 'معلومات عامة',
    'objective': 'الهدف الوظيفي',
    'summary': 'الملخص المهني',
    'experience': 'الخبرات العملية',
    'skills': 'المهارات',
    'strengths': 'نقاط القوة',
    'achievements': 'الإنجازات والشهادات',
    'certifications': 'الشهادات والدورات',
    'education': 'التعليم والمؤهلات',
    'additional': 'مؤهلات إضافية',
    'languages': 'اللغات',
    'personal': 'البيانات الشخصية',
    'hobbies': 'الهوايات والاهتمامات',
    'declaration': 'الإقرار',
    'certificate': 'شهادة خبرة',
    'marksheet': 'كشف الدرجات',
    'diploma': 'دبلوم الحاسب الآلي',
    'passport': 'جواز السفر',
    'contact': '__drop__',
}
_SIDEBAR_SECTION_KEYS = frozenset({
    'skills', 'strengths', 'achievements', 'certifications',
    'additional', 'languages', 'personal', 'hobbies',
})
_CV_SECTION_ALIASES = {
    # Contact (dropped completely to preserve privacy)
    'contact': 'contact', 'contacts': 'contact', 'contact info': 'contact',
    'contact information': 'contact', 'contact details': 'contact', 'contact detail': 'contact',
    'contact me': 'contact', 'get in touch': 'contact', 'reach me': 'contact',
    'التواصل': 'contact', 'بيانات التواصل': 'contact', 'معلومات التواصل': 'contact',
    'الاتصال': 'contact', 'معلومات الاتصال': 'contact', 'طرق التواصل': 'contact',
    'بيانات الاتصال': 'contact',
    # Objective
    'objective': 'objective', 'objectives': 'objective', 'career objective': 'objective',
    'career objectives': 'objective', 'الهدف الوظيفي': 'objective', 'الهدف المهني': 'objective',
    # Summary
    'profile summary': 'summary', 'professional summary': 'summary',
    'summary': 'summary', 'profile': 'summary', 'about me': 'summary', 'personal statement': 'summary',
    'executive summary': 'summary', 'النبذة': 'summary', 'الملخص': 'summary',
    'الملخص المهني': 'summary', 'نبذة عني': 'summary',
    # Experience
    'work experience': 'experience', 'work experiences': 'experience', 'experience': 'experience',
    'experiences': 'experience', 'employment history': 'experience', 'work history': 'experience',
    'professional experience': 'experience', 'career history': 'experience', 'employment': 'experience',
    'الخبرات': 'experience', 'الخبرات المهنية': 'experience', 'سجل العمل': 'experience', 'الخبرة': 'experience',
    'الخبرة العملية': 'experience', 'الخبرات العملية': 'experience',
    # Education
    'education': 'education', 'education qualification': 'education', 'education qualifications': 'education',
    'educational qualification': 'education', 'educational qualifications': 'education',
    'academic background': 'education', 'academic qualification': 'education',
    'academic qualifications': 'education', 'qualification': 'education', 'qualifications': 'education',
    'educational level': 'education', 'المؤهلات': 'education', 'المؤهلات العلمية': 'education',
    'التعليم': 'education', 'المؤهلات الأكاديمية': 'education', 'التعليم والمؤهلات': 'education',
    # Skills
    'skills': 'skills', 'skill': 'skills', 'personal skills': 'skills', 'core skills': 'skills',
    'key skills': 'skills', 'technical skills': 'skills', 'soft skills': 'skills',
    'competencies': 'skills', 'abilities': 'skills', 'capabilities': 'skills',
    'المهارات': 'skills', 'المهارات الشخصية': 'skills', 'القدرات': 'skills', 'المهارات العملية': 'skills',
    # Strengths
    'strengths': 'strengths', 'srengths': 'strengths', 'strength': 'strengths',
    'personal strengths': 'strengths', 'نقاط القوة': 'strengths',
    # Achievements & Awards
    'achievements': 'achievements', 'achievement': 'achievements', 'awards': 'achievements',
    'award': 'achievements', 'achievements & awards': 'achievements', 'achievements and awards': 'achievements',
    'awards & achievements': 'achievements', 'awards and achievements': 'achievements',
    'honors & awards': 'achievements', 'honors and awards': 'achievements', 'accomplishments': 'achievements',
    'الإنجازات': 'achievements', 'الإنجازات والجوائز': 'achievements', 'الإنجازات والشهادات': 'achievements',
    'الجوائز': 'achievements', 'الشهادات والجوائز': 'achievements',
    # Additional qualifications / certifications
    'additional qualification': 'additional', 'additional qualifications': 'additional',
    'مؤهلات إضافية': 'additional', 'المؤهلات الإضافية': 'additional',
    'certifications': 'certifications', 'certification': 'certifications',
    'certificates': 'certifications', 'courses': 'certifications', 'training': 'certifications',
    'training courses': 'certifications', 'professional certifications': 'certifications',
    'الدورات': 'certifications', 'الشهادات': 'certifications', 'الدورات التدريبية': 'certifications',
    # Languages
    'languages': 'languages', 'languages known': 'languages', 'language known': 'languages',
    'language skills': 'languages', 'اللغات': 'languages', 'اللغات المتقنة': 'languages',
    # Personal profile / info
    'personal profile': 'personal', 'personal information': 'personal', 'personal details': 'personal',
    'personal data': 'personal', 'personal info': 'personal', 'information': 'personal',
    'البيانات الشخصية': 'personal', 'الملف الشخصي': 'personal', 'معلومات شخصية': 'personal',
    'البيانات الأساسية': 'personal',
    # Hobbies
    'hobbies': 'hobbies', 'hobby': 'hobbies', 'interests': 'hobbies', 'hobbies and interests': 'hobbies',
    'hobbies & interests': 'hobbies', 'extracurricular activities': 'hobbies',
    'الهوايات': 'hobbies', 'الاهتمامات': 'hobbies', 'الهوايات والاهتمامات': 'hobbies',
    # Declaration / references
    'declaration': 'declaration', 'references': 'declaration', 'reference': 'declaration',
    'self declaration': 'declaration', 'الإقرار': 'declaration', 'إقرار': 'declaration',
    'المراجع': 'declaration',
    # Documents & certificates found on extra CV pages
    'experience certificate': 'certificate', 'experience certificates': 'certificate',
    'marksheet': 'marksheet', 'marks sheet': 'marksheet', 'transcript': 'marksheet',
    'academic transcript': 'marksheet', 'subjects': 'marksheet',
    'passport': 'passport', 'passport details': 'passport',
    'republic of india': 'passport', 'a national computer literacy programme': 'diploma',
    'it education': 'diploma', 'it programme vce ngo': 'diploma', 'الدبلوم': 'diploma',
    'شهادة خبرة': 'certificate', 'كشف الدرجات': 'marksheet', 'جواز السفر': 'passport',
}
_CV_FORBIDDEN_NAME_WORDS = {
    'curriculum', 'vitae', 'resume', 'cv', 'quality', 'assurance', 'core', 'skills', 'skill',
    'high', 'school', 'work', 'experience', 'experiences', 'education', 'profile', 'summary',
    'information', 'duties', 'responsibilities', 'applicant', 'objective', 'declaration',
    'hobbies', 'languages', 'language', 'personal', 'additional', 'marksheet', 'passport',
    'certificate', 'certificates', 'certifications', 'strengths', 'srengths', 'mobile', 'email',
    'phone', 'contact', 'contacts', 'address', 'references', 'reference', 'nationality',
    'religion', 'birth', 'date', 'status', 'gender', 'visa', 'iqama', 'male', 'female',
    'single', 'married', 'achievements', 'awards', 'award', 'learner', 'fast', 'communication',
    'hard', 'working', 'hardworking', 'relationship', 'development', 'teamwork', 'barista',
    'waiter', 'housekeeping', 'foodserver', 'driver', 'cleaner', 'helper', 'chef', 'cook',
    'restaurant', 'hotel', 'company', 'global', 'neom', 'level', 'international', 'safety',
    'food', 'coffee', 'sustainability', 'series', 'national', 'junior', 'senior', 'issued',
    'qualifications', 'principle', 'health', 'catering', 'maintenance', 'machinery',
    # Common countries/cities/nationalities/languages that appear in sidebars near names
    'saudi', 'arabia', 'emirates', 'filipino', 'philippines', 'india', 'indian',
    'pakistan', 'bangladesh', 'nepal', 'egypt', 'jordan', 'syria', 'yemen', 'sudan',
    'indonesia', 'malaysia', 'jeddah', 'riyadh', 'makkah', 'mecca', 'dammam', 'medina',
    'dubai', 'sharjah', 'qatar', 'kuwait', 'bahrain', 'tabuk', 'city',
    'english', 'arabic', 'french', 'german', 'spanish', 'urdu', 'hindi', 'tagalog',
}


_CV_PASSPORT_LABEL_RE = re.compile(
    r"(?<![A-Za-z])(?:"
    r"Old\s+Passport\s+No\.?(?:\s+with\s+Date\s+and\s+Place\s+of\s+issue)?"
    r"|Name\s+of\s+Father(?:\s*/\s*Legal\s+Guardian)?"
    r"|Name\s+of\s+(?:Mother|Spouse)"
    r"|Country\s+Code|Passport\s+(?:No\.?|Number)|Passport\s+Details?"
    r"|Given\s+Names?(?:\(s\))?|Place\s+of\s+(?:Birth|Issue)|Date\s+of\s+(?:Birth|Issue|Expiry)"
    r"|Republic\s+of\s+India|Legal\s+Guardian|Surname|Nationality|Sex|File\s+No\.?|Signature"
    r")(?![A-Za-z])",
    re.IGNORECASE,
)


def _clean_passport_label_line(s):
    """Strip OCR garbage around bilingual passport label rows.

    Scanned passports carry Hindi/Arabic OCR noise around English labels
    (e.g. ``‘ory weal ant eit / Place of issue``). Rebuilding the known label
    keeps the row translatable instead of passing gibberish to the translator.
    """
    raw = str(s or '')
    matches = list(_CV_PASSPORT_LABEL_RE.finditer(raw))
    if not matches:
        return raw
    has_arabic = any('\u0600' <= ch <= '\u06FF' for ch in raw)
    prefix = raw[:matches[0].start()]
    slash_prefix = '/' in prefix
    garbled_prefix = bool(prefix.strip()) and not re.search(r"[a-z]", prefix)
    residual = _CV_PASSPORT_LABEL_RE.sub('', raw)
    residual_meaningful = bool(re.search(r"[A-Za-z]{2,}|\d", residual))
    if not (has_arabic or slash_prefix or garbled_prefix) and residual_meaningful:
        # A real label/value pair ("Date of Birth : 02/06/1996") — leave alone.
        return raw
    labels = []
    for m in matches:
        label = re.sub(r'\s+', ' ', m.group(0)).strip()
        if label and label.lower() not in [x.lower() for x in labels]:
            labels.append(label)
    return ' / '.join(labels) if labels else raw


def _normalize_cv_heading(line):
    s = _CV_PLACEHOLDER_RE.sub('', str(line or '')).strip()
    s = re.sub(r'^[>\u2022\u25cf\u25aa\u25ab\u27a2\u27a4\u2013\u2014\u2012\u2013\-•*\s]+', '', s)
    s = re.sub(r'\s+', ' ', s).strip()
    s = s.strip(' :;.,-_|')
    return s.lower()


def _clean_cv_line(line):
    raw = _PUA_ICON_STRIP_RX.sub('', str(line or ''))
    had_placeholder = bool(_CV_PLACEHOLDER_RE.search(raw))
    s = _CV_PLACEHOLDER_RE.sub(' ', raw)
    s = re.sub(r'^[>\u2022\u00b7\u25cf\u25aa\u25ab\u27a2\u27a4\u2013\u2014\-•*.\s]+', lambda m: '' if not re.match(r'^\.\d', m.group(0)) else m.group(0), s)
    # OCR often reads capital "I" as a standalone pipe "|" ("where | can", "| certify")
    s = re.sub(r'(?<!\S)\|(?!\S)', 'I', s)
    # Empty parentheses left behind by removed phone/email placeholders
    s = re.sub(r'\(\s*\)', ' ', s)
    # Common OCR digit/letter confusion in date labels ("Dare :04/07/2020")
    s = re.sub(r'^Dare\s*:?\s*(?=\d)', 'Date : ', s, flags=re.IGNORECASE)
    # OCR misread of "COMP.FUNDAMENTALS" on computer marksheets
    s = re.sub(r'^OMP\.FUNDAMENTALS\b', 'COMP.FUNDAMENTALS', s, flags=re.IGNORECASE)
    # Marksheet footer OCR fixes ("CONTROLLE", "&XAMINER")
    s = re.sub(r'\bCONTROLLE\b', 'CONTROLLER', s, flags=re.IGNORECASE)
    s = re.sub(r'&\s*XAMINER\b', 'EXAMINER', s, flags=re.IGNORECASE)
    # Bilingual passport value row: "= IND اا N5729217" -> "India - N5729217"
    s = re.sub(r'^=\s*IND\b.*?\b([A-Z]\d{6,})\b.*$', r'India - \1', s)
    s = _clean_passport_label_line(s)
    # Strip bidi control marks left by OCR so punctuation/pipe cleanup works.
    s = re.sub(r'[\u200e\u200f\u202a-\u202e\u2066-\u2069]', '', s)
    s = re.sub(r'\s+', ' ', s).strip()
    s = s.strip(' |')
    if had_placeholder and sum(1 for c in s if c.isalnum()) < 3:
        return ''
    if had_placeholder:
        words = re.findall(r"[A-Za-z\u0600-\u06FF']+", s)
        contact_words = {
            'mobile', 'no', 'phone', 'tel', 'telephone', 'email', 'e', 'mail',
            'contact', 'fax', 'cell', 'whatsapp', 'number',
        }
        if all(w.lower() in contact_words for w in words):
            return ''
    return s


def _cv_line_is_junk(s):
    if not s or not str(s).strip():
        return True
    s = str(s).strip()
    low = s.lower()
    if any(re.search(p, s, re.IGNORECASE) for p in _CV_JUNK_PATTERNS):
        return True
    # Passport machine-readable zone lines are never useful CV content
    if '<<<' in s or (s.count('<') >= 4 and len(s) >= 20):
        return True
    # Leftover OCR noise symbols / angle brackets from damaged scans
    if re.search(r"[\\^~`€£¥¤¢©®™«»\uFFFD<>\[\]]", s):
        return True
    if re.match(r'^(?:https?://|www\.)\S+$', low):
        return True
    alnum = sum(1 for c in s if c.isalnum())
    if alnum < 2:
        return True
    # Tiny lowercase/mixed-case letter fragments ("eS", "bd") are OCR noise;
    # keep short uppercase abbreviations ("IT", "HR") and numeric marks ("83").
    if len(s) <= 2 and s.isalpha() and not s.isupper():
        return True
    visible = sum(1 for c in s if not c.isspace())
    if visible and (alnum / float(visible)) < 0.35:
        return True
    return False


def _detect_cv_section(line):
    norm = _normalize_cv_heading(line)
    if not norm:
        return None
    if norm in ('curriculum vitae', 'curriculum vitae (cv)', 'resume', 'cv', 'resume/cv', 'السيرة الذاتية'):
        return ('__skip__', '')
    key = _CV_SECTION_ALIASES.get(norm)
    if key is None and norm.endswith('s') and len(norm) > 3:
        key = _CV_SECTION_ALIASES.get(norm[:-1])
    if key is None and ('republic of india' in norm or norm.startswith('passport')):
        key = 'passport'
    if key is not None:
        return (key, _CV_SECTION_TITLES.get(key, ''))
    raw = str(line).strip()
    words = norm.split()
    if raw.endswith(':') and 1 <= len(words) <= 5 and len(raw) <= 48:
        # Never mistake inline metadata labels ("Award on:", "Issued on:",
        # "Date:", "Note:") for standalone section headings.
        if _AWARD_META_PREFIX_RE.match(raw) or norm in (
            'award on', 'awarded on', 'issued on', 'issue date', 'date', 'note', 'notes',
            'from', 'to', 'tel', 'fax', 'address', 'nationality', 'dob', 'date of birth',
            'place of birth', 'place of issue', 'date of issue', 'date of expiry',
            'marital status', 'religion', 'gender', 'sex', 'passport no', 'iqama',
        ):
            return None
        # Custom "Heading:" lines must look like real headings: letters only
        # (plus & / - . '), no digits/quotes/odd OCR punctuation. This prevents
        # passport/OCR lines like `gt, "5701/2016 :` from splitting sections.
        if any(ch.isdigit() for ch in norm):
            return None
        if not re.fullmatch(r"[A-Za-z\u0600-\u06FF &/\-.'()]+", norm):
            return None
        if not any(len(re.sub(r"[^A-Za-z\u0600-\u06FF]", "", w)) >= 3 for w in words):
            return None
        title = raw.rstrip(':').strip()
        return ('custom', title)
    return None


def _is_plausible_name_line(line):
    if not line or any(ch.isdigit() for ch in line):
        return False
    if len(line) > 70:
        return False
    s = re.sub(r'^(?:full\s+)?name\s*[:\-]\s*', '', line.strip(), flags=re.IGNORECASE).strip()
    words = s.split()
    if not (1 <= len(words) <= 5):
        return False
    if not all(re.fullmatch(r"[A-Za-z\u0600-\u06FF][A-Za-z\u0600-\u06FF.'\-]*", w) for w in words):
        return False
    low = _normalize_cv_heading(s)
    if low in _CV_SECTION_ALIASES or low in ('curriculum vitae', 'resume', 'cv'):
        return False
    if any(w.lower().strip(".'-") in _CV_FORBIDDEN_NAME_WORDS for w in words):
        return False
    return True


def _same_cv_text(a, b):
    na = re.sub(r'\s+', ' ', str(a or '')).strip().lower()
    nb = re.sub(r'\s+', ' ', str(b or '')).strip().lower()
    return bool(na) and na == nb


# ── Structured CV Parsing & RTL Two-Column Template Helpers ──────────────────

_DATE_MONTH_PAT = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|"
    r"يناير|فبراير|مارس|أبريل|ابريل|مايو|يونيو|يوليو|أغسطس|اغسطس|سبتمبر|أكتوبر|اكتوبر|نوفمبر|ديسمبر)"
)
_SINGLE_DATE_PAT = (
    rf"(?:{_DATE_MONTH_PAT}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}"
    rf"|{_DATE_MONTH_PAT}\.?,?\s+\d{{4}}"
    rf"|\d{{1,2}}\s+{_DATE_MONTH_PAT}\.?,?\s+\d{{4}}"
    rf"|\d{{1,2}}[/-]\d{{1,2}}[/-]\d{{2,4}}"
    rf"|\d{{1,2}}[/-]\d{{4}}"
    rf"|(?:19|20)\d{{2}})"
)
_DATE_END_PAT = rf"(?:{_SINGLE_DATE_PAT}|present|current|now|till\s*date|to\s*date|ongoing|حتى\s*الآن|الآن|حالياً)"
_DATE_SPAN_RE = re.compile(
    rf"^\s*(?:from\s+)?{_SINGLE_DATE_PAT}(?:\s*(?:[-–—~]|to|until|حتى|إلى)\s*{_DATE_END_PAT})?\s*$",
    re.IGNORECASE,
)
_YEAR_RANGE_RE = re.compile(r"^\s*(?:19|20)\d{2}(?:\s*[-–—/]\s*(?:(?:19|20)\d{2}|present|now|حتى\s*الآن))?\s*$", re.IGNORECASE)
_AWARD_META_PREFIX_RE = re.compile(
    r"^\s*(?:award(?:ed)?\s*on|issued\s*on|issue\s*date|date\s*(?:of\s*issue)?|"
    r"certificate\s*(?:number|no\.?|id)|cert\.?\s*no\.?|license\s*(?:number|no\.?)|"
    r"valid\s*(?:until|thru|through)|تاريخ\s*(?:المنح|الإصدار|الاصدار)?|رقم\s*الشهادة)\s*:?",
    re.IGNORECASE,
)
_EDU_DEGREE_START_RE = re.compile(
    r"^\s*(?:junior\s+high|senior\s+high|high\s+school|secondary|elementary|primary|"
    r"bachelor|master|diploma|associate|degree|b\.?sc|b\.?a\.?|m\.?sc|m\.?a\.?|ph\.?d|"
    r"vocational|college|university|بكالوريوس|ماجستير|دبلوم|ثانوي|الثانوية|المتوسطة|المرحلة)",
    re.IGNORECASE,
)
_EXP_DUTY_VERB_RE = re.compile(
    r"^(?:brew|prepare|preparing|follow|greet|make|handle|clean|wipe|take|check|process|"
    r"maintain|responsible|ensuring|ensure|restocked|restock|assist|assisting|perform|"
    r"performed|conduct|conducted|monitor|monitored|provide|provided|serve|served|"
    r"operate|operated|manage|managed|support|deliver|delivered|coordinate|develop|"
    r"worked|working|washed|cleaned|served|handled|assisted|followed|maintained)\b",
    re.IGNORECASE,
)
_RAW_BULLET_START_RE = re.compile(r"^\s*[•\u2022\u00b7\uf0b7\uf0a7\uf0d8\u25aa\u25ab\u25cf\u25cb\u27a2\u27a4\-*–—]")
_WRAP_JOIN_TAIL_RE = re.compile(r"\b(?:in|of|for|and|to|on|at|with|by|from|the|a|an|&)\s*$", re.IGNORECASE)


def _is_date_span(text: str) -> bool:
    s = _clean_render_text(str(text or "")).strip(" ()[]|•-–—")
    if not s or len(s) > 55:
        return False
    return bool(_DATE_SPAN_RE.match(s))


def _merge_multiline_headings(raw_entries):
    """Merge wrapped 2-line headings such as 'ACHIEVEMENTS &' + 'AWARDS'."""
    merged = []
    i = 0
    n = len(raw_entries)
    while i < n:
        cur_text, cur_bullet, cur_date = raw_entries[i]
        if (
            not cur_date
            and i + 1 < n
            and not raw_entries[i + 1][2]
            and len(cur_text) <= 28
            and len(raw_entries[i + 1][0]) <= 24
            and re.search(r"(?:&|/|and|و)\s*$", cur_text, re.IGNORECASE)
        ):
            combined = f"{cur_text} {raw_entries[i + 1][0]}".strip()
            if _detect_cv_section(combined) is not None:
                merged.append((combined, False, ""))
                i += 2
                continue
        merged.append((cur_text, cur_bullet, cur_date))
        i += 1
    return merged


def _merge_paragraph_lines(entries):
    """Join wrapped prose lines into fluent paragraphs before translation."""
    paragraphs = []
    for text, had_bullet, _dt in entries:
        s = text.strip()
        if not s:
            continue
        if not paragraphs or had_bullet:
            paragraphs.append(s)
        else:
            prev = paragraphs[-1]
            if prev.endswith((".", "!", "?", "؟")) and len(prev) > 95:
                paragraphs.append(s)
            else:
                paragraphs[-1] = (prev + " " + s).strip()
    return paragraphs


def _parse_experience_entries(entries):
    """Group experience lines into structured jobs: role, company, dates, duties."""
    jobs = []
    current = None

    def _start_job(role, date_str=""):
        nonlocal current
        current = {
            'role': role.strip(),
            'company': '',
            'dates': [date_str.strip()] if date_str.strip() else [],
            'duties': [],  # list of (text, is_bullet)
        }
        jobs.append(current)

    for idx, (text, had_bullet, date_str) in enumerate(entries):
        s = text.strip()
        d = date_str.strip()
        if not s and not d:
            continue

        # Pure standalone date line (e.g. OCR or wrapped end date)
        if (not s and d) or (not had_bullet and not d and _is_date_span(s)):
            dt_val = d or s
            if current is not None and not current['duties'] and len(current['dates']) < 2:
                current['dates'].append(dt_val)
            elif current is not None:
                current['duties'].append((dt_val, False))
            else:
                _start_job('', dt_val)
            continue

        # Line paired with a date on the same row
        if d:
            # Second stacked date row = company line directly under job title
            if (
                current is not None
                and current['role']
                and not current['company']
                and not current['duties']
                and len(current['dates']) == 1
                and not _EXP_DUTY_VERB_RE.match(s)
                and len(s) <= 65
            ):
                current['company'] = s
                current['dates'].append(d)
            else:
                _start_job(s, d)
            continue

        # Check if a short non-bullet line looks like the company directly below a job title
        if (
            current is not None
            and current['role']
            and not current['company']
            and not current['duties']
            and not had_bullet
            and len(s) <= 65
            and ':' not in s
            and not s.endswith('.')
            and not _EXP_DUTY_VERB_RE.match(s)
        ):
            current['company'] = s
            continue

        # Check if a non-bullet short title starts a new job (when followed by a date line)
        next_is_date = (
            idx + 1 < len(entries)
            and not entries[idx + 1][1]
            and (_is_date_span(entries[idx + 1][0]) or bool(entries[idx + 1][2]))
        )
        if not had_bullet and next_is_date and len(s) <= 65 and not s.endswith('.'):
            _start_job(s, "")
            continue

        # Otherwise this is a responsibility/duty line
        if current is None:
            _start_job('', '')

        # Merge wrapped continuation lines so translation receives complete sentences
        is_labeled_duty = bool(re.match(r"^[A-Za-z\u0600-\u06FF][^:]{1,32}:\s+\S", s))
        starts_lower = bool(s) and s[0].islower()
        if (
            current['duties']
            and not had_bullet
            and not is_labeled_duty
            and (
                starts_lower
                or (
                    not current['duties'][-1][0].endswith(('.', '!', '?', '؟'))
                    and not _EXP_DUTY_VERB_RE.match(s)
                    and len(current['duties'][-1][0]) >= 30
                )
            )
        ):
            prev_txt, prev_bul = current['duties'][-1]
            current['duties'][-1] = (f"{prev_txt} {s}".strip(), prev_bul)
        else:
            current['duties'].append((s, had_bullet))

    return jobs


def _parse_education_entries(entries):
    """Group education lines into entries: [{'lines': [...], 'year': '...'}]."""
    edu_items = []
    cur = {'lines': [], 'year': ''}

    def _flush():
        nonlocal cur
        if cur['lines'] or cur['year']:
            edu_items.append(cur)
        cur = {'lines': [], 'year': ''}

    for text, _had_bullet, date_str in entries:
        s = text.strip()
        d = date_str.strip()
        if not s and not d:
            continue
        if _YEAR_RANGE_RE.match(s) or _is_date_span(s):
            cur['year'] = s
            _flush()
            continue
        if cur['lines'] and _EDU_DEGREE_START_RE.match(s) and len(cur['lines']) >= 2:
            _flush()
        if s:
            cur['lines'].append(s)
        if d:
            cur['year'] = d
            _flush()
    _flush()
    return edu_items


def _parse_award_cards(entries):
    """Group achievements/certifications lines into cards with bold title_lines and regular meta_lines."""
    cards = []
    cur = {'titles': [], 'meta': []}
    in_meta = False

    def _flush():
        nonlocal cur, in_meta
        if cur['titles'] or cur['meta']:
            cards.append(cur)
        cur = {'titles': [], 'meta': []}
        in_meta = False

    i = 0
    n = len(entries)
    while i < n:
        text, _had_bullet, date_str = entries[i]
        s = (f"{text} {date_str}".strip() if date_str else text.strip())
        if not s:
            i += 1
            continue

        is_meta = bool(_AWARD_META_PREFIX_RE.match(s)) or _is_date_span(s)
        if is_meta:
            in_meta = True
            # Merge "Award on:" + "June 20, 2025" onto one concise line
            if s.endswith(':') and i + 1 < n:
                nxt_txt, _nb, nxt_dt = entries[i + 1]
                nxt = (f"{nxt_txt} {nxt_dt}".strip() if nxt_dt else nxt_txt.strip())
                if nxt and (len(nxt) <= 38 or _is_date_span(nxt)):
                    s = f"{s} {nxt}"
                    i += 1
            cur['meta'].append(s)
        else:
            if in_meta:
                _flush()
            # Join wrapped title fragment ending with preposition/connector ("Award in" + "Principle...")
            if cur['titles'] and _WRAP_JOIN_TAIL_RE.search(cur['titles'][-1]):
                cur['titles'][-1] = f"{cur['titles'][-1]} {s}".strip()
            else:
                cur['titles'].append(s)
        i += 1
    _flush()
    return cards


def parse_cv_for_template(raw_lines):
    """Parse extracted CV lines into structured Arabic sidebar & main-column data.

    - Candidate name is kept strictly untranslated (exact extracted text).
    - The CONTACT section is dropped completely for privacy.
    - Sections are routed to the right sidebar (skills, achievements, certifications,
      languages, personal, hobbies) and left main column (objective/summary,
      experience, education, and any remaining sections).
    """
    # 1. Pre-clean raw lines while preserving bullet flag and tab-separated dates
    raw_entries = []  # [(clean_text, had_bullet, date_str)]
    for raw in (raw_lines or []):
        raw_s = str(raw or '').strip()
        if not raw_s:
            continue
        date_str = ''
        main_part = raw_s
        if '\t' in raw_s:
            parts = [p.strip() for p in raw_s.split('\t') if p.strip()]
            if len(parts) >= 2 and _is_date_span(parts[-1]):
                date_str = parts[-1]
                main_part = ' '.join(parts[:-1])
            elif len(parts) >= 2 and _is_date_span(parts[0]):
                date_str = parts[0]
                main_part = ' '.join(parts[1:])
        had_bullet = bool(_RAW_BULLET_START_RE.match(main_part))
        s = _clean_cv_line(main_part)
        if date_str:
            date_str = _clean_cv_line(date_str)
        if not s and not date_str:
            continue
        if s and _cv_line_is_junk(s) and not date_str:
            continue
        raw_entries.append((s, had_bullet, date_str))

    raw_entries = _merge_multiline_headings(raw_entries)

    # 2. Detect candidate name BEFORE body sections (never pick bullets/skills)
    cand_name = ''
    for text, had_bullet, date_str in raw_entries[:30]:
        if date_str or had_bullet:
            continue
        if _detect_cv_section(text) is not None:
            # Stop searching past the first body section unless an explicit "Name:" line appears
            break
        if _is_plausible_name_line(text):
            cand_name = re.sub(r'^(?:full\s+)?name\s*[:\-]\s*', '', text.strip(), flags=re.IGNORECASE).strip()
            break
    if not cand_name:
        for text, had_bullet, date_str in raw_entries[:30]:
            if date_str or had_bullet:
                continue
            if re.match(r'^(?:full\s+)?name\s*[:\-]\s*\S', text, re.IGNORECASE):
                cand = re.sub(r'^(?:full\s+)?name\s*[:\-]\s*', '', text.strip(), flags=re.IGNORECASE).strip()
                if _is_plausible_name_line(cand):
                    cand_name = cand
                    break
    if not cand_name:
        # Last resort fallback (e.g., scanned CV where a header preceded the name)
        cur_sec = None
        for text, had_bullet, date_str in raw_entries[:25]:
            det = _detect_cv_section(text)
            if det is not None:
                cur_sec = det[0]
                continue
            if cur_sec in ('contact', 'skills', 'achievements', 'certifications', 'experience', 'education', 'objective', 'summary'):
                continue
            if not had_bullet and not date_str and _is_plausible_name_line(text):
                cand_name = text.strip()
                break

    # 3. Route entries into ordered sections (drop CONTACT completely)
    sections = []
    by_key = {}
    current_key = None

    def _ensure_section(key, title):
        nonlocal current_key
        if key == 'contact':
            current_key = 'contact'
            return None
        if key not in by_key:
            idx = len(sections)
            sections.append({
                'key': key,
                'title': title or _CV_SECTION_TITLES.get(key, ''),
                'entries': [],
                'custom_title': key == 'custom',
            })
            by_key[key] = idx
        else:
            idx = by_key[key]
            if not sections[idx].get('title') and title:
                sections[idx]['title'] = title
        current_key = key
        return sections[idx]

    def _current_section():
        if current_key == 'contact':
            return None
        if current_key is not None:
            return sections[by_key[current_key]]
        return _ensure_section('general', _CV_SECTION_TITLES['general'])

    for text, had_bullet, date_str in raw_entries:
        if cand_name and not date_str and _same_cv_text(text, cand_name):
            continue
        if not date_str:
            det = _detect_cv_section(text)
            if det is not None:
                key, title = det
                if key == '__skip__':
                    current_key = None
                    continue
                _ensure_section(key, title)
                continue
        sec = _current_section()
        if sec is None:
            # Inside dropped CONTACT section — discard completely
            continue
        sec['entries'].append((text, had_bullet, date_str))

    # 4. Structure each section BEFORE translation, then batch-translate everything at once
    payload = []

    def _queue(s: str) -> int:
        idx = len(payload)
        payload.append(s)
        return idx

    structured = []
    for sec in sections:
        if not sec['entries']:
            continue
        key = sec['key']
        title_idx = _queue(sec['title']) if (sec.get('custom_title') or not (sec.get('title') or '').strip()) else None

        if key in ('objective', 'summary'):
            paras = _merge_paragraph_lines(sec['entries'])
            para_idxs = [_queue(p) for p in paras]
            structured.append({'key': key, 'title': sec['title'], 'title_idx': title_idx,
                               'kind': 'paragraph', 'para_idxs': para_idxs})
        elif key == 'experience':
            jobs = _parse_experience_entries(sec['entries'])
            job_specs = []
            for j in jobs:
                job_specs.append({
                    'role_idx': _queue(j['role']) if j['role'] else None,
                    'company_idx': _queue(j['company']) if j['company'] else None,
                    'date_idxs': [_queue(dt) for dt in j['dates']],
                    'duty_specs': [(_queue(dt_txt), is_bul) for dt_txt, is_bul in j['duties']],
                })
            structured.append({'key': key, 'title': sec['title'], 'title_idx': title_idx,
                               'kind': 'experience', 'jobs': job_specs})
        elif key == 'education':
            edu_entries = _parse_education_entries(sec['entries'])
            edu_specs = []
            for ed in edu_entries:
                edu_specs.append({
                    'line_idxs': [_queue(ln) for ln in ed['lines']],
                    'year_idx': _queue(ed['year']) if ed['year'] else None,
                })
            structured.append({'key': key, 'title': sec['title'], 'title_idx': title_idx,
                               'kind': 'education', 'items': edu_specs})
        elif key in ('achievements', 'certifications', 'additional'):
            cards = _parse_award_cards(sec['entries'])
            card_specs = []
            for c in cards:
                card_specs.append({
                    'title_idxs': [_queue(t_ln) for t_ln in c['titles']],
                    'meta_idxs': [_queue(m_ln) for m_ln in c['meta']],
                })
            structured.append({'key': key, 'title': sec['title'], 'title_idx': title_idx,
                               'kind': 'cards', 'cards': card_specs})
        else:
            item_idxs = [_queue((f"{t} {d}".strip() if d else t)) for t, _b, d in sec['entries'] if (t or d)]
            structured.append({'key': key, 'title': sec['title'], 'title_idx': title_idx,
                               'kind': 'list', 'item_idxs': item_idxs})

    translated = translate_lines_to_arabic(payload) if payload else []

    def _tr(idx):
        if idx is None or idx >= len(translated):
            return ''
        return _clean_render_text(str(translated[idx] or '')).strip()

    sidebar_sections = []
    main_sections = []

    # Preferred section ordering inside each column for a clean, familiar CV flow
    _SIDEBAR_ORDER = {
        'personal': 10, 'skills': 20, 'strengths': 25,
        'achievements': 30, 'certifications': 35, 'additional': 40,
        'languages': 50, 'hobbies': 60,
    }
    _MAIN_ORDER = {
        'objective': 10, 'summary': 15, 'experience': 20, 'education': 30,
        'certificate': 40, 'diploma': 45, 'marksheet': 50, 'passport': 55,
        'declaration': 60, 'general': 70, 'custom': 80,
    }

    for pos, st_sec in enumerate(structured):
        key = st_sec['key']
        title = _tr(st_sec['title_idx']) if st_sec['title_idx'] is not None else st_sec['title']
        title = _clean_render_text(title).strip() or _CV_SECTION_TITLES.get(key, 'معلومات عامة')
        kind = st_sec['kind']

        built = None
        if kind == 'paragraph':
            paras = [p for p in (_tr(i) for i in st_sec['para_idxs']) if p]
            if paras:
                built = {'key': key, 'title': title, 'kind': 'paragraph', 'paragraphs': paras}
        elif kind == 'experience':
            jobs = []
            for j in st_sec['jobs']:
                role = _tr(j['role_idx'])
                company = _tr(j['company_idx'])
                dates = [d for d in (_tr(i) for i in j['date_idxs']) if d]
                duties = []
                for di, is_bul in j['duty_specs']:
                    txt = _tr(di)
                    if txt and (not duties or duties[-1][0] != txt):
                        duties.append((txt, is_bul))
                if role or company or dates or duties:
                    jobs.append({'role': role, 'company': company, 'dates': dates, 'duties': duties})
            if jobs:
                built = {'key': key, 'title': title, 'kind': 'experience', 'jobs': jobs}
        elif kind == 'education':
            edu_items = []
            for ed in st_sec['items']:
                lines_ar = [ln for ln in (_tr(i) for i in ed['line_idxs']) if ln]
                year_ar = _tr(ed['year_idx'])
                if lines_ar or year_ar:
                    edu_items.append({'lines': lines_ar, 'year': year_ar})
            if edu_items:
                built = {'key': key, 'title': title, 'kind': 'education', 'items': edu_items}
        elif kind == 'cards':
            cards = []
            for c in st_sec['cards']:
                t_lines = [ln for ln in (_tr(i) for i in c['title_idxs']) if ln]
                m_lines = [ln for ln in (_tr(i) for i in c['meta_idxs']) if ln]
                if t_lines or m_lines:
                    cards.append({'titles': t_lines, 'meta': m_lines})
            if cards:
                built = {'key': key, 'title': title, 'kind': 'cards', 'cards': cards}
        else:
            items = []
            for i in st_sec['item_idxs']:
                txt = _tr(i)
                if txt and (not items or items[-1] != txt):
                    items.append(txt)
            if items:
                built = {'key': key, 'title': title, 'kind': 'list', 'items': items}

        if built is None:
            continue
        if key in _SIDEBAR_SECTION_KEYS:
            sidebar_sections.append((_SIDEBAR_ORDER.get(key, 90), pos, built))
        else:
            main_sections.append((_MAIN_ORDER.get(key, 90), pos, built))

    sidebar_sections.sort(key=lambda x: (x[0], x[1]))
    main_sections.sort(key=lambda x: (x[0], x[1]))

    # Keep candidate name strictly untranslated as extracted
    display_name = cand_name.strip() if cand_name else "APPLICANT"
    return {
        'name': display_name,
        'sidebar': [s[2] for s in sidebar_sections],
        'main': [s[2] for s in main_sections],
    }


def parse_cv_for_source_design(raw_lines):
    """Parse CV lines preserving the source document's own section order.

    This is a source-layout-aware variant of :func:`parse_cv_for_template`.
    Differences (default parser left untouched):
      - Sections are returned in the order they appear in the source, not
        reordered into sidebar/main columns.
      - Recognizes 'Educational Background' as an education section and
        'Tertiary'/'Secondary'/'Primary' as education sub-headings, so they
        render as headings instead of falling into ``general``/personal.
      - Header/address/contact lines below the name are kept as a header
        block (contact lines are still dropped for privacy).
    Returns: {'name': str, 'sections': [{'key','title','entries':[(text,bullet,date)]}]}
    """
    # Extended aliases local to this source-layout path (default parser untouched).
    _SRC_ALIASES = {
        'educational background': 'education',
        'education background': 'education',
        'academic background': 'education',
        'tertiary': 'edu_level',
        'secondary': 'edu_level',
        'primary': 'edu_level',
        'contact': 'contact', 'contacts': 'contact', 'contact info': 'contact',
        'contact information': 'contact', 'contact details': 'contact',
        'التواصل': 'contact', 'بيانات التواصل': 'contact', 'معلومات التواصل': 'contact',
        'الاتصال': 'contact', 'معلومات الاتصال': 'contact',
    }
    _SRC_TITLES = {
        'education': 'التعليم والمؤهلات',
        'edu_level': '',
        'contact': '__drop__',
    }

    # 1. Pre-clean raw lines (same cleaning as parse_cv_for_template).
    raw_entries = []
    for raw in (raw_lines or []):
        raw_s = str(raw or '').strip()
        if not raw_s:
            continue
        date_str = ''
        main_part = raw_s
        if '\t' in raw_s:
            parts = [p.strip() for p in raw_s.split('\t') if p.strip()]
            if len(parts) >= 2 and _is_date_span(parts[-1]):
                date_str = parts[-1]
                main_part = ' '.join(parts[:-1])
            elif len(parts) >= 2 and _is_date_span(parts[0]):
                date_str = parts[0]
                main_part = ' '.join(parts[1:])
        had_bullet = bool(_RAW_BULLET_START_RE.match(main_part))
        s = _clean_cv_line(main_part)
        if date_str:
            date_str = _clean_cv_line(date_str)
        if not s and not date_str:
            continue
        if s and _cv_line_is_junk(s) and not date_str:
            continue
        raw_entries.append((s, had_bullet, date_str))

    raw_entries = _merge_multiline_headings(raw_entries)

    # 2. Detect candidate name.
    cand_name = ''
    for text, had_bullet, date_str in raw_entries[:30]:
        if date_str or had_bullet:
            continue
        if _detect_cv_section(text) is not None:
            break
        if _is_plausible_name_line(text):
            cand_name = re.sub(r'^(?:full\s+)?name\s*[:\-]\s*', '', text.strip(), flags=re.IGNORECASE).strip()
            break
    if not cand_name:
        for text, had_bullet, date_str in raw_entries[:30]:
            if date_str or had_bullet:
                continue
            if re.match(r'^(?:full\s+)?name\s*[:\-]\s*\S', text, re.IGNORECASE):
                cand = re.sub(r'^(?:full\s+)?name\s*[:\-]\s*', '', text.strip(), flags=re.IGNORECASE).strip()
                if _is_plausible_name_line(cand):
                    cand_name = cand
                    break

    # 3. Walk entries in source order, building ordered sections.
    sections = []
    current = None  # current section dict

    def _ensure(key, title):
        nonlocal current
        if key == 'contact':
            current = None
            return None
        for sec in sections:
            if sec['key'] == key:
                current = sec
                if not sec.get('title') and title:
                    sec['title'] = title
                return sec
        sec = {'key': key, 'title': title or '', 'entries': []}
        sections.append(sec)
        current = sec
        return sec

    def _current():
        if current is None:
            return None
        return current

    for text, had_bullet, date_str in raw_entries:
        if cand_name and not date_str and _same_cv_text(text, cand_name):
            continue
        if not date_str:
            norm = _normalize_cv_heading(text)
            key = None
            if norm:
                key = _SRC_ALIASES.get(norm)
                if key is None:
                    det = _detect_cv_section(text)
                    if det is not None and det[0] != '__skip__':
                        key = det[0]
            if key == '__skip__':
                current = None
                continue
            if key is not None:
                title = text if key in ('edu_level', 'custom') else (_SRC_TITLES.get(key, ''))
                _ensure(key, title)
                continue
        sec = _current()
        if sec is None:
            continue  # inside dropped CONTACT section
        sec['entries'].append((text, had_bullet, date_str))

    # Translate titles + entry text to Arabic (batch, like parse_cv_for_template).
    # The candidate name stays strictly untranslated.
    payload = []
    refs = []
    for si, sec in enumerate(sections):
        t = sec.get('title') or ''
        if t:
            refs.append((si, 'title'))
            payload.append(t)
        for ei, (text, _b, _d) in enumerate(sec['entries']):
            refs.append((si, 'entry', ei))
            payload.append(text)
    translated = translate_lines_to_arabic(payload) if payload else []
    for ref, tr in zip(refs, translated):
        tr = _clean_render_text(str(tr or '')).strip()
        si = ref[0]
        if ref[1] == 'title':
            sections[si]['title'] = tr
        else:
            ei = ref[2]
            text, _b, _d = sections[si]['entries'][ei]
            sections[si]['entries'][ei] = (tr, _b, _d)

    return {'name': cand_name.strip() if cand_name else 'APPLICANT', 'sections': sections}


def parse_and_structure_cv(raw_lines):
    """Backward-compatible wrapper returning (display_name, display_title, badge_str, doc_sections)."""
    parsed = parse_cv_for_template(raw_lines)
    doc_sections = []
    for sec in parsed['main'] + parsed['sidebar']:
        flat = []
        if sec['kind'] == 'paragraph':
            flat.extend(sec['paragraphs'])
        elif sec['kind'] == 'experience':
            for j in sec['jobs']:
                hdr = ' — '.join(x for x in (j['role'], j['company'], ' - '.join(j['dates'])) if x)
                if hdr:
                    flat.append(hdr)
                flat.extend(d[0] for d in j['duties'])
        elif sec['kind'] == 'education':
            for ed in sec['items']:
                flat.extend(ed['lines'])
                if ed['year']:
                    flat.append(ed['year'])
        elif sec['kind'] == 'cards':
            for c in sec['cards']:
                flat.extend(c['titles'])
                flat.extend(c['meta'])
        else:
            flat.extend(sec['items'])
        if flat:
            doc_sections.append((sec['title'], flat))
    return parsed['name'], '', '', doc_sections


def _extract_pdf_page_lines_visual_order(page):
    """Extract text lines from a PDF page in true visual reading order.

    Handles two-column CV layouts (sidebar + main column, as in Canva/Word
    templates) where raw PDF content-stream order scrambles headings and body
    text, pairs same-row right-aligned dates with their job title using a tab
    separator, and separates 2-column sub-blocks (e.g. side-by-side Education).
    """
    try:
        td = page.get_text("dict")
    except Exception:
        return None

    page_w = float(page.rect.width or 595.0)
    page_h = float(page.rect.height or 842.0)

    items = []  # dicts: x0, y0, x1, y1, text, max_size
    for block in td.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            spans = [sp for sp in line.get("spans", []) if str(sp.get("text", "")).strip()]
            if not spans:
                continue
            txt = "".join(str(sp.get("text", "")) for sp in spans)
            txt = re.sub(r"\s+", " ", txt).strip()
            if not txt:
                continue
            bbox = line.get("bbox")
            if not bbox or len(bbox) < 4:
                continue
            max_sz = max(float(sp.get("size", 10.0) or 10.0) for sp in spans)
            items.append({
                'x0': float(bbox[0]), 'y0': float(bbox[1]),
                'x1': float(bbox[2]), 'y1': float(bbox[3]),
                'text': txt, 'size': max_sz,
            })

    if not items:
        return []

    def _emit_column_lines(col_items, col_w):
        """Sort a single column's fragments top-to-bottom, handling dates and 2-col sub-blocks."""
        if not col_items:
            return []
        ordered = sorted(col_items, key=lambda it: (it['y0'], it['x0']))
        # Group into visual rows
        rows = []
        for it in ordered:
            h = max(6.0, it['y1'] - it['y0'])
            tol = max(4.5, h * 0.45)
            if rows and abs(it['y0'] - rows[-1]['y0']) <= tol:
                rows[-1]['items'].append(it)
            else:
                rows.append({'y0': it['y0'], 'items': [it]})
        for r in rows:
            r['items'].sort(key=lambda it: it['x0'])

        # Merge horizontally adjacent fragments on the same row into logical segments
        seg_rows = []
        for r in rows:
            segs = []
            for it in r['items']:
                if segs and (it['x0'] - segs[-1]['x1']) < max(16.0, col_w * 0.045):
                    segs[-1]['text'] = (segs[-1]['text'] + ' ' + it['text']).strip()
                    segs[-1]['x1'] = max(segs[-1]['x1'], it['x1'])
                    segs[-1]['y1'] = max(segs[-1]['y1'], it['y1'])
                else:
                    segs.append(dict(it))
            seg_rows.append(segs)

        out = []
        i = 0
        n = len(seg_rows)
        while i < n:
            segs = seg_rows[i]
            if len(segs) == 1:
                out.append(segs[0]['text'])
                i += 1
                continue

            # Check for a 2-sub-column block (e.g. Junior High School | Senior High School)
            # where >= 2 consecutive rows each have 2 segments aligned on left & right x0
            # and the right segments are NOT all job-experience dates.
            if len(segs) == 2 and not _is_date_span(segs[1]['text']) and (segs[1]['x0'] - segs[0]['x1']) >= max(18.0, col_w * 0.06):
                j = i + 1
                left_x0 = segs[0]['x0']
                right_x0 = segs[1]['x0']
                while j < n and len(seg_rows[j]) == 2:
                    s0, s1 = seg_rows[j]
                    if (
                        abs(s0['x0'] - left_x0) <= max(28.0, col_w * 0.12)
                        and abs(s1['x0'] - right_x0) <= max(28.0, col_w * 0.12)
                        and (s1['x0'] - s0['x1']) >= max(12.0, col_w * 0.04)
                    ):
                        j += 1
                    else:
                        break
                if j - i >= 2:
                    for k in range(i, j):
                        out.append(seg_rows[k][0]['text'])
                    for k in range(i, j):
                        out.append(seg_rows[k][1]['text'])
                    i = j
                    continue

            # Check if a segment on the row is a right-aligned (or left-aligned) date
            if len(segs) == 2:
                left_t, right_t = segs[0]['text'], segs[1]['text']
                if _is_date_span(right_t) and not _is_date_span(left_t):
                    out.append(f"{left_t}\t{right_t}")
                    i += 1
                    continue
                if _is_date_span(left_t) and not _is_date_span(right_t):
                    out.append(f"{right_t}\t{left_t}")
                    i += 1
                    continue

            # Fallback: join segments on the row
            out.append(" ".join(sg['text'] for sg in segs))
            i += 1
        return out

    # Detect a clean two-column vertical gutter across the page body
    body_items = [it for it in items if page_h * 0.14 <= it['y0'] <= page_h * 0.94]
    best_split = None  # (gap_width, split_x)
    if len(body_items) >= 10:
        for pct in range(22, 79):
            sx = page_w * (pct / 100.0)
            left = [it for it in body_items if it['x1'] <= sx + 4.0]
            right = [it for it in body_items if it['x0'] >= sx - 4.0]
            crossing = [it for it in body_items if it['x0'] < sx - 4.0 and it['x1'] > sx + 4.0]
            if len(crossing) > max(1, int(0.03 * len(body_items))):
                continue
            if len(left) < 4 or len(right) < 4:
                continue
            left_span = max(it['y1'] for it in left) - min(it['y0'] for it in left)
            right_span = max(it['y1'] for it in right) - min(it['y0'] for it in right)
            if left_span < page_h * 0.22 or right_span < page_h * 0.22:
                continue
            gap = min(it['x0'] for it in right) - max(it['x1'] for it in left)
            if gap >= 6.0 and (best_split is None or gap > best_split[0]):
                best_split = (gap, sx)

    if best_split is None:
        return _emit_column_lines(items, page_w)

    split_x = best_split[1]
    top_crossing = [it for it in items if it['x0'] < split_x - 4.0 and it['x1'] > split_x + 4.0 and it['y0'] < page_h * 0.20]
    bottom_crossing = [it for it in items if it['x0'] < split_x - 4.0 and it['x1'] > split_x + 4.0 and it['y0'] >= page_h * 0.20]
    left_all = [it for it in items if it['x1'] <= split_x + 4.0]
    right_all = [it for it in items if it['x0'] >= split_x - 4.0]

    left_w = max(1.0, split_x)
    right_w = max(1.0, page_w - split_x)
    # Emit top full-width header first, then the wider (main) column so the
    # candidate name at the top of the main column is always seen first, then
    # the narrower sidebar column.
    result = []
    if top_crossing:
        result.extend(_emit_column_lines(top_crossing, page_w))
    if right_w >= left_w:
        result.extend(_emit_column_lines(right_all, right_w))
        result.extend(_emit_column_lines(left_all, left_w))
    else:
        result.extend(_emit_column_lines(left_all, left_w))
        result.extend(_emit_column_lines(right_all, right_w))
    if bottom_crossing:
        result.extend(_emit_column_lines(bottom_crossing, page_w))
    return result


def extract_cv_text_lines(cv_bytes, is_pdf=False):
    """
    Extract raw text lines from a CV (PDF or Image) — ALL pages/frames.

    PDF: every page is processed in order. Pages with a text layer use
    column-aware visual reading order. Scanned/image pages are OCR'd from
    their embedded raster image(s) at native resolution first, falling back
    to a 200-DPI page render. Image files: every frame is OCR'd.
    """
    lines = []

    def _extend_from_text(text):
        if text:
            for raw in str(text).splitlines():
                s = raw.strip()
                if s:
                    lines.append(s)

    def _ocr_image_bytes(img_bytes, filename="cv.jpg"):
        try:
            res = extract_text_and_boxes_from_image(img_bytes, filename)
            _extend_from_text(res.get("text", ""))
        except Exception as e:
            print(f"Error OCR-ing CV page: {e}")

    def _ocr_pdf_page(doc, page, page_idx):
        before = len(lines)
        try:
            page_text = page.get_text() or ""
        except Exception:
            page_text = ""
        page_lines = [s.strip() for s in page_text.splitlines() if s.strip()]
        if len(page_text.strip()) >= 25:
            # Real text layer on this page — use visual reading order (column-aware).
            visual_lines = _extract_pdf_page_lines_visual_order(page)
            if visual_lines:
                lines.extend(visual_lines)
            else:
                lines.extend(page_lines)
            return

        # Scanned/image page with no text layer → OCR embedded image(s) directly.
        try:
            page_rect = page.rect
            page_area = float(page_rect.width * page_rect.height) or 1.0
        except Exception:
            page_area = 1.0

        candidates = []
        try:
            img_infos = page.get_images(full=True)
        except Exception:
            img_infos = []
        for info in img_infos:
            try:
                xref = info[0]
                w = int(info[2])
                h = int(info[3])
            except Exception:
                continue
            if w < 150 or h < 150:
                continue
            try:
                rects = page.get_image_rects(xref)
                disp_area = max(
                    (max(0.0, r.width) * max(0.0, r.height) for r in rects),
                    default=0.0,
                )
            except Exception:
                disp_area = 0.0
            if disp_area and disp_area < page_area * 0.06:
                # tiny logo/icon, not a scanned document
                continue
            candidates.append((w * h, xref))
        candidates.sort(reverse=True)

        for _area, xref in candidates[:3]:
            try:
                img_obj = doc.extract_image(xref)
                raw_img = img_obj.get("image") if img_obj else None
            except Exception:
                raw_img = None
            if raw_img:
                _ocr_image_bytes(raw_img, f"cv_page_{page_idx + 1}.png")

        if len(lines) > before:
            # De-duplicate lines produced by overlapping embedded images on the page
            seen = set()
            uniq = []
            for s in lines[before:]:
                if s not in seen:
                    seen.add(s)
                    uniq.append(s)
            lines[before:] = uniq
            return

        # Fallback: render the page at higher DPI and OCR it.
        try:
            mat = fitz.Matrix(200 / 72, 200 / 72)
            pix = page.get_pixmap(matrix=mat, alpha=False)
            pimg = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            buf = io.BytesIO()
            pimg.save(buf, format="PNG")
            _ocr_image_bytes(buf.getvalue(), f"cv_page_{page_idx + 1}.png")
        except Exception as e:
            print(f"Error rendering scanned CV page {page_idx + 1}: {e}")

        if len(lines) == before and page_lines:
            lines.extend(page_lines)

    if is_pdf and FITZ_AVAILABLE:
        doc = None
        try:
            doc = fitz.open(stream=cv_bytes, filetype="pdf")
            for page_idx, page in enumerate(doc):
                _ocr_pdf_page(doc, page, page_idx)
        except Exception as e:
            print(f"Error extracting PDF text: {e}")
        finally:
            if doc is not None:
                doc.close()
        return lines

    if is_pdf:
        # fitz unavailable — fall back to pdfplumber over ALL pages.
        try:
            with pdfplumber.open(io.BytesIO(cv_bytes)) as pdf:
                for page in pdf.pages:
                    _extend_from_text(page.extract_text() or "")
        except Exception as e:
            print(f"Error extracting PDF text (pdfplumber): {e}")
        return lines

    # ── Image file: OCR every frame/page ─────────────────────────────────────
    try:
        frames = _image_all_frames(cv_bytes)
    except Exception:
        frames = []
    if len(frames) > 1:
        for idx, frame in enumerate(frames):
            buf = io.BytesIO()
            frame.convert("RGB").save(buf, format="PNG")
            _ocr_image_bytes(buf.getvalue(), f"cv_frame_{idx + 1}.png")
    else:
        _ocr_image_bytes(cv_bytes, "cv.jpg")

    return lines


# ── Source-CV design model & analysis ───────────────────────────────────────
# Lets the Arabic extraction be rendered on the letterhead using the source
# CV's own visual design/layout (accent bands, decorative strip, framed photo,
# text alignment, column structure) instead of the fixed cream-sidebar template.
from dataclasses import dataclass, field


@dataclass
class SourceCvDesign:
    """Primitives describing the source CV's own visual design/layout.

    Extracted from the source CV pixels (image) or first-page geometry (PDF),
    so the Arabic extraction can be rendered on the letterhead using the
    source CV's design instead of the fixed two-column cream-sidebar template.
    """
    layout: str = 'single_column'          # 'single_column' | 'two_column'
    sidebar_side: str | None = None        # 'left' | 'right' | None
    sidebar_color: tuple[int, int, int] | None = None
    text_align: str = 'left'               # 'left' | 'right' | 'center'
    body_left_x: int | None = None         # body text left edge in source px
    body_right_x: int | None = None        # body text right edge in source px
    src_w: int = 0                         # source page width in px
    src_h: int = 0                         # source page height in px
    top_band: dict | None = None           # {'color':(r,g,b),'y0','y1','x0','x1'}
    tapered_strip: dict | None = None      # {'y0','y1','lefts':[..],'rights':[..]}
    photo_box: tuple[int, int, int, int] | None = None   # (x0,y0,x1,y1)
    photo_frame: tuple[int, int, int, int] | None = None # rect around photo
    name_box: tuple[int, int, int, int] | None = None    # candidate name region
    paper_base: bool = True                # source is on white/paper background
    has_design: bool = False               # True when a distinct non-plain design exists


def _is_chromatic(rgb, tol=22):
    r, g, b = rgb
    return max(r, g, b) - min(r, g, b) > tol


def _is_near_white(rgb, thr=30):
    r, g, b = rgb
    return abs(r - 255) <= thr and abs(g - 255) <= thr and abs(b - 255) <= thr


def _analyze_source_design_from_image(pil_img: Image.Image) -> SourceCvDesign:
    """Analyze a rendered source CV page image and return its design primitives."""
    arr = np.array(pil_img.convert("RGB")).astype(np.int16)
    h, w = arr.shape[:2]
    design = SourceCvDesign(src_w=w, src_h=h)

    # ── Top full-width accent band ──────────────────────────────────────
    top_band = None
    y = 0
    band_limit = min(h, 45)
    while y < band_limit:
        row = arr[y]
        nonwhite = np.array([not _is_near_white(c) for c in row])
        chroma = np.array([_is_chromatic(c) for c in row])
        if nonwhite.mean() > 0.55 and chroma.mean() > 0.55:
            start = y
            while y < min(h, band_limit + 15) and np.array([not _is_near_white(c) for c in arr[y]]).mean() > 0.35:
                y += 1
            xs = np.where(nonwhite)[0]
            if len(xs):
                top_band = {
                    'color': tuple(int(v) for v in np.median(row[xs], axis=0)),
                    'y0': start, 'y1': y - 1, 'x0': int(xs.min()), 'x1': int(xs.max()),
                }
                design.top_band = top_band
                break
        y += 1

    # ── Tapered decorative strip right below the band ───────────────────
    if top_band is not None:
        strip_start = top_band['y1'] + 1
        lefts, rights = [], []
        for yy in range(strip_start, min(h, strip_start + 35)):
            row = arr[yy]
            chroma = np.array([_is_chromatic(c) for c in row])
            nw = chroma & np.array([not _is_near_white(c) for c in row])
            if nw.mean() > 0.04:
                xs = np.where(nw)[0]
                lefts.append(int(xs.min())); rights.append(int(xs.max()))
        if len(lefts) >= 2:
            design.tapered_strip = {
                'y0': strip_start, 'y1': strip_start + len(lefts) - 1,
                'left': min(lefts), 'right': max(rights),
                'lefts': lefts, 'rights': rights,
            }

    # ── Face / photo box ────────────────────────────────────────────────
    try:
        face_info = _detect_face_skin_box(pil_img)
        if face_info:
            box = _photo_box_around_face(pil_img, face_info)
            if box:
                design.photo_box = (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
    except Exception:
        pass

    # rectangular frame around the photo (thin gray L/rect offset from photo)
    if design.photo_box:
        px0, py0, px1, py1 = design.photo_box
        design.photo_frame = (max(0, px0 - 6), max(0, py0 - 6), min(w - 1, px1 + 6), min(h - 1, py1 + 6))

    # ── Body text extent below header/photo ─────────────────────────────
    text_top = design.photo_box[3] if design.photo_box else int(h * 0.30)
    lum = arr.mean(axis=2)
    dark = lum < 150
    if design.photo_box:
        px0, py0, px1, py1 = design.photo_box
        dark[py0:py1 + 1, px0:px1 + 1] = False
    dark[:max(300, int(text_top))] = False
    body_region = dark[int(h * 0.28):, :]
    cols = np.where(body_region.any(axis=0))[0]
    if len(cols):
        design.body_left_x = int(cols.min())
        design.body_right_x = int(cols.max())
        if design.body_left_x < w * 0.22:
            design.text_align = 'left'
        elif design.body_left_x > w * 0.55:
            design.text_align = 'right'

    # ── Two-column gutter detection ─────────────────────────────────────
    body_dark = dark[int(h * 0.30):int(h * 0.90), :]
    col_sums = body_dark.sum(axis=0)
    best_gap = None
    for x in range(int(w * 0.25), int(w * 0.75)):
        if col_sums[x] == 0 and col_sums[max(0, x - 3):x + 4].sum() == 0:
            left_n = int(col_sums[:x].sum()); right_n = int(col_sums[x + 1:].sum())
            if left_n > 50 and right_n > 50:
                if best_gap is None or (left_n + right_n) > best_gap[0]:
                    best_gap = (left_n + right_n, x)
    if best_gap is not None:
        design.layout = 'two_column'
        design.sidebar_side = 'left' if best_gap[1] < w * 0.5 else 'right'

    design.has_design = (
        design.top_band is not None
        or design.tapered_strip is not None
        or design.photo_box is not None
        or design.layout == 'two_column'
    )
    return design


def _analyze_source_design(cv_bytes, is_pdf=False):
    """Return a SourceCvDesign for the CV's first page (image or PDF)."""
    try:
        if is_pdf and FITZ_AVAILABLE:
            pil_img = _pdf_page_to_image(cv_bytes, dpi=150, page_index=0)
        else:
            frames = _image_all_frames(cv_bytes)
            pil_img = frames[0].convert("RGB") if frames else Image.open(io.BytesIO(cv_bytes)).convert("RGB")
        return _analyze_source_design_from_image(pil_img)
    except Exception as e:
        print(f"Error analyzing source CV design: {e}")
        return SourceCvDesign()


# ── Reference Two-Column Arabic CV Template Palette ─────────────────────────
_CV_COLOR_SIDEBAR_BG = (243, 244, 224)  # Soft cream / pale olive-beige (#F3F4E0)
_CV_COLOR_PHOTO_RING = (232, 233, 228)  # Soft light warm-gray photo ring (#E8E9E4)
_CV_COLOR_NAME       = (82, 92, 102)    # Cool dark slate gray (#525C66)
_CV_COLOR_BAR_BG     = (74, 74, 74)     # Solid dark charcoal section bar (#4A4A4A)
_CV_COLOR_BAR_TEXT   = (255, 255, 255)  # Crisp white section title (#FFFFFF)
_CV_COLOR_SUBHEAD    = (55, 55, 55)     # Bold sub-headings (#373737)
_CV_COLOR_BODY       = (70, 70, 70)     # Body text (#464646)
_CV_COLOR_MUTED      = (102, 102, 102)  # Dates, company names, cert meta (#666666)


def _draw_rtl_line(draw: ImageDraw.ImageDraw, right_x: int, y: int, text: str, font, fill, max_w: int = None):
    """Draw a single right-aligned Arabic/bilingual line anchored at *right_x*."""
    prep = prepare_arabic_text(text)
    if not prep:
        return
    bx0, by0, bx1, by1 = draw.textbbox((0, 0), prep, font=font)
    tw = bx1 - bx0
    if max_w is not None:
        tw = min(tw, max_w)
    draw.text((int(round(right_x - tw - bx0)), int(round(y))), prep, fill=fill, font=font)


def _draw_ltr_line(draw: ImageDraw.ImageDraw, left_x: int, y: int, text: str, font, fill):
    """Draw a single left-aligned Arabic/bilingual line anchored at *left_x* (used for opposite-side dates)."""
    prep = prepare_arabic_text(text)
    if not prep:
        return
    bx0, by0, bx1, by1 = draw.textbbox((0, 0), prep, font=font)
    draw.text((int(round(left_x - bx0)), int(round(y))), prep, fill=fill, font=font)


def _draw_circular_profile_photo(page_img: Image.Image, profile_img_bytes: bytes,
                                 cx: int, cy: int, ring_d: int, photo_d: int) -> bool:
    """Draw a crisp antialiased circular profile photo inside a light-gray ring."""
    if not profile_img_bytes or ring_d < 24 or photo_d < 16:
        return False
    try:
        pimg = Image.open(io.BytesIO(profile_img_bytes))
        try:
            pimg = ImageOps.exif_transpose(pimg)
        except Exception:
            pass
        pimg = pimg.convert("RGB")
        sw, sh = pimg.size
        if sw <= 0 or sh <= 0:
            return False

        # Smart square crop: keep head centered and never clip top of head
        if sh > sw:
            side = sw
            top = int(round((sh - side) * 0.18))
            pimg = pimg.crop((0, top, sw, top + side))
        elif sw > sh:
            side = sh
            left = (sw - side) // 2
            pimg = pimg.crop((left, 0, left + side, sh))

        pimg = pimg.resize((photo_d, photo_d), Image.LANCZOS)

        # 4x supersampled outer ring for smooth antialiased edge
        ss = 4
        ring_layer = Image.new("RGBA", (ring_d * ss, ring_d * ss), (0, 0, 0, 0))
        r_draw = ImageDraw.Draw(ring_layer)
        r_draw.ellipse([(0, 0), (ring_d * ss - 1, ring_d * ss - 1)], fill=_CV_COLOR_PHOTO_RING + (255,))
        ring_layer = ring_layer.resize((ring_d, ring_d), Image.LANCZOS)
        page_img.paste(ring_layer, (cx - ring_d // 2, cy - ring_d // 2), ring_layer)

        # 4x supersampled circular mask for the portrait
        mask_hi = Image.new("L", (photo_d * ss, photo_d * ss), 0)
        m_draw = ImageDraw.Draw(mask_hi)
        m_draw.ellipse([(0, 0), (photo_d * ss - 1, photo_d * ss - 1)], fill=255)
        mask = mask_hi.resize((photo_d, photo_d), Image.LANCZOS)
        page_img.paste(pimg, (cx - photo_d // 2, cy - photo_d // 2), mask)
        return True
    except Exception as e:
        print(f"Error drawing circular profile photo: {e}")
        return False


def _measure_section_bar(title: str, font, bar_w: int, pad_x: int, pad_y: int, draw: ImageDraw.ImageDraw):
    """Wrap a section bar title and return (lines, bar_height, line_step)."""
    avail_w = max(40, bar_w - 2 * pad_x)
    t_lines = wrap_arabic_text(title, font, avail_w, draw) or [title]
    sample_bbox = draw.textbbox((0, 0), prepare_arabic_text(t_lines[0]), font=font)
    line_h = max(14, sample_bbox[3] - sample_bbox[1])
    line_gap = max(4, int(round(line_h * 0.35)))
    total_text_h = len(t_lines) * line_h + max(0, len(t_lines) - 1) * line_gap
    bar_h = total_text_h + 2 * pad_y
    return t_lines, bar_h, line_h, line_gap


def _draw_section_bar(draw: ImageDraw.ImageDraw, x0: int, x1: int, y: int,
                      t_lines: list, bar_h: int, line_h: int, line_gap: int,
                      font, align: str = 'right', pad_x: int = 16):
    """Draw a dark charcoal header bar with vertically-centered crisp white Arabic text."""
    draw.rectangle([(x0, y), (x1, y + bar_h)], fill=_CV_COLOR_BAR_BG)
    total_text_h = len(t_lines) * line_h + max(0, len(t_lines) - 1) * line_gap
    cur_y = y + (bar_h - total_text_h) / 2.0
    cx = (x0 + x1) / 2.0
    for ln in t_lines:
        prep = prepare_arabic_text(ln)
        bx0, by0, bx1, by1 = draw.textbbox((0, 0), prep, font=font)
        tw = bx1 - bx0
        th = by1 - by0
        if align == 'center':
            tx = cx - tw / 2.0 - bx0
        else:
            tx = (x1 - pad_x) - tw - bx0
        ty = cur_y + (line_h - th) / 2.0 - by0
        draw.text((int(round(tx)), int(round(ty))), prep, fill=_CV_COLOR_BAR_TEXT, font=font)
        cur_y += line_h + line_gap


def _build_column_blocks(sections, col_left: int, col_right: int, fonts: dict,
                         sf: float, measure_draw: ImageDraw.ImageDraw, is_sidebar: bool):
    """Convert structured Arabic sections into atomic, pre-measured drawable blocks.

    Each returned item is ``(height_px, draw_fn)`` where ``draw_fn(draw, y)``
    renders that block at vertical offset ``y``. Section bars are bundled with
    their first content block so no header is ever stranded at the bottom of a page.
    """
    col_w = max(80, col_right - col_left)
    bar_font = fonts['bar_side'] if is_sidebar else fonts['bar']
    sub_font = fonts['side_bold'] if is_sidebar else fonts['subhead']
    body_font = fonts['side_body'] if is_sidebar else fonts['body']
    small_font = fonts['small']

    bar_inset = int(round(14 * sf)) if is_sidebar else 0
    text_pad_x = int(round(15 * sf)) if is_sidebar else int(round(4 * sf))
    bar_x0 = col_left + bar_inset
    bar_x1 = col_right - bar_inset
    text_left = col_left + text_pad_x
    text_right = col_right - text_pad_x
    text_w = max(60, text_right - text_left)

    bar_pad_x = int(round(12 * sf)) if is_sidebar else int(round(16 * sf))
    bar_pad_y = int(round(9 * sf))
    lh_body = max(16, int(round((24 if is_sidebar else 26) * sf)))
    lh_sub = max(17, int(round((25 if is_sidebar else 27) * sf)))
    lh_small = max(15, int(round(22 * sf)))
    sec_gap = int(round(18 * sf))
    bar_after_gap = int(round(11 * sf))

    blocks = []  # [(height, draw_fn)]

    def _make_bar_block(title: str, top_gap: int):
        t_lines, bar_h, line_h, line_gap = _measure_section_bar(
            title, bar_font, bar_x1 - bar_x0, bar_pad_x, bar_pad_y, measure_draw
        )
        total_h = top_gap + bar_h + bar_after_gap
        align_mode = 'center' if is_sidebar else 'right'

        def _draw(d, y):
            _draw_section_bar(
                d, bar_x0, bar_x1, y + top_gap,
                t_lines, bar_h, line_h, line_gap,
                bar_font, align=align_mode, pad_x=bar_pad_x,
            )
        return total_h, _draw

    def _merge_blocks(b1, b2):
        h1, f1 = b1
        h2, f2 = b2

        def _draw(d, y):
            f1(d, y)
            f2(d, y + h1)
        return h1 + h2, _draw

    for sec_idx, sec in enumerate(sections):
        top_gap = 0 if sec_idx == 0 else sec_gap
        bar_blk = _make_bar_block(sec['title'], top_gap)
        sec_items = []  # [(h, draw_fn)]

        kind = sec['kind']
        if kind == 'paragraph':
            para_gap = int(round(6 * sf))
            for p_idx, p in enumerate(sec['paragraphs']):
                wlines = wrap_arabic_text(p, body_font, text_w, measure_draw)
                if not wlines:
                    continue
                h = len(wlines) * lh_body + (para_gap if p_idx < len(sec['paragraphs']) - 1 else 0)

                def _draw_para(d, y, _wl=wlines):
                    cy = y
                    for wl in _wl:
                        _draw_rtl_line(d, text_right, cy, wl, body_font, _CV_COLOR_BODY, text_w)
                        cy += lh_body
                sec_items.append((h, _draw_para))

        elif kind == 'experience':
            job_gap = int(round(12 * sf))
            duty_gap = int(round(2 * sf))
            for j_idx, job in enumerate(sec['jobs']):
                role = job.get('role', '')
                company = job.get('company', '')
                dates = job.get('dates', []) or []
                duties = job.get('duties', []) or []

                # Measure header block (role + company on right, dates aligned on left)
                date_col_w = 0
                if dates:
                    for dt_s in dates:
                        bb = measure_draw.textbbox((0, 0), prepare_arabic_text(dt_s), font=small_font)
                        date_col_w = max(date_col_w, bb[2] - bb[0])
                    date_col_w = min(date_col_w + int(round(18 * sf)), int(text_w * 0.42))

                role_w = max(80, text_w - date_col_w)
                role_lines = wrap_arabic_text(role, sub_font, role_w, measure_draw) if role else []
                comp_lines = wrap_arabic_text(company, body_font, role_w, measure_draw) if company else []

                right_h = len(role_lines) * lh_sub + len(comp_lines) * lh_body
                left_h = len(dates) * lh_small
                hdr_h = max(right_h, left_h)
                if hdr_h > 0:
                    hdr_h += int(round(4 * sf))

                def _draw_job_hdr(d, y, _rl=role_lines, _cl=comp_lines, _dts=dates, _rw=role_w):
                    cy_r = y
                    for rl in _rl:
                        _draw_rtl_line(d, text_right, cy_r, rl, sub_font, _CV_COLOR_SUBHEAD, _rw)
                        cy_r += lh_sub
                    for cl in _cl:
                        _draw_rtl_line(d, text_right, cy_r, cl, body_font, _CV_COLOR_MUTED, _rw)
                        cy_r += lh_body
                    cy_l = y + int(round(2 * sf))
                    for dt_s in _dts:
                        _draw_ltr_line(d, text_left, cy_l, dt_s, small_font, _CV_COLOR_MUTED)
                        cy_l += lh_small

                duty_blocks = []
                for d_idx, (d_txt, is_bul) in enumerate(duties):
                    if is_bul:
                        disp = re.sub(r'^[•\-\*–—]\s*', '', d_txt).strip()
                        disp = '• ' + disp if disp else ''
                    else:
                        disp = d_txt
                    wlines = wrap_arabic_text(disp, body_font, text_w, measure_draw)
                    if not wlines:
                        continue
                    extra = job_gap if (d_idx == len(duties) - 1 and j_idx < len(sec['jobs']) - 1) else duty_gap
                    dh = len(wlines) * lh_body + extra

                    def _draw_duty(d, y, _wl=wlines):
                        cy = y
                        for wl in _wl:
                            _draw_rtl_line(d, text_right, cy, wl, body_font, _CV_COLOR_BODY, text_w)
                            cy += lh_body
                    duty_blocks.append((dh, _draw_duty))

                if hdr_h > 0 and duty_blocks:
                    # Keep job header attached to its first duty so header never orphans
                    sec_items.append(_merge_blocks((hdr_h, _draw_job_hdr), duty_blocks[0]))
                    sec_items.extend(duty_blocks[1:])
                elif hdr_h > 0:
                    extra = job_gap if j_idx < len(sec['jobs']) - 1 else 0
                    sec_items.append((hdr_h + extra, _draw_job_hdr))
                else:
                    sec_items.extend(duty_blocks)

        elif kind == 'education':
            edu_items = sec['items']
            row_gap = int(round(12 * sf))
            if len(edu_items) >= 2 and not is_sidebar:
                # 2-column grid matching the reference image (RTL: first on right, second on left)
                half_gap = int(round(24 * sf))
                half_w = max(80, (text_w - half_gap) // 2)
                for pair_i in range(0, len(edu_items), 2):
                    pair = edu_items[pair_i:pair_i + 2]
                    measured_pair = []
                    max_col_h = 0
                    for ed in pair:
                        ed_lines = []
                        for li, ln in enumerate(ed.get('lines', [])):
                            f = sub_font
                            lh = lh_sub
                            col = _CV_COLOR_SUBHEAD
                            wl = wrap_arabic_text(ln, f, half_w, measure_draw)
                            ed_lines.append((wl, f, lh, col))
                        yr = ed.get('year', '')
                        if yr:
                            wl = wrap_arabic_text(yr, body_font, half_w, measure_draw)
                            ed_lines.append((wl, body_font, lh_body, _CV_COLOR_MUTED))
                        ch = sum(len(wl) * lh for wl, _f, lh, _c in ed_lines) + max(0, len(ed_lines) - 1) * int(round(3 * sf))
                        max_col_h = max(max_col_h, ch)
                        measured_pair.append(ed_lines)
                    extra = row_gap if (pair_i + 2 < len(edu_items)) else 0

                    def _draw_edu_pair(d, y, _mp=measured_pair, _hw=half_w, _hg=half_gap):
                        col_rights = [text_right, text_right - _hw - _hg]
                        for ci, ed_lines in enumerate(_mp):
                            rx = col_rights[ci]
                            cy = y
                            for wl, f, lh, col in ed_lines:
                                for ln in wl:
                                    _draw_rtl_line(d, rx, cy, ln, f, col, _hw)
                                    cy += lh
                                cy += int(round(3 * sf))
                    sec_items.append((max_col_h + extra, _draw_edu_pair))
            else:
                for ei, ed in enumerate(edu_items):
                    ed_lines = []
                    for ln in ed.get('lines', []):
                        ed_lines.append((wrap_arabic_text(ln, sub_font, text_w, measure_draw), sub_font, lh_sub, _CV_COLOR_SUBHEAD))
                    if ed.get('year'):
                        ed_lines.append((wrap_arabic_text(ed['year'], body_font, text_w, measure_draw), body_font, lh_body, _CV_COLOR_MUTED))
                    ch = sum(len(wl) * lh for wl, _f, lh, _c in ed_lines) + (row_gap if ei < len(edu_items) - 1 else 0)

                    def _draw_edu_one(d, y, _el=ed_lines):
                        cy = y
                        for wl, f, lh, col in _el:
                            for ln in wl:
                                _draw_rtl_line(d, text_right, cy, ln, f, col, text_w)
                                cy += lh
                    sec_items.append((ch, _draw_edu_one))

        elif kind == 'cards':
            card_gap = int(round(13 * sf))
            for ci, card in enumerate(sec['cards']):
                rows_spec = []
                for t_ln in card.get('titles', []):
                    wl = wrap_arabic_text(t_ln, sub_font, text_w, measure_draw)
                    if wl:
                        rows_spec.append((wl, sub_font, lh_sub, _CV_COLOR_SUBHEAD))
                for m_ln in card.get('meta', []):
                    wl = wrap_arabic_text(m_ln, body_font, text_w, measure_draw)
                    if wl:
                        rows_spec.append((wl, body_font, lh_body, _CV_COLOR_MUTED))
                if not rows_spec:
                    continue
                ch = sum(len(wl) * lh for wl, _f, lh, _c in rows_spec) + (card_gap if ci < len(sec['cards']) - 1 else 0)

                def _draw_card(d, y, _rs=rows_spec):
                    cy = y
                    for wl, f, lh, col in _rs:
                        for ln in wl:
                            _draw_rtl_line(d, text_right, cy, ln, f, col, text_w)
                            cy += lh
                sec_items.append((ch, _draw_card))

        else:
            item_gap = int(round(3 * sf))
            use_bullets = sec['key'] in ('skills', 'strengths', 'languages', 'hobbies', 'general', 'custom')
            for ii, it in enumerate(sec['items']):
                disp = ('• ' + it) if (use_bullets and not it.startswith(('•', '-', '*'))) else it
                wlines = wrap_arabic_text(disp, body_font, text_w, measure_draw)
                if not wlines:
                    continue
                h = len(wlines) * lh_body + (item_gap if ii < len(sec['items']) - 1 else 0)

                def _draw_item(d, y, _wl=wlines):
                    cy = y
                    for wl in _wl:
                        _draw_rtl_line(d, text_right, cy, wl, body_font, _CV_COLOR_BODY, text_w)
                        cy += lh_body
                sec_items.append((h, _draw_item))

        if sec_items:
            # Bind the section bar with its first item so a bar is never orphaned at page bottom
            blocks.append(_merge_blocks(bar_blk, sec_items[0]))
            blocks.extend(sec_items[1:])

    return blocks


def _draw_source_design_primitives(draw: ImageDraw.ImageDraw, design: SourceCvDesign,
                                   content_left: int, content_right: int, content_w: int,
                                   content_top: int, content_bottom: int,
                                   profile_img_bytes: bytes | None) -> int:
    """Draw the source CV's graphic design primitives onto the letterhead page.

    Maps source coordinates (0..src_w, 0..src_h) into the letterhead content
    area. Draws the accent band, tapered decorative strip and a frame around
    the profile photo (with the photo placed inside). Returns the y just below
    the drawn design zone so body text can start underneath it. Never paints
    the source's white paper rectangle.
    """
    src_w = design.src_w or 1
    src_h = design.src_h or 1
    sy = (content_bottom - content_top) / float(src_h)

    def sx(x):
        return content_left + int(round((x / float(src_w)) * content_w))

    zone_bottom = content_top

    # ── Top accent band (full width of content area) ────────────────────
    if design.top_band:
        tb = design.top_band
        y0 = content_top + int(round(tb['y0'] * sy))
        y1 = content_top + int(round(tb['y1'] * sy))
        draw.rectangle([(content_left, y0), (content_right, y1)], fill=tb['color'])
        zone_bottom = max(zone_bottom, y1 + int(round(6 * sy)))

    # ── Tapered decorative strip below the band ─────────────────────────
    if design.tapered_strip:
        ts = design.tapered_strip
        strip_color = (238, 218, 168)  # light gold/beige like the source strip
        for i in range(len(ts['lefts'])):
            yy = content_top + int(round((ts['y0'] + i) * sy))
            x0 = sx(ts['lefts'][i])
            x1 = sx(ts['rights'][i])
            if x1 > x0:
                draw.line([(x0, yy), (x1, yy)], fill=strip_color, width=1)
        zone_bottom = max(zone_bottom, content_top + int(round((ts['y1'] + 1) * sy)))

    # ── Photo frame + profile photo ─────────────────────────────────────
    photo_rect = None
    photo_img = None
    if design.photo_box and profile_img_bytes:
        px0, py0, px1, py1 = design.photo_box
        fx0 = sx(px0); fy0 = content_top + int(round(py0 * sy))
        fx1 = sx(px1); fy1 = content_top + int(round(py1 * sy))
        if fx1 > fx0 and fy1 > fy0:
            frame_col = (150, 150, 150)
            draw.rectangle([(fx0 - 2, fy0 - 2), (fx1 + 2, fy1 + 2)], outline=frame_col, width=1)
            try:
                pimg = Image.open(io.BytesIO(profile_img_bytes)).convert("RGB")
                pimg = pimg.resize((max(1, fx1 - fx0), max(1, fy1 - fy0)), Image.LANCZOS)
                draw.rectangle([(fx0, fy0), (fx1, fy1)], fill=(255, 255, 255))
                photo_rect = (fx0, fy0, fx1, fy1)
                photo_img = pimg
            except Exception:
                photo_rect = None
                photo_img = None
            zone_bottom = max(zone_bottom, fy1 + int(round(10 * sy)))

    # expose paste targets on the draw object for the caller
    draw.photo_rect = photo_rect
    draw.photo_img = photo_img
    return zone_bottom


def _render_source_design_on_background_pages(text_lines, bg_bytes, bg_ext, header_px, footer_px,
                                              profile_img_bytes=None, source_design=None,
                                              left_cm=1.0, right_cm=1.0):
    """
    Render the Arabic-extracted CV on the letterhead using the source CV's own
    visual design/layout instead of the fixed cream-sidebar template.

    - Draws source accent band / tapered strip / framed photo (photo pasted inside).
    - Keeps candidate name untranslated; drops the contact section.
    - Renders translated sections in source order (Arabic right-aligned/RTL).
    - Paginates over letterhead pages; keeps letterhead header/footer visible;
      never paints the source's white paper rectangle.
    Returns: (page_png_bytes_list, pdf_bytes_with_all_pages)
    """
    if bg_ext == 'pdf':
        bg_template = _pdf_page_to_image(bg_bytes, dpi=150)
    else:
        bg_template = Image.open(io.BytesIO(bg_bytes)).convert("RGB")
    bg_w, bg_h = bg_template.size

    line_y = _detect_horizontal_line_position(bg_template)
    cm_to_px = max(32.0, bg_w / 21.0)
    content_left = max(int(round(left_cm * cm_to_px)), int(round(bg_w * 0.03)))
    content_right = bg_w - max(int(round(right_cm * cm_to_px)), int(round(bg_w * 0.03)))
    content_w = max(240, content_right - content_left)
    base_sf = max(0.6, min(2.0, content_w / 1120.0))

    content_top = int(header_px)
    if line_y is not None and line_y < int(bg_h * 0.38):
        content_top = max(content_top, int(line_y) + int(round(12 * base_sf)))
    content_top = min(content_top, int(bg_h * 0.42))
    content_top = max(content_top, int(round(20 * base_sf)))
    content_bottom = bg_h - int(footer_px) - int(round(18 * base_sf))
    if content_bottom < content_top + int(round(300 * base_sf)):
        content_bottom = content_top + int(round(300 * base_sf))

    parsed = parse_cv_for_source_design(text_lines)
    cand_name = parsed['name']
    sections = parsed['sections']

    fonts = _get_cv_template_fonts(base_sf)
    heading_font = fonts['bar']
    body_font = fonts['body']
    name_font = fonts['name']

    pages = []
    page_idx = 0
    sec_idx = 0
    max_pages = 20

    while page_idx < max_pages and (page_idx == 0 or sec_idx < len(sections)):
        page_img = bg_template.copy()
        draw = ImageDraw.Draw(page_img)

        cur_y = content_top

        if page_idx == 0 and source_design and source_design.has_design:
            zone_bottom = _draw_source_design_primitives(
                draw, design=source_design,
                content_left=content_left, content_right=content_right,
                content_w=content_w, content_top=content_top,
                content_bottom=content_bottom, profile_img_bytes=profile_img_bytes,
            )
            photo_rect = getattr(draw, 'photo_rect', None)
            photo_img = getattr(draw, 'photo_img', None)
            if photo_rect and photo_img is not None:
                fx0, fy0, fx1, fy1 = photo_rect
                page_img.paste(photo_img, (fx0, fy0))
            cur_y = zone_bottom

        # Candidate name (UNTRANSLATED) just below the design zone, bold.
        if page_idx == 0 and cand_name:
            prep = prepare_arabic_text(cand_name)
            if prep:
                bb = draw.textbbox((0, 0), prep, font=name_font)
                tw = bb[2] - bb[0]
                th = bb[3] - bb[1]
                nx = content_right - tw
                ny = cur_y if cur_y > content_top else content_top + int(round(10 * base_sf))
                draw.text((int(nx), int(ny)), prep, fill=(30, 30, 30), font=name_font)
                cur_y = ny + th + int(round(14 * base_sf))

        # Render sections in source order.
        drawn_any = False
        lh = max(16, int(round(24 * base_sf)))
        gap = int(round(14 * base_sf))
        while sec_idx < len(sections):
            sec = sections[sec_idx]
            title = sec.get('title') or _CV_SECTION_TITLES.get(sec['key'], '')
            if title:
                tprep = prepare_arabic_text(title)
                if tprep:
                    tbb = draw.textbbox((0, 0), tprep, font=heading_font)
                    th = tbb[3] - tbb[1]
                    tx = content_right - (tbb[2] - tbb[0])
                    if cur_y + th > content_bottom:
                        break
                    draw.text((int(tx), int(cur_y)), tprep, fill=(40, 40, 40), font=heading_font)
                    cur_y += th + int(round(8 * base_sf))
            for text, _bul, _dt in sec['entries']:
                t = prepare_arabic_text(text)
                if not t:
                    continue
                wlines = wrap_arabic_text(t, body_font, content_w - int(round(10 * base_sf)), draw) or [t]
                for wl in wlines:
                    if cur_y + lh > content_bottom:
                        break
                    wbb = draw.textbbox((0, 0), wl, font=body_font)
                    tw = wbb[2] - wbb[0]
                    tx = content_right - tw
                    draw.text((int(tx), int(cur_y)), wl, fill=(55, 55, 55), font=body_font)
                    cur_y += lh
                if cur_y + lh > content_bottom:
                    break
            cur_y += gap
            sec_idx += 1
            drawn_any = True
            if cur_y > content_bottom:
                break

        pages.append(page_img)
        page_idx += 1
        if sec_idx >= len(sections):
            break
        if not drawn_any:
            break

    png_list, pdf_bytes = _pil_images_to_png_list_and_pdf(pages)
    return png_list, pdf_bytes


def _render_text_on_background_pages(text_lines, bg_bytes, bg_ext, header_px, footer_px, profile_img_bytes=None, left_cm=1.0, right_cm=1.0):
    """
    Render formatted Arabic CV on the company letterhead using the two-column
    RTL corporate template (pale olive-beige sidebar on the RIGHT with circular
    profile photo, untranslated bold candidate name on the LEFT main column,
    solid charcoal section bars with crisp white titles, and CONTACT hidden).

    Paginates cleanly over as many letterhead pages as needed.
    Returns: (page_png_bytes_list, pdf_bytes_with_all_pages)
    """
    if not BIDI_AVAILABLE:
        try:
            import streamlit as st
            st.warning("⚠️ " + ("مكتبات اتجاه النص العربي (arabic_reshaper, python-bidi) غير مثبتة على الخادم. سيظهر النص العربي من اليمين لليسار ولكن قد تبدو الحروف منفصلة." if st.session_state.get('lang') == 'ar' else "Arabic BiDi libraries not installed on server. Arabic text will display right-to-left but letters may appear unconnected."))
        except Exception:
            pass

    if bg_ext == 'pdf':
        bg_template = _pdf_page_to_image(bg_bytes, dpi=150)
    else:
        bg_template = Image.open(io.BytesIO(bg_bytes)).convert("RGB")

    bg_w, bg_h = bg_template.size

    # Compute safe content area strictly below letterhead header and above footer
    line_y = _detect_horizontal_line_position(bg_template)
    cm_to_px = max(32.0, bg_w / 21.0)
    content_left = max(int(round(left_cm * cm_to_px)), int(round(bg_w * 0.03)))
    content_right = bg_w - max(int(round(right_cm * cm_to_px)), int(round(bg_w * 0.03)))
    content_w = max(240, content_right - content_left)
    base_sf = max(0.65, min(2.0, content_w / 1120.0))

    content_top = int(header_px)
    if line_y is not None and line_y < int(bg_h * 0.38):
        content_top = max(content_top, int(line_y) + int(round(12 * base_sf)))
    content_top = min(content_top, int(bg_h * 0.42))
    content_top = max(content_top, int(round(20 * base_sf)))

    bottom_pad = int(round(18 * base_sf))
    content_bottom = bg_h - int(footer_px) - bottom_pad
    if content_bottom < content_top + int(round(320 * base_sf)):
        content_bottom = max(content_top + int(round(320 * base_sf)), bg_h - int(footer_px) - 8)
    content_bottom = min(content_bottom, bg_h - 6)

    # Parse, structure, drop CONTACT, keep candidate name untranslated, translate body to Arabic
    parsed = parse_cv_for_template(text_lines)
    cand_name = parsed['name']
    sidebar_sections = parsed['sidebar']
    main_sections = parsed['main']

    _tr_failed = (_LAST_TRANSLATION_STATS or {}).get("failed", 0)
    if _tr_failed:
        try:
            import streamlit as st
            st.warning("⚠️ " + (
                f"تعذّرت ترجمة {_tr_failed} سطر إلى العربية عبر الإنترنت، فتم إدراجها بالقاموس اليدوي وقد تبقى فيها كلمات إنجليزية. تحقق من اتصال الخادم بالإنترنت ثم أعد الضغط على زر التفريغ."
                if st.session_state.get('lang') == 'ar' else
                f"Could not translate {_tr_failed} line(s) to Arabic online; the manual dictionary was used and some English words may remain. Check the server's internet connection and press the extract button again."
            ))
        except Exception:
            pass

    # Two-column RTL geometry: RIGHT sidebar (#F3F4E0), LEFT main column (letterhead white)
    sidebar_w = int(round(content_w * 0.305))
    col_gap = int(round(content_w * 0.026))
    sidebar_right = content_right
    sidebar_left = sidebar_right - sidebar_w
    main_right = sidebar_left - col_gap
    main_left = content_left
    main_w = max(120, main_right - main_left)

    measure_draw = ImageDraw.Draw(bg_template.copy())

    # Header zone (Page 1): circular profile photo in right sidebar + untranslated name in main column
    has_photo = bool(profile_img_bytes)
    ring_d = int(round(sidebar_w * 0.66))
    photo_d = max(24, ring_d - int(round(18 * base_sf)))
    photo_top = content_top + int(round(20 * base_sf))
    photo_cx = (sidebar_left + sidebar_right) // 2
    photo_cy = photo_top + ring_d // 2

    if has_photo:
        header_zone_bottom = photo_top + ring_d + int(round(22 * base_sf))
    else:
        header_zone_bottom = content_top + int(round(96 * base_sf))

    page1_body_h = max(160, content_bottom - header_zone_bottom - int(round(12 * base_sf)))

    # Auto-fit typography scale so a 1-page CV that barely overflows fits cleanly on 1 page
    chosen_sf = base_sf
    chosen_fonts = None
    sidebar_blocks = []
    main_blocks = []

    for mult in (1.0, 0.93, 0.87, 0.81):
        trial_sf = base_sf * mult
        trial_fonts = _get_cv_template_fonts(trial_sf)
        sb = _build_column_blocks(
            sidebar_sections, sidebar_left, sidebar_right, trial_fonts,
            trial_sf, measure_draw, is_sidebar=True,
        )
        mb = _build_column_blocks(
            main_sections, main_left, main_right, trial_fonts,
            trial_sf, measure_draw, is_sidebar=False,
        )
        sb_h = sum(h for h, _ in sb)
        mb_h = sum(h for h, _ in mb)
        peak_h = max(sb_h, mb_h)
        if mult == 1.0:
            chosen_sf, chosen_fonts, sidebar_blocks, main_blocks = trial_sf, trial_fonts, sb, mb
            if peak_h <= page1_body_h or peak_h > page1_body_h * 1.38:
                # Either fits comfortably on page 1 at 100%, or is genuinely multi-page
                break
        else:
            if peak_h <= page1_body_h:
                chosen_sf, chosen_fonts, sidebar_blocks, main_blocks = trial_sf, trial_fonts, sb, mb
                break
            if mult == 0.81 and peak_h <= page1_body_h * 1.08:
                chosen_sf, chosen_fonts, sidebar_blocks, main_blocks = trial_sf, trial_fonts, sb, mb

    # ── Render pages (independent two-column pagination) ─────────────────────
    pages = []
    sb_idx = 0
    mb_idx = 0
    page_num = 0
    max_pages = 20

    while page_num < max_pages and (page_num == 0 or sb_idx < len(sidebar_blocks) or mb_idx < len(main_blocks)):
        page_img = bg_template.copy()
        draw = ImageDraw.Draw(page_img)

        # Paint consistent full-height pale olive-beige sidebar on the RIGHT of every page
        draw.rectangle(
            [(sidebar_left, content_top), (sidebar_right, content_bottom)],
            fill=_CV_COLOR_SIDEBAR_BG,
        )

        if page_num == 0:
            # 1. Circular Profile Photo at top of RIGHT sidebar
            photo_drawn = False
            if has_photo:
                photo_drawn = _draw_circular_profile_photo(
                    page_img, profile_img_bytes, photo_cx, photo_cy, ring_d, photo_d
                )
            cur_header_bottom = header_zone_bottom if (photo_drawn or not has_photo) else (content_top + int(round(96 * base_sf)))

            # 2. Candidate Name (UNTRANSLATED) at top of LEFT main column, aligned beside photo
            name_max_px = int(round(46 * chosen_sf))
            name_font = _fit_single_line_font(
                cand_name, chosen_fonts.get('bold_path'), max(100, main_w - int(round(8 * chosen_sf))),
                draw, max_px=name_max_px, min_px=max(18, int(round(22 * chosen_sf))),
            )
            name_lines = wrap_arabic_text(cand_name, name_font, max(100, main_w - int(round(8 * chosen_sf))), draw) or [cand_name]
            name_line_heights = []
            for nl in name_lines:
                bb = draw.textbbox((0, 0), prepare_arabic_text(nl), font=name_font)
                name_line_heights.append((bb[3] - bb[1], bb[1]))
            name_gap = int(round(8 * chosen_sf))
            total_name_h = sum(h for h, _ in name_line_heights) + max(0, len(name_lines) - 1) * name_gap
            name_y = content_top + max(8, int(round((cur_header_bottom - content_top - total_name_h) / 2.0)))
            for nl, (nl_h, nl_y0) in zip(name_lines, name_line_heights):
                prep = prepare_arabic_text(nl)
                bx0, by0, bx1, by1 = draw.textbbox((0, 0), prep, font=name_font)
                tw = bx1 - bx0
                tx = main_right - tw - bx0
                ty = name_y - nl_y0
                draw.text((int(round(tx)), int(round(ty))), prep, fill=_CV_COLOR_NAME, font=name_font)
                name_y += nl_h + name_gap

            col_start_y = cur_header_bottom
        else:
            col_start_y = content_top + int(round(10 * chosen_sf))

        # 3. Fill RIGHT sidebar on this page
        y_sb = col_start_y
        sb_drawn_here = 0
        while sb_idx < len(sidebar_blocks):
            bh, bfn = sidebar_blocks[sb_idx]
            if sb_drawn_here > 0 and (y_sb + bh) > content_bottom:
                break
            bfn(draw, y_sb)
            y_sb += bh
            sb_idx += 1
            sb_drawn_here += 1

        # 4. Fill LEFT main column on this page
        y_mb = col_start_y
        mb_drawn_here = 0
        while mb_idx < len(main_blocks):
            bh, bfn = main_blocks[mb_idx]
            if mb_drawn_here > 0 and (y_mb + bh) > content_bottom:
                break
            bfn(draw, y_mb)
            y_mb += bh
            mb_idx += 1
            mb_drawn_here += 1

        pages.append(page_img)
        page_num += 1

        # Safety guard against infinite loop if a single block cannot advance
        if sb_drawn_here == 0 and mb_drawn_here == 0:
            break

    png_list, pdf_bytes = _pil_images_to_png_list_and_pdf(pages)
    return png_list, pdf_bytes


def _render_text_on_background(text_lines, bg_bytes, bg_ext, header_px, footer_px, profile_img_bytes=None, left_cm=1.0, right_cm=1.0):
    """
    Render formatted Arabic text lines on background with candidate photo on the LEFT.
    Ensures clear font sizes, no overlapping with photo, and strict margin containment.

    All pages are rendered (see _render_text_on_background_pages).
    Returns: merged image bytes (PNG of the FIRST page, for compatibility),
             merged PDF bytes (PDF containing ALL pages)
    """
    png_list, pdf_bytes = _render_text_on_background_pages(
        text_lines, bg_bytes, bg_ext, header_px, footer_px,
        profile_img_bytes=profile_img_bytes, left_cm=left_cm, right_cm=right_cm,
    )
    return (png_list[0] if png_list else b""), pdf_bytes


def _render_merge_section(is_ar: bool):
    """
    Renders the 'Merge CV on Background' action button and result display.
    Should only be called when both a cleaned CV and a background exist.
    """
    st.markdown("---")
    st.subheader("🔗 " + ("دمج السيرة الذاتية مع الخلفية" if is_ar else "Merge CV with Letterhead"))

    if st.button(
        "🖨️ " + ("دمج وعرض السيرة على ورقة الشركة" if is_ar else "Overlay CV on Company Letterhead"),
        type="primary", width="stretch", key="cv_merge_btn"
    ):
        try:
            bg_bytes = st.session_state.cv_bg_bytes
            bg_ext = st.session_state.cv_bg_ext
            header_px = min(int(st.session_state.get("cv_bg_header_px", 160)), 1000)
            footer_px = min(int(st.session_state.get("cv_bg_footer_px", 80)), 1000)
            left_cm = st.session_state.get("cv_bg_left_cm", 1.0)
            right_cm = st.session_state.get("cv_bg_right_cm", 1.0)
            cv_scale = st.session_state.get("cv_bg_cv_scale", 1.0)
            cv_align = st.session_state.get("cv_bg_cv_align", "center")

            # Determine CV source bytes and type.
            # A multi-page cleaned PDF takes precedence so ALL pages are merged
            # (the cleaned-image bytes only ever hold the first page).
            _cleaned_pdf_bytes = st.session_state.get("cv_cleaned_pdf_bytes")
            _cleaned_pdf_pages = _pdf_page_count(_cleaned_pdf_bytes) if (_cleaned_pdf_bytes and FITZ_AVAILABLE) else 0
            if _cleaned_pdf_pages > 1:
                cv_bytes = _cleaned_pdf_bytes
                cv_is_pdf = True
            elif "cv_cleaned_image_bytes" in st.session_state:
                cv_bytes = st.session_state.cv_cleaned_image_bytes
                cv_is_pdf = False
            elif "cv_cleaned_pdf_bytes" in st.session_state:
                cv_bytes = st.session_state.cv_cleaned_pdf_bytes
                cv_is_pdf = True
            else:
                st.warning("⚠️ " + ("يرجى تنظيف السيرة الذاتية أولاً." if is_ar else "Please clean the CV first."))
                return

            with st.spinner("⏳ " + ("جارٍ الدمج..." if is_ar else "Merging...")):
                # Merge EVERY CV page onto the letterhead (one output page per CV page)
                merged_page_pngs, merged_pdf_bytes = _merge_cv_on_background_pages(
                    cv_bytes, bg_bytes, bg_ext, header_px, footer_px, cv_is_pdf=cv_is_pdf,
                    left_cm=left_cm, right_cm=right_cm,
                    cv_scale=cv_scale, cv_align=cv_align
                )
                st.session_state.cv_merged_img_bytes = merged_page_pngs[0] if merged_page_pngs else b""
                st.session_state.cv_merged_pdf_bytes = merged_pdf_bytes
                st.session_state.cv_merged_page_images = merged_page_pngs

            st.success("✅ " + ("تم الدمج بنجاح!" if is_ar else "Merged successfully!"))
            try:
                _cv_fn = st.session_state.get("cv_file_name", "cv") or "cv"
                track_current_action(
                    "cv_privacy_merge",
                    summary_ar=f"دمج السيرة الذاتية مع الخلفية: {_cv_fn}",
                    summary_en=f"Merged CV on letterhead background: {_cv_fn}",
                    target=str(_cv_fn),
                    details={"filename": str(_cv_fn)},
                    page_override="cv_privacy",
                )
            except Exception:
                pass
        except Exception as e:
            st.error(("خطأ أثناء الدمج: " if is_ar else "Merge error: ") + str(e))

    # Only show download buttons if merged result exists
    if "cv_merged_img_bytes" in st.session_state:
        _merged_pages = st.session_state.get("cv_merged_page_images") or [st.session_state.cv_merged_img_bytes]
        if len(_merged_pages) > 1:
            st.caption("📄 " + (f"عدد الصفحات المدموجة: {len(_merged_pages)} — ملف PDF يحتوي على جميع الصفحات" if is_ar else f"Merged pages: {len(_merged_pages)} — the PDF contains all pages"))
        for _mp_idx, _mp_png in enumerate(_merged_pages):
            _mp_caption = ("🖼️ " + (f"السيرة على الخلفية — صفحة {_mp_idx + 1} من {len(_merged_pages)}" if is_ar else f"CV on Letterhead — Page {_mp_idx + 1} of {len(_merged_pages)}")) if len(_merged_pages) > 1 else ("🖼️ " + ("السيرة الذاتية على الخلفية المؤسسية" if is_ar else "CV on Company Letterhead"))
            st.image(
                _mp_png,
                caption=_mp_caption,
                use_container_width=True
            )
        dl1, dl2 = st.columns(2)
        base_name = os.path.splitext(st.session_state.get("cv_file_name", "cv"))[0]
        with dl1:
            if st.download_button(
                label="⬇️ " + ("تحميل كصورة PNG" if is_ar else "Download as PNG"),
                data=st.session_state.cv_merged_img_bytes,
                file_name=f"letterhead_{base_name}.png",
                mime="image/png",
                width="stretch",
                key="cv_dl_merged_png"
            ):
                try:
                    track_current_action(
                        "download_cv",
                        summary_ar=f"تحميل السيرة المدموجة مع الخلفية (PNG): letterhead_{base_name}.png",
                        summary_en=f"Downloaded merged CV on letterhead (PNG): letterhead_{base_name}.png",
                        target=f"letterhead_{base_name}.png",
                        details={"filename": f"letterhead_{base_name}.png", "kind": "merged_png"},
                        page_override="cv_privacy",
                    )
                except Exception:
                    pass
        with dl2:
            if st.download_button(
                label="⬇️ " + ("تحميل كـ PDF" if is_ar else "Download as PDF"),
                data=st.session_state.cv_merged_pdf_bytes,
                file_name=f"letterhead_{base_name}.pdf",
                mime="application/pdf",
                width="stretch",
                key="cv_dl_merged_pdf"
            ):
                try:
                    track_current_action(
                        "download_cv",
                        summary_ar=f"تحميل السيرة المدموجة مع الخلفية (PDF): letterhead_{base_name}.pdf",
                        summary_en=f"Downloaded merged CV on letterhead (PDF): letterhead_{base_name}.pdf",
                        target=f"letterhead_{base_name}.pdf",
                        details={"filename": f"letterhead_{base_name}.pdf", "kind": "merged_pdf"},
                        page_override="cv_privacy",
                    )
                except Exception:
                    pass

    # New button: Extract text and profile, render on background
    st.markdown("---")
    st.subheader("📝 " + ("تفريغ النص والبروفيل على الخلفية" if is_ar else "Extract Text & Profile on Background"))
    st.caption(
        "استخراج النص وصورة البروفيل من السيرة الذاتية وعرضها على ورقة الخلفية بدون خلفية السيرة الأصلية." if is_ar else
        "Extract text and profile picture from CV and display on letterhead without original CV background."
    )

    if st.button(
        "✨ " + ("تفريغ الكلمات والصورة على ورقة الخلفية" if is_ar else "Extract Text & Profile on Letterhead"),
        type="primary", width="stretch", key="cv_extract_render_btn"
    ):
        try:
            if "cv_bg_bytes" not in st.session_state:
                st.warning("⚠️ " + ("يرجى رفع ورقة الخلفية أولاً." if is_ar else "Please upload background first."))
                return

            # Always recompute from the CURRENT uploaded CV; discard any output
            # cached from a previous CV before starting.
            for k in ('cv_extracted_img_bytes', 'cv_extracted_pdf_bytes', 'cv_extracted_page_images'):
                st.session_state.pop(k, None)

            if "cv_image_bytes" in st.session_state and st.session_state.cv_image_bytes:
                cv_bytes = st.session_state.cv_image_bytes
                cv_is_pdf = False
            elif "cv_pdf_bytes" in st.session_state and st.session_state.cv_pdf_bytes:
                cv_bytes = st.session_state.cv_pdf_bytes
                cv_is_pdf = True
            else:
                st.warning("⚠️ " + ("يرجى رفع السيرة الذاتية أولاً." if is_ar else "Please upload CV first."))
                return

            bg_bytes = st.session_state.cv_bg_bytes
            bg_ext = st.session_state.cv_bg_ext
            header_px = min(int(st.session_state.get("cv_bg_header_px", 160)), 1000)
            footer_px = min(int(st.session_state.get("cv_bg_footer_px", 80)), 1000)
            left_cm = st.session_state.get("cv_bg_left_cm", 1.0)
            right_cm = st.session_state.get("cv_bg_right_cm", 1.0)
            with st.spinner("⏳ " + ("جارٍ استخراج وتنسيق النص وصورة البروفيل بالعربية..." if is_ar else "Extracting text and profile in Arabic...")):
                # 1. Extract text lines (handles both PDF direct extraction and OCR)
                raw_lines = extract_cv_text_lines(cv_bytes, is_pdf=cv_is_pdf)

                # 2. Privacy cleaning: strip phone numbers and emails (preserve CONTACT heading marker so the entire CONTACT section is dropped)
                cleaned_lines = []
                total_phones = 0
                total_emails = 0
                for line in raw_lines:
                    det_sec = _detect_cv_section(line)
                    cl, p, e, _ = remove_emails_and_phones_from_text(line)
                    total_phones += len(p)
                    total_emails += len(e)
                    if det_sec is not None and det_sec[0] == 'contact':
                        cleaned_lines.append("CONTACT")
                    elif cl.strip():
                        cleaned_lines.append(cl)

                # 3. Extract candidate profile photo (from PDF objects or image crop)
                profile_img = _extract_profile_image(cv_bytes, is_pdf=cv_is_pdf)

                # 4. Analyze the source CV's own design/layout so the Arabic
                #    extraction can be rendered on the letterhead using the
                #    source design instead of the fixed cream-sidebar template.
                source_design = _analyze_source_design(cv_bytes, is_pdf=cv_is_pdf)
                use_source_design = bool(source_design and source_design.has_design)

                # 5. Render onto letterhead background.
                #    Paginated: text from ALL CV pages flows over as many letterhead
                #    pages as needed. Uses the source CV's own design when it has
                #    a distinct layout (accent band, strip, framed photo, columns);
                #    otherwise falls back to the reference two-column template.
                if use_source_design:
                    extracted_page_pngs, merged_pdf_bytes = _render_source_design_on_background_pages(
                        cleaned_lines, bg_bytes, bg_ext, header_px, footer_px,
                        profile_img, source_design=source_design,
                        left_cm=left_cm, right_cm=right_cm,
                    )
                else:
                    extracted_page_pngs, merged_pdf_bytes = _render_text_on_background_pages(
                        cleaned_lines, bg_bytes, bg_ext, header_px, footer_px, profile_img,
                        left_cm=left_cm, right_cm=right_cm
                    )
                st.session_state.cv_extracted_img_bytes = extracted_page_pngs[0] if extracted_page_pngs else b""
                st.session_state.cv_extracted_pdf_bytes = merged_pdf_bytes
                st.session_state.cv_extracted_page_images = extracted_page_pngs

                if total_phones > 0 or total_emails > 0:
                    stats = []
                    if total_phones > 0:
                        stats.append(f"📞 {total_phones} " + ("رقم" if is_ar else "number(s)"))
                    if total_emails > 0:
                        stats.append(f"✉️ {total_emails} " + ("إيميل" if is_ar else "email(s)"))
                    st.info("✅ " + ("تم حجب بيانات التواصل: " if is_ar else "Removed: ") + " | ".join(stats))

            st.success("✅ " + ("تم الاستخراج والعرض بنجاح!" if is_ar else "Extracted and rendered successfully!"))
            try:
                _cv_fn = st.session_state.get("cv_file_name", "cv") or "cv"
                track_current_action(
                    "cv_privacy_extract",
                    summary_ar=f"تفريغ نص السيرة الذاتية على ورقة الخلفية: {_cv_fn} — أرقام محجوبة: {total_phones} — إيميلات: {total_emails}",
                    summary_en=f"Extracted CV text onto letterhead: {_cv_fn} — phones hidden: {total_phones} — emails: {total_emails}",
                    target=str(_cv_fn),
                    details={"filename": str(_cv_fn), "phones_removed": int(total_phones), "emails_removed": int(total_emails)},
                    page_override="cv_privacy",
                )
            except Exception:
                pass
        except Exception as e:
            st.error(("خطأ أثناء الاستخراج: " if is_ar else "Extraction error: ") + str(e))

    # Only show download buttons if extracted result exists
    if "cv_extracted_img_bytes" in st.session_state:
        _extracted_pages = st.session_state.get("cv_extracted_page_images") or [st.session_state.cv_extracted_img_bytes]
        if len(_extracted_pages) > 1:
            st.caption("📄 " + (f"عدد صفحات النص المستخرج: {len(_extracted_pages)} — ملف PDF يحتوي على جميع الصفحات" if is_ar else f"Extracted text pages: {len(_extracted_pages)} — the PDF contains all pages"))
        for _ep_idx, _ep_png in enumerate(_extracted_pages):
            _ep_caption = ("📝 " + (f"النص المستخرج على الخلفية — صفحة {_ep_idx + 1} من {len(_extracted_pages)}" if is_ar else f"Extracted Text on Background — Page {_ep_idx + 1} of {len(_extracted_pages)}")) if len(_extracted_pages) > 1 else ("📝 " + ("النص المستخرج على الخلفية" if is_ar else "Extracted Text on Background"))
            st.image(
                _ep_png,
                caption=_ep_caption,
                use_container_width=True
            )
        dl1, dl2 = st.columns(2)
        base_name = os.path.splitext(st.session_state.get("cv_file_name", "cv"))[0]
        with dl1:
            if st.download_button(
                label="⬇️ " + ("تحميل كصورة PNG" if is_ar else "Download as PNG"),
                data=st.session_state.cv_extracted_img_bytes,
                file_name=f"extracted_{base_name}.png",
                mime="image/png",
                width="stretch",
                key="cv_dl_extracted_png"
            ):
                try:
                    track_current_action(
                        "download_cv",
                        summary_ar=f"تحميل النص المستخرج على الخلفية (PNG): extracted_{base_name}.png",
                        summary_en=f"Downloaded extracted CV on letterhead (PNG): extracted_{base_name}.png",
                        target=f"extracted_{base_name}.png",
                        details={"filename": f"extracted_{base_name}.png", "kind": "extracted_png"},
                        page_override="cv_privacy",
                    )
                except Exception:
                    pass
        with dl2:
            if st.download_button(
                label="⬇️ " + ("تحميل كـ PDF" if is_ar else "Download as PDF"),
                data=st.session_state.cv_extracted_pdf_bytes,
                file_name=f"extracted_{base_name}.pdf",
                mime="application/pdf",
                width="stretch",
                key="cv_dl_extracted_pdf"
            ):
                try:
                    track_current_action(
                        "download_cv",
                        summary_ar=f"تحميل النص المستخرج على الخلفية (PDF): extracted_{base_name}.pdf",
                        summary_en=f"Downloaded extracted CV on letterhead (PDF): extracted_{base_name}.pdf",
                        target=f"extracted_{base_name}.pdf",
                        details={"filename": f"extracted_{base_name}.pdf", "kind": "extracted_pdf"},
                        page_override="cv_privacy",
                    )
                except Exception:
                    pass


def _load_image_clean(img_bytes):
    """Load image, correct EXIF orientation, and ensure standard color mode."""
    img = Image.open(io.BytesIO(img_bytes))
    try:
        img = ImageOps.exif_transpose(img)
    except Exception:
        pass
    if img.mode not in ('RGB', 'RGBA'):
        img = img.convert('RGB')
    return img

def remove_emails_and_phones_from_text(text):
    """Remove emails, phone numbers, and their labels from text."""
    cleaned = _strip_ocr_invisible(text)
    phones_found = []
    emails_found = []
    labels_found = []

    # Remove labels first
    for pattern in LABEL_PATTERNS:
        matches = re.findall(pattern, cleaned, flags=re.IGNORECASE)
        for match in sorted(set(matches), key=len, reverse=True):
            if match not in labels_found:
                labels_found.append(match)
            cleaned = cleaned.replace(match, "")

    # Find and remove emails (tolerant of OCR spacing/variants)
    emails_found = _find_emails_in_text(cleaned)
    for email in sorted(set(emails_found), key=len, reverse=True):
        cleaned = cleaned.replace(email, "[EMAIL REMOVED]")

    # Find and remove phones (longest matches first)
    all_phones = _find_phones_in_text(cleaned)
    for phone in sorted(set(all_phones), key=len, reverse=True):
        if phone not in phones_found:
            phones_found.append(phone)
        cleaned = cleaned.replace(phone, "[PHONE REMOVED]")

    return cleaned, phones_found, emails_found, labels_found

def _detect_sensitive_boxes_from_ocr_words(boxes, known_phones=None, known_emails=None, manual_kw=""):
    """
    Detect sensitive bounding boxes (emails, phones, labels) from OCR word boxes.
    Returns (sensitive_boxes, phones_found, emails_found).
    Tolerates OCR-spaced emails (e.g. "name@gmail com") and bidi marks.
    """
    sensitive_boxes = []
    phones_found = list(known_phones or [])
    emails_found = list(known_emails or [])
    labels_found = []

    # ── Pass 1: Line-level detection ──
    line_to_words = {}
    for w in boxes:
        line_key = w.get('line', '').strip()
        if line_key:
            line_to_words.setdefault(line_key, []).append(w)

    line_has_sensitive = set()
    for line_text, line_words in line_to_words.items():
        clean_line = _strip_ocr_invisible(line_text)
        # Email on line (including OCR variants where '.' became a space)
        line_emails = _find_emails_in_text(clean_line)
        loose_at_email = bool(re.search(r'[A-Za-z0-9]@[A-Za-z0-9]', clean_line))
        if line_emails or loose_at_email:
            line_has_sensitive.add(line_text)
            for em in line_emails:
                if em not in emails_found:
                    emails_found.append(em)
            continue
        # Phone on line
        line_phones = _find_phones_in_text(clean_line)
        if line_phones:
            line_has_sensitive.add(line_text)
            for ph in line_phones:
                if ph not in phones_found:
                    phones_found.append(ph)

    # Mark ALL words on sensitive lines for redaction
    for w in boxes:
        if w.get('line', '').strip() in line_has_sensitive:
            if w not in sensitive_boxes:
                sensitive_boxes.append(w)

    # ── Pass 2: Per-word checks (labels, digit fallback, remaining) ──
    for w in boxes:
        if w in sensitive_boxes:
            continue
        txt = _strip_ocr_invisible(w.get('text', '')).strip()

        # Check email fragment by '@'
        if '@' in txt and (re.search(r'[A-Za-z0-9]@[A-Za-z0-9]', txt) or _find_emails_in_text(txt)):
            if w not in sensitive_boxes:
                sensitive_boxes.append(w)
            for em in _find_emails_in_text(txt):
                if em not in emails_found:
                    emails_found.append(em)
            continue

        # Check phone by digit sequence (fallback for fragmented OCR)
        txt_digits = re.sub(r'\D', '', txt)
        if len(txt_digits) >= 6:
            for kp in phones_found:
                kp_digits = re.sub(r'\D', '', kp)
                if kp_digits and (kp_digits in txt_digits or txt_digits in kp_digits):
                    if w not in sensitive_boxes:
                        sensitive_boxes.append(w)
                    break
        if w in sensitive_boxes:
            continue

        # Check labels
        for lab_pat in LABEL_PATTERNS:
            if re.search(lab_pat, txt, re.IGNORECASE):
                sensitive_boxes.append(w)
                labels_found.append(txt)
                break

    # ── Manual keywords from the UI ──
    manual_keywords = [k.strip() for k in re.split(r'[,\s]+', (manual_kw or "").strip()) if k.strip()]
    for kw in manual_keywords:
        low = kw.lower()
        for w in boxes:
            if low in w.get('text', '').lower() or low in w.get('line', '').lower():
                if w not in sensitive_boxes:
                    sensitive_boxes.append(w)
                if any(ch.isdigit() for ch in kw):
                    if kw not in phones_found:
                        phones_found.append(kw)
                elif '@' in kw:
                    if kw not in emails_found:
                        emails_found.append(kw)

    # ── Pass 3: Fallback ──
    if not sensitive_boxes and (phones_found or emails_found):
        for w in boxes:
            txt = _strip_ocr_invisible(w.get('text', '')).strip()
            line = _strip_ocr_invisible(w.get('line', '')).strip()
            combined = (txt + ' ' + line).strip()

            # Any box containing '@' → likely part of an email
            if '@' in combined or _find_emails_in_text(combined):
                if w not in sensitive_boxes:
                    sensitive_boxes.append(w)
                continue

            # Any box with 7+ digits matching a known phone
            combined_digits = re.sub(r'\D', '', combined)
            if len(combined_digits) >= 7:
                for kp in phones_found:
                    kp_digits = re.sub(r'\D', '', kp)
                    if kp_digits and kp_digits in combined_digits:
                        if w not in sensitive_boxes:
                            sensitive_boxes.append(w)
                        break

    return sensitive_boxes, phones_found, emails_found


def _redact_pdf_pages_as_images(doc, sensitive_boxes_per_page):
    """
    Redact sensitive boxes on each page of an image-based PDF by rendering pages
    to images, masking sensitive regions, and rebuilding a new PDF.
    Returns new PDF bytes.
    """
    import fitz as fitz_module
    new_doc = fitz_module.open()

    for page_num in range(len(doc)):
        page = doc[page_num]
        # Render page to image at 150 DPI
        mat = fitz_module.Matrix(150 / 72, 150 / 72)
        pix = page.get_pixmap(matrix=mat, alpha=False)
        img_bytes = pix.tobytes("png")

        # Redact sensitive boxes using the image redactor
        cleaned_img_bytes, cleaned_pdf_bytes = redact_image_sensitive_data(
            img_bytes, sensitive_boxes_per_page[page_num], file_ext="png"
        )

        # Insert the cleaned page image into the new PDF (fit to page rect)
        new_page = new_doc.new_page(width=page.rect.width, height=page.rect.height)
        new_page.insert_image(new_page.rect, stream=cleaned_img_bytes)

    output = io.BytesIO()
    new_doc.save(output, garbage=4, deflate=True)
    new_doc.close()
    output.seek(0)
    return output.read()


def clean_pdf_preserve_format(pdf_bytes):
    """Remove emails and phone numbers from PDF while preserving images, fonts, layout, and formatting.
    Returns cleaned PDF bytes."""
    if not FITZ_AVAILABLE:
        raise RuntimeError("PyMuPDF (fitz) is not installed in this environment; PDF format-preserving cleaning is unavailable.")
    fitz_module = fitz
    doc = fitz_module.open(stream=pdf_bytes, filetype="pdf")
    total_emails = 0
    total_phones = 0

    # ── Pass 1: Text-based redaction (native PDF text layer) ──
    for page_num in range(len(doc)):
        page = doc[page_num]

        # ── Also redact link annotations (clickable hyperlinks like mailto:) ──
        try:
            for link in page.get_links() or []:
                link_uri = link.get("uri", "") or ""
                if "@" in link_uri or "mailto:" in link_uri.lower():
                    rect = fitz_module.Rect(link.get("from", link.get("rect", [0, 0, 0, 0])))
                    page.add_redact_annot(rect, fill=(1, 1, 1))
                    total_emails += 1
        except Exception:
            pass

        text_dict = page.get_text("dict")
        for block in text_dict.get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                line_has_email = False
                line_bbox = line.get("bbox", None)
                for span in line.get("spans", []):
                    span_text = span.get("text", "")
                    span_bbox = span.get("bbox", None)

                    # ── Emails: aggressive — if ANY span in the line has '@', redact the whole line ──
                    has_email = ("@" in span_text) or bool(_find_emails_in_text(span_text))
                    if has_email:
                        # Prefer span bbox, fallback to line bbox
                        rect_bbox = span_bbox if span_bbox else line_bbox
                        if rect_bbox:
                            rect = fitz_module.Rect(rect_bbox)
                            page.add_redact_annot(rect, fill=(1, 1, 1))
                            total_emails += 1
                            line_has_email = True
                        elif line_bbox:
                            rect = fitz_module.Rect(line_bbox)
                            page.add_redact_annot(rect, fill=(1, 1, 1))
                            total_emails += 1
                            line_has_email = True
                        break  # line redacted; move to next line

                    # ── Phones ── (only if this span/line is not an email line)
                    if not line_has_email:
                        phones_in_span = _find_phones_in_text(span_text)
                        for phone in sorted(set(phones_in_span), key=len, reverse=True):
                            instances = page.search_for(phone)
                            if instances:
                                for inst in instances:
                                    rect = fitz_module.Rect(inst)
                                    page.add_redact_annot(rect, fill=(1, 1, 1))
                                    total_phones += 1
                            elif span_bbox:
                                rect = fitz_module.Rect(span_bbox)
                                page.add_redact_annot(rect, fill=(1, 1, 1))
                                total_phones += 1

    if total_emails > 0 or total_phones > 0:
        for page_num in range(len(doc)):
            page = doc[page_num]
            page.apply_redactions()

    # ── Pass 1b: Scanned pages inside a mixed PDF ────────────────────────────
    # Pages without a text layer (e.g. a scanned page 2 while page 1 is native
    # text) found nothing above. OCR + redact each such page and replace it
    # in-place with its cleaned image, leaving the text pages untouched.
    textless_handled = False
    try:
        textless_pages = [pn for pn in range(len(doc)) if not doc[pn].get_text().strip()]
    except Exception:
        textless_pages = []
    if textless_pages:
        textless_handled = True
        # Descending order so delete/insert at an index never shifts pending pages.
        for page_num in sorted(textless_pages, reverse=True):
            try:
                page = doc[page_num]
                page_rect = fitz_module.Rect(page.rect)
                mat = fitz_module.Matrix(150 / 72, 150 / 72)
                pix = page.get_pixmap(matrix=mat, alpha=False)
                img_bytes = pix.tobytes("png")

                ocr_res = extract_text_and_boxes_from_image(img_bytes, f"page_{page_num + 1}.png")
                boxes = ocr_res.get('words', [])
                sensitive_boxes, phones_found, emails_found = _detect_sensitive_boxes_from_ocr_words(boxes)

                if not sensitive_boxes and not phones_found and not emails_found:
                    continue

                cleaned_img_bytes, _cleaned_pdf = redact_image_sensitive_data(
                    img_bytes, sensitive_boxes, file_ext="png"
                )
                doc.delete_page(page_num)
                new_page = doc.new_page(pno=page_num, width=page_rect.width, height=page_rect.height)
                new_page.insert_image(new_page.rect, stream=cleaned_img_bytes)
                total_phones += len(set(phones_found))
                total_emails += len(set(emails_found))
            except Exception as e:
                print(f"OCR cleaning of scanned PDF page {page_num + 1} failed: {e}")

    # ── Pass 2: Image-based PDF fallback (scanned PDF with no text layer) ──
    # Skipped when Pass 1b already handled the textless pages above.
    if total_emails == 0 and total_phones == 0 and not textless_handled:
        # Check whether any page has extractable text
        has_any_text = False
        for page_num in range(len(doc)):
            if doc[page_num].get_text().strip():
                has_any_text = True
                break

        if not has_any_text:
            try:
                sensitive_boxes_per_page = []
                ocr_phones_all = []
                ocr_emails_all = []

                for page_num in range(len(doc)):
                    page = doc[page_num]
                    # Render page to image at 150 DPI
                    mat = fitz_module.Matrix(150 / 72, 150 / 72)
                    pix = page.get_pixmap(matrix=mat, alpha=False)
                    img_bytes = pix.tobytes("png")

                    # OCR to get words with bounding boxes
                    ocr_res = extract_text_and_boxes_from_image(img_bytes, f"page_{page_num}.png")
                    boxes = ocr_res.get('words', [])

                    # Detect sensitive boxes using shared OCR detection logic
                    sensitive_boxes, phones_found, emails_found = _detect_sensitive_boxes_from_ocr_words(boxes)

                    sensitive_boxes_per_page.append(sensitive_boxes)
                    ocr_phones_all.extend(phones_found)
                    ocr_emails_all.extend(emails_found)

                total_phones = len(set(ocr_phones_all))
                total_emails = len(set(ocr_emails_all))

                # Redact sensitive boxes on each page image and rebuild PDF
                if total_emails > 0 or total_phones > 0:
                    redacted_pdf_bytes = _redact_pdf_pages_as_images(doc, sensitive_boxes_per_page)
                    doc.close()
                    return redacted_pdf_bytes, total_emails, total_phones

            except Exception as e:
                print(f"OCR fallback for image-based PDF failed: {e}")

    output = io.BytesIO()
    doc.save(output, garbage=4, deflate=True)
    doc.close()
    output.seek(0)
    return output.read(), total_emails, total_phones

def extract_text_from_pdf(pdf_file):
    """Extract text from PDF using pdfplumber."""
    text_parts = []
    with pdfplumber.open(pdf_file) as pdf:
        for page in pdf.pages:
            page_text = page.extract_text()
            if page_text:
                text_parts.append(page_text)
    return "\n".join(text_parts)


# --- Word (.doc / .docx) → Text / PDF helpers ---

def _docx_to_text(docx_bytes):
    """Extract all text from a .docx file using python-docx (paragraphs + tables)."""
    if not DOCX_AVAILABLE:
        return ""
    try:
        doc = DocxDocument(io.BytesIO(docx_bytes))
        parts = []
        for para in doc.paragraphs:
            if para.text.strip():
                parts.append(para.text)
        for table in doc.tables:
            for row in table.rows:
                cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
                if cells:
                    parts.append(" | ".join(cells))
        return "\n".join(parts)
    except Exception:
        return ""


def _is_doc_binary(data):
    """Quick check whether bytes look like a legacy .doc (OLE Compound File) header."""
    return data[:8] == b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'


def _reportlab_arabic_font_name():
    """Register an Arabic-capable TTF for ReportLab and return its font name.

    Helvetica (Type1) has no Arabic glyphs — Arabic text renders as black
    squares — so prefer the bundled Arial (Arabic + Latin), then system fonts.
    Returns None when no Arabic-capable font file exists on this machine.
    """
    try:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
    except Exception:
        return None
    if "CvArabic" in pdfmetrics.getRegisteredFontNames():
        return "CvArabic"
    fonts_dir = os.path.join(BASE_DIR, "fonts")
    win_fonts = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    candidates = [
        os.path.join(fonts_dir, "arial.ttf"),
        os.path.join(fonts_dir, "NotoSansArabic-Regular.ttf"),
        os.path.join(win_fonts, "arial.ttf"),
        os.path.join(win_fonts, "tahoma.ttf"),
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf",
    ]
    for path in candidates:
        if not os.path.exists(path):
            continue
        try:
            pdfmetrics.registerFont(TTFont("CvArabic", path))
            return "CvArabic"
        except Exception:
            continue
    return None


def text_to_pdf_bytes(text, title="CV"):
    """Render plain text into a clean A4 PDF using reportlab."""
    try:
        from xml.sax.saxutils import escape as _xml_escape

        buffer = io.BytesIO()
        styles = getSampleStyleSheet()
        style = styles["Normal"]
        has_ar = any("\u0600" <= c <= "\u06FF" or "\u0750" <= c <= "\u077F" for c in text)
        if has_ar:
            _ar_font = _reportlab_arabic_font_name()
            if _ar_font:
                style.fontName = _ar_font
        style.fontSize = 11
        style.leading = 16
        doc = SimpleDocTemplate(
            buffer, pagesize=A4,
            leftMargin=2 * cm, rightMargin=2 * cm,
            topMargin=2 * cm, bottomMargin=2 * cm,
            title=title,
        )
        story = []
        for line in text.split("\n"):
            if line.strip():
                # Shape Arabic (presentation forms + BiDi) so it renders connected
                # RTL; escape afterwards so &, <, > survive ReportLab's XML parser.
                _line = prepare_arabic_text(line) if has_ar else line
                story.append(Paragraph(_xml_escape(_line), style))
            story.append(Spacer(1, 6))
        doc.build(story)
        buffer.seek(0)
        return buffer.read()
    except Exception:
        return b""


def doc_to_pdf(file_bytes, filename="cv.doc"):
    """
    Convert a Word file (.doc or .docx) to PDF bytes.
    - .docx: extracted via python-docx then rendered to PDF.
    - .doc (legacy binary): requires LibreOffice/antiword which are not
      available in this environment — returns empty bytes and a flag so the UI
      can show a helpful message asking the user to re-save as .docx.
    Returns (pdf_bytes, extracted_text, is_convertible).
    """
    name_lower = filename.lower()

    if name_lower.endswith(".docx"):
        if not DOCX_AVAILABLE:
            return b"", "", False
        text = _docx_to_text(file_bytes)
        if not text or not text.strip():
            return b"", "", False
        pdf_bytes = text_to_pdf_bytes(text, title=os.path.splitext(filename)[0])
        return pdf_bytes, text, True

    if name_lower.endswith(".doc"):
        # Legacy binary .doc — python-docx cannot read it.
        if _is_doc_binary(file_bytes):
            return b"", "", False  # not convertible without LibreOffice
        # Not a real .doc binary; try treating as docx anyway
        text = _docx_to_text(file_bytes)
        if text and text.strip():
            pdf_bytes = text_to_pdf_bytes(text, title=os.path.splitext(filename)[0])
            return pdf_bytes, text, True
        return b"", "", False

    return b"", "", False


# --- Multi-Tier Image OCR Extraction ---

def _get_pytesseract():
    """Detect and configure PyTesseract with standard Windows paths."""
    try:
        import pytesseract
        candidates = [
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
            os.path.expanduser(r"~\AppData\Local\Programs\Tesseract-OCR\tesseract.exe"),
            os.path.expanduser(r"~\AppData\Local\Tesseract-OCR\tesseract.exe"),
        ]
        for c in candidates:
            if os.path.exists(c):
                pytesseract.pytesseract.tesseract_cmd = c
                break
        return pytesseract
    except Exception:
        return None

_TESSERACT_LANGS_CACHE = None


def _get_tesseract_langs(pyt):
    """Return installed Tesseract language codes (cached)."""
    global _TESSERACT_LANGS_CACHE
    if _TESSERACT_LANGS_CACHE is None:
        try:
            _TESSERACT_LANGS_CACHE = set(pyt.get_languages(config=''))
        except Exception:
            _TESSERACT_LANGS_CACHE = set()
    return _TESSERACT_LANGS_CACHE


def _crop_ocr_whitespace(img):
    """Crop wide white scan borders around an embedded document photo to help OCR.

    Returns ``(cropped_image, offset_x, offset_y)`` so word boxes reported by
    Tesseract can be mapped back to the original image coordinates (needed for
    redaction rectangles).
    """
    try:
        arr = np.array(img.convert("L"))
        mask = arr < 240
        rows = np.where(mask.any(axis=1))[0]
        cols = np.where(mask.any(axis=0))[0]
        if len(rows) == 0 or len(cols) == 0:
            return img, 0, 0
        y0, y1 = int(rows[0]), int(rows[-1]) + 1
        x0, x1 = int(cols[0]), int(cols[-1]) + 1
        if (y1 - y0) < img.height * 0.92 or (x1 - x0) < img.width * 0.92:
            pad = 14
            x0 = max(0, x0 - pad)
            y0 = max(0, y0 - pad)
            x1 = min(img.width, x1 + pad)
            y1 = min(img.height, y1 + pad)
            if (x1 - x0) >= 60 and (y1 - y0) >= 60:
                return img.crop((x0, y0, x1, y1)), x0, y0
    except Exception:
        pass
    return img, 0, 0


_OCR_COMMON_WORDS = frozenset("""
a an the and or but if in on at to for of from by with without as is are was were be been
being has have had do does did will would shall should can could may might must not no yes
this that these those it its he she they we you i me him her them us my your his their our
who whom which what when where why how all any each every both few many much more most other
some such only own same so than too very just also then there here into over under about after
before during between through above below up down out off again further once per via etc
name full first last father mother spouse guardian legal surname given date birth dob
nationality sex gender male female country code type passport number id issue issued expiry
place address present permanent phone mobile email contact objective summary profile personal
information details work experience experiences employment history career professional education
educational qualification qualifications academic background additional skills skill core key
technical soft strengths strength abilities languages language known speaking reading writing
hobbies hobby interests interest declaration references reference certificate certificates
certification certifications training courses course marksheet marks sheet subjects subject max
maximum obtained grade grades legend note total year years month months day days computer
literacy programme program institute society vocational national profit human resource
development organisation organization registered regd govt government act trust vide head
office controller examiner college road exchange chawani kachi jammu kashmir india indian
riyadh saudi arabia tel fax box page certify that mr mrs ms employed company cleared nothing
dues whatever request upon liability certified above true correct best knowledge given chance
service assure execute duties superior honest good communication creative self motivated track
record able team hard working willingness learn ability deal people diplomatically positive
attitude time management handling cash customer quality safety hygiene cleaning basic advanced
word excel power point internet java html tally net asp programming application fundamentals
diploma barista incharge coffee espresso drinks making sales invoice returns vouchers replenish
empty area display help achieve store targets maintain recorders related prepare board results
marksheet subject examination exam certificate certified institute college school university
degree bachelor master science arts commerce computer information technology software hardware
network database accounting finance marketing management office administration receptionist
""".split())


def _ocr_clean_noise_symbols(text):
    """Remove OCR-noise tokens containing symbols that never belong in normal CV text."""
    out = re.sub(r"\S*[\\^~`€£¥¤¢©®™«»\[\]{}<>]\S*", " ", str(text or ""))
    out = re.sub(r"\s+", " ", out).strip()
    return out


def _ocr_line_is_plausible(line_text, avg_conf):
    """Confidence + lexical sanity check used to drop Tesseract gibberish lines.

    Low-confidence OCR of Arabic with an English-only model produces nonsense
    Latin words with average confidence below ~55. Real low-confidence lines
    still contain common/domain words or look like plausible word forms.
    High-confidence Arabic-script lines are kept; low-confidence mixed lines
    are kept only when they still show a recognisable English label.
    """
    s = str(line_text or "").strip()
    if not s:
        return False
    alnum = sum(1 for c in s if c.isalnum())
    if alnum < 2:
        return False
    # Never discard an email line due to low OCR confidence: misread digits in
    # the local part still carry an '@' and must reach the redaction stage.
    if '@' in s and _find_emails_in_text(s):
        return True
    arabic_n = sum(1 for c in s if '\u0600' <= c <= '\u06FF')
    if arabic_n >= 2:
        if avg_conf >= 48:
            return True
        # Low-confidence Arabic output is often gibberish; keep it only when
        # the same line also carries a recognisable English label (bilingual
        # passport / certificate labels). Require a real word (3+ chars), not
        # short function words like "is"/"AM" that survive in random noise.
        tokens = re.findall(r"[A-Za-z]+", s)
        return any(len(t) >= 3 and t.lower() in _OCR_COMMON_WORDS for t in tokens)
    tokens = re.findall(r"[A-Za-z]+", s)
    if not tokens:
        return any(c.isdigit() for c in s) and avg_conf >= 25
    if avg_conf >= 55:
        return True
    if avg_conf < 22:
        return False
    if re.search(r"[\\^~`€£¥¤¢©®™«»\[\]{}<>|]", s):
        return False
    low = [t.lower() for t in tokens]
    suspicious = 0
    for tok in tokens:
        lt = tok.lower()
        if (len(lt) >= 3 and not re.search(r"[aeiouy]", lt)) or \
                re.search(r"[bcdfghjklmnpqrstvwxz]{4,}", lt):
            suspicious += 1
    if suspicious / float(len(tokens)) >= 0.5:
        return False
    known = 0
    for lt in low:
        if len(lt) < 2:
            continue
        if lt in _OCR_COMMON_WORDS:
            known += 1
        elif len(lt) >= 6 and re.search(r"(?:ing|tion|sion|ment|ness|ity|ous|ive|able|ible|ly)$", lt):
            known += 1
    digits = sum(1 for c in s if c.isdigit())
    if digits >= 4 and len(tokens) <= 3:
        return True
    if len(tokens) <= 3:
        if known >= 1 and (known / float(len(tokens)) >= 0.5 or avg_conf >= 45):
            return True
        return all(len(t) >= 3 for t in tokens) and suspicious == 0 and known >= 1
    return known >= 2 or (known / float(len(tokens))) >= 0.34


def _ocr_pytesseract(img_bytes):
    """Tier 1: Local PyTesseract OCR with Arabic language support.

    Tries the installed Arabic/English language set, crops blank scan borders,
    and falls back to PSM 6/11 when the default page-segmentation finds no text
    (photos/inserted documents inside a PDF page otherwise return empty OCR).
    Low-confidence gibberish lines are dropped using Tesseract confidences.
    """
    pyt = _get_pytesseract()
    if not pyt:
        return None
    try:
        img = _load_image_clean(img_bytes)
    except Exception:
        return None

    cropped_img, crop_off_x, crop_off_y = _crop_ocr_whitespace(img)
    work_img = cropped_img
    ocr_scale = 1.0
    try:
        cw, ch = cropped_img.size
        if cw > 0 and ch > 0 and cw < 1400:
            scale = 2.0
            if cw * ch * scale * scale > 14_000_000:
                scale = max(1.0, (14_000_000.0 / float(cw * ch)) ** 0.5)
            if scale > 1.05:
                resample = getattr(Image, "Resampling", Image).LANCZOS
                new_w = max(1, int(round(cw * scale)))
                new_h = max(1, int(round(ch * scale)))
                work_img = cropped_img.resize((new_w, new_h), resample)
                ocr_scale = new_w / float(cw)
    except Exception:
        work_img = cropped_img
        ocr_scale = 1.0
    langs = _get_tesseract_langs(pyt)
    if 'ara' in langs and 'eng' in langs:
        # English-first keeps Latin text/certificates crisp while Arabic script
        # is still recognised by the Arabic model on the same page.
        lang_candidates = ['eng+ara', 'eng', 'ara']
    elif 'ara' in langs:
        lang_candidates = ['ara', 'eng']
    else:
        lang_candidates = ['eng']

    best = None  # (data, text, score)
    best_score = -1

    def _alnum_count(text):
        return sum(1 for c in (text or "") if c.isalnum() or '\u0600' <= c <= '\u06FF')

    for lang in lang_candidates:
        for psm in (3, 6, 11):
            try:
                config = f"--psm {psm}"
                data = pyt.image_to_data(work_img, output_type=pyt.Output.DICT, lang=lang, config=config)
                text = pyt.image_to_string(work_img, lang=lang, config=config) or ""
            except Exception:
                continue
            alnum = _alnum_count(text)
            words_n = len([w for w in text.split() if any(ch.isalnum() for ch in w)])
            score = alnum + words_n * 2
            if score > best_score:
                best_score = score
                best = (data, text)
            if psm == 3 and alnum >= 80 and words_n >= 10:
                break
            if psm == 6 and alnum >= 40:
                break
        if best is not None and _alnum_count(best[1]) >= 80:
            break

    if best is None or not (best[1] or "").strip():
        return None
    data, text = best

    words = []
    # Group words by (block, par, line) so we can reconstruct full line text
    # and use per-line confidence to discard OCR gibberish.
    line_groups = {}
    line_order = []
    n_items = len(data.get('text', []))
    for i in range(n_items):
        t_word = (data['text'][i] or '').strip()
        if not t_word:
            continue
        block = data['block_num'][i]
        par = data['par_num'][i]
        line_num = data['line_num'][i]
        key = (block, par, line_num)
        if key not in line_groups:
            line_groups[key] = []
            line_order.append(key)
        try:
            conf_val = float(data['conf'][i])
        except Exception:
            conf_val = -1.0
        # Map word box from the (possibly upscaled + whitespace-cropped) OCR
        # image back to original input-image pixel coordinates.
        raw_left = int(data['left'][i])
        raw_top = int(data['top'][i])
        raw_w = int(data['width'][i])
        raw_h = int(data['height'][i])
        mapped_left = int(round(raw_left / ocr_scale)) + crop_off_x
        mapped_top = int(round(raw_top / ocr_scale)) + crop_off_y
        mapped_right = int(round((raw_left + raw_w) / ocr_scale)) + crop_off_x
        mapped_bottom = int(round((raw_top + raw_h) / ocr_scale)) + crop_off_y
        line_groups[key].append({
            'text': t_word,
            'left': mapped_left,
            'top': mapped_top,
            'width': max(1, mapped_right - mapped_left),
            'height': max(1, mapped_bottom - mapped_top),
            'conf': conf_val,
        })

    kept_lines = []
    for key in line_order:
        wlist = line_groups[key]
        raw_line = ' '.join(w['text'] for w in wlist)
        cleaned_line = _ocr_clean_noise_symbols(raw_line)
        if not cleaned_line:
            continue
        confs = [w['conf'] for w in wlist if w.get('conf', -1) >= 0]
        avg_conf = (sum(confs) / float(len(confs))) if confs else 0.0
        if not _ocr_line_is_plausible(cleaned_line, avg_conf):
            continue
        # Keep cleaned symbol-free words; attach full line text for overlays
        clean_parts = cleaned_line.split()
        # If stripping noise tokens changed the line, rebuild its word entries
        # proportionally from the cleaned text (coordinates fall back to the
        # first/last word span of the original line).
        if len(clean_parts) == len(wlist):
            kept_wlist = wlist
        else:
            kept_wlist = []
            base_left = min(w['left'] for w in wlist)
            base_top = min(w['top'] for w in wlist)
            for part in clean_parts:
                kept_wlist.append({
                    'text': part,
                    'left': base_left,
                    'top': base_top,
                    'width': max(w['width'] for w in wlist),
                    'height': max(w['height'] for w in wlist),
                    'conf': avg_conf,
                })
        for w in kept_wlist:
            w['line'] = cleaned_line
            words.append(w)
        kept_lines.append(cleaned_line)

    final_text = "\n".join(kept_lines).strip()
    if not final_text:
        return None
    return {'text': final_text, 'words': words}

def _ocr_space(img_bytes, filename="cv_img.jpg"):
    """Tier 2: OCR.space Free High-Accuracy API with Word Bounding Boxes."""
    import requests
    keys = ["K87899142388957", "helloworld"]
    for key in keys:
        try:
            payload = {
                'apikey': key,
                'language': 'ara',
                'isOverlayRequired': True,
                'detectOrientation': True,
                'scale': True,
                'OCREngine': 2
            }
            files = {'file': (filename, img_bytes, 'image/jpeg')}
            res = requests.post('https://api.ocr.space/parse/image', files=files, data=payload, timeout=12)
            if res.status_code == 200:
                d = res.json()
                if not d.get('IsErroredOnProcessing') and d.get('ParsedResults'):
                    p0 = d['ParsedResults'][0]
                    full_text = p0.get('ParsedText', '')
                    overlay = p0.get('TextOverlay', {})
                    lines = overlay.get('Lines', [])
                    words = []
                    for l in lines:
                        l_txt = l.get('LineText', '')
                        for w in l.get('Words', []):
                            words.append({
                                'text': w.get('WordText', ''),
                                'left': int(w.get('Left', 0)),
                                'top': int(w.get('Top', 0)),
                                'width': int(w.get('Width', 0)),
                                'height': int(w.get('Height', 0)),
                                'line': l_txt
                            })
                    if full_text.strip():
                        return {'text': full_text, 'words': words}
        except Exception:
            continue
    return None

def _ocr_google_vision(img_bytes):
    """Tier 3: Google Cloud Vision API using local credentials.json if enabled."""
    try:
        from google.oauth2 import service_account
        import google.auth.transport.requests
        import requests
        creds_path = os.path.join(BASE_DIR, "credentials.json")
        if not os.path.exists(creds_path):
            return None
        scopes = ['https://www.googleapis.com/auth/cloud-vision']
        creds = service_account.Credentials.from_service_account_file(creds_path, scopes=scopes)
        req = google.auth.transport.requests.Request()
        creds.refresh(req)
        b64 = base64.b64encode(img_bytes).decode('utf-8')
        res = requests.post(
            "https://vision.googleapis.com/v1/images:annotate",
            headers={"Authorization": f"Bearer {creds.token}", "Content-Type": "application/json"},
            json={"requests": [{"image": {"content": b64}, "features": [{"type": "TEXT_DETECTION"}]}]},
            timeout=10
        )
        if res.status_code == 200:
            data = res.json()
            ann = data.get('responses', [{}])[0].get('textAnnotations', [])
            if ann:
                full_text = ann[0].get('description', '')
                words = []
                for a in ann[1:]:
                    verts = a.get('boundingPoly', {}).get('vertices', [])
                    if len(verts) >= 4:
                        xs = [v.get('x', 0) for v in verts]
                        ys = [v.get('y', 0) for v in verts]
                        l = min(xs); t = min(ys)
                        w = max(xs) - l; h = max(ys) - t
                        words.append({
                            'text': a.get('description', ''),
                            'left': int(l), 'top': int(t), 'width': int(w), 'height': int(h),
                            'line': a.get('description', '')
                        })
                return {'text': full_text, 'words': words}
    except Exception:
        pass
    return None

def extract_text_and_boxes_from_image(img_bytes, filename="cv.jpg"):
    """Multi-tier OCR pipeline for images with Arabic language support."""
    res = _ocr_pytesseract(img_bytes)
    if res and res.get('text', '').strip():
        return res
    res = _ocr_space(img_bytes, filename)
    if res and res.get('text', '').strip():
        return res
    res = _ocr_google_vision(img_bytes)
    if res and res.get('text', '').strip():
        return res
    # All OCR tiers failed or returned empty — flag for UI warning
    try:
        import streamlit as st
        st.session_state['cv_ocr_arabic_failed'] = True
    except Exception:
        pass
    return {'text': '', 'words': []}

def redact_image_sensitive_data(img_bytes, sensitive_boxes, file_ext="jpg"):
    """
    Mask sensitive bounding boxes on image cleanly with matching background color.
    Returns: (cleaned_image_bytes, cleaned_pdf_bytes)
    """
    img = _load_image_clean(img_bytes)
    draw = ImageDraw.Draw(img)
    img_w, img_h = img.size

    for box in sensitive_boxes:
        left = max(0, int(box.get('left', 0)) - 4)
        top = max(0, int(box.get('top', 0)) - 3)
        right = min(img_w, int(box.get('left', 0) + box.get('width', 0)) + 4)
        bottom = min(img_h, int(box.get('top', 0) + box.get('height', 0)) + 3)

        if right <= left or bottom <= top:
            continue

        bg_color = (255, 255, 255)
        try:
            # Sample color from the edge to blend with original background
            sample_x = max(0, left - 6)
            sample_y = max(0, min(img_h - 1, top + (bottom - top) // 2))
            c = img.getpixel((sample_x, sample_y))
            if isinstance(c, tuple):
                bg_color = c[:3]
            elif isinstance(c, int):
                bg_color = (c, c, c)
        except Exception:
            bg_color = (255, 255, 255)

        draw.rectangle([left, top, right, bottom], fill=bg_color)

    # Output as Image bytes
    img_out = io.BytesIO()
    if file_ext.lower() in ['png', 'webp']:
        img.save(img_out, format='PNG')
    else:
        img.convert('RGB').save(img_out, format='JPEG', quality=95)
    cleaned_img_bytes = img_out.getvalue()

    # Output as PDF bytes (wraps clean image inside crisp PDF document)
    pdf_out = io.BytesIO()
    img.convert('RGB').save(pdf_out, format='PDF', quality=95)
    cleaned_pdf_bytes = pdf_out.getvalue()

    return cleaned_img_bytes, cleaned_pdf_bytes


def _clean_image_frames_all(img_bytes, boxes_per_frame, manual_kw=""):
    """
    Clean EVERY frame/page of a multi-page image (e.g. multi-page TIFF):
    redact sensitive boxes on each frame with that frame's own OCR boxes.

    Returns: (first_page_png_bytes, pdf_bytes_with_all_pages,
              phones_found_set, emails_found_set, labels_found_set)
    """
    frames = _image_all_frames(img_bytes)
    cleaned_frames = []
    phones_found = set()
    emails_found = set()
    labels_found = set()

    manual_keywords = [k.strip() for k in re.split(r'[,\s]+', (manual_kw or "").strip()) if k.strip()]

    for frame_idx, frame in enumerate(frames):
        boxes = boxes_per_frame[frame_idx] if frame_idx < len(boxes_per_frame) else []

        frame_buf = io.BytesIO()
        frame.convert("RGB").save(frame_buf, format="PNG")
        frame_png = frame_buf.getvalue()

        sensitive_boxes, phones_found_p, emails_found_p = _detect_sensitive_boxes_from_ocr_words(boxes)
        phones_found.update(phones_found_p)
        emails_found.update(emails_found_p)
        for w in boxes:
            txt = w.get('text', '')
            if any(re.search(lab, txt, re.IGNORECASE) for lab in LABEL_PATTERNS):
                labels_found.add(txt.strip())

        # Manual keywords (same behaviour as the single-image cleaning path)
        for kw in manual_keywords:
            for w in boxes:
                if kw.lower() in w.get('text', '').lower() or kw.lower() in w.get('line', '').lower():
                    if w not in sensitive_boxes:
                        sensitive_boxes.append(w)
                    if any(ch.isdigit() for ch in kw):
                        phones_found.add(kw)
                    elif '@' in kw:
                        emails_found.add(kw)

        cleaned_png_bytes, _cleaned_pdf = redact_image_sensitive_data(frame_png, sensitive_boxes, file_ext="png")
        cleaned_frames.append(Image.open(io.BytesIO(cleaned_png_bytes)).convert("RGB"))

    png_list, pdf_bytes = _pil_images_to_png_list_and_pdf(cleaned_frames)
    return (png_list[0] if png_list else b""), pdf_bytes, phones_found, emails_found, labels_found


# --- Main UI Function ---

def render_cv_privacy_cleaner_content():
    """CV Privacy Cleaner: Fully handles both PDF documents and all image files."""
    lang = st.session_state.lang
    is_ar = lang == 'ar'

    st.title("🔒 " + t("cv_privacy_title", lang))
    st.markdown(t("cv_privacy_desc", lang))
    st.divider()

    st.info("ℹ️ " + ("هذا القسم يدعم تنظيف ملفات PDF وجميع أنواع الصور (JPG, PNG, JPEG, WEBP, BMP) بالإضافة إلى ملفات وورد (DOCX) التي يتم تحويلها إلى PDF. يتم حذف أرقام الهواتف والإيميلات مع الحفاظ على التنسيق الأصلي والتصميم بالكامل، ويمكن عرض السيرة على ورقة الشركة (الخلفية المؤسسية)." if is_ar else "This tool supports PDF files and all image formats (JPG, PNG, JPEG, WEBP, BMP) plus Word files (DOCX) which are converted to PDF. Phone numbers and email addresses are cleanly removed while preserving original format and design, and the CV can be displayed on the company letterhead background."))
    if not FITZ_AVAILABLE:
        st.warning("⚠️ " + ("PyMuPDF (fitz) غير مثبت في هذه البيئة، لذا تنظيف PDF الذي يحافظ على التنسيق غير متوفر. يرجى استخدام تنظيف الصور أو تنظيف النص فقط." if is_ar else "PyMuPDF (fitz) is not installed in this environment."))

    # Background uploader section
    has_background = _render_background_uploader(is_ar)

    st.divider()

    # Clear the CV uploader widget selection after "Clear & Start Fresh"
    # (widget state can only be removed before the widget is instantiated).
    if st.session_state.pop('cv_reset_main_uploader', False):
        st.session_state.pop('cv_main_uploader', None)

    # File uploader supporting PDF and ALL image formats
    uploaded_file = st.file_uploader(
        t("cv_upload_label", lang),
        type=["pdf"] + IMAGE_EXTS + DOC_EXTS,
        help=t("cv_upload_help", lang),
        key="cv_main_uploader"
    )

    # When the CV uploader is cleared ("×"), drop all cached CV results so a
    # previous CV's shape/text/photo can never leak into the next CV.
    if uploaded_file is None and st.session_state.get('cv_active_signature'):
        _cv_clear_cv_state()
        st.rerun()

    if uploaded_file is not None:
        file_ext = uploaded_file.name.split('.')[-1].lower() if '.' in uploaded_file.name else ''
        is_pdf = file_ext == "pdf"
        is_image = file_ext in IMAGE_EXTS
        is_doc = file_ext in DOC_EXTS
        raw_bytes = uploaded_file.getvalue()

        # Clear ALL CV-derived state whenever the actual uploaded CV changes
        # (including a same-name re-upload with different content). The letterhead
        # background in BG_KEYS is never touched.
        cv_signature = (uploaded_file.name, hashlib.sha1(raw_bytes).hexdigest())
        if st.session_state.get('cv_active_signature') != cv_signature:
            _cv_clear_cv_state()
            st.session_state.cv_last_file_name = uploaded_file.name
            st.session_state.cv_file_ext = file_ext
            st.session_state.cv_file_name = uploaded_file.name
            st.session_state.cv_active_signature = cv_signature

        # Make the source bytes strictly match the currently uploaded file type:
        # never keep a stale PDF/image source from a previous CV alongside the new one.
        if is_pdf:
            st.session_state.cv_pdf_bytes = raw_bytes
            st.session_state.pop('cv_image_bytes', None)
            st.session_state.cv_is_pdf = True
        elif is_image:
            st.session_state.cv_image_bytes = raw_bytes
            st.session_state.pop('cv_pdf_bytes', None)
            st.session_state.cv_is_pdf = False
        elif is_doc:
            # Converted PDF (if available) is cached in cv_pdf_bytes until the CV changes.
            st.session_state.pop('cv_image_bytes', None)
            st.session_state.cv_is_pdf = bool(st.session_state.get('cv_pdf_bytes'))

        # Convert Word (.doc / .docx) to PDF so it can be cleaned & merged like a normal CV PDF
        if is_doc and 'cv_pdf_bytes' not in st.session_state:
            if not DOCX_AVAILABLE:
                st.error(
                    "مكتبة python-docx غير مثبتة على السيرفر، لا يمكن معالجة ملفات وورد (.docx). "
                    "يرجى تثبيت المكتبة أو رفع الملف كملف PDF أو صورة." if is_ar else
                    "python-docx library is not installed on the server, cannot process Word files (.docx). "
                    "Please install the library or upload the file as PDF or image."
                )
            else:
                with st.spinner("جاري تحويل ملف وورد إلى PDF..." if is_ar else "Converting Word file to PDF..."):
                    conv_pdf_bytes, conv_text, convertible = doc_to_pdf(raw_bytes, uploaded_file.name)
                    if convertible and conv_pdf_bytes:
                        st.session_state.cv_pdf_bytes = conv_pdf_bytes
                        st.session_state.cv_original_text = conv_text
                        st.session_state.cv_is_pdf = True  # Mark as PDF for subsequent reruns
                        st.success("✅ " + ("تم تحويل ملف وورد إلى PDF بنجاح!" if is_ar else "Word file converted to PDF successfully!"))
                    else:
                        if uploaded_file.name.lower().endswith(".doc"):
                            st.error(
                                "ملفات وورد القديمة (.doc) تتطلب تحويلها إلى صيغة .docx أولاً. "
                                "يرجى فتح الملف في وورد وحفظه كملف Word (.docx) ثم إعادة رفعه." if is_ar else
                                "Legacy Word (.doc) files require saving as .docx first. "
                                "Please open the file in Word and save it as Word (.docx), then re-upload."
                            )
                        else:
                            st.error("فشل تحويل ملف وورد إلى PDF" if is_ar else "Failed to convert Word file to PDF")

        # Derive the processing type strictly from the current upload (or its
        # Word->PDF conversion), never from a stale flag left by a previous CV.
        is_pdf = bool(st.session_state.get('cv_is_pdf', False))

        col1, col2 = st.columns(2)

        with col1:
            st.subheader("📄 " + (t("cv_original_text", lang)))

            if is_pdf:
                try:
                    # Use cv_pdf_bytes from session state (works for both direct PDF uploads and Word-converted PDFs)
                    pdf_source = st.session_state.get('cv_pdf_bytes', raw_bytes)
                    if 'cv_original_text' not in st.session_state:
                        pdf_text = extract_text_from_pdf(io.BytesIO(pdf_source))
                        if not (pdf_text or "").strip():
                            # Scanned/image PDF with no text layer: OCR ALL pages.
                            with st.spinner("جارٍ استخراج النص من جميع صفحات السيرة (OCR)..." if is_ar else "Extracting text from all CV pages (OCR)..."):
                                ocr_lines = extract_cv_text_lines(pdf_source, is_pdf=True)
                            pdf_text = "\n".join(ocr_lines)
                        st.session_state.cv_original_text = pdf_text
                    st.text_area("PDF Content", st.session_state.get('cv_original_text', ''), height=400, key="cv_original_pdf")

                    # Visual preview of ALL pages (works for PDF uploads and docx→PDF conversions)
                    if FITZ_AVAILABLE and 'cv_pdf_bytes' in st.session_state:
                        preview_pngs = _pdf_all_pages_to_png_bytes(st.session_state.cv_pdf_bytes, dpi=100)
                        total_pages = len(preview_pngs)
                        if total_pages > 1:
                            st.caption("📄 " + (f"عدد صفحات السيرة: {total_pages} — يتم عرض جميع الصفحات" if is_ar else f"CV pages: {total_pages} — showing all pages"))
                        for _page_idx, _page_png in enumerate(preview_pngs):
                            if total_pages > 1:
                                _caption = (f"صفحة {_page_idx + 1} من {total_pages}" if is_ar else f"Page {_page_idx + 1} of {total_pages}")
                            else:
                                _caption = ("معاينة السيرة الذاتية" if is_ar else "CV preview")
                            st.image(
                                _page_png,
                                caption=_caption,
                                use_container_width=True,
                            )
                except Exception as e:
                    st.error(t("cv_error", lang) + ": " + str(e))
            elif is_image:
                # Show every frame/page (multi-page TIFF → all pages, not just the first)
                _img_frame_count = _image_frame_count(raw_bytes)
                if _img_frame_count > 1:
                    st.caption("📄 " + (f"عدد صفحات الصورة: {_img_frame_count} — يتم عرض جميع الصفحات" if is_ar else f"Image pages: {_img_frame_count} — showing all pages"))
                    for _frame_idx, _frame_img in enumerate(_image_all_frames(raw_bytes)):
                        _frame_buf = io.BytesIO()
                        _frame_img.convert("RGB").save(_frame_buf, format="PNG")
                        st.image(
                            _frame_buf.getvalue(),
                            caption=(f"صفحة {_frame_idx + 1} من {_img_frame_count}" if is_ar else f"Page {_frame_idx + 1} of {_img_frame_count}"),
                            use_container_width=True,
                        )
                else:
                    st.image(raw_bytes, caption=uploaded_file.name, use_container_width=True)

                # Run OCR extraction once per image (every frame/page for multi-page images)
                if 'cv_ocr_done' not in st.session_state:
                    with st.spinner("جارٍ تحليل الصورة واستخراج النص... " if is_ar else "Analyzing image and extracting text..."):
                        if _img_frame_count > 1:
                            _all_frame_texts = []
                            _boxes_per_frame = []
                            for _fi, _fimg in enumerate(_image_all_frames(raw_bytes)):
                                _fbuf = io.BytesIO()
                                _fimg.convert("RGB").save(_fbuf, format="PNG")
                                _odata = extract_text_and_boxes_from_image(_fbuf.getvalue(), f"{uploaded_file.name}__page{_fi + 1}.png")
                                _all_frame_texts.append(_odata.get('text', ''))
                                _boxes_per_frame.append(_odata.get('words', []))
                            st.session_state.cv_original_text = "\n".join(_all_frame_texts)
                            st.session_state.cv_image_boxes = _boxes_per_frame[0] if _boxes_per_frame else []
                            st.session_state.cv_image_boxes_per_frame = _boxes_per_frame
                        else:
                            ocr_data = extract_text_and_boxes_from_image(raw_bytes, uploaded_file.name)
                            st.session_state.cv_original_text = ocr_data.get('text', '')
                            st.session_state.cv_image_boxes = ocr_data.get('words', [])
                        st.session_state.cv_ocr_done = True

                    # Show warning if Arabic OCR failed across all tiers
                    if st.session_state.get('cv_ocr_arabic_failed'):
                        st.warning(
                            "⚠️ " + ("فشل التعرف على النص العربي في جميع مستويات OCR (pytesseract، OCR.space، Google Vision). "
                                   "تأكد من تثبيت حزمة اللغة العربية لـ Tesseract (tesseract-ocr-ara) على السيرفر." if is_ar else
                                   "Arabic OCR failed across all tiers (pytesseract, OCR.space, Google Vision). "
                                   "Please install the Arabic language pack for Tesseract (tesseract-ocr-ara) on the server.")
                        )

                # Pre-detect sensitive items in extracted text
                extracted_txt = st.session_state.get('cv_original_text', '')
                if extracted_txt.strip():
                    with st.expander("📝 " + ("النص المستخرج من الصورة" if is_ar else "Extracted Image Text"), expanded=False):
                        st.text_area("OCR Text", extracted_txt, height=220, key="cv_original_ocr", disabled=True)

                    _, pre_phones, pre_emails, _ = remove_emails_and_phones_from_text(extracted_txt)
                    st.session_state.cv_detected_phones = pre_phones
                    st.session_state.cv_detected_emails = pre_emails

                    if pre_phones or pre_emails:
                        details = []
                        if pre_phones:
                            details.append(f"📞 {len(pre_phones)} " + ("هاتف" if is_ar else "phones"))
                        if pre_emails:
                            details.append(f"✉️ {len(pre_emails)} " + ("إيميل" if is_ar else "emails"))
                        st.warning("⚠️ " + ("تم رصد بيانات حساسة بالصورة: " if is_ar else "Sensitive data detected: ") + " | ".join(details))
                    else:
                        st.info("ℹ️ " + ("تم استخراج النص من الصورة بنجاح." if is_ar else "Text extracted successfully."))
                else:
                    st.info("ℹ️ " + ("الصورة جاهزة للتنظيف. اضغط على زر 'تنظيف الملف' باليسار لتنظيفها وتحميلها بصيغة صورة أو PDF." if is_ar else "Image ready for cleaning. Click Clean File to process."))

                # Optional custom keyword mask
                with st.expander("🛠️ " + ("حذف كلمات أو أرقام إضافية يدوياً (اختياري)" if is_ar else "Manual removal options (optional)"), expanded=False):
                    st.text_input(
                        "أدخل أي رقم هاتف أو إيميل إضافي ترغب بحذفه من الصورة" if is_ar else "Enter phone or email to redact",
                        key="cv_manual_custom_input",
                        placeholder="+9665... أو user@gmail.com"
                    )

        with col2:
            st.subheader("✨ " + (t("cv_cleaned_text", lang)))

            # Clear / Reset button
            if st.button("🗑️ " + ("مسح البيانات وبدء جديد" if is_ar else "Clear & Start Fresh"), width='stretch', key="cv_clear_btn"):
                try:
                    _cv_fn = st.session_state.get('cv_file_name', '') or ''
                    track_current_action(
                        "cv_privacy_clear",
                        summary_ar=f"مسح بيانات منظف السيرة والبدء من جديد" + (f" (الملف السابق: {_cv_fn})" if _cv_fn else ""),
                        summary_en=f"Cleared CV cleaner data and started fresh" + (f" (previous file: {_cv_fn})" if _cv_fn else ""),
                        target=_cv_fn or "منظف السيرة الذاتية",
                        details={"filename": _cv_fn},
                        page_override="cv_privacy",
                    )
                except Exception:
                    pass
                _cv_clear_cv_state()
                st.session_state.cv_reset_main_uploader = True
                st.rerun()

            # Clean File Button
            _cv_clean_clicked = st.button(t("cv_clean_btn", lang), type="primary", width='stretch', key="cv_clean_btn")
            if _cv_clean_clicked:
                if is_pdf and 'cv_pdf_bytes' in st.session_state:
                    if not FITZ_AVAILABLE:
                        st.error("مكتبة PyMuPDF (fitz) غير مثبتة في هذه البيئة، لذا التنظيف الذي يحفظ تنسيق PDF غير متاح." if is_ar else "PyMuPDF (fitz) is not installed in this environment.")
                    else:
                        try:
                            cleaned_pdf_bytes, email_count, phone_count = clean_pdf_preserve_format(st.session_state.cv_pdf_bytes)
                            st.session_state.cv_cleaned_pdf_bytes = cleaned_pdf_bytes
                            st.session_state.cv_emails_count = email_count
                            st.session_state.cv_phones_count = phone_count
                            c_txt, _, _, l_found = remove_emails_and_phones_from_text(st.session_state.get('cv_original_text', ''))
                            st.session_state.cv_cleaned_text = c_txt
                            st.session_state.cv_labels_count = len(l_found)
                            if email_count > 0 or phone_count > 0:
                                st.success(t("cv_cleaned_success", lang))
                            else:
                                st.info("ℹ️ " + ("لم يتم العثور على أرقام هواتف أو إيميلات في الملف" if is_ar else "No phone numbers or emails found in the file"))
                        except Exception as e:
                            st.error("خطأ في تنظيف PDF: " + str(e) if is_ar else "Error cleaning PDF: " + str(e))

                elif is_image and 'cv_image_bytes' in st.session_state:
                    try:
                        _boxes_per_frame = st.session_state.get('cv_image_boxes_per_frame') or []
                        if len(_boxes_per_frame) > 1:
                            # Multi-page image (e.g. TIFF): clean EVERY frame/page with its own OCR boxes.
                            _m_first_png, _m_pdf, _m_phones, _m_emails, _m_labels = _clean_image_frames_all(
                                st.session_state.cv_image_bytes, _boxes_per_frame,
                                manual_kw=st.session_state.get('cv_manual_custom_input', ''),
                            )
                            st.session_state.cv_cleaned_image_bytes = _m_first_png
                            st.session_state.cv_cleaned_pdf_bytes = _m_pdf
                            _c_txt, _p_l, _e_l, _l_l = remove_emails_and_phones_from_text(st.session_state.get('cv_original_text', ''))
                            st.session_state.cv_cleaned_text = _c_txt
                            st.session_state.cv_phones_count = len(set(_m_phones) | set(_p_l))
                            st.session_state.cv_emails_count = len(set(_m_emails) | set(_e_l))
                            st.session_state.cv_labels_count = len(set(_m_labels) | set(_l_l))
                            if st.session_state.cv_phones_count > 0 or st.session_state.cv_emails_count > 0:
                                st.success(t("cv_cleaned_success", lang))
                            else:
                                st.info("ℹ️ " + ("لم يتم العثور على أرقام هواتف أو إيميلات في الملف" if is_ar else "No phone numbers or emails found in the file"))
                        else:
                            img_bytes = st.session_state.cv_image_bytes
                            boxes = st.session_state.get('cv_image_boxes', [])
                            orig_text = st.session_state.get('cv_original_text', '')
                            known_phones = st.session_state.get('cv_detected_phones', [])
                            known_emails = st.session_state.get('cv_detected_emails', [])

                            manual_kw = st.session_state.get('cv_manual_custom_input', '').strip()
                            sensitive_boxes, phones_found, emails_found = _detect_sensitive_boxes_from_ocr_words(
                                boxes, known_phones=known_phones, known_emails=known_emails,
                                manual_kw=manual_kw
                            )
                            labels_found = []

                            # Clean image and generate both Image and PDF outputs
                            cleaned_img, cleaned_pdf = redact_image_sensitive_data(
                                img_bytes, sensitive_boxes, file_ext=file_ext
                            )

                            st.session_state.cv_cleaned_image_bytes = cleaned_img
                            st.session_state.cv_cleaned_pdf_bytes = cleaned_pdf

                            c_txt, p_l, e_l, l_l = remove_emails_and_phones_from_text(orig_text)
                            st.session_state.cv_cleaned_text = c_txt
                            phones_found.extend(p_l)
                            emails_found.extend(e_l)
                            labels_found.extend(l_l)

                            st.session_state.cv_phones_count = len(set(phones_found))
                            st.session_state.cv_emails_count = len(set(emails_found))
                            st.session_state.cv_labels_count = len(set(labels_found))

                            if st.session_state.cv_phones_count > 0 or st.session_state.cv_emails_count > 0:
                                st.success(t("cv_cleaned_success", lang))
                            else:
                                st.info("ℹ️ " + ("لم يتم العثور على أرقام هواتف أو إيميلات في الملف" if is_ar else "No phone numbers or emails found in the file"))
                    except Exception as e:
                        st.error(f"خطأ أثناء تنظيف الصورة: {str(e)}" if is_ar else f"Error cleaning image: {str(e)}")

                elif 'cv_original_text' in st.session_state:
                    cleaned_text, phones, emails, labels = remove_emails_and_phones_from_text(st.session_state.cv_original_text)
                    st.session_state.cv_cleaned_text = cleaned_text
                    st.session_state.cv_phones_count = len(phones)
                    st.session_state.cv_emails_count = len(emails)
                    st.session_state.cv_labels_count = len(labels)
                    if len(phones) > 0 or len(emails) > 0:
                        st.success(t("cv_cleaned_success", lang))
                    else:
                        st.info("ℹ️ " + ("لم يتم العثور على أرقام هواتف أو إيميلات في الملف" if is_ar else "No phone numbers or emails found in the file"))
                else:
                    st.warning("الرجاء رفع ملف أولاً" if is_ar else "Please upload a file first")

            if _cv_clean_clicked:
                try:
                    _cv_fn = st.session_state.get('cv_file_name', '') or ''
                    _ph_cnt = int(st.session_state.get('cv_phones_count', 0) or 0)
                    _em_cnt = int(st.session_state.get('cv_emails_count', 0) or 0)
                    _lb_cnt = int(st.session_state.get('cv_labels_count', 0) or 0)
                    track_current_action(
                        "cv_privacy_clean",
                        summary_ar=f"تنظيف سيرة ذاتية: {_cv_fn or 'ملف'} — أرقام محذوفة: {_ph_cnt} — إيميلات: {_em_cnt} — تسميات: {_lb_cnt}",
                        summary_en=f"Cleaned CV: {_cv_fn or 'file'} — phones removed: {_ph_cnt} — emails: {_em_cnt} — labels: {_lb_cnt}",
                        target=_cv_fn or "CV",
                        details={
                            "filename": _cv_fn, "file_ext": file_ext,
                            "phones_removed": _ph_cnt, "emails_removed": _em_cnt, "labels_removed": _lb_cnt,
                        },
                        page_override="cv_privacy",
                    )
                except Exception:
                    pass

            # --- Display Results & Download Options ---
            if 'cv_cleaned_image_bytes' in st.session_state:
                # Multi-page image (e.g. TIFF): preview EVERY cleaned page
                _cleaned_pdf_for_preview = st.session_state.get('cv_cleaned_pdf_bytes')
                _cleaned_page_count = _pdf_page_count(_cleaned_pdf_for_preview) if (_cleaned_pdf_for_preview and FITZ_AVAILABLE) else 0
                if _cleaned_page_count > 1:
                    st.caption("📄 " + (f"عدد صفحات السيرة المنظفة: {_cleaned_page_count} — يتم عرض جميع الصفحات" if is_ar else f"Cleaned CV pages: {_cleaned_page_count} — showing all pages"))
                    for _ci_idx, _ci_png in enumerate(_pdf_all_pages_to_png_bytes(_cleaned_pdf_for_preview, dpi=100)):
                        st.image(_ci_png, caption=(f"صفحة {_ci_idx + 1} من {_cleaned_page_count} بعد التنظيف" if is_ar else f"Cleaned page {_ci_idx + 1} of {_cleaned_page_count}"), use_container_width=True)
                else:
                    st.image(st.session_state.cv_cleaned_image_bytes, caption="معاينة الصورة بعد التنظيف" if is_ar else "Cleaned Image Preview", use_container_width=True)

                # Stats metrics
                c_stats1, c_stats2, c_stats3 = st.columns(3)
                with c_stats1:
                    st.metric(t("cv_phones_removed", lang), st.session_state.get('cv_phones_count', 0))
                with c_stats2:
                    st.metric(t("cv_emails_removed", lang), st.session_state.get('cv_emails_count', 0))
                with c_stats3:
                    st.metric("التسميات المحذوفة" if is_ar else "Labels removed", st.session_state.get('cv_labels_count', 0))

                # Download Buttons
                d_col1, d_col2 = st.columns(2)
                with d_col1:
                    clean_img_fn = "cleaned_" + st.session_state.get('cv_file_name', 'cv.jpg')
                    mime_typ = f"image/{file_ext if file_ext in ['png', 'webp', 'bmp'] else 'jpeg'}"
                    if st.download_button(
                        label="⬇️ " + ("تحميل الصورة بعد التنظيف" if is_ar else "Download Cleaned Image"),
                        data=st.session_state.cv_cleaned_image_bytes,
                        file_name=clean_img_fn,
                        mime=mime_typ,
                        width='stretch',
                        key="cv_dl_clean_img"
                    ):
                        try:
                            track_current_action(
                                "download_cv",
                                summary_ar=f"تحميل صورة السيرة الذاتية بعد التنظيف: {clean_img_fn}",
                                summary_en=f"Downloaded cleaned CV image: {clean_img_fn}",
                                target=clean_img_fn,
                                details={"filename": clean_img_fn, "kind": "cleaned_image"},
                                page_override="cv_privacy",
                            )
                        except Exception:
                            pass
                with d_col2:
                    base_raw = os.path.splitext(st.session_state.get('cv_file_name', 'cv'))[0]
                    clean_pdf_fn = f"cleaned_{base_raw}.pdf"
                    if st.download_button(
                        label="⬇️ " + ("تحميل كملف PDF" if is_ar else "Download as PDF"),
                        data=st.session_state.cv_cleaned_pdf_bytes,
                        file_name=clean_pdf_fn,
                        mime="application/pdf",
                        width='stretch',
                        key="cv_dl_clean_img_pdf"
                    ):
                        try:
                            track_current_action(
                                "download_cv",
                                summary_ar=f"تحميل السيرة الذاتية بعد التنظيف (PDF): {clean_pdf_fn}",
                                summary_en=f"Downloaded cleaned CV (PDF): {clean_pdf_fn}",
                                target=clean_pdf_fn,
                                details={"filename": clean_pdf_fn, "kind": "cleaned_pdf"},
                                page_override="cv_privacy",
                            )
                        except Exception:
                            pass

                if st.session_state.get('cv_cleaned_text'):
                    with st.expander("📄 " + ("النص بعد التنظيف" if is_ar else "Cleaned Text Preview")):
                        st.text_area("Cleaned Text", st.session_state.cv_cleaned_text, height=200, key="cv_clean_txt_prev", disabled=True)
                        _clean_txt_fn = f"cleaned_{base_raw}.txt"
                        if st.download_button(
                            label="⬇️ " + ("تحميل النص المنظف (.txt)" if is_ar else "Download Text (.txt)"),
                            data=st.session_state.cv_cleaned_text.encode('utf-8'),
                            file_name=_clean_txt_fn,
                            mime="text/plain",
                            width='stretch',
                            key="cv_dl_clean_txt_from_img"
                        ):
                            try:
                                track_current_action(
                                    "download_cv",
                                    summary_ar=f"تحميل النص المنظف للسيرة الذاتية: {_clean_txt_fn}",
                                    summary_en=f"Downloaded cleaned CV text: {_clean_txt_fn}",
                                    target=_clean_txt_fn,
                                    details={"filename": _clean_txt_fn, "kind": "cleaned_txt"},
                                    page_override="cv_privacy",
                                )
                            except Exception:
                                pass

            elif 'cv_cleaned_pdf_bytes' in st.session_state and is_pdf:
                clean_filename = "cleaned_" + st.session_state.get('cv_file_name', 'cv.pdf')
                if st.download_button(
                    label="⬇️ " + t("cv_download_btn", lang),
                    data=st.session_state.cv_cleaned_pdf_bytes,
                    file_name=clean_filename,
                    mime="application/pdf",
                    width='stretch',
                    key="cv_download_cleaned_pdf"
                ):
                    try:
                        track_current_action(
                            "download_cv",
                            summary_ar=f"تحميل السيرة الذاتية بعد التنظيف (PDF): {clean_filename}",
                            summary_en=f"Downloaded cleaned CV (PDF): {clean_filename}",
                            target=clean_filename,
                            details={"filename": clean_filename, "kind": "cleaned_pdf"},
                            page_override="cv_privacy",
                        )
                    except Exception:
                        pass
                st.info("ℹ️ " + ("تم حفظ PDF مع الحفاظ على الصور والتنسيق الأصلي. الإيميلات وأرقام الهواتف محذوفة." if is_ar else "PDF saved preserving images and original format. Emails and phone numbers removed."))

                # Visual preview of ALL pages of the cleaned PDF
                if FITZ_AVAILABLE:
                    try:
                        clean_preview_pngs = _pdf_all_pages_to_png_bytes(st.session_state.cv_cleaned_pdf_bytes, dpi=100)
                        _clean_total = len(clean_preview_pngs)
                        if _clean_total > 1:
                            st.caption("📄 " + (f"عدد صفحات السيرة المنظفة: {_clean_total} — يتم عرض جميع الصفحات" if is_ar else f"Cleaned CV pages: {_clean_total} — showing all pages"))
                        for _cp_idx, _cp_png in enumerate(clean_preview_pngs):
                            _cp_caption = (f"صفحة {_cp_idx + 1} من {_clean_total} بعد التنظيف" if is_ar else f"Cleaned page {_cp_idx + 1} of {_clean_total}") if _clean_total > 1 else ("معاينة السيرة بعد التنظيف" if is_ar else "Cleaned CV preview")
                            st.image(
                                _cp_png,
                                caption=_cp_caption,
                                use_container_width=True,
                            )
                    except Exception:
                        pass

        # Show merge section if both cleaned CV and background exist
        if has_background and ('cv_cleaned_image_bytes' in st.session_state or 'cv_cleaned_pdf_bytes' in st.session_state):
            _render_merge_section(is_ar)
