"""Process-wide locks shared across Streamlit script runs/sessions.

Streamlit re-executes the main script in a fresh module namespace on every
rerun, so locks created at app.py module level would not be shared between
sessions. Importing them from this module keeps a single lock instance per
process, protecting the JSON files written by heartbeats.
"""

import threading

# Protects login_history.json reads/writes (logins, logouts, heartbeats, reconcile)
LOGIN_HISTORY_LOCK = threading.RLock()

# Protects online_users.json reads/writes
ONLINE_USERS_LOCK = threading.RLock()
