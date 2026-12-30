import streamlit as st
import os
import json
from datetime import datetime

try:
    from src.core.notification_l10n import (
        build_customer_notification_texts,
        build_worker_notification_texts,
        is_viewer_role,
        translate_notification_value,
    )
except ImportError:
    try:
        from core.notification_l10n import (
            build_customer_notification_texts,
            build_worker_notification_texts,
            is_viewer_role,
            translate_notification_value,
        )
    except Exception:
        def translate_notification_value(v, default="---"):
            return str(v or default)

        def is_viewer_role(role_or_user):
            if isinstance(role_or_user, dict):
                role = str(role_or_user.get("role", "") or "").strip().lower()
                if role:
                    return role == "viewer"
                perms = role_or_user.get("permissions") or []
                if isinstance(perms, (list, tuple, set)):
                    return "all" not in {str(p).strip().lower() for p in perms}
                return True
            return str(role_or_user or "").strip().lower() != "admin"

        def build_worker_notification_texts(**kw):
            return {"title_en": "🆕 New Worker Registered", "body_en": ""}

        def build_customer_notification_texts(**kw):
            return {"title_en": "🔔 New Customer Request", "body_en": ""}

def check_notifications():
    """Checks for new worker entries or customer requests and synchronizes UI data."""
    if 'db' not in st.session_state or not st.session_state.user:
        return

    # initialize session state
    if 'notifications' not in st.session_state: st.session_state.notifications = []
    if 'notif_last_worker_count' not in st.session_state: st.session_state.notif_last_worker_count = None
    if 'notif_last_cust_count' not in st.session_state: st.session_state.notif_last_cust_count = None
    if 'notif_triggered' not in st.session_state: st.session_state.notif_triggered = False

    # Viewers see worker mobile numbers (to copy), but customer/company names
    # and customer mobile numbers stay hidden in notifications.
    is_viewer = is_viewer_role(st.session_state.get('user'))

    def find_col(df, keywords):
        cols = list(df.columns)
        import re
        for kw in keywords:
            kw_norm = kw.replace('ة', '[ةه]').replace('ه', '[ةه]')
            pattern = re.compile(kw_norm, re.IGNORECASE)
            for c in cols:
                if pattern.search(str(c)): return c
        return None

    def safe_val(row, col_name):
        if col_name is None: return '---'
        val = str(row.get(col_name, '---')).strip()
        if val in ['nan', 'None', '', 'NaN']: return '---'
        return val

    def get_flag(nat_name):
        nat_name = str(nat_name).lower().strip()
        flags = {
            'مصر': '🇪🇬', 'مصري': '🇪🇬', 'egypt': '🇪🇬',
            'السودان': '🇸🇩', 'سوداني': '🇸🇩', 'sudan': '🇸🇩',
            'باكستان': '🇵🇰', 'باكستاني': '🇵🇰', 'pakistan': '🇵🇰',
            'الهند': '🇮🇳', 'هندي': '🇮🇳', 'india': '🇮🇳',
            'اليمن': '🇾🇪', 'يمني': '🇾🇪', 'yemen': '🇾🇪',
            'بنجلاديش': '🇧🇩', 'بنجالي': '🇧🇩', 'bangladesh': '🇧🇩',
            'الفلبين': '🇵🇭', 'فلبيني': '🇵🇭', 'philippines': '🇵🇭',
            'كينيا': '🇰🇪', 'كيني': '🇰🇪', 'kenya': '🇰🇪',
            'أوغندا': '🇺🇬', 'أوغندي': '🇺🇬', 'uganda': '🇺🇬',
            'إثيوبيا': '🇪🇹', 'إثيوبي': '🇪🇹', 'ethiopia': '🇪🇹',
        }
        for k, v in flags.items():
            if k in nat_name: return v
        return '🏁'

    BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    STATE_FILE = os.path.join(BASE_DIR, "state.json")
    
    try:
        disk_state = {}
        if os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE, "r") as f:
                    disk_state = json.load(f)
            except: pass

        df_workers = st.session_state.db.fetch_data(is_notif_check=True)
        current_worker_count = len(df_workers)
        
        last_worker_count = st.session_state.get('notif_last_worker_count')
        if last_worker_count is None:
            last_worker_count = disk_state.get('last_row_candidates')
            
        if last_worker_count is not None and current_worker_count > last_worker_count:
            new_rows = df_workers.tail(current_worker_count - last_worker_count)
            c_name = find_col(df_workers, ['Full Name', 'الاسم'])
            c_nat = find_col(df_workers, ['Nationality', 'الجنسية'])
            c_phone = find_col(df_workers, ['Phone Number', 'رقم الهاتف', 'هاتف'])
            c_job = find_col(df_workers, ['Which job are you looking for', 'الوظيفة'])
            c_gender = find_col(df_workers, ['Gender', 'الجنس'])

            for _, row in new_rows.iterrows():
                name = safe_val(row, c_name)
                nat = safe_val(row, c_nat)
                phone = safe_val(row, c_phone)
                job = safe_val(row, c_job)
                gender = safe_val(row, c_gender)
                flag = get_flag(nat)
                _w_en = build_worker_notification_texts(
                    name=name, nat=nat, job=job, loc="---", phone=phone,
                    flag=flag, compact=True, is_viewer=is_viewer,
                )
                ar_worker_msg = f"👤 {name} | {flag} الجنسية: {nat}\n"
                en_worker_msg = (
                    f"👤 {translate_notification_value(name)} | {flag} Nationality: {translate_notification_value(nat)}\n"
                )
                ar_worker_msg += f"📱 {phone}\n"
                en_worker_msg += f"📱 {translate_notification_value(phone)}\n"
                ar_worker_msg += f"💼 {job} | ⚧ {gender}"
                en_worker_msg += (
                    f"💼 {translate_notification_value(job)} | ⚧ {translate_notification_value(gender)}"
                )
                st.session_state.notifications.append({
                    'title': "🆕 تسجيل عامل جديد",
                    'msg': ar_worker_msg,
                    'title_en': _w_en.get('title_en', '🆕 New Worker Registered'),
                    'msg_en': en_worker_msg,
                    'time': datetime.now().strftime("%H:%M"),
                    'type': 'worker'
                })
                if st.session_state.get('lang', 'ar') == 'en':
                    st.toast(f"🆕 New worker: {translate_notification_value(name)}", icon="🔔")
                else:
                    st.toast(f"🆕 عامل جديد: {name}", icon="🔔")
                st.session_state.notif_triggered = True
            st.session_state.db.fetch_data(force=True)
            
            disk_state['last_row_candidates'] = current_worker_count
            with open(STATE_FILE, "w") as f: json.dump(disk_state, f, indent=4)

        st.session_state.notif_last_worker_count = current_worker_count

        df_cust = st.session_state.db.fetch_customer_requests(is_notif_check=True)
        current_cust_count = len(df_cust)
        
        last_cust_count = st.session_state.get('notif_last_cust_count')
        if last_cust_count is None:
            last_cust_count = disk_state.get('last_row_customer_requests')
        
        if last_cust_count is not None and current_cust_count > last_cust_count:
            new_rows = df_cust.tail(current_cust_count - last_cust_count)
            
            c_comp = find_col(df_cust, ['اسم الشركه', 'المؤسسة', 'الشركة', 'Company'])
            c_phone = find_col(df_cust, ['الموبيل', 'جوال', 'هاتف', 'Mobile'])
            c_salary = find_col(df_cust, ['الراتب المتوقع', 'Expected salary', 'الراتب'])
            c_nat = find_col(df_cust, ['الجنسية المطلوبة', 'Required nationality', 'الجنسية'])
            c_loc = find_col(df_cust, ['موقع العمل', 'المدينة'])
            
            for _, row in new_rows.iterrows():
                comp = safe_val(row, c_comp)
                nat = safe_val(row, c_nat)
                phone = safe_val(row, c_phone)
                salary = safe_val(row, c_salary)
                loc = safe_val(row, c_loc)
                flag = get_flag(nat)
                _c_en = build_customer_notification_texts(
                    company=comp, phone=phone, nat=nat, loc=loc, salary=salary,
                    flag=flag, compact=True, is_viewer=is_viewer,
                )
                if is_viewer:
                    ar_cust_msg = (
                        f"💰 الراتب المتوقع: {salary} | {flag} الجنسية المطلوبة: {nat}\n"
                        f"📍 {loc}"
                    )
                    en_cust_msg = (
                        f"💰 Expected Salary: {translate_notification_value(salary)} | {flag} Required Nationality: {translate_notification_value(nat)}\n"
                        f"📍 {translate_notification_value(loc)}"
                    )
                else:
                    ar_cust_msg = (
                        f"🏢 {comp} | 📱 {phone}\n"
                        f"💰 الراتب المتوقع: {salary} | {flag} الجنسية المطلوبة: {nat}\n"
                        f"📍 {loc}"
                    )
                    en_cust_msg = (
                        f"🏢 {translate_notification_value(comp)} | 📱 {translate_notification_value(phone)}\n"
                        f"💰 Expected Salary: {translate_notification_value(salary)} | {flag} Required Nationality: {translate_notification_value(nat)}\n"
                        f"📍 {translate_notification_value(loc)}"
                    )
                st.session_state.notifications.append({
                    'title': "🔔 طلب عميل جديد",
                    'msg': ar_cust_msg,
                    'title_en': _c_en.get('title_en', '🔔 New Customer Request'),
                    'msg_en': en_cust_msg,
                    'time': datetime.now().strftime("%H:%M"),
                    'type': 'customer'
                })
                if is_viewer:
                    st.toast("🔔 New request" if st.session_state.get('lang', 'ar') == 'en' else "🔔 طلب جديد", icon="☕")
                elif st.session_state.get('lang', 'ar') == 'en':
                    st.toast(f"🔔 New request: {translate_notification_value(comp)}", icon="☕")
                else:
                    st.toast(f"🔔 طلب جديد: {comp}", icon="☕")
                st.session_state.notif_triggered = True 
            st.session_state.db.fetch_customer_requests(force=True)
            
            disk_state['last_row_customer_requests'] = current_cust_count
            with open(STATE_FILE, "w") as f: json.dump(disk_state, f, indent=4)
        
        st.session_state.notif_last_cust_count = current_cust_count
    except Exception as e:
        print(f"Error checking notifications: {e}")

@st.fragment(run_every="20s")
def silent_notification_monitor():
    if st.session_state.get('user'):
        check_notifications()
