package com.alsaeed.philippinelaborsupply

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.media.AudioAttributes
import android.media.AudioManager
import android.media.MediaPlayer
import android.net.Uri
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import org.json.JSONArray
import org.json.JSONObject

object NotificationHelper {

    // Bumped to v3 to force fresh channel settings (loud sound + vibration) on devices
    // that may have the older channel created with muted/default settings.
    const val ALERT_CHANNEL_ID = "pls_alerts_channel_v3"
    const val SERVICE_CHANNEL_ID = "pls_monitor_service_v1"
    const val DOWNLOAD_CHANNEL_ID = "pls_downloads_channel"
    const val SERVICE_NOTIFICATION_ID = 202601
    const val WEB_UPDATE_NOTIFICATION_ID = 202650
    const val APK_UPDATE_NOTIFICATION_ID = 202651
    const val ACTION_SESSION_REVOKED = "com.alsaeed.philippinelaborsupply.ACTION_SESSION_REVOKED"
    const val ACTION_WEB_UPDATE_AVAILABLE = "com.alsaeed.philippinelaborsupply.ACTION_WEB_UPDATE_AVAILABLE"
    const val EXTRA_REVOKE_REASON = "revoke_reason"
    const val EXTRA_UPDATE_SUMMARY = "update_summary"
    const val EXTRA_REFRESH_FOR_UPDATE = "refresh_for_update"
    const val EXTRA_APK_UPDATE_URL = "apk_update_url"
    const val EXTRA_APK_UPDATE_VERSION = "apk_update_version"

    private val snapshotLock = Any()

    fun getChimeUri(context: Context): Uri =
        Uri.parse("android.resource://${context.packageName}/${R.raw.notif_chime}")

    fun createChannels(context: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager

        // 1. High-priority live alerts channel with custom loud luxury bell chime & vibration
        val audioAttrs = AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_ALARM)
            .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
            .build()

        val alertsChannel = NotificationChannel(
            ALERT_CHANNEL_ID,
            NativeStrings.s(context, R.string.alerts_channel_name, R.string.alerts_channel_name_en),
            NotificationManager.IMPORTANCE_HIGH
        ).apply {
            description = NativeStrings.s(context, R.string.alerts_channel_desc, R.string.alerts_channel_desc_en)
            enableLights(true)
            lightColor = Color.parseColor("#D4AF37")
            enableVibration(true)
            vibrationPattern = longArrayOf(0L, 350L, 150L, 350L, 150L, 500L)
            lockscreenVisibility = Notification.VISIBILITY_PUBLIC
            setSound(getChimeUri(context), audioAttrs)
            setShowBadge(true)
        }
        nm.createNotificationChannel(alertsChannel)

        // 2. Silent low-importance channel for the persistent background monitor service
        val serviceChannel = NotificationChannel(
            SERVICE_CHANNEL_ID,
            NativeStrings.s(context, R.string.monitor_channel_name, R.string.monitor_channel_name_en),
            NotificationManager.IMPORTANCE_LOW
        ).apply {
            description = NativeStrings.s(context, R.string.monitor_channel_desc, R.string.monitor_channel_desc_en)
            setSound(null, null)
            enableVibration(false)
            setShowBadge(false)
        }
        nm.createNotificationChannel(serviceChannel)

        // 3. File downloads channel
        val downloadsChannel = NotificationChannel(
            DOWNLOAD_CHANNEL_ID,
            NativeStrings.s(context, R.string.download_notif_channel, R.string.download_notif_channel_en),
            NotificationManager.IMPORTANCE_DEFAULT
        )
        nm.createNotificationChannel(downloadsChannel)
    }

    fun buildForegroundServiceNotification(context: Context): Notification {
        createChannels(context)
        val openIntent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        val pi = PendingIntent.getActivity(
            context,
            1001,
            openIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val displayUser = SessionStore.getDisplayName(context)
        val monitorText = NativeStrings.s(
            context,
            R.string.monitor_service_text,
            R.string.monitor_service_text_en
        )
        val bodyText = if (!displayUser.isNullOrBlank()) {
            "$displayUser • $monitorText"
        } else {
            monitorText
        }

        return NotificationCompat.Builder(context, SERVICE_CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_bell)
            .setContentTitle(context.getString(R.string.monitor_service_title))
            .setContentText(bodyText)
            .setColor(ContextCompat.getColor(context, R.color.luxury_gold))
            .setOngoing(true)
            .setSilent(true)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setContentIntent(pi)
            .build()
    }

    // Compare live Google Sheets snapshot from app.py against this device's saved counts.
    // Fires high-priority native Android notifications + luxury chime sound for every new worker/customer.
    fun processSnapshot(context: Context, jsonStr: String) {
        if (!SessionStore.isLoggedIn(context)) return
        synchronized(snapshotLock) {
            try {
                val obj = JSONObject(jsonStr)
                // NOTE: UI language is owned by SessionStore and updated explicitly via the
                // onUiLanguageChanged bridge from the foreground web UI. Do NOT overwrite it
                // from the snapshot: the background monitor session may have been started
                // with an older ?lang= query param after the user switched languages.
                val workerCount = obj.optInt("worker_count", -1)
                val custCount = obj.optInt("cust_count", -1)
                val recentWorkers = obj.optJSONArray("recent_workers")
                val recentCustomers = obj.optJSONArray("recent_customers")

                if (workerCount >= 0) {
                    val savedW = SessionStore.getLastWorkerCount(context)
                    if (savedW < 0) {
                        // First sync right after login: record baseline silently
                        SessionStore.setLastWorkerCount(context, workerCount)
                    } else if (workerCount < savedW) {
                        // Rows deleted in sheet: sync down cleanly
                        SessionStore.setLastWorkerCount(context, workerCount)
                    } else if (workerCount > savedW) {
                        notifyNewRows(context, recentWorkers, savedW)
                        SessionStore.setLastWorkerCount(context, workerCount)
                    }
                }

                if (custCount >= 0) {
                    val savedC = SessionStore.getLastCustomerCount(context)
                    if (savedC < 0) {
                        SessionStore.setLastCustomerCount(context, custCount)
                    } else if (custCount < savedC) {
                        SessionStore.setLastCustomerCount(context, custCount)
                    } else if (custCount > savedC) {
                        notifyNewRows(context, recentCustomers, savedC)
                        SessionStore.setLastCustomerCount(context, custCount)
                    }
                }

                // Check for any deployed Web App update (app.py / src/ code change)
                val appVer = obj.optJSONObject("app_version")
                if (appVer != null) {
                    val verId = appVer.optString("id", "").trim()
                    val rawSummary = appVer.optString("summary", "").trim()
                    val rawSummaryEn = appVer.optString("summary_en", "").trim()
                    val resolvedEnSummary = when {
                        rawSummaryEn.isNotBlank() -> rawSummaryEn
                        !NativeStrings.containsArabic(rawSummary) -> rawSummary
                        else -> ""
                    }
                    val summary = if (SessionStore.isEnglishUi(context)) {
                        resolvedEnSummary
                    } else {
                        rawSummary
                    }
                    if (verId.isNotBlank()) {
                        val savedVer = SessionStore.getLastWebVersion(context)
                        if (savedVer == null) {
                            // First baseline on this device: store silently
                            SessionStore.setLastWebVersion(context, verId)
                        } else if (verId != savedVer) {
                            SessionStore.setLastWebVersion(context, verId)
                            // Keep both language variants so a later UI language switch can
                            // refresh the banner without showing Arabic in the English UI.
                            SessionStore.setPendingWebUpdateSummary(
                                context,
                                rawSummary,
                                resolvedEnSummary
                            )
                            showWebUpdateNotification(context, summary)
                            sendWebUpdateBroadcast(context, summary)
                            playChimeIfAudible(context)
                        }
                    }
                }
            } catch (_: Exception) {
                // Ignore malformed snapshot cleanly
            }
        }
    }

    private fun notifyNewRows(context: Context, arr: JSONArray?, previousCount: Int) {
        if (arr == null || arr.length() == 0) return
        val useEnglish = SessionStore.isEnglishUi(context)
        var playedDirectChime = false
        for (i in 0 until arr.length()) {
            val item = arr.optJSONObject(i) ?: continue
            val rowIndex = item.optInt("row_index", -1)
            val id = item.optString("id", "")
            val title = if (useEnglish) {
                item.optString("title_en", "").trim().ifEmpty {
                    item.optString("title", context.getString(R.string.app_name))
                }
            } else {
                item.optString("title", context.getString(R.string.app_name))
            }
            val body = if (useEnglish) {
                item.optString("body_en", "").trim().ifEmpty {
                    item.optString("body", "")
                }
            } else {
                item.optString("body", "")
            }
            if (rowIndex > previousCount && id.isNotBlank() && !SessionStore.isNotifSeen(context, id)) {
                SessionStore.markNotifSeen(context, id)
                val phone = PhoneExtractor.extractFromItem(item)
                try {
                    val inboxItem = JSONObject()
                    inboxItem.put("id", id)
                    inboxItem.put("title", item.optString("title", ""))
                    inboxItem.put("body", item.optString("body", ""))
                    inboxItem.put("title_en", item.optString("title_en", ""))
                    inboxItem.put("body_en", item.optString("body_en", ""))
                    inboxItem.put("type", item.optString("type", ""))
                    inboxItem.put("time", item.optString("time", ""))
                    if (phone.isNotBlank()) inboxItem.put("phone", phone)
                    // Full table-row details (worker staff row / customer request row)
                    // power the in-panel "View Details" viewer without any navigation.
                    item.optJSONArray("details")?.let { inboxItem.put("details", it) }
                    inboxItem.put("ts", System.currentTimeMillis())
                    inboxItem.put("read", false)
                    SessionStore.addNotificationInboxItem(context, inboxItem)
                } catch (_: Exception) {
                }
                showAlertNotification(context, title, body, id.hashCode(), phone)
                if (!playedDirectChime) {
                    playedDirectChime = true
                    // Play direct audible chime whenever ringer is normal (guarantees clear alert sound
                    // on Huawei/Honor/Samsung/Xiaomi both in foreground AND background!)
                    playChimeIfAudible(context)
                }
            }
        }
    }

    fun showAlertNotification(
        context: Context,
        title: String,
        body: String,
        notifId: Int,
        phone: String = ""
    ) {
        createChannels(context)
        if (!canPostNotifications(context)) return

        val openIntent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        val pi = PendingIntent.getActivity(
            context,
            notifId,
            openIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val builder = NotificationCompat.Builder(context, ALERT_CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_bell)
            .setContentTitle(title)
            .setContentText(body.replace("\n", " • "))
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setColor(ContextCompat.getColor(context, R.color.luxury_gold))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setCategory(NotificationCompat.CATEGORY_MESSAGE)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setAutoCancel(true)
            .setContentIntent(pi)
            .setSound(getChimeUri(context))
            .setVibrate(longArrayOf(0L, 280L, 140L, 280L))

        // If the alert contains a worker/customer mobile number, expose direct
        // Copy Number and Call actions right on the system notification.
        val resolvedPhone = PhoneExtractor.cleanCandidate(phone)
        if (resolvedPhone.isNotEmpty()) {
            val copyIntent = Intent(context, NotificationActionReceiver::class.java).apply {
                action = NotificationActionReceiver.ACTION_COPY_PHONE
                putExtra(NotificationActionReceiver.EXTRA_PHONE, resolvedPhone)
            }
            val copyPi = PendingIntent.getBroadcast(
                context,
                notifId + 101,
                copyIntent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
            )
            val callIntent = Intent(Intent.ACTION_DIAL, Uri.parse("tel:$resolvedPhone")).apply {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            val callPi = PendingIntent.getActivity(
                context,
                notifId + 102,
                callIntent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
            )
            builder.addAction(
                R.drawable.ic_action_copy,
                NativeStrings.s(context, R.string.notif_action_copy_phone, R.string.notif_action_copy_phone_en),
                copyPi
            )
            builder.addAction(
                R.drawable.ic_action_call,
                NativeStrings.s(context, R.string.notif_action_call, R.string.notif_action_call_en),
                callPi
            )
        }

        val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.notify(notifId, builder.build())
    }

    fun playTestAlert(context: Context) {
        showAlertNotification(
            context,
            NativeStrings.s(context, R.string.test_alert_title, R.string.test_alert_title_en),
            NativeStrings.s(context, R.string.test_alert_body, R.string.test_alert_body_en),
            (System.currentTimeMillis() and 0x7FFFFFFF).toInt()
        )
        playChimeAudio(context)
    }

    fun playChimeIfAudible(context: Context) {
        // Always play the alert chime for new requests/updates (best effort).
        // The notification channel also carries the sound; this direct playback is an
        // extra guarantee on devices that suppress channel sounds in some states.
        playChimeAudio(context)
    }

    fun playChimeAudio(context: Context) {
        try {
            val mp = MediaPlayer()
            mp.setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_ALARM)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                    .build()
            )
            mp.setDataSource(context.applicationContext, getChimeUri(context))
            mp.setOnCompletionListener { player ->
                try {
                    player.release()
                } catch (_: Exception) {
                }
            }
            mp.setOnErrorListener { player, _, _ ->
                try {
                    player.release()
                } catch (_: Exception) {
                }
                true
            }
            mp.setOnPreparedListener { player ->
                try { player.setVolume(1.0f, 1.0f) } catch (_: Exception) {}
                player.start()
            }
            mp.prepareAsync()
        } catch (_: Exception) {
            // Ignore audio playback errors if device blocks audio focus
        }
    }

    fun showSessionRevokedNotification(context: Context, reason: String) {
        val body = if (reason == "deleted") {
            NativeStrings.s(context, R.string.revoked_deleted, R.string.revoked_deleted_en)
        } else {
            NativeStrings.s(
                context,
                R.string.revoked_password_changed,
                R.string.revoked_password_changed_en
            )
        }
        showAlertNotification(
            context,
            NativeStrings.s(context, R.string.revoked_title, R.string.revoked_title_en),
            body,
            202699
        )
    }

    fun sendSessionRevokedBroadcast(context: Context, reason: String) {
        val intent = Intent(ACTION_SESSION_REVOKED).apply {
            setPackage(context.packageName)
            putExtra(EXTRA_REVOKE_REASON, reason)
        }
        context.sendBroadcast(intent)
    }

    fun sendWebUpdateBroadcast(context: Context, summary: String) {
        val intent = Intent(ACTION_WEB_UPDATE_AVAILABLE).apply {
            setPackage(context.packageName)
            putExtra(EXTRA_UPDATE_SUMMARY, summary)
        }
        context.sendBroadcast(intent)
    }

    fun showWebUpdateNotification(context: Context, summary: String) {
        createChannels(context)
        if (!canPostNotifications(context)) return

        val openIntent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            putExtra(EXTRA_REFRESH_FOR_UPDATE, true)
            putExtra(EXTRA_UPDATE_SUMMARY, summary)
        }
        val pi = PendingIntent.getActivity(
            context,
            WEB_UPDATE_NOTIFICATION_ID,
            openIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val title = NativeStrings.s(
            context,
            R.string.web_update_notif_title,
            R.string.web_update_notif_title_en
        )
        val body = if (summary.isNotBlank()) {
            NativeStrings.f(
                context,
                R.string.web_update_notif_body_with_note,
                R.string.web_update_notif_body_with_note_en,
                summary
            )
        } else {
            NativeStrings.s(
                context,
                R.string.web_update_notif_body,
                R.string.web_update_notif_body_en
            )
        }

        val builder = NotificationCompat.Builder(context, ALERT_CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_bell)
            .setContentTitle(title)
            .setContentText(body.replace("\n", " • "))
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setColor(ContextCompat.getColor(context, R.color.luxury_gold))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setCategory(NotificationCompat.CATEGORY_STATUS)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setAutoCancel(true)
            .setContentIntent(pi)
            .setSound(getChimeUri(context))
            .setVibrate(longArrayOf(0L, 250L, 120L, 250L))

        val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.notify(WEB_UPDATE_NOTIFICATION_ID, builder.build())
    }

    fun showApkUpdateNotification(context: Context, versionName: String, downloadUrl: String) {
        createChannels(context)
        if (!canPostNotifications(context)) return

        val openIntent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            putExtra(EXTRA_APK_UPDATE_URL, downloadUrl)
            putExtra(EXTRA_APK_UPDATE_VERSION, versionName)
        }
        val pi = PendingIntent.getActivity(
            context,
            APK_UPDATE_NOTIFICATION_ID,
            openIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val title = NativeStrings.f(
            context,
            R.string.apk_update_notif_title,
            R.string.apk_update_notif_title_en,
            versionName
        )
        val body = NativeStrings.s(
            context,
            R.string.apk_update_notif_body,
            R.string.apk_update_notif_body_en
        )

        val builder = NotificationCompat.Builder(context, ALERT_CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_download)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setColor(ContextCompat.getColor(context, R.color.luxury_gold))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setAutoCancel(true)
            .setContentIntent(pi)
            .setSound(getChimeUri(context))
            .setVibrate(longArrayOf(0L, 250L, 120L, 250L))

        val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.notify(APK_UPDATE_NOTIFICATION_ID, builder.build())
    }

    fun canPostNotifications(context: Context): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return true
        return ContextCompat.checkSelfPermission(
            context,
            Manifest.permission.POST_NOTIFICATIONS
        ) == PackageManager.PERMISSION_GRANTED
    }
}
