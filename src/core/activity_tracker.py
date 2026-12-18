"""Employee activity tracking (page visits + actions) for admin reports.

Every event is appended as one JSON line to activity_log.jsonl so recording an
action is cheap and safe even with concurrent Streamlit sessions (a process
lock serializes writes). The employee reports page reads the last events and
merges them with login_history.json for login/logout sessions.
"""

import json
import math
import os
import threading
import time
from datetime import datetime

try:
    from zoneinfo import ZoneInfo
    SAUDI_TZ = ZoneInfo("Asia/Riyadh")
except Exception:  # pragma: no cover - fallback
    SAUDI_TZ = None

ACTIVITY_LOG_LOCK = threading.RLock()
ACTIVITY_LOG_FILE = "activity_log.jsonl"
MAX_READ_EVENTS = 20000
MAX_COMPACT_LINES = 10000
MAX_FILE_BYTES = 12 * 1024 * 1024
MAX_COMPACT_BYTES = 8 * 1024 * 1024
MAX_TEXT_LEN = 600
MAX_WORKER_ITEMS = 5000

PAGE_LABELS = {
    "dashboard": ("الرئيسية", "Dashboard"),
    "search": ("البحث الذكي", "Smart Search"),
    "translator": ("ترجمة السير الذاتية", "CV Translator"),
    "order_processing": ("معالجة الطلبات", "Order Processing"),
    "permissions": ("الصلاحيات", "Permissions"),
    "login_history": ("تاريخ الدخول", "Login History"),
    "employee_reports": ("تقارير الموظفين", "Employee Reports"),
    "bengali_supply": ("توريد عمال بنقال", "Bengali Worker Supply"),
    "whatsapp_marketing": ("واتساب ماركتنج", "WhatsApp Marketing"),
    "duplicate_remover": ("حذف المكرر", "Duplicate Remover"),
    "cv_privacy": ("منظف السيرة الذاتية", "CV Privacy Cleaner"),
    "account": ("تسجيل الدخول والخروج", "Login / Logout"),
    "unknown": ("صفحة غير معروفة", "Unknown Page"),
}

ACTION_LABELS = {
    "login": ("تسجيل دخول", "Login"),
    "logout": ("تسجيل خروج", "Logout"),
    "page_view": ("فتح صفحة", "Open page"),
    "page_leave": ("مغادرة صفحة", "Leave page"),
    "search": ("بحث / تصفية", "Search / Filter"),
    "worker_view": ("عرض بيانات عامل", "View worker"),
    "copy_phone": ("نسخ رقم الهاتف", "Copy phone"),
    "worker_summary": ("إنشاء ملخص عامل", "Create worker summary"),
    "worker_full_info": ("عرض بيانات العامل الكاملة", "View full worker info"),
    "translate_cv": ("ترجمة سيرة ذاتية", "Translate CV"),
    "translate_file": ("ترجمة ملف", "Translate file"),
    "download_file": ("تحميل ملف", "Download file"),
    "export_whatsapp": ("تصدير للواتساب", "Export to WhatsApp"),
    "export_file": ("تصدير / تحميل ملف", "Export / Download file"),
    "export_employee_report": ("تصدير تقرير الموظفين", "Export employee report"),
    "download_cv": ("تحميل السيرة الذاتية", "Download CV"),
    "cv_privacy_merge": ("دمج السيرة مع الخلفية", "Merge CV with letterhead"),
    "cv_privacy_extract": ("تفريغ السيرة على الخلفية", "Extract CV onto letterhead"),
    "cv_privacy_clear": ("مسح بيانات منظف السيرة", "Clear CV cleaner data"),
    "whatsapp_reset_engine": ("إعادة تهيئة محرك الواتساب", "Reset WhatsApp engine"),
    "whatsapp_clear_log": ("مسح سجل إرسال الواتساب", "Clear WhatsApp send log"),
    "permissions_add_user": ("إضافة مستخدم", "Add user"),
    "permissions_update_user": ("تعديل مستخدم", "Update user"),
    "permissions_delete_user": ("حذف مستخدم", "Delete user"),
    "permissions_update_avatar": ("تحديث صورة مستخدم", "Update user photo"),
    "clear_login_history": ("مسح سجل الدخول", "Clear login history"),
    "clear_activity_log": ("مسح سجل النشاط", "Clear activity log"),
    "order_note_save": ("حفظ ملاحظات طلب", "Save request notes"),
    "order_note_clear": ("مسح ملاحظات طلب", "Clear request notes"),
    "order_delete_customer": ("حذف طلب عميل", "Delete customer request"),
    "order_hide_customer": ("إخفاء طلب عميل", "Hide customer request"),
    "order_toggle_workers": ("عرض/إخفاء عمال مطابقين", "Toggle matched workers"),
    "order_pagination": ("تنقل بين صفحات الطلبات", "Change requests page"),
    "translator_prepare": ("تجهيز ترجمة ملف", "Prepare file translation"),
    "whatsapp_start_engine": ("تشغيل محرك الواتساب", "Start WhatsApp engine"),
    "whatsapp_refresh_qr": ("تحديث رمز QR", "Refresh QR code"),
    "whatsapp_verify": ("التحقق من الاتصال", "Verify WhatsApp connection"),
    "whatsapp_send": ("إرسال رسائل واتساب", "Send WhatsApp messages"),
    "whatsapp_send_message": ("إرسال رسالة واتساب", "Send WhatsApp message"),
    "whatsapp_stop": ("إيقاف إرسال واتساب", "Stop WhatsApp sending"),
    "whatsapp_load_targets": ("تحميل أرقام للإرسال", "Load send targets"),
    "whatsapp_clear_targets": ("مسح قائمة أرقام الإرسال", "Clear send targets"),
    "whatsapp_reset_counter": ("تصفير عداد الحماية", "Reset safety counter"),
    "duplicate_process": ("معالجة وحذف المكرر", "Process duplicates"),
    "cv_privacy_clean": ("تنظيف ملف سيرة ذاتية", "Clean CV file"),
    "bengali_add_supplier": ("إضافة مورد بنغالي", "Add Bengali supplier"),
    "bengali_update_supplier": ("تعديل مورد بنغالي", "Update Bengali supplier"),
    "bengali_delete_supplier": ("حذف مورد بنغالي", "Delete Bengali supplier"),
    "bengali_add_employer": ("إضافة صاحب عمل", "Add employer"),
    "bengali_update_employer": ("تعديل صاحب عمل", "Update employer"),
    "bengali_delete_employer": ("حذف صاحب عمل", "Delete employer"),
    "bengali_add_worker": ("إضافة عامل/دفعة", "Add worker/batch"),
    "bengali_update_worker": ("تعديل عامل", "Update worker"),
    "bengali_return_worker": ("إرجاع عامل", "Return worker"),
    "bengali_delete_worker": ("حذف عامل", "Delete worker"),
    "bengali_search": ("بحث في توريد بنقال", "Search Bengali supply"),
    "profile_change": ("تغيير بيانات الحساب", "Account profile change"),
    "lang_toggle": ("تغيير اللغة", "Change language"),
}


def configure_activity_log(base_dir):
    """Sets the activity log path under the app base directory."""
    global ACTIVITY_LOG_FILE
    try:
        ACTIVITY_LOG_FILE = os.path.join(str(base_dir), "activity_log.jsonl")
    except Exception:
        pass


def _now_parts():
    try:
        dt = datetime.now(SAUDI_TZ) if SAUDI_TZ is not None else datetime.now()
    except Exception:
        dt = datetime.now()
    return (
        dt.strftime("%Y-%m-%d"),
        dt.strftime("%I:%M %p").replace("AM", "ص").replace("PM", "م"),
    )


def page_label(page):
    key = str(page or "unknown").strip() or "unknown"
    return PAGE_LABELS.get(key, (key, key))


def action_label(action):
    key = str(action or "").strip()
    return ACTION_LABELS.get(key, (key or "إجراء", key or "Action"))


def format_duration(seconds, is_ar=True):
    """Compact duration: 45 ث / 3 د / 1 س 5 د / 2 ي."""
    try:
        secs = int(round(float(seconds)))
    except Exception:
        return "—"
    if secs < 0:
        secs = 0
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, s = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days} ي" if is_ar else f"{days}d")
    if hours:
        parts.append(f"{hours} س" if is_ar else f"{hours}h")
    if minutes:
        parts.append(f"{minutes} د" if is_ar else f"{minutes}m")
    if not parts:
        parts.append(f"{s} ث" if is_ar else f"{s}s")
    return " ".join(parts)


def _sanitize_text(value, max_len=MAX_TEXT_LEN):
    try:
        text = str(value)
    except Exception:
        return ""
    text = text.replace("\x00", "").strip()
    if len(text) > max_len:
        text = text[: max_len - 1] + "…"
    return text


def _sanitize_worker_items(items, max_items=MAX_WORKER_ITEMS):
    """Sanitizes a full worker list (name + phone) for search events."""
    out = []
    try:
        if not isinstance(items, (list, tuple)):
            return out
        for item in items[:max_items]:
            name, phone = "", ""
            if isinstance(item, dict):
                name = _sanitize_text(item.get("name", ""), 150)
                phone = _sanitize_text(item.get("phone", ""), 60)
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                name = _sanitize_text(item[0], 150)
                phone = _sanitize_text(item[1], 60)
            if name or phone:
                out.append({"name": name, "phone": phone})
    except Exception:
        pass
    return out


def _sanitize_value(value, depth=0):
    if depth > 4:
        return _sanitize_text(value, 120)
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        try:
            if math.isnan(value) or math.isinf(value):
                return None
        except Exception:
            return None
        return value
    if isinstance(value, str):
        return _sanitize_text(value)
    if isinstance(value, dict):
        out = {}
        for idx, (k, v) in enumerate(value.items()):
            if idx >= 50:
                break
            key = _sanitize_text(k, 100)
            if key == "workers":
                out[key] = _sanitize_worker_items(v)
            else:
                out[key] = _sanitize_value(v, depth + 1)
        return out
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        return [_sanitize_value(v, depth + 1) for v in items[:30]]
    try:
        return _sanitize_text(value)
    except Exception:
        return ""


def _build_summary(action, target, summary_ar, summary_en):
    act_ar, act_en = action_label(action)
    target_txt = _sanitize_text(target, 160)
    ar = _sanitize_text(summary_ar) if summary_ar else ""
    en = _sanitize_text(summary_en) if summary_en else ""
    if not ar:
        ar = f"{act_ar}: {target_txt}" if target_txt else act_ar
    if not en:
        en = f"{act_en}: {target_txt}" if target_txt else act_en
    return ar, en


def log_activity(
    username,
    display_name,
    role,
    session_id,
    page,
    action,
    summary_ar="",
    summary_en="",
    target="",
    details=None,
):
    """Appends one activity event to activity_log.jsonl (thread-safe)."""
    try:
        uname = str(username or "").lower().strip()
        if not uname:
            return None
        now_ts = time.time()
        date_str, time_str = _now_parts()
        page_key = str(page or "unknown").strip() or "unknown"
        action_key = str(action or "").strip() or "action"
        p_ar, p_en = page_label(page_key)
        a_ar, a_en = action_label(action_key)
        target_txt = _sanitize_text(target, 180)
        sum_ar, sum_en = _build_summary(action_key, target_txt, summary_ar, summary_en)
        event = {
            "id": f"{int(now_ts * 1000)}-{os.getpid()}",
            "ts": now_ts,
            "date": date_str,
            "time": time_str,
            "username": uname,
            "display_name": _sanitize_text(display_name, 160) or uname,
            "role": _sanitize_text(role, 40),
            "session_id": _sanitize_text(session_id, 80) if session_id else None,
            "page": page_key,
            "page_label_ar": p_ar,
            "page_label_en": p_en,
            "action": action_key,
            "action_label_ar": a_ar,
            "action_label_en": a_en,
            "target": target_txt,
            "summary_ar": sum_ar,
            "summary_en": sum_en,
            "details": _sanitize_value(details) if isinstance(details, dict) else {},
        }
        line = json.dumps(event, ensure_ascii=False)
        with ACTIVITY_LOG_LOCK:
            path = ACTIVITY_LOG_FILE
            try:
                parent = os.path.dirname(os.path.abspath(path))
                if parent and not os.path.exists(parent):
                    os.makedirs(parent, exist_ok=True)
            except Exception:
                pass
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            try:
                if os.path.getsize(path) > MAX_FILE_BYTES:
                    _compact_locked(path, MAX_COMPACT_LINES, MAX_COMPACT_BYTES)
            except Exception:
                pass
        return event
    except Exception:
        return None


def _compact_locked(path, keep_lines=MAX_COMPACT_LINES, max_bytes=MAX_COMPACT_BYTES):
    """Keeps only newest events, bounded by line count and total bytes.

    Caller must hold ACTIVITY_LOG_LOCK. The newest line is always kept even
    when it alone exceeds max_bytes so the most recent action is never lost.
    """
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            all_lines = f.readlines()
        if not all_lines:
            return
        selected = all_lines
        if keep_lines is not None and keep_lines > 0 and len(selected) > keep_lines:
            selected = selected[-keep_lines:]
        if max_bytes is not None and max_bytes > 0:
            total = 0
            start = len(selected)
            for idx in range(len(selected) - 1, -1, -1):
                size = len(selected[idx].encode("utf-8", errors="ignore"))
                if idx < len(selected) - 1 and total + size > max_bytes:
                    break
                total += size
                start = idx
            selected = selected[start:]
        if len(selected) != len(all_lines):
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.writelines(selected)
            os.replace(tmp, path)
    except Exception:
        pass


def load_activity_events():
    """Returns stored activity events (oldest first)."""
    try:
        with ACTIVITY_LOG_LOCK:
            path = ACTIVITY_LOG_FILE
            if not os.path.exists(path):
                return []
            events = []
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                        if isinstance(ev, dict):
                            events.append(ev)
                    except Exception:
                        continue
            if len(events) > MAX_READ_EVENTS:
                events = events[-MAX_READ_EVENTS:]
            return events
    except Exception:
        return []


def clear_activity_events():
    """Clears the activity log file."""
    try:
        with ACTIVITY_LOG_LOCK:
            with open(ACTIVITY_LOG_FILE, "w", encoding="utf-8"):
                pass
        return True
    except Exception:
        return False


def get_display_name(user_obj, fallback=""):
    try:
        if isinstance(user_obj, dict):
            fn_ar = str(user_obj.get("first_name_ar", "") or "").strip()
            fa_ar = str(user_obj.get("father_name_ar", "") or "").strip()
            if fn_ar or fa_ar:
                return f"{fn_ar} {fa_ar}".strip()
            fn_en = str(user_obj.get("first_name_en", "") or "").strip()
            fa_en = str(user_obj.get("father_name_en", "") or "").strip()
            if fn_en or fa_en:
                return f"{fn_en} {fa_en}".strip()
            uname = str(user_obj.get("username", "") or "").strip()
            if uname:
                return uname
    except Exception:
        pass
    return str(fallback or "")


def track_current_action(
    action,
    summary_ar="",
    summary_en="",
    target="",
    details=None,
    page_override=None,
):
    """Convenience wrapper usable from app.py and UI modules.

    Reads the current Streamlit user/session/page from session_state. Silently
    ignores calls outside a logged-in Streamlit run (tests/background tasks).
    """
    try:
        import streamlit as st

        user = st.session_state.get("user")
        if not isinstance(user, dict) or not user.get("username"):
            return None
        username = str(user.get("username", "")).lower().strip()
        page = page_override or st.session_state.get("page", "dashboard")
        session_id = st.session_state.get("login_session_id")
        return log_activity(
            username=username,
            display_name=get_display_name(user, username),
            role=user.get("role", ""),
            session_id=session_id,
            page=page,
            action=action,
            summary_ar=summary_ar,
            summary_en=summary_en,
            target=target,
            details=details,
        )
    except Exception:
        return None


def event_summary(event, is_ar=True):
    """Human-readable summary of an event in the requested language."""
    if not isinstance(event, dict):
        return ""
    if is_ar:
        txt = event.get("summary_ar") or ""
    else:
        txt = event.get("summary_en") or ""
    if txt:
        return txt
    label = action_label(event.get("action", ""))[0 if is_ar else 1]
    target = event.get("target") or ""
    return f"{label}: {target}" if target else label
