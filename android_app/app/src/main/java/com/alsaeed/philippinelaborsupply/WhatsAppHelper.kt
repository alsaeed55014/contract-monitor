package com.alsaeed.philippinelaborsupply

import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.ClipData
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.widget.Toast
import androidx.appcompat.app.AlertDialog
import androidx.core.content.FileProvider
import java.io.File
import org.json.JSONArray
import org.json.JSONObject

// Detects installed WhatsApp apps on the phone (WhatsApp Messenger & WhatsApp Business),
// auto-links when 1 is installed, prompts a clean chooser when 2 are installed,
// and launches chats directly with pre-filled messages via the user's chosen app.
object WhatsAppHelper {

    const val PKG_WHATSAPP = "com.whatsapp"
    const val PKG_WHATSAPP_BUSINESS = "com.whatsapp.w4b"

    data class InstalledWaApp(
        val packageName: String,
        val shortCode: String,
        val labelAr: String,
        val labelEn: String
    )

    fun isPackageInstalled(context: Context, packageName: String): Boolean {
        return try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                context.packageManager.getPackageInfo(
                    packageName,
                    PackageManager.PackageInfoFlags.of(0)
                )
            } else {
                @Suppress("DEPRECATION")
                context.packageManager.getPackageInfo(packageName, 0)
            }
            true
        } catch (_: Exception) {
            false
        }
    }

    fun getInstalledApps(context: Context): List<InstalledWaApp> {
        val list = mutableListOf<InstalledWaApp>()
        if (isPackageInstalled(context, PKG_WHATSAPP)) {
            list.add(
                InstalledWaApp(
                    packageName = PKG_WHATSAPP,
                    shortCode = "wa",
                    labelAr = "واتساب العادي (WhatsApp)",
                    labelEn = "WhatsApp"
                )
            )
        }
        if (isPackageInstalled(context, PKG_WHATSAPP_BUSINESS)) {
            list.add(
                InstalledWaApp(
                    packageName = PKG_WHATSAPP_BUSINESS,
                    shortCode = "w4b",
                    labelAr = "واتساب للأعمال (WhatsApp Business)",
                    labelEn = "WhatsApp Business"
                )
            )
        }
        return list
    }

    fun getInstalledCodesParam(context: Context): String {
        val apps = getInstalledApps(context)
        return if (apps.isEmpty()) "none" else apps.joinToString(",") { it.shortCode }
    }

    fun getInstalledAppsJson(context: Context): String {
        val arr = JSONArray()
        for (app in getInstalledApps(context)) {
            arr.put(
                JSONObject().apply {
                    put("pkg", app.packageName)
                    put("code", app.shortCode)
                    put("label_ar", app.labelAr)
                    put("label_en", app.labelEn)
                }
            )
        }
        return arr.toString()
    }

    fun displayNameForPackage(context: Context, pkg: String?): String {
        return when (pkg) {
            PKG_WHATSAPP -> NativeStrings.s(
                context,
                R.string.wa_app_regular,
                R.string.wa_app_regular_en
            )
            PKG_WHATSAPP_BUSINESS -> NativeStrings.s(
                context,
                R.string.wa_app_business,
                R.string.wa_app_business_en
            )
            else -> "WhatsApp"
        }
    }

    // Resolve the active WhatsApp package:
    // 1) Explicit valid override if passed
    // 2) Previously chosen package if still installed
    // 3) Auto-link automatically if exactly 1 WhatsApp app is installed
    // 4) Returns null when 2+ WhatsApp apps are installed & user hasn't picked yet (triggers chooser!)
    fun resolveEffectivePackage(context: Context, overridePkg: String? = null): String? {
        val installed = getInstalledApps(context)
        if (installed.isEmpty()) return null

        val cleanOverride = overridePkg?.trim().orEmpty()
        if (cleanOverride.isNotEmpty() && installed.any { it.packageName == cleanOverride }) {
            return cleanOverride
        }

        val saved = SessionStore.getSelectedWhatsAppPkg(context)
        if (!saved.isNullOrBlank() && installed.any { it.packageName == saved }) {
            return saved
        }

        if (installed.size == 1) {
            val onlyPkg = installed.first().packageName
            SessionStore.setSelectedWhatsAppPkg(context, onlyPkg)
            return onlyPkg
        }

        return null
    }

    fun showWhatsAppChooser(
        activity: Activity,
        onSelected: (String) -> Unit
    ) {
        val installed = getInstalledApps(activity)
        if (installed.isEmpty()) {
            Toast.makeText(
                activity,
                NativeStrings.s(
                    activity,
                    R.string.whatsapp_not_found,
                    R.string.whatsapp_not_found_en
                ),
                Toast.LENGTH_LONG
            ).show()
            return
        }
        if (installed.size == 1) {
            val onlyPkg = installed.first().packageName
            SessionStore.setSelectedWhatsAppPkg(activity, onlyPkg)
            onSelected(onlyPkg)
            return
        }

        val labels = installed.map { displayNameForPackage(activity, it.packageName) }.toTypedArray()
        AlertDialog.Builder(activity)
            .setTitle(
                NativeStrings.s(
                    activity,
                    R.string.wa_chooser_title,
                    R.string.wa_chooser_title_en
                )
            )
            .setItems(labels) { _, which ->
                val chosen = installed[which]
                SessionStore.setSelectedWhatsAppPkg(activity, chosen.packageName)
                val chosenLabel = if (NativeStrings.isEnglish(activity)) {
                    chosen.labelEn
                } else {
                    chosen.labelAr
                }
                Toast.makeText(
                    activity,
                    NativeStrings.f(
                        activity,
                        R.string.wa_linked_toast,
                        R.string.wa_linked_toast_en,
                        chosenLabel
                    ),
                    Toast.LENGTH_SHORT
                ).show()
                onSelected(chosen.packageName)
            }
            .setNegativeButton(
                NativeStrings.s(
                    activity,
                    R.string.battery_dialog_later,
                    R.string.battery_dialog_later_en
                ),
                null
            )
            .show()
    }

    fun normalizePhone(raw: String): String {
        val arDigits = mapOf(
            '٠' to '0', '١' to '1', '٢' to '2', '٣' to '3', '٤' to '4',
            '٥' to '5', '٦' to '6', '٧' to '7', '٨' to '8', '٩' to '9'
        )
        val normalized = buildString {
            for (ch in raw) {
                val mapped = arDigits[ch] ?: ch
                if (mapped.isDigit()) append(mapped)
            }
        }
        var digits = normalized
        if (digits.startsWith("00")) {
            digits = digits.substring(2)
        }
        // Saudi local mobile number format (05XXXXXXXX -> 9665XXXXXXXX, 5XXXXXXXX -> 9665XXXXXXXX)
        if (digits.length == 10 && digits.startsWith("05")) {
            digits = "966" + digits.substring(1)
        } else if (digits.length == 9 && digits.startsWith("5")) {
            digits = "966$digits"
        }
        return digits
    }

    fun openChatWithPackage(
        context: Context,
        rawPhone: String,
        message: String,
        pkg: String
    ): Boolean {
        val cleanPhone = normalizePhone(rawPhone)
        if (cleanPhone.length < 8) return false

        val encodedMsg = Uri.encode(message)
        val uri = Uri.parse("https://api.whatsapp.com/send?phone=$cleanPhone&text=$encodedMsg")

        val intent = Intent(Intent.ACTION_VIEW, uri).apply {
            setPackage(pkg)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        return try {
            context.startActivity(intent)
            true
        } catch (_: ActivityNotFoundException) {
            // Fallback to system handler if package filter fails
            try {
                context.startActivity(
                    Intent(Intent.ACTION_VIEW, uri).apply {
                        addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    }
                )
                true
            } catch (_: Exception) {
                false
            }
        }
    }

    data class WaShareFile(
        val file: File,
        val mimeType: String,
        val displayName: String
    )

    private fun commonMimeType(files: List<WaShareFile>): String {
        if (files.isEmpty()) return "*/*"
        val types = files.map { it.mimeType.trim().lowercase() }.filter { it.isNotEmpty() && it != "*/*" }
        if (types.isEmpty()) return "*/*"
        if (types.size == files.size && types.distinct().size == 1) return types[0]
        val prefixes = types.map { it.substringBefore('/') }.distinct()
        if (prefixes.size == 1 && types.size == files.size) return "${prefixes[0]}/*"
        return "*/*"
    }

    /**
     * Share one or more local files (images / videos / PDFs / documents / audio)
     * to the selected WhatsApp app together with the message as caption.
     * The target chat is hinted through the well-known "jid" extra; if the
     * installed WhatsApp version ignores it, WhatsApp's own contact picker is
     * shown instead of silently dropping the attachment.
     */
    fun shareFilesWithPackage(
        context: Context,
        rawPhone: String,
        message: String,
        files: List<WaShareFile>,
        pkg: String
    ): Boolean {
        if (files.isEmpty()) {
            return openChatWithPackage(context, rawPhone, message, pkg)
        }
        val uris = ArrayList<Uri>()
        for (sf in files) {
            try {
                val uri = FileProvider.getUriForFile(
                    context,
                    "${context.packageName}.fileprovider",
                    sf.file
                )
                uris.add(uri)
                try {
                    context.grantUriPermission(pkg, uri, Intent.FLAG_GRANT_READ_URI_PERMISSION)
                } catch (_: Exception) {
                }
            } catch (_: Exception) {
            }
        }
        if (uris.isEmpty()) return false

        val mime = commonMimeType(files)
        val isMultiple = uris.size > 1
        val cleanPhone = normalizePhone(rawPhone)
        val intent = Intent(
            if (isMultiple) Intent.ACTION_SEND_MULTIPLE else Intent.ACTION_SEND
        ).apply {
            type = mime
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_GRANT_READ_URI_PERMISSION)
            if (isMultiple) {
                putParcelableArrayListExtra(Intent.EXTRA_STREAM, uris)
            } else {
                putExtra(Intent.EXTRA_STREAM, uris[0])
            }
            if (message.isNotBlank()) {
                putExtra(Intent.EXTRA_TEXT, message)
            }
            if (cleanPhone.length >= 8) {
                val jid = "$cleanPhone@s.whatsapp.net"
                putExtra("jid", jid)
                putExtra("chat_id", jid)
            }
            val clip = ClipData.newUri(
                context.contentResolver,
                files.firstOrNull()?.displayName ?: "attachment",
                uris[0]
            )
            for (i in 1 until uris.size) {
                clip.addItem(ClipData.Item(uris[i]))
            }
            clipData = clip
        }

        val candidatePackages = mutableListOf(pkg)
        for (app in getInstalledApps(context)) {
            if (app.packageName != pkg) candidatePackages.add(app.packageName)
        }
        for (targetPkg in candidatePackages) {
            try {
                for (uri in uris) {
                    try {
                        context.grantUriPermission(
                            targetPkg,
                            uri,
                            Intent.FLAG_GRANT_READ_URI_PERMISSION
                        )
                    } catch (_: Exception) {
                    }
                }
                val direct = Intent(intent).apply {
                    setPackage(targetPkg)
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_GRANT_READ_URI_PERMISSION)
                }
                context.startActivity(direct)
                return true
            } catch (_: Exception) {
            }
        }
        return false
    }

    fun openRawWhatsAppUrl(
        activity: Activity,
        rawUrl: String
    ) {
        val targetUrl = rawUrl.replace(
            Regex("^https?://web\\.whatsapp\\.com/send", RegexOption.IGNORE_CASE),
            "https://api.whatsapp.com/send"
        )
        val uri = Uri.parse(targetUrl)

        val resolvedPkg = resolveEffectivePackage(activity)
        if (resolvedPkg != null) {
            val waIntent = Intent(Intent.ACTION_VIEW, uri).apply {
                setPackage(resolvedPkg)
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            try {
                activity.startActivity(waIntent)
                return
            } catch (_: Exception) {
            }
        }

        val installed = getInstalledApps(activity)
        if (installed.size >= 2) {
            showWhatsAppChooser(activity) { chosenPkg ->
                try {
                    activity.startActivity(
                        Intent(Intent.ACTION_VIEW, uri).apply {
                            setPackage(chosenPkg)
                            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                        }
                    )
                } catch (_: Exception) {
                    Toast.makeText(
                        activity,
                        NativeStrings.s(
                            activity,
                            R.string.whatsapp_not_found,
                            R.string.whatsapp_not_found_en
                        ),
                        Toast.LENGTH_LONG
                    ).show()
                }
            }
            return
        }

        try {
            activity.startActivity(
                Intent(Intent.ACTION_VIEW, uri).apply {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                }
            )
        } catch (_: Exception) {
            Toast.makeText(
                activity,
                NativeStrings.s(
                    activity,
                    R.string.whatsapp_not_found,
                    R.string.whatsapp_not_found_en
                ),
                Toast.LENGTH_LONG
            ).show()
        }
    }
}
