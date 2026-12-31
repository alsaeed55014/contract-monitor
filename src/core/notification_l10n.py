# -*- coding: utf-8 -*-
"""Shared bilingual (Arabic / English) notification helpers.

The web app and the Android snapshot builder both produce notification payloads.
This module keeps the Arabic payloads intact while generating fully-English
counterparts (labels AND data values such as nationality, job, city, religion,
category, experience, contract type, ...).

It intentionally avoids network calls: it reuses the local TranslationManager
dictionary and adds explicit notification-specific mappings plus a safe
transliteration fallback so English notifications never contain Arabic script.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any, Dict, List, Tuple

try:
    from src.core.arabic_l10n import (
        to_arabic_label as _to_arabic_label,
        to_arabic_value as _to_arabic_value,
    )
except ImportError:
    from core.arabic_l10n import (
        to_arabic_label as _to_arabic_label,
        to_arabic_value as _to_arabic_value,
    )

try:
    from src.core.phone_extract import has_phone_label as _has_phone_label
except ImportError:
    from core.phone_extract import has_phone_label as _has_phone_label

TITLE_WORKER_AR = "🆕 تسجيل عامل جديد"
TITLE_WORKER_EN = "🆕 New Worker Registered"
TITLE_CUSTOMER_AR = "🔔 طلب عميل جديد"
TITLE_CUSTOMER_EN = "🔔 New Customer Request"

_ARABIC_RANGE_RE = re.compile(
    r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]"
)
_ARABIC_LETTERS_RE = re.compile(
    r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]+"
)
_DIACRITICS_RE = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED]")

_DIGITS_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

# Explicit notification-specific English mappings. These take precedence over
# the generic TranslationManager dictionary (and fill its gaps).
_EXPLICIT_EN: Dict[str, str] = {
    # -------------------- Religion --------------------
    "مسلم": "Muslim",
    "مسلمة": "Muslim",
    "مسلمين": "Muslims",
    "مسلمات": "Muslims",
    "مسيحي": "Christian",
    "مسيحية": "Christian",
    "مسيحيين": "Christians",
    "مسيحيات": "Christians",
    "هندوسي": "Hindu",
    "هندوسية": "Hindu",
    "هندوس": "Hindu",
    "بوذي": "Buddhist",
    "بوذية": "Buddhist",
    "بوذيين": "Buddhists",
    "كاثوليكي": "Catholic",
    "كاثوليكية": "Catholic",
    "كاثوليك": "Catholic",
    "بروتستانتي": "Protestant",
    "بروتستانتية": "Protestant",
    "بروتستانت": "Protestant",
    "أرثوذكسي": "Orthodox",
    "ارثوذكسي": "Orthodox",
    "يهودي": "Jewish",
    "سيخي": "Sikh",
    "أخرى": "Other",
    "اخرى": "Other",
    "آخر": "Other",
    "اخر": "Other",
    "غير ذلك": "Other",
    "ديانات أخرى": "Other Religions",
    "لا دين": "No Religion",
    # -------------------- Gender / Category --------------------
    "رجال": "Men",
    "الرجال": "Men",
    "نساء": "Women",
    "النساء": "Women",
    "ذكر": "Male",
    "أنثى": "Female",
    "انثى": "Female",
    "ذكور": "Males",
    "إناث": "Females",
    "اناث": "Females",
    "رجل": "Man",
    "امرأة": "Woman",
    "بنت": "Female",
    "ولد": "Male",
    "رجالي": "Male",
    "نسائي": "Female",
    "رجال ونساء": "Men & Women",
    "نساء ورجال": "Men & Women",
    "الجنسين": "Both Genders",
    "كلا الجنسين": "Both Genders",
    "ذكور وإناث": "Males & Females",
    "ذكور و اناث": "Males & Females",
    "عامل": "Worker",
    "عاملة": "Female Worker",
    "عمال": "Workers",
    "عاملات": "Female Workers",
    "فئة": "Category",
    "الفئة": "Category",
    # -------------------- Experience --------------------
    "لا توجد خبرة": "No experience",
    "لا يوجد خبرة": "No experience",
    "بدون خبرة": "No experience",
    "لا خبرة": "No experience",
    "غير مطلوب": "Not required",
    "غير مطلوبه": "Not required",
    "لا يشترط": "Not required",
    "لا يشترط الخبرة": "No experience required",
    "خبرة": "Experience",
    "خبره": "Experience",
    "لديه خبرة": "Has experience",
    "ذو خبرة": "Experienced",
    "ذو خبره": "Experienced",
    "خبرة جيدة": "Good experience",
    "خبرة ممتازة": "Excellent experience",
    "خبرة طويلة": "Long experience",
    "خبرة سابقة": "Previous experience",
    "مبتدئ": "Beginner",
    "مبتدئه": "Beginner",
    "متوسط": "Intermediate",
    "متقدم": "Advanced",
    "ممتاز": "Excellent",
    "جيد": "Good",
    "جيدة": "Good",
    "ضعيف": "Poor",
    "مقبول": "Fair",
    # -------------------- Contract / Duration --------------------
    "سنة": "1 Year",
    "سنه": "1 Year",
    "عام": "1 Year",
    "سنة واحدة": "1 Year",
    "سنه واحده": "1 Year",
    "سنتين": "2 Years",
    "عامين": "2 Years",
    "عامان": "2 Years",
    "سنتان": "2 Years",
    "سنة ونصف": "1.5 Years",
    "سنتين ونصف": "2.5 Years",
    "ثلاث سنوات": "3 Years",
    "ثلاثة أعوام": "3 Years",
    "ثلاث سنوات ونصف": "3.5 Years",
    "أربع سنوات": "4 Years",
    "خمس سنوات": "5 Years",
    "عشر سنوات": "10 Years",
    "عقد سنة": "1-Year Contract",
    "عقد سنتين": "2-Year Contract",
    "عقد ثلاث سنوات": "3-Year Contract",
    "عقد سنوي": "Annual Contract",
    "عقد": "Contract",
    "عقد عمل": "Employment Contract",
    "نوع العقد": "Contract Type",
    "مؤقت": "Temporary",
    "مؤقته": "Temporary",
    "دائم": "Permanent",
    "دوام كامل": "Full-time",
    "دوام جزئي": "Part-time",
    "تحت الكفالة": "Under Sponsorship",
    "نقل كفالة": "Transfer Sponsorship",
    "شهر": "1 Month",
    "شهران": "2 Months",
    "شهرين": "2 Months",
    "ثلاثة أشهر": "3 Months",
    "أشهر": "Months",
    "اشهر": "Months",
    "شهور": "Months",
    "سنوات": "Years",
    "أعوام": "Years",
    "اعوام": "Years",
    "يوم": "1 Day",
    "يوما": "1 Day",
    "أيام": "Days",
    "ايام": "Days",
    "أسبوع": "1 Week",
    "اسبوع": "1 Week",
    "أسبوعين": "2 Weeks",
    "اسبوعين": "2 Weeks",
    "أسابيع": "Weeks",
    "اسابيع": "Weeks",
    "ساعة": "1 Hour",
    "ساعات": "Hours",
    # -------------------- Common status / salary words --------------------
    "لا توجد": "None",
    "لا يوجد": "None",
    "لا": "No",
    "نعم": "Yes",
    "غير محدد": "Not specified",
    "غير معرف": "Not specified",
    "غير متوفر": "Not available",
    "غير متاح": "Unavailable",
    "متاح": "Available",
    "عاجل": "Urgent",
    "فوري": "Immediate",
    "فوراً": "Immediately",
    "فورا": "Immediately",
    "جاهز": "Ready",
    "غير جاهز": "Not Ready",
    "شهري": "Monthly",
    "سنوي": "Annual",
    "يومي": "Daily",
    "ريال": "SAR",
    "دولار": "USD",
    "درهم": "AED",
    "جنيه": "EGP",
    "شيكل": "ILS",
    # -------------------- Common words in organization names --------------------
    "شركة": "Company",
    "شركه": "Company",
    "مؤسسة": "Establishment",
    "مؤسسه": "Establishment",
    "مصنع": "Factory",
    "مطعم": "Restaurant",
    "مقهى": "Cafe",
    "كافيه": "Cafe",
    "فندق": "Hotel",
    "مستشفى": "Hospital",
    "مستوصف": "Clinic",
    "عيادة": "Clinic",
    "مدرسة": "School",
    "مركز": "Center",
    "محل": "Store",
    "متجر": "Store",
    "مكتب": "Office",
    "صيدلية": "Pharmacy",
    "مخبز": "Bakery",
    "مخبزة": "Bakery",
    "مجمع": "Complex",
    "مول": "Mall",
    "مزرعة": "Farm",
    "مزرعه": "Farm",
    "ورشة": "Workshop",
    "ورشه": "Workshop",
    "مغسلة": "Car Wash",
    "مغسله": "Car Wash",
    "صالون": "Salon",
    "نظافة": "Cleaning",
    "خدمات": "Services",
    "تجارة": "Trading",
    "مقاولات": "Contracting",
    "للمواد": "Materials",
    "الغذائية": "Food",
    "الغذائيه": "Food",
    "العامة": "General",
    "العامه": "General",
    "المحدودة": "Ltd.",
    "المحدوده": "Ltd.",
    "المساهمة": "Joint Stock",
    "المساهمه": "Joint Stock",
    "والمقاولات": "and Contracting",
    "التجارية": "Commercial",
    "التجاريه": "Commercial",
    "الصناعية": "Industrial",
    "الصناعيه": "Industrial",
    "الطبية": "Medical",
    "الطبيه": "Medical",
    "الخدمات": "Services",
    # -------------------- Connectors / prepositions / common words --------------------
    "و": "and",
    "في": "in",
    "من": "from",
    "مع": "with",
    "أو": "or",
    "او": "or",
    "إلى": "to",
    "الى": "to",
    "عن": "for",
    "خلال": "during",
    "بعد": "after",
    "قبل": "before",
    "جميع": "all",
    "كل": "all",
    "السعودية": "Saudi Arabia",
    "السعوديه": "Saudi Arabia",
    "المملكة": "Saudi Arabia",
    "المملكه": "Saudi Arabia",
    "السعودي": "Saudi",
    "داخل": "inside",
    "خارج": "outside",
    "خبرة في": "Experience in",
    "خبرة عملية": "Practical experience",
    "خبره عمليه": "Practical experience",
    "سنوات خبرة": "years of experience",
    "سنوات الخبرة": "years of experience",
    "سنوات الخبره": "years of experience",
    "مجال": "field",
    "المجال": "field",
    "سائق خاص": "Private Driver",
    "سائق": "Driver",
    "سائقة": "Female Driver",
    "عامل منزلي": "Domestic Worker",
    "عاملة منزلية": "Domestic Worker",
    "عامل نظافة": "Cleaner",
    "عاملة نظافة": "Cleaner",
    "خادمة": "Maid",
    "علي": "Ali",
    "طباخ": "Cook",
    "طباخة": "Cook",
    "حارس": "Guard",
    "حارس أمن": "Security Guard",
    "مهندس": "Engineer",
    "مهندسة": "Engineer",
    "محاسب": "Accountant",
    "محاسبة": "Accountant",
    "ممرض": "Nurse",
    "ممرضة": "Nurse",
    "طبيب": "Doctor",
    "طبيبة": "Doctor",
    "معلم": "Teacher",
    "معلمة": "Teacher",
    "بائع": "Salesperson",
    "بائعة": "Salesperson",
    "كهربائي": "Electrician",
    "سباك": "Plumber",
    "نجار": "Carpenter",
    "حداد": "Blacksmith",
    "ميكانيكي": "Mechanic",
    "ميكانيكى": "Mechanic",
    "لحام": "Welder",
    "دهان": "Painter",
    "بناء": "Builder",
    "مزارع": "Farmer",
    # -------------------- Common Arabic names (readable transliteration) --------------------
    "محمد": "Mohammed",
    "احمد": "Ahmed",
    "أحمد": "Ahmed",
    "محمود": "Mahmoud",
    "مصطفى": "Mustafa",
    "خالد": "Khalid",
    "سعد": "Saad",
    "سعيد": "Saeed",
    "فهد": "Fahd",
    "سلطان": "Sultan",
    "فيصل": "Faisal",
    "ناصر": "Nasser",
    "ماجد": "Majed",
    "طارق": "Tariq",
    "عمر": "Omar",
    "عمرو": "Amr",
    "عثمان": "Othman",
    "يوسف": "Yousef",
    "إبراهيم": "Ibrahim",
    "ابراهيم": "Ibrahim",
    "اسماعيل": "Ismail",
    "إسماعيل": "Ismail",
    "موسى": "Musa",
    "عيسى": "Isa",
    "آدم": "Adam",
    "حمد": "Hamad",
    "حسن": "Hassan",
    "حسين": "Hussein",
    "كريم": "Karim",
    "رامي": "Rami",
    "سامي": "Sami",
    "هاني": "Hani",
    "وليد": "Waleed",
    "ياسر": "Yasser",
    "أمين": "Amin",
    "امين": "Amin",
    "سلمان": "Salman",
    "تركي": "Turki",
    "بندر": "Bandar",
    "راشد": "Rashid",
    "مبارك": "Mubarak",
    "جاسم": "Jassim",
    "جابر": "Jaber",
    "صالح": "Saleh",
    "سالم": "Salem",
    "نواف": "Nawaf",
    "زياد": "Ziad",
    "رائد": "Raed",
    "مروان": "Marwan",
    "باسم": "Basem",
    "هشام": "Hisham",
    "أيمن": "Ayman",
    "ايمن": "Ayman",
    "شريف": "Sherif",
    "تامر": "Tamer",
    "علاء": "Alaa",
    "ضياء": "Diaa",
    "بهاء": "Bahaa",
    "عبدالله": "Abdullah",
    "عبد الله": "Abdullah",
    "عبدالرحمن": "Abdulrahman",
    "عبد الرحمن": "Abdulrahman",
    "عبدالعزيز": "Abdulaziz",
    "عبد العزيز": "Abdulaziz",
    "عبدالكريم": "Abdulkarim",
    "منى": "Mona",
    "سارة": "Sara",
    "ساره": "Sara",
    "فاطمة": "Fatima",
    "فاطمه": "Fatima",
    "عائشة": "Aisha",
    "عايشه": "Aisha",
    "مريم": "Maryam",
    "زينب": "Zainab",
    "نور": "Noor",
    "هدى": "Huda",
    "أمل": "Amal",
    "امل": "Amal",
    "ريم": "Reem",
    "ليلى": "Layla",
    "ليلي": "Layla",
    "دينا": "Dina",
    "رانيا": "Rania",
    "نادية": "Nadia",
    "ناديه": "Nadia",
    "سميرة": "Samira",
    "سميره": "Samira",
    "خديجة": "Khadija",
    "خديجه": "Khadija",
    "أسماء": "Asma",
    "اسماء": "Asma",
    "رقية": "Ruqayya",
    "رقيه": "Ruqayya",
    "إيمان": "Iman",
    "ايمان": "Iman",
    "بشرى": "Bushra",
    "سلمى": "Salma",
    "سعاد": "Soad",
    "وفاء": "Wafaa",
    "هناء": "Hanaa",
    "أبو": "Abu",
    "ابو": "Abu",
    "أم": "Umm",
    "ام": "Umm",
    "الراتب": "Salary",
    "الراتب المتوقع": "Expected Salary",
    "الخبرة": "Experience",
    # -------------------- Nationality spelling variants --------------------
    "سريلانكي": "Sri Lankan",
    "سريلانكية": "Sri Lankan",
    "سريلانكيه": "Sri Lankan",
    "سيرلانكي": "Sri Lankan",
    "سيرلانكيه": "Sri Lankan",
    "سيريلانكي": "Sri Lankan",
    "سيريلانكيه": "Sri Lankan",
    "بنجالي": "Bangladeshi",
    "بنجاليه": "Bangladeshi",
    "بنغالي": "Bangladeshi",
    "بنغاليه": "Bangladeshi",
    "بنجلاديشي": "Bangladeshi",
    "بنجلاديشيه": "Bangladeshi",
    "بنغلاديشي": "Bangladeshi",
    "فلبينى": "Filipino",
    "هندى": "Indian",
    "باكستانى": "Pakistani",
    "مصرى": "Egyptian",
    "سودانى": "Sudanese",
    "يمنى": "Yemeni",
    "نيبالى": "Nepali",
    "كينى": "Kenyan",
    "اوغندى": "Ugandan",
    "اثيوبى": "Ethiopian",
    "اندونيسى": "Indonesian",
    "مغربى": "Moroccan",
    "رواندى": "Rwandan",
    "افغانى": "Afghan",
    "نيجيرى": "Nigerian",
    "غانى": "Ghanaian",
    "سنغالى": "Senegalese",
    "تونسى": "Tunisian",
    "تنزانى": "Tanzanian",
    "سورى": "Syrian",
    "سوريه": "Syrian",
    "لبنانى": "Lebanese",
    "اردنى": "Jordanian",
    "سعودى": "Saudi",
    "سعوديه": "Saudi",
    "صومالى": "Somali",
    "ارتيرى": "Eritrean",
    # -------------------- Country names (values often store country, not nationality) --------------------
    "مصر": "Egypt",
    "الفلبين": "Philippines",
    "فلبين": "Philippines",
    "الهند": "India",
    "هند": "India",
    "باكستان": "Pakistan",
    "السودان": "Sudan",
    "سودان": "Sudan",
    "اليمن": "Yemen",
    "يمن": "Yemen",
    "سوريا": "Syria",
    "الأردن": "Jordan",
    "الاردن": "Jordan",
    "لبنان": "Lebanon",
    "إثيوبيا": "Ethiopia",
    "اثيوبيا": "Ethiopia",
    "أوغندا": "Uganda",
    "اوغندا": "Uganda",
    "كينيا": "Kenya",
    "نيجيريا": "Nigeria",
    "سريلانكا": "Sri Lanka",
    "سيرلانكا": "Sri Lanka",
    "نيبال": "Nepal",
    "بنغلاديش": "Bangladesh",
    "بنجلاديش": "Bangladesh",
    "إندونيسيا": "Indonesia",
    "اندونيسيا": "Indonesia",
    "ماليزيا": "Malaysia",
    "السعودية": "Saudi Arabia",
    "المملكة العربية السعودية": "Saudi Arabia",
    "الإمارات": "United Arab Emirates",
    "الامارات": "United Arab Emirates",
    "الكويت": "Kuwait",
    "قطر": "Qatar",
    "البحرين": "Bahrain",
    "عمان": "Amman",
    "سلطنة عمان": "Oman",
    "سلطنه عمان": "Oman",
    "العراق": "Iraq",
    "فلسطين": "Palestine",
    "المغرب": "Morocco",
    "تونس": "Tunisia",
    "الجزائر": "Algeria",
    "ليبيا": "Libya",
    "تركيا": "Turkey",
    "إيران": "Iran",
    "ايران": "Iran",
    "روسيا": "Russia",
    "أفغانستان": "Afghanistan",
    "افغانستان": "Afghanistan",
    "الصومال": "Somalia",
    "إريتريا": "Eritrea",
    "اريتريا": "Eritrea",
    "تنزانيا": "Tanzania",
    "غانا": "Ghana",
    "السنغال": "Senegal",
    "رواندا": "Rwanda",
    "موريتانيا": "Mauritania",
    "جيبوتي": "Djibouti",
    # Nationality / regional words with misleading list values in TranslationManager
    "افريقي": "African",
    "افريقية": "African",
    "افريقيا": "Africa",
    "أسيا": "Asia",
    "اسيا": "Asia",
    "آسيوي": "Asian",
    "اسيوي": "Asian",
    "أوروبي": "European",
    "اوروبي": "European",
    "أوروبا": "Europe",
    "اوروبا": "Europe",
    # -------------------- More nationalities / spelling variants --------------------
    "فلسطيني": "Palestinian",
    "فلسطينيه": "Palestinian",
    "عراقي": "Iraqi",
    "عراقيه": "Iraqi",
    "جزائري": "Algerian",
    "جزائريه": "Algerian",
    "ليبي": "Libyan",
    "ليبيه": "Libyan",
    "كويتي": "Kuwaiti",
    "كويتيه": "Kuwaiti",
    "قطري": "Qatari",
    "قطريه": "Qatari",
    "اماراتي": "Emirati",
    "اماراتيه": "Emirati",
    "عماني": "Omani",
    "عمانيه": "Omani",
    "بحريني": "Bahraini",
    "بحرينيه": "Bahraini",
    "سعودي": "Saudi",
    "لبناني": "Lebanese",
    "لبنانيه": "Lebanese",
    "اردني": "Jordanian",
    "اردنيه": "Jordanian",
    "مصري": "Egyptian",
    "مصريه": "Egyptian",
    "سوداني": "Sudanese",
    "سودانيه": "Sudanese",
    "يمني": "Yemeni",
    "يمنيه": "Yemeni",
    "اثيوبي": "Ethiopian",
    "اثيوبيه": "Ethiopian",
    "اريتري": "Eritrean",
    "اريتريه": "Eritrean",
    "صومالي": "Somali",
    "صوماليه": "Somali",
    "جيبوتي": "Djiboutian",
    "كيني": "Kenyan",
    "كينيه": "Kenyan",
    "اوغندي": "Ugandan",
    "اوغنديه": "Ugandan",
    "تنزاني": "Tanzanian",
    "تنزانيه": "Tanzanian",
    "نيجيري": "Nigerian",
    "نيجيريه": "Nigerian",
    "غاني": "Ghanaian",
    "غانيه": "Ghanaian",
    "مغربي": "Moroccan",
    "مغربيه": "Moroccan",
    "تونسي": "Tunisian",
    "تونسيه": "Tunisian",
    "موريتاني": "Mauritanian",
    "فلبيني": "Filipino",
    "فلبينيه": "Filipino",
    "هندي": "Indian",
    "هنديه": "Indian",
    "باكستاني": "Pakistani",
    "باكستانيه": "Pakistani",
    "نيبالي": "Nepali",
    "نيباليه": "Nepali",
    "اندونيسي": "Indonesian",
    "اندونيسيه": "Indonesian",
    "ماليزي": "Malaysian",
    "افغاني": "Afghan",
    "افغانيه": "Afghan",
    "تركيه": "Turkish",
    "ايراني": "Iranian",
    "ايرانيه": "Iranian",
    "روسي": "Russian",
    "روسيه": "Russian",
    # -------------------- Marital status / education / employment --------------------
    "أعزب": "Single",
    "اعزب": "Single",
    "عزباء": "Single",
    "عزباءه": "Single",
    "متزوج": "Married",
    "متزوجه": "Married",
    "مطلق": "Divorced",
    "مطلقه": "Divorced",
    "أرمل": "Widowed",
    "ارمل": "Widowed",
    "أرملة": "Widowed",
    "ارمله": "Widowed",
    "دبلوم": "Diploma",
    "دبلوم عالي": "Higher Diploma",
    "بكالوريوس": "Bachelor's Degree",
    "ماجستير": "Master's Degree",
    "دكتوراه": "PhD",
    "ثانوية": "High School",
    "ثانويه": "High School",
    "ثانوية عامة": "General High School",
    "ثانويه عامه": "General High School",
    "ابتدائي": "Primary School",
    "ابتدائيه": "Primary School",
    "متوسطه": "Middle School",
    "جامعي": "University Graduate",
    "جامعيه": "University Graduate",
    "جامعة": "University",
    "حديث التخرج": "Recent Graduate",
    "حديثه التخرج": "Recent Graduate",
    "بدون شهادة": "No Certificate",
    "بدون شهاده": "No Certificate",
    "غير متعلم": "Uneducated",
    "يقرأ ويكتب": "Reads and Writes",
    "عاطل": "Unemployed",
    "عاطله": "Unemployed",
    "عاطل عن العمل": "Unemployed",
    "موظف": "Employed",
    "موظفه": "Employed",
    "طالب": "Student",
    "طالبه": "Student",
    "ربة منزل": "Homemaker",
    "ربه منزل": "Homemaker",
    "متقاعد": "Retired",
    "عامل حر": "Freelancer",
    "مستقل": "Freelancer",
    # -------------------- Salary / benefits / contract words --------------------
    "ريال سعودي": "SAR",
    "ريالاً سعودياً": "SAR",
    "ريالا سعوديا": "SAR",
    "ألف": "thousand",
    "الف": "thousand",
    "مليون": "million",
    "شامل": "Including",
    "بدون": "Without",
    "سكن": "Accommodation",
    "إعاشة": "Food",
    "اعاشه": "Food",
    "تغذية": "Food",
    "تغذيه": "Food",
    "مواصلات": "Transportation",
    "تأمين": "Insurance",
    "تامين": "Insurance",
    "تأمين طبي": "Medical Insurance",
    "تامين طبي": "Medical Insurance",
    "تذكرة": "Ticket",
    "تذكره": "Ticket",
    "بدل": "Allowance",
    "سنوية": "Annual",
    "سنويه": "Annual",
    "شهريا": "Monthly",
    "يوميا": "Daily",
    "ساعات العمل": "Working Hours",
    "ساعات عمل": "Working Hours",
    "راحة": "Day Off",
    "إجازة": "Leave",
    "اجازه": "Leave",
    "إجازة سنوية": "Annual Leave",
    "اجازه سنويه": "Annual Leave",
    "تسجيل": "Registration",
    "مطلوب": "Required",
    "مطلوبه": "Required",
    "مطلوب عاجل": "Urgent Required",
    # -------------------- Common words in organization / place names --------------------
    "الفجر": "Al-Fajr",
    "النور": "Al-Noor",
    "الأمل": "Al-Amal",
    "الامل": "Al-Amal",
    "السلام": "Al-Salam",
    "الوطن": "Al-Watan",
    "الجزيرة": "Al-Jazeera",
    "الجزيره": "Al-Jazeera",
    "العربية": "Al-Arabia",
    "العربيه": "Al-Arabia",
    "الخليج": "Al-Khaleej",
    "الخليجية": "Al-Khaleejiya",
    "الخليجيه": "Al-Khaleejiya",
    "الوطنية": "Al-Wataniya",
    "الوطنيه": "Al-Wataniya",
    "الدولية": "International",
    "الدوليه": "International",
    "السريعة": "Fast",
    "السريعه": "Fast",
    "المتحدة": "United",
    "المتحده": "United",
    "المتكاملة": "Integrated",
    "المتكامله": "Integrated",
    "الذهبية": "Golden",
    "الذهبيه": "Golden",
    "الماسية": "Diamond",
    "الماسيه": "Diamond",
    "الحديثة": "Modern",
    "الحديثه": "Modern",
    "العصرية": "Modern",
    "العصريه": "Modern",
    "الراقية": "Elegant",
    "الراقيه": "Elegant",
    "الكبرى": "Grand",
    "الكبري": "Grand",
    "المركزية": "Central",
    "المركزيه": "Central",
    "الرئيسية": "Main",
    "الرئيسيه": "Main",
    "العالمية": "Global",
    "العالميه": "Global",
    "الشرق": "East",
    "الغرب": "West",
    "الشمال": "North",
    "الجنوب": "South",
    "للمواد الغذائية": "for Foodstuffs",
    "للمواد الغذائيه": "for Foodstuffs",
    "للمقاولات العامة": "for General Contracting",
    "للمقاولات العامه": "for General Contracting",
    "للتجارة العامة": "for General Trading",
    "للتجاره العامه": "for General Trading",
    "لخدمات": "for Services",
    "للخدمات": "for Services",
    "للنظافة": "for Cleaning",
    "للنظافه": "for Cleaning",
    "للصيانة": "for Maintenance",
    "للصيانه": "for Maintenance",
    "للنقليات": "for Transport",
    "للمواصلات": "for Transportation",
    "للمطاعم": "for Restaurants",
    "للمقاولات": "for Contracting",
    "للتجارة": "for Trading",
    # -------------------- Common city / country phrases --------------------
    "مكة المكرمة": "Makkah",
    "مكه المكرمه": "Makkah",
    "مكة": "Makkah",
    "مكه": "Makkah",
    "المدينة المنورة": "Madinah",
    "المدينه المنوره": "Madinah",
    "المدينة": "Madinah",
    "المدينه": "Madinah",
    "جازان": "Jazan",
    "جيزان": "Jazan",
    "المملكة العربية السعودية": "Saudi Arabia",
    "المملكه العربيه السعوديه": "Saudi Arabia",
}

_TRANSLIT: Dict[str, str] = {
    "ا": "a", "أ": "a", "إ": "a", "آ": "a", "ٱ": "a",
    "ب": "b", "ت": "t", "ث": "th",
    "ج": "j", "ح": "h", "خ": "kh",
    "د": "d", "ذ": "dh", "ر": "r", "ز": "z",
    "س": "s", "ش": "sh", "ص": "s", "ض": "d",
    "ط": "t", "ظ": "z", "ع": "a", "غ": "gh",
    "ف": "f", "ق": "q", "ك": "k", "ل": "l",
    "م": "m", "ن": "n", "ه": "h", "ة": "a",
    "و": "w", "ي": "y", "ى": "a", "ء": "",
    "ؤ": "w", "ئ": "y", "ﻻ": "la", "ﻷ": "la", "ﻹ": "li",
}


def contains_arabic(value: Any) -> bool:
    """Return True when *value* contains Arabic script or Arabic-Indic digits."""
    return bool(value is not None and _ARABIC_RANGE_RE.search(str(value)))


def _normalize_ar(text: Any) -> str:
    s = str(text or "").strip().lower()
    s = s.translate(_DIGITS_TRANS)
    s = _DIACRITICS_RE.sub("", s).replace("\u0640", "")
    s = (
        s.replace("أ", "ا")
        .replace("إ", "ا")
        .replace("آ", "ا")
        .replace("ٱ", "ا")
        .replace("ة", "ه")
        .replace("ى", "ي")
        .replace("ؤ", "و")
        .replace("ئ", "ي")
    )
    s = s.replace("،", ",").replace("؛", ";").replace("؟", "?")
    return re.sub(r"\s+", " ", s).strip()


@lru_cache(maxsize=1)
def _get_tm_dictionary() -> Dict[str, Any]:
    try:
        try:
            from src.core.translation import TranslationManager
        except ImportError:
            from core.translation import TranslationManager
        tm = TranslationManager()
        return dict(getattr(tm, "dictionary", {}) or {})
    except Exception:
        return {}


@lru_cache(maxsize=1)
def _get_ar_to_en_class_map() -> Dict[str, Any]:
    try:
        try:
            from src.core.translation import TranslationManager
        except ImportError:
            from core.translation import TranslationManager
        return dict(getattr(TranslationManager, "AR_TO_EN", {}) or {})
    except Exception:
        return {}


@lru_cache(maxsize=1)
def _build_lookup() -> Tuple[Dict[str, str], List[str]]:
    lookup: Dict[str, str] = {}

    def _add(raw_key: Any, raw_val: Any) -> None:
        if isinstance(raw_val, (list, tuple)):
            if not raw_val:
                return
            val = str(raw_val[0]).strip()
        else:
            val = str(raw_val or "").strip()
        if not val:
            return
        key = _normalize_ar(raw_key)
        if not key or not _ARABIC_RANGE_RE.search(key):
            return
        lookup.setdefault(key, val)

    # 1) Generic TranslationManager dictionary (jobs/cities/nationalities/...)
    for k, v in _get_tm_dictionary().items():
        _add(k, v)

    # 2) TranslationManager.AR_TO_EN extras
    for k, v in _get_ar_to_en_class_map().items():
        _add(k, v)

    # 3) Explicit notification overrides (always win)
    for k, v in _EXPLICIT_EN.items():
        nk = _normalize_ar(k)
        if nk:
            lookup[nk] = v

    # Multi-word phrases are replaced before individual tokens (longest first)
    phrases = sorted(
        [k for k in lookup if " " in k and len(k) >= 3],
        key=len,
        reverse=True,
    )
    return lookup, phrases


def _transliterate_arabic(word: str) -> str:
    out: List[str] = []
    for ch in str(word or ""):
        if ch in _TRANSLIT:
            out.append(_TRANSLIT[ch])
        elif ord(ch) < 128:
            out.append(ch)
    result = "".join(out).strip()
    return result if result else "?"


def translate_notification_value(value: Any, default: str = "---") -> str:
    """Translate a notification data value to English.

    Returns *default* for blank/placeholder values. Already-English and numeric
    values are preserved. Arabic values are converted using the local dictionary
    / explicit maps, with token translation and a transliteration fallback so the
    result contains no Arabic characters.
    """
    if value is None:
        return default
    raw = str(value).strip()
    if raw == "" or raw.lower() in ("nan", "none", "null", "<na>", "nat", "---"):
        return default
    if not contains_arabic(raw):
        return raw

    lookup, phrases = _build_lookup()
    norm = _normalize_ar(raw)

    # Full-string exact match (fast path)
    if norm in lookup:
        return re.sub(r"\s+", " ", lookup[norm]).strip()

    s = norm
    for phrase in phrases:
        if phrase in s:
            s = s.replace(phrase, f" {lookup[phrase]} ")

    def _replace_token(match: "re.Match[str]") -> str:
        tok = match.group(0)
        if tok in lookup:
            return lookup[tok]
        if tok.startswith("ال") and len(tok) > 3 and tok[2:] in lookup:
            return lookup[tok[2:]]
        if tok.startswith("و") and len(tok) > 2:
            rest = tok[1:]
            if rest in lookup:
                return lookup[rest]
            if rest.startswith("ال") and len(rest) > 3 and rest[2:] in lookup:
                return lookup[rest[2:]]
        return _transliterate_arabic(tok)

    s = _ARABIC_LETTERS_RE.sub(_replace_token, s)
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\s+([,.;:!?])", r"\1", s)
    s = re.sub(r"([,.;:!?])(?=\S)", r"\1 ", s)
    # Safety net: if anything non-ASCII Arabic somehow remains, strip it
    s = _ARABIC_RANGE_RE.sub("", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s or default


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    s = str(value).strip()
    return s == "" or s.lower() in ("---", "nan", "none", "null", "<na>", "nat", "-")


def _ar_raw(value: Any, default: str = "---") -> str:
    if value is None:
        return default
    s = str(value).strip()
    if s.lower() in ("nan", "none", "null", "<na>", "nat"):
        return default
    return s


def _en_raw(value: Any, default: str = "---") -> str:
    return translate_notification_value(value, default=default)


def is_viewer_role(role_or_user: Any) -> bool:
    """Return True when the given user/role should see viewer-restricted notifications.

    Viewers receive worker notifications including the worker mobile number
    (so they can copy it), but customer/company names, customer mobile numbers,
    and other restricted customer fields stay hidden in notifications.
    """
    if isinstance(role_or_user, dict):
        role = str(role_or_user.get("role", "") or "").strip().lower()
        if role:
            return role == "viewer"
        perms = role_or_user.get("permissions") or []
        if isinstance(perms, (list, tuple, set)):
            return "all" not in {str(p).strip().lower() for p in perms}
        return True
    return str(role_or_user or "").strip().lower() != "admin"


# Labels that must never be exposed to viewer accounts in full record details.
_VIEWER_RESTRICTED_DETAIL_RE = re.compile(
    r"(?:company|institution|employer|establishment|sponsor|mobile|phone|telephone|whatsapp|"
    r"contact number|\btel\b|"
    r"شركه|شركة|مؤسسه|مؤسسة|منشاه|منشأة|كفيل|الكفيل|صاحب العمل|جوال|الجوال|موبايل|الموبايل|"
    r"موبيل|الموبيل|هاتف|الهاتف|تليفون|التليفون|تلفون|التلفون|واتساب)",
    re.IGNORECASE,
)


def is_restricted_detail_label(label: Any) -> bool:
    """True when a table column label is hidden from viewer accounts."""
    raw = str(label or "")
    if not raw.strip():
        return False
    return bool(
        _VIEWER_RESTRICTED_DETAIL_RE.search(raw)
        or _VIEWER_RESTRICTED_DETAIL_RE.search(_normalize_ar(raw))
    )


# Common workers/customer-request sheet headers -> (Arabic label, English label).
_COLUMN_LABEL_MANUAL: List[Tuple[str, str]] = [
    ("الاسم", "Name"),
    ("الاسم الكامل", "Full Name"),
    ("الجنسية", "Nationality"),
    ("الجنسية المطلوبة", "Required Nationality"),
    ("الجنس", "Gender"),
    ("الفئة", "Category"),
    ("الفئة المطلوبة", "Required Category"),
    ("نوع العمل", "Job Type"),
    ("الوظيفة", "Job"),
    ("الوظيفة المطلوبة", "Requested Job"),
    ("المهنة", "Profession"),
    ("المدينة", "City"),
    ("الموقع", "Location"),
    ("موقع العمل", "Work Location"),
    ("العمر", "Age"),
    ("الديانة", "Religion"),
    ("الخبرة", "Experience"),
    ("الخبرة في هذا المجال", "Experience"),
    ("الراتب", "Salary"),
    ("الراتب المتوقع", "Expected Salary"),
    ("اسم الشركة", "Company Name"),
    ("اسم الشركه", "Company Name"),
    ("الشركة", "Company Name"),
    ("المؤسسة", "Company / Institution"),
    ("المسؤول", "Contact Person"),
    ("المسئول", "Contact Person"),
    ("اسم المسؤول", "Responsible Person"),
    ("رقم الجوال", "Mobile Number"),
    ("الجوال", "Mobile Number"),
    ("الموبايل", "Mobile Number"),
    ("رقم الهاتف", "Phone Number"),
    ("الهاتف", "Phone"),
    ("نوع العقد", "Contract Type"),
    ("ملاحظات", "Notes"),
    ("ملاحظات إضافية", "Additional Notes"),
    ("ملاحظات اضافيه", "Additional Notes"),
    ("تاريخ التسجيل", "Registration Date"),
    ("طابع زمني", "Timestamp"),
    ("الحالة", "Status"),
    ("حالة العقد", "Contract Status"),
    ("المتبقى", "Remaining"),
    ("الرقم", "No."),
    ("رقم الإقامة", "Iqama ID"),
    ("رقم الهوية / الجواز", "ID / Passport"),
    ("هل العقد منتهي؟", "Is your contract expired?"),
    ("تاريخ انتهاء العقد", "Contract End Date"),
    ("هل تعمل حالياً؟", "Are you working now?"),
    ("هل تتحدث العربية؟", "Speaks Arabic"),
    ("هل يمكنك العمل خارج مدينتك؟", "Work Outside City"),
    ("هل أنت جاهز للعمل فوراً؟", "Ready Immediately"),
    ("هل الإقامة سارية؟", "Iqama Valid"),
    ("عدد مرات نقل الكفالة", "Transfer Count"),
    ("تحميل السيرة الذاتية", "Download CV"),
    ("طبيعة عمل العامل", "Work Nature"),
    ("عدد الموظفين المطلوب", "Number of Employees"),
    ("نقل الكفالة بعد كم يوم", "Transfer Days After"),
    ("عدد ساعات العمل", "Working Hours"),
    ("هل توجد إجازة أسبوعية؟", "Weekly Holiday"),
]


@lru_cache(maxsize=1)
def _column_label_maps() -> Dict[str, Tuple[str, str]]:
    """Build normalized column-name -> (Arabic label, English label) lookup."""
    by_key: Dict[str, Tuple[str, str]] = {}
    try:
        try:
            from src.core.i18n import TRANSLATIONS as _I18N_TRANSLATIONS
        except ImportError:
            from core.i18n import TRANSLATIONS as _I18N_TRANSLATIONS
    except Exception:
        _I18N_TRANSLATIONS = {}
    cols = _I18N_TRANSLATIONS.get("columns") if isinstance(_I18N_TRANSLATIONS, dict) else {}
    if isinstance(cols, dict):
        for key, val in cols.items():
            if not isinstance(val, dict):
                continue
            ar = str(val.get("ar") or key).strip()
            en = str(val.get("en") or key).strip()
            pair = (ar or str(key).strip(), en or str(key).strip())
            for alias in (key, ar, en):
                nk = _normalize_ar(alias)
                if nk:
                    by_key.setdefault(nk, pair)
    # Manual mappings fill gaps and override awkward generic translations.
    for ar, en in _COLUMN_LABEL_MANUAL:
        pair = (ar, en)
        for alias in (ar, en):
            nk = _normalize_ar(alias)
            if nk:
                by_key[nk] = pair
    return by_key


def _detail_label_pair(column_name: Any) -> Tuple[str, str]:
    raw = str(column_name or "").strip()
    if not raw:
        return "", ""
    pair = _column_label_maps().get(_normalize_ar(raw))
    if pair:
        return pair
    # Headers like "English label | Arabic label" -> use each side directly.
    parts = [p.strip() for p in raw.split("|") if p.strip()]
    ar_part = next((p for p in parts if contains_arabic(p)), "")
    en_part = next((p for p in parts if not contains_arabic(p)), "")
    if not contains_arabic(raw) and en_part:
        # Pure English header: keep English side for label_en and localize label.
        return _to_arabic_label(en_part), en_part
    label_ar = ar_part or _to_arabic_label(raw)
    label_en = en_part or translate_notification_value(label_ar or raw, default=raw)
    return label_ar, label_en


def build_row_details(
    row: Any,
    is_viewer: bool = False,
    exclude_columns: Any = None,
    allow_viewer_phone: bool = False,
) -> List[Dict[str, str]]:
    """Return full table-row data as bilingual detail cells.

    Each cell: ``{label, label_en, value, value_en}``. Internal tracking
    columns (starting with ``_``) and empty placeholders are skipped. When
    ``is_viewer`` is true, company/institution and phone/mobile columns are
    removed unless ``allow_viewer_phone`` is set (worker rows, where viewers
    may see/copy the worker mobile number).
    """
    try:
        items = dict(row).items() if row is not None else []
    except Exception:
        return []
    excluded = {str(c).strip() for c in (exclude_columns or [])}
    out: List[Dict[str, str]] = []
    for key, value in items:
        col = str(key or "").strip()
        if not col or col.startswith("_") or col in excluded:
            continue
        if value is None:
            continue
        raw = str(value).strip()
        if raw == "" or raw.lower() in ("nan", "none", "null", "<na>", "nat", "---", "-"):
            continue
        if is_viewer and is_restricted_detail_label(col):
            if not (allow_viewer_phone and _has_phone_label(col)):
                continue
        label_ar, label_en = _detail_label_pair(col)
        value_en = raw if not contains_arabic(raw) else translate_notification_value(raw, default=raw)
        out.append({
            "label": label_ar,
            "label_en": label_en,
            "value": _to_arabic_value(raw, label=col, use_online_fallback=True),
            "value_en": value_en,
        })
    return out


def _gender_icon(value: Any) -> str:
    g = _normalize_ar(value)
    has_male = (
        any(x in g for x in ("رجال", "ذكر", "ذكور", "رجل", "ولد"))
        or bool(re.search(r"\b(male|man|men)\b", g))
    )
    has_female = (
        any(x in g for x in ("نساء", "انثي", "اناث", "بنت", "امراه", "سيده", "نسائي"))
        or bool(re.search(r"\b(female|woman|women)\b", g))
    )
    if has_male and has_female:
        return "🚻"
    if has_female:
        return "🚺"
    if has_male:
        return "🚹"
    return "🚻"


def build_worker_notification_texts(
    name: Any,
    nat: Any,
    job: Any,
    loc: Any,
    phone: Any = "---",
    age: Any = "---",
    religion: Any = "---",
    flag: str = "🏁",
    compact: bool = False,
    is_viewer: bool = False,
) -> Dict[str, str]:
    """Build worker notification title/body in Arabic and English.

    ``compact=True`` matches the shorter Android-snapshot layout; ``compact=False``
    matches the detailed web notification panel layout. The worker mobile number
    line is included for viewers too so they can see and copy it.
    """
    raw_name = _ar_raw(name)
    raw_nat = _ar_raw(nat)
    raw_job = _ar_raw(job)
    raw_loc = _ar_raw(loc)
    raw_phone = _ar_raw(phone)
    raw_age = _ar_raw(age)
    raw_religion = _ar_raw(religion)

    ar_name = raw_name
    ar_nat = _to_arabic_value(raw_nat, label="الجنسية", use_online_fallback=True)
    ar_job = _to_arabic_value(raw_job, label="الوظيفة", use_online_fallback=True)
    ar_loc = _to_arabic_value(raw_loc, label="المدينة", use_online_fallback=True)
    ar_phone = raw_phone
    ar_age = _to_arabic_value(raw_age, label="العمر", use_online_fallback=True)
    ar_religion = _to_arabic_value(raw_religion, label="الديانة", use_online_fallback=True)

    en_name = _en_raw(raw_name)
    en_nat = _en_raw(raw_nat)
    en_job = _en_raw(raw_job)
    en_loc = _en_raw(raw_loc)
    en_phone = _en_raw(raw_phone)
    en_age = _en_raw(raw_age)
    en_religion = _en_raw(raw_religion)

    if compact:
        ar_lines = [
            f"👤 الاسم: {ar_name}",
            f"{flag} الجنسية: {ar_nat} | 💼 {ar_job}",
        ]
        en_lines = [
            f"👤 Name: {en_name}",
            f"{flag} Nationality: {en_nat} | 💼 {en_job}",
        ]
        if not _is_missing(loc):
            ar_lines.append(f"📍 المدينة: {ar_loc}")
            en_lines.append(f"📍 City: {en_loc}")
        if not _is_missing(phone):
            ar_lines.append(f"📱 الجوال: {ar_phone}")
            en_lines.append(f"📱 Phone: {en_phone}")
    else:
        ar_lines = [
            f"الاسم : {ar_name} 👤",
            f"الجنسية : {ar_nat} {flag}",
            f"الوظيفة : {ar_job} 💼",
            f"المدينة : {ar_loc} 📍",
        ]
        en_lines = [
            f"Name: {en_name} 👤",
            f"Nationality: {en_nat} {flag}",
            f"Job: {en_job} 💼",
            f"City: {en_loc} 📍",
        ]
        if not _is_missing(age):
            ar_lines.append(f"العمر : {ar_age} 🎂")
            en_lines.append(f"Age: {en_age} 🎂")
        if not _is_missing(religion):
            ar_lines.append(f"الديانة : {ar_religion} 🕌")
            en_lines.append(f"Religion: {en_religion} 🕌")
        if not _is_missing(phone):
            ar_lines.append(f"الجوال : {ar_phone} 📱")
            en_lines.append(f"Phone: {en_phone} 📱")

    return {
        "title_ar": TITLE_WORKER_AR,
        "body_ar": "\n".join(ar_lines),
        "title_en": TITLE_WORKER_EN,
        "body_en": "\n".join(en_lines),
    }


def build_customer_notification_texts(
    company: Any,
    pic: Any = "",
    phone: Any = "",
    category: Any = "---",
    nat: Any = "---",
    loc: Any = "---",
    salary: Any = "---",
    exp: Any = "---",
    contract: Any = "---",
    flag: str = "🏁",
    compact: bool = False,
    is_viewer: bool = False,
) -> Dict[str, str]:
    """Build customer-request notification title/body in Arabic and English.

    When ``is_viewer`` is true, both the company/institution name line and the
    mobile number line are omitted entirely.
    """
    raw_company = _ar_raw(company)
    raw_pic = _ar_raw(pic, default="")
    raw_phone = _ar_raw(phone, default="")
    raw_category = _ar_raw(category)
    raw_nat = _ar_raw(nat)
    raw_loc = _ar_raw(loc)
    raw_salary = _ar_raw(salary)
    raw_exp = _ar_raw(exp)
    raw_contract = _ar_raw(contract)

    ar_company = raw_company
    ar_pic = raw_pic
    ar_phone = raw_phone
    ar_category = _to_arabic_value(raw_category, label="الفئة", use_online_fallback=True)
    ar_nat = _to_arabic_value(raw_nat, label="الجنسية", use_online_fallback=True)
    ar_loc = _to_arabic_value(raw_loc, label="الموقع", use_online_fallback=True)
    ar_salary = _to_arabic_value(raw_salary, label="الراتب", use_online_fallback=True)
    ar_exp = _to_arabic_value(raw_exp, label="الخبرة", use_online_fallback=True)
    ar_contract = _to_arabic_value(raw_contract, label="نوع العقد", use_online_fallback=True)

    en_company = _en_raw(raw_company)
    en_pic = _en_raw(raw_pic, default="")
    en_phone = _en_raw(raw_phone, default="")
    en_category = _en_raw(raw_category)
    en_nat = _en_raw(raw_nat)
    en_loc = _en_raw(raw_loc)
    en_salary = _en_raw(raw_salary)
    en_exp = _en_raw(raw_exp)
    en_contract = _en_raw(raw_contract)
    g_icon = _gender_icon(raw_category)

    if compact:
        # Preserve original Android snapshot layout (company / nationality / location / salary / phone)
        ar_lines = []
        en_lines = []
        if not is_viewer:
            ar_lines.append(f"🏢 الشركة: {ar_company}")
            en_lines.append(f"🏢 Company: {en_company}")
        ar_lines.append(f"{flag} الجنسية المطلوبة: {ar_nat}")
        en_lines.append(f"{flag} Required Nationality: {en_nat}")
        if not _is_missing(loc):
            ar_lines.append(f"📍 الموقع: {ar_loc}")
            en_lines.append(f"📍 Location: {en_loc}")
        if not _is_missing(salary):
            ar_lines.append(f"💰 الراتب: {ar_salary}")
            en_lines.append(f"💰 Salary: {en_salary}")
        if not is_viewer and not _is_missing(phone):
            ar_lines.append(f"📱 الجوال: {ar_phone}")
            en_lines.append(f"📱 Phone: {en_phone}")
    else:
        ar_lines = []
        en_lines = []
        if not is_viewer:
            ar_lines.append(f"الشركة : {ar_company} 🏢")
            en_lines.append(f"Company: {en_company} 🏢")
        if not _is_missing(pic):
            ar_lines.append(f"المسؤول : {ar_pic} 👤")
            en_lines.append(f"Contact Person: {en_pic} 👤")
        if not is_viewer and not _is_missing(phone):
            ar_lines.append(f"الجوال : {ar_phone} 📱")
            en_lines.append(f"Phone: {en_phone} 📱")
        ar_lines.append(f"الفئة : {ar_category} {g_icon}")
        en_lines.append(f"Category: {en_category} {g_icon}")
        ar_lines.append(f"الجنسية : {ar_nat} {flag}")
        en_lines.append(f"Nationality: {en_nat} {flag}")
        if not _is_missing(loc):
            ar_lines.append(f"الموقع : {ar_loc} 📍")
            en_lines.append(f"Location: {en_loc} 📍")
        if not _is_missing(salary):
            ar_lines.append(f"الراتب المتوقع : {ar_salary} 💰")
            en_lines.append(f"Expected Salary: {en_salary} 💰")
        if not _is_missing(exp):
            ar_lines.append(f"الخبرة : {ar_exp} 📊")
            en_lines.append(f"Experience: {en_exp} 📊")
        if not _is_missing(contract):
            ar_lines.append(f"نوع العقد : {ar_contract} 📝")
            en_lines.append(f"Contract Type: {en_contract} 📝")

    return {
        "title_ar": TITLE_CUSTOMER_AR,
        "body_ar": "\n".join(ar_lines),
        "title_en": TITLE_CUSTOMER_EN,
        "body_en": "\n".join(en_lines),
    }
