import streamlit as st
import pandas as pd
import json
import os
import re
import html
import time
from datetime import datetime, timedelta
# WhatsAppService is imported lazily inside render_whatsapp_page() to avoid blocking app startup with selenium
from src.utils.phone_utils import (
    validate_numbers,
    format_phone_number,
    split_phone_numbers,
    inspect_phone_value,
    canonical_phone_key,
)
from src.utils.data_utils import build_auto_column_config
from src.core.i18n import t
from src.config import WA_HISTORY_FILE, WA_TEMPLATES_FILE
from src.services.message_variation import (
    DEFAULT_EMP_MESSAGE,
    DEFAULT_EMP_SIGNATURE_BLOCK,
    EMP_SIG_RE,
    GENERIC_CUSTOMER_LABELS as _GENERIC_CUSTOMER_NAMES,
    OLD_DEFAULT_EMP_MESSAGE,
    classify_employer_target,
    compose_employer_message,
    employer_body_hash,
    format_employer_greeting_line,
    is_meaningful_customer_label as _is_meaningful_customer_label,
    looks_like_company_name,
    resolve_employer_display_name as _resolve_emp_greeting_name,
)
import hashlib
import random


_CUSTOMER_REQUESTS_SHEET_URL = (
    "https://docs.google.com/spreadsheets/d/1ZlLGXqbFSnKrr2J-PRnxRhxykwrNOgOE6Mb34Zei_FU/edit"
)


def _resolve_target_send_name(target: dict, is_ar: bool = True) -> str:
    """Final short display name for WhatsApp for Employers targets."""
    kind, label = classify_employer_target(target, is_ar=is_ar)
    if kind in ("company", "responsible") and label:
        return label
    return "عميلنا العزيز" if is_ar else "Valued Customer"


def _wa_preview_html(msg_text: str) -> str:
    """Render WhatsApp single-asterisk *bold* safely inside the HTML preview bubble."""
    escaped = html.escape(str(msg_text or ""))
    escaped = re.sub(r'\*([^\n*]+?)\*', r'<strong>\1</strong>', escaped)
    return "<br>".join(escaped.split("\n"))


def _bump_cust_phone_editor_state() -> None:
    """Reset multiselect cache and increment table editor version after phone edits/deletes."""
    st.session_state.pop("wa_emp_sys_multiselect_new", None)
    st.session_state["wa_cust_editor_ver"] = int(st.session_state.get("wa_cust_editor_ver", 0)) + 1


def _is_wa_admin_user() -> bool:
    u = st.session_state.get("user") or {}
    return isinstance(u, dict) and u.get("role") == "admin"


def _sync_cust_record_to_source(rec: dict, action: str, new_phone: str = "") -> tuple:
    """Optionally persist phone edits or row deletions to Google Sheets / BengaliDataManager (Admin only)."""
    if not _is_wa_admin_user():
        return False, "Admin required"
    stype = rec.get("source_type", "")
    try:
        if stype == "gsheet":
            db = getattr(st.session_state, "db", None)
            sheet_row = rec.get("sheet_row")
            phone_col = rec.get("phone_col")
            if not db or not sheet_row:
                return False, "Missing sheet row"
            if action == "edit":
                if not phone_col:
                    return False, "Missing phone column"
                res = db.update_row(int(sheet_row), phone_col, str(new_phone or "").strip(), url=_CUSTOMER_REQUESTS_SHEET_URL)
                if isinstance(res, tuple):
                    return bool(res[0]), str(res[1])
                return bool(res), ""
            if action == "delete":
                res = db.delete_row(int(sheet_row), url=_CUSTOMER_REQUESTS_SHEET_URL)
                ok = res[0] if isinstance(res, tuple) else bool(res)
                if ok:
                    # Sheet row numbers shift after row deletion — reset gsheet session overrides
                    for k in list((st.session_state.get("wa_cust_phone_overrides") or {}).keys()):
                        if str(k).startswith("gsheet_"):
                            st.session_state["wa_cust_phone_overrides"].pop(k, None)
                    for k in list((st.session_state.get("wa_cust_name_overrides") or {}).keys()):
                        if str(k).startswith("gsheet_"):
                            st.session_state["wa_cust_name_overrides"].pop(k, None)
                    for k in list((st.session_state.get("wa_cust_extra_records") or {}).keys()):
                        if str(k).startswith("gsheet_"):
                            st.session_state["wa_cust_extra_records"].pop(k, None)
                    del_s = st.session_state.get("wa_cust_deleted_uids")
                    if isinstance(del_s, set):
                        st.session_state["wa_cust_deleted_uids"] = {u for u in del_s if not str(u).startswith("gsheet_")}
                return bool(ok), "" if ok else str(res[1] if isinstance(res, tuple) else "Delete failed")
        elif stype == "bengali":
            emp_id = rec.get("emp_id")
            if not emp_id:
                return False, "Missing employer id"
            from src.data.bengali_manager import BengaliDataManager
            bm = BengaliDataManager()
            if action == "edit":
                for emp in (bm.get_employers() or []):
                    if str(emp.get("id", "")) == str(emp_id):
                        updated = dict(emp)
                        updated["mobile"] = str(new_phone or "").strip()
                        ok = bm.update_employer(emp_id, updated)
                        return bool(ok), ""
                return False, "Employer not found"
            if action == "delete":
                ok = bm.delete_employer(emp_id)
                return bool(ok), ""
    except Exception as exc:
        return False, str(exc)
    return False, "Unsupported source"


def _apply_cust_record_edit(
    rec: dict,
    new_phone: str,
    new_name: str = None,
    sync_source: bool = False,
    is_ar: bool = True,
) -> None:
    """Apply an edited phone (and optional name) to session state and optionally persist to source."""
    clean_phone = str(new_phone or "").strip()
    if not clean_phone:
        return
    uid = str(rec.get("uid", ""))
    parent_uid = rec.get("parent_uid")
    if parent_uid:
        extras = st.session_state.setdefault("wa_cust_extra_records", {})
        items = extras.get(parent_uid, [])
        for it in items:
            if it.get("uid") == uid:
                it["raw_phone"] = clean_phone
                if new_name is not None and str(new_name).strip():
                    it["name"] = str(new_name).strip()
    else:
        overrides = st.session_state.setdefault("wa_cust_phone_overrides", {})
        overrides[uid] = clean_phone
        if new_name is not None and str(new_name).strip():
            n_overrides = st.session_state.setdefault("wa_cust_name_overrides", {})
            n_overrides[uid] = str(new_name).strip()
        if sync_source:
            _sync_cust_record_to_source(rec, "edit", clean_phone)

    _bump_cust_phone_editor_state()
    try:
        track_current_action(
            "whatsapp_load_targets",
            summary_ar=f"تعديل رقم العميل ({rec.get('name', 'عميل')}): {clean_phone}",
            summary_en=f"Edited customer phone ({rec.get('name', 'Client')}): {clean_phone}",
            target=f"{rec.get('name', 'عميل')} — {clean_phone}",
            details={"action": "edit_phone", "uid": uid, "new_phone": clean_phone, "synced": bool(sync_source)},
            page_override="whatsapp_marketing",
        )
    except Exception:
        pass


def _split_cust_record_into_two(rec: dict, candidates: list) -> None:
    """Split a multi-phone record into separate individual rows."""
    uid = str(rec.get("uid", ""))
    extras = st.session_state.setdefault("wa_cust_extra_records", {})
    sub_rows = []
    for k, cand in enumerate(candidates):
        sub_rows.append({
            **rec,
            "uid": f"{uid}__split_{k}",
            "parent_uid": uid,
            "raw_phone": str(cand).strip(),
        })
    extras[uid] = sub_rows
    st.session_state.get("wa_cust_phone_overrides", {}).pop(uid, None)
    _bump_cust_phone_editor_state()


def _delete_cust_record(rec: dict, sync_source: bool = False) -> None:
    """Remove a customer record from the session search results (and optionally from source)."""
    uid = str(rec.get("uid", ""))
    parent_uid = rec.get("parent_uid")
    if parent_uid:
        extras = st.session_state.setdefault("wa_cust_extra_records", {})
        items = [it for it in extras.get(parent_uid, []) if it.get("uid") != uid]
        if items:
            extras[parent_uid] = items
        else:
            extras.pop(parent_uid, None)
            st.session_state.setdefault("wa_cust_deleted_uids", set()).add(parent_uid)
    else:
        st.session_state.setdefault("wa_cust_deleted_uids", set()).add(uid)
        if sync_source:
            _sync_cust_record_to_source(rec, "delete")
    _bump_cust_phone_editor_state()


def _dedup_customer_records_by_phone(
    records: list,
    overrides: dict = None,
    name_overrides: dict = None,
) -> tuple:
    """Remove duplicate phone numbers from customer search results, keeping the best/newest single copy."""
    if not records:
        return [], 0
    overrides = overrides or {}
    name_overrides = name_overrides or {}

    def _dkey(r: dict):
        cands = r.get("phone_candidates") or []
        if len(cands) == 1:
            ck = canonical_phone_key(cands[0])
            return ("single", ck) if ck else None
        if len(cands) >= 2:
            cks = tuple(sorted({canonical_phone_key(c) for c in cands if canonical_phone_key(c)}))
            return ("multi", cks) if cks else None
        digs = re.sub(r"\D", "", str(r.get("phone", "") or ""))
        return ("raw", digs) if digs else None

    def _score(r: dict) -> tuple:
        uid = str(r.get("uid", ""))
        is_edited = 1 if (uid in overrides or uid in name_overrides or r.get("parent_uid")) else 0
        name_v = str(r.get("name", "") or "").strip()
        richness = (
            (2 if name_v and name_v not in ("عميل", "-", "nan", "None") else 0)
            + (1 if str(r.get("city", "") or "").strip() else 0)
            + (1 if str(r.get("job", "") or "").strip() else 0)
            + (1 if str(r.get("company", "") or "").strip() else 0)
        )
        is_gsheet = 1 if r.get("source_type") == "gsheet" else 0
        try:
            row_num = int(r.get("sheet_row") or 0)
        except Exception:
            row_num = 0
        return (is_edited, richness, is_gsheet, row_num)

    out = []
    pos_by_key = {}
    score_by_key = {}
    for r in records:
        k = _dkey(r)
        if k is None:
            out.append(r)
            continue
        sc = _score(r)
        if k not in pos_by_key:
            pos_by_key[k] = len(out)
            score_by_key[k] = sc
            out.append(r)
        elif sc > score_by_key[k]:
            out[pos_by_key[k]] = r
            score_by_key[k] = sc

    removed = len(records) - len(out)
    return out, int(removed)


def _dedup_workers_by_phone_keep_newest(df, ts_col_hint=None):
    """حذف المكرر برقم الجوال في نتائج بحث العمال مع الاحتفاظ بالأحدث بتاريخ التسجيل."""
    if df is None or getattr(df, "empty", True):
        return df, 0
    cols = list(df.columns)
    phone_col = _find_df_col(cols, ["whatsapp", "phone number", "mobile number", "رقم الجوال", "رقم الهاتف", "رقم الموبايل"])
    if not phone_col:
        phone_col = _find_df_col(cols, ["phone", "mobile", "جوال", "هاتف", "واتساب"])
    if not phone_col:
        return df, 0

    def _p_key(v):
        if v is None:
            return ""
        try:
            if pd.isna(v):
                return ""
        except Exception:
            pass
        s = str(v).strip()
        if not s or s.lower() == "nan":
            return ""
        cands = split_phone_numbers(s)
        k = canonical_phone_key(cands[0]) if cands else canonical_phone_key(s)
        return k if len(k) >= 7 else ""

    ordered = _sort_df_by_registration_newest(df, ts_col_hint)
    work = ordered.copy()
    work["__phone_dedup_k"] = work[phone_col].apply(_p_key)
    valid_mask = work["__phone_dedup_k"].astype(str).str.len() > 0
    valid_df = work[valid_mask].copy()
    empty_df = work[~valid_mask].copy()
    if valid_df.empty:
        return df, 0

    before = len(valid_df)
    valid_df = valid_df.drop_duplicates(subset=["__phone_dedup_k"], keep="first")
    removed = before - len(valid_df)

    valid_df = valid_df.drop(columns=["__phone_dedup_k"], errors="ignore")
    empty_df = empty_df.drop(columns=["__phone_dedup_k"], errors="ignore")
    deduped = pd.concat([valid_df, empty_df], ignore_index=False)
    deduped = deduped.drop(columns=["__phone_dedup_k"], errors="ignore")
    return deduped, int(removed)


def _apply_sys_record_state(
    base_rec: dict,
    overrides: dict,
    name_overrides: dict,
    extra_splits: dict,
    deleted_uids: set,
    is_ar: bool = True,
) -> list:
    """Apply session overrides/splits/deletions and multi-phone analysis to a source record."""
    uid = base_rec["uid"]
    if uid in deleted_uids:
        return []
    raw_items = extra_splits[uid] if uid in extra_splits else [base_rec]
    out = []
    for item in raw_items:
        i_uid = item["uid"]
        if i_uid in deleted_uids:
            continue
        effective_raw = overrides.get(i_uid, item["raw_phone"])
        info = inspect_phone_value(effective_raw)
        rec_copy = dict(item)
        if i_uid in name_overrides and _is_meaningful_customer_label(name_overrides[i_uid]):
            rec_copy["name"] = name_overrides[i_uid]
            rec_copy["_name_edited"] = True
        else:
            rec_copy["name"] = _resolve_emp_greeting_name(
                company=item.get("company", ""),
                responsible=item.get("responsible", ""),
                name=item.get("name", ""),
                is_ar=is_ar,
            )
        rec_copy["phone"] = info["display"]
        rec_copy["phone_status"] = info["status"]
        rec_copy["phone_candidates"] = info["candidates"]
        rec_copy["digit_count"] = info["digit_count"]
        out.append(rec_copy)
    return out


@st.dialog("✏️ استوديو تعديل وحذف الأرقام (2026)", width="large")
def _wa_customer_phone_studio_dialog() -> None:
    """Modern enterprise modal to inspect, split, edit, or delete any customer phone number."""
    ctx = st.session_state.get("_wa_cust_studio_ctx") or {}
    records = ctx.get("records") or []
    is_ar = bool(ctx.get("is_ar", True))
    sync_source = bool(ctx.get("sync_source", False))
    if not records:
        st.info("لا توجد سجلات حالياً." if is_ar else "No records available.")
        return

    labels = []
    for idx, r in enumerate(records):
        st_icon = "✅" if r.get("phone_status") == "ok" else ("⚠️" if r.get("phone_status") == "multi" else "❌")
        labels.append(f"#{idx + 1} {st_icon} {r.get('name', 'عميل')} | {r.get('phone', '')} ({r.get('city', '')})")

    default_idx = 0
    for idx, r in enumerate(records):
        if r.get("phone_status") in ("multi", "invalid"):
            default_idx = idx
            break

    sel_label = st.selectbox(
        "اختر السجل للتعديل أو الحذف" if is_ar else "Select record to edit or delete",
        options=labels,
        index=default_idx,
        key="wa_studio_dlg_select",
    )
    sel_idx = labels.index(sel_label)
    rec = records[sel_idx]
    cands = rec.get("phone_candidates") or []
    status = rec.get("phone_status", "ok")

    badge = (
        '<span style="background:rgba(255,179,0,0.16);color:#FCD34D;border:1px solid rgba(255,179,0,0.4);padding:3px 10px;border-radius:999px;font-size:0.78rem;font-weight:700;">⚠️ يحتوي على أكثر من رقم</span>'
        if status == "multi" else
        ('<span style="background:rgba(239,68,68,0.16);color:#FCA5A5;border:1px solid rgba(239,68,68,0.4);padding:3px 10px;border-radius:999px;font-size:0.78rem;font-weight:700;">❌ طول غير صالح</span>'
         if status == "invalid" else
         '<span style="background:rgba(37,211,102,0.15);color:#4ADE80;border:1px solid rgba(37,211,102,0.35);padding:3px 10px;border-radius:999px;font-size:0.78rem;font-weight:700;">✅ رقم صالح</span>')
    )
    st.markdown(
        f'<div style="background:linear-gradient(160deg,#0d1520,#081018);border:1px solid rgba(255,255,255,0.12);border-radius:16px;padding:16px 18px;margin:6px 0 14px 0;">'
        f'<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;">'
        f'<div style="color:#F8FAFC;font-weight:800;font-size:1.05rem;">#{sel_idx + 1} · {html.escape(str(rec.get("name", "عميل")))}</div>'
        f'{badge}'
        f'</div>'
        f'<div style="color:#94A3B8;font-size:0.86rem;margin-top:6px;">📍 {html.escape(str(rec.get("city", "") or "—"))} · {html.escape(str(rec.get("source", "")))}</div>'
        f'<div style="color:#CBD5E1;font-size:0.84rem;margin-top:8px;font-family:monospace;">القيمة الحالية: <b>{html.escape(str(rec.get("phone", "")))}</b></div>'
        f'</div>',
        unsafe_allow_html=True,
    )

    if len(cands) >= 2:
        st.markdown("**⚡ " + ("اختيار سريع — أبقِ رقماً واحداً واحذف الآخر:" if is_ar else "Quick Pick — Keep one number & drop the other:") + "**")
        pick_cols = st.columns(min(len(cands) + 1, 4))
        for k_i, cand in enumerate(cands[:3]):
            fmt_cand = _format_whatsapp_phone(cand)
            with pick_cols[k_i]:
                if st.button(f"✅ إبقاء #{k_i + 1}: {fmt_cand}", key=f"dlg_keep_{rec['uid']}_{k_i}", type="primary" if k_i == 0 else "secondary", width="stretch"):
                    _apply_cust_record_edit(rec, cand, sync_source=sync_source, is_ar=is_ar)
                    flash_toast(f"✅ تم الإبقاء على {fmt_cand} وحذف الرقم الآخر", "success")
                    st.rerun()
        if not rec.get("parent_uid") and len(cands) == 2:
            with pick_cols[min(len(cands), 3)]:
                if st.button("🔀 فصل لرقمين" if is_ar else "🔀 Split Both", key=f"dlg_split_{rec['uid']}", width="stretch"):
                    _split_cust_record_into_two(rec, cands)
                    flash_toast("✅ تم فصل الرقمين إلى سجلين منفصلين", "success")
                    st.rerun()

    st.markdown("---")
    c_in1, c_in2 = st.columns(2)
    with c_in1:
        ed_name = st.text_input("الاسم" if is_ar else "Name", value=str(rec.get("name", "عميل")), key=f"dlg_name_{rec['uid']}")
    with c_in2:
        default_ph = cands[0] if len(cands) == 1 else str(rec.get("phone", ""))
        ed_phone = st.text_input("📱 رقم التليفون" if is_ar else "📱 Phone Number", value=default_ph, key=f"dlg_phone_{rec['uid']}")

    preview_fmt = _format_whatsapp_phone(ed_phone)
    preview_info = inspect_phone_value(ed_phone)
    if preview_info["status"] == "ok":
        st.caption(f"📱 {'صيغة الإرسال في واتساب:' if is_ar else 'WhatsApp format:'} `{preview_fmt}` ✅")
    elif preview_info["status"] == "multi":
        st.warning("⚠️ " + ("الرقم المدخل ما زال يحتوي على أكثر من رقم — يُنصح بإبقاء رقم واحد فقط." if is_ar else "Input still contains multiple numbers — keep only one."))
    else:
        st.error("❌ " + ("الرقم المدخل غير صالح للإرسال عبر واتساب." if is_ar else "Phone number is not valid for WhatsApp."))

    b_save, b_del = st.columns(2)
    with b_save:
        if st.button("💾 " + ("حفظ التعديل" if is_ar else "Save Changes"), type="primary", width="stretch", key=f"dlg_save_{rec['uid']}"):
            _apply_cust_record_edit(rec, ed_phone, new_name=ed_name, sync_source=sync_source, is_ar=is_ar)
            flash_toast(f"✅ {'تم تحديث الرقم إلى' if is_ar else 'Updated to'} {preview_fmt}", "success")
            st.rerun()
    with b_del:
        if st.button("🗑️ " + ("حذف هذا الرقم/السجل" if is_ar else "Delete Record"), width="stretch", key=f"dlg_del_{rec['uid']}"):
            _delete_cust_record(rec, sync_source=sync_source)
            flash_toast("🗑️ " + ("تم حذف السجل من القائمة" if is_ar else "Record deleted"), "success")
            st.rerun()


@st.dialog("✏️ تعديل أو تقسيم رقم العميل", width="medium")
def _wa_target_edit_dialog() -> None:
    """Modal editor for editing, splitting, or deleting a number inside target lists."""
    ctx = st.session_state.get("_wa_target_edit_ctx") or {}
    list_key = ctx.get("list_key", "")
    idx = int(ctx.get("idx", -1))
    is_ar = bool(ctx.get("is_ar", True))
    targets = st.session_state.get(list_key) or []
    if idx < 0 or idx >= len(targets):
        st.info("السجل غير موجود.")
        return
    trg = targets[idx]
    raw_val = str(trg.get("phone", "") or "")
    alts = list(trg.get("_alt_phones") or [])
    cands = []
    seen_k = set()
    for c in split_phone_numbers(raw_val) + alts:
        k = canonical_phone_key(c)
        if k and k not in seen_k:
            seen_k.add(k)
            cands.append(_format_whatsapp_phone(c))

    st.markdown(f"**👤 {trg.get('name', 'عميل')}**")
    if len(cands) >= 2:
        st.info("⚡ " + ("تم اكتشاف أكثر من رقم — اختر الرقم الصحيح لإبقائه وحذف الآخر:" if is_ar else "Multiple numbers detected — pick one to keep:"))
        pcols = st.columns(min(len(cands), 3))
        for k_i, cand in enumerate(cands[:3]):
            with pcols[k_i]:
                if st.button(f"✅ إبقاء #{k_i + 1}: {cand}", key=f"trg_dlg_keep_{list_key}_{idx}_{k_i}", type="primary" if k_i == 0 else "secondary", width="stretch"):
                    trg["phone"] = cand
                    trg.pop("_alt_phones", None)
                    flash_toast(f"✅ تم اختيار {cand}", "success")
                    st.rerun()

    new_name = st.text_input("الاسم" if is_ar else "Name", value=str(trg.get("name", "عميل")), key=f"trg_dlg_name_{list_key}_{idx}")
    new_phone = st.text_input("📱 رقم الجوال" if is_ar else "📱 Mobile", value=raw_val, key=f"trg_dlg_phone_{list_key}_{idx}")
    c1, c2 = st.columns(2)
    with c1:
        if st.button("💾 " + ("حفظ" if is_ar else "Save"), type="primary", width="stretch", key=f"trg_dlg_save_{list_key}_{idx}"):
            fmt = _format_whatsapp_phone(new_phone)
            cleaned_n = str(new_name or "").strip()
            if _is_meaningful_customer_label(cleaned_n):
                trg["name"] = cleaned_n
                trg["_name_edited"] = True
            else:
                trg["name"] = _resolve_emp_greeting_name(
                    company=trg.get("company", ""),
                    responsible=trg.get("responsible", ""),
                    is_ar=is_ar,
                )
                trg["_name_edited"] = False
            trg["phone"] = fmt
            trg.pop("_alt_phones", None)
            flash_toast(f"✅ {'تم تحديث الرقم إلى' if is_ar else 'Updated to'} {fmt}", "success")
            st.rerun()
    with c2:
        if st.button("🗑️ " + ("حذف الرقم" if is_ar else "Delete"), width="stretch", key=f"trg_dlg_del_{list_key}_{idx}"):
            targets.pop(idx)
            flash_toast("🗑️ " + ("تم حذف الرقم من القائمة" if is_ar else "Number removed"), "success")
            st.rerun()


def _format_whatsapp_phone(raw_phone: str) -> str:
    """Normalize a phone number to international +<digits> format ready for WhatsApp."""
    s = str(raw_phone or '').strip()
    if not s:
        return s
    trans = str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹', '01234567890123456789')
    digits = ''.join(ch for ch in s.translate(trans) if ch.isdigit())
    if digits.startswith('00'):
        digits = digits[2:]
    if len(digits) == 10 and digits.startswith('05'):
        digits = '966' + digits[1:]
    elif len(digits) == 9 and digits.startswith('5'):
        digits = '966' + digits
    elif len(digits) == 13 and digits.startswith('96605'):
        digits = '966' + digits[4:]
    elif len(digits) == 11 and digits.startswith('01'):
        digits = '20' + digits[1:]
    elif len(digits) == 13 and digits.startswith('2001'):
        digits = '20' + digits[3:]
    if len(digits) >= 8:
        return f"+{digits}"
    return s

try:
    from src.core.activity_tracker import track_current_action
except Exception:
    def track_current_action(*args, **kwargs):
        return None

try:
    from src.ui.flash_toast import flash_toast, pop_flash_toast
except Exception:
    try:
        from ui.flash_toast import flash_toast, pop_flash_toast
    except Exception:
        def flash_toast(*args, **kwargs):
            return None
        def pop_flash_toast():
            return None

# --- Smart Message Templates (Updated 2026-03-20) ---
SMART_PART_KEYS = ("header", "intro", "body_start", "body_end", "closing", "final_call", "signature")
SMART_TEMPLATES = {
    "header": [
        "Hello {Name},"
    ],
    "intro": [
        "I hope you are doing well.",
        "I hope this message finds you in good health.",
        "Wishing you a productive day ahead.",
        "Hope you're having a great start to your day.",
        "Trust you are doing well today."
    ],
    "body_start": [
        "We are actively matching candidates with the latest job opportunities with us",
        "Our HR team is currently evaluating candidates for various job opportunities with us",
        "We are in the process of reviewing profiles for several job opportunities with us",
        "We are currently evaluating candidates for various job opportunities with us",
        "Our team is actively scouting for talent for new job opportunities with us"
    ],
    "body_end": [
        ", and we'd love to know if you are still looking for a position.",
        ". Based on your background, we would like to confirm your current availability.",
        ", and we are interested in checking if you are still seeking a new role.",
        ". Since you expressed interest before, we wanted to touch base regarding your status.",
        ", and we'd appreciate an update on whether you are still open to new opportunities."
    ],
    "closing": [
        "YES – Proceed with me\nNO – I am not available at the moment\n\nIf you are not currently seeking opportunities, we would highly appreciate it if you could share this message with a friend or colleague who may be looking for employment.\nPlease confirm by replying:",
        "YES – Proceed with me\nNO – Not available right now\n\nIf you are not currently seeking opportunities, we would highly appreciate it if you could share this message with a friend or colleague who may be looking for employment\nPlease confirm by replying:",
        "YES – Proceed with me\nNO – Not interested at this time\n\nIf you are not currently seeking opportunities, we would highly appreciate it if you could share this message with a friend or colleague who may be looking for employment.\nPlease confirm by replying:",
        "YES – Proceed with me\nNO – I have another job\n\nIf you are not currently seeking opportunities, we would highly appreciate it if you could share this message with a friend or colleague who may be looking for employment\nPlease confirm by replying:",
        "YES – Proceed with me\nNO – Don't proceed\n\nIf you are not currently seeking opportunities, we would highly appreciate it if you could share this message with a friend or colleague who may be looking for employment.\nPlease confirm by replying:"
    ],
    "final_call": [
        "We will be moving forward shortly, so your quick response is highly appreciated.",
        "We look forward to hearing from you at your earliest convenience.",
        "The selection process is moving fast, so please get back to us as soon as possible.",
        "To ensure you don't miss out, please let us know your status shortly.",
        "We look forward to your prompt response."
    ],
    "signature": [
        "Best regards,\nAbu Fahd\nHR Manager"
    ]
}

def load_templates():
    default_templates = {
        "smart": SMART_TEMPLATES,
        "custom": {
            "Default Template": {
                "body": "Hello {Name},\n\nI hope you are doing well.\n\nWe are currently evaluating candidates for various job opportunities with us, and we'd love to know if you are still looking for a position.\n\nKindly respond with:\nYES – I am interested and available\nNO – I am not available right now\n\nIf you are not currently seeking opportunities, we would highly appreciate it if you could share this message with a friend or colleague who may be looking for employment.\n\nBest regards,\nAbu Fahd\nHR Manager",
                "is_smart": True,
                "job_title": ""
            }
        }
    }
    if os.path.exists(WA_TEMPLATES_FILE):
        try:
            with open(WA_TEMPLATES_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
                # Migration: Convert old string templates to dicts if necessary
                if "custom" in data:
                    for k, v in data["custom"].items():
                        if isinstance(v, str):
                            data["custom"][k] = {"body": v, "is_smart": False, "job_title": ""}
                smart = dict(SMART_TEMPLATES)
                smart.update(data.get("smart") or {})
                data["smart"] = smart
                return data
        except Exception:
            return default_templates
    return default_templates

def save_templates(templates):
    try:
        parent = os.path.dirname(WA_TEMPLATES_FILE)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(WA_TEMPLATES_FILE, 'w', encoding='utf-8') as f:
            json.dump(templates, f, ensure_ascii=False, indent=4)
            f.flush()
            os.fsync(f.fileno())
        return True, None
    except Exception as e:
        return False, str(e)

MULTILINE_SMART_KEYS = ("signature", "closing", "header")

def _split_smart_part_text(text, key=None):
    """Parse editor text into component options. A line with only --- separates multi-line options."""
    text = (text or "").replace("\r\n", "\n").strip()
    if not text:
        return []
    lines = text.split("\n")
    if any(line.strip() == "---" for line in lines):
        parts, buf = [], []
        for line in lines:
            if line.strip() == "---":
                chunk = "\n".join(buf).strip()
                if chunk:
                    parts.append(chunk)
                buf = []
            else:
                buf.append(line)
        chunk = "\n".join(buf).strip()
        if chunk:
            parts.append(chunk)
        return parts
    # No --- separator: multiline components (signature/closing/header) must stay
    # as ONE option so e.g. "Best regards,\nAbu Fahd\nHR Manager" keeps
    # "HR Manager" under "Abu Fahd" instead of becoming 3 separate options.
    if key in MULTILINE_SMART_KEYS:
        return [text.strip()] if text.strip() else []
    return [line.strip() for line in lines if line.strip()]


def _join_smart_part_list(part_list):
    return "\n---\n".join(str(item).strip() for item in (part_list or []) if str(item).strip())


def _pick_smart_part(templates, key, fallback, stable=False):
    options = templates.get(key) if templates else None
    if not options:
        options = fallback
    options = [o for o in options if str(o).strip()]
    if not options:
        options = fallback or [""]
    if stable:
        return options[0]
    return random.choice(options)


def _smart_editor_keys(file_smart=None):
    keys = list(SMART_PART_KEYS)
    if isinstance(file_smart, dict):
        for key in file_smart:
            if key not in keys:
                keys.append(key)
    return keys


def _read_smart_parts_from_widgets(file_smart=None):
    """Always prefer the editor widget text; never re-apply the file over typed changes."""
    file_smart = file_smart if isinstance(file_smart, dict) else (load_templates().get("smart") or dict(SMART_TEMPLATES))
    parts = {}
    for key in _smart_editor_keys(file_smart):
        raw = st.session_state.get(f"smart_comp_{key}")
        if isinstance(raw, str):
            parsed = _split_smart_part_text(raw, key=key)
            parts[key] = parsed if parsed else list(file_smart.get(key) or SMART_TEMPLATES.get(key) or [])
        else:
            parts[key] = list(file_smart.get(key) or SMART_TEMPLATES.get(key) or [])
    return parts


def get_live_smart_templates():
    live = st.session_state.get("smart_parts_live")
    if isinstance(live, dict) and live:
        return live
    return _read_smart_parts_from_widgets()


def _save_smart_parts_from_editor():
    data = load_templates()
    parts = _read_smart_parts_from_widgets(data.get("smart"))
    data["smart"] = parts
    ok, err = save_templates(data)
    st.session_state.smart_parts_live = parts
    st.session_state.smart_preview_nonce = st.session_state.get("smart_preview_nonce", 0) + 1
    st.session_state.smart_preview_randomize = False
    st.session_state.smart_save_status = {"ok": ok, "error": err, "parts": parts}


def generate_smart_message(name, cv_link, custom_job="", templates=None, stable=False):
    if templates is None:
        templates = load_templates().get("smart", SMART_TEMPLATES)

    header_opts = [o for o in (templates.get("header") or []) if str(o).strip()]
    if header_opts:
        header = _pick_smart_part(templates, "header", ["Hello {Name},"], stable=stable)
        header = (
            header.replace("{Name}", str(name))
            .replace("{name}", str(name))
            .replace("{الاسم}", str(name))
        )
    else:
        greetings = ["Hello", "Hi", "Greetings", "Dear"]
        greet = greetings[0] if stable else random.choice(greetings)
        header = f"{greet} {name},"

    intro = _pick_smart_part(templates, "intro", [""], stable=stable)
    b_start = _pick_smart_part(templates, "body_start", [""], stable=stable)
    b_end = _pick_smart_part(templates, "body_end", [""], stable=stable)
    closing = _pick_smart_part(templates, "closing", [""], stable=stable)
    final_call = _pick_smart_part(templates, "final_call", [""], stable=stable)
    signature = _pick_smart_part(
        templates,
        "signature",
        ["Best regards,\nAbu Fahd\nHR Manager"],
        stable=stable,
    )

    job_part = f" - {custom_job}" if custom_job and str(custom_job).strip() else ""
    full_body = f"{b_start}{job_part}{b_end}"
    lb = "\n\n" if stable else ("\n" if random.random() > 0.5 else "\n\n")

    msg = f"{header}{lb}{intro}{lb}{full_body}{lb}{closing}{lb}{final_call}{lb}"

    if cv_link and str(cv_link).lower() != "nan" and str(cv_link).strip() != "":
        msg += f"Link to your profile: {cv_link}\n\n"

    signature = str(signature).replace("\r\n", "\n").strip()
    msg += signature

    if not stable and random.random() > 0.7:
        msg = msg.replace(".", " .").replace("!", " ! ")

    msg = _fix_whatsapp_direction(msg)

    return msg


def _fix_whatsapp_direction(msg):
    """Ensure LTR alignment in WhatsApp (even on Arabic devices) and keep
    'HR Manager' on its own line under 'Abu Fahd'.

    Real WhatsApp puts its timestamp on the same line as the last short line,
    which made 'HR Manager' appear at the far right. We trim trailing spaces
    per line, force LTR marks, and add an invisible LRM line at the end so the
    timestamp moves to its own line.
    """
    if not msg:
        return msg
    msg = str(msg).replace("\r\n", "\n")
    # Remove trailing spaces/tabs on every line (bidi flip cause)
    msg = "\n".join(ln.rstrip(" \t\u200e\u2066\u2069") for ln in msg.split("\n"))
    msg = msg.strip("\n ")
    # Normalize signature lines: HR Manager must sit under Abu Fahd
    msg = msg.replace("Abu Fahd\r\nHR Manager", "Abu Fahd\nHR Manager")
    msg = msg.replace("Abu Fahd\u200e\nHR Manager", "Abu Fahd\nHR Manager")
    msg = re.sub(r"Abu Fahd\s*\n\s*HR Manager", "Abu Fahd\nHR Manager", msg)
    # Force LTR on signature lines so RTL WhatsApp UI doesn't push them right
    msg = msg.replace("Abu Fahd\nHR Manager", "Abu Fahd\u200e\nHR Manager\u200e")
    msg = msg.replace("Best regards,\nAbu Fahd", "Best regards,\u200e\nAbu Fahd")
    # Force whole message LTR
    if not msg.startswith(("\u200e", "\u2066")):
        msg = "\u200e" + msg
    # Push WhatsApp timestamp to its own invisible line
    stripped = msg.rstrip("\u200e\u2066\u2069 \t\n")
    if stripped.endswith("HR Manager") or stripped.endswith("HR Manager\u200e"):
        msg = stripped.rstrip("\u200e") + "\u200e\n\u200e"
    return msg


@st.dialog("👁️ " + "معاينة واتساب — كما ستظهر للمستلم", width="large")
def _smart_preview_dialog():
    """Popup preview that disappears on close (X / outside click / Close button)."""
    msg = st.session_state.get("smart_preview_dialog_msg", "") or ""
    if not msg:
        st.warning("لا توجد معاينة بعد.")
        if st.button("إغلاق", key="close_smart_preview_empty"):
            st.rerun()
        return
    _bubble = html.escape(msg).replace("\n", "<br>")
    st.markdown(
        f"""
        <div style="background:#0b141a; padding:14px; border-radius:14px;" dir="ltr">
            <div style="background:#005c4b; color:#e9edef; padding:12px 14px; border-radius:10px; border-top-right-radius:0; direction:ltr; text-align:left; unicode-bidi:isolate; white-space:normal; line-height:1.7; font-size:0.95rem; box-shadow: 0 1px 1px rgba(0,0,0,0.4);">
                {_bubble}
                <div style="text-align:right; font-size:0.72rem; color:#aebac1; margin-top:8px;">✓✓ {datetime.now().strftime('%H:%M')}</div>
            </div>
            <div style="color:#8696a0; font-size:0.78rem; margin-top:8px;" dir="rtl">توقيع من 3 أسطر: Best regards, / Abu Fahd / HR Manager — كل سطر مستقل.</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    if st.button("إغلاق", key="close_smart_preview", type="primary", width="stretch"):
        st.rerun()

def load_wa_history(username=None):
    if username is None:
        username = get_wa_username()
    _f = wa_history_file_for(username)
    if os.path.exists(_f):
        try:
            with open(_f, 'r', encoding='utf-8') as f:
                return set(json.load(f))
        except:
            return set()
    return set()

def save_wa_history(history_set, username=None):
    if username is None:
        username = get_wa_username()
    try:
        with open(wa_history_file_for(username), 'w', encoding='utf-8') as f:
            json.dump(list(history_set), f, ensure_ascii=False)
    except:
        pass


def get_wa_username():
    """Current app username, sanitized — each user gets isolated WhatsApp data."""
    try:
        from src.services.whatsapp_service import wa_username_key
        u = (st.session_state.get("user") or {}).get("username", "")
        return wa_username_key(u)
    except Exception:
        return "shared"


def wa_history_file_for(username=None):
    """Per-user sent-numbers history file (shared global file no longer used)."""
    base = os.path.dirname(WA_HISTORY_FILE)
    return os.path.join(base, f"whatsapp_history_{username or get_wa_username()}.json")


def ensure_wa_service():
    """Return the WhatsAppService for the CURRENT user, creating it with an
    isolated per-user Chrome profile (QR/login per username).

    On user switch: closes the previous user's driver and resets per-user
    runtime state so sessions never leak across users.
    """
    import importlib
    import src.services.whatsapp_service as _wa_mod
    if getattr(_wa_mod.WhatsAppService, "_wa_engine_ver", 0) < 202608:
        try:
            _wa_mod = importlib.reload(_wa_mod)
        except Exception:
            pass
    WhatsAppService = _wa_mod.WhatsAppService
    wa_session_id_for = _wa_mod.wa_session_id_for
    uname = get_wa_username()
    svc = st.session_state.get("wa_service")
    if svc is not None and st.session_state.get("wa_service_owner") != uname:
        try:
            if getattr(svc, "driver", None) and hasattr(svc, "close"):
                svc.close()
        except Exception:
            pass
        svc = None
        st.session_state["wa_service"] = None
        for _k in ("wa_history", "wa_review_targets", "wa_running", "wa_idx",
                   "wa_done", "wa_emp_targets", "wa_emp_running", "wa_emp_idx",
                   "wa_data", "wa_from_worker_db", "wa_emp_saved_attachments"):
            st.session_state.pop(_k, None)
    if svc is not None and getattr(svc, "_wa_engine_ver", 0) < getattr(WhatsAppService, "_wa_engine_ver", 0):
        # ترقية كائن الخدمة الموجود في الجلسة مع الحفاظ على المتصفح المفتوح دون فقدان جلسة QR
        _existing_drv = getattr(svc, "driver", None)
        _upgraded = WhatsAppService(session_id=wa_session_id_for(uname))
        if _existing_drv is not None:
            _upgraded.driver = _existing_drv
        svc = _upgraded
        st.session_state["wa_service"] = svc
        st.session_state["wa_service_owner"] = uname
    if svc is None:
        svc = WhatsAppService(session_id=wa_session_id_for(uname))
        st.session_state["wa_service"] = svc
        st.session_state["wa_service_owner"] = uname
    return st.session_state["wa_service"]


def _find_df_col(columns, keys):
    for c in columns:
        cl = str(c).lower()
        if any(k.lower() in cl for k in keys):
            return c
    return None


def _dedup_workers_by_iqama_keep_newest(df):
    """حذف المكرر من رقم الإقامة مع الاحتفاظ بالأحدث بتاريخ التسجيل.

    Returns: (deduped_df, removed_count, iqama_col, ts_col)
    - يبحث عن عمود رقم الإقامة (ويستبعد عمود المهنة في الإقامة).
    - يرتب حسب تاريخ التسجيل/الطابع الزمني تنازلياً (الأحدث أولاً) ثم يحذف المكرر.
    - الصفوف بدون رقم إقامة صالح تُترك كما هي ولا تُحذف.
    """
    import re as _re

    if df is None or getattr(df, "empty", True):
        return df, 0, None, None

    cols = list(df.columns)

    # 1) إيجاد عمود رقم الإقامة — مع استبعاد عمود المهنة في الإقامة
    exclude_kw = ["مهنة", "مهنه", "profession", "occupation", "listed on", "job"]
    iqama_candidates = []
    for c in cols:
        cl = str(c).lower().strip()
        if str(c).startswith("__"):
            continue
        has_iqama = any(k in cl for k in ["رقم الاقامة", "رقم الإقامة", "iqama id", "iqama", "residency", "national id", "رقم الهوية", "باسبورد"])
        if has_iqama and not any(x in cl for x in exclude_kw):
            iqama_candidates.append(c)
    # الأفضل: عمود يحتوي صراحة "رقم" أولاً
    iqama_col = None
    for c in iqama_candidates:
        if "رقم" in str(c):
            iqama_col = c
            break
    if iqama_col is None and iqama_candidates:
        iqama_col = iqama_candidates[0]
    if iqama_col is None:
        return df, 0, None, None

    # 2) إيجاد عمود تاريخ التسجيل / الطابع الزمني
    ts_keys = ["طابع زمني", "تاريخ التسجيل", "وقت التسجيل", "timestamp", "registration date", "تاريخ التقديم", "date submitted"]
    ts_col = _find_df_col(cols, ts_keys)
    # احتياط: أي عمود فيه timestamp وما يبدأ بـ __
    if ts_col is None:
        for c in cols:
            if str(c).startswith("__"):
                continue
            if "timestamp" in str(c).lower():
                ts_col = c
                break

    # 3) تطبيع رقم الإقامة: تحويل الأرقام العربية + إبقاء الأرقام فقط
    ar_to_west = str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789')

    def _norm_iqama(v):
        if v is None:
            return ""
        try:
            import pandas as _pd
            if _pd.isna(v):
                return ""
        except Exception:
            pass
        s = str(v).translate(ar_to_west).strip()
        if not s or s.lower() == "nan":
            return ""
        digits = _re.sub(r'\D', '', s)
        return digits

    work = df.copy()
    work["__iqama_norm"] = work[iqama_col].apply(_norm_iqama)
    # الصفوف الفارغة تبقى كما هي (لا تعتبر مكررة)
    valid_mask = work["__iqama_norm"].astype(str).str.len() > 0
    valid_df = work[valid_mask].copy()
    empty_df = work[~valid_mask].copy()
    if valid_df.empty:
        return df, 0, iqama_col, ts_col

    # 4) تحليل تاريخ التسجيل
    def _parse_ts(v):
        try:
            import pandas as _pd
            if v is None:
                return _pd.NaT
            s = str(v).translate(ar_to_west).strip()
            if not s or s.lower() == "nan":
                return _pd.NaT
            if 'ص' in s or 'م' in s:
                marker = 'AM' if 'ص' in s else 'PM'
                s = _re.sub(r'[صم]', '', s).strip() + " " + marker
            try:
                from dateutil import parser as _parser
                return _pd.Timestamp(_parser.parse(s, dayfirst=False))
            except Exception:
                return _pd.to_datetime(s, errors='coerce')
        except Exception:
            try:
                import pandas as _pd2
                return _pd2.NaT
            except Exception:
                return None

    if ts_col is not None and ts_col in valid_df.columns:
        valid_df["__ts_parsed"] = valid_df[ts_col].apply(_parse_ts)
        # الأحدث أولاً (NaT في الأخير)، ثم حذف المكرر مع إبقاء الأول = الأحدث
        valid_df = valid_df.sort_values(by="__ts_parsed", ascending=False, kind="mergesort")
        before = len(valid_df)
        valid_df = valid_df.drop_duplicates(subset=["__iqama_norm"], keep="first")
        removed = before - len(valid_df)
        valid_df = valid_df.drop(columns=["__ts_parsed"], errors="ignore")
    else:
        before = len(valid_df)
        valid_df = valid_df.drop_duplicates(subset=["__iqama_norm"], keep="first")
        removed = before - len(valid_df)

    valid_df = valid_df.drop(columns=["__iqama_norm"], errors="ignore")
    empty_df = empty_df.drop(columns=["__iqama_norm"], errors="ignore")

    # نعيد الدمج: النتائج المعالجة (الأحدث أولاً) + الصفوف بدون إقامة
    deduped = pd.concat([valid_df, empty_df], ignore_index=False)
    # إسقاط أي أعمدة مؤقتة متبقية
    deduped = deduped.drop(columns=[c for c in ["__iqama_norm", "__ts_parsed"] if c in deduped.columns], errors="ignore")
    return deduped, int(removed), iqama_col, ts_col


def _sort_df_by_registration_newest(df, ts_col_hint=None):
    """ترتيب دائم: الأحدث بتاريخ التسجيل أولاً (والفارغ/غير الصالح في الأخير)."""
    import re as _re2
    if df is None or getattr(df, "empty", True):
        return df
    cols = list(df.columns)
    ts_col = ts_col_hint if (ts_col_hint is not None and ts_col_hint in cols) else None
    if ts_col is None:
        ts_col = _find_df_col(cols, ["طابع زمني", "تاريخ التسجيل", "وقت التسجيل", "timestamp", "registration date", "تاريخ التقديم", "date submitted"])
        if ts_col is None:
            for _c in cols:
                if str(_c).startswith("__"):
                    continue
                if "timestamp" in str(_c).lower():
                    ts_col = _c
                    break
    if ts_col is None:
        return df
    _ar2w = str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789')

    def _p(v):
        try:
            import pandas as _pd
            if v is None:
                return _pd.NaT
            s = str(v).translate(_ar2w).strip()
            if not s or s.lower() == "nan":
                return _pd.NaT
            if 'ص' in s or 'م' in s:
                mk = 'AM' if 'ص' in s else 'PM'
                s = _re2.sub(r'[صم]', '', s).strip() + " " + mk
            try:
                from dateutil import parser as _prs
                return _pd.Timestamp(_prs.parse(s, dayfirst=False))
            except Exception:
                return _pd.to_datetime(s, errors='coerce')
        except Exception:
            try:
                import pandas as _pd2
                return _pd2.NaT
            except Exception:
                return None

    try:
        _tmp = df[ts_col].apply(_p)
        out = df.copy()
        out["__reg_sort"] = _tmp
        out = out.sort_values(by="__reg_sort", ascending=False, kind="mergesort", na_position="last")
        return out.drop(columns=["__reg_sort"], errors="ignore")
    except Exception:
        return df


def _wa_format_reg_date(v):
    """تنسيق تاريخ التسجيل بصيغة YYYY-MM-DD للعرض."""
    if v is None:
        return ""
    try:
        import pandas as _pd
        if _pd.isna(v):
            return ""
    except Exception:
        pass
    s = str(v).strip()
    if not s or s.lower() == "nan":
        return ""
    try:
        _ar2w = str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789')
        s2 = s.translate(_ar2w)
        import re as _rx
        s2 = _rx.sub(r'[صم]', '', s2).strip()
        from dateutil import parser as _prs
        return _prs.parse(s2, dayfirst=False).strftime('%Y-%m-%d')
    except Exception:
        try:
            import pandas as _pd2
            _dt = _pd2.to_datetime(s, errors='coerce')
            if _pd2.isna(_dt):
                return s
            return _dt.strftime('%Y-%m-%d')
        except Exception:
            return s


# خريطة الأعلام محلياً (نسخة من الجدول الشامل في app.py — بدون استيراده لتفادي إعادة
# تنفيذ app.py كاملاً داخل العرض والذي كان يسبب فراغاً كبيراً وبطئاً في الجدول).
_WA_FLAG_MAP = {
    "هندي": "in", "هنديه": "in", "الهند": "in", "هند": "in",
    "فلبيني": "ph", "فلبينيه": "ph", "الفلبين": "ph", "فلبين": "ph",
    "نيبالي": "np", "نيباليه": "np", "نيبال": "np",
    "بنجلاديشي": "bd", "بنجاليه": "bd", "بنجلاديش": "bd", "بنقالي": "bd", "بنغالي": "bd", "بنغاليه": "bd", "بنجلادش": "bd",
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
    "indian": "in", "filipino": "ph", "filipina": "ph", "philippines": "ph", "nepi": "np", "nepali": "np", "nepal": "np",
    "bangla": "bd", "bangladeshi": "bd", "bangladesh": "bd", "pakistan": "pk", "pakistani": "pk",
    "egypt": "eg", "egyptian": "eg", "sudan": "sd", "sudanese": "sd",
    "sri lanka": "lk", "sri lankan": "lk", "srilankan": "lk", "kenya": "ke", "kenyan": "ke",
    "uganda": "ug", "ugandan": "ug", "ethiopia": "et", "ethiopian": "et",
    "indonesian": "id", "indonesia": "id", "rwandan": "rw", "rwanda": "rw",
    "afghan": "af", "afghanistan": "af", "nigerian": "ng", "nigeria": "ng",
    "ghanaian": "gh", "ghana": "gh", "vietnam": "vn", "vietnamese": "vn",
    "sierra leone": "sl", "burundi": "bi", "sierra leonean": "sl", "burundian": "bi",
    "saudi": "sa", "السعودية": "sa",
}
_WA_FLAG_SORTED = sorted(_WA_FLAG_MAP.items(), key=lambda x: len(x[0]), reverse=True)


def _wa_norm_ar(text):
    return (text.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ة", "ه").replace("ى", "ي"))


def _wa_flag_url(nat_val):
    """رابط علم الدولة — نفس منطق الجدول الشامل لكن محلياً (بدون استيراد app)."""
    if nat_val is None:
        return None
    try:
        import pandas as _pd
        if _pd.isna(nat_val):
            return None
    except Exception:
        pass
    s = str(nat_val).strip().lower()
    if not s or s == "nan":
        return None
    try:
        import re as _rx
        # إزالة ال التعريف + توحيد الهمزات (نفس app.py)
        if s.startswith("ال") and len(s) > 4:
            s = s[2:]
        s = _wa_norm_ar(s)
        for _k, _code in _WA_FLAG_SORTED:
            _nk = _wa_norm_ar(_k)
            if len(_nk) <= 3:
                if _rx.search(r'(?:^|[\s,:;.\-/])' + _rx.escape(_nk) + r'(?:[\s,:;.\-/]|$)', s):
                    return f"https://cdn.jsdelivr.net/gh/lipis/flag-icons@7.2.0/flags/4x3/{_code.lower()}.svg"
            elif _nk in s:
                return f"https://cdn.jsdelivr.net/gh/lipis/flag-icons@7.2.0/flags/4x3/{_code.lower()}.svg"
    except Exception:
        pass
    return None


def _wa_gender_label(v, is_ar=True):
    """تسمية الجنس مع الأيقونة كما في الجدول الشامل."""
    s = str(v).strip().lower() if v is not None else ""
    if s in ("female", "أنثى", "انثى", "انثي", "أنثي", "f", "🚺 female", "🚺 أنثى"):
        return ("🚺 أنثى" if is_ar else "🚺 Female")
    if s in ("male", "ذكر", "m", "🚹 male", "🚹 ذكر"):
        return ("🚹 ذكر" if is_ar else "🚹 Male")
    if "female" in s or "أنث" in s or "انث" in s:
        return ("🚺 أنثى" if is_ar else "🚺 Female")
    if "male" in s or "ذكر" in s:
        return ("🚹 ذكر" if is_ar else "🚹 Male")
    return str(v).strip() if v is not None else ""


def _worker_df_to_wa_targets(df, history_set):
    """Convert worker search results into WhatsApp send targets (name, phone, CV, attachments, row fields)."""
    targets = []
    seen = set()
    if df is None or getattr(df, "empty", True):
        return targets
    cols = list(df.columns)
    c_name = _find_df_col(cols, ["full name", "الاسم الكامل", "اسم العامل", "candidate name", "worker name"])
    if not c_name:
        c_name = _find_df_col(cols, ["name", "الاسم"])
    c_phone = _find_df_col(cols, ["whatsapp", "phone number", "mobile number", "رقم الجوال", "رقم الهاتف", "رقم الموبايل"])
    if not c_phone:
        c_phone = _find_df_col(cols, ["phone", "mobile", "جوال", "هاتف", "واتساب"])
    c_cv = _find_df_col(cols, ["download cv", "سيرة الذاتية", "resume", "cv"])
    # Add attachment column detection
    c_attachment = _find_df_col(cols, ["attachment", "image", "صورة", "مرفق", "ملف", "file", "photo"])

    for idx, row in df.iterrows():
        raw_p = str(row[c_phone]).strip() if c_phone and pd.notna(row[c_phone]) else ""
        phone = format_phone_number(raw_p)
        if not phone:
            phone = format_phone_number("".join(raw_p.split()))
        if not phone or phone in seen:
            continue
        seen.add(phone)
        target_data = {
            str(col): (str(row[col]).strip() if pd.notna(row[col]) else "")
            for col in cols
            if not str(col).startswith("__")
        }
        name = str(row[c_name]).strip() if c_name and pd.notna(row[c_name]) else "عامل"
        if not name or name.lower() == "nan":
            name = "عامل"
        cv = str(row[c_cv]).strip() if c_cv and pd.notna(row[c_cv]) else ""
        if cv.lower() == "nan":
            cv = ""
        # Extract attachment path
        attachment = str(row[c_attachment]).strip() if c_attachment and pd.notna(row[c_attachment]) else ""
        if attachment.lower() == "nan":
            attachment = ""
        target_data.update({
            "idx": idx,
            "phone": phone,
            "name": name,
            "cv": cv,
            "attachment": attachment,
            "is_sent": phone in (history_set or set()),
            "source": "worker_db",
        })
        targets.append(target_data)
    return targets


def _adopt_wa_worker_targets(targets):
    st.session_state.wa_from_worker_db = True
    st.session_state.wa_review_targets = targets
    st.session_state.wa_done = False
    st.session_state.wa_idx = 0
    st.session_state.wa_running = False

def _emit_mobile_wa_bridge(js_body: str) -> None:
    """Invoke Android WebView WhatsApp bridge safely (harmless no-op on desktop browsers)."""
    nonce = int(time.time() * 1000)
    st.html(
        f"""<script>
/* wa_mob_{nonce} */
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


def _guess_wa_attachment_mime(name: str) -> str:
    """Return a reliable MIME type for a WhatsApp attachment filename."""
    import mimetypes
    ext = os.path.splitext(str(name or ""))[1].lower()
    overrides = {
        ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
        ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
        ".mp4": "video/mp4", ".mov": "video/quicktime", ".avi": "video/x-msvideo",
        ".mkv": "video/x-matroska", ".webm": "video/webm", ".3gp": "video/3gpp", ".m4v": "video/x-m4v",
        ".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4",
        ".ogg": "audio/ogg", ".aac": "audio/aac", ".opus": "audio/opus", ".amr": "audio/amr", ".flac": "audio/flac",
        ".pdf": "application/pdf",
        ".doc": "application/msword",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".xls": "application/vnd.ms-excel",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".ppt": "application/vnd.ms-powerpoint",
        ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ".rtf": "application/rtf", ".odt": "application/vnd.oasis.opendocument.text",
        ".ods": "application/vnd.oasis.opendocument.spreadsheet", ".odp": "application/vnd.oasis.opendocument.presentation",
        ".txt": "text/plain", ".csv": "text/csv", ".zip": "application/zip",
        ".rar": "application/vnd.rar", ".7z": "application/x-7z-compressed",
    }
    if ext in overrides:
        return overrides[ext]
    return mimetypes.guess_type(str(name or ""))[0] or "application/octet-stream"


def _register_mobile_wa_attachments(paths) -> list:
    """Expose local attachment files via Streamlit's /media endpoint so the Android
    app can download them and attach them to WhatsApp shares.

    Returns a list of {"name", "mime", "url"} dicts. URLs are content-addressed
    and deterministic for the same file/mime/name.
    """
    import hashlib
    result = []
    if not paths:
        return result
    try:
        from streamlit.runtime import get_instance
        mgr = get_instance().media_file_mgr
    except Exception as exc:
        print(f"[mobile_wa] media_file_mgr unavailable: {exc}")
        return result
    for idx, raw in enumerate(paths):
        try:
            p = str(raw or "")
            if not p or not os.path.isfile(p):
                continue
            name = os.path.basename(p)
            mime = _guess_wa_attachment_mime(name)
            try:
                _st = os.stat(p)
                _fp = f"{p}|{_st.st_size}|{_st.st_mtime_ns}"
            except Exception:
                _fp = p
            digest = hashlib.sha1(_fp.encode("utf-8", "ignore")).hexdigest()[:16]
            coord = f"wa_mobile_att_{digest}_{idx}"
            # DOWNLOADABLE files survive at least one cleanup cycle after a
            # rerun, giving the phone enough time to fetch larger files.
            url = mgr.add(
                p,
                mime,
                coord,
                file_name=name,
                is_for_static_download=True,
            )
            result.append({"name": name, "mime": mime, "url": url})
        except Exception as exc:
            print(f"[mobile_wa] failed to register attachment {raw}: {exc}")
    return result


def _remember_mobile_wa_attachment_paths(paths) -> None:
    """Keep attachment files registered across Streamlit reruns while the
    mobile campaign / quick-send buttons may still need them."""
    cur = []
    for raw in paths or []:
        p = str(raw or "")
        if p and os.path.isfile(p) and p not in cur:
            cur.append(p)
    st.session_state["_mobile_wa_attachment_paths"] = cur


def _refresh_mobile_wa_attachment_registry() -> None:
    """Re-register previously shared mobile attachments on every rerun so
    their /media URLs stay downloadable during the session."""
    paths = [str(p) for p in (st.session_state.get("_mobile_wa_attachment_paths", []) or []) if p and os.path.isfile(str(p))]
    if not paths:
        return
    st.session_state["_mobile_wa_attachment_paths"] = paths
    _register_mobile_wa_attachments(paths)


def _render_mobile_wa_connection_panel(is_ar: bool, key_prefix: str) -> str:
    """Auto-link mobile WhatsApp when running inside the Android app.
    - 1 WhatsApp installed -> auto-connects immediately without QR code.
    - 2 WhatsApps installed (WhatsApp + WhatsApp Business) -> lets user choose which one to bind.
    Returns the active Android package name ('com.whatsapp', 'com.whatsapp.w4b', or '').
    """
    installed_codes = st.session_state.get("_mobile_wa_apps")
    if installed_codes is None:
        installed_codes = ["wa", "w4b"]  # Safe fallback if opened before query param sync

    has_wa = "wa" in installed_codes
    has_w4b = "w4b" in installed_codes

    saved_pkg = str(st.session_state.get("_mobile_wa_pkg", "") or "").strip()

    # Auto-link when exactly 1 WhatsApp is installed
    if has_wa and not has_w4b:
        selected_pkg = "com.whatsapp"
        st.session_state["_mobile_wa_pkg"] = selected_pkg
        app_label = "🟢 واتساب العادي (WhatsApp)" if is_ar else "🟢 WhatsApp Messenger"
        st.markdown(
            f"""
            <div style="background: linear-gradient(135deg, rgba(37,211,102,0.14), rgba(18,140,126,0.10));
                        border: 1.5px solid #25D366; border-radius: 14px; padding: 14px 16px; margin: 10px 0;">
                <div style="color: #25D366; font-weight: 800; font-size: 1.02rem;">
                    ✅ {'مربوط تلقائياً بواتساب الجوال' if is_ar else 'Automatically Linked to Mobile WhatsApp'}
                </div>
                <div style="color: #F4F4F4; font-size: 0.92rem; margin-top: 4px;">
                    📱 <b>{app_label}</b> — {'جاهز للإرسال المباشر بدون باركود' if is_ar else 'Ready for instant sending without QR code'}
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        return selected_pkg

    if has_w4b and not has_wa:
        selected_pkg = "com.whatsapp.w4b"
        st.session_state["_mobile_wa_pkg"] = selected_pkg
        app_label = "💼 واتساب للأعمال (WhatsApp Business)" if is_ar else "💼 WhatsApp Business"
        st.markdown(
            f"""
            <div style="background: linear-gradient(135deg, rgba(37,211,102,0.14), rgba(18,140,126,0.10));
                        border: 1.5px solid #25D366; border-radius: 14px; padding: 14px 16px; margin: 10px 0;">
                <div style="color: #25D366; font-weight: 800; font-size: 1.02rem;">
                    ✅ {'مربوط تلقائياً بواتساب الجوال' if is_ar else 'Automatically Linked to Mobile WhatsApp'}
                </div>
                <div style="color: #F4F4F4; font-size: 0.92rem; margin-top: 4px;">
                    📱 <b>{app_label}</b> — {'جاهز للإرسال المباشر بدون باركود' if is_ar else 'Ready for instant sending without QR code'}
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        return selected_pkg

    # Both WhatsApp & WhatsApp Business are installed (or fallback chooser) -> let user pick!
    opt_wa = "🟢 واتساب العادي (WhatsApp)" if is_ar else "🟢 WhatsApp Messenger"
    opt_w4b = "💼 واتساب للأعمال (WhatsApp Business)" if is_ar else "💼 WhatsApp Business"
    opt_ask = "🔀 اسألني في كل مرة" if is_ar else "🔀 Ask Every Time"
    options = [opt_wa, opt_w4b, opt_ask]

    if saved_pkg == "com.whatsapp.w4b":
        default_idx = 1
    elif saved_pkg == "com.whatsapp":
        default_idx = 0
    else:
        default_idx = 0

    st.markdown(
        f"""
        <div style="background: linear-gradient(135deg, rgba(37,211,102,0.12), rgba(212,175,55,0.10));
                    border: 1.5px solid #D4AF37; border-radius: 14px; padding: 12px 16px; margin: 10px 0;">
            <div style="color: #F2D57E; font-weight: 800; font-size: 1.0rem;">
                📱 {'تم اكتشاف أكثر من واتساب على جوالك — اختر الواتساب للربط' if is_ar else 'Multiple WhatsApp Apps Detected — Choose Which One to Link'}
            </div>
            <div style="color: #CCCCCC; font-size: 0.84rem; margin-top: 4px;">
                {'يتم حفظ اختيارك تلقائياً ويُفتح التطبيق المختار مباشرة عند الإرسال بدون باركود.' if is_ar else 'Your selection is saved automatically and opens directly on send without QR scanning.'}
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    choice = st.radio(
        "اختر تطبيق الواتساب" if is_ar else "Select WhatsApp App",
        options,
        index=default_idx,
        horizontal=True,
        key=f"mob_wa_app_choice_{key_prefix}",
        label_visibility="collapsed",
    )

    if choice == opt_wa:
        selected_pkg = "com.whatsapp"
    elif choice == opt_w4b:
        selected_pkg = "com.whatsapp.w4b"
    else:
        selected_pkg = ""

    if selected_pkg != st.session_state.get("_mobile_wa_pkg_synced"):
        st.session_state["_mobile_wa_pkg"] = selected_pkg
        st.session_state["_mobile_wa_pkg_synced"] = selected_pkg
        _emit_mobile_wa_bridge(
            f"if (br.setSelectedWhatsAppPkg) br.setSelectedWhatsAppPkg({json.dumps(selected_pkg)});"
        )

    return selected_pkg


def _dispatch_mobile_wa_campaign(queue_items, selected_pkg: str, is_ar: bool, section_key: str) -> None:
    """Send the prepared recipient queue directly to Android's native WhatsApp Campaign Bar."""
    if not queue_items:
        st.warning("⚠️ " + ("لا توجد أرقام جاهزة للإرسال." if is_ar else "No valid targets to send."))
        return
    payload_json = json.dumps(queue_items, ensure_ascii=False)
    has_attachments = any(isinstance(it, dict) and it.get("attachments") for it in queue_items)
    if has_attachments:
        update_alert = (
            "يرجى تحديث تطبيق الجوال إلى أحدث إصدار لإرسال المرفقات مع الرسائل"
            if is_ar else
            "Please update the mobile app to the latest version to send attachments with messages"
        )
        _emit_mobile_wa_bridge(
            f"if (br.startWhatsAppCampaignWithAttachments) {{ br.startWhatsAppCampaignWithAttachments({json.dumps(payload_json)}, {json.dumps(selected_pkg or '')}); }} "
            f"else {{ alert({json.dumps(update_alert, ensure_ascii=False)}); }}"
        )
    else:
        st.session_state["_mobile_wa_attachment_paths"] = []
        _emit_mobile_wa_bridge(
            f"if (br.startWhatsAppCampaign) br.startWhatsAppCampaign({json.dumps(payload_json)}, {json.dumps(selected_pkg or '')});"
        )
    st.session_state[f"_mobile_wa_last_queue_{section_key}"] = queue_items
    att_note = ""
    if has_attachments:
        _first_att = next((it.get("attachments") for it in queue_items if isinstance(it, dict) and it.get("attachments")), []) or []
        if _first_att:
            att_note = f" (📎 {len(_first_att)})"
    st.success(
        f"🚀 {'تم تشغيل الإرسال عبر واتساب الجوال لعدد' if is_ar else 'Launched Mobile WhatsApp Sender for'} {len(queue_items)} "
        f"{'مستلم' if is_ar else 'recipients'}{att_note} "
        f"{'— أرسل ثم اضغط رجوع للانتقال تلقائياً للتالي!' if is_ar else '— tap Send then Back to advance automatically!'}"
    )


def _detect_mobile_wa_mode() -> bool:
    """Detect whether the current session is on our Android app OR any mobile phone.
    Uses session state, query params, and HTTP User-Agent headers so it NEVER falls
    back to desktop Chrome/QR mode after a Streamlit Cloud redeploy or reconnect.
    """
    if st.session_state.get("_force_desktop_wa_qr", False):
        return False
    if st.session_state.get("_is_mobile_app", False) or st.session_state.get("_is_mobile_device", False):
        return True
    try:
        if st.query_params.get("mobile_app") == "1":
            st.session_state["_is_mobile_app"] = True
            return True
    except Exception:
        pass
    try:
        hdrs = st.context.headers if hasattr(st, "context") else {}
        ua = str(hdrs.get("User-Agent") or hdrs.get("user-agent") or "")
        ua_low = ua.lower()
        sec_mob = str(hdrs.get("Sec-Ch-Ua-Mobile") or hdrs.get("sec-ch-ua-mobile") or "")
        if "plsandroidapp" in ua_low:
            st.session_state["_is_mobile_app"] = True
            return True
        if "android" in ua_low or "iphone" in ua_low or "mobile" in ua_low or sec_mob == "?1":
            st.session_state["_is_mobile_device"] = True
            return True
    except Exception:
        pass
    return False


def _render_mobile_quick_send_list(queue_items, selected_pkg: str, is_ar: bool, section_key: str) -> None:
    """Render an optional 1-tap individual WhatsApp send list on mobile (works in APK and mobile browser)."""
    if not queue_items:
        return
    import urllib.parse as _up
    with st.expander(
        f"⚡ {'إرسال فردي سريع لأي رقم (ضغطة واحدة)' if is_ar else 'Quick 1-Tap Individual WhatsApp Send'} ({len(queue_items)})",
        expanded=True,
    ):
        for idx, item in enumerate(queue_items[:40]):
            qc1, qc2 = st.columns([2.2, 1])
            _raw_p = str(item.get('phone', '') or '')
            _digits = ''.join(ch for ch in _raw_p if ch.isdigit())
            if _digits.startswith('00'):
                _digits = _digits[2:]
            elif len(_digits) == 10 and _digits.startswith('05'):
                _digits = '966' + _digits[1:]
            elif len(_digits) == 9 and _digits.startswith('5'):
                _digits = '966' + _digits
            _wa_href = f"https://api.whatsapp.com/send?phone={_digits}&text={_up.quote(str(item.get('message', '') or ''))}"
            with qc1:
                st.markdown(f"**{idx + 1}. {item.get('name', 'عميل')}** · `{_raw_p}`")
            with qc2:
                if st.session_state.get("_is_mobile_app", False):
                    if st.button(
                        "💬 " + ("واتساب" if is_ar else "WhatsApp"),
                        key=f"mob_qsend_{section_key}_{idx}",
                        width="stretch",
                    ):
                        _att_list = item.get("attachments") or []
                        if _att_list:
                            _att_json = json.dumps(_att_list, ensure_ascii=False)
                            _upd_msg = (
                                "يرجى تحديث تطبيق الجوال إلى أحدث إصدار لإرسال المرفقات مع الرسائل"
                                if is_ar else
                                "Please update the mobile app to the latest version to send attachments with messages"
                            )
                            _emit_mobile_wa_bridge(
                                f"if (br.sendSingleWhatsAppWithAttachments) {{ br.sendSingleWhatsAppWithAttachments("
                                f"{json.dumps(_raw_p)}, "
                                f"{json.dumps(item.get('message', ''))}, "
                                f"{json.dumps(selected_pkg or '')}, "
                                f"{json.dumps(_att_json)}); }} else {{ alert({json.dumps(_upd_msg, ensure_ascii=False)}); }}"
                            )
                        else:
                            _emit_mobile_wa_bridge(
                                f"if (br.sendSingleWhatsApp) br.sendSingleWhatsApp("
                                f"{json.dumps(_raw_p)}, "
                                f"{json.dumps(item.get('message', ''))}, "
                                f"{json.dumps(selected_pkg or '')});"
                            )
                else:
                    st.link_button("💬 " + ("واتساب" if is_ar else "WhatsApp"), _wa_href, use_container_width=True)


def _on_wa_qr_refresh_click(mode_name: str) -> None:
    """Clear QR cache and attempt QR reload before the fragment re-renders."""
    st.session_state.pop("_wa_qr_poll_cache", None)
    svc = st.session_state.get("wa_service")
    if svc is not None:
        try:
            svc._auto_click_qr_reload()
        except Exception:
            pass
    try:
        track_current_action(
            "whatsapp_refresh_qr",
            summary_ar=f"تحديث رمز QR للواتساب ({'العملاء' if mode_name == 'customers' else 'ماركتنج'})",
            summary_en=f"Refreshed WhatsApp QR code ({mode_name})",
            target="رمز QR",
            details={"mode": mode_name},
            page_override="whatsapp_marketing",
        )
    except Exception:
        pass


_WA_QR_ENTERPRISE_CSS = """<style>
@keyframes waEntLineScan {
    0% { transform: translateX(-100%); }
    100% { transform: translateX(260%); }
}
@keyframes waEntPulse {
    0% { box-shadow: 0 0 0 0 rgba(37, 211, 102, 0.70); }
    70% { box-shadow: 0 0 0 8px rgba(37, 211, 102, 0); }
    100% { box-shadow: 0 0 0 0 rgba(37, 211, 102, 0); }
}
@keyframes waEntOrbit {
    0% { transform: rotate(0deg); }
    100% { transform: rotate(360deg); }
}
@keyframes waEntShimmer {
    0% { background-position: 200% 0; }
    100% { background-position: -200% 0; }
}
@keyframes waEntSlideBar {
    0% { transform: translateX(-65%); }
    50% { transform: translateX(65%); }
    100% { transform: translateX(-65%); }
}
.wa-ent-card {
    position: relative;
    max-width: 500px;
    margin: 14px auto 18px auto;
    padding: 26px 24px 22px 24px;
    border-radius: 22px;
    background: linear-gradient(160deg, rgba(13, 22, 34, 0.96) 0%, rgba(8, 14, 22, 0.98) 100%);
    border: 1px solid rgba(37, 211, 102, 0.28);
    box-shadow: 0 24px 60px rgba(0, 0, 0, 0.52), 0 0 36px rgba(37, 211, 102, 0.08), inset 0 1px 0 rgba(255, 255, 255, 0.06);
    backdrop-filter: blur(14px);
    -webkit-backdrop-filter: blur(14px);
    text-align: center;
    overflow: hidden;
    font-family: 'Cairo', 'Inter', system-ui, -apple-system, sans-serif;
}
.wa-ent-card::before {
    content: "";
    position: absolute;
    top: 0;
    left: 0;
    width: 42%;
    height: 2px;
    background: linear-gradient(90deg, transparent, #25D366, #00E5FF, transparent);
    animation: waEntLineScan 2.8s linear infinite;
}
.wa-ent-pill {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    padding: 5px 14px;
    border-radius: 999px;
    background: rgba(37, 211, 102, 0.11);
    border: 1px solid rgba(37, 211, 102, 0.30);
    color: #5EEAD4;
    font-size: 0.78rem;
    font-weight: 700;
    letter-spacing: 0.2px;
}
.wa-ent-dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: #25D366;
    display: inline-block;
    animation: waEntPulse 1.8s infinite;
}
.wa-ent-title {
    color: #F8FAFC;
    font-size: 1.18rem;
    font-weight: 800;
    margin: 14px 0 6px 0;
    line-height: 1.4;
}
.wa-ent-sub {
    color: #94A3B8;
    font-size: 0.89rem;
    line-height: 1.55;
    margin: 0 auto 14px auto;
    max-width: 410px;
}
.wa-ent-qr-frame {
    display: inline-block;
    background: #FFFFFF;
    padding: 18px;
    border-radius: 18px;
    margin: 6px auto 14px auto;
    box-shadow: 0 14px 36px rgba(0, 0, 0, 0.45), 0 0 0 2px rgba(37, 211, 102, 0.38);
}
.wa-ent-qr-img {
    width: 310px;
    max-width: 100%;
    height: auto;
    display: block;
    image-rendering: pixelated;
    image-rendering: crisp-edges;
}
.wa-ent-orbit {
    position: relative;
    width: 78px;
    height: 78px;
    margin: 16px auto 14px auto;
    display: flex;
    align-items: center;
    justify-content: center;
}
.wa-ent-orbit-ring {
    position: absolute;
    inset: 0;
    border-radius: 50%;
    border: 2.5px solid rgba(37, 211, 102, 0.14);
    border-top-color: #25D366;
    border-right-color: #00E5FF;
    animation: waEntOrbit 1.05s linear infinite;
}
.wa-ent-orbit-core {
    width: 56px;
    height: 56px;
    border-radius: 50%;
    background: linear-gradient(135deg, rgba(37, 211, 102, 0.22), rgba(0, 229, 255, 0.12));
    border: 1px solid rgba(37, 211, 102, 0.42);
    display: flex;
    align-items: center;
    justify-content: center;
    box-shadow: 0 0 22px rgba(37, 211, 102, 0.22);
}
.wa-ent-bar-track {
    width: 100%;
    max-width: 360px;
    height: 6px;
    margin: 14px auto 18px auto;
    border-radius: 999px;
    background: rgba(255, 255, 255, 0.08);
    overflow: hidden;
}
.wa-ent-bar-fill {
    width: 58%;
    height: 100%;
    margin: 0 auto;
    border-radius: 999px;
    background: linear-gradient(90deg, #25D366, #00E5FF, #4ADE80, #25D366);
    background-size: 200% 100%;
    animation: waEntSlideBar 1.6s ease-in-out infinite, waEntShimmer 1.8s linear infinite;
}
.wa-ent-steps {
    display: flex;
    flex-direction: column;
    gap: 8px;
    max-width: 360px;
    margin: 0 auto 14px auto;
    text-align: start;
}
.wa-ent-step {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 9px 12px;
    border-radius: 12px;
    font-size: 0.85rem;
    font-weight: 600;
}
.wa-ent-step-done {
    background: rgba(37, 211, 102, 0.10);
    border: 1px solid rgba(37, 211, 102, 0.28);
    color: #86EFAC;
}
.wa-ent-step-active {
    background: rgba(0, 229, 255, 0.09);
    border: 1px solid rgba(0, 229, 255, 0.34);
    color: #F8FAFC;
}
.wa-ent-step-wait {
    background: rgba(255, 255, 255, 0.03);
    border: 1px solid rgba(255, 255, 255, 0.08);
    color: #64748B;
}
.wa-ent-step-badge {
    width: 22px;
    height: 22px;
    border-radius: 50%;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    font-size: 0.74rem;
    font-weight: 800;
    flex-shrink: 0;
}
.wa-ent-footer {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    padding: 6px 14px;
    border-radius: 999px;
    background: rgba(255, 255, 255, 0.04);
    border: 1px solid rgba(255, 255, 255, 0.09);
    color: #94A3B8;
    font-size: 0.78rem;
    font-weight: 600;
}
</style>"""


def _build_wa_enterprise_qr_html(src: str, is_ar: bool, scan_title: str) -> str:
    dir_attr = "rtl" if is_ar else "ltr"
    pill = "ربط واتساب للأعمال • اتصال مشفّر ومباشر" if is_ar else "WhatsApp Pairing • Encrypted Live Session"
    sub = (
        "افتح واتساب على جوالك ← الأجهزة المرتبطة ← ربط جهاز"
        if is_ar else
        "Open WhatsApp on your phone → Linked Devices → Link a Device"
    )
    footer = (
        "التحقق التلقائي نشط — سيتم الدخول مباشرة فور مسح الباركود"
        if is_ar else
        "Auto-verification active — enters automatically once scanned"
    )
    return (
        f'{_WA_QR_ENTERPRISE_CSS}'
        f'<div class="wa-ent-card" dir="{dir_attr}">'
        f'<div class="wa-ent-pill"><span class="wa-ent-dot"></span><span>{pill}</span></div>'
        f'<div class="wa-ent-title">{html.escape(scan_title)}</div>'
        f'<div class="wa-ent-sub">{sub}</div>'
        f'<div class="wa-ent-qr-frame"><img class="wa-ent-qr-img" src="{src}" /></div>'
        f'<div><span class="wa-ent-footer"><span class="wa-ent-dot"></span><span>{footer}</span></span></div>'
        f'</div>'
    )


def _build_wa_enterprise_linking_html(is_ar: bool) -> str:
    dir_attr = "rtl" if is_ar else "ltr"
    pill = "جاري الربط الآمن الآن" if is_ar else "Establishing Secure Link"
    title = "تم التعرّف على الباركود — جاري الربط الآمن" if is_ar else "QR Recognized — Linking Workspace"
    sub = (
        "تتم الآن مصادقة جلسة الواتساب ومزامنة الحساب للدخول المباشر تلقائياً"
        if is_ar else
        "Authenticating your WhatsApp session and syncing for automatic entry"
    )
    s1 = "تم مسح الباركود والتعرّف عليه" if is_ar else "QR code scanned & verified"
    s2 = "مصادقة الجلسة ومزامنة حساب واتساب" if is_ar else "Authenticating & syncing WhatsApp session"
    s3 = "الدخول المباشر إلى مساحة العمل" if is_ar else "Opening WhatsApp Marketing workspace"
    footer = (
        "اتصال مشفّر بالكامل بين الطرفين • لا يلزم الضغط على أي زر"
        if is_ar else
        "End-to-end encrypted connection • Zero-click auto-entry"
    )
    check_svg = (
        '<svg width="28" height="28" viewBox="0 0 24 24" fill="none">'
        '<path d="M20 6L9 17L4 12" stroke="#25D366" stroke-width="2.7" stroke-linecap="round" stroke-linejoin="round"/>'
        '</svg>'
    )
    lock_svg = (
        '<svg width="13" height="13" viewBox="0 0 24 24" fill="none">'
        '<rect x="5" y="11" width="14" height="10" rx="2" stroke="#25D366" stroke-width="2"/>'
        '<path d="M8 11V7a4 4 0 1 1 8 0v4" stroke="#25D366" stroke-width="2" stroke-linecap="round"/>'
        '</svg>'
    )
    return (
        f'{_WA_QR_ENTERPRISE_CSS}'
        f'<div class="wa-ent-card" dir="{dir_attr}">'
        f'<div class="wa-ent-pill"><span class="wa-ent-dot"></span><span>{pill}</span></div>'
        f'<div class="wa-ent-orbit"><div class="wa-ent-orbit-ring"></div><div class="wa-ent-orbit-core">{check_svg}</div></div>'
        f'<div class="wa-ent-title">{title}</div>'
        f'<div class="wa-ent-sub">{sub}</div>'
        f'<div class="wa-ent-bar-track"><div class="wa-ent-bar-fill"></div></div>'
        f'<div class="wa-ent-steps">'
        f'<div class="wa-ent-step wa-ent-step-done"><span class="wa-ent-step-badge" style="background:#25D366;color:#04120A;">✓</span><span>{s1}</span></div>'
        f'<div class="wa-ent-step wa-ent-step-active"><span class="wa-ent-step-badge" style="background:rgba(0,229,255,0.18);color:#00E5FF;border:1px solid #00E5FF;"><span class="wa-ent-dot"></span></span><span>{s2}</span></div>'
        f'<div class="wa-ent-step wa-ent-step-wait"><span class="wa-ent-step-badge" style="border:1px solid #475569;color:#64748B;">3</span><span>{s3}</span></div>'
        f'</div>'
        f'<div class="wa-ent-footer">{lock_svg}<span>{footer}</span></div>'
        f'</div>'
    )


def _build_wa_enterprise_loading_html(is_ar: bool, reloading: bool = False) -> str:
    dir_attr = "rtl" if is_ar else "ltr"
    if reloading:
        pill = "تحديث تلقائي للرمز" if is_ar else "Auto-Refreshing Code"
        title = "جاري تجديد رمز الباركود الآمن..." if is_ar else "Refreshing Secure QR Code..."
        sub = "انتهت صلاحية الرمز السابق، يتم توليد رمز جديد تلقائياً الآن" if is_ar else "Previous code expired — generating a fresh pairing code automatically"
    else:
        pill = "تهيئة الجلسة الآمنة" if is_ar else "Initializing Secure Session"
        title = "جاري تحضير رمز الباركود من واتساب..." if is_ar else "Preparing WhatsApp Pairing Code..."
        sub = "يتم الآن تجهيز الاتصال المشفّر وعرض الباركود تلقائياً" if is_ar else "Establishing encrypted session and loading QR code automatically"
    qr_svg = (
        '<svg width="26" height="26" viewBox="0 0 24 24" fill="none">'
        '<rect x="3" y="3" width="7" height="7" rx="1.5" stroke="#25D366" stroke-width="2"/>'
        '<rect x="14" y="3" width="7" height="7" rx="1.5" stroke="#25D366" stroke-width="2"/>'
        '<rect x="3" y="14" width="7" height="7" rx="1.5" stroke="#25D366" stroke-width="2"/>'
        '<path d="M14 14h3v3h-3zM18 18h3v3h-3zM18 14h3v2h-3zM14 19h2v2h-2z" fill="#00E5FF"/>'
        '</svg>'
    )
    return (
        f'{_WA_QR_ENTERPRISE_CSS}'
        f'<div class="wa-ent-card" dir="{dir_attr}">'
        f'<div class="wa-ent-pill"><span class="wa-ent-dot"></span><span>{pill}</span></div>'
        f'<div class="wa-ent-orbit"><div class="wa-ent-orbit-ring"></div><div class="wa-ent-orbit-core">{qr_svg}</div></div>'
        f'<div class="wa-ent-title">{title}</div>'
        f'<div class="wa-ent-sub">{sub}</div>'
        f'<div class="wa-ent-bar-track"><div class="wa-ent-bar-fill"></div></div>'
        f'</div>'
    )


def _render_wa_qr_auto_connect_body(mode_key: str, mode_name: str, is_ar: bool, lbl: dict) -> None:
    """Render WhatsApp QR code and auto-verify/enter WhatsApp immediately once linked."""
    svc = st.session_state.get("wa_service")
    drv = getattr(svc, "driver", None) if svc else None
    if not svc or not drv:
        st.session_state.pop("_wa_qr_poll_cache", None)
        st.rerun(scope="app")
        return

    drv_token = getattr(drv, "session_id", None) or id(drv)
    cache = st.session_state.get("_wa_qr_poll_cache") or {}
    if cache.get("drv_token") != drv_token:
        cache = {
            "drv_token": drv_token,
            "ref": "",
            "raw_hash": "",
            "b64": "",
            "had_qr": False,
            "start_ts": time.time(),
        }

    has_cached_img = bool(cache.get("b64"))
    poll = svc.get_qr_poll_state(
        cached_ref=cache.get("ref", "") if has_cached_img else "",
        cached_raw_hash=cache.get("raw_hash", "") if has_cached_img else "",
    )
    qr_state = poll.get("qr_state", "loading")

    if qr_state == "connected":
        if svc.get_status() == "Connected":
            st.session_state.pop("_wa_qr_poll_cache", None)
            if st.session_state.get("_wa_verify_tracked_token") != drv_token:
                st.session_state["_wa_verify_tracked_token"] = drv_token
                try:
                    track_current_action(
                        "whatsapp_verify",
                        summary_ar="التحقق التلقائي من اتصال الواتساب: متصل ✅",
                        summary_en="Auto-verified WhatsApp connection: connected",
                        target="اتصال الواتساب",
                        details={"connected": True, "auto": True, "mode": mode_name},
                        page_override="whatsapp_marketing",
                    )
                except Exception:
                    pass
            _conn_banner = (
                "تم ربط الواتساب بنجاح — جاري الدخول إلى البرنامج"
                if is_ar else
                "WhatsApp linked successfully — Welcome!"
            )
            flash_toast(_conn_banner, "success")
            st.session_state["_wa_just_connected_toast"] = True
            st.rerun(scope="app")
            return
        qr_state = "linking"

    if qr_state == "disconnected":
        st.session_state.pop("_wa_qr_poll_cache", None)
        st.rerun(scope="app")
        return

    scan_title = lbl.get('wa_scan_msg', "امسح الكود باستخدام الواتساب في جوالك" if is_ar else "Scan with WhatsApp on your phone")

    if qr_state in ("qr", "qr_fallback"):
        cache["had_qr"] = True
        if qr_state == "qr" and not poll.get("unchanged"):
            cache["ref"] = poll.get("ref", "")
            cache["raw_hash"] = poll.get("raw_hash", "")
            if poll.get("b64"):
                cache["b64"] = poll["b64"]
        elif qr_state == "qr_fallback":
            try:
                from selenium.webdriver.common.by import By
                elems = drv.find_elements(
                    By.XPATH,
                    '//canvas | //div[@data-ref] | //div[contains(@data-testid, "qr")] | //*[contains(@aria-label, "QR")] | //*[contains(@aria-label, "Scan")]'
                )
                for elem in elems:
                    b64_str = elem.screenshot_as_base64
                    if b64_str and len(b64_str) > 100:
                        cache["b64"] = b64_str
                        break
            except Exception:
                pass
        st.session_state["_wa_qr_poll_cache"] = cache

        qr_b64 = cache.get("b64", "")
        if qr_b64:
            src = qr_b64 if qr_b64.startswith("data:") else f"data:image/png;base64,{qr_b64}"
            st.markdown(_build_wa_enterprise_qr_html(src, is_ar, scan_title), unsafe_allow_html=True)
        else:
            st.markdown(_build_wa_enterprise_loading_html(is_ar, reloading=False), unsafe_allow_html=True)
    elif qr_state == "linking" or (cache.get("had_qr") and qr_state in ("preparing", "loading")):
        st.session_state["_wa_qr_poll_cache"] = cache
        st.markdown(_build_wa_enterprise_linking_html(is_ar), unsafe_allow_html=True)
    elif qr_state == "reloading":
        st.session_state["_wa_qr_poll_cache"] = cache
        st.markdown(_build_wa_enterprise_loading_html(is_ar, reloading=True), unsafe_allow_html=True)
    else:
        st.session_state["_wa_qr_poll_cache"] = cache
        st.markdown(_build_wa_enterprise_loading_html(is_ar, reloading=False), unsafe_allow_html=True)
        if (time.time() - float(cache.get("start_ts") or 0)) > 8:
            diag_b64 = svc.get_diagnostic_screenshot()
            if diag_b64:
                d_src = diag_b64 if diag_b64.startswith("data:") else f"data:image/png;base64,{diag_b64}"
                with st.expander("📸 " + ("لقطة شاشة تشخيصية من المتصفح" if is_ar else "Diagnostic Browser Screenshot"), expanded=False):
                    st.image(d_src, caption="Browser Screen State", use_container_width=True)

    _, c_refresh, _ = st.columns([1, 2, 1])
    with c_refresh:
        st.button(
            lbl['refresh_qr'],
            width='stretch',
            key=f"{mode_key}_refresh_qr",
            on_click=_on_wa_qr_refresh_click,
            args=(mode_name,),
        )


@st.fragment(run_every=1.5)
def _wa_qr_auto_connect_fragment_emp(is_ar: bool, lbl: dict) -> None:
    _render_wa_qr_auto_connect_body("emp", "customers", is_ar, lbl)


@st.fragment(run_every=1.5)
def _wa_qr_auto_connect_fragment_mkt(is_ar: bool, lbl: dict) -> None:
    _render_wa_qr_auto_connect_body("mkt", "marketing", is_ar, lbl)


def render_whatsapp_page():
    from src.services.whatsapp_service import WhatsAppService, wa_session_id_for, parse_safety_pause
    from src.services.wa_worker_manager import WAWorkerManager
    from src.core.translation import TranslationManager
    lang = st.session_state.get('lang', 'ar')
    is_ar = lang == 'ar'
    is_cloud = "/mount/" in __file__
    is_mobile_app = _detect_mobile_wa_mode()
    if is_mobile_app:
        try:
            _refresh_mobile_wa_attachment_registry()
        except Exception as _att_refresh_err:
            print(f"[mobile_wa] attachment registry refresh failed: {_att_refresh_err}")

    # ── تهيئة TranslationManager ──
    if 'tm' not in st.session_state:
        try:
            st.session_state.tm = TranslationManager()
        except Exception as e:
            print(f"[ERROR] Failed to init TranslationManager: {e}")
            st.session_state.tm = None

    # ── مدير العامل الخلفي ──
    if 'wa_worker_mgr' not in st.session_state:
        st.session_state.wa_worker_mgr = WAWorkerManager()
    mgr: WAWorkerManager = st.session_state.wa_worker_mgr

    # ── ⏸️ استراحة أمان مؤقتة (بدل التوقف النهائي عند حدود الأمان) ──────────
    # عند تجاوز حد اليوم/نسبة الفشل/تتابع الأرقام غير الصالحة، تُرجع الخدمة
    # إشارة SAFETY_PAUSE بدل 🛑: لا يُحسب الرقم الحالي فشلاً ولا يتقدم مؤشر
    # الحملة، بل عدّاد تنازلي للاستراحة ثم استئناف تلقائي من نفس الرقم.
    # التوقف النهائي الوحيد يبقى عند انتهاء القائمة (آخر رقم) أو ضغط زر الإيقاف.
    def _wa_parse_safety_pause(msg):
        try:
            return parse_safety_pause(msg)
        except Exception:
            return None

    def _wa_safety_pause_countdown(pause_kind, pause_secs, reason, running_key):
        """عدّاد تنازلي لاستراحة الأمان. يُرجع True عند اكتمالها، False إذا أوقف المستخدم."""
        _labels = {
            "daily_limit": ("الحد اليومي — استراحة حتى اليوم التالي", "Daily limit — break until next day"),
            "failure_rate": ("نسبة أرقام غير مسجلة مرتفعة", "High unregistered-number rate"),
            "invalid_sequential": ("أرقام غير صالحة متتالية", "Too many invalid numbers in a row"),
        }
        _kind_ar, _kind_en = _labels.get(pause_kind, ("استراحة أمان", "Safety break"))
        _kind_label = _kind_ar if is_ar else _kind_en
        _title = (f"⏸️ استراحة أمان مؤقتة ({_kind_label}) — سيستأنف الإرسال تلقائياً من نفس الرقم"
                  if is_ar else
                  f"⏸️ Safety break ({_kind_label}) — sending will auto-resume from the same number")
        _note = ("🛡️ الحملة لم تتوقف — هذه استراحة حماية من الحظر فقط، والتوقف النهائي عند آخر رقم"
                 if is_ar else
                 "🛡️ Campaign not stopped — this is only an anti-ban break; it ends only after the last number")
        timer_ph = st.empty()
        for rem in range(int(pause_secs), 0, -1):
            if not st.session_state.get(running_key, False):
                timer_ph.empty()
                return False
            _h, _rem2 = divmod(rem, 3600)
            _m, _s = divmod(_rem2, 60)
            if _h:
                _clock = f"{_h}:{_m:02d}:{_s:02d}"
            elif _m:
                _clock = f"{_m:02d}:{_s:02d}"
            else:
                _clock = f"{_s} ثانية" if is_ar else f"{_s} sec"
            timer_ph.markdown(f"""
            <div style="background: rgba(255,165,0,0.06); border: 1.5px solid rgba(255,165,0,0.45); border-radius: 16px; padding: 20px; text-align: center; margin: 15px 0; box-shadow: 0 0 25px rgba(255,165,0,0.15);">
                <div style="color: #FFA500; font-size: 1.15rem; font-weight: 700; margin-bottom: 8px;">{_title}</div>
                <div style="font-size: 2.6rem; font-weight: 800; color: #FFFFFF; font-family: 'Courier New', monospace; letter-spacing: 2px;">{_clock}</div>
                <div style="color: #FFD28A; font-size: 0.92rem; margin-top: 8px;">{reason}</div>
                <div style="color: #bbb; font-size: 0.85rem; margin-top: 10px; border-top: 1px solid rgba(255,165,0,0.25); padding-top: 8px;">{_note}</div>
            </div>
            """, unsafe_allow_html=True)
            time.sleep(1)
        timer_ph.empty()
        return True

    # للوضع القديم (المتزامن) نبقيه للتوافق
    # 🛡️ خدمة مستقلة لكل مستخدم (بروفايل/باركود خاص) + تبديل تلقائي عند تغير المستخدم
    # 🛡️ لا نُنشئ خدمة جديدة إذا كان هناك driver نشط — ذلك يُفقد الاتصال
    st.session_state.wa_service = ensure_wa_service()
    if not getattr(st.session_state.wa_service, 'driver', None):
        # لا يوجد driver نشط — نتحقق من توافق الـ API فقط
        try:
            import inspect
            sig = inspect.signature(st.session_state.wa_service.send_message)
            if 'attachment_path' not in sig.parameters:
                st.session_state.wa_service = ensure_wa_service()
        except Exception:
            st.session_state.wa_service = ensure_wa_service()
    # إذا كان driver نشطاً → نُبقي الكائن كما هو بدون أي تعديل

    if 'wa_logs' not in st.session_state: st.session_state.wa_logs = []
    if 'wa_running' not in st.session_state: st.session_state.wa_running = False
    if 'wa_idx' not in st.session_state: st.session_state.wa_idx = 0
    if 'wa_data' not in st.session_state: st.session_state.wa_data = None
    if 'wa_history' not in st.session_state: st.session_state.wa_history = load_wa_history()
    if 'wa_review_targets' not in st.session_state: st.session_state.wa_review_targets = []
    if 'wa_from_worker_db' not in st.session_state: st.session_state.wa_from_worker_db = False
    if 'wa_messages' not in st.session_state: st.session_state.wa_messages = [""]
    if 'wa_emp_targets' not in st.session_state: st.session_state.wa_emp_targets = []
    if 'wa_emp_running' not in st.session_state: st.session_state.wa_emp_running = False
    if 'wa_emp_idx' not in st.session_state: st.session_state.wa_emp_idx = 0

    # Handle 1-tap direct import from Dashboard / Search / Matching ("إرسال مباشر لواتساب ماركتنج")
    _direct_wa_df = st.session_state.pop("_wa_direct_import_df", None)
    _direct_wa_src = st.session_state.pop("_wa_direct_import_source", "")
    if _direct_wa_df is not None and not getattr(_direct_wa_df, "empty", True):
        _direct_targets = _worker_df_to_wa_targets(_direct_wa_df, st.session_state.wa_history)
        if _direct_targets:
            st.session_state.wa_review_targets = _direct_targets
            st.session_state.wa_data = _direct_wa_df
            st.session_state.wa_from_worker_db = True
            st.session_state.wa_done = False
            st.session_state.wa_running = False
            st.session_state.wa_mode_selection = (
                "📱 واتساب ماركتنج (2026)" if is_ar else "📱 WhatsApp Marketing (2026)"
            )
            st.session_state["_wa_direct_import_banner"] = (
                f"✅ تم نقل {len(_direct_targets)} رقم مباشرة من ({_direct_wa_src or 'اللوحة الرئيسية'}) إلى قائمة الإرسال — جاهز للإرسال الآن!"
                if is_ar else
                f"✅ Loaded {len(_direct_targets)} contacts directly from ({_direct_wa_src or 'Dashboard'}) — ready to send!"
            )

    if st.session_state.get("_wa_direct_import_banner"):
        st.success(st.session_state.pop("_wa_direct_import_banner"))

    st.markdown('<div class="programmer-signature-neon">By: Alsaeed Alwazzan</div>', unsafe_allow_html=True)
    st.caption("build b1016-mobile-wa")

    # === Bilingual Labels ===
    lbl = {
        'connected': "✅ متصل! جاهز للإرسال" if is_ar else "✅ Connected! Ready to send",
        'awaiting': "⚠️ الباركود جاهز، امسح من واتساب" if is_ar else "⚠️ QR Ready, scan from WhatsApp",
        'loading': "⏳ جاري التحميل..." if is_ar else "⏳ Loading...",
        'stopped': "❌ المحرك متوقف" if is_ar else "❌ Engine Stopped",
        'start_engine': "🔄 تشغيل المحرك" if is_ar else "🔄 Start Engine",
        'full_reset': "🗑️ إعادة تعيين" if is_ar else "🗑️ Full Reset",
        'starting': "جاري التشغيل... (30 ثانية)" if is_ar else "Starting... (30 sec)",
        'resetting': "جاري المسح والإعادة..." if is_ar else "Resetting...",
        'refresh_qr': "🔄 تحديث الباركود" if is_ar else "🔄 Refresh QR",
        'connected_ok': "🎉 تم الاتصال بنجاح!" if is_ar else "🎉 Connected successfully!",
        'qr_loading': "⏳ جاري توليد الباركود..." if is_ar else "⏳ Generating QR...",
        'tab_manual': "🔢 أرقام يدوية" if is_ar else "🔢 Manual Numbers",
        'tab_excel': "📊 ملف إكسل" if is_ar else "📊 Excel File",
        'tab_db_search': "🔍 بحث في قاعدة بيانات العمال" if is_ar else "🔍 Search Workers Database",
        'paste_numbers': "ألصق الأرقام هنا" if is_ar else "Paste numbers here",
        'ready_count': "جاهز لـ {} رقم" if is_ar else "Ready for {} numbers",
        'upload_excel': "ارفع ملف الإكسل" if is_ar else "Upload Excel file",
        'loaded_count': "تم تحميل {} عامل ✅" if is_ar else "Loaded {} workers ✅",
        'delete_file': "🗑️ حذف الملف" if is_ar else "🗑️ Delete File",
        'msg_label': "اكتب رسالتك" if is_ar else "Write your message",
        'attach': "📎 إرفاق ملف (اختياري)" if is_ar else "📎 Attach file (optional)",
        'attached': "📎 مرفق: {} ({} KB)" if is_ar else "📎 Attached: {} ({} KB)",
        'delay': "مهلة الإرسال (ثانية)" if is_ar else "Send delay (seconds)",
        'stop': "🛑 إيقاف" if is_ar else "🛑 Stop",
        'sent_done': "تم الإرسال ✅" if is_ar else "Sent ✅",
        'send': "📨 إرسال ({})" if is_ar else "📨 Send ({})",
        'sending': "⏳ إرسال إلى: {} ({})..." if is_ar else "⏳ Sending to: {} ({})...",
        'log_title': "#### 📄 سجل الإرسال" if is_ar else "#### 📄 Send Log",
        'delete_log': "🗑️ مسح السجل" if is_ar else "🗑️ Clear Log",
        'diag': "🛠️ أدوات التشخيص" if is_ar else "🛠️ Diagnostics",
        'screenshot': "📸 لقطة شاشة" if is_ar else "📸 Screenshot",
        'batch_size': "استراحة بعد (عدد الرسائل)" if is_ar else "Pause after (messages)",
        'batch_delay': "مدة الاستراحة (دقائق)" if is_ar else "Pause duration (minutes)",
        'pausing': "⏳ استراحة مؤقتة... متبقي: {}" if is_ar else "⏳ Pausing... remaining: {}",
        'next_msg_in': "⏳ الرسالة القادمة خلال: {}" if is_ar else "⏳ Next message in: {}",
        'settings_title': "#### ⚙️ إعدادات الإرسال" if is_ar else "#### ⚙️ Sending Settings",
        'batch_help': "0 = بدون استراحة" if is_ar else "0 = No pause",
        'sent_count': "تم إرسال" if is_ar else "Sent",
        'remaining_count': "متبقي" if is_ar else "Remaining",
        'review_section': "📋 مراجعة قائمة الأرقام" if is_ar else "📋 Review Numbers List",
        'col_name': "الاسم" if is_ar else "Name",
        'col_phone': "الجوال" if is_ar else "Phone",
        'col_status': "أرسل؟" if is_ar else "Sent?",
        'col_action': "حذف" if is_ar else "Delete",
        'total_pending': "بانتظار الإرسال: {}" if is_ar else "Pending: {}",
        'total_ready': "الإجمالي الجاهز: {}" if is_ar else "Total Ready: {}",
        'uncheck_all': "🔄 إرجاع الكل لقائمة الإرسال" if is_ar else "🔄 Return all to Sending List",
        'dups_removed': "⚠️ تم حذف {} رقم مكرر من القائمة" if is_ar else "⚠️ Removed {} duplicate numbers",
        'add_msg': "+ إضافة رسالة" if is_ar else "+ Add Message",
        'msg_num': "رسالة {}" if is_ar else "Message {}",
        'remove_msg': "🗑️" if is_ar else "🗑️",
        'smart_msg': "🤖 تفعيل الرسائل الذكية (AI)" if is_ar else "🤖 Enable Smart Messages (AI)",
        'smart_msg_help': "سيتم إنشاء رسائل تلقائية بأسلوب مختلف لكل عميل لتجنب الحظر." if is_ar else "Generates unique variations for each message to avoid ban.",
        'job_title_label': "اسم الوظيفة (اختياري)" if is_ar else "Job Title (Optional)",
        'job_title_placeholder': "مثال: Driver, Nurse..." if is_ar else "e.g. Driver, Nurse...",
        'wa_templates_title': t('wa_templates_title', lang),
        'wa_save_as_template': t('wa_save_as_template', lang),
        'wa_template_name': t('wa_template_name', lang),
        'wa_manage_templates': t('wa_manage_templates', lang),
        'wa_use_template': t('wa_use_template', lang),
        'wa_delete_template': t('wa_delete_template', lang),
        'wa_placeholders_guide': t('wa_placeholders_guide', lang),
        'wa_scan_msg': t('wa_scan_msg', lang),
    }

    # === Mode Selection ===
    _wa_cur_user = st.session_state.get("user") or {}
    _wa_cur_role = _wa_cur_user.get("role") if isinstance(_wa_cur_user, dict) else None
    _wa_cur_perms = (_wa_cur_user.get("permissions") or []) if isinstance(_wa_cur_user, dict) else []
    _wa_can_all = (_wa_cur_role == "admin") or ("all" in _wa_cur_perms)
    _allow_wa_marketing = _wa_can_all or ("whatsapp_marketing" in _wa_cur_perms)
    _allow_wa_employers = _wa_can_all or ("whatsapp_employers" in _wa_cur_perms)

    _lbl_wa_marketing = "📱 واتساب ماركتنج (2026)" if is_ar else "📱 WhatsApp Marketing (2026)"
    _lbl_wa_employers = "🏢 واتساب للعملاء" if is_ar else "🏢 WhatsApp for Employers"
    _available_wa_modes = []
    if _allow_wa_marketing:
        _available_wa_modes.append(_lbl_wa_marketing)
    if _allow_wa_employers:
        _available_wa_modes.append(_lbl_wa_employers)

    if not _available_wa_modes:
        st.error("🔒 لا تملك صلاحية الوصول لهذه الصفحة" if is_ar else "🔒 Access Denied")
        return

    if st.session_state.get("wa_mode_selection") not in _available_wa_modes:
        st.session_state["wa_mode_selection"] = _available_wa_modes[0]

    wa_mode = st.radio(
        "اختر الوضع" if is_ar else "Select Mode",
        _available_wa_modes,
        horizontal=True,
        key="wa_mode_selection"
    )

    if wa_mode == _lbl_wa_employers:
        # === WhatsApp Marketing for Employers (from Bengali Supply) ===
        st.markdown(f'### 🏢 {"واتساب ماركتنج للعملاء" if is_ar else "WhatsApp Marketing for Employers"}')

        # ──────────────────────────────────────────────────────────────
        # 🔌 قسم الاتصال والباركود (على الجوال: ربط تلقائي بواتساب الهاتف بدون باركود!)
        # ──────────────────────────────────────────────────────────────
        st.markdown("---")
        st.markdown(f"#### 📡 {'حالة الاتصال' if is_ar else 'Connection Status'}")

        if is_mobile_app:
            emp_mobile_wa_pkg = _render_mobile_wa_connection_panel(is_ar, "emp")
            status_emp = "Connected"
        else:
            emp_mobile_wa_pkg = ""
            status_emp = st.session_state.wa_service.get_status()
            ec1, ec2, ec3 = st.columns([2, 1, 1])
            with ec1:
                if   status_emp == "Connected":     st.success(lbl['connected'])
                elif status_emp == "Awaiting Login": st.warning(lbl['awaiting'])
                elif status_emp == "Loading...":     st.info(lbl['loading'])
                else:
                    st.error(lbl['stopped'])
                    if getattr(st.session_state.wa_service, 'last_error', ''):
                        with st.expander("🔍 " + ("تفاصيل الخطأ" if is_ar else "Error Details"), expanded=True):
                            st.code(st.session_state.wa_service.last_error, language=None)
            with ec2:
                if st.button(lbl['start_engine'], type="primary", width='stretch', key="emp_start_engine"):
                    with st.spinner(lbl['starting']):
                        for _qk in ("_wa_qr_poll_cache", "_wa_just_connected_toast", "_wa_verify_tracked_token"):
                            st.session_state.pop(_qk, None)
                        # خدمة المستخدم الحالي (تُنشأ ببروفايله الخاص عند الحاجة)
                        st.session_state.wa_service = ensure_wa_service()
                        if hasattr(st.session_state.wa_service, 'close'):
                            try: st.session_state.wa_service.close()
                            except Exception: pass
                        ok, msg = st.session_state.wa_service.start_driver(headless=True, force_clean=False)
                        try:
                            track_current_action(
                                "whatsapp_start_engine",
                                summary_ar=f"{'تشغيل محرك الواتساب' if ok else 'فشل تشغيل محرك الواتساب'}: {msg}",
                                summary_en=f"{'Started WhatsApp engine' if ok else 'Failed to start WhatsApp engine'}: {msg}",
                                target="محرك الواتساب",
                                details={"ok": bool(ok), "message": str(msg)[:200], "mode": "customers"},
                                page_override="whatsapp_marketing",
                            )
                        except Exception:
                            pass
                        if ok:
                            st.toast(f"✅ {msg}")
                            st.rerun()
                        else:
                            st.error(f"❌ {msg}")
            with ec3:
                if st.button(lbl['full_reset'], width='stretch', key="emp_full_reset",
                             help="سيتم مسح بيانات تسجيل الدخول بالكامل. ستحتاج لمسح الباركود مرة أخرى." if is_ar else "This will clear all login data. You'll need to scan the QR again."):
                    with st.spinner(lbl['resetting']):
                        for _qk in ("_wa_qr_poll_cache", "_wa_just_connected_toast", "_wa_verify_tracked_token"):
                            st.session_state.pop(_qk, None)
                        # خدمة المستخدم الحالي (تُنشأ ببروفايله الخاص عند الحاجة)
                        st.session_state.wa_service = ensure_wa_service()
                        if hasattr(st.session_state.wa_service, 'close'):
                            try: st.session_state.wa_service.close()
                            except Exception: pass
                        ok, msg = st.session_state.wa_service.start_driver(headless=True, force_clean=True)
                        try:
                            track_current_action(
                                "whatsapp_reset_engine",
                                summary_ar=f"إعادة تهيئة محرك الواتساب (مسح بيانات الدخول): {msg}",
                                summary_en=f"Reset WhatsApp engine (cleared login data): {msg}",
                                target="محرك الواتساب",
                                details={"ok": bool(ok), "message": str(msg)[:200], "mode": "customers"},
                                page_override="whatsapp_marketing",
                            )
                        except Exception:
                            pass
                        if ok:
                            flash_toast(
                                msg or ("تم مسح بيانات الدخول بنجاح" if is_ar else "Login data cleared successfully"),
                                "success",
                            )
                            st.rerun()
                        else:
                            st.error(f"❌ {msg}")

        # ── QR Code (Desktop PC only — automatic verification on link) ──
        if (not is_mobile_app) and (status_emp in ["Awaiting Login", "Loading..."]) and st.session_state.wa_service and st.session_state.wa_service.driver:
            _wa_qr_auto_connect_fragment_emp(is_ar, lbl)

        if status_emp == "Connected" and st.session_state.pop("_wa_just_connected_toast", False):
            _pending_toast = pop_flash_toast()
            if _pending_toast:
                st.toast(_pending_toast[0])

        # ── إذا لم يتصل، أوقف ولا تكمل (إلا إذا كان الإرسال جاري بالفعل) ──
        if status_emp != "Connected" and not st.session_state.get('wa_emp_running', False):
            st.info("💡 " + ("قم بتشغيل المحرك ومسح الباركود أولاً للبدء بالإرسال." if is_ar else "Start the engine and scan the QR code first to begin sending."))
            st.markdown("---")
            return

        st.markdown("---")
        # ──────────────────────────────────────────────────────────────
        # 🛡️ شريط الأمان وإحصائيات اليوم وزر فك القفل
        # ──────────────────────────────────────────────────────────────
        sec_c1, sec_c2 = st.columns([3, 1])
        with sec_c1:
            stats = st.session_state.wa_service.get_daily_stats() if st.session_state.wa_service else {}
            ok_cnt = stats.get('sent_ok', 0)
            fail_cnt = stats.get('sent_fail', 0)
            inval_cnt = stats.get('invalid_numbers', 0)
            st.markdown(
                f'<div style="background: rgba(0,255,136,0.06); padding: 10px 15px; border-radius: 10px; border: 1px solid rgba(0,255,136,0.2); font-size: 0.9rem;">'
                f'🛡️ <b>{"درع الحماية من الحظر" if is_ar else "Anti-Ban Shield"}:</b> '
                f'{"تم إرسال اليوم" if is_ar else "Today Sent"}: <span style="color:#00FF88; font-weight:bold;">{ok_cnt}</span> | '
                f'{"محاولات فاشلة" if is_ar else "Failed"}: <span style="color:#FF6B6B; font-weight:bold;">{fail_cnt}</span> | '
                f'{"أرقام غير صالحة" if is_ar else "Invalid"}: <span style="color:#FFA500; font-weight:bold;">{inval_cnt}</span>'
                f'</div>',
                unsafe_allow_html=True
            )
        with sec_c2:
            if st.button("🔄 " + ("تصفير العداد / فك القفل" if is_ar else "Reset Counter"), key="emp_unblock_btn", help="تصفير عداد الأخطاء وفك أي قفل أمان مؤقت"):
                if st.session_state.wa_service:
                    st.session_state.wa_service.reset_daily_stats()
                    try:
                        track_current_action(
                            "whatsapp_reset_counter",
                            summary_ar="تصفير عداد الأخطاء وفك قفل الحماية (العملاء)",
                            summary_en="Reset anti-ban counter and unlocked safety (customers)",
                            target="عداد الحماية",
                            details={"mode": "customers"},
                            page_override="whatsapp_marketing",
                        )
                    except Exception:
                        pass
                    st.toast("✅ " + ("تم فك قفل الأمان وتصفير العداد بنجاح" if is_ar else "Anti-ban counters reset successfully!"))
                    st.rerun()

        st.markdown("---")

        # ──────────────────────────────────────────────────────────────
        # 1. اختيار مصدر البيانات وإدارتها (محفوظة في st.session_state)
        # ──────────────────────────────────────────────────────────────
        st.markdown(f"#### {'مصدر أرقام العملاء' if is_ar else 'Customer Data Source'}")
        data_source = st.radio(
            "اختر مصدر البيانات" if is_ar else "Select Data Source",
            ["استيراد ملف Excel" if is_ar else "Import Excel File",
             "بحث في قاعدة بيانات العملاء" if is_ar else "Search in Customer Database",
             "إدخال أرقام يدوياً" if is_ar else "Enter Numbers Manually"],
            horizontal=True,
            key="wa_emp_data_source"
        )

        if data_source == ("استيراد ملف Excel" if is_ar else "Import Excel File"):
            uploaded_file = st.file_uploader(
                "ارفع ملف Excel" if is_ar else "Upload Excel file",
                type=['xlsx', 'xls'],
                key="wa_emp_excel_uploader"
            )
            if uploaded_file:
                try:
                    df = pd.read_excel(uploaded_file)
                    st.success(f"✅ {'تم قراءة الملف بنجاح' if is_ar else 'File loaded successfully'}: {len(df)} {'صف' if is_ar else 'rows'}")
                    
                    ec_c1, ec_c2 = st.columns(2)
                    with ec_c1:
                        name_col = st.selectbox("عمود الاسم" if is_ar else "Name column", df.columns.tolist(), key="wa_emp_name_col")
                    with ec_c2:
                        phone_col = st.selectbox("عمود رقم الجوال" if is_ar else "Phone column", df.columns.tolist(), key="wa_emp_phone_col")

                    if st.button("📥 " + ("استخراج وحفظ قائمة العملاء" if is_ar else "Extract & Load Customers"), type="primary", key="btn_extract_emp_excel"):
                        _xl_cols = list(df.columns)
                        _xl_comp_c = _find_df_col(_xl_cols, ["شركة", "شركه", "مؤسسة", "مؤسسه", "مؤسس", "company", "establishment", "منشأة", "منشاة", "كوفي"])
                        _xl_resp_c = _find_df_col(_xl_cols, ["مسؤول", "مسئول", "responsible", "manager", "مدير"])
                        extracted = []
                        seen_phones = set()
                        for _, row in df.iterrows():
                            raw_name = str(row[name_col]).strip() if pd.notna(row[name_col]) else ""
                            raw_comp = str(row[_xl_comp_c]).strip() if _xl_comp_c and pd.notna(row[_xl_comp_c]) else ""
                            raw_resp = str(row[_xl_resp_c]).strip() if _xl_resp_c and pd.notna(row[_xl_resp_c]) else ""
                            c_name = _resolve_emp_greeting_name(
                                company=raw_comp,
                                responsible=raw_resp,
                                name=raw_name,
                                is_ar=is_ar,
                            )
                            raw_p = str(row[phone_col]).strip() if pd.notna(row[phone_col]) else ""
                            cands = split_phone_numbers(raw_p)
                            c_phone = _format_whatsapp_phone(cands[0] if cands else "".join(filter(str.isdigit, raw_p)))
                            c_digits = "".join(filter(str.isdigit, c_phone))
                            if c_digits and len(c_digits) >= 8 and c_phone not in seen_phones:
                                seen_phones.add(c_phone)
                                t_obj = {
                                    'name': c_name,
                                    'company': raw_comp if raw_comp.lower() != 'nan' else '',
                                    'responsible': raw_resp if raw_resp.lower() != 'nan' else '',
                                    'phone': c_phone,
                                    'is_sent': False,
                                }
                                if len(cands) > 1:
                                    t_obj['_alt_phones'] = [_format_whatsapp_phone(c) for c in cands[1:]]
                                extracted.append(t_obj)
                        st.session_state.wa_emp_targets = extracted
                        try:
                            track_current_action(
                                "whatsapp_load_targets",
                                summary_ar=f"تحميل قائمة عملاء من Excel ({uploaded_file.name}): {len(extracted)} عميل من {len(df)} صف",
                                summary_en=f"Loaded customer list from Excel ({uploaded_file.name}): {len(extracted)} clients from {len(df)} rows",
                                target=f"{uploaded_file.name} — {len(extracted)} عميل",
                                details={"source": "excel", "filename": uploaded_file.name, "rows": len(df), "loaded": len(extracted), "sample": [f"{e.get('name', '')} — {e.get('phone', '')}" for e in extracted[:5]]},
                                page_override="whatsapp_marketing",
                            )
                        except Exception:
                            pass
                        st.toast(f"✅ تم استخراج {len(extracted)} عميل بنجاح")
                        st.rerun()
                except Exception as ex:
                    st.error(f"❌ {'خطأ في قراءة ملف الإكسل' if is_ar else 'Error reading Excel file'}: {str(ex)}")

        elif data_source == ("بحث في قاعدة بيانات العملاء" if is_ar else "Search in Customer Database"):
            from src.data.bengali_manager import BengaliDataManager
            from src.core.search import SmartSearchEngine

            _cust_overrides = st.session_state.get("wa_cust_phone_overrides", {}) or {}
            _cust_name_overrides = st.session_state.get("wa_cust_name_overrides", {}) or {}
            _cust_extra_splits = st.session_state.get("wa_cust_extra_records", {}) or {}
            _cust_deleted_uids = st.session_state.get("wa_cust_deleted_uids", set()) or set()
            if not isinstance(_cust_deleted_uids, set):
                _cust_deleted_uids = set(_cust_deleted_uids)

            # ── جلب البيانات من المصدرين ──────────────────────────────
            all_sys_records = []  # list of dicts with uid, raw_phone, phone, phone_status, phone_candidates, ...

            # 1) طلبات العملاء (Google Sheet) - مع المزيد من الحقول
            try:
                if hasattr(st.session_state, 'db') and st.session_state.db:
                    cust_df = st.session_state.db.fetch_customer_requests()
                    if cust_df is not None and not cust_df.empty:
                        cols = cust_df.columns.tolist()
                        def _find_col(keywords):
                            for kw in keywords:
                                for c in cols:
                                    if kw.lower() in str(c).lower():
                                        return c
                            return None
                        company_c = _find_col(["شركة", "شركه", "مؤسسة", "مؤسسه", "مؤسس", "company", "establishment", "منشأة", "منشاة", "كوفي", "مقهى", "كافيه", "مطعم"])
                        responsible_c = _find_col(["مسؤول", "مسئول", "responsible", "manager", "مدير"])
                        name_c  = _find_col(["شركة", "شركه", "مؤسسة", "مؤسسه", "مؤسس", "company", "اسم", "name", "عميل"])
                        phone_c = _find_col(["جوال", "موبايل", "تليفون", "هاتف", "phone", "mobile"])
                        city_c  = _find_col(["مدينة", "city", "منطقة", "location"])
                        job_c   = _find_col(["وظيفة", "مهنة", "طلب", "job", "category", "profession"])
                        nationality_c = _find_col(["جنسي", "nationality"])
                        salary_c = _find_col(["راتب", "salary"])
                        nature_c = _find_col(["طبيعة", "nature"])

                        for row_idx_gs, row in cust_df.iterrows():
                            r_name  = str(row[name_c]).strip()  if name_c  and pd.notna(row[name_c])  else ""
                            r_phone = str(row[phone_c]).strip() if phone_c and pd.notna(row[phone_c]) else ""
                            r_city  = str(row[city_c]).strip()  if city_c  and pd.notna(row[city_c])  else ""
                            r_job   = str(row[job_c]).strip()   if job_c   and pd.notna(row[job_c])   else ""
                            r_company = str(row[company_c]).strip() if company_c and pd.notna(row[company_c]) else ""
                            r_responsible = str(row[responsible_c]).strip() if responsible_c and pd.notna(row[responsible_c]) else ""
                            r_nationality = str(row[nationality_c]).strip() if nationality_c and pd.notna(row[nationality_c]) else ""
                            r_salary = str(row[salary_c]).strip() if salary_c and pd.notna(row[salary_c]) else ""
                            r_nature = str(row[nature_c]).strip() if nature_c and pd.notna(row[nature_c]) else ""
                            sheet_row = row.get('__sheet_row') if '__sheet_row' in cust_df.columns else row.get('__sheet_row_backup')
                            uid = f"gsheet_{sheet_row}" if sheet_row is not None and str(sheet_row).strip() else f"gsheet_idx_{row_idx_gs}"
                            r_phone_digits = "".join(filter(str.isdigit, r_phone.translate(str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹', '01234567890123456789'))))
                            if (r_phone_digits and len(r_phone_digits) >= 7) or uid in _cust_overrides or uid in _cust_extra_splits:
                                resolved_name = _resolve_emp_greeting_name(
                                    company=r_company,
                                    responsible=r_responsible,
                                    name=r_name,
                                    is_ar=is_ar,
                                )
                                base_rec = {
                                    'uid': uid,
                                    'source_type': 'gsheet',
                                    'sheet_row': sheet_row,
                                    'phone_col': phone_c,
                                    'emp_id': '',
                                    'name': resolved_name,
                                    'raw_phone': r_phone,
                                    'city': r_city,
                                    'job': r_job,
                                    'source': '📋 طلبات العملاء',
                                    'company': r_company if r_company.lower() != 'nan' else '',
                                    'responsible': r_responsible if r_responsible.lower() != 'nan' else '',
                                    'nationality': r_nationality,
                                    'salary': r_salary,
                                    'nature': r_nature,
                                }
                                all_sys_records.extend(
                                    _apply_sys_record_state(base_rec, _cust_overrides, _cust_name_overrides, _cust_extra_splits, _cust_deleted_uids, is_ar=is_ar)
                                )
            except Exception as _ce:
                st.warning(f"⚠️ تعذّر جلب طلبات العملاء: {_ce}")

            # 2) Bengali Supply - مع المزيد من الحقول
            try:
                bm = BengaliDataManager()
                for idx_b, e in enumerate(bm.get_employers() or []):
                    raw_mobile = str(e.get('mobile', '') or '').strip()
                    emp_id = str(e.get('id', '') or '').strip()
                    uid = f"bengali_{emp_id or idx_b}"
                    raw_p = "".join(filter(str.isdigit, raw_mobile.translate(str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹', '01234567890123456789'))))
                    if (raw_p and len(raw_p) >= 7) or uid in _cust_overrides or uid in _cust_extra_splits:
                        b_comp = str(e.get('cafe', '') or '').strip()
                        b_resp = str(e.get('name', '') or '').strip()
                        base_rec = {
                            'uid': uid,
                            'source_type': 'bengali',
                            'sheet_row': None,
                            'phone_col': None,
                            'emp_id': emp_id,
                            'name': _resolve_emp_greeting_name(company=b_comp, responsible=b_resp, is_ar=is_ar),
                            'raw_phone': raw_mobile,
                            'city': str(e.get('city', '')).strip(),
                            'job': b_comp,
                            'source': '🏢 Bengali Supply',
                            'company': b_comp,
                            'responsible': b_resp,
                            'nationality': '',
                            'salary': '',
                            'nature': '',
                        }
                        all_sys_records.extend(
                            _apply_sys_record_state(base_rec, _cust_overrides, _cust_name_overrides, _cust_extra_splits, _cust_deleted_uids, is_ar=is_ar)
                        )
            except Exception as _be:
                st.warning(f"⚠️ تعذّر جلب Bengali Supply: {_be}")

            if not all_sys_records:
                st.warning("⚠️ لا توجد بيانات في النظام حالياً")
            else:
                # ── عرض عينة من البيانات للتحقق (Debug) ──────────────────────────────
                with st.expander("🔍 عينة من البيانات (للتأكد من المحتوى)", expanded=False):
                    _sample_cols = ['name', 'phone', 'city', 'job', 'source', 'company']
                    sample_df = pd.DataFrame([{k: r.get(k, '') for k in _sample_cols} for r in all_sys_records[:5]])
                    st.dataframe(sample_df, width='content', hide_index=True, column_config=build_auto_column_config(sample_df))
                
                # ── خانة البحث ────────────────────────────────────────
                st.markdown(f"**📊 إجمالي السجلات:** {len(all_sys_records)} سجل")
                search_q = st.text_input(
                    "🔍 ابحث بالاسم، رقم الجوال، المدينة، المهنة، الشركة، المسؤول، الجنسية، الراتب، الكوفي...",
                    key="wa_sys_search_box",
                    placeholder="مثال: محمد  أو  0501234567  أو  الرياض  أو  مطعم  أو  Barista"
                )

                # ── تصفية النتائج باستخدام TranslationManager (مثل معالجة الطلبات) ─────────────────────────────────────
                if search_q and search_q.strip():
                    from src.core.translation import TranslationManager
                    
                    def _normalize_phone(text):
                        """تطبيع رقم الهاتف"""
                        arabic_to_western = str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789')
                        s = str(text).translate(arabic_to_western)
                        digits = re.sub(r'\D', '', s)
                        if not digits: return ""
                        if digits.startswith('00'): digits = digits[2:]
                        if digits.startswith('966'): digits = digits[3:]
                        while digits.startswith('0'): digits = digits[1:]
                        return digits

                    def _is_phone_query(q):
                        """التحقق مما إذا كان البحث رقم هاتف"""
                        arabic_to_western = str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789')
                        clean = re.sub(r'[\s\+\-\(\)]', '', str(q)).translate(arabic_to_western)
                        return clean.isdigit() and len(clean) >= 5

                    is_phone_search = _is_phone_query(search_q)
                    
                    if is_phone_search:
                        # البحث برقم الهاتف (يدعم البحث ضمن أي رقم في السجلات متعددة الأرقام)
                        q_phone = _normalize_phone(search_q)
                        filtered = [
                            r for r in all_sys_records
                            if q_phone and (
                                q_phone in _normalize_phone(r['phone'])
                                or any(q_phone in _normalize_phone(c) for c in (r.get('phone_candidates') or []))
                            )
                        ]
                    else:
                        # استخدام TranslationManager للبحث ثنائي اللغة
                        tm = st.session_state.get('tm')
                        
                        # تحليل الاستعلام للحصول على المرادفات
                        query_bundles = tm.analyze_query(search_q) if tm else [[search_q.lower()]]
                        
                        # Debug: عرض المرادفات للتحقق
                        with st.expander("🔍 تفاصيل تحليل البحث (Debug)", expanded=False):
                            st.write(f"كلمات البحث: {search_q}")
                            st.write(f"المرادفات المحللة: {query_bundles}")
                            st.write(f"عدد السجلات الكلي: {len(all_sys_records)}")
                        
                        filtered = []
                        for r in all_sys_records:
                            # تجميع جميع الحقول في نص واحد للبحث (مثل معالجة الطلبات)
                            search_text = " ".join([
                                r['name'],
                                r['phone'],
                                r['city'],
                                r['job'],
                                r['source'],
                                r.get('company', ''),
                                r.get('responsible', ''),
                                r.get('nationality', ''),
                                r.get('salary', ''),
                                r.get('nature', '')
                            ]).lower()
                            
                            # منطق AND بين جميع الكلمات (مثل معالجة الطلبات)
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
                            
                            if match_all_words:
                                filtered.append(r)
                    
                    if not filtered:
                        st.warning(f"⚠️ لا توجد نتائج مطابقة لجميع كلمات البحث: \"{search_q}\"")
                        st.info("💡 نصيحة: جرب البحث بكلمات أقل أو استخدم كلمات عامة")
                else:
                    filtered = all_sys_records

                filtered, dup_phone_removed = _dedup_customer_records_by_phone(
                    filtered,
                    overrides=_cust_overrides,
                    name_overrides=_cust_name_overrides,
                )

                st.markdown(f"**🔎 نتائج البحث:** {len(filtered)} سجل")

                if not filtered:
                    pass  # تم عرض الرسالة أعلاه
                else:
                    # ── 2026 Enterprise Phone Health & Smart Cleanup Bar ──────────
                    ok_cnt = sum(1 for r in filtered if r.get('phone_status') == 'ok')
                    multi_cnt = sum(1 for r in filtered if r.get('phone_status') == 'multi')
                    invalid_cnt = sum(1 for r in filtered if r.get('phone_status') == 'invalid')
                    flagged_rows = [(i, r) for i, r in enumerate(filtered) if r.get('phone_status') in ('multi', 'invalid')]
                    deleted_cnt = len(_cust_deleted_uids)
                    is_admin_u = _is_wa_admin_user()

                    _hygiene_badge_color = "#F59E0B" if flagged_rows else "#22C55E"
                    _hygiene_badge_bg = "rgba(245,158,11,0.14)" if flagged_rows else "rgba(34,197,94,0.14)"
                    _hygiene_msg = (
                        f"⚠️ {len(flagged_rows)} سجل يحتاج مراجعة (رقمين أو صيغة غير قياسية)"
                        if flagged_rows else
                        "✅ جميع الأرقام سليمة وجاهزة للإرسال"
                    )
                    if not is_ar:
                        _hygiene_msg = (
                            f"⚠️ {len(flagged_rows)} record(s) need review (2 numbers or invalid)"
                            if flagged_rows else
                            "✅ All numbers valid and ready"
                        )

                    _dup_pill_html = (
                        f'<span style="background:rgba(56,189,248,0.13);color:#38BDF8;border:1px solid rgba(56,189,248,0.35);padding:4px 12px;border-radius:999px;font-size:0.83rem;font-weight:700;">🧹 {"مكرر محذوف:" if is_ar else "Duplicates removed:"} {dup_phone_removed}</span>'
                        if dup_phone_removed else ''
                    )

                    st.markdown(
                        f'<div style="background:linear-gradient(160deg,rgba(13,22,34,0.95),rgba(8,14,22,0.97));'
                        f'border:1px solid rgba(255,255,255,0.12);border-radius:16px;padding:14px 18px;margin:10px 0 12px 0;'
                        f'display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;">'
                        f'<div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">'
                        f'<span style="background:rgba(37,211,102,0.14);color:#4ADE80;border:1px solid rgba(37,211,102,0.35);padding:4px 12px;border-radius:999px;font-size:0.83rem;font-weight:700;">✅ {"جاهز:" if is_ar else "Ready:"} {ok_cnt}</span>'
                        f'<span style="background:{_hygiene_badge_bg};color:{_hygiene_badge_color};border:1px solid {_hygiene_badge_color}55;padding:4px 12px;border-radius:999px;font-size:0.83rem;font-weight:700;">{_hygiene_msg}</span>'
                        + _dup_pill_html
                        + (f'<span style="background:rgba(239,68,68,0.12);color:#FCA5A5;border:1px solid rgba(239,68,68,0.3);padding:4px 12px;border-radius:999px;font-size:0.83rem;font-weight:700;">🗑️ {"محذوف:" if is_ar else "Removed:"} {deleted_cnt}</span>' if deleted_cnt else '')
                        + f'</div>'
                        f'<div style="color:#94A3B8;font-size:0.8rem;">{"💡 يمكنك تعديل أي رقم مباشرة في الجدول أو اختيار رقم واحد من البطاقات بالأسفل" if is_ar else "💡 Edit any cell inline or pick 1 number below"}</div>'
                        f'</div>',
                        unsafe_allow_html=True,
                    )

                    tb_cols = st.columns([1.4, 1.3, 1.0] if deleted_cnt else [1.6, 1.4])
                    with tb_cols[0]:
                        only_flagged = st.checkbox(
                            f"⚠️ {'عرض الأرقام المزدوجة أو غير الصالحة فقط' if is_ar else 'Show multi/invalid numbers only'} ({len(flagged_rows)})",
                            value=False,
                            disabled=(len(flagged_rows) == 0),
                            key="wa_cust_only_flagged",
                        )
                    with tb_cols[1]:
                        if st.button(
                            "✏️ " + ("استوديو تعديل / حذف أي سجل" if is_ar else "Phone Edit / Delete Studio"),
                            key="wa_open_phone_studio_btn",
                            width="stretch",
                        ):
                            _sync_now = bool(st.session_state.get("wa_cust_sync_source_chk", False)) if is_admin_u else False
                            st.session_state["_wa_cust_studio_ctx"] = {
                                "records": filtered,
                                "is_ar": is_ar,
                                "sync_source": _sync_now,
                            }
                            _wa_customer_phone_studio_dialog()
                    if deleted_cnt:
                        with tb_cols[2]:
                            if st.button("↩️ " + (f"استعادة المحذوف ({deleted_cnt})" if is_ar else f"Restore ({deleted_cnt})"), key="wa_restore_deleted_cust_btn", width="stretch"):
                                st.session_state.wa_cust_deleted_uids = set()
                                _bump_cust_phone_editor_state()
                                flash_toast("✅ تم استعادة جميع السجلات المحذوفة", "success")
                                st.rerun()

                    sync_source = False
                    if is_admin_u:
                        sync_source = st.checkbox(
                            "☁️ " + ("حفظ التعديلات والحذف في المصدر الأصلي أيضاً (Google Sheets / القاعدة)" if is_ar else "Also persist edits/deletes to source (Google Sheets / DB)"),
                            value=False,
                            key="wa_cust_sync_source_chk",
                        )

                    # ── ⚡ بطاقات المعالجة الذكية الفورية للأرقام المزدوجة / غير الصالحة ──
                    if flagged_rows:
                        with st.expander(
                            f"⚡ {'معالجة سريعة بنقرة واحدة للأرقام المزدوجة أو غير الصالحة' if is_ar else '1-Click Smart Multi-Number Resolver'} ({len(flagged_rows)})",
                            expanded=True,
                        ):
                            st.caption(
                                "اختر الرقم الصحيح للإبقاء عليه وحذف الآخر بنقرة واحدة، أو افصل الرقمين، أو عدّل/احذف السجل:"
                                if is_ar else
                                "Pick the right number to keep (and drop the other) in 1 click, split both, or edit/delete:"
                            )
                            for orig_idx, f_rec in flagged_rows[:12]:
                                f_uid = f_rec['uid']
                                f_cands = f_rec.get('phone_candidates') or []
                                f_status = f_rec.get('phone_status', 'invalid')
                                f_title_badge = (
                                    f"رقمين مكتشفين ({f_rec.get('digit_count', 0)} خانة)"
                                    if f_status == 'multi' else
                                    f"صيغة غير صالحة ({f_rec.get('digit_count', 0)} خانة)"
                                )
                                st.markdown(
                                    f'<div style="background:rgba(15,23,42,0.75);border:1px solid rgba(245,158,11,0.38);'
                                    f'border-radius:14px;padding:12px 16px;margin:8px 0 6px 0;">'
                                    f'<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;">'
                                    f'<span style="color:#F8FAFC;font-weight:800;">#{orig_idx + 1} · {html.escape(f_rec["name"])}'
                                    f' <span style="color:#94A3B8;font-weight:500;font-size:0.85rem;">({html.escape(f_rec.get("city") or "—")} · {html.escape(f_rec.get("source", ""))})</span></span>'
                                    f'<span style="background:rgba(245,158,11,0.16);color:#FCD34D;border:1px solid rgba(245,158,11,0.4);padding:2px 10px;border-radius:999px;font-size:0.78rem;font-weight:700;">⚠️ {f_title_badge}</span>'
                                    f'</div>'
                                    f'<div style="color:#CBD5E1;font-size:0.83rem;margin-top:5px;font-family:monospace;">الرقم الحالي: <b>{html.escape(f_rec["phone"])}</b></div>'
                                    f'</div>',
                                    unsafe_allow_html=True,
                                )
                                if len(f_cands) >= 2:
                                    act_cols = st.columns(min(len(f_cands) + 2, 5))
                                    for c_k, cand_val in enumerate(f_cands[:3]):
                                        fmt_c = _format_whatsapp_phone(cand_val)
                                        with act_cols[c_k]:
                                            if st.button(
                                                f"✅ إبقاء #{c_k + 1}: {fmt_c}",
                                                key=f"res_keep_{f_uid}_{c_k}",
                                                type="primary" if c_k == 0 else "secondary",
                                                width="stretch",
                                            ):
                                                _apply_cust_record_edit(f_rec, cand_val, sync_source=sync_source, is_ar=is_ar)
                                                flash_toast(f"✅ تم الإبقاء على {fmt_c} وحذف الرقم الآخر", "success")
                                                st.rerun()
                                    if not f_rec.get("parent_uid") and len(f_cands) == 2:
                                        with act_cols[min(len(f_cands), 3)]:
                                            if st.button("🔀 فصل لرقمين", key=f"res_split_{f_uid}", width="stretch"):
                                                _split_cust_record_into_two(f_rec, f_cands)
                                                flash_toast("✅ تم فصل الرقمين إلى سجلين منفصلين", "success")
                                                st.rerun()
                                    with act_cols[min(len(f_cands) + 1, 4)]:
                                        if st.button("🗑️ حذف السجل", key=f"res_del_{f_uid}", width="stretch"):
                                            _delete_cust_record(f_rec, sync_source=sync_source)
                                            flash_toast("🗑️ تم حذف السجل", "success")
                                            st.rerun()

                                man_c1, man_c2, man_c3 = st.columns([3, 1, 1])
                                with man_c1:
                                    man_val = st.text_input(
                                        "تعديل الرقم يدوياً",
                                        value=f_cands[0] if len(f_cands) == 1 else f_rec["phone"],
                                        key=f"res_man_inp_{f_uid}",
                                        label_visibility="collapsed",
                                        placeholder="أدخل الرقم الصحيح مثال: 0557251000",
                                    )
                                with man_c2:
                                    if st.button("💾 حفظ التعديل", key=f"res_man_save_{f_uid}", width="stretch"):
                                        _apply_cust_record_edit(f_rec, man_val, sync_source=sync_source, is_ar=is_ar)
                                        flash_toast(f"✅ تم تعديل الرقم إلى {_format_whatsapp_phone(man_val)}", "success")
                                        st.rerun()
                                if len(f_cands) < 2:
                                    with man_c3:
                                        if st.button("🗑️ حذف", key=f"res_man_del_{f_uid}", width="stretch"):
                                            _delete_cust_record(f_rec, sync_source=sync_source)
                                            flash_toast("🗑️ تم حذف السجل", "success")
                                            st.rerun()
                            if len(flagged_rows) > 12:
                                st.info(f"💡 يتم عرض أول 12 سجل يحتاج مراجعة من أصل {len(flagged_rows)} — يمكنك معالجة البقية من الاستوديو أو الجدول أدناه.")

                    # ── عرض النتائج كجدول تفاعلي حديث قابل للتعديل والحذف ─────────────
                    table_pairs = flagged_rows if (only_flagged and flagged_rows) else list(enumerate(filtered))
                    display_rows = []
                    table_recs = []
                    for orig_i, r in table_pairs:
                        st_lbl = (
                            "✅ جاهز" if r.get('phone_status') == 'ok' else
                            ("⚠️ رقمين" if r.get('phone_status') == 'multi' else "❌ غير صالح")
                        )
                        if not is_ar:
                            st_lbl = (
                                "✅ Ready" if r.get('phone_status') == 'ok' else
                                ("⚠️ 2 Numbers" if r.get('phone_status') == 'multi' else "❌ Invalid")
                            )
                        table_recs.append(r)
                        display_rows.append({
                            '🗑️ حذف': False,
                            '#': orig_i + 1,
                            'حالة الرقم': st_lbl,
                            'الاسم': r['name'],
                            '📱 رقم التليفون': r['phone'],
                            'المدينة': r['city'],
                            'المهنة / النشاط': r['job'],
                            'المصدر': r['source'],
                            'الشركة': r.get('company', ''),
                            'المسؤول': r.get('responsible', ''),
                            'الجنسية': r.get('nationality', ''),
                            'الراتب': r.get('salary', ''),
                            'طبيعة العمل': r.get('nature', ''),
                        })
                    disp_df = pd.DataFrame(display_rows)

                    # إظهار الجدول التفاعلي القابل للتعديل المباشر
                    st.markdown("### 📊 جدول نتائج البحث الشامل")
                    editor_ver = int(st.session_state.get("wa_cust_editor_ver", 0))
                    editor_key = f"wa_cust_table_editor_{editor_ver}"
                    table_cfg = build_auto_column_config(disp_df, {
                        '🗑️ حذف': st.column_config.CheckboxColumn('🗑️ حذف', default=False),
                        '#': st.column_config.NumberColumn('#'),
                        'حالة الرقم': st.column_config.TextColumn('حالة الرقم'),
                        'الاسم': st.column_config.TextColumn('الاسم'),
                        '📱 رقم التليفون': st.column_config.TextColumn('📱 رقم التليفون'),
                        'المدينة': st.column_config.TextColumn('المدينة'),
                        'المهنة / النشاط': st.column_config.TextColumn('المهنة / النشاط'),
                        'المصدر': st.column_config.TextColumn('المصدر'),
                        'الشركة': st.column_config.TextColumn('الشركة'),
                        'المسؤول': st.column_config.TextColumn('المسؤول'),
                        'الجنسية': st.column_config.TextColumn('الجنسية'),
                        'الراتب': st.column_config.TextColumn('الراتب'),
                        'طبيعة العمل': st.column_config.TextColumn('طبيعة العمل'),
                    })
                    edited_df = st.data_editor(
                        disp_df,
                        width='content',
                        hide_index=True,
                        disabled=['#', 'حالة الرقم', 'المدينة', 'المهنة / النشاط', 'المصدر', 'الشركة', 'المسؤول', 'الجنسية', 'الراتب', 'طبيعة العمل'],
                        column_config=table_cfg,
                        key=editor_key,
                    )

                    def _collect_pending_table_changes():
                        edits = []
                        deletes = []
                        for r_i in range(len(disp_df)):
                            rec_obj = table_recs[r_i]
                            if bool(edited_df.iloc[r_i]['🗑️ حذف']):
                                deletes.append(rec_obj)
                                continue
                            new_p = str(edited_df.iloc[r_i]['📱 رقم التليفون'] or '').strip()
                            old_p = str(disp_df.iloc[r_i]['📱 رقم التليفون'] or '').strip()
                            new_n = str(edited_df.iloc[r_i]['الاسم'] or '').strip()
                            old_n = str(disp_df.iloc[r_i]['الاسم'] or '').strip()
                            if new_p != old_p or new_n != old_n:
                                edits.append((rec_obj, new_p, new_n))
                        return edits, deletes

                    pending_edits, pending_deletes = _collect_pending_table_changes()
                    if pending_edits or pending_deletes:
                        if st.button(
                            f"💾 {'تطبيق تعديلات وحذف الجدول' if is_ar else 'Apply Table Edits & Deletes'} ({len(pending_edits)} {'تعديل' if is_ar else 'edits'} · {len(pending_deletes)} {'حذف' if is_ar else 'deletes'})",
                            type="primary",
                            key="wa_apply_table_changes_btn",
                            width="stretch",
                        ):
                            for rec_obj, new_p, new_n in pending_edits:
                                _apply_cust_record_edit(rec_obj, new_p, new_name=new_n, sync_source=sync_source, is_ar=is_ar)
                            for rec_obj in pending_deletes:
                                _delete_cust_record(rec_obj, sync_source=sync_source)
                            flash_toast(
                                f"✅ تم حفظ {len(pending_edits)} تعديل وحذف {len(pending_deletes)} سجل",
                                "success",
                            )
                            st.rerun()

                    options_list = []
                    label_to_rec = {}
                    for r in filtered:
                        name = str(r.get('name', '') or '').strip()
                        phone = str(r.get('phone', '') or '').strip()
                        if name.lower() in ('', '-', 'none', 'nan', 'غير محدد', 'عميل'):
                            label = f"📱 {phone}"
                        else:
                            label = f"{name} | 📱 {phone}"
                        if label not in label_to_rec:
                            options_list.append(label)
                            label_to_rec[label] = r

                    st.markdown("**اختر السجلات للإضافة:**")
                    st.markdown(
                        """
                        <style>
                        [class*="st-key-wa_emp_sys_multiselect_new"] span[data-baseweb="tag"] {
                            max-width: none !important;
                            height: auto !important;
                            white-space: nowrap !important;
                            padding: 4px 10px !important;
                        }
                        [class*="st-key-wa_emp_sys_multiselect_new"] span[data-baseweb="tag"] span {
                            max-width: none !important;
                            overflow: visible !important;
                            text-overflow: unset !important;
                            white-space: nowrap !important;
                        }
                        </style>
                        """,
                        unsafe_allow_html=True,
                    )
                    selected_sys = st.multiselect(
                        "✅ حدد العملاء المراد إرسالهم",
                        options=options_list,
                        default=options_list,
                        key="wa_emp_sys_multiselect_new",
                        format_func=lambda x: x
                    )

                    def _build_emp_targets_from_records(recs_list):
                        extracted = []
                        seen_phones = set()
                        multi_cnt = 0
                        for rec_item in recs_list:
                            try:
                                if rec_item.get('_name_edited') and _is_meaningful_customer_label(rec_item.get('name', '')):
                                    c_name = str(rec_item.get('name', '')).strip()
                                else:
                                    c_name = _resolve_emp_greeting_name(
                                        company=rec_item.get('company', ''),
                                        responsible=rec_item.get('responsible', ''),
                                        name=rec_item.get('name', ''),
                                        is_ar=is_ar,
                                    )
                                cands = rec_item.get('phone_candidates') or split_phone_numbers(rec_item.get('phone', ''))
                                if len(cands) > 1:
                                    multi_cnt += 1
                                primary_raw = cands[0] if cands else str(rec_item.get('phone', '') or '')
                                c_phone = _format_whatsapp_phone(primary_raw)
                                c_digits = "".join(filter(str.isdigit, c_phone))
                                if c_digits and len(c_digits) >= 8 and c_phone not in seen_phones:
                                    seen_phones.add(c_phone)
                                    t_obj = {
                                        'name': c_name,
                                        'company': str(rec_item.get('company', '') or '').strip(),
                                        'responsible': str(rec_item.get('responsible', '') or '').strip(),
                                        'phone': c_phone,
                                        'is_sent': False,
                                    }
                                    if rec_item.get('_name_edited'):
                                        t_obj['_name_edited'] = True
                                    if len(cands) > 1:
                                        t_obj['_alt_phones'] = [_format_whatsapp_phone(c) for c in cands[1:]]
                                    extracted.append(t_obj)
                            except Exception:
                                pass
                        return extracted, multi_cnt

                    def _flush_pending_before_load():
                        p_edits, p_deletes = _collect_pending_table_changes()
                        if not p_edits and not p_deletes:
                            return False
                        for rec_obj, new_p, new_n in p_edits:
                            _apply_cust_record_edit(rec_obj, new_p, new_name=new_n, sync_source=sync_source, is_ar=is_ar)
                        for rec_obj in p_deletes:
                            _delete_cust_record(rec_obj, sync_source=sync_source)
                        return True

                    btn_col1, btn_col2 = st.columns(2)
                    with btn_col1:
                        if st.button(
                            f"📥 اعتماد المحددين ({len(selected_sys)})",
                            type="primary",
                            key="btn_load_sys_selected",
                            use_container_width=True
                        ):
                            _had_table_changes = _flush_pending_before_load()
                            _edit_map = {r_obj['uid']: (new_p, new_n) for r_obj, new_p, new_n in pending_edits}
                            _del_uids = {r_obj['uid'] for r_obj in pending_deletes}
                            chosen_recs = []
                            for opt in selected_sys:
                                r_match = label_to_rec.get(opt)
                                if r_match is not None:
                                    if r_match['uid'] in _del_uids:
                                        continue
                                    if r_match['uid'] in _edit_map:
                                        np, nn = _edit_map[r_match['uid']]
                                        r_copy = dict(r_match)
                                        info = inspect_phone_value(np)
                                        r_copy['name'] = nn or r_copy['name']
                                        r_copy['phone'] = info['display']
                                        r_copy['phone_candidates'] = info['candidates']
                                        chosen_recs.append(r_copy)
                                    else:
                                        chosen_recs.append(r_match)
                                else:
                                    # Fallback if label didn't match map
                                    if '|' in opt:
                                        parts = opt.split('|', 1)
                                        chosen_recs.append({'name': parts[0].strip(), 'phone': parts[1].replace('📱', '').strip()})
                                    else:
                                        chosen_recs.append({'name': 'عميلنا العزيز' if is_ar else 'Valued Customer', 'phone': opt.replace('📱', '').strip()})
                            extracted, _m_warn = _build_emp_targets_from_records(chosen_recs)
                            st.session_state.wa_emp_targets = extracted
                            try:
                                track_current_action(
                                    "whatsapp_load_targets",
                                    summary_ar=f"اعتماد عملاء محددين من قاعدة بيانات العملاء: {len(extracted)} عميل",
                                    summary_en=f"Loaded selected customers from customer database: {len(extracted)} clients",
                                    target=f"{len(extracted)} عميل (قاعدة العملاء)",
                                    details={"source": "customer_db_selected", "loaded": len(extracted), "sample": [f"{e.get('name', '')} — {e.get('phone', '')}" for e in extracted[:5]]},
                                    page_override="whatsapp_marketing",
                                )
                            except Exception:
                                pass
                            if _m_warn:
                                st.toast(f"✅ تم اعتماد {len(extracted)} عميل (⚠️ {_m_warn} سجل برقمين — يمكنك التبديل من قائمة العملاء)")
                            else:
                                st.toast(f"✅ تم اعتماد {len(extracted)} عميل")
                            st.rerun()
                    with btn_col2:
                        if st.button(
                            f"⚡ اعتماد كافة نتائج البحث ({len(filtered)})",
                            key="btn_load_sys_all_filtered",
                            use_container_width=True
                        ):
                            _flush_pending_before_load()
                            _edit_map = {r_obj['uid']: (new_p, new_n) for r_obj, new_p, new_n in pending_edits}
                            _del_uids = {r_obj['uid'] for r_obj in pending_deletes}
                            clean_filtered = []
                            for r in filtered:
                                if r['uid'] in _del_uids:
                                    continue
                                if r['uid'] in _edit_map:
                                    np, nn = _edit_map[r['uid']]
                                    r_copy = dict(r)
                                    info = inspect_phone_value(np)
                                    r_copy['name'] = nn or r_copy['name']
                                    r_copy['phone'] = info['display']
                                    r_copy['phone_candidates'] = info['candidates']
                                    clean_filtered.append(r_copy)
                                else:
                                    clean_filtered.append(r)
                            extracted, _m_warn = _build_emp_targets_from_records(clean_filtered)
                            st.session_state.wa_emp_targets = extracted
                            try:
                                track_current_action(
                                    "whatsapp_load_targets",
                                    summary_ar=f"اعتماد كافة نتائج البحث من قاعدة بيانات العملاء: {len(extracted)} عميل",
                                    summary_en=f"Loaded all filtered customer DB results: {len(extracted)} clients",
                                    target=f"{len(extracted)} عميل (نتائج البحث)",
                                    details={"source": "customer_db_all", "loaded": len(extracted), "sample": [f"{e.get('name', '')} — {e.get('phone', '')}" for e in extracted[:5]]},
                                    page_override="whatsapp_marketing",
                                )
                            except Exception:
                                pass
                            if _m_warn:
                                st.toast(f"✅ تم اعتماد {len(extracted)} عميل (⚠️ {_m_warn} سجل برقمين — يمكنك التبديل من قائمة العملاء)")
                            else:
                                st.toast(f"✅ تم اعتماد كافة {len(extracted)} نتيجة بحث")
                            st.rerun()

        else: # Manual input
            raw_txt = st.text_area(lbl['paste_numbers'], placeholder="05XXXXXXXX\n05YYYYYYYY...", height=120, key="wa_emp_manual_raw")
            if st.button("📥 " + ("اعتماد الأرقام" if is_ar else "Load Numbers"), key="btn_load_manual_emp"):
                m_list, _, _ = validate_numbers(raw_txt)
                _def_cli_name = "عميلنا العزيز" if is_ar else "Valued Customer"
                extracted = [{'name': _def_cli_name, 'phone': p, 'is_sent': False} for p in m_list]
                st.session_state.wa_emp_targets = extracted
                try:
                    track_current_action(
                        "whatsapp_load_targets",
                        summary_ar=f"إدخال أرقام يدوياً: {len(extracted)} رقم — {', '.join(m_list[:10])}",
                        summary_en=f"Entered numbers manually: {len(extracted)} numbers — {', '.join(m_list[:10])}",
                        target=f"{len(extracted)} رقم يدوي",
                        details={"source": "manual", "loaded": len(extracted), "numbers": m_list[:30]},
                        page_override="whatsapp_marketing",
                    )
                except Exception:
                    pass
                st.toast(f"✅ تم تحميل {len(extracted)} رقم")
                st.rerun()

        # ──────────────────────────────────────────────────────────────
        # 2. عرض القائمة وإعداد الرسالة والإرسال
        # ──────────────────────────────────────────────────────────────
        targets = st.session_state.get('wa_emp_targets', [])
        if targets:
            st.markdown("---")
            t_hdr_col1, t_hdr_col2 = st.columns([3, 1])
            with t_hdr_col1:
                pending_count = sum(1 for t in targets if not t.get('is_sent', False))
                sent_count = len(targets) - pending_count
                st.markdown(f"#### 📋 {'قائمة العملاء المستهدفين' if is_ar else 'Target Customers'} ({len(targets)} إجمالي | {pending_count} بانتظار الإرسال | {sent_count} تم الإرسال)")
            with t_hdr_col2:
                if st.button("🗑️ " + ("مسح القائمة بالكامل" if is_ar else "Clear List"), key="emp_clear_targets_btn"):
                    try:
                        track_current_action(
                            "whatsapp_clear_targets",
                            summary_ar=f"مسح قائمة العملاء المستهدفين ({len(st.session_state.get('wa_emp_targets', []))} عميل)",
                            summary_en=f"Cleared target customers list ({len(st.session_state.get('wa_emp_targets', []))} clients)",
                            target="قائمة العملاء",
                            details={"count": len(st.session_state.get('wa_emp_targets', []))},
                            page_override="whatsapp_marketing",
                        )
                    except Exception:
                        pass
                    st.session_state.wa_emp_targets = []
                    st.session_state.wa_emp_running = False
                    st.session_state.wa_emp_idx = 0
                    st.session_state.wa_emp_saved_attachments = []
                    flash_toast(
                        "تم مسح قائمة العملاء بنجاح" if is_ar else "Target list cleared successfully",
                        "success",
                    )
                    st.rerun()

            with st.expander("👁️ " + ("عرض وتعديل قائمة العملاء المستخرجين" if is_ar else "View & Edit Target List"), expanded=False):
                for idx_t, trg in enumerate(targets):
                    if not trg.get('_alt_phones') and len(split_phone_numbers(trg.get('phone', ''))) <= 1:
                        trg['phone'] = _format_whatsapp_phone(trg.get('phone', ''))
                    col_t1, col_t2, col_t_edit, col_t3 = st.columns([2.6, 2, 0.7, 0.7])
                    with col_t1:
                        status_mark = "✅ تم الإرسال" if trg.get('is_sent') else "⏳ بانتظار الإرسال"
                        alt_badge = " · ⚠️ رقمين" if trg.get('_alt_phones') else ""
                        st.write(f"**{trg['name']}** ({status_mark}{alt_badge})")
                    with col_t2:
                        st.code(trg['phone'], language=None)
                    with col_t_edit:
                        if st.button("✏️", key=f"edit_emp_trg_{idx_t}", help="تعديل أو اختيار رقم" if is_ar else "Edit or pick phone"):
                            st.session_state["_wa_target_edit_ctx"] = {
                                "list_key": "wa_emp_targets",
                                "idx": idx_t,
                                "is_ar": is_ar,
                            }
                            _wa_target_edit_dialog()
                    with col_t3:
                        if st.button("❌", key=f"del_emp_trg_{idx_t}", help="حذف من القائمة"):
                            st.session_state.wa_emp_targets.pop(idx_t)
                            flash_toast(
                                "تم حذف العميل من القائمة بنجاح" if is_ar else "Customer removed from list successfully",
                                "success",
                            )
                            st.rerun()

            # 📝 Message Composition
            st.markdown("---")
            st.markdown(f"#### 📝 {'نص الرسالة' if is_ar else 'Message Content'}")
            st.caption(
                "💡 قواعد الترحيب التلقائية: **شركة/مؤسسة** ← «عميلنا العزيز + اسم الشركة» | **اسم مسؤول/ة فقط** ← «مرحباً أستاذ/ة {الاسم}» | **بدون اسم** ← «عميلنا العزيز» فقط — وتتنوع الصياغة تلقائياً بنفس المعنى مع كل عميل لمنع الحظر."
                if is_ar else
                "💡 Dynamic greeting rules: Company -> Valued Client + Company | Contact -> Hello Mr./Ms. {Name} | Neither -> Valued Customer — body automatically varies per recipient."
            )

            default_emp_msg = DEFAULT_EMP_MESSAGE
            _saved_emp_msg = st.session_state.get("wa_emp_last_msg")
            if _saved_emp_msg is None or str(_saved_emp_msg).strip() == OLD_DEFAULT_EMP_MESSAGE.strip():
                st.session_state.wa_emp_last_msg = default_emp_msg
                st.session_state.wa_emp_msg_input = default_emp_msg

            _ctrl_c1, _ctrl_c2, _ctrl_c3 = st.columns([2.4, 1.0, 1.0])
            with _ctrl_c1:
                auto_vary_emp = st.checkbox(
                    "🛡️ تنويع صياغة الرسالة تلقائياً بنفس المعنى مع كل عميل (ضد حظر واتساب)" if is_ar else "🛡️ Auto-vary phrasing per recipient (Anti-Ban)",
                    value=True,
                    key="wa_emp_auto_vary_chk",
                )
            with _ctrl_c2:
                if st.button("🎲 " + ("معاينة صياغة بديلة" if is_ar else "Next Variant"), key="wa_emp_preview_next_btn", width="stretch"):
                    st.session_state.wa_emp_preview_idx = int(st.session_state.get("wa_emp_preview_idx", 0)) + 1
            with _ctrl_c3:
                if st.button("🔄 " + ("استعادة الافتراضي" if is_ar else "Reset Default"), key="wa_emp_reset_default_btn", width="stretch"):
                    st.session_state.wa_emp_last_msg = default_emp_msg
                    st.session_state.wa_emp_msg_input = default_emp_msg
                    st.session_state.wa_emp_preview_idx = 0
                    st.rerun()

            emp_message = st.text_area(
                "الرسالة" if is_ar else "Message",
                value=st.session_state.get('wa_emp_last_msg', default_emp_msg),
                height=260,
                key="wa_emp_msg_input"
            )
            st.session_state.wa_emp_last_msg = emp_message

            # 👀 معاينة حية كما ستظهر في واتساب: رسالة واحدة (الترحيب حسب نوع العميل + صياغة متنوعة + التوقيع)
            try:
                _pv_target = next((t for t in targets if not t.get('is_sent', False)), targets[0] if targets else {})
                _pv_var_idx = int(st.session_state.get("wa_emp_preview_idx", 0))
                _pv_kind, _, _ = format_employer_greeting_line(_pv_target, is_ar=is_ar)
                _pv_kind_badge = (
                    "🏢 شركة/مؤسسة" if _pv_kind == "company" else
                    ("👤 مسؤول/ة" if _pv_kind == "responsible" else "💬 بدون شركة/مسؤول")
                )
                _pv = compose_employer_message(
                    emp_message,
                    _pv_target,
                    vary=bool(auto_vary_emp),
                    msg_index=_pv_var_idx,
                    seed_key="preview",
                    is_ar=is_ar,
                )
                _bh = _wa_preview_html(_pv)
                st.markdown(
                    f"""<div style="background:#0b141a; border:1px solid rgba(255,255,255,0.12); border-radius:12px; padding:14px 16px; margin:6px 0 2px 0;">
<div style="background:#005c4b; color:#e7ffdb; border-radius:8px; padding:10px 12px; font-size:0.92rem; line-height:1.9;">
<div dir="rtl" style="text-align:right;">{_bh}</div></div>
<div style="color:rgba(255,255,255,0.55); font-size:0.74rem; margin-top:6px;">{"👁️ معاينة رسالة واحدة كما ستصل في واتساب" if is_ar else "👁️ Live WhatsApp preview"} · {_pv_kind_badge} · {("تنويع تلقائي نشط" if auto_vary_emp else "نص ثابت")} (#{_pv_var_idx + 1})</div></div>""",
                    unsafe_allow_html=True,
                )
            except Exception:
                pass

            # 📎 مرفقات الرسالة للعملاء (مستندات / فيديوهات / صور / صوت)
            st.markdown("---")
            st.markdown(f"#### 📎 {'مرفقات الرسالة للعملاء (مستندات / فيديوهات / صور / صوت)' if is_ar else 'Customer Attachments (Documents / Videos / Photos / Audio)'}")
            st.caption("💡 يمكنك رفع ملفات PDF والمستندات، مقاطع فيديو (MP4/MOV)، صور (JPG/PNG)، وملفات صوتية (MP3/WAV/M4A/OGG/AAC) — يمكنك إضافة عدة مرفقات مختلفة الأنواع لإرسالها كلها مع الرسالة لكل عميل.")

            _emp_doc_types = ["pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "csv", "rtf", "odt", "ods", "odp", "zip", "rar", "7z"]
            _emp_media_types = ["png", "jpg", "jpeg", "webp", "gif", "bmp", "mp4", "mov", "avi", "mkv", "webm", "3gp", "m4v"]
            _emp_audio_types = ["mp3", "wav", "m4a", "ogg", "aac", "opus", "amr", "flac"]
            _emp_all_types = _emp_doc_types + _emp_media_types + _emp_audio_types

            att_type = st.selectbox(
                "📎 " + ("نوع المرفق" if is_ar else "Attachment Type"),
                options=[
                    "📎 " + ("جميع الملفات (مستندات / صور / فيديو / صوت)" if is_ar else "All Files (Docs / Images / Videos / Audio)"),
                    "📄 " + ("مستند" if is_ar else "Document"),
                    "🖼️ " + ("الصور ومقاطع الفيديو" if is_ar else "Images & Videos"),
                    "🎵 " + ("الصوت" if is_ar else "Audio")
                ],
                key="wa_emp_att_type_select"
            )

            emp_uploaded_files = []
            _up_ver = int(st.session_state.get("wa_emp_uploader_ver", 0))

            if "جميع الملفات" in att_type or "All Files" in att_type:
                emp_uploaded_files = st.file_uploader(
                    "📎 " + ("اختر أي مرفقات (PDF، مستندات، صور، فيديو، صوت)" if is_ar else "Select any attachments (PDF, Docs, Images, Videos, Audio)"),
                    type=_emp_all_types,
                    accept_multiple_files=True,
                    key=f"wa_emp_files_uploader_all_{_up_ver}"
                )
            elif "مستند" in att_type or "Document" in att_type:
                emp_uploaded_files = st.file_uploader(
                    "📄 " + ("اختر المستندات (PDF, DOC, DOCX, XLS, XLSX, PPT, PPTX, TXT, CSV, ZIP)" if is_ar else "Select documents (PDF, DOC, DOCX, XLS, XLSX, PPT, PPTX, TXT, CSV, ZIP)"),
                    type=_emp_doc_types,
                    accept_multiple_files=True,
                    key=f"wa_emp_files_uploader_doc_{_up_ver}"
                )
            elif "الصور" in att_type or "Images" in att_type:
                emp_uploaded_files = st.file_uploader(
                    "🖼️ " + ("اختر الصور ومقاطع الفيديو (JPG, PNG, WEBP, MP4, MOV, AVI, MKV, WEBM)" if is_ar else "Select images & videos (JPG, PNG, WEBP, MP4, MOV, AVI, MKV, WEBM)"),
                    type=_emp_media_types,
                    accept_multiple_files=True,
                    key=f"wa_emp_files_uploader_media_{_up_ver}"
                )
            elif "الصوت" in att_type or "Audio" in att_type:
                emp_uploaded_files = st.file_uploader(
                    "🎵 " + ("اختر الملفات الصوتية (MP3, WAV, M4A, OGG, AAC, OPUS)" if is_ar else "Select audio files (MP3, WAV, M4A, OGG, AAC, OPUS)"),
                    type=_emp_audio_types,
                    accept_multiple_files=True,
                    key=f"wa_emp_files_uploader_audio_{_up_ver}"
                )

            # 1) تصفية المسارات المحفوظة مسبقاً للإبقاء على الملفات الموجودة فعلياً فقط
            emp_saved_attachments = [
                p for p in (st.session_state.get('wa_emp_saved_attachments', []) or [])
                if p and os.path.isfile(p)
            ]
            _dismissed_fids = st.session_state.get("wa_emp_dismissed_fids", set())
            if not isinstance(_dismissed_fids, set):
                _dismissed_fids = set(_dismissed_fids or [])
            _att_fids_map = st.session_state.get("wa_emp_att_fids_map", {})
            if not isinstance(_att_fids_map, dict):
                _att_fids_map = {}

            # 2) معالجة وحفظ الملفات المرفوعة حديثاً قبل العرض حتى تظهر فوراً ولا تُعاد بعد الحذف
            if emp_uploaded_files:
                base_dir = os.path.join(os.getcwd(), "whatsapp_session")
                if not os.path.exists(base_dir):
                    base_dir_alt = os.path.join(os.getcwd(), ".whatsapp_session")
                    if os.path.exists(base_dir_alt):
                        base_dir = base_dir_alt
                emp_uploads_dir = os.path.join(base_dir, f"user_{get_wa_username()}", "emp_temp_uploads")
                os.makedirs(emp_uploads_dir, exist_ok=True)

                for f in emp_uploaded_files:
                    fid = getattr(f, "file_id", None) or f"{f.name}:{f.size}"
                    if fid in _dismissed_fids:
                        continue
                    safe_fname = re.sub(r'[<>:"/\\|?*]+', "_", str(f.name or "attachment")).strip() or "attachment"
                    save_path = os.path.join(emp_uploads_dir, safe_fname)
                    try:
                        raw_bytes = f.getvalue()
                        if not raw_bytes:
                            st.warning(f"⚠️ الملف {safe_fname} فارغ (0 بايت) وتم تخطيه.")
                            continue
                        with open(save_path, "wb") as out_f:
                            out_f.write(raw_bytes)
                            out_f.flush()
                            try:
                                os.fsync(out_f.fileno())
                            except Exception:
                                pass
                        if save_path not in emp_saved_attachments:
                            emp_saved_attachments.append(save_path)
                        _att_fids_map.setdefault(save_path, set()).add(fid)
                    except Exception as err:
                        st.error(f"❌ خطأ في حفظ المرفق {f.name}: {err}")

            st.session_state.wa_emp_saved_attachments = emp_saved_attachments
            st.session_state.wa_emp_dismissed_fids = _dismissed_fids
            st.session_state.wa_emp_att_fids_map = _att_fids_map

            # 3) عرض جميع المرفقات المحفوظة والجاهزة للإرسال مع النوع والحجم وزر الحذف الفعال
            if emp_saved_attachments:
                att_hdr1, att_hdr2 = st.columns([3.2, 1.2])
                with att_hdr1:
                    st.markdown(f"**📎 {'المرفقات الجاهزة للإرسال مع الرسالة:' if is_ar else 'Attachments Ready to Send:'}** ({len(emp_saved_attachments)})")
                with att_hdr2:
                    if st.button("🗑️ " + ("مسح جميع المرفقات" if is_ar else "Clear All"), key="clear_all_emp_atts", width="stretch"):
                        for _p in emp_saved_attachments:
                            _dismissed_fids.update(_att_fids_map.get(_p, set()))
                        st.session_state.wa_emp_saved_attachments = []
                        st.session_state.wa_emp_dismissed_fids = _dismissed_fids
                        st.session_state.wa_emp_att_fids_map = {}
                        st.session_state.wa_emp_uploader_ver = _up_ver + 1
                        flash_toast(
                            "تم مسح جميع المرفقات بنجاح" if is_ar else "All attachments cleared successfully",
                            "success",
                        )
                        st.rerun()

                for idx, att_path in enumerate(emp_saved_attachments):
                    col_att1, col_att2 = st.columns([4.5, 0.8])
                    with col_att1:
                        file_name = os.path.basename(att_path)
                        file_ext = os.path.splitext(file_name)[1].lower()
                        try:
                            _fbytes = os.path.getsize(att_path)
                            _fsz = f"{_fbytes / (1024*1024):.2f} MB" if _fbytes >= 1024*1024 else f"{_fbytes / 1024:.1f} KB"
                        except Exception:
                            _fsz = ""
                        if file_ext in ['.mp4', '.mov', '.avi', '.mkv', '.webm', '.3gp', '.m4v']:
                            icon = "🎥 [فيديو]" if is_ar else "🎥 [Video]"
                        elif file_ext in ['.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp']:
                            icon = "🖼️ [صورة]" if is_ar else "🖼️ [Image]"
                        elif file_ext in ['.mp3', '.wav', '.m4a', '.ogg', '.aac', '.opus', '.amr', '.flac']:
                            icon = "🎵 [صوت]" if is_ar else "🎵 [Audio]"
                        elif file_ext == '.pdf':
                            icon = "📄 [PDF]"
                        else:
                            icon = "📄 [مستند]" if is_ar else "📄 [Document]"
                        st.markdown(
                            f"<div style='background: rgba(0, 229, 255, 0.08); border: 1px solid rgba(0, 229, 255, 0.3); border-radius: 8px; padding: 6px 12px; margin-bottom: 4px;'>"
                            f"<b>{icon}</b> {html.escape(file_name)} <span style='color: #00E5FF;'>({_fsz})</span>"
                            f"</div>",
                            unsafe_allow_html=True
                        )
                    with col_att2:
                        if st.button("❌", key=f"del_emp_att_{idx}_{hash(att_path) & 0xFFFF}", help="حذف المرفق"):
                            _removed = emp_saved_attachments.pop(idx)
                            _dismissed_fids.update(_att_fids_map.pop(_removed, set()))
                            st.session_state.wa_emp_saved_attachments = emp_saved_attachments
                            st.session_state.wa_emp_dismissed_fids = _dismissed_fids
                            st.session_state.wa_emp_att_fids_map = _att_fids_map
                            flash_toast(
                                "تم حذف المرفق بنجاح" if is_ar else "Attachment deleted successfully",
                                "success",
                            )
                            st.rerun()

            has_attachments = bool(st.session_state.get('wa_emp_saved_attachments', []))

            # 🛡️ إشعار وتنبيه الأمان لمكافحة الحظر عند وجود مرفقات
            if has_attachments:
                st.markdown(f"""
                <div style="background: rgba(255, 170, 0, 0.08); border: 1.5px solid rgba(255, 170, 0, 0.4); border-radius: 12px; padding: 12px 18px; margin: 12px 0;">
                    <div style="color: #FFA500; font-weight: 700; font-size: 0.95rem; margin-bottom: 4px;">
                        🛡️ {'تم تفعيل درع الأمان التلقائي لمرفقات الوسائط (صور / فيديوهات / PDF)' if is_ar else 'Media Anti-Ban Shield Activated'}
                    </div>
                    <div style="color: #E0E0E0; font-size: 0.85rem; line-height: 1.5;">
                        {'⚠️ <b>تنبيه لحماية الحساب من الحظر:</b> إرسال الوسائط والمستندات يتطلب وقتاً أطول لرفع البيانات ومعالجتها على خوادم واتساب ويخضع لرقابة صارمة من خوارزميات مكافحة السبام.<br>✅ <b>تم تفعيل فترات التهدئة الآمنة:</b> تم ضبط أدنى وقت انتظار بين <b>45 إلى 90 ثانية</b> مع استراحة دورية كل عدة رسائل لحماية رقمك تماماً من الحظر.' if is_ar else '⚠️ <b>Anti-ban notice:</b> Sending media & documents requires longer upload times and strict anti-spam pacing.<br>✅ Safe auto-delays and periodic batch breaks have been enabled to protect your account.'}
                    </div>
                </div>
                """, unsafe_allow_html=True)

            # 🛡️ Anti-ban Settings
            st.markdown(f"#### ⚙️ {'إعدادات الأمان والتأخير ومكافحة الحظر' if is_ar else 'Safety, Delay & Anti-Ban Settings'}")
            
            # إضافة وضع الإرسال (Presets)
            preset_mode = st.radio(
                "وضع الإرسال" if is_ar else "Sending Mode",
                ["🛡️ آمن (موصى به)", "⚡ سريع", "⚖️ متوازن"],
                horizontal=True,
                key="emp_preset_mode"
            )
            
            if preset_mode == "🛡️ آمن (موصى به)":
                def_min, def_max = 45, 90
                def_break, def_pause = 8, 4
            elif preset_mode == "⚡ سريع":
                def_min, def_max = 25, 45
                def_break, def_pause = 15, 3
            else:  # متوازن
                def_min, def_max = 30, 60
                def_break, def_pause = 10, 3
            
            # تعديل القيم حسب المرفقات
            if has_attachments:
                def_min = max(def_min, 45)
                def_max = max(def_max, 90)
                def_break = max(def_break, 8)
                def_pause = max(def_pause, 4)
            
            c_d1, c_d2, c_d3, c_d4 = st.columns(4)
            with c_d1:
                min_allowed = 20
                emp_min_delay = st.number_input(
                    "أدنى تأخير (ثانية)" if is_ar else "Min delay (s)",
                    min_value=min_allowed, max_value=300, value=def_min,
                    help="الحد الأدنى الآمن للانتظار بين كل رسالة (أعلى عند إرسال المرفقات لحماية الرقم)",
                    key="emp_min_delay_val"
                )
            with c_d2:
                min_max_allowed = max(emp_min_delay + 5, 25)
                emp_max_delay = st.number_input(
                    "أقصى تأخير (ثانية)" if is_ar else "Max delay (s)",
                    min_value=min_max_allowed, max_value=600, value=max(def_max, min_max_allowed),
                    help="الحد الأقصى للتأخير العشوائي بين الرسائل (لمحاكاة السلوك البشري الطبيعي)",
                    key="emp_max_delay_val"
                )
            with c_d3:
                emp_batch_break = st.number_input(
                    "استراحة كل (رسائل)" if is_ar else "Pause every (msgs)",
                    min_value=3, max_value=50, value=def_break,
                    help="التوقف لأخذ استراحة أمان لمحاكاة السلوك البشري الطبيعي",
                    key="emp_batch_break_val"
                )
            with c_d4:
                emp_batch_pause_mins = st.number_input(
                    "مدة الاستراحة (دقائق)" if is_ar else "Pause duration (min)",
                    min_value=2, max_value=20, value=def_pause,
                    help="مدة الاستراحة الأمنية بين الدفعات",
                    key="emp_batch_pause_mins"
                )

            # 🚀 Send / Stop Controls
            st.markdown("---")
            is_sending = st.session_state.get('wa_emp_running', False)
            btn_box1, btn_box2 = st.columns([1, 2])

            with btn_box1:
                if is_sending:
                    if st.button("🛑 " + ("إيقاف الإرسال" if is_ar else "Stop Sending"), type="primary", width='stretch', key="btn_stop_emp_send"):
                        st.session_state.wa_emp_running = False
                        try:
                            track_current_action(
                                "whatsapp_stop",
                                summary_ar=f"إيقاف إرسال واتساب للعملاء عند الرسالة {st.session_state.get('wa_emp_idx', 0) + 1}",
                                summary_en=f"Stopped WhatsApp customer sending at message {st.session_state.get('wa_emp_idx', 0) + 1}",
                                target="حملة العملاء",
                                details={"mode": "customers", "index": st.session_state.get('wa_emp_idx', 0) + 1, "total": len(st.session_state.get('wa_emp_targets', []))},
                                page_override="whatsapp_marketing",
                            )
                        except Exception:
                            pass
                        st.toast("🛑 " + ("تم إيقاف الإرسال" if is_ar else "Sending stopped"))
                        st.rerun()
                else:
                    ready_to_send = (pending_count > 0) and (bool(emp_message.strip()) or has_attachments)
                    att_label = f" ({len(st.session_state.wa_emp_saved_attachments)} مرفقات)" if has_attachments else ""
                    btn_send_label = f"📨 {'إرسال إلى' if is_ar else 'Send to'} {pending_count} {'عميل' if is_ar else 'clients'}{att_label}"
                    if st.button(btn_send_label, disabled=not ready_to_send, type="primary", width='stretch', key="btn_start_emp_send"):
                        if is_mobile_app:
                            _mob_emp_att_saved = [
                                str(p) for p in (st.session_state.get('wa_emp_saved_attachments', []) or []) if p
                            ]
                            _mob_emp_att_paths = [p for p in _mob_emp_att_saved if os.path.isfile(p)]
                            st.session_state.wa_emp_saved_attachments = _mob_emp_att_paths
                            _mob_emp_att_payload = _register_mobile_wa_attachments(_mob_emp_att_paths) if _mob_emp_att_paths else []
                            if _mob_emp_att_paths and len(_mob_emp_att_payload) < len(_mob_emp_att_paths):
                                st.warning(
                                    "⚠️ " + (
                                        f"تم تجهيز {len(_mob_emp_att_payload)} من أصل {len(_mob_emp_att_paths)} مرفق للجوال."
                                        if is_ar else
                                        f"Prepared {len(_mob_emp_att_payload)} of {len(_mob_emp_att_paths)} attachments for mobile."
                                    )
                                )
                            if _mob_emp_att_payload:
                                _remember_mobile_wa_attachment_paths(_mob_emp_att_paths)
                            elif bool(has_attachments):
                                st.error(
                                    "❌ " + (
                                        "تعذر تجهيز المرفقات للجوال — يرجى إعادة رفع المرفقات ثم المحاولة مرة أخرى."
                                        if is_ar else
                                        "Could not prepare attachments for mobile — please re-upload and try again."
                                    )
                                )
                                st.stop()
                            mob_emp_queue = []
                            _mob_seen_hashes = set()
                            _mob_nonce = f"mob_{int(time.time())}"
                            for _mq_i, cl in enumerate(st.session_state.get('wa_emp_targets', [])):
                                if cl.get('is_sent', False):
                                    continue
                                cl_name = _resolve_target_send_name(cl, is_ar=is_ar)
                                cl_phone = str(cl.get('phone', '') or '').strip()
                                if not cl_phone:
                                    continue
                                cl_msg = compose_employer_message(
                                    emp_message,
                                    cl,
                                    vary=bool(auto_vary_emp),
                                    msg_index=_mq_i,
                                    seed_key=f"{_mob_nonce}:{cl_phone}",
                                    exclude_hashes=_mob_seen_hashes,
                                    is_ar=is_ar,
                                )
                                _mob_seen_hashes.add(employer_body_hash(cl_msg))
                                _q_item = {"name": cl_name, "phone": cl_phone, "message": cl_msg.strip()}
                                if _mob_emp_att_payload:
                                    _q_item["attachments"] = _mob_emp_att_payload
                                mob_emp_queue.append(_q_item)
                            try:
                                track_current_action(
                                    "whatsapp_send",
                                    summary_ar=f"بدء إرسال واتساب الجوال للعملاء: {len(mob_emp_queue)} عميل" + (f" — مع {len(_mob_emp_att_payload)} مرفق" if _mob_emp_att_payload else ""),
                                    summary_en=f"Started mobile WhatsApp customer campaign: {len(mob_emp_queue)} clients" + (f" — with {len(_mob_emp_att_payload)} attachment(s)" if _mob_emp_att_payload else ""),
                                    target=f"{len(mob_emp_queue)} عميل",
                                    details={"mode": "customers_mobile", "pending": len(mob_emp_queue), "pkg": emp_mobile_wa_pkg, "attachments": len(_mob_emp_att_payload)},
                                    page_override="whatsapp_marketing",
                                )
                            except Exception:
                                pass
                            _dispatch_mobile_wa_campaign(mob_emp_queue, emp_mobile_wa_pkg, is_ar, "emp")
                        else:
                            # فحص اتصال واتساب
                            wa_stat = st.session_state.wa_service.get_status() if st.session_state.wa_service else "Stopped"
                            if wa_stat != "Connected":
                                st.error("⚠️ " + ("يرجى تشغيل محرك واتساب والاتصال أولاً" if is_ar else "WhatsApp is not connected!"))
                            else:
                                st.session_state.wa_emp_running = True
                                st.session_state.wa_emp_idx = 0
                                st.session_state.wa_emp_campaign_nonce = f"{int(time.time())}_{random.randint(1000, 9999)}"
                                st.session_state.wa_emp_sent_body_hashes = set()
                                st.session_state.wa_emp_cached_msgs = {}
                                try:
                                    _att_n = len(st.session_state.get('wa_emp_saved_attachments', []) or [])
                                    _phones_prev = [f"{t.get('name', '')} — {t.get('phone', '')}" for t in st.session_state.get('wa_emp_targets', []) if not t.get('is_sent', False)][:5]
                                    track_current_action(
                                        "whatsapp_send",
                                        summary_ar=f"بدء إرسال واتساب للعملاء: {pending_count} عميل" + (f" — مع {_att_n} مرفق" if _att_n else "") + (f" — الرسالة: {str(emp_message or '')[:150]}" if str(emp_message or '').strip() else ""),
                                        summary_en=f"Started WhatsApp customer campaign: {pending_count} clients" + (f" — with {_att_n} attachment(s)" if _att_n else "") + (f" — message: {str(emp_message or '')[:150]}" if str(emp_message or '').strip() else ""),
                                        target=f"{pending_count} عميل",
                                        details={"mode": "customers", "pending": pending_count, "total": len(st.session_state.get('wa_emp_targets', [])), "attachments": _att_n, "message_preview": str(emp_message or '')[:200], "sample": _phones_prev},
                                        page_override="whatsapp_marketing",
                                    )
                                except Exception:
                                    pass
                                st.rerun()

            if is_mobile_app and st.session_state.get("_mobile_wa_last_queue_emp"):
                _render_mobile_quick_send_list(
                    st.session_state.get("_mobile_wa_last_queue_emp", []),
                    emp_mobile_wa_pkg,
                    is_ar,
                    "emp",
                )

            # ══════════════════════════════════════════════════════════
            # 🚀 حلقة الإرسال المباشرة لواتساب للعملاء (مع دعم المرفقات والأمان)
            # ══════════════════════════════════════════════════════════
            if is_sending:
                targets_to_send = st.session_state.wa_emp_targets
                total_t = len(targets_to_send)
                curr_idx = st.session_state.get('wa_emp_idx', 0)

                # البحث عن أول رقم لم يتم إرساله بدءاً من curr_idx
                while curr_idx < total_t and targets_to_send[curr_idx].get('is_sent', False):
                    curr_idx += 1
                st.session_state.wa_emp_idx = curr_idx

                if curr_idx >= total_t:
                    st.session_state.wa_emp_running = False
                    st.balloons()
                    st.success("🎉 " + ("اكتمل إرسال الرسائل والمرفقات لجميع العملاء بنجاح!" if is_ar else "All customer messages & attachments sent!"))
                    time.sleep(1)
                    st.rerun()
                else:
                    current_client = targets_to_send[curr_idx]
                    c_name = _resolve_target_send_name(current_client, is_ar=is_ar)
                    c_phone = current_client.get('phone', '')
                    saved_attachments = st.session_state.get('wa_emp_saved_attachments', [])

                    # بطاقة حالة الإرسال المباشرة مع تفاصيل المرفقات
                    st.progress((curr_idx + 1) / total_t)
                    att_info_html = ""
                    if saved_attachments:
                        att_names = ", ".join([os.path.basename(p) for p in saved_attachments])
                        att_info_html = f"""
                        <div style="margin-top: 6px; font-size: 0.88rem; color: #00E5FF;">
                            📎 <b>{'المرفقات الملحقة بالرسالة' if is_ar else 'Attached files'}:</b> {att_names}
                        </div>
                        """

                    st.markdown(f"""
                    <div style="background: rgba(0, 255, 100, 0.05); padding: 16px 20px; border-radius: 14px; border: 1.5px solid rgba(0, 255, 100, 0.3); margin: 12px 0;">
                        <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px;">
                            <span style="color: #00FF88; font-weight: 700; font-size: 1.05rem;">📤 {'جاري الإرسال للعميل' if is_ar else 'Sending to'}: {curr_idx + 1} / {total_t}</span>
                            <span style="color: #D4AF37; font-weight: 700; font-size: 1.05rem;">⌛ {'متبقٍ' if is_ar else 'Remaining'}: {total_t - (curr_idx + 1)}</span>
                        </div>
                        <div style="color: #FFFFFF; font-size: 0.95rem;">
                            👤 <strong>{c_name}</strong> · 📱 <span style="font-family: monospace; color: #00FF88;">{c_phone}</span>
                        </div>
                        {att_info_html}
                    </div>
                    """, unsafe_allow_html=True)

                    # تجهيز نص الرسالة وتخصيصه للعميل — الترحيب حسب النوع + تنويع مضاد للحظر بنفس المعنى
                    _camp_nonce = str(st.session_state.get("wa_emp_campaign_nonce") or "emp_run")
                    _sent_body_hashes = st.session_state.setdefault("wa_emp_sent_body_hashes", set())
                    _cached_msgs = st.session_state.setdefault("wa_emp_cached_msgs", {})
                    _msg_tpl_hash = hashlib.sha256(str(emp_message or "").encode("utf-8")).hexdigest()[:10]
                    _cache_key = f"{_camp_nonce}:{curr_idx}:{c_phone}:{_msg_tpl_hash}:{int(bool(auto_vary_emp))}"
                    if _cache_key in _cached_msgs:
                        personalized_msg = _cached_msgs[_cache_key]
                    else:
                        personalized_msg = compose_employer_message(
                            emp_message,
                            current_client,
                            vary=bool(auto_vary_emp),
                            msg_index=curr_idx,
                            seed_key=f"{_camp_nonce}:{c_phone}",
                            exclude_hashes=_sent_body_hashes,
                            is_ar=is_ar,
                        )
                        _cached_msgs[_cache_key] = personalized_msg
                        _sent_body_hashes.add(employer_body_hash(personalized_msg))

                    # إرسال الرسالة والمرفقات عبر محرك واتساب
                    spin_text = f"🚀 {'جاري إرسال الرسالة والمرفقات إلى' if is_ar else 'Sending message & attachments to'} {c_name} ({c_phone})..." if saved_attachments else f"🚀 {'جاري الإرسال إلى' if is_ar else 'Sending to'} {c_name} ({c_phone})..."
                    import inspect as _insp
                    try:
                        _vg = "verbatim" in _insp.signature(st.session_state.wa_service.send_message).parameters
                    except Exception:
                        _vg = False
                    _vkw = {"verbatim": True} if _vg else {}

                    # التحقق من حالة الخدمة قبل الإرسال
                    if not st.session_state.wa_service or not getattr(st.session_state.wa_service, 'driver', None):
                        ok_send = False
                        log_detail = "محرك واتساب غير متصل (يرجى تشغيل المحرك أولاً)"
                        st.error("❌ محرك واتساب غير متصل! يرجى الضغط على 'Start Engine' أولاً")
                    else:
                        with st.spinner(spin_text):
                            ok_send, log_detail = st.session_state.wa_service.send_message(
                                c_phone,
                                personalized_msg,
                                attachment_path=saved_attachments if saved_attachments else None,
                                **_vkw,
                            )

                    # ⏸️ استراحة أمان مؤقتة (لا فشل لهذا الرقم ولا تقدّم في المؤشر):
                    # عدّاد تنازلي ثم استئناف تلقائي من نفس العميل — لا إيقاف نهائي إلا عند آخر رقم
                    _pause = _wa_parse_safety_pause(log_detail) if not ok_send else None
                    if _pause:
                        _p_kind, _p_secs, _p_reason = _pause
                        st.session_state.wa_logs.append({
                            "idx": curr_idx + 1,
                            "name": c_name,
                            "phone": c_phone,
                            "status": f"⏸️ استراحة أمان مؤقتة ({_p_reason}) — سيُستأنف تلقائياً لنفس الرقم",
                            "ok": True,
                            "attachments_count": len(saved_attachments) if saved_attachments else 0,
                            "attachments_status": "استراحة أمان",
                            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        })
                        _pause_done = _wa_safety_pause_countdown(_p_kind, _p_secs, _p_reason, 'wa_emp_running')
                        if _pause_done and st.session_state.get('wa_emp_running', False):
                            try:
                                st.session_state.wa_service.resume_after_safety_pause(_p_kind)
                            except Exception:
                                pass
                            st.toast("▶️ " + ("استئناف الإرسال تلقائياً من نفس الرقم" if is_ar else "Auto-resuming from the same number"), icon="▶️")
                        st.rerun()

                    # تسجيل النتيجة في سجل الإرسال العام مع تفاصيل المرفقات
                    _already_has_att_text = ("مرفق" in str(log_detail or ""))
                    att_summary = f" (مع {len(saved_attachments)} مرفق)" if (saved_attachments and ok_send and not _already_has_att_text) else ""
                    att_status = "تم الإرسال" if ok_send else "فشل الإرسال"
                    log_entry = {
                        "idx": curr_idx + 1,
                        "name": c_name,
                        "phone": c_phone,
                        "status": f"{log_detail}{att_summary}" if ok_send else f"فشل ({log_detail})",
                        "ok": ok_send,
                        "attachments_count": len(saved_attachments) if saved_attachments else 0,
                        "attachments_status": att_status,
                        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    }
                    st.session_state.wa_logs.append(log_entry)
                    try:
                        _wa_emp_log_sig = f"emp:{st.session_state.wa_emp_idx}:{c_phone}"
                        if st.session_state.get("_activity_wa_last_send_sig") != _wa_emp_log_sig:
                            st.session_state["_activity_wa_last_send_sig"] = _wa_emp_log_sig
                            track_current_action(
                                "whatsapp_send_message",
                                summary_ar=("إرسال رسالة واتساب" if ok_send else "فشل إرسال رسالة واتساب") + f" إلى {c_name} — {c_phone}" + att_summary + ("" if ok_send else f" — {str(log_detail)[:140]}"),
                                summary_en=("Sent WhatsApp message" if ok_send else "Failed to send WhatsApp message") + f" to {c_name} — {c_phone}" + (f" (with {len(saved_attachments)} attachment(s))" if (saved_attachments and ok_send) else "") + ("" if ok_send else f" — {str(log_detail)[:140]}"),
                                target=f"{c_name} — {c_phone}",
                                details={
                                    "mode": "customers", "name": c_name, "phone": c_phone, "ok": bool(ok_send),
                                    "index": curr_idx + 1, "total": total_t,
                                    "attachments": len(saved_attachments) if saved_attachments else 0,
                                    "message_preview": str(personalized_msg)[:200],
                                    "error": "" if ok_send else str(log_detail)[:160],
                                },
                                page_override="whatsapp_marketing",
                            )
                    except Exception:
                        pass

                    if ok_send:
                        st.session_state.wa_emp_targets[curr_idx]['is_sent'] = True
                        st.session_state.wa_history.add(c_phone)
                        save_wa_history(st.session_state.wa_history)

                    # ⏸️ أخطاء الأمان عولجت أعلاه كاستراحات مؤقتة مع استئناف تلقائي —
                    # هنا نتقدم للرقم التالي دائماً (التوقف النهائي الوحيد عند آخر رقم)
                    if True:
                        st.session_state.wa_emp_idx = curr_idx + 1
                        
                        # حساب التأخير العشوائي الذكي بين الرسائل (حماية الحساب ضد الحظر)
                        if st.session_state.wa_emp_idx < total_t:
                            # فحص استراحة الدفعات
                            is_break = (emp_batch_break > 0 and st.session_state.wa_emp_idx % emp_batch_break == 0)
                            if is_break:
                                delay_sec = int(emp_batch_pause_mins * 60)
                                break_msg = f"🛡️ استراحة دفعات أمان دورية لحماية الحساب ({emp_batch_pause_mins} دقيقة)"
                            else:
                                low_s = max(30 if saved_attachments else 20, int(emp_min_delay))
                                high_s = max(low_s + 5, int(emp_max_delay))
                                delay_sec = random.randint(low_s, high_s)
                                # إضافة تشتيت عشوائي ذكي (Jitter) لمحاكاة السلوك البشري الطبيعي
                                delay_sec = max(low_s, delay_sec + random.randint(-2, 3))
                                media_tag = " (محملة بمرفقات)" if saved_attachments else ""
                                break_msg = f"⏳ انتظار أمان ذكي لحماية الحساب من الحظر{media_tag} ({delay_sec} ثانية)"

                            # عداد تنازلي تفاعلي أنيق
                            timer_ph = st.empty()
                            timer_color = "#FFA500" if saved_attachments else "#00E5FF"
                            for rem in range(delay_sec, 0, -1):
                                if not st.session_state.get('wa_emp_running', False):
                                    break
                                m, s = divmod(rem, 60)
                                timer_str = f"{m:02d}:{s:02d}" if m > 0 else f"{s} ثانية"
                                timer_ph.markdown(f"""
                                <div style="background: rgba(0, 229, 255, 0.05); border: 1.5px solid {timer_color}; border-radius: 14px; padding: 15px; text-align: center; margin: 10px 0;">
                                    <div style="color: {timer_color}; font-weight: 700; font-size: 1.05rem;">{break_msg}</div>
                                    <div style="font-size: 2.2rem; font-weight: 800; color: #FFFFFF; font-family: monospace; margin: 5px 0;">{timer_str}</div>
                                    <div style="font-size: 0.8rem; color: #AAA;">🛡️ حماية متقدمة ضد الحظر التلقائي من خوارزميات واتساب</div>
                                </div>
                                """, unsafe_allow_html=True)
                                time.sleep(1)
                            timer_ph.empty()

                        if st.session_state.get('wa_emp_running', False):
                            st.rerun()

        else:
            st.info("💡 " + ("يرجى اختيار مصدر البيانات بالأعلى واستخراج قائمة العملاء للبدء في كتابة الرسالة والإرسال." if is_ar else "Please choose a data source and extract customer list to begin."))

        # ──────────────────────────────────────────────────────────────
        # 3. سجل الإرسال الحديث ببطاقات أنيقة (Send Log)
        # ──────────────────────────────────────────────────────────────
        if st.session_state.get('wa_logs', []):
            st.markdown("---")
            with st.expander(lbl['log_title'], expanded=True):
                lg_col1, lg_col2 = st.columns([3, 1])
                with lg_col2:
                    if st.button(lbl['delete_log'], width='stretch', key="emp_clear_log_btn"):
                        try:
                            track_current_action(
                                "whatsapp_clear_log",
                                summary_ar=f"مسح سجل إرسال الواتساب للعملاء ({len(st.session_state.get('wa_logs', []))} سجل)",
                                summary_en=f"Cleared WhatsApp customer send log ({len(st.session_state.get('wa_logs', []))} entries)",
                                target="سجل الإرسال",
                                details={"mode": "customers", "entries": len(st.session_state.get('wa_logs', []))},
                                page_override="whatsapp_marketing",
                            )
                        except Exception:
                            pass
                        st.session_state.wa_logs = []
                        flash_toast(
                            "تم مسح سجل الإرسال بنجاح" if is_ar else "Send log cleared successfully",
                            "success",
                        )
                        st.rerun()
                
                for entry in reversed(st.session_state.wa_logs):
                    if isinstance(entry, str):
                        st.text(entry)
                        continue
                    status_cls = "status-success" if entry.get('ok') else "status-error"
                    status_t = entry.get('status', '')
                    att_count = entry.get('attachments_count', 0)
                    att_status = entry.get('attachments_status', '')
                    att_info = f" | 📎 {att_count} مرفق ({att_status})" if att_count > 0 else ""
                    st.markdown(f"""
                    <div class="log-card">
                        <div class="log-info">
                            <div class="log-name">{entry.get('name', 'عميل')}</div>
                            <div class="log-phone">📱 {entry.get('phone', '')}</div>
                        </div>
                        <div class="log-status-group">
                            <div class="log-status">
                                <span class="status-badge {status_cls}">{status_t}</span>
                                <span class="log-time">🕒 {entry.get('time', '')}</span>
                            </div>
                            <div class="log-attachments">
                                <span style="color: #bbb; font-size: 0.85rem;">{att_info}</span>
                            </div>
                        </div>
                    </div>
                    """, unsafe_allow_html=True)

        return


    # === Original WhatsApp Marketing (2026) ===
    # 1. Connection Status (On Android Mobile App: auto-linked directly to phone's WhatsApp without QR!)
    if is_mobile_app:
        mkt_mobile_wa_pkg = _render_mobile_wa_connection_panel(is_ar, "mkt")
        status = "Connected"
    else:
        mkt_mobile_wa_pkg = ""
        status = st.session_state.wa_service.get_status()
        c1, c2, c3 = st.columns([2, 1, 1])
        with c1:
            if status == "Connected": st.success(lbl['connected'])
            elif status == "Awaiting Login": st.warning(lbl['awaiting'])
            elif status == "Loading...": st.info(lbl['loading'])
            else:
                st.error(lbl['stopped'])
                if getattr(st.session_state.wa_service, 'last_error', ''):
                    with st.expander("🔍 تفاصيل الخطأ التقني | Error Details", expanded=True):
                        st.code(st.session_state.wa_service.last_error, language=None)
                        st.info("💡 نصيحة: تأكد من إغلاق أي متصفح كروم مفتوح في الخلفية وحاول مرة أخرى." if is_ar else "💡 Tip: Make sure to close any background Chrome processes and try again.")
        with c2:
            if st.button(lbl['start_engine'], type="primary", width='stretch'):
                with st.spinner(lbl['starting']):
                    for _qk in ("_wa_qr_poll_cache", "_wa_just_connected_toast", "_wa_verify_tracked_token"):
                        st.session_state.pop(_qk, None)
                    # خدمة المستخدم الحالي (تُنشأ ببروفايله الخاص عند الحاجة)
                    st.session_state.wa_service = ensure_wa_service()
                    if hasattr(st.session_state.wa_service, 'close'):
                        try: st.session_state.wa_service.close()
                        except Exception: pass
                    ok, msg = st.session_state.wa_service.start_driver(headless=True, force_clean=False)
                    try:
                        track_current_action(
                            "whatsapp_start_engine",
                            summary_ar=f"{'تشغيل محرك الواتساب' if ok else 'فشل تشغيل محرك الواتساب'}: {msg}",
                            summary_en=f"{'Started WhatsApp engine' if ok else 'Failed to start WhatsApp engine'}: {msg}",
                            target="محرك الواتساب",
                            details={"ok": bool(ok), "message": str(msg)[:200], "mode": "marketing"},
                            page_override="whatsapp_marketing",
                        )
                    except Exception:
                        pass
                    if ok:
                        st.toast(f"✅ {msg}")
                        st.rerun()
                    else:
                        st.error(f"❌ {msg}")
        with c3:
            help_msg = "سيتم مسح بيانات تسجيل الدخول بالكامل. ستحتاج لمسح الباركود مرة أخرى." if is_ar else "This will clear all login data. You will need to scan the QR code again."
            if st.button(lbl['full_reset'], width='stretch', help=help_msg):
                with st.spinner(lbl['resetting']):
                    for _qk in ("_wa_qr_poll_cache", "_wa_just_connected_toast", "_wa_verify_tracked_token"):
                        st.session_state.pop(_qk, None)
                    # خدمة المستخدم الحالي (تُنشأ ببروفايله الخاص عند الحاجة)
                    st.session_state.wa_service = ensure_wa_service()
                    if hasattr(st.session_state.wa_service, 'close'):
                        try: st.session_state.wa_service.close()
                        except Exception: pass
                    ok, msg = st.session_state.wa_service.start_driver(headless=True, force_clean=True)
                    try:
                        track_current_action(
                            "whatsapp_reset_engine",
                            summary_ar=f"إعادة تهيئة محرك الواتساب (مسح بيانات الدخول): {msg}",
                            summary_en=f"Reset WhatsApp engine (cleared login data): {msg}",
                            target="محرك الواتساب",
                            details={"ok": bool(ok), "message": str(msg)[:200], "mode": "marketing"},
                            page_override="whatsapp_marketing",
                        )
                    except Exception:
                        pass
                    if ok:
                        flash_toast(
                            msg or ("تم مسح بيانات الدخول بنجاح" if is_ar else "Login data cleared successfully"),
                            "success",
                        )
                        st.rerun()
                    else:
                        st.error(f"❌ {msg}")

    # 2. QR CODE SECTION (Desktop PC only — automatic verification on link)
    if (not is_mobile_app) and (status in ["Awaiting Login", "Loading..."]) and st.session_state.wa_service and st.session_state.wa_service.driver:
        _wa_qr_auto_connect_fragment_mkt(is_ar, lbl)

    if status == "Connected" and st.session_state.pop("_wa_just_connected_toast", False):
        _pending_toast = pop_flash_toast()
        if _pending_toast:
            st.toast(_pending_toast[0])

    # 3. INPUT + BROADCAST
    if status == "Connected" or st.session_state.get('wa_running', False):
        st.markdown("---")
        # 🛡️ شريط الأمان وإحصائيات اليوم وزر فك القفل في وضع ماركتنج
        m_sec1, m_sec2 = st.columns([3, 1])
        with m_sec1:
            stats_m = st.session_state.wa_service.get_daily_stats() if st.session_state.wa_service else {}
            ok_m = stats_m.get('sent_ok', 0)
            fail_m = stats_m.get('sent_fail', 0)
            inval_m = stats_m.get('invalid_numbers', 0)
            st.markdown(
                f'<div style="background: rgba(0,255,136,0.06); padding: 10px 15px; border-radius: 10px; border: 1px solid rgba(0,255,136,0.2); font-size: 0.9rem;">'
                f'🛡️ <b>{"درع الحماية من الحظر" if is_ar else "Anti-Ban Shield"}:</b> '
                f'{"تم إرسال اليوم" if is_ar else "Today Sent"}: <span style="color:#00FF88; font-weight:bold;">{ok_m}</span> | '
                f'{"محاولات فاشلة" if is_ar else "Failed"}: <span style="color:#FF6B6B; font-weight:bold;">{fail_m}</span> | '
                f'{"أرقام غير صالحة" if is_ar else "Invalid"}: <span style="color:#FFA500; font-weight:bold;">{inval_m}</span>'
                f'</div>',
                unsafe_allow_html=True
            )
        with m_sec2:
            if st.button("🔄 " + ("فك قفل الأمان" if is_ar else "Reset Counter"), key="mkt_unblock_btn", help="تصفير عداد الأخطاء وفك أي قفل أمان مؤقت"):
                if st.session_state.wa_service:
                    st.session_state.wa_service.reset_daily_stats()
                    try:
                        track_current_action(
                            "whatsapp_reset_counter",
                            summary_ar="تصفير عداد الأخطاء وفك قفل الحماية (ماركتنج)",
                            summary_en="Reset anti-ban counter and unlocked safety (marketing)",
                            target="عداد الحماية",
                            details={"mode": "marketing"},
                            page_override="whatsapp_marketing",
                        )
                    except Exception:
                        pass
                    st.toast("✅ " + ("تم فك قفل الأمان وتصفير العداد بنجاح" if is_ar else "Anti-ban counters reset successfully!"))
                    st.rerun()

        st.markdown("---")
        
        # --- 🏗️ Linear Layout: Images Top, Main Middle, Review Bottom ---
        top_branding = st.container()
        main_col = st.container()
        review_col = st.container()

        # (Branding images removed from here as requested, keeping current layout container)
        with top_branding:
            pass
        
        with review_col:
            if True:
                # --- 📋 Review Contacts Table (Moved under Send Button) ---
                if st.session_state.wa_review_targets:
                    pending_list = [trg for trg in st.session_state.wa_review_targets if not trg['is_sent']]
                    excluded_list = [trg for trg in st.session_state.wa_review_targets if trg['is_sent']]
                    
                    st.markdown("##### " + lbl['review_section'])
                    
                    # 1. READY LIST (Items NOT checked)
                    if pending_list:
                        with st.expander(f"📥 {lbl['total_pending'].format(len(pending_list))}", expanded=True):
                            to_delete = []
                            with st.container(height=350):
                                for i, trg in enumerate(st.session_state.wa_review_targets):
                                    if trg['is_sent']: continue
                                    r_c1, r_c_edit, r_c2 = st.columns([3.6, 0.7, 0.7])
                                    # Use simplified display for sidebar
                                    if r_c1.checkbox(f"{trg['name']} ({trg['phone'][-4:]})", value=False, key=f"trg_pending_{i}_{trg['phone']}"):
                                        st.session_state.wa_review_targets[i]['is_sent'] = True
                                        st.session_state.wa_history.add(trg['phone'])
                                        save_wa_history(st.session_state.wa_history)
                                        st.rerun()
                                    if r_c_edit.button("✏️", key=f"trg_edit_p_{i}_{trg['phone']}", help="تعديل أو حذف الرقم" if is_ar else "Edit or delete phone"):
                                        st.session_state["_wa_target_edit_ctx"] = {
                                            "list_key": "wa_review_targets",
                                            "idx": i,
                                            "is_ar": is_ar,
                                        }
                                        _wa_target_edit_dialog()
                                    if r_c2.button("🗑️", key=f"trg_del_p_{i}_{trg['phone']}"):
                                        to_delete.append(i)
                            
                            if to_delete:
                                for idx in sorted(to_delete, reverse=True):
                                    deleted_item = st.session_state.wa_review_targets.pop(idx)
                                    if st.session_state.wa_data is not None and 'idx' in deleted_item:
                                        st.session_state.wa_data = st.session_state.wa_data.drop(deleted_item['idx'])
                                flash_toast(
                                    "تم حذف العميل من القائمة بنجاح" if is_ar else "Customer removed from list successfully",
                                    "success",
                                )
                                st.rerun()

                    # 2. EXCLUDED LIST (Items Checked)
                    if excluded_list:
                        with st.expander(f"✅ {lbl['review_section']} ({len(excluded_list)})", expanded=False):
                            if st.button(lbl['uncheck_all'], width='stretch', key="uncheck_all_side"):
                                for i in range(len(st.session_state.wa_review_targets)):
                                    st.session_state.wa_review_targets[i]['is_sent'] = False
                                st.session_state.wa_history = set()
                                save_wa_history(st.session_state.wa_history)
                                st.rerun()

                            with st.container(height=250):
                                for i, trg in enumerate(st.session_state.wa_review_targets):
                                    if not trg['is_sent']: continue
                                    r_c3, r_c4 = st.columns([4, 1])
                                    clean_id = trg['phone']
                                    if not r_c3.checkbox(f"{trg['name']} ({trg['phone'][-4:]})", value=True, key=f"trg_excl_{i}_{clean_id}"):
                                        st.session_state.wa_review_targets[i]['is_sent'] = False
                                        st.session_state.wa_history.discard(clean_id)
                                        save_wa_history(st.session_state.wa_history)
                                        st.rerun()
                                    if r_c4.button("🗑️", key=f"trg_del_e_{i}_{trg['phone']}"):
                                        deleted_item = st.session_state.wa_review_targets.pop(i)
                                        if st.session_state.wa_data is not None and 'idx' in deleted_item:
                                            st.session_state.wa_data = st.session_state.wa_data.drop(deleted_item['idx'])
                                        flash_toast(
                                            "تم حذف العميل من القائمة بنجاح" if is_ar else "Customer removed from list successfully",
                                            "success",
                                        )
                                        st.rerun()

        with main_col:
            # 🛡️ 2026 Anti-Ban Shield Guidance Banner
            with st.expander("🛡️ " + ("درع الحماية التلقائي وتجنب الحظر (Anti-Ban Shield 2026)" if is_ar else "Anti-Ban Shield & Safety Guide"), expanded=False):
                st.markdown("""
                <div style="background: rgba(0, 255, 136, 0.07); padding: 15px; border-radius: 12px; border: 1px solid rgba(0, 255, 136, 0.3); color: #e0e0e0;">
                    <h5 style="color: #00FF88; margin-top: 0;">✅ التقنيات المفعّلة حمايتها تلقائياً في النظام:</h5>
                    <ul style="font-size: 0.9rem; line-height: 1.6;">
                        <li><b>حقن الرموز غير المرئية (Zero-Width Fingerprinting):</b> يتم تغيير التوقيع المشفر لكل رسالة تلقائياً لمنع خوارزميات واتساب من اكتشاف التكرار.</li>
                        <li><b>دعم الـ Spintax:</b> يمكنك كتابة <code>{مرحباً|أهلاً|السلام عليكم}</code> وسيتم اختيار خيار عشوائي لكل مستلم.</li>
                        <li><b>الطباعة البشرية وتفاعل الماوس:</b> تحاكي حركة الماوس والتأخيرات البشرية العشوائية أثناء الكتابة.</li>
                        <li><b>تمويه أسماء المرفقات:</b> يتم تغيير اسم أي ملف مرفق تلقائياً لمنع اكتشاف بصمة الملفات المتكررة.</li>
                    </ul>
                    <hr style="border-color: rgba(255,255,255,0.1);">
                    <h5 style="color: #FFD700; margin-top: 5px;">⚠️ إرشادات هامة جداً لمنع حظر رقمك:</h5>
                    <ol style="font-size: 0.9rem; line-height: 1.6;">
                        <li><b>مهلة الإرسال:</b> احرص أن تكون المهلة بين <b>30 إلى 60 ثانية</b> على الأقل.</li>
                        <li><b>الاستراحة بين الدفعات:</b> فعّل استراحة (مثلاً: توقف 10 دقائق بعد كل 10 رسائل).</li>
                        <li><b>تدرج الإرسال (Warming Up):</b> للأرقام الجديدة، لا ترسل أكثر من 30-50 رسالة يومياً في البداية.</li>
                        <li><b>تجنب بلاغات السبام:</b> أضف في نهاية رسالتك جملة مثل: <i>(إذا كنت لا ترغب بتلقي الرسائل أرسل إلغاء)</i> لتجنب قيام المستلم بالضغط على زر "إبلاغ وحظر".</li>
                    </ol>
                </div>
                """, unsafe_allow_html=True)

            t_manual, t_xl, t_db = st.tabs([lbl['tab_manual'], lbl['tab_excel'], lbl['tab_db_search']])
            
            rebuild_review = False
            manual_list = []
            with t_manual:
                txt = st.text_area(lbl['paste_numbers'], height=100)
                manual_list, _, _ = validate_numbers(txt)
                if manual_list:
                    if st.session_state.get('wa_last_manual_count', 0) != len(manual_list) or txt != st.session_state.get('wa_last_txt', ''):
                        rebuild_review = True
                        st.session_state.wa_last_manual_count = len(manual_list)
                        st.session_state.wa_last_txt = txt

            with t_xl:
                uploaded = st.file_uploader(lbl['upload_excel'], type=["xlsx"], key=st.session_state.get('wa_upload_key', 'xl_0'))
                if uploaded:
                    df = pd.read_excel(uploaded)
                    if st.session_state.get('wa_last_uploaded_name') != uploaded.name:
                        rebuild_review = True
                        st.session_state.wa_last_uploaded_name = uploaded.name
                        st.session_state.wa_data = df
                    
                    xl_col1, xl_col2 = st.columns([3, 1])
                    display_count = len(st.session_state.wa_review_targets) if st.session_state.wa_review_targets else len(df)
                    with xl_col1: st.success(lbl['loaded_count'].format(display_count))
                    with xl_col2:
                        if st.button(lbl['delete_file'], width='stretch', key="del_xl"):
                            st.session_state.wa_data = None
                            st.session_state.wa_review_targets = []
                            st.session_state.wa_last_uploaded_name = None
                            st.session_state.wa_upload_key = 'xl_1' if st.session_state.get('wa_upload_key') == 'xl_0' else 'xl_0'
                            flash_toast(
                                "تم حذف الملف بنجاح" if is_ar else "File deleted successfully",
                                "success",
                            )
                            st.rerun()
                elif st.session_state.wa_data is not None:
                    xl_col1, xl_col2 = st.columns([3, 1])
                    display_count = len(st.session_state.wa_review_targets) if st.session_state.wa_review_targets else len(st.session_state.wa_data)
                    with xl_col1: st.info(lbl['loaded_count'].format(display_count))
                    with xl_col2:
                        if st.button(lbl['delete_file'], width='stretch', key="del_xl2"):
                            st.session_state.wa_data = None
                            st.session_state.wa_review_targets = []
                            st.session_state.wa_last_uploaded_name = None
                            st.session_state.wa_upload_key = 'xl_1' if st.session_state.get('wa_upload_key') == 'xl_0' else 'xl_0'
                            flash_toast(
                                "تم حذف الملف بنجاح" if is_ar else "File deleted successfully",
                                "success",
                            )
                            st.rerun()

            with t_db:
                from src.core.search import SmartSearchEngine

                st.markdown("#### 🔍 " + ("بحث في قاعدة بيانات العمال" if is_ar else "Search Workers Database"))
                st.caption(
                    "نفس محرك البحث الذكي للعمال — ثم اعتماد النتائج لإرسالها عبر واتساب."
                    if is_ar else
                    "Uses the same Smart Search engine as workers, then loads results for WhatsApp sending."
                )

                with st.expander(t("advanced_filters", lang), expanded=False):
                    st.markdown(f"📅 {t('filter_dates_group', lang)}")
                    fc1, fc2, fc3 = st.columns(3)
                    with fc1:
                        wa_use_age = st.checkbox(("تفعيل " if is_ar else "Enable ") + t("age", lang), key="wa_wrk_use_age")
                        if wa_use_age:
                            wa_age_min = st.number_input("من سن" if is_ar else "From", 1, 100, 16, key="wa_wrk_age_min")
                            wa_age_max = st.number_input("إلى سن" if is_ar else "To", 1, 100, 35, key="wa_wrk_age_max")
                        else:
                            wa_age_min, wa_age_max = 16, 35
                    with fc2:
                        wa_use_contract = st.checkbox(("تفعيل " if is_ar else "Enable ") + t("contract_end", lang), key="wa_wrk_use_contract")
                        if wa_use_contract:
                            wa_contract_range = st.date_input(
                                "Contract Range",
                                (datetime.now().date(), datetime.now().date() + timedelta(days=30)),
                                label_visibility="collapsed",
                                key="wa_wrk_contract_range",
                            )
                        else:
                            wa_contract_range = []
                    with fc3:
                        wa_use_reg = st.checkbox(("تفعيل " if is_ar else "Enable ") + t("registration_date", lang), key="wa_wrk_use_reg")
                        if wa_use_reg:
                            wa_reg_range = st.date_input(
                                "Registration Range",
                                (datetime.now().date().replace(day=1), datetime.now().date()),
                                label_visibility="collapsed",
                                key="wa_wrk_reg_range",
                            )
                        else:
                            wa_reg_range = []

                    st.markdown(f"⚙️ {t('filter_advanced_group', lang)}")
                    sc1, sc2, sc3 = st.columns(3)
                    with sc1:
                        wa_use_expired = st.checkbox(t("expired_filter", lang), key="wa_wrk_expired")
                    with sc2:
                        wa_use_not_working = st.checkbox(t("not_working_no", lang), key="wa_wrk_not_working")
                    with sc3:
                        transfer_options = {
                            "": f"— {t('transfer_all', lang)} —",
                            "First time": t("transfer_1", lang),
                            "Second time": t("transfer_2", lang),
                            "The third time": t("transfer_3", lang),
                            "More than three": t("transfer_more", lang),
                        }
                        selected_transfer_label = st.selectbox(
                            t("transfer_count_label", lang),
                            options=list(transfer_options.values()),
                            key="wa_wrk_transfer_count",
                        )
                        wa_selected_transfer_key = [k for k, v in transfer_options.items() if v == selected_transfer_label][0]

                    tc1, tc2, tc3, tc4, tc5 = st.columns(5)
                    with tc1:
                        wa_use_domestic = st.checkbox(t("domestic_worker_filter", lang), key="wa_wrk_domestic")
                    with tc2:
                        wa_use_no_huroob = st.checkbox(t("no_huroob", lang), key="wa_wrk_no_huroob")
                    with tc3:
                        wa_use_yes_huroob = st.checkbox(t("yes_huroob_label", lang), key="wa_wrk_yes_huroob")
                    with tc4:
                        wa_use_sponsor = st.checkbox(t("sponsor_transfer_yes", lang), key="wa_wrk_sponsor")
                    with tc5:
                        wa_use_outside = st.checkbox(t("work_outside_city", lang), key="wa_wrk_outside")

                    # New: Ready to Work / Iqama Valid / Experience filters
                    nc1, nc2, nc3 = st.columns(3)
                    wa_yes_no_opts = [t("filter_option_all", lang), t("filter_option_yes", lang), t("filter_option_no", lang)]
                    with nc1:
                        st.markdown(f'<div style="font-family: \'Cairo\', sans-serif; font-size: 0.88rem; font-weight: 600; color: #FFFFFF; text-align: right; margin-bottom: 6px;">{t("ready_to_work_filter", lang)}</div>', unsafe_allow_html=True)
                        wa_sel_ready = st.selectbox("", options=wa_yes_no_opts, key="wa_wrk_ready_to_work", label_visibility="collapsed")
                    with nc2:
                        st.markdown(f'<div style="font-family: \'Cairo\', sans-serif; font-size: 0.88rem; font-weight: 600; color: #FFFFFF; text-align: right; margin-bottom: 6px;">{t("iqama_valid_filter", lang)}</div>', unsafe_allow_html=True)
                        wa_sel_iqama = st.selectbox("", options=wa_yes_no_opts, key="wa_wrk_iqama_valid", label_visibility="collapsed")
                    with nc3:
                        st.markdown(f'<div style="font-family: \'Cairo\', sans-serif; font-size: 0.88rem; font-weight: 600; color: #FFFFFF; text-align: right; margin-bottom: 6px;">{t("experience_field_filter", lang)}</div>', unsafe_allow_html=True)
                        wa_exp_placeholder = "مثل: < 1 أو > 5 أو = 3 سنوات" if lang == 'ar' else "e.g. < 1 or > 5 or = 3 years"
                        wa_sel_exp = st.text_input("", placeholder=wa_exp_placeholder, key="wa_wrk_experience_input", label_visibility="collapsed")

                wa_filters = {}
                if wa_use_age:
                    wa_filters.update({"age_enabled": True, "age_min": wa_age_min, "age_max": wa_age_max})
                if wa_use_contract and len(wa_contract_range) == 2:
                    wa_filters.update({
                        "contract_enabled": True,
                        "contract_end_start": wa_contract_range[0],
                        "contract_end_end": wa_contract_range[1],
                    })
                if wa_use_reg and len(wa_reg_range) == 2:
                    wa_filters.update({
                        "date_enabled": True,
                        "date_start": wa_reg_range[0],
                        "date_end": wa_reg_range[1],
                    })
                if wa_use_expired:
                    wa_filters["expired_only"] = True
                if wa_use_not_working:
                    wa_filters["not_working_only"] = True
                if wa_use_no_huroob:
                    wa_filters["no_huroob"] = True
                if wa_use_yes_huroob:
                    wa_filters["yes_huroob"] = True
                if wa_use_sponsor:
                    wa_filters["sponsor_transfer"] = True
                if wa_use_outside:
                    wa_filters["work_outside_city"] = True
                if wa_use_domestic:
                    wa_filters["domestic_worker"] = True
                if wa_selected_transfer_key:
                    wa_filters["transfer_count"] = wa_selected_transfer_key
                # New advanced filters: Ready to Work / Iqama Valid / Experience
                if wa_sel_ready and wa_sel_ready != t("filter_option_all", lang):
                    wa_filters["ready_to_work"] = 'Yes' if 'Yes' in wa_sel_ready else 'No'
                if wa_sel_iqama and wa_sel_iqama != t("filter_option_all", lang):
                    wa_filters["iqama_valid"] = 'Yes' if 'Yes' in wa_sel_iqama else 'No'
                if wa_sel_exp and wa_sel_exp.strip() and wa_sel_exp.strip() != t("filter_option_all", lang):
                    _w_exp_text = wa_sel_exp.strip()
                    _w_exp_m = re.match(r'\s*(<=|>=|<|>|=)\s*(\d+)', _w_exp_text)
                    if _w_exp_m:
                        _w_exp_op = _w_exp_m.group(1)
                        _w_exp_val = int(_w_exp_m.group(2))
                    else:
                        _w_exp_m2 = re.match(r'\s*(\d+)\s*', _w_exp_text)
                        if _w_exp_m2:
                            _w_exp_op = '>='
                            _w_exp_val = int(_w_exp_m2.group(1))
                        else:
                            _w_exp_op = None
                            _w_exp_val = None
                    if _w_exp_val is not None:
                        wa_filters["experience_op"] = _w_exp_op
                        wa_filters["experience_val"] = _w_exp_val

                q_col, btn_col, ref_col = st.columns([4, 1, 1])
                with q_col:
                    wa_worker_q = st.text_input(
                        t("smart_search", lang),
                        placeholder=t("search_placeholder", lang),
                        key="wa_worker_search_query",
                    )
                with btn_col:
                    st.markdown("<div style='height: 1.7rem'></div>", unsafe_allow_html=True)
                    wa_search_clicked = st.button(t("search_btn", lang), type="primary", width="stretch", key="wa_worker_search_btn")
                with ref_col:
                    st.markdown("<div style='height: 1.7rem'></div>", unsafe_allow_html=True)
                    if st.button(t("refresh_data_btn", lang), width="stretch", key="wa_worker_refresh_data"):
                        st.session_state.pop("wa_workers_df", None)
                        st.rerun()

                has_wa_filter = bool(wa_filters)
                should_search = wa_search_clicked or bool(str(wa_worker_q or "").strip()) or has_wa_filter

                if should_search:
                    db = st.session_state.get("db")
                    if db is None or not hasattr(db, "fetch_data"):
                        st.error("❌ " + ("قاعدة بيانات العمال غير متاحة حالياً." if is_ar else "Workers database is not available."))
                    else:
                        if "wa_workers_df" not in st.session_state or st.session_state.wa_workers_df is None:
                            with st.spinner("⏳ " + ("جاري تحميل قاعدة بيانات العمال..." if is_ar else "Loading workers database...")):
                                st.session_state.wa_workers_df = db.fetch_data()

                        workers_src = st.session_state.wa_workers_df
                        if workers_src is None or getattr(workers_src, "empty", True):
                            st.warning("⚠️ " + ("لا توجد بيانات في قاعدة العمال." if is_ar else "No workers found in the database."))
                        else:
                            total_workers = len(workers_src)
                            st.markdown(f"**📊 {'إجمالي العمال' if is_ar else 'Total workers'}:** {total_workers}")
                            try:
                                engine = SmartSearchEngine(workers_src)
                                res = engine.search(wa_worker_q, filters=wa_filters)
                            except Exception as se:
                                st.error(f"❌ {'خطأ أثناء البحث' if is_ar else 'Search error'}: {se}")
                                res = pd.DataFrame()

                            try:
                                _wa_q_clean = str(wa_worker_q or "").strip()
                                _wa_search_sig = (_wa_q_clean, str(sorted((wa_filters or {}).items())))
                                if st.session_state.get("_activity_wa_search_sig") != _wa_search_sig:
                                    st.session_state["_activity_wa_search_sig"] = _wa_search_sig
                                    _wa_res_n = len(res) if res is not None else 0
                                    _wa_flt_txt_ar = " — " + "، ".join(f"{k}={v}" for k, v in (wa_filters or {}).items() if v not in (None, "", [])) if wa_filters else ""
                                    track_current_action(
                                        "search",
                                        summary_ar=f"بحث في قاعدة العمال من واتساب عن «{_wa_q_clean}» — النتائج: {_wa_res_n} من {total_workers}{_wa_flt_txt_ar}",
                                        summary_en=f"Worker DB search from WhatsApp for \"{_wa_q_clean}\" — results: {_wa_res_n} of {total_workers}" + (" — filters: " + ", ".join(f"{k}={v}" for k, v in (wa_filters or {}).items() if v not in (None, "", [])) if wa_filters else ""),
                                        target=_wa_q_clean[:180] or "كل العمال",
                                        details={"query": _wa_q_clean, "filters": wa_filters or {}, "result_count": _wa_res_n, "total_workers": total_workers, "source": "whatsapp_worker_db"},
                                        page_override="whatsapp_marketing",
                                    )
                            except Exception:
                                pass

                            if res is None or getattr(res, "empty", True):
                                st.warning(t("no_results", lang))
                                st.session_state.wa_worker_search_res = pd.DataFrame()
                            else:
                                # 🗑️ حذف المكرر برقم الإقامة ثم برقم الجوال — الاحتفاظ بالأحدث بتاريخ التسجيل
                                _iq_col = None
                                _ts_col = None
                                try:
                                    res, iqama_removed, _iq_col, _ts_col = _dedup_workers_by_iqama_keep_newest(res)
                                except Exception:
                                    iqama_removed = 0
                                try:
                                    res, phone_removed = _dedup_workers_by_phone_keep_newest(res, _ts_col)
                                except Exception:
                                    phone_removed = 0
                                # 📅 ترتيب دائم: الأحدث بتاريخ التسجيل أولاً
                                try:
                                    res = _sort_df_by_registration_newest(res, _ts_col)
                                except Exception:
                                    pass
                                st.session_state.wa_worker_search_res = res
                                st.success(
                                    f"✅ {'تم العثور على' if is_ar else 'Found'} {len(res)} "
                                    f"{'نتيجة من أصل' if is_ar else 'results out of'} {total_workers}"
                                )
                                if True:
                                    st.caption(
                                        f"🗑️ {'المكرر المحذوف' if is_ar else 'Duplicates removed'} — "
                                        f"{'الإقامة' if is_ar else 'Iqama'}: {iqama_removed} · "
                                        f"{'الجوال' if is_ar else 'Phone'}: {phone_removed}"
                                        + (f" {'(تم الاحتفاظ بالأحدث بتاريخ التسجيل)' if is_ar else '(kept newest by registration date)'}" if (iqama_removed + phone_removed) > 0 else "")
                                    )

                                cols = list(res.columns)
                                c_name = _find_df_col(cols, ["full name", "الاسم الكامل", "اسم العامل", "name", "الاسم"])
                                c_phone = _find_df_col(cols, ["whatsapp", "phone number", "mobile", "رقم الجوال", "رقم الهاتف", "phone", "جوال"])
                                # 🪪 عمود رقم الإقامة فقط (مع استبعاد المهنة في الإقامة) — للعرض في جدول النتائج
                                c_iqama = _iq_col if (_iq_col is not None and _iq_col in cols) else None
                                if c_iqama is None:
                                    for _c in cols:
                                        if str(_c).startswith("__"):
                                            continue
                                        _cl = str(_c).lower().strip()
                                        _has = any(k in _cl for k in ["رقم الاقامة", "رقم الإقامة", "iqama id", "iqama", "residency", "national id", "رقم الهوية", "باسبورد"])
                                        _excl = any(x in _cl for x in ["مهنة", "مهنه", "profession", "occupation", "listed on", "job"])
                                        if _has and not _excl:
                                            if "رقم" in str(_c):
                                                c_iqama = _c
                                                break
                                            if c_iqama is None:
                                                c_iqama = _c
                                c_city = _find_df_col(cols, ["city", "مدينة"])
                                c_job = _find_df_col(cols, ["which job are you looking", "requested job", "الوظيفة", "المهنة", "job"])
                                c_nat = _find_df_col(cols, ["nationality", "الجنسية", "الجنسيه"])
                                c_gender = _find_df_col(cols, ["gender", "الجنس"])
                                # 📅 عمود تاريخ التسجيل (نفس العمود المستخدم للترتيب/حذف المكرر)
                                c_reg = _ts_col if (_ts_col is not None and _ts_col in cols) else _find_df_col(cols, ["طابع زمني", "تاريخ التسجيل", "وقت التسجيل", "timestamp", "registration date", "تاريخ التقديم", "date submitted"])
                                c_age = _find_df_col(cols, ["age", "العمر"])
                                c_cv = _find_df_col(cols, ["download cv", "سيرة", "cv", "resume"])

                                _LBL_FLAG = ("دولة" if is_ar else "Country")
                                _LBL_NAT = ("الجنسية" if is_ar else "Nationality")
                                _LBL_GENDER = ("الجنس" if is_ar else "Gender")
                                _LBL_REG = ("تاريخ التسجيل" if is_ar else "Registration Date")

                                # 🗂️ جميع الحقول: أي عمود من قاعدة البيانات لم يُعرض أعلاه يُضاف كما هو
                                _used_src = {c for c in [c_name, c_phone, c_iqama, c_city, c_job, c_nat, c_gender, c_age, c_cv, c_reg] if c is not None}
                                _extra_cols = [c for c in cols if not str(c).startswith("__") and c not in _used_src]
                                display_rows = []
                                options_list = []
                                option_map = {}
                                for i, (idx, row) in enumerate(res.iterrows()):
                                    name_v = str(row[c_name]).strip() if c_name and pd.notna(row[c_name]) else "عامل"
                                    phone_raw = str(row[c_phone]).strip() if c_phone and pd.notna(row[c_phone]) else ""
                                    phone_v = format_phone_number(phone_raw) or "".join(filter(str.isdigit, phone_raw))
                                    iqama_v = str(row[c_iqama]).strip() if c_iqama and pd.notna(row[c_iqama]) else ""
                                    if iqama_v.lower() == "nan":
                                        iqama_v = ""
                                    city_v = str(row[c_city]).strip() if c_city and pd.notna(row[c_city]) else ""
                                    job_v = str(row[c_job]).strip() if c_job and pd.notna(row[c_job]) else ""
                                    nat_raw = str(row[c_nat]).strip() if c_nat and pd.notna(row[c_nat]) else ""
                                    if nat_raw.lower() == "nan":
                                        nat_raw = ""
                                    nat_v = nat_raw
                                    flag_v = _wa_flag_url(nat_raw)
                                    gender_raw = str(row[c_gender]).strip() if c_gender and pd.notna(row[c_gender]) else ""
                                    gender_v = _wa_gender_label(gender_raw, is_ar=is_ar)
                                    reg_v = _wa_format_reg_date(row[c_reg]) if c_reg and pd.notna(row[c_reg]) else ""
                                    age_v = str(row[c_age]).strip() if c_age and pd.notna(row[c_age]) else ""
                                    cv_v = str(row[c_cv]).strip() if c_cv and pd.notna(row[c_cv]) else ""
                                    _row = {
                                        "#": i + 1,
                                        _LBL_REG: reg_v,
                                        ("الاسم" if is_ar else "Name"): name_v,
                                        ("الجوال" if is_ar else "Phone"): phone_v,
                                        ("رقم الإقامة" if is_ar else "Iqama ID"): iqama_v,
                                        ("المدينة" if is_ar else "City"): city_v,
                                        ("المهنة" if is_ar else "Job"): job_v,
                                        _LBL_FLAG: flag_v,
                                        _LBL_NAT: nat_v,
                                        _LBL_GENDER: gender_v,
                                        ("العمر" if is_ar else "Age"): age_v,
                                        ("السيرة" if is_ar else "CV"): cv_v,
                                    }
                                    for _ec in _extra_cols:
                                        try:
                                            _ev = row[_ec]
                                            _es = "" if _ev is None or (pd.notna(_ev) is False) else str(_ev).strip()
                                            if _es.lower() == "nan":
                                                _es = ""
                                        except Exception:
                                            _es = ""
                                        _ek = str(_ec).strip()
                                        if _ek in _row:
                                            _ek = f"{_ek} (2)"
                                        _row[_ek] = _es
                                    display_rows.append(_row)
                                    opt = f"{name_v} | 📱 {phone_v} | 🪪 {iqama_v} | {city_v} | {job_v} | {nat_v} | #{i}"
                                    options_list.append(opt)
                                    option_map[opt] = i

                                st.markdown("### 📊 " + ("جدول نتائج البحث" if is_ar else "Search Results") + f"  —  🗑️ {'المحذوف' if is_ar else 'Removed'}: {iqama_removed + phone_removed}")
                                try:
                                    _disp_df = pd.DataFrame(display_rows)

                                    def _wa_color(v):
                                        _s = str(v).lower()
                                        if "🚺" in _s or "أنث" in _s or "انث" in _s or "female" in _s:
                                            return "color: #e91e63; font-weight: bold;"
                                        if "🚹" in _s or "ذكر" in _s or "male" in _s:
                                            return "color: #3498db; font-weight: bold;"
                                        return "color: #4CAF50;"

                                    _styler = _disp_df.style.map(_wa_color, subset=[c for c in [_LBL_NAT, _LBL_GENDER] if c in _disp_df.columns]).set_properties(
                                        **{'text-align': 'left'}
                                    ).set_table_styles([
                                        {'selector': 'th', 'props': [('text-align', 'center'), ('vertical-align', 'middle')]},
                                        {'selector': 'td', 'props': [('text-align', 'left')]}
                                    ])
                                    _col_cfg = {}
                                    if _LBL_FLAG in _disp_df.columns:
                                        try:
                                            _col_cfg[_LBL_FLAG] = st.column_config.ImageColumn(_LBL_FLAG, width="small")
                                        except Exception:
                                            pass
                                    st.dataframe(_styler, width="content", hide_index=True, column_config=build_auto_column_config(_styler, _col_cfg))
                                except Exception:
                                    try:
                                        _fb = pd.DataFrame(display_rows)
                                        st.dataframe(_fb, width="content", hide_index=True, column_config=build_auto_column_config(_fb))
                                    except Exception:
                                        st.dataframe(pd.DataFrame(display_rows), width="content", hide_index=True)

                                with_phone = sum(1 for r in display_rows if str(r[("الجوال" if is_ar else "Phone")]).strip())
                                st.caption(
                                    f"{'سجلات بجوال صالح للإرسال' if is_ar else 'Records with a sendable phone'}: {with_phone}"
                                )

                                selected_workers = st.multiselect(
                                    "✅ " + ("حدد العمال المراد إرسالهم" if is_ar else "Select workers to send"),
                                    options=options_list,
                                    default=options_list,
                                    key="wa_worker_sys_multiselect",
                                )

                                b1, b2 = st.columns(2)
                                with b1:
                                    if st.button(
                                        f"📥 {'اعتماد المحددين' if is_ar else 'Load selected'} ({len(selected_workers)})",
                                        type="primary",
                                        key="btn_load_wa_workers_selected",
                                        width="stretch",
                                    ):
                                        selected_pos = [option_map[o] for o in selected_workers if o in option_map]
                                        picked = res.iloc[selected_pos] if selected_pos else res.iloc[0:0]
                                        extracted = _worker_df_to_wa_targets(picked, st.session_state.wa_history)
                                        _adopt_wa_worker_targets(extracted)
                                        st.session_state.wa_from_worker_db = True
                                        try:
                                            track_current_action(
                                                "whatsapp_load_targets",
                                                summary_ar=f"اعتماد عمال محددين من قاعدة العمال لإرسال واتساب: {len(extracted)} عامل" + (f" — بحث: {str(wa_worker_q or '').strip()}" if str(wa_worker_q or '').strip() else ""),
                                                summary_en=f"Loaded selected workers from worker DB for WhatsApp: {len(extracted)} workers" + (f" — query: {str(wa_worker_q or '').strip()}" if str(wa_worker_q or '').strip() else ""),
                                                target=f"{len(extracted)} عامل (قاعدة العمال)",
                                                details={"source": "worker_db_selected", "loaded": len(extracted), "query": str(wa_worker_q or '').strip(), "filters": wa_filters or {}, "sample": [f"{e.get('name', '')} — {e.get('phone', '')}" for e in extracted[:5]]},
                                                page_override="whatsapp_marketing",
                                            )
                                        except Exception:
                                            pass
                                        st.toast(f"✅ {'تم اعتماد' if is_ar else 'Loaded'} {len(extracted)} {'عامل' if is_ar else 'workers'}")
                                        st.rerun()
                                with b2:
                                    if st.button(
                                        f"⚡ {'اعتماد كافة نتائج البحث' if is_ar else 'Load all search results'} ({len(res)})",
                                        key="btn_load_wa_workers_all",
                                        width="stretch",
                                    ):
                                        extracted = _worker_df_to_wa_targets(res, st.session_state.wa_history)
                                        _adopt_wa_worker_targets(extracted)
                                        st.session_state.wa_from_worker_db = True
                                        try:
                                            track_current_action(
                                                "whatsapp_load_targets",
                                                summary_ar=f"اعتماد كافة نتائج البحث من قاعدة العمال لإرسال واتساب: {len(extracted)} عامل" + (f" — بحث: {str(wa_worker_q or '').strip()}" if str(wa_worker_q or '').strip() else ""),
                                                summary_en=f"Loaded all worker DB search results for WhatsApp: {len(extracted)} workers" + (f" — query: {str(wa_worker_q or '').strip()}" if str(wa_worker_q or '').strip() else ""),
                                                target=f"{len(extracted)} عامل (نتائج بحث العمال)",
                                                details={"source": "worker_db_all", "loaded": len(extracted), "query": str(wa_worker_q or '').strip(), "filters": wa_filters or {}, "sample": [f"{e.get('name', '')} — {e.get('phone', '')}" for e in extracted[:5]]},
                                                page_override="whatsapp_marketing",
                                            )
                                        except Exception:
                                            pass
                                        st.toast(f"✅ {'تم اعتماد كافة' if is_ar else 'Loaded all'} {len(extracted)} {'نتيجة' if is_ar else 'results'}")
                                        st.rerun()

                else:
                    st.info("💡 " + (
                        "اكتب في البحث الذكي (مهنة، جنسية، مدينة، رقم جوال...) ثم اعتمد النتائج لإرسال واتساب."
                        if is_ar else
                        "Type in Smart Search (job, nationality, city, phone...) then load results for WhatsApp sending."
                    ))

                # 📎 مرفقات رسالة العمال (صور / فيديوهات / صوت / PDF) — حصراً في تبويب بحث العمال
                st.markdown("---")
                st.markdown(f"#### 📎 {'مرفقات رسالة العمال (صور / فيديوهات / صوت / PDF)' if is_ar else 'Worker Message Attachments (Photos / Videos / Audio / PDF)'}")
                st.caption("💡 " + ("يمكنك رفع صور متعددة، مقاطع فيديو، ملفات صوتية، وملفات PDF لإرفاقها مع الرسائل المرسلة للعمال من قاعدة البيانات." if is_ar else "You can upload multiple images, video clips, audio files, and PDFs to attach with messages sent to workers from the database."))

                # نمط CSS حديث لمعاينة المرفقات والبطاقات
                st.markdown("""
                <style>
                .wdb-card-box {
                    background: rgba(255, 255, 255, 0.03);
                    border: 1px solid rgba(0, 229, 255, 0.2);
                    border-radius: 12px;
                    padding: 10px;
                    margin-bottom: 12px;
                    transition: all 0.25s ease;
                }
                .wdb-card-box:hover {
                    border-color: rgba(0, 229, 255, 0.5);
                    background: rgba(255, 255, 255, 0.05);
                }
                .wdb-chip {
                    display: inline-block;
                    padding: 3px 8px;
                    border-radius: 6px;
                    font-size: 0.76rem;
                    font-weight: 600;
                }
                .wdb-chip-img { background: rgba(0, 255, 136, 0.15); color: #00FF88; border: 1px solid rgba(0, 255, 136, 0.3); }
                .wdb-chip-vid { background: rgba(0, 229, 255, 0.15); color: #00E5FF; border: 1px solid rgba(0, 229, 255, 0.3); }
                .wdb-chip-aud { background: rgba(255, 187, 0, 0.15); color: #FFBB00; border: 1px solid rgba(255, 187, 0, 0.3); }
                .wdb-chip-doc { background: rgba(233, 30, 99, 0.15); color: #FF4081; border: 1px solid rgba(233, 30, 99, 0.3); }
                </style>
                """, unsafe_allow_html=True)

                if 'wa_wdb_att_category' not in st.session_state:
                    st.session_state.wa_wdb_att_category = "images"

                wdb_cat = st.session_state.wa_wdb_att_category

                # أزرار حديثة لاختيار نوع الملف (صور متعددة / فيديو / صوتي / PDF)
                c_btn1, c_btn2, c_btn3, c_btn4 = st.columns(4)
                with c_btn1:
                    if st.button(
                        "🖼️ " + ("رفع أكثر من صورة" if is_ar else "Upload Multiple Images"),
                        key="btn_wdb_cat_img",
                        type="primary" if wdb_cat == "images" else "secondary",
                        width="stretch"
                    ):
                        st.session_state.wa_wdb_att_category = "images"
                        st.rerun()
                with c_btn2:
                    if st.button(
                        "🎬 " + ("اختيار ملف فيديو" if is_ar else "Choose Video File"),
                        key="btn_wdb_cat_vid",
                        type="primary" if wdb_cat == "video" else "secondary",
                        width="stretch"
                    ):
                        st.session_state.wa_wdb_att_category = "video"
                        st.rerun()
                with c_btn3:
                    if st.button(
                        "🎵 " + ("اختيار ملف صوتي" if is_ar else "Choose Audio File"),
                        key="btn_wdb_cat_aud",
                        type="primary" if wdb_cat == "audio" else "secondary",
                        width="stretch"
                    ):
                        st.session_state.wa_wdb_att_category = "audio"
                        st.rerun()
                with c_btn4:
                    if st.button(
                        "📄 " + ("ملف PDF / مستندات" if is_ar else "PDF / Documents"),
                        key="btn_wdb_cat_pdf",
                        type="primary" if wdb_cat == "pdf" else "secondary",
                        width="stretch"
                    ):
                        st.session_state.wa_wdb_att_category = "pdf"
                        st.rerun()

                # حقل الرفع التفاعلي حسب النوع المختار
                wdb_uploaded_files = []
                if wdb_cat == "images":
                    wdb_uploaded_files = st.file_uploader(
                        "🖼️ " + ("اختر صور (يمكنك اختيار عدة صور معاً)" if is_ar else "Select images (multiple allowed)"),
                        type=["png", "jpg", "jpeg", "webp", "gif", "bmp"],
                        accept_multiple_files=True,
                        key="wa_wdb_uploader_images"
                    )
                elif wdb_cat == "video":
                    wdb_uploaded_files = st.file_uploader(
                        "🎬 " + ("اختر ملف فيديو (MP4, MOV, AVI, MKV, 3GP, WEBM)" if is_ar else "Select video file (MP4, MOV, AVI, MKV...)"),
                        type=["mp4", "mov", "avi", "mkv", "3gp", "webm"],
                        accept_multiple_files=True,
                        key="wa_wdb_uploader_video"
                    )
                elif wdb_cat == "audio":
                    wdb_uploaded_files = st.file_uploader(
                        "🎵 " + ("اختر ملف صوتي أو تسجيل (MP3, WAV, M4A, OGG, AAC)" if is_ar else "Select audio file (MP3, WAV, M4A, OGG, AAC)"),
                        type=["mp3", "wav", "m4a", "ogg", "aac"],
                        accept_multiple_files=True,
                        key="wa_wdb_uploader_audio"
                    )
                elif wdb_cat == "pdf":
                    wdb_uploaded_files = st.file_uploader(
                        "📄 " + ("اختر ملف PDF أو مستندات" if is_ar else "Select PDF or documents"),
                        type=["pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "csv"],
                        accept_multiple_files=True,
                        key="wa_wdb_uploader_doc"
                    )

                # حفظ الملفات المرفوعة في مجلد الجلسة مع منع التكرار بناءً على الـ Hash
                wdb_saved_attachments = st.session_state.get('wa_worker_db_attachments', [])
                wdb_existing_hashes = st.session_state.get('wa_worker_db_attachments_hashes', set())

                if wdb_uploaded_files:
                    base_dir = os.path.join(os.getcwd(), "whatsapp_session")
                    os.makedirs(base_dir, exist_ok=True)
                    import uuid as _uuid
                    import hashlib as _hashlib
                    new_files_count = 0
                    for uf in wdb_uploaded_files:
                        file_bytes = uf.getvalue()
                        file_hash = _hashlib.md5(file_bytes).hexdigest()
                        if file_hash in wdb_existing_hashes:
                            continue
                        file_ext = os.path.splitext(uf.name)[1]
                        unique_name = f"wdb_{_uuid.uuid4().hex[:8]}{file_ext}"
                        save_path = os.path.join(base_dir, unique_name)
                        with open(save_path, "wb") as f:
                            f.write(file_bytes)
                        if save_path not in wdb_saved_attachments:
                            wdb_saved_attachments.append(save_path)
                            wdb_existing_hashes.add(file_hash)
                            new_files_count += 1
                    st.session_state.wa_worker_db_attachments = wdb_saved_attachments
                    st.session_state.wa_worker_db_attachments_hashes = wdb_existing_hashes
                    if new_files_count > 0:
                        st.toast(f"✅ {'تم إضافة' if is_ar else 'Added'} {new_files_count} {'ملف' if is_ar else 'file(s)'}")

                # تنقية المسارات الموجودة فعلياً على القرص
                wdb_saved_attachments = [p for p in wdb_saved_attachments if p and os.path.exists(p)]
                st.session_state.wa_worker_db_attachments = wdb_saved_attachments

                # عرض المرفقات الحالية بتصميم ومعاينة عصرية
                if wdb_saved_attachments:
                    img_exts = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp'}
                    vid_exts = {'.mp4', '.mov', '.avi', '.mkv', '.3gp', '.webm'}
                    aud_exts = {'.mp3', '.wav', '.m4a', '.ogg', '.aac'}
                    
                    images_list = []
                    videos_list = []
                    audio_list = []
                    docs_list = []

                    for idx, att_path in enumerate(wdb_saved_attachments):
                        fname = os.path.basename(att_path)
                        fext = os.path.splitext(fname)[1].lower()
                        try:
                            fsize_bytes = os.path.getsize(att_path)
                            fsize_str = f"{fsize_bytes/1024:.1f} KB" if fsize_bytes < 1048576 else f"{fsize_bytes/1048576:.2f} MB"
                        except Exception:
                            fsize_str = ""

                        item = (idx, att_path, fname, fsize_str)
                        if fext in img_exts:
                            images_list.append(item)
                        elif fext in vid_exts:
                            videos_list.append(item)
                        elif fext in aud_exts:
                            audio_list.append(item)
                        else:
                            docs_list.append(item)

                    # شريط الملخص العلوي للمرفقات وزر الحذف الكلي
                    sum_col1, sum_col2 = st.columns([4, 1])
                    with sum_col1:
                        summary_parts = []
                        if images_list: summary_parts.append(f"🖼️ {len(images_list)} صور")
                        if videos_list: summary_parts.append(f"🎬 {len(videos_list)} فيديو")
                        if audio_list: summary_parts.append(f"🎵 {len(audio_list)} صوتي")
                        if docs_list: summary_parts.append(f"📄 {len(docs_list)} مستند/PDF")
                        sum_text = " · ".join(summary_parts) if summary_parts else ""

                        st.markdown(f"""
                        <div style="background: rgba(0, 229, 255, 0.08); border: 1.5px solid rgba(0, 229, 255, 0.35); border-radius: 10px; padding: 10px 14px; margin: 8px 0;">
                            <span style="color: #00E5FF; font-weight: 700; font-size: 0.95rem;">📎 {'المرفقات الجاهزة للإرسال مع رسائل العمال' if is_ar else 'Ready Attachments for Workers'}: {len(wdb_saved_attachments)} ملف</span>
                            <div style="color: #ccc; font-size: 0.85rem; margin-top: 3px;">{sum_text}</div>
                        </div>
                        """, unsafe_allow_html=True)
                    with sum_col2:
                        st.markdown("<div style='height: 8px;'></div>", unsafe_allow_html=True)
                        if st.button("🗑️ " + ("مسح الكل" if is_ar else "Clear All"), key="btn_wdb_clear_all", width="stretch"):
                            for p in wdb_saved_attachments:
                                if os.path.exists(p):
                                    try: os.remove(p)
                                    except: pass
                            st.session_state.wa_worker_db_attachments = []
                            st.session_state.wa_worker_db_attachments_hashes = set()
                            flash_toast(
                                "تم مسح جميع المرفقات بنجاح" if is_ar else "All attachments cleared successfully",
                                "success",
                            )
                            st.rerun()

                    # 1. معاينة عصرية للصور (Modern Image Gallery Grid)
                    if images_list:
                        st.markdown(f"**🖼️ {'معاينة حديثة للصور المرفوعة' if is_ar else 'Uploaded Images Gallery'} ({len(images_list)}):**")
                        cols_grid = st.columns(3)
                        for i_img, (real_idx, a_path, a_name, a_sz) in enumerate(images_list):
                            with cols_grid[i_img % 3]:
                                st.markdown(f"""
                                <div class="wdb-card-box">
                                    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px;">
                                        <span class="wdb-chip wdb-chip-img">🖼️ صورة #{i_img + 1}</span>
                                        <span style="font-size: 0.72rem; color: #aaa;">{a_sz}</span>
                                    </div>
                                </div>
                                """, unsafe_allow_html=True)
                                st.image(a_path, use_container_width=True)
                                if st.button(f"🗑️ {'حذف' if is_ar else 'Delete'}", key=f"del_wdb_img_{real_idx}", width="stretch"):
                                    wdb_saved_attachments.pop(real_idx)
                                    if os.path.exists(a_path):
                                        try: os.remove(a_path)
                                        except: pass
                                    st.session_state.wa_worker_db_attachments = wdb_saved_attachments
                                    flash_toast(
                                        "تم حذف الصورة بنجاح" if is_ar else "Image deleted successfully",
                                        "success",
                                    )
                                    st.rerun()

                    # 2. معاينة مقاطع الفيديو
                    if videos_list:
                        st.markdown(f"**🎬 {'مقاطع الفيديو المرفوعة' if is_ar else 'Uploaded Videos'} ({len(videos_list)}):**")
                        v_cols = st.columns(2)
                        for i_vid, (real_idx, a_path, a_name, a_sz) in enumerate(videos_list):
                            with v_cols[i_vid % 2]:
                                st.markdown(f"""
                                <div class="wdb-card-box">
                                    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px;">
                                        <span class="wdb-chip wdb-chip-vid">🎬 فيديو #{i_vid + 1}</span>
                                        <span style="font-size: 0.72rem; color: #aaa;">{a_sz}</span>
                                    </div>
                                </div>
                                """, unsafe_allow_html=True)
                                st.video(a_path)
                                if st.button(f"🗑️ {'حذف الفيديو' if is_ar else 'Delete Video'}", key=f"del_wdb_vid_{real_idx}", width="stretch"):
                                    wdb_saved_attachments.pop(real_idx)
                                    if os.path.exists(a_path):
                                        try: os.remove(a_path)
                                        except: pass
                                    st.session_state.wa_worker_db_attachments = wdb_saved_attachments
                                    flash_toast(
                                        "تم حذف الفيديو بنجاح" if is_ar else "Video deleted successfully",
                                        "success",
                                    )
                                    st.rerun()

                    # 3. معاينة الملفات الصوتية
                    if audio_list:
                        st.markdown(f"**🎵 {'الملفات الصوتية والتسجيلات' if is_ar else 'Uploaded Audio'} ({len(audio_list)}):**")
                        a_cols = st.columns(2)
                        for i_aud, (real_idx, a_path, a_name, a_sz) in enumerate(audio_list):
                            with a_cols[i_aud % 2]:
                                st.markdown(f"""
                                <div class="wdb-card-box">
                                    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px;">
                                        <span class="wdb-chip wdb-chip-aud">🎵 ملف صوتي #{i_aud + 1}</span>
                                        <span style="font-size: 0.72rem; color: #aaa;">{a_sz}</span>
                                    </div>
                                </div>
                                """, unsafe_allow_html=True)
                                st.audio(a_path)
                                if st.button(f"🗑️ {'حذف الصوت' if is_ar else 'Delete Audio'}", key=f"del_wdb_aud_{real_idx}", width="stretch"):
                                    wdb_saved_attachments.pop(real_idx)
                                    if os.path.exists(a_path):
                                        try: os.remove(a_path)
                                        except: pass
                                    st.session_state.wa_worker_db_attachments = wdb_saved_attachments
                                    flash_toast(
                                        "تم حذف الملف الصوتي بنجاح" if is_ar else "Audio deleted successfully",
                                        "success",
                                    )
                                    st.rerun()

                    # 4. معاينة ملفات PDF والمستندات
                    if docs_list:
                        st.markdown(f"**📄 {'ملفات PDF والمستندات المرفوعة' if is_ar else 'Uploaded Documents'} ({len(docs_list)}):**")
                        d_cols = st.columns(2)
                        for i_doc, (real_idx, a_path, a_name, a_sz) in enumerate(docs_list):
                            with d_cols[i_doc % 2]:
                                st.markdown(f"""
                                <div class="wdb-card-box">
                                    <div style="display: flex; justify-content: space-between; align-items: center;">
                                        <div>
                                            <span class="wdb-chip wdb-chip-doc">📄 PDF / مستند</span>
                                            <div style="font-weight: 600; font-size: 0.88rem; color: #FFF; margin-top: 5px;">{a_name}</div>
                                            <div style="font-size: 0.75rem; color: #aaa;">{a_sz}</div>
                                        </div>
                                    </div>
                                </div>
                                """, unsafe_allow_html=True)
                                if st.button(f"🗑️ {'حذف المستند' if is_ar else 'Delete Document'}", key=f"del_wdb_doc_{real_idx}", width="stretch"):
                                    wdb_saved_attachments.pop(real_idx)
                                    if os.path.exists(a_path):
                                        try: os.remove(a_path)
                                        except: pass
                                    st.session_state.wa_worker_db_attachments = wdb_saved_attachments
                                    flash_toast(
                                        "تم حذف المستند بنجاح" if is_ar else "Document deleted successfully",
                                        "success",
                                    )
                                    st.rerun()

            
            # 🛡️ Build review targets only when NOT sending — never interrupt the send loop
            from_worker_db = st.session_state.get('wa_from_worker_db', False)
            wdb_has_attachments = bool(st.session_state.get('wa_worker_db_attachments', []))
            if not st.session_state.get('wa_running', False):
                # 🛡️ إذا كانت هناك مرفقات عامل محفوظة، حافظ على wa_from_worker_db = True
                # حتى لا تُفقد المرفقات عند rerun قبل النقر على إرسال
                if wdb_has_attachments:
                    st.session_state.wa_from_worker_db = True
                elif from_worker_db and not rebuild_review:
                    pass
                elif rebuild_review or (not st.session_state.wa_review_targets and (manual_list or st.session_state.wa_data is not None)):
                    st.session_state.wa_from_worker_db = False
                    new_targets = []
                    seen_in_current_file = set()
                    dups_count = 0
                    
                    # Manual
                    if manual_list:
                        for n in manual_list:
                            if n in seen_in_current_file: dups_count += 1; continue 
                            new_targets.append({'phone': n, 'name': 'Client', 'cv': '', 'is_sent': (n in st.session_state.wa_history)})
                            seen_in_current_file.add(n)
                    # Excel
                    if st.session_state.wa_data is not None:
                        df_curr = st.session_state.wa_data
                        def find_c(keys):
                            for c in df_curr.columns:
                                if any(k in str(c).lower() for k in keys): return c
                            return None
                        c_name = find_c(["اسم", "name"])
                        c_phone = find_c(["واتساب", "رقم", "هاتف", "phone", "جوال"])
                        c_cv = find_c(["سيرة", "cv", "resume", "link"])
                        
                        for idx, row in df_curr.iterrows():
                            raw_p = str(row[c_phone]).strip() if c_phone else ""
                            phone = format_phone_number(raw_p)
                            if not phone: phone = format_phone_number("".join(raw_p.split()))
                            
                            if phone:
                                if phone in seen_in_current_file: dups_count += 1; continue
                                target_data = {str(col): str(row[col]).strip() if pd.notna(row[col]) else "" for col in df_curr.columns}
                                target_data.update({'idx': idx, 'phone': phone, 'is_sent': (phone in st.session_state.wa_history)})
                                target_data['name'] = str(row[c_name]).strip() if (c_name and pd.notna(row[c_name])) else "عميل"
                                target_data['cv'] = str(row[c_cv]).strip() if (c_cv and pd.notna(row[c_cv])) else ""
                                new_targets.append(target_data)
                                seen_in_current_file.add(phone)
                    
                    if dups_count > 0: st.toast(lbl['dups_removed'].format(dups_count), icon="✂️")
                    if new_targets:
                        st.session_state.wa_review_targets = new_targets
                        st.session_state.wa_done = False
                        st.rerun()
            
        # Consolidate Pending Targets for the rest of the application
        final_targets = [trg for trg in st.session_state.wa_review_targets if not trg['is_sent']]


        # LTR for English messages
        st.markdown("""
        <style>
        div[data-testid="stTextArea"] textarea {
            direction: ltr !important;
            text-align: left !important;
            font-family: 'Inter', sans-serif !important;
        }
        </style>
        """, unsafe_allow_html=True)
        
        default_msg = """Hello {Name},

I hope you are doing well.

We are currently evaluating candidates for various job opportunities with us, and we'd love to know if you are still looking for a position.

A quick reply would be great:
YES – Proceed with me
NO – Don't proceed

If you are not currently seeking opportunities, we would highly appreciate it if you could share this message with a friend or colleague who may be looking for employment.

Best regards,
Abu Fahd
HR Manager"""
        
        # Smart Message Toggle
        is_smart = st.checkbox(lbl['smart_msg'], value=st.session_state.get('wa_smart_mode', False), help=lbl['smart_msg_help'], key="wa_smart_mode")
        
        # When Smart Mode is enabled, handle template logic
        if is_smart:
            sel_tpl_name = st.session_state.get('wa_selected_template_key')
            if sel_tpl_name:
                ct = load_templates().get("custom", {})
                active_tpl = ct.get(sel_tpl_name)
                if active_tpl and isinstance(active_tpl, dict) and active_tpl.get('is_smart'):
                    # If the selected template IS a smart one, prioritize its settings
                    if st.session_state.wa_messages[0] != active_tpl['body']:
                         st.session_state.wa_messages[0] = active_tpl['body']
                    if active_tpl.get('job_title') and not st.session_state.get('wa_custom_job'):
                         st.session_state.wa_custom_job = active_tpl['job_title']

        # Custom Job Title Input for Smart Mode
        custom_job = ""
        if is_smart:
            custom_job = st.text_input(lbl['job_title_label'], placeholder=lbl['job_title_placeholder'], key="wa_custom_job")
            st.session_state.wa_custom_job_val = custom_job # Store for sending logic
        
        # Initialize first message if empty
        if not st.session_state.wa_messages[0]:
            st.session_state.wa_messages[0] = default_msg
        
        # --- ⚙️ Smart Templates Components Editor (before preview so live edits apply) ---
        # NOTE: expanded=False دائماً — لا تفتح تلقائياً عند تفعيل الرسائل الذكية
        # أو عند الضغط على Enter في حقل اسم الوظيفة، فقط بالفتح اليدوي.
        with st.expander("🛠️ " + ("تعديل مكونات الرسائل الذكية" if is_ar else "Edit Smart Message Components"), expanded=False):
            templates_data_smart = load_templates()
            smart_parts = {k: list(v) for k, v in templates_data_smart.get("smart", SMART_TEMPLATES).items()}
            original_smart_parts = {k: list(v) for k, v in smart_parts.items()}

            st.caption("💡 " + (
                "افصل بين الخيارات بسطر يحتوي --- حتى تبقى النصوص متعددة الأسطر خياراً واحداً."
                if is_ar else
                "Separate options with a line containing --- so multi-line texts stay as one option."
            ))

            for part_key, part_list in smart_parts.items():
                st.markdown(f"**{part_key.replace('_', ' ').title()}**")
                new_list_str = st.text_area(
                    f"Options for {part_key}",
                    value=_join_smart_part_list(part_list),
                    height=120,
                    key=f"smart_comp_{part_key}",
                )
                smart_parts[part_key] = _split_smart_part_text(new_list_str, key=part_key)

            st.session_state.smart_parts_live = smart_parts
            has_changes = any(original_smart_parts.get(k) != smart_parts.get(k) for k in original_smart_parts)

            btn_save_col, btn_preview_col = st.columns(2)
            with btn_save_col:
                if st.button(
                    "💾 " + ("حفظ التغييرات" if is_ar else "Save Changes"),
                    type="primary",
                    key="save_smart_parts",
                    width="stretch",
                ):
                    _save_smart_parts_from_editor()
                    _st = st.session_state.get("smart_save_status", {}) or {}
                    if _st.get("ok"):
                        st.toast("✅ " + ("تم حفظ التغييرات وتحديث المعاينة بنجاح!" if is_ar else "Changes saved and preview updated!"))
                        st.rerun()
                    else:
                        _err = _st.get("error") or ("تعذر الكتابة" if is_ar else "write failed")
                        st.error("❌ " + ("فشل الحفظ" if is_ar else "Save failed") + f": {_err}")

            with btn_preview_col:
                if st.button(
                    "👁️ " + ("معاينة الرسالة كما ستظهر" if is_ar else "Preview Message As It Will Appear"),
                    key="preview_smart_parts",
                    width="stretch",
                ):
                    # Popup preview (dialog) without saving: disappears on close
                    try:
                        _live = _read_smart_parts_from_widgets(templates_data_smart.get("smart"))
                    except Exception:
                        _live = smart_parts
                    st.session_state.smart_parts_live = _live
                    _sample = generate_smart_message(
                        "Ahmed",
                        "",
                        custom_job=st.session_state.get("wa_custom_job_val", ""),
                        templates=_live,
                        stable=False,
                    )
                    st.session_state.smart_preview_dialog_msg = _sample
                    _smart_preview_dialog()

            if has_changes:
                st.info("📝 " + ("هناك تغييرات غير محفوظة — اضغط حفظ التغييرات" if is_ar else "Unsaved changes — press Save Changes"))
            else:
                st.success("✅ " + ("جميع التغييرات محفوظة" if is_ar else "All changes saved"))

        # --- ⌨️ Message Input Logic ---
        if not is_smart:
            for i in range(len(st.session_state.wa_messages)):
                msg_col1, msg_col2 = st.columns([11, 1])
                with msg_col1:
                    label = lbl['msg_label'] if i == 0 else lbl['msg_num'].format(i + 1)
                    st.session_state.wa_messages[i] = st.text_area(label, height=250, value=st.session_state.wa_messages[i], key=f"wa_msg_{i}")
                with msg_col2:
                    if i > 0:
                        st.markdown("<br><br><br><br>", unsafe_allow_html=True)
                        if st.button(lbl['remove_msg'], key=f"del_msg_{i}"):
                            st.session_state.wa_messages.pop(i)
                            flash_toast(
                                "تم حذف الرسالة بنجاح" if is_ar else "Message removed successfully",
                                "success",
                            )
                            st.rerun()

            # Add Message Button
            if st.button(lbl['add_msg'], key="add_msg_btn"):
                new_smart_msg = generate_smart_message("{Name}", "{CV}")
                st.session_state.wa_messages.append(new_smart_msg)
                st.rerun()
        else:
            st.info("💡 " + ("سيتم توليد رسالة فريدة لكل رقم تلقائياً عند بدء الإرسال." if is_ar else "A unique message will be generated for each number upon sending."))

            live_templates = get_live_smart_templates()
            use_random_preview = bool(st.session_state.pop("smart_preview_randomize", False))
            # Realistic preview text (first option after edits, sample name Ahmed)
            sample_name = st.session_state.get("smart_preview_sample_name", "Ahmed") or "Ahmed"
            preview_msg = generate_smart_message(
                sample_name,
                "",
                custom_job=st.session_state.get("wa_custom_job_val", ""),
                templates=live_templates,
                stable=not use_random_preview,
            )

            # Streamlit ignores `value` on a keyed widget after first render; remount when content changes.
            preview_token = abs(hash(preview_msg + str(st.session_state.get("smart_preview_nonce", 0))))
            for stale_key in [k for k in st.session_state.keys() if str(k).startswith("smart_preview_area")]:
                if stale_key != f"smart_preview_area_{preview_token}":
                    try:
                        del st.session_state[stale_key]
                    except Exception:
                        pass

            preview_col1, preview_col2 = st.columns([4, 1])
            with preview_col1:
                st.text_area(
                    "معاينة الرسالة الذكية (Smart Message Preview)",
                    value=preview_msg,
                    height=200,
                    disabled=True,
                    key=f"smart_preview_area_{preview_token}",
                )
                st.caption("🔎 " + (
                    "النص أعلاه للقراءة السريعة. اضغط معاينة لفتح شاشة منبثقة بشكل واتساب تختفي عند الإغلاق."
                    if is_ar else
                    "Text above is for quick reading. Press Preview to open a popup WhatsApp view that disappears on close."
                ))
            with preview_col2:
                if st.button("🔄 " + ("تحديث النص" if is_ar else "Refresh text"), key="refresh_preview"):
                    st.session_state.smart_preview_randomize = True
                    st.session_state.smart_preview_nonce = st.session_state.get("smart_preview_nonce", 0) + 1
                    st.rerun()
                if st.button("👁️ " + ("معاينة منبثقة" if is_ar else "Popup preview"), key="refresh_preview_bubble"):
                    _sample = generate_smart_message(
                        "Ahmed",
                        "",
                        custom_job=st.session_state.get("wa_custom_job_val", ""),
                        templates=get_live_smart_templates(),
                        stable=False,
                    )
                    st.session_state.smart_preview_dialog_msg = _sample
                    _smart_preview_dialog()
            
        # --- 📁 Templates Library Logic (Self-contained at start to avoid state conflicts) ---
        templates_data = load_templates()
        custom_templates = templates_data.get("custom", {})
        
        # Check if we should apply a template (button is triggered via rerun)
        # We handle the 'Apply' logic early if the button was clicked in the previous run
        # Note: Streamlit buttons return True ONLY in the run they were clicked.
        # But we can use on_click to be safer.


        # UI for Templates Library
        with st.expander(lbl['wa_templates_title']):
            if custom_templates:
                template_to_use = st.selectbox(lbl['wa_use_template'], options=list(custom_templates.keys()), key="wa_selected_template_key")
                
                col_t1, col_t2 = st.columns(2)
                with col_t1:
                    # Define the callback to avoid state modification error
                    def apply_template():
                        sel = st.session_state.wa_selected_template_key
                        tpl = custom_templates[sel]
                        if isinstance(tpl, dict):
                            st.session_state.wa_messages[0] = tpl['body']
                            st.session_state.wa_smart_mode = tpl.get('is_smart', False)
                            if tpl.get('job_title'):
                                st.session_state.wa_custom_job = tpl['job_title']
                                st.session_state.wa_custom_job_val = tpl['job_title']
                        else:
                            st.session_state.wa_messages[0] = tpl
                            st.session_state.wa_smart_mode = False
                        st.session_state.wa_msg_applied_toast = f"✅ {sel} applied!"

                    st.button(lbl['wa_use_template'], key="apply_template_btn", on_click=apply_template)
                
                if st.session_state.get('wa_msg_applied_toast'):
                    st.toast(st.session_state.wa_msg_applied_toast)
                    del st.session_state.wa_msg_applied_toast
            
            # Save Current Message as Template
            st.markdown("---")
            new_template_name = st.text_input(lbl['wa_template_name'], key="new_tpl_name")
            
            def save_current_as_template():
                name = st.session_state.new_tpl_name
                if name.strip():
                    # Save as the new dict format
                    templates_data["custom"][name] = {
                        "body": st.session_state.wa_messages[0],
                        "is_smart": st.session_state.wa_smart_mode,
                        "job_title": st.session_state.get('wa_custom_job', '')
                    }
                    save_templates(templates_data)
                    st.session_state.wa_msg_save_success = f"✅ {name} saved!"
                else:
                    st.session_state.wa_msg_save_error = "Please enter a template name"

            st.button(lbl['wa_save_as_template'], on_click=save_current_as_template)
            
            if st.session_state.get('wa_msg_save_success'):
                st.success(st.session_state.wa_msg_save_success)
                del st.session_state.wa_msg_save_success
            if st.session_state.get('wa_msg_save_error'):
                st.error(st.session_state.wa_msg_save_error)
                del st.session_state.wa_msg_save_error

            # Manage / Delete Templates (Admin or can_delete)
            _wa_user = st.session_state.get("user")
            _wa_perms = (_wa_user.get("permissions") or []) if isinstance(_wa_user, dict) else []
            _is_wa_admin = isinstance(_wa_user, dict) and (
                _wa_user.get("role") == "admin" or "all" in _wa_perms or "can_delete" in _wa_perms
            )
            if custom_templates and _is_wa_admin:
                st.markdown("---")
                st.markdown(lbl['wa_manage_templates'])
                for t_name in list(custom_templates.keys()):
                    m_col1, m_col2 = st.columns([4, 1])
                    m_col1.text(t_name)
                    
                    def delete_tpl(name=t_name):
                        u = st.session_state.get("user")
                        u_perms = (u.get("permissions") or []) if isinstance(u, dict) else []
                        if not isinstance(u, dict) or (
                            u.get("role") != "admin" and "all" not in u_perms and "can_delete" not in u_perms
                        ):
                            return
                        del templates_data["custom"][name]
                        save_templates(templates_data)
                        _tpl_is_ar = st.session_state.get("lang", "ar") != "en"
                        flash_toast(
                            "تم حذف القالب بنجاح" if _tpl_is_ar else "Template deleted successfully",
                            "success",
                        )

                    m_col2.button(lbl['wa_delete_template'], key=f"del_tpl_{t_name}", on_click=delete_tpl)
            st.info(lbl['wa_placeholders_guide'])

        # Attachment
        attachment = st.file_uploader(lbl['attach'], 
                                      type=["png","jpg","jpeg","gif","bmp","webp",
                                            "pdf","doc","docx","xls","xlsx","ppt","pptx",
                                            "mp4","avi","mov","mkv","webm","3gp",
                                            "mp3","wav","m4a","ogg","aac","opus",
                                            "zip","rar","7z","txt","csv"],
                                      key="wa_attachment")
        if attachment:
            st.success(lbl['attached'].format(attachment.name, round(attachment.size/1024, 1)))
        
        st.markdown(lbl['settings_title'])
        col_s1, col_s2, col_s3, col_s4, col_s5 = st.columns(5)
        with col_s1:
            min_delay = st.number_input("أدنى مهلة (ثانية)" if is_ar else "Min Delay (s)", min_value=30, max_value=300, value=60, disabled=st.session_state.wa_running,
                                        help=("🛡️ أدنى وقت انتظار عشوائي بين الرسائل (الافتراضي 60 ثانية)" if is_ar else "🛡️ Minimum random delay (default 60s)"))
        with col_s2:
            max_delay = st.number_input("أقصى مهلة (ثانية)" if is_ar else "Max Delay (s)", min_value=30, max_value=600, value=120, disabled=st.session_state.wa_running,
                                        help=("🛡️ أقصى وقت انتظار عشوائي بين الرسائل (الافتراضي 120 ثانية)" if is_ar else "🛡️ Maximum random delay (default 120s)"))
        with col_s3:
            # 🛡️ min_value = 5 على الأقل — ممنوع الصفر (كان يسمح بإلغاء الاستراحة تماماً)
            batch_size = st.number_input(lbl['batch_size'], min_value=5, max_value=100, value=10, help=lbl['batch_help'], disabled=st.session_state.wa_running)
        with col_s4:
            # 🛡️ min 3 دقائق بدل 1 (يوصى 10 دقائق فما فوق)
            batch_delay_mins = st.number_input(lbl['batch_delay'], min_value=3, max_value=60, value=10, disabled=st.session_state.wa_running,
                                               help=("🛡️ 3 دقائق على الأقل بين الدفعات (يوصى 10+)" if is_ar else "🛡️ Min 3 min between batches (recommended 10+)"))
            batch_delay = int(batch_delay_mins * 60)
        with col_s5:
            msg_switch_threshold = st.number_input("تبديل الرسالة بعد" if is_ar else "Switch msg after", min_value=1, max_value=50, value=2, disabled=st.session_state.wa_running)

        # Smart detect target changes
        current_fp = ",".join([trg['phone'] for trg in final_targets]) if final_targets else ""
        if current_fp != st.session_state.get('wa_sent_fingerprint', ''):
            st.session_state.wa_done = False

        # ══════════════════════════════════════════════════════════
        # 🚀 أزرار الإرسال / الإيقاف
        # ══════════════════════════════════════════════════════════
        btn1, btn2, btn3 = st.columns([1, 1, 2])
        with btn1:
            if st.session_state.get('wa_running', False):
                if st.button(lbl['stop'], type="primary", width='stretch', key="wa_stop_btn"):
                    st.session_state.wa_running = False
                    try:
                        track_current_action(
                            "whatsapp_stop",
                            summary_ar=f"إيقاف إرسال واتساب (ماركتنج) عند الرسالة {st.session_state.get('wa_idx', 0) + 1}",
                            summary_en=f"Stopped WhatsApp marketing sending at message {st.session_state.get('wa_idx', 0) + 1}",
                            target="حملة ماركتنج",
                            details={"mode": "marketing", "index": st.session_state.get('wa_idx', 0) + 1, "total": len(final_targets)},
                            page_override="whatsapp_marketing",
                        )
                    except Exception:
                        pass
                    # تنظيف المسارات المؤقتة غير المحفوظة في قاعدة العمال
                    _wdb_saved = set(st.session_state.get('wa_worker_db_attachments', []) or [])
                    for _p in [st.session_state.get('wa_temp_path')] + list(st.session_state.get('wa_temp_paths', []) or []):
                        if _p and _p not in _wdb_saved and os.path.exists(_p):
                            try: os.remove(_p)
                            except: pass
                    st.session_state.wa_temp_path = None
                    st.session_state.wa_temp_paths = []
                    st.toast("🛑 " + ("تم إيقاف الإرسال" if is_ar else "Sending stopped"))
                    st.rerun()
            else:
                has_valid_msg = any(msg.strip() != "" for msg in st.session_state.wa_messages) or st.session_state.get('wa_smart_mode', False)
                ready = len(final_targets) > 0 and has_valid_msg

                if st.session_state.get('wa_done', False) and current_fp == st.session_state.get('wa_sent_fingerprint', ''):
                    st.button(lbl['sent_done'], disabled=True, width='stretch')
                else:
                    if st.button(lbl['send'].format(len(final_targets)), disabled=not ready, width='stretch', type="primary", key="wa_send_btn"):
                        if is_mobile_app:
                            _mob_mkt_att_source = []
                            _mob_mkt_needs_att = False
                            _mob_mkt_att_save_failed = False
                            _wdb_att_m = st.session_state.get('wa_worker_db_attachments', []) or []
                            _is_from_wdb_m = st.session_state.get('wa_from_worker_db', False) or any(t.get('source') == 'worker_db' for t in final_targets)
                            if _is_from_wdb_m and _wdb_att_m:
                                _mob_mkt_needs_att = True
                                _mob_mkt_att_source = [str(p) for p in _wdb_att_m if p]
                            elif attachment is not None:
                                _mob_mkt_needs_att = True
                                try:
                                    import tempfile
                                    suffix = os.path.splitext(attachment.name)[1]
                                    _base_no_dot = os.path.join(os.getcwd(), "whatsapp_session")
                                    _base_with_dot = os.path.join(os.getcwd(), ".whatsapp_session")
                                    _temp_root = _base_no_dot if os.path.exists(_base_no_dot) else (_base_with_dot if os.path.exists(_base_with_dot) else _base_no_dot)
                                    _temp_dir = os.path.join(_temp_root, "wa_mobile_tmp")
                                    os.makedirs(_temp_dir, exist_ok=True)
                                    _t_file = tempfile.NamedTemporaryFile(delete=False, suffix=suffix, prefix="mkt_", dir=_temp_dir)
                                    _t_file.write(attachment.getvalue())
                                    _t_file.close()
                                    _mob_mkt_att_source = [_t_file.name]
                                except Exception:
                                    _mob_mkt_att_save_failed = True
                            _mob_mkt_att_paths = [p for p in _mob_mkt_att_source if os.path.isfile(p)]
                            _mob_mkt_att_payload = _register_mobile_wa_attachments(_mob_mkt_att_paths) if _mob_mkt_att_paths else []
                            _mob_mkt_att_bad = _mob_mkt_needs_att and (
                                _mob_mkt_att_save_failed
                                or not _mob_mkt_att_payload
                                or len(_mob_mkt_att_paths) != len(_mob_mkt_att_source)
                                or len(_mob_mkt_att_payload) != len(_mob_mkt_att_paths)
                            )
                            if _mob_mkt_att_bad:
                                st.error(
                                    "❌ " + (
                                        "تعذر تجهيز المرفق المحدد — سيتم الإرسال نصياً فقط لهذا التشغيل.أعد رفع المرفق إذا كنت تريد إرساله مع الرسائل."
                                        if is_ar else
                                        "Could not prepare the selected attachment — proceeding with text-only send for this run. Re-upload the attachment if you want it sent with messages."
                                    )
                                )
                                _mob_mkt_att_payload = []
                            else:
                                if _mob_mkt_att_payload:
                                    _remember_mobile_wa_attachment_paths(_mob_mkt_att_paths)
                            mob_mkt_queue = []
                            _live_smart = get_live_smart_templates() if st.session_state.get('wa_smart_mode', False) else None
                            _custom_job = st.session_state.get('wa_custom_job_val', '')
                            _wa_msgs = [m for m in st.session_state.get('wa_messages', [""]) if str(m).strip()] or [""]
                            for m_idx, trg in enumerate(final_targets):
                                _p = str(trg.get('phone', '') or '').strip()
                                _n = str(trg.get('name', 'Client') or 'Client').strip()
                                _v = str(trg.get('cv', '') or '').strip()
                                if not _p:
                                    continue
                                if st.session_state.get('wa_smart_mode', False):
                                    _final_m = generate_smart_message(_n, _v, custom_job=_custom_job, templates=_live_smart)
                                else:
                                    _tpl = _wa_msgs[(m_idx // max(1, int(msg_switch_threshold))) % len(_wa_msgs)]
                                    _final_m = _tpl
                                    for _k, _val_k in trg.items():
                                        _final_m = _final_m.replace("{" + str(_k) + "}", str(_val_k))
                                    _final_m = _final_m.replace("{Name}", _n).replace("{name}", _n).replace("{الاسم}", _n)
                                    _final_m = _final_m.replace("{CV}", _v).replace("{cv}", _v).replace("{السيرة}", _v)
                                    _final_m = re.sub(r'\n{3,}', '\n\n', _final_m).strip()
                                try:
                                    _final_m = _fix_whatsapp_direction(_final_m)
                                except Exception:
                                    pass
                                _q_item = {"name": _n, "phone": _p, "message": _final_m}
                                if _mob_mkt_att_payload:
                                    _q_item["attachments"] = _mob_mkt_att_payload
                                mob_mkt_queue.append(_q_item)
                            try:
                                track_current_action(
                                    "whatsapp_send",
                                    summary_ar=f"بدء إرسال حملة واتساب الجوال (ماركتنج): {len(mob_mkt_queue)} مستلم" + (f" — مع {len(_mob_mkt_att_payload)} مرفق" if _mob_mkt_att_payload else ""),
                                    summary_en=f"Started mobile WhatsApp marketing campaign: {len(mob_mkt_queue)} targets" + (f" — with {len(_mob_mkt_att_payload)} attachment(s)" if _mob_mkt_att_payload else ""),
                                    target=f"{len(mob_mkt_queue)} مستلم",
                                    details={"mode": "marketing_mobile", "total": len(mob_mkt_queue), "pkg": mkt_mobile_wa_pkg, "attachments": len(_mob_mkt_att_payload)},
                                    page_override="whatsapp_marketing",
                                )
                            except Exception:
                                pass
                            _dispatch_mobile_wa_campaign(mob_mkt_queue, mkt_mobile_wa_pkg, is_ar, "mkt")
                        else:
                            # Check WhatsApp connection
                            wa_stat = st.session_state.wa_service.get_status() if st.session_state.wa_service else "Stopped"
                            if wa_stat != "Connected":
                                st.error("⚠️ " + ("يرجى تشغيل محرك واتساب ومسح الباركود أولاً للاتصال" if is_ar else "Please start WhatsApp engine and scan QR first to connect"))
                            else:
                                # تحديد المرفقات: أولوية لمرفقات بحث قاعدة العمال إذا كان الإرسال منها
                                wdb_attachments = st.session_state.get('wa_worker_db_attachments', []) or []
                                is_from_wdb = st.session_state.get('wa_from_worker_db', False) or any(t.get('source') == 'worker_db' for t in final_targets)

                                temp_paths = []
                                attachment_info = ""
                                if is_from_wdb and wdb_attachments:
                                    # استخدام مرفقات بحث العمال مباشرة (محفوظة كمسارات ملفات)
                                    temp_paths = [p for p in wdb_attachments if p and os.path.exists(p)]
                                    st.session_state.wa_temp_paths = temp_paths
                                    st.session_state.wa_temp_path = None
                                    # استخراج تفاصيل الأنواع لتأكيد الإرسال
                                    _cnt_img = sum(1 for _tp in temp_paths if os.path.splitext(_tp)[1].lower() in ['.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp'])
                                    _cnt_vid = sum(1 for _tp in temp_paths if os.path.splitext(_tp)[1].lower() in ['.mp4', '.mov', '.avi', '.mkv', '.3gp', '.webm'])
                                    _cnt_aud = sum(1 for _tp in temp_paths if os.path.splitext(_tp)[1].lower() in ['.mp3', '.wav', '.m4a', '.ogg', '.aac'])
                                    _cnt_doc = sum(1 for _tp in temp_paths if os.path.splitext(_tp)[1].lower() in ['.pdf', '.doc', '.docx', '.txt', '.xls', '.xlsx', '.csv'])
                                    _parts = []
                                    if _cnt_img: _parts.append(f"{_cnt_img} صور" if is_ar else f"{_cnt_img} image(s)")
                                    if _cnt_vid: _parts.append(f"{_cnt_vid} فيديو" if is_ar else f"{_cnt_vid} video(s)")
                                    if _cnt_aud: _parts.append(f"{_cnt_aud} صوت" if is_ar else f"{_cnt_aud} audio")
                                    if _cnt_doc: _parts.append(f"{_cnt_doc} PDF/مستند" if is_ar else f"{_cnt_doc} doc(s)")
                                    _types_desc = f" ({' · '.join(_parts)})" if _parts else ""
                                    attachment_info = f"📎 {'تم تجهيز' if is_ar else 'Loaded'} {len(temp_paths)} {'مرفق' if is_ar else 'attachment(s)'}{_types_desc}"
                                    print(f"[{time.strftime('%H:%M:%S')}] 📎 WDB_ATTACHMENTS: Found {len(temp_paths)} valid attachment paths for worker DB send: {_types_desc}")
                                elif attachment:
                                    import tempfile
                                    suffix = os.path.splitext(attachment.name)[1]
                                    base_no_dot = os.path.join(os.getcwd(), "whatsapp_session")
                                    base_with_dot = os.path.join(os.getcwd(), ".whatsapp_session")
                                    temp_dir = base_no_dot if os.path.exists(base_no_dot) else (base_with_dot if os.path.exists(base_with_dot) else base_no_dot)
                                    os.makedirs(temp_dir, exist_ok=True)
                                    try:
                                        t_file = tempfile.NamedTemporaryFile(delete=False, suffix=suffix, dir=temp_dir)
                                        t_file.write(attachment.getvalue())
                                        t_file.close()
                                        temp_paths = [t_file.name]
                                        st.session_state.wa_temp_paths = temp_paths
                                        st.session_state.wa_temp_path = t_file.name
                                        attachment_info = f"📎 {'مع' if is_ar else 'With'} 1 {'مرفق' if is_ar else 'attachment'}"
                                        print(f"[{time.strftime('%H:%M:%S')}] 📎 SINGLE_ATTACHMENT: Saved {t_file.name}")
                                    except Exception as att_err:
                                        st.error(f"❌ {'فشل حفظ الملف المرفق: ' if is_ar else 'Failed to save attachment: '}{str(att_err)}")
                                        temp_paths = []
                                        st.session_state.wa_temp_paths = []
                                        st.session_state.wa_temp_path = None
                                else:
                                    # 🛡️ تنظيف المسارات القديمة إذا لم يوجد مرفق
                                    st.session_state.wa_temp_path = None
                                    st.session_state.wa_temp_paths = []

                                # عرض رسالة تأكيد للمستخدم قبل بدء الإرسال
                                if attachment_info:
                                    st.info(attachment_info + " " + ("سوف تُرسل مع كل رسالة" if is_ar else "will be sent with each message"))

                                st.session_state.wa_running = True
                                st.session_state.wa_idx = 0
                                st.session_state.wa_done = False
                                st.session_state.wa_sent_fingerprint = current_fp
                                try:
                                    _mk_att_n = len(temp_paths)
                                    _mk_sample = [f"{t.get('name', '')} — {t.get('phone', '')}" for t in final_targets[:5]]
                                    track_current_action(
                                        "whatsapp_send",
                                        summary_ar=f"بدء إرسال حملة واتساب (ماركتنج): {len(final_targets)} عميل" + (f" — مع {_mk_att_n} مرفق" if _mk_att_n else ""),
                                        summary_en=f"Started WhatsApp marketing campaign: {len(final_targets)} clients" + (f" — with {_mk_att_n} attachment(s)" if _mk_att_n else ""),
                                        target=f"{len(final_targets)} عميل",
                                        details={"mode": "marketing", "total": len(final_targets), "attachments": _mk_att_n, "smart_mode": bool(st.session_state.get('wa_smart_mode', False)), "sample": _mk_sample},
                                        page_override="whatsapp_marketing",
                                    )
                                except Exception:
                                    pass
                                st.rerun()

        if is_mobile_app and st.session_state.get("_mobile_wa_last_queue_mkt"):
            _render_mobile_quick_send_list(
                st.session_state.get("_mobile_wa_last_queue_mkt", []),
                mkt_mobile_wa_pkg,
                is_ar,
                "mkt",
            )


        # ══════════════════════════════════════════════════════════
        # 🚀 حلقة الإرسال والعداد التنازلي المباشر (Live Sending Loop & Countdown)
        # ══════════════════════════════════════════════════════════
        # 🛡️ إذا كان wa_running لكن لا توجد أهداف — أوقف الحلقة بأمان
        if st.session_state.get('wa_running', False) and not final_targets:
            st.session_state.wa_running = False
            st.session_state.wa_done = True
            st.warning("⚠️ " + ("لا توجد أرقام جاهزة للإرسال. ربما تم إرسالها جميعاً." if is_ar else "No numbers ready to send. They may have all been sent already."))
        elif st.session_state.get('wa_running', False) and final_targets:
            # 🐛 إصلاح انحراف المؤشر: final_targets قائمة "المعلّق فقط" وتتقلص مع كل نجاح،
            # فاستخدام wa_idx المطلق عليها كان يتخطى رقماً بعد كل نجاح ثم يتجاوز طول القائمة
            # فيتوقف فجأة عند منتصف القائمة نهائياً. الحل (كحلقة العملاء): المرور على القائمة
            # الكاملة wa_review_targets بمؤشر مطلق مع تخطي ما أُرسل مسبقاً.
            total_targets = len(st.session_state.wa_review_targets)
            curr_i = st.session_state.get('wa_idx', 0)
            while curr_i < total_targets and st.session_state.wa_review_targets[curr_i].get('is_sent', False):
                curr_i += 1
            st.session_state.wa_idx = curr_i

            if curr_i < total_targets:
                trg = st.session_state.wa_review_targets[curr_i]
                p = trg.get('phone', '')
                n = trg.get('name', 'Client')
                v = trg.get('cv', '')

                # 1. Progress Bar & Live Status Card
                sent_pct = (curr_i / total_targets * 100) if total_targets > 0 else 0
                st.progress(min(1.0, (curr_i + 1) / total_targets))

                temp_paths = st.session_state.get('wa_temp_paths', []) or []
                att_badge_html = ""
                att_log_tag = ""
                if temp_paths:
                    _cnt_img = sum(1 for _tp in temp_paths if os.path.splitext(_tp)[1].lower() in ['.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp'])
                    _cnt_vid = sum(1 for _tp in temp_paths if os.path.splitext(_tp)[1].lower() in ['.mp4', '.mov', '.avi', '.mkv', '.3gp', '.webm'])
                    _cnt_aud = sum(1 for _tp in temp_paths if os.path.splitext(_tp)[1].lower() in ['.mp3', '.wav', '.m4a', '.ogg', '.aac'])
                    _cnt_doc = sum(1 for _tp in temp_paths if os.path.splitext(_tp)[1].lower() in ['.pdf', '.doc', '.docx', '.txt', '.xls', '.xlsx', '.csv'])
                    _parts = []
                    if _cnt_img: _parts.append(f"🖼️ {_cnt_img} صور")
                    if _cnt_vid: _parts.append(f"🎬 {_cnt_vid} فيديو")
                    if _cnt_aud: _parts.append(f"🎵 {_cnt_aud} صوت")
                    if _cnt_doc: _parts.append(f"📄 {_cnt_doc} PDF/مستند")
                    _types_str = " · ".join(_parts) if _parts else f"{len(temp_paths)} ملفات"
                    att_badge_html = f"""
                    <div style="margin-top: 8px; padding: 6px 12px; background: rgba(0, 229, 255, 0.08); border: 1px solid rgba(0, 229, 255, 0.35); border-radius: 8px; color: #00E5FF; font-size: 0.88rem; font-weight: 600;">
                        📎 {'تم إرفاق ورفع المرفقات مع الرسالة بنجاح' if is_ar else 'Attachments attached with message'}: ({_types_str})
                    </div>
                    """
                    att_log_tag = f" [📎 مرفق معها: {_types_str}]"

                st.markdown(f"""
                <div style="background: rgba(0, 255, 100, 0.05); padding: 16px 20px; border-radius: 14px; border: 1.5px solid rgba(0, 255, 100, 0.3); margin: 12px 0; box-shadow: 0 0 15px rgba(0, 255, 100, 0.1);">
                    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px;">
                        <span style="color: #00FF88; font-weight: 700; font-size: 1.05rem;">📤 {'جاري إرسال الرسالة' if is_ar else 'Sending Message'}: {curr_i + 1} / {total_targets}</span>
                        <span style="color: #D4AF37; font-weight: 700; font-size: 1.05rem;">⌛ {'متبقٍ' if is_ar else 'Remaining'}: {total_targets - (curr_i + 1)}</span>
                    </div>
                    <div style="color: #FFFFFF; font-size: 0.95rem;">
                        👤 <strong>{n}</strong> · 📱 <span style="font-family: monospace; color: #00FF88;">{p}</span>
                    </div>
                    {att_badge_html}
                </div>
                """, unsafe_allow_html=True)

                # 2. Message Generation
                if st.session_state.get('wa_smart_mode', False):
                    final_msg = generate_smart_message(
                        n,
                        v,
                        custom_job=st.session_state.get('wa_custom_job_val', ''),
                        templates=get_live_smart_templates(),
                    )
                else:
                    msg_idx = (curr_i // max(1, int(msg_switch_threshold))) % len(st.session_state.wa_messages)
                    msg_template = st.session_state.wa_messages[msg_idx]
                    
                    final_msg = msg_template
                    for k, val_k in trg.items():
                        final_msg = final_msg.replace("{" + str(k) + "}", str(val_k))
                    final_msg = final_msg.replace("{Name}", n).replace("{name}", n).replace("{الاسم}", n)
                    final_msg = final_msg.replace("{CV}", v).replace("{cv}", v).replace("{السيرة}", v)
                    final_msg = re.sub(r'\n{3,}', '\n\n', final_msg).strip()

                # إزالة سطر HR Manager المكرر في الأعلى إن كان التوقيع نفسه
                # موجوداً بالأسفل (تكرار واضح) — مع الحفاظ على باقي المتن
                _sig_tail_re = r'(?:Best regards|Kind regards|Warm regards|Sincerely|With respect),?\nAbu Fahd\nHR Manager\s*$'
                if re.search(r'^HR Manager\s*(\n|$)', final_msg) and re.search(_sig_tail_re, final_msg):
                    final_msg = re.sub(r'^HR Manager\s*\n+', '', final_msg, count=1)

                # إضافة التوقيع الإنجليزي + إصلاح الاتجاه (LRM) حتى لا يلتصق الطابع الزمني بـ HR Manager
                if "HR Manager" not in final_msg:
                    final_msg = final_msg.rstrip() + "\n\nBest regards,\nAbu Fahd\nHR Manager"
                try:
                    final_msg = _fix_whatsapp_direction(final_msg)
                except Exception:
                    pass

                # 3. Send Message via WhatsApp Service
                # التحقق من حالة الخدمة قبل الإرسال
                if not st.session_state.wa_service or not getattr(st.session_state.wa_service, 'driver', None):
                    ok = False
                    log_msg = "محرك واتساب غير متصل (يرجى تشغيل المحرك أولاً)"
                    st.error("❌ محرك واتساب غير متصل! يرجى الضغط على 'Start Engine' أولاً")
                else:
                    try:
                        with st.spinner(f"🚀 {'جاري إرسال الرسالة والمرفقات إلى' if temp_paths else 'جاري إرسال الرسالة إلى'} {n} ({p})..."):
                            ok, log_msg = st.session_state.wa_service.send_message(p, final_msg, attachment_path=temp_paths)
                    except Exception as send_err:
                        ok = False
                        log_msg = f"خطأ في الإرسال: {str(send_err)}"
                        print(f"[{time.strftime('%H:%M:%S')}] ❌ SEND_EXCEPTION for {p}: {send_err}")

                # ⏸️ استراحة أمان مؤقتة (لا فشل لهذا الرقم ولا تقدّم في المؤشر):
                # عدّاد تنازلي ثم استئناف تلقائي من نفس الرقم — لا إيقاف نهائي إلا عند آخر رقم
                _pause = _wa_parse_safety_pause(log_msg) if not ok else None
                if _pause:
                    _p_kind, _p_secs, _p_reason = _pause
                    st.session_state.wa_logs.append({
                        "idx": curr_i + 1,
                        "name": n,
                        "phone": p,
                        "status": f"⏸️ استراحة أمان مؤقتة ({_p_reason}) — سيُستأنف تلقائياً لنفس الرقم",
                        "ok": True,
                        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    })
                    _pause_done = _wa_safety_pause_countdown(_p_kind, _p_secs, _p_reason, 'wa_running')
                    if _pause_done and st.session_state.get('wa_running', False):
                        try:
                            st.session_state.wa_service.resume_after_safety_pause(_p_kind)
                        except Exception:
                            pass
                        st.toast("▶️ " + ("استئناف الإرسال تلقائياً من نفس الرقم" if is_ar else "Auto-resuming from the same number"), icon="▶️")
                    st.rerun()

                # 4. Record Log
                entry = {
                    "idx": curr_i + 1,
                    "name": n,
                    "phone": p,
                    "status": (log_msg + att_log_tag) if ok else f"فشل ({log_msg})",
                    "ok": ok,
                    "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                }
                st.session_state.wa_logs.append(entry)
                try:
                    _wa_mk_log_sig = f"mkt:{st.session_state.get('wa_idx', 0)}:{p}"
                    if st.session_state.get("_activity_wa_last_send_sig") != _wa_mk_log_sig:
                        st.session_state["_activity_wa_last_send_sig"] = _wa_mk_log_sig
                        track_current_action(
                            "whatsapp_send_message",
                            summary_ar=("إرسال رسالة واتساب" if ok else "فشل إرسال رسالة واتساب") + f" إلى {n} — {p}" + (att_log_tag if ok else f" — {str(log_msg)[:140]}"),
                            summary_en=("Sent WhatsApp message" if ok else "Failed to send WhatsApp message") + f" to {n} — {p}" + (f" (with {len(temp_paths)} attachment(s))" if (temp_paths and ok) else "") + ("" if ok else f" — {str(log_msg)[:140]}"),
                            target=f"{n} — {p}",
                            details={
                                "mode": "marketing", "name": n, "phone": p, "ok": bool(ok),
                                "index": curr_i + 1, "total": total_targets,
                                "attachments": len(temp_paths) if temp_paths else 0,
                                "message_preview": str(final_msg)[:200],
                                "error": "" if ok else str(log_msg)[:160],
                            },
                            page_override="whatsapp_marketing",
                        )
                except Exception:
                    pass
                if ok:
                    st.session_state.wa_history.add(p)
                    save_wa_history(st.session_state.wa_history)
                    # تعليم بالفهرس المطلق الحالي مباشرة (لا بالبحث عن أول رقم مطابق)
                    if 0 <= curr_i < len(st.session_state.wa_review_targets):
                        st.session_state.wa_review_targets[curr_i]['is_sent'] = True

                # ⏸️ أخطاء الأمان عولجت أعلاه كاستراحات مؤقتة مع استئناف تلقائي —
                # هنا نتقدم للرقم التالي دائماً (التوقف النهائي الوحيد عند آخر رقم)
                if True:
                    # 5. Move to next index — مطلق في القائمة الكاملة مع تخطي المُرسَل مسبقاً
                    _next_i = curr_i + 1
                    while _next_i < total_targets and st.session_state.wa_review_targets[_next_i].get('is_sent', False):
                        _next_i += 1
                    st.session_state.wa_idx = _next_i

                    # 6. Check if completed — فقط عند الوصول لآخر القائمة الكاملة
                    if st.session_state.wa_idx >= total_targets:
                        st.session_state.wa_running = False
                        st.session_state.wa_done = True
                        # تنظيف جميع المسارات المؤقتة عدا المرفقات المحفوظة لقاعدة العمال
                        _wdb_saved = set(st.session_state.get('wa_worker_db_attachments', []) or [])
                        for _p in list(st.session_state.get('wa_temp_paths', []) or []):
                            if _p and _p not in _wdb_saved and os.path.exists(_p):
                                try: os.remove(_p)
                                except: pass
                        st.session_state.wa_temp_path = None
                        st.session_state.wa_temp_paths = []
                        st.balloons()
                        st.success("🎉 " + ("اكتمل إرسال جميع الرسائل بنجاح!" if is_ar else "All messages sent successfully!"))
                        time.sleep(1)
                        st.rerun()

                    else:
                        # 7. ⏱️ LIVE DYNAMIC RANDOM COUNTDOWN TIMER (60s - 120s unique per message)
                        is_batch_break = (batch_size > 0 and st.session_state.wa_idx % batch_size == 0)
                        if is_batch_break:
                            wait_seconds = batch_delay
                        else:
                            low_d = min(int(min_delay), int(max_delay))
                            high_d = max(int(min_delay), int(max_delay))
                            wait_seconds = random.randint(low_d, high_d)
                        
                        next_target = st.session_state.wa_review_targets[st.session_state.wa_idx]
                        next_n = next_target.get('name', 'Client')
                        next_p = next_target.get('phone', '')

                        c_title = "🛡️ استراحة دفعات بين الرسائل (حماية من الحظر)" if is_batch_break else f"⏳ انتظار عشوائي بين الرسائل ({wait_seconds} ثانية)"
                        if not is_ar:
                            c_title = "🛡️ Batch Break (Anti-Ban Protection)" if is_batch_break else f"⏳ Random Delay Between Messages ({wait_seconds}s)"
                        c_icon = "🛡️" if is_batch_break else "🎲"
                        c_border = "rgba(0, 229, 255, 0.4)" if is_batch_break else "rgba(0, 255, 136, 0.4)"
                        c_bg = "rgba(0, 229, 255, 0.06)" if is_batch_break else "rgba(0, 255, 136, 0.06)"
                        c_text = "#00E5FF" if is_batch_break else "#00FF88"

                        countdown_ph = st.empty()
                        for remaining in range(wait_seconds, 0, -1):
                            if not st.session_state.get('wa_running', False):
                                break
                            m, s = divmod(remaining, 60)
                            if m > 0:
                                time_display = f"{m:02d}:{s:02d} دقيقة" if is_ar else f"{m:02d}:{s:02d} min"
                            else:
                                time_display = f"{s} ثانية" if is_ar else f"{s} sec"

                            countdown_ph.markdown(f"""
                            <div style="background: {c_bg}; border: 1.5px solid {c_border}; border-radius: 16px; padding: 20px; text-align: center; margin: 15px 0; box-shadow: 0 0 25px rgba(0,0,0,0.3);">
                                <div style="color: {c_text}; font-size: 1.15rem; font-weight: 700; margin-bottom: 8px;">
                                    {c_icon} {c_title}
                                </div>
                                <div style="font-size: 2.6rem; font-weight: 800; color: #FFFFFF; font-family: 'Courier New', monospace; letter-spacing: 2px; text-shadow: 0 0 15px {c_text};">
                                    {time_display}
                                </div>
                                <div style="color: #bbb; font-size: 0.9rem; margin-top: 10px; border-top: 1px solid rgba(255,255,255,0.08); padding-top: 8px;">
                                    👤 {'الرقم التالي' if is_ar else 'Next'}: <strong>{next_n}</strong> · 📱 <span style="font-family: monospace;">{next_p}</span> · ({st.session_state.wa_idx} / {total_targets})
                                </div>
                            </div>
                            """, unsafe_allow_html=True)
                            time.sleep(1)
                        
                        countdown_ph.empty()
                        if st.session_state.get('wa_running', False):
                            st.rerun()

            else:
                st.session_state.wa_running = False
                st.session_state.wa_done = True
                st.rerun()

        # 📄 Professional 2026 Log Section
        if st.session_state.wa_logs:
            st.markdown("---")
            with st.expander(lbl['log_title'], expanded=True):
                log_h, log_del = st.columns([3, 1])
                with log_del:
                    if st.button(lbl['delete_log'], width='stretch', key="clear_log_btn"):
                        try:
                            track_current_action(
                                "whatsapp_clear_log",
                                summary_ar=f"مسح سجل إرسال الواتساب (ماركتنج) ({len(st.session_state.get('wa_logs', []))} سجل)",
                                summary_en=f"Cleared WhatsApp marketing send log ({len(st.session_state.get('wa_logs', []))} entries)",
                                target="سجل الإرسال",
                                details={"mode": "marketing", "entries": len(st.session_state.get('wa_logs', []))},
                                page_override="whatsapp_marketing",
                            )
                        except Exception:
                            pass
                        st.session_state.wa_logs = []
                        st.session_state.wa_done = False
                        flash_toast(
                            "تم مسح سجل الإرسال بنجاح" if is_ar else "Send log cleared successfully",
                            "success",
                        )
                        st.rerun()
                
                # Render logs in reverse (newest first)
                for entry in reversed(st.session_state.wa_logs):
                    # Fallback for old string-based logs if any exist during the transition
                    if isinstance(entry, str):
                        st.text(entry)
                        continue
                        
                    status_class = "status-success" if entry['ok'] else "status-error"
                    status_icon = "CHECK" if entry['ok'] else "ERROR" # Simplified icons or text
                    status_text = entry['status']
                    
                    # Modern Luxury Card Rendering
                    st.markdown(f"""
                    <div class="log-card">
                        <div class="log-info">
                            <div class="log-name">{entry['name']}</div>
                            <div class="log-phone">📱 {entry['phone']}</div>
                        </div>
                        <div class="log-status-group">
                            <div class="log-status">
                                <span class="status-badge {status_class}">{status_text}</span>
                                <span class="log-time">🕒 {entry['time']}</span>
                            </div>
                        </div>
                    </div>
                    """, unsafe_allow_html=True)

        # Diagnostic
        if status not in ["Connected", "Awaiting Login"]:
            with st.expander(lbl['diag']):
                if st.button(lbl['screenshot']):
                    img = st.session_state.wa_service.get_diagnostic_screenshot()
                    if img: st.image(f"data:image/png;base64,{img}")
