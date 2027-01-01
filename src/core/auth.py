import copy
import json
import hashlib
import os
import threading


class AuthManager:
    def __init__(self, users_file_path):
        self.users_file = users_file_path
        self.users = {}
        self.is_bilingual = True # Version marker for session refresh
        self.load_users()

    def _default_admin_record(self):
        return {
            "password": self.hash_password("266519111"),
            "plain_password": "266519111",
            "role": "admin",
            "first_name_ar": "السعيد",
            "father_name_ar": "الوزان",
            "first_name_en": "Alsaeed",
            "father_name_en": "Alwazzan",
            "permissions": ["all"]
        }

    def _write_local_users(self):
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

    def _build_cloud_merged(self, cloud):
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

    def load_users(self):
        self.users = {}
        if os.path.exists(self.users_file):
            try:
                with open(self.users_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    loaded = data.get("users", {})
                    if isinstance(loaded, dict):
                        self.users = loaded
            except Exception as e:
                # Store error for UI feedback
                self.load_error = str(e)
                self.users = {}

        if "admin" not in self.users:
            self.users["admin"] = self._default_admin_record()

        # Cloud is the source of truth across restarts. Never merge stale
        # local-only users back in: deleted users must stay deleted.
        cloud_loaded = False
        cloud_reachable = False
        try:
            from src.logic.users_cloud import USERS_LOCK, pull_users, push_users
            with USERS_LOCK:
                cloud = pull_users()
                if isinstance(cloud, dict) and cloud:
                    cloud_reachable = True
                    merged, admin_missing = self._build_cloud_merged(cloud)
                    self.users = merged
                    cloud_loaded = True
                    self._write_local_users()
                    if admin_missing:
                        try:
                            push_users(self.users)
                        except Exception:
                            pass
                elif cloud is not None:
                    # Sheet reachable but empty (first run): seed it from local
                    cloud_reachable = True
                    try:
                        push_users(self.users)
                        cloud_loaded = True
                    except Exception:
                        pass
        except Exception as e:
            print(f"[AUTH] cloud sync failed: {e}")

        # If cloud was unreachable, keep local cache in sync (including default admin).
        if not cloud_reachable:
            self._write_local_users()

    def save_users(self):
        if not self._write_local_users():
            return False
        # Silent background mirror so password changes / new users survive sleep/wake
        try:
            from src.logic.users_cloud import USERS_LOCK, push_users
            with USERS_LOCK:
                push_users(self.users)
            return True
        except Exception as e:
            print(f"[AUTH] cloud mirror failed: {e}")
            return False

    def _run_mutation(self, apply_fn):
        try:
            from src.logic.users_cloud import USERS_LOCK, pull_users, push_users
        except Exception:
            snapshot = copy.deepcopy(self.users)
            ok, result = apply_fn(self.users)
            if not ok:
                return False, result
            if not self._write_local_users():
                self.users = snapshot
                return False, "تعذر حفظ البيانات محلياً"
            return True, result

        with USERS_LOCK:
            try:
                cloud = pull_users()
                if isinstance(cloud, dict) and cloud:
                    merged, _ = self._build_cloud_merged(cloud)
                    self.users = merged
                    self._write_local_users()
            except Exception:
                pass
            snapshot = copy.deepcopy(self.users)
            ok, result = apply_fn(self.users)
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

    def hash_password(self, password):
        return hashlib.sha256(str(password).encode()).hexdigest()

    def authenticate(self, username, password):
        username = username.lower().strip()
        if username in self.users:
            stored_hash = self.users[username].get("password")
            if stored_hash == self.hash_password(password):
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
        return ok

    def delete_user(self, username):
        try:
            import streamlit as st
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
        target = str(username).lower().strip()
        if target in self.users:
            if f_ar is not None: self.users[target]["first_name_ar"] = f_ar
            if fa_ar is not None: self.users[target]["father_name_ar"] = fa_ar
            if f_en is not None: self.users[target]["first_name_en"] = f_en
            if fa_en is not None: self.users[target]["father_name_en"] = fa_en
            self.save_users()
            return True
        return False

    def update_permissions(self, username, perms_list):
        target = str(username).lower().strip()
        if target in self.users:
            self.users[target]["permissions"] = perms_list
            self.save_users()
            return True
        return False

    def update_avatar(self, username, avatar_b64):
        """Save a base64-encoded profile photo for the user."""
        target = str(username).lower().strip()
        if target in self.users:
            self.users[target]["avatar"] = avatar_b64
            self.save_users()
            return True
        return False

    def get_avatar(self, username):
        """Get the base64-encoded profile photo for the user, or None."""
        target = str(username).lower().strip()
        return self.users.get(target, {}).get("avatar", None)
