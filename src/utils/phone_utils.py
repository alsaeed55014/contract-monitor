import re
import pandas as pd
import io
import os
import streamlit as st
from datetime import datetime

def format_phone_number(phone):
    """
    Pasha's Global Smart Formatter - Asian & African Edition.
    Automatically detects country by local prefix.
    """
    if not phone:
        return None
    
    # 1. Clean characters: Keep ONLY digits. (Handle leading plus separately)
    has_leading_plus = str(phone).strip().startswith('+')
    clean = re.sub(r'[^\d]', '', str(phone))
    
    if not clean: return None
    
    # 2. Re-attach plus if it was there or handle 00
    if has_leading_plus:
        s = clean
        return '+' + s if len(s) > 8 else None
    if str(phone).strip().startswith('00'):
        s = clean
        return '+' + s if len(s) > 8 else None
    
    s = clean
    
    # -- EGYPT (+20): Starts with 01 (11 digits)
    if s.startswith('01') and len(s) == 11:
        return f"+20{s[1:]}"

    # -- SAUDI ARABIA (+966): Starts with 05 (10 digits)
    if s.startswith('05') and len(s) == 10:
        return f"+966{s[1:]}"
    if s.startswith('5') and len(s) == 9:
        return f"+966{s}"

    # -- PAKISTAN (+92): Starts with 03 (11 digits)
    if s.startswith('03') and len(s) == 11:
        return f"+92{s[1:]}"

    # -- BANGLADESH (+880): Starts with 01 (11 digits)
    if s.startswith('01') and len(s) == 11:
        if s[2] in ['3', '4', '6', '7', '8', '9']:
            return f"+880{s[1:]}"
        return f"+20{s[1:]}"

    # -- INDIA (+91): 10 digits starting with 7, 8, 9
    if len(s) == 10 and s[0] in ['7', '8', '9']:
        return f"+91{s}"

    # -- NEPAL (+977): 10 digits starting with 98 or 97
    if len(s) == 10 and (s.startswith('98') or s.startswith('97')):
        return f"+977{s}"

    # -- PHILIPPINES (+63): Starts with 09 (11 digits)
    if s.startswith('09') and len(s) == 11:
        return f"+63{s[1:]}"

    # -- UAE (+971): Starts with 05 (10 digits)
    if s.startswith('05') and len(s) == 10:
        if s[2] in ['0', '2', '4', '5', '6', '8']:
            return f"+971{s[1:]}"
        return f"+966{s[1:]}"

    # -- JORDAN (+962): Starts with 07 (10 digits)
    if s.startswith('07') and len(s) == 10:
        return f"+962{s[1:]}"

    # -- KUWAIT (+965): 8 digits starting with 5, 6, 9
    if len(s) == 8 and s[0] in ['5', '6', '9']:
        return f"+965{s}"

    # 4. Final Fallback
    if len(s) >= 11:
        return f"+{s}"
    
    return None

def save_to_local_desktop(df, base_filename="المرشحين"):
    """
    Attempts to save a copy of the Excel file to the Windows Desktop.
    Only works if the script is running with access to the local filesystem.
    """
    try:
        # 1. Identify Desktop Path
        desktop = os.path.join(os.path.expanduser("~"), "Desktop")
        if not os.path.exists(desktop):
            # Fallback for different Windows versions/languages
            desktop = os.path.join(os.environ["USERPROFILE"], "Desktop")
        
        # 2. Create Target Folder
        folder_name = "المرشحين للوظائف"
        target_dir = os.path.join(desktop, folder_name)
        if not os.path.exists(target_dir):
            os.makedirs(target_dir)
        
        # 3. Save File
        timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M")
        filename = f"{base_filename}_{timestamp}.xlsx"
        filepath = os.path.join(target_dir, filename)
        
        df.to_excel(filepath, index=False)
        return filepath
    except Exception as e:
        print(f"Error saving to desktop: {e}")
        return None

def is_local_windows_pc():
    """Detects if we're on a local Windows machine vs Cloud."""
    is_windows = os.name == 'nt'
    # Streamlit Cloud usually mounts code in /mount/
    is_cloud = "/mount/" in __file__.replace("\\", "/") 
    return is_windows and not is_cloud

def render_pasha_export_button(df, label, filename, base_save_name, key=None):
    """
    Renders either a Desktop Save button (for local PC) or a Download button (for others).
    This prevents duplicate downloads in the 'Downloads' folder on PC.
    """
    st.markdown('<div class="whatsapp-export-btn">', unsafe_allow_html=True)

    def _log_export(saved_path=""):
        try:
            from src.core.activity_tracker import track_current_action
            _rows = len(df) if df is not None else 0
            track_current_action(
                "export_file",
                summary_ar=f"تصدير / تحميل ملف: {filename} ({_rows} صف)",
                summary_en=f"Exported / downloaded file: {filename} ({_rows} rows)",
                target=str(filename),
                details={
                    "filename": str(filename), "rows": _rows, "label": str(label),
                    "saved_path": str(saved_path or ""), "ok": True, "key": str(key or ""),
                },
            )
        except Exception:
            pass

    if is_local_windows_pc():
        def do_save():
            path = save_to_local_desktop(df, base_save_name)
            if path:
                _log_export(saved_path=path)
                st.toast(f"تم الحفظ في مجلد المرشحين", icon='📁')
        
        if st.button(label, key=key, width='stretch', on_click=do_save):
            st.success("✅ " + ("تم الحفظ بنجاح" if st.session_state.get('lang') == 'ar' else "Saved Successfully"))

    else:
        # Generate real openpyxl Excel bytes in memory
        towrite = io.BytesIO()
        df.to_excel(towrite, index=False, engine='openpyxl')
        excel_bytes = towrite.getvalue()
        is_ar = st.session_state.get('lang', 'ar') == 'ar'
        is_mobile_app = bool(st.session_state.get('_is_mobile_app', False))
        if not is_mobile_app:
            try:
                _h = st.context.headers if hasattr(st, "context") else {}
                _ua = str(_h.get("User-Agent") or _h.get("user-agent") or "").lower()
                if "plsandroidapp" in _ua:
                    is_mobile_app = True
            except Exception:
                pass

        if is_mobile_app:
            # On Android APK: pass the exact Excel bytes directly via AndroidBridge so
            # the file is ALWAYS saved full-size to Downloads (never 0.0B from /media/ expiry).
            if st.button(label, key=key, width='stretch'):
                import base64 as _b64
                import json as _json
                import time as _time
                _b64_str = _b64.b64encode(excel_bytes).decode('ascii')
                _mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                _data_uri = f"data:{_mime};base64,{_b64_str}"
                _nonce = int(_time.time() * 1000)
                st.html(
                    f"""<script>
/* dl_xl_{_nonce} */
(function() {{
    try {{
        var br = window.AndroidBridge || (window.parent && window.parent.AndroidBridge) || (window.top && window.top.AndroidBridge);
        if (br && br.saveBase64File) {{
            br.saveBase64File({_json.dumps(_data_uri)}, {_json.dumps(str(filename))}, {_json.dumps(_mime)});
        }}
    }} catch(e) {{}}
}})();
</script>""",
                    unsafe_allow_javascript=True,
                )
                _log_export(saved_path=f"Android/Downloads/{filename}")
                st.toast(f"✅ {'جاري حفظ الملف' if is_ar else 'Saving file'}: {filename} ({max(1, len(excel_bytes)//1024)} KB)")
        else:
            if st.download_button(
                label=label,
                data=excel_bytes,
                file_name=filename,
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                key=key,
                width='stretch'
            ):
                _log_export()

        # Direct 1-tap transfer into WhatsApp Marketing (no need to download & re-upload Excel!)
        if df is not None and not df.empty:
            _direct_key = f"{key or filename}_direct_wa_mkt"
            _direct_lbl = (
                f"🚀 إرسال مباشر لواتساب ماركتنج ({len(df)})"
                if is_ar else
                f"🚀 Send Directly to WhatsApp Marketing ({len(df)})"
            )
            if st.button(_direct_lbl, key=_direct_key, width='stretch'):
                st.session_state["_wa_direct_import_df"] = df.copy()
                st.session_state["_wa_direct_import_source"] = str(filename)
                st.session_state["page"] = "whatsapp_marketing"
                _log_export(saved_path="Direct -> WhatsApp Marketing")
                st.rerun()
    st.markdown('</div>', unsafe_allow_html=True)

def create_pasha_whatsapp_excel(df, lang='ar'):
    """
    Creates a specialized Excel for Pasha's WhatsApp Broadcast.
    Includes all requested fields for full data context.
    (Pure data generation, no side effects)
    """
    if df.empty:
        return None
    
    # 2026 Premium Localization Update
    is_ar = lang == 'ar'
    iqama_header = "رقم الإقامة" if is_ar else "Iqama ID number"
    name_header = "الاسم" if is_ar else "Candidate Name"
    phone_header = "رقم الجوال" if is_ar else "Mobile Number"
    cv_header = "السيرة الذاتية" if is_ar else "CV / Resume"
    nat_header = "الجنسيه" if is_ar else "Nationality"
    gender_header = "الجنس" if is_ar else "Gender"
    age_header = "العمر" if is_ar else "Age"
    city_header = "المدينة" if is_ar else "City"
    job_header = "الوظيفه المطلوبه" if is_ar else "Requested Job"
    field_exp_header = "الخبرة في هذا المجال" if is_ar else "Field Experience"
    skills_header = "مهارات اخرى" if is_ar else "Other Skills"
    outside_header = "هل يمكنك العمل خارج المدينة" if is_ar else "Work Outside City"
    ready_header = "هل انت جاهز للعمل فورا" if is_ar else "Ready Immediately"
    family_header = "هل معك عائلته" if is_ar else "With Family"
    transfer_header = "عدد مرات نقل الكفالة" if is_ar else "Transfer Count"
    other_jobs_header = "ما هي الوظائف الأخرى التي يمكنك القيام بها" if is_ar else "What other jobs can you do"
    
    # Mapping for all requested fields
    mapping = {
        name_header: ["الاسم الكامل", "full name", "worker name", "الاسم", "name", "candidate name", "اسم العامل"],
        phone_header: ["رقم الهاتف", "whatsapp", "phone", "mobile", "جوال", "mobile number", "رقم الجوال", "رقم الموبايل", "الجوال", "الهاتف"],
        cv_header: ["سيرة الذاتية", "cv", "resume", "link", "سيرة", "resume link", "تحميل السيرة الذاتية"],
        nat_header: ["الجنسيه", "nationality", "country", "الجنسية"],
        gender_header: ["الجنس", "gender", "sex"],
        age_header: ["العمر", "age"],
        city_header: ["المدينة", "city", "location"],
        job_header: ["الوظيفه المطلوبه", "job", "position", "role", "المهنة", "requested job", "الوظيفة المطلوبة"],
        field_exp_header: ["الخبرة في هذا المجال", "field experience"],
        skills_header: ["مهارات اخرى", "other skills", "skills", "مهارات أخرى"],
        outside_header: ["العمل خارج المدينة", "work outside city", "travel", "work outside city", "هل يمكنك العمل خارج مدينتك؟"],
        ready_header: ["جاهز للعمل", "ready for work", "immediately", "ready immediately", "هل أنت جاهز للعمل فوراً؟"],
        family_header: ["مع عائلته", "with family", "الحالة الاجتماعية"],
        iqama_header: ["رقم الاقامة", "رقم الإقامة", "iqama", "residency", "iqama id number", "iqama id"],
        transfer_header: ["نقل الكفالة", "transfer count", "عدد مرات نقل الكفالة"],
        other_jobs_header: [
            "وظائف أخرى", "وظائف اخرى", "الوظائف الأخرى", "الوظائف الاخرى", "other jobs", "other job",
            "ما هي الوظائف الأخرى التي يمكنك القيام بها", "ما هي الوظائف", "ماهي الوظائف", "وظايف اخرى",
            "what other jobs can you do"
        ]
    }

    def find_actual_col(keywords):
        for c in df.columns:
            if any(k in str(c).lower() for k in keywords):
                return c
        return None

    actual_cols_map = {}
    for standard_name, keywords in mapping.items():
        found = find_actual_col(keywords)
        if found:
            actual_cols_map[standard_name] = found

    export_data = []
    phone_col = actual_cols_map.get(phone_header)
    
    for _, row in df.iterrows():
        raw_phone = str(row[phone_col]).strip() if phone_col and phone_col in row else ""
        clean_phone = format_phone_number(raw_phone)
        if not clean_phone:
            clean_phone = format_phone_number("".join(raw_phone.split()))
            
        if clean_phone:
            entry = {}
            for k, v in row.items():
                if not str(k).startswith("__"):
                    val = str(v).strip() if pd.notna(v) else ""
                    if str(val).lower() == 'nan': val = ""
                    entry[k] = val
                    
            if phone_col:
                entry[phone_col] = clean_phone
            else:
                entry[phone_header] = clean_phone
                
            export_data.append(entry)
            
    export_df = pd.DataFrame(export_data)
    
    if export_df.empty:
        return None
        
    towrite = io.BytesIO()
    export_df.to_excel(towrite, index=False, engine='openpyxl')
    towrite.seek(0)
    return towrite, export_df

def validate_numbers(text):
    """
    Parses a block of text and extracts valid phone numbers.
    Returns (valid_list, invalid_count, total_count).
    """
    if not text:
        return [], 0, 0
    
    # Split by common delimiters: newline, comma, semicolon, space
    raw_entries = re.split(r'[\n,; ]+', str(text).strip())
    
    valid_numbers = []
    invalid_count = 0
    
    for entry in raw_entries:
        entry = entry.strip()
        if not entry: continue
        
        formatted = format_phone_number(entry)
        if formatted:
            valid_numbers.append(formatted)
        else:
            invalid_count += 1
            
    return valid_numbers, invalid_count, len(raw_entries)


_AR_TO_EN_DIGITS = str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹', '01234567890123456789')
_MULTI_SEP_RE = re.compile(
    r'[\n\r/\\|,،;&]+|\b(?:or|and)\b|(?:أو)|(?<=[\d\s])و(?=[\s+\d])|'
    r'(?<=\d)\s*[-–—]\s*(?=(?:\+|00|05|966|971|965|974|973|968|962|01|03|07|09)\d{6,})|'
    r'(?<=\d)\s*(?=\+)',
    re.IGNORECASE,
)
_CONCAT_PHONE_SPECS = (
    (re.compile(r'009665\d{8}'), 0),
    (re.compile(r'9665\d{8}'), 0),
    (re.compile(r'96605\d{8}'), 1),
    (re.compile(r'009715\d{8}'), 0),
    (re.compile(r'9715\d{8}'), 0),
    (re.compile(r'00965[569]\d{7}'), 0),
    (re.compile(r'965[569]\d{7}'), 0),
    (re.compile(r'00974\d{8}'), 0),
    (re.compile(r'974\d{8}'), 0),
    (re.compile(r'00973\d{8}'), 0),
    (re.compile(r'973\d{8}'), 0),
    (re.compile(r'00968\d{8}'), 0),
    (re.compile(r'968\d{8}'), 0),
    (re.compile(r'009627\d{8}'), 0),
    (re.compile(r'9627\d{8}'), 0),
    (re.compile(r'00201\d{9}'), 0),
    (re.compile(r'201\d{9}'), 0),
    (re.compile(r'2001\d{9}'), 1),
    (re.compile(r'00923\d{9}'), 0),
    (re.compile(r'923\d{9}'), 0),
    (re.compile(r'0091[6-9]\d{9}'), 0),
    (re.compile(r'91[6-9]\d{9}'), 0),
    (re.compile(r'008801\d{9}'), 0),
    (re.compile(r'8801\d{9}'), 0),
    (re.compile(r'00639\d{9}'), 0),
    (re.compile(r'639\d{9}'), 0),
    (re.compile(r'009779\d{9}'), 0),
    (re.compile(r'9779\d{9}'), 0),
    (re.compile(r'05\d{8}'), 0),
    (re.compile(r'07\d{8}'), 0),
    (re.compile(r'01\d{9}'), 0),
    (re.compile(r'03\d{9}'), 0),
    (re.compile(r'09\d{9}'), 0),
    (re.compile(r'5\d{8}'), 2),
    (re.compile(r'[569]\d{7}'), 3),
)
_SUGGEST_MOBILE_RE = re.compile(
    r'(?:00)?9665\d{8}|(?:00)?9715\d{8}|05\d{8}|01\d{9}|03\d{9}|09\d{9}'
)


def canonical_phone_key(phone: str) -> str:
    """Return canonical digits key for deduplicating equivalent phone formats."""
    s = str(phone or '').translate(_AR_TO_EN_DIGITS)
    digits = re.sub(r'\D', '', s)
    if digits.startswith('00'):
        digits = digits[2:]
    if len(digits) == 10 and digits.startswith('05'):
        return '966' + digits[1:]
    if len(digits) == 9 and digits.startswith('5'):
        return '966' + digits
    if len(digits) == 13 and digits.startswith('96605'):
        return '966' + digits[4:]
    if len(digits) == 11 and digits.startswith('01'):
        return '20' + digits[1:]
    if len(digits) == 13 and digits.startswith('2001'):
        return '20' + digits[3:]
    return digits


def _partition_concatenated_digits(digits: str) -> list:
    """Split concatenated phone digits (e.g. '9665043364050557251000') into segments."""
    n = len(digits)
    if n < 16 or n > 64:
        return []
    memo = {}

    def solve(idx: int):
        if idx == n:
            return (0, ())
        if idx in memo:
            return memo[idx]
        best = None
        for rx, penalty in _CONCAT_PHONE_SPECS:
            m = rx.match(digits, idx)
            if not m:
                continue
            nxt = solve(m.end())
            if nxt is None:
                continue
            score = 10 + penalty + nxt[0]
            if best is None or score < best[0]:
                best = (score, (m.group(0),) + nxt[1])
        memo[idx] = best
        return best

    res = solve(0)
    return list(res[1]) if res else []


def split_phone_numbers(raw_phone) -> list:
    """Extract individual clean phone tokens from separated or concatenated input."""
    text = str(raw_phone or '').translate(_AR_TO_EN_DIGITS)
    for ch in ('\u200b', '\u200c', '\u200d', '\ufeff', '\u200e', '\u200f', '\u202a', '\u202c', '\u2066', '\u2069'):
        text = text.replace(ch, '')
    text = re.sub(r'(?<=\d)\.0(?!\d)', '', text).strip()
    if not text or text.lower() in ('nan', 'none', 'null'):
        return []

    raw_chunks = [c.strip() for c in _MULTI_SEP_RE.split(text) if c and c.strip()]
    # Also split whitespace-separated chunks if combined digits exceed E.164 max (15)
    expanded_chunks = []
    for chunk in raw_chunks:
        chunk_digits = re.sub(r'\D', '', chunk)
        if len(chunk_digits) > 15 and re.search(r'\s', chunk):
            ws_parts = [p.strip() for p in re.split(r'\s+', chunk) if p.strip()]
            ws_valid = all(7 <= len(re.sub(r'\D', '', p)) <= 15 for p in ws_parts)
            if ws_valid and len(ws_parts) > 1:
                expanded_chunks.extend(ws_parts)
                continue
        expanded_chunks.append(chunk)

    candidates = []
    seen_keys = set()

    def _add_token(tok: str) -> None:
        tok = tok.strip()
        if not tok:
            return
        has_plus = tok.startswith('+')
        digits = re.sub(r'\D', '', tok)
        if not digits or set(digits) <= {'0'}:
            return
        if len(digits) < 8 or len(digits) > 15:
            return
        val = f"+{digits}" if has_plus else digits
        key = canonical_phone_key(val)
        if key and key not in seen_keys:
            seen_keys.add(key)
            candidates.append(val)

    for chunk in expanded_chunks:
        has_plus = chunk.startswith('+')
        digits = re.sub(r'\D', '', chunk)
        if not digits:
            continue
        if len(digits) > 15:
            parts = _partition_concatenated_digits(digits)
            if parts:
                for p_idx, part in enumerate(parts):
                    _add_token(f"+{part}" if (p_idx == 0 and has_plus) else part)
            else:
                for m in _SUGGEST_MOBILE_RE.finditer(digits):
                    _add_token(m.group(0))
        elif 8 <= len(digits) <= 15:
            _add_token(f"+{digits}" if has_plus else digits)

    return candidates


def inspect_phone_value(raw_phone) -> dict:
    """Analyze a phone field and report status ('ok' | 'multi' | 'invalid') and split candidates."""
    raw_str = str(raw_phone or '').strip()
    if raw_str.lower() in ('nan', 'none', 'null'):
        raw_str = ''
    norm = raw_str.translate(_AR_TO_EN_DIGITS)
    norm = re.sub(r'(?<=\d)\.0(?!\d)', '', norm)
    all_digits = re.sub(r'\D', '', norm)
    candidates = split_phone_numbers(raw_str)

    if len(candidates) >= 2:
        return {
            'raw': raw_str,
            'candidates': candidates,
            'display': ' / '.join(candidates),
            'status': 'multi',
            'digit_count': len(all_digits),
        }
    if len(candidates) == 1:
        # If raw had >15 digits and couldn't cleanly partition everything (only 1 partial match), flag for review
        if len(all_digits) > 15 and not _partition_concatenated_digits(all_digits):
            # Check if raw was separated with non-digit junk or same number repeated
            key_once = canonical_phone_key(candidates[0])
            if all_digits == key_once or len(all_digits) >= 16 and key_once and all_digits.count(key_once[-8:]) >= 2:
                return {
                    'raw': raw_str,
                    'candidates': candidates,
                    'display': candidates[0],
                    'status': 'ok',
                    'digit_count': len(all_digits),
                }
            return {
                'raw': raw_str,
                'candidates': candidates,
                'display': all_digits,
                'status': 'invalid',
                'digit_count': len(all_digits),
            }
        return {
            'raw': raw_str,
            'candidates': candidates,
            'display': candidates[0],
            'status': 'ok',
            'digit_count': len(all_digits),
        }
    return {
        'raw': raw_str,
        'candidates': [],
        'display': all_digits or raw_str,
        'status': 'invalid',
        'digit_count': len(all_digits),
    }
