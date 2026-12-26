package com.alsaeed.philippinelaborsupply

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

// Automatically resumes background notifications after phone restart if user is logged in.
class BootReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent?) {
        val action = intent?.action ?: return
        if (action == Intent.ACTION_BOOT_COMPLETED || action == Intent.ACTION_MY_PACKAGE_REPLACED) {
            if (SessionStore.isLoggedIn(context)) {
                MonitorWatchdogWorker.schedule(context)
                NotificationMonitorService.startIfLoggedIn(context)
            }
        }
    }
}
