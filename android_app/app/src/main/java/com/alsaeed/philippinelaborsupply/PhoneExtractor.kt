package com.alsaeed.philippinelaborsupply

import org.json.JSONArray
import org.json.JSONObject

/**
 * Deterministic local phone-number extraction for notifications and details.
 * Mirrors src/core/phone_extract.py and notification_bell.js so the web bell and
 * native Android notifications expose the same copy/call actions.
 */
object PhoneExtractor {

    private val PHONE_LABEL_RE = Regex(
        "(?:phone|mobile|telephone|whatsapp|contact\\s*number|\\btel\\b|\\bcell\\b|" +
            "جوال|موبايل|موبيل|هاتف|تليفون|تلفون|واتساب)",
        RegexOption.IGNORE_CASE
    )
    private val CANDIDATE_RE = Regex("(?:\\+|00)?\\d(?:[\\s().\\-]{0,2}\\d){6,14}(?!\\d)")
    private val STRICT_MOBILE_RE = Regex(
        "(?<!\\d)(?:(?:\\+|00)966[\\s\\-]?5|05)[\\s\\-]?\\d(?:[\\s\\-]?\\d){7}(?!\\d)"
    )
    private val FLOAT_SUFFIX_RE = Regex("(?<=\\d)\\.0(?!\\d)")
    private val DATE_TOKEN_RE = Regex(
        "^\\d{4}[-/.]\\d{1,2}[-/.]\\d{1,2}$|^\\d{1,2}[-/.]\\d{1,2}[-/.]\\d{2,4}$"
    )
    private val DIACRITICS_RE = Regex("[\\u064B-\\u065F\\u0670\\u0640]")

    fun normalizeDigits(value: String?): String {
        if (value.isNullOrEmpty()) return ""
        val out = StringBuilder(value.length)
        for (ch in value) {
            val mapped = when (ch) {
                in '٠'..'٩' -> ('0'.code + (ch.code - '٠'.code)).toChar()
                in '۰'..'۹' -> ('0'.code + (ch.code - '۰'.code)).toChar()
                else -> ch
            }
            out.append(mapped)
        }
        return out.toString()
    }

    private fun normalizeLabel(value: String?): String {
        var s = normalizeDigits(value).lowercase()
        s = s.replace('أ', 'ا')
            .replace('إ', 'ا')
            .replace('آ', 'ا')
            .replace('ة', 'ه')
            .replace('ى', 'ي')
        return s.replace(DIACRITICS_RE, "")
    }

    fun hasPhoneLabel(value: String?): Boolean {
        val raw = value?.trim().orEmpty()
        if (raw.isEmpty()) return false
        return PHONE_LABEL_RE.containsMatchIn(raw) || PHONE_LABEL_RE.containsMatchIn(normalizeLabel(raw))
    }

    /** Extract and normalize the first valid phone number from a text fragment. */
    fun cleanCandidate(raw: String?): String {
        val normalized = normalizeDigits(raw)
        if (normalized.isBlank()) return ""
        // Spreadsheet cells sometimes expose numeric mobile values as "050... .0".
        val text = normalized.replace(FLOAT_SUFFIX_RE, "")
        for (match in CANDIDATE_RE.findAll(text)) {
            val token = match.value.trim()
            if (DATE_TOKEN_RE.matches(token)) continue
            val digits = token.filter { it in '0'..'9' }
            if (digits.length !in 7..17) continue
            if (digits.all { it == '0' }) continue
            if (token.startsWith("+") || digits.startsWith("00")) {
                val rest = if (digits.startsWith("00")) digits.substring(2) else digits
                if (rest.length !in 7..15) continue
                return "+$rest"
            }
            if (digits.length > 15) continue
            // Leading zero lost by a numeric spreadsheet cell (Saudi 5XXXXXXXX).
            if (digits.length == 9 && digits.startsWith("5")) return "0$digits"
            return digits
        }
        return ""
    }

    private fun extractFromLabeledTexts(texts: List<String?>): String {
        for (text in texts) {
            val raw = text.orEmpty()
            if (raw.isBlank()) continue
            for (line in raw.lines()) {
                if (line.contains("📱") || hasPhoneLabel(line)) {
                    val phone = extractStrictFromText(line).ifEmpty { cleanCandidate(line) }
                    if (phone.isNotEmpty()) return phone
                }
            }
        }
        return ""
    }

    private fun extractStrictFromText(text: String?): String {
        val normalized = normalizeDigits(text)
        if (normalized.isBlank()) return ""
        for (match in STRICT_MOBILE_RE.findAll(normalized)) {
            val phone = cleanCandidate(match.value)
            if (phone.isNotEmpty()) return phone
        }
        return ""
    }

    private fun extractStrictFromTexts(texts: List<String?>): String {
        for (text in texts) {
            val phone = extractStrictFromText(text)
            if (phone.isNotEmpty()) return phone
        }
        return ""
    }

    fun extractFromTexts(texts: List<String?>): String {
        val labeled = extractFromLabeledTexts(texts)
        if (labeled.isNotEmpty()) return labeled
        return extractStrictFromTexts(texts)
    }

    private fun extractFromDetails(details: JSONArray?): String {
        if (details == null) return ""
        for (i in 0 until details.length()) {
            val cell = details.optJSONObject(i)
            if (cell != null) {
                val label = cell.optString("label", "")
                val labelEn = cell.optString("label_en", "")
                if (hasPhoneLabel(label) || hasPhoneLabel(labelEn)) {
                    val phone = cleanCandidate(cell.optString("value", ""))
                        .ifEmpty { cleanCandidate(cell.optString("value_en", "")) }
                    if (phone.isNotEmpty()) return phone
                }
                continue
            }
            val arr = details.optJSONArray(i)
            if (arr != null && arr.length() >= 2) {
                val label = arr.optString(0, "")
                if (hasPhoneLabel(label)) {
                    val phone = cleanCandidate(arr.optString(1, ""))
                    if (phone.isNotEmpty()) return phone
                }
            }
        }
        return ""
    }

    private fun extractFromDetailObject(details: JSONObject?): String {
        if (details == null) return ""
        val keys = details.keys()
        while (keys.hasNext()) {
            val key = keys.next()
            if (hasPhoneLabel(key)) {
                val phone = cleanCandidate(details.optString(key, ""))
                if (phone.isNotEmpty()) return phone
            }
        }
        return ""
    }

    fun extractFromItem(item: JSONObject?): String {
        if (item == null) return ""
        val explicit = cleanCandidate(item.optString("phone", ""))
        if (explicit.isNotEmpty()) return explicit
        val texts = listOf(
            item.optString("body", ""),
            item.optString("body_en", ""),
            item.optString("msg", ""),
            item.optString("msg_en", ""),
            item.optString("title", ""),
            item.optString("title_en", "")
        )
        val labeled = extractFromLabeledTexts(texts)
        if (labeled.isNotEmpty()) return labeled
        val fromDetails = extractFromDetails(item.optJSONArray("details"))
        if (fromDetails.isNotEmpty()) return fromDetails
        val fromDetailObject = extractFromDetailObject(item.optJSONObject("details"))
        if (fromDetailObject.isNotEmpty()) return fromDetailObject
        return extractStrictFromTexts(texts)
    }
}
