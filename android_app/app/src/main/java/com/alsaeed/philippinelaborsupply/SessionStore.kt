package com.alsaeed.philippinelaborsupply

import android.content.Context
import android.content.SharedPreferences
import org.json.JSONArray
import org.json.JSONObject

object SessionStore {

    private const val PREFS_NAME = "pls_persistent_session"
    private const val KEY_TOKEN = "mobile_token"
    private const val KEY_USERNAME = "mobile_username"
    private const val KEY_DISPLAY_NAME = "mobile_display_name"
    private const val KEY_LAST_WORKER_COUNT = "last_worker_count"
    private const val KEY_LAST_CUST_COUNT = "last_cust_count"
    private const val KEY_SEEN_IDS = "seen_notif_ids"
    private const val KEY_NOTIFICATION_INBOX = "notification_inbox"
    private const val MAX_NOTIFICATION_INBOX_ITEMS = 50
    private const val KEY_BATTERY_PROMPT_SHOWN = "battery_prompt_shown"
    private const val KEY_LAST_WEB_VERSION = "last_web_app_version"
    private const val KEY_PENDING_WEB_UPDATE_SUMMARY = "pending_web_update_summary"
    private const val KEY_PENDING_WEB_UPDATE_SUMMARY_EN = "pending_web_update_summary_en"
    private const val KEY_LAST_NOTIFIED_APK_CODE = "last_notified_apk_code"
    private const val KEY_SELECTED_WA_PKG = "selected_whatsapp_pkg"
    private const val KEY_UI_LANG = "ui_lang"

    @Volatile
    var isMainActivityForeground: Boolean = false

    @Volatile
    var lastHeartbeatAt: Long = 0L

    private val lock = Any()

    private fun prefs(context: Context): SharedPreferences =
        context.applicationContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    private fun currentUsername(context: Context): String =
        prefs(context).getString(KEY_USERNAME, null)?.trim()?.lowercase().orEmpty()

    // Notification watermarks, seen ids and inbox are stored per account so every
    // user is completely independent on the same device (reading/clearing/switching
    // one account never hides or removes another account's notifications).
    private fun userScopedKey(context: Context, base: String): String {
        val user = currentUsername(context).ifEmpty { "guest" }
        return "${base}__${user}"
    }

    private fun migrateLegacyNotificationData(
        p: SharedPreferences,
        editor: SharedPreferences.Editor,
        owner: String?
    ) {
        val suffix = if (!owner.isNullOrBlank()) "__${owner.trim().lowercase()}" else null
        if (suffix != null) {
            if (p.contains(KEY_LAST_WORKER_COUNT) && !p.contains(KEY_LAST_WORKER_COUNT + suffix)) {
                editor.putInt(KEY_LAST_WORKER_COUNT + suffix, p.getInt(KEY_LAST_WORKER_COUNT, -1))
            }
            if (p.contains(KEY_LAST_CUST_COUNT) && !p.contains(KEY_LAST_CUST_COUNT + suffix)) {
                editor.putInt(KEY_LAST_CUST_COUNT + suffix, p.getInt(KEY_LAST_CUST_COUNT, -1))
            }
            if (p.contains(KEY_SEEN_IDS) && !p.contains(KEY_SEEN_IDS + suffix)) {
                editor.putString(KEY_SEEN_IDS + suffix, p.getString(KEY_SEEN_IDS, "") ?: "")
            }
            if (p.contains(KEY_NOTIFICATION_INBOX) && !p.contains(KEY_NOTIFICATION_INBOX + suffix)) {
                editor.putString(
                    KEY_NOTIFICATION_INBOX + suffix,
                    p.getString(KEY_NOTIFICATION_INBOX, "[]") ?: "[]"
                )
            }
        }
        // Remove old unscoped keys so they can never leak to a different account.
        editor.remove(KEY_LAST_WORKER_COUNT)
        editor.remove(KEY_LAST_CUST_COUNT)
        editor.remove(KEY_SEEN_IDS)
        editor.remove(KEY_NOTIFICATION_INBOX)
    }

    fun saveSession(context: Context, username: String, token: String, displayName: String) {
        synchronized(lock) {
            val cleanUser = username.trim().lowercase()
            val cleanToken = token.trim()
            if (cleanUser.isEmpty() || cleanToken.isEmpty()) return

            val p = prefs(context)
            val prevUser = p.getString(KEY_USERNAME, null)?.trim()?.lowercase()
            val editor = p.edit()
            migrateLegacyNotificationData(p, editor, prevUser)
            editor
                .putString(KEY_USERNAME, cleanUser)
                .putString(KEY_TOKEN, cleanToken)
                .putString(KEY_DISPLAY_NAME, displayName.trim().ifEmpty { cleanUser })

            // Switching accounts intentionally preserves every user's own notifications.
            // Synchronous commit guarantees persistence even if the phone powers off immediately
            editor.commit()
        }
    }

    fun clearSession(context: Context) {
        synchronized(lock) {
            prefs(context).edit()
                .remove(KEY_TOKEN)
                .remove(KEY_USERNAME)
                .remove(KEY_DISPLAY_NAME)
                // Only remove legacy unscoped keys; per-user notification data stays isolated.
                .remove(KEY_LAST_WORKER_COUNT)
                .remove(KEY_LAST_CUST_COUNT)
                .remove(KEY_SEEN_IDS)
                .remove(KEY_NOTIFICATION_INBOX)
                .commit()
            lastHeartbeatAt = 0L
        }
    }

    fun getToken(context: Context): String? =
        prefs(context).getString(KEY_TOKEN, null)?.takeIf { it.isNotBlank() }

    fun getUsername(context: Context): String? =
        prefs(context).getString(KEY_USERNAME, null)?.takeIf { it.isNotBlank() }

    fun getDisplayName(context: Context): String? =
        prefs(context).getString(KEY_DISPLAY_NAME, null)?.takeIf { it.isNotBlank() }

    // UI language selected inside the Streamlit web interface ("ar" default, or "en").
    // Intentionally preserved across clearSession() so native revoked-session / update
    // notifications still use the user's selected language after logout.
    fun getUiLang(context: Context): String {
        val raw = prefs(context).getString(KEY_UI_LANG, "ar")?.trim()?.lowercase()
        return if (raw == "en") "en" else "ar"
    }

    fun setUiLang(context: Context, lang: String?) {
        val clean = if (lang?.trim()?.lowercase() == "en") "en" else "ar"
        prefs(context).edit().putString(KEY_UI_LANG, clean).apply()
    }

    fun isEnglishUi(context: Context): Boolean = getUiLang(context) == "en"

    fun isLoggedIn(context: Context): Boolean = getToken(context) != null

    fun getLastWorkerCount(context: Context): Int =
        prefs(context).getInt(userScopedKey(context, KEY_LAST_WORKER_COUNT), -1)

    fun setLastWorkerCount(context: Context, count: Int) {
        prefs(context).edit().putInt(userScopedKey(context, KEY_LAST_WORKER_COUNT), count).apply()
    }

    fun getLastCustomerCount(context: Context): Int =
        prefs(context).getInt(userScopedKey(context, KEY_LAST_CUST_COUNT), -1)

    fun setLastCustomerCount(context: Context, count: Int) {
        prefs(context).edit().putInt(userScopedKey(context, KEY_LAST_CUST_COUNT), count).apply()
    }

    fun isNotifSeen(context: Context, notifId: String): Boolean {
        synchronized(lock) {
            val raw = prefs(context).getString(userScopedKey(context, KEY_SEEN_IDS), "") ?: ""
            if (raw.isEmpty()) return false
            return raw.split("|").contains(notifId)
        }
    }

    fun markNotifSeen(context: Context, notifId: String) {
        synchronized(lock) {
            val p = prefs(context)
            val seenKey = userScopedKey(context, KEY_SEEN_IDS)
            val current = (p.getString(seenKey, "") ?: "")
                .split("|")
                .filter { it.isNotBlank() }
                .toMutableList()
            if (!current.contains(notifId)) {
                current.add(notifId)
            }
            val trimmed = if (current.size > 80) current.takeLast(80) else current
            p.edit().putString(seenKey, trimmed.joinToString("|")).apply()
        }
    }

    fun wasBatteryPromptShown(context: Context): Boolean =
        prefs(context).getBoolean(KEY_BATTERY_PROMPT_SHOWN, false)

    fun setBatteryPromptShown(context: Context) {
        prefs(context).edit().putBoolean(KEY_BATTERY_PROMPT_SHOWN, true).apply()
    }

    fun getLastWebVersion(context: Context): String? =
        prefs(context).getString(KEY_LAST_WEB_VERSION, null)?.takeIf { it.isNotBlank() }

    fun setLastWebVersion(context: Context, versionId: String) {
        prefs(context).edit().putString(KEY_LAST_WEB_VERSION, versionId.trim()).apply()
    }

    fun getPendingWebUpdateSummary(context: Context): String? {
        val p = prefs(context)
        val hasPending =
            p.contains(KEY_PENDING_WEB_UPDATE_SUMMARY) ||
                p.contains(KEY_PENDING_WEB_UPDATE_SUMMARY_EN)
        if (!hasPending) return null
        val raw = p.getString(KEY_PENDING_WEB_UPDATE_SUMMARY, "") ?: ""
        val rawEn = p.getString(KEY_PENDING_WEB_UPDATE_SUMMARY_EN, "") ?: ""
        return if (isEnglishUi(context)) {
            when {
                rawEn.isNotBlank() -> rawEn
                !NativeStrings.containsArabic(raw) -> raw
                else -> ""
            }
        } else {
            raw
        }
    }

    fun setPendingWebUpdateSummary(
        context: Context,
        summary: String?,
        summaryEn: String? = null
    ) {
        val editor = prefs(context).edit()
        if (summary == null) {
            editor.remove(KEY_PENDING_WEB_UPDATE_SUMMARY)
            editor.remove(KEY_PENDING_WEB_UPDATE_SUMMARY_EN)
        } else {
            editor.putString(KEY_PENDING_WEB_UPDATE_SUMMARY, summary)
            if (summaryEn.isNullOrBlank()) {
                editor.remove(KEY_PENDING_WEB_UPDATE_SUMMARY_EN)
            } else {
                editor.putString(KEY_PENDING_WEB_UPDATE_SUMMARY_EN, summaryEn)
            }
        }
        editor.apply()
    }

    fun getLastNotifiedApkCode(context: Context): Int =
        prefs(context).getInt(KEY_LAST_NOTIFIED_APK_CODE, 0)

    fun setLastNotifiedApkCode(context: Context, versionCode: Int) {
        prefs(context).edit().putInt(KEY_LAST_NOTIFIED_APK_CODE, versionCode).apply()
    }

    fun getSelectedWhatsAppPkg(context: Context): String? =
        prefs(context).getString(KEY_SELECTED_WA_PKG, null)?.takeIf { it.isNotBlank() }

    fun setSelectedWhatsAppPkg(context: Context, pkg: String?) {
        val editor = prefs(context).edit()
        if (pkg.isNullOrBlank()) {
            editor.remove(KEY_SELECTED_WA_PKG)
        } else {
            editor.putString(KEY_SELECTED_WA_PKG, pkg.trim())
        }
        editor.apply()
    }

    // Persistent in-app notification inbox shown by the web bell button.
    // Items store both Arabic + English payloads so the UI language can switch freely.
    fun addNotificationInboxItem(context: Context, item: JSONObject) {
        synchronized(lock) {
            val p = prefs(context)
            val inboxKey = userScopedKey(context, KEY_NOTIFICATION_INBOX)
            val arr = try {
                JSONArray(p.getString(inboxKey, "[]") ?: "[]")
            } catch (_: Exception) {
                JSONArray()
            }
            val itemId = item.optString("id", "").trim()
            if (itemId.isNotEmpty()) {
                for (i in 0 until arr.length()) {
                    val existing = arr.optJSONObject(i) ?: continue
                    if (existing.optString("id", "") == itemId) return
                }
            }
            val updated = JSONArray()
            updated.put(item)
            var kept = 0
            for (i in 0 until arr.length()) {
                if (kept >= MAX_NOTIFICATION_INBOX_ITEMS - 1) break
                updated.put(arr.get(i))
                kept += 1
            }
            p.edit().putString(inboxKey, updated.toString()).apply()
        }
    }

    fun getNotificationInboxJson(context: Context): String {
        synchronized(lock) {
            val raw = prefs(context).getString(userScopedKey(context, KEY_NOTIFICATION_INBOX), "[]") ?: "[]"
            return try {
                JSONArray(raw).toString()
            } catch (_: Exception) {
                "[]"
            }
        }
    }

    fun markNotificationInboxRead(context: Context) {
        synchronized(lock) {
            val p = prefs(context)
            val inboxKey = userScopedKey(context, KEY_NOTIFICATION_INBOX)
            val arr = try {
                JSONArray(p.getString(inboxKey, "[]") ?: "[]")
            } catch (_: Exception) {
                JSONArray()
            }
            var changed = false
            for (i in 0 until arr.length()) {
                val obj = arr.optJSONObject(i) ?: continue
                if (!obj.optBoolean("read", false)) {
                    obj.put("read", true)
                    changed = true
                }
            }
            if (changed) {
                p.edit().putString(inboxKey, arr.toString()).apply()
            }
        }
    }

    fun deleteNotificationFromInbox(context: Context, id: String) {
        synchronized(lock) {
            val p = prefs(context)
            val inboxKey = userScopedKey(context, KEY_NOTIFICATION_INBOX)
            val arr = try {
                JSONArray(p.getString(inboxKey, "[]") ?: "[]")
            } catch (_: Exception) {
                JSONArray()
            }
            val out = JSONArray()
            var changed = false
            for (i in 0 until arr.length()) {
                val obj = arr.optJSONObject(i) ?: continue
                if (obj.optString("id", "") != id) {
                    out.put(obj)
                } else {
                    changed = true
                }
            }
            if (changed) {
                p.edit().putString(inboxKey, out.toString()).apply()
            }
        }
    }

    fun clearNotificationInbox(context: Context) {
        synchronized(lock) {
            prefs(context).edit().remove(userScopedKey(context, KEY_NOTIFICATION_INBOX)).apply()
        }
    }
}
