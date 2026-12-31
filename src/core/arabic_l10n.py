# -*- coding: utf-8 -*-
"""Local Arabic display helpers for notification cards and record details.

The app stores many sheet values either in English or as bilingual pairs such as
``Female | نساء`` / ``Al Qassim | القصيم``.  In the Arabic interface we want a
single clean Arabic value (label AND value) except for proper names (worker
name, responsible/contact person, company name, ...), phone numbers, IDs,
links, dates and numbers.

Everything in this module is local (no network calls) and cached, so it is safe
to use from web renders, notification snapshots and Android payload builders.
"""

from __future__ import annotations

import json
import os
import re
import threading
import unicodedata
import urllib.parse
import urllib.request
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

_ARABIC_RANGE_RE = re.compile(
    r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]"
)
_LATIN_RE = re.compile(r"[A-Za-z]")
_DIGITS_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

_MISSING = {"", "---", "-", "nan", "none", "null", "<na>", "nat"}

# Curated English -> Arabic values.  These take priority over auto-built maps
# because the legacy TranslationManager dictionary is Arabic -> English and can
# contain ambiguous secondary synonyms (e.g. "نادل": ["Waiter", "Male"]).
_EXTRA_EN_TO_AR: Dict[str, str] = {
    # Yes / No / generic
    "yes": "نعم",
    "no": "لا",
    "true": "نعم",
    "false": "لا",
    "y": "نعم",
    "n": "لا",
    "none": "لا يوجد",
    "not specified": "غير محدد",
    "not available": "غير متاح",
    "available": "متاح",
    "unavailable": "غير متاح",
    "other": "أخرى",
    "others": "أخرى",
    "any": "أي",
    "all": "الكل",
    "both": "الكل",
    "need": "مطلوب",
    "needed": "مطلوب",
    "required": "مطلوب",
    "urgent": "عاجل",
    "immediately": "فوراً",
    "immediate": "فوري",
    "as soon as possible": "في أسرع وقت",
    "ready": "جاهز",
    "not ready": "غير جاهز",
    "ready to work": "جاهز للعمل",
    "ready to work immediately": "جاهز للعمل فوراً",
    "ready immediately": "جاهز فوراً",
    "ready to travel": "جاهز للسفر",
    "not ready to work": "غير جاهز للعمل",
    "work": "عمل",
    "active": "ساري",
    "expired": "منتهي",
    "valid": "ساري",
    "invalid": "غير ساري",
    "pending": "قيد الانتظار",
    "completed": "مكتمل",
    "approved": "موافق عليه",
    "rejected": "مرفوض",
    # Gender / category
    "male": "ذكر",
    "males": "ذكور",
    "man": "رجل",
    "men": "رجال",
    "female": "أنثى",
    "females": "إناث",
    "woman": "امرأة",
    "women": "نساء",
    "both genders": "كلا الجنسين",
    "men & women": "رجال ونساء",
    "men and women": "رجال ونساء",
    "males & females": "ذكور وإناث",
    "males and females": "ذكور وإناث",
    "worker": "عامل",
    "workers": "عمال",
    "female worker": "عاملة",
    "female workers": "عاملات",
    # Religion
    "muslim": "مسلم",
    "muslims": "مسلمون",
    "christian": "مسيحي",
    "christians": "مسيحيون",
    "hindu": "هندوسي",
    "buddhist": "بوذي",
    "catholic": "كاثوليكي",
    "protestant": "بروتستانتي",
    "orthodox": "أرثوذكسي",
    "jewish": "يهودي",
    "sikh": "سيخي",
    "no religion": "لا دين",
    # Marital status
    "single": "أعزب",
    "married": "متزوج",
    "divorced": "مطلق",
    "widowed": "أرمل",
    "separated": "منفصل",
    # Education
    "high school": "ثانوية عامة",
    "general high school": "ثانوية عامة",
    "secondary": "ثانوية",
    "middle school": "متوسطة",
    "primary school": "ابتدائية",
    "elementary": "ابتدائية",
    "primary": "ابتدائية",
    "college": "كلية",
    "university": "جامعة",
    "university graduate": "جامعي",
    "bachelor": "بكالوريوس",
    "bachelor's degree": "بكالوريوس",
    "bachelors degree": "بكالوريوس",
    "master": "ماجستير",
    "master's degree": "ماجستير",
    "masters degree": "ماجستير",
    "phd": "دكتوراه",
    "diploma": "دبلوم",
    "higher diploma": "دبلوم عالي",
    "vocational": "مهني",
    "no certificate": "بدون شهادة",
    "uneducated": "غير متعلم",
    "reads and writes": "يقرأ ويكتب",
    "recent graduate": "حديث التخرج",
    # Employment / experience
    "working": "يعمل",
    "not working": "لا يعمل",
    "currently working": "يعمل حالياً",
    "not currently working": "لا يعمل حالياً",
    "unemployed": "عاطل",
    "employed": "موظف",
    "student": "طالب",
    "homemaker": "ربة منزل",
    "retired": "متقاعد",
    "freelancer": "عامل حر",
    "no experience": "لا توجد خبرة",
    "no experience required": "لا يشترط الخبرة",
    "has experience": "لديه خبرة",
    "experienced": "ذو خبرة",
    "beginner": "مبتدئ",
    "intermediate": "متوسط",
    "advanced": "متقدم",
    "excellent": "ممتاز",
    "good": "جيد",
    "fair": "مقبول",
    "poor": "ضعيف",
    "basic": "أساسي",
    "fluent": "طلاقة",
    "fluently": "بطلاقة",
    "very good": "جيد جداً",
    "a little": "قليلاً",
    "little": "قليلاً",
    "speak arabic": "أتكلم العربية",
    "speaks arabic": "يتحدث العربية",
    "i speak arabic": "أتكلم العربية",
    "i speak arabic fluently": "أتكلم العربية بطلاقة",
    "i speak arabic in the middle": "أتكلم العربية بشكل متوسط",
    "i speak arabic a little": "أتكلم العربية قليلاً",
    "i don't speak arabic": "لا أتكلم العربية",
    "i do not speak arabic": "لا أتكلم العربية",
    # App roles
    "admin": "مدير",
    "administrator": "مدير",
    "viewer": "مشاهد",
    "user": "مستخدم",
    # Contract / duration
    "temporary": "مؤقت",
    "permanent": "دائم",
    "full-time": "دوام كامل",
    "full time": "دوام كامل",
    "part-time": "دوام جزئي",
    "part time": "دوام جزئي",
    "contract": "عقد",
    "employment contract": "عقد عمل",
    "annual contract": "عقد سنوي",
    "1-year contract": "عقد سنة",
    "2-year contract": "عقد سنتين",
    "3-year contract": "عقد ثلاث سنوات",
    "under sponsorship": "تحت الكفالة",
    "transfer sponsorship": "نقل كفالة",
    "accept transfer": "يقبل النقل",
    "not accept transfer": "لا يقبل النقل",
    "sponsor accepts": "الكفيل يقبل",
    "sponsor not accept": "الكفيل لا يقبل",
    "first time": "المرة الأولى",
    "second time": "المرة الثانية",
    "third time": "المرة الثالثة",
    "more than 3": "أكثر من 3",
    "inside city": "داخل المدينة",
    "outside city": "خارج المدينة",
    "can work outside city": "يمكن العمل خارج المدينة",
    "cannot work outside city": "لا يمكن العمل خارج المدينة",
    "has obligations": "له التزامات",
    "no obligations": "لا توجد التزامات",
    "has huroob": "يوجد بلاغ هروب",
    "no huroob": "لا يوجد بلاغ هروب",
    "has card": "يوجد كرت",
    "no card": "لا يوجد كرت",
    "card valid": "الكرت ساري",
    "card expired": "الكرت منتهي",
    "iqama valid": "الإقامة سارية",
    "iqama expired": "الإقامة منتهية",
    "valid iqama": "إقامة سارية",
    "expired iqama": "إقامة منتهية",
    "contract active": "العقد ساري",
    "contract expired": "العقد منتهي",
    "contract not expired": "العقد غير منتهي",
    # Periods / salary
    "monthly": "شهري",
    "annual": "سنوي",
    "daily": "يومي",
    "1 year": "سنة واحدة",
    "one year": "سنة واحدة",
    "2 years": "سنتان",
    "two years": "سنتان",
    "3 years": "ثلاث سنوات",
    "4 years": "أربع سنوات",
    "5 years": "خمس سنوات",
    "10 years": "عشر سنوات",
    "less than 1 year": "أقل من سنة",
    "more than 1 year": "أكثر من سنة",
    "1.5 years": "سنة ونصف",
    "2.5 years": "سنتان ونصف",
    "3.5 years": "ثلاث سنوات ونصف",
    "1 month": "شهر واحد",
    "2 months": "شهران",
    "3 months": "ثلاثة أشهر",
    "6 months": "ستة أشهر",
    "less than 6 months": "أقل من 6 أشهر",
    "more than 6 months": "أكثر من 6 أشهر",
    "within 1 week": "خلال أسبوع",
    "within 2 weeks": "خلال أسبوعين",
    "within 1 month": "خلال شهر",
    "1 day": "يوم واحد",
    "1 week": "أسبوع واحد",
    "2 weeks": "أسبوعان",
    "1 hour": "ساعة واحدة",
    "riyal": "ريال",
    "saudi riyal": "ريال سعودي",
    "sar": "ريال سعودي",
    "sr": "ريال سعودي",
    "usd": "دولار",
    "aed": "درهم",
    "egp": "جنيه",
    # Cities / regions
    "al qassim": "القصيم",
    "qassim": "القصيم",
    "qassim region": "القصيم",
    "riyadh": "الرياض",
    "jeddah": "جدة",
    "dammam": "الدمام",
    "makkah": "مكة المكرمة",
    "mecca": "مكة المكرمة",
    "madinah": "المدينة المنورة",
    "medina": "المدينة المنورة",
    "tabuk": "تبوك",
    "abha": "أبها",
    "khobar": "الخبر",
    "al khobar": "الخبر",
    "buraidah": "بريدة",
    "unaizah": "عنيزة",
    "ar rass": "الرس",
    "hail": "حائل",
    "najran": "نجران",
    "jazan": "جازان",
    "jizan": "جازان",
    "taif": "الطائف",
    "yanbu": "ينبع",
    "jubail": "الجبيل",
    "dhahran": "الظهران",
    "al ahsa": "الأحساء",
    "hofuf": "الهفوف",
    "arar": "عرعر",
    "sakaka": "سكاكا",
    "al jouf": "الجوف",
    "al baha": "الباحة",
    "baha": "الباحة",
    "saudi arabia": "السعودية",
    "saudi": "سعودي",
    # Nationalities / countries
    "filipino": "فلبيني",
    "filipina": "فلبينية",
    "philippine": "فلبينية",
    "philippines": "الفلبين",
    "indian": "هندي",
    "india": "الهند",
    "bangladeshi": "بنجلاديشي",
    "bengali": "بنجالي",
    "bangladesh": "بنجلاديش",
    "nepali": "نيبالي",
    "nepalese": "نيبالي",
    "nepal": "نيبال",
    "pakistani": "باكستاني",
    "pakistan": "باكستان",
    "egyptian": "مصري",
    "egypt": "مصر",
    "sudanese": "سوداني",
    "sudan": "السودان",
    "yemeni": "يمني",
    "yemen": "اليمن",
    "syrian": "سوري",
    "syria": "سوريا",
    "lebanese": "لبناني",
    "lebanon": "لبنان",
    "jordanian": "أردني",
    "jordan": "الأردن",
    "indonesian": "إندونيسي",
    "indonesia": "إندونيسيا",
    "sri lankan": "سريلانكي",
    "sri lanka": "سريلانكا",
    "kenyan": "كيني",
    "kenya": "كينيا",
    "ugandan": "أوغندي",
    "uganda": "أوغندا",
    "ethiopian": "إثيوبي",
    "ethiopia": "إثيوبيا",
    "moroccan": "مغربي",
    "morocco": "المغرب",
    "tunisian": "تونسي",
    "tunisia": "تونس",
    "algerian": "جزائري",
    "algeria": "الجزائر",
    "libyan": "ليبي",
    "libya": "ليبيا",
    "turkish": "تركي",
    "turkey": "تركيا",
    "iranian": "إيراني",
    "iran": "إيران",
    "iraqi": "عراقي",
    "iraq": "العراق",
    "palestinian": "فلسطيني",
    "palestine": "فلسطين",
    "kuwaiti": "كويتي",
    "kuwait": "الكويت",
    "qatari": "قطري",
    "qatar": "قطر",
    "emirati": "إماراتي",
    "uae": "الإمارات",
    "united arab emirates": "الإمارات",
    "bahraini": "بحريني",
    "bahrain": "البحرين",
    "omani": "عماني",
    "oman": "سلطنة عمان",
    "afghan": "أفغاني",
    "afghanistan": "أفغانستان",
    "somali": "صومالي",
    "somalia": "الصومال",
    "eritrean": "إريتري",
    "eritrea": "إريتريا",
    "rwandan": "رواندي",
    "rwanda": "رواندا",
    "nigerian": "نيجيري",
    "nigeria": "نيجيريا",
    "ghanaian": "غاني",
    "ghana": "غانا",
    "senegalese": "سنغالي",
    "senegal": "السنغال",
    "tanzanian": "تنزاني",
    "tanzania": "تنزانيا",
    "burundian": "بوروندي",
    "burundi": "بوروندي",
    "sierra leonean": "سيراليوني",
    "sierra leone": "سيراليون",
    "vietnamese": "فيتنامي",
    "vietnam": "فيتنام",
    "ghanaian": "غاني",
    "african": "أفريقي",
    "asian": "آسيوي",
    "european": "أوروبي",
    # Jobs / skills
    "driver": "سائق",
    "private driver": "سائق خاص",
    "heavy truck driver": "سائق نقل ثقيل",
    "heavy transport": "نقل ثقيل",
    "cook": "طباخ",
    "chef": "شيف",
    "pastry chef": "شيف حلويات",
    "barista": "باريستا",
    "waiter": "نادل",
    "waitress": "نادلة",
    "nurse": "ممرض",
    "doctor": "طبيب",
    "cleaner": "عامل نظافة",
    "security": "أمن",
    "security guard": "حارس أمن",
    "guard": "حارس",
    "engineer": "مهندس",
    "accountant": "محاسب",
    "teacher": "معلم",
    "salesperson": "بائع",
    "sales": "مبيعات",
    "electrician": "كهربائي",
    "plumber": "سباك",
    "carpenter": "نجار",
    "blacksmith": "حداد",
    "mechanic": "ميكانيكي",
    "welder": "لحام",
    "painter": "دهان",
    "builder": "بناء",
    "construction": "بناء",
    "farmer": "مزارع",
    "gardener": "بستاني",
    "housemaid": "عاملة منزلية",
    "domestic worker": "عامل منزلي",
    "domestic helper": "عاملة منزلية",
    "maid": "خادمة",
    "nanny": "مربية أطفال",
    "receptionist": "استقبال",
    "cashier": "كاشير",
    "assistant": "مساعد",
    "supervisor": "مشرف",
    "manager": "مدير",
    "general worker": "عامل عام",
    "laborer": "عامل",
    "factory worker": "عامل مصنع",
    "warehouse worker": "عامل مستودع",
    "factory": "مصنع",
    "warehouse": "مستودع",
    "restaurant": "مطعم",
    "cafe": "مقهى",
    "hotel": "فندق",
    "hospital": "مستشفى",
    "school": "مدرسة",
    "company": "شركة",
    "establishment": "مؤسسة",
    "office": "مكتب",
    "store": "متجر",
    "pharmacy": "صيدلية",
    "bakery": "مخبز",
    "workshop": "ورشة",
    "salon": "صالون",
    "farm": "مزرعة",
    "mall": "مول",
    # Skills / languages
    "cooking": "طبخ",
    "cleaning": "تنظيف",
    "washing": "غسيل",
    "ironing": "كي",
    "childcare": "رعاية الأطفال",
    "elderly care": "رعاية المسنين",
    "driving": "قيادة",
    "sewing": "خياطة",
    "gardening": "بستنة",
    "english": "الإنجليزية",
    "arabic": "العربية",
    "hindi": "الهندية",
    "tagalog": "التغالوغية",
    # Common tokens / connectors
    "year": "سنة",
    "years": "سنوات",
    "month": "شهر",
    "months": "أشهر",
    "week": "أسبوع",
    "weeks": "أسابيع",
    "day": "يوم",
    "days": "أيام",
    "hour": "ساعة",
    "hours": "ساعات",
    "experience": "خبرة",
    "in": "في",
    "field": "مجال",
    "and": "و",
    "or": "أو",
    "for": "لـ",
    "with": "مع",
    "without": "بدون",
    "inside": "داخل",
    "outside": "خارج",
    "from": "من",
    "to": "إلى",
    "after": "بعد",
    "before": "قبل",
    "within": "خلال",
    "during": "خلال",
    "more": "أكثر",
    "less": "أقل",
    "than": "من",
    "at least": "على الأقل",
    "up to": "حتى",
    "only": "فقط",
    "not": "غير",
    "can": "يمكن",
    "cannot": "لا يمكن",
    "must": "يجب",
    "optional": "اختياري",
    "specify": "حدد",
    "please": "يرجى",
    "city": "المدينة",
    "location": "الموقع",
    "salary": "الراتب",
    "accommodation": "سكن",
    "food": "إعاشة",
    "transportation": "مواصلات",
    "insurance": "تأمين",
    "medical insurance": "تأمين طبي",
    "ticket": "تذكرة",
    "allowance": "بدل",
    "including": "شامل",
    "thousand": "ألف",
    "million": "مليون",
    # Additional header/field words
    "note": "ملاحظة",
    "notes": "ملاحظات",
    "mobile": "جوال",
    "phone": "هاتف",
    "email": "البريد الإلكتروني",
    "address": "العنوان",
    "area": "المنطقة",
    "neighborhood": "الحي",
    "region": "المنطقة",
    "expected": "متوقع",
    "requested": "مطلوب",
    "request": "طلب",
    "requests": "طلبات",
    "worker": "عامل",
    "workers": "عمال",
    "customer": "عميل",
    "customers": "عملاء",
    # Additional nationalities / jobs / transfer counts from the summary modal
    "burmese": "بورمي",
    "thai": "تايلندي",
    "chinese": "صيني",
    "coffee maker": "صانع قهوة",
    "ac technician": "فني تكييف",
    "management": "إدارة",
    "managerial": "إداري",
    "salesman": "بائع",
    "tailor": "خياط",
    "baker": "خبّاز",
    "butcher": "جزّار",
    "hair dresser": "مصفف شعر",
    "dresser": "مصفف شعر",
    "makeup artist": "خبير تجميل",
    "moroccan bath": "حمام مغربي",
    "bath": "حمام",
    "spa": "سبا",
    "secretarial": "سكرتاريا",
    "office boy": "عامل مكتب (أوفيس بوي)",
    "tea boy": "عامل تقديم شاي (تي بوي)",
    "housekeeper": "عامل منزلي",
    "babysitter": "مربية أطفال",
    "delivery driver": "سائق توصيل",
    "delivery": "توصيل",
    "purchasing/warehouse manager": "مدير مشتريات/مستودعات",
    "purchasing": "مشتريات",
    "store keeper": "أمين مستودع",
    "storekeeper": "أمين مستودع",
    "data entry": "إدخال بيانات",
    "helper": "مساعد",
    "general helper": "مساعد عام",
    "flower coordinator": "منسق زهور",
    "fourth time": "المرة الرابعة",
    "once": "مرة واحدة",
    "twice": "مرتان",
    "never": "لم يتم النقل",
    "1 time": "مرة واحدة",
    "2 times": "مرتان",
    "3 times": "3 مرات",
    "experiance": "خبرة",
    "captain": "كابتن",
    "the": "الـ",
    "of": "من",
    "kitchen": "مطبخ",
    "typing": "طباعة",
    "filing": "أرشفة",
    # Notification-specific English values
    "i speak a little arabic": "أتكلم العربية قليلاً",
    "it help desk": "دعم فني لتقنية المعلومات",
    "help desk": "دعم فني",
    "it tech support": "دعم تقني لتقنية المعلومات",
    "tech support": "دعم تقني",
    "technical support": "دعم فني",
    "it operations technician": "فني عمليات تقنية المعلومات",
    "printer technician": "فني طابعات",
    "network technician": "فني شبكات",
    "it": "تقنية المعلومات",
    "technician": "فني",
    "operations": "عمليات",
    "support": "دعم",
    "network": "شبكات",
    "printer": "طابعات",
    "al malaz": "الملز",
    "malaz": "الملز",
    "facebook group": "مجموعة فيسبوك",
    "facebook": "فيسبوك",
    "instagram": "إنستغرام",
    "tiktok": "تيك توك",
    "snapchat": "سناب شات",
    "whatsapp": "واتساب",
    "google": "جوجل",
    "friend": "صديق",
    "friends": "أصدقاء",
    "website": "الموقع الإلكتروني",
    "group": "مجموعة",
    "no baladiya card": "لا يوجد كرت بلدية",
    "baladiya card": "كرت بلدية",
}

_NAME_LABEL_EN_RE = re.compile(
    r"(?:"
    r"\bfull\s*name\b|\bworker\s*name\b|\bcandidate\s*name\b|\bemployee\s*name\b|"
    r"\bcontact\s*name\b|\bresponsible\s*name\b|\brepresentative\s*name\b|\busername\b|"
    r"\bname\s+of\s+(?:the\s+)?(?:worker|employee|candidate|customer|client|company|institution|establishment)\b|"
    r"\b(?:worker|employee|candidate|customer|client|contact|responsible|representative|company|institution|establishment|owner|user)['’]s\s+name\b|"
    r"\b(?:company|institution|establishment|employer|sponsor)(?:\s+(?:or|and|/)?\s*"
    r"(?:institution|company|establishment))?(?:\s+name)?\b|"
    r"\bresponsible(?:\s+(?:name|person))?\b|\bcontact\s*person\b|\bperson\s+in\s+charge\b|"
    r"\bpic\b|\bname\s*:|\bname\s*$"
    r")",
    re.IGNORECASE,
)
_NAME_LABEL_AR_RE = re.compile(
    r"(?:الاسم|(?:^|\s)اسم(?:\s|$)|المسؤول|المسئول|الشركة|المنشأة|المؤسسة|صاحب\s*العمل|الكفيل|"
    r"جهة\s*الاتصال|المندوب|(?:^|\s)مندوب(?:\s|$)|المستخدم|اسم\s*المستخدم)"
)

# English header -> Arabic header overrides used by ``to_arabic_label``.
# Kept separate from value translations because headers often need the
# definite article form ("الشركة" / "المهنة") rather than the bare noun.
_EXTRA_LABEL_EN_TO_AR: Dict[str, str] = {
    "name": "الاسم",
    "full name": "الاسم الكامل",
    "worker name": "اسم العامل",
    "profession": "المهنة",
    "job": "الوظيفة",
    "requested job": "الوظيفة المطلوبة",
    "job requested": "الوظيفة المطلوبة",
    "job type": "نوع العمل",
    "note": "ملاحظة",
    "notes": "ملاحظات",
    "additional notes": "ملاحظات إضافية",
    "additional notes (optional)": "ملاحظات إضافية",
    "specify the required category": "الفئة المطلوبة",
    "religion": "الديانة",
    "company": "الشركة",
    "company name": "اسم الشركة",
    "company / institution": "الشركة / المؤسسة",
    "company or institution": "الشركة / المؤسسة",
    "company / institution name": "اسم الشركة / المؤسسة",
    "company or institution name": "اسم الشركة / المؤسسة",
    "institution": "المؤسسة",
    "establishment": "المنشأة",
    "responsible": "المسؤول",
    "responsible name": "اسم المسؤول",
    "contact person": "المسؤول",
    "mobile": "الجوال",
    "mobile number": "رقم الجوال",
    "phone": "الهاتف",
    "phone number": "رقم الهاتف",
    "status": "الحالة",
    "contract status": "حالة العقد",
    "city": "المدينة",
    "location": "الموقع",
    "work location": "موقع العمل",
    "nationality": "الجنسية",
    "required nationality": "الجنسية المطلوبة",
    "gender": "الجنس",
    "category": "الفئة",
    "required category": "الفئة المطلوبة",
    "age": "العمر",
    "salary": "الراتب",
    "expected salary": "الراتب المتوقع",
    "experience": "الخبرة",
    "contract type": "نوع العقد",
    "download cv": "تحميل السيرة الذاتية",
    "work nature": "طبيعة عمل العامل",
    "nature of the worker's work": "طبيعة عمل العامل",
    "number of employees": "عدد الموظفين المطلوب",
    "working hours": "عدد ساعات العمل",
    "weekly holiday": "هل توجد إجازة أسبوعية؟",
    "transfer days after": "نقل الكفالة بعد كم يوم",
    "timestamp": "طابع زمني",
    "registration date": "تاريخ التسجيل",
    "contract end date": "تاريخ انتهاء العقد",
    "area": "المنطقة/الحي",
    "address": "العنوان",
    "email": "البريد الإلكتروني",
    "user": "المستخدم",
    "username": "اسم المستخدم",
    "role": "الصلاحية",
    "field name": "اسم الحقل",
    "recorded value": "القيمة المسجلة",
    "database header": "المسمى في قاعدة البيانات",
    "database": "قاعدة البيانات",
    "no.": "الرقم",
    "speaks arabic": "هل تتحدث العربية؟",
    "ready to work": "جاهز للعمل",
    "ready immediately": "جاهز للعمل فوراً",
}
_PHONE_OR_LINK_LABEL_RE = re.compile(
    r"(?:"
    r"\bphone\b|\bmobile\b|\bwhatsapp\b|\btelephone\b|\bcontact\s*number\b|\btel\b|"
    r"\bcv\b|\bresume\b|\blink\b|\burl\b|\bemail\b|\be-mail\b|"
    r"\biqama\s*(?:id|number|no\.?)\b|\bid\s*(?:number|no\.?)?\b|"
    r"\bpassport(?:\s*(?:number|no\.?))?\b|\bidentity\b|"
    r"جوال|الجوال|هاتف|الهاتف|موبايل|الموبايل|موبيل|الموبيل|تليفون|التليفون|تلفون|التلفون|واتساب|"
    r"السيرة|سيرة|رابط|البريد|الإيميل|الايميل|"
    r"رقم\s*(?:الإقامة|الاقامة|الهوية|الجواز|الجوال|الهاتف|الموبايل)|"
    r"(?:^|\s)(?:الهوية|هوية|الجواز|جواز)(?:\s|$|/)"
    r")",
    re.IGNORECASE,
)
_NATIONALITY_LABEL_RE = re.compile(r"(?:nationality|country|دولة|جنسية|الجنسية)", re.IGNORECASE)

_NON_TRANSLATABLE_RE = re.compile(
    r"^(?:https?://|www\.)|drive\.google\.com|^[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}$|"
    r"^[\+\d\s\-\(\)\./:,#%*!=@&]+$|"
    r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:[ T].*)?$|"
    r"^\d{1,2}:\d{2}(?::\d{2})?(?:\s*[APap]\.?[Mm]\.?|[\u0635\u0645])?$",
    re.IGNORECASE,
)
_EMAIL_OR_URL_RE = re.compile(r"https?://|www\.|drive\.google\.com|@[\w.-]+\.[A-Za-z]{2,}", re.IGNORECASE)

_FLAGISH_RE = re.compile(r"[\U0001F1E6-\U0001F1FF]{2}")
_PUNCT_STRIP = " \t\r\n.;:،؛!?\"'"

_BILINGUAL_DASHES = (" - ", " – ", " — ", " ـ ")
_BILINGUAL_PIPES = ("|", "｜", "¦")
_BILINGUAL_SLASHES = (" / ", "／")


def contains_arabic(value: Any) -> bool:
    return bool(value is not None and _ARABIC_RANGE_RE.search(str(value)))


def _has_arabic_letter(value: Any) -> bool:
    # Arabic-Indic digits alone should not count as Arabic text.
    return bool(_ARABIC_RANGE_RE.search(_DIGITS_TRANS and re.sub(r"[٠-٩۰-۹]", "", str(value or ""))))


def contains_latin(value: Any) -> bool:
    return bool(value is not None and _LATIN_RE.search(str(value)))


def _normalize_ar(value: Any) -> str:
    s = str(value or "").strip().lower()
    s = s.translate(_DIGITS_TRANS)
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


def _normalize_en(value: Any) -> str:
    s = unicodedata.normalize("NFKC", str(value or ""))
    s = s.translate(_DIGITS_TRANS).strip().lower()
    s = re.sub(r"\s+", " ", s)
    s = s.strip(_PUNCT_STRIP)
    return s


_NON_NAME_QUESTION_RE = re.compile(
    r"(?:^هل\s|[?؟]|التزامات|نقل|يقبل|\bobligations?\b|\btransfer\b)",
    re.IGNORECASE,
)


def is_name_field(label: Any) -> bool:
    """True for labels that describe a proper name (worker/contact/company/...)."""
    raw = str(label or "").strip()
    if not raw:
        return False
    if _NON_NAME_QUESTION_RE.search(raw):
        return False
    return bool(_NAME_LABEL_EN_RE.search(raw) or _NAME_LABEL_AR_RE.search(raw))


def is_phone_or_link_field(label: Any) -> bool:
    raw = str(label or "").strip()
    return bool(raw and _PHONE_OR_LINK_LABEL_RE.search(raw))


def is_nationality_field(label: Any) -> bool:
    raw = str(label or "").strip()
    return bool(raw and _NATIONALITY_LABEL_RE.search(raw))


def _looks_non_translatable(value: str) -> bool:
    s = str(value or "").strip()
    if not s:
        return True
    if s.startswith("http://") or s.startswith("https://") or "drive.google.com" in s.lower():
        return True
    if _EMAIL_OR_URL_RE.search(s):
        return True
    return bool(_NON_TRANSLATABLE_RE.match(s))


@lru_cache(maxsize=1)
def _build_en_ar_lookup() -> Tuple[Dict[str, str], List[str]]:
    lookup: Dict[str, str] = {}

    def add(en: Any, ar: Any) -> None:
        if not en or not ar:
            return
        ar_s = str(ar).strip()
        if not ar_s or not _has_arabic_letter(ar_s):
            return
        key = _normalize_en(en)
        if key and key not in lookup:
            lookup[key] = ar_s

    # 1) Curated manual overrides (highest priority).
    for en, ar in _EXTRA_EN_TO_AR.items():
        lookup.setdefault(_normalize_en(en), ar)

    # 2) Existing app value/column translation tables.
    try:
        try:
            from src.core.i18n import VALUE_TRANSLATIONS as _I18N_VALUES
            from src.core.i18n import TRANSLATIONS as _I18N_TRANSLATIONS
        except ImportError:
            from core.i18n import VALUE_TRANSLATIONS as _I18N_VALUES
            from core.i18n import TRANSLATIONS as _I18N_TRANSLATIONS
        if isinstance(_I18N_VALUES, dict):
            for key, data in _I18N_VALUES.items():
                if not isinstance(data, dict):
                    continue
                ar = data.get("ar")
                add(data.get("en"), ar)
                if _LATIN_RE.search(str(key or "")):
                    add(key, ar)
        cols = _I18N_TRANSLATIONS.get("columns", {}) if isinstance(_I18N_TRANSLATIONS, dict) else {}
        if isinstance(cols, dict):
            for key, data in cols.items():
                if not isinstance(data, dict):
                    continue
                ar = data.get("ar")
                add(data.get("en"), ar)
                if _LATIN_RE.search(str(key or "")):
                    add(key, ar)
    except Exception:
        pass

    # 3) Reverse of the notification Arabic -> English explicit dictionary and
    #    TranslationManager's Arabic -> English dictionary.
    try:
        try:
            from src.core.notification_l10n import _EXPLICIT_EN as _EXPLICIT_AR_EN
        except ImportError:
            from core.notification_l10n import _EXPLICIT_EN as _EXPLICIT_AR_EN
        if isinstance(_EXPLICIT_AR_EN, dict):
            for ar, en in _EXPLICIT_AR_EN.items():
                if isinstance(en, (list, tuple)):
                    for item in en:
                        add(item, ar)
                else:
                    add(en, ar)
    except Exception:
        pass

    try:
        try:
            from src.core.translation import TranslationManager
        except ImportError:
            from core.translation import TranslationManager
        tm_dict = dict(getattr(TranslationManager, "dictionary", None) or {})
        # Note: TranslationManager() builds the dictionary, class attribute may not exist.
        if not tm_dict:
            tm_dict = dict(TranslationManager().dictionary or {})
        for ar_key, en_val in tm_dict.items():
            if isinstance(en_val, (list, tuple)):
                for item in en_val:
                    add(item, ar_key)
            else:
                add(en_val, ar_key)
        extra_cls = dict(getattr(TranslationManager, "AR_TO_EN", {}) or {})
        for ar_key, en_val in extra_cls.items():
            if isinstance(en_val, (list, tuple)):
                for item in en_val:
                    add(item, ar_key)
            else:
                add(en_val, ar_key)
    except Exception:
        pass

    # 4) Reverse of the notification card manual header mapping (Arabic -> English).
    try:
        try:
            from src.core.notification_l10n import _COLUMN_LABEL_MANUAL as _MANUAL_LABELS
        except ImportError:
            from core.notification_l10n import _COLUMN_LABEL_MANUAL as _MANUAL_LABELS
        for ar, en in _MANUAL_LABELS or []:
            add(en, ar)
    except Exception:
        pass

    phrases = sorted(
        [
            key
            for key in lookup
            if (" " in key or "-" in key or "'" in key)
            and re.match(r"^[a-z0-9][a-z0-9 '\-/&]*$", key)
            and len(key) >= 3
        ],
        key=len,
        reverse=True,
    )
    return lookup, phrases


def _lookup_exact(english: str) -> Optional[str]:
    lookup, _ = _build_en_ar_lookup()
    norm = _normalize_en(english)
    if norm in lookup:
        return lookup[norm]
    # Try singular/plural simple variants.
    for suffix, repl in (("ies", "y"), ("es", ""), ("s", "")):
        if norm.endswith(suffix) and len(norm) > len(suffix) + 2:
            alt = norm[: -len(suffix)] + repl
            if alt in lookup:
                return lookup[alt]
    return None


@lru_cache(maxsize=1)
def _build_label_lookup() -> Dict[str, str]:
    """English column-header -> Arabic header lookup (label forms preferred)."""
    lookup: Dict[str, str] = {}

    def add(en: Any, ar: Any) -> None:
        if not en or not ar:
            return
        ar_s = str(ar).strip()
        if not ar_s or not _has_arabic_letter(ar_s):
            return
        key = _normalize_en(en)
        if key and key not in lookup:
            lookup[key] = ar_s

    # 1) Explicit header overrides (definite article / idiomatic forms).
    for en, ar in _EXTRA_LABEL_EN_TO_AR.items():
        add(en, ar)

    # 2) Manual notification header mappings reversed.
    try:
        try:
            from src.core.notification_l10n import _COLUMN_LABEL_MANUAL as _MANUAL_LABELS
        except ImportError:
            from core.notification_l10n import _COLUMN_LABEL_MANUAL as _MANUAL_LABELS
        for ar, en in _MANUAL_LABELS or []:
            add(en, ar)
    except Exception:
        pass

    # 3) General value/dictionary table as fallback.
    general, _ = _build_en_ar_lookup()
    for key, ar in general.items():
        if key and key not in lookup:
            lookup[key] = ar
    return lookup


def _lookup_label_exact(english: str) -> Optional[str]:
    lookup = _build_label_lookup()
    norm = _normalize_en(english)
    if not norm:
        return None
    if norm in lookup:
        return lookup[norm]
    for suffix, repl in (("ies", "y"), ("es", ""), ("s", "")):
        if norm.endswith(suffix) and len(norm) > len(suffix) + 2:
            alt = norm[: -len(suffix)] + repl
            if alt in lookup:
                return lookup[alt]
    return None


def _translate_english_phrase(english: str) -> Optional[str]:
    text = unicodedata.normalize("NFKC", str(english or "")).strip()
    if not text:
        return None
    exact = _lookup_exact(text)
    if exact:
        return exact

    lookup, phrases = _build_en_ar_lookup()
    norm = _normalize_en(text)
    if not norm:
        return None

    # Multi-word/hyphenated phrases first (longest first).
    result = norm
    for phrase in phrases:
        if phrase not in result:
            continue
        pattern = r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])"
        if re.search(pattern, result):
            result = re.sub(pattern, " " + lookup[phrase] + " ", result)

    # Single-token translation.
    def _repl_token(match: "re.Match[str]") -> str:
        tok = match.group(0)
        if tok in lookup:
            return " " + lookup[tok] + " "
        alt = _lookup_exact(tok)
        if alt:
            return " " + alt + " "
        return tok

    result = re.sub(r"[a-z]+", _repl_token, result)
    result = re.sub(r"\s+", " ", result).strip()
    # Clean spaces around punctuation like Arabic comma / slash.
    result = re.sub(r"\s*([,;/])\s*", r" \1 ", result)
    result = re.sub(r"\s+", " ", result).strip()
    if _has_arabic_letter(result) and not contains_latin(result):
        return result
    return None


def _translate_english_label_phrase(english: str) -> Optional[str]:
    """Translate a header using the label lookup first (then general lookup)."""
    text = unicodedata.normalize("NFKC", str(english or "")).strip()
    if not text:
        return None
    exact = _lookup_label_exact(text)
    if exact:
        return exact
    lookup = _build_label_lookup()
    norm = _normalize_en(text)
    if not norm:
        return None
    phrases = sorted(
        [
            key
            for key in lookup
            if (" " in key or "-" in key or "'" in key or "/" in key)
            and re.match(r"^[a-z0-9][a-z0-9 '\-/&]*$", key)
            and len(key) >= 3
        ],
        key=len,
        reverse=True,
    )
    result = norm
    for phrase in phrases:
        if phrase not in result:
            continue
        pattern = r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])"
        if re.search(pattern, result):
            result = re.sub(pattern, " " + lookup[phrase] + " ", result)

    def _repl_token(match: "re.Match[str]") -> str:
        tok = match.group(0)
        if tok in lookup:
            return " " + lookup[tok] + " "
        alt = _lookup_exact(tok)
        if alt:
            return " " + alt + " "
        return tok

    result = re.sub(r"[a-z]+", _repl_token, result)
    result = re.sub(r"\s+", " ", result).strip()
    result = re.sub(r"\s*([,;/])\s*", r" \1 ", result)
    result = re.sub(r"\s+", " ", result).strip()
    if _has_arabic_letter(result) and not contains_latin(result):
        return result
    return None


def _extract_arabic_side(raw: str, label: Optional[str] = None) -> Optional[str]:
    """Return the Arabic side of a bilingual value, if present."""
    s = unicodedata.normalize("NFKC", str(raw or "")).strip()
    if not s:
        return None

    # Explicit "AR: ... | EN: ..." notes format.
    if re.search(r"\bAR\s*:", s, re.IGNORECASE):
        m = re.search(
            r"\bAR\s*:\s*(.*?)(?:\s*\|\s*EN\s*:|\bEN\s*:|$)",
            s,
            re.IGNORECASE | re.DOTALL,
        )
        if m and _has_arabic_letter(m.group(1)):
            return m.group(1).strip()

    # Pipe-separated bilingual values: "Female | نساء", "Al Qassim | القصيم".
    for sep in _BILINGUAL_PIPES:
        if sep in s:
            parts = [p.strip() for p in s.split(sep) if p.strip()]
            ar_parts = [p for p in parts if _has_arabic_letter(p)]
            if ar_parts:
                return ar_parts[0]
            return None

    # Dash-separated bilingual values: "Nepali NP - نيبالي NP".
    for sep in _BILINGUAL_DASHES:
        if sep in s:
            parts = [p.strip() for p in s.split(sep) if p.strip()]
            if len(parts) >= 2:
                ar_parts = [p for p in parts if _has_arabic_letter(p)]
                en_parts = [p for p in parts if contains_latin(p) and not _has_arabic_letter(p)]
                if ar_parts and en_parts:
                    return ar_parts[0]

    # Slash-separated bilingual values.
    for sep in _BILINGUAL_SLASHES:
        if sep in s:
            parts = [p.strip() for p in s.split(sep) if p.strip()]
            if len(parts) >= 2:
                ar_parts = [p for p in parts if _has_arabic_letter(p)]
                en_parts = [p for p in parts if contains_latin(p) and not _has_arabic_letter(p)]
                if ar_parts and en_parts:
                    return ar_parts[0]
    return None


def _clean_mixed_arabic(text: str, label: Optional[str] = None) -> str:
    s = unicodedata.normalize("NFKC", str(text or "")).strip()
    if not s:
        return ""
    s = _FLAGISH_RE.sub("", s).strip()

    # Translate common Latin chunks/tokens embedded in an Arabic string.
    def _repl_latin(match: "re.Match[str]") -> str:
        token = match.group(0)
        low = _normalize_en(token)
        # Country/currency fragments embedded next to Arabic (e.g. "نيبالي NP").
        if len(low) <= 3 and low.isalpha():
            mapped = _lookup_exact(low)
            if mapped:
                return " " + mapped + " "
            return " "
        translated = _translate_english_phrase(token)
        if translated:
            return " " + translated + " "
        return token

    # Replace multi-word Latin runs first, then single tokens.
    s = re.sub(r"[A-Za-z]+(?:[ '\-][A-Za-z]+)*", _repl_latin, s)
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\s+([،,.;:!?])", r"\1", s)
    s = s.strip(" -–—|/")
    return s


def _strip_trailing_country_code(text: str) -> str:
    return re.sub(r"\s+[A-Za-z]{2}$", "", str(text or "").strip()).strip()


_ONLINE_CACHE_LOCK = threading.RLock()
_ONLINE_AR_CACHE: Optional[Dict[str, str]] = None
_ONLINE_CACHE_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "notification_ar_cache.json")
)


def _load_online_ar_cache() -> Dict[str, str]:
    global _ONLINE_AR_CACHE
    if _ONLINE_AR_CACHE is not None:
        return _ONLINE_AR_CACHE
    loaded: Dict[str, str] = {}
    try:
        if os.path.exists(_ONLINE_CACHE_PATH):
            with open(_ONLINE_CACHE_PATH, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                loaded = {
                    str(k): str(v)
                    for k, v in data.items()
                    if isinstance(k, str) and isinstance(v, str) and v.strip()
                }
    except Exception:
        loaded = {}
    _ONLINE_AR_CACHE = loaded
    return _ONLINE_AR_CACHE


def _save_online_ar_cache(cache: Dict[str, str]) -> None:
    try:
        tmp = f"{_ONLINE_CACHE_PATH}.tmp.{os.getpid()}.{threading.get_ident()}"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(cache, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, _ONLINE_CACHE_PATH)
    except Exception:
        pass


def _translate_online_en_to_ar(text: str) -> Optional[str]:
    """Best-effort cached English->Arabic translation for notification text."""
    raw = unicodedata.normalize("NFKC", str(text or "")).strip()
    if not raw or not contains_latin(raw):
        return None
    cache_key = _normalize_en(raw) or raw.lower()
    with _ONLINE_CACHE_LOCK:
        cache = _load_online_ar_cache()
        cached = cache.get(cache_key)
        if cached:
            return cached

    q = urllib.parse.quote(raw)
    translated: Optional[str] = None
    headers = {"User-Agent": "Mozilla/5.0"}

    # Primary: translate.googleapis.com gtx
    try:
        url = (
            "https://translate.googleapis.com/translate_a/single"
            f"?client=gtx&sl=en&tl=ar&dt=t&q={q}"
        )
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        if isinstance(data, list) and data and isinstance(data[0], list):
            cand = "".join(
                str(seg[0]) for seg in data[0] if isinstance(seg, list) and seg and seg[0]
            ).strip()
            if cand and _has_arabic_letter(cand):
                translated = cand
    except Exception:
        translated = None

    # Fallback: clients5.google.com
    if not translated:
        try:
            url = (
                "https://clients5.google.com/translate_a/t"
                f"?client=dict-chrome-ex&sl=en&tl=ar&q={q}"
            )
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=4) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            cand = ""
            if isinstance(data, list) and data:
                if isinstance(data[0], list) and data[0]:
                    cand = str(data[0][0]).strip()
                elif isinstance(data[0], str):
                    cand = str(data[0]).strip()
            elif isinstance(data, str):
                cand = data.strip()
            if cand and _has_arabic_letter(cand):
                translated = cand
        except Exception:
            translated = None

    if translated:
        with _ONLINE_CACHE_LOCK:
            cache = _load_online_ar_cache()
            cache[cache_key] = translated
            _save_online_ar_cache(cache)
    return translated


def _translate_english_segments(text: str) -> Optional[str]:
    """Translate separated English value parts (e.g. 'Male | Female')."""
    s = str(text or "").strip()
    for sep in _BILINGUAL_PIPES + _BILINGUAL_SLASHES + _BILINGUAL_DASHES + (",", "،"):
        if sep in s:
            parts = [p.strip() for p in s.split(sep) if p.strip()]
            if len(parts) < 2:
                continue
            translated_parts: List[str] = []
            ok = True
            for part in parts:
                tr = _translate_english_phrase(part)
                if not tr:
                    ok = False
                    break
                translated_parts.append(tr)
            if ok and translated_parts:
                # Drop duplicate translations (e.g. "yes - yes").
                unique: List[str] = []
                for part in translated_parts:
                    if part not in unique:
                        unique.append(part)
                if sep in (",", "،"):
                    joiner = "، "
                elif sep.strip() == "/":
                    joiner = " / "
                else:
                    joiner = " | "
                return joiner.join(unique)
    return None


def to_arabic_value(
    value: Any,
    label: Optional[str] = None,
    preserve_names: bool = True,
    use_online_fallback: bool = False,
) -> str:
    """Return a clean Arabic display value for the Arabic interface.

    Proper names (when *preserve_names* is true and *label* looks like a name
    field), phone numbers, IDs, links, emails, dates and numeric values are
    preserved as-is.  Bilingual stored pairs are reduced to their Arabic side;
    pure English values are translated using local dictionaries.
    """
    if value is None:
        return ""
    raw = unicodedata.normalize("NFKC", str(value)).strip()
    if raw == "" or raw.lower() in _MISSING:
        return raw
    if preserve_names and label and is_name_field(label):
        return raw
    if label and is_phone_or_link_field(label):
        return raw
    if _looks_non_translatable(raw):
        return raw

    has_ar = _has_arabic_letter(raw)
    has_lat = contains_latin(raw)

    if has_ar and not has_lat:
        return re.sub(r"\s+", " ", raw).strip()

    if has_ar:
        arabic_part = _extract_arabic_side(raw, label)
        if not arabic_part and "(" in raw:
            # "Company (شركة)" -> prefer Arabic parenthetical when the rest is
            # English; "الحالة (STATUS)" -> drop the Latin parenthetical.
            paren_matches = re.findall(r"\(([^)]*)\)", raw)
            ar_paren = next((p.strip() for p in paren_matches if _has_arabic_letter(p)), "")
            outside = re.sub(r"\([^)]*\)", " ", raw).strip()
            if ar_paren and not _has_arabic_letter(outside):
                arabic_part = ar_paren
            elif not ar_paren:
                stripped_parens = re.sub(r"\s*\([^)]*[A-Za-z][^)]*\)", "", raw).strip()
                if stripped_parens and _has_arabic_letter(stripped_parens):
                    arabic_part = stripped_parens
        candidate = arabic_part if arabic_part else raw
        if label and is_nationality_field(label):
            candidate = _strip_trailing_country_code(candidate)
        cleaned = _clean_mixed_arabic(candidate, label)
        if _has_arabic_letter(cleaned):
            if use_online_fallback and contains_latin(cleaned):
                online = _translate_online_en_to_ar(cleaned)
                if online and _has_arabic_letter(online):
                    return online
            return cleaned
        if use_online_fallback and contains_latin(raw):
            online = _translate_online_en_to_ar(raw)
            if online and _has_arabic_letter(online):
                return online
        return raw

    # Pure Latin / English value.
    working = raw
    if label and is_nationality_field(label):
        working = _strip_trailing_country_code(working)
    # Stored nationalities sometimes carry a trailing ISO country code
    # (e.g. "Nepali NP", "Filipino PH").  Strip an uppercase code suffix only
    # when the remaining prefix translates, so proper names stay untouched.
    candidates: List[str] = [working]
    m_code = re.match(r"^(.*\S)\s+[A-Z]{2,3}$", working)
    if m_code and contains_latin(m_code.group(1)):
        candidates.insert(0, m_code.group(1).strip())
    for cand in candidates:
        exact = _lookup_exact(cand)
        if exact:
            return exact
        segmented = _translate_english_segments(cand)
        if segmented:
            return segmented
        translated = _translate_english_phrase(cand)
        if translated:
            return translated
    if use_online_fallback and contains_latin(working):
        online = _translate_online_en_to_ar(working)
        if online and _has_arabic_letter(online):
            return online
    return raw


def to_arabic_label(label: Any) -> str:
    """Return the Arabic label/question for a column header."""
    raw = unicodedata.normalize("NFKC", str(label or "")).strip()
    if not raw:
        return ""
    if _has_arabic_letter(raw):
        if contains_latin(raw):
            arabic_part = _extract_arabic_side(raw)
            if arabic_part:
                cleaned = _clean_mixed_arabic(arabic_part)
                if _has_arabic_letter(cleaned):
                    return cleaned
            # "Company (شركة)" style headers -> prefer the Arabic parenthetical.
            m_ar_paren = re.search(r"\(([^)]*[\u0600-\u06FF][^)]*)\)", raw)
            if m_ar_paren and _has_arabic_letter(m_ar_paren.group(1)):
                return re.sub(r"\s+", " ", m_ar_paren.group(1)).strip()
            # "الحالة (STATUS)" style headers -> drop Latin parentheticals/tokens.
            cleaned = re.sub(r"\s*\([^)]*[A-Za-z][^)]*\)", "", raw)
            cleaned = _clean_mixed_arabic(cleaned)
            cleaned = re.sub(r"[A-Za-z][A-Za-z '\-]*", " ", cleaned)
            cleaned = re.sub(r"\s+", " ", cleaned).strip(" -–—|/()")
            if _has_arabic_letter(cleaned):
                return cleaned
        return re.sub(r"\s+", " ", raw).strip()
    exact = _lookup_label_exact(raw)
    if exact:
        return exact
    translated = _translate_english_label_phrase(raw)
    if translated:
        return translated
    translated = _translate_english_phrase(raw)
    if translated:
        if contains_latin(translated):
            cleaned = re.sub(r"[A-Za-z][A-Za-z '\-]*", " ", translated)
            cleaned = re.sub(r"\s+", " ", cleaned).strip(" -–—|/()")
            if _has_arabic_letter(cleaned):
                return cleaned
        else:
            return translated
    return raw


_TRAILING_EMOJI_RE = re.compile(
    r"(\s*(?:[\U0001F1E6-\U0001F1FF]{2}|[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F])+)\s*$"
)


def localize_arabic_body(body: Any, use_online_fallback: bool = False) -> str:
    """Localize values inside an Arabic notification body line by line.

    Lines are expected in the app's ``"<label> : <value>"`` layout (optional
    emoji/flag prefixes).  Proper names, company/contact names, phone numbers
    and links stay unchanged because the localized label is passed as context
    to :func:`to_arabic_value`.  English bodies are never passed here.
    """
    text = str(body or "")
    if not text or not contains_latin(text):
        return text
    out_lines: List[str] = []
    for line in text.splitlines():
        if not contains_latin(line):
            out_lines.append(line)
            continue
        m = re.match(r"^(\s*)([^:：]+?)(\s*[:：]\s*)(.*)$", line)
        if not m:
            out_lines.append(line)
            continue
        lead, label_part, sep, value_part = m.groups()
        if not label_part or "http" in label_part.lower():
            out_lines.append(line)
            continue
        try:
            label_localized = to_arabic_label(label_part) or label_part
        except Exception:
            label_localized = label_part

        def _loc_value(v: str, lab: Optional[str]) -> str:
            if not v or not re.search(r"[A-Za-z]", v):
                return v
            trailing_emoji = ""
            core_val = v
            m_em = _TRAILING_EMOJI_RE.search(v)
            if m_em:
                trailing_emoji = m_em.group(1)
                core_val = v[: m_em.start()].rstrip()
            try:
                loc = to_arabic_value(
                    core_val,
                    label=lab,
                    use_online_fallback=use_online_fallback,
                )
                return (loc or core_val) + trailing_emoji
            except Exception:
                return v

        # Compact layouts can pack another field after " | <emoji> <value>".
        extra_split = re.split(
            r"(\s+\|\s+(?=[\U0001F000-\U0001FAFF\u2600-\u27BF]))",
            value_part,
            maxsplit=1,
        )
        if len(extra_split) == 3:
            first_val, extra_sep, extra_val = extra_split
            extra_val = _loc_value(extra_val, None)
            value_localized = _loc_value(first_val, label_localized) + extra_sep + extra_val
        else:
            value_localized = _loc_value(value_part, label_localized)
        out_lines.append(f"{lead}{label_localized}{sep}{value_localized}")
    return "\n".join(out_lines)
