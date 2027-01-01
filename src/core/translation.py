# src/core/translation.py
import re
import io
import streamlit as st
import hashlib

try:
    import pdfplumber
    from deep_translator import GoogleTranslator
    HAS_DEPS = True
except ImportError:
    HAS_DEPS = False

class TranslationManager:
    # Use class-level cache to persist across re-initializations
    _google_cache = {}

    def __init__(self):

        # -------------------------
        # Jobs / Professions
        # -------------------------
        self.dictionary = {
            # Core Jobs
            "باريستا": "Barista",
            "طباخ": "Cook",
            "شيف": "Chef",
            "حلا": ["Pastry", "Dessert"],
            "حلويات": ["Pastry", "Dessert", "Sweets"],
            "نادل": ["Waiter", "Male"],
            "نادلة": ["Waitress", "Female"],
            "سائق": "Driver",
            "سائق نقل ثقيل": "Heavy Truck Driver",
            "سائق النقل الثقيل": "Heavy Truck Driver",
            "نقل ثقيل": "Heavy Transport",
            "ممرض": "Nurse",
            "ممرضة": "Nurse",
            "طبيب": "Doctor",
            "نظافة": "Cleaner",
            "بائع": "Sales",
            "بائع زهور": "Florist",
            "بائع ورد": "Florist",
            "منسق": "Coordinator",
            "منسق زهور": "Florist",
            "منسق ورد": "Florist",
            "زهور": ["Florist", "Flowers"],
            "ورد": ["Florist", "Flowers"],
            "عامل نظافة": "Cleaner",
            "عاملة نظافة": "Cleaner",

            # Beauty / Salon
            "بدكير": ["Pedicure", "Nail"],
            "منكير": ["Manicure", "Nail"],
            "حلاق": "Barber",
            "حلاقة": "Barber",
            "كوافير": ["Hairdresser", "Hair Stylist"],
            "كوافيرة": ["Hairdresser", "Hair Stylist"],
            "مصفف": ["Hairdresser", "Hair Stylist", "Stylist"],
            "مصففة": ["Hairdresser", "Hair Stylist", "Stylist"],
            "مصفف شعر": ["Hairdresser", "Hair Stylist"],
            "مصففة شعر": ["Hairdresser", "Hair Stylist"],
            "تجميل": ["Beauty", "Beautician", "Salon"],
            "صالون": ["Salon", "Beauty"],
            "بشرة": "Skin",
            "بروتين": "Protein",
            "شعر": "Hair",
            "مساج": ["Massage", "Therapist"],

            # Office / Technical
            "سكرتيرة": "Secretary",
            "كاميرا": "Camera",
            "كاميرات": "Camera",
            "مبرمج": "Programmer",
            "مهندس": "Engineer",
            "فني": "Technician",
            "مطعم": "Restaurant",
            "ايطالي": "Italian",
            "مكتب": "Office",
            "مكتبيه": "Office",
            "اعمال": "Work",
            "ppf": ["PPF", "Installer"],

            # Domestic Workers
            "خادمة": ["Housemaid", "Domestic"],
            "عاملة": ["Housemaid", "Domestic", "Worker"],
            "شغالة": ["Housemaid", "Domestic"],
            "منزلية": "Domestic",

            # -------------------------
            # Nationalities
            # -------------------------
            "فلبيني": "Filipino",
            "فلبينية": "Filipino",
            "هندي": "Indian",
            "هندية": "Indian",
            "باكستاني": "Pakistani",
            "باكستانية": "Pakistani",
            "بنجلاديشي": "Bangladeshi",
            "بنجالية": "Bangladeshi",
            "بنقالي": "Bangladeshi",
            "بنحلاديش": "Bangladesh",
            "مصري": "Egyptian",
            "مصرية": "Egyptian",
            "نيبالي": "Nepali",
            "نيبالية": "Nepali",
            "سيريلانكي": "Sri Lankan",
            "سيريلانكية": "Sri Lankan",
            "سيرلانكي": "Sri Lankan",
            "كيني": "Kenyan",
            "كينية": "Kenyan",
            "اوغندي": "Ugandan",
            "اوغندية": "Ugandan",
            "اثيوبي": "Ethiopian",
            "اثيوبية": "Ethiopian",
            "اندونيسي": ["Indonesian", "Indonesia"],
            "اندونيسية": ["Indonesian", "Indonesia"],
            "اندونيسيا": "Indonesia",
            "اندونيسا": "Indonesia",
            "اندونيسيه": ["Indonesian", "Indonesia"],
            "مغربي": "Moroccan",
            "مغربية": "Moroccan",
            "سوداني": "Sudanese",
            "سودانية": "Sudanese",
            "يمني": "Yemeni",
            "يمنية": "Yemeni",
            "رواندي": ["Rwandan", "Rwanda"],
            "رواندية": ["Rwandan", "Rwanda"],
            "روندي": ["Rwandan", "Rwanda"],
            "روندية": ["Rwandan", "Rwanda"],
            "رواندا": ["Rwanda", "Rwandan"],
            "روندا": ["Rwanda", "Rwandan"],
            "افغاني": ["Afghan", "Afghanistan"],
            "افغانية": ["Afghan", "Afghanistan"],
            "افغانستان": "Afghanistan",
            "افغان": ["Afghan", "Afghanistan"],
            "نيجيري": ["Nigerian", "Nigeria"],
            "نيجيرية": ["Nigerian", "Nigeria"],
            "نيجري": ["Nigerian", "Nigeria"],
            "نيجرية": ["Nigerian", "Nigeria"],
            "نيجريا": "Nigeria",
            "نيجيريا": "Nigeria",
            "غاني": "Ghanaian",
            "غانية": "Ghanaian",
            "سنغالي": "Senegalese",
            "سنغالية": "Senegalese",
            "تونسي": "Tunisian",
            "تونسية": "Tunisian",
            "تنزاني": "Tanzanian",
            "تنزانية": "Tanzanian",
            "كينيا": "Kenya",
            "اوغندا": "Uganda",
            "اثيوبيا": "Ethiopia",

            # Africa Continent Mapping
            "افريقي": [
                "Nigeria", "Kenya", "Ghana", "Ethiopia",
                "Senegal", "Sudan", "Morocco", "Tunisia",
                "Tanzania", "Uganda", "Somalia",
                "Eritrea", "Rwanda", "Burundi", "African"
            ],

            # -------------------------
            # Saudi Cities
            # -------------------------
            "الرياض": "Riyadh",
            "جدة": "Jeddah",
            "مكة": "Makkah",
            "مكه": "Makkah",
            "المدينة": "Madinah",
            "الشرقية": ["Eastern", "Dammam", "Khobar", "Dhahran", "Qatif", "Saihat", "Tarout", "Anak", "Safwa", "Jubail", "Al-Ahsa", "Hofuf", "Al Mubarraz", "Hafar Al-Batin", "Khafji", "Nairyah", "Abqaiq", "Ras Tanura", "Qaryat Al Ulya"],
            "الدمام": "Dammam",
            "الخبر": "Khobar",
            "الظهران": "Dhahran",
            "الاحساء": "Al-Ahsa",
            "الهفوف": "Hofuf",
            "الجبيل": "Jubail",
            "القطيف": "Qatif",
            "حفر الباطن": "Hafar Al-Batin",
            "الخفجي": "Khafji",
            "سيهات": "Saihat",
            "بقيق": "Abqaiq",
            "بريدة": ["Buraydah", "Qassim"],
            "عنيزة": ["Unaizah", "Qassim"],
            "الرس": ["Ar Rass", "Qassim"],
            "حائل": "Hail",
            "تبوك": "Tabuk",
            "أبها": "Abha",
            "خميس مشيط": "Khamis Mushait",
            "جيزان": "Jizan",
            "نجران": "Najran",
            "الباحة": "Al Bahah",
            "سكاكا": "Sakaka",
            "عرعر": "Arar",
            "القريات": "Al Qurayyat",
            "ينبع": "Yanbu",
            "الطائف": "Taif",
            "الخرج": ["Al Kharj", "Al-Kharj", "Central", "Alkharj", "Kharj"],
            "الدوادمي": ["Al-Duwadmi", "Duwadmi"],
            "المجمعة": ["Al Majma'ah", "Majmaah"],
            "الزلفي": ["Zulfi", "Az Zulfi"],
            "وادي الدواسر": ["Wadi ad-Dawasir", "Wadi Aldawasir"],
            "شرورة": "Sharurah",
            "صبيا": "Sabya",
            "بيشة": "Bisha",
            "محايل عسير": "Mahayil",
            "القنفذة": "Al Qunfudhah",
            "الليث": "Al Lith",
            "رابغ": "Rabigh",
            "عفيف": "Afif",
            "الدلم": "Al Dilam",
            "شقراء": "Shaqra",
            "ليلى": "Layla",
            "الحريق": "Al Hariq",
            "القويعية": "Quwayiyah",
            "خليص": "Khulais",
            "الكامل": "Al Kamil",
            "بدر": "Badr",
            "خيبر": "Khaybar",
            "العلا": "Al Ula",
            "الحناكية": "Al Hinakiyah",
            "النماص": "Al Namas",
            "تنومة": "Tanomah",
            "بارق": "Bariq",
            "المجاردة": "Al Majardah",
            "سراة عبيدة": "Sarat Abidah",
            "رجال ألمع": "Rijal Alma",
            "أحد رفيدة": "Ahad Rafidah",
            "ظهران الجنوب": "Dhahran Al Janub",
            "طريب": "Tarib",
            "أبو عريش": "Abu Arish",
            "صامطة": "Samtah",
            "الدرب": "Al Darb",
            "فيفاء": "Faifa",
            "ضمد": "Damad",
            "العارضة": "Al Ardah",
            "المخواة": "Almikhwah",
            "بلجرشي": "Baljurashi",
            "تيماء": "Tayma",
            "ضباء": "Duba",
            "الوجه": "Al Wajh",
            "أملج": "Umluj",
            "حقل": "Haql",
            "رفحاء": "Rafha",
            "طريف": "Turaif",
            "دومة الجندل": "Dumat Al-Jandal",
            "طبرجل": "Tubarjal",
            "سيهات": "Saihat",
            "تاروت": "Tarout",
            "عنك": "Anak",
            "صفوى": "Safwa",
            "المبرز": "Al Mubarraz",
            "النعيرية": "Nairyah",
            "بقيق": "Abqaiq",
            "رأس تنورة": "Ras Tanura",
            "قرية العليا": "Qaryat Al Ulya",
            "عسير": ["Asir", "Abha", "Khamis Mushait", "Bisha", "Mahayil", "Al Namas", "Tanomah", "Bariq", "Al Majardah", "Sarat Abidah", "Rijal Alma", "Ahad Rafidah", "Dhahran Al Janub", "Tarib"],
            "الجنوب": ["South", "Jizan", "Sabya", "Abu Arish", "Samtah", "Al Darb", "Faifa", "Damad", "Al Ardah", "Najran", "Sharurah", "Al Bahah", "Almikhwah", "Baljurashi", "Al Qunfudhah", "Abha", "Khamis Mushait"],
            "الشمال": ["North", "Tabuk", "Tayma", "Duba", "Al Wajh", "Umluj", "Haql", "Arar", "Rafha", "Turaif", "Sakaka", "Dumat Al-Jandal", "Al Qurayyat", "Tubarjal"],
            "المنطقة الشمالية": ["North", "Tabuk", "Arar", "Sakaka", "Turaif", "Rafha"],
            "المنطقة الشرقية": ["Eastern", "Dammam", "Khobar", "Jubail", "Al-Ahsa", "Dhahran", "Qatif", "Hafar Al-Batin"],
            "منطقة عسير": ["Asir", "Abha", "Khamis Mushait", "Bisha", "Mahayil", "Al Namas", "Tanomah"],
            "المنطقة الجنوبية": ["South", "Jizan", "Najran", "Asir", "Abha", "Jazan", "Sabya", "Abu Arish"],
            "المنطقة الوسطى": ["Central", "Riyadh", "Al-Kharj", "Al Kharj", "Al Majma'ah", "Zulfi", "Wadi ad-Dawasir"],
            "المنطقة الغربية": ["Western", "Jeddah", "Makkah", "Madinah", "Taif", "Yanbu", "Rabigh", "Al Lith", "Al Qunfudhah"],
            "الوسطى": ["Central", "Riyadh", "Al-Kharj", "Al Kharj", "Al Majma'ah", "Zulfi"],
            "القصيم": ["Qassim", "Buraydah", "Unaizah", "Ar Rass", "Al Qassim", "AL QASSIM", "Qassim Region"],
            "منطقة القصيم": ["Qassim", "Buraydah", "Unaizah", "Ar Rass"],
            "الغربية": ["Western", "Jeddah", "Makkah", "Madinah", "Taif", "Yanbu", "Rabigh", "Al Lith", "Al Qunfudhah"],
            "نجد": ["Central", "Riyadh", "Qassim", "Hail"],
            "الحجاز": ["Western", "Jeddah", "Makkah", "Madinah", "Taif"],

            # -------------------------
            # Gender
            # -------------------------
            "بنت": "Female",
            "سيدة": "Female",
            "امرأة": "Female",
            "انثى": "Female",
            "ولد": "Male",
            "رجل": "Male",
            "ذكر": "Male",
            "جاهز": "Ready",
            "فورا": "Immediately",
            "فوراَ": "Immediately",
            "نعم": "Yes",
            "لا": "No",
            "نعم | Yes": "Yes",
            "لا | No": "No",
            "هروب": "Absconding",
            "مدة الهروب": "Absconding Duration",
            "بلاغ": "Report",
            "سنة": "Year",
            "شهر": "Month",
            "يوم": "Day",
            "سنتين": "2 Years",
            "شهرين": "2 Months",
            "يومين": "2 Days",
            "منذ": "Since",
            "لا يوجد": "None",
            "بلاغ هروب": "Absconding Report",
        }

    # ---------------------------------
    # Normalization
    # ---------------------------------
    def normalize_text(self, text):
        if not text:
            return ""

        text = str(text).lower().strip()

        # Remove Arabic definite article
        if text.startswith("ال") and len(text) > 4:
            text = text[2:]

        # Normalize Arabic letters
        text = (
            text.replace("أ", "ا")
                .replace("إ", "ا")
                .replace("آ", "ا")
                .replace("ة", "ه")
                .replace("ى", "ي")
        )

        return text

    # ---------------------------------
    # Translation
    # ---------------------------------
    def translate_word(self, word):
        norm_word = self.normalize_text(word)
        for k, v in self.dictionary.items():
            if self.normalize_text(k) == norm_word:
                return v
        return word

    def _is_arabic(self, text):
        """Check if text contains Arabic characters."""
        return bool(re.search(r'[\u0600-\u06FF]', str(text)))

    def _google_translate_fallback(self, word):
        """Use Google Translate as fallback for words not in local dictionary."""
        if not HAS_DEPS:
            return None
        if not self._is_arabic(word):
            return None
        
        word_str = str(word).strip()
        if not re.search(r'[a-zA-Z\u0600-\u06FF]', word_str) or re.match(r'^[\+\d\s\-\(\)\./:,#%*!=@&]+$', word_str):
            return None
            
        # Check cache first
        cache_key = word_str.lower()
        if cache_key in TranslationManager._google_cache:
            cached_val = TranslationManager._google_cache[cache_key]
            if not any(err in str(cached_val).lower() for err in ["error 500", "server error", "that's an error", "that’s an error", "translation error", "<html"]):
                return cached_val
        
        try:
            from src.core.file_translator import TranslationService
            svc = TranslationService(source_lang='ar', target_lang='en')
            result = svc.translate_text(word_str)
            if result and result.lower() != word_str.lower():
                if not any(err in str(result).lower() for err in ["error 500", "server error", "that's an error", "that’s an error", "translation error", "<html"]):
                    TranslationManager._google_cache[cache_key] = result
                    return result
        except Exception:
            pass
        return None

    # ---------------------------------
    # Query Analyzer
    # ---------------------------------
    # English nationality values (lowercase) — أي كلمة تترجم لواحدة منها
    # تُعتبر جنسية وتُدمج مع باقي الجنسيات في bundle واحد (OR بدل AND)
    NATIONALITY_EN = {
        "filipino", "philippine", "philippines",
        "indian", "india",
        "pakistani", "pakistan",
        "bangladeshi", "bangladesh",
        "egyptian", "egypt",
        "nepali", "nepalese", "nepal",
        "sri lankan", "sri lanka",
        "kenyan", "kenya",
        "ugandan", "uganda",
        "ethiopian", "ethiopia",
        "indonesian", "indonesia",
        "moroccan", "morocco",
        "sudanese", "sudan",
        "yemeni", "yemen",
        "rwandan", "rwanda",
        "afghan", "afghanistan",
        "nigerian", "nigeria",
        "ghanaian", "ghana",
        "senegalese", "senegal",
        "tunisian", "tunisia",
        "tanzanian", "tanzania",
        "somalian", "somalia", "somali",
        "eritrean", "eritrea",
        "burundian", "burundi",
        "african",
    }
    GENDER_EN = {"male", "female"}

    def _normalize_query_word(self, word):
        """Helper to normalize a single word for matching"""
        return self.normalize_text(word)

    def _bundle_category(self, bundle):
        """تصنيف الـ bundle: nationality / gender / other — للدمج بمنطق OR."""
        for term in bundle:
            t = str(term).strip().lower()
            if t in self.NATIONALITY_EN or t in self.GENDER_EN:
                return "nationality" if t in self.NATIONALITY_EN else "gender"
            # تحقق عربي: هل الكلمة الأصلية (أول عنصر) جنسية؟
            nt = self.normalize_text(str(term))
            for k, v in self.dictionary.items():
                vals = v if isinstance(v, list) else [v]
                if any(str(x).strip().lower() in self.NATIONALITY_EN for x in vals):
                    if self.normalize_text(k) == nt:
                        return "nationality"
                if any(str(x).strip().lower() in self.GENDER_EN for x in vals):
                    if self.normalize_text(k) == nt:
                        return "gender"
        return "other"

    def _merge_or_bundles(self, bundle_list):
        """دمج bundles الجنسيات المتعددة في bundle واحد (OR):
        'فلبيني نيبالي هندي' كانت 3 bundles تتطلب AND (مستحيل — الصف جنسية
        واحدة) فتصبح bundle واحد يقبل أياً منها. نفس الشيء للجنس."""
        if len(bundle_list) <= 1:
            return bundle_list
        cats = [self._bundle_category(b) for b in bundle_list]
        if cats.count("nationality") <= 1 and cats.count("gender") <= 1:
            return bundle_list
        merged_nat = set()
        merged_gen = set()
        others = []
        for b, c in zip(bundle_list, cats):
            if c == "nationality":
                merged_nat.update(b)
            elif c == "gender":
                merged_gen.update(b)
            else:
                others.append(b)
        out = list(others)
        if merged_nat:
            out.append(sorted(merged_nat))
        if merged_gen:
            out.append(sorted(merged_gen))
        return out

    def analyze_query(self, query):
        clean_query = re.sub(
            r'[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\u061c]', '', str(query or '')
        ).replace('\u00a0', ' ').lower().strip()
        ignore_words = ["جميع", "كل", "دول", "دولة", "قارة", "قاره"]
        bundle_list = []

        # --- Step 0: Extract Compound Phrases FIRST ---
        # Sort keys by length (longest first) to catch "مصفف شعر" before "مصفف"
        compound_keys = sorted([k for k in self.dictionary.keys() if len(k.split()) > 1], key=len, reverse=True)
        
        remaining_query = clean_query
        for ck in compound_keys:
            if ck in remaining_query:
                # Found a compound phrase!
                trans = self.dictionary[ck]
                synonyms = {ck}
                if isinstance(trans, list):
                    for t in trans: synonyms.add(t)
                else:
                    synonyms.add(trans)
                
                bundle_list.append(list(synonyms))
                # Remove from remaining query to avoid double matching
                remaining_query = remaining_query.replace(ck, "").strip()

        # --- Step 1: Split and translate remaining words ---
        words = re.split(r'[\s,،/\\|&+]+', remaining_query)

        for word in words:
            if not word or word in ignore_words or len(word) < 2:
                continue

            # تنظيف أدوات العطف الملتصقة: "ونيبالي" → "نيبالي"، "وهندي" → "هندي"
            # (المستخدم يكتب "فلبيني ونيبالي وهندي" أو "فلبيني و نيبالي و هندي")
            if len(word) > 3 and word[0] in ("و", "وَ"):
                cand = word[1:]
                try:
                    if self.translate_word(cand) != cand:
                        word = cand
                except Exception:
                    pass
            if word in ignore_words or len(word) < 2:
                continue
            
            # Use a Set to avoid duplicates
            synonyms = {word}
            
            # 1. Direct translation from local dictionary
            trans = self.translate_word(word)
            found_local = False
            
            if isinstance(trans, list):
                for t in trans: synonyms.add(t)
                found_local = True
            elif trans and trans.lower() != word.lower():
                synonyms.add(trans)
                found_local = True
                
            # 2. Google Translate fallback for Arabic words NOT found locally
            if not found_local and self._is_arabic(word):
                google_result = self._google_translate_fallback(word)
                if google_result:
                    synonyms.add(google_result)

            bundle_list.append(list(synonyms))

        # 3. Final Fallback: If nothing matched and query is Arabic, try full Google translate
        if not bundle_list and self._is_arabic(clean_query):
            full_google = self._google_translate_fallback(clean_query)
            if full_google:
                bundle_list.append([clean_query, full_google])

        # 4. دمج الجنسيات/الأجناس المتعددة في bundle واحد (OR):
        # 'شيف حلويات ذكر فلبيني نيبالي هندي' → يقبل أي جنسية من الثلاث
        bundle_list = self._merge_or_bundles(bundle_list)

        return bundle_list

    # ---------------------------------
    # PDF FEATURES
    # ---------------------------------
    def extract_text_from_pdf(self, file_bytes):
        if not HAS_DEPS:
            return "Error: Libraries (pdfplumber) not installed."

        text = ""
        try:
            with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
                for page in pdf.pages:
                    page_text = page.extract_text()
                    if page_text:
                        text += page_text + "\n"
        except Exception as e:
            return f"Error reading PDF: {str(e)}"

        return text

    def translate_full_text(self, text, target_lang='ar'):
        if not HAS_DEPS:
            return text # Graceful fallback to original text
        if not text:
            return ""

        text_str = str(text).strip()
        if not text_str:
            return ""

        # Check if text contains no letters (pure digits, phone numbers, dates, times, symbols)
        if not re.search(r'[a-zA-Z\u0600-\u06FF]', text_str) or re.match(r'^[\+\d\s\-\(\)\./:,#%*!=@&]+$', text_str):
            return text_str

        # If text is already an error signature, return original without re-translating
        if any(err in text_str.lower() for err in ["error 500", "server error", "that's an error", "that’s an error", "translation error"]):
            return text_str

        # Global Cache check
        cache_key = f"{target_lang}_{hashlib.md5(text_str.encode()).hexdigest()}"
        if 'translation_cache' not in st.session_state:
            st.session_state.translation_cache = {}
        
        if cache_key in st.session_state.translation_cache:
            cached_val = st.session_state.translation_cache[cache_key]
            if not any(err in str(cached_val).lower() for err in ["error 500", "server error", "that's an error", "that’s an error", "translation error", "<html"]):
                return cached_val

        # Explicit Exceptions (Do not translate to Arabic, keep strictly in English)
        if target_lang == 'ar':
            lower_val = text_str.lower()
            if any(kw in lower_val for kw in ["aamal", "lebar", "labor"]):
                st.session_state.translation_cache[cache_key] = text_str
                return text_str

        try:
            from src.core.file_translator import TranslationService
            svc = TranslationService(source_lang='auto', target_lang=target_lang)
            translated_text = svc.translate_text(text_str)
            translated_text = translated_text.strip() if translated_text else ""
            if not translated_text:
                return text_str

            # Save to session cache
            st.session_state.translation_cache[cache_key] = translated_text
            return translated_text

        except Exception:
            return text_str

    def translate_ui_value(self, val, target_lang='ar'):
        """Bidirectional UI value translation using dictionaries and heuristics."""
        if not val: return val
        s = str(val).strip().lower()
        
        # Dictionary for English -> Arabic
        en_to_ar = {
            "pastry chef": "شيف حلويات",
            "male": "ذكر",
            "female": "أنثى",
            "yes": "نعم",
            "no": "لا",
            "waiter": "نادل",
            "waitress": "نادلة",
            "barista": "باريستا",
            "cleaner": "عامل نظافة",
            "cook": "طباخ",
            "chef": "شيف",
            "nurse": "ممرضة",
            "doctor": "طبيب",
            "driver": "سائق",
            "heavy truck driver": "سائق نقل ثقيل",
            "heavy transport": "نقل ثقيل",
            "yes | yes": "نعم | نعم",
            "no | no": "لا | لا",
            "tabuk": "تبوك",
            "riyadh": "الرياض",
            "jeddah": "جدة",
            "dammam": "الدمام",
            "madinah": "المدينة المنورة",
            "filipino": "فلبيني",
            "indian": "هندي",
            "bangladeshi": "بنجلاديشي",
            "nepali": "نيبالي",
            "pakistani": "باكستاني"
        }

        if target_lang == 'ar':
            # 1. Exact dictionary check (kept for legacy single-value mappings)
            if s in en_to_ar: return en_to_ar[s]

            # 2. Shared local Arabic localization: cleans bilingual/mixed values
            #    ("Female | نساء" -> "نساء") and translates known English.
            try:
                try:
                    from src.core.arabic_l10n import to_arabic_value
                except ImportError:
                    from core.arabic_l10n import to_arabic_value
                localized = to_arabic_value(val)
                if isinstance(localized, str) and localized:
                    if localized != val or self._is_arabic(val):
                        return localized
            except Exception:
                pass

            # 3. Check if it's already Arabic - if so, preserve it!
            if self._is_arabic(val): return val

            # 4. Heuristic for "City | City" or "Category | Gender"
            if '|' in val:
                parts = [self.translate_ui_value(p.strip(), 'ar') for p in val.split('|')]
                return " | ".join(parts)

            return val
        else:
            # Arabic to English
            # SPECIAL: If we want EN but it was originally AR, only translate if it's not a location or if needed.
            # But here we don't know the field. the caller (app.py) will handle the location exception.
            for k, v in self.dictionary.items():
                if k.strip().lower() == s:
                    return v[0] if isinstance(v, list) else v
            return val

AR_TO_EN = {
    "بدكير": ["Manicure", "Nail Technician"],
    "منكير": ["Pedicure", "Nail Technician"],
    "بدكير منكير": ["Manicure", "Pedicure", "Nail Technician"],
    "مصففة شعر": ["Hair Stylist", "Hairdresser"],
    "تنظيف بشرة": ["Skin Care", "Facial Specialist"],
    "خادمة منزلية": ["Housemaid", "Domestic Worker"],
    "عاملة منزلية": ["Domestic Worker"],
    "شيف حلويات": ["Pastry Chef", "Dessert Chef"],
    "نادلة": ["Waitress"],
    "نادل": ["Waiter"],
    "باريستا": ["Barista"],
    "افريقي": ["Nigeria", "Kenya", "Ghana", "Ethiopia", "Sudan", "Morocco", "Tunisia", "Senegal"],
    "افريقية": ["Nigeria", "Kenya", "Ghana", "Ethiopia", "Sudan", "Morocco", "Tunisia", "Senegal"],
    "لا توجد خبرة": "No experience",
    "خبرة": "Experience",
}
