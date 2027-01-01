import streamlit as st
import pandas as pd
import io
import os
import sys
import json
import copy
import hashlib
import threading
import time
from datetime import datetime, timedelta
from typing import Dict, List, Any, Union
import pytz
import base64
import re
import hmac
import uuid
import urllib.parse

# Saudi Arabia timezone for consistent time display
SAUDI_TZ = pytz.timezone('Asia/Riyadh')

def get_saudi_time():
    """Get current time in Saudi Arabia timezone."""
    return datetime.now(SAUDI_TZ)

# 1. Ensure project root is in path (Robust Injection)
# Get the absolute path of the directory containing app.py
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = BASE_DIR
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

# Add src to path as well to allow both 'import src.core' and 'import core'
SRC_DIR = os.path.join(BASE_DIR, 'src')
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

try:
    from src.core.contracts import ContractManager
    from src.core.runtime_locks import (
        LOGIN_HISTORY_LOCK, ONLINE_USERS_LOCK,
        ACTIVE_STREAMLIT_SESSIONS, DISCONNECTED_LOGIN_SESSIONS,
        ACTIVE_STREAMLIT_SESSIONS_LOCK, try_claim_login_reaper,
    )
    from src.core.activity_tracker import (
        configure_activity_log, log_activity, load_activity_events,
        clear_activity_events, track_current_action, page_label as activity_page_label,
        action_label as activity_action_label, format_duration as activity_format_duration,
        event_summary as activity_event_summary, get_display_name as activity_display_name,
        MAX_WORKER_ITEMS as ACTIVITY_MAX_WORKERS,
    )
    from src.data.bengali_manager import BengaliDataManager
    from src.utils.phone_utils import create_pasha_whatsapp_excel, format_phone_number, save_to_local_desktop, render_pasha_export_button, is_local_windows_pc
    from src.utils.data_utils import sort_by_reg_date_desc
    from src.core.matcher import CandidateMatcher, format_match_result, _find_city_region, _fuzzy_match, REGION_PROXIMITY, REGION_MAP
    from src.logic.login_history_cloud import (
        pull_login_history as _pull_login_history_cloud,
        sync_login_history as _sync_login_history_cloud,
        clear_login_history_cloud as _clear_login_history_cloud,
        merge_login_logs as _merge_login_logs,
        CLOUD_SYNC_STATE as _LOGIN_CLOUD_STATE,
        CLOUD_SYNC_LOCK as _LOGIN_CLOUD_STATE_LOCK,
    )
    from src.logic.mobile_session import (
        create_mobile_token as _create_mobile_token,
        verify_mobile_token as _verify_mobile_token,
        validate_active_session as _validate_active_session,
        invalidate_cloud_users_cache as _invalidate_mobile_users_cache,
        build_notification_snapshot as _build_mobile_notif_snapshot,
    )
    from src.core.notification_feed import (
        update_notification_feed as _update_notification_feed,
    )
    from src.core.notification_l10n import (
        translate_notification_value as _translate_notif_value,
        contains_arabic as _contains_arabic,
        is_viewer_role as _is_viewer_role,
    )
    from src.ui.notification_bell import (
        bell_slot_html as _bell_slot_html,
        render_notification_bell as _render_notification_bell,
        emit_notification_bell_update as _emit_notification_bell_update,
        notifications_from_snapshot as _notifications_from_snapshot,
    )
    from src.ui.flash_toast import flash_toast, pop_flash_toast
except ImportError:
    # Fallback for different environment path configurations
    from core.contracts import ContractManager
    from core.runtime_locks import (
        LOGIN_HISTORY_LOCK, ONLINE_USERS_LOCK,
        ACTIVE_STREAMLIT_SESSIONS, DISCONNECTED_LOGIN_SESSIONS,
        ACTIVE_STREAMLIT_SESSIONS_LOCK, try_claim_login_reaper,
    )
    from core.activity_tracker import (
        configure_activity_log, log_activity, load_activity_events,
        clear_activity_events, track_current_action, page_label as activity_page_label,
        action_label as activity_action_label, format_duration as activity_format_duration,
        event_summary as activity_event_summary, get_display_name as activity_display_name,
        MAX_WORKER_ITEMS as ACTIVITY_MAX_WORKERS,
    )
    from data.bengali_manager import BengaliDataManager
    from utils.phone_utils import create_pasha_whatsapp_excel, format_phone_number, save_to_local_desktop, render_pasha_export_button, is_local_windows_pc
    from utils.data_utils import sort_by_reg_date_desc
    from core.matcher import CandidateMatcher, format_match_result, _find_city_region, _fuzzy_match, REGION_PROXIMITY, REGION_MAP
    from logic.login_history_cloud import (
        pull_login_history as _pull_login_history_cloud,
        sync_login_history as _sync_login_history_cloud,
        clear_login_history_cloud as _clear_login_history_cloud,
        merge_login_logs as _merge_login_logs,
        CLOUD_SYNC_STATE as _LOGIN_CLOUD_STATE,
        CLOUD_SYNC_LOCK as _LOGIN_CLOUD_STATE_LOCK,
    )
    from logic.mobile_session import (
        create_mobile_token as _create_mobile_token,
        verify_mobile_token as _verify_mobile_token,
        validate_active_session as _validate_active_session,
        invalidate_cloud_users_cache as _invalidate_mobile_users_cache,
        build_notification_snapshot as _build_mobile_notif_snapshot,
    )
    from core.notification_feed import (
        update_notification_feed as _update_notification_feed,
    )
    from core.notification_l10n import (
        translate_notification_value as _translate_notif_value,
        contains_arabic as _contains_arabic,
        is_viewer_role as _is_viewer_role,
    )
    from ui.notification_bell import (
        bell_slot_html as _bell_slot_html,
        render_notification_bell as _render_notification_bell,
        emit_notification_bell_update as _emit_notification_bell_update,
        notifications_from_snapshot as _notifications_from_snapshot,
    )
    from ui.flash_toast import flash_toast, pop_flash_toast

try:
    configure_activity_log(BASE_DIR)
except Exception:
    pass

# 2. Local Auth Class to prevent Import/Sync Errors
class AuthManager:
    def __init__(self, users_file_path):
        self.users_file = users_file_path
        self.users = {}
        self.is_bilingual = True # Version marker for session refresh
        self._cloud_sync_started = False
        self._cloud_sync_done = threading.Event()
        self._cloud_loaded = False
        self._local_loaded = False
        # 1. حمِّن المستخدمين من الملف المحلي أولاً حتى تظهر شاشة الدخول فوراً
        self.load_users()
        # 2. مزامنة السحابة في خيط خلفي لا يمنع واجهة المستخدم
        self._start_cloud_sync()

    def _default_admin_record(self):
        return {
            "password": self.hash_password("266519111"), # User's preferred password
            "plain_password": "266519111",
            "role": "admin",
            "first_name_ar": "السعيد",
            "father_name_ar": "الوزان",
            "first_name_en": "Alsaeed",
            "father_name_en": "Alwazzan",
            "permissions": ["all"]
        }

    def load_users(self):
        """تحميل المستخدمين من المخبأ المحلي (users.json) فقط — سريع وبدون شبكة.
        تتم مزامنة السحابة بشكل منفصل في خيط خلفي عبر _start_cloud_sync()."""
        self.users = {}
        self._local_loaded = False
        if os.path.exists(self.users_file):
            try:
                with open(self.users_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    loaded = data.get("users", {})
                    if isinstance(loaded, dict) and loaded:
                        self.users = loaded
                        self._local_loaded = True
            except Exception as e:
                # Store error for UI feedback
                self.load_error = str(e)
                self.users = {}

        # Ensure Default Admin (in memory only here): on a fresh host without
        # users.json, saving/pushing now would overwrite the cloud sheet with
        # only the admin account before the real users are pulled.
        if "admin" not in self.users:
            self.users["admin"] = self._default_admin_record()

    def _start_cloud_sync(self):
        """دمج مستخدمي السحابة على خيط خلفي بحيث لا تُحجب الواجهة أبداً."""
        if self._cloud_sync_started:
            return
        self._cloud_sync_started = True
        t = threading.Thread(target=self._sync_from_cloud, daemon=True, name="auth-cloud-sync")
        t.start()

    def _build_cloud_merged(self, cloud):
        """Build users dict from the cloud sheet (source of truth) while
        preserving local-only avatars. Returns (merged_users, admin_missing)."""
        local_avatars = {}
        local_plain_pws = {}
        for uname, udata in self.users.items():
            if isinstance(udata, dict):
                key_l = str(uname).strip().lower()
                if udata.get("avatar"):
                    local_avatars[key_l] = udata["avatar"]
                if udata.get("plain_password"):
                    local_plain_pws[key_l] = udata["plain_password"]
        merged = {}
        for uname, cdata in cloud.items():
            if not isinstance(cdata, dict):
                continue
            key = str(uname).strip().lower()
            if not key:
                continue
            rec = {k: v for k, v in cdata.items() if k != "avatar"}
            rec["username"] = rec.get("username") or key
            cloud_avatar = str(cdata.get("avatar") or "")
            if cloud_avatar:
                rec["avatar"] = cloud_avatar
            elif key in local_avatars:
                rec["avatar"] = local_avatars[key]
            if not rec.get("plain_password") and key in local_plain_pws:
                rec["plain_password"] = local_plain_pws[key]
            merged[key] = rec
        admin_missing = "admin" not in merged
        if admin_missing:
            adm = self.users.get("admin")
            merged["admin"] = dict(adm) if isinstance(adm, dict) else self._default_admin_record()
        return merged, admin_missing

    def _sync_from_cloud(self):
        """جلب المستخدمين من ورقة السحابة واعتمادها كمصدر رسمي للحقيقة.
        أي مستخدم محذوف من السحابة يُحذف محلياً ولا يُعاد إضافته أبداً."""
        try:
            from src.logic.users_cloud import USERS_LOCK, pull_users, push_users
            with USERS_LOCK:
                try:
                    cloud = pull_users()
                except Exception as e:
                    print(f"[AUTH] cloud pull failed: {e}")
                    cloud = None
                if isinstance(cloud, dict):
                    if cloud:
                        # Cloud is authoritative: replace the local list so
                        # deleted users cannot be resurrected from stale files.
                        merged, admin_missing = self._build_cloud_merged(cloud)
                        self.users = merged
                        self._cloud_loaded = True
                        self._write_local_users()
                        if admin_missing:
                            try:
                                push_users(self.users)
                            except Exception as e:
                                print(f"[AUTH] cloud mirror failed: {e}")
                    else:
                        # Sheet exists but is empty (brand-new install): seed
                        # it once from local users (including default admin).
                        try:
                            push_users(self.users)
                            self._cloud_loaded = True
                            self._write_local_users()
                        except Exception as e:
                            print(f"[AUTH] cloud seed failed: {e}")
        except Exception as e:
            print(f"[AUTH] cloud sync failed: {e}")
        finally:
            self._cloud_sync_done.set()

    def _write_local_users(self):
        """Atomically persist self.users to the local users.json cache."""
        tmp_path = self.users_file + ".tmp"
        try:
            with open(tmp_path, 'w', encoding='utf-8') as f:
                json.dump({"users": self.users}, f, ensure_ascii=False, indent=4)
            os.replace(tmp_path, self.users_file)
            return True
        except Exception as e:
            print(f"Error saving users: {e}")
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass
            return False

    def _reload_latest_cloud_locked(self, pull_users):
        """Make cloud the source of truth before applying any mutation so a
        stale session can never re-push a deleted user back to the sheet.
        Caller must hold USERS_LOCK. Returns True when cloud was reachable."""
        try:
            cloud = pull_users()
        except Exception as e:
            print(f"[AUTH] cloud pull failed: {e}")
            return False
        if not isinstance(cloud, dict):
            return False
        if cloud:
            merged, _admin_missing = self._build_cloud_merged(cloud)
            self.users = merged
            self._cloud_loaded = True
            self._write_local_users()
        return True

    def _run_mutation(self, apply_fn):
        """Pull latest cloud users, apply change, write local + cloud, and roll
        back both if the cloud write fails. Returns (ok, result)."""
        try:
            from src.logic.users_cloud import USERS_LOCK, pull_users, push_users
        except Exception as e:
            print(f"[AUTH] cloud module unavailable: {e}")
            snapshot = copy.deepcopy(self.users)
            try:
                ok, result = apply_fn(self.users)
            except Exception as ex:
                self.users = snapshot
                return False, f"خطأ: {ex}"
            if not ok:
                return False, result
            if not self._write_local_users():
                self.users = snapshot
                return False, "تعذر حفظ البيانات محلياً"
            return True, result

        with USERS_LOCK:
            self._reload_latest_cloud_locked(pull_users)
            snapshot = copy.deepcopy(self.users)
            try:
                ok, result = apply_fn(self.users)
            except Exception as ex:
                self.users = snapshot
                return False, f"خطأ: {ex}"
            if not ok:
                return False, result
            if not self._write_local_users():
                self.users = snapshot
                return False, "تعذر حفظ البيانات محلياً"
            try:
                push_users(self.users)
            except Exception as e:
                print(f"[AUTH] cloud mirror failed: {e}")
                self.users = snapshot
                self._write_local_users()
                return False, "تعذر حفظ التعديل في السحابة. تحقق من الاتصال وحاول مرة أخرى"
            return True, result

    def save_users(self):
        try:
            from src.logic.users_cloud import USERS_LOCK, push_users
            with USERS_LOCK:
                if not self._write_local_users():
                    return False
                try:
                    push_users(self.users)
                except Exception as e:
                    print(f"[AUTH] cloud mirror failed: {e}")
                    return False
            return True
        except Exception as e:
            print(f"[AUTH] save failed: {e}")
            return False

    def hash_password(self, password):
        return hashlib.sha256(str(password).encode()).hexdigest()

    @staticmethod
    def _strip_invisible(text):
        if text is None:
            return ""
        return re.sub(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]", "", str(text))

    @staticmethod
    def _normalize_digits(text):
        trans = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
        return str(text).translate(trans)

    def refresh_from_cloud(self):
        """Synchronously pull the latest users from Google Sheets AppUsers (with local fallback)."""
        try:
            from src.logic.users_cloud import USERS_LOCK, pull_users
            with USERS_LOCK:
                cloud = pull_users()
                if isinstance(cloud, dict) and cloud:
                    merged, _ = self._build_cloud_merged(cloud)
                    self.users = merged
                    self._cloud_loaded = True
                    self._cloud_sync_done.set()
                    self._write_local_users()
                    return True
        except Exception as e:
            print(f"[AUTH] synchronous cloud refresh failed: {e}")
        self.load_users()
        return bool(self._local_loaded or self._cloud_loaded)

    def authenticate(self, username, password):
        username = self._strip_invisible(username).lower().strip()
        if not username:
            return None
        # On a fresh host (no local users.json) or for a user not yet in the
        # local cache, wait briefly for the initial cloud sync to finish so
        # cloud users (and the real admin password) are available.
        if not self._cloud_sync_done.is_set() and (not self._local_loaded or username not in self.users):
            self._cloud_sync_done.wait(timeout=10.0)
        # Never allow logging in with the synthesized default admin when there
        # is no local database and the cloud could not be loaded.
        if not self._local_loaded and not self._cloud_loaded:
            return None
        if username in self.users:
            stored_hash = str(self.users[username].get("password", "") or "").strip()
            raw_pw = str(password or "")
            candidates = [raw_pw]
            clean_pw = self._strip_invisible(raw_pw).strip()
            if clean_pw not in candidates:
                candidates.append(clean_pw)
            ascii_pw = self._normalize_digits(clean_pw)
            if ascii_pw not in candidates:
                candidates.append(ascii_pw)
            for cand in candidates:
                if cand and stored_hash == self.hash_password(cand):
                    return self.users[username]
        return None

    def add_user(self, username, password, role="viewer", f_ar="", fa_ar="", f_en="", fa_en=""):
        username = username.lower().strip()
        def _apply(users):
            if not username:
                return False, "اسم المستخدم فارغ"
            if username in users:
                return False, "User already exists"
            users[username] = {
                "password": self.hash_password(password),
                "plain_password": str(password),
                "role": role,
                "first_name_ar": f_ar, "father_name_ar": fa_ar,
                "first_name_en": f_en, "father_name_en": fa_en,
                "permissions": ["all"] if role == "admin" else []
            }
            return True, "User added successfully"
        return self._run_mutation(_apply)

    def update_password(self, username, new_password):
        def _apply(users):
            target = None
            for u in users:
                if u.lower() == str(username).strip().lower():
                    target = u
                    break
            if not target:
                return False, False
            users[target]["password"] = self.hash_password(new_password)
            users[target]["plain_password"] = str(new_password)
            return True, True
        ok, _ = self._run_mutation(_apply)
        if ok:
            try:
                _invalidate_mobile_users_cache()
            except Exception:
                pass
        return ok

    def delete_user(self, username):
        try:
            current_user = st.session_state.get("user")
            if current_user is not None and (not isinstance(current_user, dict) or current_user.get("role") != "admin"):
                return False, "هذه العملية متاحة لصلاحيات المدير (admin) فقط"
        except Exception:
            pass

        if not username:
            return False, "اسم المستخدم فارغ"
        
        target = str(username).strip().lower()
        if target == "admin":
            return False, "لا يمكن حذف المدير الرئيسي"

        def _apply(users):
            user_to_del = None
            for u in users:
                if u.lower() == target:
                    user_to_del = u
                    break
            if not user_to_del:
                return False, "المستخدم غير موجود في النظام"
            del users[user_to_del]
            return True, "تم الحذف"

        ok, result = self._run_mutation(_apply)
        if not ok:
            return False, result
        try:
            _invalidate_mobile_users_cache()
        except Exception:
            pass
        return True, result

    def update_role(self, username, new_role):
        def _apply(users):
            target = None
            for u in users:
                if u.lower() == str(username).strip().lower():
                    target = u
                    break
            if not target:
                return False, False
            users[target]["role"] = new_role
            if new_role == "admin":
                users[target]["permissions"] = ["all"]
            else:
                existing = [p for p in (users[target].get("permissions") or []) if p != "all"]
                if "read" not in existing:
                    existing.insert(0, "read")
                users[target]["permissions"] = existing
            return True, True
        ok, _ = self._run_mutation(_apply)
        return ok

    def update_profile(self, username, f_ar=None, fa_ar=None, f_en=None, fa_en=None):
        def _apply(users):
            target = str(username).strip().lower()
            match = None
            for u in users:
                if u.lower() == target:
                    match = u
                    break
            if not match:
                return False, False
            if f_ar is not None: users[match]["first_name_ar"] = f_ar
            if fa_ar is not None: users[match]["father_name_ar"] = fa_ar
            if f_en is not None: users[match]["first_name_en"] = f_en
            if fa_en is not None: users[match]["father_name_en"] = fa_en
            return True, True
        ok, _ = self._run_mutation(_apply)
        return ok

    def update_permissions(self, username, perms_list):
        def _apply(users):
            target = str(username).strip().lower()
            match = None
            for u in users:
                if u.lower() == target:
                    match = u
                    break
            if not match:
                return False, False
            users[match]["permissions"] = perms_list
            return True, True
        ok, _ = self._run_mutation(_apply)
        return ok

    def update_avatar(self, username, avatar_b64):
        """Save a base64-encoded profile photo locally and mirror it to the
        cloud so it survives restarts (oversized photos are compressed by
        users_cloud.push_users before syncing)."""
        target = str(username).strip().lower()
        try:
            from src.logic.users_cloud import USERS_LOCK, pull_users, push_users
        except Exception as e:
            print(f"[AUTH] cloud module unavailable: {e}")
            match = next((u for u in self.users if u.lower() == target), None)
            if not match:
                return False
            self.users[match]["avatar"] = avatar_b64
            return self._write_local_users()

        with USERS_LOCK:
            # Refresh other users' latest data, but never let a cloud failure
            # prevent the local avatar from being saved.
            try:
                self._reload_latest_cloud_locked(pull_users)
            except Exception as e:
                print(f"[AUTH] cloud pull failed: {e}")
            match = next((u for u in self.users if u.lower() == target), None)
            if not match:
                return False
            self.users[match]["avatar"] = avatar_b64
            if not self._write_local_users():
                return False
            try:
                push_users(self.users)
            except Exception as e:
                # Keep the local avatar; the UI can still display it now and
                # a later user update will retry the cloud sync.
                print(f"[AUTH] avatar cloud mirror failed: {e}")
            return True

    def get_avatar(self, username):
        """Get the base64-encoded profile photo for the user, or None."""
        target = str(username).lower().strip()
        return self.users.get(target, {}).get("avatar", None)

def is_current_user_admin() -> bool:
    """Return True only when the logged-in user has the 'admin' role."""
    user = st.session_state.get("user")
    return isinstance(user, dict) and user.get("role") == "admin"


VIEWER_PERMISSION_DEFS = [
    # WhatsApp & Pages
    {"key": "whatsapp_marketing", "group_ar": "الصفحات والواتساب", "group_en": "Pages & WhatsApp",
     "label_ar": "📱 واتساب ماركتنج (2026)", "label_en": "📱 WhatsApp Marketing (2026)"},
    {"key": "whatsapp_employers", "group_ar": "الصفحات والواتساب", "group_en": "Pages & WhatsApp",
     "label_ar": "🏢 واتساب للعملاء", "label_en": "🏢 WhatsApp for Employers"},
    {"key": "bengali_supply", "group_ar": "الصفحات والواتساب", "group_en": "Pages & WhatsApp",
     "label_ar": "🇧🇩 توريد بنغلاديش", "label_en": "🇧🇩 Bengali Supply"},
    {"key": "cv_privacy", "group_ar": "الصفحات والواتساب", "group_en": "Pages & WhatsApp",
     "label_ar": "🔒 منظف السيرة الذاتية", "label_en": "🔒 CV Privacy Cleaner"},
    {"key": "duplicate_remover", "group_ar": "الصفحات والواتساب", "group_en": "Pages & WhatsApp",
     "label_ar": "🗑️ حذف المكرر", "label_en": "🗑️ Duplicate Remover"},
    {"key": "permissions", "group_ar": "الصفحات والواتساب", "group_en": "Pages & WhatsApp",
     "label_ar": "⚙️ إدارة الصلاحيات", "label_en": "⚙️ Permissions Page"},
    {"key": "login_history", "group_ar": "الصفحات والواتساب", "group_en": "Pages & WhatsApp",
     "label_ar": "🕓 سجل الدخول", "label_en": "🕓 Login History"},
    {"key": "employee_reports", "group_ar": "الصفحات والواتساب", "group_en": "Pages & WhatsApp",
     "label_ar": "📊 تقارير الموظفين", "label_en": "📊 Employee Reports"},
    {"key": "refresh_data", "group_ar": "الصفحات والواتساب", "group_en": "Pages & WhatsApp",
     "label_ar": "🔄 زر تحديث البيانات من Google Sheets", "label_en": "🔄 Refresh Data Button"},
    # Header & Notifications
    {"key": "online_users", "group_ar": "الإشعارات والواجهة", "group_en": "Header & Notifications",
     "label_ar": "🟢 عرض المتصلين الآن", "label_en": "🟢 Show Online Users"},
    {"key": "viewer_notif_details", "group_ar": "الإشعارات والواجهة", "group_en": "Header & Notifications",
     "label_ar": "🔔 عرض تفاصيل العملاء في الإشعارات", "label_en": "🔔 Show Customer Details in Notifications"},
    {"key": "viewer_notif_company_phone", "group_ar": "الإشعارات والواجهة", "group_en": "Header & Notifications",
     "label_ar": "🏢 إظهار اسم الشركة/المؤسسة وأرقام العملاء في الإشعارات", "label_en": "🏢 Show Company/Institution & Customer Phones in Notifications"},
    # Actions & Admin Controls
    {"key": "can_delete", "group_ar": "الإجراءات والحذف", "group_en": "Actions & Admin Controls",
     "label_ar": "🗑️ الحذف العام (العمال، الطلبات، الملاحظات، القوالب، الأسئلة)", "label_en": "🗑️ Global Delete (Workers, Requests, Notes, Templates, Q&A)"},
    {"key": "order_export", "group_ar": "الإجراءات والحذف", "group_en": "Actions & Admin Controls",
     "label_ar": "📤 تصدير الطلبات (معالجة الطلبات)", "label_en": "📤 Export Requests (Order Processing)"},
    {"key": "order_search", "group_ar": "الإجراءات والحذف", "group_en": "Actions & Admin Controls",
     "label_ar": "🔍 البحث في الطلبات (معالجة الطلبات)", "label_en": "🔍 Search Requests (Order Processing)"},
    {"key": "order_hide_request", "group_ar": "الإجراءات والحذف", "group_en": "Actions & Admin Controls",
     "label_ar": "🚫 إخفاء الطلبات (معالجة الطلبات)", "label_en": "🚫 Hide Requests in Order Processing"},
    {"key": "bengali_edit_delete", "group_ar": "الإجراءات والحذف", "group_en": "Actions & Admin Controls",
     "label_ar": "✏️ تعديل وحذف سجلات توريد بنغلاديش", "label_en": "✏️ Edit & Delete Bengali Supply Records"},
]


def user_has_permission(perm_key: str, user=None) -> bool:
    """Return True if user is admin, has 'all', or has the specific permission key."""
    if user is None:
        user = st.session_state.get("user")
    if not isinstance(user, dict):
        return False
    if user.get("role") == "admin":
        return True
    perms = user.get("permissions") or []
    return ("all" in perms) or (perm_key in perms)


DEVICE_REMEMBER_COOKIE = "_recruitment_remember_token"
DEVICE_REMEMBER_SECRET = b"alwazzan_luxury_recruitment_salt_2026_auth"
DEVICE_USER_COOKIE = "_rec_saved_user"
DEVICE_PERSIST_COOKIE = "_rec_saved_persist"

def _decode_saved_password(raw_p: str) -> str:
    """Decode the base64 password saved by the browser remember-me engine."""
    if not raw_p:
        return ""
    try:
        decoded = urllib.parse.unquote(str(raw_p)).strip()
        if not decoded:
            return ""
        decoded += "=" * (-len(decoded) % 4)
        return base64.b64decode(decoded).decode("utf-8")
    except Exception:
        return ""

def _emit_remember_update(payload: Dict[str, Any]) -> None:
    """Persist or clear the remembered login (username + password) in the browser.

    Executed on the dashboard right after a successful login so it works whether
    the user submitted the form with the mouse or with the Enter key.
    """
    try:
        persist = bool(payload.get("persist"))
        username = str(payload.get("u", "") or "").strip()
        password = str(payload.get("p", "") or "")
        u_enc = urllib.parse.quote(username, safe="")
        p_b64 = base64.b64encode(password.encode("utf-8")).decode("ascii") if password else ""
        p_cookie = urllib.parse.quote(p_b64, safe="")
        data = json.dumps({"persist": persist, "u": u_enc, "p": p_b64, "pc": p_cookie})
        script = f"""
<script>
(function() {{
    var d = {data};
    var secure = (window.location && window.location.protocol === "https:") ? "; Secure" : "";
    var maxAge = "; path=/; max-age=31536000; SameSite=Lax" + secure;
    function delCookie(name) {{
        document.cookie = name + "=; path=/; max-age=0; SameSite=Lax" + secure;
    }}
    try {{
        if (d.persist && d.u) {{
            window.localStorage.setItem("_rec_saved_user", d.u);
            window.localStorage.setItem("_rec_saved_persist", "1");
            if (d.p) {{ window.localStorage.setItem("_rec_saved_pass_enc", d.p); }}
            else {{ window.localStorage.removeItem("_rec_saved_pass_enc"); }}
            document.cookie = "_rec_saved_user=" + d.u + maxAge;
            document.cookie = "_rec_saved_persist=1" + maxAge;
            if (d.pc) {{ document.cookie = "_rec_saved_pass_enc=" + d.pc + maxAge; }}
            else {{ delCookie("_rec_saved_pass_enc"); }}
        }} else {{
            window.localStorage.removeItem("_rec_saved_user");
            window.localStorage.removeItem("_rec_saved_persist");
            window.localStorage.removeItem("_rec_saved_pass_enc");
            delCookie("_rec_saved_user");
            delCookie("_rec_saved_persist");
            delCookie("_rec_saved_pass_enc");
        }}
    }} catch(e) {{}}
}})();
</script>
"""
        st.html(script, unsafe_allow_javascript=True)
    except Exception as e:
        print(f"[REMEMBER] failed to emit remember update: {e}")

def get_device_saved_credentials() -> Dict[str, Any]:
    """Read saved login convenience data from client browser cookies or query params bootstrap.

    Works reliably on both localhost and Streamlit Cloud (where Cloudflare strips custom cookies).
    All data is stored client-side (this browser only) to survive restarts.
    There is no silent auto-login: the login form is always shown explicitly.
    """
    # 1. Try query parameters bootstrap (most reliable across Streamlit Cloud / proxies)
    try:
        qp = st.query_params
        if qp.get("_p") in ["1", "true", "True"]:
            u_param = qp.get("_u", "")
            if u_param:
                u_clean = urllib.parse.unquote(u_param)
                # Merge the password from cookies when this browser has them
                # (localhost / normal deployments); otherwise the client-side
                # engine fills the password from localStorage.
                p_cookie = ""
                try:
                    cookies = st.context.cookies
                    ck_user = urllib.parse.unquote(cookies.get(DEVICE_USER_COOKIE, "") or "")
                    if ck_user == u_clean:
                        p_cookie = _decode_saved_password(cookies.get("_rec_saved_pass_enc", ""))
                except Exception:
                    p_cookie = ""
                try:
                    del qp["_p"]
                    if "_u" in qp:
                        del qp["_u"]
                except Exception:
                    pass
                st.session_state["_rec_bootstrapped_once"] = True
                return {"u": u_clean, "p": p_cookie, "persist": True}
    except Exception:
        pass

    # 2. Try client browser cookies (reliable on localhost)
    if hasattr(st, "context") and hasattr(st.context, "cookies"):
        try:
            cookies = st.context.cookies
            is_p = cookies.get(DEVICE_PERSIST_COOKIE)
            if is_p in ["1", "true", "True"]:
                raw_u = cookies.get(DEVICE_USER_COOKIE, "")
                raw_p = cookies.get("_rec_saved_pass_enc", "")
                u = urllib.parse.unquote(raw_u) if raw_u else ""
                p = _decode_saved_password(raw_p)
                if u:
                    return {"u": u, "p": p, "persist": True}
        except Exception:
            pass
    return {"u": "", "p": "", "persist": False}

@st.cache_data(ttl=3600, show_spinner=False)
def get_base64_image(image_path):
    """Cache base64 encoded images to improve performance."""
    if not os.path.exists(image_path):
        return None
    with open(image_path, "rb") as img_file:
        return base64.b64encode(img_file.read()).decode()

@st.cache_data(ttl=600, show_spinner=False)
def get_css(lang='ar'):
    """Generate optimized CSS based on language direction."""
    direction = 'rtl' if lang == 'ar' else 'ltr'
    toggle_side = 'right' if lang == 'ar' else 'left'
    toggle_opposite = 'left' if lang == 'ar' else 'right'
    sidebar_border_side = 'left' if lang == 'ar' else 'right'
    sidebar_border_none = 'right' if lang == 'ar' else 'left'
    checkbox_text_align = 'right' if lang == 'ar' else 'left'
    bell_col_idx = 4 if lang == 'ar' else 1
    
    return f"""
    <style>
        /* Modern 2026 Luxury Executive Design System */
        @import url('https://fonts.googleapis.com/css2?family=Tajawal:wght@300;400;500;700&family=Inter:wght@300;400;500;600;700&family=Cinzel:wght@500;700&family=Alex+Brush&family=Cairo:wght@400;600;700&family=My+Soul&display=swap');
        /* Do NOT re-add a Google Fonts @import for 'Material Symbols Rounded':
           Streamlit 1.54 already bundles this font locally (same-origin,
           font-display: block). The remote face is much larger and overrides
           the local one, so on slow/mobile connections the raw ligature text
           ("keyboard_double_arrow_right", "visibility", ...) becomes visible
           before the icon font finishes loading. */
        
        :root {{
            --luxury-gold: #D4AF37;
            --deep-gold: #B8860B;
            --glass-bg: rgba(26, 26, 26, 0.7);
            --solid-dark: #0A0A0A;
            --accent-green: #00FF41;
            --text-main: #F4F4F4;
            --border-glow: rgba(212, 175, 55, 0.3);
        }}



        /* 1) Global Aesthetics & Scrollbar */
        *, *::before, *::after {{
            box-sizing: border-box !important;
        }}

        /* Keep Streamlit Skip-to-content link visually hidden even if Emotion CSSOM lags */
        a[data-testid="stSkipToContent"] {{
            position: absolute !important;
            width: 1px !important;
            height: 1px !important;
            padding: 0 !important;
            margin: -1px !important;
            overflow: hidden !important;
            clip: rect(0, 0, 0, 0) !important;
            clip-path: inset(50%) !important;
            white-space: nowrap !important;
            border: 0 !important;
            opacity: 0 !important;
            pointer-events: none !important;
        }}

        /* Guarantee Material Symbols Rounded ligatures (eye icon, sidebar toggle, chevrons) */
        [data-testid="stIconMaterial"] {{
            font-family: 'Material Symbols Rounded' !important;
            font-weight: normal !important;
            font-style: normal !important;
            line-height: 1 !important;
            letter-spacing: normal !important;
            text-transform: none !important;
            display: inline-block !important;
            white-space: nowrap !important;
            word-wrap: normal !important;
            direction: ltr !important;
            -webkit-font-feature-settings: 'liga' !important;
            font-feature-settings: 'liga' !important;
            -webkit-font-smoothing: antialiased !important;
        }}

        html, body, .stApp {{
            direction: {direction} !important;
        }}
        
        .stApp {{
            background: radial-gradient(circle at top right, #001F3F, #000000) !important;
            color: var(--text-main);
            font-family: 'Inter', 'Cairo', 'Tajawal', sans-serif;
        }}
        
        .main, [data-testid="stSidebarUserContent"], [data-testid="stSidebar"] {{
            direction: {direction} !important;
        }}

        /* Fix Checkbox Spacing & Guarantee Visible Checkbox Box (Streamlit 1.54 BaseWeb + 1.69 React Aria fallback) */
        div[data-testid="stCheckbox"] label {{
            display: inline-flex !important;
            flex-direction: row !important;
            align-items: center !important;
            gap: 12px !important;
            width: auto !important;
            max-width: 100% !important;
            justify-content: flex-start !important;
            cursor: pointer !important;
            position: relative !important;
        }}

        div[data-testid="stCheckbox"] label[data-baseweb="checkbox"] > span:first-of-type {{
            order: 1 !important;
            flex: 0 0 22px !important;
            width: 22px !important;
            height: 22px !important;
            min-width: 22px !important;
            min-height: 22px !important;
            border-radius: 6px !important;
            border-width: 2px !important;
            margin: 0 !important;
        }}

        div[data-testid="stCheckbox"] label[data-baseweb="checkbox"] > div {{
            order: 2 !important;
            flex: 0 1 auto !important;
            width: auto !important;
            min-width: 0 !important;
            height: auto !important;
            min-height: 0 !important;
            border: none !important;
            background: transparent !important;
            box-shadow: none !important;
            padding: 0 !important;
            margin: 0 !important;
        }}

        div[data-testid="stCheckbox"] label div[data-testid="stWidgetLabel"],
        div[data-testid="stCheckbox"] label div[data-testid="stMarkdownContainer"] {{
            order: 2 !important;
            width: auto !important;
            min-width: 0 !important;
            text-align: {checkbox_text_align} !important;
        }}

        div[data-testid="stCheckbox"] label div[data-testid="stMarkdownContainer"] p {{
            margin: 0 !important;
            font-family: 'Cairo', sans-serif !important;
            font-size: 0.95rem !important;
            white-space: normal !important;
            word-break: normal !important;
        }}

        /* Login "هل تريد حفظ الدخول" checkbox container & crisp outline (leaves BaseWeb checkmark SVG intact) */
        [class*="st-key-persist_main_"] div[data-testid="stCheckbox"] {{
            display: flex !important;
            align-items: center !important;
            justify-content: flex-start !important;
            width: 100% !important;
            min-height: 36px !important;
            padding: 4px 2px !important;
        }}
        [class*="st-key-persist_main_"] div[data-testid="stCheckbox"] label[data-baseweb="checkbox"] > span:first-of-type {{
            box-shadow: 0 0 0 1.5px rgba(255, 255, 255, 0.78), 0 0 10px rgba(255, 255, 255, 0.25) !important;
        }}

        /* React Aria fallback ONLY (strictly excludes BaseWeb checkbox so label text wrapper is never touched) */
        [class*="st-key-persist_main_"] div[data-testid="stCheckbox"] label:not([data-baseweb="checkbox"]) > div:first-of-type:not([data-testid="stWidgetLabel"]) {{
            order: 1 !important;
            flex: 0 0 22px !important;
            width: 22px !important;
            height: 22px !important;
            min-width: 22px !important;
            min-height: 22px !important;
            border-radius: 6px !important;
            border: 2px solid rgba(255, 255, 255, 0.85) !important;
            background-color: rgba(16, 28, 48, 0.94) !important;
            display: inline-flex !important;
            align-items: center !important;
            justify-content: center !important;
            box-shadow: 0 0 10px rgba(255, 255, 255, 0.25) !important;
            margin: 0 !important;
            transition: all 0.2s ease !important;
        }}
        [class*="st-key-persist_main_"] div[data-testid="stCheckbox"] label:not([data-baseweb="checkbox"])[data-selected="true"] > div:first-of-type:not([data-testid="stWidgetLabel"]),
        [class*="st-key-persist_main_"] div[data-testid="stCheckbox"][data-selected="true"] label:not([data-baseweb="checkbox"]) > div:first-of-type:not([data-testid="stWidgetLabel"]) {{
            background-color: #D4AF37 !important;
            border-color: #F2D57E !important;
            box-shadow: 0 0 14px rgba(212, 175, 55, 0.75) !important;
        }}
        [class*="st-key-persist_main_"] div[data-testid="stCheckbox"] label:not([data-baseweb="checkbox"]) > div:first-of-type:not([data-testid="stWidgetLabel"]) svg {{
            width: 14px !important;
            height: 14px !important;
            fill: none !important;
            stroke: #000000 !important;
            stroke-width: 3px !important;
            stroke-linecap: round !important;
            stroke-linejoin: round !important;
        }}

        /* Custom Premium Scrollbar */
        ::-webkit-scrollbar {{ width: 8px; height: 8px; }}
        ::-webkit-scrollbar-track {{ background: #000; }}
        ::-webkit-scrollbar-thumb {{ 
            background: linear-gradient(180deg, #111, #D4AF37); 
            border-radius: 10px; 
        }}

        /* 2) Layout & Spacing - CRITICAL FIX FOR TOP SPACE */
        .main .block-container {{
            padding-top: 0rem !important;
            padding-bottom: 2rem !important;
            max-width: 1200px !important;
        }}

        header[data-testid="stHeader"] {{
            background: transparent !important;
            height: 0 !important;
        }}

        /* 3) Luxury Typography & Large Title */
        .luxury-main-title {{
            font-family: 'Fv Free soul', 'My Soul', 'Cairo', sans-serif !important;
            font-size: 20px !important; /* Specific size requested by user */
            font-weight: 700 !important;
            text-align: center !important;
            background: linear-gradient(to bottom, #FFFFFF 20%, #D4AF37 100%) !important;
            -webkit-background-clip: text !important;
            -webkit-text-fill-color: transparent !important;
            text-shadow: 0 4px 15px rgba(212, 175, 55, 0.4) !important;
            margin: -10px 0 5px 0 !important; /* Raised even higher */
            padding: 0 !important; 
            letter-spacing: 1px !important;
        }}

        .flag-icon {{
            font-size: 20px;
            vertical-align: middle;
            margin: 0 5px;
        }}

        /* 4) Premium Form & Vertical Alignment */
        div[data-testid="stForm"] {{
            background: rgba(10, 10, 10, 0.5) !important;
            backdrop-filter: blur(15px) !important;
            border: 1px solid rgba(212, 175, 55, 0.2) !important;
            border-radius: 20px !important;
            padding: 1.5rem !important;
            box-shadow: 0 20px 40px rgba(0, 0, 0, 0.8) !important;
            overflow: visible !important;
        }}

        /* Profile Image Alignment Wrapper */
        .profile-row-container {{
            display: flex;
            align-items: center;
            justify-content: flex-start;
            gap: 15px;
            width: 100%;
            margin-bottom: 10px;
        }}

        .profile-img-circular {{
            width: 70px;
            height: 70px;
            border-radius: 50%;
            border: 2px solid var(--luxury-gold);
            box-shadow: 0 0 15px rgba(212, 175, 55, 0.3);
            object-fit: cover;
        }}

        /* Generic Inputs Styling */
        .stTextInput input, .stTextArea textarea {{
            background-color: rgba(40, 40, 40, 0.6) !important;
            border: 1px solid rgba(255, 255, 255, 0.1) !important;
            border-radius: 12px !important;
            color: #FFFFFF !important;
            padding: 8px 12px !important; /* Reduced padding for smaller fields */
            transition: all 0.3s cubic-bezier(0.4, 0, 0.2, 1) !important;
            box-shadow: inset 0 2px 4px 0 rgba(0, 0, 0, 0.06) !important;
        }}

        div[data-baseweb="select"] {{
            background-color: rgba(40, 40, 40, 0.6) !important;
            border: 1px solid rgba(255, 255, 255, 0.1) !important;
            border-radius: 12px !important;
            color: #FFFFFF !important;
            padding: 0 !important;
            transition: all 0.3s cubic-bezier(0.4, 0, 0.2, 1) !important;
            box-shadow: inset 0 2px 4px 0 rgba(0, 0, 0, 0.06) !important;
        }}

        /* Ensure BaseWeb Selectbox Dropdowns never clip options */
        div[data-baseweb="popover"],
        div[data-baseweb="popover"] > div {{
            max-height: 70vh !important;
            overflow: visible !important;
            z-index: 999999 !important;
        }}
        ul[data-testid="stSelectboxVirtualDropdown"],
        div[data-baseweb="popover"] ul[role="listbox"] {{
            height: auto !important;
            max-height: 360px !important;
            overflow-y: auto !important;
            overflow-x: hidden !important;
        }}
        div[data-baseweb="popover"] li[role="option"] {{
            min-height: 38px !important;
            color: #FFFFFF !important;
            display: flex !important;
            align-items: center !important;
        }}

        .stTextInput input:focus, div[data-baseweb="select"]:focus-within {{
            border-color: var(--luxury-gold) !important;
            box-shadow: 0 0 0 3px rgba(212, 175, 55, 0.2) !important;
            background-color: rgba(50, 50, 50, 0.8) !important;
        }}

        /* Glowing Neon Green Toggle Switch (st.toggle) + Exclusive 2026 Permission Cards */
        div[data-testid="stCheckbox"] label[data-baseweb="checkbox"]:not(:has(> span)) > div:first-of-type,
        div[data-testid="stToggle"] label[data-baseweb="checkbox"] > div:first-of-type {{
            flex-shrink: 0 !important;
            min-width: 44px !important;
            width: 44px !important;
            height: 24px !important;
            border-radius: 999px !important;
            padding: 2px !important;
            background-color: rgba(255, 255, 255, 0.14) !important;
            border: 1px solid rgba(255, 255, 255, 0.28) !important;
            transition: all 0.25s ease !important;
        }}
        div[data-testid="stCheckbox"] label[data-baseweb="checkbox"]:not(:has(> span)):has(input:checked) > div:first-of-type,
        div[data-testid="stToggle"] label[data-baseweb="checkbox"]:has(input:checked) > div:first-of-type {{
            background-color: #22c55e !important;
            border: 1px solid #4ade80 !important;
            box-shadow: 0 0 12px #22c55e, 0 0 24px rgba(34, 197, 94, 0.85) !important;
        }}
        div[data-testid="stCheckbox"] label[data-baseweb="checkbox"]:not(:has(> span)):has(input:checked) > div:first-of-type > div,
        div[data-testid="stToggle"] label[data-baseweb="checkbox"]:has(input:checked) > div:first-of-type > div {{
            background-color: #bbf7d0 !important;
            box-shadow: 0 0 8px #4ade80 !important;
        }}
        [class*="st-key-perm_toggle_"] {{
            background: rgba(255, 255, 255, 0.04) !important;
            border: 1px solid rgba(255, 255, 255, 0.10) !important;
            border-radius: 14px !important;
            padding: 10px 14px !important;
            margin-bottom: 8px !important;
            transition: all 0.25s ease !important;
        }}
        [class*="st-key-perm_toggle_"]:has(input:checked) {{
            background: linear-gradient(135deg, rgba(34, 197, 94, 0.18), rgba(16, 185, 129, 0.08)) !important;
            border: 1px solid #22c55e !important;
            box-shadow: 0 0 14px rgba(34, 197, 94, 0.35), inset 0 0 12px rgba(34, 197, 94, 0.12) !important;
        }}
        [class*="st-key-perm_toggle_"] label p {{
            font-weight: 600 !important;
            font-size: 0.92rem !important;
        }}

        /* Slider Styling */
        div[data-testid="stSlider"] [data-testid="stThumb"] {{
            background-color: var(--luxury-gold) !important;
            border: 2px solid #FFFFFF !important;
        }}
        div[data-testid="stSlider"] [data-testid="stTrack"] > div {{
            background: linear-gradient(90deg, #333, #D4AF37) !important;
        }}

        /* 5) Universal Luxury Button Style */
        .stButton button, div[data-testid="stFormSubmitButton"] button {{
            background: linear-gradient(135deg, #1A1A1A 0%, #262626 100%) !important;
            color: var(--luxury-gold) !important;
            border: 1px solid var(--border-glow) !important;
            border-radius: 12px !important;
            padding: 0.75rem 2rem !important;
            font-weight: 600 !important;
            letter-spacing: 1.5px !important;
            text-transform: uppercase !important;
            transition: all 0.4s cubic-bezier(0.165, 0.84, 0.44, 1) !important;
            box-shadow: 0 4px 15px rgba(0, 0, 0, 0.5) !important;
            width: 100% !important; /* Default to full width for better mobile behavior */
            min-height: 48px !important;
            display: inline-flex !important;
            align-items: center !important;
            justify-content: center !important;
            text-align: center !important;
            white-space: normal !important;
            line-height: 1.3 !important;
        }}

        /* Mobile specific button refinements */
        @media screen and (max-width: 768px) {{
            .stButton button, div[data-testid="stFormSubmitButton"] button {{
                padding: 0.6rem 1.2rem !important;
                font-size: 0.85rem !important;
                letter-spacing: 1px !important;
                min-height: 46px !important;
            }}
        }}

        .stButton button:hover, div[data-testid="stFormSubmitButton"] button:hover {{
            background: var(--luxury-gold) !important;
            color: #000 !important;
            border-color: var(--luxury-gold) !important;
            box-shadow: 0 0 25px rgba(212, 175, 55, 0.5) !important;
            transform: translateY(-3px) scale(1.02) !important;
        }}

        /* Streamlit Dialog / Modal Luxury Styling */
        div[data-testid="stDialog"] div[role="dialog"] {{
            background: rgba(14, 14, 14, 0.96) !important;
            border: 1.5px solid rgba(212, 175, 55, 0.4) !important;
            border-radius: 20px !important;
            box-shadow: 0 20px 60px rgba(0, 0, 0, 0.9), 0 0 35px rgba(212, 175, 55, 0.25) !important;
            backdrop-filter: blur(20px) !important;
            color: #FFFFFF !important;
            max-width: 900px !important;
        }}
        div[data-testid="stDialog"] div[role="dialog"] h2,
        div[data-testid="stDialog"] div[role="dialog"] [data-testid="stDialogHeader"] {{
            color: var(--luxury-gold) !important;
            font-family: 'Cinzel', 'Cairo', serif !important;
            border-bottom: 1px solid rgba(212, 175, 55, 0.2) !important;
            padding-bottom: 10px !important;
        }}
        div[data-testid="stDialog"] button[aria-label="Close"],
        div[data-testid="stDialog"] button[aria-label="close"] {{
            color: var(--luxury-gold) !important;
        }}

        /* Primary Search Variation */
        button[kind="primary"] {{
            background: linear-gradient(135deg, #111, #222) !important;
            border: 1px solid var(--luxury-gold) !important;
        }}

        /* WhatsApp Export Button - Premium WhatsApp Green */
        .whatsapp-export-btn .stButton button,
        .whatsapp-export-btn .stDownloadButton button {{
            background: linear-gradient(135deg, #25D366 0%, #128C7E 100%) !important;
            color: #FFFFFF !important;
            border: 1px solid #25D366 !important;
            box-shadow: 0 4px 15px rgba(37, 211, 102, 0.3) !important;
            text-shadow: 0 1px 2px rgba(0,0,0,0.2) !important;
        }}
        .whatsapp-export-btn .stButton button:hover,
        .whatsapp-export-btn .stDownloadButton button:hover {{
            background: linear-gradient(135deg, #128C7E 0%, #075E54 100%) !important;
            color: #FFFFFF !important;
            border-color: #128C7E !important;
            box-shadow: 0 0 25px rgba(37, 211, 102, 0.6) !important;
            transform: translateY(-2px) !important;
        }}

        /* 6) Table & Data Presentation - WHITE NEON STYLE (For DataFrames) */
        [data-testid="stDataFrame"], [data-testid="stTable"], .neon-white-table {{
            background: rgba(255, 255, 255, 1) !important;
            border: 2px solid #FFFFFF !important;
            border-radius: 12px !important;
            box-shadow: 0 0 30px rgba(255, 255, 255, 0.8), 
                        inset 0 0 15px rgba(255, 255, 255, 0.5) !important;
            margin: 20px 0 !important;
            color: #000000 !important;
        }}
        
        [data-testid="stDataFrame"] *, [data-testid="stTable"] *, .neon-white-table * {{
            color: #000000; /* Removed !important to allow selective overrides */
            font-weight: 500 !important;
        }}

        /* FIX: White Icons for Data Table Toolbars (Fullscreen, Search, Download) */
        [data-testid="stElementToolbar"] button, 
        [data-testid="stDataFrame"] [data-testid="stElementToolbar"] svg,
        [data-testid="stTable"] [data-testid="stElementToolbar"] svg {{
            color: #FFFFFF !important;
            fill: #FFFFFF !important;
            filter: drop-shadow(0 0 5px rgba(255, 255, 255, 0.5)) !important;
        }}
        
        [data-testid="stElementToolbar"] button:hover {{
            background-color: rgba(255, 255, 255, 0.1) !important;
            border-radius: 50% !important;
        }}
        
        /* Center dataframe/table headers (HTML-rendered tables + accessibility tree).
           NOTE: st.dataframe body cells are canvas-drawn and aligned via column
           config `alignment=left`; headers render centered with exact-fit widths. */
        [data-testid="stDataFrame"] th[role="columnheader"],
        [data-testid="stDataFrame"] div[role="columnheader"],
        [data-testid="stDataFrame"] [role="columnheader"],
        [data-testid="stTable"] thead th,
        [data-testid="stTable"] th {{
            text-align: center !important;
        }}
        [data-testid="stDataFrame"] th[role="columnheader"] > div,
        [data-testid="stDataFrame"] div[role="columnheader"] > div,
        [data-testid="stDataFrame"] [role="columnheader"] > div {{
            text-align: center !important;
            justify-content: center !important;
            margin: 0 auto !important;
        }}
        /* Headers on one line when space allows (widths are content-fitted,
           so no truncation); allow wrapping on small screens */
        [data-testid="stDataFrame"] [role="columnheader"],
        [data-testid="stTable"] thead th {{
            white-space: nowrap !important;
            vertical-align: middle !important;
        }}
        @media screen and (max-width: 768px) {{
            [data-testid="stDataFrame"] [role="columnheader"],
            [data-testid="stTable"] thead th {{
                white-space: normal !important;
            }}
        }}
        /* Body cells far-left, headers stay centered */
        [data-testid="stDataFrame"] td[role="gridcell"],
        [data-testid="stDataFrame"] div[role="gridcell"],
        [data-testid="stDataFrame"] [role="gridcell"],
        [data-testid="stTable"] td {{
            text-align: left !important;
        }}
        [data-testid="stDataFrame"] td[role="gridcell"] > div,
        [data-testid="stDataFrame"] div[role="gridcell"] > div,
        [data-testid="stDataFrame"] [role="gridcell"] > div {{
            text-align: left !important;
            justify-content: flex-start !important;
        }}

        /* Status Column Glows - Enhanced for 2026 High-Tech Look */
        .glow-green {{ color: #00FF66 !important; text-shadow: 0 0 10px rgba(0, 255, 102, 0.4) !important; font-weight: 800 !important; }}
        .glow-red {{ color: #FF3333 !important; text-shadow: 0 0 10px rgba(255, 51, 51, 0.4) !important; font-weight: 800 !important; }}
        .glow-orange {{ color: #FF9900 !important; text-shadow: 0 0 10px rgba(255, 153, 0, 0.4) !important; font-weight: 800 !important; }}

        /* 7) Sidebar Professionalism */
        section[data-testid="stSidebar"] {{
            background-color: #080808 !important;
            border-{sidebar_border_side}: 1px solid rgba(212, 175, 55, 0.15) !important;
            border-{sidebar_border_none}: none !important;
        }}
        
        /* Force HIDE sidebar when closed to prevent the "vertical line" artifact */
        section[data-testid="stSidebar"][aria-expanded="false"],
        section[data-testid="stSidebar"][data-collapsed="true"] {{
            display: none !important;
            visibility: hidden !important;
            width: 0 !important;
        }}

        .programmer-credit {{
            color: #FFFFFF !important;
            text-shadow: 0 0 10px rgba(255, 255, 255, 0.8), 
                         0 0 20px rgba(212, 175, 55, 0.4) !important;
            font-family: 'Tajawal', sans-serif;
            font-weight: 700;
            font-size: 1.3rem;
            text-align: center;
            margin-top: 10px;
            line-height: 1.2;
            white-space: nowrap !important;
        }}
        
        /* English version specific font */
        .programmer-credit.en {{
            font-family: 'Cinzel', serif !important;
            font-size: 1.1rem;
            letter-spacing: 1px;
        }}

        /* 8) Expander Luxury - UNIVERSAL WHITE NEON FRAME STYLE */
        .stExpander {{
            background-color: rgba(10, 14, 26, 0.6) !important;
            border: 2px solid rgba(255, 255, 255, 0.5) !important;
            border-radius: 20px !important;
            margin-bottom: 25px !important;
            animation: neonWhitePulse 3s ease-in-out infinite alternate !important;
            box-shadow: 0 0 15px rgba(255, 255, 255, 0.2) !important;
            transition: all 0.4s ease !important;
            overflow: hidden !important;
        }}
        
        .stExpander:hover {{
            border-color: rgba(255, 255, 255, 0.9) !important;
            box-shadow: 0 0 30px rgba(255, 255, 255, 0.6) !important;
            transform: translateY(-2px);
        }}

        /* Target the Header/Summary Area */
        .stExpander > details > summary {{
            background-color: rgba(255, 255, 255, 0.05) !important;
            color: #FFFFFF !important;
            padding: 1.2rem 1.5rem !important;
            border-bottom: 1px solid rgba(255, 255, 255, 0.1) !important;
        }}
        
        .stExpander > details > summary:hover {{
            background-color: rgba(255, 255, 255, 0.1) !important;
        }}

        /* Target the internal icons and labels */
        .stExpander summary span, .stExpander summary svg {{
            color: #FFFFFF !important;
            fill: #FFFFFF !important;
        }}

        /* Ensure internal content is appropriately styled */
        .stExpander > details > div[role="region"] {{
            border: none !important;
            background: transparent !important;
            padding: 20px !important;
        }}

        /* Re-refine filter labels for maximum white neon impact */
        .premium-filter-label {{
            color: #FFFFFF !important;
            font-weight: 800 !important;
            text-shadow: 0 0 15px rgba(255, 255, 255, 0.8) !important;
            margin: 15px 0 10px 0 !important;
            font-size: 1.15rem !important;
            border-right: 5px solid #FFFFFF !important;
            padding-right: 12px !important;
            letter-spacing: 1px;
            display: inline-block;
        }}

        /* Signature Neon (Standardized White-Gold) */
        .programmer-signature-neon, .red-neon-signature {{
            font-family: 'Alex Brush', cursive !important;
            color: #FFFFFF !important;
            text-shadow: 0 0 10px rgba(255, 255, 255, 0.8), 
                         0 0 20px rgba(212, 175, 55, 0.4) !important;
            font-size: 1.4rem !important; /* Smaller signature */
            text-align: center !important;
            display: block !important;
            width: 100% !important;
            margin: 0 auto 10px auto !important;
            letter-spacing: 1px !important;
            white-space: nowrap !important; /* Prevent vertical wrapping on mobile */
        }}

        /* Signature Under Image */
        .signature-under-img {{
            font-family: 'Alex Brush', cursive !important;
            color: #EEE !important; /* Slightly brighter for better visibility */
            font-size: 0.9rem !important;
            margin-top: 5px;
            text-align: center;
            letter-spacing: 1px;
            white-space: nowrap !important;
        }}

        /* Login Screen Special Centering - FIXED HANGING VERSION */
        .login-screen-wrapper {{
            margin-top: 20px !important;
            text-align: center;
        }}

        /* Bengali Supply Button with Pure CSS Flag */
        #bengali-btn-wrapper button p {{
            display: flex !important;
            flex-direction: row-reverse !important;
            align-items: center !important;
            justify-content: center !important;
            gap: 12px !important;
        }}
        #bengali-btn-wrapper button p::before {{
            content: "" !important;
            display: block !important;
            width: 24px !important;
            height: 16px !important;
            background-color: #006a4e !important;
            border-radius: 2px !important;
            position: relative !important;
            order: -1 !important;
        }}
        #bengali-btn-wrapper button p::after {{
            content: "" !important;
            position: absolute !important;
            width: 10px !important;
            height: 10px !important;
            background-color: #f42a41 !important;
            border-radius: 50% !important;
            left: 12px !important;
            top: 50% !important;
            transform: translateY(-50%) !important;
            order: -1 !important;
        }}
        
        /* Emergency Transition Clears - Specifically target the login UI when authenticated */
        body:has(.welcome-active) #login-container-wrapper {{ display: none !important; opacity: 0 !important; visibility: hidden !important; }}
        #login-container-wrapper {{ pointer-events: auto; }} 

        /* Target the Streamlit Form - REMOVED GOLD BORDER */
        div[data-testid="stForm"] {{
            background: rgba(10, 10, 10, 0.4) !important;
            backdrop-filter: blur(25px) !important;
            border: none !important; /* NO BORDER */
            border-radius: 25px !important;
            padding: 2rem !important;
            box-shadow: 0 15px 50px rgba(0, 0, 0, 0.8) !important;
            width: 100% !important;
            max-width: 500px !important;
            margin: 0 auto 40px auto !important;
        }}

        /* Clean vertical rhythm inside login/data forms even if Emotion CSSOM lags */
        div[data-testid="stForm"] > div[data-testid="stVerticalBlock"] {{
            display: flex !important;
            flex-direction: column !important;
            gap: 14px !important;
            width: 100% !important;
        }}

        /* Hide auto-injected heading anchor links (🔗) inside forms */
        div[data-testid="stForm"] [data-testid="stHeaderActionElements"],
        div[data-testid="stForm"] h3 a {{
            display: none !important;
        }}

        /* Keep collapsed login username/password labels hidden even if Emotion lags */
        [class*="st-key-user_main_"] label[data-testid="stWidgetLabel"],
        [class*="st-key-pass_main_"] label[data-testid="stWidgetLabel"] {{
            display: none !important;
        }}

        /* White Neon Text Effect */
        div[data-testid="stForm"] h3, 
        div[data-testid="stForm"] label,
        .neon-text {{
            color: #FFFFFF !important;
            text-shadow: 0 0 5px #FFF, 0 0 10px #FFF, 0 0 20px #FFF !important;
            text-align: center !important;
            font-weight: bold !important;
        }}

        /* Neon Glow Around Inputs - Supports BOTH Streamlit 1.54 (BaseWeb) & 1.69 (React Aria) with ONE clean border */
        div[data-testid="stForm"] div[data-testid="stTextInputRootElement"],
        div[data-testid="stForm"] div[data-baseweb="input"] {{
            display: flex !important;
            flex-direction: row !important;
            align-items: center !important;
            width: 100% !important;
            min-height: 48px !important;
            padding: 0 10px !important;
            background: rgba(12, 22, 38, 0.92) !important;
            border: 1.5px solid rgba(255, 255, 255, 0.55) !important;
            border-radius: 12px !important;
            overflow: hidden !important;
            /* Layered shadows for a 'halo' light effect */
            box-shadow: 0 0 15px rgba(255, 255, 255, 0.2), 
                        0 0 30px rgba(255, 255, 255, 0.08), 
                        inset 0 0 5px rgba(255, 255, 255, 0.1) !important;
            transition: all 0.3s cubic-bezier(0.175, 0.885, 0.32, 1.275) !important;
        }}

        /* Inner BaseWeb base-input stays transparent & borderless so 1.54 never shows double borders */
        div[data-testid="stForm"] div[data-baseweb="base-input"] {{
            display: flex !important;
            flex-direction: row !important;
            align-items: center !important;
            flex: 1 1 auto !important;
            width: 100% !important;
            background: transparent !important;
            border: none !important;
            box-shadow: none !important;
            padding: 0 !important;
            min-height: 0 !important;
        }}

        div[data-testid="stForm"] div[data-testid="stTextInputRootElement"]:focus-within,
        div[data-testid="stForm"] div[data-baseweb="input"]:focus-within {{
            box-shadow: 0 0 25px rgba(255, 255, 255, 0.7), 
                        0 0 45px rgba(255, 255, 255, 0.28), 
                        inset 0 0 10px rgba(255, 255, 255, 0.12) !important;
            border-color: #FFFFFF !important;
            transform: scale(1.01) !important;
        }}

        div[data-testid="stForm"] .stTextInput input,
        div[data-testid="stForm"] div[data-testid="stTextInput"] input,
        div[data-testid="stForm"] input[data-testid="stTextInputField"] {{
            flex: 1 1 auto !important;
            min-width: 0 !important;
            width: 100% !important;
            height: 44px !important;
            padding: 8px 10px !important;
            text-align: center !important;
            background: transparent !important;
            border: none !important;
            outline: none !important;
            box-shadow: none !important;
            color: #FFFFFF !important;
            -webkit-text-fill-color: #FFFFFF !important;
            caret-color: #FFFFFF !important;
            font-weight: 700 !important;
            font-size: 16px !important;
            text-shadow: none !important;
        }}

        div[data-testid="stForm"] .stTextInput input::placeholder,
        div[data-testid="stForm"] input[data-testid="stTextInputField"]::placeholder {{
            color: rgba(255, 255, 255, 0.8) !important;
            -webkit-text-fill-color: rgba(255, 255, 255, 0.8) !important;
            opacity: 1 !important;
        }}

        div[data-testid="stForm"] input:not([type="checkbox"]):-webkit-autofill,
        div[data-testid="stForm"] input:not([type="checkbox"]):-webkit-autofill:focus {{
            -webkit-text-fill-color: #FFFFFF !important;
            box-shadow: 0 0 0 1000px #0C1626 inset !important;
            transition: background-color 5000s ease-in-out 0s !important;
        }}

        /* Password eye icon & clear buttons inside text inputs: clean, inline, borderless, large mobile tap target */
        div[data-testid="stForm"] div[data-testid="stTextInput"] button,
        div[data-testid="stForm"] button[aria-label*="password" i] {{
            background: transparent !important;
            border: none !important;
            box-shadow: none !important;
            border-radius: 8px !important;
            width: 44px !important;
            min-width: 44px !important;
            height: 44px !important;
            min-height: 44px !important;
            padding: 0 !important;
            margin: 0 !important;
            flex: 0 0 44px !important;
            display: inline-flex !important;
            align-items: center !important;
            justify-content: center !important;
            color: #FFFFFF !important;
            text-shadow: none !important;
            transform: none !important;
            cursor: pointer !important;
            pointer-events: auto !important;
            touch-action: manipulation !important;
            -webkit-tap-highlight-color: rgba(255, 255, 255, 0.25) !important;
            position: relative !important;
            z-index: 10 !important;
        }}

        div[data-testid="stForm"] div[data-testid="stTextInput"] button:hover,
        div[data-testid="stForm"] button[aria-label*="password" i]:hover {{
            background: rgba(255, 255, 255, 0.12) !important;
            border: none !important;
            box-shadow: none !important;
            transform: none !important;
        }}

        div[data-testid="stForm"] div[data-testid="stTextInput"] button svg,
        div[data-testid="stForm"] div[data-testid="stTextInput"] button [data-testid="stIconMaterial"],
        div[data-testid="stForm"] button[aria-label*="password" i] svg,
        div[data-testid="stForm"] button[aria-label*="password" i] [data-testid="stIconMaterial"] {{
            color: #FFFFFF !important;
            fill: #FFFFFF !important;
            font-size: 20px !important;
            opacity: 0.94 !important;
            pointer-events: none !important;
        }}

        /* Checkbox Neon Alignment */
        div[data-testid="stForm"] .stCheckbox label p,
        div[data-testid="stForm"] div[data-testid="stCheckbox"] label p {{
            color: #FFFFFF !important;
            text-shadow: 0 0 8px #FFF !important;
            font-size: 0.95rem !important;
        }}

        /* Submit & Action Buttons Neon Halo (explicitly excludes password-eye icon button) */
        div[data-testid="stForm"] div[data-testid="stFormSubmitButton"] button,
        div[data-testid="stForm"] .stButton button {{
            background: rgba(255, 255, 255, 0.1) !important;
            border: 1.5px solid rgba(255, 255, 255, 0.4) !important;
            color: white !important;
            border-radius: 15px !important;
            /* Large Layered halo effect */
            box-shadow: 0 0 15px rgba(255, 255, 255, 0.2), 
                        0 0 35px rgba(255, 255, 255, 0.1), 
                        inset 0 0 10px rgba(255, 255, 255, 0.05) !important;
            transition: all 0.4s ease-out !important;
            font-weight: bold !important;
            text-shadow: 0 0 5px #FFF !important;
        }}

        div[data-testid="stForm"] div[data-testid="stFormSubmitButton"] button:hover,
        div[data-testid="stForm"] .stButton button:hover {{
            background: rgba(255, 255, 255, 0.2) !important;
            box-shadow: 0 0 25px rgba(255, 255, 255, 0.8), 
                        0 0 60px rgba(255, 255, 255, 0.4), 
                        inset 0 0 15px rgba(255, 255, 255, 0.1) !important;
            border-color: #FFFFFF !important;
            transform: translateY(-2px) scale(1.02) !important;
        }}
        
        /* Metric Styling with White Neon Glow */
        @keyframes neonWhitePulse {{
            0% {{ 
                box-shadow: 0 0 10px rgba(255, 255, 255, 0.4), 0 0 20px rgba(255, 255, 255, 0.15), inset 0 0 10px rgba(255, 255, 255, 0.05);
                border-color: rgba(255, 255, 255, 0.5);
            }}
            100% {{ 
                box-shadow: 0 0 20px rgba(255, 255, 255, 0.7), 0 0 40px rgba(255, 255, 255, 0.35), inset 0 0 20px rgba(255, 255, 255, 0.1);
                border-color: rgba(255, 255, 255, 0.8);
            }}
        }}

        .metric-container {{
            background: rgba(10, 14, 26, 0.7) !important;
            border-radius: 20px !important;
            border: 1.5px solid rgba(255, 255, 255, 0.4) !important;
            padding: 1.8rem 1.5rem !important;
            transition: all 0.3s ease !important;
            animation: neonWhitePulse 3s ease-in-out infinite alternate;
            text-align: center;
        }}
        .metric-container:hover {{ 
            transform: scale(1.05) translateY(-5px);
            border-color: #FFFFFF !important;
            box-shadow: 0 0 30px rgba(255, 255, 255, 0.9), 0 0 60px rgba(255, 255, 255, 0.4) !important;
        }}

        .metric-label {{
            font-size: 0.95rem;
            color: rgba(255, 255, 255, 0.6);
            margin-bottom: 8px;
            font-weight: 500;
        }}
        .metric-value {{
            font-size: 2.2rem;
            font-weight: 800;
            line-height: 1;
        }}

        /* 9) Modern 2026 Premium Loader */
        .loader-wrapper {{
            display: flex;
            flex-direction: column;
            align-items: center;
            justify-content: center;
            padding: 50px;
            background: rgba(10, 10, 10, 0.4);
            backdrop-filter: blur(15px);
            border-radius: 40px;
            border: 1px solid rgba(212, 175, 55, 0.15);
            box-shadow: 0 20px 40px rgba(0,0,0,0.6), inset 0 0 20px rgba(212, 175, 55, 0.05);
            margin: 40px auto;
            width: fit-content;
            animation: loader-entrance 0.8s ease-out;
            display: flex;
            flex-direction: column;
            align-items: center;
            justify-content: center;
            padding: 50px;
            background: rgba(10, 10, 10, 0.4);
            backdrop-filter: blur(15px);
            border-radius: 40px;
            border: 1px solid rgba(212, 175, 55, 0.15);
            box-shadow: 0 20px 40px rgba(0,0,0,0.6), inset 0 0 20px rgba(212, 175, 55, 0.05);
            margin: 40px auto;
            width: fit-content;
            animation: loader-entrance 0.8s ease-out;
        }}

        @keyframes loader-entrance {{
            from {{ opacity: 0; transform: scale(0.9) translateY(20px); }}
            to {{ opacity: 1; transform: scale(1) translateY(0); }}
        }}

        .modern-hourglass-svg {{
            width: 100px;
            height: 100px;
            filter: drop-shadow(0 0 15px rgba(212, 175, 55, 0.6));
            animation: hourglass-rotate 2.5s linear infinite;
        }}

        @keyframes hourglass-rotate {{
            from {{ transform: rotate(0deg); }}
            to {{ transform: rotate(360deg); }}
        }}

        .modern-hourglass-svg .glass {{
            fill: none;
            stroke: var(--luxury-gold);
            stroke-width: 2.5;
            stroke-linejoin: round;
        }}

        .modern-hourglass-svg .sand {{
            fill: var(--luxury-gold);
            opacity: 0.9;
        }}

        .modern-hourglass-svg .sand-top {{
            animation: sand-sink 2.5s linear infinite;
        }}

        .modern-hourglass-svg .sand-bottom {{
            animation: sand-fill 2.5s linear infinite;
        }}

        .modern-hourglass-svg .sand-drip {{
            fill: var(--luxury-gold);
            animation: sand-drip 2.5s linear infinite;
        }}

        @keyframes hourglass-flip {{
            0%, 85% {{ transform: rotate(0deg); }}
            95%, 100% {{ transform: rotate(180deg); }}
        }}

        @keyframes sand-sink {{
            0% {{ clip-path: polygon(0 0, 100% 0, 100% 100%, 0 100%); }}
            85%, 100% {{ clip-path: polygon(0 100%, 100% 100%, 100% 100%, 0 100%); }}
        }}

        @keyframes sand-fill {{
            0% {{ clip-path: polygon(0 100%, 100% 100%, 100% 100%, 0 100%); }}
            85%, 100% {{ clip-path: polygon(0 0, 100% 0, 100% 100%, 0 100%); }}
        }}

        @keyframes sand-drip {{
            0%, 5% {{ opacity: 0; height: 0; }}
            10%, 80% {{ opacity: 1; height: 30px; }}
            85%, 100% {{ opacity: 0; height: 0; }}
        }}

        .loading-text-glow {{
            margin-top: 30px;
            font-family: 'Cinzel', serif !important;
            color: var(--luxury-gold) !important;
            font-size: 1.2rem !important;
            letter-spacing: 5px !important;
            text-transform: uppercase !important;
            text-align: center;
            animation: text-pulse-glow 2s ease-in-out infinite alternate;
        }}

        @keyframes text-pulse-glow {{
            from {{ opacity: 0.6; text-shadow: 0 0 10px rgba(212, 175, 55, 0.2); }}
            to {{ opacity: 1; text-shadow: 0 0 25px rgba(212, 175, 55, 0.8), 0 0 15px rgba(212, 175, 55, 0.4); }}
        }}

        /* 10) Notification Bell */
        .notif-bell-container {{
            position: relative;
            display: flex;
            align-items: center;
            justify-content: center;
            width: 45px;
            height: 45px;
            background: rgba(212, 175, 55, 0.1);
            border: 1px solid rgba(212, 175, 55, 0.3);
            border-radius: 50%;
            transition: all 0.3s ease;
            box-shadow: 0 0 15px rgba(212, 175, 55, 0.1);
        }}

        /* Target the specific Streamlit button inside our bell container (Dynamic Column Shift) */
        div[data-testid="column"]:nth-of-type({bell_col_idx}) button[key*="bell_trig"] {{
            background-color: transparent !important;
            border: none !important;
            padding: 0 !important;
            width: 45px !important;
            height: 45px !important;
            font-size: 24px !important;
            display: flex !important;
            align-items: center !important;
            justify-content: center !important;
            box-shadow: none !important;
            transform: none !important;
        }}

        .notif-badge {{
            position: absolute;
            top: -2px;
            right: -2px;
            background: #FF3131;
            color: white;
            font-size: 11px;
            font-weight: bold;
            padding: 2px 6px;
            border-radius: 50%;
            border: 2px solid #0A0A0A;
            box-shadow: 0 0 10px rgba(255, 49, 49, 0.8);
            z-index: 10;
            animation: pulse-red 2s infinite;
        }}

        @keyframes pulse-red {{
            0% {{ transform: scale(1); box-shadow: 0 0 0 0 rgba(255, 49, 49, 0.7); }}
            70% {{ transform: scale(1.1); box-shadow: 0 0 0 8px rgba(255, 49, 49, 0); }}
            100% {{ transform: scale(1); box-shadow: 0 0 0 0 rgba(255, 49, 49, 0); }}
        }}

        .banner-avatar {{
            width: 60px;
            height: 60px;
            border-radius: 50%;
            border: 2px solid #D4AF37;
            object-fit: cover;
            box-shadow: 0 0 15px rgba(212, 175, 55, 0.4);
            transition: transform 0.3s ease;
        }}

        .banner-avatar:hover {{
            transform: scale(1.1) rotate(5deg);
        }}

        /* 11) Mobile Responsive Overrides */
        @media (max-width: 768px) {{
            .main .block-container {{
                padding: 1rem !important;
                padding-top: 5rem !important; /* Space for the floating banner on mobile */
            }}

            .banner-avatar {{ width: 45px; height: 45px; }}

            /* Fix Sidebar Appearance on Mobile - Clean edge when closed */
            section[data-testid="stSidebar"] {{
                background-color: #080808 !important;
                background-image: none !important;
                z-index: 10 !important;
                box-shadow: none !important;
            }}

            /* FORCE HIDE sidebar when closed on mobile to prevent layout competition */
            section[data-testid="stSidebar"][aria-expanded="false"] {{
                display: none !important;
                visibility: hidden !important;
                width: 0 !important;
            }}

            /* Streamlit Mobile Sidebar User Content Fix */
            div[data-testid="stSidebarUserContent"] {{
                background-color: #080808 !important;
            }}

            /* 12) GLOBAL UI CLEANUP: Hide standard header junk */
            .stAppDeployButton, #MainMenu, header[data-testid="stHeader"] a {{
                display: none !important;
            }}

            /* 13) STYLED LUXURY GOLD SIDEBAR TOGGLE (Visible in BOTH Open & Closed states on Streamlit 1.54+) */
            header[data-testid="stHeader"] {{
                background: transparent !important;
                height: auto !important;
                min-height: 0 !important;
                overflow: visible !important;
                pointer-events: none !important;
                z-index: 999999 !important;
            }}

            [data-testid="stToolbar"] {{
                display: flex !important;
                visibility: visible !important;
                background: transparent !important;
                pointer-events: none !important;
            }}

            [data-testid="stExpandSidebarButton"],
            [data-testid="stSidebarCollapsedControl"],
            [data-testid="stSidebarCollapseButton"],
            button[data-testid="stExpandSidebarButton"],
            button[data-testid="stSidebarCollapse"],
            button[aria-label*="sidebar" i],
            [data-testid="stSidebarCollapsedControl"] button,
            [data-testid="stSidebarCollapseButton"] button {{
                display: flex !important;
                visibility: visible !important;
                opacity: 1 !important;
                pointer-events: auto !important;
            }}

            button[data-testid="stExpandSidebarButton"],
            [data-testid="stExpandSidebarButton"] button,
            [data-testid="stSidebarCollapsedControl"] button,
            [data-testid="stSidebarCollapseButton"] button,
            button[data-testid="stSidebarCollapse"],
            button[aria-label*="sidebar" i] {{
                position: fixed !important;
                top: 12px !important;
                {toggle_side}: 14px !important;
                {toggle_opposite}: auto !important;
                z-index: 9999999 !important;
                width: 44px !important;
                height: 44px !important;
                min-width: 44px !important;
                min-height: 44px !important;
                border-radius: 12px !important;
                background: linear-gradient(135deg, rgba(10, 22, 40, 0.94), rgba(0, 0, 0, 0.94)) !important;
                border: 1.8px solid #D4AF37 !important;
                box-shadow: 0 4px 16px rgba(212, 175, 55, 0.45) !important;
                color: #F2D57E !important;
                align-items: center !important;
                justify-content: center !important;
                padding: 0 !important;
            }}

            /* Ensure expanded sidebar sits cleanly above page content on mobile */
            section[data-testid="stSidebar"][aria-expanded="true"] {{
                z-index: 9999990 !important;
            }}

            button[data-testid="stExpandSidebarButton"] svg,
            button[data-testid="stExpandSidebarButton"] span,
            [data-testid="stExpandSidebarButton"] [data-testid="stIconMaterial"],
            [data-testid="stSidebarCollapseButton"] svg,
            [data-testid="stSidebarCollapseButton"] span,
            [data-testid="stSidebarCollapseButton"] [data-testid="stIconMaterial"],
            [data-testid="stSidebarCollapsedControl"] svg,
            button[data-testid="stSidebarCollapse"] svg,
            button[aria-label*="sidebar" i] svg {{
                fill: #F2D57E !important;
                color: #F2D57E !important;
                stroke: #F2D57E !important;
                font-size: 26px !important;
                opacity: 1 !important;
                width: auto !important;
                height: auto !important;
            }}

            /* Sidebar toggle arrow is drawn as inline SVG instead of relying on
               the icon font: no raw "keyboard_double_arrow_..." text can ever
               appear at startup, while fonts load, or if a device blocks fonts. */
            button[data-testid="stExpandSidebarButton"] [data-testid="stIconMaterial"],
            [data-testid="stExpandSidebarButton"] [data-testid="stIconMaterial"],
            [data-testid="stSidebarCollapsedControl"] [data-testid="stIconMaterial"],
            [data-testid="stSidebarCollapsedControl"] button [data-testid="stIconMaterial"] {{
                font-size: 0 !important;
                color: transparent !important;
                width: 24px !important;
                height: 24px !important;
                display: inline-block !important;
                background-repeat: no-repeat !important;
                background-position: center !important;
                background-size: 22px 22px !important;
                background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23F2D57E' stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M6 5l7 7-7 7'/%3E%3Cpath d='M13 5l7 7-7 7'/%3E%3C/svg%3E") !important;
            }}

            [data-testid="stSidebarCollapseButton"] [data-testid="stIconMaterial"],
            [data-testid="stSidebarCollapseButton"] button [data-testid="stIconMaterial"],
            button[data-testid="stSidebarCollapse"] [data-testid="stIconMaterial"] {{
                font-size: 0 !important;
                color: transparent !important;
                width: 24px !important;
                height: 24px !important;
                display: inline-block !important;
                background-repeat: no-repeat !important;
                background-position: center !important;
                background-size: 22px 22px !important;
                background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23F2D57E' stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M18 5l-7 7 7 7'/%3E%3Cpath d='M11 5l-7 7 7 7'/%3E%3C/svg%3E") !important;
            }}

            /* Smooth native touch scrolling across Streamlit 1.54 containers */
            [data-testid="stMain"],
            section.stMain,
            [data-testid="stAppViewContainer"],
            section.main,
            [data-testid="stSidebarContent"] {{
                -webkit-overflow-scrolling: touch !important;
                scroll-behavior: smooth !important;
                touch-action: pan-y pan-x !important;
            }}

            /* 14) Log Message Cards */
            .log-card {{
                background: rgba(255, 255, 255, 0.03) !important;
                border: 1px solid rgba(212, 175, 55, 0.1) !important;
                border-radius: 12px !important;
                padding: 12px 15px !important;
                margin-bottom: 8px !important;
                display: flex !important;
                align-items: center !important;
                justify-content: space-between !important;
                transition: all 0.3s ease !important;
                direction: rtl !important;
            }}
            .log-card:hover {{
                background: rgba(212, 175, 55, 0.05) !important;
                border-color: rgba(212, 175, 55, 0.3) !important;
                transform: translateX(-5px) !important;
            }}
            .log-info {{
                display: flex !important;
                flex-direction: column !important;
                gap: 2px !important;
                text-align: right !important;
            }}
            .log-name {{
                font-weight: 700 !important;
                color: #FFF !important;
                font-size: 0.95rem !important;
            }}
            .log-phone {{
                font-size: 0.8rem !important;
                color: rgba(212, 175, 55, 0.8) !important;
            }}
            .log-status-group {{
                display: flex !important;
                flex-direction: column !important;
                align-items: flex-start !important;
                gap: 4px !important;
            }}
            .log-status {{
                display: flex !important;
                align-items: center !important;
                gap: 8px !important;
                font-size: 0.85rem !important;
            }}
            .log-time {{
                font-size: 0.75rem !important;
                color: #888 !important;
                font-family: 'Inter', sans-serif !important;
            }}
            .status-badge {{
                padding: 2px 8px !important;
                border-radius: 6px !important;
                font-size: 0.75rem !important;
                font-weight: 600 !important;
            }}
            .status-success {{ background: rgba(0, 255, 65, 0.1) !important; color: #00FF41 !important; border: 1px solid rgba(0, 255, 65, 0.2) !important; }}
            .status-error {{ background: rgba(255, 49, 49, 0.1) !important; color: #FF3131 !important; border: 1px solid rgba(255, 49, 49, 0.2) !important; }}

            /* === MOBILE RED ICONS: Table toolbar icons (fullscreen, search, download) === */
            [data-testid="stElementToolbar"] button,
            [data-testid="stElementToolbar"] svg,
            [data-testid="stDataFrame"] [data-testid="stElementToolbar"] button,
            [data-testid="stDataFrame"] [data-testid="stElementToolbar"] svg {{
                color: #FF0000 !important;
                fill: #FF0000 !important;
                filter: drop-shadow(0 0 6px rgba(255, 0, 0, 0.6)) !important;
            }}

            /* === MOBILE: WhatsApp export button === */
            .whatsapp-export-btn .stButton button,
            .whatsapp-export-btn .stDownloadButton button {{
                background: linear-gradient(135deg, #25D366 0%, #128C7E 100%) !important;
                color: #FFFFFF !important;
                border: 1px solid #25D366 !important;
                box-shadow: 0 4px 15px rgba(37, 211, 102, 0.3) !important;
                text-shadow: none !important;
            }}
            .whatsapp-export-btn .stButton button:hover,
            .whatsapp-export-btn .stDownloadButton button:hover {{
                background: linear-gradient(135deg, #128C7E 0%, #075E54 100%) !important;
                color: #FFFFFF !important;
                box-shadow: 0 0 20px rgba(37, 211, 102, 0.6) !important;
            }}

            /* Other Download Buttons - Mobile */
            .stDownloadButton button {{
                background: linear-gradient(135deg, #0a0e1a 0%, #06080f 100%) !important;
                color: #D4AF37 !important;
                border: 1.5px solid #D4AF37 !important;
                box-shadow: 0 0 10px rgba(212, 175, 55, 0.2) !important;
                text-shadow: 0 0 5px rgba(212, 175, 55, 0.3) !important;
            }}
            .stDownloadButton button:hover {{
                background: #D4AF37 !important;
                color: #000000 !important;
                border-color: #D4AF37 !important;
                box-shadow: 0 0 20px rgba(212, 175, 55, 0.5) !important;
            }}

            /* === MOBILE RED: Selectbox / Dropdown arrows === */
            div[data-baseweb="select"] svg,
            div[data-baseweb="select"] [data-testid="stSelectboxChevron"],
            .stSelectbox svg,
            .stSelectbox [role="combobox"] svg,
            div[data-baseweb="popover"] svg {{
                color: #FF0000 !important;
                fill: #FF0000 !important;
                filter: drop-shadow(0 0 4px rgba(255, 0, 0, 0.5)) !important;
            }}

            /* === MOBILE RED: Expander toggle arrows === */
            .stExpander summary svg,
            .status-error {{ background: rgba(255, 49, 49, 0.1) !important; color: #FF3131 !important; border: 1px solid rgba(255, 49, 49, 0.2) !important; }}

            /* Table Translator Button - Mobile (Red) */
            .table-translator-btn button {{
                background: linear-gradient(135deg, #FF0000 0%, #8B0000 100%) !important;
                color: #FFFFFF !important;
                border: 2px solid #FF3131 !important;
                box-shadow: 0 0 15px rgba(255, 0, 0, 0.4) !important;
            }}

            /* === MOBILE NEON WHITE TEXT === */
            /* Advanced Filtering Checkboxes */
            div[data-testid="stExpander"] div[data-testid="stCheckbox"] label p,
            .mobile-neon-text {{
                color: #FFFFFF !important;
                text-shadow: 0 0 8px #ffffff, 0 0 15px #ffffff, 0 0 25px #ffffff !important;
                font-weight: bold !important;
            }}

            /* Login Input Fields Mobile Overrides (Pure White text on Luxury Dark background — Single clean border) */
            div[data-testid="stForm"] div[data-testid="stTextInputRootElement"],
            div[data-testid="stForm"] div[data-baseweb="input"] {{
                background: rgba(12, 22, 38, 0.94) !important;
                border: 1.5px solid rgba(255, 255, 255, 0.6) !important;
                border-radius: 12px !important;
                min-height: 48px !important;
                box-shadow: 0 0 15px rgba(212, 175, 55, 0.25) !important;
            }}
            div[data-testid="stForm"] div[data-baseweb="base-input"] {{
                display: flex !important;
                flex-direction: row !important;
                align-items: center !important;
                width: 100% !important;
                background: transparent !important;
                border: none !important;
                box-shadow: none !important;
                min-height: 0 !important;
            }}
            div[data-testid="stForm"] .stTextInput input,
            div[data-testid="stForm"] div[data-testid="stTextInput"] input,
            div[data-testid="stForm"] input[data-testid="stTextInputField"] {{
                color: #FFFFFF !important;
                -webkit-text-fill-color: #FFFFFF !important;
                caret-color: #FFFFFF !important;
                background: transparent !important;
                border: none !important;
                text-shadow: none !important;
                font-weight: 700 !important;
            }}
            div[data-testid="stForm"] .stTextInput input::placeholder,
            div[data-testid="stForm"] div[data-testid="stTextInput"] input::placeholder,
            div[data-testid="stForm"] input[data-testid="stTextInputField"]::placeholder {{
                color: rgba(255, 255, 255, 0.8) !important;
                -webkit-text-fill-color: rgba(255, 255, 255, 0.8) !important;
                opacity: 1 !important;
            }}
            div[data-testid="stForm"] .stTextInput button svg,
            div[data-testid="stForm"] div[data-testid="stTextInput"] button svg,
            div[data-testid="stForm"] div[data-testid="stTextInput"] button [data-testid="stIconMaterial"] {{
                color: #FFFFFF !important;
                fill: #FFFFFF !important;
            }}
            div[data-testid="stForm"] label p {{
                color: #FFFFFF !important;
                text-shadow: 0 0 8px rgba(255, 255, 255, 0.8) !important;
            }}
        }}


        /* Table Translator Button - Desktop/Tablet (White) */
        .table-translator-btn button {{
            background: linear-gradient(135deg, #FFFFFF 0%, #E0E0E0 100%) !important;
            color: #000000 !important;
            border: 2px solid #FFFFFF !important;
            box-shadow: 0 0 15px rgba(255, 255, 255, 0.3) !important;
            font-weight: 700 !important;
        }}
        .table-translator-btn button:hover {{
            transform: scale(1.05) !important;
            box-shadow: 0 0 25px rgba(255, 255, 255, 0.6) !important;
        }}

        /* 15) Worker Count 3D Badge */
        .worker-count-container {{
            display: flex;
            justify-content: center;
            align-items: center;
            margin: 15px 0;
            gap: 12px;
            direction: {direction};
        }}
        .worker-count-badge {{
            background: linear-gradient(145deg, #1a1a1a, #0d0d0d);
            border: 1px solid rgba(212, 175, 55, 0.3);
            border-radius: 50px;
            padding: 8px 18px;
            display: flex;
            align-items: center;
            gap: 12px;
            box-shadow: 5px 5px 15px rgba(0,0,0,0.5), 
                        inset 2px 2px 5px rgba(255,255,255,0.05);
            transition: all 0.3s ease;
        }}
        .worker-count-badge:hover {{
            border-color: #D4AF37;
            box-shadow: 0 0 20px rgba(212, 175, 55, 0.3);
            transform: translateY(-2px);
        }}
        .worker-count-circle {{
            width: 38px;
            height: 38px;
            background: linear-gradient(135deg, #FFD700 0%, #D4AF37 100%);
            border-radius: 50%;
            display: flex;
            justify-content: center;
            align-items: center;
            color: #000;
            font-weight: 800;
            font-size: 1rem;
            box-shadow: 0 4px 8px rgba(0,0,0,0.4), 
                        inset 0 2px 4px rgba(255,255,255,0.4);
            border: 1px solid #B8860B;
            text-shadow: 0 1px 1px rgba(255,255,255,0.3);
        }}
        .worker-count-label {{
            color: #D4AF37;
            font-weight: 700;
            font-family: 'Cairo', sans-serif;
            font-size: 0.95rem;
            text-shadow: 0 2px 4px rgba(0,0,0,0.5);
        }}

        /* 15) Responsive: flexible layout for PC / Laptop / Tablet / Mobile */
        html {{ -webkit-text-size-adjust: 100% !important; }}

        /* ---- Tablet (<=1024px): breathe, shrink heroes ---- */
        @media screen and (max-width: 1024px) {{
            .main .block-container {{ padding: 1.5rem 1.2rem 3rem 1.2rem !important; }}
            .luxury-main-title {{ font-size: 18px !important; }}
            .translator-hero {{ padding: 25px 22px !important; margin-bottom: 20px !important; }}
            .translator-title {{ font-size: 1.6rem !important; }}
        }}

        /* ---- Mobile (<=768px): stack columns, enlarge touch targets ---- */
        @media screen and (max-width: 768px) {{
            .main .block-container {{ padding: 1rem 0.8rem 4rem 0.8rem !important; max-width: 100% !important; }}

            /* Stack every Streamlit column row vertically (badge scroller keeps
               its own nowrap rule which outranks this one) */
            div[data-testid="stHorizontalBlock"] {{ flex-wrap: wrap !important; gap: 0.5rem !important; }}
            div[data-testid="stHorizontalBlock"] > div[data-testid="column"] {{
                flex: 1 1 100% !important;
                min-width: 100% !important;
                max-width: 100% !important;
            }}

            /* Titles & heroes */
            .luxury-main-title {{ font-size: 16px !important; letter-spacing: 0 !important; }}
            .glowing-title {{ font-size: 1.3rem !important; }}
            .translator-hero {{ padding: 20px 14px !important; border-radius: 14px !important; }}
            .translator-title {{ font-size: 1.3rem !important; }}

            /* Prevent iOS auto-zoom on focus (needs >=16px inputs) */
            div[data-testid="stTextInput"] input,
            div[data-testid="stTextArea"] textarea,
            div[data-testid="stNumberInput"] input,
            div[data-testid="stSelectbox"] div[data-baseweb="select"] {{
                font-size: 16px !important;
            }}

            /* Tables stay usable: internal scroll + compact text */
            [data-testid="stDataFrame"], [data-testid="stTable"] {{
                font-size: 0.8rem !important;
                margin: 12px 0 !important;
            }}

            /* Banners & cards: center stacked content */
            .banner-avatar {{ width: 60px !important; height: 60px !important; }}

            /* Login/profile media */
            .profile-img-circular {{ width: 64px !important; height: 64px !important; }}

            /* Drop GPU-heavy blur on phones (solid bg is faster to paint) */
            div[data-testid="stForm"] {{
                backdrop-filter: none !important;
                -webkit-backdrop-filter: none !important;
                background: rgba(10, 10, 10, 0.94) !important;
            }}
        }}

        /* ---- Small phones (<=480px): tighten further ---- */
        @media screen and (max-width: 480px) {{
            .main .block-container {{ padding: 0.8rem 0.5rem 4rem 0.5rem !important; }}
            .luxury-main-title {{ font-size: 14px !important; }}
            .glowing-title {{ font-size: 1.1rem !important; }}
            .translator-hero {{ padding: 16px 10px !important; }}
            .stButton button, div[data-testid="stFormSubmitButton"] button {{
                font-size: 0.8rem !important;
                padding: 0.55rem 1rem !important;
            }}
            [data-testid="stDataFrame"], [data-testid="stTable"] {{
                font-size: 0.72rem !important;
            }}
            .banner-avatar {{ width: 48px !important; height: 48px !important; }}
            .profile-img-circular {{ width: 56px !important; height: 56px !important; }}
        }}
    </style>
    """

# --- Icon Mappings ---
FLAG_MAP = {
    # Arabic
    "هندي": "in", "هنديه": "in", "الهند": "in", "هند": "in",
    "فلبيني": "ph", "فلبينيه": "ph", "الفلبين": "ph", "فلبين": "ph",
    "نيبالي": "np", "نيباليه": "np", "نيبال": "np",
    "بنجلاديشي": "bd", "بنجاليه": "bd", "بنجلاديش": "bd", "بنقالي": "bd", "بنغالي": "bd", "بنغاليه": "bd",
    "باكستاني": "pk", "باكستانيه": "pk", "باكستان": "pk",
    "مصري": "eg", "مصريه": "eg", "مصر": "eg",
    "سوداني": "sd", "سودانيه": "sd", "السودان": "sd",
    "سيريلانكي": "lk", "سيريلانكيه": "lk", "سيريلانكا": "lk", "سيرلانكي": "lk", "سيرلانكيه": "lk",
    "كيني": "ke", "كينيه": "ke", "كينيا": "ke",
    "اوغندي": "ug", "اوغنديه": "ug", "اوغندا": "ug",
    "اثيوبي": "et", "اثيوبيه": "et", "اثيوبيا": "et",
    "مغربي": "ma", "مغربيه": "ma", "المغرب": "ma",
    "يمني": "ye", "يمنيه": "ye", "اليمن": "ye",
    "اندونيسي": "id", "اندونيسيه": "id", "اندونيسيا": "id", "اندونيسا": "id",
    "رواندي": "rw", "روانديه": "rw", "رواندا": "rw", "روندا": "rw", "روندي": "rw", "رونديه": "rw",
    "افغاني": "af", "افغانيه": "af", "افغانستان": "af", "افغان": "af",
    "نيجيري": "ng", "نيجيريه": "ng", "نيجيريا": "ng", "نيجريا": "ng", "نيجري": "ng", "نيجرية": "ng",
    "غاني": "gh", "غانيه": "gh", "غانا": "gh",
    "فيتنام": "vn", "فيتنامي": "vn", "فيتناميه": "vn",
    "سيراليون": "sl",
    "بوروندي": "bi",
    # English
    "indian": "in", "india": "in", "in": "in",
    "filipino": "ph", "filipina": "ph", "philippines": "ph", "philippine": "ph", "ph": "ph",
    "nepi": "np", "nepali": "np", "nepal": "np", "np": "np",
    "bangla": "bd", "bangladeshi": "bd", "bangladesh": "bd", "bd": "bd",
    "pakistan": "pk", "pakistani": "pk", "pk": "pk",
    "egypt": "eg", "egyptian": "eg", "eg": "eg",
    "sudan": "sd", "sudanese": "sd", "sd": "sd",
    "sri lanka": "lk", "sri lankan": "lk", "lk": "lk",
    "kenya": "ke", "kenyan": "ke", "ke": "ke",
    "uganda": "ug", "ugandan": "ug", "ug": "ug",
    "ethiopia": "et", "ethiopian": "et", "et": "et",
    "indonesian": "id", "indonesia": "id", "id": "id",
    "morocco": "ma", "moroccan": "ma", "ma": "ma",
    "yemen": "ye", "yemeni": "ye", "ye": "ye",
    "rwandan": "rw", "rwanda": "rw", "rw": "rw",
    "afghan": "af", "afghanistan": "af", "af": "af",
    "nigerian": "ng", "nigeria": "ng", "ng": "ng",
    "ghana": "gh", "ghanaian": "gh", "gh": "gh",
    "vietnam": "vn", "vietnamese": "vn", "vn": "vn",
    "sierra leone": "sl", "sierra leonean": "sl", "sl": "sl",
    "burundi": "bi", "burundian": "bi", "bi": "bi",
    "saudi": "sa", "saudi arabia": "sa", "sa": "sa"
}

GENDER_MAP = {
    "ذكر": "🚹", "male": "🚹",
    "أنثى": "🚺", "female": "🚺"
}

@st.cache_data(ttl=600, show_spinner=False)
def _get_flag_url_cached(val):
    if not val: return None
    
    # 1. Basic Cleaning
    s_val = str(val).strip().lower()
    
    # 2. Arabic Normalization (Removal of AL and Hamzas)
    # Remove definite article "ال"
    if s_val.startswith("ال") and len(s_val) > 4:
        s_val = s_val[2:]
        
    # Standardize Arabic characters
    s_val = _normalize_arabic_text(s_val)
    
    # 3. Match against FLAG_MAP
    for key, code in FLAG_MAP_SORTED:
        norm_key = _normalize_arabic_text(key)
                       
        if len(norm_key) <= 3:
            # Short keys (like ISO codes if any) need strict word matching
            pattern = rf'(?:^|[\s,:;.\-/]){re.escape(norm_key)}(?:[\s,:;.\-/]|$)'
            if re.search(pattern, s_val):
                return f"https://cdn.jsdelivr.net/gh/lipis/flag-icons@7.2.0/flags/4x3/{code.lower()}.svg"
        else:
            # Longer names can be matched as substrings
            if norm_key in s_val:
                return f"https://cdn.jsdelivr.net/gh/lipis/flag-icons@7.2.0/flags/4x3/{code.lower()}.svg"
                
    return None

# Pre-sort FLAG_MAP keys once at startup for performance
FLAG_MAP_SORTED = sorted(FLAG_MAP.items(), key=lambda x: len(x[0]), reverse=True)

def _normalize_arabic_text(text):
    """Normalize Arabic text for consistent matching."""
    return (text.replace("أ", "ا")
                 .replace("إ", "ا")
                 .replace("آ", "ا")
                 .replace("ة", "ه")
                 .replace("ى", "ي"))

def _get_nationality_code(val):
    try:
        return _get_nationality_code_cached(val)
    except Exception:
        return None


@st.cache_data(ttl=600, show_spinner=False)
def _get_nationality_code_cached(val):
    if not val or pd.isna(val): return None
    s_val = str(val).strip().lower()
    
    # Remove emoji flags and extra non-word chars
    s_val = re.sub(r'[\U0001F1E6-\U0001F1FF]{2}\s*', '', s_val)
    s_val = re.sub(r'[^\w\s]', ' ', s_val).strip()
    
    # Remove Arabic definite article and normalize
    if s_val.startswith("ال") and len(s_val) > 4:
        s_val = s_val[2:]
    s_val = _normalize_arabic_text(s_val)
                  
    for key, code in FLAG_MAP_SORTED:
        norm_key = _normalize_arabic_text(key)
        if len(norm_key) <= 3:
            pattern = rf'(?:^|[\s,:;.\-/]){re.escape(norm_key)}(?:[\s,:;.\-/]|$)'
            if re.search(pattern, s_val):
                return code.lower()
        else:
            if norm_key in s_val:
                return code.lower()
    return None


def _country_code_to_emoji(code):
    """Converts 2-letter country code to Unicode flag emoji."""
    if not code:
        return "🏁"
    code = code.strip().upper()
    if len(code) != 2:
        return "🏁"
    return chr(ord(code[0]) + 0x1F1E6 - 0x41) + chr(ord(code[1]) + 0x1F1E6 - 0x41)


COUNTRY_NAMES_DISPLAY = {
    "ph": {"ar": "الفلبين", "en": "Filipinos"},
    "bd": {"ar": "بنجلاديش", "en": "Bangladeshi"},
    "np": {"ar": "نيبال", "en": "Nepali"},
    "pk": {"ar": "باكستان", "en": "Pakistani"},
    "ke": {"ar": "كينيا", "en": "Kenyan"},
    "id": {"ar": "اندونيسيا", "en": "Indonesian"},
    "ug": {"ar": "اوغندا", "en": "Ugandan"},
    "in": {"ar": "الهند", "en": "Indian"},
    "eg": {"ar": "مصر", "en": "Egyptian"},
    "sd": {"ar": "السودان", "en": "Sudanese"},
    "lk": {"ar": "سيريلانكا", "en": "Sri Lankan"},
    "et": {"ar": "اثيوبيا", "en": "Ethiopian"},
    "ma": {"ar": "المغرب", "en": "Moroccan"},
    "ye": {"ar": "اليمن", "en": "Yemeni"},
    "rw": {"ar": "رواندا", "en": "Rwandan"},
    "af": {"ar": "افغانستان", "en": "Afghan"},
    "ng": {"ar": "نيجيريا", "en": "Nigerian"},
    "gh": {"ar": "غانا", "en": "Ghanaian"},
    "vn": {"ar": "فيتنام", "en": "Vietnamese"},
    "sl": {"ar": "سيراليون", "en": "Sierra Leonean"},
    "bi": {"ar": "بوروندي", "en": "Burundian"},
    "sa": {"ar": "السعودية", "en": "Saudi"}
}

def get_country_display_name(code, lang='ar'):
    """
    Returns full nationality/country display name for country code.
    """
    if not code:
        return ""
    code_lower = str(code).strip().lower()
    entry = COUNTRY_NAMES_DISPLAY.get(code_lower)
    if entry:
        return entry.get('ar' if lang == 'ar' else 'en', code.upper())
    return code.upper()



def get_filtered_df_by_nationality(df, key_prefix):
    """
    Applies the active nationality filter selected via country flag badges to the DataFrame if active.
    """
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return df
    active_code = st.session_state.get(f"selected_nat_{key_prefix}")
    if not active_code:
        return df
    
    nat_col = None
    for c in df.columns:
        c_str = str(c).lower()
        if "nationality" in c_str or "الجنسية" in c_str or "جنسية" in c_str:
            nat_col = c
            break
            
    if nat_col is not None and not df.empty:
        df_nat_codes = df[nat_col].apply(_get_nationality_code)
        filtered = df[df_nat_codes == active_code.lower()]
        if not filtered.empty:
            return filtered
    return df



def style_df(df):
    """
    Applies custom styling to DataFrames (Optimized for 2026 Speed).
    """
    if not isinstance(df, pd.DataFrame) or df.empty:
        return df

    styled_df = df.copy()
    lang = st.session_state.lang
    
    # 0. Selective Auto-Translation for English UI
    if lang == 'en':
        # Only translate columns likely to have Arabic content
        trans_keywords = ["job", "skill", "city", "location", "profession", "الوظيفة", "مهارات", "المدينة", "المهنة"]
        for col in styled_df.columns:
            col_lower = str(col).lower()
            if any(kw in col_lower for kw in trans_keywords):
                if styled_df[col].dtype == 'object':
                    styled_df[col] = styled_df[col].apply(lambda x: auto_translate(x, target_lang='en'))

    # 0b. Arabic UI display localization (styled copy only; source df stays intact).
    #     Keeps proper names/company/contact names, phones, links, dates and numbers
    #     unchanged while showing clean Arabic labels/values for all other cells.
    elif lang == 'ar':
        try:
            try:
                from src.core.arabic_l10n import to_arabic_value as _to_ar_value
            except ImportError:
                from core.arabic_l10n import to_arabic_value as _to_ar_value
            for col in styled_df.columns:
                col_str = str(col)
                if col_str.startswith("__") or col_str.startswith("🚩_"):
                    continue
                try:
                    if styled_df[col].dtype == 'object':
                        def _localize_cell(x, _label=col_str):
                            if x is None:
                                return x
                            try:
                                if pd.isna(x):
                                    return x
                            except Exception:
                                pass
                            if not isinstance(x, str):
                                return x
                            if not x.strip():
                                return x
                            try:
                                return _to_ar_value(x, label=_label)
                            except Exception:
                                return x
                        styled_df[col] = styled_df[col].apply(_localize_cell)
                except Exception:
                    pass
        except Exception:
            pass

    # 1. Flag Image Injection (Optimized) - Insert BEFORE nationality column
    nat_cols = [c for c in styled_df.columns if any(kw in str(c).lower() for kw in ["nationality", "الجنسية"])]
    for col in nat_cols:
        flag_col = f"🚩_{col}"
        if flag_col not in styled_df.columns:
            # Get current index of nationality column
            idx = list(styled_df.columns).index(col)
            # Insert flag column at the same position (shifts nationality to right)
            styled_df.insert(idx, flag_col, styled_df[col].apply(_get_flag_url_cached))
        else:
            # Ensure it's in the correct position if it already exists
            cols = list(styled_df.columns)
            flag_idx = cols.index(flag_col)
            nat_idx = cols.index(col)
            if flag_idx != nat_idx - 1:
                cols.remove(flag_col)
                # Re-calculate index after removal
                new_nat_idx = cols.index(col)
                cols.insert(new_nat_idx, flag_col)
                styled_df = styled_df[cols]
        

        # Fast cleanup - remove emoji flags from text (Safe conversion for Arrow)
        import re
        styled_df[col] = styled_df[col].astype(str).apply(lambda x: re.sub(r'[\U0001F1E6-\U0001F1FF]{2}\s*', '', x))


    # 2. Gender Icon Injection (Fast Vectorized replacement)
    gen_cols = [c for c in styled_df.columns if any(kw in str(c).lower() for kw in ["gender", "الجنس"]) and str(c).lower() != "الجنسية"]
    for col in gen_cols:
        for key, icon in GENDER_MAP.items():
            mask = styled_df[col].astype(str).str.strip().str.lower() == key
            styled_df.loc[mask, col] = icon + " " + styled_df.loc[mask, col].astype(str)

    # 3. Apply Dynamic Styling (Optimized Styler)
    def apply_colors(val):
        s_val = str(val).lower()
        if '🚺' in s_val or 'أنثى' in s_val or 'female' in s_val:
            return "color: #e91e63; font-weight: bold;"
        if '🚹' in s_val or 'ذكر' in s_val or 'male' in s_val:
            return "color: #3498db; font-weight: bold;" 
        return "color: #4CAF50;"

    # 4. Final Styling and Numeric Formatting
    # This ensures large numbers (IDs/Phones) don't use scientific notation (1.2E+10)
    return styled_df.style.format(
        precision=2, 
        thousands="", 
        na_rep="",
        subset=[c for c in styled_df.columns if styled_df[c].dtype in ['float64', 'int64']]
    ).map(
        apply_colors, 
        subset=[c for c in styled_df.columns if not str(c).startswith("🚩_")]
    )

@st.cache_data(ttl=3600, show_spinner=False)
def _parse_to_date_str_cached(val):
    if val is None or str(val).strip() == '': return ""
    try:
        from dateutil import parser as dateutil_parser
        val_str = str(val).strip()
        # Arabic to Western Numerals
        a_to_w = str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789')
        val_str = val_str.translate(a_to_w)
        # Remove Arabic AM/PM
        clean_s = re.sub(r'[صم]', '', val_str).strip()
        dt = dateutil_parser.parse(clean_s, dayfirst=False)
        return dt.strftime('%Y-%m-%d')
    except:
        # Fallback to pandas
        try:
            dt = pd.to_datetime(val, errors='coerce')
            if pd.isna(dt): return str(val)
            return dt.strftime('%Y-%m-%d')
        except:
            return str(val)

def clean_date_display(df):
    """
    Finds date-like columns and formats them (Cached & Optimized).
    """
    if not isinstance(df, pd.DataFrame) or df.empty:
        return df
        
    date_keywords = ["date", "time", "تاريخ", "طابع", "التسجيل", "expiry", "end", "متى"]
    for col in df.columns:
        col_lower = str(col).lower()
        if any(kw in col_lower for kw in date_keywords):
            df[col] = df[col].apply(_parse_to_date_str_cached)
            
    return df

# 2.4 Global Premium Popup Helper

def render_table_translator(df, key_prefix="table"):
    """
    Renders side-by-side translation buttons (Arabic and Tagalog) above tables.
    Translates Requested Job, Other Skills, and Iqama Profession columns.
    Also shows interactive nationality flag badges to filter the table.
    """
    if df is None or df.empty:
        return df

    # Expanded Keywords to catch all relevant columns in any language
    target_keywords = [
        "وظيفة", "الوظيفة", "مهنة", "المهنة", "مهارة", "مهارات", "خبرة", "الخبرة",
        "جنسية", "الجنسية", "جنس", "الجنس", "حالة", "الحالة", "جاهز", "هروب",
        "job", "profession", "skill", "experience", "occupation",
        "nationality", "gender", "status", "requested", "ready", "escape", "abscond"
    ]
    cols_to_translate = [c for c in df.columns if any(kw.lower() in str(c).lower() for kw in target_keywords)]

    if not cols_to_translate:
        return df

    # --- Record Count Header & Nationality Stats ---
    lang = st.session_state.get('lang', 'ar')
    active_code = st.session_state.get(f"selected_nat_{key_prefix}")

    # --- Nationality Filter Badges ---
    nat_col = None
    for c in df.columns:
        c_str = str(c).lower()
        if "nationality" in c_str or "الجنسية" in c_str or "جنسية" in c_str:
            nat_col = c
            break

    if nat_col is not None and not df.empty:
        df_nat_codes = df[nat_col].apply(_get_nationality_code)
        code_counts  = df_nat_codes.value_counts()
        valid_items  = [(code, int(cnt)) for code, cnt in code_counts.items() if code]

        if valid_items:
            active_code = st.session_state.get(f"selected_nat_{key_prefix}")
            has_clear   = bool(active_code)

            # ---- Base CSS (applies to all badge buttons) ----
            base_css = """
<style>
/* Base CSS for Nationality Filter Badges */
div[data-testid="stHorizontalBlock"]:has(.nat-flag-badge) {
    display: flex !important;
    flex-wrap: nowrap !important;
    overflow-x: auto !important;
    padding: 12px 6px !important;
    gap: 12px !important;
    justify-content: flex-start !important;
    scrollbar-width: thin !important;
    scrollbar-color: #D4AF37 rgba(255,255,255,0.05) !important;
}

/* Custom premium scrollbar for badges on Webkit */
div[data-testid="stHorizontalBlock"]:has(.nat-flag-badge)::-webkit-scrollbar {
    height: 6px !important;
}
div[data-testid="stHorizontalBlock"]:has(.nat-flag-badge)::-webkit-scrollbar-track {
    background: rgba(255,255,255,0.02) !important;
    border-radius: 10px !important;
}
div[data-testid="stHorizontalBlock"]:has(.nat-flag-badge)::-webkit-scrollbar-thumb {
    background: rgba(212,175,55,0.3) !important;
    border-radius: 10px !important;
}
div[data-testid="stHorizontalBlock"]:has(.nat-flag-badge)::-webkit-scrollbar-thumb:hover {
    background: rgba(212,175,55,0.6) !important;
}

/* Style each column as a premium card */
div[data-testid="stHorizontalBlock"]:has(.nat-flag-badge) > div[data-testid="column"] {
    flex: 0 0 auto !important;
    width: auto !important;
    min-width: 110px !important;
    background: rgba(255,255,255,0.03) !important;
    border: 1px solid rgba(212,175,55,0.2) !important;
    border-radius: 12px !important;
    padding: 10px 8px !important;
    display: flex !important;
    flex-direction: column !important;
    align-items: center !important;
    justify-content: space-between !important;
    height: 100px !important;
    margin: 0 !important;
    transition: all 0.3s cubic-bezier(0.4, 0, 0.2, 1) !important;
    box-shadow: 0 4px 10px rgba(0,0,0,0.3) !important;
}

div[data-testid="stHorizontalBlock"]:has(.nat-flag-badge) > div[data-testid="column"]:hover {
    border-color: #D4AF37 !important;
    background: rgba(212,175,55,0.08) !important;
    box-shadow: 0 8px 25px rgba(212,175,55,0.25) !important;
    transform: translateY(-2px) !important;
}

/* Selected badge card styling */
div[data-testid="stHorizontalBlock"]:has(.nat-flag-badge) > div[data-testid="column"]:has(.nat-flag-badge-active) {
    background: rgba(212, 175, 55, 0.15) !important;
    border: 1.5px solid #D4AF37 !important;
    box-shadow: 0 0 15px rgba(212, 175, 55, 0.35) !important;
}

/* Style flag image container */
div[data-testid="stHorizontalBlock"]:has(.nat-flag-badge) div[data-testid="stImage"] {
    display: flex !important;
    justify-content: center !important;
    align-items: center !important;
    width: 100% !important;
    margin: 0 0 4px 0 !important;
    height: auto !important;
}

/* Style flag image itself */
div[data-testid="stHorizontalBlock"]:has(.nat-flag-badge) div[data-testid="stImage"] img {
    display: block !important;
    width: 38px !important;
    height: 24px !important;
    object-fit: cover !important;
    border-radius: 4px !important;
    border: 1px solid rgba(255,255,255,0.15) !important;
    box-shadow: 0 2px 6px rgba(0,0,0,0.5) !important;
    margin: 0 !important;
}

/* Badge button style (inside the card column) */
div[data-testid="stHorizontalBlock"]:has(.nat-flag-badge) .stButton button {
    background-color: transparent !important;
    color: #FFF !important;
    font-weight: 800 !important;
    font-size: 0.95rem !important;
    font-family: 'Inter', 'Cairo', sans-serif !important;
    border: none !important;
    height: 32px !important;
    min-height: 32px !important;
    width: 100% !important;
    padding: 0 !important;
    margin: 0 !important;
    cursor: pointer !important;
    transition: all 0.2s ease !important;
    white-space: nowrap !important;
    display: flex !important;
    align-items: center !important;
    justify-content: center !important;
    direction: ltr !important;
    box-shadow: none !important;
}

/* Hover/active adjustments for the transparent button */
div[data-testid="stHorizontalBlock"]:has(.nat-flag-badge) .stButton button:hover {
    background-color: transparent !important;
    color: #D4AF37 !important;
    box-shadow: none !important;
    transform: none !important;
}

/* Clear button column container */
div[data-testid="stHorizontalBlock"]:has(.nat-flag-badge) > div[data-testid="column"]:has(.nat-clear-badge) {
    justify-content: center !important;
    height: 100px !important;
    background: rgba(255,75,75,0.03) !important;
    border: 1px solid rgba(255,75,75,0.2) !important;
    display: flex !important;
    flex-direction: column !important;
    align-items: center !important;
}
div[data-testid="stHorizontalBlock"]:has(.nat-flag-badge) > div[data-testid="column"]:has(.nat-clear-badge):hover {
    background: rgba(255,75,75,0.08) !important;
    border-color: #FF4B4B !important;
    box-shadow: 0 8px 25px rgba(255,75,75,0.25) !important;
}

/* Clear button style */
div[data-testid="stHorizontalBlock"]:has(.nat-flag-badge) .nat-clear-badge .stButton button {
    background: transparent !important;
    color: #FF4B4B !important;
    font-weight: 700 !important;
    font-family: 'Inter', 'Cairo', sans-serif !important;
    border: none !important;
    height: 100% !important;
    width: 100% !important;
    cursor: pointer !important;
    display: flex !important;
    align-items: center !important;
    justify-content: center !important;
    direction: ltr !important;
    white-space: nowrap !important;
}
</style>
"""
            st.markdown(base_css, unsafe_allow_html=True)

            # ---- Single row: one column per badge (using badge_cols NOT cols!) ----
            n_badge_cols = len(valid_items) + (1 if has_clear else 0)
            badge_cols = st.columns(n_badge_cols)

            for i, (code, cnt) in enumerate(valid_items):
                with badge_cols[i]:
                    is_sel  = (active_code == code)
                    base_cls = "nat-flag-badge"
                    if is_sel:
                        base_cls += " nat-flag-badge-active"
                    div_cls = base_cls + " nbadge-" + key_prefix + "-" + code
                    
                    # Use flag-icons for robust global delivery and compatibility
                    flag_url = f"https://cdn.jsdelivr.net/gh/lipis/flag-icons@7.2.0/flags/4x3/{code.lower()}.svg"
                    
                    # Centered layout using simple, clean containers without nested columns
                    st.markdown(f'<div class="{div_cls}" style="text-align:center;"></div>', unsafe_allow_html=True)
                    st.image(flag_url, width=32)
                    
                    country_name = get_country_display_name(code, lang)
                    button_label = f"{cnt} {country_name}"
                    if st.button(button_label, key="nbadge_v2_" + key_prefix + "_" + code, use_container_width=True):
                        st.session_state["selected_nat_" + key_prefix] = None if is_sel else code
                        st.rerun()

            if has_clear:
                with badge_cols[-1]:
                    clear_lbl = "❌ الكل" if lang == 'ar' else "❌ All"
                    st.markdown('<div class="nat-clear-badge">', unsafe_allow_html=True)
                    if st.button(clear_lbl, key="nbadge_v2_" + key_prefix + "___clear__"):
                        st.session_state["selected_nat_" + key_prefix] = None
                        st.rerun()
                    st.markdown('</div>', unsafe_allow_html=True)

        # Apply filtering to the dataframe
        if active_code:
            df = df[df_nat_codes == active_code]

    # Render total count banner
    count = len(df)
    count_label = "عدد العمال" if lang == 'ar' else "Total Workers"
    st.markdown(f"""<div style="margin-bottom: 20px; padding: 15px; background: linear-gradient(135deg, rgba(20, 20, 20, 0.95) 0%, rgba(30, 30, 30, 0.8) 100%); border-radius: 20px; border: 1.5px solid rgba(212, 175, 55, 0.3); box-shadow: 0 8px 25px rgba(0,0,0,0.5); text-align: center;">
    <div style="display: flex; justify-content: center; align-items: center; gap: 15px;">
        <div style="color: #D4AF37; font-weight: 800; font-family: 'Cairo', sans-serif; font-size: 1.2rem; display: flex; align-items: center; gap: 10px;">
            ✦ {count_label}
        </div>
        <div style="background: linear-gradient(135deg, #D4AF37, #8B7520); color: #000; width: 40px; height: 40px; border-radius: 50%; display: flex; align-items: center; justify-content: center; font-weight: 900; font-size: 1.2rem; box-shadow: 0 0 15px rgba(212,175,55,0.6);">
            {count}
        </div>
    </div>
</div>""", unsafe_allow_html=True)

    st.markdown('<div class="table-translator-container">', unsafe_allow_html=True)
    ct1, ct2 = st.columns(2)
    t_state_key = f"table_trans_{key_prefix}"
    
    with ct1:
        st.markdown('<div class="table-translator-btn">', unsafe_allow_html=True)
        if st.button("🇸🇦 الترجمة للعربية", key=f"btn_ar_{key_prefix}", width='stretch'):
            if st.session_state.get(t_state_key) == "ar":
                st.session_state[t_state_key] = None
            else:
                st.session_state[t_state_key] = "ar"
        st.markdown('</div>', unsafe_allow_html=True)

    with ct2:
        st.markdown('<div class="table-translator-btn">', unsafe_allow_html=True)
        if st.button("🇵🇭 ISALIN SA TAGALOG", key=f"btn_tl_{key_prefix}", width='stretch'):
            if st.session_state.get(t_state_key) == "tl":
                st.session_state[t_state_key] = None
            else:
                st.session_state[t_state_key] = "tl"
        st.markdown('</div>', unsafe_allow_html=True)
    st.markdown('</div>', unsafe_allow_html=True)
    
    target_lang = st.session_state.get(t_state_key)
    if target_lang in ['ar', 'tl']:
        from src.core.translation import TranslationManager
        tm = st.session_state.get('tm') or TranslationManager()
        spinner_msg = "جارِ الترجمة..." if target_lang == 'ar' else "Isinasalin sa Tagalog..."
        with st.spinner(spinner_msg):
            for col in cols_to_translate:
                unique_vals = [v for v in df[col].unique() if v and isinstance(v, str) and len(str(v).strip()) > 0]
                if unique_vals:
                    if target_lang == 'ar':
                        try:
                            try:
                                from src.core.arabic_l10n import to_arabic_value as _to_ar_value
                            except ImportError:
                                from core.arabic_l10n import to_arabic_value as _to_ar_value
                            translations = {val: (_to_ar_value(val, label=col) or val) for val in unique_vals}
                        except Exception:
                            translations = {val: tm.translate_full_text(val, target_lang=target_lang) for val in unique_vals}
                    else:
                        translations = {val: tm.translate_full_text(val, target_lang=target_lang) for val in unique_vals}
                    df[col] = df[col].map(translations).fillna(df[col])
            
            # Show toast only upon completion to confirm it worked
            if 'last_trans_msg' not in st.session_state or st.session_state.last_trans_msg != f"{key_prefix}_{target_lang}":
                msg = "✅ تمت الترجمة!" if target_lang == 'ar' else "✅ Tapos na ang pagsasalin!"
                st.toast(msg)
                st.session_state.last_trans_msg = f"{key_prefix}_{target_lang}"
    
    return df

@st.cache_data(ttl=3600, show_spinner=False)
def get_cached_translation(val, target_lang):
    try:
        if not val: return val
        val_str = str(val).strip()
        if not re.search(r'[a-zA-Z\u0600-\u06FF]', val_str) or re.match(r'^[\+\d\s\-\(\)\./:,#%*!=@&]+$', val_str):
            return val_str
        from src.core.translation import TranslationManager
        tm = TranslationManager()
        res = tm.translate_full_text(val_str, target_lang=target_lang)
        if res and not any(err in str(res).lower() for err in ["error 500", "server error", "that's an error", "that’s an error", "translation error", "<html"]):
            return res
        return val_str
    except:
        return val

def auto_translate(val, target_lang='en', force_stay_ar=False, label=None):
    """
    Automatically translates text bidirectional between Arabic and English (Optimized).
    """
    if not val or not isinstance(val, (str, object)):
        return val
    
    val_str = str(val).strip()
    if not val_str or len(val_str) < 2:
        return val
        
    # Skip translation for numbers, phone numbers, timestamps, dates, symbols
    if not re.search(r'[a-zA-Z\u0600-\u06FF]', val_str) or re.match(r'^[\+\d\s\-\(\)\./:,#%*!=@&]+$', val_str):
        return val_str

    # Guard against error strings leaking
    if any(err in val_str.lower() for err in ["error 500", "server error", "that's an error", "that’s an error", "translation error"]):
        return val_str
    
    try:
        # Check Arabic and Latin letters
        is_ar = bool(re.search(r'[\u0600-\u06FF]', val_str))
        has_en = bool(re.search(r'[a-zA-Z]', val_str))

        if target_lang == 'ar':
            if force_stay_ar and is_ar:
                return val_str
            # Local Arabic display normalization: cleans bilingual/mixed values
            # and translates known English labels/values (no network).
            try:
                try:
                    from src.core.arabic_l10n import (
                        to_arabic_value as _to_ar_value,
                        is_name_field as _is_name_field,
                        is_phone_or_link_field as _is_phone_link_field,
                    )
                except ImportError:
                    from core.arabic_l10n import (
                        to_arabic_value as _to_ar_value,
                        is_name_field as _is_name_field,
                        is_phone_or_link_field as _is_phone_link_field,
                    )
                localized = _to_ar_value(val_str, label=label)
                if localized and localized != val_str:
                    return localized
                if is_ar:
                    return val_str
                if label:
                    try:
                        if _is_name_field(label) or _is_phone_link_field(label):
                            return val_str
                    except Exception:
                        pass
            except Exception:
                if is_ar:
                    return val_str
        elif target_lang == 'en' and has_en and not is_ar:
            return val_str

        # Get TM from session state
        tm = st.session_state.get('tm')
        if not tm:
            from src.core.translation import TranslationManager
            st.session_state.tm = TranslationManager()
            tm = st.session_state.tm

        # Use our bidirectional UI translator
        translated = tm.translate_ui_value(val_str, target_lang)
        if translated != val_str:
            return translated
            
        # Fallback to cached full text translation if allowed and needed
        if (is_ar and target_lang == 'en') or (has_en and target_lang == 'ar'):
             res = get_cached_translation(val_str, target_lang)
             if res and not any(err in str(res).lower() for err in ["error 500", "server error", "that's an error", "that’s an error", "translation error", "<html"]):
                 return res
             
        return val_str
    except:
        return val_str

def show_toast(message, typ="success", duration=5, container=None):
    """
    Renders a floating modern notification (popup) centered on the screen.
    """
    is_contextual = container is not None
    # Dead Center Positioning (Fixed for Global, Absolute for Local)
    if is_contextual:
        pos_css = "position: absolute; top: 50%; left: 50%; transform: translate(-50%, -50%); width: 340px;"
    else:
        pos_css = "position: fixed; top: 50%; left: 50%; transform: translate(-50%, -50%); width: 90%; max-width: 440px;"
    try:
        _toast_dur = max(1.5, float(duration or 5))
    except Exception:
        _toast_dur = 5.0
    _toast_dir = "ltr" if st.session_state.get("lang") == "en" else "rtl"

    # Determine Icon, Colors, and Backgrounds based on type for a Premium Feel
    if typ == "success":
        icon_path = '<path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm-2 15l-5-5 1.41-1.41L10 14.17l7.59-7.59L19 8l-9 9z" fill="#D4AF37"/>'
        bg = "linear-gradient(135deg, #1A1A1A 0%, #000 100%)"
        accent = "#D4AF37"
    elif typ == "error":
        icon_path = '<path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm1 15h-2v-2h2v2zm0-4h-2V7h2v6z" fill="#FF4B4B"/>'
        bg = "linear-gradient(135deg, #2D0A0A 0%, #000 100%)"
        accent = "#FF4B4B"
    elif typ == "warning":
        icon_path = '<path d="M1 21h22L12 2 1 21zm12-3h-2v-2h2v2zm0-4h-2v-4h2v4z" fill="#FFA500"/>'
        bg = "linear-gradient(135deg, #2D200A 0%, #000 100%)"
        accent = "#FFA500"
    else:
        icon_path = '<path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm1 15h-2v-6h2v6zm0-8h-2V7h2v2z" fill="#00BFFF"/>'
        bg = "linear-gradient(135deg, #0A1A2D 0%, #000 100%)"
        accent = "#00BFFF"

    # Contextual wrapper if needed
    wrapper_start = '<div style="position: relative; width: 100%; height: 0; min-height: 0;">' if is_contextual else ''
    wrapper_end = '</div>' if is_contextual else ''

    # CSS for the Floating Modern Popup with Entrance/Exit Animations
    toast_html = f"""
    {wrapper_start}
    <div style="{pos_css} z-index: 2147483647; pointer-events: none; direction: {_toast_dir};">
        <div style="
            position: relative;
            background: {bg};
            border: 2px solid {accent};
            border-radius: 18px;
            box-shadow: 0 40px 100px rgba(0,0,0,0.95), 0 0 34px {accent}40;
            display: flex;
            align-items: center;
            padding: 18px 25px 20px;
            gap: 18px;
            animation: luxuryToastCenter {_toast_dur}s cubic-bezier(0.16, 1, 0.3, 1) forwards;
            overflow: hidden;
            backdrop-filter: blur(12px);
            -webkit-backdrop-filter: blur(12px);
        ">
            <style>
                @keyframes luxuryToastCenter {{
                    0%   {{ opacity: 0; transform: scale(0.82) translateY(24px); }}
                    9%   {{ opacity: 1; transform: scale(1.03) translateY(0); }}
                    14%  {{ transform: scale(1); }}
                    86%  {{ opacity: 1; transform: scale(1); }}
                    100% {{ opacity: 0; transform: scale(0.94) translateY(-18px); visibility: hidden; }}
                }}
                @keyframes luxuryToastIcon {{
                    0%   {{ transform: scale(0.3) rotate(-25deg); opacity: 0; }}
                    60%  {{ transform: scale(1.15) rotate(4deg); opacity: 1; }}
                    100% {{ transform: scale(1) rotate(0); opacity: 1; }}
                }}
                @keyframes luxuryToastBar {{
                    0%   {{ width: 100%; }}
                    100% {{ width: 0%; }}
                }}
            </style>
            <div style="width: 34px; height: 34px; flex-shrink: 0; animation: luxuryToastIcon 0.45s cubic-bezier(0.34, 1.56, 0.64, 1) both;">
                <svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="10" fill="{accent}22"/>{icon_path}</svg>
            </div>
            <div style="color: #FFF; font-size: 16px; font-weight: 700; flex-grow: 1; text-align: center; font-family: 'Cairo', 'Inter', sans-serif; line-height: 1.45; letter-spacing: 0.1px;">
                {message}
            </div>
            <div style="position: absolute; bottom: 0; left: 0; height: 3px; background: linear-gradient(90deg, {accent}, {accent}55); animation: luxuryToastBar {_toast_dur}s linear forwards;"></div>
        </div>
    </div>
    {wrapper_end}
    """
    
    if container:
        container.markdown(toast_html, unsafe_allow_html=True)
    else:
        st.markdown(toast_html, unsafe_allow_html=True)


def render_flash_toast():
    """Render a queued one-shot toast (survives an immediate st.rerun())."""
    try:
        pending = pop_flash_toast()
    except Exception:
        pending = None
    if not pending:
        return
    message, typ = pending
    show_toast(message, typ)


# 2.5 Hourglass Loader Helper
def show_loading_hourglass(text=None, container=None):
    if text is None:
        text = "جاري التحميل..." if st.session_state.get('lang') == 'ar' else "Loading..."
    
    target = container if container else st.empty()
    with target:
        # Full-Screen Overlay Hourglass - Transparent background, centered, above all content
        st.markdown(f"""
            <div id="hourglass-overlay" style="
                position: fixed;
                top: 0; left: 0;
                width: 100vw; height: 100vh;
                background: rgba(0, 0, 0, 0.45);
                backdrop-filter: blur(3px);
                -webkit-backdrop-filter: blur(3px);
                z-index: 999999;
                display: flex;
                flex-direction: column;
                align-items: center;
                justify-content: center;
                pointer-events: none;
            ">
                <svg class="modern-hourglass-svg" viewBox="0 0 100 100" style="
                    width: 100px; height: 100px;
                    filter: drop-shadow(0 0 18px rgba(212, 175, 55, 0.8));
                ">
                    <!-- Glass Structure -->
                    <path class="glass" d="M30,20 L70,20 L50,50 L70,80 L30,80 L50,50 Z" />
                    <!-- Sand Top -->
                    <path class="sand sand-top" d="M30,20 L70,20 L50,50 Z" />
                    <!-- Sand Bottom -->
                    <path class="sand sand-bottom" d="M50,50 L70,80 L30,80 Z" />
                    <!-- Sand Drip -->
                    <rect class="sand-drip" x="49.5" y="50" width="1" height="30" />
                </svg>
                <p style="
                    color: #D4AF37;
                    font-size: 16px;
                    margin-top: 20px;
                    font-family: 'Cairo', sans-serif;
                    letter-spacing: 2px;
                    text-shadow: 0 0 10px rgba(212, 175, 55, 0.5);
                ">{text}</p>
            </div>
        """, unsafe_allow_html=True)
    return target

# 3. Imports with Error Handling
try:
    from src.core.search import SmartSearchEngine
    from src.core.contracts import ContractManager
    from src.core.translation import TranslationManager
    from src.data.db_client import DBClient
    from src.config import USERS_FILE, ASSETS_DIR
    from src.core.i18n import t, t_col, t_val
    from src.ui.whatsapp_ui import render_whatsapp_page
    from src.ui.cv_privacy import render_cv_privacy_cleaner_content
except ImportError as e:
    # Diagnostic: Check if 'src' exists
    import os
    src_exists = os.path.isdir(os.path.join(ROOT_DIR, "src"))
    st.error(f"Critical Import Error: {e}")
    if not src_exists:
        st.warning(f"⚠️ 'src' directory not found in: {ROOT_DIR}. Please ensure you are running the app from the correct folder.")
    else:
        st.info(f"💡 'src' found at {ROOT_DIR}. Internal module error or configuration issue.")
    st.stop()

# 4. Page Config
st.set_page_config(
    page_title="السعيد الوزان | نظام مراقبة العقود",
    page_icon="",
    layout="wide",
    initial_sidebar_state="expanded"
)

# 5. Global Initialization Logic moved below for dynamic CSS

# 6. Initialize Core Components (Consolidated)
if 'auth' not in st.session_state:
    st.session_state.auth = AuthManager(USERS_FILE)
    st.session_state.auth.v10_marker = True 
if 'db' not in st.session_state or not hasattr(st.session_state.db, 'fetch_customer_requests'):
    st.session_state.db = DBClient() 

# Report DB Load Errors to User
if hasattr(st.session_state.auth, 'load_error'):
    st.error(f"⚠️ Error Loading User Database: {st.session_state.auth.load_error}")

# Initialize TranslationManager if not already in session state
if 'tm' not in st.session_state:
    try:
        from src.core.translation import TranslationManager
        st.session_state.tm = TranslationManager()
    except Exception as e:
        print(f"[ERROR] Failed to init TranslationManager: {e}")
        st.session_state.tm = None

# 7. Session State Defaults
if 'user' not in st.session_state:
    st.session_state.user = None

# NOTE: no silent auto-login by design — the login form is always shown.
# The "remember me" box only prefills username/password/checkbox state on
# this browser; the user always presses دخول explicitly.

if 'lang' not in st.session_state:
    # Respect the Android app's persisted UI language (?lang=en|ar) on fresh sessions,
    # including the headless background monitor. Defaults to Arabic on desktop.
    try:
        _qp_lang = str(st.query_params.get('lang', '') or '').strip().lower()
    except Exception:
        _qp_lang = ''
    st.session_state.lang = 'en' if _qp_lang == 'en' else 'ar'
if 'last_login_time' not in st.session_state:
    st.session_state.last_login_time = 0
if 'notifications' not in st.session_state:
    st.session_state.notifications = []
# Inactivity auto-logout: track last activity in query params via JS
if 'force_logout_inactive' not in st.session_state:
    st.session_state.force_logout_inactive = False

# Handle forced logout from inactivity (triggered by JS reload with ?logout=inactive)
query_params = st.query_params
if query_params.get('mobile_app') == '1':
    st.session_state['_is_mobile_app'] = True
if query_params.get('wa_apps'):
    _wa_apps_raw = str(query_params.get('wa_apps', '')).strip()
    st.session_state['_mobile_wa_apps'] = [
        a.strip() for a in _wa_apps_raw.split(',') if a.strip() and a.strip() != 'none'
    ]
if query_params.get('wa_pkg'):
    st.session_state['_mobile_wa_pkg'] = str(query_params.get('wa_pkg', '')).strip()

# Durable mobile detection via HTTP User-Agent headers (survives Streamlit Cloud redeploys,
# WebSocket reconnects, and query_params resets!)
try:
    _req_headers = st.context.headers if hasattr(st, "context") else {}
    _req_ua = str(_req_headers.get("User-Agent") or _req_headers.get("user-agent") or "")
    _req_ua_low = _req_ua.lower()
    _sec_mobile = str(_req_headers.get("Sec-Ch-Ua-Mobile") or _req_headers.get("sec-ch-ua-mobile") or "")
    if "plsandroidapp" in _req_ua_low:
        st.session_state['_is_mobile_app'] = True
        _ua_apps_m = re.search(r'WA_APPS\(([^)]*)\)', _req_ua)
        if _ua_apps_m and '_mobile_wa_apps' not in st.session_state:
            _parsed_apps = [a.strip() for a in _ua_apps_m.group(1).split(',') if a.strip() and a.strip() != 'none']
            st.session_state['_mobile_wa_apps'] = _parsed_apps
        _ua_sel_m = re.search(r'WA_SEL\(([^)]*)\)', _req_ua)
        if _ua_sel_m and not st.session_state.get('_mobile_wa_pkg'):
            _sel_code = _ua_sel_m.group(1).strip().lower()
            _sel_map = {'wa': 'com.whatsapp', 'w4b': 'com.whatsapp.w4b'}
            if _sel_code in _sel_map:
                st.session_state['_mobile_wa_pkg'] = _sel_map[_sel_code]
        _ua_pkg_m = re.search(r'WA_PKG\(([^)]*)\)', _req_ua)
        if _ua_pkg_m and not st.session_state.get('_mobile_wa_pkg'):
            _parsed_pkg = _ua_pkg_m.group(1).strip()
            if _parsed_pkg:
                st.session_state['_mobile_wa_pkg'] = _parsed_pkg
    if ("android" in _req_ua_low or "iphone" in _req_ua_low or "mobile" in _req_ua_low or _sec_mobile == "?1"):
        st.session_state['_is_mobile_device'] = True
except Exception:
    pass

if query_params.get('logout') == 'inactive' and not st.session_state.get('_is_mobile_app'):
    st.session_state.user = None
    st.session_state.notifications = []
    st.session_state.pop('_last_mob_snapshot', None)
    st.session_state.pop('_notif_user_key', None)
    st.session_state.pop('_notif_feed_ids', None)
    st.session_state.force_logout_inactive = False
    st.query_params.clear()
    st.rerun()

def _emit_android_bridge_js(js_body: str) -> None:
    """Safely invoke Android WebView bridge methods (harmless no-op on desktop browsers)."""
    nonce = int(time.time() * 1000)
    st.html(
        f"""<script>
/* pls_bridge_{nonce} */
(function() {{
    try {{
        var br = window.AndroidBridge || (window.parent && window.parent.AndroidBridge) || (window.top && window.top.AndroidBridge);
        if (!br) return;
        {js_body}
    }} catch(e) {{}}
}})();
</script>""",
        unsafe_allow_javascript=True,
    )

# Sync Android native notification language after a language toggle (post-rerun)
_pending_lang_sync = st.session_state.pop('_pending_ui_lang_sync', None)
if _pending_lang_sync in ('ar', 'en') and st.session_state.get('_is_mobile_app'):
    _emit_android_bridge_js(
        f'if (br.onUiLanguageChanged) br.onUiLanguageChanged({json.dumps(_pending_lang_sync)});'
    )

# Ultra-lightweight headless background monitor mode for the Android Foreground Service.
# Checks live Admin user revocation (deleted / password changed) & streams new worker/customer
# notification snapshots every 20 seconds without loading the heavy dashboard UI or spamming login history.
if query_params.get('bg_monitor') == '1':
    st.session_state['_is_mobile_app'] = True
    _bg_token = str(query_params.get('mt', '') or '').strip()
    if not _bg_token:
        _emit_android_bridge_js('if (br.onMobileSessionRevoked) br.onMobileSessionRevoked("invalid");')
        st.stop()

    st.markdown(
        "<style>html,body,.stApp{background:#000000 !important;color:#000000 !important;}"
        "header,footer,#MainMenu,[data-testid='stToolbar'],[data-testid='stDecoration']{display:none !important;}</style>",
        unsafe_allow_html=True,
    )

    @st.fragment(run_every="20s")
    def _android_bg_monitor_tick():
        _bg_user, _bg_err = _verify_mobile_token(
            _bg_token,
            st.session_state.auth,
            force_cloud=False,
            max_age_sec=20.0,
        )
        if _bg_err in ("deleted", "password_changed", "invalid"):
            _reason_js = json.dumps(_bg_err)
            _emit_android_bridge_js(
                f'if (br.onMobileSessionRevoked) br.onMobileSessionRevoked({_reason_js});'
            )
            return
        if _bg_user is not None:
            try:
                _snap = _build_mobile_notif_snapshot(
                    st.session_state.db,
                    lang=st.session_state.get('lang', 'ar'),
                    role=((_bg_user or {}).get('role', 'viewer') if isinstance(_bg_user, dict) else 'viewer'),
                )
                _snap_js = json.dumps(json.dumps(_snap, ensure_ascii=False))
                _emit_android_bridge_js(
                    f'if (br.onNotificationSnapshot) br.onNotificationSnapshot({_snap_js});'
                    f'if (br.onMonitorHeartbeat) br.onMonitorHeartbeat();'
                )
            except Exception as _bg_ex:
                print(f"[MOBILE_BG] snapshot error: {_bg_ex}")
                _emit_android_bridge_js('if (br.onMonitorHeartbeat) br.onMonitorHeartbeat();')
        else:
            # Transient error: keep alive and report heartbeat without falsely revoking
            _emit_android_bridge_js('if (br.onMonitorHeartbeat) br.onMonitorHeartbeat();')

    _android_bg_monitor_tick()
    st.stop()

# Mobile persistent session auto-restore via signed ?mt=<token> (Android app only;
# desktop browsers without ?mt keep explicit manual login unchanged).
if st.session_state.user is None and query_params.get('mt'):
    _mt_val = str(query_params.get('mt', '') or '').strip()
    st.session_state['_is_mobile_app'] = True
    st.session_state['_mobile_auto_restore_tried'] = True
    _restored_user, _mt_err = _verify_mobile_token(
        _mt_val,
        st.session_state.auth,
        force_cloud=True,
    )
    try:
        del st.query_params['mt']
    except Exception:
        pass
    if _restored_user is not None:
        st.session_state.user = _restored_user
        st.session_state['_auth_pw_hash'] = str(_restored_user.get('password', '') or '')
        st.session_state.last_login_time = time.time()
        st.session_state.notifications = []
        st.session_state.notif_triggered = False
        st.session_state.pop('_last_mob_snapshot', None)
        st.session_state.pop('_notif_feed_ids', None)
        st.session_state['_notif_user_key'] = str(_restored_user.get('username', '') or '').strip().lower()
        st.session_state.show_welcome = False
        st.session_state['_pending_mobile_login_record'] = True
        st.session_state['_pending_mobile_login'] = {
            'u': _restored_user['username'],
            'token': _create_mobile_token(_restored_user['username'], st.session_state['_auth_pw_hash']),
            'display_name': (
                f"{_restored_user.get('first_name_ar', '')} {_restored_user.get('father_name_ar', '')}".strip()
                or _restored_user['username']
            ),
        }
    elif _mt_err in ('deleted', 'password_changed', 'invalid'):
        st.session_state['_mobile_revoked_reason'] = _mt_err
        st.session_state['_pending_mobile_revoke'] = _mt_err

# 5. Apply Dynamic Styles Based on Language
st.markdown(get_css(st.session_state.lang), unsafe_allow_html=True)
if st.session_state.get('_is_mobile_app'):
    st.markdown(
        """
        <style>
            /* Hide ONLY Streamlit chrome/badges while keeping stToolbar & stExpandSidebarButton visible! */
            [data-testid="stToolbarActions"],
            [data-testid="stMainMenu"],
            [data-testid="stAppDeployButton"],
            [data-testid="stStatusWidget"],
            [data-testid="stDecoration"],
            [data-testid="manage-app-button"],
            #MainMenu,
            footer,
            .stDeployButton,
            [class*="viewerBadge"],
            [class*="_profileContainer"] {
                display: none !important;
                visibility: hidden !important;
            }
            header[data-testid="stHeader"] {
                background: transparent !important;
                height: auto !important;
                min-height: 0 !important;
                overflow: visible !important;
                pointer-events: none !important;
            }
            [data-testid="stToolbar"] {
                display: flex !important;
                visibility: visible !important;
                background: transparent !important;
                pointer-events: none !important;
            }
            ::-webkit-scrollbar { width: 10px !important; height: 10px !important; }
            ::-webkit-scrollbar-thumb {
                background: linear-gradient(180deg, #B8860B, #F2D57E) !important;
                border-radius: 10px !important;
            }
            /* Force pure white username & password text & sleek dark boxes inside mobile app (Single clean border) */
            div[data-testid="stForm"] div[data-testid="stTextInputRootElement"],
            div[data-testid="stForm"] div[data-baseweb="input"] {
                display: flex !important;
                flex-direction: row !important;
                align-items: center !important;
                width: 100% !important;
                min-height: 48px !important;
                padding: 0 10px !important;
                background: rgba(12, 22, 38, 0.94) !important;
                border: 1.5px solid rgba(255, 255, 255, 0.62) !important;
                border-radius: 12px !important;
                box-shadow: 0 0 15px rgba(255, 255, 255, 0.2) !important;
            }
            div[data-testid="stForm"] div[data-baseweb="base-input"] {
                display: flex !important;
                flex-direction: row !important;
                align-items: center !important;
                width: 100% !important;
                background: transparent !important;
                border: none !important;
                box-shadow: none !important;
                min-height: 0 !important;
                padding: 0 !important;
            }
            div[data-testid="stForm"] input:not([type="checkbox"]),
            div[data-testid="stForm"] input[data-testid="stTextInputField"] {
                color: #FFFFFF !important;
                -webkit-text-fill-color: #FFFFFF !important;
                caret-color: #FFFFFF !important;
                background: transparent !important;
                border: none !important;
            }
            div[data-testid="stTextInput"] input,
            input[data-testid="stTextInputField"] {
                color: #FFFFFF !important;
                -webkit-text-fill-color: #FFFFFF !important;
                caret-color: #FFFFFF !important;
            }
            div[data-testid="stForm"] input:not([type="checkbox"])::placeholder,
            div[data-testid="stTextInput"] input::placeholder,
            input[data-testid="stTextInputField"]::placeholder {
                color: rgba(255, 255, 255, 0.82) !important;
                -webkit-text-fill-color: rgba(255, 255, 255, 0.82) !important;
                opacity: 1 !important;
            }
            div[data-testid="stForm"] input:not([type="checkbox"]):-webkit-autofill,
            div[data-testid="stForm"] input:not([type="checkbox"]):-webkit-autofill:focus {
                -webkit-text-fill-color: #FFFFFF !important;
                box-shadow: 0 0 0 1000px #0C1626 inset !important;
            }
            div[data-testid="stForm"] button[aria-label*="password" i],
            div[data-testid="stForm"] div[data-testid="stTextInput"] button {
                background: transparent !important;
                border: none !important;
                box-shadow: none !important;
                color: #FFFFFF !important;
                width: 44px !important;
                min-width: 44px !important;
                height: 44px !important;
                min-height: 44px !important;
                flex: 0 0 44px !important;
                touch-action: manipulation !important;
                pointer-events: auto !important;
                position: relative !important;
                z-index: 10 !important;
            }
            div[data-testid="stForm"] button[aria-label*="password" i] svg,
            div[data-testid="stForm"] button[aria-label*="password" i] [data-testid="stIconMaterial"],
            div[data-testid="stForm"] div[data-testid="stTextInput"] button svg,
            div[data-testid="stForm"] div[data-testid="stTextInput"] button [data-testid="stIconMaterial"] {
                fill: #FFFFFF !important;
                color: #FFFFFF !important;
                pointer-events: none !important;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )

# 8. Constants
IMG_PATH = os.path.join(ASSETS_DIR, "alsaeed.jpg")
if not os.path.exists(IMG_PATH):
    IMG_PATH = "alsaeed.jpg" # Fallback

# 9. Language Toggle Helper
def toggle_lang():
    if st.session_state.lang == 'ar': st.session_state.lang = 'en'
    else: st.session_state.lang = 'ar'
    # Keep the URL in sync so a fresh Streamlit session (e.g. WebSocket reconnect)
    # boots in the currently selected language instead of a stale ?lang= value.
    try:
        st.query_params['lang'] = st.session_state.lang
    except Exception:
        pass
    # Call sites invoke st.rerun() right after this; mark the change so the bridge
    # script is emitted during the fresh run (output emitted before st.rerun can be dropped).
    st.session_state['_pending_ui_lang_sync'] = st.session_state.lang


# 11. CV Detail Panel Helper
def render_cv_detail_panel(worker_row, selected_idx, lang, key_prefix="search", worker_uid=None):
    """
    Standalone helper to render the professional CV profile card, 
    preview (iframe), and translation logic.
    """
    # Robust name detection (Handles original and translated names)
    name_keys = ["Full Name:", "الاسم الكامل", "Name", "الاسم"]
    worker_name = "Worker"
    for nk in name_keys:
        if nk in worker_row.index:
            worker_name = worker_row[nk]
            break
    try:
        _rp_ident = _extract_worker_identity(worker_row)
        _rp_worker_name = str(_rp_ident.get("name") or worker_name or "Worker").strip()
        _rp_worker_phone = str(_rp_ident.get("phone") or "").strip()
    except Exception:
        _rp_ident = {}
        _rp_worker_name = str(worker_name or "Worker").strip()
        _rp_worker_phone = ""
            
    # NEW: Calculate a unique ID for this worker to isolate translation state
    worker_id = worker_uid
    if not worker_id:
        sheet_row = worker_row.get('__sheet_row', worker_row.get('__sheet_row_backup'))
        if sheet_row:
            worker_id = f"row_{sheet_row}"
        else:
            import hashlib
            w_name_fallback = str(worker_row.get("Full Name:", worker_row.get("الاسم الكامل", worker_name)))
            worker_id = hashlib.md5(w_name_fallback.encode()).hexdigest()[:10]

    # Dynamically find CV column
    cv_col = None
    for c in worker_row.index:
        c_clean = str(c).lower()
        if "cv" in c_clean or "سيرة" in c_clean or "download" in c_clean:
            cv_col = c
            break
    cv_url = worker_row.get(cv_col, "") if cv_col else ""
    
    # --- AUTO SCROLL LOGIC ---
    scroll_key = f"last_scroll_{key_prefix}"
    if scroll_key not in st.session_state or st.session_state[scroll_key] != worker_id:
        st.session_state[scroll_key] = worker_id
        st.html(
            f"""
            <script>
                setTimeout(function() {{
                    var el = window.parent.document.getElementById('cv-anchor-{key_prefix}');
                    if (el) el.scrollIntoView({{behavior: 'smooth'}});
                }}, 300);
            </script>
            """
        , unsafe_allow_javascript=True)

    # --- PROFESSIONAL PROFILE CARD (2026 LUXURY) ---
    st.markdown(f"<div id='cv-anchor-{key_prefix}'></div>", unsafe_allow_html=True)
    st.markdown(f"""
    <div style="background: rgba(20, 20, 20, 0.85); 
                backdrop-filter: blur(15px);
                padding: 30px; 
                border-radius: 20px; 
                border-left: 5px solid #D4AF37; 
                border-bottom: 1px solid rgba(212, 175, 55, 0.2);
                margin: 25px 0;
                box-shadow: 0 15px 35px rgba(0,0,0,0.4);">
        <h2 style="color: #D4AF37; 
                   margin: 0; 
                   font-family: 'Cinzel', serif; 
                   letter-spacing: 2px;
                   text-transform: uppercase;
                   font-size: 1.8rem;">
            👤 {worker_name}
        </h2>
    </div>
    """, unsafe_allow_html=True)

    # Tracked copy-phone action: quick copy for the worker with an activity log entry.
    try:
        _act_ident = _extract_worker_identity(worker_row)
        _act_worker_name = _act_ident.get("name") or str(worker_name or "Worker")
        _act_worker_phone = _act_ident.get("phone") or ""
        if _act_worker_phone:
            if st.button(
                "📋 " + ("نسخ رقم الهاتف: " if lang == 'ar' else "Copy phone: ") + _act_worker_phone,
                key=f"copy_phone_{key_prefix}_{worker_id}",
                width='content',
            ):
                _activity_track(
                    "copy_phone",
                    summary_ar=f"نسخ رقم هاتف العامل: {_act_worker_name} — {_act_worker_phone}",
                    summary_en=f"Copied worker phone: {_act_worker_name} — {_act_worker_phone}",
                    target=f"{_act_worker_name} — {_act_worker_phone}",
                    details={
                        "name": _act_worker_name,
                        "phone": _act_worker_phone,
                        "nationality": _act_ident.get("nationality", ""),
                        "job": _act_ident.get("job", ""),
                        "source_page": st.session_state.get("page", "search"),
                    },
                )
                _copy_text_to_clipboard(_act_worker_phone)
                st.toast("✅ " + ("تم نسخ رقم الهاتف" if lang == 'ar' else "Phone copied"))
    except Exception:
        pass
    
    col_a, col_b = st.columns([1, 1])
    
    # === Professional Summary Modal & Button === #
    @st.dialog("الملخص الاحترافي للعامل" if lang == "ar" else "Professional Worker Summary")
    def show_worker_summary_modal():
        import re as _re
        # -- 1. Data Extraction (robust: handles all header variants + duplicates) --
        def _norm_col(s):
            return str(s).strip().lower()

        try:
            _cols = list(worker_row.index)
        except Exception:
            try:
                _cols = list(worker_row.keys())
            except Exception:
                _cols = []
        _norm_map = {_norm_col(c): c for c in _cols}

        def _clean_val(v):
            if v is None:
                return ""
            try:
                import pandas as _pd
                # isna on list/array returns array -> guard
                _isna = _pd.isna(v)
                if isinstance(_isna, bool) and _isna:
                    return ""
            except Exception:
                pass
            s = str(v).strip()
            if s.lower() in ("nan", "none", "null", "<na>", "nat", ""):
                return ""
            return s

        def g(*aliases):
            # 1) exact + normalized match
            for a in aliases:
                try:
                    if a in worker_row.index:
                        v = _clean_val(worker_row.get(a, ""))
                        if v:
                            return v
                except Exception:
                    pass
                na = _norm_col(a)
                if na in _norm_map:
                    real = _norm_map[na]
                    v = _clean_val(worker_row.get(real, ""))
                    if v:
                        return v
            # 2) fallback: contains match (handles '?' / '↓' / extra spaces variants)
            for a in aliases:
                na = _norm_col(a).replace("?", "").replace("↓", "").replace(":", "").strip()
                if len(na) < 3:
                    continue
                for c in _cols:
                    nc = _norm_col(c).replace("?", "").replace("↓", "").replace(":", "").strip()
                    if not nc:
                        continue
                    if na == nc or na in nc or nc in na:
                        v = _clean_val(worker_row.get(c, ""))
                        if v:
                            return v
            return ""

        name = g("الاسم الكامل", "Full Name:", "Full Name", "Name", "الاسم")
        nat = g("الجنسية", "الجنسيه", "Nationality")
        gen = g("الجنس", "Gender")
        age = g("العمر", "your Age:", "your Age", "Age")
        ar_lang_val = g("هل تتحدث العربية؟", "هل تتحدث العربية", "Do you speak Arabic", "Do you speak Arabic?", "speaks arabic")
        job = g("الوظيفة المطلوبة", "الوظيفه المطلوبه", "Which job are you looking for", "Which job are you looking for?")
        exp = g("الخبرة في هذا المجال", "الخبرة في هذا المجال ↓", "Experience in this field", "Experience", "How much experience do you have in this field?", "How much experience do you have in this field")
        skills = g("مهارات أخرى", "مهارات اخرى", "What other jobs can you do", "What other jobs can you do?", "Other Skills")
        exp_other = g("الخبرة (أخرى)", "Experience (Other)", "Other experience", "How much experience do you have in this field?_1", "How much experience do you have in this field? _1")
        card = g("هل لديك كرت بلدية؟", "هل لديك كرت بلدية", "Do you have Card Baladiya", "Do you have Card Baladiya?")
        card_val = g("مدة صلاحية الكرت (أشهر)", "how many months Card Baladiya valid", "how many months Card Baladiya valid?", "Card Validity (Months)")
        iqama_prof = g("المهنة في الإقامة", "What is the occupation listed on your Iqama", "What is the occupation listed on your Iqama?", "Iqama Profession")
        iqama_rem = g("المدة المتبقية في الإقامة", "If the Iqama is valid, how many months are left?", "If the Iqama is valid, how many months are left", "Iqama Remaining")
        transfers = g("عدد مرات نقل الكفالة", "How many times did you transfer your sponsorship", "How many times did you transfer your sponsorship?", "Transfer Count")

        # -- 2. Local Arabic localization (no network calls) --
        is_ar = (lang == "ar")
        try:
            from src.core.arabic_l10n import to_arabic_value as _summary_to_ar_value
        except ImportError:
            try:
                from core.arabic_l10n import to_arabic_value as _summary_to_ar_value
            except Exception:
                _summary_to_ar_value = None

        def to_arabic(val, label=None):
            """Localize a summary value to clean Arabic without network calls."""
            if not val or not is_ar:
                return val
            text = str(val).strip()
            # 0. Bare number (Western or Arabic-Indic digits) -> years of experience
            try:
                _digit_map = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
                tmp_digits = text.strip().translate(_digit_map)
            except Exception:
                tmp_digits = text.strip()
            _m_bare = _re.match(r'^(\d+)\s*$', tmp_digits)
            if _m_bare:
                n = _m_bare.group(1)
                try:
                    if int(n) > 200:
                        return n  # likely a year/id, not experience
                except Exception:
                    pass
                if n == "1":
                    return "1 سنة"
                elif n == "2":
                    return "2 سنوات"
                else:
                    return f"{n} سنوات"
            if not _re.search(r'[a-zA-Z]', text):
                return text
            low = text.lower()
            # 1. Arabic proficiency phrases
            prof_match = _re.search(r'speak\s*arabic|arabic.*speak', low)
            if prof_match or ('arabic' in low and 'speak' in low):
                if _re.search(r'fluent|very\s*well', low):
                    return "يتحدث العربية بطلاقة"
                elif _re.search(r'middle|moderate|so\s*so|average|intermed', low):
                    return "يتحدث العربية بشكل متوسط"
                elif _re.search(r'little|basic|simple|small', low):
                    return "يتحدث العربية قليلاً"
                elif _re.search(r"don't|do\s*not", low):
                    return "لا يتحدث العربية"
                elif _re.search(r'good', low):
                    return "يتحدث العربية بشكل جيد"
                else:
                    return "يتحدث العربية"
            # 2. Numeric experience pattern (strict + tolerant)
            cleaned = text.strip().replace("'s", "").replace("'", "")
            try:
                cleaned = cleaned.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
            except Exception:
                pass
            m = _re.match(r'^(\d+)\s*x?\s*(years?|months?)?(\s*experience|\s*experiance)?$', cleaned, _re.IGNORECASE)
            if m:
                n = m.group(1)
                unit = m.group(2)
                if not unit:
                    try:
                        if int(n) > 200:
                            return n
                    except Exception:
                        pass
                    if n == "1":
                        return "1 سنة"
                    elif n == "2":
                        return "2 سنوات"
                    return f"{n} سنوات"
                u = "سنوات" if "year" in unit.lower() else "أشهر"
                if n == "1":
                    u = "سنة" if "year" in unit.lower() else "شهر"
                elif n == "2" and "year" in unit.lower():
                    u = "سنوات"
                return f"{n} {u}"
            # 2b. Loose: number + year/month/experience words anywhere ("5 years experience", "3 years of work", ...)
            low_c = cleaned.lower()
            m2 = _re.search(r'(\d+)', cleaned)
            if m2 and ('year' in low_c or 'month' in low_c or 'exper' in low_c):
                n = m2.group(1)
                if 'month' in low_c:
                    u = "شهر" if n == "1" else "أشهر"
                else:
                    if n == "1":
                        u = "سنة"
                    elif n == "2":
                        u = "سنوات"
                    else:
                        u = "سنوات"
                return f"{n} {u}"
            # 3. Local EN->AR dictionary and bilingual value cleanup
            if callable(_summary_to_ar_value):
                try:
                    localized = _summary_to_ar_value(text, label=label)
                    if localized:
                        return localized
                except Exception:
                    pass
            return text

        # -- UI Strings --
        msg_warning = "⚠️ لا توجد بيانات كافية لإنشاء ملخص." if is_ar else "⚠️ Not enough professional data found for summary."
        msg_success = "📝 **الملخص جاهز!** يمكنك نسخه الآن." if is_ar else "📝 **Summary Ready!** You can copy it now."
        title = "🚀 **ملف كفاءة مهنية مرشحة للعمل** 🚀" if is_ar else "🚀 **Professional Candidate Profile** 🚀"
        sep = "━━━━━━━━━━━━━━━━━━━━━━━━"
        sec_overview = "✨ **نظرة عامة على الملف الشخصي:**" if is_ar else "✨ **Profile Overview:**"
        lbl_name = "👤 **الاسم الكامل:**" if is_ar else "👤 **Full Name:**"
        lbl_nat = "🌍 **الجنسية:**" if is_ar else "🌍 **Nationality:**"
        lbl_age = "🎂 **العمر:**" if is_ar else "🎂 **Age:**"
        lbl_gen = "🚻 **الجنس:**" if is_ar else "🚻 **Gender:**"
        sec_quals = "💼 **المؤهلات المهنية والخبرات:**" if is_ar else "💼 **Professional Qualifications:**"
        lbl_job = "🎯 **المسمى الوظيفي المستهدف:**" if is_ar else "🎯 **Targeted Job Title:**"
        lbl_exp = "⚖️ **الخبرة النوعية:**" if is_ar else "⚖️ **Field Experience:**"
        lbl_skills = "🛠️ **المهارات المتعددة:**" if is_ar else "🛠️ **Diverse Skills:**"
        lbl_exp_other = "📚 **الخبرة (أخرى):**" if is_ar else "📚 **Other Experience:**"
        lbl_iqama_p = "🆔 **المهنة الرسمية (الإقامة):**" if is_ar else "🆔 **Official Profession (Iqama):**"
        sec_ready = "⚡ **التواجد والقانونية (جاهزية النقل):**" if is_ar else "⚡ **Legal & Readiness (Transfer):**"
        lbl_trans = "🔄 **سجل نقل الكفالة:**" if is_ar else "🔄 **Transfer History:**"
        lbl_lang = "🗣️ **إتقان اللغة العربية:**" if is_ar else "🗣️ **Arabic Proficiency:**"
        lbl_rem = "⏳ **صلاحية الإقامة:**" if is_ar else "⏳ **Iqama Validity:**"
        lbl_card = "🪪 **كرت البلدية:**" if is_ar else "🪪 **Baladiya Card:**"
        val_months = "شهراً" if is_ar else "Months"
        val_years = "عاماً" if is_ar else "Years old"
        val_card_status = "متوفر وساري" if is_ar else "Available and Valid"
        footer = "💡 *تم مراجعة هذا الملف بدقة لضمان الجودة.*" if is_ar else "💡 *This profile has been verified for quality assurance.*"

        # -- Check for basic data --
        if not any([job, exp, nat]):
            d = 'rtl' if is_ar else 'ltr'
            a = 'right' if is_ar else 'left'
            st.markdown(f"<div style='direction:{d};text-align:{a};'>", unsafe_allow_html=True)
            st.warning(msg_warning)
            st.markdown("</div>", unsafe_allow_html=True)
            return

        # -- Build Summary --
        summary = f"{title}\n{sep}\n\n"
        summary += f"{sec_overview}\n"
        if name: summary += f"{lbl_name} {name}\n"
        if nat: summary += f"{lbl_nat} {to_arabic(nat, 'الجنسية')}\n"
        if age: summary += f"{lbl_age} {age} {val_years}\n"
        if gen: summary += f"{lbl_gen} {to_arabic(gen, 'الجنس')}\n\n"
        summary += f"{sec_quals}\n"
        if job: summary += f"{lbl_job} {to_arabic(job, 'الوظيفة')}\n"
        if exp: summary += f"{lbl_exp} {to_arabic(exp, 'الخبرة')}\n"
        if skills: summary += f"{lbl_skills} {to_arabic(skills, 'مهارات أخرى')}\n"
        if exp_other: summary += f"{lbl_exp_other} {to_arabic(exp_other, 'الخبرة (أخرى)')}\n"
        if iqama_prof: summary += f"{lbl_iqama_p} {to_arabic(iqama_prof, 'المهنة في الإقامة')}\n\n"
        summary += f"{sec_ready}\n"
        if transfers: summary += f"{lbl_trans} {to_arabic(transfers, 'عدد مرات نقل الكفالة')}\n"
        if ar_lang_val: summary += f"{lbl_lang} {to_arabic(ar_lang_val, 'هل تتحدث العربية؟')}\n"
        if iqama_rem: summary += f"{lbl_rem} {iqama_rem} {val_months}\n"
        if "yes" in card.lower() or "نعم" in card.lower() or "ساري" in card.lower():
            v_info = f" ({card_val} {val_months})" if card_val else ""
            summary += f"{lbl_card} {val_card_status}{v_info}\n"
        summary += f"\n{sep}\n{footer}"

        # -- UI Display --
        d = 'rtl' if is_ar else 'ltr'
        a = 'right' if is_ar else 'left'
        st.markdown(f"<div style='direction:{d};text-align:{a};'>", unsafe_allow_html=True)
        st.success(msg_success)
        st.code(summary, language="markdown")
        st.markdown("</div>", unsafe_allow_html=True)
        if st.button("✖️ " + ("إغلاق النافذة" if is_ar else "Close window"),
                      key=f"close_summary_{key_prefix}_{worker_id}"):
            st.session_state["active_dlg"] = None
            st.rerun()

    # === Full Worker Information Modal & Button === #
    def luxury_modal_dialog(title):
        try:
            return st.dialog(title, width="large")
        except TypeError:
            return st.dialog(title)

    @luxury_modal_dialog("📋 " + (t('full_worker_info_title', lang) if lang == 'ar' else "Complete Registered Worker Data"))
    def show_worker_full_info_modal():
        is_ar = (lang == 'ar')
        d = 'rtl' if is_ar else 'ltr'
        a = 'right' if is_ar else 'left'

        # 1. Fetch complete worker data directly from the DB / worker_row
        if isinstance(worker_row, pd.DataFrame):
            w_series = worker_row.iloc[0]
        elif isinstance(worker_row, pd.Series):
            w_series = worker_row
        elif isinstance(worker_row, dict):
            w_series = pd.Series(worker_row)
        else:
            w_series = pd.Series(dict(worker_row))

        full_data = w_series.to_dict()

        # Enhance with complete database record if DBClient is connected
        try:
            if hasattr(st.session_state, 'db') and st.session_state.db is not None:
                db_df = st.session_state.db.fetch_data()
                if db_df is not None and not db_df.empty:
                    sheet_row = full_data.get('__sheet_row', full_data.get('__sheet_row_backup'))
                    matched_db_row = None
                    if sheet_row and '__sheet_row' in db_df.columns:
                        m = db_df[db_df['__sheet_row'] == sheet_row]
                        if not m.empty: matched_db_row = m.iloc[0]
                    if matched_db_row is None and sheet_row and '__sheet_row_backup' in db_df.columns:
                        m = db_df[db_df['__sheet_row_backup'] == sheet_row]
                        if not m.empty: matched_db_row = m.iloc[0]
                    if matched_db_row is None and worker_name and worker_name != "Worker":
                        for nk in ["Full Name:", "الاسم الكامل", "Name", "الاسم"]:
                            if nk in db_df.columns:
                                m = db_df[db_df[nk].astype(str).str.strip() == str(worker_name).strip()]
                                if not m.empty:
                                    matched_db_row = m.iloc[0]
                                    break
                    if matched_db_row is not None:
                        db_dict = matched_db_row.to_dict()
                        for k, v in full_data.items():
                            if k not in db_dict or pd.isna(db_dict[k]) or str(db_dict[k]).strip() == "":
                                if pd.notnull(v) and str(v).strip() != "":
                                    db_dict[k] = v
                        full_data = db_dict
        except Exception:
            pass

        # 2. Filter out internal system columns and format fields
        raw_fields = []
        for col_name in full_data.keys():
            col_str = str(col_name).strip()
            if not col_str or col_str.startswith('__') or col_str.startswith('🚩_') or col_str.lower().startswith('unnamed:'):
                continue

            # Remove "كيف عرفت عنا؟" / "How did you know us?"
            _c_low = col_str.lower()
            if any(kw in _c_low for kw in ["كيف عرفت عنا", "how did you know", "how did you hear"]):
                continue

            raw_val = full_data.get(col_name)
            if raw_val is None or pd.isna(raw_val):
                clean_val = ""
            elif isinstance(raw_val, float) and raw_val.is_integer():
                clean_val = str(int(raw_val))
            else:
                clean_val = str(raw_val).strip()
                if clean_val.lower() in ["nan", "none", "null", "<na>", "nat"]:
                    clean_val = ""

            # Remove trailing time if datetime date only
            if clean_val.endswith(" 00:00:00"):
                clean_val = clean_val.replace(" 00:00:00", "")

            # Translation of value (for Arabic UI)
            if is_ar and clean_val:
                clean_val = t_val(clean_val, 'ar', col_str)

            # Translation of column header
            trans_label = t_col(col_str, lang) if is_ar else col_str

            is_empty_val = (clean_val == "" or clean_val in ["---", "-"])
            is_url_val = (clean_val.startswith("http://") or clean_val.startswith("https://") or "drive.google.com" in clean_val)

            raw_fields.append({
                "col_key": col_str,
                "label": trans_label,
                "orig_label": col_str,
                "value": clean_val,
                "is_empty": is_empty_val,
                "is_url": is_url_val
            })

        if not raw_fields:
            st.warning("⚠️ لا توجد بيانات مسجلة لهذا العامل في قاعدة البيانات." if is_ar else "⚠️ No recorded data found for this worker.")
            return

        # 2b. Per-worker hide/delete (display only — does NOT touch Google Sheet)
        # Each Q&A box (card) can be removed for THIS worker only via 🗑️ button.
        # Hidden items are excluded from cards/table/copy/print/PNG but stay in the Sheet.
        import hashlib as _hl_del
        _hide_key = f"deleted_fields_{key_prefix}_{worker_id}"
        if _hide_key not in st.session_state:
            st.session_state[_hide_key] = set()
        _deleted_keys = st.session_state[_hide_key]
        # Clean stale keys (e.g. sheet headers changed)
        _all_keys = {f["col_key"] for f in raw_fields}
        _stale = {k for k in _deleted_keys if k not in _all_keys}
        if _stale:
            _deleted_keys = {k for k in _deleted_keys if k in _all_keys}
            st.session_state[_hide_key] = _deleted_keys
        _deleted_list = [f for f in raw_fields if f["col_key"] in _deleted_keys]
        visible_fields = [f for f in raw_fields if f["col_key"] not in _deleted_keys]

        def _fld_uid(_col_key):
            try:
                return _hl_del.md5(str(_col_key).encode("utf-8")).hexdigest()[:10]
            except Exception:
                return str(abs(hash(str(_col_key))))[:10]

        # 3. Categorize fields into logical sections while ensuring 100% inclusion
        def classify_field(item):
            t_str = f"{item['orig_label']} {item['label']}".lower()
            if any(w in t_str for w in ["name", "اسم", "nationality", "جنسية", "age", "عمر", "gender", "جنس", "social", "marital", "متزوج", "religion", "ديانة", "عائلة", "أطفال", "children"]):
                return "personal"
            if any(w in t_str for w in ["job", "وظيفة", "profession", "occupation", "مهنة", "experience", "خبرة", "skill", "مهارة", "speak", "arabic", "عربية", "لغة", "qualification", "مؤهل"]):
                return "quals"
            if any(w in t_str for w in ["iqama", "إقامة", "sponsor", "كفالة", "كفيل", "transfer", "نقل", "baladiya", "بلدية", "card", "كرت", "huroob", "هروب", "obligation", "التزام", "contract", "عقد"]):
                return "legal"
            if any(w in t_str for w in ["city", "مدينة", "area", "حي", "منطقة", "location", "موقع", "phone", "جوال", "هاتف", "mobile", "outside", "خارج", "immediately", "فوراً", "ready", "جاهز", "working now", "تعمل حالياً"]):
                return "contact"
            return "other"

        sections_def = [
            ("personal", "👤 البيانات الشخصية والأساسية" if is_ar else "👤 Personal & Basic Information"),
            ("quals", "💼 المؤهلات والمهنة والخبرات" if is_ar else "💼 Qualifications & Experience"),
            ("legal", "🆔 الإقامة والجاهزية ونقل الكفالة" if is_ar else "🆔 Iqama, Legal & Sponsorship"),
            ("contact", "📍 الموقع والتواصل والجاهزية" if is_ar else "📍 Location, Contact & Availability"),
            ("other", "📋 بيانات وحقول مسجلة أخرى" if is_ar else "📋 Other Recorded Data Fields")
        ]

        # 4. Header Bar with Worker Name and Counts
        total_fields_count = len(visible_fields)
        filled_count = len([f for f in visible_fields if not f["is_empty"]])
        empty_count = total_fields_count - filled_count

        empty_badge_html = f"<span style='background: rgba(255, 255, 255, 0.08); color: #BBB; border: 1px solid rgba(255, 255, 255, 0.18); padding: 4px 12px; border-radius: 20px; font-size: 0.85rem; font-weight: 600;'>{'⚪ غير مسجل:' if is_ar else 'Empty:'} {empty_count}</span>" if empty_count > 0 else ""
        header_banner_html = (
            f"<div style='direction: {d}; text-align: {a}; margin-bottom: 20px; "
            f"background: linear-gradient(135deg, rgba(212, 175, 55, 0.15) 0%, rgba(20, 20, 20, 0.85) 100%); "
            f"border: 1px solid rgba(212, 175, 55, 0.35); border-radius: 16px; padding: 18px 22px; "
            f"box-shadow: 0 10px 25px rgba(0,0,0,0.5);'>"
            f"<div style='display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;'>"
            f"<h3 style='color: #D4AF37; margin: 0; font-family: Cinzel, Cairo, serif; font-size: 1.4rem; letter-spacing: 1px;'>"
            f"👤 {worker_name}"
            f"</h3>"
            f"<div style='display: flex; gap: 10px; flex-wrap: wrap;'>"
            f"<span style='background: rgba(212, 175, 55, 0.2); color: #D4AF37; border: 1px solid rgba(212, 175, 55, 0.4); padding: 4px 12px; border-radius: 20px; font-size: 0.85rem; font-weight: 600;'>"
            f"{'📊 إجمالي الحقول:' if is_ar else 'Total Fields:'} {total_fields_count}"
            f"</span>"
            f"<span style='background: rgba(0, 255, 65, 0.15); color: #00FF41; border: 1px solid rgba(0, 255, 65, 0.3); padding: 4px 12px; border-radius: 20px; font-size: 0.85rem; font-weight: 600;'>"
            f"{'✅ مسجل:' if is_ar else 'Filled:'} {filled_count}"
            f"</span>"
            f"{empty_badge_html}"
            f"</div>"
            f"</div>"
            f"</div>"
        )
        st.html(header_banner_html)

        # Explicit close (use it instead of X so the dialog state resets;
        # closing restores hidden Q&A automatically on next open).
        if st.button("✖️ " + ("إغلاق النافذة" if is_ar else "Close window"),
                      key=f"close_full_info_{key_prefix}_{worker_id}"):
            st.session_state[_hide_key] = set()
            st.session_state["active_dlg"] = None
            st.rerun()

        # 5. Quick Live Search inside Modal
        filter_query = st.text_input(
            "🔍 " + ("بحث سريع في الحقول..." if is_ar else "Quick search in fields..."),
            key=f"search_full_info_{key_prefix}_{worker_id}",
            placeholder="اكتب اسم الحقل أو القيمة للتصفية..." if is_ar else "Type to filter by field name or value..."
        )

        display_fields = visible_fields
        if filter_query and filter_query.strip():
            fq = filter_query.strip().lower()
            display_fields = [
                f for f in visible_fields 
                if fq in f["label"].lower() or fq in f["orig_label"].lower() or fq in f["value"].lower()
            ]

        # 5b. Deleted-items manager (restore) — per worker only
        if _deleted_list:
            with st.expander(
                f"🗑️ {'أسئلة محذوفة من العرض' if is_ar else 'Hidden questions'} ({len(_deleted_list)}) — "
                + ("استرجاع" if is_ar else "restore"), expanded=False
            ):
                st.caption(
                    (("هذه الأسئلة مخفية مؤقتاً من العرض والطباعة والصورة لهذا العامل فقط، وبياناتها ما زالت محفوظة في الشيت. "
                       "عند إغلاق النافذة وإعادة فتحها من البحث أو أي مكان آخر ستعود تلقائياً.") if is_ar
                     else "These questions are temporarily hidden from view/print/image for this worker only. Data stays in the Sheet. Close and reopen to restore them automatically.")
                )
                for _df in _deleted_list:
                    _duid = _fld_uid(_df["col_key"])
                    _c1, _c2 = st.columns([4, 1])
                    with _c1:
                        st.write(f"• **{_df['label']}** — {_df['value'][:60] if _df['value'] else ('غير مسجل' if is_ar else 'Not recorded')}")
                    with _c2:
                        if st.button("↩️ " + ("استرجاع" if is_ar else "Restore"),
                                     key=f"restore_{key_prefix}_{worker_id}_{_duid}"):
                            st.session_state[_hide_key].discard(_df["col_key"])
                            st.rerun()
                if st.button("↩️ " + ("استرجاع الكل" if is_ar else "Restore all"),
                             key=f"restore_all_{key_prefix}_{worker_id}"):
                    st.session_state[_hide_key] = set()
                    st.rerun()

        # 6. Presentation Tabs
        tab_cards, tab_table, tab_copy, tab_print = st.tabs([
            "🗂️ " + ("عرض البطاقات المنظمة" if is_ar else "Categorized Cards"),
            "📊 " + ("جدول البيانات الكامل" if is_ar else "Full Data Table"),
            "📄 " + ("نص شامل للنسخ" if is_ar else "Copyable Text Report"),
            "🖨️ " + ("طباعة / حفظ صورة" if is_ar else "Print / Save Image")
        ])

        with tab_cards:
            for sec_key, sec_title in sections_def:
                sec_items = [item for item in display_fields if classify_field(item) == sec_key]
                if not sec_items:
                    continue
                
                sec_hdr_html = (
                    f"<div style='margin: 20px 0 10px 0; padding-bottom: 6px; border-bottom: 1px solid rgba(212, 175, 55, 0.3); direction: {d}; text-align: {a};'>"
                    f"<span style='color: #D4AF37; font-size: 1.1rem; font-weight: 700; font-family: Cairo, sans-serif;'>"
                    f"{sec_title} ({len(sec_items)})"
                    f"</span>"
                    f"</div>"
                )
                st.html(sec_hdr_html)

                col1, col2 = st.columns(2)
                for idx_item, item in enumerate(sec_items):
                    col_target = col1 if (idx_item % 2 == 0) else col2
                    with col_target:
                        v_str = item["value"]
                        orig_lbl = item["orig_label"]
                        lbl = item["label"]
                        col_key_lower = orig_lbl.lower()

                        # ── Detect field type ──────────────────────────────
                        _col_all = f"{orig_lbl} {lbl}".lower()
                        _v_low = v_str.lower().strip()

                        _is_nat_field = any(kw in _col_all for kw in [
                            "nationality", "الجنسية", "جنسية", "national"
                        ])
                        _is_gender_field = (
                            any(kw in _col_all for kw in ["gender", "النوع", "نوع الجنس", "sex"])
                            or (_col_all.strip() in ["الجنس", "جنس", "gender"])
                            or ("الجنس" in _col_all and not _is_nat_field)
                        ) and not _is_nat_field

                        # 1. الوظيفة المطلوبة (برتقالي #FFA500)
                        _is_job_field = any(kw in _col_all for kw in [
                            "الوظيفة المطلوبة", "which job", "job requested", "الوظيفة المستهدفة"
                        ]) and not any(kw in _col_all for kw in ["المهنة في الإقامة", "مهارات"])

                        # 2. مهارات أخرى (برتقالي #FFA500)
                        _is_skills_field = any(kw in _col_all for kw in [
                            "مهارات أخرى", "مهارات اخرى", "what other jobs", "other skills"
                        ]) or (_col_all.strip() == "مهارات")

                        # 3. المهنة في الإقامة (برتقالي #FFA500)
                        _is_iqama_prof_field = any(kw in _col_all for kw in [
                            "المهنة في الإقامة", "المهنة في الاقامة", "occupation listed on your iqama", "iqama profession", "مهنة الإقامة"
                        ])

                        # 4. هل العقد منتهي؟ وتاريخ انتهاء العقد (منتهي = أخضر #00FF66 / غير منتهي = أحمر #FF3333)
                        _is_contract_field = any(kw in _col_all for kw in [
                            "تاريخ انتهاء العقد", "contract end date", "انتهاء العقد", "هل العقد منتهي", "حالة العقد", "contract status", "contract end"
                        ])

                        # 5. التزامات مالية للكفيل السابق (نعم = أحمر #FF3333)
                        _is_fin_obl_field = any(kw in _col_all for kw in [
                            "التزامات مالية", "financial obligations", "الكفيل السابق"
                        ]) and "نقل" not in _col_all

                        # 6. بلاغ هروب (نعم = أحمر #FF3333)
                        _is_huroob_field = any(kw in _col_all for kw in [
                            "بلاغ هروب", "huroob", "هروب"
                        ]) and "مدة" not in _col_all and "duration" not in _col_all

                        # 7. هل يقبل الكفيل النقل (نعم = أخضر #00FF66 / لا أو لااعرف = أحمر #FF3333)
                        _is_transfer_accept_field = any(kw in _col_all for kw in [
                            "يقبل الكفيل", "accept to transfer", "يقبل النقل"
                        ]) or (("transfer" in _col_all or "نقل" in _col_all) and any(kw in _col_all for kw in ["accept", "يقبل", "employer", "كفيل"]) and "عدد" not in _col_all and "times" not in _col_all)

                        # 8. عدد مرات نقل الكفالة (First time = أخضر #00FF66)
                        _is_transfer_count_field = any(kw in _col_all for kw in [
                            "عدد مرات نقل", "times did you transfer", "transfer count", "مرات نقل الكفالة"
                        ])

                        # 9. هل الإقامة سارية؟ (لا = أحمر #FF3333 / نعم = أخضر #00FF66)
                        _is_iqama_valid_field = any(kw in _col_all for kw in [
                            "هل الإقامة سارية", "هل الاقامة سارية", "الإقامة سارية", "الاقامة سارية",
                            "iqama valid", "is your iqama valid", "your iqama valid", "is the iqama valid"
                        ]) and not any(kw in _col_all for kw in [
                            "مدة", "متى", "مهنة", "how many", "when", "occupation", "remaining", "left", "expired", "متبقية"
                        ])

                        # 10. مدة انتهاء الإقامة (أحمر #FF3333)
                        _is_iqama_expired_duration_field = any(kw in _col_all for kw in [
                            "مدة انتهاء الإقامة", "مدة انتهاء الاقامة", "انتهاء الإقامة", "انتهاء الاقامة",
                            "iqama expired", "if the iqama expired"
                        ]) and not any(kw in _col_all for kw in [
                            "عقد", "contract", "متبقية", "remaining", "left", "baladiya", "بلدية", "هل الإقامة سارية", "هل الاقامة سارية", "iqama valid"
                        ])

                        # 11. هل تعمل حالياً؟ (لا = أخضر #00FF66)
                        _is_working_now_field = any(kw in _col_all for kw in [
                            "تعمل حالياً", "تعمل حاليا", "يعمل حالياً", "يعمل حاليا", "العمل حالياً", "العمل حاليا",
                            "working now", "currently working", "are you working"
                        ])

                        # 12. هل يمكنك العمل خارج مدينتك؟ (نعم = أخضر #00FF66)
                        _is_work_outside_field = any(kw in _col_all for kw in [
                            "خارج مدينتك", "خارج المدينة", "outside your city", "outside city", "work outside"
                        ])

                        # ── Gender: bathroom-door icons (🚹 blue / 🚺 pink) ──
                        _gender_prefix = ""
                        if _is_gender_field and v_str and not _is_nat_field:
                            _is_female = (
                                _v_low in ["f", "female", "أنثى", "انثى", "اناث", "أناث", "نساء", "بنت", "girl", "woman", "lady"]
                                or any(w in _v_low for w in ["female", "أنثى", "انثى", "اناث", "أناث", "امرأة", "امراة"])
                            )
                            _is_male = (
                                not _is_female and (
                                    _v_low in ["m", "male", "ذكر", "رجل", "رجال", "ولد", "boy", "man"]
                                    or any(w in _v_low for w in ["male", "ذكر", "رجل"])
                                )
                            )
                            if _is_female:
                                _gender_prefix = (
                                    "<span style='display:inline-flex; align-items:center; gap:8px; "
                                    "background: rgba(255, 77, 141, 0.18); color: #FF4D8D; "
                                    "border: 1px solid rgba(255, 77, 141, 0.55); "
                                    "border-radius: 20px; padding: 3px 14px 3px 10px; font-size: 1rem; font-weight: 700; "
                                    "margin-left: 6px;'>"
                                    "<span style='font-size: 1.6rem; line-height: 1;'>🚺</span> أنثى</span>"
                                )
                            elif _is_male:
                                _gender_prefix = (
                                    "<span style='display:inline-flex; align-items:center; gap:8px; "
                                    "background: rgba(33, 150, 243, 0.18); color: #2196F3; "
                                    "border: 1px solid rgba(33, 150, 243, 0.55); "
                                    "border-radius: 20px; padding: 3px 14px 3px 10px; font-size: 1rem; font-weight: 700; "
                                    "margin-left: 6px;'>"
                                    "<span style='font-size: 1.6rem; line-height: 1;'>🚹</span> ذكر</span>"
                                )

                        # ── Nationality: country name + flag image (works on Windows) ──
                        _nat_flag = ""
                        _nat_flag_url = ""
                        _nat_country_name = ""
                        if _is_nat_field and v_str and not item["is_empty"]:
                            try:
                                _nat_code = _get_nationality_code(v_str)
                                if not _nat_code and len(_v_low) == 2 and _v_low in COUNTRY_NAMES_DISPLAY:
                                    _nat_code = _v_low
                                if _nat_code:
                                    _nat_code = _nat_code.strip().lower()
                                    _nat_flag = _country_code_to_emoji(_nat_code)
                                    try:
                                        _nat_flag_url = _get_flag_url_cached(v_str) or f"https://cdn.jsdelivr.net/gh/lipis/flag-icons@7.2.0/flags/4x3/{_nat_code}.svg"
                                    except Exception:
                                        _nat_flag_url = f"https://cdn.jsdelivr.net/gh/lipis/flag-icons@7.2.0/flags/4x3/{_nat_code}.svg"
                                    _c_disp = get_country_display_name(_nat_code, 'ar' if is_ar else 'en')
                                    _nat_country_name = _c_disp if _c_disp else v_str
                                else:
                                    _nat_country_name = v_str
                            except Exception:
                                _nat_country_name = v_str

                        # ── Build val_html ─────────────────────────────────
                        if item["is_empty"]:
                            val_html = f"<span style='color: rgba(255,255,255,0.35); font-style: italic;'>{'غير مسجل' if is_ar else 'Not recorded'}</span>"
                        elif item["is_url"]:
                            link_lbl = "فتح رابط السيرة الذاتية" if ("cv" in orig_lbl.lower() or "سيرة" in orig_lbl.lower()) else ("فتح الرابط المرفق" if is_ar else "Open Link")
                            val_html = f"<a href='{v_str}' target='_blank' style='color: #00FF66; text-decoration: underline; font-weight: 600;'>🔗 {link_lbl}</a>"
                        elif _is_nat_field:
                            _disp_name = _nat_country_name if _nat_country_name else v_str
                            if _nat_flag_url:
                                val_html = (
                                    f"<span style='display:inline-flex; align-items:center; gap:8px;'>"
                                    f"<img src='{_nat_flag_url}' style='width:32px; height:22px; object-fit:cover; "
                                    f"border-radius:4px; box-shadow:0 1px 4px rgba(0,0,0,0.5); "
                                    f"border:1px solid rgba(255,255,255,0.25); vertical-align:middle;' />"
                                    f"<span style='color: #FFFFFF; font-weight: 600;'>{_disp_name}</span>"
                                    f"</span>"
                                )
                            elif _nat_flag:
                                val_html = (
                                    f"<span style='display:inline-flex; align-items:center; gap:8px;'>"
                                    f"<span style='color: #FFFFFF; font-weight: 600;'>{_disp_name}</span>"
                                    f"<span style='font-size: 1.4rem; line-height: 1;'>{_nat_flag}</span>"
                                    f"</span>"
                                )
                            else:
                                val_html = f"<span style='color: #FFFFFF; font-weight: 600;'>{_disp_name}</span>"
                        elif _is_gender_field and _gender_prefix:
                            val_html = _gender_prefix
                        elif _is_iqama_valid_field:
                            # هل الإقامة سارية؟ لا = أحمر #FF3333 / نعم = أخضر #00FF66
                            if any(kw in _v_low for kw in ["no", "لا", "false", "n", "غير سارية", "منتهية", "expired", "not valid"]):
                                val_html = f"<span style='color: #FF3333; font-weight: 700;'>{v_str}</span>"
                            elif any(kw in _v_low for kw in ["yes", "نعم", "true", "y", "سارية", "valid"]):
                                val_html = f"<span style='color: #00FF66; font-weight: 700;'>{v_str}</span>"
                            else:
                                val_html = f"<span style='color: #FFFFFF; font-weight: 600;'>{v_str}</span>"
                        elif _is_iqama_expired_duration_field:
                            # مدة انتهاء الإقامة: أي قيمة مسجلة تكون باللون الأحمر #FF3333
                            val_html = f"<span style='color: #FF3333; font-weight: 700;'>{v_str}</span>"
                        elif _is_working_now_field:
                            # هل تعمل حالياً؟ لا = أخضر #00FF66
                            if any(kw in _v_low for kw in ["no", "لا", "false", "n", "لا أعمل", "لا اعمل", "not working", "غير موظف", "عاطل", "عاطلا"]):
                                val_html = f"<span style='color: #00FF66; font-weight: 700;'>{v_str}</span>"
                            else:
                                val_html = f"<span style='color: #FFFFFF; font-weight: 600;'>{v_str}</span>"
                        elif _is_work_outside_field:
                            # هل يمكنك العمل خارج مدينتك؟ نعم = أخضر #00FF66
                            if any(kw in _v_low for kw in ["yes", "نعم", "true", "y", "موافق", "نعم استطيع", "نعم أستطيع", "can work", "willing"]):
                                val_html = f"<span style='color: #00FF66; font-weight: 700;'>{v_str}</span>"
                            else:
                                val_html = f"<span style='color: #FFFFFF; font-weight: 600;'>{v_str}</span>"
                        elif _is_job_field:
                            val_html = f"<span style='color: #FFA500; font-weight: 700;'>{v_str}</span>"
                        elif _is_skills_field:
                            val_html = f"<span style='color: #FFA500; font-weight: 700;'>{v_str}</span>"
                        elif _is_iqama_prof_field:
                            val_html = f"<span style='color: #FFA500; font-weight: 700;'>{v_str}</span>"
                        elif _is_contract_field:
                            # إذا كان منتهي = أخضر #00FF66 / إذا كان غير منتهي = أحمر #FF3333
                            _is_expired = False
                            if any(kw in _v_low for kw in ["منتهي", "expired"]):
                                _is_expired = True
                            elif any(kw in _v_low for kw in ["ساري", "active", "عاجل", "urgent", "غير منتهي"]):
                                _is_expired = False
                            else:
                                try:
                                    dt = pd.to_datetime(v_str, errors='coerce')
                                    if pd.notnull(dt) and dt.date() <= datetime.now().date():
                                        _is_expired = True
                                    else:
                                        _is_expired = False
                                except Exception:
                                    _is_expired = False

                            if _is_expired:
                                val_html = f"<span style='color: #00FF66; font-weight: 700;'>{v_str}</span>"
                            else:
                                val_html = f"<span style='color: #FF3333; font-weight: 700;'>{v_str}</span>"
                        elif _is_fin_obl_field:
                            # التزامات مالية: نعم = أحمر
                            if any(kw in _v_low for kw in ["yes", "نعم", "true", "y"]):
                                val_html = f"<span style='color: #FF3333; font-weight: 700;'>{v_str}</span>"
                            elif any(kw in _v_low for kw in ["no", "لا", "false", "n"]):
                                val_html = f"<span style='color: #00FF66; font-weight: 600;'>{v_str}</span>"
                            else:
                                val_html = f"<span style='color: #FFFFFF; font-weight: 600;'>{v_str}</span>"
                        elif _is_huroob_field:
                            # بلاغ هروب: نعم = أحمر
                            if any(kw in _v_low for kw in ["yes", "نعم", "true", "y"]):
                                val_html = f"<span style='color: #FF3333; font-weight: 700;'>{v_str}</span>"
                            elif any(kw in _v_low for kw in ["no", "لا", "false", "n"]):
                                val_html = f"<span style='color: #00FF66; font-weight: 600;'>{v_str}</span>"
                            else:
                                val_html = f"<span style='color: #FFFFFF; font-weight: 600;'>{v_str}</span>"
                        elif _is_transfer_accept_field:
                            # هل يقبل الكفيل النقل: نعم = أخضر / لا أو لااعرف = أحمر
                            if any(kw in _v_low for kw in ["yes", "نعم", "موافق", "يقبل"]):
                                val_html = f"<span style='color: #00FF66; font-weight: 700;'>{v_str}</span>"
                            elif any(kw in _v_low for kw in ["no", "لا", "رفض", "لااعرف", "لا اعرف", "لا أعرف", "don't know", "dont know", "not sure", "غير معروف"]):
                                val_html = f"<span style='color: #FF3333; font-weight: 700;'>{v_str}</span>"
                            else:
                                val_html = f"<span style='color: #FFFFFF; font-weight: 600;'>{v_str}</span>"
                        elif _is_transfer_count_field:
                            # عدد مرات نقل الكفالة: First time = أخضر
                            if any(kw in _v_low for kw in ["first time", "first", "المرة الأولى", "المرة الاولى", "مرة واحدة", "لم يتم", "never"]):
                                val_html = f"<span style='color: #00FF66; font-weight: 700;'>{v_str}</span>"
                            else:
                                val_html = f"<span style='color: #FFFFFF; font-weight: 600;'>{v_str}</span>"
                        elif any(kw in _v_low for kw in ["عاجل", "urgent", "warning"]):
                            val_html = f"<span style='color: #FF9900; font-weight: 700;'>{v_str}</span>"
                        else:
                            val_html = f"<span style='color: #FFFFFF; font-weight: 600;'>{v_str}</span>"

                        card_html = (
                            f"<div style='background: rgba(24, 24, 24, 0.75); border: 1px solid rgba(212, 175, 55, 0.22); "
                            f"border-right: 4px solid #D4AF37; border-radius: 10px; padding: 10px 14px; margin-bottom: 10px; "
                            f"box-shadow: 0 4px 12px rgba(0,0,0,0.3); direction: {d}; text-align: {a};'>"
                            f"<div style='display: flex; justify-content: space-between; align-items: center; margin-bottom: 4px; flex-wrap: wrap; gap: 4px;'>"
                            f"<span style='color: #D4AF37; font-weight: 700; font-size: 0.88rem;'>{lbl}</span>"
                            f"</div>"
                            f"<div style='font-size: 0.98rem; line-height: 1.4; word-break: break-word;'>"
                            f"{val_html}"
                            f"</div>"
                            f"</div>"
                        )
                        st.html(card_html)
                        if user_has_permission("can_delete"):
                            _fuid = _fld_uid(item["col_key"])
                            if st.button(
                                "🗑️ " + ("حذف هذا السؤال" if is_ar else "Delete this Q&A"),
                                key=f"del_field_{key_prefix}_{worker_id}_{_fuid}",
                                help=("إخفاء مؤقت لهذا العامل فقط — يعود تلقائياً عند إغلاق النافذة وإعادة فتحها (لا يحذف من الشيت)" if is_ar else "Temporary hide for this worker only — restored automatically on close & reopen (kept in Sheet)"),
                            ):
                                st.session_state[_hide_key].add(item["col_key"])
                                flash_toast(
                                    "تم حذف السؤال من العرض بنجاح" if lang == 'ar' else "Q&A removed from view successfully",
                                    "success",
                                )
                                st.rerun()

        with tab_table:
            st.markdown(f"<div style='direction:{d}; text-align:{a};'>", unsafe_allow_html=True)
            table_rows = []
            for idx_f, f in enumerate(display_fields, 1):
                val_display = f["value"] if not f["is_empty"] else ("غير مسجل" if is_ar else "Not recorded")
                # Apply value translation for Arabic
                if is_ar and not f["is_empty"]:
                    val_display = t_val(val_display, 'ar', f["orig_label"])
                _flbl = f"{f['orig_label']} {f['label']}".lower()
                _is_nat_row = not f["is_empty"] and any(kw in _flbl for kw in ["nationality", "الجنسية", "جنسية"])
                _is_gen_row = not f["is_empty"] and (
                    any(kw in _flbl for kw in ["gender", "النوع", "نوع الجنس", "sex"])
                    or (_flbl.strip() in ["الجنس", "جنس", "gender"])
                    or ("الجنس" in _flbl and "الجنسية" not in _flbl and "جنسية" not in _flbl)
                )
                _flag_img = None
                if _is_nat_row:
                    try:
                        n_code = _get_nationality_code(f["value"])
                        if n_code:
                            n_code = n_code.strip().lower()
                            c_name = get_country_display_name(n_code, 'ar' if is_ar else 'en') or f["value"]
                            val_display = c_name
                            try:
                                _flag_img = _get_flag_url_cached(f["value"]) or f"https://cdn.jsdelivr.net/gh/lipis/flag-icons@7.2.0/flags/4x3/{n_code}.svg"
                            except Exception:
                                _flag_img = f"https://cdn.jsdelivr.net/gh/lipis/flag-icons@7.2.0/flags/4x3/{n_code}.svg"
                    except Exception:
                        pass
                if _is_gen_row:
                    _vl = str(val_display).lower().strip()
                    if any(w in _vl for w in ["female", "أنثى", "انثى", "اناث", "أناث", "امرأة", "امراة"]) or _vl in ["f", "أنثى", "انثى"]:
                        val_display = f"🚺 {val_display}"
                    elif any(w in _vl for w in ["male", "ذكر", "رجل"]) or _vl in ["m", "ذكر"]:
                        val_display = f"🚹 {val_display}"
                row_data = {
                    "#" if is_ar else "No": idx_f,
                    "اسم الحقل" if is_ar else "Field Name": f["label"],
                    "القيمة المسجلة" if is_ar else "Recorded Value": val_display,
                    "المسمى في قاعدة البيانات" if is_ar else "Database Header": (f["label"] if is_ar else f["orig_label"])
                }
                if _is_nat_row:
                    row_data["🏳️ العلم" if is_ar else "🏳️ Flag"] = _flag_img
                else:
                    row_data["🏳️ العلم" if is_ar else "🏳️ Flag"] = None
                table_rows.append(row_data)

            df_modal = pd.DataFrame(table_rows)
            try:
                _flag_col = "🏳️ العلم" if is_ar else "🏳️ Flag"
                st.dataframe(
                    df_modal, width='content', hide_index=True,
                    column_config=__apply_pinned_columns(df_modal, {_flag_col: st.column_config.ImageColumn(_flag_col, width="small")})
                )
            except Exception:
                try:
                    st.dataframe(df_modal, width='content', hide_index=True, column_config=__apply_pinned_columns(df_modal))
                except Exception:
                    st.dataframe(df_modal, width='content', hide_index=True)
            st.markdown("</div>", unsafe_allow_html=True)

        with tab_copy:
            st.markdown(f"<div style='direction:{d}; text-align:{a};'>", unsafe_allow_html=True)
            st.info("💡 " + ("يمكنك نسخ كافة البيانات المسجلة بنقرة واحدة باستخدام زر النسخ في الزاوية:" if is_ar else "You can copy all recorded data with one click using the copy icon:"))
            
            sep_line = "━" * 38
            report_lines = [
                f"📋 {'البيانات الكاملة المسجلة للعامل' if is_ar else 'Complete Registered Worker Data'}: {worker_name}",
                sep_line,
                f"📊 {'إجمالي الحقول' if is_ar else 'Total Fields'}: {total_fields_count} | {'المسجلة' if is_ar else 'Filled'}: {filled_count}",
                ""
            ]

            for sec_key, sec_title in sections_def:
                sec_items = [item for item in visible_fields if classify_field(item) == sec_key]
                if not sec_items:
                    continue
                report_lines.append(f"\n{sec_title}:")
                for itm in sec_items:
                    v_clean = itm["value"] if not itm["is_empty"] else ("غير مسجل" if is_ar else "Not recorded")
                    # Apply value translation for Arabic
                    if is_ar and not itm["is_empty"]:
                        v_clean = t_val(v_clean, 'ar', itm["orig_label"])
                    _clbl = f"{itm['orig_label']} {itm['label']}".lower()
                    if not itm["is_empty"] and any(kw in _clbl for kw in ["nationality", "الجنسية", "جنسية"]):
                        try:
                            n_code = _get_nationality_code(itm["value"])
                            if n_code:
                                c_name = get_country_display_name(n_code, 'ar' if is_ar else 'en') or itm["value"]
                                flag_e = _country_code_to_emoji(n_code)
                                v_clean = f"{c_name} {flag_e}"
                        except Exception:
                            pass
                    elif not itm["is_empty"] and (any(kw in _clbl for kw in ["gender", "النوع", "sex"]) or (_clbl.strip() in ["الجنس", "جنس", "gender"]) or ("الجنس" in _clbl and "الجنسية" not in _clbl and "جنسية" not in _clbl)):
                        _vl = str(v_clean).lower().strip()
                        if any(w in _vl for w in ["female", "أنثى", "انثى", "اناث", "أناث", "امرأة", "امراة"]) or _vl in ["f", "أنثى", "انثى"]:
                            v_clean = f"🚺 {v_clean}"
                        elif any(w in _vl for w in ["male", "ذكر", "رجل"]) or _vl in ["m", "ذكر"]:
                            v_clean = f"🚹 {v_clean}"
                    report_lines.append(f"• {itm['label']}: {v_clean}")

            report_lines.append(f"\n{sep_line}")
            report_lines.append("✨ تم الاستخراج من قاعدة بيانات النظام بدقة كاملة." if is_ar else "✨ Extracted from system database with complete fidelity.")
            
            full_text_report = "\n".join(report_lines)
            st.code(full_text_report, language="markdown")
            st.markdown("</div>", unsafe_allow_html=True)

        with tab_print:
            import html as _html_lib
            import re as _re_print
            from datetime import datetime as _dt_print
            _dir = 'rtl' if is_ar else 'ltr'
            _align = 'right' if is_ar else 'left'
            _now_str = _dt_print.now().strftime('%Y-%m-%d %H:%M')
            _safe_name = _re_print.sub(r'[\\/:*?"<>|]', '', str(worker_name)).strip() or 'worker'

            def _fmt_print_val(itm):
                _v = itm["value"] if not itm["is_empty"] else ("غير مسجل" if is_ar else "Not recorded")
                if is_ar and not itm["is_empty"]:
                    try:
                        _v = t_val(_v, 'ar', itm["orig_label"])
                    except Exception:
                        pass
                _cl = f"{itm['orig_label']} {itm['label']}".lower()
                _is_nat = any(kw in _cl for kw in ["nationality", "الجنسية", "جنسية"])
                _is_gen = (any(kw in _cl for kw in ["gender", "النوع", "sex"])
                           or (_cl.strip() in ["الجنس", "جنس", "gender"])
                           or ("الجنس" in _cl and "الجنسية" not in _cl and "جنسية" not in _cl))
                if _is_nat and not itm["is_empty"]:
                    try:
                        _nc = _get_nationality_code(itm["value"])
                        if _nc:
                            _nc = _nc.strip().lower()
                            _cn = get_country_display_name(_nc, 'ar' if is_ar else 'en') or _v
                            _furl = f"https://cdn.jsdelivr.net/gh/lipis/flag-icons@7.2.0/flags/4x3/{_nc}.svg"
                            return f"<span style='font-weight:700;'>{_html_lib.escape(str(_cn))}</span> <img src='{_furl}' style='width:30px;height:20px;object-fit:cover;border:1px solid #ccc;vertical-align:middle;' crossorigin='anonymous' />"
                    except Exception:
                        pass
                if _is_gen and not itm["is_empty"]:
                    _vl = str(_v).lower().strip()
                    if any(w in _vl for w in ["female", "أنثى", "انثى", "اناث", "أناث", "امرأة", "امراة"]) or _vl in ["f", "أنثى", "انثى"]:
                        return "🚺 " + _html_lib.escape(str(_v))
                    if any(w in _vl for w in ["male", "ذكر", "رجل"]) or _vl in ["m", "ذكر"]:
                        return "🚹 " + _html_lib.escape(str(_v))
                return _html_lib.escape(str(_v))

            _print_sections = ""
            for _sec_key, _sec_title in sections_def:
                _sec_items = [item for item in visible_fields if classify_field(item) == _sec_key]
                if not _sec_items:
                    continue
                _rows = ""
                for _it in _sec_items:
                    _rows += (
                        "<tr>"
                        f"<td style='border:1px solid #999;padding:6px 8px;width:32%;font-weight:700;background:#f2f2f2;color:#111;'>{_html_lib.escape(str(_it['label']))}</td>"
                        f"<td style='border:1px solid #999;padding:6px 8px;color:#111;'>{_fmt_print_val(_it)}</td>"
                        "</tr>"
                    )
                _print_sections += (
                    f"<h3 style='background:#111;color:#fff;padding:8px 12px;border-radius:6px;margin:16px 0 8px 0;font-size:15px;'>{_html_lib.escape(str(_sec_title))} ({len(_sec_items)})</h3>"
                    f"<table style='width:100%;border-collapse:collapse;font-size:13px;' dir='{_dir}'>{_rows}</table>"
                )

            _report_inner = (
                f"<div id='worker-print-area' style='background:#fff;color:#111;padding:24px;font-family:Cairo,Arial,sans-serif;' dir='{_dir}'>"
                f"<div style='text-align:center;border:3px double #111;border-radius:10px;padding:14px;margin-bottom:12px;'>"
                f"<div style='font-size:20px;font-weight:900;'>{'البيانات الكاملة المسجلة للعامل' if is_ar else 'Complete Registered Worker Data'}</div>"
                f"<div style='font-size:17px;font-weight:800;margin-top:4px;'>👤 {_html_lib.escape(str(worker_name))}</div>"
                f"<div style='font-size:12px;color:#333;margin-top:6px;'>{'إجمالي الحقول' if is_ar else 'Total'}: {total_fields_count} | {'المسجلة' if is_ar else 'Filled'}: {filled_count} | 📅 {_now_str}</div>"
                f"</div>"
                f"{_print_sections}"
                f"<div style='text-align:center;font-size:11px;color:#555;margin-top:16px;border-top:1px solid #999;padding-top:8px;'>{'تم الاستخراج من قاعدة بيانات النظام بدقة كاملة' if is_ar else 'Extracted from system database with complete fidelity.'}</div>"
                f"</div>"
            )

            _print_css = (
                "body{font-family:Cairo,Arial,sans-serif;background:#fff;color:#111;}"
                "#worker-print-area{max-width:800px;margin:0 auto;}"
                "table{width:100%;border-collapse:collapse;}"
                "img{print-color-adjust:exact;-webkit-print-color-adjust:exact;}"
                "@media print{"
                ".no-print{display:none !important;}"
                "button{display:none !important;}"
                "}"
            )

            _standalone_html = (
                "<!DOCTYPE html><html lang='" + ('ar' if is_ar else 'en') + "' dir='" + _dir + "'><head><meta charset='utf-8'>"
                f"<title>{_html_lib.escape(str(worker_name))}</title>"
                f"<style>{_print_css}</style></head><body>"
                "<div class='no-print' style='text-align:center;padding:12px;'>"
                "<button onclick='window.print()' style='font-size:16px;padding:10px 26px;cursor:pointer;border-radius:8px;border:1px solid #111;background:#111;color:#fff;'>🖨️ " + ('طباعة' if is_ar else 'Print') + "</button>"
                "</div>"
                f"{_report_inner}</body></html>"
            )

            _comp_html = (
                f"<style id='print-styles'>{_print_css}</style>"
                "<div class='no-print' style='margin-bottom:12px;'>"
                "<button onclick='doWorkerPrint()' style='width:100%;font-size:15px;font-weight:800;padding:11px;cursor:pointer;border-radius:10px;border:none;background:linear-gradient(135deg,#D4AF37,#9C7C1E);color:#111;'>🖨️ " + ('طباعة البيانات' if is_ar else 'Print') + "</button>"
                "</div>"
                f"{_report_inner}"
                "<script>"
                "function doWorkerPrint(){"
                "var content=document.getElementById('worker-print-area').outerHTML;"
                "var styles=document.getElementById('print-styles').innerHTML;"
                "var w=window.open('','_blank','width=950,height=750');"
                "if(!w){alert('" + ('يرجى السماح بالنوافذ المنبثقة للطباعة' if is_ar else 'Please allow popups to print') + "');return;}"
                "w.document.write('<html><head><meta charset=\"utf-8\"><title>" + _html_lib.escape(str(worker_name)).replace("'", "\\'") + "</title><style>'+styles+'</style></head><body>'+content+'<scr'+'ipt>window.onload=function(){setTimeout(function(){window.print()},350)}<\\/scr'+'ipt></body></html>');"
                "w.document.close();"
                "}"
                "</script>"
            )
            st.components.v1.html(_comp_html, height=900, scrolling=True)

            # ── Server-side PNG image (ReportLab + PyMuPDF, two-column layout) ──
            def _build_worker_png_bytes():
                import io as _io
                import os as _os
                import fitz
                from reportlab.pdfgen import canvas
                from reportlab.pdfbase import pdfmetrics
                from reportlab.pdfbase.ttfonts import TTFont
                from reportlab.lib.colors import Color
                from reportlab.lib.utils import ImageReader
                import arabic_reshaper as _ar_resh
                from bidi.algorithm import get_display as _bidi_disp
                import re as _rx2
                try:
                    import requests as _rq
                    _has_rq = True
                except Exception:
                    _has_rq = False

                _ar_rx = _rx2.compile(r'[\u0600-\u06FF]')
                _emoji_rx = _rx2.compile('[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]')
                _proj = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fonts')
                _win_fonts = os.path.join(os.environ.get('WINDIR', r'C:\Windows'), 'Fonts')
                # Arabic-capable fonts only: Helvetica (Type1) has no Arabic glyphs and
                # renders every Arabic character as a black square. NotoSansArabic is
                # NOT bundled in fonts/, so fall back to the bundled Arial (Arabic +
                # Latin, tracked in git), then Windows/Linux system fonts.
                _ar_pairs = [
                    (os.path.join(_proj, 'NotoSansArabic-Regular.ttf'), os.path.join(_proj, 'NotoSansArabic-Bold.ttf')),
                    (os.path.join(_proj, 'arial.ttf'), os.path.join(_proj, 'arialbd.ttf')),
                    (os.path.join(_win_fonts, 'arial.ttf'), os.path.join(_win_fonts, 'arialbd.ttf')),
                    (os.path.join(_win_fonts, 'tahoma.ttf'), os.path.join(_win_fonts, 'tahomabd.ttf')),
                    ('/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf', '/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf'),
                    ('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf', '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'),
                ]

                def _reg_font(_name, _path):
                    if _name in pdfmetrics.getRegisteredFontNames():
                        return True
                    if not _path or not os.path.exists(_path):
                        return False
                    try:
                        pdfmetrics.registerFont(TTFont(_name, _path))
                        return True
                    except Exception:
                        return False

                _f_reg, _f_bold = 'Helvetica', 'Helvetica-Bold'
                for _rp, _bp in _ar_pairs:
                    _okr, _okb = _reg_font('ArabicRegular', _rp), _reg_font('ArabicBold', _bp)
                    if _okr or _okb:
                        _f_reg = 'ArabicRegular' if _okr else 'ArabicBold'
                        _f_bold = 'ArabicBold' if _okb else 'ArabicRegular'
                        break
                _l_reg, _l_bold = 'Helvetica', 'Helvetica-Bold'
                for _rp, _bp in _ar_pairs[1:3]:  # bundled / Windows Arial for Latin
                    _okr, _okb = _reg_font('LatinRegular', _rp), _reg_font('LatinBold', _bp)
                    if _okr or _okb:
                        _l_reg = 'LatinRegular' if _okr else 'LatinBold'
                        _l_bold = 'LatinBold' if _okb else 'LatinRegular'
                        break
                if _l_reg == 'Helvetica' and _f_reg != 'Helvetica':
                    # No separate Latin font found; the fonts above also cover Latin.
                    _l_reg, _l_bold = _f_reg, _f_bold

                def _sh(_t):
                    _t = _emoji_rx.sub('', str(_t))
                    if _ar_rx.search(_t):
                        # Count Arabic vs Latin characters to decide if text is predominantly Arabic
                        _ar_count = len(_ar_rx.findall(_t))
                        _lat_count = len(_rx2.findall(r'[A-Za-z]', _t))
                        # Only apply Arabic reshaping + BiDi if Arabic chars significantly outnumber Latin chars
                        # This preserves mixed Arabic/English text (like "محمد Ali" or "CV في الرياض")
                        # Use ratio: Arabic must be at least 60% of all alphabetic chars
                        if _ar_count > 0 and _ar_count / (_ar_count + _lat_count + 1e-6) > 0.6:
                            try:
                                return _bidi_disp(_ar_resh.reshape(_t))
                            except Exception:
                                return _t
                    return _t

                _rtl = bool(is_ar)
                _W, _M = 1440, 40
                _CW = _W - 2 * _M
                _TXTPAD, _VPAD, _CELLGAP = 14, 8, 14
                _CELLW = (_CW - _CELLGAP) // 2
                _LH = 32
                _T_LAB, _S_LAB = (_f_bold, 23) if _rtl else (_l_bold, 23)
                _T_VAL, _S_VAL = (_f_reg, 24) if _rtl else (_l_reg, 24)

                def _sw(_t, _font, _size):
                    try:
                        return pdfmetrics.stringWidth(_sh(_t), _font, _size)
                    except Exception:
                        return len(str(_t)) * (_size * 0.55)

                def _wrap(_t, _font, _size, _maxw):
                    _out, _cur = [], ''
                    for _w in str(_t).split():
                        _cand = (_cur + ' ' + _w).strip()
                        if _sw(_cand, _font, _size) <= _maxw or not _cur:
                            _cur = _cand
                        else:
                            _out.append(_cur)
                            _cur = _w
                    if _cur:
                        _out.append(_cur)
                    return _out or ['']

                def _is_nat(_lbl):
                    _c = str(_lbl).lower()
                    return 'nationality' in _c or '\u0627\u0644\u062c\u0646\u0633\u064a\u0629' in _c or '\u062c\u0646\u0633\u064a\u0629' in _c

                def _is_gen(_lbl):
                    _c = str(_lbl).lower()
                    if 'nationality' in _c or '\u0627\u0644\u062c\u0646\u0633\u064a\u0629' in _c or '\u062c\u0646\u0633\u064a\u0629' in _c:
                        return False
                    return ('gender' in _c or '\u0627\u0644\u0646\u0648\u0639' in _c or 'sex' in _c
                            or _c.strip() in ['\u0627\u0644\u062c\u0646\u0633', 'gender'] or '\u0627\u0644\u062c\u0646\u0633' in _c)

                def _gen_kind(_v):
                    _l = str(_v).lower().strip()
                    if any(w in _l for w in ['female', '\u0623\u0646\u062b\u0649', '\u0627\u0646\u062b\u0649', '\u0627\u0646\u0627\u062b', '\u0623\u0646\u0627\u062b', '\u0627\u0645\u0631\u0623\u0629', '\u0627\u0645\u0631\u0627\u0629']) or _l in ['f', '\u0623\u0646\u062b\u0649', '\u0627\u0646\u062b\u0649']:
                        return 'F'
                    if any(w in _l for w in ['male', '\u0620\u0643\u0631', '\u0631\u062c\u0644']) or _l in ['m', '\u0620\u0643\u0631']:
                        return 'M'
                    return ''

                def _flag_img(_code):
                    if not _has_rq:
                        return None
                    _ck = f'_flg2_{str(_code).lower()}'
                    if _ck in st.session_state:
                        return st.session_state[_ck]
                    _d = None
                    try:
                        _r = _rq.get(f'https://flagcdn.com/w160/{str(_code).lower()}.png', timeout=8)
                        if _r.status_code == 200 and _r.content:
                            _d = _io.BytesIO(_r.content)
                    except Exception:
                        _d = None
                    st.session_state[_ck] = _d
                    return _d

                def _entry_text(_it):
                    if _it['is_empty']:
                        return ('\u063a\u064a\u0631 \u0645\u0633\u062c\u0644' if is_ar else 'Not recorded')
                    _v = str(_it['value'])
                    if is_ar:
                        try:
                            _v = t_val(_v, 'ar', _it['orig_label'])
                        except Exception:
                            pass
                    return _v

                _rows = []
                for _sk, _stitle in sections_def:
                    _items = [it for it in visible_fields if classify_field(it) == _sk]
                    if not _items:
                        continue
                    _rows.append({'t': 'sec', 'title': _stitle, 'n': len(_items)})
                    for _it in _items:
                        _vt = _entry_text(_it)
                        _fk, _gk, _fl = '', '', None
                        if not _it['is_empty']:
                            if _is_nat(_it['label']):
                                try:
                                    _nc = _get_nationality_code(_it['value'])
                                except Exception:
                                    _nc = None
                                if _nc:
                                    _nc = str(_nc).strip().lower()
                                    try:
                                        _vt = get_country_display_name(_nc, 'ar' if is_ar else 'en') or _vt
                                    except Exception:
                                        pass
                                    _fl = _flag_img(_nc)
                            elif _is_gen(_it['label']):
                                _gk = _gen_kind(_vt)
                        _rows.append({'t': 'row', 'label': str(_it['label']), 'val': _vt,
                                      'gen': _gk, 'flag': _fl, 'empty': bool(_it['is_empty'])})

                def _reserve(_en):
                    if _en['gen'] in ('M', 'F'):
                        return 112
                    if _en['flag'] is not None:
                        return 50
                    return 0

                def _plan(_en, _textw):
                    _avail = max(120, _textw - _reserve(_en))
                    _lab = _sh(str(_en['label']).rstrip(':\uff1a').strip() + ':')
                    try:
                        _labw = pdfmetrics.stringWidth(_lab, _T_LAB, _S_LAB)
                    except Exception:
                        _labw = _sw(_lab, _T_LAB, _S_LAB)
                    _vlines = _wrap(_en['val'], _T_VAL, _S_VAL, _avail)
                    if _labw + _sw(_vlines[0], _T_VAL, _S_VAL) <= _avail:
                        return (True, _lab, _labw, _vlines)
                    return (False, _lab, _labw, _vlines)

                def _row_h(_en, _textw):
                    _comb, _lab, _labw, _vlines = _plan(_en, _textw)
                    # Use a safer calculation for height: 
                    # Number of lines * LH + some padding
                    _lines_count = len(_vlines) + (1 if not _comb else 0)
                    _h = max(_lines_count * _LH + _VPAD * 2, 56)
                    return _h
                _layout, _i = [], 0
                while _i < len(_rows):
                    _e = _rows[_i]
                    if _e['t'] == 'sec':
                        _layout.append(_e)
                        _i += 1
                        continue
                    _tw = _CELLW - _TXTPAD * 2
                    if _i + 1 < len(_rows) and _rows[_i + 1]['t'] == 'row':
                        _e2 = _rows[_i + 1]
                        _layout.append({'t': 'pair', 'a': _e, 'b': _e2,
                                        'h': max(_row_h(_e, _tw), _row_h(_e2, _tw))})
                        _i += 2
                    else:
                        _layout.append({'t': 'single', 'a': _e, 'h': _row_h(_e, _CW - _TXTPAD * 2)})
                        _i += 1

                _title = '\u0627\u0644\u0628\u064a\u0627\u0646\u0627\u062a \u0627\u0644\u0643\u0627\u0645\u0644\u0629 \u0627\u0644\u0645\u0633\u062c\u0644\u0629 \u0644\u0644\u0639\u0627\u0645\u0644' if is_ar else 'Complete Registered Worker Data'
                _total_label = '\u0625\u062c\u0645\u0627\u0644\u064a \u0627\u0644\u062d\u0642\u0648\u0644' if is_ar else 'Total'
                _filled_label = '\u0627\u0644\u0645\u0633\u062c\u0644\u0629' if is_ar else 'Filled'
                _meta = f"{_total_label}: {total_fields_count} | {_filled_label}: {filled_count} | {_now_str}"
                _t_lines = _wrap(_title, (_f_bold if _rtl else _l_bold), 34, _CW - 90)
                _n_lines = _wrap(str(worker_name), (_f_bold if _rtl else _l_bold), 30, _CW - 90)
                _m_lines = _wrap(_meta, (_f_reg if _rtl else _l_reg), 21, _CW - 90)

                _head_h = len(_t_lines) * 44 + len(_n_lines) * 40 + len(_m_lines) * 26 + 52
                _H = 30 + _head_h + 22
                for _e in _layout:
                    _H += (54 if _e['t'] == 'sec' else _e['h']) + 8
                _H += 24 + 30 + 66 + 30

                _buf = _io.BytesIO()
                c = canvas.Canvas(_buf, pagesize=(_W, _H))
                _y = _H - 30

                c.setStrokeColor(Color(0, 0, 0))
                c.setLineWidth(3)
                c.roundRect(_M - 8, _y - _head_h, _CW + 16, _head_h, 16, stroke=1, fill=0)
                _ty = _y - 34
                c.setFillColor(Color(0, 0, 0))
                for _ln in _t_lines:
                    c.setFont(_f_bold if _rtl else _l_bold, 34)
                    c.drawCentredString(_W // 2, _ty, _sh(_ln))
                    _ty -= 44
                for _ln in _n_lines:
                    c.setFont(_f_bold if _rtl else _l_bold, 30)
                    c.drawCentredString(_W // 2, _ty, _sh(_ln))
                    _ty -= 40
                c.setFillColor(Color(0.36, 0.36, 0.36))
                for _ln in _m_lines:
                    c.setFont(_f_reg if _rtl else _l_reg, 21)
                    c.drawCentredString(_W // 2, _ty, _sh(_ln))
                    _ty -= 26

                _y -= _head_h + 22

                def _draw_cell(_en, _x0, _x1, _rh, _yy):
                    _x1 = _x1 - _TXTPAD
                    _x0 = _x0 + _TXTPAD
                    _comb, _lab, _labw, _vlines = _plan(_en, (_x1 - _x0) - _reserve(_en))
                    _n = len(_vlines) if _comb else len(_vlines) + 1
                    _cy = _yy + (_rh - _n * _LH) // 2

                    _ix = _x1
                    if _rtl:
                        if _en['gen'] in ('M', 'F'):
                            _col = Color(0.129, 0.588, 0.953) if _en['gen'] == 'M' else Color(0.925, 0.251, 0.478)
                            _g = '\u0630\u0643\u0631' if _en['gen'] == 'M' else '\u0623\u0646\u062b\u0649'
                            c.setFillColor(_col)
                            c.roundRect(_ix - 100, _cy + 2, 100, 28, 14, stroke=0, fill=1)
                            c.setFillColor(Color(1, 1, 1))
                            c.setFont(_f_bold, 18)
                            c.drawCentredString(_ix - 50, _cy + 10, _sh(_g))
                            _ix -= 112
                        elif _en['flag'] is not None:
                            try:
                                c.drawImage(ImageReader(_en['flag']), _ix - 44, _cy + 1, width=44, height=29,
                                            preserveAspectRatio=True, anchor='c', mask='auto')
                                _ix -= 54
                            except Exception:
                                pass
                        c.setFillColor(Color(0.51, 0.51, 0.51) if _en['empty'] else Color(0, 0, 0))
                        c.setFont(_T_LAB, _S_LAB)
                        c.drawRightString(_ix, _cy + 4, _lab)
                        c.setFillColor(Color(0.51, 0.51, 0.51) if _en['empty'] else Color(0, 0, 0))
                        if _comb:
                            c.setFont(_T_VAL, _S_VAL)
                            c.drawRightString(_ix - _labw, _cy + 4, _sh(_vlines[0]))
                            _vy = _cy + _LH + 4
                            for _ln in _vlines[1:]:
                                c.drawRightString(_ix, _vy, _sh(_ln))
                                _vy += _LH
                        else:
                            _vy = _cy + _LH + 4
                            for _ln in _vlines:
                                c.setFont(_T_VAL, _S_VAL)
                                c.drawRightString(_ix, _vy, _sh(_ln))
                                _vy += _LH
                    else:
                        if _en['gen'] in ('M', 'F'):
                            _col = Color(0.129, 0.588, 0.953) if _en['gen'] == 'M' else Color(0.925, 0.251, 0.478)
                            _g = 'Male' if _en['gen'] == 'M' else 'Female'
                            c.setFillColor(_col)
                            c.roundRect(_x0, _cy + 2, 100, 28, 14, stroke=0, fill=1)
                            c.setFillColor(Color(1, 1, 1))
                            c.setFont(_l_bold, 18)
                            c.drawCentredString(_x0 + 50, _cy + 10, _g)
                            _x0 += 112
                        elif _en['flag'] is not None:
                            try:
                                c.drawImage(ImageReader(_en['flag']), _x0, _cy + 1, width=44, height=29,
                                            preserveAspectRatio=True, anchor='c', mask='auto')
                                _x0 += 54
                            except Exception:
                                pass
                        c.setFillColor(Color(0.51, 0.51, 0.51) if _en['empty'] else Color(0, 0, 0))
                        c.setFont(_T_LAB, _S_LAB)
                        c.drawString(_x0, _cy + 4, _lab)
                        c.setFillColor(Color(0.51, 0.51, 0.51) if _en['empty'] else Color(0, 0, 0))
                        if _comb:
                            c.setFont(_T_VAL, _S_VAL)
                            c.drawString(_x0 + _labw, _cy + 4, _sh(_vlines[0]))
                            _vy = _cy + _LH + 4
                            for _ln in _vlines[1:]:
                                c.drawString(_x0, _vy, _sh(_ln))
                                _vy += _LH
                        else:
                            _vy = _cy + _LH + 4
                            for _ln in _vlines:
                                c.setFont(_T_VAL, _S_VAL)
                                c.drawString(_x0, _vy, _sh(_ln))
                                _vy += _LH

                for _e in _layout:
                    if _e['t'] == 'sec':
                        c.setFillColor(Color(0, 0, 0))
                        c.roundRect(_M, _y - 44, _CW, 44, 9, stroke=0, fill=1)
                        c.setFillColor(Color(1, 1, 1))
                        c.setFont(_f_bold if _rtl else _l_bold, 25)
                        c.drawCentredString(_W // 2, _y - 34, _sh(f"{_e['title']} ({_e['n']})"))
                        _y -= 54
                        continue

                    _rh = _e['h']
                    c.setStrokeColor(Color(0, 0, 0))
                    c.setLineWidth(1.6)
                    c.rect(_M, _y - _rh, _CW, _rh, stroke=1, fill=0)
                    if _e['t'] == 'pair':
                        _mid = _M + _CELLW + _CELLGAP // 2
                        c.setLineWidth(1)
                        c.setStrokeColor(Color(0.55, 0.55, 0.55))
                        c.line(_mid, _y - _rh, _mid, _y)
                        c.setLineWidth(1.6)
                        if _rtl:
                            _draw_cell(_e['a'], _mid, _M + _CW, _rh, _y - _rh)
                            _draw_cell(_e['b'], _M, _mid, _rh, _y - _rh)
                        else:
                            _draw_cell(_e['a'], _M, _mid, _rh, _y - _rh)
                            _draw_cell(_e['b'], _mid, _M + _CW, _rh, _y - _rh)
                    else:
                        _draw_cell(_e['a'], _M, _M + _CW, _rh, _y - _rh)
                    _y -= _rh + 8

                _y -= 16
                c.setStrokeColor(Color(0.63, 0.63, 0.63))
                c.setLineWidth(1.4)
                c.line(_M + 60, _y, _W - _M - 60, _y)
                _y -= 26
                c.setFillColor(Color(0.60, 0.49, 0.12))
                c.setFont(_l_reg, 19)
                c.drawCentredString(_W // 2, _y, 'PROGRAMMING  \u2022  PROG.')
                _y -= 44
                c.setFillColor(Color(0.54, 0.40, 0.03))
                c.setFont(_l_reg, 26)
                c.drawCentredString(_W // 2, _y, 'Alsaeed Alwazzan')

                c.showPage()
                c.save()

                doc = fitz.open("pdf", _buf.getvalue())
                pix = doc.load_page(0).get_pixmap(dpi=150)
                return pix.tobytes("png")
                _img.save(_buf, format='PNG', optimize=True)
                return _buf.getvalue()

            _png_state_key = f'worker_png_{key_prefix}_{worker_id}'
            if st.button('📸 ' + ('حفظ كصورة PNG (تعمل على الواتساب ✅)' if is_ar else 'Save as PNG image (WhatsApp-ready ✅)'), key=f'mkpng_{key_prefix}_{worker_id}', width='stretch'):
                with st.spinner('⏳ ' + ('جاري تجهيز الصورة...' if is_ar else 'Rendering image...')):
                    try:
                        st.session_state[_png_state_key] = _build_worker_png_bytes()
                    except Exception as _pxe:
                        st.session_state[_png_state_key] = None
                        st.error('❌ ' + str(_pxe))
            _png_data = st.session_state.get(_png_state_key)
            if _png_data:
                st.image(_png_data, caption=('معاينة الصورة — جاهزة للرفع على الواتساب ✅' if is_ar else 'Preview — ready for WhatsApp ✅'))
                dl_png, dl_pdf = st.columns(2)
                with dl_png:
                    if st.download_button(
                        '⬇️ ' + ('تحميل الصورة PNG' if is_ar else 'Download PNG image'),
                        data=_png_data,
                        file_name=f'{_safe_name}.png',
                        mime='image/png',
                        key=f'dlpng_{key_prefix}_{worker_id}',
                        width='stretch'
                    ):
                        try:
                            _track_worker_action(
                                "download_cv", worker_row,
                                summary_ar=f"تحميل صورة PNG لبيانات العامل: {_rp_worker_name}" + (f" — الهاتف: {_rp_worker_phone}" if _rp_worker_phone else ""),
                                summary_en=f"Downloaded worker PNG profile: {_rp_worker_name}" + (f" — phone: {_rp_worker_phone}" if _rp_worker_phone else ""),
                                extra={"kind": "worker_png", "filename": f"{_safe_name}.png"},
                            )
                        except Exception:
                            pass
                with dl_pdf:
                    if st.download_button(
                        '⬇️ ' + ('تحميل PDF (عربي صحيح ✅)' if is_ar else 'Download PDF (Arabic correct ✅)'),
                        data=_standalone_html.encode('utf-8'),
                        file_name=f"{_safe_name}.html",
                        mime="text/html",
                        key=f"dl_pdf_{key_prefix}_{worker_id}",
                        width='stretch'
                    ):
                        try:
                            _track_worker_action(
                                "download_cv", worker_row,
                                summary_ar=f"تحميل ملف PDF لبيانات العامل: {_rp_worker_name}" + (f" — الهاتف: {_rp_worker_phone}" if _rp_worker_phone else ""),
                                summary_en=f"Downloaded worker PDF profile: {_rp_worker_name}" + (f" — phone: {_rp_worker_phone}" if _rp_worker_phone else ""),
                                extra={"kind": "worker_pdf", "filename": f"{_safe_name}.html"},
                            )
                        except Exception:
                            pass
            if st.download_button(
                "⬇️ " + ("تحميل نسخة الطباعة (HTML)" if is_ar else "Download printable (HTML)"),
                data=_standalone_html.encode('utf-8'),
                file_name=f"{_safe_name}_print.html",
                mime="text/html",
                key=f"dl_print_{key_prefix}_{worker_id}",
                width='stretch'
            ):
                try:
                    _track_worker_action(
                        "download_cv", worker_row,
                        summary_ar=f"تحميل نسخة الطباعة (HTML) لبيانات العامل: {_rp_worker_name}" + (f" — الهاتف: {_rp_worker_phone}" if _rp_worker_phone else ""),
                        summary_en=f"Downloaded printable HTML profile: {_rp_worker_name}" + (f" — phone: {_rp_worker_phone}" if _rp_worker_phone else ""),
                        extra={"kind": "worker_print_html", "filename": f"{_safe_name}_print.html"},
                    )
                except Exception:
                    pass

        # ── Footer: programming signature (handwritten shiny gold) ──
        st.html(
            "<style>"
            "@import url('https://fonts.googleapis.com/css2?family=Great+Vibes&display=swap');"
            "@keyframes goldShine{0%{background-position:0% 50%;}50%{background-position:100% 50%;}100%{background-position:0% 50%;}}"
            "</style>"
            "<div style='text-align:center; margin-top:22px; padding-top:12px; "
            "border-top:1px solid rgba(212,175,55,0.25); direction:ltr;'>"
            "<div style='font-size:0.7rem; color:rgba(212,175,55,0.8); "
            "font-family:Verdana,sans-serif; letter-spacing:3px;'>PROGRAMMING &#8226; PROG.</div>"
            "<div style=\"font-family:'Great Vibes','Dancing Script','Brush Script MT',cursive; "
            "font-size:2rem; line-height:1.2; margin-top:2px; padding:0 10px 6px 10px; "
            "background:linear-gradient(110deg,#8a6508,#d4af37 20%,#fff8d6 40%,#f5e7a8 50%,#fff8d6 60%,#d4af37 80%,#8a6508); "
            "background-size:200% auto; "
            "-webkit-background-clip:text; background-clip:text; color:transparent; "
            "animation:goldShine 4s linear infinite; "
            "filter:drop-shadow(0 0 6px rgba(212,175,55,0.45));\">"
            "Alsaeed Alwazzan</div>"
            "</div>"
        )

    col_full, col_sum = st.columns([1, 1])
    with col_full:
        if st.button("📋 " + t('full_worker_info_btn', lang), width='stretch', key=f"btn_full_info_{key_prefix}_{worker_id}"):
            try:
                _track_worker_action("worker_full_info", worker_row, extra={"dialog": "full_info"})
            except Exception:
                pass
            # Fresh open → temporary deletions reset, so previously hidden Q&A reappear.
            # Single-slot state: only ONE dialog can exist per run (Streamlit limit),
            # so opening this replaces any other open dialog instead of stacking.
            try:
                st.session_state["active_dlg"] = ("full", str(key_prefix), str(worker_id))
                st.session_state[f"deleted_fields_{key_prefix}_{worker_id}"] = set()
                _png_reset_key = f'worker_png_{key_prefix}_{worker_id}'
                if _png_reset_key in st.session_state:
                    del st.session_state[_png_reset_key]
            except Exception:
                pass
    with col_sum:
        if st.button("✨ " + ("إنشاء ملخص العامل" if lang == 'ar' else "Create Worker Summary"), width='stretch', key=f"btn_summary_mk_{key_prefix}_{worker_id}"):
            try:
                _track_worker_action("worker_summary", worker_row, extra={"dialog": "summary"})
            except Exception:
                pass
            try:
                st.session_state["active_dlg"] = ("summary", str(key_prefix), str(worker_id))
            except Exception:
                pass
    # Keep the dialog alive across inner reruns (delete/restore/search).
    # Without this, ANY button inside the dialog closes it immediately,
    # because the open-button above is False on those reruns.
    # try/except = safety net: Streamlit allows max one dialog per run.
    try:
        _active = st.session_state.get("active_dlg")
    except Exception:
        _active = None
    if _active == ("full", str(key_prefix), str(worker_id)):
        try:
            show_worker_full_info_modal()
        except Exception as _dlg_e:
            # Swallow ONLY the "single dialog per run" limit error; re-raise real bugs.
            if type(_dlg_e).__name__ != "StreamlitAPIException":
                raise
    elif _active == ("summary", str(key_prefix), str(worker_id)):
        try:
            show_worker_summary_modal()
        except Exception as _dlg_e:
            if type(_dlg_e).__name__ != "StreamlitAPIException":
                raise

    translate_configs = [
        {"lang_code": "ar", "label": t('translate_cv_btn', lang), "key_suffix": "ar", "target": "ar"},
        {"lang_code": "tl", "label": "✨ Isalin ang CV (Filipino)", "key_suffix": "tl", "target": "tl"}
    ]

    for idx, config in enumerate(translate_configs):
        with col_a if idx == 0 else col_b:
            if st.button(config["label"], width='stretch', type="primary" if idx == 0 else "secondary", key=f"btn_trans_{key_prefix}_{worker_id}_{config['key_suffix']}"):
                try:
                    _track_worker_action(
                        "translate_cv", worker_row,
                        summary_ar=f"ترجمة السيرة الذاتية للعامل: {_rp_worker_name}" + (f" — الهاتف: {_rp_worker_phone}" if _rp_worker_phone else "") + f" → {config['target']}",
                        summary_en=f"Translated worker CV: {_rp_worker_name}" + (f" — phone: {_rp_worker_phone}" if _rp_worker_phone else "") + f" → {config['target']}",
                        extra={"target_lang": config["target"]},
                    )
                except Exception:
                    pass
                if cv_url and str(cv_url).startswith("http"):
                    from src.core.file_translator import FileTranslator
                    
                    trans_loader = show_loading_hourglass(t("extracting", lang))
                    try:
                        import requests
                        file_id = None
                        if "drive.google.com" in cv_url:
                            if "id=" in cv_url: file_id = cv_url.split("id=")[1].split("&")[0]
                            elif "/d/" in cv_url: file_id = cv_url.split("/d/")[1].split("/")[0]

                        session = requests.Session()
                        session.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"})
                        
                        if file_id:
                            dl_url = f"https://docs.google.com/uc?export=download&id={file_id}"
                            resp = session.get(dl_url, stream=True, timeout=15)
                            token = next((v for k, v in resp.cookies.items() if k.startswith('download_warning')), None)
                            if token:
                                dl_url = f"https://docs.google.com/uc?export=download&confirm={token}&id={file_id}"
                                resp = session.get(dl_url, stream=True, timeout=15)
                            if resp.status_code >= 500: resp = requests.get(cv_url, timeout=15)
                        else:
                            resp = requests.get(cv_url, timeout=15)
                        
                        if resp.status_code == 200:
                            content = resp.content
                            content_type = resp.headers.get('Content-Type', '').lower()
                            filename_from_header = ""
                            cd = resp.headers.get('Content-Disposition', '')
                            if 'filename=' in cd: filename_from_header = cd.split('filename=')[1].strip('"')
                            
                            ext = ".pdf"
                            if "word" in content_type or filename_from_header.endswith(".docx"): ext = ".docx"
                            elif "image" in content_type: ext = ".png" if "png" in content_type else ".jpg"
                            elif filename_from_header.endswith(".bdf"): ext = ".bdf"
                            elif content.startswith(b"%PDF"): ext = ".pdf"
                            elif content.startswith(b"PK\x03\x04"): ext = ".docx"
                            
                            ft = FileTranslator(source_lang="auto", target_lang=config["target"])
                            virtual_filename = filename_from_header if filename_from_header else f"file{ext}"
                            result = ft.translate(content, virtual_filename)
                            
                            if result.get("success"):
                                # Store with language-specific key
                                st.session_state[f"trans_{key_prefix}_{worker_id}_{config['key_suffix']}"] = {
                                    "orig": result.get("original_text", ""), 
                                    "trans": result.get("translated_text", ""),
                                    "output": result.get("output_bytes"),
                                    "out_filename": result.get("output_filename"),
                                    "target_label": "Arabic" if config["target"] == "ar" else "Filipino"
                                }
                                st.rerun()
                            else:
                                st.error(f"❌ {result.get('error', 'Unknown Error')}")
                        else:
                            st.error(f"خطأ في الوصول للملف: (HTTP {resp.status_code})")
                    except Exception as e: st.error(f"Error: {str(e)}")
                    finally: trans_loader.empty()
                else: st.warning("رابط السيرة الذاتية غير موجود أو غير صالح.")

    # Permanent Deletion with Confirmation (Admin Only)
    is_op_mode = str(key_prefix).startswith("op_")
    
    if is_op_mode:
        # For Order Processing: Replace Delete with Hide
        if worker_uid:
            if st.button("🚫 " + ("إخفاء هذا العامل" if lang == 'ar' else "Hide this worker"), 
                         width='stretch', key=f"hide_worker_{key_prefix}_{worker_id}"):
                st.session_state.op_hidden_workers.add(worker_uid)
                st.rerun()
        else:
            st.info("⚠️ الحذف غير متاح في هذا النموذج.")
    elif user_has_permission("can_delete"):
        sheet_row = worker_row.get('__sheet_row')
        if not sheet_row: sheet_row = worker_row.get('__sheet_row_backup') # Try backup key
        
        # Fallback lookup if ID is missing (Sync issues)
        if not sheet_row:
            if hasattr(st.session_state.db, "find_row_by_data"):
                with st.spinner("⏳ محاولة البحث عن معرف السطر..."):
                    sheet_row = st.session_state.db.find_row_by_data(worker_name)
            else:
                st.warning("⚠️ ميزة الحذف الذكي تتطلب تحديث ملف `src/data/db_client.py`. يرجى رفعه لتجنب الأخطاء.")

        # Original Deletion Logic for Search/Contract Board
        if sheet_row:
            with st.popover(f"🗑️ {t('delete_btn', lang)}", width='stretch'):
                st.warning(t("confirm_delete_msg", lang))
                if st.button(t("confirm_btn", lang), type="primary", width='stretch', key=f"del_confirm_{key_prefix}_{worker_id}"):
                    with st.spinner("⏳ جارٍ الحذف النهائي..."):
                        success = st.session_state.db.delete_row(sheet_row)
                        if success == True:
                            flash_toast(
                                "تم حذف العامل بنجاح" if lang == 'ar' else "Worker deleted successfully",
                                "success",
                            )
                            if f"last_scroll_{key_prefix}" in st.session_state: del st.session_state[f"last_scroll_{key_prefix}"]
                            st.rerun()
                        else:
                            st.error(f"{t('delete_error', lang)}: {success}")
        else:
            # Final Error UI with reset options
            st.error(f"⚠️ {t('delete_error', lang)} (ID Missing)")
            c1, c2 = st.columns(2)
            with c1:
                if st.button(t("fix_ids", lang), key=f"fix_id_{key_prefix}_{worker_id}", width='stretch'):
                    st.session_state.db.fetch_data(force=True); st.rerun()
            with c2:
                if st.button(t("deep_reset", lang), key=f"reset_all_{key_prefix}_{worker_id}", width='stretch'):
                    # Clear all tab data and cache
                    for k in list(st.session_state.keys()):
                        if k.startswith("dash_table_") or k.startswith("last_scroll_"): del st.session_state[k]
                    st.session_state.db.fetch_data(force=True); st.rerun()

    display_langs = ["ar", "tl"]
    for d_lang in display_langs:
        trans_key = f"trans_{key_prefix}_{worker_id}_{d_lang}"
        if trans_key in st.session_state:
            t_data = st.session_state[trans_key]
            target_label = t_data.get("target_label", "Translated")
            
            with st.expander(f"✨ CV Translation ({target_label})", expanded=True):
                c1, c2 = st.columns(2)
                with c1:
                    st.caption("English (Original)")
                    st.text_area(f"Orig_{d_lang}", t_data["orig"], height=300, key=f"orig_area_{key_prefix}_{worker_id}_{d_lang}")
                with c2:
                    st.caption(f"{target_label} (المترجمة)")
                    st.text_area(f"Trans_{d_lang}", t_data["trans"], height=300, key=f"trans_area_{key_prefix}_{worker_id}_{d_lang}")
                
                if t_data.get("output"):
                    if st.download_button(
                        f"⬇️ {t('download_trans', lang)} ({target_label})",
                        data=t_data["output"],
                        file_name=t_data.get("out_filename", f"translated_{d_lang}"),
                        mime="application/octet-stream",
                        width='stretch',
                        key=f"dl_trans_file_{key_prefix}_{worker_id}_{d_lang}"
                    ):
                        try:
                            _tr_out_fn = str(t_data.get("out_filename", f"translated_{d_lang}"))
                            _track_worker_action(
                                "download_cv", worker_row,
                                summary_ar=f"تحميل السيرة الذاتية المترجمة ({target_label}) للعامل: {_rp_worker_name}" + (f" — الهاتف: {_rp_worker_phone}" if _rp_worker_phone else ""),
                                summary_en=f"Downloaded translated CV ({target_label}): {_rp_worker_name}" + (f" — phone: {_rp_worker_phone}" if _rp_worker_phone else ""),
                                extra={"kind": f"translated_cv_{d_lang}", "filename": _tr_out_fn, "target_lang": d_lang},
                            )
                        except Exception:
                            pass
    
    st.markdown(f"#### 🔎 {t('preview_cv', lang)}")

    # Direct per-worker CV download button (same original file & mechanism as the grid link).
    # An HTML anchor styled as a button: no widget-ID conflicts across panels,
    # opens the worker's own file in a new tab.
    _cv_dl_url = str(cv_url).strip().replace('"', '') if cv_url else ""
    if _cv_dl_url.lower().startswith("http"):
        _dl_label = "⬇ تحميل السيرة الذاتية" if lang == 'ar' else "⬇ Download CV"
        st.markdown(
            f"""<a href="{_cv_dl_url}" target="_blank" rel="noopener noreferrer" style="
                display: block; text-align: center; text-decoration: none;
                background: linear-gradient(135deg, #1A1A1A 0%, #262626 100%);
                color: #D4AF37; font-weight: 700; font-family: 'Cairo', sans-serif;
                border: 1px solid rgba(212, 175, 55, 0.4); border-radius: 12px;
                padding: 0.75rem 2rem; margin: 10px 0; letter-spacing: 1px;
                box-shadow: 0 4px 15px rgba(0, 0, 0, 0.5);">{_dl_label}</a>""",
            unsafe_allow_html=True)
    else:
        st.info("ℹ️ " + ("السيرة الذاتية غير متوفرة لهذا المرشح" if lang == 'ar' else "CV not available for this worker"))
    
    if cv_url and str(cv_url).startswith("http"):
        # NEW: Defer iframe loading to improve selection speed
        preview_key = f"show_preview_{key_prefix}_{worker_id}"
        if st.checkbox("👁️ " + ("عرض المعاينة المباشرة" if lang == 'ar' else "Show Live Preview"), key=preview_key):
            preview_url = cv_url
            if "drive.google.com" in cv_url:
                f_id = None
                if "id=" in cv_url: f_id = cv_url.split("id=")[1].split("&")[0]
                elif "/d/" in cv_url: f_id = cv_url.split("/d/")[1].split("/")[0]
                if f_id: preview_url = f"https://drive.google.com/file/d/{f_id}/preview"
            
            with st.spinner("⏳ " + ("جاري تحميل المعاينة..." if lang == 'ar' else "Loading Preview...")):
                st.components.v1.iframe(preview_url, height=600, scrolling=True)
        else:
            st.info("💡 " + ("اضغط على المربع أعلاه لعرض السيرة الذاتية هنا." if lang == 'ar' else "Click the checkbox above to view the CV here."))
            if st.button("🔗 " + ("فتح في نافذة جديدة" if lang == 'ar' else "Open in New Tab"), key=f"open_new_{worker_id}"):
                st.markdown(f'<a href="{cv_url}" target="_blank">Click here to open</a>', unsafe_allow_html=True)
    else: st.info("لا يتوفر رابط معاينة لهذا العامل.")

def login_screen():
    # 1. Bootstrap at most ONCE on desktop web (never on Android mobile app, and
    #    guarded with sessionStorage + server flag so deleting _u/_p from query_params
    #    can NEVER trigger an infinite page-reload loop!).
    if not st.session_state.get("_is_mobile_app") and not st.session_state.get("_rec_bootstrapped_once"):
        st.html("""
<script>
(function() {
    try {
        if (window.AndroidBridge || (window.parent && window.parent.AndroidBridge) || (window.top && window.top.AndroidBridge)) return;
        if (window.__recRememberBootstrapRan) return;
        window.__recRememberBootstrapRan = true;
        var lastBs = parseInt(window.sessionStorage.getItem("_rec_bs_ts") || "0", 10);
        if (Date.now() - lastBs < 60000) return;
        var sp = window.localStorage.getItem("_rec_saved_persist");
        var su = window.localStorage.getItem("_rec_saved_user");
        if (sp === "1" && su) {
            var url = new URL(window.location.href);
            var decU = su;
            try { decU = decodeURIComponent(su); } catch(e) {}
            if (url.searchParams.get("_u") !== decU || url.searchParams.get("_p") !== "1") {
                window.sessionStorage.setItem("_rec_bs_ts", String(Date.now()));
                url.searchParams.set("_u", decU);
                url.searchParams.set("_p", "1");
                window.location.replace(url.toString());
            }
        }
    } catch(e) {}
})();
</script>
""", unsafe_allow_javascript=True)

    # 2. Browser Notifications permission check
    st.html("""
<script>
if ('Notification' in window && Notification.permission === 'default') {
    Notification.requestPermission().then(function(permission) {
        console.log('Notification permission:', permission);
    });
}
</script>
""", unsafe_allow_javascript=True)

    # 3. Remember-Me engine (Arabic & English login screens)
    #    - Restores saved username + password from this browser's localStorage
    #      (with cookie fallback) into empty login fields.
    #    - Never clicks the checkbox from JS (that would trigger a rerun that
    #      wipes the filled values). The checkbox is rendered checked by
    #      Python via the bootstrap above.
    #    - Clears the saved login as soon as the user unchecks the box.
    #    Saving on successful login is written server-side via
    #    _emit_remember_update() so it works for both click and Enter submits.
    st.html("""
<script>
(function() {
    try {
        if (window.__recRememberAutofill) {
            window.__recRememberAutofill();
            return;
        }
    } catch(e) {}
    function atob_utf8(str) {
        try { return decodeURIComponent(escape(window.atob(str))); } catch(e) { return window.atob(str); }
    }
    function lsGet(name) {
        try { return window.localStorage.getItem(name); } catch(e) { return null; }
    }
    function lsDel(name) {
        try { window.localStorage.removeItem(name); } catch(e) {}
    }
    function getCookie(name) {
        try {
            var parts = document.cookie ? document.cookie.split('; ') : [];
            for (var i = 0; i < parts.length; i++) {
                var idx = parts[i].indexOf('=');
                if (idx !== -1 && parts[i].substring(0, idx) === name) {
                    return parts[i].substring(idx + 1);
                }
            }
            return null;
        } catch(e) { return null; }
    }
    function deleteCookie(name) {
        try {
            var secure = (window.location && window.location.protocol === "https:") ? "; Secure" : "";
            document.cookie = name + "=; path=/; max-age=0; SameSite=Lax" + secure;
        } catch(e) {}
    }

    function readSaved() {
        var persist = lsGet("_rec_saved_persist");
        if (persist !== "1" && persist !== "true") persist = getCookie("_rec_saved_persist");
        var rawU = lsGet("_rec_saved_user");
        if (!rawU) rawU = getCookie("_rec_saved_user");
        var rawP = lsGet("_rec_saved_pass_enc");
        if (!rawP) rawP = getCookie("_rec_saved_pass_enc");

        var u = "";
        var p = "";
        try { if (rawU) u = decodeURIComponent(rawU); } catch(e) { u = rawU || ""; }
        try {
            if (rawP) {
                var enc = rawP;
                try { enc = decodeURIComponent(rawP); } catch(e2) {}
                p = atob_utf8(enc);
            }
        } catch(e) { p = ""; }
        return { persist: (persist === "1" || persist === "true"), u: u, p: p };
    }

    function clearSaved() {
        lsDel("_rec_saved_user");
        lsDel("_rec_saved_persist");
        lsDel("_rec_saved_pass_enc");
        deleteCookie("_rec_saved_user");
        deleteCookie("_rec_saved_persist");
        deleteCookie("_rec_saved_pass_enc");
    }

    var filling = false;

    // React 18 compatible value setter for controlled text/password inputs
    function setReactValue(input, value) {
        if (!input || input.value === value) return;
        var lastVal = input.value;
        try {
            var nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value');
            if (nativeSetter && nativeSetter.set) {
                nativeSetter.set.call(input, value);
            } else {
                input.value = value;
            }
        } catch(e) { input.value = value; }

        if (input._valueTracker) {
            input._valueTracker.setValue(lastVal);
        }
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.dispatchEvent(new Event('change', { bubbles: true }));
    }

    function getFormFields(form) {
        var inputs = Array.from(form.querySelectorAll('input'));
        var ui = null, pi = null, ci = null;
        var textInputs = [];
        inputs.forEach(function(inp) {
            var t = (inp.getAttribute('type') || 'text').toLowerCase();
            if (t === 'checkbox') { ci = inp; }
            else if (t === 'password') { pi = inp; textInputs.push(inp); }
            else if (t === 'text' || t === '') { textInputs.push(inp); }
        });
        textInputs.forEach(function(inp) {
            var al = ((inp.getAttribute('aria-label') || '') + ' ' + (inp.getAttribute('placeholder') || '')).toLowerCase();
            if (al.indexOf('pass') !== -1 || al.indexOf('مرور') !== -1) { pi = inp; }
            else if (al.indexOf('user') !== -1 || al.indexOf('مستخدم') !== -1) { ui = inp; }
        });
        if (!ui) {
            for (var i = 0; i < textInputs.length; i++) {
                if (textInputs[i] !== pi) { ui = textInputs[i]; break; }
            }
        }
        if (!pi) {
            for (var j = 0; j < textInputs.length; j++) {
                if (textInputs[j] !== ui) { pi = textInputs[j]; break; }
            }
        }
        return { ui: ui, pi: pi, ci: ci };
    }

    // Track the remember-me checkbox reliably. Browser/React event order for
    // checkboxes is inconsistent, so we never trust ci.checked inside the event
    // itself: we only clear after the click/change has fully settled.
    function syncCheckbox(ci) {
        if (!ci) return;
        if (ci.checked) {
            ci._recWasChecked = true;
        } else if (ci._recWasChecked) {
            ci._recWasChecked = false;
            var cur = readSaved();
            if (cur.persist) clearSaved();
        }
    }

    function attachGuards(ui, pi, ci) {
        function markTouched(el) {
            if (!el || el._recGuard) return;
            el._recGuard = true;
            // Any input/change not caused by our own autofill counts as the
            // user taking control of the field (so we never overwrite it).
            el.addEventListener('input', function() {
                if (!filling) el._recTouched = true;
            }, true);
            el.addEventListener('change', function() {
                if (!filling) el._recTouched = true;
            }, true);
        }
        markTouched(ui);
        markTouched(pi);
        if (ci && !ci._recGuard) {
            ci._recGuard = true;
            var uncheckTimer = null;
            function scheduleUncheckCheck() {
                if (uncheckTimer) return;
                uncheckTimer = setTimeout(function() {
                    uncheckTimer = null;
                    syncCheckbox(ci);
                }, 60);
            }
            ci.addEventListener('click', scheduleUncheckCheck, true);
            ci.addEventListener('change', scheduleUncheckCheck, true);
        }
    }

    function doAutofill() {
        try {
            var forms = Array.from(document.querySelectorAll('div[data-testid="stForm"], form'));
            forms.forEach(function(form) {
                if (!form.querySelector('[class*="st-key-persist_main_"]')) return;
                var f = getFormFields(form);
                attachGuards(f.ui, f.pi, f.ci);
                syncCheckbox(f.ci);

                var saved = readSaved();
                if (!saved.persist) return;

                // Restore Username if empty and untouched by the user
                if (f.ui && saved.u && !f.ui.value && !f.ui._recTouched) {
                    filling = true;
                    try { setReactValue(f.ui, saved.u); } finally { filling = false; }
                }

                // Restore Password if empty and untouched by the user.
                // The checkbox itself is rendered checked by Python via the
                // bootstrap params, so JS never clicks it (clicking would
                // trigger a rerun that resets the just-filled values).
                if (f.pi && saved.p && !f.pi.value && !f.pi._recTouched) {
                    filling = true;
                    try { setReactValue(f.pi, saved.p); } finally { filling = false; }
                }
            });
        } catch(err) {
            console.error("Autofill error:", err);
        }
    }

    // Expose so reruns of this st.html block reuse the same engine instead of
    // stacking duplicate observers and timers.
    window.__recRememberAutofill = doAutofill;

    // Run immediately and keep retrying: Streamlit can hydrate/rerender the
    // form after the script first executes, and a language toggle or a failed
    // login rerun can recreate the inputs.
    doAutofill();
    setTimeout(doAutofill, 100);
    setTimeout(doAutofill, 300);
    setTimeout(doAutofill, 700);
    setTimeout(doAutofill, 1500);
    setTimeout(doAutofill, 2500);
    setTimeout(doAutofill, 4000);
    try {
        var obsTimer = null;
        var obs = new MutationObserver(function() {
            if (obsTimer) return;
            obsTimer = setTimeout(function() {
                obsTimer = null;
                doAutofill();
            }, 150);
        });
        if (document.body) {
            obs.observe(document.body, { childList: true, subtree: true });
        }
    } catch(e) {}
    try { setInterval(doAutofill, 1500); } catch(e) {}
})();
</script>
""", unsafe_allow_javascript=True)

    lang = st.session_state.lang

    # Notify Android app cleanly after explicit logout or Admin revocation (runs post-rerun so JS always executes)
    _did_explicit_logout = bool(st.session_state.pop("_pending_mobile_logout", False))
    if _did_explicit_logout:
        _emit_android_bridge_js(
            'try { window.localStorage.removeItem("_pls_mt"); } catch(e) {} '
            'if (br.onMobileLogout) br.onMobileLogout();'
        )
    _pending_rev = st.session_state.pop("_pending_mobile_revoke", None)
    if _pending_rev:
        _emit_android_bridge_js(
            'try { window.localStorage.removeItem("_pls_mt"); } catch(e) {} '
            f'if (br.onMobileSessionRevoked) br.onMobileSessionRevoked({json.dumps(str(_pending_rev))});'
        )

    _revoked_reason = st.session_state.pop("_mobile_revoked_reason", None)
    if _revoked_reason == "deleted":
        st.error(
            "⚠️ تم تسجيل الخروج تلقائياً: تم حذف حسابك من قِبل الإدارة."
            if lang == "ar"
            else "⚠️ Automatically logged out: Your account was removed by an administrator."
        )
    elif _revoked_reason == "password_changed":
        st.warning(
            "⚠️ تم تسجيل الخروج تلقائياً: تم تغيير كلمة المرور من قِبل الإدارة. يرجى الدخول بكلمة المرور الجديدة."
            if lang == "ar"
            else "⚠️ Automatically logged out: Your password was changed by an administrator. Please sign in with the new password."
        )
    elif (
        st.session_state.get("_is_mobile_app")
        and not _did_explicit_logout
        and not _pending_rev
        and not st.session_state.get("_mobile_auto_restore_tried")
    ):
        # Self-healing persistent mobile login: attempt ONCE per fresh session if Streamlit Cloud
        # restarted without ?mt= while Android holds the user's saved session token.
        st.session_state["_mobile_auto_restore_tried"] = True
        _emit_android_bridge_js(
            'var tok = (br.getSavedMobileToken ? br.getSavedMobileToken() : "") || ""; '
            'if (!tok) { try { tok = window.localStorage.getItem("_pls_mt") || ""; } catch(e) {} } '
            'if (tok && br.restoreMobileSession) { br.restoreMobileSession(tok); }'
        )

    # 2026 Luxury Flag Icons
    sa_icon = '<img src="https://cdn.jsdelivr.net/gh/lipis/flag-icons@7.2.0/flags/4x3/sa.svg" style="width:24px; vertical-align:middle; border-radius:3px; margin:0 4px; box-shadow:0 0 8px rgba(0,0,0,0.4);">'
    ph_icon = '<img src="https://cdn.jsdelivr.net/gh/lipis/flag-icons@7.2.0/flags/4x3/ph.svg" style="width:24px; vertical-align:middle; border-radius:3px; margin:0 4px; box-shadow:0 0 8px rgba(0,0,0,0.4);">'
    
    if lang == "ar":
        title_text = f'برنامج توريد العمالة الفلبينية {ph_icon} {sa_icon}'
    else:
        title_text = f'Philippines Recruitment Program {ph_icon} {sa_icon}'
    
    # Absolute Top Main Title
    st.markdown(f'<div id="login-container-wrapper"><div class="luxury-main-title">{title_text}</div>', unsafe_allow_html=True)
    
    def render_login_box(suffix):
        # The generation nonce gives each fresh login form (after logout or
        # clearing saved data) brand-new widget keys so the browser can never
        # restore stale widget values from an earlier login form.
        _gen = int(st.session_state.get("_login_form_gen", 0))
        user_key = f"user_{suffix}_{_gen}"
        pass_key = f"pass_{suffix}_{_gen}"
        persist_key = f"persist_{suffix}_{_gen}"
        
        saved = get_device_saved_credentials()
        saved_u = saved.get("u", "")
        saved_p = saved.get("p", "")
        # Persist flag is per-device (this browser's own cookies only):
        # the box appears checked solely for the owner who enabled it,
        # and stays off for anyone opening the link elsewhere.
        saved_persist = bool(saved.get("persist", False))

        # Only seed widget defaults on first render so the user can freely edit
        # or clear the fields afterwards without JS/Python refilling them.
        if user_key not in st.session_state:
            st.session_state[user_key] = saved_u
        if pass_key not in st.session_state and saved_persist and saved_p:
            st.session_state[pass_key] = saved_p
        if persist_key not in st.session_state:
            st.session_state[persist_key] = saved_persist

        with st.form(f"login_form_{suffix}"):
            # Row 1: Profile Image next to Welcome Text
            head_col1, head_col2 = st.columns([1, 2])
            with head_col2:
                welcome_text = t('welcome_back', lang)
                st.markdown(f'<h3 style="margin-top: 25px;">{welcome_text}</h3>', unsafe_allow_html=True)
            with head_col1:
                if os.path.exists(IMG_PATH):
                    b64 = get_base64_image(IMG_PATH)
                    st.markdown(f'<div style="text-align:right;"><img src="data:image/jpeg;base64,{b64}" class="profile-img-circular" style="width:80px; height:80px; border:2px solid #FFF; box-shadow: 0 0 15px #FFF;"></div>', unsafe_allow_html=True)
            
            # Inputs: defaults live ONLY in Session State (passing value= too
            # triggers Streamlit's "default + Session State" warning). The
            # per-device JS fills username/password over these when saved.
            u = st.text_input(t("username", lang), label_visibility="collapsed", placeholder=t("username", lang), key=user_key)
            p = st.text_input(t("password", lang), type="password", label_visibility="collapsed", placeholder=t("password", lang), key=pass_key)
            
            # Remember login on THIS device only (state also lives in Session State)
            persist_txt = "هل تريد حفظ الدخول" if lang == 'ar' else "Do you want to stay logged in?"
            persist = st.checkbox(persist_txt, key=persist_key)
            
            submit = st.form_submit_button(t("login_btn", lang), width='stretch')
            lang_toggle = st.form_submit_button("En" if lang == "ar" else "عربي", width='stretch')

            if submit:
                if not u or not p:
                    st.error(t("invalid_creds", lang))
                else:
                    login_loader = show_loading_hourglass()
                    user = st.session_state.auth.authenticate(u, p.strip())
                    if not user:
                        # Refresh users synchronously from cloud AppUsers once in case
                        # startup sync hadn't completed or password was just updated
                        try:
                            st.session_state.auth.refresh_from_cloud()
                            user = st.session_state.auth.authenticate(u, p.strip())
                        except Exception:
                            pass
                    login_loader.empty()
                    if user:
                        user['username'] = u.lower().strip()
                        st.session_state.user = user
                        st.session_state['_auth_pw_hash'] = str(user.get('password', '') or '')
                        st.session_state.last_login_time = time.time()
                        # Every account loads the persistent feed; read/deleted ids
                        # stay isolated per username in browser/device storage.
                        st.session_state.notifications = []
                        st.session_state.notif_triggered = False
                        st.session_state.pop('_last_mob_snapshot', None)
                        st.session_state.pop('_notif_feed_ids', None)
                        st.session_state['_notif_user_key'] = user['username']
                        record_login_event(user['username'], user)
                        st.session_state.show_welcome = True

                        # Queue signed persistent session token for Android app (no-op on desktop browsers)
                        _mob_token = _create_mobile_token(user['username'], st.session_state['_auth_pw_hash'])
                        if _mob_token:
                            st.session_state['_pending_mobile_login'] = {
                                'u': user['username'],
                                'token': _mob_token,
                                'display_name': (
                                    f"{user.get('first_name_ar', '')} {user.get('father_name_ar', '')}".strip()
                                    or user['username']
                                ),
                            }

                        # Queue writing/clearing remembered login for THIS
                        # browser. The update runs on the dashboard so it works
                        # for both click and Enter-key form submission.
                        _persist_now = bool(st.session_state.get(persist_key, persist))
                        st.session_state["_remember_enabled"] = _persist_now
                        if _persist_now:
                            st.session_state["_remember_username"] = u.strip()
                        else:
                            st.session_state.pop("_remember_username", None)
                        st.session_state["_pending_remember_update"] = {
                            "persist": _persist_now,
                            "u": u.strip(),
                            "p": p.strip(),
                        }
                        st.rerun()
                    else:
                        st.error(t("invalid_creds", lang))

            if lang_toggle:
                toggle_lang()
                st.rerun()

    # Layout with columns to center the single form
    col1, col2, col3 = st.columns([0.5, 2, 0.5]) 
    with col2:
        render_login_box("main")
        st.caption("build b1023")
    st.markdown('</div>', unsafe_allow_html=True)
        

@st.fragment(run_every="20s")
def silent_notification_monitor():
    """
    MODERN BACKGROUND MONITOR:
    Runs every 20 seconds in a fragment context.
    Immediately checks for notifications and triggers audio alerts.
    """
    if not st.session_state.get('user'):
        return

    # Live Admin revocation check (every 20s, shared 20s cloud cache):
    # Immediately logs out the user if Admin deleted their account or changed their password.
    try:
        _cur_u = st.session_state.get('user') or {}
        _cur_uname = str(_cur_u.get('username', '') or '').strip().lower()
        _cur_pw_hash = str(st.session_state.get('_auth_pw_hash') or _cur_u.get('password', '') or '')
        if _cur_uname:
            _still_valid, _rev_reason, _latest_u = _validate_active_session(
                _cur_uname,
                _cur_pw_hash,
                st.session_state.auth,
                max_age_sec=20.0,
            )
            if not _still_valid and _rev_reason in ("deleted", "password_changed"):
                try:
                    record_logout_event(_cur_uname, st.session_state.get("login_session_id"), auto=True)
                except Exception:
                    pass
                st.session_state.user = None
                st.session_state.pop('_auth_pw_hash', None)
                st.session_state['_mobile_revoked_reason'] = _rev_reason
                st.session_state['_pending_mobile_revoke'] = _rev_reason
                _emit_android_bridge_js(
                    f'if (br.onMobileSessionRevoked) br.onMobileSessionRevoked({json.dumps(_rev_reason)});'
                )
                try:
                    st.rerun(scope="app")
                except TypeError:
                    st.rerun()
                return
            elif _latest_u is not None:
                # Keep role/permissions/profile freshly synchronized
                st.session_state.user['role'] = _latest_u.get('role', st.session_state.user.get('role'))
                st.session_state.user['permissions'] = _latest_u.get('permissions', st.session_state.user.get('permissions', []))
    except Exception as _val_ex:
        print(f"[SESSION_CHECK] live validation skipped: {_val_ex}")

    # Keep the session alive in online-users + login history, and auto-close
    # records of browsers that were closed without pressing logout.
    try:
        _hb_user = st.session_state.get('user') or {}
        _hb_sid = ensure_login_session_id(_hb_user.get('username', ''))
        update_user_heartbeat(
            _hb_user.get('username', ''),
            _hb_user,
            _hb_sid,
        )
        reconcile_open_login_sessions()
    except Exception:
        pass

    # Prime audio engine on first run
    if not st.session_state.get('audio_primed'):
        st.components.v1.html("""
<script>
document.addEventListener('click', function() {
    var AudioContext = window.AudioContext || window.webkitAudioContext;
    if (!window._audioCtx) window._audioCtx = new AudioContext();
    if (window._audioCtx.state === 'suspended') window._audioCtx.resume();
    console.log('Audio Context Primed');
}, { once: true });
</script>
""", height=0)
        st.session_state.audio_primed = True

    # Viewer accounts see worker mobile numbers (for copying) but never customer/company names or customer mobile numbers.
    _mon_user = st.session_state.get('user') or {}
    _mon_user_key = str((_mon_user.get('username', '') if isinstance(_mon_user, dict) else '') or '').strip().lower()
    if st.session_state.get('_notif_user_key') != _mon_user_key:
        # Account switched inside the same Streamlit session: each account
        # reloads its own read/deleted state from the persistent feed.
        st.session_state.notifications = []
        st.session_state.notif_triggered = False
        st.session_state.pop('_last_mob_snapshot', None)
        st.session_state.pop('_notif_feed_ids', None)
        st.session_state['_notif_user_key'] = _mon_user_key
    _mon_is_viewer = _is_viewer_role(_mon_user) and not user_has_permission("viewer_notif_company_phone", _mon_user)
    _prev_notif_viewer_mode = st.session_state.get('_notif_viewer_mode')
    if _prev_notif_viewer_mode is not None and _prev_notif_viewer_mode != _mon_is_viewer:
        # Role changed mid-session: drop old notifications that may contain restricted fields.
        st.session_state.notifications = []
        st.session_state.pop('_last_mob_snapshot', None)
        st.session_state.pop('_notif_feed_ids', None)
    st.session_state['_notif_viewer_mode'] = _mon_is_viewer

    # 1. Run the check
    check_notifications()

    # 1b. Push live per-device notification snapshot to Android app (fires native heads-up notification + sound)
    try:
        _mob_snap = _build_mobile_notif_snapshot(
            st.session_state.db,
            lang=st.session_state.get('lang', 'ar'),
            role=(_mon_user.get('role', 'viewer') if isinstance(_mon_user, dict) else 'viewer'),
        )
        st.session_state['_last_mob_snapshot'] = _mob_snap
        _mob_snap_js = json.dumps(json.dumps(_mob_snap, ensure_ascii=False))
        _emit_android_bridge_js(
            f'if (br.onNotificationSnapshot) br.onNotificationSnapshot({_mob_snap_js});'
            f'if (br.onMonitorHeartbeat) br.onMonitorHeartbeat();'
        )
    except Exception:
        pass

    # 1c. Keep the in-app bell widget in sync between fragment ticks (web/fallback data)
    try:
        _bell_snapshot_notifs = (
            _notifications_from_snapshot(st.session_state.get('_last_mob_snapshot'), viewer=_mon_is_viewer)
            if st.session_state.get('_is_mobile_app')
            else []
        )
        _emit_notification_bell_update(
            st.session_state.get('lang', 'ar'),
            st.session_state.get('notifications', []) or [],
            _bell_snapshot_notifs,
            is_viewer=_mon_is_viewer,
            user_scope=_mon_user_key,
        )
    except Exception:
        pass
    
    # 2. Trigger Immediate Audio/Push if needed (Inside the fragment for zero-latency)
    if st.session_state.get('notif_triggered'):
        notifs = st.session_state.get('notifications', [])
        notif_count = len(notifs)
        _mon_lang = st.session_state.get('lang', 'ar')
        if _mon_lang == 'en':
            _browser_notif_title = "Alsaeed System - New Notification"
            _browser_notif_body = (
                f"You have {notif_count} new notification"
                if notif_count == 1
                else f"You have {notif_count} new notifications"
            )
        else:
            _browser_notif_title = "نظام السعيد - إشعار جديد"
            _browser_notif_body = f"لديك {notif_count} إشعارات جديدة"
        _browser_notif_title_js = json.dumps(_browser_notif_title, ensure_ascii=False)
        _browser_notif_body_js = json.dumps(_browser_notif_body, ensure_ascii=False)
        st.components.v1.html(f"""
<script>
(async function(){{
    try {{
        var AudioContext = window.AudioContext || window.webkitAudioContext;
        if (!window._audioCtx) window._audioCtx = new AudioContext();
        var ctx = window._audioCtx;
        if (ctx.state === 'suspended') await ctx.resume();
        
        function playTone(freq, type, startTime, dur, vol) {{
            var osc = ctx.createOscillator(); var gain = ctx.createGain();
            osc.connect(gain); gain.connect(ctx.destination);
            osc.type = type; osc.frequency.setValueAtTime(freq, ctx.currentTime + startTime);
            gain.gain.setValueAtTime(vol, ctx.currentTime + startTime);
            gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + startTime + dur);
            osc.start(ctx.currentTime + startTime); osc.stop(ctx.currentTime + startTime + dur);
        }}
        playTone(523.25, 'sine', 0.0, 1.0, 0.5); 
        playTone(783.99, 'sine', 0.1, 0.8, 0.4); 
        playTone(1046.50, 'sine', 0.2, 0.6, 0.3);
    }} catch(e) {{ console.error('Notif audio failed:', e); }}
    
    if ('Notification' in window && Notification.permission === 'granted') {{
        new Notification({_browser_notif_title_js}, {{
            body: {_browser_notif_body_js},
            icon: '🔔',
            tag: 'alsaeed-notif',
            requireInteraction: true
        }});
    }}
}})();
</script>
""", height=0)
        st.session_state.notif_triggered = False

    # 3. Sound Test Diagnostic
    if st.session_state.get('test_sound'):
        st.toast(
            "🔔 Testing Notification Sound..."
            if st.session_state.get('lang', 'ar') == 'en'
            else "🔔 جاري تجربة صوت التنبيه..."
        )
        _emit_android_bridge_js('if (br.testNotificationSound) br.testNotificationSound();')
        st.components.v1.html("""
<script>
(async function(){
    try {
        var AudioContext = window.AudioContext || window.webkitAudioContext;
        if (!window._audioCtx) window._audioCtx = new AudioContext();
        var ctx = window._audioCtx;
        if (ctx.state === 'suspended') await ctx.resume();
        function playBell(f, s, d, v) {
            var o = ctx.createOscillator(); var g = ctx.createGain();
            o.connect(g); g.connect(ctx.destination);
            o.type = 'sine'; o.frequency.setValueAtTime(f, ctx.currentTime + s);
            g.gain.setValueAtTime(v, ctx.currentTime + s);
            g.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + s + d);
            o.start(ctx.currentTime + s); o.stop(ctx.currentTime + s + d);
        }
        playBell(880, 0, 1.2, 0.4); 
        playBell(1318.51, 0.1, 1.0, 0.3);
    } catch(e) { console.error('Test audio failed:', e); }
})();
</script>
""", height=0)
        st.session_state.test_sound = False

def check_notifications():
    """Load and update the shared persistent notification feed.

    Every new worker/customer row is stored once in ``notification_state.json``
    as a bilingual notification with full table-row details. All users receive
    the same persistent feed, while each user's read/deleted ids remain isolated
    in their own browser/device storage. This keeps notifications visible for
    every account across logout/login and prevents one user's delete/clear from
    hiding alerts for anybody else.
    """
    if 'db' not in st.session_state or not st.session_state.user:
        return

    if 'notifications' not in st.session_state:
        st.session_state.notifications = []
    if 'notif_triggered' not in st.session_state:
        st.session_state.notif_triggered = False

    NOTIF_STATE_FILE = os.path.join(BASE_DIR, "notification_state.json")
    try:
        df_workers = st.session_state.db.fetch_data(is_notif_check=True)
        df_customers = st.session_state.db.fetch_customer_requests(is_notif_check=True)

        feed, _added_ids = _update_notification_feed(
            NOTIF_STATE_FILE,
            df_workers,
            df_customers,
        )
        st.session_state.notifications = feed

        # Play sound / browser alert only for rows that arrive while this user
        # is actively using the app — never for the initial backlog on login.
        feed_ids = [
            str(n.get('id', '') or '')
            for n in feed
            if isinstance(n, dict)
        ]
        previous_ids = st.session_state.get('_notif_feed_ids')
        if previous_ids is None:
            st.session_state['_notif_feed_ids'] = feed_ids
        else:
            known = set(previous_ids or [])
            if any(nid and nid not in known for nid in feed_ids):
                st.session_state.notif_triggered = True
            st.session_state['_notif_feed_ids'] = feed_ids

        st.session_state.last_seen_worker_count = (
            len(df_workers) if df_workers is not None and not df_workers.empty else 0
        )
        st.session_state.last_seen_cust_count = (
            len(df_customers) if df_customers is not None and not df_customers.empty else 0
        )
    except Exception as e:
        print(f"[ERROR] Notification check failed: {e}")

def update_user_heartbeat(username, user_info=None, session_id=None):
    """Tracks active user sessions with last seen timestamp.

    Also refreshes the login-history heartbeat of the current session, so a
    session that never logs out (browser closed) can be closed automatically.
    """
    try:
        active_file = os.path.join(BASE_DIR, "online_users.json")
        with ONLINE_USERS_LOCK:
            data = {}
            if os.path.exists(active_file):
                try:
                    with open(active_file, "r", encoding="utf-8") as f:
                        data = json.load(f)
                except:
                    data = {}

            now_ts = time.time()
            data = {u: info for u, info in data.items() if isinstance(info, dict) and now_ts - info.get("last_seen", 0) < 300}

            if username:
                u_clean = str(username).lower().strip()
                display_name = u_clean
                if user_info and isinstance(user_info, dict):
                    fn_ar = user_info.get("first_name_ar", "")
                    fa_ar = user_info.get("father_name_ar", "")
                    fn_en = user_info.get("first_name_en", "")
                    fa_en = user_info.get("father_name_en", "")
                    if fn_ar or fa_ar: display_name = f"{fn_ar} {fa_ar}".strip()
                    elif fn_en or fa_en: display_name = f"{fn_en} {fa_en}".strip()

                data[u_clean] = {
                    "username": u_clean,
                    "display_name": display_name,
                    "last_seen": now_ts,
                    "session_id": session_id,
                }

            with open(active_file, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        pass

    # Refresh the open login-history record for this session
    try:
        _touch_login_session_heartbeat(session_id, username)
    except Exception:
        pass

LOGIN_HISTORY_FILE = os.path.join(BASE_DIR, "login_history.json")
# If a session stops sending heartbeats for this long, it is considered closed
# (browser/PC shut down). The logout time is the last heartbeat timestamp.
LOGIN_SESSION_GRACE_SECONDS = 90
_login_last_reconcile_ts = 0.0

def _saudi_parts(ts):
    """Converts an epoch timestamp to (date, time) strings in Saudi time."""
    try:
        dt = datetime.fromtimestamp(float(ts), SAUDI_TZ)
    except Exception:
        dt = get_saudi_time()
    return dt.strftime("%Y-%m-%d"), dt.strftime("%I:%M %p").replace("AM", "ص").replace("PM", "م")

def _read_login_log_unlocked():
    """Reads the login log. Caller must hold LOGIN_HISTORY_LOCK."""
    if not os.path.exists(LOGIN_HISTORY_FILE):
        return []
    try:
        with open(LOGIN_HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("log"), list):
            return data["log"]
    except Exception:
        pass
    return []

def _write_login_log_unlocked(log):
    """Atomically writes the login log. Caller must hold LOGIN_HISTORY_LOCK."""
    tmp_file = LOGIN_HISTORY_FILE + ".tmp"
    with open(tmp_file, "w", encoding="utf-8") as f:
        json.dump({"log": log}, f, ensure_ascii=False, indent=2)
    os.replace(tmp_file, LOGIN_HISTORY_FILE)

# ─────────────────────────────────────────────────────────────────────────────
# Cloud mirror for the login log (Google Sheets via login_history_cloud).
# Streamlit Cloud sleeps after 12h without traffic and a wake/reboot wipes
# the local filesystem, so login_history.json alone loses employee login
# times. The cloud sheet is the source of truth across restarts; the local
# file stays the fast cache. All sync runs on daemon threads (never blocks
# login/logout), and sync state lives in the shared cloud module because
# this script's namespace is rebuilt on every Streamlit rerun.
# ─────────────────────────────────────────────────────────────────────────────
_LOGIN_CLOUD_RETRY_SECONDS = 60

def _merge_into_local_log(incoming_log, cleared_before_ts=0.0):
    """Merges cloud entries into the local log file. Returns merged log/None."""
    try:
        with _LOGIN_CLOUD_STATE_LOCK:
            marker = max(float(cleared_before_ts or 0.0),
                         float(_LOGIN_CLOUD_STATE.get("cleared_before_ts") or 0.0))
        with LOGIN_HISTORY_LOCK:
            local_log = _read_login_log_unlocked()
            merged = _merge_login_logs(local_log, incoming_log or [], marker)
            _write_login_log_unlocked(merged)
            return merged
    except Exception:
        return None

def _login_cloud_initial_sync_loop():
    """One-time (per process) pull: restore cloud entries into the local
    cache after a wake/reboot, then push anything the cloud is missing
    (e.g. rows from the repo-fresh local file on first deploy)."""
    try:
        cloud_log, marker = _pull_login_history_cloud()
        if cloud_log is None:
            return
        merged = _merge_into_local_log(cloud_log, marker)
        if merged is None:
            return
        with _LOGIN_CLOUD_STATE_LOCK:
            _LOGIN_CLOUD_STATE["initial_done"] = True
            _LOGIN_CLOUD_STATE["cleared_before_ts"] = max(
                float(_LOGIN_CLOUD_STATE.get("cleared_before_ts") or 0.0),
                float(marker or 0.0))
        if len(merged) != len(cloud_log):
            _schedule_login_history_cloud_push()
    except Exception:
        pass
    finally:
        with _LOGIN_CLOUD_STATE_LOCK:
            _LOGIN_CLOUD_STATE["initial_running"] = False

def _ensure_login_history_cloud_sync():
    """Starts the one-time cloud pull in a background thread (non-blocking).
    Retries at most every _LOGIN_CLOUD_RETRY_SECONDS after a failure."""
    try:
        now_ts = time.time()
        with _LOGIN_CLOUD_STATE_LOCK:
            if _LOGIN_CLOUD_STATE.get("initial_done") or _LOGIN_CLOUD_STATE.get("initial_running"):
                return
            if (now_ts - float(_LOGIN_CLOUD_STATE.get("initial_attempt_ts") or 0.0)) < _LOGIN_CLOUD_RETRY_SECONDS:
                return
            _LOGIN_CLOUD_STATE["initial_attempt_ts"] = now_ts
            _LOGIN_CLOUD_STATE["initial_running"] = True
        threading.Thread(
            target=_login_cloud_initial_sync_loop,
            name="login-history-cloud-sync",
            daemon=True,
        ).start()
    except Exception:
        try:
            with _LOGIN_CLOUD_STATE_LOCK:
                _LOGIN_CLOUD_STATE["initial_running"] = False
        except Exception:
            pass

def _schedule_login_history_cloud_push():
    """Snapshots the local log and pushes it to the cloud in a background
    thread (coalesced: rapid events just replace the pending snapshot).
    Heartbeats do not call this -- only login/logout/auto-close/clear."""
    try:
        with LOGIN_HISTORY_LOCK:
            snapshot = copy.deepcopy(_read_login_log_unlocked())
        with _LOGIN_CLOUD_STATE_LOCK:
            _LOGIN_CLOUD_STATE["pending_snapshot"] = snapshot
            _LOGIN_CLOUD_STATE["pending_cleared_before"] = float(
                _LOGIN_CLOUD_STATE.get("cleared_before_ts") or 0.0)
            if _LOGIN_CLOUD_STATE.get("push_running"):
                return
            _LOGIN_CLOUD_STATE["push_running"] = True
        threading.Thread(
            target=_login_cloud_push_loop,
            name="login-history-cloud-push",
            daemon=True,
        ).start()
    except Exception:
        try:
            with _LOGIN_CLOUD_STATE_LOCK:
                _LOGIN_CLOUD_STATE["push_running"] = False
        except Exception:
            pass

def _login_cloud_push_loop():
    _failed_snapshot = None
    try:
        while True:
            with _LOGIN_CLOUD_STATE_LOCK:
                snapshot = _LOGIN_CLOUD_STATE.get("pending_snapshot")
                marker = float(_LOGIN_CLOUD_STATE.get("pending_cleared_before") or 0.0)
                _LOGIN_CLOUD_STATE["pending_snapshot"] = None
            if snapshot is None:
                break
            # sync pulls the latest cloud log and merges before writing, so
            # this snapshot can neither clobber newer cloud rows nor
            # resurrect rows cleared in the meantime. [] is a valid snapshot.
            merged = _sync_login_history_cloud(snapshot, marker)
            if merged is None:
                # Keep the snapshot for the next retry instead of losing it
                # silently, but do NOT retry immediately (the finally block
                # below must not restart us for this same failed snapshot,
                # or a cloud outage would spin here hammering the API).
                # The next login/logout/load-triggered schedule restarts us.
                with _LOGIN_CLOUD_STATE_LOCK:
                    if _LOGIN_CLOUD_STATE.get("pending_snapshot") is None:
                        _LOGIN_CLOUD_STATE["pending_snapshot"] = snapshot
                        _LOGIN_CLOUD_STATE["pending_cleared_before"] = marker
                        _failed_snapshot = snapshot
                break
            _merge_into_local_log(merged, marker)
    except Exception:
        pass
    finally:
        restart = False
        try:
            with _LOGIN_CLOUD_STATE_LOCK:
                _LOGIN_CLOUD_STATE["push_running"] = False
                pending = _LOGIN_CLOUD_STATE.get("pending_snapshot")
                # Restart only if a NEWER snapshot arrived while we ran;
                # never for the snapshot we just failed to push.
                restart = pending is not None and pending is not _failed_snapshot
        except Exception:
            pass
        if restart:
            _schedule_login_history_cloud_push()

def _apply_logout(entry, logout_ts, auto=False):
    """Stores logout date/time on a login entry (Saudi time)."""
    entry["logout_ts"] = float(logout_ts)
    entry["logout_date"], entry["logout_time"] = _saudi_parts(logout_ts)
    entry["auto_closed"] = bool(auto)

def _login_display_name(username, user_obj=None):
    """Display name for login records (Arabic name preferred)."""
    u_clean = str(username).lower().strip() if username else "user"
    if isinstance(user_obj, dict):
        fn_ar = str(user_obj.get("first_name_ar", "") or "").strip()
        fa_ar = str(user_obj.get("father_name_ar", "") or "").strip()
        if fn_ar or fa_ar:
            return f"{fn_ar} {fa_ar}".strip()
        fn_en = str(user_obj.get("first_name_en", "") or "").strip()
        fa_en = str(user_obj.get("father_name_en", "") or "").strip()
        if fn_en or fa_en:
            return f"{fn_en} {fa_en}".strip()
    return u_clean

def record_login_event(username, user_obj=None):
    """Appends a login event (username + date + time) to login_history.json."""
    try:
        if not username:
            return
        _ensure_login_history_cloud_sync()
        u_clean = str(username).lower().strip()
        now = get_saudi_time()
        now_ts = time.time()
        session_id = uuid.uuid4().hex
        # Remember which history row belongs to this browser session
        try:
            st.session_state["login_session_id"] = session_id
        except Exception:
            pass
        _register_streamlit_session(u_clean, session_id)
        entry = {
            "username": u_clean,
            "display_name": _login_display_name(u_clean, user_obj),
            "role": (user_obj.get("role", "") if isinstance(user_obj, dict) else ""),
            "session_id": session_id,
            "ts": now_ts,
            "last_seen_ts": now_ts,
            "date": now.strftime("%Y-%m-%d"),
            "time": now.strftime("%I:%M %p").replace("AM", "ص").replace("PM", "م"),
            "logout_ts": None,
            "logout_date": None,
            "logout_time": None,
            "auto_closed": False,
        }
        with LOGIN_HISTORY_LOCK:
            log = _read_login_log_unlocked()
            # A new login from this user means any earlier open tracked session
            # has ended (typically browser closed without logout, or a server
            # where the disconnect event arrived late). Close it using its own
            # last heartbeat as logout time. If that other session is actually
            # still alive (second device/tab), its next heartbeat re-opens it.
            for old in log:
                if not isinstance(old, dict):
                    continue
                if str(old.get("username", "")).lower().strip() != u_clean:
                    continue
                old_sid = old.get("session_id")
                if not old_sid or old_sid == session_id or old.get("logout_ts") is not None:
                    continue
                try:
                    prev_ts = min(float(old.get("last_seen_ts") or old.get("ts") or now_ts), now_ts)
                except Exception:
                    prev_ts = now_ts
                _apply_logout(old, prev_ts, auto=True)
            log.append(entry)
            _write_login_log_unlocked(log)
        # Mirror to Google Sheets so the record survives a Streamlit sleep.
        _schedule_login_history_cloud_push()
    except Exception:
        pass

def record_logout_event(username, session_id=None, auto=False):
    """Records the logout time for an open session of the given user.

    When session_id is provided the exact session is closed; otherwise the
    latest open session of that user is used (legacy fallback).
    """
    try:
        if not username:
            return
        u_clean = str(username).lower().strip()
        logout_ts = time.time()
        with LOGIN_HISTORY_LOCK:
            log = _read_login_log_unlocked()
            if not log:
                return
            changed = False
            for entry in reversed(log):
                if not isinstance(entry, dict):
                    continue
                if str(entry.get("username", "")).lower().strip() != u_clean:
                    continue
                if entry.get("logout_ts") is not None:
                    continue
                if session_id and entry.get("session_id") != session_id:
                    continue
                _apply_logout(entry, logout_ts, auto=auto)
                changed = True
                break
            if changed:
                _write_login_log_unlocked(log)
        if changed:
            _schedule_login_history_cloud_push()
    except Exception:
        pass

def _get_streamlit_session_id():
    """Returns the current Streamlit (websocket) session id, if available."""
    try:
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        try:
            ctx = get_script_run_ctx(suppress_warning=True)
        except TypeError:
            ctx = get_script_run_ctx()
        return getattr(ctx, "session_id", None) if ctx else None
    except Exception:
        return None

def _get_streamlit_active_session_checker():
    """Returns Streamlit's is_active_session callable, or None if unavailable."""
    try:
        from streamlit.runtime import Runtime
        rt = getattr(Runtime, "_instance", None)
        if rt is None:
            return None
        mgr = getattr(rt, "_session_mgr", None)
        checker = getattr(mgr, "is_active_session", None)
        return checker if callable(checker) else None
    except Exception:
        return None

def _is_streamlit_runtime_session_active(streamlit_session_id):
    """Returns True/False if Streamlit's runtime knows whether this websocket
    session is still active, or None when that cannot be determined."""
    try:
        checker = _get_streamlit_active_session_checker()
        if not callable(checker):
            return None
        return bool(checker(streamlit_session_id))
    except Exception:
        return None

def _is_current_streamlit_run_stale():
    """True when this script run belongs to a websocket session that already
    disconnected. Blocks in-flight scripts/fragments from re-opening or
    refreshing a login row after the browser was closed."""
    try:
        st_sid = _get_streamlit_session_id()
        if not st_sid:
            return False
        return _is_streamlit_runtime_session_active(st_sid) is False
    except Exception:
        return False

def _register_streamlit_session(username, login_session_id):
    """Links the current Streamlit websocket session to its login-history row."""
    try:
        st_sid = _get_streamlit_session_id()
        if not st_sid or not login_session_id:
            return
        if _is_streamlit_runtime_session_active(st_sid) is False:
            return
        with ACTIVE_STREAMLIT_SESSIONS_LOCK:
            ACTIVE_STREAMLIT_SESSIONS[st_sid] = {
                "username": str(username or "").lower().strip(),
                "login_session_id": login_session_id,
                "ts": time.time(),
            }
    except Exception:
        pass

def _login_session_recently_disconnected(login_session_id):
    """True if this login row was just closed because its browser disconnected.

    Guards against an in-flight heartbeat/rerun re-opening the row right after
    the close. After a short guard window a real heartbeat means the session
    reconnected (e.g. network blip), so the row may be re-opened.
    """
    if not login_session_id:
        return False
    try:
        with ACTIVE_STREAMLIT_SESSIONS_LOCK:
            ts = DISCONNECTED_LOGIN_SESSIONS.get(login_session_id)
            if ts is None:
                return False
            if (time.time() - ts) < 5:
                return True
            DISCONNECTED_LOGIN_SESSIONS.pop(login_session_id, None)
            return False
    except Exception:
        return False

def _on_streamlit_session_disconnect(streamlit_session_id):
    """Records logout the moment a browser tab/window disconnects.

    Runs on Streamlit's event-loop thread (no st.session_state access).
    Marked auto=True so a reconnecting session (page refresh / brief network
    drop) re-opens the row via its next heartbeat.
    """
    try:
        if not streamlit_session_id:
            return
        with ACTIVE_STREAMLIT_SESSIONS_LOCK:
            info = ACTIVE_STREAMLIT_SESSIONS.pop(streamlit_session_id, None)
            login_sid = info.get("login_session_id") if info else None
            if login_sid:
                now_ts = time.time()
                DISCONNECTED_LOGIN_SESSIONS[login_sid] = now_ts
                # prune old guard entries
                for sid_key in [k for k, v in DISCONNECTED_LOGIN_SESSIONS.items() if now_ts - v > 3600]:
                    DISCONNECTED_LOGIN_SESSIONS.pop(sid_key, None)
        if not info:
            return
        username = info.get("username")
        if username and login_sid:
            record_logout_event(username, login_sid, auto=True)
    except Exception:
        pass

def _install_streamlit_disconnect_hook():
    """Patches Runtime.disconnect_session once per process so closing the
    browser writes the logout date/time immediately (not after a delay)."""
    try:
        import streamlit.runtime as _st_runtime
        runtime_cls = getattr(_st_runtime, "Runtime", None)
        if runtime_cls is None:
            return False
        orig = getattr(runtime_cls, "disconnect_session", None)
        if orig is None:
            return False
        if getattr(orig, "_login_tracker_hook", False):
            return True

        def _hooked_disconnect(self, session_id, *args, **kwargs):
            try:
                _on_streamlit_session_disconnect(session_id)
            except Exception:
                pass
            return orig(self, session_id, *args, **kwargs)

        _hooked_disconnect._login_tracker_hook = True
        runtime_cls.disconnect_session = _hooked_disconnect
        return True
    except Exception:
        return False

def _sweep_disconnected_streamlit_sessions():
    """Closes login rows whose websocket session is no longer active.

    Supplements the disconnect hook: if the hook was not invoked (different
    server/proxy behavior on hosting), the runtime's active-session table is
    checked periodically and the row is closed within a few seconds.
    """
    try:
        checker = _get_streamlit_active_session_checker()
        if not callable(checker):
            return
        stale = []
        now_ts = time.time()
        with ACTIVE_STREAMLIT_SESSIONS_LOCK:
            for st_sid, info in list(ACTIVE_STREAMLIT_SESSIONS.items()):
                try:
                    active = bool(checker(st_sid))
                except Exception:
                    active = True
                if active:
                    continue
                ACTIVE_STREAMLIT_SESSIONS.pop(st_sid, None)
                if not isinstance(info, dict):
                    continue
                login_sid = info.get("login_session_id")
                username = info.get("username")
                if login_sid:
                    DISCONNECTED_LOGIN_SESSIONS[login_sid] = now_ts
                    stale.append((username, login_sid))
            for sid_key in [k for k, v in DISCONNECTED_LOGIN_SESSIONS.items() if now_ts - v > 3600]:
                DISCONNECTED_LOGIN_SESSIONS.pop(sid_key, None)
        for username, login_sid in stale:
            if username and login_sid:
                record_logout_event(username, login_sid, auto=True)
    except Exception:
        pass

def _login_session_reaper_loop():
    """Background loop: closes login rows of disconnected/stale browser sessions."""
    tick = 0
    while True:
        try:
            time.sleep(5)
        except Exception:
            pass
        try:
            _sweep_disconnected_streamlit_sessions()
        except Exception:
            pass
        tick += 1
        # Reconcile stale heartbeats every ~15 seconds
        if tick % 3 == 0:
            try:
                reconcile_open_login_sessions(force=True)
            except Exception:
                pass

def _ensure_login_reaper_started():
    try:
        if not try_claim_login_reaper():
            return
        t = threading.Thread(
            target=_login_session_reaper_loop,
            name="login-session-reaper",
            daemon=True,
        )
        t.start()
    except Exception:
        pass

def ensure_login_session_id(username):
    """Returns the current login session id, attaching a legacy open row if needed.

    Sessions that were already logged in before this tracking existed have no
    session_id yet; the latest open record for the user is adopted so it can
    still receive heartbeats and be auto-closed later.
    """
    try:
        sid = st.session_state.get("login_session_id")
    except Exception:
        sid = None
    if _is_current_streamlit_run_stale():
        return sid
    if sid:
        if _login_session_recently_disconnected(sid):
            return sid
        _register_streamlit_session(username, sid)
        return sid
    if not username:
        return None
    sid = uuid.uuid4().hex
    u_clean = str(username).lower().strip()
    try:
        now_ts = time.time()
        _adopted = False
        with LOGIN_HISTORY_LOCK:
            log = _read_login_log_unlocked()
            for entry in reversed(log):
                if not isinstance(entry, dict):
                    continue
                if str(entry.get("username", "")).lower().strip() != u_clean:
                    continue
                if entry.get("logout_ts") is not None:
                    continue
                entry["session_id"] = sid
                entry["last_seen_ts"] = now_ts
                entry["auto_closed"] = False
                _write_login_log_unlocked(log)
                _adopted = True
                break
        if _adopted:
            _schedule_login_history_cloud_push()
        st.session_state["login_session_id"] = sid
        _register_streamlit_session(u_clean, sid)
    except Exception:
        pass
    return sid

def _touch_login_session_heartbeat(session_id, username=None):
    """Refreshes last_seen_ts of this session's open login record.

    Also re-opens a record that was auto-closed while the browser was only
    suspended (mobile/background tab): a live heartbeat proves the user is
    still inside the app.
    """
    if not session_id:
        return
    if _is_current_streamlit_run_stale():
        return
    if _login_session_recently_disconnected(session_id):
        return
    try:
        now_ts = time.time()
        with LOGIN_HISTORY_LOCK:
            log = _read_login_log_unlocked()
            if not log:
                return
            changed = False
            for entry in reversed(log):
                if not isinstance(entry, dict) or entry.get("session_id") != session_id:
                    continue
                if entry.get("logout_ts") is not None:
                    if entry.get("auto_closed"):
                        entry["logout_ts"] = None
                        entry["logout_date"] = None
                        entry["logout_time"] = None
                        entry["auto_closed"] = False
                        entry["last_seen_ts"] = now_ts
                        changed = True
                elif now_ts - float(entry.get("last_seen_ts") or 0) >= 15:
                    entry["last_seen_ts"] = now_ts
                    changed = True
                break
            if changed:
                _write_login_log_unlocked(log)
    except Exception:
        pass

def reconcile_open_login_sessions(grace_seconds=LOGIN_SESSION_GRACE_SECONDS, force=False):
    """Auto-closes login records whose browser stopped sending heartbeats.

    This is what fills the logout date/time when a user closes the browser
    without pressing the logout button: the logout time is the last heartbeat
    received from that session.
    """
    global _login_last_reconcile_ts
    now_ts = time.time()
    if not force and (now_ts - _login_last_reconcile_ts) < 60:
        return
    _login_last_reconcile_ts = now_ts
    try:
        current_sid = None
        try:
            # Only touch st.session_state inside a real Streamlit script run
            # (background threads have no ScriptRunContext)
            if _get_streamlit_session_id():
                current_sid = st.session_state.get("login_session_id")
        except Exception:
            pass
        changed = False
        with LOGIN_HISTORY_LOCK:
            log = _read_login_log_unlocked()
            if not log:
                return
            for entry in log:
                if not isinstance(entry, dict) or entry.get("logout_ts") is not None:
                    continue
                sid = entry.get("session_id")
                # Legacy rows (no session_id) are left untouched
                if not sid or sid == current_sid:
                    continue
                last_seen = entry.get("last_seen_ts") or entry.get("ts") or 0
                if last_seen and (now_ts - float(last_seen)) > grace_seconds:
                    _apply_logout(entry, last_seen, auto=True)
                    changed = True
            if changed:
                _write_login_log_unlocked(log)
        if changed:
            _schedule_login_history_cloud_push()
    except Exception:
        pass

def inject_browser_close_logout_script(username):
    """Inject JavaScript that signals logout when the browser tab/window is closed or hidden.
    Uses sendBeacon (most reliable on unload) with beforeunload/pagehide fallback."""
    if st.session_state.get("_is_mobile_app"):
        return
    safe_user = str(username).replace("\\", "\\\\").replace('"', '\\"')
    script = f"""
    <script>
    (function() {{
        if (window.AndroidBridge || (window.parent && window.parent.AndroidBridge)) return;
        var username = "{safe_user}";
        function signalLogout() {{
            try {{
                var url = new URL(window.location.href);
                url.searchParams.set('logout', 'close');
                url.searchParams.set('user', username);
                url.searchParams.set('ts', String(Date.now()));
                if (navigator.sendBeacon) {{
                    navigator.sendBeacon(url.toString());
                }} else {{
                    window.location.replace(url.toString());
                }}
            }} catch(e) {{}}
        }}
        window.addEventListener('beforeunload', signalLogout);
        window.addEventListener('pagehide', signalLogout);
    }})();
    </script>
    """
    st.html(script)

def load_login_history():
    """Returns login log list (oldest first)."""
    try:
        # After a wake/reboot the local file is the stale repo copy; make
        # sure the one-time cloud pull is running so cloud entries (the
        # source of truth) merge back in even if nobody logged in yet.
        _ensure_login_history_cloud_sync()
        # Retry a previously failed cloud push (e.g. Sheets was briefly
        # unreachable at login time) so its snapshot is not stranded.
        with _LOGIN_CLOUD_STATE_LOCK:
            _pending_stuck = (_LOGIN_CLOUD_STATE.get("pending_snapshot") is not None
                              and not _LOGIN_CLOUD_STATE.get("push_running"))
        if _pending_stuck:
            _schedule_login_history_cloud_push()
    except Exception:
        pass
    try:
        with LOGIN_HISTORY_LOCK:
            return _read_login_log_unlocked()
    except Exception:
        pass
    return []

def clear_login_history():
    """Clears the login history locally AND in the cloud sheet.

    The clear timestamp is stored in the cloud meta sheet so entries from
    before the clear cannot resurrect after a restart (stale local repo
    copy / stale cloud rows are discarded by ts <= cleared_before_ts).
    """
    try:
        cleared_ts = time.time()
        with _LOGIN_CLOUD_STATE_LOCK:
            _LOGIN_CLOUD_STATE["cleared_before_ts"] = max(
                float(_LOGIN_CLOUD_STATE.get("cleared_before_ts") or 0.0), cleared_ts)
            if _LOGIN_CLOUD_STATE.get("pending_snapshot") is not None:
                _LOGIN_CLOUD_STATE["pending_cleared_before"] = max(
                    float(_LOGIN_CLOUD_STATE.get("pending_cleared_before") or 0.0), cleared_ts)
        # Clear the cloud first (with retries inside); if it is unreachable
        # the scheduled sync below still propagates the marker on retry.
        try:
            _clear_login_history_cloud(cleared_ts)
        except Exception:
            pass
        with LOGIN_HISTORY_LOCK:
            _write_login_log_unlocked([])
        _schedule_login_history_cloud_push()
        return True
    except Exception:
        return False

# ─────────────────────────────────────────────────────────────────────────────
# Employee activity tracking helpers (page visits, searches, worker actions)
# ─────────────────────────────────────────────────────────────────────────────

def _activity_track(action, summary_ar="", summary_en="", target="", details=None, page=None):
    """Records an activity event for the current logged-in user (best effort)."""
    try:
        user = st.session_state.get("user")
        if not isinstance(user, dict) or not user.get("username"):
            return None
        try:
            if _is_current_streamlit_run_stale():
                return None
        except Exception:
            pass
        username = str(user.get("username", "")).lower().strip()
        if not username:
            return None
        sid = None
        try:
            sid = st.session_state.get("login_session_id")
            if not sid:
                sid = ensure_login_session_id(username)
        except Exception:
            sid = None
        cur_page = page or st.session_state.get("page", "dashboard")
        return log_activity(
            username=username,
            display_name=activity_display_name(user, username),
            role=user.get("role", ""),
            session_id=sid,
            page=cur_page,
            action=action,
            summary_ar=summary_ar,
            summary_en=summary_en,
            target=target,
            details=details or {},
        )
    except Exception:
        return None

def _track_page_visit(page):
    """Logs page entry and previous page dwell time once per navigation."""
    try:
        if not isinstance(st.session_state.get("user"), dict):
            return
        try:
            if _is_current_streamlit_run_stale():
                return
        except Exception:
            pass
        now_ts = time.time()
        prev_page = st.session_state.get("_activity_current_page")
        if prev_page == page:
            return
        prev_started = st.session_state.get("_activity_page_started_ts")
        if prev_page:
            try:
                dwell = max(0, int(round(now_ts - float(prev_started)))) if prev_started else 0
            except Exception:
                dwell = 0
            p_ar, p_en = activity_page_label(prev_page)
            _activity_track(
                "page_leave",
                summary_ar=f"غادر صفحة {p_ar} — المدة: {activity_format_duration(dwell, True)}",
                summary_en=f"Left {p_en} — duration: {activity_format_duration(dwell, False)}",
                target=p_ar,
                details={"page": prev_page, "duration_seconds": dwell},
                page=prev_page,
            )
        p_ar, p_en = activity_page_label(page)
        _activity_track(
            "page_view",
            summary_ar=f"فتح صفحة {p_ar}",
            summary_en=f"Opened {p_en}",
            target=p_ar,
            details={"page": page},
            page=page,
        )
        st.session_state["_activity_current_page"] = page
        st.session_state["_activity_page_started_ts"] = now_ts
        st.session_state.pop("_activity_last_worker_view", None)
    except Exception:
        pass

def _finish_activity_page():
    """Logs leaving the current page (used on explicit logout)."""
    try:
        prev_page = st.session_state.get("_activity_current_page")
        if not prev_page:
            return
        started = st.session_state.get("_activity_page_started_ts")
        try:
            dwell = max(0, int(round(time.time() - float(started)))) if started else 0
        except Exception:
            dwell = 0
        p_ar, p_en = activity_page_label(prev_page)
        _activity_track(
            "page_leave",
            summary_ar=f"غادر صفحة {p_ar} — المدة: {activity_format_duration(dwell, True)}",
            summary_en=f"Left {p_en} — duration: {activity_format_duration(dwell, False)}",
            target=p_ar,
            details={"page": prev_page, "duration_seconds": dwell},
            page=prev_page,
        )
        st.session_state.pop("_activity_current_page", None)
        st.session_state.pop("_activity_page_started_ts", None)
    except Exception:
        pass

def _worker_cell_text(value):
    try:
        if value is None:
            return ""
        import pandas as _pd
        try:
            missing = _pd.isna(value)
            if isinstance(missing, bool) and missing:
                return ""
        except Exception:
            pass
        text = str(value).strip()
        if text.lower() in ("nan", "none", "null", "<na>", "nat"):
            return ""
        if text.endswith(".0") and text[:-2].isdigit():
            text = text[:-2]
        return text
    except Exception:
        return ""

def _extract_worker_identity(worker_row):
    """Extracts worker name/phone/nationality/job from a row (Series/dict)."""
    out = {"name": "", "phone": "", "nationality": "", "job": ""}
    try:
        items = []
        if isinstance(worker_row, dict):
            items = list(worker_row.items())
        elif hasattr(worker_row, "items"):
            items = list(worker_row.items())
        elif hasattr(worker_row, "index"):
            items = [(k, worker_row[k]) for k in worker_row.index]
        norm_items = []
        for k, v in items:
            k_norm = " ".join(str(k).lower().replace("?", "").replace("↓", "").strip(": ").split())
            val = _worker_cell_text(v)
            if val:
                norm_items.append((k_norm, str(k), val))

        def first_exact(aliases):
            for alias in aliases:
                a = " ".join(str(alias).lower().replace("?", "").replace("↓", "").strip(": ").split())
                for kn, _, val in norm_items:
                    if kn == a:
                        return val
            return ""

        def first_contains(keywords):
            for kw in keywords:
                for kn, _, val in norm_items:
                    if kw in kn:
                        return val
            return ""

        name = first_exact(["full name", "الاسم الكامل", "name", "الاسم", "worker name", "اسم العامل"])
        if not name:
            name = first_contains(["full name", "الاسم الكامل", "worker name", "اسم العامل"])
        phone = first_exact([
            "phone", "phone number", "mobile", "mobile number", "mobile no",
            "رقم الجوال", "رقم الهاتف", "رقم الموبايل", "الهاتف", "الجوال", "جوال", "هاتف", "موبايل",
        ])
        if not phone:
            phone = first_contains(["phone", "mobile", "whatsapp", "هاتف", "جوال", "موبايل"])
        if phone and sum(ch.isdigit() for ch in phone) < 6:
            phone = ""
        nationality = first_exact(["nationality", "الجنسية", "جنسية"])
        if not nationality:
            nationality = first_contains(["nationality", "الجنسية"])
        job = first_exact([
            "الوظيفة المطلوبة", "الوظيفه المطلوبه", "which job are you looking for",
            "targeted job title", "job", "الوظيفة", "المهنة في الإقامة", "occupation listed on your iqama",
        ])
        if not job:
            job = first_contains(["job", "وظيفة", "مهنة", "profession"])
        out["name"] = name
        out["phone"] = phone
        out["nationality"] = nationality
        out["job"] = job
    except Exception:
        pass
    return out

def _track_worker_view(worker_row, source="search", extra=None):
    """Logs opening/viewing a worker profile (deduped per current selection)."""
    try:
        ident = _extract_worker_identity(worker_row)
        name = ident.get("name") or "عامل بدون اسم"
        phone = ident.get("phone") or ""
        key = f"{source}|{name}|{phone}|{ident.get('nationality','')}"
        if st.session_state.get("_activity_last_worker_view") == key:
            return
        target = f"{name} — {phone}" if phone else name
        summary_ar = f"عرض بيانات العامل: {name}" + (f" — الهاتف: {phone}" if phone else "")
        summary_en = f"Viewed worker: {name}" + (f" — phone: {phone}" if phone else "")
        details = dict(ident)
        details["source"] = source
        if isinstance(extra, dict):
            details.update(extra)
        _activity_track("worker_view", summary_ar=summary_ar, summary_en=summary_en, target=target, details=details)
        st.session_state["_activity_last_worker_view"] = key
    except Exception:
        pass

def _describe_search_filters(filters):
    """Returns (Arabic, English) human-readable summary of active filters."""
    try:
        f = filters if isinstance(filters, dict) else {}
        ar_parts, en_parts = [], []
        if f.get("age_enabled"):
            ar_parts.append(f"العمر: {f.get('age_min')}–{f.get('age_max')}")
            en_parts.append(f"Age: {f.get('age_min')}-{f.get('age_max')}")
        if f.get("contract_enabled"):
            ar_parts.append(f"انتهاء العقد: {f.get('contract_end_start')} إلى {f.get('contract_end_end')}")
            en_parts.append(f"Contract end: {f.get('contract_end_start')} to {f.get('contract_end_end')}")
        if f.get("date_enabled"):
            ar_parts.append(f"تاريخ التسجيل: {f.get('date_start')} إلى {f.get('date_end')}")
            en_parts.append(f"Registration: {f.get('date_start')} to {f.get('date_end')}")
        if f.get("expired_only"):
            ar_parts.append("العقود المنتهية فقط")
            en_parts.append("Expired contracts only")
        if f.get("not_working_only"):
            ar_parts.append("غير موظف")
            en_parts.append("Not working")
        if f.get("no_huroob"):
            ar_parts.append("بدون بلاغ هروب")
            en_parts.append("No huroob")
        if f.get("yes_huroob"):
            ar_parts.append("عليه بلاغ هروب")
            en_parts.append("Has huroob")
        if f.get("sponsor_transfer"):
            ar_parts.append("نقل الكفالة متاح")
            en_parts.append("Sponsor transfer")
        if f.get("work_outside_city"):
            ar_parts.append("يعمل خارج المدينة")
            en_parts.append("Works outside city")
        if f.get("domestic_worker"):
            ar_parts.append("عامل منزلي")
            en_parts.append("Domestic worker")
        if f.get("transfer_count"):
            ar_parts.append(f"عدد مرات النقل: {f.get('transfer_count')}")
            en_parts.append(f"Transfer count: {f.get('transfer_count')}")
        if f.get("ready_to_work"):
            val_ar = "نعم" if f.get("ready_to_work") == "Yes" else "لا"
            val_en = f.get("ready_to_work")
            ar_parts.append(f"جاهز للعمل: {val_ar}")
            en_parts.append(f"Ready to work: {val_en}")
        if f.get("iqama_valid"):
            val_ar = "نعم" if f.get("iqama_valid") == "Yes" else "لا"
            val_en = f.get("iqama_valid")
            ar_parts.append(f"الإقامة سارية: {val_ar}")
            en_parts.append(f"Iqama valid: {val_en}")
        if f.get("experience_op") or f.get("experience_val") is not None:
            ar_parts.append(f"الخبرة: {f.get('experience_op') or ''} {f.get('experience_val')}")
            en_parts.append(f"Experience: {f.get('experience_op') or ''} {f.get('experience_val')}")
        return ", ".join(ar_parts), ", ".join(en_parts)
    except Exception:
        return "", ""

def _track_worker_action(action, worker_row, source="search", summary_ar="", summary_en="", extra=None):
    """Logs a worker-level action with worker name + phone for audit reports."""
    try:
        ident = _extract_worker_identity(worker_row)
        name = ident.get("name") or "عامل بدون اسم"
        phone = ident.get("phone") or ""
        if not summary_ar:
            act_ar, act_en = activity_action_label(action)
            summary_ar = f"{act_ar}: {name}" + (f" — الهاتف: {phone}" if phone else "")
            summary_en = f"{act_en}: {name}" + (f" — phone: {phone}" if phone else "")
        target = f"{name} — {phone}" if phone else name
        details = dict(ident)
        details["source"] = source
        details["source_page"] = st.session_state.get("page", "search")
        if isinstance(extra, dict):
            details.update(extra)
        return _activity_track(action, summary_ar=summary_ar, summary_en=summary_en, target=target, details=details)
    except Exception:
        return None


def _track_search_event(query, filters, results_obj, source_page=None):
    """Logs a smart search/filter operation with query, filters and ALL matched worker names + phones."""
    try:
        workers = []
        previews = []
        count = 0
        truncated = False
        try:
            def _collect_worker(row):
                ident = _extract_worker_identity(row)
                nm = str(ident.get("name", "") or "").strip()
                ph = str(ident.get("phone", "") or "").strip()
                if nm or ph:
                    return ident, {"name": nm, "phone": ph}
                return None, None

            def _add_row(row):
                nonlocal truncated
                ident, item = _collect_worker(row)
                if item:
                    if len(workers) < ACTIVITY_MAX_WORKERS:
                        workers.append(item)
                    else:
                        truncated = True
                    if len(previews) < 10:
                        previews.append(ident)

            if results_obj is None:
                count = 0
            elif hasattr(results_obj, "head") and hasattr(results_obj, "columns"):
                count = int(len(results_obj))
                for _, row in results_obj.iterrows():
                    _add_row(row)
            else:
                lst = list(results_obj)
                count = len(lst)
                for row in lst:
                    if isinstance(row, dict):
                        _add_row(row)
        except Exception:
            pass
        q = str(query or "").strip()
        f_ar, f_en = _describe_search_filters(filters)
        target = q or f_ar or f_en or "تصفية"
        if len(target) > 160:
            target = target[:159] + "…"
        ar_parts = []
        en_parts = []
        if q:
            ar_parts.append(f"بحث عن «{q}»")
            en_parts.append(f"Searched for \"{q}\"")
        else:
            ar_parts.append("تصفية بدون نص بحث")
            en_parts.append("Filter without search text")
        if f_ar:
            ar_parts.append(f"الفلاتر: {f_ar}")
        if f_en:
            en_parts.append(f"Filters: {f_en}")
        ar_parts.append(f"النتائج: {count}")
        en_parts.append(f"Results: {count}")
        details = {
            "query": q,
            "filters": filters if isinstance(filters, dict) else {},
            "result_count": count,
            "results_preview": previews,
            "workers": workers,
            "workers_count": len(workers),
        }
        if truncated:
            details["workers_truncated"] = True
        _activity_track(
            "search",
            summary_ar=" — ".join(ar_parts),
            summary_en=" — ".join(en_parts),
            target=target,
            details=details,
            page=source_page or st.session_state.get("page", "search"),
        )
    except Exception:
        pass

def _copy_text_to_clipboard(text):
    """Injects JS that copies text to the browser clipboard (with fallback)."""
    try:
        safe_text = json.dumps(str(text), ensure_ascii=False)
        st.html(
            f"""
            <script>
            (function() {{
                var text = {safe_text};
                function fallbackCopy() {{
                    try {{
                        var ta = document.createElement('textarea');
                        ta.value = text;
                        ta.style.position = 'fixed';
                        ta.style.opacity = '0';
                        document.body.appendChild(ta);
                        ta.focus();
                        ta.select();
                        document.execCommand('copy');
                        document.body.removeChild(ta);
                    }} catch (e) {{}}
                }}
                try {{
                    if (navigator.clipboard && navigator.clipboard.writeText) {{
                        navigator.clipboard.writeText(text).catch(function() {{ fallbackCopy(); }});
                    }} else {{
                        fallbackCopy();
                    }}
                }} catch (e) {{ fallbackCopy(); }}
            }})();
            </script>
            """,
            unsafe_allow_javascript=True,
        )
    except Exception:
        pass

def _saudi_date_str(ts):
    try:
        dt = datetime.fromtimestamp(float(ts), SAUDI_TZ)
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return ""

def get_last_login_map():
    """Maps username -> latest login entry."""
    latest = {}
    for e in load_login_history():
        if isinstance(e, dict) and e.get("username"):
            latest[str(e["username"]).lower().strip()] = e
    return latest

def get_online_users_html(auth_manager, current_user, lang='ar'):
    """Generates clean HTML badges for online connected users."""
    # Distinct readable color per username (deterministic via md5)
    _USER_COLORS = ["#D4AF37", "#00E5FF", "#FF6B9D", "#4ADE80", "#FB923C",
                    "#C084FC", "#FDE047", "#38BDF8", "#F87171", "#2DD4BF",
                    "#A3E635", "#A5B4FC"]

    def _ucolor(username):
        try:
            import hashlib as _hl
            _d = _hl.md5(str(username).lower().strip().encode()).hexdigest()
            return _USER_COLORS[int(_d[:8], 16) % len(_USER_COLORS)]
        except Exception:
            return "#FFFFFF"
    try:
        active_file = os.path.join(BASE_DIR, "online_users.json")
        data = {}
        now_ts = time.time()
        if os.path.exists(active_file):
            try:
                with open(active_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except:
                data = {}
        
        active_users = []
        for u, info in data.items():
            if isinstance(info, dict) and now_ts - info.get("last_seen", 0) < 300:
                active_users.append(info)
        
        curr_uname = current_user.get("username", "user").lower().strip() if isinstance(current_user, dict) else str(current_user).lower().strip()
        if not any(u.get("username") == curr_uname for u in active_users):
            fn_ar = current_user.get("first_name_ar", "") if isinstance(current_user, dict) else ""
            fa_ar = current_user.get("father_name_ar", "") if isinstance(current_user, dict) else ""
            disp = f"{fn_ar} {fa_ar}".strip() if (fn_ar or fa_ar) else curr_uname
            active_users.append({"username": curr_uname, "display_name": disp, "last_seen": now_ts})
            
        label = "المستخدمون المتصلون:" if lang == 'ar' else "Online Users:"
        last_lbl = "آخر دخول" if lang == 'ar' else "Last login"
        try:
            last_map = get_last_login_map()
        except Exception:
            last_map = {}
        
        user_badges = []
        for u_info in active_users:
            uname = u_info.get("username", "user")
            disp_name = u_info.get("display_name", uname)
            le = last_map.get(str(uname).lower().strip(), {}) if isinstance(last_map, dict) else {}
            if le.get("date") and le.get("time"):
                ll_txt = f"{last_lbl}: {le.get('date')} | {le.get('time')}"
            else:
                ll_txt = f"{last_lbl}: —"
            
            av_val = auth_manager.get_avatar(uname) if auth_manager and hasattr(auth_manager, 'get_avatar') else None
            if av_val:
                av_src = av_val if str(av_val).startswith('data:') else f"data:image/png;base64,{av_val}"
                img_html = f'<img src="{av_src}" style="width:22px;height:22px;border-radius:50%;object-fit:cover;border:1px solid #D4AF37;" />'
            else:
                img_html = '<div style="width:22px;height:22px;border-radius:50%;background:linear-gradient(135deg,#D4AF37,#8B7520);display:flex;align-items:center;justify-content:center;font-size:12px;color:#fff;">👤</div>'
                
            badge = f'''<div style="display: flex; align-items: center; gap: 8px; background: rgba(212,175,55,0.1); padding: 5px 10px; border-radius: 20px; border: 1px solid {_ucolor(uname)}55;">{img_html}<span style="color: {_ucolor(uname)}; font-size: 0.8rem; font-weight: 700; font-family: 'Cairo', sans-serif;">{disp_name}</span><span style="color: {_ucolor(uname)}; opacity: 0.75; font-size: 0.7rem; font-family: 'Cairo', sans-serif;">{ll_txt}</span><span style="width: 8px; height: 8px; background-color: #22c55e; border-radius: 50%; display: inline-block; box-shadow: 0 0 6px #22c55e;"></span></div>'''
            user_badges.append(badge)
            
        all_badges_html = "".join(user_badges)
        
        return f'''<div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-top: 5px;"><span style="color: rgba(255,255,255,0.8); font-size: 0.8rem; font-weight: 600; margin-right: 5px; font-family: 'Cairo', sans-serif;">{label}</span>{all_badges_html}</div>'''
    except Exception as e:
        return ""

def render_top_banner():
    """renders a persistent top banner with user image and welcome message."""
    user = st.session_state.user
    lang = st.session_state.lang

    if user:
        update_user_heartbeat(
            user.get('username', ''),
            user,
            ensure_login_session_id(user.get('username', '')),
        )

    # 2. Styling and Content
    if lang == 'ar':
        f_name = user.get('first_name_ar', ''); fa_name = user.get('father_name_ar', '')
        welcome_prefix = "مرحباً بك،"; program_name = "نظام السعيد المتكامل 💎"
    else:
        f_name = user.get('first_name_en', ''); fa_name = user.get('father_name_en', '')
        welcome_prefix = "Welcome,"; program_name = "Alsaeed Integrated System 💎"

    full_name = f"{f_name} {fa_name}".strip() or user.get('username', 'User')
    avatar_val = st.session_state.auth.get_avatar(user.get('username', ''))
    avatar_src = avatar_val if str(avatar_val).startswith('data:') else f'data:image/png;base64,{avatar_val}' if avatar_val else None
    
    avatar_html = f'<img src="{avatar_src}" class="banner-avatar" />' if avatar_src else '<div class="banner-avatar" style="background:linear-gradient(135deg,#D4AF37,#8B7520);display:flex;align-items:center;justify-content:center;font-size:24px;">👤</div>'

    # 3. Main Container
    with st.container():
        # Language-aware column ordering to keep Bell on the Far Left
        if lang == 'ar':
            cols = st.columns([2, 4.7, 2.5, 0.8])
            c4, c3, c2, c1 = cols[0], cols[1], cols[2], cols[3]
        else:
            cols = st.columns([0.8, 2.5, 4.7, 2])
            c1, c2, c3, c4 = cols[0], cols[1], cols[2], cols[3]
        
        with c1: # Bell & Badge at absolute left
            st.markdown(_bell_slot_html(), unsafe_allow_html=True)

        with c2: # Profile
            try:
                _lm = get_last_login_map()
                _le = _lm.get(str(user.get('username', '')).lower().strip(), {}) if isinstance(_lm, dict) else {}
                if _le.get("date") and _le.get("time"):
                    _ll = f"{t('last_login', lang)}: {_le.get('date')} | {_le.get('time')}"
                else:
                    _ll = ""
            except Exception:
                _ll = ""
            _ll_html = f'<p style="margin:0; font-size:0.7rem; color:rgba(255,255,255,0.55);">{_ll}</p>' if _ll else ''
            st.markdown(f'<div style="display:flex; align-items:center; gap:15px; margin-top:5px;">{avatar_html}<div><p style="margin:0; font-weight:700; color:white;">{welcome_prefix} {full_name}</p><p style="margin:0; font-size:0.75rem; color:#D4AF37;">{program_name}</p>{_ll_html}</div></div>', unsafe_allow_html=True)
        
        with c3:
            if user_has_permission("online_users", user):
                online_html = get_online_users_html(st.session_state.auth, user, lang)
                if online_html:
                    st.markdown(online_html, unsafe_allow_html=True)
                else:
                    st.write("")
            else:
                st.write("")
            
        with c4: # Date/Log at absolute right
            now = get_saudi_time()
            date_str = now.strftime("%Y-%m-%d")
            day_name = now.strftime("%A") if lang == 'en' else {
                'Saturday': 'السبت', 'Sunday': 'الأحد', 'Monday': 'الاثنين',
                'Tuesday': 'الثلاثاء', 'Wednesday': 'الأربعاء', 'Thursday': 'الخميس', 'Friday': 'الجمعة'
            }.get(now.strftime("%A"), now.strftime("%A"))
            time_str = now.strftime("%I:%M %p") if lang == 'en' else now.strftime("%I:%M %p").replace('AM', 'ص').replace('PM', 'م')
            st.markdown(f'<div style="text-align:right; margin-top:5px;"><p style="color:#D4AF37; font-size:0.85rem; font-weight:bold; margin:0;">{t("contract_dashboard", lang)}</p><p style="color:rgba(255,255,255,0.6); font-size:0.75rem; margin:0;">{day_name} | {date_str} | {time_str}</p></div>', unsafe_allow_html=True)

    # 4. Reliable in-app notification bell widget (Android WebView + web fallback)
    _bell_is_mobile_app = bool(st.session_state.get('_is_mobile_app'))
    _bell_is_viewer = _is_viewer_role(user) and not user_has_permission("viewer_notif_company_phone", user)
    _bell_hide_cust_details = _is_viewer_role(user) and not user_has_permission("viewer_notif_details", user)
    _bell_session_notifs = st.session_state.get('notifications', []) or []
    _bell_snapshot_notifs = (
        _notifications_from_snapshot(st.session_state.get('_last_mob_snapshot'), viewer=_bell_is_viewer)
        if _bell_is_mobile_app
        else []
    )
    if _bell_hide_cust_details:
        def _strip_cust_details(items):
            cleaned = []
            for it in (items or []):
                if isinstance(it, dict) and str(it.get("type", "")).lower() == "customer":
                    it_copy = dict(it)
                    it_copy["details"] = []
                    cleaned.append(it_copy)
                else:
                    cleaned.append(it)
            return cleaned
        _bell_session_notifs = _strip_cust_details(_bell_session_notifs)
        _bell_snapshot_notifs = _strip_cust_details(_bell_snapshot_notifs)
    _bell_user_scope = str((user.get('username', '') if isinstance(user, dict) else '') or '').strip().lower()
    _render_notification_bell(
        lang,
        _bell_session_notifs,
        _bell_snapshot_notifs,
        is_viewer=_bell_is_viewer,
        user_scope=_bell_user_scope,
    )

def dashboard():
    user = st.session_state.user
    lang = st.session_state.lang

    # Show any confirmation queued before the last st.rerun() (e.g. after delete)
    render_flash_toast()

    # Keep Android's persisted UI language synchronized with the active web UI language
    if st.session_state.get('_is_mobile_app'):
        _emit_android_bridge_js(
            f'if (br.onUiLanguageChanged) br.onUiLanguageChanged({json.dumps(lang)});'
        )

    # Persist or clear remembered login credentials in this browser right
    # after a successful login (covers both click and Enter submissions).
    _pending_remember = st.session_state.pop("_pending_remember_update", None)
    if _pending_remember:
        _emit_remember_update(_pending_remember)

    # Record restored mobile login once and ALWAYS keep the signed persistent session token
    # synchronized with Android SessionStore + localStorage (idempotent on Android side).
    if st.session_state.pop("_pending_mobile_login_record", False):
        try:
            record_login_event(user.get("username", ""), user)
        except Exception:
            pass
    _pending_mob = st.session_state.pop("_pending_mobile_login", None)
    _dash_u = str((_pending_mob or {}).get("u") or user.get("username", "") or "").strip().lower()
    _dash_pw = str(st.session_state.get("_auth_pw_hash") or user.get("password", "") or "").strip()
    _dash_tok = str((_pending_mob or {}).get("token") or (_create_mobile_token(_dash_u, _dash_pw) if (_dash_u and _dash_pw) else ""))
    _dash_disp = str(
        (_pending_mob or {}).get("display_name")
        or f"{user.get('first_name_ar', '')} {user.get('father_name_ar', '')}".strip()
        or _dash_u
    )
    if _dash_tok and (_pending_mob is not None or st.session_state.get("_is_mobile_app")):
        _emit_android_bridge_js(
            f'try {{ window.localStorage.setItem("_pls_mt", {json.dumps(_dash_tok)}); }} catch(e) {{}} '
            f'if (br.onMobileLoginSuccess) br.onMobileLoginSuccess('
            f'{json.dumps(_dash_u)}, '
            f'{json.dumps(_dash_tok)}, '
            f'{json.dumps(_dash_disp)});'
        )

    # --- 1. Ready for Welcome Animation ---
    
    # --- 2. Welcome Message ---
    if st.session_state.get('show_welcome'):
        if lang == 'ar':
            f_name = user.get('first_name_ar', '')
            fa_name = user.get('father_name_ar', '')
            sub_text = "مرحباً بك في برنامج توريد العمالة الفلبينية"
        else:
            f_name = user.get('first_name_en', '')
            fa_name = user.get('father_name_en', '')
            sub_text = "Welcome to the Contract Management System"

        full_name = f"{f_name} {fa_name}".strip()
        if not full_name: full_name = user.get('username', 'User')
        greeting = "أهلاً،" if lang == 'ar' else "Hello,"

        # Get user avatar if exists - Universal Format Detection
        username_key = user.get('username', '')
        avatar_val = st.session_state.auth.get_avatar(username_key)
        if avatar_val:
            if str(avatar_val).startswith('data:'):
                avatar_html = f'<img src="{avatar_val}" style="width:80px;height:80px;border-radius:50%;object-fit:cover;border:2px solid #D4AF37;" />'
            else:
                # Legacy fallback
                avatar_html = f'<img src="data:image/png;base64,{avatar_val}" style="width:80px;height:80px;border-radius:50%;object-fit:cover;border:2px solid #D4AF37;" />'
        else:
            avatar_html = '<div style="width:80px;height:80px;border-radius:50%;background:linear-gradient(135deg,#D4AF37,#8B7520);display:flex;align-items:center;justify-content:center;font-size:36px;">👤</div>'

        st.markdown(f"""
        <style>
        @import url('https://fonts.googleapis.com/css2?family=Cairo:wght@300;400;700&family=Inter:wght@300;400;700&display=swap');

        @keyframes wFadeIn {{
            0%   {{ opacity:0; }}
            20%  {{ opacity:1; }}
            80%  {{ opacity:1; }}
            100% {{ opacity:0; pointer-events:none; }}
        }}
        @keyframes wSlideUp {{
            0%   {{ transform:translateY(40px) scale(0.95); opacity:0; }}
            20%  {{ transform:translateY(0)    scale(1);    opacity:1; }}
            80%  {{ transform:translateY(0)    scale(1);    opacity:1; }}
            100% {{ transform:translateY(-16px) scale(0.97); opacity:0; }}
        }}
        @keyframes wShimmer {{
            0%   {{ background-position:-400% center; }}
            100% {{ background-position: 400% center; }}
        }}
        @keyframes wRing {{
            0%   {{ box-shadow:0 0 0 0 rgba(212,175,55,0.55); }}
            70%  {{ box-shadow:0 0 0 22px rgba(212,175,55,0); }}
            100% {{ box-shadow:0 0 0 0 rgba(212,175,55,0); }}
        }}
        @keyframes wStar {{
            0%,100% {{ opacity:.3; transform:scale(.8); }}
            50%     {{ opacity:1;  transform:scale(1.2); }}
        }}
        @keyframes wLineScan {{
            0%   {{ left:-100%; }}
            100% {{ left: 100%; }}
        }}

        #lux-welcome {{
            position: fixed; inset:0;
            z-index:2147483647;
            background:rgba(4,7,16,0.8);
            backdrop-filter:blur(10px);
            -webkit-backdrop-filter:blur(10px);
            display:flex; align-items:center; justify-content:center;
            animation: wFadeIn 1.2s cubic-bezier(.4,0,.2,1) forwards;
            pointer-events:none;
        }}
        #lux-welcome-card {{
            background:linear-gradient(160deg,#0d1220,#090e1d,#0e1428);
            border:1px solid rgba(212,175,55,0.22);
            border-radius:28px;
            padding:52px 68px;
            max-width:520px; width:90%; min-width: 290px;
            text-align:center;
            position:relative; overflow:hidden;
            animation:wSlideUp 1.2s cubic-bezier(.4,0,.2,1) forwards;
            box-shadow:0 40px 120px rgba(0,0,0,0.75), 0 0 60px rgba(212,175,55,0.06);
        }}
        #lux-welcome-card::before {{
            content:'';
            position:absolute; top:0; left:-100%; height:1px; width:60%;
            background:linear-gradient(90deg,transparent,rgba(212,175,55,.7),transparent);
            animation:wLineScan 2.4s linear infinite;
        }}
        .wc-avatar {{ margin:0 auto 22px; animation:wRing 2s ease-in-out infinite; width:fit-content; }}
        .wc-greet {{
            font-family:'Cairo','Inter',sans-serif;
            font-size:13px; letter-spacing:4px; text-transform:uppercase;
            color:rgba(212,175,55,.65); margin-bottom:6px;
        }}
        .wc-name {{
            font-family:'Cairo','Inter',sans-serif;
            font-size:36px; font-weight:700;
            background:linear-gradient(135deg,#fff 0%,#D4AF37 50%,#fff 100%);
            background-size:200% auto;
            -webkit-background-clip:text; -webkit-text-fill-color:transparent; background-clip:text;
            animation:wShimmer 3s linear infinite;
            line-height:1.25; margin-bottom:12px;
        }}
        .wc-div {{
            width:50px; height:2px; margin:18px auto;
            background:linear-gradient(90deg,transparent,#D4AF37,transparent); border-radius:2px;
        }}
        .wc-sub {{
            font-family:'Cairo','Inter',sans-serif;
            font-size:14px; color:rgba(255,255,255,.45);
            line-height:1.75; margin-bottom:24px;
            word-wrap: break-word; overflow-wrap: break-word;
        }}
        .wc-stars {{ display:flex; justify-content:center; gap:7px; }}
        .wc-star {{ color:#D4AF37; font-size:13px; }}
        .wc-star:nth-child(1){{animation:wStar 1.6s ease infinite .0s;}}
        .wc-star:nth-child(2){{animation:wStar 1.6s ease infinite .3s;}}
        .wc-star:nth-child(3){{animation:wStar 1.6s ease infinite .6s;}}
        .wc-star:nth-child(4){{animation:wStar 1.6s ease infinite .9s;}}
        .wc-star:nth-child(5){{animation:wStar 1.6s ease infinite 1.2s;}}
        </style>

        <div id="lux-welcome">
          <div id="lux-welcome-card">
            <div class="wc-avatar">{avatar_html}</div>
            <div class="wc-greet">{greeting}</div>
            <div class="wc-name">{full_name}</div>
            <div class="wc-div"></div>
            <div class="wc-sub">{sub_text}</div>
            <div class="wc-stars">
              <span class="wc-star">★</span><span class="wc-star">★</span>
              <span class="wc-star">★</span><span class="wc-star">★</span>
              <span class="wc-star">★</span>
            </div>
          </div>
        </div>

        <script>
        setTimeout(function() {{
            var el = document.getElementById('lux-welcome');
            if (el) {{
                el.style.opacity = '0';
                el.style.transition = 'opacity 0.4s ease';
                setTimeout(function() {{ if (el.parentNode) el.parentNode.removeChild(el); }}, 400);
            }}
        }}, 1000);
        </script>
        """, unsafe_allow_html=True)

        del st.session_state.show_welcome


    with st.sidebar:
        # --- Handle browser-close logout signal (?logout=close&user=X) ---
        # Triggered by inject_browser_close_logout_script when tab/window is closed
        _qp_close = st.query_params
        if _qp_close.get('logout') == 'close':
            _close_user = str(_qp_close.get('user', '')).strip()
            if _close_user:
                record_logout_event(_close_user)
            st.query_params.clear()
            st.rerun()

        # Use columns to force horizontal centering for the image block
        sc1, sc2, sc3 = st.columns([1, 2, 1])
        with sc2:
            if os.path.exists(IMG_PATH):
                st.image(IMG_PATH, width='stretch')
        
        # Credit text - Split into two lines for clarity (with language-specific font class)
        credit_class = "programmer-credit en" if lang == "en" else "programmer-credit"
        line1 = "برمجة" if lang == "ar" else "By:"
        line2 = "السعيد الوزان" if lang == "ar" else "Alsaeed Alwazzan"
        st.markdown(f'<div class="{credit_class}">{line1}<br>{line2}</div>', unsafe_allow_html=True)
        
        # Spacing
        st.markdown("<div style='margin-bottom: 20px;'></div>", unsafe_allow_html=True)
        
        # --- 🛡️ WhatsApp Sending Lock: Prevent navigation away while sending ---
        _wa_is_sending = st.session_state.get('wa_running', False)
        _wa_lock_nav = _wa_is_sending and st.session_state.get('page') == 'whatsapp_marketing'
        
        # Language Toggle (Using Wrapper for CSS targeting)
        st.markdown('<div class="lang-toggle-wrapper">', unsafe_allow_html=True)
        btn_label = "En" if lang == "ar" else "عربي"
        if st.button(btn_label, key="lang_btn_dashboard", width='stretch', disabled=_wa_lock_nav):
            toggle_lang()
            st.rerun()
        st.markdown('</div>', unsafe_allow_html=True)
        
        st.markdown("<div style='margin-bottom: 30px;'></div>", unsafe_allow_html=True)

        if _wa_lock_nav:
            st.warning("⚠️ " + ("جاري الإرسال عبر الواتساب... لا يمكن مغادرة الصفحة الآن" if lang == 'ar' else "WhatsApp sending in progress... Cannot leave this page"))
            # Inject JS to prevent browser tab close/refresh during sending
            st.markdown("""
            <script>
            window.addEventListener('beforeunload', function (e) {
                e.preventDefault();
                e.returnValue = 'WhatsApp sending is still in progress. Are you sure you want to leave?';
            });
            </script>
            """, unsafe_allow_html=True)

        # Navigation menu - optimized with loop
        nav_items = [
            ("dashboard", "dashboard"),
            ("smart_search", "search"),
            ("cv_translator", "translator"),
        ]
        
        for label_key, page_name in nav_items:
            if st.button(t(label_key, lang), width='stretch', disabled=_wa_lock_nav, key=f"nav_{page_name}"):
                if page_name == "search":
                    # Reset filter expander state for search page
                    for key in list(st.session_state.keys()):
                        if key.startswith("filter_expander_"):
                            del st.session_state[key]
                st.session_state.page = page_name
                st.rerun()
        
        if st.button(t("order_processing", lang), width='stretch', disabled=_wa_lock_nav, key="nav_order_processing"):
            st.session_state.page = "order_processing"
            st.session_state.op_page_number = 1
            st.session_state.op_jump_to_latest = True
            st.rerun()
        
        # Special navigation with icons
        special_nav = []
        if user_has_permission("whatsapp_marketing") or user_has_permission("whatsapp_employers"):
            special_nav.append(("📱 " + t("whatsapp_marketing", lang), "whatsapp_marketing"))
        if user_has_permission("duplicate_remover"):
            special_nav.append(("🗑️ " + t("duplicate_remover", lang), "duplicate_remover"))
        if user_has_permission("cv_privacy"):
            special_nav.append(("🔒 " + t("cv_privacy_title", lang), "cv_privacy"))
        
        for label, page_name in special_nav:
            if st.button(label, width='stretch', disabled=_wa_lock_nav, key=f"nav_{page_name}"):
                st.session_state.page = page_name
                st.rerun()
        
        # Determine Bengali Supply Visibility
        if user_has_permission("bengali_supply"):
            # PURE CSS BANGLADESH FLAG (Logic moved to global CSS)
            st.markdown('<div id="bengali-btn-wrapper">', unsafe_allow_html=True)
            
            if st.button(t("bengali_supply_title", lang), key="btn_bengali_supply_main", width='stretch', disabled=_wa_lock_nav):
                st.session_state.page = "bengali_supply"
                st.rerun()
            
            st.sidebar.markdown("</div>", unsafe_allow_html=True)

        if user_has_permission("permissions"):
            if st.button(t("permissions", lang), width='stretch', disabled=_wa_lock_nav, key="nav_permissions"):
                st.session_state.page = "permissions"
                st.rerun()
        if user_has_permission("login_history"):
            if st.button("🕓 " + t("login_history", lang), width='stretch', disabled=_wa_lock_nav, key="nav_login_history"):
                st.session_state.page = "login_history"
                st.rerun()
        if user_has_permission("employee_reports"):
            if st.button("📊 " + t("employee_reports", lang), width='stretch', disabled=_wa_lock_nav, key="nav_employee_reports"):
                st.session_state.page = "employee_reports"
                st.rerun()
        if user_has_permission("refresh_data"):
            # Refresh Data button
            refresh_notif = st.empty()
            if st.button(t("refresh_data_btn", lang), key="force_refresh_db", width='stretch'):
                with st.spinner("Refreshing data..."):
                    st.session_state.db.fetch_data(force=True)
                    st.session_state.db.fetch_customer_requests(force=True)
                st.session_state['_notif_refresh'] = ("success", "تم تحديث البيانات من Google Sheets بنجاح! ✅" if lang == 'ar' else "Data refreshed successfully! ✅")
                st.rerun()
            
            # Show refresh notification Contextually below the button
            if st.session_state.get('_notif_refresh'):
                typ, msg = st.session_state.pop('_notif_refresh')
                show_toast(msg, typ, container=refresh_notif)
        
        st.markdown("<div style='margin: 15px 0;'></div>", unsafe_allow_html=True)
        
        if st.button(t("logout", lang), type="primary", width='stretch'):
            # Record logout time before ending session
            current_user = st.session_state.get("user", {})
            if isinstance(current_user, dict) and current_user.get("username"):
                try:
                    _finish_activity_page()
                except Exception:
                    pass
                record_logout_event(
                    current_user.get("username"),
                    st.session_state.get("login_session_id"),
                )
            st.session_state.user = None
            st.session_state.pop('_auth_pw_hash', None)
            st.session_state.notifications = []
            st.session_state.notif_triggered = False
            st.session_state.pop('_last_mob_snapshot', None)
            st.session_state.pop('_notif_user_key', None)
            st.session_state.pop('_notif_feed_ids', None)
            st.session_state['_pending_mobile_logout'] = True
            # If this login had "remember me" enabled, hand the saved username
            # + persist flag to the login screen through query params so it
            # renders prefilled & checked again even when custom cookies are
            # stripped (Streamlit Cloud).
            if st.session_state.get("_remember_enabled") and st.session_state.get("_remember_username"):
                try:
                    st.query_params["_u"] = st.session_state["_remember_username"]
                    st.query_params["_p"] = "1"
                except Exception:
                    pass
            # Reset login widget state so the remembered credentials are
            # re-loaded cleanly from this browser's storage on the next login.
            for _k in list(st.session_state.keys()):
                if str(_k).startswith(("user_main", "pass_main", "persist_main")):
                    st.session_state.pop(_k, None)
            st.session_state["_login_form_gen"] = int(st.session_state.get("_login_form_gen", 0)) + 1
            for _k in ("_pending_remember_update", "_remember_enabled", "_remember_username"):
                st.session_state.pop(_k, None)
            st.html(f"""
            <script>
            (function() {{
                var exp0 = "; max-age=0; path=/;";
                // Only clear the remember token (current session), NOT saved cookies
                document.cookie = "{DEVICE_REMEMBER_COOKIE}=" + exp0;
                // Do NOT clear _rec_saved_* cookies - preserve user's "Remember Me" preference
            }})();
            </script>
            """, unsafe_allow_javascript=True)
            st.rerun()
        
        # Inject auto-logout script for browser tab/window close
        current_user = st.session_state.get("user", {})
        if isinstance(current_user, dict) and current_user.get("username"):
            inject_browser_close_logout_script(current_user.get("username"))

        # Global Deep Reset Opportunity
        st.sidebar.divider()
        with st.sidebar.expander(t("deep_reset", lang)):
            st.caption(t("deep_reset_desc", lang))
            if st.button(t("deep_reset", lang), key="sidebar_deep_reset", width='stretch'):
                # Clear all navigation and table caches
                for k in list(st.session_state.keys()):
                    if any(k.startswith(prefix) for prefix in ["dash_table_", "last_scroll_", "trans_", "search_results"]):
                        del st.session_state[k]
                st.session_state.db.fetch_data(force=True)
                flash_toast(
                    "تم تنظيف الذاكرة وتحديث البيانات بنجاح" if lang == 'ar' else "Memory cleaned and data refreshed successfully",
                    "success",
                )
                st.rerun()
            
            st.sidebar.markdown("---")
            if st.button("🗑️ " + ("مسح بيانات الدخول المحفوظة" if lang == 'ar' else "Clear Saved Login Data"), width='stretch'):
                st.html("""
                <script>
                (function() {
                    var exp0 = "; max-age=0; path=/;";
                    document.cookie = "_recruitment_remember_token=" + exp0;
                    document.cookie = "_rec_saved_user=" + exp0;
                    document.cookie = "_rec_saved_persist=" + exp0;
                    document.cookie = "_rec_saved_pass_enc=" + exp0;
                    try {
                        window.localStorage.removeItem("_rec_saved_user");
                        window.localStorage.removeItem("_rec_saved_persist");
                        window.localStorage.removeItem("_rec_saved_pass_enc");
                    } catch(e) {}
                })();
                </script>
                """, unsafe_allow_javascript=True)
                for _k in list(st.session_state.keys()):
                    if str(_k).startswith(("user_main", "pass_main", "persist_main")):
                        st.session_state.pop(_k, None)
                st.session_state["_login_form_gen"] = int(st.session_state.get("_login_form_gen", 0)) + 1
                for _k in ("_pending_remember_update", "_remember_username"):
                    st.session_state.pop(_k, None)
                st.session_state["_remember_enabled"] = False
                flash_toast(
                    "تم مسح بيانات الدخول المحفوظة بنجاح" if lang == 'ar' else "Saved login data cleared successfully",
                    "success",
                )
                st.rerun()

    # --- Background Notifications (Handled by Fragment) ---
    silent_notification_monitor()

    # --- Render Global Top Banner (Persistent) ---
    render_top_banner()

    # Admin Tools
    # if user.get("role") == "admin":
    #     with st.sidebar.expander(t("permissions", lang)):
    #         if st.button(t("test_db", lang)):
    #             try:
    #                 st.session_state.db.connect()
    #                 d = st.session_state.db.fetch_data(force=True)
    #                 st.write(f"Rows: {len(d)}")
    #                 if not d.empty: st.write(d.columns.tolist())
    #             except Exception as e:
    #                 st.error(f"Err: {e}")

    # Determine page from query params (set by notification clicks), fallback to session state
    # Note: other params (worker/company) are intentionally kept so the target
    # page handler can consume them before the query string is cleaned.
    _qp_page = str(st.query_params.get('page', '') or '').strip().lower()
    if _qp_page in ('dashboard', 'search', 'translator', 'order_processing', 'permissions', 
                     'login_history', 'employee_reports', 'bengali_supply', 
                     'whatsapp_marketing', 'duplicate_remover', 'cv_privacy'):
        st.session_state.page = _qp_page
    
    page = st.session_state.get('page', 'dashboard')
    
    # Page router with permission checks
    page_handlers = {
        "dashboard": render_dashboard_content,
        "search": render_search_content,
        "translator": render_translator_content,
        "order_processing": render_order_processing_content,
        "permissions": render_permissions_content,
        "login_history": render_login_history_content,
        "employee_reports": render_employee_reports_content,
        "bengali_supply": render_bengali_supply_content,
        "whatsapp_marketing": render_whatsapp_page,
        "duplicate_remover": render_duplicate_remover_content,
        "cv_privacy": render_cv_privacy_cleaner_content
    }
    
    # Permission check for restricted pages
    _page_allowed = True
    if page in ("permissions", "login_history", "employee_reports", "bengali_supply", "cv_privacy", "duplicate_remover"):
        _page_allowed = user_has_permission(page)
    elif page == "whatsapp_marketing":
        _page_allowed = user_has_permission("whatsapp_marketing") or user_has_permission("whatsapp_employers")

    if not _page_allowed:
        st.error("🔒 لا تملك صلاحية الوصول لهذه الصفحة" if lang == 'ar' else "🔒 Access Denied")
        st.session_state.page = "dashboard"
        st.rerun()
    elif page in page_handlers:
        try:
            _track_page_visit(page)
        except Exception:
            pass
        page_handlers[page]()

def __apply_pinned_columns(df_or_style, cfg=None):
    if cfg is None: cfg = {}
    import streamlit as st
    import pandas as pd

    # Priority Keywords for Pinning
    pin_keywords = [
        "حالة العقد", "contract status", "status",
        "وقت", "طابع", "timestamp", "registration",
        "الاسم", "name",
        "جنسية", "nationality", "🚩", "دولة", "country",
        "جنس", "gender"
    ]

    # Handle both DataFrame and Styler
    df_temp = None
    if hasattr(df_or_style, 'data'):
        df_temp = df_or_style.data
        cols = list(df_temp.columns)
    elif hasattr(df_or_style, 'columns'):
        df_temp = df_or_style
        cols = list(df_temp.columns)
    else:
        return cfg

    # Helper: estimate rendered pixel width of a string in Streamlit's font.
    # Calibrated to fit exactly without extra blank space.
    def estimate_px(text):
        s = str(text).replace("\xA0", "").strip()
        if s in ("", "nan", "None", "NaT", "-"): return 0
        px = 0
        for char in s:
            o = ord(char)
            if 0x1F300 <= o <= 0x1FAFF or 0x2600 <= o <= 0x27BF or 0xFE00 <= o <= 0xFE0F or char in ("✅", "❌", "⚠️", "🚹", "🚺"):
                px += 14  # emoji / icons
            elif '\u0600' <= char <= '\u06FF': px += 8
            elif char.isupper(): px += 8.5
            elif char.isdigit(): px += 7.5
            elif char.islower(): px += 6.5
            else: px += 5
        return px

    def _is_cv_col(col_key, col_str):
        # CV download column by name (AR/EN) or by LinkColumn type.
        try:
            tc = cfg.get(col_key, {}).get("type_config") or {}
            if isinstance(tc, dict) and tc.get("type") == "link":
                return True
        except Exception:
            pass
        cl = col_str.lower().strip()
        return ("سيرة" in col_str) or ("download cv" in cl) or (cl == "cv")

    def _col_needs_right(col_key, col_str):
        # Verified (screenshot A/B): the canvas renderer ignores
        # textAlign="left", which clips emoji-led/RTL strings to a sliver.
        # "right" is the only fully-rendered alignment for such content.
        try:
            if any('\u0600' <= ch <= '\u06FF' for ch in col_str):
                return True
            _lk = col_key if col_key in df_temp.columns else col_str
            if _lk not in df_temp.columns:
                return False
            vals = df_temp[_lk].astype(str)
            sample = vals.head(60) if len(vals) > 60 else vals
            for v in sample:
                s = str(v)
                if any('\u0600' <= ch <= '\u06FF' for ch in s):
                    return True
                for ch in s:
                    o = ord(ch)
                    if 0x1F300 <= o <= 0x1FAFF or 0x2600 <= o <= 0x27BF or 0xFE00 <= o <= 0xFE0F:
                        return True
        except Exception:
            pass
        return False

    def _center(col_key):
        # Canvas-level alignment: column configs are dicts serialized to JSON,
        # the frontend reads `alignment` -> contentAlignment for every cell.
        # Headers stay centered (verified). CV download column centered.
        # RTL/emoji-led body MUST be right (left clips it - verified);
        # Latin body stays far-left per requirement.
        try:
            col_str = str(col_key).replace("\xA0", "").strip()
            if col_str.startswith("🚩") or "🏳️" in col_str:
                return  # flag icons keep the renderer's default (centered)
            try:
                tc0 = cfg.get(col_key, {}).get("type_config") or {}
                if isinstance(tc0, dict) and tc0.get("type") == "image":
                    return
            except Exception:
                pass
            if _is_cv_col(col_key, col_str):
                cfg[col_key]["alignment"] = "center"
            elif _col_needs_right(col_key, col_str):
                cfg[col_key]["alignment"] = "right"
            else:
                cfg[col_key]["alignment"] = "left"
        except Exception:
            pass

    for col in cols:
        # Clean any old NBSP padding from previous versions
        col_str = str(col).replace("\xA0", "").strip()
        if col_str.startswith("__"):
            continue
        should_pin = any(kw.lower() in col_str.lower() for kw in pin_keywords)

        # Flag image column: fixed narrow width, no text measuring
        if col_str.startswith("🚩"):
            target_w = 52
            if col in cfg:
                try:
                    cfg[col]["width"] = target_w
                    if should_pin: cfg[col]["pinned"] = True
                except Exception:
                    try: cfg[col].width = target_w
                    except Exception: pass
            else:
                cfg[col] = st.column_config.ImageColumn(label=col_str, width=target_w, pinned=True if should_pin else None)
            _center(col)
            continue

        header_px = estimate_px(col_str)
        max_px = header_px
        try:
            _cfg_tc = (cfg.get(col, {}) or {}).get("type_config") or {}
        except Exception:
            _cfg_tc = {}
        _is_link_cfg = isinstance(_cfg_tc, dict) and _cfg_tc.get("type") == "link"
        _is_img_cfg = isinstance(_cfg_tc, dict) and _cfg_tc.get("type") == "image"
        if _is_link_cfg:
            # LinkColumn shows a download icon/label, not raw URLs:
            # fit the column to the header + icon, keeping it narrow.
            max_px = max(max_px, 40.0)
        elif _is_img_cfg:
            # Image columns (flags, CV icon buttons): fit to the header only;
            # never measure URL/data-URI strings.
            max_px = header_px
        elif df_temp is not None and col in df_temp.columns:
            try:
                vals = df_temp[col].astype(str)
                # Skip empty placeholders for measuring
                vals = vals[~vals.isin(["", "nan", "None", "NaT", "None ", "nan "])]
                if not vals.empty:
                    # Measure the whole column so width matches the longest word exactly
                    data_px = vals.apply(estimate_px).max()
                    if pd.notna(data_px):
                        max_px = max(max_px, float(data_px))
            except Exception:
                pass

        # Exact fit: content + minimal cell padding, no extra blank on the sides.
        # Sized to the actual text width (rows/header) so columns don't look wider than content.
        fit_px = int(max_px + 8)
        # Clamp to avoid one long column (e.g. skills) blowing up the layout
        fit_px = max(38, min(fit_px, 460))

        if col in cfg:
            existing = cfg[col]
            try:
                # Column config objects behave like dicts in streamlit>=1.30
                existing["width"] = fit_px
                # Remove any old NBSP-padded label
                try:
                    lbl = existing.get("label")
                    if isinstance(lbl, str) and "\xA0" in lbl:
                        existing["label"] = col_str
                except Exception:
                    pass
                if should_pin:
                    try:
                        if not existing.get("pinned"):
                            existing["pinned"] = True
                    except Exception:
                        pass
            except Exception:
                try:
                    existing.width = fit_px
                except Exception:
                    pass
            _center(col)
        else:
            # Numeric dtypes (age, counts) must use TextColumn: the default
            # number renderer only supports left/right and ignores center,
            # while TextColumn centers. Sorting is done in pandas beforehand.
            try:
                is_num = pd.api.types.is_numeric_dtype(df_temp[col])
            except Exception:
                is_num = False
            if is_num:
                cfg[col] = st.column_config.TextColumn(label=col_str, width=fit_px, pinned=True if should_pin else None)
            else:
                cfg[col] = st.column_config.Column(label=col_str, width=fit_px, pinned=True if should_pin else None)
            _center(col)

    return cfg

def render_dashboard_content():
    lang = st.session_state.lang
    st.markdown('<div class="programmer-signature-neon">By: Alsaeed Alwazzan (v2.1)</div>', unsafe_allow_html=True)
    st.title(f" {t('contract_dashboard', lang)}")
    
    # Show loader while fetching data - Moved after title for immediate UI recognition
    loading_placeholder = st.empty()
    with loading_placeholder:
        show_loading_hourglass(container=loading_placeholder)
    
    start_time = time.time()
    
    try:
        df = st.session_state.db.fetch_data()
    except Exception as e:
        loading_placeholder.empty()
        st.error(f"{t('error', lang)}: {e}")
        return

    if df.empty:
        loading_placeholder.empty()
        st.warning(t("no_data", lang))
        return

    # Don't rename yet, logic needs English/Original headers
    cols = df.columns.tolist()
    
    # Robust column detection with space normalization
    def clean_col(c): return " ".join(str(c).lower().split())
    
    date_col = next((c for c in cols if any(kw in clean_col(c) for kw in ["contract end", "انتهاء العقد", "contract expiry"])), None)
    if not date_col:
        loading_placeholder.empty() # CLEAR LOADER BEFORE RETURN!
        visible_cols = [c for c in cols if not str(c).startswith('__')]
        st.error(f"⚠️ Error: Could not find the 'Contract End' column. Please check your spreadsheet headers. Available columns: {visible_cols}")
        return

    stats = {'urgent': [], 'expired': [], 'active': []}
    for _, row in df.iterrows():
        try:
            status = ContractManager.calculate_status(row[date_col])
            r = row.to_dict()
            global_status = status['status']
            days = status.get('days', 0)
            if days is None: days = 9999
            
            # Numeric Days for sorting
            r['__days_sort'] = days
            
            if lang == 'ar':
                if global_status == 'expired':
                    r['حالة العقد'] = f"❌ منتهي (منذ {abs(days)} يوم)"
                elif 0 <= days <= 7:
                    r['حالة العقد'] = "⚠️ عاجل (ينتهي اليوم)" if days == 0 else f"⚠️ عاجل (متبقي {days} يوم)"
                else: # active
                    r['حالة العقد'] = f"✅ ساري (متبقي {days} يوم)" if days != 9999 else "✅ ساري"
            else:
                r['Contract Status'] = ("Urgent (Expires Today)" if days == 0 else f"Urgent ({days} Days Left)") if 0 <= days <= 7 else (f"Expired {abs(days)} days ago" if days < 0 else (f"Active ({days} Days)" if days != 9999 else "Active"))

            if 0 <= days <= 7: stats['urgent'].append(r)
            elif global_status == 'expired': stats['expired'].append(r)
            elif global_status in ['active', 'warning']: stats['active'].append(r)
        except Exception:
            continue

    # Clear loader once stats are ready
    # Ensure at least 0.5s of visibility for the premium feel
    elapsed = time.time() - start_time
    if elapsed < 0.5:
        time.sleep(0.5 - elapsed)
    loading_placeholder.empty()

    c1, c2, c3 = st.columns(3)
    
    with c1:
        st.markdown(f"""
            <div class="metric-container glow-orange">
                <div class="metric-label">{t("urgent_7_days", lang)}</div>
                <div class="metric-value">{len(stats['urgent'])}</div>
            </div>
            """, unsafe_allow_html=True)
            
    with c2:
        st.markdown(f"""
            <div class="metric-container glow-red">
                <div class="metric-label">{t("expired", lang)}</div>
                <div class="metric-value">{len(stats['expired'])}</div>
            </div>
            """, unsafe_allow_html=True)
            
    with c3:
        st.markdown(f"""
            <div class="metric-container glow-green">
                <div class="metric-label">{t("active", lang)}</div>
                <div class="metric-value">{len(stats['active'])}</div>
            </div>
            """, unsafe_allow_html=True)
    st.markdown("---")
    
    # --- ADD SMART SEARCH UI TO DASHBOARD ---
    lbl_age = t("age", lang)
    lbl_contract = t("contract_end", lang)
    lbl_reg = t("registration_date", lang)
    lbl_enable = "تفعيل" if lang == "ar" else "Activate"

    with st.expander(t("advanced_filters", lang) if t("advanced_filters", lang) != "advanced_filters" else "تصفية متقدمة", expanded=False):
        # 1. Row: Scheduling & Dates - Centered
        st.markdown(f'<div class="premium-filter-label">📅 {t("filter_dates_group", lang)}</div>', unsafe_allow_html=True)
        # Using 5 columns [Pad, Item, Item, Item, Pad] to center 3 items
        r_pad1, rc3, rc2, rc1, r_pad2 = st.columns([0.5, 1, 1, 1, 0.5])
        with rc3: # Age
            use_age = st.checkbox(t("age", lang) if lang == 'en' else f"تفعيل {t('age', lang)}", key="dash_use_age_filter")
            if use_age:
                ac1, ac2 = st.columns(2)
                with ac1: a_min = st.number_input("من سن" if lang == 'ar' else "From", 1, 100, 16, key="dash_age_min")
                with ac2: a_max = st.number_input("إلى سن" if lang == 'ar' else "To", 1, 100, 35, key="dash_age_max")
                age_range = (a_min, a_max)
            else: age_range = (16, 35)
        with rc2: # Contract
            use_contract = st.checkbox(t("contract_end", lang) if lang == 'en' else f"تفعيل {t('contract_end', lang)}", key="dash_use_contract_filter")
            if use_contract:
                contract_range = st.date_input("Contract Range", (datetime.now().date(), datetime.now().date() + timedelta(days=30)), label_visibility="collapsed", key="dash_contract_range")
            else: contract_range = []
        with rc1: # Registration
            use_reg = st.checkbox(t("registration_date", lang) if lang == 'en' else f"تفعيل {t('registration_date', lang)}", key="dash_use_reg_filter")
            if use_reg:
                reg_range = st.date_input("Registration Range", (datetime.now().date().replace(day=1), datetime.now().date()), label_visibility="collapsed", key="dash_reg_range")
            else: reg_range = []

        # 2. Row: Advanced Smart Filtering - Centered
        st.markdown(f'<div class="premium-filter-label">⚙️ {t("filter_advanced_group", lang)}</div>', unsafe_allow_html=True)
        # Using 5 columns [Pad, Expired, NotWorking, Dropdown, Pad]
        s_pad1, sc1, sc2, sc3, s_pad2 = st.columns([0.4, 1, 1, 1.8, 0.4])
        with sc1:
            use_expired = st.checkbox(t("expired_filter", lang), key="dash_use_expired")
        with sc2:
            use_not_working = st.checkbox(t("not_working_no", lang), key="dash_use_not_working")
        with sc3:
            transfer_options = {"": f"— {t('transfer_all', lang)} —", "First time": t("transfer_1", lang), "Second time": t("transfer_2", lang), "The third time": t("transfer_3", lang), "More than three": t("transfer_more", lang)}
            # Inner columns: Dropdown on Right (Col1), Label on Left (Col2)
            ic, lc = st.columns([1.2, 1])
            with ic:
                selected_transfer_label = st.selectbox("", options=list(transfer_options.values()), key="dash_transfer_dropdown", label_visibility="collapsed")
            with lc:
                st.markdown(f'<div style="font-family: \'Cairo\', sans-serif; font-size: 0.95rem; font-weight: 500; color: #FFFFFF; text-align: left; margin-top: 8px;">{t("transfer_count_label", lang)}</div>', unsafe_allow_html=True)
            selected_transfer_key = [k for k, v in transfer_options.items() if v == selected_transfer_label][0]
        
        # 3. Row: Status Flags - Centered
        st.markdown("<div style='margin-bottom: 10px;'></div>", unsafe_allow_html=True)
        # Using 7 columns [Pad, 5 items, Pad] to center 5 items
        t_pad1, tc5, tc4, tc3, tc2, tc1, t_pad2 = st.columns([0.2, 1, 1, 1, 1, 1, 0.2])
        with tc5:
            use_domestic_worker = st.checkbox(t("domestic_worker_filter", lang), key="dash_use_domestic_worker")
        with tc4:
            use_no_huroob = st.checkbox(t("no_huroob", lang), key="dash_use_no_huroob")
        with tc3:
            use_yes_huroob = st.checkbox(t("yes_huroob_label", lang), key="dash_use_yes_huroob")
        with tc2:
            use_sponsor_transfer = st.checkbox(t("sponsor_transfer_yes", lang), key="dash_use_sponsor_transfer")
        with tc1:
            use_work_outside = st.checkbox(t("work_outside_city", lang), key="dash_use_work_outside")

        # 4. Row: New Smart Filters (Ready to Work / Iqama Valid / Experience) - Centered
        st.markdown("<div style='margin-bottom: 10px;'></div>", unsafe_allow_html=True)
        # Using 5 columns [Pad, Ready, Iqama, Experience, Pad] to center 3 items
        n_pad1, nc1, nc2, nc3, n_pad2 = st.columns([0.4, 1, 1, 1.7, 0.4])
        yes_no_opts = [t("filter_option_all", lang), t("filter_option_yes", lang), t("filter_option_no", lang)]
        with nc1:
            st.markdown(f'<div style="font-family: \'Cairo\', sans-serif; font-size: 0.88rem; font-weight: 600; color: #FFFFFF; text-align: right; margin-bottom: 6px;">{t("ready_to_work_filter", lang)}</div>', unsafe_allow_html=True)
            sel_ready = st.selectbox("", options=yes_no_opts, key="dash_ready_to_work", label_visibility="collapsed")
        with nc2:
            st.markdown(f'<div style="font-family: \'Cairo\', sans-serif; font-size: 0.88rem; font-weight: 600; color: #FFFFFF; text-align: right; margin-bottom: 6px;">{t("iqama_valid_filter", lang)}</div>', unsafe_allow_html=True)
            sel_iqama = st.selectbox("", options=yes_no_opts, key="dash_iqama_valid", label_visibility="collapsed")
        with nc3:
            st.markdown(f'<div style="font-family: \'Cairo\', sans-serif; font-size: 0.88rem; font-weight: 600; color: #FFFFFF; text-align: right; margin-bottom: 6px;">{t("experience_field_filter", lang)}</div>', unsafe_allow_html=True)
            exp_placeholder = "مثل: < 1 أو > 5 أو = 3 سنوات" if lang == 'ar' else "e.g. < 1 or > 5 or = 3 years"
            sel_exp = st.text_input("", placeholder=exp_placeholder, key="dash_experience_input", label_visibility="collapsed")

    dash_query = st.text_input(t("smart_search", lang), placeholder=t("search_placeholder", lang), key="dash_search_query")
    dash_search_clicked = st.button(t("search_btn", lang), key="dash_search_btn", width='stretch', type="primary")

    dash_filters = {}
    if use_age: dash_filters['age_enabled'] = True; dash_filters['age_min'] = age_range[0]; dash_filters['age_max'] = age_range[1]
    if use_contract and len(contract_range) == 2: dash_filters['contract_enabled'] = True; dash_filters['contract_end_start'] = contract_range[0]; dash_filters['contract_end_end'] = contract_range[1]
    if use_reg and len(reg_range) == 2: dash_filters['date_enabled'] = True; dash_filters['date_start'] = reg_range[0]; dash_filters['date_end'] = reg_range[1]
    if use_not_working: dash_filters['not_working_only'] = True
    if use_expired: dash_filters['expired_only'] = True
    if use_no_huroob: dash_filters['no_huroob'] = True
    if use_yes_huroob: dash_filters['yes_huroob'] = True
    if use_sponsor_transfer: dash_filters['sponsor_transfer'] = True
    if use_work_outside: dash_filters['work_outside_city'] = True
    if use_domestic_worker: dash_filters['domestic_worker'] = True
    if selected_transfer_key: dash_filters['transfer_count'] = selected_transfer_key
    # --- New advanced filters: Ready to Work / Iqama Valid / Experience ---
    if sel_ready and sel_ready != t("filter_option_all", lang):
        dash_filters['ready_to_work'] = 'Yes' if sel_ready == t("filter_option_yes", lang) else 'No'
    if sel_iqama and sel_iqama != t("filter_option_all", lang):
        dash_filters['iqama_valid'] = 'Yes' if sel_iqama == t("filter_option_yes", lang) else 'No'
    # Experience: parse custom condition like "< 1", "> 5", "= 3", "<= 2", ">= 10", or just "5"
    if sel_exp and sel_exp.strip() and sel_exp.strip() != t("filter_option_all", lang):
        _exp_text = sel_exp.strip()
        _exp_m = re.match(r'\s*(<=|>=|<|>|=)\s*(\d+)', _exp_text)
        if _exp_m:
            _exp_op = _exp_m.group(1)
            _exp_val = int(_exp_m.group(2))
        else:
            _exp_m2 = re.match(r'\s*(\d+)\s*', _exp_text)
            if _exp_m2:
                _exp_op = '>='
                _exp_val = int(_exp_m2.group(1))
            else:
                _exp_op = None
                _exp_val = None
        if _exp_val is not None:
            dash_filters['experience_op'] = _exp_op
            dash_filters['experience_val'] = _exp_val

    st.markdown("---")
    # --- END SMART SEARCH UI ---

    cv_col = next((c for c in cols if any(kw in clean_col(c) for kw in ["cv", "سيرة", "download"])), None)
    
    # Configuration for LinkColumn needs the TRANSLATED column name if we rename it!
    # But Streamlit LinkColumn config keys must match the dataframe columns.
    
    t1, t2, t3 = st.tabs([t("tabs_urgent", lang), t("tabs_expired", lang), t("tabs_active", lang)])
    
    def show(d, tab_id):
        if d is None or d.empty: 
            st.info(t("no_data", lang))
            return

        # Sort Logic:
        # For Expired: sort by absolute days (smallest number of days ago first)
        # For others: sort by raw days (soonest to expire first)
        if tab_id == 'expired':
            d['__abs_days'] = d['__days_sort'].abs()
            d = d.sort_values(by='__abs_days', ascending=True)
            d = d.drop(columns=['__abs_days'])
        else:
            d = d.sort_values(by='__days_sort', ascending=True)
        
        # Select columns: 'حالة العقد' then the rest (EXCLUDING ANY __ COLS)
        status_key = 'حالة العقد' if lang == 'ar' else 'Contract Status'
        show_cols = [status_key] + [c for c in cols if c in d.columns and not str(c).startswith('__')]
        d_final = d[show_cols].copy()
        # 📊 تبويبات الرئيسية: الترتيب من عمود حالة العقد (الأيام) من الأصغر للأكبر —
        # الفرز الرقمي تم أعلاه (__days_sort) وينعكس نصاً في عمود الحالة
        
        # --- Step 1: Render Table Translator FIRST (so it can find original column names like 'nationality') ---
        d_final = render_table_translator(d_final, key_prefix=f"dash_{tab_id}")
        
        # Rename Columns Mechanism (Safe to prevent duplicates)
        new_names = {}
        used_names = set()
        for c in d_final.columns:
            new_name = t_col(c, lang)
            original_new_name = new_name
            counter = 1
            while new_name in used_names:
                counter += 1
                new_name = f"{original_new_name} ({counter})"
            used_names.add(new_name)
            new_names[c] = new_name
            
        d_final.rename(columns=new_names, inplace=True)
        
        # FINAL POLISH: Format all visible dates to be clean (No Time)
        d_final = clean_date_display(d_final)
        
        # Recalculate Column Config Key
        final_cfg = {}
        if cv_col and cv_col in new_names:
            trans_cv_col = new_names[cv_col]
            # Clickable CV link (ImageColumn cells are NOT clickable in
            # st.dataframe, so the link column stays: per-row file opens).
            final_cfg[trans_cv_col] = st.column_config.LinkColumn(
                t("cv_download", lang),
                display_text="🟦🟦🟦⬇️🟦🟦🟦",
                help="⬇ " + ("تحميل السيرة الذاتية" if lang == 'ar' else "Download CV"),
                validate="^https?://"
            )
        
        # Suffix Configuration for Numeric Remaining Column
        rem_key_display = new_names.get('المتبقى', 'المتبقى') if lang == 'ar' else new_names.get('Remaining', 'Remaining')
        final_cfg[rem_key_display] = st.column_config.NumberColumn(
            rem_key_display,
            format="%d يوم" if lang == 'ar' else "%d Days"
        )
        
        # Flag Image Configuration: check original column names (from new_names key)
        for original_col, renamed_col in new_names.items():
            if any(kw in str(original_col).lower() for kw in ["nationality", "الجنسية"]):
                flag_col = f"🚩_{renamed_col}"
                final_cfg[flag_col] = st.column_config.ImageColumn(t("country_label", lang), width="small", pinned=True)
        
        # Apply Green Text Styling
        styled_final = style_df(d_final)
        
        event = st.dataframe(
            styled_final, 
            width='content', 
            column_config=__apply_pinned_columns(styled_final, final_cfg),
            on_select="rerun",
            selection_mode="single-row",
            hide_index=True,
            key=f"dash_table_{lang}_{tab_id}"
        )
        
        if event.selection and event.selection.get("rows"):
            sel_idx = event.selection["rows"][0]
            if 0 <= sel_idx < len(d_final):
                selected_label = d_final.index[sel_idx]
                worker_row = d.loc[selected_label]
                try:
                    _track_worker_view(worker_row, source=f"dashboard_{tab_id}")
                except Exception:
                    pass
                render_cv_detail_panel(worker_row, sel_idx, lang, key_prefix=f"dash_{tab_id}")

    with t1: 
        # 1. Filter Data for this tab first
        d_urgent = pd.DataFrame(stats['urgent'])
        if not d_urgent.empty and (dash_query or dash_filters):
            eng_u = SmartSearchEngine(d_urgent)
            d_urgent = eng_u.search(dash_query, filters=dash_filters)

        c_exp_1, c_exp_2 = st.columns([4, 1])
        with c_exp_2:
            # 2. Apply active nationality filter badge if selected
            d_urgent_export = get_filtered_df_by_nationality(d_urgent, "dash_urgent")
            xl_data = create_pasha_whatsapp_excel(d_urgent_export, lang=lang)
            if xl_data:
                xl_buf, xl_df = xl_data
                btn_text = "💬 " + ("تصدير للواتساب" if lang == 'ar' else "Export to WhatsApp")
                render_pasha_export_button(xl_df, btn_text, "Urgent_WhatsApp.xlsx", "المرشحين_العاجل", key="btn_exp_urgent")
        
        # 3. Show the filtered data
        show(d_urgent, "urgent")
        
    with t2: 
        # 1. Filter Data for this tab first
        d_expired = pd.DataFrame(stats['expired'])
        if not d_expired.empty and (dash_query or dash_filters):
            eng_e = SmartSearchEngine(d_expired)
            d_expired = eng_e.search(dash_query, filters=dash_filters)

        c_exp_1, c_exp_2 = st.columns([4, 1])
        with c_exp_2:
            # 2. Apply active nationality filter badge if selected
            d_expired_export = get_filtered_df_by_nationality(d_expired, "dash_expired")
            xl_data = create_pasha_whatsapp_excel(d_expired_export, lang=lang)
            if xl_data:
                xl_buf, xl_df = xl_data
                btn_text = "💬 " + ("تصدير للواتساب" if lang == 'ar' else "Export to WhatsApp")
                render_pasha_export_button(xl_df, btn_text, "Expired_WhatsApp.xlsx", "المرشحين_المنتهية", key="btn_exp_expired")
        
        # 3. Show the filtered data
        show(d_expired, "expired")
        
    with t3: 
        # 1. Filter Data for this tab first
        d_active = pd.DataFrame(stats['active'])
        if not d_active.empty and (dash_query or dash_filters):
            eng_a = SmartSearchEngine(d_active)
            d_active = eng_a.search(dash_query, filters=dash_filters)

        c_exp_1, c_exp_2 = st.columns([4, 1])
        with c_exp_2:
            # 2. Apply active nationality filter badge if selected
            d_active_export = get_filtered_df_by_nationality(d_active, "dash_active")
            xl_data = create_pasha_whatsapp_excel(d_active_export, lang=lang)
            if xl_data:
                xl_buf, xl_df = xl_data
                render_pasha_export_button(xl_df, "💬 تصدير للواتساب", "Active_WhatsApp.xlsx", "المرشحين_الفواعل", key="btn_exp_active")
        
        # 3. Show the filtered data
        show(d_active, "active")

def render_search_content():
    lang = st.session_state.lang
    
    # Absolute Top Signature
    st.markdown('<div class="programmer-signature-neon">By: Alsaeed Alwazzan</div>', unsafe_allow_html=True)
    
    # 1. Glowing Title at the Absolute Top
    title_text = "Smart Search" if lang != 'ar' else "(AI) البحث الذكي"
    st.markdown(f'<div class="glowing-title">{title_text}</div>', unsafe_allow_html=True)
    
    # Rest of the content
    lbl_age = t("age", lang)
    lbl_contract = t("contract_end", lang)
    lbl_reg = t("registration_date", lang)
    lbl_enable = "تفعيل" if lang == "ar" else "Activate"
    
    # Advanced Filters UI
    # Advanced Filters UI
    filter_expander_key = f"filter_expander_{st.session_state.get('search_entry_count', 0)}"
    with st.expander(t("advanced_filters", lang) if t("advanced_filters", lang) != "advanced_filters" else "تصفية متقدمة", expanded=False):
        
        # Row 1: Date & Range Filters
        st.markdown(f'<div class="premium-filter-label">📅 {t("filter_dates_group", lang)}</div>', unsafe_allow_html=True)
        c1, c2, c3 = st.columns(3)
        
        with c1:
            use_age = st.checkbox(f" {lbl_enable} {lbl_age}", key="use_age_filter")
            if use_age:
                ac1, ac2 = st.columns(2)
                with ac1:
                    a_min = st.number_input("من سن" if lang == 'ar' else "From", 1, 100, 16, key="age_min_search")
                with ac2:
                    a_max = st.number_input("إلى سن" if lang == 'ar' else "To", 1, 100, 35, key="age_max_search")
                age_range = (a_min, a_max)
            else: 
                age_range = (16, 35)

        with c2:
            use_contract = st.checkbox(f" {lbl_enable} {lbl_contract}", key="use_contract_filter")
            if use_contract:
                contract_range = st.date_input("Contract Range", (datetime.now().date(), datetime.now().date() + timedelta(days=30)), label_visibility="collapsed", key="contract_range")
            else: contract_range = []

        with c3:
            use_reg = st.checkbox(f" {lbl_enable} {lbl_reg}", key="use_reg_filter")
            if use_reg:
                reg_range = st.date_input("Registration Range", (datetime.now().date().replace(day=1), datetime.now().date()), label_visibility="collapsed", key="reg_range")
            else: reg_range = []

        # Row 2: Status & Dropdown Filters - Centered
        st.markdown(f'<div class="premium-filter-label">⚙️ {t("filter_advanced_group", lang)}</div>', unsafe_allow_html=True)
        # Using 5 columns [Pad, Expired, NotWorking, Dropdown, Pad]
        s_pad1, sc1, sc2, sc3, s_pad2 = st.columns([0.4, 1, 1, 1.8, 0.4])
        with sc1:
            use_expired = st.checkbox(t("expired_filter", lang), key="use_expired_filter")
        with sc2:
            use_not_working = st.checkbox(t("not_working_no", lang), key="use_not_working_filter")
        with sc3:
            transfer_options = {"": f"— {t('transfer_all', lang)} —", "First time": t("transfer_1", lang), "Second time": t("transfer_2", lang), "The third time": t("transfer_3", lang), "More than three": t("transfer_more", lang)}
            # Inner columns: Dropdown on Right (Col1), Label on Left (Col2)
            ic, lc = st.columns([1.2, 1])
            with ic:
                selected_transfer_label = st.selectbox("", options=list(transfer_options.values()), key="transfer_count_dropdown", label_visibility="collapsed")
            with lc:
                st.markdown(f'<div style="font-family: \'Cairo\', sans-serif; font-size: 0.95rem; font-weight: 500; color: #FFFFFF; text-align: left; margin-top: 8px;">{t("transfer_count_label", lang)}</div>', unsafe_allow_html=True)
            selected_transfer_key = [k for k, v in transfer_options.items() if v == selected_transfer_label][0]
        
        # Row 3: Huroob & Outside City Filters - Centered
        st.markdown("<div style='margin-bottom: 10px;'></div>", unsafe_allow_html=True)
        # Using 7 columns [Pad, 5 items, Pad]
        t_pad1, tc5, tc4, tc3, tc2, tc1, t_pad2 = st.columns([0.2, 1, 1, 1, 1, 1, 0.2])
        with tc5:
            use_domestic_worker = st.checkbox(t("domestic_worker_filter", lang), key="use_domestic_worker_filter")
        with tc4:
            use_no_huroob = st.checkbox(t("no_huroob", lang), key="use_no_huroob_filter")
        with tc3:
            use_yes_huroob = st.checkbox(t("yes_huroob_label", lang), key="use_yes_huroob_filter")
        with tc2:
            use_sponsor_transfer = st.checkbox(t("sponsor_transfer_yes", lang), key="use_sponsor_transfer_filter")
        with tc1:
            use_work_outside = st.checkbox(t("work_outside_city", lang), key="use_work_outside_filter")

        # Row 4: New Smart Filters (Ready to Work / Iqama Valid / Experience) - Centered
        st.markdown("<div style='margin-bottom: 10px;'></div>", unsafe_allow_html=True)
        n_pad1, nc1, nc2, nc3, n_pad2 = st.columns([0.4, 1, 1, 1.7, 0.4])
        yes_no_opts = [t("filter_option_all", lang), t("filter_option_yes", lang), t("filter_option_no", lang)]
        with nc1:
            st.markdown(f'<div style="font-family: \'Cairo\', sans-serif; font-size: 0.88rem; font-weight: 600; color: #FFFFFF; text-align: right; margin-bottom: 6px;">{t("ready_to_work_filter", lang)}</div>', unsafe_allow_html=True)
            sel_ready = st.selectbox("", options=yes_no_opts, key="search_ready_to_work", label_visibility="collapsed")
        with nc2:
            st.markdown(f'<div style="font-family: \'Cairo\', sans-serif; font-size: 0.88rem; font-weight: 600; color: #FFFFFF; text-align: right; margin-bottom: 6px;">{t("iqama_valid_filter", lang)}</div>', unsafe_allow_html=True)
            sel_iqama = st.selectbox("", options=yes_no_opts, key="search_iqama_valid", label_visibility="collapsed")
        with nc3:
            st.markdown(f'<div style="font-family: \'Cairo\', sans-serif; font-size: 0.88rem; font-weight: 600; color: #FFFFFF; text-align: right; margin-bottom: 6px;">{t("experience_field_filter", lang)}</div>', unsafe_allow_html=True)
            exp_placeholder = "مثل: < 1 أو > 5 أو = 3 سنوات" if lang == 'ar' else "e.g. < 1 or > 5 or = 3 years"
            sel_exp = st.text_input("", placeholder=exp_placeholder, key="search_experience_input", label_visibility="collapsed")

    # 2. Search Input & Button
    query = st.text_input(t("smart_search", lang), placeholder=t("search_placeholder", lang), key="search_query_input")
    
    # If arriving via a worker notification (?page=search&worker=...),
    # use the worker name as the search query so the results are filtered to that worker.
    _notif_worker = str(st.query_params.get('worker', '') or '').strip()
    if _notif_worker and not query:
        query = _notif_worker
    try: st.query_params.clear()
    except Exception: pass
    
    # Search Button - Robust Full-width / Centered
    search_clicked = st.button(t("search_btn", lang), key="main_search_btn", width='stretch', type="primary")
    
    # NEW: Detect search trigger (Button OR Enter) and increment session ID to reset table selection
    current_search_hash = f"{query}_{str(st.session_state.get('use_age_filter'))}_{str(st.session_state.get('use_contract_filter'))}"
    if search_clicked or (query and st.session_state.get('last_search_hash') != current_search_hash):
        st.session_state.search_entry_count = st.session_state.get('search_entry_count', 0) + 1
        st.session_state.last_search_hash = current_search_hash

    # Notification placeholder right below the button
    search_notif = st.empty()
    st.markdown('</div>', unsafe_allow_html=True)
    
    # Gather Filters
    filters = {}
    
    if use_age:
        filters['age_enabled'] = True
        filters['age_min'] = age_range[0]
        filters['age_max'] = age_range[1]
    
    if use_contract and len(contract_range) == 2:
        filters['contract_enabled'] = True
        filters['contract_end_start'] = contract_range[0]
        filters['contract_end_end'] = contract_range[1]
        
    if use_reg and len(reg_range) == 2:
        filters['date_enabled'] = True
        filters['date_start'] = reg_range[0]
        filters['date_end'] = reg_range[1]

    if use_expired:
        filters['expired_only'] = True

    if use_not_working:
        filters['not_working_only'] = True

    if use_no_huroob:
        filters['no_huroob'] = True

    if use_yes_huroob:
        filters['yes_huroob'] = True

    if use_sponsor_transfer:
        filters['sponsor_transfer'] = True

    if use_work_outside:
        filters['work_outside_city'] = True
        
    if use_domestic_worker:
        filters['domestic_worker'] = True
        
    if selected_transfer_key:
        filters['transfer_count'] = selected_transfer_key
    
    # --- New advanced filters: Ready to Work / Iqama Valid / Experience ---
    if sel_ready and sel_ready != t("filter_option_all", lang):
        filters['ready_to_work'] = 'Yes' if sel_ready == t("filter_option_yes", lang) else 'No'
    if sel_iqama and sel_iqama != t("filter_option_all", lang):
        filters['iqama_valid'] = 'Yes' if sel_iqama == t("filter_option_yes", lang) else 'No'
    if sel_exp and sel_exp.strip() and sel_exp.strip() != t("filter_option_all", lang):
        _exp_text = sel_exp.strip()
        _exp_m = re.match(r'\s*(<=|>=|<|>|=)\s*(\d+)', _exp_text)
        if _exp_m:
            _exp_op = _exp_m.group(1)
            _exp_val = int(_exp_m.group(2))
        else:
            _exp_m2 = re.match(r'\s*(\d+)\s*', _exp_text)
            if _exp_m2:
                _exp_op = '>='
                _exp_val = int(_exp_m2.group(1))
            else:
                _exp_op = None
                _exp_val = None
        if _exp_val is not None:
            filters['experience_op'] = _exp_op
            filters['experience_val'] = _exp_val
    
    # Check if any filter is actually active
    has_active_filter = bool(filters)
    
    # Trigger on button click OR when query changes (Enter is pressed)
    if search_clicked or query or has_active_filter:
        search_loader = show_loading_hourglass() # Custom premium loader
        
        # Debug: Show what filters are being sent
        if filters:
            active_filter_names = []
            if filters.get('age_enabled'): active_filter_names.append(f"{lbl_age}")
            if filters.get('contract_enabled'): active_filter_names.append(f"{lbl_contract}")
            if filters.get('date_enabled'): active_filter_names.append(f"{lbl_reg}")
            if filters.get('expired_only'): active_filter_names.append("العقود المنتهية" if lang == 'ar' else "Expired Contracts")
            if filters.get('not_working_only'): active_filter_names.append("غير موظف" if lang == 'ar' else "Not Working")
            if filters.get('no_huroob'): active_filter_names.append(t("no_huroob", lang))
            if filters.get('work_outside_city'): active_filter_names.append(t("work_outside_city", lang))
            if filters.get('domestic_worker'): active_filter_names.append(t("domestic_worker_filter", lang))
            if filters.get('transfer_count'): active_filter_names.append("عدد مرات النقل" if lang == 'ar' else "Transfer Count")
            
            if active_filter_names:
                st.info(f"{'الفلاتر النشطة' if lang == 'ar' else 'Active filters'}: {', '.join(active_filter_names)}")

        # Fetch fresh data
        original_data = st.session_state.db.fetch_data()
        total_rows = len(original_data)
        
        if total_rows == 0:
            show_toast(
                "لم يتم العثور على أي بيانات في قاعدة البيانات. تأكد من الربط مع Google Sheets."
                if lang == 'ar'
                else "No data found in the database. Please verify the Google Sheets connection.",
                "error",
                container=search_notif,
            )
            return

        eng = SmartSearchEngine(original_data)
        try:
            res = eng.search(query, filters=filters)
            search_loader.empty() # Clear loader immediately after search results are ready
            
            # --- CUSTOM STATUS LOGIC FOR SEARCH RESULTS ---
            # Try to find date column in results
            res_cols = res.columns.tolist()
            def clean_col(c): return " ".join(str(c).lower().split())
            date_col_search = next((c for c in res_cols if any(kw in clean_col(c) for kw in ["contract end", "انتهاء العقد", "contract expiry"])), None)
            
            if date_col_search:
                status_list = []
                rem_list = []
                sort_list = []
                for _, row in res.iterrows():
                    s = ContractManager.calculate_status(row[date_col_search])
                    gs = s['status']
                    ds = s.get('days', 0)
                    if ds is None: ds = 9999
                    sort_list.append(ds)
                    if lang == 'ar':
                        if gs == 'expired':
                            status_list.append(f"❌ منتهي (منذ {abs(ds)} يوم)")
                        elif 0 <= ds <= 7:
                            status_list.append("⚠️ عاجل (ينتهي اليوم)" if ds == 0 else f"⚠️ عاجل (متبقي {ds} يوم)")
                        else:
                            status_list.append(f"✅ ساري (متبقي {ds} يوم)" if ds != 9999 else "✅ ساري")
                    else:
                        status_list.append(("Urgent (Expires Today)" if ds == 0 else f"Urgent ({ds} Days Left)") if 0 <= ds <= 7 else (f"Expired {abs(ds)} days ago" if ds < 0 else (f"Active ({ds} Days)" if ds != 9999 else "Active")))
                
                status_key = 'حالة العقد' if lang == 'ar' else 'Contract Status'
                res[status_key] = status_list
                res['__days_sort'] = sort_list
                
                # Sort Results: Primary = Geo Tier (Proximity), Secondary = Days Sort
                sort_cols = []
                if '__geo_tier' in res.columns: sort_cols.append('__geo_tier')
                sort_cols.append('__days_sort')
                res = res.sort_values(by=sort_cols, ascending=True)
            else:
                # FALLBACK SORT BY TIMESTAMP (REGISTRATION DATE)
                ts_col = next((c for c in res_cols if any(kw in clean_col(c) for kw in ["timestamp", "طابع", "تاريخ التسجيل"])), None)
                if ts_col:
                    try:
                        # Temporary numeric sort
                        res['__ts_sort'] = pd.to_datetime(res[ts_col], errors='coerce')
                        sort_cols = []
                        asc_list = []
                        if '__geo_tier' in res.columns:
                            sort_cols.append('__geo_tier')
                            asc_list.append(True)
                        sort_cols.append('__ts_sort')
                        asc_list.append(False) # Newest first for timestamp
                        
                        res = res.sort_values(by=sort_cols, ascending=asc_list)
                        res = res.drop(columns=['__ts_sort'])
                    except:
                        pass
            
            # 📅 ترتيب موحد: الأحدث بتاريخ التسجيل أولاً في كل الجداول
            res = sort_by_reg_date_desc(res)

            # Show count in UI
            count_found = len(res)
            try:
                _search_sig = (
                    st.session_state.get('search_entry_count', 0),
                    str(query or ''),
                    repr(sorted((str(k), str(v)) for k, v in filters.items())),
                )
                if st.session_state.get("_activity_search_sig") != _search_sig:
                    _track_search_event(query, filters, res, source_page="search")
                    st.session_state["_activity_search_sig"] = _search_sig
            except Exception:
                pass
            if count_found > 0:
                show_toast(f"{'تم العثور على' if lang == 'ar' else 'Found'} {count_found} {'نتائج من أصل' if lang == 'ar' else 'results out of'} {total_rows}", "success", container=search_notif)
            
            # Debug Panel (for diagnosing search issues)
            # with st.expander("🔧 تشخيص البحث | Search Debug", expanded=False):
            #     debug = eng.last_debug
            #     st.json(debug)
            
            # Handle both DataFrame and list returns
            is_empty = (isinstance(res, list) and len(res) == 0) or (hasattr(res, 'empty') and res.empty)
            
            if is_empty:
                show_toast(t("no_results", lang), "warning", container=search_notif)
            elif query and count_found == total_rows:
                show_toast("تنبيه: البحث أرجع جميع النتائج." if lang == 'ar' else "Warning: Search returned all results.", "warning", container=search_notif)
            
            # Preserve internal diagnostic columns for logic (dropping them here was causing the ID Missing error)
            # internal_cols = [c for c in res.columns if str(c).startswith('__')]
            # res = res.drop(columns=internal_cols)
        except Exception as e:
            st.error(f"حدث خطأ أثناء البحث: {str(e)}")
            import traceback
            st.code(traceback.format_exc())
            return
        else:
            # --- 1. PREPARE EXPORT DATA FIRST (Using clean, non-renamed 'res') ---
            c_s_1, c_s_2 = st.columns([4, 1])
            with c_s_2:
                # Apply nationality filter if active for search results
                res_export = get_filtered_df_by_nationality(res, "search_res")
                xl_result_search = create_pasha_whatsapp_excel(res_export, lang=lang)
                if xl_result_search:
                    xl_buf_search, xl_df_search = xl_result_search
                    btn_text = "💬 " + ("تصدير للواتساب" if lang == 'ar' else "Export to WhatsApp")
                    render_pasha_export_button(xl_df_search, btn_text, f"Search_WhatsApp_{datetime.now().strftime('%M%S')}.xlsx", "البحث_الذكي_واتساب", key="btn_exp_search")

            # --- 2. PREPARE DISPLAY DATAFRAME (Copy and Transform) ---
            # Create a separate display dataframe to avoid modifying the logic dataframe 'res'
            res_display = res.copy()

            # Rename columns before showing (Safe Rename)
            new_names = {}
            used_names = set()
            for c in res_display.columns:
                if str(c).startswith('__'): continue
                new_name = t_col(c, lang)
                original_new_name = new_name
                counter = 1
                while new_name in used_names:
                    counter += 1
                    new_name = f"{original_new_name} ({counter})"
                used_names.add(new_name)
                new_names[c] = new_name
                
            res_display.rename(columns=new_names, inplace=True)
            
            # FINAL POLISH: Format all visible dates to be clean (No Time)
            res_display = clean_date_display(res_display)
            
            # Reorder columns for Search Table (Status first)
            status_key = 'حالة العقد' if lang == 'ar' else 'Contract Status'
            if status_key in res_display.columns:
                other_cols = [c for c in res_display.columns if c != status_key]
                res_display = res_display[[status_key] + other_cols]

            # Hide internal columns from display
            for int_col in ["__sheet_row", "__sheet_row_backup"]:
                if int_col in res_display.columns:
                    res_display = res_display.drop(columns=[int_col])
            
            # --- ROW SELECTION & PROFESSIONAL UI ---

            
            # Clickable CV link per row (opens that worker's own file).
            # ImageColumn cells are not clickable in st.dataframe.
            column_config = {}
            cv_col_name = t_col("Download CV", lang)
            column_config[cv_col_name] = st.column_config.LinkColumn(
                cv_col_name,
                display_text="🟦🟦🟦⬇️🟦🟦🟦",
                help="⬇ " + ("تحميل السيرة الذاتية" if lang == 'ar' else "Download CV"),
                validate="^https?://",
            )
            
            # Numeric Suffix for Search
            rem_key_search = t_col('المتبقى' if lang == 'ar' else 'Remaining', lang)
            column_config[rem_key_search] = st.column_config.NumberColumn(
                rem_key_search,
                format="%d يوم" if lang == 'ar' else "%d Days"
            )

            # Flag Image Configuration
            for col in res_display.columns:
                if any(kw in str(col).lower() for kw in ["nationality", "الجنسية"]):
                    column_config[f"🚩_{col}"] = st.column_config.ImageColumn(t("country_label", lang), width="small", pinned=True)



            # Smart Translator Button
            res_display = render_table_translator(res_display, key_prefix="search_res")
            
            # Use on_select to capture row selection (style computed ONCE)
            df_height = min((len(res_display) + 1) * 35 + 40, 600)
            _search_styled = style_df(res_display)
            event = st.dataframe(
                _search_styled,
                width='content',
                on_select="rerun",
                selection_mode="single-row",
                hide_index=True,
                column_config=__apply_pinned_columns(_search_styled, column_config),
                key=f"search_results_table_{st.session_state.get('search_entry_count', 0)}",
                height=df_height
            )

            # Handle Selection with Safety Check
            if event.selection and event.selection.get("rows"):
                selected_idx = event.selection["rows"][0]
                if 0 <= selected_idx < len(res_display):
                    selected_label = res_display.index[selected_idx]
                    worker_row = res.loc[selected_label]
                    
                    # Generate unique UID for search mode to pass to panel
                    # Use original column names if possible or translated ones
                    name_col = t_col("Full Name:", lang)
                    phone_col = t_col("Phone", lang)
                    w_name = str(worker_row.get(name_col, worker_row.get("Full Name:", worker_row.get("الاسم الكامل", "Worker"))))
                    w_phone = str(worker_row.get(phone_col, worker_row.get("Phone", "")))
                    worker_uid = hashlib.md5(f"{w_name}{w_phone}".encode()).hexdigest()
                    
                    try:
                        _track_worker_view(worker_row, source="search")
                    except Exception:
                        pass
                    render_cv_detail_panel(worker_row, selected_idx, lang, key_prefix="search", worker_uid=worker_uid)
                else:
                    st.toast("⚠️ Selection out of bounds. Please refresh search." if lang == 'en' else "⚠️ التحديد خارج النطاق. يرجى تحديث البحث.")


def render_translator_content():
    lang = st.session_state.lang
    from src.core.file_translator import FileTranslator, TranslationService

    # ──── Premium CSS for Translator Module ────
    st.markdown("""
    <style>
    .translator-hero {
        background: linear-gradient(135deg, rgba(13,18,32,0.95) 0%, rgba(9,14,29,0.95) 50%, rgba(14,20,40,0.95) 100%);
        border: 1px solid rgba(212,175,55,0.2);
        border-radius: 20px;
        padding: 35px 40px;
        margin-bottom: 25px;
        position: relative;
        overflow: hidden;
    }
    .translator-hero::before {
        content: '';
        position: absolute;
        top: 0; left: -100%;
        height: 1px; width: 60%;
        background: linear-gradient(90deg, transparent, rgba(212,175,55,0.6), transparent);
        animation: heroScan 3s linear infinite;
    }
    @keyframes heroScan {
        0% { left: -100%; }
        100% { left: 100%; }
    }
    .translator-title {
        font-family: 'Cairo', 'Inter', sans-serif;
        font-size: 2rem;
        font-weight: 700;
        background: linear-gradient(135deg, #fff 0%, #D4AF37 50%, #fff 100%);
        background-size: 200% auto;
        -webkit-background-clip: text;
        -webkit-text-fill-color: transparent;
        background-clip: text;
        animation: titleShimmer 3s linear infinite;
        margin-bottom: 8px;
    }
    @keyframes titleShimmer {
        0% { background-position: -200% center; }
        100% { background-position: 200% center; }
    }
    .translator-subtitle {
        color: rgba(255,255,255,0.55);
        font-size: 0.95rem;
        font-family: 'Cairo', sans-serif;
        margin-bottom: 0;
    }
    .format-badges {
        display: flex;
        gap: 10px;
        flex-wrap: wrap;
        margin-top: 15px;
    }
    .format-badge {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        padding: 6px 14px;
        border-radius: 50px;
        font-size: 0.8rem;
        font-weight: 600;
        border: 1px solid rgba(212,175,55,0.25);
        background: rgba(212,175,55,0.08);
        color: #D4AF37;
        transition: all 0.3s ease;
    }
    .format-badge:hover {
        background: rgba(212,175,55,0.18);
        border-color: rgba(212,175,55,0.5);
        transform: translateY(-2px);
        box-shadow: 0 4px 15px rgba(212,175,55,0.15);
    }
    .log-entry {
        padding: 6px 12px;
        border-radius: 8px;
        margin: 4px 0;
        font-family: 'Consolas', 'Courier New', monospace;
        font-size: 0.82rem;
        display: flex;
        align-items: center;
        gap: 8px;
    }
    .log-info { background: rgba(59,130,246,0.08); color: #93c5fd; border-left: 3px solid #3b82f6; }
    .log-success { background: rgba(34,197,94,0.08); color: #86efac; border-left: 3px solid #22c55e; }
    .log-warning { background: rgba(234,179,8,0.08); color: #fde047; border-left: 3px solid #eab308; }
    .log-error { background: rgba(239,68,68,0.08); color: #fca5a5; border-left: 3px solid #ef4444; }
    .log-time { color: rgba(255,255,255,0.3); font-size: 0.75rem; min-width: 65px; }
    .result-card {
        background: linear-gradient(160deg, rgba(13,18,32,0.9), rgba(9,14,29,0.9));
        border: 1px solid rgba(212,175,55,0.15);
        border-radius: 16px;
        padding: 20px;
    }
    .stat-pill {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        padding: 8px 16px;
        border-radius: 50px;
        font-size: 0.85rem;
        background: rgba(212,175,55,0.1);
        border: 1px solid rgba(212,175,55,0.2);
        color: #D4AF37;
        margin-right: 8px;
    }
    </style>
    """, unsafe_allow_html=True)

    # ──── Hero Section ────
    formats_html = ""
    for ext, info in FileTranslator.FILE_TYPE_INFO.items():
        name = info.get(f"name_{lang}", info.get("name_en"))
        icon = info["icon"]
        formats_html += f'<span class="format-badge">{icon} {ext}</span>'

    subtitle = t("translator_desc_new", lang)
    st.markdown(f"""
    <div class="translator-hero">
        <div class="translator-title">{'🌐 ' + t('translator_title', lang)}</div>
        <div class="translator-subtitle">{subtitle}</div>
        <div class="format-badges">{formats_html}</div>
    </div>
    """, unsafe_allow_html=True)

    # ──── Language Selection ────
    lang_options = TranslationService.SUPPORTED_LANGUAGES
    lang_keys = list(lang_options.keys())
    lang_labels = list(lang_options.values())

    col_src, col_arrow, col_tgt = st.columns([2, 0.5, 2])
    with col_src:
        src_idx = 0  # "auto" is first option
        src_options = [t("auto_detect", lang)] + lang_labels
        src_keys = ["auto"] + lang_keys
        selected_src = st.selectbox(
            t("src_lang", lang),
            options=src_options,
            index=0,
            key="trans_src_lang"
        )
        src_lang_code = src_keys[src_options.index(selected_src)]

    with col_arrow:
        st.markdown("<div style='text-align:center; padding-top:32px; font-size:1.8rem; color:#D4AF37;'>→</div>", unsafe_allow_html=True)

    with col_tgt:
        # Default to Arabic
        default_tgt_idx = lang_keys.index("ar") if "ar" in lang_keys else 0
        selected_tgt = st.selectbox(
            t("tgt_lang", lang),
            options=lang_labels,
            index=default_tgt_idx,
            key="trans_tgt_lang"
        )
        tgt_lang_code = lang_keys[lang_labels.index(selected_tgt)]

    st.markdown("<div style='margin: 10px 0;'></div>", unsafe_allow_html=True)

    # ──── File Upload ────
    supported_types = ["docx", "bdf", "jpg", "jpeg", "png", "pdf"]
    uploaded = st.file_uploader(
        t("upload_file_label", lang),
        type=supported_types,
        key="translator_file_upload",
        help=f"{t('supported_formats', lang)}: .docx, .pdf, .jpg, .png, .jpeg, .bdf"
    )

    if uploaded:
        file_id = f"ft_{uploaded.name}_{uploaded.size}_{src_lang_code}_{tgt_lang_code}"
        file_bytes = uploaded.read()
        file_size = len(file_bytes)

        # File info display
        ft_temp = FileTranslator()
        ext = ft_temp.get_file_type(uploaded.name)
        file_info = FileTranslator.FILE_TYPE_INFO.get(ext, {})
        icon = file_info.get("icon", "📁")
        type_name = file_info.get(f"name_{lang}", file_info.get("name_en", ext))
        size_str = FileTranslator._format_size(file_size)

        st.markdown(f"""
        <div style="display:flex; gap:15px; flex-wrap:wrap; margin: 10px 0 20px 0;">
            <span class="stat-pill">📁 {uploaded.name}</span>
            <span class="stat-pill">{icon} {type_name}</span>
            <span class="stat-pill">📏 {size_str}</span>
        </div>
        """, unsafe_allow_html=True)

        # ──── Translation Trigger ────
        btn_col1, btn_col2, btn_col3 = st.columns([1.5, 2, 1.5])
        with btn_col2:
            translate_clicked = st.button(
                t("translate_now", lang),
                width='stretch',
                type="primary",
                key="btn_start_translation"
            )

        # Run translation
        if translate_clicked or st.session_state.get('last_trans_file') == file_id:
            if st.session_state.get('last_trans_file') != file_id:
                # New file — translate
                progress_bar = st.progress(0, text=t("translating_wait", lang))
                status_text = st.empty()

                def update_progress(pct, msg):
                    progress_bar.progress(min(pct, 1.0), text=msg)

                try:
                    translator = FileTranslator(
                        source_lang=src_lang_code,
                        target_lang=tgt_lang_code
                    )

                    result = translator.translate(file_bytes, uploaded.name, progress_callback=update_progress)
                    log_entries = translator.get_log()

                    progress_bar.progress(1.0, text=t("translation_complete", lang) if result.get("success") else t("translation_failed", lang))

                    # Cache results
                    st.session_state.last_trans_result = result
                    st.session_state.last_trans_file = file_id
                    st.session_state.last_trans_log = log_entries

                except Exception as e:
                    progress_bar.progress(1.0, text=t("translation_failed", lang))
                    st.error(f"{t('error', lang)}: {str(e)}")
                    st.session_state.last_trans_result = None
                    st.session_state.last_trans_file = file_id
                    st.session_state.last_trans_log = []

                try:
                    _tr_res = st.session_state.get("last_trans_result") or {}
                    _tr_ok = bool(_tr_res.get("success"))
                    _activity_track(
                        "translate_file",
                        summary_ar=f"ترجمة ملف: {uploaded.name} ({src_lang_code} → {tgt_lang_code}) — {'نجحت' if _tr_ok else 'فشلت'}",
                        summary_en=f"Translated file: {uploaded.name} ({src_lang_code} → {tgt_lang_code}) — {'success' if _tr_ok else 'failed'}",
                        target=uploaded.name,
                        details={
                            "filename": uploaded.name, "src": src_lang_code, "tgt": tgt_lang_code,
                            "file_size": file_size, "ok": _tr_ok,
                            "error": (str(_tr_res.get("error", ""))[:160] if not _tr_ok else ""),
                        },
                    )
                except Exception:
                    pass

            # Display results
            result = st.session_state.get('last_trans_result')
            log_entries = st.session_state.get('last_trans_log', [])

            if result and result.get("success"):
                st.markdown(f"""
                <div style="background: rgba(34,197,94,0.1); border: 1px solid rgba(34,197,94,0.3); 
                     border-radius: 12px; padding: 15px 20px; margin: 15px 0;">
                    <span style="font-size: 1.1rem; color: #86efac; font-weight: 600;">
                        {t("translation_complete", lang)}
                    </span>
                </div>
                """, unsafe_allow_html=True)

                # Download buttons
                dl_col1, dl_col2 = st.columns(2)
                with dl_col1:
                    if result.get("output_bytes"):
                        if st.download_button(
                            t("download_trans", lang),
                            data=result["output_bytes"],
                            file_name=result.get("output_filename", "translated_file"),
                            mime=result.get("output_mime", "application/octet-stream"),
                            width='stretch',
                            key="dl_translated_file"
                        ):
                            try:
                                _dl_fn = result.get("output_filename", "translated_file")
                                _activity_track(
                                    "download_file",
                                    summary_ar=f"تحميل الملف المترجم: {_dl_fn} (من {uploaded.name})",
                                    summary_en=f"Downloaded translated file: {_dl_fn} (from {uploaded.name})",
                                    target=_dl_fn,
                                    details={"filename": _dl_fn, "source_file": uploaded.name, "source": "translator"},
                                )
                            except Exception:
                                pass
                with dl_col2:
                    if result.get("translated_text"):
                        _txt_fn = f"translated_{uploaded.name.rsplit('.', 1)[0]}.txt"
                        if st.download_button(
                            t("download_trans_txt", lang),
                            data=result["translated_text"],
                            file_name=_txt_fn,
                            mime="text/plain",
                            width='stretch',
                            key="dl_translated_txt"
                        ):
                            try:
                                _activity_track(
                                    "download_file",
                                    summary_ar=f"تحميل النص المترجم: {_txt_fn} (من {uploaded.name})",
                                    summary_en=f"Downloaded translated text: {_txt_fn} (from {uploaded.name})",
                                    target=_txt_fn,
                                    details={"filename": _txt_fn, "source_file": uploaded.name, "source": "translator"},
                                )
                            except Exception:
                                pass

                # Side-by-side text comparison
                st.markdown("<div style='margin: 15px 0;'></div>", unsafe_allow_html=True)
                c1, c2 = st.columns(2)
                with c1:
                    st.markdown(f"""<div class="result-card">
                        <div style="color:#D4AF37; font-weight:600; margin-bottom:10px; font-family:'Cairo',sans-serif;">
                            📝 {t("original", lang)}
                        </div>
                    </div>""", unsafe_allow_html=True)
                    st.text_area("orig", result.get("original_text", ""), height=350,
                                 key="trans_orig_area", label_visibility="collapsed")
                with c2:
                    st.markdown(f"""<div class="result-card">
                        <div style="color:#D4AF37; font-weight:600; margin-bottom:10px; font-family:'Cairo',sans-serif;">
                            🌐 {t("translated", lang)}
                        </div>
                    </div>""", unsafe_allow_html=True)
                    st.text_area("trans", result.get("translated_text", ""), height=350,
                                 key="trans_result_area", label_visibility="collapsed")

            elif result and not result.get("success"):
                st.error(f"{t('translation_failed', lang)}: {result.get('error', '')}")

            # ──── Operation Log ────
            if log_entries:
                with st.expander(t("translation_log", lang), expanded=False):
                    log_html = ""
                    for entry in log_entries:
                        level = entry.get("level", "info")
                        log_html += f"""
                        <div class="log-entry log-{level}">
                            <span class="log-time">{entry['time']}</span>
                            <span>{entry['message']}</span>
                        </div>"""
                    st.markdown(log_html, unsafe_allow_html=True)

    else:
        # Clear cache if no file is uploaded
        if 'last_trans_file' in st.session_state:
            del st.session_state.last_trans_file
        if 'last_trans_result' in st.session_state:
            del st.session_state.last_trans_result
        if 'last_trans_log' in st.session_state:
            del st.session_state.last_trans_log

        # Empty state placeholder
        st.markdown(f"""
        <div style="text-align:center; padding: 60px 20px; color: rgba(255,255,255,0.3);">
            <div style="font-size: 4rem; margin-bottom: 15px;">📄</div>
            <div style="font-size: 1.1rem; font-family: 'Cairo', sans-serif;">
                {t("no_file_uploaded", lang)}
            </div>
            <div style="font-size: 0.85rem; margin-top: 8px; color: rgba(255,255,255,0.2);">
                {t("supported_formats", lang)}: .docx, .pdf, .jpg, .png, .bdf
            </div>
        </div>
        """, unsafe_allow_html=True)

def _format_session_duration(login_ts, logout_ts, is_ar=True):
    """Formats elapsed time between login and logout (e.g. 1 س 20 د)."""
    try:
        if login_ts is None or logout_ts is None:
            return "—"
        seconds = int(round(float(logout_ts) - float(login_ts)))
        if seconds < 0:
            seconds = 0
        days, rem = divmod(seconds, 86400)
        hours, rem = divmod(rem, 3600)
        minutes, secs = divmod(rem, 60)
        parts = []
        if days:
            parts.append(f"{days} ي" if is_ar else f"{days}d")
        if hours:
            parts.append(f"{hours} س" if is_ar else f"{hours}h")
        if minutes:
            parts.append(f"{minutes} د" if is_ar else f"{minutes}m")
        if not parts:
            parts.append(f"{secs} ث" if is_ar else f"{secs}s")
        return " ".join(parts)
    except Exception:
        return "—"

def render_login_history_content():
    """Admin-only login history log: view, clear, or keep records as-is."""
    lang = st.session_state.lang
    is_ar = lang == 'ar'
    user = st.session_state.get("user", {})
    if not user_has_permission("login_history", user):
        st.error("🔒 لا تملك صلاحية الوصول لهذه الصفحة" if is_ar else "🔒 Access Denied")
        return
    st.title("🕓 " + t("login_history_title", lang))
    # Fill logout date/time for sessions whose browser was closed without logout
    try:
        reconcile_open_login_sessions(force=True)
    except Exception:
        pass
    log = load_login_history()
    rows = [e for e in log if isinstance(e, dict)]
    rows = sorted(rows, key=lambda e: e.get("ts", 0), reverse=True)
    st.markdown(f"**📊 {'إجمالي السجلات' if is_ar else 'Total records'}:** {len(rows)}")
    if not rows:
        st.info(t("no_login_history", lang))
    else:
        disp = pd.DataFrame([{
            ("اسم المستخدم" if is_ar else "Username"): e.get("username", ""),
            ("الاسم" if is_ar else "Name"): e.get("display_name", ""),
            ("الدور" if is_ar else "Role"): e.get("role", ""),
            ("تاريخ الدخول" if is_ar else "Login Date"): e.get("date", ""),
            ("وقت الدخول" if is_ar else "Login Time"): e.get("time", ""),
            ("تاريخ الخروج" if is_ar else "Logout Date"): e.get("logout_date") or ("—" if is_ar else "—"),
            ("وقت الخروج" if is_ar else "Logout Time"): e.get("logout_time") or ("لم يسجل خروج" if is_ar else "Not logged out"),
            ("مدة الجلسة" if is_ar else "Session Duration"): _format_session_duration(e.get("ts"), e.get("logout_ts"), is_ar),
        } for e in rows])
        st.dataframe(disp, width="content", hide_index=True, column_config=__apply_pinned_columns(disp))
    st.divider()
    c1, c2 = st.columns(2)
    with c1:
        with st.popover(t("clear_history_btn", lang)):
            st.warning(t("confirm_clear_history", lang))
            if st.button("✅ " + ("نعم، امسح السجل" if is_ar else "Yes, clear history"), type="primary", width="stretch", key="confirm_clear_login_hist"):
                if clear_login_history():
                    try:
                        _activity_track(
                            "clear_login_history",
                            summary_ar="مسح سجل تاريخ الدخول",
                            summary_en="Cleared login history",
                            target="سجل تاريخ الدخول",
                        )
                    except Exception:
                        pass
                    flash_toast(t("history_cleared", lang), "success")
                    st.rerun()
                else:
                    show_toast(t("error", lang), "error")
            if st.button("↩️ " + t("keep_history_btn", lang), width="stretch", key="keep_login_hist"):
                st.rerun()
    with c2:
        st.caption("💡 " + (t("keep_history_btn", lang) + " — " + ("تبقى البيانات في السجل كما هي" if is_ar else "data stays in the log as is")))

def _report_time_from_ts(ts):
    """Formats a unix timestamp as Saudi time string (e.g. 07:30 م)."""
    try:
        return datetime.fromtimestamp(float(ts), SAUDI_TZ).strftime("%I:%M %p").replace("AM", "ص").replace("PM", "م")
    except Exception:
        return ""


def _report_session_seconds(row, now_ts=None):
    """Returns session duration in seconds from a login_history row."""
    try:
        start = float(row.get("ts"))
    except Exception:
        return 0
    logout_ts = row.get("logout_ts")
    end_f = None
    if logout_ts is not None:
        try:
            end_f = float(logout_ts)
        except Exception:
            end_f = None
    if end_f is None:
        try:
            end_f = float(row.get("last_seen_ts") or row.get("ts"))
        except Exception:
            end_f = start
        if now_ts is not None:
            end_f = min(end_f, float(now_ts))
    return max(0, int(round(end_f - start)))


def _report_session_short(sid):
    """Short session tag shown in report tables: '#' + first 8 chars of the id.

    The hex fragment alone looks truncated/broken; the '#' prefix plus the
    full id in the Sessions tab / Excel export make it self-explanatory.
    """
    sid = str(sid or "").strip()
    return f"#{sid[:8]}" if sid else "—"


def _report_compact_details(details, is_ar=True):
    """Compact human-readable extra info for report rows (searches, phones, files...).

    Never dumps raw JSON: session_id is omitted (it has its own column),
    known keys get Arabic/English labels, and any leftover scalar keys are
    rendered as "label: value" pairs. Events with nothing useful left
    (e.g. plain page views) show "—".
    """
    if not isinstance(details, dict) or not details:
        return "—"
    parts = []
    handled = set()
    _labels = {
        "role": ("الدور", "Role"), "duration_seconds": ("المدة", "Duration"),
        "duration": ("المدة", "Duration"), "auto_closed": ("إغلاق تلقائي", "Auto-closed"),
        "source": ("المصدر", "Source"), "source_file": ("الملف الأصلي", "Source file"),
        "filename": ("الملف", "File"), "file_name": ("الملف", "File"),
        "workers_count": ("عدد العمال", "Workers"), "workers": ("عمال البحث", "Search workers"),
        "suppliers": ("الموردون", "Suppliers"), "employers": ("أصحاب العمل", "Employers"),
        "total_workers": ("إجمالي العمال", "Total workers"), "total": ("الإجمالي", "Total"),
        "total_pages": ("إجمالي الصفحات", "Total pages"), "section": ("القسم", "Section"),
        "visible": ("ظاهر", "Visible"), "company": ("الشركة", "Company"),
        "responsible": ("المسؤول", "Responsible"), "request_index": ("رقم الطلب", "Request #"),
        "note": ("ملاحظة", "Note"), "notes": ("ملاحظات", "Notes"),
        "message": ("رسالة", "Message"), "message_preview": ("معاينة الرسالة", "Message preview"),
        "mode": ("الوضع", "Mode"), "connected": ("متصل", "Connected"),
        "loaded": ("تم التحميل", "Loaded"), "numbers": ("الأرقام", "Numbers"),
        "sample": ("عينة", "Sample"), "attachments": ("المرفقات", "Attachments"),
        "index": ("الفهرس", "Index"), "kind": ("النوع", "Kind"),
        "target_lang": ("اللغة المستهدفة", "Target language"),
        "customer": ("العميل", "Customer"), "customer_phone": ("هاتف العميل", "Customer phone"),
        "phones_removed": ("هواتف أزيلت", "Phones removed"), "emails_removed": ("بريد أزيل", "Emails removed"),
        "returned": ("أعاد", "Returned"), "headcount": ("العدد المطلوب", "Headcount"),
        "is_headcount": ("طلب جماعي", "Batch request"), "supplier": ("المورد", "Supplier"),
        "supplier_id": ("المورد", "Supplier"), "employer": ("جهة العمل", "Employer"),
        "employer_id": ("جهة العمل", "Employer"), "id": ("المعرّف", "ID"),
        "worker_uuid": ("معرّف العامل", "Worker ID"), "client_key": ("مفتاح العميل", "Client key"),
        "cafe": ("المقهى", "Café"), "city": ("المدينة", "City"),
        "name": ("الاسم", "Name"), "phone": ("الهاتف", "Phone"),
        "name_ar": ("الاسم بالعربية", "Arabic name"), "name_en": ("الاسم بالإنجليزية", "English name"),
        "permissions": ("الصلاحيات", "Permissions"),
        "password_changed": ("تم تغيير كلمة المرور", "Password changed"),
        "events": ("الأحداث", "Events"), "users": ("المستخدمون", "Users"),
        "entries": ("الإدخالات", "Entries"), "smart_mode": ("الوضع الذكي", "Smart mode"),
        "query": ("نص البحث", "Query"), "result_count": ("عدد النتائج", "Results"),
        "target_user": ("المستخدم المستهدف", "Target user"),
        "nationality": ("الجنسية", "Nationality"), "country": ("الدولة", "Country"),
        "gender": ("الجنس", "Gender"), "job": ("المهنة", "Job"), "age": ("العمر", "Age"),
    }

    def _label(key):
        pair = _labels.get(str(key))
        if pair:
            return pair[0 if is_ar else 1]
        return str(key).replace("_", " ")

    _role_txt = (
        {"viewer": "مشاهد (viewer)", "admin": "مدير (admin)"}
        if is_ar else
        {"viewer": "Viewer", "admin": "Admin"}
    )
    _value_labels = {
        "city": ("المدن", "Cities"), "region": ("المناطق", "Regions"), "other": ("أخرى", "Other"),
        "customers": ("العملاء", "Customers"), "marketing": ("التسويق", "Marketing"),
        "excel": ("Excel", "Excel"), "manual": ("يدوي", "Manual"),
        "translator": ("المترجم", "Translator"),
        "customer_db_selected": ("قاعدة العملاء (محدد)", "Customer DB (selected)"),
        "customer_db_all": ("قاعدة العملاء (الكل)", "Customer DB (all)"),
        "worker_db_selected": ("قاعدة العمال (محدد)", "Worker DB (selected)"),
        "worker_db_all": ("قاعدة العمال (الكل)", "Worker DB (all)"),
        "whatsapp_worker_db": ("قاعدة عمال واتساب", "WhatsApp worker DB"),
        "cleaned_image": ("صورة منظفة", "Cleaned image"), "cleaned_pdf": ("PDF منظف", "Cleaned PDF"),
        "cleaned_txt": ("نص منظف", "Cleaned text"),
    }

    def _fmt_value(key, v):
        try:
            if v is None or v == "" or v == [] or v == {}:
                return None
            if key == "role":
                rv = str(v).strip().lower()
                return _role_txt.get(rv, str(v))
            if key in ("duration_seconds", "duration") and isinstance(v, (int, float)) and not isinstance(v, bool):
                return activity_format_duration(v, is_ar)
            if isinstance(v, bool):
                return ("نعم" if v else "لا") if is_ar else ("Yes" if v else "No")
            if isinstance(v, dict):
                items = []
                for _dk, _dv in v.items():
                    if _dv is None or _dv is False or _dv == "" or _dv == [] or _dv == {}:
                        continue
                    items.append(f"{_label(str(_dk))}: {_fmt_value(str(_dk), _dv) or _dv}")
                    if len(items) >= 4:
                        break
                return ", ".join(items) if items else None
            if isinstance(v, (list, tuple, set)):
                vals = list(v)
                if not vals:
                    return None
                if all(isinstance(x, (str, int, float, bool)) for x in vals):
                    txt = ", ".join(str(x)[:45] for x in vals[:4])
                    if len(vals) > 4:
                        txt += f" (+{len(vals) - 4} " + ("أخرى)" if is_ar else "more)")
                    return txt
                return f"{len(vals)} " + ("عنصر" if is_ar else "items")
            if isinstance(v, float) and float(v).is_integer():
                v = int(v)
            if key in ("section", "mode", "source"):
                mapped = _value_labels.get(str(v).strip().lower())
                if mapped:
                    return mapped[0 if is_ar else 1]
            txt = str(v)
            return txt[:90] + ("…" if len(txt) > 90 else "")
        except Exception:
            return None
    try:
        fname = details.get("filename") or details.get("file_name")
        if fname:
            parts.append(("الملف: " if is_ar else "File: ") + str(fname))
        if details.get("query"):
            parts.append(("نص البحث: " if is_ar else "Query: ") + str(details.get("query")))
        if details.get("result_count") is not None:
            parts.append(("عدد النتائج: " if is_ar else "Results: ") + str(details.get("result_count")))
        preview = details.get("results_preview")
        workers_all = details.get("workers")
        if isinstance(workers_all, list) and workers_all:
            w_samples = []
            for item in workers_all[:5]:
                if isinstance(item, dict):
                    nm = str(item.get("name", "") or "").strip()
                    ph = str(item.get("phone", "") or "").strip()
                    if nm and ph:
                        w_samples.append(f"{nm} — {ph}")
                    elif nm or ph:
                        w_samples.append(nm or ph)
            w_txt = ("عمال البحث (" if is_ar else "Search workers (") + f"{len(workers_all)}" + ("): " if is_ar else "): ") + " | ".join(w_samples)
            if len(workers_all) > 5:
                w_txt += (" … — كل العمال في تبويب «عمال البحث الذكي»" if is_ar else " … — all workers in the 'Smart Search Workers' tab")
            if details.get("workers_truncated"):
                w_txt += (" [القائمة مقتطعة]" if is_ar else " [list truncated]")
            if w_samples:
                parts.append(w_txt)
                handled.add("workers")
        elif isinstance(preview, list) and preview:
            samples = []
            for item in preview[:4]:
                if isinstance(item, dict):
                    nm = str(item.get("name", "") or "").strip()
                    ph = str(item.get("phone", "") or "").strip()
                    if nm and ph:
                        samples.append(f"{nm} — {ph}")
                    elif nm or ph:
                        samples.append(nm or ph)
            if samples:
                parts.append(("أمثلة: " if is_ar else "Samples: ") + " | ".join(samples))
        flt = details.get("filters")
        if isinstance(flt, dict) and flt:
            active = [f"{_label(str(k))}={_fmt_value(str(k), v) or v}" for k, v in flt.items() if v not in (None, False, "", [], {})]
            if active:
                parts.append(("الفلاتر: " if is_ar else "Filters: ") + ", ".join(active[:8]))
        if details.get("name") and not details.get("query") and not details.get("workers"):
            parts.append(("الاسم: " if is_ar else "Name: ") + str(details.get("name")))
            handled.add("name")
        if details.get("phone") and not details.get("results_preview") and not details.get("workers"):
            parts.append(("الهاتف: " if is_ar else "Phone: ") + str(details.get("phone")))
            handled.add("phone")
        if details.get("error"):
            parts.append(("الخطأ: " if is_ar else "Error: ") + str(details.get("error"))[:160])
        if details.get("ok") is not None:
            if details.get("ok"):
                parts.append("النتيجة: ناجح" if is_ar else "Result: Success")
            else:
                parts.append("النتيجة: فشل" if is_ar else "Result: Failed")
        if details.get("count") is not None:
            parts.append(("العدد: " if is_ar else "Count: ") + str(details.get("count")))
        if details.get("target_user"):
            parts.append(("المستخدم المستهدف: " if is_ar else "Target user: ") + str(details.get("target_user")))
    except Exception:
        pass
    # Any remaining keys (login/logout duration & auto-close, page dwell,
    # permissions, WhatsApp/CV counters, ...): human-readable "label: value".
    # session_id is skipped (own column); page/filters/etc. already handled
    # above or shown in their own columns. Never fall back to raw JSON.
    _skip_keys = {
        "session_id", "page", "filters", "results_preview", "filename", "file_name",
        "query", "result_count", "error", "ok", "count", "target_user",
    }
    try:
        for _k, _v in details.items():
            if _k in handled or _k in _skip_keys:
                continue
            _txt = _fmt_value(str(_k), _v)
            if _txt:
                parts.append(f"{_label(str(_k))}: {_txt}")
            if len(parts) >= 7:
                break
    except Exception:
        pass
    if not parts:
        return "—"
    result = " · ".join(parts)
    return result[:320] + "…" if len(result) > 320 else result


def render_employee_reports_content():
    """Admin-only employee activity report: logins/logouts, pages, searches and actions."""
    lang = st.session_state.lang
    is_ar = lang == 'ar'
    user = st.session_state.get("user", {})
    if not user_has_permission("employee_reports", user):
        st.error("🔒 لا تملك صلاحية الوصول لهذه الصفحة" if is_ar else "🔒 Access Denied")
        return
    st.title("📊 " + t("employee_reports_title", lang))
    st.caption(
        "يعرض هذا التقرير دخول وخروج كل موظف، والصفحات التي فتحها، والبحث والتصفية، وجميع أسماء وأرقام هواتف العمال الذين ظهروا في البحث الذكي أو تم عرضهم/نسخ أرقامهم/إنشاء ملخصاتهم/ترجمتها/تحميلها، وجميع الإجراءات داخل البرنامج."
        if is_ar else
        "This report shows each employee's logins and logouts, pages opened, searches and filters, every worker name and phone number returned by Smart Search or viewed/copied/summarized/translated/downloaded, and every in-app action."
    )

    # Close stale sessions (browser closed without logout) so times are accurate
    try:
        reconcile_open_login_sessions(force=True)
    except Exception:
        pass

    try:
        login_rows = [e for e in load_login_history() if isinstance(e, dict)]
    except Exception:
        login_rows = []
    try:
        act_rows = load_activity_events()
    except Exception:
        act_rows = []
    now_ts = time.time()

    users_map = {}
    roles_map = {}
    try:
        for uname, uobj in (st.session_state.auth.users or {}).items():
            if isinstance(uobj, dict):
                un_key = str(uname).lower().strip()
                users_map[un_key] = activity_display_name(uobj, str(uname)) or str(uname)
                roles_map[un_key] = str(uobj.get("role", "") or "")
    except Exception:
        pass

    timeline = []

    def _add_timeline_event(ts_val, uname, display_name, role, sid, page, action, target, summary_ar, summary_en, details=None):
        try:
            ts_f = float(ts_val) if ts_val is not None else 0.0
        except Exception:
            ts_f = 0.0
        un = str(uname or "").lower().strip()
        if not un:
            return
        dn = str(display_name or users_map.get(un) or un)
        rl = str(role or roles_map.get(un) or "")
        if dn and dn != un:
            users_map.setdefault(un, dn)
        if rl:
            roles_map.setdefault(un, rl)
        timeline.append({
            "ts": ts_f,
            "date": _saudi_date_str(ts_f) if ts_f else "",
            "time": _report_time_from_ts(ts_f) if ts_f else "",
            "username": un,
            "display_name": dn,
            "role": rl,
            "session_id": str(sid or ""),
            "page": str(page or "unknown"),
            "action": str(action or ""),
            "target": str(target or ""),
            "summary_ar": str(summary_ar or ""),
            "summary_en": str(summary_en or ""),
            "details": details if isinstance(details, dict) else {},
        })

    # 1) Recorded in-app activity events
    for ev in act_rows:
        if not isinstance(ev, dict):
            continue
        un = str(ev.get("username", "")).lower().strip()
        if not un:
            continue
        dn = str(ev.get("display_name") or users_map.get(un) or un)
        rl = str(ev.get("role") or roles_map.get(un) or "")
        if dn and dn != un:
            users_map[un] = dn
        if rl:
            roles_map[un] = rl
        _add_timeline_event(
            ev.get("ts"), un, dn, rl, ev.get("session_id"), ev.get("page", "unknown"),
            ev.get("action", ""), ev.get("target", ""),
            ev.get("summary_ar") or activity_event_summary(ev, True),
            ev.get("summary_en") or activity_event_summary(ev, False),
            ev.get("details") if isinstance(ev.get("details"), dict) else {},
        )

    # 2) Sessions from login_history.json -> login/logout events + session rows
    sessions = []
    for row in login_rows:
        un = str(row.get("username", "")).lower().strip()
        if not un:
            continue
        try:
            ts_f = float(row.get("ts"))
        except Exception:
            continue
        logout_ts_raw = row.get("logout_ts")
        logout_f = None
        if logout_ts_raw is not None:
            try:
                logout_f = float(logout_ts_raw)
            except Exception:
                logout_f = None
        dn = str(row.get("display_name") or users_map.get(un) or un)
        rl = str(row.get("role") or roles_map.get(un) or "")
        sid = str(row.get("session_id") or "")
        if dn and dn != un:
            users_map[un] = users_map.get(un) or dn
        if rl:
            roles_map[un] = roles_map.get(un) or rl
        dur = _report_session_seconds(row, now_ts)
        auto_closed = bool(row.get("auto_closed"))
        sessions.append({
            "ts": ts_f,
            "logout_ts": logout_f,
            "username": un,
            "display_name": dn,
            "role": rl,
            "session_id": sid,
            "duration": dur,
            "auto_closed": auto_closed,
            "date": row.get("date") or _saudi_date_str(ts_f),
            "time": row.get("time") or _report_time_from_ts(ts_f),
            "logout_date": row.get("logout_date") or (_saudi_date_str(logout_f) if logout_f else ""),
            "logout_time": row.get("logout_time") or (_report_time_from_ts(logout_f) if logout_f else ""),
        })
        # Login event
        _add_timeline_event(
            ts_f, un, dn, rl, sid, "account", "login", dn if dn and dn != un else un,
            f"تسجيل دخول: {un}" + (f" — {dn}" if dn and dn != un else ""),
            f"Login: {un}" + (f" — {dn}" if dn and dn != un else ""),
            {"session_id": sid, "role": rl},
        )
        # Logout event (when recorded / auto-closed)
        if logout_f is not None:
            auto_ar = " (تلقائي عند إغلاق المتصفح)" if auto_closed else ""
            auto_en = " (auto on browser close)" if auto_closed else ""
            dur_ar = activity_format_duration(dur, True)
            dur_en = activity_format_duration(dur, False)
            _add_timeline_event(
                logout_f, un, dn, rl, sid, "account", "logout", dn if dn and dn != un else un,
                f"تسجيل خروج{auto_ar} — مدة الجلسة: {dur_ar}",
                f"Logout{auto_en} — session duration: {dur_en}",
                {"session_id": sid, "duration_seconds": dur, "auto_closed": auto_closed},
            )

    today_date = get_saudi_time().date()
    all_dates = [e["date"] for e in timeline if e.get("date")]
    try:
        min_date = datetime.strptime(min(all_dates), "%Y-%m-%d").date() if all_dates else today_date
    except Exception:
        min_date = today_date
    try:
        max_date = datetime.strptime(max(all_dates), "%Y-%m-%d").date() if all_dates else today_date
    except Exception:
        max_date = today_date
    if max_date < today_date:
        max_date = today_date

    if "report_start_date" not in st.session_state:
        st.session_state["report_start_date"] = min_date
    if "report_end_date" not in st.session_state:
        st.session_state["report_end_date"] = today_date

    # ── Filters ──
    with st.container(border=True):
        row1 = st.columns([2.2, 1.4, 1.4])
        with row1[0]:
            def _fmt_report_user(u):
                if u == "__all__":
                    return "كل المستخدمين" if is_ar else "All users"
                nm = users_map.get(u, "")
                rl = roles_map.get(u, "")
                label = f"{nm} — {u}" if nm and nm != u else u
                return label + (f" ({rl})" if rl else "")

            sel_user = st.selectbox(
                "👤 الموظف" if is_ar else "👤 Employee",
                options=["__all__"] + sorted(users_map.keys()),
                format_func=_fmt_report_user,
                key="report_filter_user",
            )
        with row1[1]:
            start_d = st.date_input("📅 من تاريخ" if is_ar else "📅 From date", key="report_start_date")
        with row1[2]:
            end_d = st.date_input("📅 إلى تاريخ" if is_ar else "📅 To date", key="report_end_date")
        if start_d and end_d and start_d > end_d:
            start_d, end_d = end_d, start_d

        all_pages = sorted(
            set(e["page"] for e in timeline if e.get("page")),
            key=lambda p: activity_page_label(p)[0 if is_ar else 1],
        )
        all_actions = sorted(
            set(e["action"] for e in timeline if e.get("action")),
            key=lambda a: activity_action_label(a)[0 if is_ar else 1],
        )
        row2 = st.columns([2, 2, 3])
        with row2[0]:
            sel_pages = st.multiselect(
                "📄 الصفحات" if is_ar else "📄 Pages",
                options=all_pages,
                format_func=lambda p: activity_page_label(p)[0 if is_ar else 1],
                key="report_filter_pages",
            )
        with row2[1]:
            sel_actions = st.multiselect(
                "⚡ الإجراءات" if is_ar else "⚡ Actions",
                options=all_actions,
                format_func=lambda a: activity_action_label(a)[0 if is_ar else 1],
                key="report_filter_actions",
            )
        with row2[2]:
            search_txt = st.text_input(
                "🔎 بحث في التفاصيل (اسم، رقم هاتف، نص بحث، ملف...)" if is_ar else "🔎 Search details (name, phone, query, file...)",
                key="report_filter_text",
            )

    start_s = start_d.isoformat() if start_d else ""
    end_s = end_d.isoformat() if end_d else ""
    q = str(search_txt or "").strip().lower()

    def _event_matches(e):
        if sel_user != "__all__" and e.get("username") != sel_user:
            return False
        if start_s and (e.get("date") or "") < start_s:
            return False
        if end_s and (e.get("date") or "") > end_s:
            return False
        if sel_pages and e.get("page") not in sel_pages:
            return False
        if sel_actions and e.get("action") not in sel_actions:
            return False
        if q:
            p_lbl = activity_page_label(e.get("page"))
            a_lbl = activity_action_label(e.get("action"))
            try:
                det_txt = json.dumps(e.get("details") or {}, ensure_ascii=False)
            except Exception:
                det_txt = ""
            hay = " ".join([
                str(e.get("username", "")), str(e.get("display_name", "")), str(e.get("role", "")),
                str(e.get("page", "")), p_lbl[0], p_lbl[1],
                str(e.get("action", "")), a_lbl[0], a_lbl[1],
                str(e.get("target", "")), str(e.get("summary_ar", "")), str(e.get("summary_en", "")),
                str(e.get("session_id", "")), det_txt,
            ]).lower()
            if q not in hay:
                return False
        return True

    filtered = sorted([e for e in timeline if _event_matches(e)], key=lambda e: e.get("ts", 0), reverse=True)

    def _session_matches(s):
        if sel_user != "__all__" and s.get("username") != sel_user:
            return False
        if start_s and (s.get("date") or "") < start_s:
            return False
        if end_s and (s.get("date") or "") > end_s:
            return False
        return True

    filtered_sessions = sorted([s for s in sessions if _session_matches(s)], key=lambda s: s.get("ts", 0), reverse=True)

    # ── KPIs ──
    active_users = set(e["username"] for e in filtered if e.get("username"))
    login_count = len(filtered_sessions)
    search_count = sum(1 for e in filtered if e.get("action") == "search")
    copy_count = sum(1 for e in filtered if e.get("action") == "copy_phone")
    worker_view_count = sum(1 for e in filtered if e.get("action") == "worker_view")
    total_duration = sum(int(s.get("duration") or 0) for s in filtered_sessions)
    total_duration_txt = activity_format_duration(total_duration, is_ar)
    m = st.columns(6)
    m[0].metric("📌 " + ("إجمالي الأحداث" if is_ar else "Total events"), len(filtered))
    m[1].metric("👥 " + ("الموظفون النشطون" if is_ar else "Active employees"), len(active_users))
    m[2].metric("🔑 " + ("مرات الدخول" if is_ar else "Logins"), login_count)
    m[3].metric("⏱️ " + ("إجمالي مدة الجلسات" if is_ar else "Total session time"), total_duration_txt)
    m[4].metric("🔍 " + ("عمليات البحث" if is_ar else "Searches"), search_count)
    m[5].metric("📋 " + ("عرض عمال / نسخ أرقام" if is_ar else "Worker views / Phone copies"), f"{worker_view_count} / {copy_count}")

    # ── Build display dataframes ──
    timeline_records = []
    for e in filtered:
        summary = e.get("summary_ar" if is_ar else "summary_en") or e.get("target") or activity_action_label(e.get("action"))[0 if is_ar else 1]
        timeline_records.append({
            ("التاريخ" if is_ar else "Date"): e.get("date", ""),
            ("الوقت" if is_ar else "Time"): e.get("time", ""),
            ("المستخدم" if is_ar else "Username"): e.get("username", ""),
            ("الاسم" if is_ar else "Name"): e.get("display_name", ""),
            ("الدور" if is_ar else "Role"): e.get("role", ""),
            ("الصفحة" if is_ar else "Page"): activity_page_label(e.get("page"))[0 if is_ar else 1],
            ("الإجراء" if is_ar else "Action"): activity_action_label(e.get("action"))[0 if is_ar else 1],
            ("التفاصيل / ما قام به" if is_ar else "Details / What happened"): summary,
            ("الهدف / الرقم" if is_ar else "Target / Number"): e.get("target", ""),
            ("معلومات إضافية" if is_ar else "Extra info"): _report_compact_details(e.get("details"), is_ar),
            ("الجلسة" if is_ar else "Session"): _report_session_short(e.get("session_id")),
        })
    timeline_df = pd.DataFrame(timeline_records)

    def _new_stat():
        return {
            "display_name": "", "role": "", "events": 0, "last_ts": 0.0,
            "page_views": 0, "searches": 0, "worker_views": 0, "copy_phone": 0,
            "logins": 0, "duration": 0,
        }

    stats = {}
    for e in filtered:
        un = e.get("username", "")
        if not un:
            continue
        srec = stats.setdefault(un, _new_stat())
        if e.get("display_name") and not srec["display_name"]:
            srec["display_name"] = e.get("display_name")
        if e.get("role") and not srec["role"]:
            srec["role"] = e.get("role")
        srec["events"] += 1
        srec["last_ts"] = max(srec["last_ts"], float(e.get("ts") or 0))
        act = e.get("action")
        if act == "page_view":
            srec["page_views"] += 1
        elif act == "search":
            srec["searches"] += 1
        elif act == "worker_view":
            srec["worker_views"] += 1
        elif act == "copy_phone":
            srec["copy_phone"] += 1
    for s in filtered_sessions:
        un = s.get("username", "")
        if not un:
            continue
        srec = stats.setdefault(un, _new_stat())
        if s.get("display_name") and not srec["display_name"]:
            srec["display_name"] = s.get("display_name")
        if s.get("role") and not srec["role"]:
            srec["role"] = s.get("role")
        srec["logins"] += 1
        srec["duration"] += int(s.get("duration") or 0)
        srec["last_ts"] = max(srec["last_ts"], float(s.get("logout_ts") or s.get("ts") or 0))

    summary_records = []
    for un, srec in sorted(stats.items(), key=lambda kv: kv[1].get("last_ts", 0), reverse=True):
        last_txt = ""
        if srec.get("last_ts"):
            last_txt = f"{_saudi_date_str(srec['last_ts'])} {_report_time_from_ts(srec['last_ts'])}".strip()
        summary_records.append({
            ("المستخدم" if is_ar else "Username"): un,
            ("الاسم" if is_ar else "Name"): srec.get("display_name", "") or users_map.get(un, ""),
            ("الدور" if is_ar else "Role"): srec.get("role", "") or roles_map.get(un, ""),
            ("مرات الدخول" if is_ar else "Logins"): srec.get("logins", 0),
            ("إجمالي مدة الجلسات" if is_ar else "Total session time"): activity_format_duration(srec.get("duration", 0), is_ar),
            ("فتح صفحات" if is_ar else "Pages opened"): srec.get("page_views", 0),
            ("عمليات البحث" if is_ar else "Searches"): srec.get("searches", 0),
            ("عرض عمال" if is_ar else "Worker views"): srec.get("worker_views", 0),
            ("نسخ أرقام" if is_ar else "Phone copies"): srec.get("copy_phone", 0),
            ("إجمالي الأحداث" if is_ar else "Total events"): srec.get("events", 0),
            ("آخر نشاط" if is_ar else "Last activity"): last_txt or "—",
        })
    summary_df = pd.DataFrame(summary_records)

    session_records = []
    for s in filtered_sessions:
        if s.get("logout_ts") is None:
            status_txt = "نشطة الآن" if is_ar else "Active now"
        elif s.get("auto_closed"):
            status_txt = "خروج تلقائي (إغلاق المتصفح)" if is_ar else "Auto (browser closed)"
        else:
            status_txt = "مكتملة" if is_ar else "Completed"
        session_records.append({
            ("المستخدم" if is_ar else "Username"): s.get("username", ""),
            ("الاسم" if is_ar else "Name"): s.get("display_name", ""),
            ("الدور" if is_ar else "Role"): s.get("role", ""),
            ("تاريخ الدخول" if is_ar else "Login Date"): s.get("date", ""),
            ("وقت الدخول" if is_ar else "Login Time"): s.get("time", ""),
            ("تاريخ الخروج" if is_ar else "Logout Date"): s.get("logout_date") or "—",
            ("وقت الخروج" if is_ar else "Logout Time"): s.get("logout_time") or ("لم يسجل خروج" if is_ar else "Not logged out"),
            ("الحالة" if is_ar else "Status"): status_txt,
            ("مدة الجلسة" if is_ar else "Session Duration"): activity_format_duration(s.get("duration", 0), is_ar),
            ("معرف الجلسة" if is_ar else "Session ID"): str(s.get("session_id") or "") or "—",
        })
    sessions_df = pd.DataFrame(session_records)

    # ── Worker-level audit rows: every worker name + phone in searches and worker actions ──
    _w_col_date = "التاريخ" if is_ar else "Date"
    _w_col_time = "الوقت" if is_ar else "Time"
    _w_col_user = "المستخدم" if is_ar else "Username"
    _w_col_dn = "الاسم" if is_ar else "Name"
    _w_col_role = "الدور" if is_ar else "Role"
    _w_col_page = "الصفحة" if is_ar else "Page"
    _w_col_action = "الإجراء" if is_ar else "Action"
    _w_col_query = "نص البحث" if is_ar else "Search query"
    _w_col_filters = "الفلاتر" if is_ar else "Filters"
    _w_col_wname = "اسم العامل" if is_ar else "Worker name"
    _w_col_wphone = "رقم الهاتف" if is_ar else "Worker phone"
    _w_col_rcount = "عدد نتائج البحث" if is_ar else "Search results"
    _w_col_ctx = "تفاصيل / سياق" if is_ar else "Details / context"
    _w_col_sid = "الجلسة" if is_ar else "Session"

    _worker_actions = {
        "worker_view", "copy_phone", "worker_summary", "worker_full_info",
        "translate_cv", "download_cv", "download_file",
    }

    def _worker_row_matches_q(row):
        if not q:
            return True
        try:
            hay = " ".join(str(v) for v in row.values()).lower()
        except Exception:
            hay = ""
        return q in hay

    worker_activity_records = []
    for e in filtered:
        act = str(e.get("action", "") or "")
        det = e.get("details") if isinstance(e.get("details"), dict) else {}
        base_row = {
            _w_col_date: e.get("date", ""),
            _w_col_time: e.get("time", ""),
            _w_col_user: e.get("username", ""),
            _w_col_dn: e.get("display_name", ""),
            _w_col_role: e.get("role", ""),
            _w_col_page: activity_page_label(e.get("page"))[0 if is_ar else 1],
            _w_col_action: activity_action_label(act)[0 if is_ar else 1],
            _w_col_query: str(det.get("query", "") or ""),
            _w_col_filters: "",
            _w_col_wname: "",
            _w_col_wphone: "",
            _w_col_rcount: "",
            _w_col_ctx: "",
            _w_col_sid: _report_session_short(e.get("session_id")),
        }
        try:
            f_ar_txt, f_en_txt = _describe_search_filters(det.get("filters"))
            base_row[_w_col_filters] = f_ar_txt if is_ar else f_en_txt
        except Exception:
            pass
        if act == "search":
            stored_workers = det.get("workers")
            used_legacy_preview = False
            if not isinstance(stored_workers, list) or not stored_workers:
                stored_workers = det.get("results_preview") if isinstance(det.get("results_preview"), list) else []
                used_legacy_preview = bool(stored_workers)
            total_res = det.get("result_count")
            total_res_txt = str(total_res) if total_res is not None else str(det.get("workers_count", len(stored_workers)))
            for w in stored_workers:
                if isinstance(w, dict):
                    wn = str(w.get("name", "") or "").strip()
                    wp = str(w.get("phone", "") or "").strip()
                elif isinstance(w, (list, tuple)) and len(w) >= 2:
                    wn = str(w[0] or "").strip()
                    wp = str(w[1] or "").strip()
                else:
                    continue
                if not (wn or wp):
                    continue
                row = dict(base_row)
                row[_w_col_wname] = wn
                row[_w_col_wphone] = wp
                row[_w_col_rcount] = total_res_txt
                ctx_parts = []
                if det.get("workers_truncated"):
                    ctx_parts.append(("القائمة مقتطعة عند " if is_ar else "List truncated at ") + str(len(stored_workers)))
                if used_legacy_preview and isinstance(total_res, int) and total_res > len(stored_workers):
                    ctx_parts.append("عينة من سجل قديم" if is_ar else "legacy sample")
                if not ctx_parts:
                    ctx_parts.append("نتيجة بحث" if is_ar else "Search result")
                row[_w_col_ctx] = " · ".join(ctx_parts)
                if _worker_row_matches_q(row):
                    worker_activity_records.append(row)
        elif act in _worker_actions:
            wn = str(det.get("name", "") or "").strip()
            wp = str(det.get("phone", "") or "").strip()
            if act == "download_file" and not (wn and wp):
                continue
            if not (wn or wp):
                continue
            row = dict(base_row)
            row[_w_col_wname] = wn
            row[_w_col_wphone] = wp
            ctx_parts = []
            if det.get("customer"):
                _cust_txt = str(det.get("customer"))
                if det.get("customer_phone"):
                    _cust_txt += f" — {det.get('customer_phone')}"
                ctx_parts.append(("طلب العميل: " if is_ar else "Customer: ") + _cust_txt)
            if det.get("kind"):
                ctx_parts.append(("النوع: " if is_ar else "Kind: ") + str(det.get("kind")))
            if det.get("filename"):
                ctx_parts.append(("الملف: " if is_ar else "File: ") + str(det.get("filename")))
            if det.get("target_lang"):
                ctx_parts.append(("اللغة: " if is_ar else "Language: ") + str(det.get("target_lang")))
            if det.get("error"):
                ctx_parts.append(("خطأ: " if is_ar else "Error: ") + str(det.get("error"))[:120])
            if not ctx_parts:
                ctx_parts.append(str(e.get("summary_ar" if is_ar else "summary_en") or ""))
            row[_w_col_ctx] = " · ".join(c for c in ctx_parts if c)
            if _worker_row_matches_q(row):
                worker_activity_records.append(row)
    worker_activity_df = pd.DataFrame(worker_activity_records)

    def _build_report_excel():
        try:
            out = io.BytesIO()
            empty_col = ("لا توجد بيانات" if is_ar else "No data")
            # Timeline shows the short "#xxxxxxxx" session tag on screen;
            # the export carries the full session id for auditing.
            timeline_export = timeline_df
            try:
                _sess_col = "الجلسة" if is_ar else "Session"
                if not timeline_df.empty and _sess_col in timeline_df.columns and len(filtered) == len(timeline_df):
                    timeline_export = timeline_df.copy()
                    timeline_export[_sess_col] = [str(e.get("session_id") or "—") for e in filtered]
            except Exception:
                timeline_export = timeline_df
            with pd.ExcelWriter(out, engine="openpyxl") as writer:
                (timeline_export if not timeline_export.empty else pd.DataFrame({empty_col: []})).to_excel(
                    writer, index=False, sheet_name=("الخط_الزمني" if is_ar else "Timeline")
                )
                (worker_activity_df if not worker_activity_df.empty else pd.DataFrame({empty_col: []})).to_excel(
                    writer, index=False, sheet_name=("عمال_البحث_الذكي" if is_ar else "Smart_Search_Workers")
                )
                (summary_df if not summary_df.empty else pd.DataFrame({empty_col: []})).to_excel(
                    writer, index=False, sheet_name=("ملخص_الموظفين" if is_ar else "Summary")
                )
                (sessions_df if not sessions_df.empty else pd.DataFrame({empty_col: []})).to_excel(
                    writer, index=False, sheet_name=("الجلسات" if is_ar else "Sessions")
                )
            return out.getvalue()
        except Exception:
            return b""

    exp_c1, exp_c2, exp_info = st.columns([1.5, 1.5, 3])
    with exp_c1:
        excel_bytes = _build_report_excel()
        if excel_bytes:
            if st.download_button(
                "⬇️ " + ("تصدير التقرير (Excel)" if is_ar else "Export Report (Excel)"),
                data=excel_bytes,
                file_name=f"Employee_Activity_Report_{get_saudi_time().strftime('%Y%m%d_%H%M')}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                key="report_export_excel",
                width='stretch',
            ):
                try:
                    _activity_track(
                        "export_employee_report",
                        summary_ar=f"تصدير تقرير الموظفين ({len(filtered)} حدث)",
                        summary_en=f"Exported employee report ({len(filtered)} events)",
                        target="تقرير الموظفين",
                        details={"events": len(filtered), "users": len(active_users)},
                    )
                except Exception:
                    pass
    with exp_c2:
        with st.popover("🧹 " + ("مسح سجل النشاط" if is_ar else "Clear Activity Log")):
            st.warning(
                "سيتم مسح جميع أحداث النشاط (الصفحات، البحث، الإجراءات) وليس سجل الدخول."
                if is_ar else
                "This clears all activity events (pages, searches, actions) but not login history."
            )
            if st.button(
                "✅ " + ("نعم، امسح سجل النشاط" if is_ar else "Yes, Clear Activity Log"),
                type="primary", width='stretch', key="report_clear_activity_confirm",
            ):
                if clear_activity_events():
                    try:
                        _activity_track(
                            "clear_activity_log",
                            summary_ar="مسح سجل نشاط الموظفين",
                            summary_en="Cleared employee activity log",
                            target="سجل النشاط",
                        )
                    except Exception:
                        pass
                    flash_toast(
                        "تم مسح سجل النشاط بنجاح" if is_ar else "Activity log cleared successfully",
                        "success",
                    )
                    st.rerun()
                else:
                    show_toast(t("error", lang), "error")
    with exp_info:
        st.caption(
            "💡 يتم تسجيل كل صفحة يفتحها الموظف، وكل بحث/تصفية مع جميع أسماء وأرقام هواتف العمال الناتجة، وكل عامل يشاهده أو ينسخ رقمه أو ينشئ ملخصه/يترجمه/يحمّله، والإجراءات الأخرى تلقائياً."
            if is_ar else
            "💡 Every page an employee opens, each search/filter with every resulting worker name and phone, every worker viewed/copied/summarized/translated/downloaded, and other actions are recorded automatically."
        )

    def _report_display_cfg(df, wide_cols=(), session_col=None):
        """Pinned-column config, plus: wider free-text columns + session tooltip.

        __apply_pinned_columns clamps every column to 460px, which silently
        clipped long details text (e.g. the tail of "تسجيل دخول: <username>").
        Widen the few free-text columns to fit their longest cell (capped);
        the table simply scrolls horizontally instead.
        """
        cfg = __apply_pinned_columns(df)

        def _set_cfg(col, key, value):
            if col not in cfg:
                return
            try:
                cfg[col][key] = value
            except Exception:
                try:
                    setattr(cfg[col], key, value)
                except Exception:
                    pass

        def _est_px(text):
            px = 0
            for ch in str(text):
                o = ord(ch)
                if 0x1F300 <= o <= 0x1FAFF or 0x2600 <= o <= 0x27BF or 0xFE00 <= o <= 0xFE0F:
                    px += 14
                elif '\u0600' <= ch <= '\u06FF':
                    px += 8
                elif ch.isupper():
                    px += 8.5
                elif ch.isdigit():
                    px += 7.5
                elif ch.islower():
                    px += 6.5
                else:
                    px += 5
            return px

        for _col, _cap in wide_cols:
            try:
                if _col not in df.columns or df.empty:
                    continue
                _max_px = max((_est_px(v) for v in df[_col].astype(str)), default=0)
                _target = int(min(_cap, _max_px + 8))
                _cur = 0
                try:
                    _cur = int(cfg[_col].get("width") or 0)
                except Exception:
                    _cur = 0
                if _target > _cur:
                    _set_cfg(_col, "width", _target)
            except Exception:
                pass
        if session_col:
            _set_cfg(session_col, "help",
                     "أول 8 خانات من معرّف الجلسة (يبدأ بـ #) لربط أحداث الجلسة الواحدة ببعضها. المعرّف الكامل يظهر في تبويب «سجل الجلسات» وفي ملف Excel المصدّر."
                     if is_ar else
                     "First 8 chars of the session ID (shown with a # prefix) to group one session's events. The full ID is in the Sessions tab and the exported Excel file.")
        return cfg

    tab_timeline, tab_workers, tab_summary, tab_sessions = st.tabs([
        "🧭 الخط الزمني والنشاط" if is_ar else "🧭 Activity Timeline",
        "👷 عمال البحث الذكي" if is_ar else "👷 Search Workers",
        "👥 ملخص الموظفين" if is_ar else "👥 Employees Summary",
        "🔐 سجل الجلسات" if is_ar else "🔐 Sessions Log",
    ])

    with tab_timeline:
        st.caption(f"عدد الأحداث المعروضة: {len(timeline_df)}" if is_ar else f"Showing {len(timeline_df)} events")
        if timeline_df.empty:
            st.info("لا توجد أحداث مطابقة للفلاتر الحالية." if is_ar else "No events match the current filters.")
        else:
            st.dataframe(
                timeline_df, width="stretch", hide_index=True, height=560,
                column_config=_report_display_cfg(
                    timeline_df,
                    wide_cols=[
                        (("التفاصيل / ما قام به" if is_ar else "Details / What happened"), 640),
                        (("معلومات إضافية" if is_ar else "Extra info"), 560),
                    ],
                    session_col=("الجلسة" if is_ar else "Session"),
                ),
            )

    with tab_workers:
        try:
            _unique_workers = set()
            for _r in worker_activity_records:
                _nm = str(_r.get(_w_col_wname, "") or "").strip().lower()
                _ph = re.sub(r"\D", "", str(_r.get(_w_col_wphone, "") or ""))
                if _nm or _ph:
                    _unique_workers.add((_nm, _ph))
            _unique_workers_count = len(_unique_workers)
        except Exception:
            _unique_workers_count = 0
        st.caption(
            f"عدد صفوف العمال المعروضة: {len(worker_activity_df)} — عمال مميزون: {_unique_workers_count} (كل اسم ورقم هاتف ظهر في البحث الذكي أو في الإجراءات المطابقة). استخدم البحث في التفاصيل بالأعلى للتصفية باسم عامل أو رقم هاتف."
            if is_ar else
            f"Showing {len(worker_activity_df)} worker rows — {_unique_workers_count} unique workers (every worker name and phone returned by Smart Search or involved in matching actions). Use the details search above to filter by worker name or phone."
        )
        if worker_activity_df.empty:
            st.info("لا توجد أسماء أو أرقام عمال ضمن الأحداث المطابقة للفلاتر الحالية." if is_ar else "No worker names or phones match the current filters.")
        else:
            st.dataframe(
                worker_activity_df, width="stretch", hide_index=True, height=600,
                column_config=_report_display_cfg(
                    worker_activity_df,
                    wide_cols=[(_w_col_ctx, 560), (_w_col_filters, 400)],
                    session_col=_w_col_sid,
                ),
            )

    with tab_summary:
        st.caption(f"عدد الموظفين المعروضين: {len(summary_df)}" if is_ar else f"Showing {len(summary_df)} employees")
        if summary_df.empty:
            st.info("لا يوجد موظفون مطابقون للفلاتر الحالية." if is_ar else "No employees match the current filters.")
        else:
            st.dataframe(
                summary_df, width="stretch", hide_index=True, height=460,
                column_config=__apply_pinned_columns(summary_df),
            )

    with tab_sessions:
        st.caption(f"عدد الجلسات المعروضة: {len(sessions_df)}" if is_ar else f"Showing {len(sessions_df)} sessions")
        if sessions_df.empty:
            st.info("لا توجد جلسات مطابقة للفلاتر الحالية." if is_ar else "No sessions match the current filters.")
        else:
            st.dataframe(
                sessions_df, width="stretch", hide_index=True, height=460,
                column_config=__apply_pinned_columns(sessions_df),
            )


def render_permissions_content():
    lang = st.session_state.lang
    if not user_has_permission("permissions"):
        st.error("🔒 لا تملك صلاحية الوصول لهذه الصفحة" if lang == 'ar' else "🔒 Access Denied")
        return
    _all_users_map = st.session_state.auth.users or {}
    _total_u = len(_all_users_map)
    _admin_u = sum(1 for _v in _all_users_map.values() if isinstance(_v, dict) and _v.get("role") == "admin")
    _viewer_u = max(0, _total_u - _admin_u)
    _hero_sub = (
        "إدارة الحسابات والأدوار والتحكم الدقيق في الصلاحيات"
        if lang == "ar" else
        "Enterprise Access Control, Roles & Granular Feature Permissions"
    )
    _lbl_tot = "إجمالي المستخدمين" if lang == "ar" else "Total Users"
    _lbl_adm = "مديرون (Admin)" if lang == "ar" else "Admins"
    _lbl_viw = "مشاهدون (Viewer)" if lang == "ar" else "Viewers"
    st.markdown(f"""
    <style>
        .perm-hero-2026 {{
            background: linear-gradient(135deg, rgba(13, 21, 38, 0.94) 0%, rgba(17, 24, 39, 0.88) 55%, rgba(30, 27, 15, 0.72) 100%);
            border: 1px solid rgba(212, 175, 55, 0.35);
            border-radius: 20px;
            padding: 22px 26px;
            margin-bottom: 18px;
            box-shadow: 0 18px 40px rgba(0, 0, 0, 0.55), inset 0 1px 0 rgba(255, 255, 255, 0.08);
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            justify-content: space-between;
            gap: 16px;
        }}
        .perm-hero-title-2026 {{
            font-size: 1.45rem;
            font-weight: 800;
            color: #F8FAFC;
            margin: 0 0 4px 0;
            letter-spacing: 0.2px;
        }}
        .perm-hero-sub-2026 {{
            font-size: 0.88rem;
            color: rgba(226, 232, 240, 0.72);
            margin: 0;
        }}
        .perm-stats-2026 {{
            display: flex;
            flex-wrap: wrap;
            gap: 10px;
        }}
        .perm-stat-pill-2026 {{
            background: rgba(255, 255, 255, 0.05);
            border: 1px solid rgba(255, 255, 255, 0.12);
            border-radius: 14px;
            padding: 8px 14px;
            min-width: 96px;
            text-align: center;
            backdrop-filter: blur(8px);
        }}
        .perm-stat-val-2026 {{
            font-size: 1.15rem;
            font-weight: 800;
            color: #D4AF37;
            line-height: 1.2;
        }}
        .perm-stat-lbl-2026 {{
            font-size: 0.72rem;
            color: rgba(226, 232, 240, 0.72);
        }}
        .perm-user-card-2026 {{
            background: linear-gradient(135deg, rgba(255, 255, 255, 0.06), rgba(255, 255, 255, 0.02));
            border: 1px solid rgba(212, 175, 55, 0.28);
            border-radius: 16px;
            padding: 14px 18px;
            margin-bottom: 16px;
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            justify-content: space-between;
            gap: 12px;
        }}
        .perm-user-left-2026 {{
            display: flex;
            align-items: center;
            gap: 14px;
        }}
        .perm-avatar-2026 {{
            width: 48px;
            height: 48px;
            border-radius: 14px;
            background: linear-gradient(135deg, #D4AF37, #8B6F1F);
            color: #0B1120;
            font-weight: 800;
            font-size: 1.1rem;
            display: flex;
            align-items: center;
            justify-content: center;
            box-shadow: 0 6px 18px rgba(212, 175, 55, 0.28);
            overflow: hidden;
        }}
        .perm-avatar-2026 img {{
            width: 100%;
            height: 100%;
            object-fit: cover;
        }}
        .perm-role-badge-2026 {{
            padding: 5px 12px;
            border-radius: 999px;
            font-size: 0.76rem;
            font-weight: 800;
            letter-spacing: 0.6px;
            text-transform: uppercase;
        }}
        .perm-role-admin-2026 {{
            background: rgba(212, 175, 55, 0.18);
            color: #FACC15;
            border: 1px solid rgba(212, 175, 55, 0.55);
            box-shadow: 0 0 12px rgba(212, 175, 55, 0.25);
        }}
        .perm-role-viewer-2026 {{
            background: rgba(34, 197, 94, 0.16);
            color: #4ADE80;
            border: 1px solid rgba(34, 197, 94, 0.55);
            box-shadow: 0 0 12px rgba(34, 197, 94, 0.25);
        }}
        .perm-group-hdr-2026 {{
            background: linear-gradient(90deg, rgba(212, 175, 55, 0.14), rgba(255, 255, 255, 0.02));
            border-inline-start: 3px solid #D4AF37;
            border-radius: 10px;
            padding: 7px 12px;
            margin: 14px 0 10px 0;
            font-size: 0.92rem;
            font-weight: 700;
            color: #F8FAFC;
        }}
        div[data-testid="stFormSubmitButton"] button {{
            background: linear-gradient(135deg, #16A34A 0%, #22C55E 100%) !important;
            color: #FFFFFF !important;
            border: 1px solid #4ADE80 !important;
            border-radius: 14px !important;
            font-weight: 700 !important;
            box-shadow: 0 8px 22px rgba(34, 197, 94, 0.35) !important;
            transition: all 0.25s ease !important;
        }}
        div[data-testid="stFormSubmitButton"] button:hover {{
            box-shadow: 0 10px 28px rgba(34, 197, 94, 0.55) !important;
            transform: translateY(-1px) !important;
        }}
    </style>
    <div class="perm-hero-2026">
        <div>
            <div class="perm-hero-title-2026">🛡️ {t('permissions_title', lang)}</div>
            <p class="perm-hero-sub-2026">{_hero_sub}</p>
        </div>
        <div class="perm-stats-2026">
            <div class="perm-stat-pill-2026">
                <div class="perm-stat-val-2026">{_total_u}</div>
                <div class="perm-stat-lbl-2026">{_lbl_tot}</div>
            </div>
            <div class="perm-stat-pill-2026">
                <div class="perm-stat-val-2026">{_admin_u}</div>
                <div class="perm-stat-lbl-2026">{_lbl_adm}</div>
            </div>
            <div class="perm-stat-pill-2026">
                <div class="perm-stat-val-2026">{_viewer_u}</div>
                <div class="perm-stat-lbl-2026">{_lbl_viw}</div>
            </div>
        </div>
    </div>
    """, unsafe_allow_html=True)
    
    def _perm_msg(msg):
        """Return permission-operation feedback in the active UI language."""
        if lang == 'ar':
            return msg
        _en_map = {
            "اسم المستخدم فارغ": "Username is required",
            "User already exists": "User already exists",
            "User added successfully": "User added successfully",
            "هذه العملية متاحة لصلاحيات المدير (admin) فقط": "This action is available to administrators (admin) only",
            "لا يمكن حذف المدير الرئيسي": "The main administrator cannot be deleted",
            "المستخدم غير موجود في النظام": "User not found in the system",
            "تم الحذف": "Deleted",
            "فشل الحذف": "Delete failed",
            "تعذر حفظ البيانات محلياً": "Failed to save data locally",
            "تعذر حفظ التعديل في السحابة. تحقق من الاتصال وحاول مرة أخرى": "Failed to save the change to the cloud. Check your connection and try again",
        }
        s = str(msg)
        if s.strip() in _en_map:
            return _en_map[s.strip()]
        return _translate_notif_value(s) if _contains_arabic(s) else s

    # Persistent Success Message after Rerun
    if st.session_state.get('permissions_success'):
        show_toast(st.session_state.permissions_success, "success")
        del st.session_state.permissions_success
    if st.session_state.get('permissions_error'):
        show_toast(st.session_state.permissions_error, "error")
        del st.session_state.permissions_error

    with st.expander(t("add_user", lang), expanded=False):
        with st.form("new_user"):
            u = st.text_input(t("username", lang))
            p = st.text_input(t("password", lang), type="password")
            
            # Bilingual Name Inputs
            c1, c2 = st.columns(2)
            with c1:
                fn_ar = st.text_input(t("first_name_ar", lang))
                ftn_ar = st.text_input(t("father_name_ar", lang))
            with c2:
                fn_en = st.text_input(t("first_name_en", lang))
                ftn_en = st.text_input(t("father_name_en", lang))
                
            r = st.selectbox(t("role", lang), ["viewer", "admin"])
            if st.form_submit_button(t("add_btn", lang)):
                s, m = st.session_state.auth.add_user(u, p, r, fn_ar, ftn_ar, fn_en, ftn_en)
                if s: 
                    try:
                        _activity_track(
                            "permissions_add_user",
                            summary_ar=f"إضافة مستخدم جديد: {str(u).strip().lower()} (الدور: {r})",
                            summary_en=f"Added new user: {str(u).strip().lower()} (role: {r})",
                            target=str(u).strip().lower(),
                            details={"target_user": str(u).strip().lower(), "role": r, "name_ar": f"{fn_ar} {ftn_ar}".strip(), "name_en": f"{fn_en} {ftn_en}".strip()},
                        )
                    except Exception:
                        pass
                    st.session_state.permissions_success = t("user_added", lang)
                    st.rerun()
                else: show_toast(_perm_msg(m), "error")

    st.subheader(t("users_list", lang))
    
    # Show loading when preparing user data
    perm_loader = show_loading_hourglass()
    users = st.session_state.auth.users
    user_list = list(users.keys())
    perm_loader.empty()
    
    selected_user = st.selectbox(t("select_user", lang), user_list, key="permissions_select_user")
    if selected_user:
        current_data = users[selected_user]
        with st.form(f"edit_user_form_{selected_user}"):
            _cur_role_val = current_data.get("role", "viewer")
            _cur_perms_list = current_data.get("permissions", []) or []
            _perm_lbl_map = {
                d["key"]: (d["label_ar"] if lang == "ar" else d["label_en"])
                for d in VIEWER_PERMISSION_DEFS
            }
            if _cur_role_val == "admin" or "all" in _cur_perms_list:
                _active_perms_str = "الكل (admin)" if lang == "ar" else "All (admin)"
            else:
                _active_lbls = [_perm_lbl_map[k] for k in _cur_perms_list if k in _perm_lbl_map]
                _active_perms_str = "، ".join(_active_lbls) if _active_lbls else (
                    "لا توجد صلاحيات إضافية مفعّلة" if lang == "ar" else "No extra permissions enabled"
                )
            _disp_full_ar = f"{current_data.get('first_name_ar', '')} {current_data.get('father_name_ar', '')}".strip()
            _disp_full_en = f"{current_data.get('first_name_en', '')} {current_data.get('father_name_en', '')}".strip()
            _disp_full = (_disp_full_ar or _disp_full_en) if lang == "ar" else (_disp_full_en or _disp_full_ar)
            _av_b64 = st.session_state.auth.get_avatar(selected_user)
            if _av_b64:
                _av_src = _av_b64 if str(_av_b64).startswith("data:") else f"data:image/png;base64,{_av_b64}"
                _av_html = f'<img src="{_av_src}" />'
            else:
                _av_html = str(selected_user)[:2].upper()
            _badge_cls = "perm-role-admin-2026" if _cur_role_val == "admin" else "perm-role-viewer-2026"
            _active_cnt_txt = (
                f"{len([k for k in _cur_perms_list if k in _perm_lbl_map])} / {len(VIEWER_PERMISSION_DEFS)} مفعّلة"
                if _cur_role_val != "admin" and "all" not in _cur_perms_list else
                ("كامل الصلاحيات" if lang == "ar" else "Full Access")
            )
            st.markdown(f"""
            <div class="perm-user-card-2026">
                <div class="perm-user-left-2026">
                    <div class="perm-avatar-2026">{_av_html}</div>
                    <div>
                        <div style="font-size:1.05rem;font-weight:800;color:#F8FAFC;">@{selected_user} {f"· {_disp_full}" if _disp_full else ""}</div>
                        <div style="font-size:0.78rem;color:rgba(226,232,240,0.72);margin-top:2px;">{_active_cnt_txt}</div>
                    </div>
                </div>
                <span class="perm-role-badge-2026 {_badge_cls}">{_cur_role_val}</span>
            </div>
            """, unsafe_allow_html=True)
            current_role_idx = 0 if _cur_role_val == "viewer" else 1
            new_role = st.radio(
                t("role", lang),
                ["viewer", "admin"],
                index=current_role_idx,
                horizontal=True,
                key=f"edit_role_{selected_user}",
            )
            
            # Bilingual Edits
            c1, c2 = st.columns(2)
            with c1:
                new_f_ar = st.text_input(t("first_name_ar", lang), value=current_data.get("first_name_ar", ""), autocomplete="off", key=f"edit_f_ar_{selected_user}")
                new_fa_ar = st.text_input(t("father_name_ar", lang), value=current_data.get("father_name_ar", ""), autocomplete="off", key=f"edit_fa_ar_{selected_user}")
            with c2:
                new_f_en = st.text_input(t("first_name_en", lang), value=current_data.get("first_name_en", ""), autocomplete="off", key=f"edit_f_en_{selected_user}")
                new_fa_en = st.text_input(t("father_name_en", lang), value=current_data.get("father_name_en", ""), autocomplete="off", key=f"edit_fa_en_{selected_user}")
                
            existing_plain_pw = str(current_data.get("plain_password", "") or "")
            new_pass = st.text_input(
                t("new_password", lang),
                value=existing_plain_pw,
                autocomplete="off",
                placeholder=(
                    "كلمة المرور مشفرة — اكتب كلمة مرور جديدة لحفظها وعرضها"
                    if lang == "ar" else
                    "Password is hashed — enter a new password to save & display it"
                ),
                key=f"edit_pass_{selected_user}",
            )
            
            # Additional Permissions Toggle (all admin/hidden features controllable for viewer)
            st.markdown(f"**⚙️ {t('permissions', lang)}**")
            current_perms = current_data.get("permissions", []) or []
            is_editing_admin = (current_data.get("role") == "admin")
            if is_editing_admin:
                st.caption(
                    "صلاحية admin تمنح جميع الصلاحيات تلقائياً. عند التحويل إلى viewer سيتم تطبيق الصلاحيات المحددة أدناه."
                    if lang == 'ar' else
                    "Admin role automatically grants all permissions. When switching to viewer, the toggles below will apply."
                )

            perm_toggles = {}
            groups = []
            for pdef in VIEWER_PERMISSION_DEFS:
                gname = pdef["group_ar"] if lang == 'ar' else pdef["group_en"]
                if gname not in groups:
                    groups.append(gname)

            for gname in groups:
                st.markdown(f'<div class="perm-group-hdr-2026">{gname}</div>', unsafe_allow_html=True)
                g_items = [d for d in VIEWER_PERMISSION_DEFS if (d["group_ar"] if lang == 'ar' else d["group_en"]) == gname]
                p_col1, p_col2 = st.columns(2)
                for idx_p, pdef in enumerate(g_items):
                    pk = pdef["key"]
                    plbl = pdef["label_ar"] if lang == 'ar' else pdef["label_en"]
                    pval = True if is_editing_admin else (pk in current_perms or "all" in current_perms)
                    with (p_col1 if idx_p % 2 == 0 else p_col2):
                        perm_toggles[pk] = st.toggle(
                            plbl,
                            value=pval,
                            key=f"perm_toggle_{selected_user}_{pk}",
                        )
            
            if st.form_submit_button(t("update_btn", lang)):
                # Prepare permission list
                if new_role == "admin":
                    new_perms = ["all", "can_delete"]
                else:
                    new_perms = ["read"]
                    for pdef in VIEWER_PERMISSION_DEFS:
                        pk = pdef["key"]
                        if perm_toggles.get(pk):
                            new_perms.append(pk)
                
                st.session_state.auth.update_role(selected_user, new_role)
                st.session_state.auth.update_permissions(selected_user, new_perms)
                st.session_state.auth.update_profile(selected_user, new_f_ar, new_fa_ar, new_f_en, new_fa_en)
                _new_pass_clean = str(new_pass or "").strip()
                _password_was_changed = bool(_new_pass_clean and _new_pass_clean != existing_plain_pw)
                if _password_was_changed:
                    st.session_state.auth.update_password(selected_user, _new_pass_clean)
                    # If the currently logged-in Admin changed their own password, update this device's hash/token
                    _cur_u_name = str((st.session_state.get("user") or {}).get("username", "")).strip().lower()
                    if str(selected_user).strip().lower() == _cur_u_name:
                        _new_pw_hash = st.session_state.auth.hash_password(_new_pass_clean)
                        st.session_state['_auth_pw_hash'] = _new_pw_hash
                        st.session_state.user['password'] = _new_pw_hash
                        st.session_state['_pending_mobile_login'] = {
                            'u': _cur_u_name,
                            'token': _create_mobile_token(_cur_u_name, _new_pw_hash),
                            'display_name': (
                                f"{st.session_state.user.get('first_name_ar', '')} {st.session_state.user.get('father_name_ar', '')}".strip()
                                or _cur_u_name
                            ),
                        }
                
                try:
                    _activity_track(
                        "permissions_update_user",
                        summary_ar=f"تعديل بيانات المستخدم: {selected_user} — الدور: {new_role} — الصلاحيات: {', '.join(new_perms) or 'بدون'}" + (" — تغيير كلمة المرور" if _password_was_changed else ""),
                        summary_en=f"Updated user: {selected_user} — role: {new_role} — permissions: {', '.join(new_perms) or 'none'}" + (" — password changed" if _password_was_changed else ""),
                        target=str(selected_user),
                        details={
                            "target_user": str(selected_user), "role": new_role, "permissions": new_perms,
                            "name_ar": f"{new_f_ar} {new_fa_ar}".strip(), "name_en": f"{new_f_en} {new_fa_en}".strip(),
                            "password_changed": bool(_password_was_changed),
                        },
                    )
                except Exception:
                    pass
                st.session_state.permissions_success = t("update_success", lang)
                st.rerun()

        # Profile Photo Upload Section
        st.markdown("---")
        st.markdown(f"**🖼️ {'صورة الملف الشخصي' if lang == 'ar' else 'Profile Photo'}**")
        
        # Show current avatar
        current_avatar = st.session_state.auth.get_avatar(selected_user)
        av_col1, av_col2 = st.columns([1, 3])
        with av_col1:
            if current_avatar:
                img_src = current_avatar if str(current_avatar).startswith('data:') else f"data:image/png;base64,{current_avatar}"
                st.markdown(f'<img src="{img_src}" style="width:80px;height:80px;border-radius:50%;object-fit:cover;border:2px solid #D4AF37;" />', unsafe_allow_html=True)
            else:
                st.markdown('<div style="width:80px;height:80px;border-radius:50%;background:linear-gradient(135deg,#D4AF37,#8B7520);display:flex;align-items:center;justify-content:center;font-size:36px;">👤</div>', unsafe_allow_html=True)
        with av_col2:
            uploaded_photo = st.file_uploader(
                "رفع صورة (PNG/JPG)" if lang == 'ar' else "Upload Photo (PNG/JPG)", 
                type=["png","jpg","jpeg"],
                key=f"avatar_upload_{selected_user}",
                label_visibility="collapsed"
            )
            if uploaded_photo:
                try:
                    from PIL import Image
                    import io
                    
                    img = Image.open(uploaded_photo)
                    
                    # Auto center-crop to 1:1 square
                    w, h = img.size
                    side = min(w, h)
                    left = (w - side) // 2
                    top  = (h - side) // 2
                    img_cropped = img.crop((left, top, left + side, top + side))
                    img_cropped = img_cropped.resize((256, 256), Image.LANCZOS)
                    
                    # Preview
                    prev_buf = io.BytesIO()
                    img_cropped.convert("RGB").save(prev_buf, format="JPEG", quality=85)
                    prev_b64 = base64.b64encode(prev_buf.getvalue()).decode('utf-8')
                    st.markdown(
                        f'<div style="display:flex;justify-content:center;margin:10px 0;">'
                        f'<img src="data:image/jpeg;base64,{prev_b64}" '
                        f'style="width:150px;height:150px;border-radius:50%;object-fit:cover;border:3px solid #D4AF37;" /></div>',
                        unsafe_allow_html=True
                    )
                    st.caption("👆 " + ("معاينة الصورة - سيتم اقتصاصها تلقائياً بشكل دائري" if lang == 'ar' else "Preview — auto center-cropped to circle"))
                    
                    if st.button("💾 " + ("حفظ الصورة" if lang == 'ar' else "Save Photo"), key="save_avatar_btn", type="primary"):
                        buf = io.BytesIO()
                        img_cropped.convert("RGB").save(buf, format="JPEG", quality=85)
                        avatar_bytes = buf.getvalue()
                        avatar_b64 = base64.b64encode(avatar_bytes).decode('utf-8')
                        full_uri = f"data:image/jpeg;base64,{avatar_b64}"
                        
                        saved_ok = st.session_state.auth.update_avatar(selected_user, full_uri)
                        try:
                            _activity_track(
                                "permissions_update_avatar",
                                summary_ar=f"{'تحديث صورة المستخدم' if saved_ok else 'فشل تحديث صورة المستخدم'}: {selected_user}",
                                summary_en=f"{'Updated user photo' if saved_ok else 'Failed to update user photo'}: {selected_user}",
                                target=str(selected_user),
                                details={"target_user": str(selected_user), "ok": bool(saved_ok)},
                            )
                        except Exception:
                            pass
                        if saved_ok:
                            st.session_state.permissions_success = "✅ " + ("تم حفظ الصورة بنجاح" if lang == 'ar' else "Photo saved successfully!")
                        else:
                            st.session_state.permissions_error = "❌ " + ("تعذر حفظ الصورة، حاول مرة أخرى" if lang == 'ar' else "Could not save the photo, please try again")
                        st.rerun()
                except Exception as e:
                    st.error("عذراً، حدث خطأ أثناء معالجة الصورة. الرجاء التأكد من أن الملف سليم." if lang == 'ar' else "Error processing image. Please ensure valid file.")
                    print(f"Avatar upload error: {e}")

        if selected_user != "admin":
            st.markdown("""
                <style>
                /* Style only the delete button within the popover trigger */
                div[data-testid="stPopover"] > button {
                    background-color: #8B0000 !important;
                    color: #D4AF37 !important;
                    border: 1px solid #D4AF37 !important;
                    padding: 8px 25px !important;
                    font-size: 14px !important;
                    border-radius: 12px !important;
                    transition: 0.3s !important;
                    text-transform: uppercase;
                    letter-spacing: 1px;
                }
                div[data-testid="stPopover"] > button:hover {
                    background-color: #D4AF37 !important;
                    color: #000 !important;
                    box-shadow: 0 0 15px rgba(212, 175, 55, 0.4) !important;
                }
                </style>
            """, unsafe_allow_html=True)
            
            # Use columns to make the button "small" or centered
            c1, c2, c3 = st.columns([1, 1, 1])
            with c1:
                with st.popover("حذف المستخدم" if lang=='ar' else "Delete User"):
                    st.warning("هل أنت متأكد من حذف هذا المستخدم؟" if lang=='ar' else "Are you sure you want to delete this user?")
                    if st.button("نعم، احذف المستخدم" if lang=='ar' else "Yes, Delete User", type="primary", width='stretch'):
                        res = st.session_state.auth.delete_user(selected_user)
                        
                        # Handle both old (bool) and new (tuple) return types safely
                        if isinstance(res, tuple):
                            success, message = res
                        else:
                            success, message = res, ("تم الحذف" if res else "فشل الحذف")
                            
                        if success:
                            try:
                                _activity_track(
                                    "permissions_delete_user",
                                    summary_ar=f"حذف المستخدم: {selected_user}",
                                    summary_en=f"Deleted user: {selected_user}",
                                    target=str(selected_user),
                                    details={"target_user": str(selected_user)},
                                )
                            except Exception:
                                pass
                            st.session_state.permissions_success = "تم حذف المستخدم بنجاح" if lang == 'ar' else "User deleted successfully"
                            st.rerun()
                        else:
                            show_toast(f"{'خطأ' if lang == 'ar' else 'Error'}: {_perm_msg(message)}", "error")
    
    # Translate table keys for Users Table
    table_data = []
    for k, v in users.items():
        table_data.append({
            t_col("User", lang): k,
            t_col("Role", lang): v.get('role', 'viewer')
        })
    
    # Stylized DataFrame (styled once)
    df_users = pd.DataFrame(table_data)
    _users_styled = style_df(df_users)
    st.dataframe(_users_styled, width='content', column_config=__apply_pinned_columns(_users_styled))

def render_order_processing_content():
    """Order Processing: Matches Customer Requests with available Workers."""
    lang = st.session_state.lang
    st.markdown('<div class="programmer-signature-neon">By: Alsaeed Alwazzan</div>', unsafe_allow_html=True)
    st.title(f" {t('order_processing_title', lang)}")
    
    # Auto-scroll to top when navigating here from the sidebar button
    if st.session_state.get("op_jump_to_latest", False):
        st.components.v1.html(
            "<script>window.parent.document.querySelector('section.main').scrollTo({top: 0, behavior: 'smooth'});</script>",
            height=0
        )
        
    loading_placeholder = show_loading_hourglass()
    start_op_time = time.time()
    
    try:
        customers_df = st.session_state.db.fetch_customer_requests()
        workers_df = st.session_state.db.fetch_data()
    except Exception as e:
        loading_placeholder.empty()
        st.error(f"{t('error', lang)}: {e}")
        return
    
    # --- Filter by customer company from notification (?company=...) ---
    _nc = str(st.query_params.get('company', '') or '').strip()
    if _nc:
        comp_col = None
        for c in customers_df.columns:
            cc = str(c).strip()
            if ('company' in cc.lower()) or ('شركة' in cc) or ('المؤسسة' in cc):
                comp_col = c
                break
        if comp_col is not None:
            customers_df = customers_df[customers_df[comp_col].astype(str).str.contains(_nc, case=False, na=False)]
    try: st.query_params.clear()
    except Exception: pass
    
    # Ensure at least 0.6s of visibility for the premium rotating feel
    elapsed = time.time() - start_op_time
    if elapsed < 0.6:
        time.sleep(0.6 - elapsed)
        
    loading_placeholder.empty()
    
    if customers_df.empty:
        st.warning(t("no_data", lang))
        return
    
    if workers_df.empty:
        st.warning("لا توجد بيانات عمال" if lang == 'ar' else "No worker data available")
        return

    # --- NEW: Advanced Filtering Panel (Matching Image) ---
    ai_title = "(AI) البحث الذكي" if lang == 'ar' else "Smart Search (AI)"
    st.markdown(f'<div class="mobile-neon-text" style="color: #D4AF37; font-weight: 600; margin-bottom: 5px; font-family: \'Cairo\', sans-serif;">{ai_title}</div>', unsafe_allow_html=True)
    
    with st.expander("🔍 " + ("تصفية متقدمة" if lang == 'ar' else "Advanced Filtering"), expanded=False):
        # 1. Row: Scheduling & Dates - Centered
        st.markdown(f'<div class="premium-filter-label">📅 {t("filter_dates_group", lang)}</div>', unsafe_allow_html=True)
        # Using 5 columns [Pad, Item, Item, Item, Pad]
        r_pad1, rc3, rc2, rc1, r_pad2 = st.columns([0.5, 1, 1, 1, 0.5])
        with rc3: # Rightmost (Arabic)
            age_enabled = st.checkbox(t("age", lang) if lang == 'en' else f"تفعيل {t('age', lang)}", key="op_age_en")
            if age_enabled:
                ac1, ac2 = st.columns(2)
                with ac1: a_min = st.number_input("من سن" if lang == 'ar' else "From", 1, 100, 16, key="op_age_min")
                with ac2: a_max = st.number_input("إلى سن" if lang == 'ar' else "To", 1, 100, 35, key="op_age_max")
                age_range = (a_min, a_max)
            else: age_range = (16, 35)
        with rc2:
            contract_enabled = st.checkbox(t("contract_end", lang) if lang == 'en' else f"تفعيل {t('contract_end', lang)}", key="op_cont_en")
            if contract_enabled:
                c_start = st.date_input("من", value=datetime.today(), key="op_cont_start")
                c_end = st.date_input("إلى", value=datetime.today() + timedelta(days=365), key="op_cont_end")
        with rc1:
            date_enabled = st.checkbox(t("registration_date", lang) if lang == 'en' else f"تفعيل {t('registration_date', lang)}", key="op_date_en")
            if date_enabled:
                d_start = st.date_input("من", value=datetime.today() - timedelta(days=30), key="op_date_start")
                d_end = st.date_input("إلى", value=datetime.today(), key="op_date_end")

        # 2. Row: Advanced Smart Filtering - Centered
        st.markdown(f'<div class="premium-filter-label">⚙️ {t("filter_advanced_group", lang)}</div>', unsafe_allow_html=True)
        # Using 5 columns [Pad, Expired, NotWorking, Dropdown, Pad]
        s_pad1, sc1, sc2, sc3, s_pad2 = st.columns([0.4, 1, 1, 1.8, 0.4])
        with sc1:
            expired_only = st.checkbox(t("expired_filter", lang), key="op_expired")
        with sc2:
            not_working_only = st.checkbox(t("not_working_no", lang), key="op_not_working")
        with sc3:
            # Inner columns: Dropdown on Right (Col1), Label on Left (Col2)
            ic, lc = st.columns([1.2, 1])
            transfer_options = {"": f"— {t('transfer_all', lang)} —", "First time": t("transfer_1", lang), "Second time": t("transfer_2", lang), "The third time": t("transfer_3", lang), "More than three": t("transfer_more", lang)}
            with ic:
                selected_transfer_label = st.selectbox("", options=list(transfer_options.values()), key="op_transfer", label_visibility="collapsed")
            with lc:
                st.markdown(f'<div style="font-family: \'Cairo\', sans-serif; font-size: 0.95rem; font-weight: 500; color: #FFFFFF; text-align: left; margin-top: 8px;">{t("transfer_count_label", lang)}</div>', unsafe_allow_html=True)
            trans_count = [k for k, v in transfer_options.items() if v == selected_transfer_label][0]
        
        # 3. Row: Status Flags - Centered
        st.markdown("<div style='margin-bottom: 10px;'></div>", unsafe_allow_html=True)
        # Using 7 columns [Pad, 5 items, Pad]
        t_pad1, tc5, tc4, tc3, tc2, tc1, t_pad2 = st.columns([0.2, 1, 1, 1, 1, 1, 0.2])
        with tc5:
            domestic_worker = st.checkbox(t("domestic_worker_filter", lang), key="op_domestic_worker")
        with tc4:
            no_huroob = st.checkbox(t("no_huroob", lang), key="op_no_huroob")
        with tc3:
            yes_huroob = st.checkbox(t("yes_huroob_label", lang), key="op_yes_huroob")
        with tc2:
            sponsor_transfer = st.checkbox(t("sponsor_transfer_yes", lang), key="op_sponsor_transfer")
        with tc1:
            work_outside = st.checkbox(t("work_outside_city", lang), key="op_outside")

        # 4. Row: New Smart Filters (Ready to Work / Iqama Valid / Experience) - Centered
        st.markdown("<div style='margin-bottom: 10px;'></div>", unsafe_allow_html=True)
        n_pad1, nc1, nc2, nc3, n_pad2 = st.columns([0.4, 1, 1, 1.7, 0.4])
        yes_no_opts = [t("filter_option_all", lang), t("filter_option_yes", lang), t("filter_option_no", lang)]
        with nc1:
            st.markdown(f'<div style="font-family: \'Cairo\', sans-serif; font-size: 0.88rem; font-weight: 600; color: #FFFFFF; text-align: right; margin-bottom: 6px;">{t("ready_to_work_filter", lang)}</div>', unsafe_allow_html=True)
            op_sel_ready = st.selectbox("", options=yes_no_opts, key="op_ready_to_work", label_visibility="collapsed")
        with nc2:
            st.markdown(f'<div style="font-family: \'Cairo\', sans-serif; font-size: 0.88rem; font-weight: 600; color: #FFFFFF; text-align: right; margin-bottom: 6px;">{t("iqama_valid_filter", lang)}</div>', unsafe_allow_html=True)
            op_sel_iqama = st.selectbox("", options=yes_no_opts, key="op_iqama_valid", label_visibility="collapsed")
        with nc3:
            st.markdown(f'<div style="font-family: \'Cairo\', sans-serif; font-size: 0.88rem; font-weight: 600; color: #FFFFFF; text-align: right; margin-bottom: 6px;">{t("experience_field_filter", lang)}</div>', unsafe_allow_html=True)
            op_exp_placeholder = "مثل: < 1 أو > 5 أو = 3 سنوات" if lang == 'ar' else "e.g. < 1 or > 5 or = 3 years"
            op_sel_exp = st.text_input("", placeholder=op_exp_placeholder, key="op_experience_input", label_visibility="collapsed")

        # Apply Filters using SmartSearchEngine
        filters = {
            'age_enabled': age_enabled,
            'age_min': age_range[0] if age_enabled else None,
            'age_max': age_range[1] if age_enabled else None,
            'contract_enabled': contract_enabled,
            'contract_end_start': c_start if contract_enabled else None,
            'contract_end_end': c_end if contract_enabled else None,
            'date_enabled': date_enabled,
            'date_start': d_start if date_enabled else None,
            'date_end': d_end if date_enabled else None,
            'expired_only': expired_only,
            'not_working_only': not_working_only,
            'no_huroob': no_huroob,
            'yes_huroob': yes_huroob,
            'sponsor_transfer': sponsor_transfer,
            'work_outside_city': work_outside,
            'domestic_worker': domestic_worker,
            'transfer_count': trans_count if trans_count != "" else None,
            
            # --- New advanced filters: Ready to Work / Iqama Valid / Experience ---
            'ready_to_work': 'Yes' if (op_sel_ready and op_sel_ready == t("filter_option_yes", lang)) else ('No' if op_sel_ready and op_sel_ready != t("filter_option_all", lang) else None),
            'iqama_valid': 'Yes' if (op_sel_iqama and op_sel_iqama == t("filter_option_yes", lang)) else ('No' if op_sel_iqama and op_sel_iqama != t("filter_option_all", lang) else None),
        }
        
        # Parse experience condition for order processing
        if op_sel_exp and op_sel_exp.strip() and op_sel_exp.strip() != t("filter_option_all", lang):
            _op_exp_text = op_sel_exp.strip()
            _op_exp_m = re.match(r'\s*(<=|>=|<|>|=)\s*(\d+)', _op_exp_text)
            if _op_exp_m:
                filters['experience_op'] = _op_exp_m.group(1)
                filters['experience_val'] = int(_op_exp_m.group(2))
            else:
                _op_exp_m2 = re.match(r'\s*(\d+)\s*', _op_exp_text)
                if _op_exp_m2:
                    filters['experience_op'] = '>='
                    filters['experience_val'] = int(_op_exp_m2.group(1))
        if any(filters.values()):
            total_orig_workers = len(workers_df)
            engine = SmartSearchEngine(workers_df)
            workers_df = engine.search("", filters=filters)
            try:
                _op_search_sig = (
                    str((st.session_state.get("user") or {}).get("username", "")).lower(),
                    repr(sorted((str(k), str(v)) for k, v in filters.items())),
                )
                if st.session_state.get("_activity_op_search_sig") != _op_search_sig:
                    _track_search_event("", filters, workers_df, source_page="order_processing")
                    st.session_state["_activity_op_search_sig"] = _op_search_sig
            except Exception:
                pass
            st.info(f"💡 {'تم تطبيق التصفية: متاح حالياً ' if lang == 'ar' else 'Filter applied: available '} {len(workers_df)} {' عامل' if lang == 'ar' else ' workers'} ({'من أصل ' if lang == 'ar' else 'out of '} {total_orig_workers})")

    # --- Resume Original Logic ---

    # --- Customer Column Names (name-based lookup to handle __sheet_row offset) ---
    def find_cust_col(keywords):
        for c in customers_df.columns:
            c_lower = str(c).lower()
            if all(kw in c_lower for kw in keywords): return c
        return None
    
    # --- GLOBAL SORT: Newest Requests First ---
    ts_sort_col = find_cust_col(["timestamp"]) or find_cust_col(["الطابع"]) or find_cust_col(["تاريخ"])
    if not ts_sort_col and len(customers_df.columns) > 0:
        if customers_df.columns[0] == "__sheet_row" and len(customers_df.columns) > 1:
            ts_sort_col = customers_df.columns[1]
        else:
            ts_sort_col = customers_df.columns[0]
            
    if ts_sort_col:
        try:
            # Robust parsing for Arabic AM/PM markers
            def robust_parse(v):
                if not v: return pd.NaT
                s = str(v).replace('م', 'PM').replace('ص', 'AM')
                return pd.to_datetime(s, errors='coerce')
                
            customers_df['__temp_sort'] = customers_df[ts_sort_col].apply(robust_parse)
            # Sort newest first
            customers_df = customers_df.sort_values(by='__temp_sort', ascending=False)
            customers_df = customers_df.drop(columns=['__temp_sort'])
        except:
            pass
    
    c_company = find_cust_col(["company"]) or find_cust_col(["شركه"]) or find_cust_col(["مؤسس"])
    c_responsible = find_cust_col(["responsible"]) or find_cust_col(["مسؤول"])
    c_mobile = find_cust_col(["mobile"]) or find_cust_col(["موبيل"])
    c_category = find_cust_col(["category"]) or find_cust_col(["فئ"])
    c_nationality = find_cust_col(["nationality"]) or find_cust_col(["جنسي"])
    c_location = find_cust_col(["location"]) or find_cust_col(["موقع"])
    c_num_emp = find_cust_col(["number of employees"]) or find_cust_col(["عدد"])
    c_work_nature = find_cust_col(["nature"]) or find_cust_col(["طبيعة"])
    c_salary = find_cust_col(["salary"]) or find_cust_col(["راتب"])
    c_transfer_days = find_cust_col(["transfer days"]) or find_cust_col(["نقل الكفالة"]) or find_cust_col(["نقل"])
    c_working_hours = find_cust_col(["working hours"]) or find_cust_col(["ساعات"])
    c_weekly_holiday = find_cust_col(["holiday"]) or find_cust_col(["day off"]) or find_cust_col(["أسبوعي"]) or find_cust_col(["اجازة"]) or find_cust_col(["إجازة"])
    # Try multiple variations for notes column
    c_notes = None
    for col in customers_df.columns:
        col_lower = str(col).lower()
        if "notes" in col_lower or "ملاحظات" in col_lower:
            c_notes = col
            break
    
    # --- Worker Column Names ---
    w_name_col = next((c for c in workers_df.columns if "full name" in c.lower()), None)
    w_nationality_col = next((c for c in workers_df.columns if c.strip().lower() == "nationality"), None)
    w_gender_col = next((c for c in workers_df.columns if c.strip().lower() == "gender"), None)
    w_job_col = next((c for c in workers_df.columns if "job" in c.lower() and "looking" in c.lower()), None)
    w_other_job_col = next((c for c in workers_df.columns if "other jobs" in c.lower()), None)
    w_city_col = next((c for c in workers_df.columns if "city" in c.lower() and "saudi" in c.lower()), None)
    w_phone_col = next((c for c in workers_df.columns if "phone" in c.lower()), None)
    w_age_col = next((c for c in workers_df.columns if "age" in c.lower()), None)
    w_timestamp_col = next((c for c in workers_df.columns if any(kw in str(c).lower() for kw in ["timestamp", "طابع", "تاريخ التسجيل"])), None)
    w_contract_end_col = next((c for c in workers_df.columns if any(kw in str(c).lower() for kw in ["contract end", "انتهاء العقد"])), None)

    import re
    
    def normalize(text):
        if not text: return ""
        s = str(text).strip().lower()
        s = re.sub(r'[^\w\s\-]', ' ', s, flags=re.UNICODE)
        return ' '.join(s.split()).strip()
    
    def match_gender(customer_category, worker_gender):
        cat = normalize(customer_category)
        gen = normalize(worker_gender)
        if not cat or not gen: return True
        is_male_request = ("رجال" in cat) or (re.search(r'\bmale\b', cat) and "female" not in cat)
        is_female_request = ("نساء" in cat) or ("female" in cat)
        if is_male_request:
            return re.search(r'\bmale\b', gen) is not None and "female" not in gen
        elif is_female_request:
            return "female" in gen
        return True
    
    def match_nationality(customer_nat, worker_nat):
        c_raw = str(customer_nat).strip()
        w_raw = str(worker_nat).strip()
        if not c_raw or not w_raw: return True

        # Helper to clean and split a string by common separators and remove emojis
        def get_clean_parts(text):
            # Remove emojis (common flags, etc.)
            clean = re.sub(r'[^\w\s\-–|/]', ' ', text)
            # Split by separators
            parts = [p.strip() for p in re.split(r'[\-–|/]', clean) if p.strip()]
            return parts

        # 1. Extract Master Search Terms from Customer Request
        c_parts = get_clean_parts(c_raw)
        master_search_terms = set()
        tm = st.session_state.get('tm')

        for cp in c_parts:
            # Add normalized part
            master_search_terms.add(normalize(cp))
            # Add translations if available
            if tm:
                bundles = tm.analyze_query(cp)
                for b in bundles:
                    for s in b:
                        master_search_terms.add(normalize(s))

        # 2. Extract Worker Nationality Parts
        w_parts = [normalize(wp) for wp in get_clean_parts(w_raw)]
        
        # 3. Precise Matching
        for term in master_search_terms:
            if not term: continue
            for wp in w_parts:
                if not wp: continue
                # Strict or high-confidence match
                if term == wp or (len(term) > 3 and (term in wp or wp in term)):
                    return True
        return False
    
    def match_job(customer_job, worker_job):
        c_job = str(customer_job).strip()
        w_job_raw = str(worker_job).strip()
        if not c_job or not w_job_raw: return True
        
        c_norm = normalize(c_job)
        w_norm = normalize(w_job_raw)
        if not c_norm or not w_norm: return True
        
        # 1. Direct full phrase match (normalized)
        if c_norm in w_norm or w_norm in c_norm:
            return True
        
        # 2. Bilingual full phrase match (uses Arabic↔English translation)
        if _fuzzy_match(w_job_raw, c_job):
            return True
        
        # 3. Word-level bilingual matching (skip generic title words)
        generic_words = {"coordinator", "supervisor", "worker", "employee", "manager",
                         "منسق", "عامل", "موظف", "بائع", "صانع", "مقدم", "مشرف",
                         "sales", "driver", "and", "the", "a", "an", "or", "in", "of"}
        
        c_words = re.split(r'[\s,،/\-–]+', c_job)
        for cw in c_words:
            cw = cw.strip()
            if not cw or len(cw) < 3 or cw.lower() in generic_words:
                continue
            # Bilingual match for this meaningful keyword
            if _fuzzy_match(w_job_raw, cw):
                return True
        
        # 4. Domain synonym groups (cross-language matching for common professions)
        synonym_groups = [
            {"flower", "flowers", "florist", "floral", "زهور", "ورد", "floriculture"},
            {"coffee", "barista", "باريستا", "قهوة", "مقهى", "كوفي", "cafe"},
            {"cook", "cooking", "chef", "طباخ", "طبخ", "شيف", "cuisine"},
            {"clean", "cleaner", "cleaning", "نظافة", "تنظيف", "نظافه"},
            {"hair", "hairdresser", "stylist", "حلاق", "كوافير", "مصفف", "شعر", "coiffeur"},
            {"nail", "manicure", "pedicure", "بدكير", "منكير", "اظافر"},
            {"massage", "مساج", "spa"},
            {"pastry", "dessert", "sweets", "حلا", "حلويات", "معجنات"},
            {"nurse", "nursing", "ممرض", "ممرضة", "تمريض"},
            {"driver", "driving", "سائق", "قيادة"},
            {"butcher", "جزار", "لحام", "لحوم", "meat", "مجزر"},
            {"waiter", "waitress", "نادل", "نادلة", "garson"},
            {"secretary", "سكرتيرة", "سكرتير", "admin", "اداري", "ادارية"},
            {"guard", "security", "حارس", "أمن", "امن", "حراسة"},
            {"carpenter", "نجار", "نجارة", "woodwork"},
            {"plumber", "سباك", "سباكة", "plumbing"},
            {"electrician", "كهربائي", "كهرباء", "electrical"},
            {"painter", "دهان", "طلاء", "painting"},
            {"tailor", "خياط", "خياطة", "sewing"},
            {"mechanic", "ميكانيكي", "صيانة", "maintenance"},
            {"welder", "لحام", "welding"},
            {"farmer", "مزارع", "فلاح", "farm", "زراعة", "agriculture"},
            {"baker", "خباز", "مخبز", "bakery"},
            {"cashier", "كاشير", "محاسب", "صراف"},
            {"salesman", "مندوب", "مبيعات", "sales representative"},
            {"teacher", "مدرس", "معلم", "تعليم", "teaching"},
            {"accountant", "محاسب", "حسابات", "accounting"},
            {"warehouse", "مستودع", "مخزن", "storekeeper"},
            {"delivery", "توصيل", "مندوب توصيل"},
            {"housemaid", "خادمة", "شغالة", "عاملة منزلية", "domestic"},
        ]
        
        c_lower = c_job.lower()
        w_lower = w_job_raw.lower()
        
        for group in synonym_groups:
            c_has = any(syn in c_lower for syn in group)
            w_has = any(syn in w_lower for syn in group)
            if c_has and w_has:
                return True

        return False
    
    def find_matching_workers(customer_row):
        """Find workers. Returns (all_matches, all_scores, city_count, region_count)."""
        city_matches, city_scores = [], []
        region_matches, region_scores = [], []
        other_matches, other_scores = [], []
        
        for _, worker in workers_df.iterrows():
            score = 0
            total_criteria = 0
            geo_tier = 99 # 0=City, 1=Region, 2+=Proximity Regions, 99=Other
            
            if c_category and w_gender_col:
                cv = str(customer_row.get(c_category, ""))
                wv = str(worker.get(w_gender_col, ""))
                if cv.strip():
                    if not match_gender(cv, wv):
                        continue # Hard Filter: Skip if gender mismatch
                    total_criteria += 1
                    score += 1
            
            if c_nationality and w_nationality_col:
                cv = str(customer_row.get(c_nationality, ""))
                wv = str(worker.get(w_nationality_col, ""))
                if cv.strip():
                    if not match_nationality(cv, wv):
                        continue # Hard Filter: Skip if nationality mismatch
                    total_criteria += 1
                    score += 1
            
            if c_work_nature and (w_job_col or w_other_job_col):
                cv = str(customer_row.get(c_work_nature, ""))
                
                job_val = str(worker.get(w_job_col, "")) if w_job_col else ""
                other_val = str(worker.get(w_other_job_col, "")) if w_other_job_col else ""
                
                if job_val and other_val:
                    wv = f"{job_val} / {other_val}"
                elif job_val:
                    wv = job_val
                elif other_val:
                    wv = other_val
                else:
                    wv = ""

                if cv.strip():
                    if not wv or not match_job(cv, wv):
                        continue # Hard Filter: Skip if job mismatch completely
                    total_criteria += 1
                    score += 1
            
            if c_location and w_city_col:
                cv = str(customer_row.get(c_location, ""))
                wv = str(worker.get(w_city_col, ""))
                if cv.strip():
                    total_criteria += 1
                    
                    # Hierarchical Geographic Matching
                    if _fuzzy_match(wv, cv):
                        geo_tier = 0
                    else:
                        target_reg = _find_city_region(cv)
                        worker_reg = _find_city_region(wv)
                        if target_reg and worker_reg and target_reg == worker_reg:
                            geo_tier = 1
                        elif target_reg and target_reg in REGION_PROXIMITY:
                            ordered = REGION_PROXIMITY[target_reg]
                            if worker_reg in ordered:
                                geo_tier = 2 + ordered.index(worker_reg)
                    
                    if geo_tier < 99:
                        score += 1
            
            if total_criteria > 0 and score >= 1:
                pct = int((score / total_criteria) * 100)
                if geo_tier == 0:
                    city_matches.append(worker)
                    city_scores.append(pct)
                elif geo_tier == 1:
                    region_matches.append(worker)
                    region_scores.append(pct)
                else:
                    # Store geo_tier temporarily for sorting
                    worker_copy = worker.copy()
                    worker_copy['__geo_tier'] = geo_tier
                    other_matches.append(worker_copy)
                    other_scores.append(pct)
        
        # Sort each group by: 1. Score (desc), 2. Geo Tier (for others), 3. Timestamp (desc)
        def get_sort_key(score, worker):
            ts_val = pd.NaT
            if w_timestamp_col:
                raw_ts = str(worker.get(w_timestamp_col, ""))
                clean_ts = raw_ts.replace('م', 'PM').replace('ص', 'AM')
                ts_val = pd.to_datetime(clean_ts, errors='coerce')
            
            gt = worker.get('__geo_tier', 0)
            return (-score, gt, -ts_val.timestamp() if pd.notnull(ts_val) else 0)

        sorted_results = []
        for matches, scores in [(city_matches, city_scores), (region_matches, region_scores), (other_matches, other_scores)]:
            if matches:
                 items = sorted(zip(scores, matches), key=lambda x: get_sort_key(x[0], x[1]))
                 sorted_results.append(([it[1] for it in items], [it[0] for it in items]))
            else:
                 sorted_results.append(([], []))
        
        f_city, f_city_scores = sorted_results[0]
        f_region, f_region_scores = sorted_results[1]
        f_other, f_other_scores = sorted_results[2]
        
        return f_city + f_region + f_other, f_city_scores + f_region_scores + f_other_scores, len(f_city), len(f_region)


    # --- Initialize session state ---
    if 'op_hidden_clients' not in st.session_state:
        st.session_state.op_hidden_clients = set()
    if 'op_hidden_workers' not in st.session_state:
        st.session_state.op_hidden_workers = set()

    # --- Global Unhide ---
    if st.session_state.op_hidden_workers:
        if st.sidebar.button("🔓 " + ("أظهر جميع العمال المخفيين" if lang == 'ar' else "Show all hidden workers")):
            st.session_state.op_hidden_workers.clear()
            st.rerun()

    # --- Helper: build worker table ---
    def build_worker_table(worker_list, score_list):
        rows = []
        filtered_indices = []
        for i, (worker, score) in enumerate(zip(worker_list, score_list)):
            # Unique ID for hiding (using name and phone)
            w_name = str(worker.get(w_name_col, "")) if w_name_col else ""
            w_phone = str(worker.get(w_phone_col, "")) if w_phone_col else ""
            worker_uid = hashlib.md5(f"{w_name}{w_phone}".encode()).hexdigest()
            
            if worker_uid in st.session_state.op_hidden_workers:
                continue
                
            row = {}
            if w_timestamp_col:
                raw_ts = str(worker.get(w_timestamp_col, ""))
                d_part, t_part = "", ""
                pts = raw_ts.split()
                for p in pts:
                    if '/' in p or '-' in p: d_part = p
                    elif ':' in p: t_part = p
                if 'م' in raw_ts: t_part += " م"
                elif 'ص' in raw_ts: t_part += " ص"
                if not d_part and not t_part: d_part = raw_ts
                
                date_key = 'تاريخ التسجيل' if lang == 'ar' else 'Reg. Date'
                time_key = 'وقت التسجيل' if lang == 'ar' else 'Reg. Time'
                row[date_key] = d_part
                row[time_key] = t_part
            
            # --- Replacement: Match Score -> Contract Status ---
            if w_contract_end_col:
                s = ContractManager.calculate_status(worker.get(w_contract_end_col))
                gs = s['status']
                ds = s.get('days', 0)
                if ds is None: ds = 9999
                
                status_text = ""
                if lang == 'ar':
                    if gs == 'expired':
                        status_text = f"❌ منتهي (منذ {abs(ds)} يوم)"
                    elif gs in ['urgent', 'warning']:
                        status_text = f"⚠️ عاجل (متبقى {ds} يوم)"
                    else:
                        status_text = f"✅ ساري (متبقى {ds} يوم)"
                else:
                    status_text = f"{s['label_en']} ({abs(ds)} Days)"
                
                status_key = 'حالة العقد' if lang == 'ar' else 'Contract Status'
                row[status_key] = status_text
            
            # --- Dynamic Fields (All others from the worker database) ---
            priority_cols = [w_timestamp_col, w_contract_end_col]
            for col in worker.index:
                # Skip internal columns and priority columns already handled
                if str(col).startswith('__') or col in priority_cols:
                    continue
                
                translated_header = t_col(col, lang)
                row[translated_header] = str(worker.get(col, ""))
            
            # Internal key for hiding
            row["__uid"] = worker_uid
            rows.append(row)
            filtered_indices.append(i)
            
        return pd.DataFrame(rows), filtered_indices


    def info_cell(icon, label_text, value, color="#F4F4F4", min_width="160px", force_ar=False):
        if not value or str(value).strip().lower() in ["nan", "none", ""]:
            return ""
        
        val_raw = str(value).strip()

        # Arabic UI: ensure the card label itself is Arabic.
        if lang == 'ar':
            try:
                try:
                    from src.core.arabic_l10n import to_arabic_label as _to_ar_label
                except ImportError:
                    from core.arabic_l10n import to_arabic_label as _to_ar_label
                label_text = _to_ar_label(label_text) or label_text
            except Exception:
                pass
        
        # Detect if this is a phone/number/date/time field for LTR direction and skipping translation
        is_phone_field = any(kw in label_text.lower() for kw in ["phone", "mobile", "جوال", "هاتف", "موبايل"])
        is_numeric_or_date = any(kw in label_text.lower() for kw in ["تاريخ", "date", "وقت", "time", "عدد", "employees", "يوم", "days", "كفالة"])
        
        if is_phone_field:
            disp_val = val_raw
        elif lang == 'ar':
            # Local Arabic display normalization + fallback translation for free text.
            disp_val = auto_translate(val_raw, target_lang='ar', force_stay_ar=force_ar, label=label_text)
        elif is_numeric_or_date:
            disp_val = val_raw
        else:
            # Bidirectional translation based on current UI language
            disp_val = auto_translate(val_raw, target_lang=lang, force_stay_ar=force_ar, label=label_text)
            
        # Emergency safeguard against error strings leaking into UI
        if any(err in str(disp_val).lower() for err in ["error 500", "server error", "that's an error", "that’s an error", "translation error"]):
            disp_val = val_raw
        
        # Explicitly set text alignment and direction for stability across browsers
        cell_direction = 'ltr' if is_phone_field else 'rtl'
        cell_align = 'left' if is_phone_field else 'right'
        
        # Flag Injection: Look for nationality fields
        if any(kw in label_text.lower() for kw in ["nationality", "جنسية"]):
            import re
            
            # Comprehensive name-to-emoji mapping (both Arabic and English) to optimize load time
            all_names = {
                # Arabic names
                "بنجلاديشي": "🇧🇩", "بنغالي": "🇧🇩", "بنجالي": "🇧🇩", "بنغلاديشي": "🇧🇩",
                "نيبالي": "🇳🇵", "نيبال": "🇳🇵",
                "فلبيني": "🇵🇭", "فلبينية": "🇵🇭", "الفلبين": "🇵🇭",
                "هندي": "🇮🇳", "هندية": "🇮🇳", "الهند": "🇮🇳",
                "مصري": "🇪🇬", "مصرية": "🇪🇬", "مصر": "🇪🇬",
                "باكستاني": "🇵🇰", "باكستانية": "🇵🇰", "باكستان": "🇵🇰",
                "سوداني": "🇸🇩", "سودانية": "🇸🇩", "السودان": "🇸🇩",
                "كيني": "🇰🇪", "كينية": "🇰🇪", "كينيا": "🇰🇪",
                "أوغندي": "🇺🇬", "أوغندية": "🇺🇬", "أوغندا": "🇺🇬",
                "إثيوبي": "🇪🇹", "إثيوبية": "🇪🇹", "إثيوبيا": "🇪🇹",
                "يمني": "🇾🇪", "يمنية": "🇾🇪", "اليمن": "🇾🇪",
                "إندونيسي": "🇮🇩", "اندونيسي": "🇮🇩", "إندونيسية": "🇮🇩", "اندونيسية": "🇮🇩", "إندونيسيا": "🇮🇩",
                "سريلانكي": "🇱🇰", "سريلانكية": "🇱🇰",
                # English names
                "bangladeshi": "🇧🇩", "bengali": "🇧🇩", 
                "nepali": "🇳🇵", "nepalese": "🇳🇵",
                "filipino": "🇵🇭", "filipina": "🇵🇭", "philippines": "🇵🇭",
                "indian": "🇮🇳",
                "egyptian": "🇪🇬",
                "pakistani": "🇵🇰",
                "sudanese": "🇸🇩",
                "kenyan": "🇰🇪",
                "ugandan": "🇺🇬",
                "ethiopian": "🇪🇹",
                "yemeni": "🇾🇪",
                "indonesian": "🇮🇩",
                "sri lankan": "🇱🇰",
            }
            
            # Split by comma only (each nationality = "عربي - English")
            segments = re.split(r'\s*,\s*', disp_val)
            new_segments = []
            
            for seg in segments:
                seg_stripped = seg.strip()
                if not seg_stripped:
                    continue
                
                # Find the FIRST matching nationality in this segment
                matched_code = None
                for n, c in all_names.items():
                    if n.lower() in seg_stripped.lower():
                        matched_code = c
                        break
                
                if matched_code:
                    new_segments.append(f"{seg_stripped} {matched_code}")
                else:
                    new_segments.append(seg_stripped)
            
            disp_val = " , ".join(new_segments)

        return f"""<div style="background: rgba(255,255,255,0.04); padding: 12px; border-radius: 12px; border: 1px solid rgba(255,255,255,0.08); margin: 4px; flex: 1 1 {min_width}; min-width: 120px; max-width: 100%; min-height: 85px; display: flex; flex-direction: column; justify-content: center; direction: {cell_direction}; text-align: {cell_align}; box-shadow: inset 0 0 10px rgba(0,0,0,0.2); overflow: hidden;">
<span style="color: #999; font-size: 0.8rem; margin-bottom: 2px;">{label_text}</span>
<span style="color: {color}; font-size: 1.05rem; font-weight: 600; line-height: 1.3; word-break: break-word;">{icon} {disp_val}</span>
</div>"""


    # --- Timestamp column lookup ---
    c_timestamp = find_cust_col(["timestamp"]) or find_cust_col(["الطابع"]) or find_cust_col(["تاريخ"])
    if not c_timestamp and len(customers_df.columns) > 0:
        # Avoid using __sheet_row as the timestamp
        if customers_df.columns[0] == "__sheet_row" and len(customers_df.columns) > 1:
            c_timestamp = customers_df.columns[1]
        else:
            c_timestamp = customers_df.columns[0]

    # --- Container for all requests ---
    total_active_clients = len([idx for idx in customers_df.index if f"client_{idx}" not in st.session_state.op_hidden_clients])
    st.markdown(f"### 📋 {t('customer_requests', lang)} <span style='font-size: 0.9rem; color: #888; font-weight: normal;'>({total_active_clients} {'طلب' if lang == 'ar' else 'requests'})</span>", unsafe_allow_html=True)
    
    # NEW SEARCH INPUT
    search_lbl = "🔍 بحث عن بطاقة طلب (الجوال، المسؤول، الموقع، الجنسية، المهنة، الملاحظات)" if lang == 'ar' else "🔍 Search Request (Mobile, Manager, Location, Nationality, Job, Notes)"
    
    # --- Search & Export Row ---
    can_export_orders = user_has_permission("order_export")
    can_search_orders = user_has_permission("order_search")
    if can_search_orders and can_export_orders:
        c_search_1, c_search_2 = st.columns([4, 1])
        with c_search_1:
            cust_search_q = st.text_input(search_lbl, key="order_processing_cust_search", label_visibility="collapsed", placeholder=search_lbl).strip()
    elif can_search_orders:
        c_search_2 = None
        cust_search_q = st.text_input(search_lbl, key="order_processing_cust_search", label_visibility="collapsed", placeholder=search_lbl).strip()
    elif can_export_orders:
        cust_search_q = ""
        c_search_2 = st.container()
    else:
        c_search_2 = None
        cust_search_q = ""
    
    # --- Search Helper Functions (Defined before usage) ---
    def _normalize_phone_op(text):
        arabic_to_western = str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789')
        s = str(text).translate(arabic_to_western)
        digits = re.sub(r'\D', '', s)
        if not digits: return ""
        if digits.startswith('00'): digits = digits[2:]
        if digits.startswith('966'): digits = digits[3:]
        while digits.startswith('0'): digits = digits[1:]
        return digits

    def _is_phone_query_op(q):
        arabic_to_western = str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789')
        clean = re.sub(r'[\s\+\-\(\)]', '', str(q)).translate(arabic_to_western)
        return clean.isdigit() and len(clean) >= 5

    # Pre-analyze search query for smart bilingual matching
    tm_op = st.session_state.get('tm')
    query_bundles = []
    is_phone_search = False
    if cust_search_q:
        is_phone_search = _is_phone_query_op(cust_search_q)
        if not is_phone_search:
            query_bundles = tm_op.analyze_query(cust_search_q) if tm_op else [[cust_search_q.lower()]]

    # ---------------- 🚀 PRE-FILTERING FOR PAGINATION ----------------
    filtered_indices = []
    
    for idx, customer_row in customers_df.iterrows():
        client_key = f"client_{idx}"
        if client_key in st.session_state.op_hidden_clients:
            continue
            
        company_val = str(customer_row.get(c_company, "")) if c_company else ""
        responsible_val = str(customer_row.get(c_responsible, "")) if c_responsible else ""
        mobile_val = str(customer_row.get(c_mobile, "")) if c_mobile else ""
        location_val = str(customer_row.get(c_location, "")) if c_location else ""
        nationality_val = str(customer_row.get(c_nationality, "")) if c_nationality else ""
        category_val = str(customer_row.get(c_category, "")) if c_category else ""
        nature_val = str(customer_row.get(c_work_nature, "")) if c_work_nature else ""
        notes_val = str(customer_row.get(c_notes, "")) if c_notes else ""

        if cust_search_q:
            if is_phone_search:
                # Smart phone search
                q_phone = _normalize_phone_op(cust_search_q)
                m_phone = _normalize_phone_op(mobile_val)
                if not (q_phone and q_phone in m_phone):
                    continue
            else:
                # Advanced Bilingual Text Search
                search_text = " ".join([responsible_val, location_val, company_val, nationality_val, category_val, nature_val, notes_val]).lower()
                
                if query_bundles:
                    match_all_words = True
                    for bundle in query_bundles:
                        found_synonym = False
                        for syn in bundle:
                            if syn.lower() in search_text:
                                found_synonym = True
                                break
                        if not found_synonym:
                            match_all_words = False
                            break
                    if not match_all_words:
                        continue
                else:
                    if cust_search_q.lower() not in search_text:
                        continue
                    
        filtered_indices.append(idx)

    # --- Export Button for Customers (Admin Only) ---
    if can_export_orders and c_search_2 is not None:
        with c_search_2:
            if filtered_indices:
                from src.utils.phone_utils import format_phone_number, render_pasha_export_button
                export_cust_list = []
                for f_idx in filtered_indices:
                    crow = customers_df.loc[f_idx]
                    r_name = str(crow.get(c_responsible, "")).strip()
                    r_comp = str(crow.get(c_company, "")).strip()
                    full_name = f"{r_name} ({r_comp})" if r_comp else r_name
                    raw_phone = str(crow.get(c_mobile, "")).strip()
                    clean_phone = format_phone_number(raw_phone)
                    
                    if clean_phone:
                        export_cust_list.append({
                            "Name": full_name,
                            "Phone": clean_phone
                        })
                
                if export_cust_list:
                    cust_export_df = pd.DataFrame(export_cust_list)
                    btn_label = "📤 " + ("تصدير العملاء" if lang == 'ar' else "Export Clients")
                    render_pasha_export_button(cust_export_df, btn_label, f"Clients_WhatsApp_{datetime.now().strftime('%M%S')}.xlsx", "عملاء_المعالجة", key="btn_exp_cust_op")
        
    # ---------------- 🚀 PAGINATION LOGIC ----------------
    PAGE_SIZE = 15
    total_items = len(filtered_indices)
    total_pages = max(1, (total_items + PAGE_SIZE - 1) // PAGE_SIZE)
    
    # --- Search Results Count Display ---
    if cust_search_q:
        if total_items > 0:
            count_msg = f"🔍 **عدد نتائج البحث: {total_items}** من أصل {total_active_clients} طلب" if lang == 'ar' else f"🔍 **Search results: {total_items}** out of {total_active_clients} requests"
            st.info(count_msg)
        else:
            no_res_msg = f"⚠️ **عدد نتائج البحث: 0** — لا توجد أي طلبات مطابقة للبحث عن: \"{cust_search_q}\"" if lang == 'ar' else f"⚠️ **Search results: 0** — No requests found matching: \"{cust_search_q}\""
            st.warning(no_res_msg)
            return

    if total_items == 0:
        st.warning(t("no_data", lang))
        return
    
    if "op_page_number" not in st.session_state:
        st.session_state.op_page_number = 1
        
    # Jump to latest (page 1 = newest requests) when triggered by nav button
    if st.session_state.get("op_jump_to_latest", False):
        st.session_state.op_page_number = 1
        st.session_state.op_jump_to_latest = False
        
    # Reset page to 1 if search query changes
    if "op_last_search" not in st.session_state or st.session_state.op_last_search != cust_search_q:
        st.session_state.op_page_number = 1
        st.session_state.op_last_search = cust_search_q
        
    if st.session_state.op_page_number > total_pages:
        st.session_state.op_page_number = total_pages
    elif st.session_state.op_page_number < 1:
        st.session_state.op_page_number = 1
        
    start_idx = (st.session_state.op_page_number - 1) * PAGE_SIZE
    end_idx = start_idx + PAGE_SIZE
    current_page_indices = filtered_indices[start_idx:end_idx]
    
    # Top Pagination Controls
    if total_pages > 1:
        st.markdown("<div style='margin-top: 15px;'></div>", unsafe_allow_html=True)
        _, pc1, pc2, pc3, _ = st.columns([1, 1, 2, 1, 1])
        with pc1:
            if st.button("السابق ⬅️" if lang == 'ar' else "⬅️ Previous", disabled=(st.session_state.op_page_number == 1), key="prev_top", width='stretch'):
                st.session_state.op_page_number -= 1
                try:
                    _activity_track(
                        "order_pagination",
                        summary_ar=f"الانتقال إلى صفحة الطلبات {st.session_state.op_page_number} من {total_pages}",
                        summary_en=f"Moved to requests page {st.session_state.op_page_number} of {total_pages}",
                        target=f"{st.session_state.op_page_number}/{total_pages}",
                        details={"page": st.session_state.op_page_number, "total_pages": total_pages},
                    )
                except Exception:
                    pass
                st.rerun()
        with pc2:
            page_text = f"صفحة {st.session_state.op_page_number} من {total_pages}" if lang == 'ar' else f"Page {st.session_state.op_page_number} of {total_pages}"
            if cust_search_q:
                page_text += f" (نتائج البحث: {total_items})" if lang == 'ar' else f" ({total_items} results)"
            st.markdown(f"<div style='text-align:center; padding-top:10px; color:#ddd;'>{page_text}</div>", unsafe_allow_html=True)
        with pc3:
            if st.button("➡️ التالي" if lang == 'ar' else "Next ➡️", disabled=(st.session_state.op_page_number == total_pages), key="next_top", width='stretch'):
                st.session_state.op_page_number += 1
                try:
                    _activity_track(
                        "order_pagination",
                        summary_ar=f"الانتقال إلى صفحة الطلبات {st.session_state.op_page_number} من {total_pages}",
                        summary_en=f"Moved to requests page {st.session_state.op_page_number} of {total_pages}",
                        target=f"{st.session_state.op_page_number}/{total_pages}",
                        details={"page": st.session_state.op_page_number, "total_pages": total_pages},
                    )
                except Exception:
                    pass
                st.rerun()
                
    st.markdown("<hr style='border-color: rgba(255,255,255,0.1); margin: 20px 0;'>", unsafe_allow_html=True)

    # Loop over current page customers
    for idx in current_page_indices:
        customer_row = customers_df.loc[idx]
        company_val = str(customer_row.get(c_company, "")) if c_company else ""
        responsible_val = str(customer_row.get(c_responsible, "")) if c_responsible else ""
        mobile_val = str(customer_row.get(c_mobile, "")) if c_mobile else ""
        location_val = str(customer_row.get(c_location, "")) if c_location else ""
        
        client_key = f"client_{idx}"
        
        # Display name
        display_name = f"{company_val} - {responsible_val}".strip(" -")
        if not display_name: display_name = f"طلب #{idx+1}" if lang == 'ar' else f"Request #{idx+1}"
        
        # --- Single Customer Section ---
        with st.container():
            # Header with White Neon Glow Frame integrated
            user_role = st.session_state.user.get("role")
            display_title = f"🏢 {company_val}" if user_role != "viewer" else '<span class="mobile-neon-text">🏢 ' + ("طلبات العملاء" if lang == "ar" else "Customer Requests") + '</span>'
            
            # Start Neon Frame and Header (Static CSS to avoid mobile lag)
            st.markdown(f"""
<div style="border: 1.5px solid rgba(255, 255, 255, 0.35); border-radius: 20px; padding: 18px; margin: 18px 0; background: rgba(10, 14, 26, 0.7); box-shadow: 0 0 15px rgba(255, 255, 255, 0.15); direction: rtl;">
    <div style="background: linear-gradient(90deg, rgba(255,255,255,0.08), transparent); 
                padding: 14px 25px; border-radius: 12px; border-right: 6px solid #FFFFFF; margin: 0 0 18px 0;
                box-shadow: 5px 0 15px rgba(255,255,255,0.3);">
        <h3 style="color: #FFFFFF; margin: 0; font-family: 'Tajawal', sans-serif; text-shadow: 0 0 8px rgba(255,255,255,0.5);">
            {display_title} <span style="font-size: 0.8rem; color: #888;">#{idx+1}</span>
        </h3>
    </div>
""", unsafe_allow_html=True)
            
            # Info Grid (Flexbox) - Removing all indentation from strings to avoid markdown code-block triggers
            info_html = '<div style="display: flex; flex-wrap: wrap; gap: 0; width: 100%;">'
            
            # --- Standard Fields ---
            if c_timestamp:
                raw_ts = str(customer_row.get(c_timestamp, ""))
                date_part = ""
                time_part = ""
                parts = raw_ts.split()
                for p in parts:
                    if '/' in p or '-' in p: date_part = p
                    elif ':' in p: time_part = p
                if 'م' in raw_ts: time_part += " م"
                elif 'ص' in raw_ts: time_part += " ص"
                if not date_part and not time_part: date_part = raw_ts

                if date_part:
                    info_html += info_cell("📅", "تاريخ الطلب" if lang == 'ar' else "Order Date", date_part)
                if time_part:
                    info_html += info_cell("⏰", "وقت الطلب" if lang == 'ar' else "Order Time", time_part)
            
            info_html += info_cell("📍", t('work_location', lang), str(customer_row.get(c_location, "")), force_ar=False)
            info_html += info_cell("💼", t('work_nature', lang), str(customer_row.get(c_work_nature, "")))
            info_html += info_cell("👤", t('responsible_name', lang), responsible_val)
            info_html += info_cell("👥", t('required_category', lang), str(customer_row.get(c_category, "")))
            info_html += info_cell("🔢", t('num_employees', lang), str(customer_row.get(c_num_emp, "")), "#D4AF37")
            
            if user_role != "viewer":
                info_html += info_cell("📱", t('mobile_number', lang), str(customer_row.get(c_mobile, "")))
            else:
                info_html += info_cell("🔒", t('mobile_number', lang), "********")
                
            info_html += info_cell("💰", t('expected_salary', lang), str(customer_row.get(c_salary, "")), "#00FF41")
            info_html += info_cell("⏳", t('working_hours', lang), str(customer_row.get(c_working_hours, "")))
            info_html += info_cell("🗓️", t('weekly_holiday', lang), str(customer_row.get(c_weekly_holiday, "")))
            info_html += info_cell("🔄", t('transfer_days_after', lang), str(customer_row.get(c_transfer_days, "")))
            
            # --- Additional Info ---
            info_html += info_cell("🌍", t('required_nationality', lang), str(customer_row.get(c_nationality, "")))
            
            # Special Notes field with larger min-width
            info_html += info_cell("📝", t('additional_notes', lang), str(customer_row.get(c_notes, "")), min_width="350px")
            
            info_html += "</div>"
            
            # Use two main columns for info and actions
            main_col, action_col = st.columns([9, 1])
            with main_col:
                st.markdown(info_html, unsafe_allow_html=True)
            
            with action_col:
                if user_role != "viewer":
                    st.markdown('<div style="margin-top: 5px;"></div>', unsafe_allow_html=True)
                    # Activate Toggle (Visual only for now or session state)
                    is_active = st.toggle("✅ تفعيل" if lang == 'ar' else "✅ Activate", key=f"active_{idx}", value=True)
                    
                    st.markdown('<div style="margin-top: 20px;"></div>', unsafe_allow_html=True)
                    
                    # Delete with confirmation
                    if user_has_permission("can_delete"):
                        with st.popover("🗑️ حذف" if lang == 'ar' else "🗑️ Delete"):
                            st.warning("⚠️ هل أنت متأكد من حذف هذا الطلب نهائياً؟" if lang == 'ar' else "⚠️ Delete this request permanently?")
                            if st.button("نعم، حذف" if lang == 'ar' else "Yes, Delete", key=f"del_cust_{idx}", type="primary", width='stretch'):
                                # Get sheet row from hidden __sheet_row column
                                row_num = customer_row.get('__sheet_row')
                                if row_num:
                                    url = "https://docs.google.com/spreadsheets/d/1ZlLGXqbFSnKrr2J-PRnxRhxykwrNOgOE6Mb34Zei_FU/edit"
                                    success = st.session_state.db.delete_row(row_num, url=url)
                                    if success:
                                        try:
                                            _activity_track(
                                                "order_delete_customer",
                                                summary_ar=f"حذف طلب العميل: {display_name}" + (f" — جوال: {mobile_val}" if mobile_val else ""),
                                                summary_en=f"Deleted customer request: {display_name}" + (f" — phone: {mobile_val}" if mobile_val else ""),
                                                target=f"{display_name} — {mobile_val}" if mobile_val else display_name,
                                                details={"name": display_name, "company": company_val, "responsible": responsible_val, "phone": mobile_val, "request_index": str(idx)},
                                            )
                                        except Exception:
                                            pass
                                        flash_toast(
                                            "تم حذف طلب العميل بنجاح" if lang == 'ar' else "Customer request deleted successfully",
                                            "success",
                                        )
                                        st.rerun()
                                    else:
                                        st.error("فشل الحذف" if lang == 'ar' else "Delete failed")
                                else:
                                    st.error("تعذر تحديد رقم الصف" if lang == 'ar' else "Could not determine row number")
                else:
                    st.markdown('<div style="height: 10px;"></div>', unsafe_allow_html=True)
                    st.caption("🔒 وضع المشاهد" if lang == 'ar' else "🔒 Viewer Mode")

            # Close the White Neon Glow Frame integrated
            st.markdown("</div>", unsafe_allow_html=True)

            # --- Follow-up Notes Section ---
            if user_role != "viewer":
                st.markdown("---")
                st.markdown(f"#### 📝 {'ملاحظات المتابعة' if lang == 'ar' else 'Follow-up Notes'}")
                
                # Get current follow-up notes from session state (language-specific)
                follow_up_key = f"follow_up_{idx}_{lang}"
                
                # If not in session state, try to extract from Google Sheets data
                if follow_up_key not in st.session_state:
                    raw_notes = str(customer_row.get(c_notes, ""))
                    # Extract language-specific notes from combined format
                    if "AR:" in raw_notes and "EN:" in raw_notes:
                        # Parse combined format: "AR: ... | EN: ..."
                        try:
                            parts = raw_notes.split(" | ")
                            ar_part = [p for p in parts if p.startswith("AR:")]
                            en_part = [p for p in parts if p.startswith("EN:")]
                            
                            if ar_part:
                                ar_notes = ar_part[0].replace("AR:", "").strip()
                                st.session_state[f"follow_up_{idx}_ar"] = ar_notes
                            if en_part:
                                en_notes = en_part[0].replace("EN:", "").strip()
                                st.session_state[f"follow_up_{idx}_en"] = en_notes
                        except:
                            pass
                    elif raw_notes:
                        # Legacy format - save to both languages
                        st.session_state[f"follow_up_{idx}_ar"] = raw_notes
                        st.session_state[f"follow_up_{idx}_en"] = raw_notes
                
                current_notes = st.session_state.get(follow_up_key, "")
                
                # Text area for notes
                new_notes = st.text_area(
                    "اكتب ملاحظاتك هنا..." if lang == 'ar' else "Write your notes here...",
                    value=current_notes,
                    height=100,
                    key=f"notes_input_{idx}_{lang}",
                    placeholder="مثال: تواصلت مع العميل يوم 14/07/2026، مهتم بالعمال، طلب إرسال السير الذاتية..." if lang == 'ar' else "Example: Contacted client on 14/07/2026, interested in workers, requested CVs..."
                )
                
                # Save button (Clear Notes)
                if user_has_permission("can_delete"):
                    col_save, col_clear = st.columns([1, 1])
                else:
                    col_save = st.container()
                    col_clear = None
                with col_save:
                    if st.button("💾 حفظ الملاحظات" if lang == 'ar' else "💾 Save Notes", key=f"save_notes_{idx}_{lang}", type="primary"):
                        # Update session state (language-specific)
                        st.session_state[follow_up_key] = new_notes
                        
                        # Update Google Sheets (save both languages in the same cell with separator)
                        row_num = customer_row.get('__sheet_row')
                        if row_num and c_notes:
                            # Get notes from both languages
                            ar_notes = st.session_state.get(f"follow_up_{idx}_ar", "")
                            en_notes = st.session_state.get(f"follow_up_{idx}_en", "")
                            
                            # Combine both notes with separator
                            combined_notes = f"AR: {ar_notes} | EN: {en_notes}" if ar_notes or en_notes else ""
                            
                            url = "https://docs.google.com/spreadsheets/d/1ZlLGXqbFSnKrr2J-PRnxRhxykwrNOgOE6Mb34Zei_FU/edit"
                            success, msg = st.session_state.db.update_row(row_num, c_notes, combined_notes, url=url)
                            try:
                                _activity_track(
                                    "order_note_save",
                                    summary_ar=f"{'حفظ ملاحظات طلب' if success else 'فشل حفظ ملاحظات طلب'}: {display_name} — {str(new_notes or combined_notes)[:200]}",
                                    summary_en=f"{'Saved request notes' if success else 'Failed to save request notes'}: {display_name} — {str(new_notes or combined_notes)[:200]}",
                                    target=f"{display_name} — {mobile_val}" if mobile_val else display_name,
                                    details={"ok": bool(success), "name": display_name, "phone": mobile_val, "note": str(new_notes or combined_notes)[:300]},
                                )
                            except Exception:
                                pass
                            if success:
                                st.toast("✅ تم حفظ الملاحظات" if lang == 'ar' else "✅ Notes saved successfully")
                            else:
                                st.error(f"❌ {msg}")
                        else:
                            st.warning("⚠️ تعذر حفظ الملاحظات في Google Sheets" if lang == 'ar' else "⚠️ Could not save notes to Google Sheets")
                
                if col_clear is not None:
                    with col_clear:
                        if st.button("🗑️ مسح الملاحظات" if lang == 'ar' else "🗑️ Clear Notes", key=f"clear_notes_{idx}_{lang}"):
                            try:
                                _activity_track(
                                    "order_note_clear",
                                    summary_ar=f"مسح ملاحظات طلب: {display_name}" + (f" — جوال: {mobile_val}" if mobile_val else ""),
                                    summary_en=f"Cleared request notes: {display_name}" + (f" — phone: {mobile_val}" if mobile_val else ""),
                                    target=f"{display_name} — {mobile_val}" if mobile_val else display_name,
                                    details={"name": display_name, "phone": mobile_val},
                                )
                            except Exception:
                                pass
                            st.session_state[follow_up_key] = ""
                            flash_toast(
                                "تم مسح الملاحظات بنجاح" if lang == 'ar' else "Notes cleared successfully",
                                "success",
                            )
                            st.rerun()

            # --- Workers ---
            matches, scores, city_count, region_count = find_matching_workers(customer_row)
            
            if not matches:
                st.warning("⚠️ " + t('no_matching_workers', lang))
            else:
                city_list = matches[:city_count]
                region_list = matches[city_count : city_count + region_count]
                other_list = matches[city_count + region_count :]
                
                city_scores = scores[:city_count]
                region_scores = scores[city_count : city_count + region_count]
                other_scores = scores[city_count + region_count :]

                # Segment Header Helper
                def render_segment_header(label, count, color="#D4AF37", explainer=None):
                    st.markdown(f'<div style="color: {color}; font-weight: 700; margin: 15px 5px 5px 5px; font-family: \'Cairo\', sans-serif; direction: rtl; text-align: right;">{label} — {count}</div>', unsafe_allow_html=True)
                    if explainer:
                        st.markdown(f'<div style="font-size: 0.85rem; color: #888; margin: -5px 5px 10px 5px; font-family: \'Cairo\', sans-serif; direction: rtl; text-align: right;">{explainer}</div>', unsafe_allow_html=True)

                # --- Initialize table visibility states (hidden by default on page load) ---
                city_vis_key   = f"show_city_table_{idx}"
                reg_vis_key    = f"show_reg_table_{idx}"
                other_vis_key  = f"show_other_table_{idx}"
                if city_vis_key  not in st.session_state: st.session_state[city_vis_key]  = False
                if reg_vis_key   not in st.session_state: st.session_state[reg_vis_key]   = False
                if other_vis_key not in st.session_state: st.session_state[other_vis_key] = False

                # Same City Table
                if city_list:
                    city_df, city_idx_map = build_worker_table(city_list, city_scores)
                    if not city_df.empty:
                        loc_val = str(customer_row.get(c_location, ""))
                        city_label = f"📍 عمال في نفس المدينة ({loc_val})" if lang == 'ar' else f"📍 Workers in the same city ({loc_val})"
                        city_toggle_lbl = (
                            (f"🙈 إخفاء الجدول ({len(city_df)})" if st.session_state[city_vis_key] else f"👁️ إظهار الجدول ({len(city_df)})")
                            if lang == 'ar' else
                            (f"🙈 Hide table ({len(city_df)})" if st.session_state[city_vis_key] else f"👁️ Show table ({len(city_df)})")
                        )
                        city_hdr_col, city_btn_col = st.columns([6, 2])
                        with city_hdr_col:
                            render_segment_header(city_label, len(city_df), color="#D4AF37")
                        with city_btn_col:
                            if st.button(city_toggle_lbl, key=f"toggle_city_{idx}", use_container_width=True):
                                st.session_state[city_vis_key] = not st.session_state[city_vis_key]
                                try:
                                    _activity_track(
                                        "order_toggle_workers",
                                        summary_ar=f"{'إظهار' if st.session_state[city_vis_key] else 'إخفاء'} جدول العمال (نفس المدينة): {display_name} — {len(city_df)} عامل",
                                        summary_en=f"{'Showed' if st.session_state[city_vis_key] else 'Hid'} workers table (same city): {display_name} — {len(city_df)} workers",
                                        target=f"{display_name} — {mobile_val}" if mobile_val else display_name,
                                        details={"section": "city", "visible": bool(st.session_state[city_vis_key]), "workers_count": len(city_df), "name": display_name, "phone": mobile_val},
                                    )
                                except Exception:
                                    pass
                                st.rerun()

                        if st.session_state[city_vis_key]:
                            # Export
                            c_op_2 = st.columns([4, 1])[1]
                            with c_op_2:
                                city_df_export = get_filtered_df_by_nationality(city_df, f"op_city_{idx}")
                                xl_data_op = create_pasha_whatsapp_excel(city_df_export, lang=lang)
                                if xl_data_op:
                                    _, xl_df_op = xl_data_op
                                    btn_exp = "💬 " + ("تصدير للواتساب" if lang == 'ar' else "Export to WhatsApp")
                                    render_pasha_export_button(xl_df_op, btn_exp, f"Matched_Workers_City_{idx+1}.xlsx",
                                                              f"Matched_Workers_City_{idx+1}", key=f"dl_op_city_{idx}")

                            col_cfg_city = {}
                            nat_col_city = None
                            for col in city_df.columns:
                                if any(kw in str(col).lower() for kw in ["nationality", "الجنسية"]):
                                    nat_col_city = col
                                    col_cfg_city[f"🚩_{col}"] = st.column_config.ImageColumn(t("country_label", lang), width="small", pinned=True)

                            st.markdown("<br>", unsafe_allow_html=True)
                            city_df = render_table_translator(city_df, key_prefix=f"op_city_{idx}")

                            city_styled = style_df(city_df.drop(columns=["__uid"]))

                            df_city_height = min((len(city_df) + 1) * 35 + 40, 500)
                            event_city = st.dataframe(
                                city_styled,
                                width='content', hide_index=True, on_select="rerun",
                                selection_mode="single-row", column_config=__apply_pinned_columns(city_styled, col_cfg_city),
                                key=f"op_city_table_{idx}", height=df_city_height
                            )

                            if event_city.selection and event_city.selection.get("rows"):
                                sel_idx = event_city.selection["rows"][0]
                                if 0 <= sel_idx < len(city_df):
                                    actual_df_idx = city_df.index[sel_idx]
                                    worker_row = city_list[city_idx_map[actual_df_idx]]
                                    worker_uid = city_df.iloc[sel_idx]["__uid"]
                                    try:
                                        _track_worker_view(worker_row, source="order_processing", extra={"customer": display_name, "customer_phone": mobile_val, "section": "city"})
                                    except Exception:
                                        pass
                                    render_cv_detail_panel(worker_row, sel_idx, lang, key_prefix=f"op_city_{idx}", worker_uid=worker_uid)

                if region_list:
                    reg_df, reg_idx_map = build_worker_table(region_list, region_scores)
                    if not reg_df.empty:
                        loc_val = str(customer_row.get(c_location, ""))
                        target_region_name = _find_city_region(loc_val) or loc_val
                        if lang != "ar":
                            target_region_name = {
                                "الشمالية": "Northern Region", "الغربية": "Western Region",
                                "الشرقية": "Eastern Province", "الوسطى": "Central Region",
                                "الجنوبية": "Southern Region"
                            }.get(target_region_name, target_region_name)
                        reg_label = f"🏘️ عمال في المنطقة ({target_region_name})" if lang == 'ar' else f"🏘️ Workers in the Region ({target_region_name})"
                        explainer = f"{'هؤلاء العمال في مدن تتبع لنفس المنطقة ولاكن في مدن اخرى' if lang == 'ar' else 'These workers are in other cities within the same region'}"
                        reg_toggle_lbl = (
                            (f"🙈 إخفاء الجدول ({len(reg_df)})" if st.session_state[reg_vis_key] else f"👁️ إظهار الجدول ({len(reg_df)})")
                            if lang == 'ar' else
                            (f"🙈 Hide table ({len(reg_df)})" if st.session_state[reg_vis_key] else f"👁️ Show table ({len(reg_df)})")
                        )
                        reg_hdr_col, reg_btn_col = st.columns([6, 2])
                        with reg_hdr_col:
                            render_segment_header(reg_label, len(reg_df), color="#D4AF37", explainer=explainer)
                        with reg_btn_col:
                            if st.button(reg_toggle_lbl, key=f"toggle_reg_{idx}", use_container_width=True):
                                st.session_state[reg_vis_key] = not st.session_state[reg_vis_key]
                                try:
                                    _activity_track(
                                        "order_toggle_workers",
                                        summary_ar=f"{'إظهار' if st.session_state[reg_vis_key] else 'إخفاء'} جدول العمال (نفس المنطقة): {display_name} — {len(reg_df)} عامل",
                                        summary_en=f"{'Showed' if st.session_state[reg_vis_key] else 'Hid'} workers table (same region): {display_name} — {len(reg_df)} workers",
                                        target=f"{display_name} — {mobile_val}" if mobile_val else display_name,
                                        details={"section": "region", "visible": bool(st.session_state[reg_vis_key]), "workers_count": len(reg_df), "name": display_name, "phone": mobile_val},
                                    )
                                except Exception:
                                    pass
                                st.rerun()

                        if st.session_state[reg_vis_key]:
                            c_reg_2 = st.columns([4, 1])[1]
                            with c_reg_2:
                                reg_df_export = get_filtered_df_by_nationality(reg_df, f"op_reg_{idx}")
                                xl_reg = create_pasha_whatsapp_excel(reg_df_export, lang=lang)
                                if xl_reg:
                                    _, xl_df_reg = xl_reg
                                    btn_exp = "💬 " + ("تصدير للواتساب" if lang == 'ar' else "Export to WhatsApp")
                                    render_pasha_export_button(xl_df_reg, btn_exp, f"Region_Match_{idx+1}.xlsx",
                                                              f"Region_Match_{idx+1}", key=f"dl_op_reg_{idx}")

                            st.markdown("<br>", unsafe_allow_html=True)
                            reg_df = render_table_translator(reg_df, key_prefix=f"op_reg_{idx}")

                            col_cfg_reg = {}
                            nat_col_reg = None
                            for col in reg_df.columns:
                                if any(kw in str(col).lower() for kw in ["nationality", "الجنسية"]):
                                    nat_col_reg = col
                                    col_cfg_reg[f"🚩_{col}"] = st.column_config.ImageColumn(t("country_label", lang), width="small", pinned=True)

                            reg_styled = style_df(reg_df.drop(columns=["__uid"]))

                            df_reg_h = min((len(reg_df) + 1) * 35 + 40, 400)
                            ev_reg = st.dataframe(
                                reg_styled,
                                width='content', hide_index=True, on_select="rerun",
                                selection_mode="single-row", column_config=__apply_pinned_columns(reg_styled, col_cfg_reg),
                                key=f"op_reg_table_{idx}", height=df_reg_h
                            )
                            if ev_reg.selection and ev_reg.selection.get("rows"):
                                 sel_idx = ev_reg.selection["rows"][0]
                                 if 0 <= sel_idx < len(reg_df):
                                     actual_df_idx = reg_df.index[sel_idx]
                                     w_row = region_list[reg_idx_map[actual_df_idx]]
                                     w_uid = reg_df.iloc[sel_idx]["__uid"]
                                     try:
                                         _track_worker_view(w_row, source="order_processing", extra={"customer": display_name, "customer_phone": mobile_val, "section": "region"})
                                     except Exception:
                                         pass
                                     render_cv_detail_panel(w_row, sel_idx, lang, key_prefix=f"op_reg_{idx}", worker_uid=w_uid)


                # Other Cities Table
                if other_list:
                    other_df, other_idx_map = build_worker_table(other_list, other_scores)
                    if not other_df.empty:
                        label_other = "🌍 عمال في مدن أخرى (مرتبين حسب القرب)" if lang == 'ar' else "🌍 Workers in other cities (sorted by proximity)"
                        other_toggle_lbl = (
                            (f"🙈 إخفاء الجدول ({len(other_df)})" if st.session_state[other_vis_key] else f"👁️ إظهار الجدول ({len(other_df)})")
                            if lang == 'ar' else
                            (f"🙈 Hide table ({len(other_df)})" if st.session_state[other_vis_key] else f"👁️ Show table ({len(other_df)})")
                        )
                        other_hdr_col, other_btn_col = st.columns([6, 2])
                        with other_hdr_col:
                            render_segment_header(label_other, len(other_df), color="#FFFFFF")
                        with other_btn_col:
                            if st.button(other_toggle_lbl, key=f"toggle_other_{idx}", use_container_width=True):
                                st.session_state[other_vis_key] = not st.session_state[other_vis_key]
                                try:
                                    _activity_track(
                                        "order_toggle_workers",
                                        summary_ar=f"{'إظهار' if st.session_state[other_vis_key] else 'إخفاء'} جدول العمال (مدن أخرى): {display_name} — {len(other_df)} عامل",
                                        summary_en=f"{'Showed' if st.session_state[other_vis_key] else 'Hid'} workers table (other cities): {display_name} — {len(other_df)} workers",
                                        target=f"{display_name} — {mobile_val}" if mobile_val else display_name,
                                        details={"section": "other", "visible": bool(st.session_state[other_vis_key]), "workers_count": len(other_df), "name": display_name, "phone": mobile_val},
                                    )
                                except Exception:
                                    pass
                                st.rerun()

                        if st.session_state[other_vis_key]:
                            # Export Section
                            exp_oth_col = st.columns([4, 1])[1]
                            with exp_oth_col:
                                other_df_export = get_filtered_df_by_nationality(other_df, f"op_other_{idx}")
                                xl_oth_data = create_pasha_whatsapp_excel(other_df_export, lang=lang)
                                if xl_oth_data:
                                    _, xl_oth_df = xl_oth_data
                                    btn_exp_lbl = "💬 " + ("تصدير للواتساب" if lang == 'ar' else "Export to WhatsApp")
                                    render_pasha_export_button(xl_oth_df, btn_exp_lbl, f"Workers_Other_Cities_{idx+1}.xlsx",
                                                              f"Other_Cities_Table_{idx+1}", key=f"btn_xl_oth_stable_{idx}")

                            col_cfg_other = {}
                            for col in other_df.columns:
                                if any(kw in str(col).lower() for kw in ["nationality", "الجنسية"]):
                                    col_cfg_other[f"🚩_{col}"] = st.column_config.ImageColumn(t("country_label", lang), width="small", pinned=True)

                            other_df = render_table_translator(other_df, key_prefix=f"op_other_{idx}")
                            other_styled = style_df(other_df.drop(columns=["__uid"]))

                            df_oth_h = min((len(other_df) + 1) * 35 + 40, 400)
                            ev_oth = st.dataframe(
                                other_styled,
                                width='content', hide_index=True, on_select="rerun",
                                selection_mode="single-row", column_config=__apply_pinned_columns(other_styled, col_cfg_other),
                                key=f"op_other_table_{idx}", height=df_oth_h
                            )
                            if ev_oth.selection and ev_oth.selection.get("rows"):
                                 sel_idx = ev_oth.selection["rows"][0]
                                 if 0 <= sel_idx < len(other_df):
                                     actual_df_idx = other_df.index[sel_idx]
                                     w_row = other_list[other_idx_map[actual_df_idx]]
                                     w_uid = other_df.iloc[sel_idx]["__uid"]
                                     try:
                                         _track_worker_view(w_row, source="order_processing", extra={"customer": display_name, "customer_phone": mobile_val, "section": "other"})
                                     except Exception:
                                         pass
                                     render_cv_detail_panel(w_row, sel_idx, lang, key_prefix=f"op_other_{idx}", worker_uid=w_uid)

            # --- Hide Request Button ---
            if user_has_permission("order_hide_request"):
                if st.button("🚫 " + ("إخفاء هذا الطلب" if lang == 'ar' else "Hide this request"), key=f"hide_req_{idx}"):
                    try:
                        _activity_track(
                            "order_hide_customer",
                            summary_ar=f"إخفاء طلب العميل من قائمة المعالجة: {display_name}" + (f" — جوال: {mobile_val}" if mobile_val else ""),
                            summary_en=f"Hid customer request from processing list: {display_name}" + (f" — phone: {mobile_val}" if mobile_val else ""),
                            target=f"{display_name} — {mobile_val}" if mobile_val else display_name,
                            details={"name": display_name, "company": company_val, "responsible": responsible_val, "phone": mobile_val, "client_key": client_key},
                        )
                    except Exception:
                        pass
                    st.session_state.op_hidden_clients.add(client_key)
                    st.rerun()
            st.divider()

def render_duplicate_remover_content():
    lang = st.session_state.lang
    is_ar = lang == 'ar'
    st.title("🗑️ " + t('duplicate_remover', lang))
    
    st.markdown(f"""
    <div style="background: rgba(255,255,255,0.02); padding: 20px; border-radius: 15px; border: 1px solid rgba(255,255,255,0.05); margin-bottom: 20px;">
        <h4 style="color: #D4AF37; margin-bottom: 15px;">{'تعليمات الأداة' if is_ar else 'Tool Instructions'}</h4>
        <ul style="color: #CCC; font-size: 0.95rem;">
            <li>{'ارفع ملف أو عدة ملفات إكسل بصيغة .xlsx' if is_ar else 'Upload one or more Excel files (.xlsx)'}</li>
            <li>{'سيقوم النظام بدمج الملفات وحذف الصفوف المكررة تماماً' if is_ar else 'The system will merge files and remove duplicate rows'}</li>
            <li>{'يمكنك اختيار عمود معين ليتم الحذف بناءً عليه (مثل رقم الجوال)' if is_ar else 'You can select a specific column to base the removal on (e.g. Mobile Number)'}</li>
        </ul>
    </div>
    """, unsafe_allow_html=True)
    
    uploaded_files = st.file_uploader(t("upload_file_label", lang), type=["xlsx"], accept_multiple_files=True, key="dupe_rem_up")
    
    if uploaded_files:
        # Load all data
        combined_df = pd.DataFrame()
        with st.status("📁 " + ("جاري قراءة الملفات..." if is_ar else "Reading files...")) as status:
            for uploaded_file in uploaded_files:
                try:
                    df = pd.read_excel(uploaded_file)
                    combined_df = pd.concat([combined_df, df], ignore_index=True)
                    st.write(f"✅ {uploaded_file.name} ({len(df)} " + ("صف" if is_ar else "rows") + ")")
                except Exception as e:
                    st.error(f"❌ Error loading {uploaded_file.name}: {e}")
            
            if not combined_df.empty:
                status.update(label=("تم تحميل البيانات" if is_ar else "Data loaded"), state="complete")
        
        if not combined_df.empty:
            st.divider()
            
            # Options
            st.subheader("⚙️ " + ("إعدادات التصفية" if is_ar else "Filter Settings"))
            
            # Let user pick column or ALL
            all_cols_option = "كل الأعمدة (تطابق كامل)" if is_ar else "All Columns (Exact Match)"
            options = [all_cols_option] + list(combined_df.columns)
            
            col_to_check = st.selectbox(
                "اختر العمود الأساسي للبحث عن المكرر" if is_ar else "Select base column for duplicate search",
                options=options,
                index=0
            )

            # --- Professional Cleaning Rules Toggle ---
            st.markdown("---")
            st.markdown(f"#### 🧹 {'الفلترة والتدقيق الاحترافي' if is_ar else 'Professional Filtering & Validation'}")
            do_pro_clean = st.checkbox(
                "تطبيق قواعد التدقيق (رقم الإقامة 10 أرقام + الجوال 12 رقم)" if is_ar else "Apply Validation Rules (Iqama 10-digits + Phone 12-digits max)",
                value=True,
                help="سيتم حذف الأسطر الفارغة، الرموز، النصوص، والأرقام غير الصالحة تلقائياً." if is_ar else "Automatically removes empty rows, symbols, text, and invalid numbers."
            )
            
            smart_normalize = False
            if col_to_check != all_cols_option and not do_pro_clean:
                # If it's a phone column, offer smart normalization (only if pro clean is off)
                if any(kw in str(col_to_check).lower() for kw in ["phone", "mobile", "جوال", "هاتف", "واتساب"]):
                    smart_normalize = st.checkbox(
                        "استخدام تنظيف الأرقام الذكي (لدمج الأرقام بصيغ مختلفة)" if is_ar else "Use Smart Phone Normalization",
                        value=True
                    )
            
            if st.button("🚀 " + ("بدء المعالجة" if is_ar else "Start Processing"), type="primary", width='stretch'):
                original_count = len(combined_df)
                import re
                
                with st.status("⏳ " + ("جاري معالجة وتدقيق البيانات..." if is_ar else "Processing & Validating...")) as status:
                    # Internal Working DF
                    data = combined_df.copy()
                    
                    # Pre-clean: Remove completely empty rows
                    data = data.dropna(how='all')
                    
                    if do_pro_clean:
                        # 1. Identify Key Columns with better matching
                        iqama_keywords = ["رقم الاقامة", "رقم الإقامة", "iqama", "رقم الهوية", "national id"]
                        phone_keywords = ["رقم الهاتف", "جوال", "mobile", "phone", "whatsapp", "واتساب", "رقم الجوال"]
                        
                        iqama_col = next((c for c in data.columns if any(k in str(c).lower().strip() for k in iqama_keywords)), None)
                        phone_col = next((c for c in data.columns if any(k in str(c).lower().strip() for k in phone_keywords)), None)
                        
                        def clean_iqama(val):
                            if pd.isna(val) or str(val).strip() == "": return None
                            # Keep only Western digits (0-9)
                            s_val = str(val)
                            # Convert Arabic digits to Western
                            arabic_to_western = str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789')
                            digits = s_val.translate(arabic_to_western)
                            # Remove EVERYTHING that is not a digit (removes Arabic/English text, symbols)
                            digits = re.sub(r'[^\d]', '', digits)
                            # Rule: Min 10 digits
                            if len(digits) < 10: return None
                            return digits

                        def clean_phone_val(val):
                            from src.utils.phone_utils import format_phone_number
                            if pd.isna(val) or str(val).strip() == "": return None
                            formatted = format_phone_number(val)
                            if not formatted: return None
                            # Rule: Delete if digits after + exceeds 12
                            after_plus = formatted.replace("+", "")
                            if len(after_plus) > 12: return None
                            return formatted

                        # Apply Rules & Remove Invalid Rows
                        if iqama_col:
                            st.write(f"🔍 {'تنظيف عمود الإقامة' if is_ar else 'Cleaning Iqama column'}: `{iqama_col}`")
                            data[iqama_col] = data[iqama_col].apply(clean_iqama)
                            data = data.dropna(subset=[iqama_col])
                        
                        if phone_col:
                            st.write(f"📱 {'تنظيف عمود الجوال' if is_ar else 'Cleaning Phone column'}: `{phone_col}`")
                            data[phone_col] = data[phone_col].apply(clean_phone_val)
                            data = data.dropna(subset=[phone_col])
                        
                        # After cleaning, if col_to_check is the identified primary column, keep it. 
                        # Otherwise, if "All Columns" is selected but we have a strong ID column, use it for smarter deduplication.
                        dedup_subset = None
                        if col_to_check == all_cols_option:
                            if iqama_col: dedup_subset = [iqama_col]
                            elif phone_col: dedup_subset = [phone_col]
                        else:
                            dedup_subset = [col_to_check]
                        
                        if dedup_subset:
                            clean_df = data.drop_duplicates(subset=dedup_subset, keep='first')
                        else:
                            clean_df = data.drop_duplicates()
                    else:
                        # Standard handling without pro-cleaning
                        if col_to_check == all_cols_option:
                            clean_df = data.drop_duplicates()
                        else:
                            if smart_normalize:
                                from src.utils.phone_utils import format_phone_number
                                norm_col = "__norm_check"
                                data[norm_col] = data[col_to_check].apply(lambda x: format_phone_number(str(x)))
                                clean_df = data.drop_duplicates(subset=[norm_col], keep='first').drop(columns=[norm_col])
                            else:
                                clean_df = data.drop_duplicates(subset=[col_to_check], keep='first')
                    
                    status.update(label=("تم الانتهاء من المعالجة" if is_ar else "Processing complete"), state="complete")
                
                removed_count = original_count - len(clean_df)
                try:
                    _activity_track(
                        "duplicate_process",
                        summary_ar=f"معالجة لحذف المكرر: {len(uploaded_files)} ملف — الإجمالي {original_count} — المحذوف {removed_count} — النظيف {len(clean_df)}",
                        summary_en=f"Duplicate removal: {len(uploaded_files)} file(s) — total {original_count} — removed {removed_count} — clean {len(clean_df)}",
                        target=f"{len(uploaded_files)} ملف / {removed_count} مكرر",
                        details={
                            "files": [getattr(f, "name", "") for f in uploaded_files][:20],
                            "original_count": original_count, "removed_count": removed_count,
                            "clean_count": len(clean_df), "base_column": str(col_to_check),
                            "pro_clean": bool(do_pro_clean), "smart_normalize": bool(smart_normalize),
                        },
                    )
                except Exception:
                    pass
                
                # Show Results
                if removed_count > 0:
                    st.success(f"🎊 {('تم الانتهاء! تم حذف' if is_ar else 'Done! Removed')} **{removed_count}** {('سجل مكرر.' if is_ar else 'duplicates.')}")
                else:
                    st.info("✅ " + ("لم يتم العثور على أي سجل مكرر." if is_ar else "No duplicates found."))
                
                # Stats
                c1, c2, c3 = st.columns(3)
                c1.metric("📊 " + ("الإجمالي الأصلي" if is_ar else "Original Total"), original_count)
                c2.metric("✂️ " + ("المكرر المحذوف" if is_ar else "Duplicates Removed"), removed_count)
                c3.metric("✨ " + ("الإجمالي النظيف" if is_ar else "Clean Total"), len(clean_df))
                
                # Download
                st.divider()
                st.markdown("### ⬇️ " + ("تحميل الملف المنظف" if is_ar else "Download Cleaned File"))
                
                from src.utils.phone_utils import render_pasha_export_button
                fn = f"Cleaned_Data_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"
                render_pasha_export_button(clean_df, "📤 " + ("تحميل الملف الآن" if is_ar else "Download Now"), fn, "Cleaned_File", key="download_cleaned")

def render_bengali_supply_content():
    lang = st.session_state.lang
    bm = BengaliDataManager()
    # High-quality flag image for the title
    flag_url = "https://cdn.jsdelivr.net/gh/lipis/flag-icons@7.2.0/flags/4x3/bd.svg"
    flag_html = f'<img src="{flag_url}" style="height:40px; vertical-align:middle; margin-bottom:10px; margin-left:10px;">'
    st.markdown(f'<div class="luxury-main-title">{flag_html} {t("bengali_supply_title", lang)}</div>', unsafe_allow_html=True)
    
    tab1, tab2, tab3 = st.tabs([t("form_supplier_employer", lang), t("form_worker_details", lang), t("search_manage_title", lang)])
    
    with tab1:
        st.markdown(f'### 🏗️ {t("form_supplier_employer", lang)}')
        col1, col2 = st.columns(2)
        with col1:
            with st.container(border=True):
                st.markdown(f"#### 👤 {t('supplier_name', lang)}")
                with st.form("b_sup_f_final", clear_on_submit=True):
                    s_name = st.text_input(t("supplier_name", lang))
                    s_phone = st.text_input(t("supplier_phone", lang))
                    s_notes = st.text_area(t("general_notes", lang), key="s_notes_input")
                    if st.form_submit_button(t("add_supplier_btn", lang), width='stretch'):
                        if s_name:
                            bm.add_supplier({"name": s_name, "phone": s_phone, "notes": s_notes})
                            try:
                                _activity_track(
                                    "bengali_add_supplier",
                                    summary_ar=f"إضافة مورد بنغالي: {s_name} — هاتف: {s_phone}",
                                    summary_en=f"Added Bengali supplier: {s_name} — phone: {s_phone}",
                                    target=f"{s_name} — {s_phone}" if s_phone else s_name,
                                    details={"name": s_name, "phone": s_phone, "notes": str(s_notes or "")[:200]},
                                )
                            except Exception:
                                pass
                            st.success("✅ " + ("تم إضافة المورد بنجاح" if lang == 'ar' else "Supplier added"))
                            time.sleep(1)
                            st.rerun()
        with col2:
            with st.container(border=True):
                st.markdown(f"#### 🏢 {t('employer_name', lang)}")
                with st.form("b_emp_f_final", clear_on_submit=True):
                    e_name = st.text_input(t("employer_name", lang))
                    e_mobile = st.text_input(t("employer_mobile", lang))
                    e_cafe = st.text_input(t("cafe_name", lang))
                    e_city = st.text_input(t("city", lang))
                    e_notes = st.text_area(t("general_notes", lang), key="e_notes_input")
                    if st.form_submit_button(t("add_supplier_btn", lang), width='stretch'):
                        if e_name:
                            bm.add_employer({"name": e_name, "cafe": e_cafe, "mobile": e_mobile, "city": e_city, "notes": e_notes})
                            try:
                                _activity_track(
                                    "bengali_add_employer",
                                    summary_ar=f"إضافة صاحب عمل: {e_name} — هاتف: {e_mobile} — المدينة: {e_city}",
                                    summary_en=f"Added employer: {e_name} — phone: {e_mobile} — city: {e_city}",
                                    target=f"{e_name} — {e_mobile}" if e_mobile else e_name,
                                    details={"name": e_name, "phone": e_mobile, "cafe": e_cafe, "city": e_city, "notes": str(e_notes or "")[:200]},
                                )
                            except Exception:
                                pass
                            st.success("✅ " + ("تم إضافة صاحب العمل بنجاح" if lang == 'ar' else "Employer added"))
                            time.sleep(1)
                            st.rerun()

    with tab2:
        st.markdown(f'### 👷 {t("form_worker_details", lang)}')
        all_s = bm.get_suppliers()
        all_e = bm.get_employers()
        s_opts = [f"{s['name']} ({s['phone']})" for s in all_s]
        e_opts = [f"{e['name']} - {e.get('cafe','')} ({e.get('city','')})" for e in all_e]
        
        if not s_opts or not e_opts:
            st.warning("⚠️ " + ("يرجى إضافة مورد وصاحب عمل أولاً في التبويب الأول" if lang == 'ar' else "Please add a supplier and employer first"))
        else:
            mode = st.radio(t("entry_method", lang), [t("by_details", lang), t("by_count", lang)], horizontal=True)
            with st.form("b_worker_f_final", clear_on_submit=True):
                if mode == t("by_details", lang):
                    w_name = st.text_input(t("worker_name", lang))
                    w_id = st.text_input(t("worker_passport_iqama", lang))
                    is_batch, w_count = False, 1
                else:
                    w_count = st.number_input(t("worker_count", lang), 1, 1000, 1)
                    w_name = f"{w_count} عمال (بدون أسماء)" if lang == 'ar' else f"{w_count} Workers (Batch)"
                    w_id, is_batch = "-", True
                
                sel_s = st.selectbox(t("select_supplier", lang), s_opts)
                sel_e = st.selectbox(t("select_employer", lang), e_opts)

                # Automatic Day and Date (Insertion Date)
                now = datetime.now(SAUDI_TZ)
                col_d1, col_d2 = st.columns(2)
                with col_d1:
                    day_name = now.strftime("%A")
                    days_ar = {"Monday": "الاثنين", "Tuesday": "الثلاثاء", "Wednesday": "الأربعاء", "Thursday": "الخميس", "Friday": "الجمعة", "Saturday": "السبت", "Sunday": "الأحد"}
                    display_day = days_ar.get(day_name, day_name) if lang == 'ar' else day_name
                    st.text_input(t("day_label", lang), value=display_day, disabled=True)
                with col_d2:
                    current_date_val = now.date()
                    # To allow override if needed, but the user asked for automatic.
                    # I'll keep it as a value that's saved.
                    st.text_input(t("insertion_date", lang), value=current_date_val.strftime("%Y-%m-%d"), disabled=True)

                notes = st.text_area(t("general_notes", lang))
                
                if st.form_submit_button(t("add_worker_btn", lang), width='stretch'):
                    bm.add_worker({
                        "name": w_name, "id": w_id, "supplier": sel_s, "employer": sel_e,
                        "general_notes": notes, "is_headcount": is_batch, "headcount": w_count,
                        "timestamp": get_saudi_time().strftime("%Y-%m-%d %H:%M:%S")
                    })
                    try:
                        _activity_track(
                            "bengali_add_worker",
                            summary_ar=(f"إضافة دفعة عمال (عدد {w_count})" if is_batch else f"إضافة عامل: {w_name}") + (f" — رقم: {w_id}" if w_id else "") + (f" — المورد: {sel_s}" if sel_s else "") + (f" — صاحب العمل: {sel_e}" if sel_e else ""),
                            summary_en=(f"Added worker batch (count {w_count})" if is_batch else f"Added worker: {w_name}") + (f" — ID: {w_id}" if w_id else "") + (f" — supplier: {sel_s}" if sel_s else "") + (f" — employer: {sel_e}" if sel_e else ""),
                            target=(f"{w_name} — {w_id}" if w_name and w_id else (w_name or w_id or (f"دفعة {w_count}" if is_batch else "عامل"))),
                            details={"name": w_name, "id": w_id, "supplier": sel_s, "employer": sel_e, "is_headcount": bool(is_batch), "headcount": int(w_count) if isinstance(w_count, (int, float)) else w_count},
                        )
                    except Exception:
                        pass
                    st.success("✅ " + ("تم إضافة بيانات العامل/العدد بنجاح!" if lang == 'ar' else "Saved successfully!"))
                    time.sleep(1)
                    st.rerun()




    with tab3:
        st.markdown(f"### 🔍 {t('search_manage_title', lang)}")
        
        all_workers = bm.get_workers()
        all_suppliers = bm.get_suppliers()
        all_employers = bm.get_employers()
        
        # 1. Global Search Box at the Top
        col_s1, col_s2 = st.columns([4, 1])
        with col_s1:
            g_search = st.text_input("🔍 " + t("search_placeholder_bengali", lang), key="master_search_bengali")
        with col_s2:
            st.write(""); st.write("")
            def clear_master_search():
                st.session_state.master_search_bengali = ""
            
            st.button("🔄", width='stretch', help="تفريغ البحث", on_click=clear_master_search)

        # 2. Filter All Data first for Counts
        if g_search:
            g_s = g_search.lower()
            matched_w = [w for w in all_workers if g_s in str(w).lower()]
            matched_s = [s for s in all_suppliers if g_s in str(s).lower()]
            matched_e = [e for e in all_employers if g_s in str(e).lower()]
            
            s_names = {s['name'].strip() for s in matched_s}
            e_names = {e['name'].strip() for e in matched_e}
            
            for w in matched_w:
                w_s = w.get('supplier', '')
                if '(' in w_s: s_names.add(w_s.split('(')[0].strip())
                else: s_names.add(w_s.strip())
                
                w_e = w.get('employer', '')
                if '-' in w_e: e_names.add(w_e.split('-')[0].strip())
                else: e_names.add(w_e.strip())

            filtered_w = []
            for w in all_workers:
                w_s = w.get('supplier', '')
                w_s_clean = w_s.split('(')[0].strip() if '(' in w_s else w_s.strip()
                w_e = w.get('employer', '')
                w_e_clean = w_e.split('-')[0].strip() if '-' in w_e else w_e.strip()
                if w in matched_w or w_s_clean in s_names or w_e_clean in e_names:
                    if w not in filtered_w: filtered_w.append(w)
                    
            filtered_s = []
            for s in all_suppliers:
                if s in matched_s or s['name'].strip() in s_names:
                    filtered_s.append(s)
            
            filtered_e = []
            for e in all_employers:
                if e in matched_e or e['name'].strip() in e_names:
                    filtered_e.append(e)
                    
            ar_msg = f"📊 نتائج البحث المترابطة: {len(filtered_w)} عمال، {len(filtered_s)} موارد، {len(filtered_e)} أصحاب عمل."
            en_msg = f"📊 Cross-Referenced Results: {len(filtered_w)} Workers, {len(filtered_s)} Suppliers, {len(filtered_e)} Employers."
            try:
                _bn_search_sig = str(g_search).strip()
                if st.session_state.get("_activity_bengali_search_sig") != _bn_search_sig:
                    st.session_state["_activity_bengali_search_sig"] = _bn_search_sig
                    _activity_track(
                        "bengali_search",
                        summary_ar=f"بحث في توريد بنقال عن «{g_search}» — النتائج: {len(filtered_w)} عامل، {len(filtered_s)} مورد، {len(filtered_e)} صاحب عمل",
                        summary_en=f"Searched Bengali supply for \"{g_search}\" — results: {len(filtered_w)} workers, {len(filtered_s)} suppliers, {len(filtered_e)} employers",
                        target=str(g_search)[:180],
                        details={"query": str(g_search), "workers": len(filtered_w), "suppliers": len(filtered_s), "employers": len(filtered_e)},
                        page="bengali_supply",
                    )
            except Exception:
                pass
            st.info(ar_msg if lang == 'ar' else en_msg)
        else:
            try:
                st.session_state.pop("_activity_bengali_search_sig", None)
            except Exception:
                pass
            filtered_w, filtered_s, filtered_e = all_workers, all_suppliers, all_employers

        # 3. Tabs for Categories with Counts
        m_t1, m_t2, m_t3 = st.tabs([
            f"👷 {t('workers_tab', lang)} ({len(filtered_w)})", 
            f"📦 {t('suppliers_tab', lang)} ({len(filtered_s)})", 
            f"🏢 {t('employers_tab', lang)} ({len(filtered_e)})"
        ])
        
        can_edit_delete = user_has_permission("bengali_edit_delete") 
        
        with m_t1:
            st.markdown(f"#### 👷 {t('workers_tab', lang)}")
            
            if not filtered_w:
                st.info("⚠️ " + t("no_results", lang))
            else:
                for w in reversed(filtered_w):
                    w_uuid = w.get('worker_uuid')
                    with st.container(border=True):
                        # Modern Header
                        c1, c2, c3 = st.columns([2, 2, 1])
                        c1.markdown(f"**👤 {w.get('name')}**")
                        c2.markdown(f"**📦 {w.get('supplier')}**")
                        
                        # Calculation for Days Passed
                        try:
                            t_str = w.get('timestamp','')
                            if t_str and " " in t_str:
                                # Parse without timezone then attach SAUDI_TZ if original was naive (or just compare naively)
                                entry_dt = datetime.strptime(t_str, "%Y-%m-%d %H:%M:%S")
                                # Compare dates only
                                now_dt = get_saudi_time().replace(tzinfo=None)
                                days_diff = (now_dt.date() - entry_dt.date()).days
                                
                                if days_diff <= 0:
                                    days_text = f"🟢 {t('today_label', lang)}"
                                else:
                                    days_text = f"⏳ {days_diff} {t('days_passed_label', lang)}"
                            else:
                                days_text = "-"
                        except:
                            days_text = "-"
                            
                        c3.markdown(f"**{days_text}**")
                        # Detail Reveal
                        with st.expander(t("details_label", lang)):
                            sc1, sc2 = st.columns(2)
                            with sc1:
                                st.write(f"🆔 **ID:** {w.get('id')}")
                                if w.get('mobile'): st.write(f"📱 **Mobile:** {w.get('mobile')}")
                                
                                lbl = "الوقت المنقضي" if lang == 'ar' else "Time Passed"
                                st.write(f"⏱️ **{lbl}:** {days_text}")
                            
                            st.markdown("---")
                            det1, det2 = st.columns(2)
                            
                            s_match = next((s for s in all_suppliers if w.get('supplier', '').startswith(s.get('name', ''))), None)
                            e_match = next((e for e in all_employers if w.get('employer', '').startswith(e.get('name', ''))), None)
                            
                            with det1:
                                st.markdown("**(📦) " + ("بيانات المورد الكاملة" if lang == 'ar' else "Full Supplier Details") + "**")
                                if s_match:
                                    st.write(f"👤 {s_match.get('name', '-')}")
                                    st.write(f"📞 {s_match.get('phone', '')}")
                                    if s_match.get('notes'): st.markdown(f"> 📝 {s_match['notes']}")
                                else:
                                    st.write(w.get('supplier', '-'))
                                    
                            with det2:
                                st.markdown("**(🏢) " + ("بيانات صاحب العمل الكاملة" if lang == 'ar' else "Full Employer Details") + "**")
                                if e_match:
                                    st.write(f"👤 {e_match.get('name', '-')}")
                                    st.write(f"☕ {e_match.get('cafe', '')}")
                                    st.write(f"📍 {e_match.get('city', '')} | 📱 {e_match.get('mobile', '')}")
                                    if e_match.get('notes'): st.markdown(f"> 📝 {e_match['notes']}")
                                else:
                                    st.write(w.get('employer', '-'))
                            
                            if w.get('general_notes'):
                                st.info(f"📝 {w['general_notes']}")
                            

                            # Actions
                            ac1, ac2, ac3 = st.columns(3)
                            with ac1:
                                with st.popover("✏️ " + t("edit_btn", lang), width='stretch'):
                                    with st.form(f"edit_w_{w_uuid}"):
                                        new_name = st.text_input("Name", w.get('name'))
                                        new_id = st.text_input("ID", w.get('id'))
                                        if st.form_submit_button("💾 "+ t("save_btn", lang)):
                                            w.update({"name": new_name, "id": new_id})
                                            try:
                                                _activity_track(
                                                    "bengali_update_worker",
                                                    summary_ar=f"تعديل بيانات عامل: {w.get('name', '')} — رقم: {w.get('id', '')}",
                                                    summary_en=f"Updated worker: {w.get('name', '')} — ID: {w.get('id', '')}",
                                                    target=f"{w.get('name', '')} — {w.get('id', '')}".strip(" —"),
                                                    details={"name": w.get("name", ""), "id": w.get("id", ""), "worker_uuid": w_uuid},
                                                )
                                            except Exception:
                                                pass
                                            bm.save_data()
                                            st.rerun()
                            with ac2:
                                # Return Logic (Decrements headcount or deletes)

                                if "headcount" in w:
                                    with st.popover("🔄 " + t("return_btn", lang), width='stretch'):
                                        st.write(f"Current Count: {w['headcount']}")
                                        ret_amt = st.number_input("Return Amount", min_value=1, max_value=int(w['headcount']), value=1, key=f"ret_amt_{w_uuid}")
                                        if st.button("Confirm Return", key=f"conf_ret_{w_uuid}", width='stretch', type="primary"):
                                            try:
                                                _activity_track(
                                                    "bengali_return_worker",
                                                    summary_ar=f"إرجاع {ret_amt} من دفعة العمال: {w.get('name', '')} — المتبقي قبل الإرجاع: {w.get('headcount', '')}",
                                                    summary_en=f"Returned {ret_amt} from worker batch: {w.get('name', '')} — count before: {w.get('headcount', '')}",
                                                    target=f"{w.get('name', '')} — {w.get('id', '')}".strip(" —"),
                                                    details={"name": w.get("name", ""), "id": w.get("id", ""), "returned": int(ret_amt), "headcount_before": w.get("headcount", ""), "worker_uuid": w_uuid},
                                                )
                                            except Exception:
                                                pass
                                            bm.return_worker(w_uuid, ret_amt)
                                            st.success("✅ Success")
                                            st.rerun()
                                else:
                                    if st.button("🔄 " + t("return_btn", lang), key=f"ret_indiv_{w_uuid}", width='stretch'):
                                        try:
                                            _activity_track(
                                                "bengali_return_worker",
                                                summary_ar=f"إرجاع عامل: {w.get('name', '')}" + (f" — رقم: {w.get('id', '')}" if w.get('id') else ""),
                                                summary_en=f"Returned worker: {w.get('name', '')}" + (f" — ID: {w.get('id', '')}" if w.get('id') else ""),
                                                target=f"{w.get('name', '')} — {w.get('id', '')}".strip(" —"),
                                                details={"name": w.get("name", ""), "id": w.get("id", ""), "returned": 1, "worker_uuid": w_uuid},
                                            )
                                        except Exception:
                                            pass
                                        bm.return_worker(w_uuid)
                                        st.rerun()


                            with ac3:
                                if can_edit_delete:
                                    with st.popover("🗑️ " + t("delete_btn_sm", lang), width='stretch'):
                                        st.write("هل أنت متأكد من الحذف؟" if lang == 'ar' else "Are you sure?")
                                        if st.button("تأكيد الحذف 🗑️" if lang == 'ar' else "Confirm Delete 🗑️", key=f"del_w_{w_uuid}", width='stretch', type="primary"):
                                            try:
                                                _activity_track(
                                                    "bengali_delete_worker",
                                                    summary_ar=f"حذف عامل من توريد بنقال: {w.get('name', '')}" + (f" — رقم: {w.get('id', '')}" if w.get('id') else ""),
                                                    summary_en=f"Deleted worker from Bengali supply: {w.get('name', '')}" + (f" — ID: {w.get('id', '')}" if w.get('id') else ""),
                                                    target=f"{w.get('name', '')} — {w.get('id', '')}".strip(" —"),
                                                    details={"name": w.get("name", ""), "id": w.get("id", ""), "worker_uuid": w_uuid},
                                                )
                                            except Exception:
                                                pass
                                            bm.delete_worker(w_uuid)
                                            flash_toast(
                                                "تم حذف العامل بنجاح" if lang == 'ar' else "Worker deleted successfully",
                                                "success",
                                            )
                                            st.rerun()


        with m_t2:
            st.markdown(f"#### 📦 {t('suppliers_tab', lang)}")
            
            if not filtered_s:
                st.info("⚠️ " + t("no_results", lang))
            
            for s in filtered_s:
                with st.container(border=True):
                    sc1, sc2, sc3 = st.columns([2, 2, 1])
                    sc1.markdown(f"**📦 {s.get('name')}**")
                    sc2.markdown(f"📞 {s.get('phone')}")
                    
                    s_w_count = sum(int(w.get('headcount', 1)) if 'headcount' in w else 1 for w in all_workers if w.get('supplier', '').startswith(s.get('name', '')))
                    lbl = "إجمالي العمال المرتبطين" if lang == 'ar' else "Total Workers Associated"
                    st.info(f"👥 **{lbl}: {s_w_count}**")
                    
                    if s.get('notes'):
                        st.write(f"📝 {s['notes']}")
                    
                    with sc3:
                        with st.popover("⚙️", width='stretch'):
                            with st.form(f"ed_sup_{s['id']}"):
                                sn = st.text_input("Name", s['name'])
                                sp = st.text_input("Phone", s['phone'])
                                snt = st.text_area("Notes", s.get('notes', ''))
                                if st.form_submit_button("💾"):
                                    try:
                                        _activity_track(
                                            "bengali_update_supplier",
                                            summary_ar=f"تعديل بيانات مورد بنغالي: {sn} — هاتف: {sp}",
                                            summary_en=f"Updated Bengali supplier: {sn} — phone: {sp}",
                                            target=f"{sn} — {sp}" if sp else sn,
                                            details={"name": sn, "phone": sp, "notes": str(snt or "")[:200], "supplier_id": s.get("id")},
                                        )
                                    except Exception:
                                        pass
                                    bm.update_supplier(s['id'], {"name": sn, "phone": sp, "notes": snt})
                                    st.rerun()
                            if can_edit_delete:
                                with st.popover("🗑️ " + ("حذف" if lang=='ar' else "Delete"), width='stretch'):
                                    st.write("هل أنت متأكد؟" if lang=='ar' else "Are you sure?")
                                    if st.button("تأكيد 🗑️" if lang=='ar' else "Confirm 🗑️", key=f"del_s_b_{s['id']}", width='stretch', type="primary"):
                                        try:
                                            _activity_track(
                                                "bengali_delete_supplier",
                                                summary_ar=f"حذف مورد بنغالي: {s.get('name', '')} — هاتف: {s.get('phone', '')}",
                                                summary_en=f"Deleted Bengali supplier: {s.get('name', '')} — phone: {s.get('phone', '')}",
                                                target=f"{s.get('name', '')} — {s.get('phone', '')}".strip(" —"),
                                                details={"name": s.get("name", ""), "phone": s.get("phone", ""), "supplier_id": s.get("id")},
                                            )
                                        except Exception:
                                            pass
                                        bm.delete_supplier(s['id'])
                                        flash_toast(
                                            "تم حذف المورد بنجاح" if lang == 'ar' else "Supplier deleted successfully",
                                            "success",
                                        )
                                        st.rerun()

        with m_t3:
            st.markdown(f"#### 🏢 {t('employers_tab', lang)}")
            
            # Export button for employers (placed at top for visibility)
            if filtered_e:
                col_export1, col_export2 = st.columns([3, 1])
                with col_export2:
                    export_df = pd.DataFrame([{
                        "الاسم": e.get('name', ''),
                        "رقم الهاتف": e.get('mobile', ''),
                        "المقهى": e.get('cafe', ''),
                        "المدينة": e.get('city', ''),
                        "ملاحظات": e.get('notes', '')
                    } for e in filtered_e])
                    
                    fn = f"Employers_Export_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"
                    render_pasha_export_button(export_df, "📤 تصدير" if lang == 'ar' else "📤 Export", fn, "Employers_Export", key="export_employers")
                st.markdown("---")
            
            if not filtered_e:
                st.info("⚠️ " + t("no_results", lang))

            for e in filtered_e:
                with st.container(border=True):
                    ec1, ec2, ec3 = st.columns([2, 1, 1])
                    ec1.markdown(f"**🏢 {e.get('name')}**")
                    ec2.markdown(f"☕ {e.get('cafe','')}")
                    
                    e_w_count = sum(int(w.get('headcount', 1)) if 'headcount' in w else 1 for w in all_workers if w.get('employer', '').startswith(e.get('name', '')))
                    lbl = "إجمالي العمال المرتبطين" if lang == 'ar' else "Total Workers Associated"
                    st.info(f"👥 **{lbl}: {e_w_count}**")
                    
                    with ec3:
                        with st.expander("📍"):
                            st.write(f"City: {e.get('city','')}")
                            st.write(f"Mobile: {e.get('mobile','')}")
                            if e.get('notes'):
                                st.info(f"📝 {e['notes']}")
                            with st.popover("✏️", width='stretch'):
                                with st.form(f"ed_emp_{e['id']}"):
                                    en = st.text_input("Name", e['name'])
                                    ec = st.text_input("Cafe", e.get('cafe',''))
                                    em = st.text_input("Mobile", e.get('mobile',''))
                                    ect = st.text_input("City", e.get('city',''))
                                    ent = st.text_area("Notes", e.get('notes', ''))
                                    if st.form_submit_button("💾"):
                                        try:
                                            _activity_track(
                                                "bengali_update_employer",
                                                summary_ar=f"تعديل بيانات صاحب عمل: {en} — هاتف: {em} — المدينة: {ect}",
                                                summary_en=f"Updated employer: {en} — phone: {em} — city: {ect}",
                                                target=f"{en} — {em}" if em else en,
                                                details={"name": en, "phone": em, "cafe": ec, "city": ect, "notes": str(ent or "")[:200], "employer_id": e.get("id")},
                                            )
                                        except Exception:
                                            pass
                                        bm.update_employer(e['id'], {"name": en, "cafe": ec, "mobile": em, "city": ect, "notes": ent})
                                        st.rerun()
                            if can_edit_delete:
                                with st.popover("🗑️ " + ("حذف" if lang=='ar' else "Delete"), width='stretch'):
                                    st.write("هل أنت متأكد؟" if lang=='ar' else "Are you sure?")
                                    if st.button("تأكيد 🗑️" if lang=='ar' else "Confirm 🗑️", key=f"del_e_b_{e['id']}", width='stretch', type="primary"):
                                        try:
                                            _activity_track(
                                                "bengali_delete_employer",
                                                summary_ar=f"حذف صاحب عمل: {e.get('name', '')} — هاتف: {e.get('mobile', '')}",
                                                summary_en=f"Deleted employer: {e.get('name', '')} — phone: {e.get('mobile', '')}",
                                                target=f"{e.get('name', '')} — {e.get('mobile', '')}".strip(" —"),
                                                details={"name": e.get("name", ""), "phone": e.get("mobile", ""), "employer_id": e.get("id")},
                                            )
                                        except Exception:
                                            pass
                                        bm.delete_employer(e['id'])
                                        flash_toast(
                                            "تم حذف صاحب العمل بنجاح" if lang == 'ar' else "Employer deleted successfully",
                                            "success",
                                        )
                                        st.rerun()


# Record logout immediately when the browser tab/window is closed
try:
    _install_streamlit_disconnect_hook()
    _ensure_login_reaper_started()
except Exception:
    pass

# 11. Main Entry
# IMMEDIATE UI CLEANUP: Hide login screen elements the millisecond we are authenticated
if st.session_state.get('user'):
    st.markdown("<style>#login-container-wrapper { display: none !important; }</style>", unsafe_allow_html=True)

# ========== 🕑 نظام الخروج التلقائي بعد 30 دقيقة من عدم الاستخدام (JavaScript-based) ==========
# يعتمد على JavaScript لتتبع نشاط المستخدم وإعادة التحميل عند الخمول
# معطّل تلقائياً داخل تطبيق الجوال حتى يبقى المستخدم متصلاً ويستقبل الإشعارات دائماً
if st.session_state.get('user') and not st.session_state.get('_is_mobile_app'):
    is_wa_running = str(st.session_state.get('wa_running', False)).lower()
    st.markdown(f"""
    <script>
    (function() {{
        if (window.AndroidBridge || (window.parent && window.parent.AndroidBridge)) return;
        var INACTIVITY_TIMEOUT = 30 * 60 * 1000; // 30 دقيقة بالمليثاني
        var WARNING_TIME = 2 * 60 * 1000;        // تحذير قبل دقيقتين
        var IS_SENDING = {is_wa_running};         // هل الإرسال جارٍ
        
        // لا تشغيل المؤقّت أثناء إرسال واتساب
        if (IS_SENDING) return;
        
        var lastActivity = Date.now();
        var warningShown = false;
        var warningDiv = null;
        
        // تتبع نشاط المستخدم
        function resetActivity() {{
            lastActivity = Date.now();
            warningShown = false;
            if (warningDiv) {{
                warningDiv.style.display = 'none';
            }}
        }}
        
        ['mousemove','keydown','mousedown','touchstart','scroll','click'].forEach(function(ev) {{
            document.addEventListener(ev, resetActivity, {{passive: true}});
        }});
        
        // إنشاء مربع التحذير
        function createWarningDiv() {{
            if (warningDiv) return;
            warningDiv = document.createElement('div');
            warningDiv.id = 'wa-inactivity-warning';
            warningDiv.style.cssText = [
                'position:fixed', 'bottom:20px', 'right:20px', 'z-index:2147483647',
                'background:linear-gradient(135deg,#1a0000,#2d0000)',
                'border:2px solid rgba(255,100,0,0.9)',
                'border-radius:15px', 'padding:15px 22px',
                'box-shadow:0 0 30px rgba(255,100,0,0.6)',
                'text-align:center', 'direction:rtl',
                'min-width:220px', 'display:none'
            ].join(';');
            warningDiv.innerHTML = [
                '<div style="color:#FF6600;font-weight:800;font-size:1rem">⚠️ سيتم الخروج تلقائياً</div>',
                '<div id="wa-countdown" style="color:#FFD700;font-size:1.6rem;font-weight:900;margin:5px 0">2:00</div>',
                '<div style="color:#aaa;font-size:0.78rem">تحرّك أي شيء لاستمرار الجلسة</div>'
            ].join('');
            document.body.appendChild(warningDiv);
        }}
        
        // تحقّق من حالة الخمول كل ثانية
        setInterval(function() {{
            var now = Date.now();
            var elapsed = now - lastActivity;
            var remaining = INACTIVITY_TIMEOUT - elapsed;
            
            // تحقّق من جديد إذا بدأ الإرسال (من Streamlit state)
            if (window.__wa_is_sending) return;
            
            if (remaining <= 0) {{
                // انتهت المدة - خروج تلقائي
                window.location.href = window.location.pathname + '?logout=inactive';
                return;
            }}
            
            if (remaining <= WARNING_TIME) {{
                // عرض التحذير
                createWarningDiv();
                if (warningDiv) {{
                    warningDiv.style.display = 'block';
                    var secsLeft = Math.ceil(remaining / 1000);
                    var m = Math.floor(secsLeft / 60);
                    var s = secsLeft % 60;
                    var countEl = document.getElementById('wa-countdown');
                    if (countEl) {{
                        countEl.textContent = m + ':' + (s < 10 ? '0' : '') + s;
                    }}
                }}
            }}
        }}, 1000);
    }})();
    </script>
    """, unsafe_allow_html=True)

# Using st.empty container to ensure the screen is fully cleared between login and dashboard states
main_container = st.empty()
if not st.session_state.user:
    with main_container.container():
        login_screen()
else:
    with main_container.container():
        dashboard()
