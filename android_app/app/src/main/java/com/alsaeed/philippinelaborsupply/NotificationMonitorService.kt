package com.alsaeed.philippinelaborsupply

import android.annotation.SuppressLint
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat

// Persistent Foreground Service that keeps a lightweight headless monitor connected
// ONLY while the user is logged in and MainActivity is in the background / closed.
// Delivers instant native notifications + sound and enforces live Admin logout/revocation.
class NotificationMonitorService : Service() {

    private val mainHandler = Handler(Looper.getMainLooper())
    private var bgWebView: WebView? = null
    private var isBgMonitorLoaded: Boolean = false
    private var wakeLock: PowerManager.WakeLock? = null

    private val watchdogRunnable = object : Runnable {
        override fun run() {
            checkMonitorHealth()
            mainHandler.postDelayed(this, WATCHDOG_INTERVAL_MS)
        }
    }

    private val releaseWakeLockRunnable = Runnable {
        releaseWakeLockSafely()
    }

    override fun onCreate() {
        super.onCreate()
        NotificationHelper.createChannels(this)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val action = intent?.action

        if (action == ACTION_STOP || !SessionStore.isLoggedIn(this)) {
            stopMonitorAndSelf()
            return START_NOT_STICKY
        }

        val notification = NotificationHelper.buildForegroundServiceNotification(this)
        try {
            val fgsType = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
            } else {
                0
            }
            ServiceCompat.startForeground(
                this,
                NotificationHelper.SERVICE_NOTIFICATION_ID,
                notification,
                fgsType
            )
        } catch (_: Exception) {
            stopSelf()
            return START_NOT_STICKY
        }

        when (action) {
            ACTION_FOREGROUND_ACTIVE -> {
                parkBackgroundWebView()
            }
            ACTION_BACKGROUND_ACTIVE -> {
                startBackgroundWebViewIfNeeded(forceReload = false)
            }
            else -> {
                if (SessionStore.isMainActivityForeground) {
                    parkBackgroundWebView()
                } else {
                    startBackgroundWebViewIfNeeded(forceReload = false)
                }
            }
        }

        mainHandler.removeCallbacks(watchdogRunnable)
        mainHandler.postDelayed(watchdogRunnable, WATCHDOG_INTERVAL_MS)
        return START_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onTaskRemoved(rootIntent: Intent?) {
        // User swiped the app away from Recents: if still logged in, activate background monitor immediately
        if (SessionStore.isLoggedIn(this)) {
            SessionStore.isMainActivityForeground = false
            startBackgroundWebViewIfNeeded(forceReload = false)
            MonitorWatchdogWorker.schedule(this)
        } else {
            stopMonitorAndSelf()
        }
        super.onTaskRemoved(rootIntent)
    }

    override fun onDestroy() {
        mainHandler.removeCallbacksAndMessages(null)
        releaseWakeLockSafely()
        destroyBackgroundWebView()
        super.onDestroy()
    }

    private fun checkMonitorHealth() {
        if (!SessionStore.isLoggedIn(this)) {
            stopMonitorAndSelf()
            return
        }

        if (SessionStore.isMainActivityForeground) {
            parkBackgroundWebView()
            return
        }

        if (!isNetworkAvailable()) {
            return
        }

        val now = System.currentTimeMillis()
        val stale = SessionStore.lastHeartbeatAt == 0L || (now - SessionStore.lastHeartbeatAt) > STALE_HEARTBEAT_MS
        if (!isBgMonitorLoaded || stale) {
            startBackgroundWebViewIfNeeded(forceReload = true)
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun ensureBackgroundWebView(): WebView {
        bgWebView?.let { return it }

        val wv = WebView(applicationContext)
        val s = wv.settings
        s.javaScriptEnabled = true
        s.domStorageEnabled = true
        s.databaseEnabled = true
        s.cacheMode = WebSettings.LOAD_DEFAULT
        s.loadsImagesAutomatically = false
        s.blockNetworkImage = true
        val baseUa = s.userAgentString.orEmpty()
            .replace("; wv)", ")")
            .replace("Version/4.0 ", "")
        s.userAgentString = "$baseUa PLSAndroidApp/${BuildConfig.VERSION_NAME}".trim()

        CookieManager.getInstance().setAcceptCookie(true)
        CookieManager.getInstance().setAcceptThirdPartyCookies(wv, true)

        wv.addJavascriptInterface(BackgroundWebBridge(), "AndroidBridge")
        wv.webViewClient = object : WebViewClient() {
            override fun onPageFinished(view: WebView?, url: String?) {
                super.onPageFinished(view, url)
                CookieManager.getInstance().flush()
            }
        }

        bgWebView = wv
        return wv
    }

    private fun startBackgroundWebViewIfNeeded(forceReload: Boolean) {
        val token = SessionStore.getToken(this)
        if (token.isNullOrBlank()) {
            stopMonitorAndSelf()
            return
        }
        if (SessionStore.isMainActivityForeground) {
            parkBackgroundWebView()
            return
        }
        if (!isNetworkAvailable()) {
            return
        }
        if (isBgMonitorLoaded && !forceReload) {
            return
        }

        acquireBriefWakeLock()
        val wv = ensureBackgroundWebView()
        wv.onResume()
        wv.resumeTimers()

        val monitorUrl = buildString {
            append(BuildConfig.APP_URL)
            append("/?mobile_app=1&bg_monitor=1&lang=")
            append(Uri.encode(SessionStore.getUiLang(this@NotificationMonitorService)))
            append("&mt=")
            append(Uri.encode(token))
            append("&t=")
            append(System.currentTimeMillis())
        }
        isBgMonitorLoaded = true
        wv.loadUrl(monitorUrl)
    }

    private fun parkBackgroundWebView() {
        releaseWakeLockSafely()
        if (isBgMonitorLoaded) {
            isBgMonitorLoaded = false
            try {
                bgWebView?.loadUrl("about:blank")
                bgWebView?.onPause()
            } catch (_: Exception) {
            }
        }
    }

    private fun destroyBackgroundWebView() {
        isBgMonitorLoaded = false
        try {
            bgWebView?.stopLoading()
            bgWebView?.loadUrl("about:blank")
            bgWebView?.removeJavascriptInterface("AndroidBridge")
            bgWebView?.destroy()
        } catch (_: Exception) {
        }
        bgWebView = null
    }

    private fun stopMonitorAndSelf() {
        mainHandler.removeCallbacksAndMessages(null)
        releaseWakeLockSafely()
        destroyBackgroundWebView()
        try {
            ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        } catch (_: Exception) {
        }
        stopSelf()
    }

    @SuppressLint("WakelockTimeout")
    private fun acquireBriefWakeLock() {
        try {
            if (wakeLock == null) {
                val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
                wakeLock = pm.newWakeLock(
                    PowerManager.PARTIAL_WAKE_LOCK,
                    "PhilippineLaborSupply::BgMonitorWakeLock"
                ).apply {
                    setReferenceCounted(false)
                }
            }
            wakeLock?.acquire(15_000L)
            mainHandler.removeCallbacks(releaseWakeLockRunnable)
            mainHandler.postDelayed(releaseWakeLockRunnable, 15_000L)
        } catch (_: Exception) {
        }
    }

    private fun releaseWakeLockSafely() {
        mainHandler.removeCallbacks(releaseWakeLockRunnable)
        try {
            if (wakeLock?.isHeld == true) {
                wakeLock?.release()
            }
        } catch (_: Exception) {
        }
    }

    private fun isNetworkAvailable(): Boolean {
        val cm = getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
        val network = cm.activeNetwork ?: return false
        val caps = cm.getNetworkCapabilities(network) ?: return false
        return caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
    }

    private inner class BackgroundWebBridge {

        @JavascriptInterface
        fun onNotificationSnapshot(jsonPayload: String?) {
            SessionStore.lastHeartbeatAt = System.currentTimeMillis()
            mainHandler.post { releaseWakeLockSafely() }
            if (!jsonPayload.isNullOrBlank()) {
                NotificationHelper.processSnapshot(applicationContext, jsonPayload)
            }
        }

        @JavascriptInterface
        fun onMonitorHeartbeat() {
            SessionStore.lastHeartbeatAt = System.currentTimeMillis()
            mainHandler.post { releaseWakeLockSafely() }
        }

        @JavascriptInterface
        fun onUiLanguageChanged(lang: String?) {
            mainHandler.post {
                val clean = if (lang?.trim()?.lowercase() == "en") "en" else "ar"
                if (SessionStore.getUiLang(applicationContext) == clean) return@post
                SessionStore.setUiLang(applicationContext, clean)
                NotificationHelper.createChannels(applicationContext)
                NotificationMonitorService.startIfLoggedIn(applicationContext)
            }
        }

        @JavascriptInterface
        fun onMobileSessionRevoked(reason: String?) {
            val cleanReason = reason?.trim().orEmpty().ifEmpty { "password_changed" }
            mainHandler.post {
                SessionStore.clearSession(applicationContext)
                MonitorWatchdogWorker.cancel(applicationContext)
                NotificationHelper.showSessionRevokedNotification(applicationContext, cleanReason)
                NotificationHelper.sendSessionRevokedBroadcast(applicationContext, cleanReason)
                stopMonitorAndSelf()
            }
        }

        @JavascriptInterface
        fun onMobileLogout() {
            mainHandler.post {
                SessionStore.clearSession(applicationContext)
                MonitorWatchdogWorker.cancel(applicationContext)
                stopMonitorAndSelf()
            }
        }
    }

    companion object {
        private const val ACTION_START = "com.alsaeed.philippinelaborsupply.MONITOR_START"
        private const val ACTION_STOP = "com.alsaeed.philippinelaborsupply.MONITOR_STOP"
        private const val ACTION_FOREGROUND_ACTIVE = "com.alsaeed.philippinelaborsupply.MONITOR_FG"
        private const val ACTION_BACKGROUND_ACTIVE = "com.alsaeed.philippinelaborsupply.MONITOR_BG"
        private const val WATCHDOG_INTERVAL_MS = 45_000L
        private const val STALE_HEARTBEAT_MS = 95_000L

        fun startIfLoggedIn(context: Context) {
            if (!SessionStore.isLoggedIn(context)) return
            val intent = Intent(context.applicationContext, NotificationMonitorService::class.java).apply {
                action = ACTION_START
            }
            try {
                ContextCompat.startForegroundService(context.applicationContext, intent)
            } catch (_: Exception) {
                // On Android 12+ if system temporarily blocks background FGS start, WorkManager/next launch resumes cleanly
            }
        }

        fun notifyForegroundState(context: Context, inForeground: Boolean) {
            if (!SessionStore.isLoggedIn(context)) return
            val intent = Intent(context.applicationContext, NotificationMonitorService::class.java).apply {
                action = if (inForeground) ACTION_FOREGROUND_ACTIVE else ACTION_BACKGROUND_ACTIVE
            }
            try {
                ContextCompat.startForegroundService(context.applicationContext, intent)
            } catch (_: Exception) {
            }
        }

        fun stop(context: Context) {
            try {
                val intent = Intent(context.applicationContext, NotificationMonitorService::class.java).apply {
                    action = ACTION_STOP
                }
                context.applicationContext.stopService(intent)
            } catch (_: Exception) {
            }
        }
    }
}
