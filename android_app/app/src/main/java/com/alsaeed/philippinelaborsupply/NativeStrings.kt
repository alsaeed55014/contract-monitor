package com.alsaeed.philippinelaborsupply

import android.content.Context

/**
 * Selects the Arabic or English variant of a native string based on the UI language
 * selected inside the web app (persisted in SessionStore, NOT the device locale).
 */
object NativeStrings {

    fun isEnglish(context: Context): Boolean = SessionStore.isEnglishUi(context)

    fun containsArabic(text: String?): Boolean =
        text?.any {
            val code = it.code
            code in 0x0600..0x06FF ||
                code in 0x0750..0x077F ||
                code in 0x08A0..0x08FF ||
                code in 0xFB50..0xFDFF ||
                code in 0xFE70..0xFEFF
        } == true

    fun s(context: Context, arRes: Int, enRes: Int): String =
        context.getString(if (isEnglish(context)) enRes else arRes)

    fun f(context: Context, arRes: Int, enRes: Int, vararg formatArgs: Any): String =
        context.getString(if (isEnglish(context)) enRes else arRes, *formatArgs)
}
