package com.alsaeed.philippinelaborsupply

import android.content.Context
import android.os.Handler
import android.os.Looper
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors

// Checks GitHub Releases (100% free) for a newer Android APK build and notifies the user.
object UpdateChecker {

    private const val RELEASE_API_URL =
        "https://api.github.com/repos/alsaeed55014/contract-monitor/releases/tags/android-latest"

    private val executor = Executors.newSingleThreadExecutor()
    private val mainHandler = Handler(Looper.getMainLooper())

    data class ApkUpdateInfo(
        val versionCode: Int,
        val versionName: String,
        val downloadUrl: String
    )

    fun checkForApkUpdate(context: Context, onUpdateAvailable: ((ApkUpdateInfo) -> Unit)? = null) {
        val appCtx = context.applicationContext
        executor.execute {
            try {
                val conn = (URL(RELEASE_API_URL).openConnection() as HttpURLConnection).apply {
                    requestMethod = "GET"
                    connectTimeout = 8000
                    readTimeout = 8000
                    setRequestProperty("Accept", "application/vnd.github+json")
                    setRequestProperty("User-Agent", "PhilippineLaborSupply-Android/${BuildConfig.VERSION_NAME}")
                }
                if (conn.responseCode != HttpURLConnection.HTTP_OK) {
                    conn.disconnect()
                    return@execute
                }
                val text = conn.inputStream.bufferedReader().use { it.readText() }
                conn.disconnect()

                val json = JSONObject(text)
                val body = json.optString("body", "")
                val codeMatch = Regex("apk_version_code:(\\d+)").find(body) ?: return@execute
                val remoteCode = codeMatch.groupValues[1].toIntOrNull() ?: return@execute
                if (remoteCode <= BuildConfig.VERSION_CODE) return@execute

                val nameMatch = Regex("apk_version_name:([0-9A-Za-z._-]+)").find(body)
                val remoteName = nameMatch?.groupValues?.get(1) ?: "v$remoteCode"

                var downloadUrl = ""
                val assets = json.optJSONArray("assets")
                if (assets != null) {
                    for (i in 0 until assets.length()) {
                        val asset = assets.optJSONObject(i) ?: continue
                        val aName = asset.optString("name", "")
                        if (aName.endsWith(".apk", ignoreCase = true)) {
                            downloadUrl = asset.optString("browser_download_url", "")
                            break
                        }
                    }
                }
                if (downloadUrl.isBlank()) {
                    downloadUrl = json.optString("html_url", "")
                }
                if (downloadUrl.isBlank()) return@execute

                val info = ApkUpdateInfo(remoteCode, remoteName, downloadUrl)

                if (SessionStore.getLastNotifiedApkCode(appCtx) < remoteCode) {
                    SessionStore.setLastNotifiedApkCode(appCtx, remoteCode)
                    NotificationHelper.showApkUpdateNotification(appCtx, remoteName, downloadUrl)
                }

                if (onUpdateAvailable != null) {
                    mainHandler.post { onUpdateAvailable(info) }
                }
            } catch (_: Exception) {
                // Silent best-effort check; never interrupts the app when offline
            }
        }
    }
}
