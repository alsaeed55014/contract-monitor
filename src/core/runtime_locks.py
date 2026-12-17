"""Process-wide runtime state shared across Streamlit script runs/sessions.

Streamlit re-executes the main script in a fresh module namespace on every
rerun, so locks/registries created at app.py module level would not be shared
between sessions. Importing them from this module keeps a single instance per
process, protecting the JSON files written by heartbeats and connecting a
browser disconnect to the matching login-history row.
"""

import threading

# Protects login_history.json reads/writes (logins, logouts, heartbeats, reconcile)
LOGIN_HISTORY_LOCK = threading.RLock()

# Protects online_users.json reads/writes
ONLINE_USERS_LOCK = threading.RLock()

# Maps Streamlit session_id -> {"username", "login_session_id", "ts"}
ACTIVE_STREAMLIT_SESSIONS = {}

# login_session_id -> disconnect timestamp (guards in-flight script runs from
# re-opening a row that was just closed because the browser disconnected)
DISCONNECTED_LOGIN_SESSIONS = {}

# Protects both registries above
ACTIVE_STREAMLIT_SESSIONS_LOCK = threading.RLock()
