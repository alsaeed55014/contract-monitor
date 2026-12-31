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

try:
    from src.ui.flash_toast import flash_toast
except Exception:
    try:
        from ui.flash_toast import flash_toast
    except Exception:
        def flash_toast(*args, **kwargs):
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
    'cv_original_pdf', 'cv_original_ocr', 'cv_clean_txt_prev', 'cv_manual_custom_input',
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
                flash_toast(
                    "تم حذف الخلفية بنجاح" if is_ar else "Background removed successfully",
                    "success",
                )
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


def _trim_photo_crop_margins(pil_img, box, face_box):
    """Tighten a face-centered photo crop by stripping outer page background
    and detached 1-6px scan-shadow frame edges while never clipping the face.
    """
    try:
        x0, y0, x1, y1 = [int(v) for v in box]
        fx1, fy1, fx2, fy2 = [int(v) for v in face_box]
        w, h = pil_img.size
        if x1 - x0 < 36 or y1 - y0 < 36:
            return (x0, y0, x1, y1)
        arr = np.array(pil_img.convert("RGB")).astype(np.float32)

        # Estimate the surrounding page/sidebar background color just outside the box
        samples = []
        if x0 >= 4:
            samples.append(arr[y0:y1, max(0, x0 - 6):x0].reshape(-1, 3))
        if x1 + 4 <= w:
            samples.append(arr[y0:y1, x1:min(w, x1 + 6)].reshape(-1, 3))
        if y0 >= 4:
            samples.append(arr[max(0, y0 - 6):y0, x0:x1].reshape(-1, 3))
        if y1 + 4 <= h:
            samples.append(arr[y1:min(h, y1 + 6), x0:x1].reshape(-1, 3))
        if samples:
            bg = np.median(np.vstack(samples), axis=0)
        else:
            bg = np.array([255.0, 255.0, 255.0], dtype=np.float32)

        sub = arr[y0:y1, x0:x1]
        diff = np.sqrt(((sub - bg) ** 2).sum(axis=2))
        fg = diff > 28.0
        col_frac = fg.mean(axis=0)
        row_frac = fg.mean(axis=1)

        bw = x1 - x0
        bh = y1 - y0
        # Find the main connected foreground span covering the face horizontally
        face_rel_l = max(0, min(bw - 1, fx1 - x0))
        face_rel_r = max(0, min(bw - 1, fx2 - x0))
        face_rel_t = max(0, min(bh - 1, fy1 - y0))
        face_rel_b = max(0, min(bh - 1, fy2 - y0))

        # Trim pure outer background first
        lx = 0
        while lx < face_rel_l and col_frac[lx] < 0.08:
            lx += 1
        rx = bw - 1
        while rx > face_rel_r and col_frac[rx] < 0.08:
            rx -= 1
        ty = 0
        while ty < face_rel_t and row_frac[ty] < 0.08:
            ty += 1
        by = bh - 1
        while by > face_rel_b and row_frac[by] < 0.08:
            by -= 1

        # Strip detached thin outer scan-border/shadow line (1..7px strip
        # separated from the portrait body by a background gap of >= 2px).
        def _strip_outer_edge_left(cur_l, limit_l):
            if limit_l - cur_l < 16:
                return cur_l
            max_scan = min(limit_l - 4, cur_l + max(14, int(bw * 0.14)))
            for p in range(cur_l + 1, max_scan):
                if col_frac[p] < 0.14:
                    q = p
                    while q < limit_l and col_frac[q] < 0.16:
                        q += 1
                    if q < limit_l and col_frac[q] >= 0.18:
                        return q
            return cur_l

        def _strip_outer_edge_right(cur_r, limit_r):
            if cur_r - limit_r < 16:
                return cur_r
            min_scan = max(limit_r + 4, cur_r - max(14, int(bw * 0.14)))
            for p in range(cur_r - 1, min_scan, -1):
                if col_frac[p] < 0.14:
                    q = p
                    while q > limit_r and col_frac[q] < 0.16:
                        q -= 1
                    if q > limit_r and col_frac[q] >= 0.18:
                        return q
            return cur_r

        def _strip_outer_edge_bottom(cur_b, limit_b):
            if cur_b - limit_b < 16:
                return cur_b
            min_scan = max(limit_b + 4, cur_b - max(12, int(bh * 0.10)))
            for p in range(cur_b - 1, min_scan, -1):
                if row_frac[p] < 0.14:
                    q = p
                    while q > limit_b and row_frac[q] < 0.16:
                        q -= 1
                    if q > limit_b and row_frac[q] >= 0.18:
                        return q
            return cur_b

        lx = _strip_outer_edge_left(lx, face_rel_l)
        rx = _strip_outer_edge_right(rx, face_rel_r)
        by = _strip_outer_edge_bottom(by, face_rel_b)

        pad_x = max(3, int(round((rx - lx) * 0.025)))
        pad_top = max(4, int(round((by - ty) * 0.03)))
        pad_bot = max(2, int(round((by - ty) * 0.015)))

        nx0 = max(x0, x0 + lx - pad_x)
        nx1 = min(x1, x0 + rx + 1 + pad_x)
        ny0 = max(y0, y0 + ty - pad_top)
        ny1 = min(y1, y0 + by + 1 + pad_bot)

        # Ensure trimmed box is still a valid portrait/square photo covering the face
        if (nx1 - nx0) >= max(40, fx2 - fx1 + 10) and (ny1 - ny0) >= max(40, fy2 - fy1 + 10):
            return (int(nx0), int(ny0), int(nx1), int(ny1))
    except Exception:
        pass
    return (int(box[0]), int(box[1]), int(box[2]), int(box[3]))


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
        return _trim_photo_crop_margins(pil_img, (x_left, int(top), x_right, int(bottom)), face_box)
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
    'objectives': 'الهدف الوظيفي',
    'career objective': 'الهدف الوظيفي',
    'employment history': 'التاريخ الوظيفي والخبرات المهنية',
    'professional experience': 'الخبرات المهنية',
    'work experience': 'الخبرات المهنية وسجل العمل',
    'experience': 'الخبرات المهنية',
    'experiences': 'الخبرات المهنية',
    'personal info': 'البيانات الشخصية',
    'personal details': 'البيانات الشخصية',
    'personal data': 'البيانات الشخصية',
    'profile': 'الملف الشخصي',
    'about me': 'نبذة عني',
    'summary': 'الملخص',
    'professional summary': 'الملخص المهني',
    'skills': 'المهارات',
    'key skills': 'المهارات الأساسية',
    'technical skills': 'المهارات الفنية',
    'interest': 'الاهتمامات',
    'interests': 'الاهتمامات',
    'certifications': 'الشهادات والدورات',
    'certificates': 'الشهادات',
    'achievements': 'الإنجازات',
    'contact': 'معلومات التواصل',
    'contact me': 'معلومات التواصل',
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


_SRC_SECTION_ALIASES = {
    'educational background': 'education',
    'education background': 'education',
    'academic background': 'education',
    'academic history': 'education',
    'schooling': 'education',
    'work background': 'experience',
    'employment background': 'experience',
    'career objective': 'objective',
    'career objectives': 'objective',
    'job objective': 'objective',
    'professional profile': 'summary',
    'personal background': 'personal',
    'personal particulars': 'personal',
    'bio data': 'personal',
    'biodata': 'personal',
    'technical skills': 'skills',
    'special skills': 'skills',
    'character references': 'declaration',
    'character reference': 'declaration',
}

_EDU_SUBLEVEL_HEADINGS = frozenset({
    'tertiary', 'secondary', 'primary', 'elementary', 'vocational',
    'postgraduate', 'post-graduate', 'graduate', 'undergraduate',
    'college', 'university', 'high school', 'senior high school',
    'junior high school', 'middle school', 'preparatory',
    'التعليم العالي', 'الجامعي', 'التعليم الجامعي', 'الثانوي', 'ثانوي',
    'المرحلة الثانوية', 'المتوسط', 'المرحلة المتوسطة', 'الابتدائي',
    'الابتدائية', 'المرحلة الابتدائية',
})


def _detect_source_cv_section(line):
    """Detect a section heading for source-layout parsing without altering parse_cv_for_template."""
    norm = _normalize_cv_heading(line)
    if not norm:
        return None
    if norm in _SRC_SECTION_ALIASES:
        key = _SRC_SECTION_ALIASES[norm]
        return (key, _CV_SECTION_TITLES.get(key, ''))
    return _detect_cv_section(line)


def _is_edu_sublevel_line(text: str) -> bool:
    norm = _normalize_cv_heading(text)
    return bool(norm) and norm in _EDU_SUBLEVEL_HEADINGS


def _split_kv_line_ar(line: str):
    """Split an already-translated Arabic line into (label, value) if it is a 'Label : Value' row."""
    s = str(line or '').strip()
    if not s:
        return None
    m = re.match(r'^([^:：]{2,36}?)\s*[:：]\s*(.+)$', s)
    if not m:
        return None
    label = m.group(1).strip().rstrip('-–—').strip()
    val = m.group(2).strip()
    if not label or not val:
        return None
    # Reject sentences/URLs where the left side has too many words
    if len(label.split()) > 5:
        return None
    return label, val


def parse_cv_for_source_design(raw_lines, design=None):
    """Parse CV lines preserving the source document's own section order and hierarchy.

    - Candidate name stays strictly untranslated.
    - Subtitle / address lines immediately below the name (before the first section
      heading) are preserved in ``header_lines`` and translated cleanly.
    - The CONTACT section is dropped completely for privacy.
    - Education sub-headings (Tertiary / Secondary / Primary / etc.) stay grouped
      inside the Education section as indented sub-blocks instead of being merged
      or losing their headings.
    - Distinct custom sections are never merged into one another.
    - Tab-separated dates are preserved and translated.
    - Uses the exact same ``translate_lines_to_arabic`` batch pipeline as before.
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

    # 2. Detect candidate name BEFORE body sections
    cand_name = ''
    name_idx = -1
    for idx, (text, had_bullet, date_str) in enumerate(raw_entries[:30]):
        if date_str or had_bullet:
            continue
        if _detect_source_cv_section(text) is not None:
            break
        if _is_plausible_name_line(text):
            cand_name = re.sub(r'^(?:full\s+)?name\s*[:\-]\s*', '', text.strip(), flags=re.IGNORECASE).strip()
            name_idx = idx
            break
    if not cand_name:
        for idx, (text, had_bullet, date_str) in enumerate(raw_entries[:30]):
            if date_str or had_bullet:
                continue
            if re.match(r'^(?:full\s+)?name\s*[:\-]\s*\S', text, re.IGNORECASE):
                cand = re.sub(r'^(?:full\s+)?name\s*[:\-]\s*', '', text.strip(), flags=re.IGNORECASE).strip()
                if _is_plausible_name_line(cand):
                    cand_name = cand
                    name_idx = idx
                    break
    if not cand_name:
        cur_sec = None
        for idx, (text, had_bullet, date_str) in enumerate(raw_entries[:25]):
            det = _detect_source_cv_section(text)
            if det is not None:
                cur_sec = det[0]
                continue
            if cur_sec in ('contact', 'skills', 'achievements', 'certifications', 'experience', 'education', 'objective', 'summary'):
                continue
            if not had_bullet and not date_str and _is_plausible_name_line(text):
                cand_name = text.strip()
                name_idx = idx
                break

    # 3. Walk entries in EXACT source order: capture header lines before first section,
    #    drop CONTACT completely, and build ordered sections without collapsing distinct sections.
    header_raw = []
    sections = []
    by_key = {}
    current_sec = None
    in_contact = False
    seen_any_section = False

    def _start_section(key, title, raw_heading_text=''):
        nonlocal current_sec, in_contact, seen_any_section
        seen_any_section = True
        if key == 'contact':
            in_contact = True
            current_sec = None
            return None
        in_contact = False
        # Never merge distinct custom sections; merge standard keys only if already created
        if key != 'custom' and key in by_key:
            sec = sections[by_key[key]]
            if not sec.get('title') and title:
                sec['title'] = title
            current_sec = sec
            return sec
        sec = {
            'key': key,
            'title': title or _CV_SECTION_TITLES.get(key, ''),
            'raw_heading': raw_heading_text or title,
            'entries': [],
            'custom_title': (key == 'custom'),
        }
        if key != 'custom':
            by_key[key] = len(sections)
        sections.append(sec)
        current_sec = sec
        return sec

    for idx, (text, had_bullet, date_str) in enumerate(raw_entries):
        if cand_name and not date_str and _same_cv_text(text, cand_name):
            continue
        if not date_str:
            det = _detect_source_cv_section(text)
            if det is not None:
                key, title = det
                if key == '__skip__':
                    in_contact = False
                    current_sec = None
                    continue
                _start_section(key, title, raw_heading_text=text)
                continue
        if in_contact:
            continue
        if current_sec is None:
            # Before any section heading: keep short subtitle/address lines under the name
            if not seen_any_section and not had_bullet and not date_str and len(header_raw) < 4 and len(text) <= 90:
                header_raw.append(text)
                continue
            sec = _start_section('general', _CV_SECTION_TITLES['general'], raw_heading_text='')
            sec['entries'].append((text, had_bullet, date_str))
        else:
            current_sec['entries'].append((text, had_bullet, date_str))

    # 4. Structure each section BEFORE translation, then batch-translate everything ONCE
    payload = []

    def _queue(s: str) -> int:
        i = len(payload)
        payload.append(s)
        return i

    header_idxs = [_queue(h) for h in header_raw]

    structured = []
    for sec in sections:
        if not sec['entries']:
            continue
        key = sec['key']
        title_idx = _queue(sec['title']) if (sec.get('custom_title') or not (sec.get('title') or '').strip()) else None

        if key in ('objective', 'summary'):
            paras = _merge_paragraph_lines(sec['entries'])
            para_idxs = [_queue(p) for p in paras]
            structured.append({
                'key': key, 'title': sec['title'], 'title_idx': title_idx,
                'raw_heading': sec.get('raw_heading', ''), 'raw_samples': [t for t, _, _ in sec['entries'][:6]],
                'kind': 'paragraph', 'para_idxs': para_idxs,
            })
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
            structured.append({
                'key': key, 'title': sec['title'], 'title_idx': title_idx,
                'raw_heading': sec.get('raw_heading', ''), 'raw_samples': [t for t, _, _ in sec['entries'][:6]],
                'kind': 'experience', 'jobs': job_specs,
            })
        elif key == 'education':
            # Check for sub-level headings like Tertiary / Secondary / Primary
            has_sublevels = any((not b and not d and _is_edu_sublevel_line(t)) for t, b, d in sec['entries'])
            if has_sublevels:
                groups = []
                cur_g = None
                for t, _b, d in sec['entries']:
                    if not d and _is_edu_sublevel_line(t):
                        cur_g = {'heading_idx': _queue(t), 'line_idxs': []}
                        groups.append(cur_g)
                    else:
                        if cur_g is None:
                            cur_g = {'heading_idx': None, 'line_idxs': []}
                            groups.append(cur_g)
                        combined = f"{t} {d}".strip() if d else t
                        if combined:
                            cur_g['line_idxs'].append(_queue(combined))
                structured.append({
                    'key': key, 'title': sec['title'], 'title_idx': title_idx,
                    'raw_heading': sec.get('raw_heading', ''), 'raw_samples': [t for t, _, _ in sec['entries'][:6]],
                    'kind': 'edu_sublevels', 'groups': groups,
                })
            else:
                edu_entries = _parse_education_entries(sec['entries'])
                edu_specs = []
                for ed in edu_entries:
                    edu_specs.append({
                        'line_idxs': [_queue(ln) for ln in ed['lines']],
                        'year_idx': _queue(ed['year']) if ed['year'] else None,
                    })
                structured.append({
                    'key': key, 'title': sec['title'], 'title_idx': title_idx,
                    'raw_heading': sec.get('raw_heading', ''), 'raw_samples': [t for t, _, _ in sec['entries'][:6]],
                    'kind': 'education', 'items': edu_specs,
                })
        elif key in ('achievements', 'certifications', 'additional'):
            cards = _parse_award_cards(sec['entries'])
            card_specs = []
            for c in cards:
                card_specs.append({
                    'title_idxs': [_queue(t_ln) for t_ln in c['titles']],
                    'meta_idxs': [_queue(m_ln) for m_ln in c['meta']],
                })
            structured.append({
                'key': key, 'title': sec['title'], 'title_idx': title_idx,
                'raw_heading': sec.get('raw_heading', ''), 'raw_samples': [t for t, _, _ in sec['entries'][:6]],
                'kind': 'cards', 'cards': card_specs,
            })
        else:
            entry_specs = []
            for t, had_bul, d in sec['entries']:
                combined = f"{t} {d}".strip() if d else t
                if combined:
                    entry_specs.append((_queue(combined), had_bul))
            structured.append({
                'key': key, 'title': sec['title'], 'title_idx': title_idx,
                'raw_heading': sec.get('raw_heading', ''), 'raw_samples': [t for t, _, _ in sec['entries'][:6]],
                'kind': 'list', 'entry_specs': entry_specs,
            })

    translated = translate_lines_to_arabic(payload) if payload else []

    def _tr(idx):
        if idx is None or idx >= len(translated):
            return ''
        return _clean_render_text(str(translated[idx] or '')).strip()

    header_lines_ar = [h for h in (_tr(i) for i in header_idxs) if h]

    # 5. Assemble translated sections in exact source order
    built_sections = []
    line_cols = (getattr(design, 'line_columns', None) or {}) if design is not None else {}

    def _detect_section_column(st_sec):
        """Determine whether this section lived in the sidebar or main column in a 2-col source CV."""
        if not line_cols:
            return 'sidebar' if st_sec['key'] in _SIDEBAR_SECTION_KEYS else 'main'
        votes = {'sidebar': 0, 'main': 0}
        candidates = [st_sec.get('raw_heading', '')] + list(st_sec.get('raw_samples', []))
        for c in candidates:
            nc = _normalize_cv_heading(c)
            if not nc:
                continue
            col = line_cols.get(nc)
            if col in votes:
                votes[col] += 2 if c == st_sec.get('raw_heading', '') else 1
        if votes['sidebar'] > votes['main']:
            return 'sidebar'
        if votes['main'] > votes['sidebar']:
            return 'main'
        return 'sidebar' if st_sec['key'] in _SIDEBAR_SECTION_KEYS else 'main'

    for st_sec in structured:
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
        elif kind == 'edu_sublevels':
            groups = []
            for g in st_sec['groups']:
                hd = _tr(g['heading_idx']) if g['heading_idx'] is not None else ''
                lns = [ln for ln in (_tr(i) for i in g['line_idxs']) if ln]
                if hd or lns:
                    groups.append({'heading': hd, 'lines': lns})
            if groups:
                built = {'key': key, 'title': title, 'kind': 'edu_sublevels', 'groups': groups}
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
            raw_items = []
            any_bullet = False
            for i, had_bul in st_sec['entry_specs']:
                txt = _tr(i)
                if txt and (not raw_items or raw_items[-1][0] != txt):
                    raw_items.append((txt, had_bul))
                    if had_bul:
                        any_bullet = True
            if raw_items:
                # Detect key : value table rows (e.g. Personal Information)
                kv_rows = []
                kv_hits = 0
                for txt, _hb in raw_items:
                    sp = _split_kv_line_ar(txt)
                    if sp is not None:
                        kv_rows.append(('kv', sp[0], sp[1]))
                        kv_hits += 1
                    else:
                        kv_rows.append(('plain', txt, ''))
                if kv_hits >= 3 and key in ('personal', 'general', 'custom', 'passport'):
                    built = {'key': key, 'title': title, 'kind': 'kv_table', 'rows': kv_rows}
                else:
                    built = {
                        'key': key, 'title': title, 'kind': 'list',
                        'items': [t for t, _hb in raw_items],
                        'has_bullets': any_bullet or key in ('skills', 'strengths', 'languages', 'hobbies'),
                    }

        if built is not None:
            built['column'] = _detect_section_column(st_sec)
            built_sections.append(built)

    sidebar_sections = [s for s in built_sections if s.get('column') == 'sidebar']
    main_sections = [s for s in built_sections if s.get('column') != 'sidebar']
    # Guard: if all sections landed in one column of a detected 2-column layout,
    # fall back to standard sidebar routing so neither column is completely empty.
    if design is not None and getattr(design, 'layout', '') == 'two_column':
        if not sidebar_sections or not main_sections:
            sidebar_sections = [s for s in built_sections if s['key'] in _SIDEBAR_SECTION_KEYS]
            main_sections = [s for s in built_sections if s['key'] not in _SIDEBAR_SECTION_KEYS]

    display_name = cand_name.strip() if cand_name else 'APPLICANT'
    return {
        'name': display_name,
        'header_lines': header_lines_ar,
        'sections': built_sections,
        'sidebar': sidebar_sections,
        'main': main_sections,
    }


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

    Extracted fresh from the CURRENT uploaded CV's pixels/geometry so every CV
    renders on the letterhead using its own layout, colors, photo shape, and
    heading style instead of reusing a fixed template from a previous CV.
    """
    layout: str = 'single_column'                 # 'single_column' | 'two_column'
    sidebar_side: str | None = None               # 'left' | 'right' | None (in source CV)
    sidebar_color: tuple[int, int, int] | None = None
    sidebar_width_ratio: float = 0.305
    top_accent_bar: dict | None = None            # {'color':(r,g,b),'height_ratio','x0_ratio','x1_ratio','y0','y1'}
    top_banner: dict | None = None                # {'color':(r,g,b),'height_ratio','text_color','y0','y1'}
    heading_style: str = 'rule_below'             # 'bar' | 'underline' | 'rule_below' | 'plain_bold'
    heading_color: tuple[int, int, int] = (35, 35, 35)
    heading_bar_color: tuple[int, int, int] | None = None
    heading_text_color: tuple[int, int, int] = (255, 255, 255)
    text_align: str = 'left'                      # 'left' | 'right' | 'center'
    body_left_x: int | None = None
    body_right_x: int | None = None
    body_indent: bool = False
    body_margin_ratio: float = 0.06
    src_w: int = 0
    src_h: int = 0
    top_band: dict | None = None                  # compat alias for top_accent_bar
    tapered_strip: dict | None = None
    photo_box: tuple[int, int, int, int] | None = None
    photo_frame: tuple[int, int, int, int] | None = None
    photo_shape: str = 'rect'                     # 'rect' | 'circle'
    photo_has_frame: bool = False
    photo_placement: str = 'stacked_top'          # 'stacked_top' | 'side_by_side' | 'in_sidebar'
    photo_cx_ratio: float = 0.5
    photo_w_ratio: float = 0.16
    photo_h_ratio: float = 0.16
    name_box: tuple[int, int, int, int] | None = None
    name_scale: float = 1.35                      # relative to body font size
    name_color: tuple[int, int, int] = (40, 40, 40)
    line_columns: dict = field(default_factory=dict)
    paper_base: bool = True
    has_design: bool = True


def _is_chromatic(rgb, tol=22):
    r, g, b = rgb
    return max(r, g, b) - min(r, g, b) > tol


def _is_near_white(rgb, thr=26):
    r, g, b = rgb
    return abs(r - 255) <= thr and abs(g - 255) <= thr and abs(b - 255) <= thr


def _rgb_luminance(rgb) -> float:
    return 0.299 * float(rgb[0]) + 0.587 * float(rgb[1]) + 0.114 * float(rgb[2])


def _rgb_dist(c1, c2) -> float:
    return float(((c1[0] - c2[0]) ** 2 + (c1[1] - c2[1]) ** 2 + (c1[2] - c2[2]) ** 2) ** 0.5)


def _contrast_text_color(bg_rgb):
    return (255, 255, 255) if _rgb_luminance(bg_rgb) < 148.0 else (40, 40, 40)


def _quantized_mode_rgb(pixels: np.ndarray, step: int = 8):
    """Return (median_rgb_of_dominant_color_bin, fraction_within_tol) for an Nx3 RGB array."""
    if pixels is None or len(pixels) == 0:
        return (255, 255, 255), 0.0
    pts = pixels.reshape(-1, 3).astype(np.int32)
    q = (pts // step)
    keys = (q[:, 0] << 16) | (q[:, 1] << 8) | q[:, 2]
    uniq, counts = np.unique(keys, return_counts=True)
    win_key = int(uniq[int(np.argmax(counts))])
    in_bin = pts[keys == win_key]
    med = np.median(in_bin, axis=0)
    d = np.sqrt(((pts - med) ** 2).sum(axis=1))
    frac = float((d <= 24.0).mean())
    return (int(round(med[0])), int(round(med[1])), int(round(med[2]))), frac


def _detect_colored_sidebar(arr: np.ndarray):
    """Detect a real vertical colored sidebar panel (left or right) in the source CV.

    Returns dict {'side', 'color', 'width_ratio', 'x0', 'x1'} or None.
    Requires a genuine step edge against the contrasting main column so gradual
    scanner shading on white paper is never mistaken for a sidebar.
    """
    h, w = arr.shape[:2]
    if w < 120 or h < 160:
        return None
    y0 = int(h * 0.18)
    y1 = int(h * 0.88)
    step_x = max(2, w // 220)
    step_y = max(2, (y1 - y0) // 160)
    sub = arr[y0:y1:step_y, ::step_x, :]
    n_cols = sub.shape[1]
    if n_cols < 20:
        return None

    col_bg = []
    col_cons = []
    for ci in range(n_cols):
        rgb, frac = _quantized_mode_rgb(sub[:, ci, :], step=8)
        col_bg.append(rgb)
        col_cons.append(frac)

    def _scan_side(from_left: bool):
        indices = list(range(n_cols)) if from_left else list(range(n_cols - 1, -1, -1))
        # Skip up to 6% outer white/scan margin
        max_margin = max(2, int(n_cols * 0.07))
        start_pos = None
        for pos, ci in enumerate(indices[:max_margin + 2]):
            if col_cons[ci] >= 0.52 and (_rgb_dist(col_bg[ci], (255, 255, 255)) >= 18.0 or
                                         max(abs(col_bg[ci][k] - 255) for k in range(3)) >= 14):
                start_pos = pos
                break
        if start_pos is None:
            return None
        seed = col_bg[indices[start_pos]]
        run = []
        for pos in range(start_pos, min(n_cols, int(n_cols * 0.48))):
            ci = indices[pos]
            if col_cons[ci] >= 0.45 and _rgb_dist(col_bg[ci], seed) <= 26.0:
                run.append(ci)
            elif len(run) >= 3:
                break
            else:
                return None
        width_ratio = len(run) / float(n_cols)
        if not (0.17 <= width_ratio <= 0.45):
            return None

        # Compute sidebar color and opposite main column color
        sb_cols = sorted(run)
        sb_x0 = sb_cols[0] * step_x
        sb_x1 = min(w, (sb_cols[-1] + 1) * step_x)
        sb_pixels = sub[:, sb_cols, :].reshape(-1, 3)
        sb_rgb, sb_frac = _quantized_mode_rgb(sb_pixels, step=8)
        if sb_frac < 0.50:
            return None

        if from_left:
            main_start = min(n_cols - 1, sb_cols[-1] + 3)
            main_end = max(main_start + 1, n_cols - max(2, int(n_cols * 0.05)))
        else:
            main_start = max(0, int(n_cols * 0.05))
            main_end = max(main_start + 1, sb_cols[0] - 3)
        if (main_end - main_start) < int(n_cols * 0.42):
            return None
        main_pixels = sub[:, main_start:main_end, :].reshape(-1, 3)
        main_rgb, main_frac = _quantized_mode_rgb(main_pixels, step=8)
        if main_frac < 0.50:
            return None

        color_diff = _rgb_dist(sb_rgb, main_rgb)
        max_ch_diff = max(abs(sb_rgb[k] - main_rgb[k]) for k in range(3))
        if color_diff < 18.0 and max_ch_diff < 14:
            return None

        # Verify a genuine color step across the sidebar boundary (rejects smooth shading)
        edge_ci = sb_cols[-1] if from_left else sb_cols[0]
        in_ci = max(0, min(n_cols - 1, edge_ci - 2 if from_left else edge_ci + 2))
        out_ci = max(0, min(n_cols - 1, edge_ci + 3 if from_left else edge_ci - 3))
        if _rgb_dist(col_bg[in_ci], col_bg[out_ci]) < 15.0:
            return None

        return {
            'side': 'left' if from_left else 'right',
            'color': sb_rgb,
            'width_ratio': max(0.24, min(0.38, width_ratio)),
            'x0': sb_x0,
            'x1': sb_x1,
        }

    left_sb = _scan_side(True)
    right_sb = _scan_side(False)
    if left_sb and right_sb:
        # Both sides colored equally → likely colored page border/paper, not a single sidebar
        if _rgb_dist(left_sb['color'], right_sb['color']) < 20.0:
            return None
        return left_sb if left_sb['width_ratio'] >= right_sb['width_ratio'] else right_sb
    return left_sb or right_sb


def _detect_top_decoration(arr: np.ndarray, sidebar_info=None):
    """Detect either a thick top header banner OR a thin top horizontal accent bar."""
    h, w = arr.shape[:2]
    if w < 100 or h < 120:
        return None, None
    x_lo = int(w * 0.05)
    x_hi = int(w * 0.95)
    if sidebar_info:
        if sidebar_info['side'] == 'left':
            x_lo = max(x_lo, min(w - 20, sidebar_info['x1'] + 8))
        else:
            x_hi = min(x_hi, max(20, sidebar_info['x0'] - 8))
    if x_hi - x_lo < int(w * 0.35):
        x_lo, x_hi = int(w * 0.05), int(w * 0.95)

    scan_h = min(h, int(h * 0.30))
    span_w = max(1, x_hi - x_lo)

    # 1. Check for a thick colored top header banner (covering full width across top)
    full_x0, full_x1 = int(w * 0.06), int(w * 0.94)
    banner_rows = []
    for y in range(0, scan_h, 2):
        row = arr[y, full_x0:full_x1, :]
        rgb, frac = _quantized_mode_rgb(row, step=10)
        is_colored_bg = frac >= 0.55 and (_rgb_dist(rgb, (255, 255, 255)) >= 22.0)
        banner_rows.append((y, is_colored_bg, rgb))

    # Find first contiguous banner run starting near the top (y <= 8% of h)
    b_start = None
    b_end = None
    b_seed = None
    for idx, (y, is_bg, rgb) in enumerate(banner_rows):
        if b_start is None:
            if y > int(h * 0.08):
                break
            if is_bg:
                b_start = y
                b_end = y
                b_seed = rgb
        else:
            if is_bg and _rgb_dist(rgb, b_seed) <= 28.0:
                b_end = y
            else:
                break
    if b_start is not None and b_end is not None:
        bh = (b_end - b_start) + 2
        if int(h * 0.065) <= bh <= int(h * 0.28):
            banner_px = arr[b_start:min(h, b_end + 1), full_x0:full_x1, :]
            brgb, bfrac = _quantized_mode_rgb(banner_px, step=10)
            if bfrac >= 0.50 and _rgb_dist(brgb, (255, 255, 255)) >= 22.0:
                # Confirm body below banner is noticeably lighter/different
                below_y0 = min(h - 10, b_end + 16)
                below_y1 = min(h, below_y0 + 80)
                below_rgb, _ = _quantized_mode_rgb(arr[below_y0:below_y1, x_lo:x_hi, :], step=10)
                if _rgb_dist(brgb, below_rgb) >= 22.0:
                    return None, {
                        'color': brgb,
                        'height_ratio': bh / float(h),
                        'text_color': _contrast_text_color(brgb),
                        'y0': int(b_start),
                        'y1': int(b_end),
                    }

    # 2. Check for a thin top accent bar (like a red/blue/gold horizontal rule across top)
    band_limit = min(h, max(45, int(h * 0.12)))
    y = 0
    while y < band_limit:
        row = arr[y, x_lo:x_hi, :].astype(np.int16)
        # Non-white pixels and chromatic pixels
        nonwhite = (np.abs(row[:, 0] - 255) > 28) | (np.abs(row[:, 1] - 255) > 28) | (np.abs(row[:, 2] - 255) > 28)
        chroma = (row.max(axis=1) - row.min(axis=1)) > 22
        nw_frac = float(nonwhite.mean())
        ch_frac = float(chroma.mean())
        if (nw_frac >= 0.50 and ch_frac >= 0.45) or nw_frac >= 0.78:
            start = y
            end = y
            max_end = min(h, start + max(30, int(h * 0.04)))
            while end + 1 < max_end:
                nxt = arr[end + 1, x_lo:x_hi, :].astype(np.int16)
                n_nw = (np.abs(nxt[:, 0] - 255) > 28) | (np.abs(nxt[:, 1] - 255) > 28) | (np.abs(nxt[:, 2] - 255) > 28)
                if float(n_nw.mean()) >= 0.40:
                    end += 1
                else:
                    break
            bh = end - start + 1
            if 2 <= bh <= max(32, int(h * 0.04)):
                band_slice = arr[start:end + 1, x_lo:x_hi, :].astype(np.int16)
                mask = (np.abs(band_slice[:, :, 0] - 255) > 28) | (np.abs(band_slice[:, :, 1] - 255) > 28) | (np.abs(band_slice[:, :, 2] - 255) > 28)
                pts = band_slice[mask]
                if len(pts) > 0:
                    med = np.median(pts, axis=0)
                    col_any = mask.any(axis=0)
                    xs = np.where(col_any)[0]
                    if len(xs) > 0:
                        bx0 = int(x_lo + xs[0])
                        bx1 = int(x_lo + xs[-1])
                        if (bx1 - bx0) >= int(w * 0.42):
                            return {
                                'color': (int(round(med[0])), int(round(med[1])), int(round(med[2]))),
                                'height_ratio': bh / float(h),
                                'x0_ratio': bx0 / float(w),
                                'x1_ratio': bx1 / float(w),
                                'y0': int(start),
                                'y1': int(end),
                                'x0': bx0,
                                'x1': bx1,
                            }, None
            y = end + 1
            continue
        y += 1

    return None, None


def _collect_page0_line_boxes(cv_bytes, is_pdf: bool, pil_img: Image.Image, page0_ocr_words=None):
    """Return list of visual text lines with pixel bounding boxes on page 0.

    Each item: {'x0','y0','x1','y1','text','height','is_bold','color'}.
    Uses native PyMuPDF geometry for digital PDFs (fast, exact), and OCR word
    boxes for images or scanned PDFs.
    """
    w, h = pil_img.size
    lines = []

    if is_pdf and FITZ_AVAILABLE:
        doc = None
        try:
            doc = fitz.open(stream=cv_bytes, filetype="pdf")
            if len(doc) > 0:
                page = doc[0]
                if len((page.get_text() or "").strip()) >= 25:
                    sx = w / max(1.0, float(page.rect.width))
                    sy = h / max(1.0, float(page.rect.height))
                    td = page.get_text("dict")
                    for block in td.get("blocks", []):
                        if block.get("type") != 0:
                            continue
                        for ln in block.get("lines", []):
                            spans = [sp for sp in ln.get("spans", []) if str(sp.get("text", "")).strip()]
                            if not spans:
                                continue
                            txt = re.sub(r"\s+", " ", "".join(str(sp.get("text", "")) for sp in spans)).strip()
                            if not txt:
                                continue
                            bb = ln.get("bbox")
                            if not bb or len(bb) < 4:
                                continue
                            x0 = int(round(float(bb[0]) * sx))
                            y0 = int(round(float(bb[1]) * sy))
                            x1 = int(round(float(bb[2]) * sx))
                            y1 = int(round(float(bb[3]) * sy))
                            max_sz = max(float(sp.get("size", 10.0) or 10.0) for sp in spans)
                            is_bold = any(
                                bool(int(sp.get("flags", 0) or 0) & 16) or ("bold" in str(sp.get("font", "")).lower())
                                for sp in spans
                            )
                            c_int = int(spans[0].get("color", 0) or 0)
                            col = ((c_int >> 16) & 255, (c_int >> 8) & 255, c_int & 255)
                            lines.append({
                                'x0': x0, 'y0': y0, 'x1': x1, 'y1': y1,
                                'text': txt, 'height': max(6.0, float(max_sz) * sy),
                                'is_bold': is_bold, 'color': col,
                            })
        except Exception:
            lines = []
        finally:
            if doc is not None:
                doc.close()

    if lines:
        return lines

    # Image or scanned PDF → group OCR words into clean line boxes
    words = page0_ocr_words
    if words is None:
        try:
            buf = io.BytesIO()
            pil_img.convert("RGB").save(buf, format="PNG")
            ocr = extract_text_and_boxes_from_image(buf.getvalue(), "design_page0.png")
            words = ocr.get("words", []) if ocr else []
        except Exception:
            words = []
    if not words:
        return []

    # Group words belonging to the same line string and vertical band
    grouped = []
    for wd in words:
        txt = str(wd.get('text', '')).strip()
        line_txt = str(wd.get('line', '')).strip()
        if not txt or not line_txt:
            continue
        x0 = int(wd.get('left', 0))
        y0 = int(wd.get('top', 0))
        x1 = x0 + max(1, int(wd.get('width', 1)))
        y1 = y0 + max(1, int(wd.get('height', 1)))
        if grouped and grouped[-1]['text'] == line_txt and abs(y0 - grouped[-1]['y0']) <= 28:
            grouped[-1]['words'].append((x0, y0, x1, y1, txt))
        else:
            grouped.append({'text': line_txt, 'y0': y0, 'words': [(x0, y0, x1, y1, txt)]})

    for grp in grouped:
        # Filter out isolated trailing punctuation specks far to the right of real words
        wds = sorted(grp['words'], key=lambda t: t[0])
        real_wds = [wd for wd in wds if any(c.isalnum() for c in wd[4])]
        use_wds = real_wds if real_wds else wds
        x0 = min(wd[0] for wd in use_wds)
        y0 = min(wd[1] for wd in use_wds)
        x1 = max(wd[2] for wd in use_wds)
        y1 = max(wd[3] for wd in use_wds)
        lines.append({
            'x0': x0, 'y0': y0, 'x1': x1, 'y1': y1,
            'text': grp['text'], 'height': float(max(6, y1 - y0)),
            'is_bold': False, 'color': None,
        })
    return lines


def _detect_text_two_column(page_lines, w: int, h: int):
    """Detect a clean white-background two-column CV from line bounding boxes.

    Strictly rejects single-column key:value tables (e.g. 'Date of birth : Dec 12')
    and single-column experience blocks with right-aligned dates.
    Returns (sidebar_side, split_x, width_ratio) or None.
    """
    body = [ln for ln in (page_lines or []) if h * 0.16 <= ln['y0'] <= h * 0.92]
    if len(body) < 10:
        return None

    best = None  # (gap, split_x, left_lines, right_lines)
    for pct in range(26, 75, 2):
        sx = w * (pct / 100.0)
        left = [ln for ln in body if ln['x1'] <= sx + 4.0]
        right = [ln for ln in body if ln['x0'] >= sx - 4.0]
        crossing = [ln for ln in body if ln['x0'] < sx - 4.0 and ln['x1'] > sx + 4.0]
        if len(crossing) > max(1, int(0.03 * len(body))):
            continue
        if len(left) < 4 or len(right) < 4:
            continue
        left_span = max(ln['y1'] for ln in left) - min(ln['y0'] for ln in left)
        right_span = max(ln['y1'] for ln in right) - min(ln['y0'] for ln in right)
        if left_span < h * 0.24 or right_span < h * 0.24:
            continue
        gap = min(ln['x0'] for ln in right) - max(ln['x1'] for ln in left)
        if gap < max(14.0, w * 0.025):
            continue

        # Reject date-only right column (single-column CV with right-aligned dates)
        if sum(1 for ln in right if _is_date_span(ln['text'])) >= len(right) * 0.65:
            continue
        if sum(1 for ln in left if _is_date_span(ln['text'])) >= len(left) * 0.65:
            continue

        # Reject Key : Value table split (same-row aligned colons)
        kv_pairs = 0
        for ll in left:
            for rl in right:
                if abs(ll['y0'] - rl['y0']) <= 12:
                    rt = rl['text'].strip()
                    lt = ll['text'].strip()
                    if rt.startswith(':') or lt.endswith(':') or (':' in (lt + ' ' + rt) and len(lt.split()) <= 4):
                        kv_pairs += 1
                        break
        if kv_pairs >= max(3, int(min(len(left), len(right)) * 0.35)):
            continue

        if best is None or gap > best[0]:
            best = (gap, sx, left, right)

    if best is None:
        return None
    _, sx, _, _ = best
    if sx <= w * 0.50:
        return 'left', sx, max(0.25, min(0.38, sx / float(w)))
    return 'right', sx, max(0.25, min(0.38, (w - sx) / float(w)))


def _detect_photo_shape_and_frame(pil_img: Image.Image, photo_box, local_bg_rgb):
    """Determine whether the photo in *photo_box* is circular or rectangular, and framed."""
    try:
        x0, y0, x1, y1 = [int(v) for v in photo_box]
        w, h = pil_img.size
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(w, x1), min(h, y1)
        bw, bh = x1 - x0, y1 - y0
        if bw < 28 or bh < 28:
            return 'rect', False
        sub = np.array(pil_img.crop((x0, y0, x1, y1)).convert("RGB")).astype(np.float32)
        bg = np.array(local_bg_rgb, dtype=np.float32)
        yy, xx = np.ogrid[:bh, :bw]
        cy, cx = (bh - 1) / 2.0, (bw - 1) / 2.0
        rad = min(bw, bh) / 2.0
        dist_r = np.sqrt(((xx - cx) / max(1.0, rad)) ** 2 + ((yy - cy) / max(1.0, rad)) ** 2)
        diff_bg = np.sqrt(((sub - bg) ** 2).sum(axis=2))

        aspect = bw / float(bh)
        if 0.78 <= aspect <= 1.28:
            # Re-center the test circle on the foreground centroid so small crop offsets
            # never clip a circular photo's bottom-right or bottom-left corner.
            fg_ys, fg_xs = np.where(diff_bg > 26.0)
            if len(fg_xs) > 30:
                cx_f = (float(fg_xs.min()) + float(fg_xs.max())) / 2.0
                cy_f = (float(fg_ys.min()) + float(fg_ys.max())) / 2.0
                rad_f = max(14.0, min(float(fg_xs.max() - fg_xs.min()), float(fg_ys.max() - fg_ys.min())) / 2.0)
                dist_f = np.sqrt(((xx - cx_f) / rad_f) ** 2 + ((yy - cy_f) / rad_f) ** 2)
            else:
                dist_f = dist_r
            h2, w2 = bh // 2, bw // 2
            corners = [
                diff_bg[:h2, :w2][dist_f[:h2, :w2] > 1.05],
                diff_bg[:h2, w2:][dist_f[:h2, w2:] > 1.05],
                diff_bg[h2:, :w2][dist_f[h2:, :w2] > 1.05],
                diff_bg[h2:, w2:][dist_f[h2:, w2:] > 1.05],
            ]
            inside = diff_bg[dist_f < 0.72]
            if all(len(c) >= 4 and float(c.mean()) < 38.0 for c in corners) and len(inside) > 20 and float((inside > 36.0).mean()) >= 0.38:
                return 'circle', False

        # Rectangular portrait: check if a subtle border/frame fits cleanly
        has_frame = _rgb_luminance(local_bg_rgb) > 220.0
        return 'rect', has_frame
    except Exception:
        return 'rect', False


def _detect_heading_style_from_lines(arr: np.ndarray, page_lines, design: SourceCvDesign):
    """Detect whether source section headings use dark/colored bars, underlines, full rules, or plain bold."""
    h, w = arr.shape[:2]
    votes = []  # (style, primary_rgb, text_rgb)

    for ln in (page_lines or []):
        det = _detect_source_cv_section(ln['text'])
        if det is None or det[0] in ('__skip__', 'contact'):
            continue
        hx0 = max(0, min(w - 2, int(ln['x0'])))
        hy0 = max(0, min(h - 2, int(ln['y0'])))
        hx1 = max(hx0 + 2, min(w - 1, int(ln['x1'])))
        hy1 = max(hy0 + 2, min(h - 1, int(ln['y1'])))
        hw = hx1 - hx0
        if hw < 20:
            continue

        # Local column background color (sidebar color if inside sidebar, else white)
        in_sb = False
        if design.layout == 'two_column' and design.sidebar_color is not None:
            mid_x = (hx0 + hx1) / 2.0
            if design.sidebar_side == 'left' and mid_x <= w * (design.sidebar_width_ratio + 0.04):
                in_sb = True
            elif design.sidebar_side == 'right' and mid_x >= w * (1.0 - design.sidebar_width_ratio - 0.04):
                in_sb = True
        col_bg = design.sidebar_color if (in_sb and design.sidebar_color) else (255, 255, 255)

        # 1. Check for solid filled bar behind heading
        pad_y = max(3, int(round((hy1 - hy0) * 0.25)))
        by0, by1 = max(0, hy0 - pad_y), min(h, hy1 + pad_y)
        bx0, bx1 = max(0, hx0 - 12), min(w, hx1 + min(110, int(w * 0.14)))
        strip = arr[by0:by1, bx0:bx1, :]
        bar_rgb, bar_frac = _quantized_mode_rgb(strip, step=10)
        if bar_frac >= 0.45 and _rgb_dist(bar_rgb, col_bg) >= 38.0 and not _is_near_white(bar_rgb, thr=28):
            votes.append(('bar', bar_rgb, _contrast_text_color(bar_rgb)))
            continue

        # 2. Check for underline or full-width horizontal rule directly below heading
        bg_vec = np.array(col_bg, dtype=np.float32)
        uy0 = max(0, hy1 - 1)
        # Stop before any text line immediately beneath this heading
        next_y0 = min(
            (int(ol['y0']) for ol in (page_lines or [])
             if ol is not ln and int(ol['y0']) >= hy1 + 3
             and not (int(ol['x1']) < hx0 - 20 or int(ol['x0']) > hx1 + 20)),
            default=h,
        )
        uy1 = min(h, next_y0 - 2, hy1 + max(16, int(round((hy1 - hy0) * 0.75))))
        best_frac = 0.0
        best_row_y = -1
        for ry in range(uy0, uy1):
            row_px = arr[ry, hx0:hx1, :].astype(np.float32)
            d = np.sqrt(((row_px - bg_vec) ** 2).sum(axis=1))
            frac = float((d >= 45.0).mean())
            if frac > best_frac:
                best_frac = frac
                best_row_y = ry
        if best_frac >= 0.62 and best_row_y >= 0:
            # Measure total horizontal extent of that line at best_row_y
            full_row = arr[best_row_y, :, :].astype(np.float32)
            row_dark = np.sqrt(((full_row - bg_vec) ** 2).sum(axis=1)) >= 45.0
            lx = hx0
            gap = 0
            while lx > 0 and gap <= 4:
                lx -= 1
                gap = 0 if row_dark[lx] else gap + 1
            rx = hx1
            gap = 0
            while rx < w - 1 and gap <= 4:
                rx += 1
                gap = 0 if row_dark[rx] else gap + 1
            line_w = max(hw, rx - lx)
            line_pts = full_row[hx0:hx1][row_dark[hx0:hx1]]
            if len(line_pts) > 0:
                lmed = np.median(line_pts, axis=0)
                lrgb = (int(round(lmed[0])), int(round(lmed[1])), int(round(lmed[2])))
            else:
                lrgb = (35, 35, 35)
            if line_w <= max(hw * 1.45, hw + 45):
                votes.append(('underline', lrgb, lrgb))
            else:
                votes.append(('rule_below', lrgb, lrgb))
            continue

        # 3. Plain bold / colored heading (sample ink color from text bbox)
        ink_col = ln.get('color')
        if ink_col is None:
            tbox = arr[hy0:hy1, hx0:hx1, :].astype(np.float32)
            td = np.sqrt(((tbox - bg_vec) ** 2).sum(axis=2))
            ink_pts = tbox[td >= 55.0]
            if len(ink_pts) > 0:
                imed = np.median(ink_pts, axis=0)
                ink_col = (int(round(imed[0])), int(round(imed[1])), int(round(imed[2])))
            else:
                ink_col = (35, 35, 35)
        votes.append(('plain_bold', ink_col, ink_col))

    if not votes:
        return

    counts = {}
    for st_name, _, _ in votes:
        counts[st_name] = counts.get(st_name, 0) + 1
    # Prefer structural styles over plain_bold on tie
    priority = {'bar': 4, 'underline': 3, 'rule_below': 2, 'plain_bold': 1}
    winner = max(counts.keys(), key=lambda k: (counts[k], priority.get(k, 0)))
    win_entries = [v for v in votes if v[0] == winner]
    med_col = tuple(int(round(float(np.median([v[1][c] for v in win_entries])))) for c in range(3))

    design.heading_style = winner
    if winner == 'bar':
        design.heading_bar_color = med_col
        design.heading_text_color = _contrast_text_color(med_col)
        design.heading_color = med_col
    else:
        # Keep non-bar headings readable (not washed-out light gray)
        if _rgb_luminance(med_col) > 195.0:
            med_col = (40, 40, 40)
        design.heading_color = med_col
        design.heading_bar_color = None


def _analyze_source_design_from_image(pil_img: Image.Image, page_lines=None,
                                      cv_bytes=None, is_pdf: bool = False) -> SourceCvDesign:
    """Analyze a rendered source CV page image + text line geometry into SourceCvDesign."""
    arr = np.array(pil_img.convert("RGB"))
    h, w = arr.shape[:2]
    design = SourceCvDesign(src_w=w, src_h=h, has_design=True)

    # 1. Detect colored sidebar (strongest 2-column signal)
    sb_info = _detect_colored_sidebar(arr)
    split_x = None
    if sb_info is not None:
        design.layout = 'two_column'
        design.sidebar_side = sb_info['side']
        design.sidebar_color = sb_info['color']
        design.sidebar_width_ratio = sb_info['width_ratio']
        split_x = sb_info['x1'] if sb_info['side'] == 'left' else sb_info['x0']

    # 2. Detect top decoration (either thick top banner OR thin top accent bar)
    top_accent, top_banner = _detect_top_decoration(arr, sidebar_info=sb_info)
    design.top_accent_bar = top_accent
    design.top_band = top_accent
    design.top_banner = top_banner

    # 3. Collect line bounding boxes (native PDF or OCR) for accurate column/heading/name analysis
    if page_lines is None:
        page_lines = _collect_page0_line_boxes(cv_bytes, is_pdf=is_pdf, pil_img=pil_img)

    # 4. If no colored sidebar, check for clean white-background 2-column text layout
    if sb_info is None and page_lines:
        txt_col = _detect_text_two_column(page_lines, w, h)
        if txt_col is not None:
            design.layout = 'two_column'
            design.sidebar_side, split_x, design.sidebar_width_ratio = txt_col
            design.sidebar_color = None

    # Record each source line's column ('sidebar' vs 'main') when 2-column
    if design.layout == 'two_column' and split_x is not None and page_lines:
        col_map = {}
        for ln in page_lines:
            nc = _normalize_cv_heading(ln['text'])
            if not nc:
                continue
            mid_x = (ln['x0'] + ln['x1']) / 2.0
            in_sb = (mid_x <= split_x) if design.sidebar_side == 'left' else (mid_x >= split_x)
            col_map[nc] = 'sidebar' if in_sb else 'main'
        design.line_columns = col_map

    # 5. Detect profile photo box, shape (rect vs circle), frame, and placement
    photo_box = None
    try:
        face_info = _detect_face_skin_box(pil_img)
        if face_info:
            box = _photo_box_around_face(pil_img, face_info)
            if box:
                photo_box = (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
    except Exception:
        photo_box = None

    # Fallback for PDFs with greyscale/embedded profile photo
    if photo_box is None and is_pdf and FITZ_AVAILABLE and cv_bytes:
        doc = None
        try:
            doc = fitz.open(stream=cv_bytes, filetype="pdf")
            if len(doc) > 0:
                page = doc[0]
                page_area = float(page.rect.width * page.rect.height) or 1.0
                sx = w / max(1.0, float(page.rect.width))
                sy = h / max(1.0, float(page.rect.height))
                for info in page.get_images(full=True):
                    xref = info[0]
                    rects = page.get_image_rects(xref) or []
                    for r in rects:
                        area = max(0.0, r.width) * max(0.0, r.height)
                        if area > page_area * 0.55 or area < page_area * 0.008:
                            continue
                        asp = r.width / max(1.0, r.height)
                        if 0.5 <= asp <= 2.0 and r.y0 < page.rect.height * 0.45:
                            photo_box = (int(r.x0 * sx), int(r.y0 * sy), int(r.x1 * sx), int(r.y1 * sy))
                            break
                    if photo_box is not None:
                        break
        except Exception:
            pass
        finally:
            if doc is not None:
                doc.close()

    if photo_box is not None:
        px0, py0, px1, py1 = photo_box
        design.photo_box = photo_box
        design.photo_frame = (max(0, px0 - 4), max(0, py0 - 4), min(w - 1, px1 + 4), min(h - 1, py1 + 4))
        pcx = (px0 + px1) / 2.0
        design.photo_cx_ratio = pcx / max(1.0, float(w))
        design.photo_w_ratio = (px1 - px0) / max(1.0, float(w))
        design.photo_h_ratio = (py1 - py0) / max(1.0, float(h))

        # Local background around the photo
        photo_in_sb = (
            design.layout == 'two_column' and split_x is not None and
            ((design.sidebar_side == 'left' and pcx <= split_x + 12) or
             (design.sidebar_side == 'right' and pcx >= split_x - 12))
        )
        photo_in_banner = (design.top_banner is not None and py0 < design.top_banner['y1'])
        if photo_in_banner:
            local_bg = design.top_banner['color']
        elif photo_in_sb and design.sidebar_color is not None:
            local_bg = design.sidebar_color
        else:
            local_bg = (255, 255, 255)

        design.photo_shape, design.photo_has_frame = _detect_photo_shape_and_frame(pil_img, photo_box, local_bg)
        if photo_in_sb:
            design.photo_placement = 'in_sidebar'
        else:
            # Check if text lines sit beside the photo vertically
            beside = [
                ln for ln in (page_lines or [])
                if ln['y1'] > py0 + 8 and ln['y0'] < py1 - 8
                and (ln['x1'] < px0 - 15 or ln['x0'] > px1 + 15)
            ]
            if beside and not (0.34 <= design.photo_cx_ratio <= 0.66):
                design.photo_placement = 'side_by_side'
            else:
                design.photo_placement = 'stacked_top'

    # 6. Detect section heading style (bar / underline / rule_below / plain_bold) & colors
    _detect_heading_style_from_lines(arr, page_lines, design)

    # 7. Detect candidate name size/color, body margins, and body indentation
    if page_lines:
        body_heights = []
        heading_xs = []
        body_xs = []
        name_ln = None
        for ln in page_lines:
            det = _detect_source_cv_section(ln['text'])
            if name_ln is None and det is None and _is_plausible_name_line(ln['text']):
                name_ln = ln
                design.name_box = (ln['x0'], ln['y0'], ln['x1'], ln['y1'])
                # If name sits directly below the photo, reinforce stacked_top placement
                if photo_box is not None and design.photo_placement != 'in_sidebar':
                    if ln['y0'] >= photo_box[3] - 14:
                        design.photo_placement = 'stacked_top'
                    elif ln['y1'] > photo_box[1] and ln['y0'] < photo_box[3]:
                        design.photo_placement = 'side_by_side'
            if det is not None and det[0] not in ('__skip__', 'contact'):
                heading_xs.append(ln['x0'])
            elif ln is not name_ln:
                body_heights.append(ln['height'])
                body_xs.append((ln['x0'], ln['x1']))

        if body_heights and name_ln is not None:
            med_body_h = float(np.median(body_heights))
            ratio = name_ln['height'] / max(8.0, med_body_h)
            if ratio <= 1.28:
                design.name_scale = 1.22
            else:
                design.name_scale = max(1.30, min(2.55, ratio))
            if name_ln.get('color') and _rgb_luminance(name_ln['color']) < 200.0:
                design.name_color = name_ln['color']
            elif design.heading_style == 'bar' and design.heading_bar_color:
                design.name_color = (75, 85, 95)

        if body_xs:
            xs0 = [b[0] for b in body_xs]
            xs1 = [b[1] for b in body_xs]
            design.body_left_x = int(np.percentile(xs0, 10))
            design.body_right_x = int(np.percentile(xs1, 90))
            if design.layout == 'single_column':
                left_r = design.body_left_x / max(1.0, float(w))
                right_r = (w - design.body_right_x) / max(1.0, float(w))
                margin_r = min(left_r, right_r)
                design.body_margin_ratio = max(0.03, min(0.11, margin_r * 0.65))

        # Detect whether body lines after headings or sub-levels are indented
        if heading_xs and body_xs:
            h_base_x = float(np.median(heading_xs))
            indented_cnt = sum(1 for x0, _ in body_xs if (x0 - h_base_x) >= 18.0 and (x0 - h_base_x) <= w * 0.12)
            if indented_cnt >= 3:
                design.body_indent = True

    return design


def _analyze_source_design(cv_bytes, is_pdf=False, page0_ocr_words=None):
    """Return a SourceCvDesign for the CURRENT uploaded CV's first page (image or PDF)."""
    try:
        if is_pdf and FITZ_AVAILABLE:
            pil_img = _pdf_page_to_image(cv_bytes, dpi=150, page_index=0)
        else:
            frames = _image_all_frames(cv_bytes)
            pil_img = frames[0].convert("RGB") if frames else Image.open(io.BytesIO(cv_bytes)).convert("RGB")
        page_lines = _collect_page0_line_boxes(cv_bytes, is_pdf=is_pdf, pil_img=pil_img, page0_ocr_words=page0_ocr_words)
        return _analyze_source_design_from_image(pil_img, page_lines=page_lines, cv_bytes=cv_bytes, is_pdf=is_pdf)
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


def _draw_rectangular_profile_photo(page_img: Image.Image, profile_img_bytes: bytes,
                                    x0: int, y0: int, max_w: int, max_h: int,
                                    has_frame: bool = True, center_in_box: bool = True):
    """Draw a crisp rectangular portrait preserving its natural aspect ratio.

    Returns ``(rx0, ry0, rx1, ry1)`` of the drawn photo (including frame), or None.
    """
    if not profile_img_bytes or max_w < 24 or max_h < 24:
        return None
    try:
        pimg = Image.open(io.BytesIO(profile_img_bytes))
        try:
            pimg = ImageOps.exif_transpose(pimg)
        except Exception:
            pass
        pimg = pimg.convert("RGB")
        sw, sh = pimg.size
        if sw <= 0 or sh <= 0:
            return None

        scale = min(max_w / float(sw), max_h / float(sh))
        dw = max(20, int(round(sw * scale)))
        dh = max(20, int(round(sh * scale)))
        pimg = pimg.resize((dw, dh), Image.LANCZOS)

        px = x0 + ((max_w - dw) // 2 if center_in_box else 0)
        py = y0

        draw = ImageDraw.Draw(page_img)
        if has_frame:
            mat = 3
            # Subtle right/bottom shadow + crisp thin gray frame + clean white mat
            draw.rectangle([(px - mat + 2, py - mat + 2), (px + dw + mat + 2, py + dh + mat + 2)], fill=(215, 215, 215))
            draw.rectangle([(px - mat, py - mat), (px + dw + mat, py + dh + mat)], fill=(255, 255, 255), outline=(165, 165, 165), width=1)
            page_img.paste(pimg, (px, py))
            return (px - mat, py - mat, px + dw + mat + 2, py + dh + mat + 2)
        else:
            page_img.paste(pimg, (px, py))
            return (px, py, px + dw, py + dh)
    except Exception as e:
        print(f"Error drawing rectangular profile photo: {e}")
        return None


def _draw_centered_line(draw: ImageDraw.ImageDraw, cx: int, y: int, text: str, font, fill):
    """Draw a single horizontally-centered Arabic/bilingual line around *cx*."""
    prep = prepare_arabic_text(text)
    if not prep:
        return 0
    bx0, by0, bx1, by1 = draw.textbbox((0, 0), prep, font=font)
    tw = bx1 - bx0
    th = by1 - by0
    tx = cx - tw / 2.0 - bx0
    draw.text((int(round(tx)), int(round(y - by0))), prep, fill=fill, font=font)
    return max(12, th)


def _draw_styled_section_heading(draw: ImageDraw.ImageDraw, x0: int, x1: int, y: int,
                                 t_lines: list, h_spec: dict, font, style: str,
                                 heading_color, bar_color, bar_text_color,
                                 align: str = 'right', pad_x: int = 14, sf: float = 1.0):
    """Draw a section heading matching the source CV's detected heading style."""
    line_h = h_spec['line_h']
    line_gap = h_spec['line_gap']
    if style == 'bar':
        bar_h = h_spec['box_h']
        fill_bg = bar_color or _CV_COLOR_BAR_BG
        fill_txt = bar_text_color or _CV_COLOR_BAR_TEXT
        draw.rectangle([(x0, y), (x1, y + bar_h)], fill=fill_bg)
        total_text_h = len(t_lines) * line_h + max(0, len(t_lines) - 1) * line_gap
        cur_y = y + (bar_h - total_text_h) / 2.0
        cx = (x0 + x1) / 2.0
        for ln in t_lines:
            prep = prepare_arabic_text(ln)
            bx0, by0, bx1, by1 = draw.textbbox((0, 0), prep, font=font)
            tw, th = bx1 - bx0, by1 - by0
            tx = (cx - tw / 2.0 - bx0) if align == 'center' else ((x1 - pad_x) - tw - bx0)
            ty = cur_y + (line_h - th) / 2.0 - by0
            draw.text((int(round(tx)), int(round(ty))), prep, fill=fill_txt, font=font)
            cur_y += line_h + line_gap
        return

    cur_y = y
    last_tx0 = x0
    last_tx1 = x1
    last_bottom = y + line_h
    for ln in t_lines:
        prep = prepare_arabic_text(ln)
        bx0, by0, bx1, by1 = draw.textbbox((0, 0), prep, font=font)
        tw, th = bx1 - bx0, by1 - by0
        if align == 'center':
            tx = (x0 + x1) / 2.0 - tw / 2.0 - bx0
        else:
            tx = x1 - tw - bx0
        draw.text((int(round(tx)), int(round(cur_y - by0))), prep, fill=heading_color, font=font)
        last_tx0 = int(round(tx + bx0))
        last_tx1 = int(round(tx + bx1))
        last_bottom = int(round(cur_y + th))
        cur_y += line_h + line_gap

    if style == 'underline':
        ul_y = last_bottom + max(3, int(round(4 * sf)))
        ul_w = max(1, int(round(1.8 * sf)))
        draw.line([(last_tx0, ul_y), (last_tx1, ul_y)], fill=heading_color, width=ul_w)
    elif style == 'rule_below':
        rule_y = last_bottom + max(5, int(round(6 * sf)))
        rule_w = max(1, int(round(1.5 * sf)))
        # Soften pure-black full-width rule slightly so it stays refined
        r_col = heading_color if _is_chromatic(heading_color) else (150, 150, 150)
        draw.line([(x0, rule_y), (x1, rule_y)], fill=r_col, width=rule_w)


def _measure_styled_heading(title: str, font, max_w: int, style: str, pad_x: int, pad_y: int,
                            sf: float, draw: ImageDraw.ImageDraw):
    """Measure wrapped heading lines and box height for any detected heading style."""
    avail_w = max(40, max_w - (2 * pad_x if style == 'bar' else 0))
    t_lines = wrap_arabic_text(title, font, avail_w, draw) or [title]
    sample_bbox = draw.textbbox((0, 0), prepare_arabic_text(t_lines[0]), font=font)
    line_h = max(14, sample_bbox[3] - sample_bbox[1])
    line_gap = max(4, int(round(line_h * 0.32)))
    total_text_h = len(t_lines) * line_h + max(0, len(t_lines) - 1) * line_gap
    if style == 'bar':
        box_h = total_text_h + 2 * pad_y
    elif style == 'underline':
        box_h = total_text_h + max(6, int(round(7 * sf)))
    elif style == 'rule_below':
        box_h = total_text_h + max(9, int(round(10 * sf)))
    else:
        box_h = total_text_h + max(3, int(round(3 * sf)))
    return t_lines, {'box_h': box_h, 'line_h': line_h, 'line_gap': line_gap}


def _build_adaptive_blocks(sections, col_left: int, col_right: int, fonts: dict,
                           sf: float, measure_draw: ImageDraw.ImageDraw,
                           design: SourceCvDesign, is_sidebar: bool = False,
                           palette: dict | None = None):
    """Build atomic, pre-measured RTL drawable blocks honoring the source CV's design.

    Never double-applies ``prepare_arabic_text``: always wraps logical Arabic
    text first via ``wrap_arabic_text`` and shapes each visual line once on draw.
    Supports: paragraph, kv_table (aligned RTL key : value), edu_sublevels
    (Tertiary/Secondary/Primary with indented children), education, experience,
    cards, and list.
    """
    pal = palette or {
        'heading': design.heading_color or (35, 35, 35),
        'bar_bg': design.heading_bar_color or _CV_COLOR_BAR_BG,
        'bar_txt': design.heading_text_color or _CV_COLOR_BAR_TEXT,
        'subhead': (42, 42, 42),
        'body': (55, 55, 55),
        'muted': (100, 100, 100),
    }

    h_style = design.heading_style or 'rule_below'
    bar_font = fonts['bar_side'] if is_sidebar else fonts['bar']
    sub_font = fonts['side_bold'] if is_sidebar else fonts['subhead']
    body_font = fonts['side_body'] if is_sidebar else fonts['body']
    small_font = fonts['small']

    bar_inset = int(round(14 * sf)) if (is_sidebar and h_style == 'bar') else 0
    text_pad_x = int(round(15 * sf)) if is_sidebar else int(round(4 * sf))
    bar_x0 = col_left + bar_inset
    bar_x1 = col_right - bar_inset
    text_left = col_left + text_pad_x
    text_right = col_right - text_pad_x
    text_w = max(60, text_right - text_left)

    bar_pad_x = int(round(12 * sf)) if is_sidebar else int(round(16 * sf))
    bar_pad_y = int(round(9 * sf))
    lh_body = max(17, int(round((24 if is_sidebar else 27) * sf)))
    lh_sub = max(18, int(round((25 if is_sidebar else 28) * sf)))
    lh_small = max(15, int(round(22 * sf)))
    sec_gap = int(round((18 if is_sidebar else 22) * sf))
    after_hdr_gap = int(round((10 if h_style == 'bar' else 11) * sf))
    indent_px = int(round(32 * sf)) if (not is_sidebar) else int(round(14 * sf))

    blocks = []

    def _make_hdr_block(title: str, top_gap: int):
        hx0 = bar_x0 if h_style == 'bar' else text_left
        hx1 = bar_x1 if h_style == 'bar' else text_right
        t_lines, h_spec = _measure_styled_heading(
            title, bar_font, hx1 - hx0, h_style, bar_pad_x, bar_pad_y, sf, measure_draw
        )
        total_h = top_gap + h_spec['box_h'] + after_hdr_gap
        align_mode = 'center' if (is_sidebar and h_style == 'bar') else 'right'

        def _draw(d, y, _tl=t_lines, _hs=h_spec, _x0=hx0, _x1=hx1, _am=align_mode):
            _draw_styled_section_heading(
                d, _x0, _x1, y + top_gap, _tl, _hs, bar_font, h_style,
                pal['heading'], pal['bar_bg'], pal['bar_txt'],
                align=_am, pad_x=bar_pad_x, sf=sf,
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
        hdr_blk = _make_hdr_block(sec['title'], top_gap)
        sec_items = []
        kind = sec['kind']

        if kind == 'paragraph':
            para_gap = int(round(7 * sf))
            p_indent = indent_px if (design.body_indent and not is_sidebar) else 0
            p_right = text_right - p_indent
            p_w = max(80, p_right - text_left)
            for p_idx, p in enumerate(sec['paragraphs']):
                wlines = wrap_arabic_text(p, body_font, p_w, measure_draw)
                if not wlines:
                    continue
                bh = len(wlines) * lh_body + (para_gap if p_idx < len(sec['paragraphs']) - 1 else 0)

                def _draw_para(d, y, _wl=wlines, _pr=p_right, _pw=p_w):
                    cy = y
                    for wl in _wl:
                        _draw_rtl_line(d, _pr, cy, wl, body_font, pal['body'], _pw)
                        cy += lh_body
                sec_items.append((bh, _draw_para))

        elif kind == 'kv_table':
            rows = sec['rows']
            row_gap = int(round(4 * sf))
            # Measure consistent label column width so colons align vertically
            max_lbl_w = 0
            for rtype, lbl, _val in rows:
                if rtype == 'kv' and lbl:
                    bb = measure_draw.textbbox((0, 0), prepare_arabic_text(lbl), font=body_font)
                    max_lbl_w = max(max_lbl_w, bb[2] - bb[0])
            min_lbl = int(round(text_w * 0.14))
            cap_lbl = int(round(text_w * (0.42 if is_sidebar else 0.30)))
            label_col_w = max(min_lbl, min(cap_lbl, max_lbl_w + int(round(8 * sf))))
            colon_gap = int(round(12 * sf))
            colon_x = text_right - label_col_w - colon_gap
            val_right = colon_x - colon_gap
            val_max_w = max(70, val_right - text_left)

            for r_idx, (rtype, lbl, val) in enumerate(rows):
                extra = row_gap if r_idx < len(rows) - 1 else 0
                if rtype == 'kv':
                    val_lines = wrap_arabic_text(val, body_font, val_max_w, measure_draw) or [val]
                    lbl_lines = wrap_arabic_text(lbl, body_font, label_col_w, measure_draw) or [lbl]
                    n_rows = max(len(val_lines), len(lbl_lines))
                    bh = n_rows * lh_body + extra

                    def _draw_kv(d, y, _ll=lbl_lines, _vl=val_lines, _cx=colon_x, _vr=val_right, _vw=val_max_w, _lw=label_col_w):
                        cy_l = y
                        for ll in _ll:
                            _draw_rtl_line(d, text_right, cy_l, ll, body_font, pal['body'], _lw)
                            cy_l += lh_body
                        cbx0, _cby0, cbx1, _cby1 = d.textbbox((0, 0), ":", font=body_font)
                        d.text((int(round(_cx - (cbx1 - cbx0) / 2.0 - cbx0)), int(round(y))), ":", fill=pal['body'], font=body_font)
                        cy_v = y
                        for vl in _vl:
                            _draw_rtl_line(d, _vr, cy_v, vl, body_font, pal['body'], _vw)
                            cy_v += lh_body
                    sec_items.append((bh, _draw_kv))
                else:
                    wlines = wrap_arabic_text(lbl, body_font, text_w, measure_draw)
                    if not wlines:
                        continue
                    bh = len(wlines) * lh_body + extra

                    def _draw_plain(d, y, _wl=wlines):
                        cy = y
                        for wl in _wl:
                            _draw_rtl_line(d, text_right, cy, wl, body_font, pal['body'], text_w)
                            cy += lh_body
                    sec_items.append((bh, _draw_plain))

        elif kind == 'edu_sublevels':
            groups = sec['groups']
            grp_gap = int(round(14 * sf))
            child_right = text_right - indent_px
            child_w = max(80, child_right - text_left)
            for g_idx, grp in enumerate(groups):
                g_top = grp_gap if g_idx > 0 else 0
                hd = grp.get('heading', '')
                lns = grp.get('lines', [])
                hd_lines = wrap_arabic_text(hd, sub_font, text_w, measure_draw) if hd else []
                child_wrapped = [wrap_arabic_text(ln, body_font, child_w, measure_draw) for ln in lns]
                child_wrapped = [wl for wl in child_wrapped if wl]

                hd_h = g_top + (len(hd_lines) * lh_sub + int(round(3 * sf)) if hd_lines else 0)
                children_h = sum(len(wl) * lh_body for wl in child_wrapped)
                total_g_h = hd_h + children_h

                def _draw_edu_grp(d, y, _gt=g_top, _hl=hd_lines, _cw=child_wrapped, _cr=child_right, _cwid=child_w):
                    cy = y + _gt
                    for hl in _hl:
                        _draw_rtl_line(d, text_right, cy, hl, sub_font, pal['subhead'], text_w)
                        cy += lh_sub
                    if _hl:
                        cy += int(round(3 * sf))
                    for wl_list in _cw:
                        for wl in wl_list:
                            _draw_rtl_line(d, _cr, cy, wl, body_font, pal['body'], _cwid)
                            cy += lh_body
                if total_g_h > 0:
                    sec_items.append((total_g_h, _draw_edu_grp))

        elif kind == 'experience':
            job_gap = int(round(12 * sf))
            duty_gap = int(round(2 * sf))
            for j_idx, job in enumerate(sec['jobs']):
                role = job.get('role', '')
                company = job.get('company', '')
                dates = job.get('dates', []) or []
                duties = job.get('duties', []) or []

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
                        _draw_rtl_line(d, text_right, cy_r, rl, sub_font, pal['subhead'], _rw)
                        cy_r += lh_sub
                    for cl in _cl:
                        _draw_rtl_line(d, text_right, cy_r, cl, body_font, pal['muted'], _rw)
                        cy_r += lh_body
                    cy_l = y + int(round(2 * sf))
                    for dt_s in _dts:
                        _draw_ltr_line(d, text_left, cy_l, dt_s, small_font, pal['muted'])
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
                            _draw_rtl_line(d, text_right, cy, wl, body_font, pal['body'], text_w)
                            cy += lh_body
                    duty_blocks.append((dh, _draw_duty))

                if hdr_h > 0 and duty_blocks:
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
            if len(edu_items) >= 2 and not is_sidebar and design.layout == 'two_column':
                half_gap = int(round(24 * sf))
                half_w = max(80, (text_w - half_gap) // 2)
                for pair_i in range(0, len(edu_items), 2):
                    pair = edu_items[pair_i:pair_i + 2]
                    measured_pair = []
                    max_col_h = 0
                    for ed in pair:
                        ed_lines = []
                        for ln in ed.get('lines', []):
                            ed_lines.append((wrap_arabic_text(ln, sub_font, half_w, measure_draw), sub_font, lh_sub, pal['subhead']))
                        yr = ed.get('year', '')
                        if yr:
                            ed_lines.append((wrap_arabic_text(yr, body_font, half_w, measure_draw), body_font, lh_body, pal['muted']))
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
                    for li, ln in enumerate(ed.get('lines', [])):
                        f = sub_font if li == 0 else body_font
                        lh = lh_sub if li == 0 else lh_body
                        col = pal['subhead'] if li == 0 else pal['body']
                        ed_lines.append((wrap_arabic_text(ln, f, text_w, measure_draw), f, lh, col))
                    if ed.get('year'):
                        ed_lines.append((wrap_arabic_text(ed['year'], body_font, text_w, measure_draw), body_font, lh_body, pal['muted']))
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
                        rows_spec.append((wl, sub_font, lh_sub, pal['subhead']))
                for m_ln in card.get('meta', []):
                    wl = wrap_arabic_text(m_ln, body_font, text_w, measure_draw)
                    if wl:
                        rows_spec.append((wl, body_font, lh_body, pal['muted']))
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
            use_bullets = bool(sec.get('has_bullets', False))
            for ii, it in enumerate(sec['items']):
                disp = ('• ' + it) if (use_bullets and not it.startswith(('•', '-', '*'))) else it
                wlines = wrap_arabic_text(disp, body_font, text_w, measure_draw)
                if not wlines:
                    continue
                bh = len(wlines) * lh_body + (item_gap if ii < len(sec['items']) - 1 else 0)

                def _draw_item(d, y, _wl=wlines):
                    cy = y
                    for wl in _wl:
                        _draw_rtl_line(d, text_right, cy, wl, body_font, pal['body'], text_w)
                        cy += lh_body
                sec_items.append((bh, _draw_item))

        if sec_items:
            blocks.append(_merge_blocks(hdr_blk, sec_items[0]))
            blocks.extend(sec_items[1:])

    return blocks


def _draw_source_design_primitives(draw: ImageDraw.ImageDraw, design: SourceCvDesign,
                                   content_left: int, content_right: int, content_w: int,
                                   content_top: int, content_bottom: int,
                                   profile_img_bytes: bytes | None) -> int:
    """Compatibility helper that draws a top accent bar (if present) and returns the y below it."""
    zone_bottom = content_top
    bar = design.top_accent_bar or design.top_band
    if bar:
        bh = max(5, min(18, int(round((content_bottom - content_top) * float(bar.get('height_ratio', 0.008))))))
        draw.rectangle([(content_left, content_top), (content_right, content_top + bh)], fill=bar['color'])
        zone_bottom = content_top + bh + 16
    draw.photo_rect = None
    draw.photo_img = None
    return zone_bottom


def _render_source_design_on_background_pages(text_lines, bg_bytes, bg_ext, header_px, footer_px,
                                              profile_img_bytes=None, source_design=None,
                                              left_cm=1.0, right_cm=1.0):
    """
    Render the Arabic-extracted CV on the company letterhead using the CURRENT
    source CV's own visual design & layout (single-column OR two-column, top
    accent bar OR top banner, rectangular OR circular photo, underlined / bar /
    ruled / plain headings, aligned key-value tables, and indented sub-levels).

    - Keeps candidate name strictly untranslated; drops CONTACT for privacy.
    - Preserves the exact Arabic translation pipeline (``translate_lines_to_arabic``).
    - Paginates losslessly over as many letterhead pages as needed.
    - Never paints the source CV's white paper background or reuses another CV's layout.
    Returns: (page_png_bytes_list, pdf_bytes_with_all_pages)
    """
    if not BIDI_AVAILABLE:
        try:
            import streamlit as st
            st.warning("⚠️ " + ("مكتبات اتجاه النص العربي (arabic_reshaper, python-bidi) غير مثبتة على الخادم. سيظهر النص العربي من اليمين لليسار ولكن قد تبدو الحروف منفصلة." if st.session_state.get('lang') == 'ar' else "Arabic BiDi libraries not installed on server. Arabic text will display right-to-left but letters may appear unconnected."))
        except Exception:
            pass

    design = source_design if isinstance(source_design, SourceCvDesign) else SourceCvDesign()

    if bg_ext == 'pdf':
        bg_template = _pdf_page_to_image(bg_bytes, dpi=150)
    else:
        bg_template = Image.open(io.BytesIO(bg_bytes)).convert("RGB")
    bg_w, bg_h = bg_template.size

    # Safe content area strictly below letterhead header and above footer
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

    # Parse CV preserving source section order, header lines, and sub-levels
    parsed = parse_cv_for_source_design(text_lines, design=design)
    cand_name = parsed['name']
    header_lines = parsed.get('header_lines', []) or []
    all_sections = parsed.get('sections', []) or []
    sidebar_sections = parsed.get('sidebar', []) or []
    main_sections = parsed.get('main', []) or []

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

    measure_draw = ImageDraw.Draw(bg_template.copy())
    has_photo = bool(profile_img_bytes)

    def _palette_for_bg(bg_rgb):
        dark_bg = bg_rgb is not None and _rgb_luminance(bg_rgb) < 145.0
        if dark_bg:
            return {
                'heading': (255, 255, 255),
                'bar_bg': tuple(min(255, c + 28) for c in bg_rgb),
                'bar_txt': (255, 255, 255),
                'subhead': (255, 255, 255),
                'body': (236, 240, 244),
                'muted': (205, 212, 220),
            }
        return {
            'heading': design.heading_color or (35, 35, 35),
            'bar_bg': design.heading_bar_color or _CV_COLOR_BAR_BG,
            'bar_txt': design.heading_text_color or _CV_COLOR_BAR_TEXT,
            'subhead': (42, 42, 42),
            'body': (55, 55, 55),
            'muted': (102, 102, 102),
        }

    def _draw_top_banner_block(page_img: Image.Image, draw: ImageDraw.ImageDraw,
                               fonts_use: dict, sf_use: float) -> int:
        """Draw a source-detected colored top header banner with photo + name + subtitle."""
        bn = design.top_banner
        b_col = bn['color']
        txt_col = bn.get('text_color') or _contrast_text_color(b_col)
        sub_col = (232, 236, 242) if _rgb_luminance(b_col) < 148.0 else (85, 85, 85)
        avail_h = content_bottom - content_top
        banner_h = max(int(round(125 * sf_use)), min(int(round(230 * sf_use)), int(round(avail_h * float(bn.get('height_ratio', 0.14))))))
        draw.rectangle([(content_left, content_top), (content_right, content_top + banner_h)], fill=b_col)

        pad_x = int(round(24 * sf_use))
        photo_slot = 0
        if has_photo:
            p_max = max(72, banner_h - int(round(28 * sf_use)))
            photo_slot = p_max + int(round(22 * sf_use))
            if design.photo_shape == 'circle':
                cx = content_left + pad_x + p_max // 2
                cy = content_top + banner_h // 2
                _draw_circular_profile_photo(page_img, profile_img_bytes, cx, cy, p_max, max(32, p_max - int(round(10 * sf_use))))
            else:
                _draw_rectangular_profile_photo(
                    page_img, profile_img_bytes,
                    content_left + pad_x, content_top + (banner_h - p_max) // 2,
                    p_max, p_max, has_frame=False, center_in_box=True,
                )

        text_r = content_right - pad_x
        text_l = content_left + pad_x + photo_slot
        text_max_w = max(120, text_r - text_l)
        name_px = int(round(max(24, min(44, 18.5 * design.name_scale)) * sf_use))
        name_font = _fit_single_line_font(cand_name, fonts_use.get('bold_path'), text_max_w, draw, max_px=name_px, min_px=max(18, int(round(20 * sf_use))))
        name_lines = wrap_arabic_text(cand_name, name_font, text_max_w, draw) or [cand_name]
        sub_font = fonts_use['body']
        sub_lines = []
        for hl in header_lines:
            sub_lines.extend(wrap_arabic_text(hl, sub_font, text_max_w, draw) or [hl])

        lh_n = max(24, int(round((name_px + 8) * 1.0)))
        lh_s = max(18, int(round(24 * sf_use)))
        total_th = len(name_lines) * lh_n + (int(round(6 * sf_use)) + len(sub_lines) * lh_s if sub_lines else 0)
        cy = content_top + max(10, (banner_h - total_th) // 2)
        for nl in name_lines:
            _draw_rtl_line(draw, text_r, cy, nl, name_font, txt_col, text_max_w)
            cy += lh_n
        if sub_lines:
            cy += int(round(6 * sf_use))
            for sl in sub_lines:
                _draw_rtl_line(draw, text_r, cy, sl, sub_font, sub_col, text_max_w)
                cy += lh_s
        return content_top + banner_h + int(round(18 * sf_use))

    # ════════════════════════════════════════════════════════════════════════
    # MODE A: TWO-COLUMN ADAPTIVE LAYOUT (only when CURRENT CV is two-column)
    # ════════════════════════════════════════════════════════════════════════
    if design.layout == 'two_column' and sidebar_sections and main_sections:
        sb_ratio = max(0.25, min(0.38, float(design.sidebar_width_ratio or 0.305)))
        sidebar_w = int(round(content_w * sb_ratio))
        col_gap = int(round(content_w * 0.026))
        sidebar_right = content_right
        sidebar_left = sidebar_right - sidebar_w
        main_right = sidebar_left - col_gap
        main_left = content_left
        main_w = max(120, main_right - main_left)

        sb_pal = _palette_for_bg(design.sidebar_color)
        main_pal = _palette_for_bg(None)

        # Estimate page-1 header height
        top_y_after_decor = content_top
        if design.top_banner is not None:
            avail_h = content_bottom - content_top
            bh = max(int(round(125 * base_sf)), min(int(round(230 * base_sf)), int(round(avail_h * float(design.top_banner.get('height_ratio', 0.14))))))
            top_y_after_decor = content_top + bh + int(round(18 * base_sf))
        elif design.top_accent_bar is not None:
            ab_h = max(5, min(16, int(round((content_bottom - content_top) * float(design.top_accent_bar.get('height_ratio', 0.008))))))
            top_y_after_decor = content_top + ab_h + int(round(14 * base_sf))

        ring_d = int(round(sidebar_w * 0.66))
        photo_d = max(24, ring_d - int(round(18 * base_sf)))
        photo_top = top_y_after_decor + int(round(18 * base_sf))
        photo_cx = (sidebar_left + sidebar_right) // 2
        photo_cy = photo_top + ring_d // 2

        if design.top_banner is not None:
            header_zone_bottom = top_y_after_decor
        elif has_photo:
            header_zone_bottom = photo_top + ring_d + int(round(20 * base_sf))
        else:
            header_zone_bottom = top_y_after_decor + int(round(92 * base_sf))

        page1_body_h = max(160, content_bottom - header_zone_bottom - int(round(10 * base_sf)))

        chosen_sf = base_sf
        chosen_fonts = None
        sb_blocks = []
        mb_blocks = []
        for mult in (1.0, 0.93, 0.87, 0.81):
            trial_sf = base_sf * mult
            trial_fonts = _get_cv_template_fonts(trial_sf)
            sb = _build_adaptive_blocks(
                sidebar_sections, sidebar_left, sidebar_right, trial_fonts,
                trial_sf, measure_draw, design, is_sidebar=True, palette=sb_pal,
            )
            mb = _build_adaptive_blocks(
                main_sections, main_left, main_right, trial_fonts,
                trial_sf, measure_draw, design, is_sidebar=False, palette=main_pal,
            )
            peak_h = max(sum(h for h, _ in sb), sum(h for h, _ in mb))
            if mult == 1.0:
                chosen_sf, chosen_fonts, sb_blocks, mb_blocks = trial_sf, trial_fonts, sb, mb
                if peak_h <= page1_body_h or peak_h > page1_body_h * 1.38:
                    break
            else:
                if peak_h <= page1_body_h:
                    chosen_sf, chosen_fonts, sb_blocks, mb_blocks = trial_sf, trial_fonts, sb, mb
                    break
                if mult == 0.81 and peak_h <= page1_body_h * 1.08:
                    chosen_sf, chosen_fonts, sb_blocks, mb_blocks = trial_sf, trial_fonts, sb, mb

        pages = []
        sb_idx = 0
        mb_idx = 0
        page_num = 0
        max_pages = 20

        while page_num < max_pages and (page_num == 0 or sb_idx < len(sb_blocks) or mb_idx < len(mb_blocks)):
            page_img = bg_template.copy()
            draw = ImageDraw.Draw(page_img)

            cols_top = top_y_after_decor if page_num == 0 else content_top
            if page_num == 0 and design.top_banner is not None:
                cols_top = _draw_top_banner_block(page_img, draw, chosen_fonts, chosen_sf)
            elif page_num == 0 and design.top_accent_bar is not None:
                ab_h = max(5, min(16, int(round((content_bottom - content_top) * float(design.top_accent_bar.get('height_ratio', 0.008))))))
                draw.rectangle([(content_left, content_top), (content_right, content_top + ab_h)], fill=design.top_accent_bar['color'])
                cols_top = content_top + ab_h + int(round(14 * chosen_sf))

            # Paint sidebar background ONLY in the source CV's ACTUAL sidebar color;
            # for white-background two-column CVs draw a clean thin separator line.
            if design.sidebar_color is not None:
                draw.rectangle([(sidebar_left, cols_top), (sidebar_right, content_bottom)], fill=design.sidebar_color)
            else:
                sep_x = (sidebar_left + main_right) // 2
                draw.line([(sep_x, cols_top), (sep_x, content_bottom)], fill=(215, 215, 215), width=1)

            if page_num == 0 and design.top_banner is None:
                photo_drawn = False
                if has_photo:
                    if design.photo_shape == 'circle':
                        photo_drawn = _draw_circular_profile_photo(
                            page_img, profile_img_bytes, photo_cx, photo_cy, ring_d, photo_d
                        )
                    else:
                        p_box_w = int(round(sidebar_w * 0.72))
                        p_box_h = int(round(ring_d * 1.05))
                        res = _draw_rectangular_profile_photo(
                            page_img, profile_img_bytes,
                            sidebar_left + (sidebar_w - p_box_w) // 2, photo_top,
                            p_box_w, p_box_h, has_frame=design.photo_has_frame, center_in_box=True,
                        )
                        photo_drawn = res is not None

                cur_hdr_bottom = header_zone_bottom if (photo_drawn or not has_photo) else (cols_top + int(round(92 * chosen_sf)))

                # Candidate Name (UNTRANSLATED) + optional header_lines in main column
                name_max_px = int(round(max(24, min(46, 19.0 * design.name_scale)) * chosen_sf))
                name_font = _fit_single_line_font(
                    cand_name, chosen_fonts.get('bold_path'), max(100, main_w - int(round(8 * chosen_sf))),
                    draw, max_px=name_max_px, min_px=max(18, int(round(20 * chosen_sf))),
                )
                name_lines = wrap_arabic_text(cand_name, name_font, max(100, main_w - int(round(8 * chosen_sf))), draw) or [cand_name]
                name_line_h = []
                for nl in name_lines:
                    bb = draw.textbbox((0, 0), prepare_arabic_text(nl), font=name_font)
                    name_line_h.append((bb[3] - bb[1], bb[1]))
                sub_font = chosen_fonts['body']
                sub_lines = []
                for hl in header_lines:
                    sub_lines.extend(wrap_arabic_text(hl, sub_font, max(100, main_w - int(round(8 * chosen_sf))), draw) or [hl])
                lh_s = max(17, int(round(24 * chosen_sf)))
                name_gap = int(round(8 * chosen_sf))
                total_nh = sum(h for h, _ in name_line_h) + max(0, len(name_lines) - 1) * name_gap
                if sub_lines:
                    total_nh += int(round(8 * chosen_sf)) + len(sub_lines) * lh_s
                ny = cols_top + max(8, int(round((cur_hdr_bottom - cols_top - total_nh) / 2.0)))
                for nl, (nl_h, nl_y0) in zip(name_lines, name_line_h):
                    prep = prepare_arabic_text(nl)
                    bx0, by0, bx1, by1 = draw.textbbox((0, 0), prep, font=name_font)
                    draw.text((int(round(main_right - (bx1 - bx0) - bx0)), int(round(ny - nl_y0))), prep, fill=design.name_color, font=name_font)
                    ny += nl_h + name_gap
                if sub_lines:
                    ny += int(round(4 * chosen_sf))
                    for sl in sub_lines:
                        _draw_rtl_line(draw, main_right, ny, sl, sub_font, main_pal['muted'], main_w)
                        ny += lh_s

                col_start_y = max(cur_hdr_bottom, ny + int(round(10 * chosen_sf)))
            else:
                col_start_y = cols_top + int(round(10 * chosen_sf))

            y_sb = col_start_y
            sb_drawn = 0
            while sb_idx < len(sb_blocks):
                bh, bfn = sb_blocks[sb_idx]
                if sb_drawn > 0 and (y_sb + bh) > content_bottom:
                    break
                bfn(draw, y_sb)
                y_sb += bh
                sb_idx += 1
                sb_drawn += 1

            y_mb = col_start_y
            mb_drawn = 0
            while mb_idx < len(mb_blocks):
                bh, bfn = mb_blocks[mb_idx]
                if mb_drawn > 0 and (y_mb + bh) > content_bottom:
                    break
                bfn(draw, y_mb)
                y_mb += bh
                mb_idx += 1
                mb_drawn += 1

            pages.append(page_img)
            page_num += 1
            if sb_drawn == 0 and mb_drawn == 0:
                break

        png_list, pdf_bytes = _pil_images_to_png_list_and_pdf(pages)
        return png_list, pdf_bytes

    # ════════════════════════════════════════════════════════════════════════
    # MODE B: SINGLE-COLUMN ADAPTIVE LAYOUT (classic / modern / plain CVs)
    # ════════════════════════════════════════════════════════════════════════
    inner_margin = int(round(content_w * max(0.03, min(0.11, float(design.body_margin_ratio or 0.06)))))
    body_left = content_left + inner_margin
    body_right = content_right - inner_margin
    body_w = max(200, body_right - body_left)
    main_pal = _palette_for_bg(None)

    # Measure Page-1 header zone (top bar/banner + photo + untranslated name + subtitle)
    def _measure_single_header_h(fonts_use: dict, sf_use: float) -> int:
        y = content_top
        if design.top_banner is not None:
            avail_h = content_bottom - content_top
            bh = max(int(round(125 * sf_use)), min(int(round(230 * sf_use)), int(round(avail_h * float(design.top_banner.get('height_ratio', 0.14))))))
            return y + bh + int(round(20 * sf_use))

        if design.top_accent_bar is not None:
            ab_h = max(5, min(16, int(round((content_bottom - content_top) * float(design.top_accent_bar.get('height_ratio', 0.008))))))
            y += ab_h + int(round(20 * sf_use))

        name_px = int(round(max(20, min(44, 18.5 * design.name_scale)) * sf_use))
        name_font = _fit_single_line_font(cand_name, fonts_use.get('bold_path'), body_w, measure_draw, max_px=name_px, min_px=max(16, int(round(18 * sf_use))))
        name_lines = wrap_arabic_text(cand_name, name_font, body_w, measure_draw) or [cand_name]
        lh_n = max(22, int(round(name_px * 1.30)))
        lh_s = max(18, int(round(25 * sf_use)))
        sub_lines = []
        for hl in header_lines:
            sub_lines.extend(wrap_arabic_text(hl, fonts_use['body'], body_w, measure_draw) or [hl])
        text_block_h = len(name_lines) * lh_n + (int(round(4 * sf_use)) + len(sub_lines) * lh_s if sub_lines else 0)

        if has_photo:
            target_ph = int(round((content_bottom - content_top) * float(design.photo_h_ratio or 0.15)))
            target_ph = max(int(round(135 * sf_use)), min(int(round(220 * sf_use)), target_ph))
            if design.photo_placement == 'side_by_side':
                y += max(target_ph, text_block_h) + int(round(24 * sf_use))
            else:
                # Stacked top (photo above name + address, like classic resume)
                y += target_ph + int(round(14 * sf_use)) + text_block_h + int(round(24 * sf_use))
        else:
            y += text_block_h + int(round(22 * sf_use))
        return y

    # Auto-fit typography so a 1-page CV that barely overflows stays cleanly on 1 page
    chosen_sf = base_sf
    chosen_fonts = None
    body_blocks = []
    chosen_body_start_y = content_top

    for mult in (1.0, 0.94, 0.88, 0.82):
        trial_sf = base_sf * mult
        trial_fonts = _get_cv_template_fonts(trial_sf)
        hdr_bottom = _measure_single_header_h(trial_fonts, trial_sf)
        avail_p1 = max(160, content_bottom - hdr_bottom - int(round(8 * trial_sf)))
        blks = _build_adaptive_blocks(
            all_sections, body_left, body_right, trial_fonts,
            trial_sf, measure_draw, design, is_sidebar=False, palette=main_pal,
        )
        total_h = sum(h for h, _ in blks)
        if mult == 1.0:
            chosen_sf, chosen_fonts, body_blocks, chosen_body_start_y = trial_sf, trial_fonts, blks, hdr_bottom
            if total_h <= avail_p1 or total_h > avail_p1 * 1.38:
                break
        else:
            if total_h <= avail_p1:
                chosen_sf, chosen_fonts, body_blocks, chosen_body_start_y = trial_sf, trial_fonts, blks, hdr_bottom
                break
            if mult == 0.82 and total_h <= avail_p1 * 1.08:
                chosen_sf, chosen_fonts, body_blocks, chosen_body_start_y = trial_sf, trial_fonts, blks, hdr_bottom

    # Render single-column pages with lossless pagination
    pages = []
    blk_idx = 0
    page_num = 0
    max_pages = 20

    while page_num < max_pages and (page_num == 0 or blk_idx < len(body_blocks)):
        page_img = bg_template.copy()
        draw = ImageDraw.Draw(page_img)

        if page_num == 0:
            cur_y = content_top
            if design.top_banner is not None:
                cur_y = _draw_top_banner_block(page_img, draw, chosen_fonts, chosen_sf)
            else:
                if design.top_accent_bar is not None:
                    ab_h = max(5, min(16, int(round((content_bottom - content_top) * float(design.top_accent_bar.get('height_ratio', 0.008))))))
                    draw.rectangle([(content_left, cur_y), (content_right, cur_y + ab_h)], fill=design.top_accent_bar['color'])
                    cur_y += ab_h + int(round(20 * chosen_sf))

                name_px = int(round(max(20, min(44, 18.5 * design.name_scale)) * chosen_sf))
                sub_font = chosen_fonts['body']
                lh_s = max(18, int(round(25 * chosen_sf)))

                if has_photo:
                    target_ph = int(round((content_bottom - content_top) * float(design.photo_h_ratio or 0.15)))
                    target_ph = max(int(round(135 * chosen_sf)), min(int(round(220 * chosen_sf)), target_ph))
                    target_pw = max(int(round(115 * chosen_sf)), min(int(round(220 * chosen_sf)), int(round(target_ph * 0.92))))

                    if design.photo_placement == 'side_by_side':
                        # Photo on LEFT, candidate name + subtitle right-aligned on RIGHT (clean RTL)
                        if design.photo_shape == 'circle':
                            d_circ = min(target_pw, target_ph)
                            _draw_circular_profile_photo(
                                page_img, profile_img_bytes,
                                body_left + d_circ // 2, cur_y + d_circ // 2,
                                d_circ, max(32, d_circ - int(round(12 * chosen_sf))),
                            )
                            photo_h_used = d_circ
                            photo_w_used = d_circ
                        else:
                            rect = _draw_rectangular_profile_photo(
                                page_img, profile_img_bytes,
                                body_left, cur_y, target_pw, target_ph,
                                has_frame=design.photo_has_frame, center_in_box=False,
                            )
                            photo_w_used = (rect[2] - rect[0]) if rect else target_pw
                            photo_h_used = (rect[3] - rect[1]) if rect else target_ph

                        text_avail_w = max(140, body_right - (body_left + photo_w_used + int(round(22 * chosen_sf))))
                        name_font = _fit_single_line_font(cand_name, chosen_fonts.get('bold_path'), text_avail_w, draw, max_px=name_px, min_px=max(16, int(round(18 * chosen_sf))))
                        name_lines = wrap_arabic_text(cand_name, name_font, text_avail_w, draw) or [cand_name]
                        lh_n = max(22, int(round(name_px * 1.30)))
                        sub_lines = []
                        for hl in header_lines:
                            sub_lines.extend(wrap_arabic_text(hl, sub_font, text_avail_w, draw) or [hl])
                        tb_h = len(name_lines) * lh_n + (int(round(6 * chosen_sf)) + len(sub_lines) * lh_s if sub_lines else 0)
                        ty = cur_y + max(4, (photo_h_used - tb_h) // 2)
                        for nl in name_lines:
                            _draw_rtl_line(draw, body_right, ty, nl, name_font, design.name_color, text_avail_w)
                            ty += lh_n
                        if sub_lines:
                            ty += int(round(6 * chosen_sf))
                            for sl in sub_lines:
                                _draw_rtl_line(draw, body_right, ty, sl, sub_font, main_pal['body'], text_avail_w)
                                ty += lh_s
                        cur_y += max(photo_h_used, tb_h) + int(round(24 * chosen_sf))
                    else:
                        # Stacked top: centered portrait photo + name & address directly below it
                        cx = (body_left + body_right) // 2
                        if design.photo_shape == 'circle':
                            d_circ = min(target_pw, target_ph)
                            _draw_circular_profile_photo(
                                page_img, profile_img_bytes,
                                cx, cur_y + d_circ // 2, d_circ, max(32, d_circ - int(round(12 * chosen_sf))),
                            )
                            cur_y += d_circ + int(round(14 * chosen_sf))
                        else:
                            rect = _draw_rectangular_profile_photo(
                                page_img, profile_img_bytes,
                                cx - target_pw // 2, cur_y, target_pw, target_ph,
                                has_frame=design.photo_has_frame, center_in_box=True,
                            )
                            cur_y = (rect[3] if rect else (cur_y + target_ph)) + int(round(14 * chosen_sf))

                        name_font = _fit_single_line_font(cand_name, chosen_fonts.get('bold_path'), body_w, draw, max_px=name_px, min_px=max(16, int(round(18 * chosen_sf))))
                        name_lines = wrap_arabic_text(cand_name, name_font, body_w, draw) or [cand_name]
                        lh_n = max(22, int(round(name_px * 1.30)))
                        for nl in name_lines:
                            _draw_centered_line(draw, cx, cur_y, nl, name_font, design.name_color)
                            cur_y += lh_n
                        if header_lines:
                            cur_y += int(round(4 * chosen_sf))
                            for hl in header_lines:
                                for sl in (wrap_arabic_text(hl, sub_font, body_w, draw) or [hl]):
                                    _draw_centered_line(draw, cx, cur_y, sl, sub_font, main_pal['body'])
                                    cur_y += lh_s
                        cur_y += int(round(24 * chosen_sf))
                else:
                    # No photo: clean top candidate name + optional subtitle lines
                    name_font = _fit_single_line_font(cand_name, chosen_fonts.get('bold_path'), body_w, draw, max_px=name_px, min_px=max(18, int(round(20 * chosen_sf))))
                    name_lines = wrap_arabic_text(cand_name, name_font, body_w, draw) or [cand_name]
                    lh_n = max(24, int(round(name_px * 1.32)))
                    for nl in name_lines:
                        _draw_rtl_line(draw, body_right, cur_y, nl, name_font, design.name_color, body_w)
                        cur_y += lh_n
                    if header_lines:
                        cur_y += int(round(4 * chosen_sf))
                        for hl in header_lines:
                            for sl in (wrap_arabic_text(hl, sub_font, body_w, draw) or [hl]):
                                _draw_rtl_line(draw, body_right, cur_y, sl, sub_font, main_pal['muted'], body_w)
                                cur_y += lh_s
                    cur_y += int(round(20 * chosen_sf))
        else:
            cur_y = content_top + int(round(12 * chosen_sf))

        drawn_here = 0
        while blk_idx < len(body_blocks):
            bh, bfn = body_blocks[blk_idx]
            if drawn_here > 0 and (cur_y + bh) > content_bottom:
                break
            bfn(draw, cur_y)
            cur_y += bh
            blk_idx += 1
            drawn_here += 1

        pages.append(page_img)
        page_num += 1
        if drawn_here == 0:
            break

    png_list, pdf_bytes = _pil_images_to_png_list_and_pdf(pages)
    return png_list, pdf_bytes


# ═════════════════════════════════════════════════════════════════════════════
# In-Place Visual Layout-Preserving Arabic CV Translation on Company Letterhead
# ═════════════════════════════════════════════════════════════════════════════
# Preserves 100% of the CURRENT CV's exact original visual design (sidebars,
# ribbons, circular/framed photos, icons, cards, divider rules, colors, fonts,
# tables, and spacing), erases ONLY the source text in-place with seamless
# local background/gradient fill, mirrors LTR English CVs cleanly to RTL
# (keeping the candidate's face un-mirrored and name untranslated), renders
# the Arabic translation via the exact existing `translate_lines_to_arabic`
# pipeline in each element's original box/color/hierarchy, strips all contact
# data (phones/emails), and places every page cleanly on the company letterhead.

_INPLACE_KNOWN_CAPS_HEADINGS = (
    "PROFILE", "ABOUT ME", "SUMMARY", "PROFILE SUMMARY", "PROFESSIONAL SUMMARY",
    "CAREER OBJECTIVE", "CAREER OBJECTIVES", "OBJECTIVE", "OBJECTIVES",
    "EDUCATION", "EDUCATIONAL BACKGROUND", "EDUCATION QUALIFICATION",
    "WORK EXPERIENCE", "WORK EXPERIENCES", "EXPERIENCE", "EXPERIENCES",
    "EMPLOYMENT HISTORY", "PROFESSIONAL EXPERIENCE",
    "PERSONAL INFORMATION", "PERSONAL DETAILS", "PERSONAL PROFILE", "PERSONAL DATA",
    "SKILLS", "CORE SKILLS", "KEY SKILLS", "TECHNICAL SKILLS", "PERSONAL SKILLS",
    "LANGUAGE", "LANGUAGES", "LANGUAGES KNOWN",
    "ACHIEVEMENTS", "ACHIEVEMENTS & AWARDS", "CERTIFICATIONS", "CERTIFICATES",
    "DECLARATION", "REFERENCES", "HOBBIES", "STRENGTHS", "CONTACT", "CONTACT ME",
)


def _inplace_repair_ocr_heading(text: str) -> str:
    """Repair 1-2 char OCR glitches on well-known ALL-CAPS section headings
    (e.g. 'vecLARATION' -> 'DECLARATION', 'PERSONAL NEORMATION' -> 'PERSONAL INFORMATION')."""
    s = str(text or "").strip()
    if not s or len(s) < 5 or len(s) > 32 or any(ch.isdigit() for ch in s):
        return s
    up = re.sub(r"[^A-Za-z &]", "", s).upper().strip()
    if not up or up in _INPLACE_KNOWN_CAPS_HEADINGS:
        return s
    # Require mostly uppercase letters (mixed OCR glitch like "vecLARATION")
    letters = [c for c in s if c.isalpha()]
    if not letters:
        return s
    upper_ratio = sum(1 for c in letters if c.isupper()) / float(len(letters))
    if upper_ratio < 0.55:
        return s
    import difflib
    matches = difflib.get_close_matches(up, _INPLACE_KNOWN_CAPS_HEADINGS, n=1, cutoff=0.78)
    if matches:
        return matches[0]
    return s


def _inplace_local_dark_mask(arr_rgb: np.ndarray) -> np.ndarray:
    """Detect dark-background zones (dark navy/charcoal/blue sidebars & banners) via MedianFilter
    so black text on white paper never bleeds into the mask while white text on dark navy stays inside."""
    h, w = arr_rgb.shape[:2]
    lum = (0.299 * arr_rgb[:, :, 0] + 0.587 * arr_rgb[:, :, 1] + 0.114 * arr_rgb[:, :, 2]).astype(np.uint8)
    ds = max(4, min(10, w // 180))
    sw, sh = max(24, w // ds), max(24, h // ds)
    sm = Image.fromarray(lum).resize((sw, sh), Image.BILINEAR)
    # Median 15 (not 9) keeps large bold white-on-dark titles inside the dark
    # region instead of punching holes where the letters cover the median window.
    med = sm.filter(ImageFilter.MedianFilter(15))
    bg_est = np.array(med.resize((w, h), Image.BILINEAR))
    return bg_est < 118


def _inplace_sample_box_colors(arr_rgb: np.ndarray, x0: int, y0: int, x1: int, y1: int):
    """Sample exact local background RGB (outside perimeter) and text ink RGB (inside bbox)."""
    h, w = arr_rgb.shape[:2]
    x0, y0 = max(0, int(x0)), max(0, int(y0))
    x1, y1 = min(w, int(x1)), min(h, int(y1))
    if x1 <= x0 or y1 <= y0:
        return (255, 255, 255), (30, 30, 30)

    ring = []
    pad = max(4, min(8, (y1 - y0) // 4 + 2))
    if y0 >= 2:
        ring.append(arr_rgb[max(0, y0 - pad):y0, x0:x1].reshape(-1, 3))
    if y1 + 2 <= h:
        ring.append(arr_rgb[y1:min(h, y1 + pad), x0:x1].reshape(-1, 3))
    if x0 >= 2:
        ring.append(arr_rgb[y0:y1, max(0, x0 - pad):x0].reshape(-1, 3))
    if x1 + 2 <= w:
        ring.append(arr_rgb[y0:y1, x1:min(w, x1 + pad)].reshape(-1, 3))
    if ring:
        ring_pts = np.vstack([r for r in ring if len(r) > 0])
        bg_rgb, _ = _quantized_mode_rgb(ring_pts, step=8)
    else:
        bg_rgb = (255, 255, 255)

    sub = arr_rgb[y0:y1, x0:x1].reshape(-1, 3).astype(np.float32)
    bg_vec = np.array(bg_rgb, dtype=np.float32)
    dists = np.sqrt(((sub - bg_vec) ** 2).sum(axis=1))
    if len(dists) > 0 and float(dists.max()) > 25.0:
        thr = float(np.percentile(dists, 82))
        ink_pts = sub[dists >= max(25.0, thr)]
        med = np.median(ink_pts, axis=0)
        ink_rgb = (int(round(med[0])), int(round(med[1])), int(round(med[2])))
    else:
        ink_rgb = _contrast_text_color(bg_rgb)
    return bg_rgb, ink_rgb


def _inplace_erase_box_seamless(canvas_arr: np.ndarray, x0: int, y0: int, x1: int, y1: int, fallback_bg):
    """Erase a text rectangle seamlessly by interpolating from clean outer perimeter pixels.

    On flat backgrounds (white, dark navy, solid cards) this fills the exact solid color;
    on subtle gradients (e.g. pale-blue header gradients) it blends smoothly with zero visible seam.
    """
    h, w = canvas_arr.shape[:2]
    x0 = max(0, int(x0))
    y0 = max(0, int(y0))
    x1 = min(w, int(x1))
    y1 = min(h, int(y1))
    bw, bh = x1 - x0, y1 - y0
    if bw <= 0 or bh <= 0:
        return
    bg_vec = np.array(fallback_bg, dtype=np.float32)

    def _clean_strip_1d(strip_3d, axis):
        # strip_3d has shape (k, L, 3) when axis=0 or (L, k, 3) when axis=1
        pts = strip_3d.astype(np.float32)
        d = np.sqrt(((pts - bg_vec) ** 2).sum(axis=2))
        med = np.median(pts, axis=axis)
        # Replace any outlier edge column/row (e.g. touching another letter/line) with fallback_bg
        med_d = np.sqrt(((med - bg_vec) ** 2).sum(axis=1))
        med[med_d > 38.0] = bg_vec
        return med

    top_row = _clean_strip_1d(canvas_arr[max(0, y0 - 3):y0, x0:x1, :], axis=0) if y0 >= 2 else np.tile(bg_vec, (bw, 1))
    bot_row = _clean_strip_1d(canvas_arr[y1:min(h, y1 + 3), x0:x1, :], axis=0) if y1 + 2 <= h else np.tile(bg_vec, (bw, 1))

    # Vertical interpolation between top_row and bot_row (handles horizontal & vertical gradients cleanly!)
    if bh == 1:
        fill = ((top_row + bot_row) * 0.5)[None, :, :]
    else:
        t = np.linspace(0.0, 1.0, bh, dtype=np.float32)[:, None, None]
        fill = top_row[None, :, :] * (1.0 - t) + bot_row[None, :, :] * t

    canvas_arr[y0:y1, x0:x1, :] = np.clip(np.round(fill), 0, 255).astype(np.uint8)


def _inplace_is_icon_artifact(arr_rgb: np.ndarray, wd: dict) -> bool:
    """True when an OCR token is a circular/square graphic icon or horizontal rule misread as 1-2 noisy chars."""
    txt = wd["text"].strip()
    bw = wd["x1"] - wd["x0"]
    bh = wd["y1"] - wd["y0"]
    if not txt:
        return True
    if txt.count("—") >= 2 or txt.count("_") >= 3 or txt.count("-") >= 4:
        return True
    if not any(c.isalnum() for c in txt) and txt not in (":", "-", "—", "&"):
        return True
    if txt in ("-", "—") and bw > bh * 2.5:
        return True
    alpha_only = re.sub(r"[^A-Za-z0-9]", "", txt)
    if len(alpha_only) >= 3 and txt.isalpha() and wd["conf"] >= 55:
        return False
    if re.search(r"[©®@™§¤°•■▪●○\(\)\[\]\{\}]", txt) and len(alpha_only) <= 2:
        return True
    h, w = arr_rgb.shape[:2]
    x0, y0 = max(0, wd["x0"]), max(0, wd["y0"])
    x1, y1 = min(w, wd["x1"]), min(h, wd["y1"])
    if x1 <= x0 or y1 <= y0:
        return True
    sub = arr_rgb[y0:y1, x0:x1].astype(np.float32)
    sat = sub.max(axis=2) - sub.min(axis=2)
    aspect = bw / float(max(1, bh))
    # Filled colored circular/square icon blob (e.g. blue circle with white glyph inside)
    if 0.55 <= aspect <= 1.75 and float((sat > 55).mean()) > 0.42 and len(alpha_only) <= 2 and wd["conf"] < 82:
        return True
    return False


def _inplace_box_iou(a, b) -> float:
    ix0 = max(a["x0"], b["x0"])
    iy0 = max(a["y0"], b["y0"])
    ix1 = min(a["x1"], b["x1"])
    iy1 = min(a["y1"], b["y1"])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = float((ix1 - ix0) * (iy1 - iy0))
    area_a = float(max(1, (a["x1"] - a["x0"]) * (a["y1"] - a["y0"])))
    area_b = float(max(1, (b["x1"] - b["x0"]) * (b["y1"] - b["y0"])))
    return inter / max(1.0, min(area_a, area_b))


def _inplace_run_tess_lines(pil_img: Image.Image, lang: str = "eng", psm: int = 3,
                            scale: float = 2.0, offset_x: int = 0, offset_y: int = 0):
    """Run Tesseract keeping all valid words per line (line-level filtering preserves low-conf real words)."""
    pyt = _get_pytesseract()
    if not pyt:
        return []
    w, h = pil_img.size
    if w * h * scale * scale > 12_000_000:
        scale = max(1.0, (12_000_000.0 / float(max(1, w * h))) ** 0.5)
    work = pil_img.resize(
        (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
        Image.LANCZOS,
    ) if scale > 1.05 else pil_img
    sx = work.width / float(max(1, w))
    sy = work.height / float(max(1, h))
    try:
        data = pyt.image_to_data(work, output_type=pyt.Output.DICT, lang=lang, config=f"--psm {psm}")
    except Exception:
        return []

    groups = {}
    order = []
    n = len(data.get("text", []))
    for i in range(n):
        txt = (data["text"][i] or "").strip()
        if not txt:
            continue
        try:
            conf = float(data["conf"][i])
        except Exception:
            conf = -1.0
        if conf < 0:
            continue
        x0 = int(round(int(data["left"][i]) / sx)) + offset_x
        y0 = int(round(int(data["top"][i]) / sy)) + offset_y
        x1 = int(round((int(data["left"][i]) + int(data["width"][i])) / sx)) + offset_x
        y1 = int(round((int(data["top"][i]) + int(data["height"][i])) / sy)) + offset_y
        bw, bh = x1 - x0, y1 - y0
        if bw < 2 or bh < 6 or bh > max(h, 1000) * 0.14:
            continue
        key = (int(data["block_num"][i]), int(data["par_num"][i]), int(data["line_num"][i]))
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append({"text": txt, "x0": x0, "y0": y0, "x1": x1, "y1": y1, "conf": conf})

    return [sorted(groups[k], key=lambda d: d["x0"]) for k in order if groups[k]]


def _inplace_detect_safe_photo_box(pil_img: Image.Image, dark_mask: np.ndarray, text_lines: list,
                                   pdf_photo_rect=None):
    """Detect a tight, safe portrait photo box that NEVER crosses column edges or overlaps text."""
    w, h = pil_img.size
    arr = np.array(pil_img.convert("RGB"))

    if pdf_photo_rect is not None:
        x0, y0, x1, y1 = [int(v) for v in pdf_photo_rect]
        cx = max(0, min(w - 1, (x0 + x1) // 2))
        cy = max(0, min(h - 1, (y0 + y1) // 2))
        in_dark = bool(dark_mask[cy, cx])
        bg_rgb, _ = _inplace_sample_box_colors(arr, x0, y0, x1, y1)
        shape, _ = _detect_photo_shape_and_frame(pil_img, (x0, y0, x1, y1), bg_rgb)
        if in_dark or shape == "circle":
            side = min(x1 - x0, y1 - y0)
            r = int(round(side * 0.42))
            return (cx - r, cy - r, cx + r, cy + r), "circle"
        return (x0, y0, x1, y1), "rect"

    fi = _detect_face_skin_box(pil_img)
    if not fi:
        return None, "rect"
    (fx1, fy1, fx2, fy2), head_w, head_cx = fi
    fcx = int(max(0, min(w - 1, round(head_cx))))
    fcy = int(max(0, min(h - 1, round((fy1 + fy2) / 2.0))))
    face_in_dark = bool(dark_mask[fcy, fcx])

    if (fx2 - fx1) > w * 0.16 or head_w > w * 0.12:
        pad_x = max(10, int((fx2 - fx1) * 0.10))
        pad_y = max(10, int((fy2 - fy1) * 0.08))
        x0 = max(0, fx1 - pad_x)
        x1 = min(w, fx2 + pad_x)
        y0 = max(0, fy1 - pad_y)
        y1 = min(h, fy2 + pad_y)
    else:
        pb = _photo_box_around_face(pil_img, fi)
        if pb:
            x0, y0, x1, y1 = pb
        else:
            x0 = max(0, int(head_cx - head_w * 1.4))
            x1 = min(w, int(head_cx + head_w * 1.4))
            y0 = max(0, int(fy1 - head_w * 0.7))
            y1 = min(h, int(fy2 + head_w * 1.1))

    if face_in_dark:
        while x1 > fx2 and x1 > x0 + 40 and float(dark_mask[y0:y1, x1 - 1].mean()) < 0.25:
            x1 -= 2
        while x0 < fx1 and x1 > x0 + 40 and float(dark_mask[y0:y1, x0].mean()) < 0.25:
            x0 += 2

    for ln in text_lines:
        if ln["y0"] > fcy and not (ln["x1"] < x0 + 10 or ln["x0"] > x1 - 10):
            if ln["y0"] < y1:
                y1 = max(fy2, ln["y0"] - 4)

    bg_rgb, _ = _inplace_sample_box_colors(arr, x0, y0, x1, y1)
    shape, _ = _detect_photo_shape_and_frame(pil_img, (x0, y0, x1, y1), bg_rgb)

    if shape == "circle" or (face_in_dark and 0.68 <= ((x1 - x0) / float(max(1, y1 - y0))) <= 1.42):
        # Use a tight inner circle centered on the portrait so circular rings & ribbons stay 100% intact!
        cx_c = (x0 + x1) // 2
        cy_c = (y0 + y1) // 2
        r = int(round(min(x1 - x0, y1 - y0) * 0.42))
        if r >= 18:
            return (cx_c - r, cy_c - r, cx_c + r, cy_c + r), "circle"

    return (x0, y0, x1, y1), "rect"


def _inplace_extract_pdf_page_lines(page, pil_img: Image.Image, dark_mask: np.ndarray):
    """Extract exact lines + styles directly from a digital PDF page (zero OCR needed)."""
    try:
        if len((page.get_text() or "").strip()) < 25:
            return None, None
        td = page.get_text("dict")
    except Exception:
        return None, None

    w, h = pil_img.size
    arr = np.array(pil_img.convert("RGB"))
    sx = w / max(1.0, float(page.rect.width))
    sy = h / max(1.0, float(page.rect.height))

    lines = []
    for block in td.get("blocks", []):
        if block.get("type") != 0:
            continue
        for ln in block.get("lines", []):
            spans = [sp for sp in ln.get("spans", []) if str(sp.get("text", "")).strip()]
            if not spans:
                continue
            # Split wide horizontal gaps between spans on the same PDF line (e.g. Key | Value or Title | Date)
            spans.sort(key=lambda sp: float((sp.get("bbox") or [0])[0]))
            med_h = max(8.0, float(np.median([max(6.0, float(sp.get("size", 10.0)) * sy) for sp in spans])))
            gap_thr = max(22.0, med_h * 1.45)
            chunks = [[spans[0]]]
            for sp in spans[1:]:
                prev_x1 = float(chunks[-1][-1]["bbox"][2]) * sx
                cur_x0 = float(sp["bbox"][0]) * sx
                if (cur_x0 - prev_x1) > gap_thr:
                    chunks.append([sp])
                else:
                    chunks[-1].append(sp)

            for ch in chunks:
                txt = re.sub(r"\s+", " ", "".join(str(sp.get("text", "")) for sp in ch)).strip()
                txt = _clean_render_text(txt).strip()
                if not txt:
                    continue
                x0 = int(round(min(float(sp["bbox"][0]) for sp in ch) * sx))
                y0 = int(round(min(float(sp["bbox"][1]) for sp in ch) * sy))
                x1 = int(round(max(float(sp["bbox"][2]) for sp in ch) * sx))
                y1 = int(round(max(float(sp["bbox"][3]) for sp in ch) * sy))
                cx = max(0, min(w - 1, (x0 + x1) // 2))
                cy = max(0, min(h - 1, (y0 + y1) // 2))
                p_name = "dark" if bool(dark_mask[cy, cx]) else "light"
                bg_rgb, sampled_ink = _inplace_sample_box_colors(arr, x0, y0, x1, y1)
                c_int = int(ch[0].get("color", 0) or 0)
                pdf_ink = ((c_int >> 16) & 255, (c_int >> 8) & 255, c_int & 255)
                ink_rgb = pdf_ink if _rgb_dist(pdf_ink, bg_rgb) >= 28.0 else sampled_ink
                is_bold = any(
                    bool(int(sp.get("flags", 0) or 0) & 16) or ("bold" in str(sp.get("font", "")).lower())
                    for sp in ch
                )
                # Build synthetic words list preserving per-span color (for two-tone names!)
                wds = []
                for sp in ch:
                    s_txt = _clean_render_text(str(sp.get("text", ""))).strip()
                    if not s_txt:
                        continue
                    s_bb = sp["bbox"]
                    sc_int = int(sp.get("color", 0) or 0)
                    sc_rgb = ((sc_int >> 16) & 255, (sc_int >> 8) & 255, sc_int & 255)
                    wds.append({
                        "text": s_txt,
                        "x0": int(round(float(s_bb[0]) * sx)),
                        "y0": int(round(float(s_bb[1]) * sy)),
                        "x1": int(round(float(s_bb[2]) * sx)),
                        "y1": int(round(float(s_bb[3]) * sy)),
                        "conf": 99.0,
                        "color": sc_rgb,
                    })
                # Check underline below heading
                has_ul = False
                if p_name == "light" and (_detect_source_cv_section(txt) is not None or txt.endswith(":")):
                    uy0, uy1 = max(0, y1 - 1), min(h, y1 + max(6, int((y1 - y0) * 0.35)))
                    bg_v = np.array(bg_rgb, dtype=np.float32)
                    for ry in range(uy0, uy1):
                        row_px = arr[ry, max(0, x0):min(w, x1), :].astype(np.float32)
                        if len(row_px) > 10 and float((np.sqrt(((row_px - bg_v) ** 2).sum(axis=1)) >= 45.0).mean()) >= 0.65:
                            has_ul = True
                            break
                lines.append({
                    "text": txt, "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                    "h": max(8, y1 - y0), "pass": p_name, "conf": 99.0,
                    "bg_rgb": bg_rgb, "ink_rgb": ink_rgb,
                    "is_bold": is_bold, "has_underline": has_ul,
                    "words": wds,
                })

    # Find embedded portrait photo rect on this PDF page (if any)
    pdf_photo_rect = None
    try:
        page_area = float(page.rect.width * page.rect.height) or 1.0
        for info in page.get_images(full=True):
            xref = info[0]
            for r in (page.get_image_rects(xref) or []):
                area = max(0.0, r.width) * max(0.0, r.height)
                if area > page_area * 0.55 or area < page_area * 0.008:
                    continue
                asp = r.width / max(1.0, r.height)
                if 0.5 <= asp <= 2.0 and r.y0 < page.rect.height * 0.48:
                    pdf_photo_rect = (int(r.x0 * sx), int(r.y0 * sy), int(r.x1 * sx), int(r.y1 * sy))
                    break
            if pdf_photo_rect is not None:
                break
    except Exception:
        pdf_photo_rect = None

    return lines, pdf_photo_rect


def _inplace_extract_ocr_page_lines(pil_img: Image.Image, dark_mask: np.ndarray):
    """Multi-pass OCR for scanned/image CVs capturing dark-on-light, colored-on-light,
    and white/cyan-on-dark-navy text while leaving icons and rules untouched."""
    arr = np.array(pil_img.convert("RGB"))
    h, w = arr.shape[:2]
    dark_frac = float(dark_mask.mean())

    fi = _detect_face_skin_box(pil_img)
    face_core = fi[0] if fi else None

    def _in_face_core(x0, y0, x1, y1):
        if not face_core:
            return False
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        return (face_core[0] <= cx <= face_core[2]) and (face_core[1] <= cy <= face_core[3])

    def _center_dark(x0, y0, x1, y1):
        cx = max(0, min(w - 1, (x0 + x1) // 2))
        cy = max(0, min(h - 1, (y0 + y1) // 2))
        return bool(dark_mask[cy, cx])

    def _wds_to_segments(raw_line_wds, pass_name: str, expect_dark: bool):
        segs_out = []
        for wds in raw_line_wds:
            kept = []
            for wd in wds:
                if _in_face_core(wd["x0"], wd["y0"], wd["x1"], wd["y1"]):
                    continue
                if expect_dark != _center_dark(wd["x0"], wd["y0"], wd["x1"], wd["y1"]):
                    continue
                if _inplace_is_icon_artifact(arr, wd):
                    continue
                kept.append(wd)
            if not kept:
                continue
            kept.sort(key=lambda d: d["x0"])

            # Drop oversized leading icon misreads (e.g. 74px tall location pin icon read as 'OQ' beside 34px 'Dammam')
            if len(kept) >= 2:
                rest_med_h = float(np.median([wd["y1"] - wd["y0"] for wd in kept[1:]]))
                first_h = kept[0]["y1"] - kept[0]["y0"]
                first_alnum = re.sub(r"[^A-Za-z0-9]", "", kept[0]["text"])
                if len(first_alnum) <= 2 and first_h > max(rest_med_h * 1.48, rest_med_h + 14):
                    kept = kept[1:]
                if not kept:
                    continue

            med_h = float(np.median([wd["y1"] - wd["y0"] for wd in kept]))
            gap_thr = max(24.0, med_h * 1.45)
            chunks = [[kept[0]]]
            for wd in kept[1:]:
                prev = chunks[-1][-1]
                # Split wide horizontal gaps OR standalone colon columns
                if (wd["x0"] - prev["x1"]) > gap_thr or (wd["text"] == ":" and (wd["x0"] - prev["x1"]) > max(12.0, med_h * 0.65)):
                    chunks.append([wd])
                elif prev["text"] == ":" and (wd["x0"] - prev["x1"]) > max(14.0, med_h * 0.70):
                    chunks.append([wd])
                else:
                    chunks[-1].append(wd)

            for ch in chunks:
                toks = [("I" if wd["text"] == "|" else wd["text"]) for wd in ch]
                txt = " ".join(toks).strip()
                txt = re.sub(r"^(?:[©®@•■▪●○]|f@|f#|ce|cy|\(2\)|AA|OQ)\s+", "", txt).strip()
                txt = _inplace_repair_ocr_heading(txt)
                if not txt:
                    continue
                x0 = min(wd["x0"] for wd in ch)
                y0 = min(wd["y0"] for wd in ch)
                x1 = max(wd["x1"] for wd in ch)
                y1 = max(wd["y1"] for wd in ch)
                bw_c, bh_c = x1 - x0, y1 - y0
                avg_conf = float(np.mean([wd["conf"] for wd in ch]))

                # Drop tiny 1-char scan-border / ribbon-edge / corner noise tokens
                if len(txt) == 1 and txt != ":":
                    if bw_c <= 10 or avg_conf < 85.0:
                        continue
                if len(re.sub(r"[^A-Za-z0-9]", "", txt)) <= 3 and avg_conf < 65.0 and txt != ":":
                    # Edge/ribbon/icon noise like 'fae', '25', '4', 'J', 'q'
                    if not txt.isdigit() or len(txt) <= 2:
                        near_corner = (x0 < w * 0.02 or x1 > w * 0.98 or y0 < h * 0.02 or y1 > h * 0.98)
                        if near_corner or (len(txt) <= 3 and avg_conf < 55.0):
                            continue
                if avg_conf < 22.0 and not any(c.isdigit() for c in txt) and _detect_source_cv_section(txt) is None:
                    continue

                # If OCR dropped a thin leading 'I ' before 'am ' or 'hereby ', check left 24px for ink and restore it
                if re.match(r"^(?:am\s+a|hereby\s+declare)\b", txt, re.IGNORECASE) and x0 >= 16:
                    bg_tmp, _ = _inplace_sample_box_colors(arr, x0, y0, x1, y1)
                    probe = arr[max(0, y0):min(h, y1), max(0, x0 - max(18, int(bh_c * 0.7))):x0].astype(np.float32)
                    bg_v = np.array(bg_tmp, dtype=np.float32)
                    if probe.size > 0 and float((np.sqrt(((probe - bg_v) ** 2).sum(axis=2)) > 55.0).mean()) > 0.03:
                        x0 = max(0, x0 - max(16, int(bh_c * 0.65)))
                        txt = "I " + txt

                bg_rgb, ink_rgb = _inplace_sample_box_colors(arr, x0, y0, x1, y1)
                # Drop dark-pass edge artifacts where sampled ink is nearly the same color as dark navy bg
                if expect_dark and _rgb_dist(ink_rgb, bg_rgb) < 42.0:
                    continue

                has_ul = False
                if not expect_dark and (_detect_source_cv_section(txt) is not None or txt.endswith(":")):
                    uy0, uy1 = max(0, y1 - 1), min(h, y1 + max(6, int(bh_c * 0.35)))
                    bg_v = np.array(bg_rgb, dtype=np.float32)
                    for ry in range(uy0, uy1):
                        row_px = arr[ry, max(0, x0):min(w, x1), :].astype(np.float32)
                        if len(row_px) > 10 and float((np.sqrt(((row_px - bg_v) ** 2).sum(axis=1)) >= 45.0).mean()) >= 0.65:
                            has_ul = True
                            break

                segs_out.append({
                    "text": txt, "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                    "h": max(8, bh_c), "pass": pass_name, "conf": avg_conf,
                    "bg_rgb": bg_rgb, "ink_rgb": ink_rgb,
                    "is_bold": False, "has_underline": has_ul,
                    "words": ch,
                })
        return segs_out

    # Pass A: Clean raw RGB for light regions
    pa_arr = arr.copy()
    if dark_frac >= 0.04:
        pa_arr[dark_mask] = 255
    pa_pil = Image.fromarray(pa_arr)
    light_segs = _wds_to_segments(_inplace_run_tess_lines(pa_pil, lang="eng", psm=3, scale=2.0), "light", False)
    for seg in _wds_to_segments(_inplace_run_tess_lines(pa_pil, lang="eng", psm=6, scale=2.0), "light", False):
        if not any(_inplace_box_iou(seg, ex) > 0.30 for ex in light_segs):
            light_segs.append(seg)

    # Pass B: Chromatic colored-text boosted light regions (catches blue/red/teal headings & names!)
    lum = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
    sat = arr.max(axis=2).astype(np.float32) - arr.min(axis=2).astype(np.float32)
    if float(((~dark_mask) & (sat > 42) & (lum < 215)).mean()) >= 0.002:
        b_gray = lum.copy()
        if dark_frac >= 0.04:
            b_gray[dark_mask] = 255.0
        colored_ink = (~dark_mask) & (sat > 40) & (lum < 215)
        b_gray[colored_ink] = np.minimum(b_gray[colored_ink], 28.0)
        b_pil = Image.fromarray(np.clip(b_gray, 0, 255).astype(np.uint8)).convert("RGB")
        b_segs = _wds_to_segments(_inplace_run_tess_lines(b_pil, lang="eng", psm=3, scale=2.0), "light", False)
        for seg in b_segs:
            overlaps = [ex for ex in light_segs if _inplace_box_iou(seg, ex) > 0.25]
            if not overlaps:
                light_segs.append(seg)
            else:
                best_ex = max(overlaps, key=lambda d: d["x1"] - d["x0"])
                if (seg["x1"] - seg["x0"]) > (best_ex["x1"] - best_ex["x0"]) * 1.25 and seg["conf"] >= 48:
                    for ex in overlaps:
                        light_segs.remove(ex)
                    light_segs.append(seg)

    # Pass C: Inverted dark-background regions (catches white & cyan text on dark navy/charcoal!)
    dark_segs = []
    if dark_frac >= 0.04:
        inv = 255.0 - arr.astype(np.float32)
        d_gray = 0.299 * inv[:, :, 0] + 0.587 * inv[:, :, 1] + 0.114 * inv[:, :, 2]
        cyan_text = dark_mask & (arr[:, :, 1] > 115) & (arr[:, :, 2] > 165) & (arr[:, :, 0] < 165)
        d_gray[cyan_text] = np.minimum(d_gray[cyan_text], 32.0)
        # Dark navy/charcoal backgrounds invert to mid-gray (~140-220), while the
        # white/light text on them inverts to near-black. Tesseract's global Otsu
        # threshold otherwise treats the gray boxes + black text as one foreground
        # blob and returns zero words, leaving white headings untranslated and
        # mirrored. Push the inverted dark backdrop to pure white and stretch the
        # text ink to high contrast while keeping anti-aliased glyph edges.
        dark_txt = np.clip((d_gray - 18.0) * (255.0 / 120.0), 0.0, 255.0)
        d_gray = np.where(dark_mask, dark_txt, 255.0)
        dys, dxs = np.where(dark_mask)
        if len(dxs) > 0:
            dx0, dx1 = max(0, int(dxs.min()) - 4), min(w, int(dxs.max()) + 4)
            dy0, dy1 = max(0, int(dys.min()) - 4), min(h, int(dys.max()) + 4)
            dcrop = Image.fromarray(np.clip(d_gray[dy0:dy1, dx0:dx1], 0, 255).astype(np.uint8)).convert("RGB")
            d6 = _wds_to_segments(_inplace_run_tess_lines(dcrop, lang="eng", psm=6, scale=2.0, offset_x=dx0, offset_y=dy0), "dark", True)
            d3 = _wds_to_segments(_inplace_run_tess_lines(dcrop, lang="eng", psm=3, scale=2.0, offset_x=dx0, offset_y=dy0), "dark", True)
            d11 = _wds_to_segments(_inplace_run_tess_lines(dcrop, lang="eng", psm=11, scale=2.0, offset_x=dx0, offset_y=dy0), "dark", True)
            dark_segs = list(d6)
            for seg in d3 + d11:
                if not any(_inplace_box_iou(seg, ex) > 0.30 for ex in dark_segs):
                    dark_segs.append(seg)

    return dark_segs + light_segs


def _inplace_has_left_marker(arr_rgb: np.ndarray, x0: int, y0: int, y1: int, bg_rgb) -> bool:
    """True if a small bullet dot (•) or small icon sits 8..46px immediately to the LEFT of *x0*."""
    h, w = arr_rgb.shape[:2]
    bh = max(8, y1 - y0)
    lx0 = max(0, x0 - max(36, int(bh * 1.45)))
    lx1 = max(0, x0 - max(6, int(bh * 0.20)))
    if lx1 - lx0 < 6:
        return False
    my0 = max(0, y0 + int(bh * 0.12))
    my1 = min(h, y1 - int(bh * 0.12))
    if my1 <= my0:
        return False
    patch = arr_rgb[my0:my1, lx0:lx1, :].astype(np.float32)
    bg_v = np.array(bg_rgb, dtype=np.float32)
    fg = np.sqrt(((patch - bg_v) ** 2).sum(axis=2)) > 50.0
    frac = float(fg.mean())
    return 0.04 <= frac <= 0.70


def _inplace_group_lines_into_blocks(lines: list, arr_rgb: np.ndarray):
    """Group consecutive lines belonging to the same flowing paragraph while keeping
    headings, titles, bullets, dates, and Key:Value table rows strictly separate."""
    if not lines:
        return []
    h, w = arr_rgb.shape[:2]

    # Pre-detect lines that are part of a Key : Value table row (sibling segment on same y-row)
    has_row_sibling = [False] * len(lines)
    for i, a in enumerate(lines):
        for j, b in enumerate(lines):
            if i != j and a["pass"] == b["pass"] and abs(a["y0"] - b["y0"]) <= max(10, int(a["h"] * 0.45)):
                has_row_sibling[i] = True
                break

    blocks = []
    used = [False] * len(lines)
    order = sorted(range(len(lines)), key=lambda i: (lines[i]["pass"], lines[i]["y0"], lines[i]["x0"]))

    def _color_sat(rgb):
        return max(rgb) - min(rgb)

    for idx in order:
        if used[idx]:
            continue
        ln = lines[idx]
        used[idx] = True
        grp = [ln]

        txt0 = ln["text"].strip()
        is_heading = (
            _detect_source_cv_section(txt0) is not None
            or (txt0.isupper() and len(txt0) <= 35)
            or ln.get("has_underline")
        )
        is_kv_or_colon = txt0.startswith(":") or txt0 == ":" or _is_date_span(txt0) or bool(_YEAR_RANGE_RE.match(txt0))
        is_short_label = ln["h"] >= max(28, int(h * 0.022)) or (len(txt0.split()) <= 3 and not txt0.endswith(","))
        # Allow merging wrapped address continuation inside a KV value cell (e.g. "Dammam Al Badia," + "Saudi Arabia")
        can_merge = (not is_heading and not is_kv_or_colon and (not is_short_label or txt0.endswith(",")))
        if has_row_sibling[idx] and not txt0.endswith(","):
            can_merge = False

        if can_merge:
            cur = ln
            while True:
                best_j = None
                for j in order:
                    if used[j]:
                        continue
                    cand = lines[j]
                    if cand["pass"] != cur["pass"]:
                        continue
                    dy = cand["y0"] - cur["y1"]
                    if dy < -4 or dy > max(16, int(cur["h"] * 1.12)):
                        continue
                    if abs(cand["h"] - cur["h"]) > max(8, cur["h"] * 0.35):
                        continue
                    # Strict ink color & saturation check so cyan titles never merge with white text!
                    if _rgb_dist(cand["ink_rgb"], cur["ink_rgb"]) > 44.0:
                        continue
                    if abs(_color_sat(cand["ink_rgb"]) - _color_sat(cur["ink_rgb"])) > 34:
                        continue
                    if _rgb_dist(cand["bg_rgb"], cur["bg_rgb"]) > 42.0:
                        continue
                    if abs(cand["x0"] - grp[0]["x0"]) > max(56, int(w * 0.06)):
                        continue
                    ct = cand["text"].strip()
                    if _detect_source_cv_section(ct) is not None or cand.get("has_underline"):
                        continue
                    if ct.isupper() and len(ct) <= 35:
                        continue
                    if ct.startswith(":") or ct == ":" or _is_date_span(ct) or bool(_YEAR_RANGE_RE.match(ct)):
                        continue
                    if re.match(r"^(?:[•\-\*▪●○]|duration\s*:|gpa\s*:)", ct, re.IGNORECASE):
                        continue
                    if has_row_sibling[j]:
                        continue
                    # If the candidate line has a bullet dot or icon to its left, it starts a NEW bullet item!
                    if _inplace_has_left_marker(arr_rgb, cand["x0"], cand["y0"], cand["y1"], cand["bg_rgb"]):
                        continue
                    if cur["text"].rstrip().endswith(".") and _EXP_DUTY_VERB_RE.match(ct):
                        continue
                    if len(ct.split()) <= 2 and len(cur["text"].split()) <= 2 and not cur["text"].endswith(","):
                        continue
                    best_j = j
                    break
                if best_j is None:
                    break
                used[best_j] = True
                cur = lines[best_j]
                grp.append(cur)

        bx0 = min(g["x0"] for g in grp)
        by0 = min(g["y0"] for g in grp)
        bx1 = max(g["x1"] for g in grp)
        by1 = max(g["y1"] for g in grp)
        full_text = " ".join(g["text"] for g in grp)
        med_h = float(np.median([g["h"] for g in grp]))
        blocks.append({
            "text": full_text,
            "x0": bx0, "y0": by0, "x1": bx1, "y1": by1,
            "line_h": med_h,
            "n_lines": len(grp),
            "bg_rgb": grp[0]["bg_rgb"],
            "ink_rgb": grp[0]["ink_rgb"],
            "pass": grp[0]["pass"],
            "is_bold": any(g.get("is_bold") for g in grp),
            "has_underline": any(g.get("has_underline") for g in grp),
            "lines": grp,
        })
    return blocks


def _inplace_measure_left_runway(arr_mirrored: np.ndarray, mx0: int, my0: int, my1: int, bg_rgb, max_extra: int) -> int:
    """Measure clean empty background runway to the LEFT of *mx0* before hitting any graphic/rule/edge."""
    h, w = arr_mirrored.shape[:2]
    y0, y1 = max(0, int(my0) + 2), min(h, int(my1) - 2)
    if y1 <= y0 or mx0 <= 8:
        return 0
    bg_v = np.array(bg_rgb, dtype=np.float32)
    extra = 0
    limit = max(6, int(mx0) - int(max_extra))
    for x in range(int(mx0) - 1, limit, -1):
        col = arr_mirrored[y0:y1, x, :].astype(np.float32)
        d = np.sqrt(((col - bg_v) ** 2).sum(axis=1))
        if float((d > 34.0).mean()) > 0.08:
            break
        extra += 1
    return max(0, extra - 8)


def _inplace_is_sensitive_block(text: str) -> tuple[bool, int, int]:
    """Return (is_sensitive, phones_count, emails_count) for privacy redaction."""
    s = str(text or "").strip()
    if not s:
        return False, 0, 0
    emails = _find_emails_in_text(s)
    phones = _find_phones_in_text(s)
    if emails or phones:
        return True, len(phones), len(emails)
    # Catch leftover partial email domain fragments (e.g. 'il.com', 'gmail.com') after prior cleaning
    if re.fullmatch(r"[A-Za-z0-9._-]{1,18}\.(?:com|net|org|sa|co|io)", s, re.IGNORECASE):
        return True, 0, 1
    if s.lower() in ("ilcom", "il.com", "gmail.com", "yahoo.com", "hotmail.com", "outlook.com"):
        return True, 0, 1
    return False, 0, 0


def _translate_single_cv_page_in_place(pil_img: Image.Image, pdf_page=None, is_first_page: bool = True):
    """Translate one CV page image to Arabic IN-PLACE while preserving 100% of its exact visual design.

    Returns ``(translated_pil_img, phones_removed, emails_removed, extracted_line_count)``.
    """
    arr = np.array(pil_img.convert("RGB"))
    h, w = arr.shape[:2]
    dark_mask = _inplace_local_dark_mask(arr)

    # 1. Extract text lines (native PDF spans if digital PDF, else multi-pass OCR)
    pdf_photo_rect = None
    lines = None
    if pdf_page is not None:
        lines, pdf_photo_rect = _inplace_extract_pdf_page_lines(pdf_page, pil_img, dark_mask)
    if not lines:
        lines = _inplace_extract_ocr_page_lines(pil_img, dark_mask)
    if not lines:
        return pil_img.convert("RGB"), 0, 0, 0

    photo_box, photo_shape = _inplace_detect_safe_photo_box(pil_img, dark_mask, lines, pdf_photo_rect=pdf_photo_rect)
    if photo_box is not None:
        px0, py0, px1, py1 = photo_box
        lines = [
            ln for ln in lines
            if not (px0 <= (ln["x0"] + ln["x1"]) / 2.0 <= px1 and py0 <= (ln["y0"] + ln["y1"]) / 2.0 <= py1)
        ]
    if not lines:
        return pil_img.convert("RGB"), 0, 0, 0

    # Check whether source page is predominantly Latin/English (needs LTR->RTL mirror + translation)
    # or already predominantly Arabic (keep layout as-is, only erase sensitive phones/emails!)
    all_txt = " ".join(ln["text"] for ln in lines)
    latin_cnt = sum(1 for c in all_txt if "a" <= c.lower() <= "z")
    arabic_cnt = sum(1 for c in all_txt if "\u0600" <= c <= "\u06FF")
    already_arabic = (arabic_cnt >= latin_cnt and arabic_cnt >= 15)

    blocks = _inplace_group_lines_into_blocks(lines, arr)
    if not blocks:
        return pil_img.convert("RGB"), 0, 0, 0

    # If CV is already in Arabic: only redact sensitive contact blocks cleanly in-place!
    if already_arabic:
        clean_arr = arr.copy()
        p_cnt = 0
        e_cnt = 0
        for b in blocks:
            sens, pc, ec = _inplace_is_sensitive_block(b["text"])
            if sens:
                p_cnt += pc
                e_cnt += ec
                for g in b["lines"]:
                    _inplace_erase_box_seamless(clean_arr, g["x0"] - 4, g["y0"] - 3, g["x1"] + 4, g["y1"] + 3, g["bg_rgb"])
        return Image.fromarray(clean_arr), p_cnt, e_cnt, len(lines)

    # 2. Compute uniform median body line height per pass so descenders don't cause uneven font sizes
    med_body_h_by_pass = {}
    for p_name in ("dark", "light"):
        hs = [b["line_h"] for b in blocks if b["pass"] == p_name and b["text"].strip() not in (":", "-", "—")]
        if hs:
            med_body_h_by_pass[p_name] = float(np.median(hs))
    global_med_h = float(np.median([b["line_h"] for b in blocks if b["text"].strip() not in (":", "-", "—")] or [20.0]))

    # 3. Detect candidate name on page 1 (kept STRICTLY untranslated!)
    cand_name_blk = None
    if is_first_page:
        top_plausible = [
            b for b in blocks
            if b["y0"] < h * 0.35
            and _is_plausible_name_line(b["text"])
            and len(b["text"].split()) >= 2
            and not b.get("has_underline")
        ]
        # Prefer clearly display-sized name (e.g. SHAKIL PRODHAN h=96 vs body h=38);
        # otherwise pick the TOPMOST plausible name (e.g. Dante Villanueva Ferrer above address!).
        display_names = [b for b in top_plausible if b["line_h"] >= global_med_h * 1.35]
        if display_names:
            display_names.sort(key=lambda b: (-b["line_h"], b["y0"]))
            cand_name_blk = display_names[0]
        elif top_plausible:
            top_plausible.sort(key=lambda b: b["y0"])
            cand_name_blk = top_plausible[0]

    # 4. Identify sensitive contact blocks & CONTACT section entries to erase completely
    sensitive_flags = [False] * len(blocks)
    total_phones = 0
    total_emails = 0
    for i, b in enumerate(blocks):
        det = _detect_source_cv_section(b["text"])
        if det is not None and det[0] == "contact":
            sensitive_flags[i] = True
            continue
        sens, pc, ec = _inplace_is_sensitive_block(b["text"])
        if sens:
            sensitive_flags[i] = True
            total_phones += pc
            total_emails += ec

    # 5. Batch-translate all non-name, non-sensitive blocks via UNTOUCHED translate_lines_to_arabic!
    to_tr = []
    tr_idxs = []
    for i, b in enumerate(blocks):
        if b is cand_name_blk or sensitive_flags[i]:
            continue
        t_clean = b["text"].strip()
        if t_clean in (":", "-", "—"):
            continue
        # Strip leading ":" before translating value cell (re-attach ":" visually after translation!)
        lead_colon = False
        if t_clean.startswith(":") and len(t_clean) > 1:
            t_clean = t_clean[1:].strip()
            lead_colon = True
        b["_lead_colon"] = lead_colon
        to_tr.append(t_clean)
        tr_idxs.append(i)

    translated = translate_lines_to_arabic(to_tr) if to_tr else []
    tr_map = {idx: tr for idx, tr in zip(tr_idxs, translated)}

    # 6. Erase ONLY text lines cleanly on a copy of the original design canvas (seamless gradient fill!)
    clean_arr = arr.copy()
    for b in blocks:
        for g in b["lines"]:
            pad_b = max(6, int(g["h"] * 0.34)) if g.get("has_underline") else 3
            _inplace_erase_box_seamless(
                clean_arr,
                g["x0"] - 4, g["y0"] - 3, g["x1"] + 4, g["y1"] + pad_b,
                g["bg_rgb"],
            )

    # 7. Mirror the text-free design canvas horizontally (LTR English design -> RTL Arabic design!)
    mirrored = ImageOps.mirror(Image.fromarray(clean_arr))

    # Un-mirror ONLY the portrait photo interior so the candidate's face looks natural!
    if photo_box is not None:
        px0, py0, px1, py1 = photo_box
        mx0, mx1 = w - px1, w - px0
        pw, ph = mx1 - mx0, py1 - py0
        if pw > 20 and ph > 20:
            orig_face = pil_img.convert("RGB").crop((px0, py0, px1, py1))
            if photo_shape == "circle":
                ss = 4
                mask_hi = Image.new("L", (pw * ss, ph * ss), 0)
                ImageDraw.Draw(mask_hi).ellipse([(0, 0), (pw * ss - 1, ph * ss - 1)], fill=255)
                mask = mask_hi.resize((pw, ph), Image.LANCZOS)
                mirrored.paste(orig_face, (mx0, py0), mask)
            else:
                mirrored.paste(orig_face, (mx0, py0))

    mirr_arr = np.array(mirrored)
    draw = ImageDraw.Draw(mirrored)
    reg_p, bold_p = _resolve_arabic_font_paths()

    # Track drawn underlined heading bottoms so a paragraph right beneath never overlaps the underline
    drawn_underlines = []  # [(mx0, mx1, ul_y)]

    # 8. Render every translated Arabic block (and untranslated candidate name) in its exact mirrored box
    draw_order = sorted(range(len(blocks)), key=lambda i: (blocks[i]["y0"], blocks[i]["x0"]))
    for i in draw_order:
        if sensitive_flags[i]:
            continue
        b = blocks[i]
        mx0 = w - b["x1"]
        mx1 = w - b["x0"]
        my0 = b["y0"]
        my1 = b["y1"]
        bw = max(24, mx1 - mx0)
        bh = max(12, my1 - my0)

        # Nudge down cleanly if an underlined heading sits directly above this block
        for ux0, ux1, ul_y in drawn_underlines:
            if not (mx1 < ux0 - 20 or mx0 > ux1 + 20) and my0 < ul_y + 8 and my0 >= ul_y - 30:
                shift = (ul_y + 8) - my0
                my0 += shift
                my1 += shift

        is_name = (b is cand_name_blk)
        raw_t = b["text"].strip()
        is_heading = (
            _detect_source_cv_section(raw_t) is not None
            or (raw_t.isupper() and len(raw_t) <= 35 and len(raw_t) >= 3)
        )
        p_med_h = med_body_h_by_pass.get(b["pass"], global_med_h)
        is_bold = is_name or is_heading or b.get("has_underline") or b.get("is_bold") or (b["line_h"] >= p_med_h * 1.28)
        font_path = bold_p if is_bold else reg_p

        if raw_t in (":", "-", "—"):
            disp_text = raw_t
        elif is_name:
            disp_text = raw_t
        else:
            tr_txt = tr_map.get(i, raw_t)
            disp_text = (": " + tr_txt) if (b.get("_lead_colon") and tr_txt and not tr_txt.startswith(":")) else tr_txt
        disp_text = _clean_render_text(disp_text).strip()
        if not disp_text:
            continue

        # Normalize sibling body heights to eliminate descender jitter across adjacent table/list rows
        eff_h = b["line_h"]
        if not is_name and not is_heading and abs(eff_h - p_med_h) <= p_med_h * 0.36:
            eff_h = p_med_h

        runway = _inplace_measure_left_runway(mirr_arr, mx0, my0, my1, b["bg_rgb"], max_extra=int(w * 0.28))
        avail_w = bw + (runway if b["n_lines"] == 1 else min(runway, int(bw * 0.14)))

        # Candidate name with multi-color words (e.g. black SHAKIL + blue PRODHAN)
        if is_name and len(b["lines"]) == 1 and len(b["lines"][0]["words"]) >= 2:
            wds = b["lines"][0]["words"]
            wd_cols = [
                (wd["color"] if wd.get("color") is not None else _inplace_sample_box_colors(arr, wd["x0"], wd["y0"], wd["x1"], wd["y1"])[1])
                for wd in wds
            ]
            start_px = max(14, min(96, int(round(eff_h * 1.12))))
            chosen_f = _load_ttf_basic(bold_p, start_px)
            for sz in range(start_px, 12, -1):
                f = _load_ttf_basic(bold_p, sz)
                bb = draw.textbbox((0, 0), disp_text, font=f)
                if (bb[2] - bb[0]) <= avail_w:
                    chosen_f = f
                    break
            bb_full = draw.textbbox((0, 0), disp_text, font=chosen_f)
            total_tw = bb_full[2] - bb_full[0]
            total_th = bb_full[3] - bb_full[1]
            cur_x = mx1 - total_tw
            cy = my0 + max(0, (bh - total_th) // 2) - bb_full[1]
            sp_w = draw.textbbox((0, 0), " ", font=chosen_f)[2]
            for wd, col in zip(wds, wd_cols):
                wt = wd["text"]
                draw.text((int(round(cur_x)), int(round(cy))), wt, fill=col, font=chosen_f)
                wbb = draw.textbbox((0, 0), wt, font=chosen_f)
                cur_x += (wbb[2] - wbb[0]) + max(5, sp_w)
            continue

        start_px = max(11, min(72, int(round(eff_h * (0.96 if is_bold else 0.88)))))
        chosen_font = _load_ttf_basic(font_path, start_px)
        chosen_lines = [disp_text]
        chosen_lh = max(13, int(round(start_px * 1.30)))

        for sz in range(start_px, 9, -1):
            f = _load_ttf_basic(font_path, sz)
            wlines = wrap_arabic_text(disp_text, f, avail_w, draw) or [disp_text]
            lh = max(sz + 3, int(round(sz * 1.28)))
            total_h = len(wlines) * lh
            if b["n_lines"] == 1 and len(wlines) == 1:
                chosen_font, chosen_lines, chosen_lh = f, wlines, lh
                break
            if total_h <= bh + max(10, int(eff_h * 0.45)):
                chosen_font, chosen_lines, chosen_lh = f, wlines, lh
                break
            chosen_font, chosen_lines, chosen_lh = f, wlines, lh

        total_drawn_h = len(chosen_lines) * chosen_lh
        cy = my0 + max(0, (bh - total_drawn_h) // 2) if len(chosen_lines) == 1 else my0
        last_w = 0
        last_y = cy
        for wl in chosen_lines:
            prep = prepare_arabic_text(wl)
            bb = draw.textbbox((0, 0), prep, font=chosen_font)
            last_w = bb[2] - bb[0]
            last_y = cy + (bb[3] - bb[1])
            _draw_rtl_line(draw, mx1, cy, wl, chosen_font, b["ink_rgb"], avail_w)
            cy += chosen_lh
        if b.get("has_underline") and last_w > 10:
            ul_y = int(round(last_y + max(3, int(eff_h * 0.18))))
            draw.line(
                [(int(round(mx1 - last_w)), ul_y), (int(round(mx1)), ul_y)],
                fill=b["ink_rgb"],
                width=max(2, int(round(eff_h * 0.08))),
            )
            drawn_underlines.append((int(round(mx1 - last_w)), int(round(mx1)), ul_y))

    return mirrored, total_phones, total_emails, len(lines)


def _render_inplace_translated_cv_on_background_pages(cv_bytes, bg_bytes, bg_ext,
                                                      header_px, footer_px,
                                                      cv_is_pdf: bool = False,
                                                      left_cm: float = 1.0, right_cm: float = 1.0,
                                                      cv_scale: float = 1.0, cv_align: str = 'center'):
    """Translate EVERY page of the uploaded CV to Arabic in-place preserving its EXACT
    original visual design, colors, icons, cards, photo, and formatting, and composite
    each page cleanly onto the company letterhead.

    Returns: ``(page_png_bytes_list, pdf_bytes_with_all_pages, phones_removed, emails_removed, total_lines)``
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

    translated_pages = []
    total_phones = 0
    total_emails = 0
    total_lines = 0
    total_tr_failed = 0

    if cv_is_pdf and FITZ_AVAILABLE:
        doc = None
        try:
            doc = fitz.open(stream=cv_bytes, filetype="pdf")
            mat = fitz.Matrix(150 / 72, 150 / 72)
            for p_idx, page in enumerate(doc):
                pix = page.get_pixmap(matrix=mat, alpha=False)
                pimg = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                tr_img, pc, ec, lc = _translate_single_cv_page_in_place(
                    pimg, pdf_page=page, is_first_page=(p_idx == 0)
                )
                total_phones += pc
                total_emails += ec
                total_lines += lc
                total_tr_failed += (_LAST_TRANSLATION_STATS or {}).get("failed", 0)
                translated_pages.append(tr_img)
        finally:
            if doc is not None:
                doc.close()
    else:
        frames = _image_all_frames(cv_bytes)
        if not frames:
            frames = [Image.open(io.BytesIO(cv_bytes)).convert("RGB")]
        for f_idx, frame in enumerate(frames):
            tr_img, pc, ec, lc = _translate_single_cv_page_in_place(
                frame.convert("RGB"), pdf_page=None, is_first_page=(f_idx == 0)
            )
            total_phones += pc
            total_emails += ec
            total_lines += lc
            total_tr_failed += (_LAST_TRANSLATION_STATS or {}).get("failed", 0)
            translated_pages.append(tr_img)

    if total_tr_failed:
        try:
            import streamlit as st
            st.warning("⚠️ " + (
                f"تعذّرت ترجمة {total_tr_failed} سطر إلى العربية عبر الإنترنت، فتم إدراجها بالقاموس اليدوي وقد تبقى فيها كلمات إنجليزية. تحقق من اتصال الخادم بالإنترنت ثم أعد الضغط على زر التفريغ."
                if st.session_state.get('lang') == 'ar' else
                f"Could not translate {total_tr_failed} line(s) to Arabic online; the manual dictionary was used and some English words may remain. Check the server's internet connection and press the extract button again."
            ))
        except Exception:
            pass

    merged_images = [
        _merge_one_cv_page_on_background(
            tr_img, bg_template, header_px, footer_px,
            left_cm=left_cm, right_cm=right_cm,
            cv_scale=cv_scale, cv_align=cv_align,
        )
        for tr_img in translated_pages
    ]
    png_list, pdf_bytes = _pil_images_to_png_list_and_pdf(merged_images)
    return png_list, pdf_bytes, total_phones, total_emails, total_lines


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

            # Prefer the cleaned CV bytes (already redacted of phones/emails) so
            # sensitive contact data is never left on the design; fall back to raw.
            _cleaned_pdf_bytes = st.session_state.get("cv_cleaned_pdf_bytes")
            _cleaned_pdf_pages = _pdf_page_count(_cleaned_pdf_bytes) if (_cleaned_pdf_bytes and FITZ_AVAILABLE) else 0
            if _cleaned_pdf_pages > 1:
                cv_bytes = _cleaned_pdf_bytes
                cv_is_pdf = True
            elif st.session_state.get("cv_cleaned_image_bytes"):
                cv_bytes = st.session_state.cv_cleaned_image_bytes
                cv_is_pdf = False
            elif _cleaned_pdf_bytes:
                cv_bytes = _cleaned_pdf_bytes
                cv_is_pdf = True
            elif st.session_state.get("cv_image_bytes"):
                cv_bytes = st.session_state.cv_image_bytes
                cv_is_pdf = False
            elif st.session_state.get("cv_pdf_bytes"):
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
            cv_scale = st.session_state.get("cv_bg_cv_scale", 1.0)
            cv_align = st.session_state.get("cv_bg_cv_align", "center")
            with st.spinner("⏳ " + ("جارٍ استخراج وتنسيق النص وصورة البروفيل بالعربية..." if is_ar else "Extracting text and profile in Arabic...")):
                # In-place visual layout translation: preserves 100% of the CURRENT CV's
                # exact original design, colors, icons, cards, photo, and formatting,
                # translates English text to Arabic using the exact existing translator,
                # strips any remaining phone/email data, and renders onto the letterhead.
                extracted_page_pngs, merged_pdf_bytes, total_phones, total_emails, total_lines = (
                    _render_inplace_translated_cv_on_background_pages(
                        cv_bytes, bg_bytes, bg_ext, header_px, footer_px,
                        cv_is_pdf=cv_is_pdf, left_cm=left_cm, right_cm=right_cm,
                        cv_scale=cv_scale, cv_align=cv_align,
                    )
                )

                # Safety fallback if an unusual file had zero OCR/PDF text boxes detected in-place
                if total_lines == 0:
                    raw_lines = extract_cv_text_lines(cv_bytes, is_pdf=cv_is_pdf)
                    cleaned_lines = []
                    for line in raw_lines:
                        det_sec = _detect_cv_section(line)
                        cl, p, e, _ = remove_emails_and_phones_from_text(line)
                        total_phones += len(p)
                        total_emails += len(e)
                        if det_sec is not None and det_sec[0] == 'contact':
                            cleaned_lines.append("CONTACT")
                        elif cl.strip():
                            cleaned_lines.append(cl)
                    profile_img = _extract_profile_image(cv_bytes, is_pdf=cv_is_pdf)
                    source_design = _analyze_source_design(cv_bytes, is_pdf=cv_is_pdf)
                    extracted_page_pngs, merged_pdf_bytes = _render_source_design_on_background_pages(
                        cleaned_lines, bg_bytes, bg_ext, header_px, footer_px,
                        profile_img, source_design=source_design,
                        left_cm=left_cm, right_cm=right_cm,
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
                flash_toast(
                    "تم مسح البيانات بنجاح" if is_ar else "Data cleared successfully",
                    "success",
                )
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
