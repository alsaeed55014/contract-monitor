package com.alsaeed.philippinelaborsupply

import android.content.BroadcastReceiver
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.widget.Toast

/**
 * Handles actions attached to native alert notifications (currently: copy the
 * mobile number extracted from the notification to the system clipboard).
 */
class NotificationActionReceiver : BroadcastReceiver() {

    companion object {
        const val ACTION_COPY_PHONE = "com.alsaeed.philippinelaborsupply.ACTION_COPY_NOTIFICATION_PHONE"
        const val EXTRA_PHONE = "phone"
    }

    override fun onReceive(context: Context?, intent: Intent?) {
        if (context == null || intent == null) return
        if (intent.action != ACTION_COPY_PHONE) return
        val phone = PhoneExtractor.cleanCandidate(intent.getStringExtra(EXTRA_PHONE))
        if (phone.isEmpty()) return
        try {
            val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
            cm.setPrimaryClip(ClipData.newPlainText("phone", phone))
            Toast.makeText(
                context,
                NativeStrings.f(
                    context,
                    R.string.notif_phone_copied,
                    R.string.notif_phone_copied_en,
                    phone
                ),
                Toast.LENGTH_LONG
            ).show()
        } catch (_: Exception) {
        }
    }
}
