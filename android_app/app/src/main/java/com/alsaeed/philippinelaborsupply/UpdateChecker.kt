package com.alsaeed.philippinelaborsupply

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.widget.Toast
import androidx.core.content.FileProvider
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors

// Checks GitHub Releases (100% free) for a newer Android APK build and supports
// seamless 1-tap in-app download & install directly over the existing app.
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
                    // Play loud alert so the user notices the update immediately
                    NotificationHelper.playChimeIfAudible(appCtx)
                }

                if (onUpdateAvailable != null) {
                    mainHandler.post { onUpdateAvailable(info) }
                }
            } catch (_: Exception) {
                // Silent best-effort check; never interrupts the app when offline
            }
        }
    }

    fun downloadAndInstallApk(
        activity: Activity,
        downloadUrl: String,
        onProgress: (Int) -> Unit,
        onComplete: (Boolean) -> Unit
    ) {
        // On Android 8+, ensure this app is allowed to launch the package installer directly
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O &&
            !activity.packageManager.canRequestPackageInstalls()
        ) {
            Toast.makeText(
                activity,
                NativeStrings.s(
                    activity,
                    R.string.apk_install_permission_msg,
                    R.string.apk_install_permission_msg_en
                ),
                Toast.LENGTH_LONG
            ).show()
            try {
                val permIntent = Intent(
                    Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                    Uri.parse("package:${activity.packageName}")
                )
                activity.startActivity(permIntent)
            } catch (_: Exception) {
            }
            onComplete(false)
            return
        }

        val appCtx = activity.applicationContext
        executor.execute {
            try {
                var currentUrl = downloadUrl
                var conn: HttpURLConnection? = null
                var redirects = 0
                while (redirects < 6) {
                    val c = (URL(currentUrl).openConnection() as HttpURLConnection).apply {
                        instanceFollowRedirects = false
                        connectTimeout = 15000
                        readTimeout = 30000
                        setRequestProperty("User-Agent", "PhilippineLaborSupply-Android/${BuildConfig.VERSION_NAME}")
                    }
                    val code = c.responseCode
                    if (code in 300..399) {
                        val nextLoc = c.getHeaderField("Location")
                        c.disconnect()
                        if (nextLoc.isNullOrBlank()) throw IllegalStateException("Empty redirect")
                        currentUrl = nextLoc
                        redirects++
                    } else {
                        conn = c
                        break
                    }
                }

                val activeConn = conn ?: throw IllegalStateException("Too many redirects")
                if (activeConn.responseCode != HttpURLConnection.HTTP_OK) {
                    activeConn.disconnect()
                    throw IllegalStateException("HTTP ${activeConn.responseCode}")
                }

                val totalBytes = activeConn.contentLengthLong
                val updatesDir = File(appCtx.cacheDir, "updates")
                if (!updatesDir.exists()) updatesDir.mkdirs()
                val apkFile = File(updatesDir, "Philippine-Labor-Supply.apk")
                if (apkFile.exists()) apkFile.delete()

                var downloaded = 0L
                var lastReportedPct = -1
                activeConn.inputStream.use { input ->
                    FileOutputStream(apkFile).use { output ->
                        val buffer = ByteArray(16 * 1024)
                        while (true) {
                            val read = input.read(buffer)
                            if (read == -1) break
                            output.write(buffer, 0, read)
                            downloaded += read
                            if (totalBytes > 0) {
                                val pct = ((downloaded * 100L) / totalBytes).toInt().coerceIn(1, 99)
                                if (pct != lastReportedPct) {
                                    lastReportedPct = pct
                                    mainHandler.post { onProgress(pct) }
                                }
                            }
                        }
                        output.flush()
                    }
                }
                activeConn.disconnect()

                if (apkFile.length() < 100_000L) {
                    throw IllegalStateException("Downloaded APK is too small (${apkFile.length()} bytes)")
                }

                val apkUri = FileProvider.getUriForFile(
                    appCtx,
                    "${BuildConfig.APPLICATION_ID}.fileprovider",
                    apkFile
                )

                mainHandler.post {
                    onProgress(100)
                    onComplete(true)
                    try {
                        val installIntent = Intent(Intent.ACTION_VIEW).apply {
                            setDataAndType(apkUri, "application/vnd.android.package-archive")
                            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
                        }
                        activity.startActivity(installIntent)
                    } catch (_: Exception) {
                        // Fallback to browser link if installer intent blocked
                        try {
                            activity.startActivity(
                                Intent(Intent.ACTION_VIEW, Uri.parse(downloadUrl)).apply {
                                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                                }
                            )
                        } catch (_: Exception) {
                        }
                    }
                }
            } catch (_: Exception) {
                mainHandler.post {
                    onComplete(false)
                    Toast.makeText(
                        activity,
                        NativeStrings.s(
                            activity,
                            R.string.apk_download_failed,
                            R.string.apk_download_failed_en
                        ),
                        Toast.LENGTH_LONG
                    ).show()
                    try {
                        activity.startActivity(
                            Intent(Intent.ACTION_VIEW, Uri.parse(downloadUrl)).apply {
                                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                            }
                        )
                    } catch (_: Exception) {
                    }
                }
            }
        }
    }
}
