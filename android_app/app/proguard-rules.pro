# Keep JavaScriptInterface methods used by WebView bridges (MainActivity & NotificationMonitorService)
-keepclassmembers class * {
    @android.webkit.JavascriptInterface <methods>;
}
-keepattributes JavascriptInterface
-keepattributes *Annotation*

# Keep WorkManager watchdog worker constructor
-keep class com.alsaeed.philippinelaborsupply.MonitorWatchdogWorker {
    public <init>(android.content.Context, androidx.work.WorkerParameters);
}

