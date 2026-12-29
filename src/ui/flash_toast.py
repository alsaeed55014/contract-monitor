# -*- coding: utf-8 -*-
"""One-shot toast queue that survives ``st.rerun()``.

Delete / clear handlers usually call ``st.rerun()`` immediately after the data
is mutated, which wipes any ``st.success`` / ``st.toast`` emitted in the same
run. Queue the confirmation message here before rerunning, then render it once
at the top of the next app run (see ``render_flash_toast`` in ``app.py``).
"""

import streamlit as st

FLASH_TOAST_KEY = "_pls_flash_toast"


def flash_toast(message, typ="success"):
    """Queue a toast to be rendered once on the next app run."""
    if not message:
        return
    try:
        st.session_state[FLASH_TOAST_KEY] = (str(message), str(typ or "success"))
    except Exception:
        pass


def pop_flash_toast():
    """Return and clear the queued toast as ``(message, typ)`` or ``None``."""
    try:
        pending = st.session_state.pop(FLASH_TOAST_KEY, None)
    except Exception:
        return None
    if not pending:
        return None
    try:
        message, typ = pending
    except Exception:
        message, typ = pending, "success"
    if not message:
        return None
    return str(message), str(typ or "success")
