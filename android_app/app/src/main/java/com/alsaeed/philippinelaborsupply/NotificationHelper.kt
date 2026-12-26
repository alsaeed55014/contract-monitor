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
import android.media.MediaPlayer
import android.net.Uri
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import org.json.JSONArray
import org.json.JSONObject

object NotificationHelper {

    const val ALERT_CHANNEL_ID = "pls_alerts_channel_v2"
    const val SERVICE_CHANNEL_ID = "pls_monitor_service_v1"
    const val DOWNLOAD_CHANNEL_ID = "pls_downloads_channel"
    const val SERVICE_NOTIFICATION_ID = 202601
    const val ACTION_SESSION_REVOKED = "com.alsaeed.philippinelaborsupply.ACTION_SESSION_REVOKED"
    const val EXTRA_REVOKE_REASON = "revoke_reason"

    private val snapshotLock = Any()

    fun getChimeUri(context: Context): Uri =
        Uri.parse("android.resource://${context.packageName}/${R.raw.notif_chime}")

    fun createChannels(context: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager

        // 1. High-priority live alerts channel with custom loud luxury bell chime & vibration
        val audioAttrs = AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_NOTIFICATION)
            .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
            .build()

        val alertsChannel = NotificationChannel(
            ALERT_CHANNEL_ID,
            context.getString(R.string.alerts_channel_name),
            NotificationManager.IMPORTANCE_HIGH
        ).apply {
            description = context.getString(R.string.alerts_channel_desc)
            enableLights(true)
            lightColor = Color.parseColor("#D4AF37")
            enableVibration(true)
            vibrationPattern = longArrayOf(0L, 280L, 140L, 280L)
            lockscreenVisibility = Notification.VISIBILITY_PUBLIC
            setSound(getChimeUri(context), audioAttrs)
        }
        nm.createNotificationChannel(alertsChannel)

        // 2. Silent low-importance channel for the persistent background monitor service
        val serviceChannel = NotificationChannel(
            SERVICE_CHANNEL_ID,
            context.getString(R.string.monitor_channel_name),
            NotificationManager.IMPORTANCE_LOW
        ).apply {
            description = context.getString(R.string.monitor_channel_desc)
            setSound(null, null)
            enableVibration(false)
            setShowBadge(false)
        }
        nm.createNotificationChannel(serviceChannel)

        // 3. File downloads channel
        val downloadsChannel = NotificationChannel(
            DOWNLOAD_CHANNEL_ID,
            context.getString(R.string.download_notif_channel),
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
        val bodyText = if (!displayUser.isNullOrBlank()) {
            "$displayUser • ${context.getString(R.string.monitor_service_text)}"
        } else {
            context.getString(R.string.monitor_service_text)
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
            } catch (_: Exception) {
                // Ignore malformed snapshot cleanly
            }
        }
    }

    private fun notifyNewRows(context: Context, arr: JSONArray?, previousCount: Int) {
        if (arr == null || arr.length() == 0) return
        var playedDirectChime = false
        for (i in 0 until arr.length()) {
            val item = arr.optJSONObject(i) ?: continue
            val rowIndex = item.optInt("row_index", -1)
            val id = item.optString("id", "")
            val title = item.optString("title", context.getString(R.string.app_name))
            val body = item.optString("body", "")
            if (rowIndex > previousCount && id.isNotBlank() && !SessionStore.isNotifSeen(context, id)) {
                SessionStore.markNotifSeen(context, id)
                showAlertNotification(context, title, body, id.hashCode())
                if (!playedDirectChime) {
                    playedDirectChime = true
                    // Also play direct chime if app is open on foreground so sound is unmistakable
                    if (SessionStore.isMainActivityForeground) {
                        playChimeAudio(context)
                    }
                }
            }
        }
    }

    fun showAlertNotification(context: Context, title: String, body: String, notifId: Int) {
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

        val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.notify(notifId, builder.build())
    }

    fun playTestAlert(context: Context) {
        showAlertNotification(
            context,
            context.getString(R.string.test_alert_title),
            context.getString(R.string.test_alert_body),
            (System.currentTimeMillis() and 0x7FFFFFFF).toInt()
        )
        playChimeAudio(context)
    }

    fun playChimeAudio(context: Context) {
        try {
            val mp = MediaPlayer()
            mp.setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_NOTIFICATION)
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
            mp.setOnPreparedListener { player -> player.start() }
            mp.prepareAsync()
        } catch (_: Exception) {
            // Ignore audio playback errors if device blocks audio focus
        }
    }

    fun showSessionRevokedNotification(context: Context, reason: String) {
        val body = if (reason == "deleted") {
            context.getString(R.string.revoked_deleted)
        } else {
            context.getString(R.string.revoked_password_changed)
        }
        showAlertNotification(
            context,
            context.getString(R.string.revoked_title),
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

    fun canPostNotifications(context: Context): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return true
        return ContextCompat.checkSelfPermission(
            context,
            Manifest.permission.POST_NOTIFICATIONS
        ) == PackageManager.PERMISSION_GRANTED
    }
}
