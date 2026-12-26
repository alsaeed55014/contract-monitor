package com.alsaeed.philippinelaborsupply

import android.content.Context
import androidx.work.Constraints
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.Worker
import androidx.work.WorkerParameters
import java.util.concurrent.TimeUnit

// Periodic 15-minute watchdog that ensures NotificationMonitorService stays alive
// when the user is logged in, and automatically cancels itself on logout/revocation.
class MonitorWatchdogWorker(
    appContext: Context,
    workerParams: WorkerParameters
) : Worker(appContext, workerParams) {

    override fun doWork(): Result {
        if (!SessionStore.isLoggedIn(applicationContext)) {
            cancel(applicationContext)
            return Result.success()
        }
        NotificationMonitorService.startIfLoggedIn(applicationContext)
        UpdateChecker.checkForApkUpdate(applicationContext)
        return Result.success()
    }

    companion object {
        private const val WORK_NAME = "pls_notification_monitor_watchdog"

        fun schedule(context: Context) {
            if (!SessionStore.isLoggedIn(context)) return
            val constraints = Constraints.Builder()
                .setRequiredNetworkType(NetworkType.CONNECTED)
                .build()

            val request = PeriodicWorkRequestBuilder<MonitorWatchdogWorker>(
                15,
                TimeUnit.MINUTES
            )
                .setConstraints(constraints)
                .build()

            try {
                WorkManager.getInstance(context.applicationContext).enqueueUniquePeriodicWork(
                    WORK_NAME,
                    ExistingPeriodicWorkPolicy.KEEP,
                    request
                )
            } catch (_: Exception) {
            }
        }

        fun cancel(context: Context) {
            try {
                WorkManager.getInstance(context.applicationContext).cancelUniqueWork(WORK_NAME)
            } catch (_: Exception) {
            }
        }
    }
}
