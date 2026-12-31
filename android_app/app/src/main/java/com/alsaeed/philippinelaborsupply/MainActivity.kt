package com.alsaeed.philippinelaborsupply

import android.Manifest
import android.annotation.SuppressLint
import android.app.DownloadManager
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.ActivityNotFoundException
import android.content.BroadcastReceiver
import android.content.ClipData
import android.content.ClipboardManager
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.Color
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.os.Message
import android.os.PowerManager
import android.provider.MediaStore
import android.provider.Settings
import android.util.Base64
import android.view.View
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.MimeTypeMap
import android.webkit.URLUtil
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.appcompat.widget.AppCompatButton
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.core.view.WindowCompat
import androidx.swiperefreshlayout.widget.SwipeRefreshLayout
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLDecoder
import java.security.MessageDigest
import java.util.Locale
import java.util.concurrent.Executors
import org.json.JSONArray
import org.json.JSONObject

class MainActivity : AppCompatActivity() {

    private lateinit var swipeRefresh: SwipeRefreshLayout
    private lateinit var webView: WebView
    private lateinit var topProgressBar: ProgressBar
    private lateinit var splashOverlay: LinearLayout
    private lateinit var splashStatusText: TextView
    private lateinit var offlineOverlay: FrameLayout
    private lateinit var offlineTitleAr: TextView
    private lateinit var offlineTitleEn: TextView
    private lateinit var offlineMessage: TextView
    private lateinit var btnRetry: AppCompatButton
    private lateinit var btnNetworkSettings: AppCompatButton
    private lateinit var updateBanner: LinearLayout
    private lateinit var updateBannerTitle: TextView
    private lateinit var updateBannerSubtitle: TextView
    private lateinit var btnUpdateAction: AppCompatButton
    private lateinit var btnUpdateDismiss: TextView
    private lateinit var scrollControls: LinearLayout
    private lateinit var btnScrollTop: TextView
    private lateinit var btnScrollBottom: TextView
    private lateinit var waCampaignBar: LinearLayout
    private lateinit var waCampaignProgress: TextView
    private lateinit var waCampaignActiveApp: TextView
    private lateinit var btnWaSwitchApp: TextView
    private lateinit var btnWaStopCampaign: TextView
    private lateinit var waCampaignRecipient: TextView
    private lateinit var waCampaignPreview: TextView
    private lateinit var btnWaSendNext: AppCompatButton
    private lateinit var btnWaSkipNext: AppCompatButton

    private data class WaAttachment(val name: String, val mime: String, val url: String)
    private data class WaQueueItem(
        val name: String,
        val phone: String,
        val message: String,
        val attachments: List<WaAttachment> = emptyList()
    )
    private val waQueue = mutableListOf<WaQueueItem>()
    private var waQueueIndex: Int = 0
    private var waQueueActivePkg: String = WhatsAppHelper.PKG_WHATSAPP
    private var waAwaitingReturnFromApp: Boolean = false
    private var waAttachmentPreparing: Boolean = false
    private var waAttachmentPrepareToken: Int = 0

    private var pendingApkDownloadUrl: String? = null
    private var isDownloadingApkUpdate: Boolean = false

    private val mainHandler = Handler(Looper.getMainLooper())
    private val ioExecutor = Executors.newSingleThreadExecutor()

    private var filePathCallback: ValueCallback<Array<Uri>>? = null
    private var lastBackPressedAt: Long = 0L
    private var lastSessionRestoreAt: Long = 0L
    private var hasMainFrameError: Boolean = false
    private var isSplashDismissed: Boolean = false
    private var revokedReceiverRegistered: Boolean = false

    @Volatile
    private var isWebPageAtTop: Boolean = true

    @Volatile
    private var lastCapturedDownloadName: String? = null

    private var pendingDownloadAction: (() -> Unit)? = null
    private var networkCallback: ConnectivityManager.NetworkCallback? = null

    private val splashTimeoutRunnable = Runnable {
        dismissSplash()
    }

    private val appEventReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            when (intent?.action) {
                NotificationHelper.ACTION_SESSION_REVOKED -> {
                    val reason = intent.getStringExtra(NotificationHelper.EXTRA_REVOKE_REASON) ?: "password_changed"
                    handleLocalSessionRevoked(reason, reloadWebView = true)
                }
                NotificationHelper.ACTION_WEB_UPDATE_AVAILABLE -> {
                    val summary = intent.getStringExtra(NotificationHelper.EXTRA_UPDATE_SUMMARY).orEmpty()
                    showWebUpdateBanner(summary)
                }
            }
        }
    }

    private val fileChooserLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        val callback = filePathCallback
        filePathCallback = null
        if (callback == null) return@registerForActivityResult

        if (result.resultCode != RESULT_OK || result.data == null) {
            callback.onReceiveValue(null)
            return@registerForActivityResult
        }

        val data = result.data!!
        val uris = mutableListOf<Uri>()
        val clipData = data.clipData
        if (clipData != null && clipData.itemCount > 0) {
            for (i in 0 until clipData.itemCount) {
                clipData.getItemAt(i)?.uri?.let { uris.add(it) }
            }
        } else {
            data.data?.let { uris.add(it) }
        }

        callback.onReceiveValue(if (uris.isNotEmpty()) uris.toTypedArray() else null)
    }

    private val storagePermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        val action = pendingDownloadAction
        pendingDownloadAction = null
        if (granted) {
            action?.invoke()
        } else {
            Toast.makeText(
                this,
                NativeStrings.s(
                    this,
                    R.string.permission_storage_denied,
                    R.string.permission_storage_denied_en
                ),
                Toast.LENGTH_LONG
            ).show()
        }
    }

    private val notificationPermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { /* Live alert notifications & sound work immediately once granted */ }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        configureSystemBars()
        bindViews()
        NotificationHelper.createChannels(this)
        requestNotificationPermissionIfNeeded()
        configureSwipeRefresh()
        configureWebView()
        configureBackNavigation()
        registerNetworkObserver()
        registerRevokedReceiver()

        // If user is already logged in on this device, keep background monitor ready
        if (SessionStore.isLoggedIn(this)) {
            NotificationMonitorService.startIfLoggedIn(this)
            MonitorWatchdogWorker.schedule(this)
        }

        // Check for newer Android APK release in background
        UpdateChecker.checkForApkUpdate(this) { info ->
            showApkUpdateBanner(info)
        }

        // If opened from an APK-update notification tap, kick off 1-tap in-app download & install
        val notifApkUrl = intent?.getStringExtra(NotificationHelper.EXTRA_APK_UPDATE_URL)
        val notifApkVer = intent?.getStringExtra(NotificationHelper.EXTRA_APK_UPDATE_VERSION)
        if (!notifApkUrl.isNullOrBlank()) {
            loadAppUrl()
            showApkUpdateBanner(
                UpdateChecker.ApkUpdateInfo(
                    versionCode = BuildConfig.VERSION_CODE + 1,
                    versionName = notifApkVer ?: "",
                    downloadUrl = notifApkUrl
                )
            )
            startInAppApkUpdate(notifApkUrl)
        } else if (intent?.getBooleanExtra(NotificationHelper.EXTRA_REFRESH_FOR_UPDATE, false) == true) {
            SessionStore.setPendingWebUpdateSummary(this, null)
            hideUpdateBanner()
            Toast.makeText(
                this,
                NativeStrings.s(this, R.string.web_update_applying, R.string.web_update_applying_en),
                Toast.LENGTH_SHORT
            ).show()
            loadAppUrl()
        } else if (savedInstanceState != null) {
            webView.restoreState(savedInstanceState)
            dismissSplash()
            val cur = webView.url.orEmpty()
            if (!cur.contains("mobile_app=1")) {
                webView.loadUrl(buildLaunchUrl())
            }
            SessionStore.getPendingWebUpdateSummary(this)?.let { showWebUpdateBanner(it) }
        } else {
            loadAppUrl()
            SessionStore.getPendingWebUpdateSummary(this)?.let { showWebUpdateBanner(it) }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        val notifApkUrl = intent.getStringExtra(NotificationHelper.EXTRA_APK_UPDATE_URL)
        val notifApkVer = intent.getStringExtra(NotificationHelper.EXTRA_APK_UPDATE_VERSION)
        if (!notifApkUrl.isNullOrBlank()) {
            showApkUpdateBanner(
                UpdateChecker.ApkUpdateInfo(
                    versionCode = BuildConfig.VERSION_CODE + 1,
                    versionName = notifApkVer ?: "",
                    downloadUrl = notifApkUrl
                )
            )
            startInAppApkUpdate(notifApkUrl)
            return
        }
        if (intent.getBooleanExtra(NotificationHelper.EXTRA_REFRESH_FOR_UPDATE, false)) {
            SessionStore.setPendingWebUpdateSummary(this, null)
            hideUpdateBanner()
            Toast.makeText(
                this,
                NativeStrings.s(this, R.string.web_update_applying, R.string.web_update_applying_en),
                Toast.LENGTH_SHORT
            ).show()
            webView.loadUrl(buildLaunchUrl())
            return
        }
        // If session was revoked while app was backgrounded, force reload to clean login screen
        if (!SessionStore.isLoggedIn(this) && webView.url?.contains("mt=") == true) {
            webView.loadUrl(buildLaunchUrl())
        }
    }

    private fun buildLaunchUrl(): String {
        val waApps = WhatsAppHelper.getInstalledCodesParam(this)
        val waPkg = WhatsAppHelper.resolveEffectivePackage(this).orEmpty()
        val token = SessionStore.getToken(this)
        return buildString {
            append(BuildConfig.APP_URL)
            append("/?mobile_app=1&wa_apps=")
            append(Uri.encode(waApps))
            if (waPkg.isNotBlank()) {
                append("&wa_pkg=")
                append(Uri.encode(waPkg))
            }
            append("&lang=")
            append(SessionStore.getUiLang(this@MainActivity))
            if (!token.isNullOrBlank()) {
                append("&mt=")
                append(Uri.encode(token))
            }
        }
    }

    private fun registerRevokedReceiver() {
        if (revokedReceiverRegistered) return
        val filter = IntentFilter().apply {
            addAction(NotificationHelper.ACTION_SESSION_REVOKED)
            addAction(NotificationHelper.ACTION_WEB_UPDATE_AVAILABLE)
        }
        ContextCompat.registerReceiver(
            this,
            appEventReceiver,
            filter,
            ContextCompat.RECEIVER_NOT_EXPORTED
        )
        revokedReceiverRegistered = true
    }

    private fun configureSystemBars() {
        window.statusBarColor = ContextCompat.getColor(this, R.color.status_bar_dark)
        window.navigationBarColor = ContextCompat.getColor(this, R.color.pure_black)
        val controller = WindowCompat.getInsetsController(window, window.decorView)
        controller.isAppearanceLightStatusBars = false
        controller.isAppearanceLightNavigationBars = false
    }

    private fun bindViews() {
        swipeRefresh = findViewById(R.id.swipeRefresh)
        webView = findViewById(R.id.webView)
        topProgressBar = findViewById(R.id.topProgressBar)
        splashOverlay = findViewById(R.id.splashOverlay)
        splashStatusText = findViewById(R.id.splashStatusText)
        offlineOverlay = findViewById(R.id.offlineOverlay)
        offlineTitleAr = findViewById(R.id.offlineTitleAr)
        offlineTitleEn = findViewById(R.id.offlineTitleEn)
        offlineMessage = findViewById(R.id.offlineMessage)
        btnRetry = findViewById(R.id.btnRetry)
        btnNetworkSettings = findViewById(R.id.btnNetworkSettings)
        updateBanner = findViewById(R.id.updateBanner)
        updateBannerTitle = findViewById(R.id.updateBannerTitle)
        updateBannerSubtitle = findViewById(R.id.updateBannerSubtitle)
        btnUpdateAction = findViewById(R.id.btnUpdateAction)
        btnUpdateDismiss = findViewById(R.id.btnUpdateDismiss)
        scrollControls = findViewById(R.id.scrollControls)
        btnScrollTop = findViewById(R.id.btnScrollTop)
        btnScrollBottom = findViewById(R.id.btnScrollBottom)
        waCampaignBar = findViewById(R.id.waCampaignBar)
        waCampaignProgress = findViewById(R.id.waCampaignProgress)
        waCampaignActiveApp = findViewById(R.id.waCampaignActiveApp)
        btnWaSwitchApp = findViewById(R.id.btnWaSwitchApp)
        btnWaStopCampaign = findViewById(R.id.btnWaStopCampaign)
        waCampaignRecipient = findViewById(R.id.waCampaignRecipient)
        waCampaignPreview = findViewById(R.id.waCampaignPreview)
        btnWaSendNext = findViewById(R.id.btnWaSendNext)
        btnWaSkipNext = findViewById(R.id.btnWaSkipNext)

        btnScrollTop.setOnClickListener {
            scrollWebPage(toBottom = false)
        }

        btnScrollBottom.setOnClickListener {
            scrollWebPage(toBottom = true)
        }

        btnWaSendNext.setOnClickListener {
            launchCurrentWaQueueItem()
        }

        btnWaSkipNext.setOnClickListener {
            advanceWaQueue(skipped = true)
        }

        btnWaStopCampaign.setOnClickListener {
            stopWaCampaign()
        }

        btnWaSwitchApp.setOnClickListener {
            WhatsAppHelper.showWhatsAppChooser(this) { chosenPkg ->
                waQueueActivePkg = chosenPkg
                updateWaCampaignUi()
            }
        }

        btnUpdateDismiss.setOnClickListener {
            SessionStore.setPendingWebUpdateSummary(this, null)
            pendingApkDownloadUrl = null
            hideUpdateBanner()
        }

        btnUpdateAction.setOnClickListener {
            val apkUrl = pendingApkDownloadUrl
            if (!apkUrl.isNullOrBlank()) {
                startInAppApkUpdate(apkUrl)
            } else {
                SessionStore.setPendingWebUpdateSummary(this, null)
                hideUpdateBanner()
                Toast.makeText(
                this,
                NativeStrings.s(this, R.string.web_update_applying, R.string.web_update_applying_en),
                Toast.LENGTH_SHORT
            ).show()
                webView.loadUrl(buildLaunchUrl())
            }
        }

        btnRetry.setOnClickListener {
            retryConnection()
        }

        btnNetworkSettings.setOnClickListener {
            try {
                startActivity(Intent(Settings.ACTION_WIRELESS_SETTINGS))
            } catch (_: Exception) {
                try {
                    startActivity(Intent(Settings.ACTION_SETTINGS))
                } catch (_: Exception) {
                }
            }
        }
    }

    private fun configureSwipeRefresh() {
        swipeRefresh.setColorSchemeColors(
            ContextCompat.getColor(this, R.color.luxury_gold),
            ContextCompat.getColor(this, R.color.luxury_gold_light),
            ContextCompat.getColor(this, R.color.deep_gold)
        )
        swipeRefresh.setProgressBackgroundColorSchemeColor(
            ContextCompat.getColor(this, R.color.surface_card)
        )
        // Require an intentional downward pull at the very top so normal scrolling is 100% smooth
        swipeRefresh.setDistanceToTriggerSync(320)

        // Only allow pull-to-refresh when both WebView and Streamlit inner scroll container are at the very top
        swipeRefresh.setOnChildScrollUpCallback { _, _ ->
            !isWebPageAtTop || webView.scrollY > 0
        }

        swipeRefresh.setOnRefreshListener {
            if (!isNetworkAvailable()) {
                swipeRefresh.isRefreshing = false
                showOfflineScreen(isNoInternet = true)
            } else {
                hasMainFrameError = false
                webView.loadUrl(buildLaunchUrl())
            }
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun configureWebView() {
        webView.setBackgroundColor(Color.parseColor("#000000"))

        val settings = webView.settings
        settings.javaScriptEnabled = true
        settings.domStorageEnabled = true
        settings.databaseEnabled = true
        settings.allowFileAccess = true
        settings.allowContentAccess = true
        settings.javaScriptCanOpenWindowsAutomatically = true
        settings.setSupportMultipleWindows(true)
        settings.loadWithOverviewMode = true
        settings.useWideViewPort = true
        settings.builtInZoomControls = false
        settings.displayZoomControls = false
        settings.setSupportZoom(false)
        settings.cacheMode = WebSettings.LOAD_DEFAULT
        settings.mediaPlaybackRequiresUserGesture = false
        settings.mixedContentMode = WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE

        // Keep standard Chrome Mobile UA + durable PLSAndroidApp marker & short WhatsApp codes.
        // CRITICAL: NEVER include the word "whatsapp" (e.g. "com.whatsapp") in User-Agent —
        // Streamlit Cloud's bot/prerender proxy matches "whatsapp" as the WhatsApp link-preview
        // crawler and serves a dead static script-stripped HTML snapshot where no buttons work!
        val defaultUa = settings.userAgentString.orEmpty()
            .replace("; wv)", ")")
            .replace("Version/4.0 ", "")
        val waCodes = WhatsAppHelper.getInstalledCodesParam(this)
        val waSelCode = when (WhatsAppHelper.resolveEffectivePackage(this)) {
            WhatsAppHelper.PKG_WHATSAPP -> "wa"
            WhatsAppHelper.PKG_WHATSAPP_BUSINESS -> "w4b"
            else -> ""
        }
        val waSelPart = if (waSelCode.isNotEmpty()) " WA_SEL($waSelCode)" else ""
        settings.userAgentString = "$defaultUa PLSAndroidApp/${BuildConfig.VERSION_NAME} WA_APPS($waCodes)$waSelPart".trim()

        val cookieManager = CookieManager.getInstance()
        cookieManager.setAcceptCookie(true)
        cookieManager.setAcceptThirdPartyCookies(webView, true)

        webView.addJavascriptInterface(AndroidWebBridge(), "AndroidBridge")

        webView.webViewClient = object : WebViewClient() {

            override fun shouldOverrideUrlLoading(
                view: WebView?,
                request: WebResourceRequest?
            ): Boolean {
                val url = request?.url?.toString() ?: return false
                return handleUrlNavigation(url)
            }

            override fun onPageStarted(view: WebView?, url: String?, favicon: Bitmap?) {
                super.onPageStarted(view, url, favicon)
                hasMainFrameError = false
                if (url != null && url != "about:blank") {
                    topProgressBar.visibility = View.VISIBLE
                    topProgressBar.progress = 15
                }
            }

            override fun onPageFinished(view: WebView?, url: String?) {
                super.onPageFinished(view, url)
                swipeRefresh.isRefreshing = false
                topProgressBar.visibility = View.GONE
                CookieManager.getInstance().flush()

                if (!hasMainFrameError && url != null && url != "about:blank") {
                    hideOfflineScreen()
                    injectNativeAppEnhancements()
                    mainHandler.removeCallbacks(splashTimeoutRunnable)
                    mainHandler.postDelayed(splashTimeoutRunnable, 8000L)
                }
            }

            override fun onReceivedError(
                view: WebView?,
                request: WebResourceRequest?,
                error: WebResourceError?
            ) {
                super.onReceivedError(view, request, error)
                if (request?.isForMainFrame == true) {
                    val code = error?.errorCode ?: 0
                    if (code == WebViewClient.ERROR_UNKNOWN && request.url?.scheme != "https" && request.url?.scheme != "http") {
                        return
                    }
                    hasMainFrameError = true
                    swipeRefresh.isRefreshing = false
                    topProgressBar.visibility = View.GONE
                    dismissSplash()
                    showOfflineScreen(isNoInternet = !isNetworkAvailable())
                }
            }
        }

        webView.webChromeClient = object : WebChromeClient() {

            override fun onProgressChanged(view: WebView?, newProgress: Int) {
                super.onProgressChanged(view, newProgress)
                if (newProgress in 1..99) {
                    topProgressBar.visibility = View.VISIBLE
                    topProgressBar.progress = newProgress
                } else {
                    topProgressBar.visibility = View.GONE
                }
            }

            override fun onShowFileChooser(
                webView: WebView?,
                callback: ValueCallback<Array<Uri>>?,
                fileChooserParams: FileChooserParams?
            ): Boolean {
                filePathCallback?.onReceiveValue(null)
                filePathCallback = callback

                val acceptTypes = fileChooserParams?.acceptTypes ?: emptyArray()
                val allowMultiple = fileChooserParams?.mode == FileChooserParams.MODE_OPEN_MULTIPLE

                val resolvedMimeTypes = resolveMimeTypes(acceptTypes)
                val contentIntent = Intent(Intent.ACTION_GET_CONTENT).apply {
                    addCategory(Intent.CATEGORY_OPENABLE)
                    type = "*/*"
                    if (resolvedMimeTypes.isNotEmpty()) {
                        putExtra(Intent.EXTRA_MIME_TYPES, resolvedMimeTypes.toTypedArray())
                    }
                    putExtra(Intent.EXTRA_ALLOW_MULTIPLE, allowMultiple)
                }

                val chooser = Intent.createChooser(
                    contentIntent,
                    NativeStrings.s(this@MainActivity, R.string.file_chooser_title, R.string.file_chooser_title_en)
                )

                return try {
                    fileChooserLauncher.launch(chooser)
                    true
                } catch (_: Exception) {
                    filePathCallback?.onReceiveValue(null)
                    filePathCallback = null
                    false
                }
            }

            override fun onCreateWindow(
                view: WebView?,
                isDialog: Boolean,
                isUserGesture: Boolean,
                resultMsg: Message?
            ): Boolean {
                val transport = resultMsg?.obj as? WebView.WebViewTransport ?: return false
                val tempWebView = WebView(this@MainActivity)
                tempWebView.webViewClient = object : WebViewClient() {
                    override fun shouldOverrideUrlLoading(
                        v: WebView?,
                        req: WebResourceRequest?
                    ): Boolean {
                        val targetUrl = req?.url?.toString()
                        if (!targetUrl.isNullOrBlank()) {
                            if (!handleUrlNavigation(targetUrl)) {
                                webView.loadUrl(targetUrl)
                            }
                        }
                        tempWebView.destroy()
                        return true
                    }
                }
                transport.webView = tempWebView
                resultMsg.sendToTarget()
                return true
            }
        }

        webView.setDownloadListener { url, userAgent, contentDisposition, mimeType, _ ->
            handleFileDownload(url, userAgent, contentDisposition, mimeType)
        }
    }

    private fun configureBackNavigation() {
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (offlineOverlay.visibility == View.VISIBLE) {
                    handleDoubleBackToExit()
                    return
                }
                if (webView.canGoBack()) {
                    webView.goBack()
                } else {
                    handleDoubleBackToExit()
                }
            }
        })
    }

    private fun handleDoubleBackToExit() {
        val now = System.currentTimeMillis()
        if (now - lastBackPressedAt < 2000L) {
            finish()
        } else {
            lastBackPressedAt = now
            Toast.makeText(
                this,
                NativeStrings.s(this, R.string.press_back_again, R.string.press_back_again_en),
                Toast.LENGTH_SHORT
            ).show()
        }
    }

    private fun loadAppUrl() {
        if (!isNetworkAvailable()) {
            dismissSplash()
            showOfflineScreen(isNoInternet = true)
            return
        }
        hasMainFrameError = false
        hideOfflineScreen()
        splashStatusText.setText(R.string.loading_system)
        mainHandler.removeCallbacks(splashTimeoutRunnable)
        mainHandler.postDelayed(splashTimeoutRunnable, 15000L)
        webView.loadUrl(buildLaunchUrl())
    }

    private fun retryConnection() {
        if (!isNetworkAvailable()) {
            Toast.makeText(
                this,
                NativeStrings.s(this, R.string.offline_title_ar, R.string.offline_title_en),
                Toast.LENGTH_SHORT
            ).show()
            return
        }
        hasMainFrameError = false
        hideOfflineScreen()
        topProgressBar.visibility = View.VISIBLE
        topProgressBar.progress = 20
        webView.loadUrl(buildLaunchUrl())
    }

    private fun showOfflineScreen(isNoInternet: Boolean) {
        if (isNoInternet) {
            offlineTitleAr.setText(R.string.offline_title_ar)
            offlineTitleEn.setText(R.string.offline_title_en)
            offlineMessage.setText(R.string.offline_description)
        } else {
            offlineTitleAr.setText(R.string.error_title_ar)
            offlineTitleEn.setText(R.string.error_title_en)
            offlineMessage.setText(R.string.error_description)
        }
        offlineOverlay.visibility = View.VISIBLE
        scrollControls.visibility = View.GONE
    }

    private fun hideOfflineScreen() {
        offlineOverlay.visibility = View.GONE
        if (isSplashDismissed) {
            scrollControls.visibility = View.VISIBLE
        }
    }

    private fun showWebUpdateBanner(summary: String) {
        pendingApkDownloadUrl = null
        updateBannerTitle.text = NativeStrings.s(
            this,
            R.string.web_update_banner_title,
            R.string.web_update_banner_title_en
        )
        updateBannerSubtitle.text = if (summary.isNotBlank()) {
            summary
        } else {
            NativeStrings.s(
                this,
                R.string.web_update_banner_default_sub,
                R.string.web_update_banner_default_sub_en
            )
        }
        btnUpdateAction.text = NativeStrings.s(
            this,
            R.string.web_update_banner_btn,
            R.string.web_update_banner_btn_en
        )
        updateBanner.visibility = View.VISIBLE
    }

    private fun showApkUpdateBanner(info: UpdateChecker.ApkUpdateInfo) {
        pendingApkDownloadUrl = info.downloadUrl
        updateBannerTitle.text = NativeStrings.f(
            this,
            R.string.apk_update_banner_title,
            R.string.apk_update_banner_title_en,
            info.versionName
        )
        updateBannerSubtitle.text = NativeStrings.s(
            this,
            R.string.apk_update_banner_sub,
            R.string.apk_update_banner_sub_en
        )
        btnUpdateAction.text = NativeStrings.s(
            this,
            R.string.apk_update_banner_btn,
            R.string.apk_update_banner_btn_en
        )
        updateBanner.visibility = View.VISIBLE
    }

    private fun hideUpdateBanner() {
        updateBanner.visibility = View.GONE
    }

    private fun startInAppApkUpdate(downloadUrl: String) {
        if (isDownloadingApkUpdate) return
        isDownloadingApkUpdate = true
        btnUpdateAction.isEnabled = false
        topProgressBar.visibility = View.VISIBLE
        topProgressBar.progress = 5
        btnUpdateAction.text = NativeStrings.f(
            this,
            R.string.apk_downloading_progress,
            R.string.apk_downloading_progress_en,
            0
        )

        UpdateChecker.downloadAndInstallApk(
            activity = this,
            downloadUrl = downloadUrl,
            onProgress = { pct ->
                topProgressBar.visibility = View.VISIBLE
                topProgressBar.progress = pct
                btnUpdateAction.text = NativeStrings.f(
                    this,
                    R.string.apk_downloading_progress,
                    R.string.apk_downloading_progress_en,
                    pct
                )
            },
            onComplete = { ok ->
                isDownloadingApkUpdate = false
                btnUpdateAction.isEnabled = true
                topProgressBar.visibility = View.GONE
                if (ok) {
                    hideUpdateBanner()
                } else {
                    btnUpdateAction.text = NativeStrings.s(
                        this,
                        R.string.apk_update_banner_btn,
                        R.string.apk_update_banner_btn_en
                    )
                }
            }
        )
    }

    private fun dismissSplash() {
        if (isSplashDismissed) return
        isSplashDismissed = true
        mainHandler.removeCallbacks(splashTimeoutRunnable)
        splashOverlay.animate()
            .alpha(0f)
            .setDuration(280L)
            .withEndAction {
                splashOverlay.visibility = View.GONE
                splashOverlay.alpha = 1f
                if (offlineOverlay.visibility != View.VISIBLE) {
                    scrollControls.visibility = View.VISIBLE
                }
            }
            .start()
    }

    private fun scrollWebPage(toBottom: Boolean) {
        val directionFlag = if (toBottom) "true" else "false"
        val js = """
            (function() {
                try {
                    var toBottom = $directionFlag;
                    var docs = [document];
                    var frames = document.querySelectorAll('iframe');
                    for (var i = 0; i < frames.length; i++) {
                        try {
                            if (frames[i].contentDocument) docs.push(frames[i].contentDocument);
                        } catch (e) {}
                    }
                    var selectors = [
                        '[data-testid="stMain"]',
                        'section.stMain',
                        '[data-testid="stAppViewContainer"]',
                        'section.main',
                        '.main'
                    ];
                    var bestEl = null;
                    var bestScrollable = 0;
                    for (var dIdx = 0; dIdx < docs.length; dIdx++) {
                        var d = docs[dIdx];
                        // If sidebar is currently open, scroll the sidebar itself
                        var sb = d.querySelector('section[data-testid="stSidebar"][aria-expanded="true"] [data-testid="stSidebarContent"]');
                        if (sb && sb.scrollHeight > sb.clientHeight + 20) {
                            bestEl = sb;
                            bestScrollable = sb.scrollHeight - sb.clientHeight;
                            break;
                        }
                        for (var sIdx = 0; sIdx < selectors.length; sIdx++) {
                            var el = d.querySelector(selectors[sIdx]);
                            if (el) {
                                var diff = el.scrollHeight - el.clientHeight;
                                if (diff > bestScrollable) {
                                    bestScrollable = diff;
                                    bestEl = el;
                                }
                            }
                        }
                    }
                    if (bestEl && bestScrollable > 10) {
                        var targetY = toBottom ? bestEl.scrollHeight : 0;
                        bestEl.scrollTo({ top: targetY, behavior: 'smooth' });
                    } else {
                        for (var dIdx2 = 0; dIdx2 < docs.length; dIdx2++) {
                            var win = docs[dIdx2].defaultView || window;
                            var h = (docs[dIdx2].documentElement && docs[dIdx2].documentElement.scrollHeight) || 99999;
                            win.scrollTo({ top: toBottom ? h : 0, behavior: 'smooth' });
                        }
                    }
                } catch (e) {}
            })();
        """.trimIndent()
        webView.evaluateJavascript(js, null)
    }

    private fun handleLocalSessionRevoked(reason: String, reloadWebView: Boolean) {
        SessionStore.clearSession(this)
        MonitorWatchdogWorker.cancel(this)
        NotificationMonitorService.stop(this)

        val msg = if (reason == "deleted") {
            NativeStrings.s(this, R.string.revoked_deleted, R.string.revoked_deleted_en)
        } else {
            NativeStrings.s(
                this,
                R.string.revoked_password_changed,
                R.string.revoked_password_changed_en
            )
        }
        Toast.makeText(this, msg, Toast.LENGTH_LONG).show()

        if (reloadWebView) {
            webView.loadUrl("${BuildConfig.APP_URL}/?mobile_app=1&lang=${SessionStore.getUiLang(this)}")
        }
    }

    @SuppressLint("BatteryLife")
    private fun promptBatteryOptimizationExemptionOnce() {
        if (SessionStore.wasBatteryPromptShown(this)) return
        val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
        if (pm.isIgnoringBatteryOptimizations(packageName)) {
            SessionStore.setBatteryPromptShown(this)
            return
        }
        SessionStore.setBatteryPromptShown(this)

        try {
            AlertDialog.Builder(this)
                .setTitle(
                    NativeStrings.s(
                        this,
                        R.string.battery_dialog_title,
                        R.string.battery_dialog_title_en
                    )
                )
                .setMessage(
                    NativeStrings.s(
                        this,
                        R.string.battery_dialog_msg,
                        R.string.battery_dialog_msg_en
                    )
                )
                .setPositiveButton(
                    NativeStrings.s(
                        this,
                        R.string.battery_dialog_allow,
                        R.string.battery_dialog_allow_en
                    )
                ) { _, _ ->
                    try {
                        val intent = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS).apply {
                            data = Uri.parse("package:$packageName")
                        }
                        startActivity(intent)
                    } catch (_: Exception) {
                        try {
                            startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
                        } catch (_: Exception) {
                        }
                    }
                }
                .setNegativeButton(
                    NativeStrings.s(
                        this,
                        R.string.battery_dialog_later,
                        R.string.battery_dialog_later_en
                    ),
                    null
                )
                .show()
        } catch (_: Exception) {
        }
    }

    // Inject CSS + real-time scroll/download/ready bridge into BOTH outer shell
    // and Streamlit Cloud's same-origin inner iframe while keeping the Sidebar Toggle 100% visible.
    private fun injectNativeAppEnhancements() {
        val js = """
            (function() {
                try {
                    var cssText = [
                        'html, body { background-color: #000000 !important; overscroll-behavior-y: auto; -webkit-overflow-scrolling: touch; }',
                        'footer, #MainMenu, [data-testid="stToolbarActions"], [data-testid="stMainMenu"],',
                        '[data-testid="stAppDeployButton"], [data-testid="stDecoration"],',
                        '[data-testid="stStatusWidget"], [data-testid="manage-app-button"], .stDeployButton,',
                        '[class*="viewerBadge"], [class*="_profileContainer"], [class*="StatusWidget"],',
                        'a[href*="streamlit.io/cloud"] { display: none !important; visibility: hidden !important; }',
                        'header[data-testid="stHeader"] { background: transparent !important; height: auto !important; min-height: 0 !important; overflow: visible !important; pointer-events: none !important; }',
                        '[data-testid="stToolbar"] { display: flex !important; visibility: visible !important; background: transparent !important; pointer-events: none !important; }',
                        '[data-testid="stExpandSidebarButton"], [data-testid="stSidebarCollapsedControl"], [data-testid="stSidebarCollapseButton"], button[aria-label*="sidebar" i] { display: flex !important; visibility: visible !important; opacity: 1 !important; pointer-events: auto !important; }',
                        '[data-testid="stMain"], section.stMain, [data-testid="stAppViewContainer"], section.main, [data-testid="stSidebarContent"] { -webkit-overflow-scrolling: touch !important; touch-action: pan-y pan-x !important; }'
                    ].join('\n');

                    function getDocs() {
                        var docs = [document];
                        try {
                            var frames = document.querySelectorAll('iframe');
                            for (var i = 0; i < frames.length; i++) {
                                try {
                                    var d = frames[i].contentDocument;
                                    if (d && d.documentElement) docs.push(d);
                                } catch (e) {}
                            }
                        } catch (e) {}
                        return docs;
                    }

                    function computeAtTop() {
                        var docs = getDocs();
                        for (var i = 0; i < docs.length; i++) {
                            var d = docs[i];
                            // Disable pull-to-refresh whenever sidebar is open so sidebar scrolls freely
                            if (d.querySelector('section[data-testid="stSidebar"][aria-expanded="true"]')) {
                                return false;
                            }
                            var w = d.defaultView || window;
                            var winTop = (w && w.scrollY) || (d.documentElement && d.documentElement.scrollTop) || 0;
                            if (winTop > 2) return false;
                            var sels = ['[data-testid="stMain"]', 'section.stMain', '[data-testid="stAppViewContainer"]', 'section.main', '[data-testid="stSidebarContent"]'];
                            for (var j = 0; j < sels.length; j++) {
                                var el = d.querySelector(sels[j]);
                                if (el && el.scrollTop > 2) return false;
                            }
                        }
                        return true;
                    }

                    function reportScrollNow() {
                        try {
                            var atTop = computeAtTop();
                            if (window.AndroidBridge && window.AndroidBridge.updateScrollTop) {
                                window.AndroidBridge.updateScrollTop(atTop);
                            }
                        } catch (e) {}
                    }

                    function applyCssToAllDocs() {
                        var docs = getDocs();
                        for (var i = 0; i < docs.length; i++) {
                            var d = docs[i];
                            if (d.head && !d.getElementById('pls-native-style')) {
                                var style = d.createElement('style');
                                style.id = 'pls-native-style';
                                style.innerHTML = cssText;
                                d.head.appendChild(style);
                            }
                            if (d && !d.__plsScrollDocHooked) {
                                d.__plsScrollDocHooked = true;
                                d.addEventListener('scroll', reportScrollNow, true);
                                d.addEventListener('touchstart', reportScrollNow, { passive: true, capture: true });
                                d.addEventListener('touchmove', reportScrollNow, { passive: true, capture: true });
                            }
                            if (d && !d.__plsDownloadHooked) {
                                d.__plsDownloadHooked = true;
                                d.addEventListener('click', function(ev) {
                                    var a = ev.target && ev.target.closest ? ev.target.closest('a[download], a[href^="blob:"], a[href^="data:"]') : null;
                                    if (a && window.AndroidBridge && window.AndroidBridge.setPendingDownloadName) {
                                        var fname = a.getAttribute('download') || '';
                                        if (fname) {
                                            window.AndroidBridge.setPendingDownloadName(fname);
                                        }
                                    }
                                }, true);
                            }
                        }
                    }

                    applyCssToAllDocs();

                    if (!window.__plsScrollHooked) {
                        window.__plsScrollHooked = true;
                        window.addEventListener('scroll', reportScrollNow, true);
                        setInterval(function() {
                            applyCssToAllDocs();
                            reportScrollNow();
                        }, 400);
                    }

                    if (!window.__plsReadyWatch) {
                        window.__plsReadyWatch = true;
                        var tries = 0;
                        var timer = setInterval(function() {
                            tries++;
                            applyCssToAllDocs();
                            var hasContent = false;
                            var docs = getDocs();
                            for (var i = 0; i < docs.length; i++) {
                                var d = docs[i];
                                var appRoot = d.querySelector('[data-testid="stAppViewContainer"]') || d.querySelector('.stApp');
                                if (appRoot && appRoot.innerText && appRoot.innerText.trim().length > 0) {
                                    hasContent = true;
                                    break;
                                }
                            }
                            if (hasContent || tries >= 28) {
                                clearInterval(timer);
                                if (window.AndroidBridge && window.AndroidBridge.onAppReady) {
                                    window.AndroidBridge.onAppReady();
                                }
                            }
                        }, 250);
                    }
                } catch (e) {}
            })();
        """.trimIndent()
        webView.evaluateJavascript(js, null)
    }

    // Route WhatsApp, phone, email, intent://, and external domains cleanly to native Android apps.
    private fun handleUrlNavigation(rawUrl: String): Boolean {
        val url = rawUrl.trim()
        val lower = url.lowercase(Locale.ROOT)

        if (lower.startsWith("whatsapp://") ||
            lower.contains("://wa.me/") ||
            lower.endsWith("://wa.me") ||
            lower.contains("://api.whatsapp.com/") ||
            lower.contains("://chat.whatsapp.com/") ||
            lower.contains("://web.whatsapp.com/send")
        ) {
            openWhatsAppLink(url)
            return true
        }

        if (lower.startsWith("tel:") || lower.startsWith("mailto:") || lower.startsWith("sms:")) {
            return openExternalIntent(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
        }

        if (lower.startsWith("intent://")) {
            return try {
                val intent = Intent.parseUri(url, Intent.URI_INTENT_SCHEME)
                intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                if (intent.resolveActivity(packageManager) != null) {
                    startActivity(intent)
                } else {
                    val fallbackUrl = intent.getStringExtra("browser_fallback_url")
                    if (!fallbackUrl.isNullOrBlank()) {
                        openExternalIntent(Intent(Intent.ACTION_VIEW, Uri.parse(fallbackUrl)))
                    }
                }
                true
            } catch (_: Exception) {
                true
            }
        }

        val uri = Uri.parse(url)
        val host = uri.host?.lowercase(Locale.ROOT) ?: ""
        val appHost = Uri.parse(BuildConfig.APP_URL).host?.lowercase(Locale.ROOT) ?: ""
        if (host == appHost ||
            host.endsWith(".streamlit.app") ||
            host.endsWith(".streamlit.io") ||
            host == "accounts.google.com"
        ) {
            return false
        }

        if (lower.startsWith("http://") || lower.startsWith("https://")) {
            return openExternalIntent(Intent(Intent.ACTION_VIEW, uri))
        }

        return false
    }

    private fun openWhatsAppLink(rawUrl: String) {
        WhatsAppHelper.openRawWhatsAppUrl(this, rawUrl)
    }

    private fun parseWaAttachments(container: JSONObject): List<WaAttachment> {
        val arr = container.optJSONArray("attachments") ?: return emptyList()
        val list = mutableListOf<WaAttachment>()
        for (i in 0 until arr.length()) {
            val a = arr.optJSONObject(i) ?: continue
            val url = a.optString("url", "").trim()
            val name = a.optString("name", "").trim().ifEmpty { "attachment" }
            val mime = a.optString("mime", "").trim()
            list.add(WaAttachment(name = name, mime = mime, url = url))
        }
        return list
    }

    private fun parseWaAttachmentsJson(rawJson: String?): List<WaAttachment> {
        val text = rawJson?.trim().orEmpty()
        if (text.isEmpty()) return emptyList()
        return try {
            parseWaAttachments(JSONObject().put("attachments", JSONArray(text)))
        } catch (_: Exception) {
            emptyList()
        }
    }

    private fun resolveWaAttachmentUrl(rawUrl: String): String {
        val u = rawUrl.trim()
        if (u.isEmpty()) return ""
        if (u.startsWith("http://", ignoreCase = true) || u.startsWith("https://", ignoreCase = true)) {
            return u
        }
        val fallback = Uri.parse(BuildConfig.APP_URL)
        val scheme = fallback.scheme ?: "https"
        val authority = fallback.authority.orEmpty()
        val path = if (u.startsWith("/")) u else "/$u"
        return "$scheme://$authority$path"
    }

    private fun sha1Hex(input: String): String {
        return try {
            val md = MessageDigest.getInstance("SHA-1")
            md.digest(input.toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it) }
        } catch (_: Exception) {
            input.hashCode().toString().replace("-", "n")
        }
    }

    private fun prepareWaAttachment(att: WaAttachment): File {
        val resolvedUrl = resolveWaAttachmentUrl(att.url)
        if (resolvedUrl.isBlank()) throw IOException("missing attachment url")
        val safeName = sanitizeFileName(att.name.ifBlank { "attachment" })
        val folder = File(File(cacheDir, "wa_attachments"), sha1Hex(resolvedUrl))
        if (!folder.exists()) folder.mkdirs()
        val target = File(folder, safeName)
        if (target.exists() && target.length() > 0L) return target
        val tmp = File(folder, "$safeName.part")
        if (tmp.exists()) tmp.delete()
        val connection = (URL(resolvedUrl).openConnection() as HttpURLConnection).apply {
            connectTimeout = 20000
            readTimeout = 120000
            instanceFollowRedirects = true
            setRequestProperty("User-Agent", "Mozilla/5.0 (Linux; Android) PLSApp")
            setRequestProperty("Accept", "*/*")
        }
        try {
            try {
                val cookie = CookieManager.getInstance().getCookie(resolvedUrl)
                if (!cookie.isNullOrBlank()) {
                    connection.setRequestProperty("Cookie", cookie)
                }
            } catch (_: Exception) {
            }
            val code = connection.responseCode
            if (code !in 200..299) throw IOException("HTTP $code")
            connection.inputStream.use { input ->
                tmp.outputStream().use { output ->
                    input.copyTo(output)
                }
            }
            if (tmp.length() <= 0L) throw IOException("empty file")
            if (target.exists()) target.delete()
            if (!tmp.renameTo(target)) {
                tmp.copyTo(target, overwrite = true)
                tmp.delete()
            }
            return target
        } catch (e: Exception) {
            try {
                if (tmp.exists()) tmp.delete()
            } catch (_: Exception) {
            }
            throw e
        } finally {
            try {
                connection.disconnect()
            } catch (_: Exception) {
            }
        }
    }

    private fun cancelWaAttachmentPreparation() {
        waAttachmentPrepareToken++
        waAttachmentPreparing = false
        try {
            btnWaSendNext.isEnabled = true
        } catch (_: Exception) {
        }
    }

    private fun showWhatsAppNotFoundToast() {
        Toast.makeText(
            this,
            NativeStrings.s(
                this,
                R.string.whatsapp_not_found,
                R.string.whatsapp_not_found_en
            ),
            Toast.LENGTH_LONG
        ).show()
    }

    private fun startMobileWhatsAppQueue(targetsJson: String, pkgOverride: String?) {
        val parsed = mutableListOf<WaQueueItem>()
        try {
            val arr = JSONArray(targetsJson)
            for (i in 0 until arr.length()) {
                val obj = arr.optJSONObject(i) ?: continue
                val phone = obj.optString("phone", "").trim()
                val fallbackName = if (NativeStrings.isEnglish(this)) "Customer" else "عميل"
                val name = obj.optString("name", fallbackName).trim().ifEmpty { fallbackName }
                val msg = obj.optString("message", "").trim()
                val attachments = parseWaAttachments(obj)
                if (phone.isNotBlank()) {
                    parsed.add(
                        WaQueueItem(
                            name = name,
                            phone = phone,
                            message = msg,
                            attachments = attachments
                        )
                    )
                }
            }
        } catch (_: Exception) {
        }

        if (parsed.isEmpty()) {
            Toast.makeText(
                this,
                NativeStrings.s(this, R.string.wa_no_valid_numbers, R.string.wa_no_valid_numbers_en),
                Toast.LENGTH_SHORT
            ).show()
            return
        }

        val resolvedPkg = WhatsAppHelper.resolveEffectivePackage(this, pkgOverride)
        if (resolvedPkg != null) {
            beginWaQueueWithPackage(parsed, resolvedPkg)
        } else {
            val installed = WhatsAppHelper.getInstalledApps(this)
            if (installed.isEmpty()) {
                Toast.makeText(
                    this,
                    NativeStrings.s(
                        this,
                        R.string.whatsapp_not_found,
                        R.string.whatsapp_not_found_en
                    ),
                    Toast.LENGTH_LONG
                ).show()
            } else {
                WhatsAppHelper.showWhatsAppChooser(this) { chosenPkg ->
                    beginWaQueueWithPackage(parsed, chosenPkg)
                }
            }
        }
    }

    private fun beginWaQueueWithPackage(items: List<WaQueueItem>, pkg: String) {
        cancelWaAttachmentPreparation()
        waQueue.clear()
        waQueue.addAll(items)
        waQueueIndex = 0
        waQueueActivePkg = pkg
        waAwaitingReturnFromApp = false
        updateWaCampaignUi()
        launchCurrentWaQueueItem()
    }

    private fun updateWaCampaignUi() {
        if (waQueue.isEmpty() || waQueueIndex >= waQueue.size) {
            waCampaignBar.visibility = View.GONE
            if (isSplashDismissed && offlineOverlay.visibility != View.VISIBLE) {
                scrollControls.visibility = View.VISIBLE
            }
            return
        }

        val item = waQueue[waQueueIndex]
        val total = waQueue.size
        val num = waQueueIndex + 1

        waCampaignProgress.text = NativeStrings.f(
            this,
            R.string.wa_campaign_progress,
            R.string.wa_campaign_progress_en,
            num,
            total
        )
        waCampaignActiveApp.text = WhatsAppHelper.displayNameForPackage(this, waQueueActivePkg)
        btnWaSwitchApp.visibility = if (WhatsAppHelper.getInstalledApps(this).size >= 2) View.VISIBLE else View.GONE
        waCampaignRecipient.text = "👤 ${item.name}  •  📱 ${item.phone}"
        val attCount = item.attachments.size
        val previewBase = item.message.replace("\n", " ").take(120)
        waCampaignPreview.text = if (attCount > 0) {
            "$previewBase  •  📎 $attCount"
        } else {
            previewBase
        }
        btnWaSendNext.isEnabled = !waAttachmentPreparing
        btnWaSendNext.text = if (waQueueIndex == 0) {
            NativeStrings.s(
                this,
                R.string.wa_campaign_send_now,
                R.string.wa_campaign_send_now_en
            )
        } else {
            NativeStrings.f(
                this,
                R.string.wa_campaign_send_next,
                R.string.wa_campaign_send_next_en,
                num,
                total
            )
        }

        scrollControls.visibility = View.GONE
        waCampaignBar.visibility = View.VISIBLE
    }

    private fun launchCurrentWaQueueItem() {
        if (waQueueIndex >= waQueue.size) {
            finishWaCampaign()
            return
        }
        val item = waQueue[waQueueIndex]
        if (item.attachments.isEmpty()) {
            val opened = WhatsAppHelper.openChatWithPackage(this, item.phone, item.message, waQueueActivePkg)
            if (opened) {
                waAwaitingReturnFromApp = true
            } else {
                showWhatsAppNotFoundToast()
            }
            return
        }
        if (waAttachmentPreparing) return
        waAttachmentPreparing = true
        val token = ++waAttachmentPrepareToken
        btnWaSendNext.isEnabled = false
        waCampaignPreview.text = NativeStrings.s(
            this,
            R.string.wa_preparing_attachments,
            R.string.wa_preparing_attachments_en
        )
        val attsToPrepare = item.attachments
        val targetPhone = item.phone
        val targetMessage = item.message
        val targetIndex = waQueueIndex
        val targetPkg = waQueueActivePkg
        ioExecutor.execute {
            val prepared = mutableListOf<WhatsAppHelper.WaShareFile>()
            var failure: String? = null
            for (att in attsToPrepare) {
                try {
                    val file = prepareWaAttachment(att)
                    val mime = resolveDownloadMimeType(file.name, att.mime)
                    prepared.add(
                        WhatsAppHelper.WaShareFile(
                            file = file,
                            mimeType = mime,
                            displayName = att.name
                        )
                    )
                } catch (e: Exception) {
                    failure = e.message ?: "download failed"
                    break
                }
            }
            mainHandler.post {
                if (token != waAttachmentPrepareToken || targetIndex >= waQueue.size ||
                    waQueueIndex != targetIndex
                ) {
                    return@post
                }
                waAttachmentPreparing = false
                btnWaSendNext.isEnabled = true
                val failMsg = failure
                if (failMsg != null) {
                    updateWaCampaignUi()
                    Toast.makeText(
                        this,
                        NativeStrings.f(
                            this,
                            R.string.wa_attachment_prepare_failed,
                            R.string.wa_attachment_prepare_failed_en,
                            failMsg
                        ),
                        Toast.LENGTH_LONG
                    ).show()
                    return@post
                }
                val opened = WhatsAppHelper.shareFilesWithPackage(
                    this,
                    targetPhone,
                    targetMessage,
                    prepared,
                    targetPkg
                )
                if (opened) {
                    waAwaitingReturnFromApp = true
                } else {
                    updateWaCampaignUi()
                    showWhatsAppNotFoundToast()
                }
            }
        }
    }

    private fun advanceWaQueue(skipped: Boolean) {
        cancelWaAttachmentPreparation()
        waAwaitingReturnFromApp = false
        if (waQueue.isEmpty()) return
        waQueueIndex++
        if (waQueueIndex >= waQueue.size) {
            finishWaCampaign()
        } else {
            updateWaCampaignUi()
            if (skipped) {
                Toast.makeText(
                    this,
                    NativeStrings.s(
                        this,
                        R.string.wa_recipient_skipped,
                        R.string.wa_recipient_skipped_en
                    ),
                    Toast.LENGTH_SHORT
                ).show()
            }
        }
    }

    private fun finishWaCampaign() {
        cancelWaAttachmentPreparation()
        val count = waQueue.size
        waQueue.clear()
        waQueueIndex = 0
        waAwaitingReturnFromApp = false
        waCampaignBar.visibility = View.GONE
        if (isSplashDismissed && offlineOverlay.visibility != View.VISIBLE) {
            scrollControls.visibility = View.VISIBLE
        }
        if (count > 0) {
            Toast.makeText(
                this,
                NativeStrings.f(
                    this,
                    R.string.wa_campaign_done,
                    R.string.wa_campaign_done_en,
                    count
                ),
                Toast.LENGTH_LONG
            ).show()
        }
    }

    private fun stopWaCampaign() {
        cancelWaAttachmentPreparation()
        waQueue.clear()
        waQueueIndex = 0
        waAwaitingReturnFromApp = false
        waCampaignBar.visibility = View.GONE
        if (isSplashDismissed && offlineOverlay.visibility != View.VISIBLE) {
            scrollControls.visibility = View.VISIBLE
        }
    }

    private fun openExternalIntent(intent: Intent): Boolean {
        return try {
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            startActivity(intent)
            true
        } catch (_: Exception) {
            false
        }
    }

    private fun handleFileDownload(
        url: String,
        userAgent: String?,
        contentDisposition: String?,
        mimeType: String?
    ) {
        val guessedName = extractFileName(url, contentDisposition, mimeType)
        val resolvedMime = resolveDownloadMimeType(guessedName, mimeType)

        when {
            url.startsWith("blob:", ignoreCase = true) -> {
                fetchBlobViaJavascript(url, guessedName, resolvedMime)
            }
            url.startsWith("data:", ignoreCase = true) -> {
                runWithLegacyStoragePermission {
                    saveDataUriToDownloads(url, guessedName, resolvedMime)
                }
            }
            url.startsWith("http://", ignoreCase = true) || url.startsWith("https://", ignoreCase = true) -> {
                val lowerUrl = url.lowercase(Locale.ROOT)
                val appHost = Uri.parse(BuildConfig.APP_URL).host?.lowercase(Locale.ROOT) ?: ""
                val urlHost = Uri.parse(url).host?.lowercase(Locale.ROOT) ?: ""
                val isSameStreamlitMedia = (urlHost == appHost) ||
                    urlHost.endsWith(".streamlit.app") ||
                    lowerUrl.contains("/media/")
                if (isSameStreamlitMedia) {
                    // Fetch inside WebView's own authenticated session so Streamlit Cloud /media/ downloads
                    // never lose cookies or save empty 0.0B files!
                    fetchBlobViaJavascript(url, guessedName, resolvedMime)
                } else {
                    runWithLegacyStoragePermission {
                        enqueueHttpDownload(url, userAgent, guessedName, resolvedMime)
                    }
                }
            }
            else -> {
                Toast.makeText(
                    this,
                    NativeStrings.s(this, R.string.download_failed, R.string.download_failed_en),
                    Toast.LENGTH_SHORT
                ).show()
            }
        }
    }

    private fun runWithLegacyStoragePermission(action: () -> Unit) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            action()
            return
        }
        val granted = ContextCompat.checkSelfPermission(
            this,
            Manifest.permission.WRITE_EXTERNAL_STORAGE
        ) == PackageManager.PERMISSION_GRANTED
        if (granted) {
            action()
        } else {
            pendingDownloadAction = action
            storagePermissionLauncher.launch(Manifest.permission.WRITE_EXTERNAL_STORAGE)
        }
    }

    private fun enqueueHttpDownload(
        url: String,
        userAgent: String?,
        fileName: String,
        mimeType: String
    ) {
        try {
            val request = DownloadManager.Request(Uri.parse(url)).apply {
                setMimeType(mimeType)
                val cookies = CookieManager.getInstance().getCookie(url)
                if (!cookies.isNullOrBlank()) {
                    addRequestHeader("Cookie", cookies)
                }
                if (!userAgent.isNullOrBlank()) {
                    addRequestHeader("User-Agent", userAgent)
                }
                setTitle(fileName)
                setDescription(getString(R.string.app_name))
                setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, fileName)
            }
            val dm = getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
            dm.enqueue(request)
            Toast.makeText(
                this,
                NativeStrings.f(
                    this,
                    R.string.download_started,
                    R.string.download_started_en,
                    fileName
                ),
                Toast.LENGTH_LONG
            ).show()
        } catch (_: Exception) {
            Toast.makeText(
                this,
                NativeStrings.s(this, R.string.download_failed, R.string.download_failed_en),
                Toast.LENGTH_LONG
            ).show()
        }
    }

    private fun fetchBlobViaJavascript(blobUrl: String, fileName: String, mimeType: String) {
        val safeBlobUrl = blobUrl.replace("\\", "\\\\").replace("'", "\\'")
        val safeFileName = fileName.replace("\\", "\\\\").replace("'", "\\'")
        val safeMime = mimeType.replace("\\", "\\\\").replace("'", "\\'")

        val js = """
            (function() {
                fetch('$safeBlobUrl', { credentials: 'include' })
                    .then(function(res) {
                        if (!res.ok) throw new Error('HTTP ' + res.status);
                        return res.blob();
                    })
                    .then(function(blob) {
                        if (!blob || blob.size === 0) throw new Error('Empty file');
                        var reader = new FileReader();
                        reader.onloadend = function() {
                            if (window.AndroidBridge && window.AndroidBridge.saveBase64File) {
                                window.AndroidBridge.saveBase64File(
                                    reader.result || '',
                                    '$safeFileName',
                                    blob.type || '$safeMime'
                                );
                            }
                        };
                        reader.readAsDataURL(blob);
                    })
                    .catch(function() {
                        if (window.AndroidBridge && window.AndroidBridge.onDownloadError) {
                            window.AndroidBridge.onDownloadError();
                        }
                    });
            })();
        """.trimIndent()
        webView.evaluateJavascript(js, null)
    }

    private fun saveDataUriToDownloads(dataUri: String, rawFileName: String, rawMimeType: String) {
        ioExecutor.execute {
            try {
                val commaIndex = dataUri.indexOf(',')
                if (commaIndex == -1) throw IllegalArgumentException("Invalid data URI")

                val header = dataUri.substring(0, commaIndex)
                val base64Payload = dataUri.substring(commaIndex + 1).trim()
                val headerMime = header.removePrefix("data:").substringBefore(";").ifBlank { rawMimeType }
                val finalMime = resolveDownloadMimeType(rawFileName, headerMime)
                val finalFileName = ensureFileExtension(rawFileName, finalMime)
                val bytes = Base64.decode(base64Payload, Base64.DEFAULT)

                // Never save an empty 0-byte file or an HTML error/redirect page masquerading as Excel/PDF!
                if (bytes.isEmpty()) {
                    throw IllegalStateException("Empty download payload (0 bytes)")
                }
                val lowerName = finalFileName.lowercase(Locale.ROOT)
                if (lowerName.endsWith(".xlsx") || lowerName.endsWith(".xls") || lowerName.endsWith(".pdf") || lowerName.endsWith(".docx")) {
                    val head = String(bytes, 0, minOf(bytes.size, 64), Charsets.UTF_8).trim().lowercase(Locale.ROOT)
                    if (head.startsWith("<!doctype") || head.startsWith("<html")) {
                        throw IllegalStateException("Server returned HTML instead of binary file")
                    }
                }

                val savedUri = writeBytesToDownloads(bytes, finalFileName, finalMime)
                val sizeKb = maxOf(1, bytes.size / 1024)
                mainHandler.post {
                    Toast.makeText(
                        this,
                        "${NativeStrings.f(
                            this,
                            R.string.download_saved,
                            R.string.download_saved_en,
                            finalFileName
                        )} ($sizeKb KB)",
                        Toast.LENGTH_LONG
                    ).show()
                    if (savedUri != null) {
                        showDownloadCompleteNotification(finalFileName, savedUri, finalMime)
                    }
                }
            } catch (_: Exception) {
                mainHandler.post {
                    Toast.makeText(
                        this,
                        NativeStrings.s(this, R.string.download_failed, R.string.download_failed_en),
                        Toast.LENGTH_LONG
                    ).show()
                }
            }
        }
    }

    private fun writeBytesToDownloads(bytes: ByteArray, fileName: String, mimeType: String): Uri? {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val values = ContentValues().apply {
                put(MediaStore.Downloads.DISPLAY_NAME, fileName)
                put(MediaStore.Downloads.MIME_TYPE, mimeType)
                put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS)
                put(MediaStore.Downloads.IS_PENDING, 1)
            }
            val resolver = contentResolver
            val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                ?: return null
            resolver.openOutputStream(uri)?.use { out ->
                out.write(bytes)
                out.flush()
            }
            values.clear()
            values.put(MediaStore.Downloads.IS_PENDING, 0)
            resolver.update(uri, values, null, null)
            uri
        } else {
            @Suppress("DEPRECATION")
            val dir = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS)
            if (!dir.exists()) dir.mkdirs()
            val outFile = uniqueFile(dir, fileName)
            FileOutputStream(outFile).use { out ->
                out.write(bytes)
                out.flush()
            }
            FileProvider.getUriForFile(this, "${BuildConfig.APPLICATION_ID}.fileprovider", outFile)
        }
    }

    private fun uniqueFile(dir: File, fileName: String): File {
        var candidate = File(dir, fileName)
        if (!candidate.exists()) return candidate
        val dot = fileName.lastIndexOf('.')
        val base = if (dot > 0) fileName.substring(0, dot) else fileName
        val ext = if (dot > 0) fileName.substring(dot) else ""
        var counter = 1
        while (candidate.exists()) {
            candidate = File(dir, "${base}_$counter$ext")
            counter++
        }
        return candidate
    }

    private fun requestNotificationPermissionIfNeeded() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            val granted = ContextCompat.checkSelfPermission(
                this,
                Manifest.permission.POST_NOTIFICATIONS
            ) == PackageManager.PERMISSION_GRANTED
            if (!granted) {
                notificationPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
            }
        }
    }

    private fun showDownloadCompleteNotification(fileName: String, uri: Uri, mimeType: String) {
        if (!NotificationHelper.canPostNotifications(this)) return

        val openIntent = Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(uri, mimeType)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
        }

        val pendingIntent = PendingIntent.getActivity(
            this,
            fileName.hashCode(),
            Intent.createChooser(openIntent, fileName),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val notification = NotificationCompat.Builder(this, NotificationHelper.DOWNLOAD_CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_download)
            .setContentTitle(
                NativeStrings.s(
                    this,
                    R.string.download_notif_title,
                    R.string.download_notif_title_en
                )
            )
            .setContentText(
                "$fileName • ${
                    NativeStrings.s(
                        this,
                        R.string.download_notif_tap,
                        R.string.download_notif_tap_en
                    )
                }"
            )
            .setColor(ContextCompat.getColor(this, R.color.luxury_gold))
            .setAutoCancel(true)
            .setContentIntent(pendingIntent)
            .build()

        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.notify((System.currentTimeMillis() and 0x7FFFFFFF).toInt(), notification)
    }

    private fun extractFileName(url: String, contentDisposition: String?, mimeType: String?): String {
        val captured = lastCapturedDownloadName
        lastCapturedDownloadName = null
        if (!captured.isNullOrBlank()) {
            return sanitizeFileName(captured)
        }

        if (!contentDisposition.isNullOrBlank()) {
            val utf8Match = Regex("filename\\*\\s*=\\s*UTF-8''([^;\\r\\n]+)", RegexOption.IGNORE_CASE)
                .find(contentDisposition)
            if (utf8Match != null) {
                val decoded = try {
                    URLDecoder.decode(utf8Match.groupValues[1].trim().trim('"'), "UTF-8")
                } catch (_: Exception) {
                    utf8Match.groupValues[1]
                }
                if (decoded.isNotBlank()) return sanitizeFileName(decoded)
            }

            val stdMatch = Regex("filename\\s*=\\s*\"?([^\";\\r\\n]+)\"?", RegexOption.IGNORE_CASE)
                .find(contentDisposition)
            if (stdMatch != null && stdMatch.groupValues[1].isNotBlank()) {
                return sanitizeFileName(stdMatch.groupValues[1].trim())
            }
        }

        if (url.startsWith("http", ignoreCase = true)) {
            val guessed = URLUtil.guessFileName(url, contentDisposition, mimeType)
            if (!guessed.isNullOrBlank() && guessed != "downloadfile.bin") {
                return sanitizeFileName(guessed)
            }
        }

        val timestamp = System.currentTimeMillis()
        val ext = extensionForMime(mimeType)
        return "document_$timestamp.$ext"
    }

    private fun sanitizeFileName(name: String): String {
        val cleaned = name.replace(Regex("[\\\\/:*?\"<>|]"), "_").trim()
        return if (cleaned.isNotBlank()) cleaned else "document_${System.currentTimeMillis()}.pdf"
    }

    private fun resolveDownloadMimeType(fileName: String, rawMime: String?): String {
        val lower = fileName.lowercase(Locale.ROOT)
        val guessed = try {
            val ext = lower.substringAfterLast('.', "")
            if (ext.isNotEmpty()) MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext) else null
        } catch (_: Exception) {
            null
        }
        return when {
            lower.endsWith(".pdf") -> "application/pdf"
            lower.endsWith(".xlsx") -> "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            lower.endsWith(".xls") -> "application/vnd.ms-excel"
            lower.endsWith(".csv") -> "text/csv"
            lower.endsWith(".docx") -> "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            lower.endsWith(".doc") -> "application/msword"
            lower.endsWith(".pptx") -> "application/vnd.openxmlformats-officedocument.presentationml.presentation"
            lower.endsWith(".ppt") -> "application/vnd.ms-powerpoint"
            lower.endsWith(".png") -> "image/png"
            lower.endsWith(".jpg") || lower.endsWith(".jpeg") -> "image/jpeg"
            lower.endsWith(".webp") -> "image/webp"
            lower.endsWith(".gif") -> "image/gif"
            lower.endsWith(".mp4") -> "video/mp4"
            lower.endsWith(".mov") -> "video/quicktime"
            lower.endsWith(".mkv") -> "video/x-matroska"
            lower.endsWith(".webm") -> "video/webm"
            lower.endsWith(".3gp") -> "video/3gpp"
            lower.endsWith(".avi") -> "video/x-msvideo"
            lower.endsWith(".mp3") -> "audio/mpeg"
            lower.endsWith(".wav") -> "audio/wav"
            lower.endsWith(".m4a") -> "audio/mp4"
            lower.endsWith(".ogg") -> "audio/ogg"
            lower.endsWith(".aac") -> "audio/aac"
            lower.endsWith(".opus") -> "audio/opus"
            !rawMime.isNullOrBlank() && rawMime != "application/octet-stream" -> rawMime
            !guessed.isNullOrBlank() -> guessed
            else -> "application/octet-stream"
        }
    }

    private fun extensionForMime(mimeType: String?): String {
        return when (mimeType?.lowercase(Locale.ROOT)) {
            "application/pdf" -> "pdf"
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" -> "xlsx"
            "application/vnd.ms-excel" -> "xls"
            "text/csv" -> "csv"
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document" -> "docx"
            "application/msword" -> "doc"
            "image/png" -> "png"
            "image/jpeg" -> "jpg"
            else -> MimeTypeMap.getSingleton().getExtensionFromMimeType(mimeType) ?: "bin"
        }
    }

    private fun ensureFileExtension(fileName: String, mimeType: String): String {
        if (fileName.contains('.')) return fileName
        return "$fileName.${extensionForMime(mimeType)}"
    }

    // Convert Streamlit acceptTypes (e.g. ".pdf", ".docx", ".xlsx", "image/*")
    // into valid Android MIME types so the system file picker never disables CV/Excel files.
    private fun resolveMimeTypes(acceptTypes: Array<String>): List<String> {
        val result = linkedSetOf<String>()
        val mimeMap = MimeTypeMap.getSingleton()

        for (raw in acceptTypes) {
            for (token in raw.split(",")) {
                val item = token.trim().lowercase(Locale.ROOT)
                if (item.isBlank()) {
                    continue
                }
                if (item == "*/*") {
                    return emptyList()
                }
                if (item.contains("/")) {
                    result.add(item)
                } else {
                    val ext = item.removePrefix(".")
                    when (ext) {
                        "pdf" -> result.add("application/pdf")
                        "xlsx" -> result.add("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                        "xls" -> result.add("application/vnd.ms-excel")
                        "csv" -> {
                            result.add("text/csv")
                            result.add("text/comma-separated-values")
                        }
                        "docx" -> result.add("application/vnd.openxmlformats-officedocument.wordprocessingml.document")
                        "doc" -> result.add("application/msword")
                        "png" -> result.add("image/png")
                        "jpg", "jpeg" -> result.add("image/jpeg")
                        "webp" -> result.add("image/webp")
                        else -> {
                            mimeMap.getMimeTypeFromExtension(ext)?.let { result.add(it) }
                        }
                    }
                }
            }
        }
        return result.toList()
    }

    private fun isNetworkAvailable(): Boolean {
        val cm = getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
        val network = cm.activeNetwork ?: return false
        val caps = cm.getNetworkCapabilities(network) ?: return false
        return caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
    }

    private fun registerNetworkObserver() {
        val cm = getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
        val callback = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) {
                mainHandler.post {
                    if (offlineOverlay.visibility == View.VISIBLE) {
                        Toast.makeText(
                            this@MainActivity,
                            NativeStrings.s(
                                this@MainActivity,
                                R.string.connection_restored,
                                R.string.connection_restored_en
                            ),
                            Toast.LENGTH_SHORT
                        ).show()
                        retryConnection()
                    }
                }
            }

            override fun onLost(network: Network) {
                mainHandler.postDelayed({
                    if (!isNetworkAvailable()) {
                        showOfflineScreen(isNoInternet = true)
                    }
                }, 1200L)
            }
        }
        networkCallback = callback
        try {
            cm.registerDefaultNetworkCallback(callback)
        } catch (_: Exception) {
        }
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        webView.saveState(outState)
    }

    override fun onStart() {
        super.onStart()
        SessionStore.isMainActivityForeground = true
        if (SessionStore.isLoggedIn(this)) {
            NotificationMonitorService.notifyForegroundState(this, inForeground = true)
        }
    }

    override fun onResume() {
        super.onResume()
        webView.onResume()
        webView.resumeTimers()
        if (waAwaitingReturnFromApp && waQueue.isNotEmpty()) {
            advanceWaQueue(skipped = false)
        }
    }

    override fun onPause() {
        CookieManager.getInstance().flush()
        // Do NOT freeze WebView timers aggressively when logged in so alerts remain responsive
        if (!SessionStore.isLoggedIn(this)) {
            webView.onPause()
        }
        super.onPause()
    }

    override fun onStop() {
        SessionStore.isMainActivityForeground = false
        if (SessionStore.isLoggedIn(this)) {
            NotificationMonitorService.notifyForegroundState(this, inForeground = false)
            MonitorWatchdogWorker.schedule(this)
        }
        super.onStop()
    }

    override fun onDestroy() {
        mainHandler.removeCallbacksAndMessages(null)
        if (revokedReceiverRegistered) {
            try {
                unregisterReceiver(appEventReceiver)
            } catch (_: Exception) {
            }
            revokedReceiverRegistered = false
        }
        networkCallback?.let { cb ->
            try {
                val cm = getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
                cm.unregisterNetworkCallback(cb)
            } catch (_: Exception) {
            }
        }
        ioExecutor.shutdown()
        webView.destroy()
        super.onDestroy()
    }

    private fun sendSingleWaWithAttachmentsTask(
        phone: String,
        message: String,
        attachments: List<WaAttachment>,
        pkg: String
    ) {
        if (attachments.isEmpty()) {
            if (!WhatsAppHelper.openChatWithPackage(this, phone, message, pkg)) {
                showWhatsAppNotFoundToast()
            }
            return
        }
        Toast.makeText(
            this,
            NativeStrings.s(this, R.string.wa_preparing_attachments, R.string.wa_preparing_attachments_en),
            Toast.LENGTH_SHORT
        ).show()
        ioExecutor.execute {
            val prepared = mutableListOf<WhatsAppHelper.WaShareFile>()
            var failure: String? = null
            for (att in attachments) {
                try {
                    val file = prepareWaAttachment(att)
                    val mime = resolveDownloadMimeType(file.name, att.mime)
                    prepared.add(
                        WhatsAppHelper.WaShareFile(
                            file = file,
                            mimeType = mime,
                            displayName = att.name
                        )
                    )
                } catch (e: Exception) {
                    failure = e.message ?: "download failed"
                    break
                }
            }
            mainHandler.post {
                val failMsg = failure
                if (failMsg != null) {
                    Toast.makeText(
                        this,
                        NativeStrings.f(
                            this,
                            R.string.wa_attachment_prepare_failed,
                            R.string.wa_attachment_prepare_failed_en,
                            failMsg
                        ),
                        Toast.LENGTH_LONG
                    ).show()
                    return@post
                }
                if (!WhatsAppHelper.shareFilesWithPackage(this, phone, message, prepared, pkg)) {
                    showWhatsAppNotFoundToast()
                }
            }
        }
    }

    private inner class AndroidWebBridge {

        @JavascriptInterface
        fun onAppReady() {
            mainHandler.post { dismissSplash() }
        }

        @JavascriptInterface
        fun updateScrollTop(isAtTop: Boolean) {
            isWebPageAtTop = isAtTop
        }

        @JavascriptInterface
        fun setPendingDownloadName(name: String?) {
            if (!name.isNullOrBlank()) {
                lastCapturedDownloadName = name
            }
        }

        @JavascriptInterface
        fun saveBase64File(dataUri: String, fileName: String, mimeType: String) {
            mainHandler.post {
                runWithLegacyStoragePermission {
                    saveDataUriToDownloads(dataUri, sanitizeFileName(fileName), mimeType)
                }
            }
        }

        @JavascriptInterface
        fun onDownloadError() {
            mainHandler.post {
                Toast.makeText(
                    this@MainActivity,
                    NativeStrings.s(
                        this@MainActivity,
                        R.string.download_failed,
                        R.string.download_failed_en
                    ),
                    Toast.LENGTH_LONG
                ).show()
            }
        }

        @JavascriptInterface
        fun onMobileLoginSuccess(username: String?, token: String?, displayName: String?) {
            val u = username?.trim().orEmpty()
            val tok = token?.trim().orEmpty()
            val disp = displayName?.trim().orEmpty()
            if (u.isEmpty() || tok.isEmpty()) return

            mainHandler.post {
                val prevTok = SessionStore.getToken(this@MainActivity)
                val isNewLogin = (prevTok != tok)
                SessionStore.saveSession(this@MainActivity, u, tok, disp)
                SessionStore.lastHeartbeatAt = System.currentTimeMillis()
                NotificationMonitorService.startIfLoggedIn(this@MainActivity)
                MonitorWatchdogWorker.schedule(this@MainActivity)
                if (isNewLogin) {
                    requestNotificationPermissionIfNeeded()
                    promptBatteryOptimizationExemptionOnce()
                }
            }
        }

        @JavascriptInterface
        fun getSavedMobileToken(): String {
            return SessionStore.getToken(this@MainActivity).orEmpty()
        }

        @JavascriptInterface
        fun restoreMobileSession(fallbackToken: String?) {
            mainHandler.post {
                val savedTok = SessionStore.getToken(this@MainActivity)
                val effectiveTok = savedTok?.takeIf { it.isNotBlank() } ?: fallbackToken?.trim().orEmpty()
                if (effectiveTok.isBlank()) return@post
                val now = System.currentTimeMillis()
                // Guard against rapid restore loops (at most once every 5 seconds)
                if (now - lastSessionRestoreAt < 5000L) return@post
                lastSessionRestoreAt = now
                val url = if (!savedTok.isNullOrBlank()) {
                    buildLaunchUrl()
                } else {
                    "${BuildConfig.APP_URL}/?mobile_app=1&lang=${SessionStore.getUiLang(this@MainActivity)}&mt=${Uri.encode(effectiveTok)}"
                }
                webView.loadUrl(url)
            }
        }

        @JavascriptInterface
        fun onMobileLogout() {
            mainHandler.post {
                SessionStore.clearSession(this@MainActivity)
                MonitorWatchdogWorker.cancel(this@MainActivity)
                NotificationMonitorService.stop(this@MainActivity)
            }
        }

        @JavascriptInterface
        fun onMobileSessionRevoked(reason: String?) {
            val cleanReason = reason?.trim().orEmpty().ifEmpty { "password_changed" }
            mainHandler.post {
                handleLocalSessionRevoked(cleanReason, reloadWebView = false)
            }
        }

        @JavascriptInterface
        fun onNotificationSnapshot(jsonPayload: String?) {
            SessionStore.lastHeartbeatAt = System.currentTimeMillis()
            if (!jsonPayload.isNullOrBlank()) {
                NotificationHelper.processSnapshot(applicationContext, jsonPayload)
                mainHandler.post {
                    try {
                        webView.evaluateJavascript(
                            "window.PLSBell && window.PLSBell.refreshFromBridge && window.PLSBell.refreshFromBridge();",
                            null
                        )
                    } catch (_: Exception) {
                    }
                }
            }
        }

        @JavascriptInterface
        fun getNotificationInbox(): String {
            return SessionStore.getNotificationInboxJson(this@MainActivity)
        }

        @JavascriptInterface
        fun markNotificationInboxRead() {
            SessionStore.markNotificationInboxRead(this@MainActivity)
        }

        @JavascriptInterface
        fun clearNotificationInbox() {
            SessionStore.clearNotificationInbox(this@MainActivity)
        }

        @JavascriptInterface
        fun deleteNotificationFromInbox(id: String) {
            SessionStore.deleteNotificationFromInbox(this@MainActivity, id)
        }

        @JavascriptInterface
        fun copyToClipboard(text: String?) {
            val clean = text?.trim().orEmpty()
            if (clean.isEmpty()) return
            mainHandler.post {
                try {
                    val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                    cm.setPrimaryClip(ClipData.newPlainText("phone", clean))
                } catch (_: Exception) {
                }
            }
        }

        @JavascriptInterface
        fun openDialer(phone: String?) {
            val clean = PhoneExtractor.cleanCandidate(phone)
            if (clean.isEmpty()) return
            mainHandler.post {
                val intent = Intent(Intent.ACTION_DIAL, Uri.parse("tel:$clean")).apply {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                if (!openExternalIntent(intent)) {
                    Toast.makeText(
                        this@MainActivity,
                        NativeStrings.s(
                            this@MainActivity,
                            R.string.dialer_not_found,
                            R.string.dialer_not_found_en
                        ),
                        Toast.LENGTH_SHORT
                    ).show()
                }
            }
        }

        @JavascriptInterface
        fun onMonitorHeartbeat() {
            SessionStore.lastHeartbeatAt = System.currentTimeMillis()
        }

        @JavascriptInterface
        fun onUiLanguageChanged(lang: String?) {
            mainHandler.post {
                val clean = if (lang?.trim()?.lowercase() == "en") "en" else "ar"
                val changed = SessionStore.getUiLang(this@MainActivity) != clean
                if (changed) {
                    SessionStore.setUiLang(this@MainActivity, clean)
                    NotificationHelper.createChannels(this@MainActivity)
                }
                // Refresh the update banner (if currently visible) in the newly selected language
                if (updateBanner.visibility == View.VISIBLE && pendingApkDownloadUrl == null) {
                    SessionStore.getPendingWebUpdateSummary(this@MainActivity)?.let {
                        showWebUpdateBanner(it)
                    }
                }
                if (changed) {
                    // Rebuild the persistent monitor notification so its text uses the new language
                    NotificationMonitorService.startIfLoggedIn(this@MainActivity)
                }
            }
        }

        @JavascriptInterface
        fun testNotificationSound() {
            mainHandler.post {
                requestNotificationPermissionIfNeeded()
                NotificationHelper.playTestAlert(this@MainActivity)
            }
        }

        @JavascriptInterface
        fun getInstalledWhatsAppJson(): String {
            return WhatsAppHelper.getInstalledAppsJson(this@MainActivity)
        }

        @JavascriptInterface
        fun getSelectedWhatsAppPkg(): String {
            return WhatsAppHelper.resolveEffectivePackage(this@MainActivity).orEmpty()
        }

        @JavascriptInterface
        fun setSelectedWhatsAppPkg(pkg: String?) {
            val clean = pkg?.trim().orEmpty()
            mainHandler.post {
                if (clean.isEmpty()) {
                    SessionStore.setSelectedWhatsAppPkg(this@MainActivity, null)
                } else {
                    SessionStore.setSelectedWhatsAppPkg(this@MainActivity, clean)
                    waQueueActivePkg = clean
                    if (waCampaignBar.visibility == View.VISIBLE) {
                        updateWaCampaignUi()
                    }
                }
            }
        }

        @JavascriptInterface
        fun openWhatsAppPicker() {
            mainHandler.post {
                WhatsAppHelper.showWhatsAppChooser(this@MainActivity) { chosenPkg ->
                    waQueueActivePkg = chosenPkg
                    if (waCampaignBar.visibility == View.VISIBLE) {
                        updateWaCampaignUi()
                    }
                }
            }
        }

        @JavascriptInterface
        fun sendSingleWhatsApp(phone: String?, message: String?, pkgOverride: String?) {
            val cleanPhone = phone?.trim().orEmpty()
            val cleanMsg = message?.trim().orEmpty()
            if (cleanPhone.isEmpty()) return
            mainHandler.post {
                val pkg = WhatsAppHelper.resolveEffectivePackage(this@MainActivity, pkgOverride)
                if (pkg != null) {
                    if (!WhatsAppHelper.openChatWithPackage(this@MainActivity, cleanPhone, cleanMsg, pkg)) {
                        Toast.makeText(
                            this@MainActivity,
                            NativeStrings.s(
                                this@MainActivity,
                                R.string.whatsapp_not_found,
                                R.string.whatsapp_not_found_en
                            ),
                            Toast.LENGTH_LONG
                        ).show()
                    }
                } else {
                    val installed = WhatsAppHelper.getInstalledApps(this@MainActivity)
                    if (installed.isEmpty()) {
                        Toast.makeText(
                            this@MainActivity,
                            NativeStrings.s(
                                this@MainActivity,
                                R.string.whatsapp_not_found,
                                R.string.whatsapp_not_found_en
                            ),
                            Toast.LENGTH_LONG
                        ).show()
                    } else {
                        WhatsAppHelper.showWhatsAppChooser(this@MainActivity) { chosenPkg ->
                            WhatsAppHelper.openChatWithPackage(this@MainActivity, cleanPhone, cleanMsg, chosenPkg)
                        }
                    }
                }
            }
        }

        @JavascriptInterface
        fun sendSingleWhatsAppWithAttachments(
            phone: String?,
            message: String?,
            pkgOverride: String?,
            attachmentsJson: String?
        ) {
            val cleanPhone = phone?.trim().orEmpty()
            val cleanMsg = message?.trim().orEmpty()
            if (cleanPhone.isEmpty()) return
            val attList = parseWaAttachmentsJson(attachmentsJson)
            mainHandler.post {
                val pkg = WhatsAppHelper.resolveEffectivePackage(this@MainActivity, pkgOverride)
                if (pkg != null) {
                    if (attList.isEmpty()) {
                        if (!WhatsAppHelper.openChatWithPackage(this@MainActivity, cleanPhone, cleanMsg, pkg)) {
                            showWhatsAppNotFoundToast()
                        }
                    } else {
                        sendSingleWaWithAttachmentsTask(cleanPhone, cleanMsg, attList, pkg)
                    }
                } else {
                    val installed = WhatsAppHelper.getInstalledApps(this@MainActivity)
                    if (installed.isEmpty()) {
                        Toast.makeText(
                            this@MainActivity,
                            NativeStrings.s(
                                this@MainActivity,
                                R.string.whatsapp_not_found,
                                R.string.whatsapp_not_found_en
                            ),
                            Toast.LENGTH_LONG
                        ).show()
                    } else {
                        WhatsAppHelper.showWhatsAppChooser(this@MainActivity) { chosenPkg ->
                            if (attList.isEmpty()) {
                                WhatsAppHelper.openChatWithPackage(this@MainActivity, cleanPhone, cleanMsg, chosenPkg)
                            } else {
                                sendSingleWaWithAttachmentsTask(cleanPhone, cleanMsg, attList, chosenPkg)
                            }
                        }
                    }
                }
            }
        }

        @JavascriptInterface
        fun startWhatsAppCampaign(targetsJson: String?, pkgOverride: String?) {
            val payload = targetsJson?.trim().orEmpty()
            if (payload.isEmpty()) return
            mainHandler.post {
                startMobileWhatsAppQueue(payload, pkgOverride)
            }
        }

        @JavascriptInterface
        fun startWhatsAppCampaignWithAttachments(targetsJson: String?, pkgOverride: String?) {
            val payload = targetsJson?.trim().orEmpty()
            if (payload.isEmpty()) return
            mainHandler.post {
                startMobileWhatsAppQueue(payload, pkgOverride)
            }
        }
    }
}
