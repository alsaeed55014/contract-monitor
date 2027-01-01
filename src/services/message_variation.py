"""
src/services/message_variation.py
===================================
محرك إعادة صياغة وتنويع الرسائل الذكي لمكافحة حظر واتساب 2026
يقوم بتغيير صيغة كل رسالة بشكل تلقائي مع الحفاظ الكامل على المعنى الأصلي والمحتوى المطلوب.
"""

import hashlib
import random
import re

GENERIC_CUSTOMER_LABELS = {
    "", "-", "--", "---", "—", ".", "..", "...",
    "nan", "none", "null", "n/a", "na",
    "عميل", "العميل", "عميلنا العزيز", "غير محدد", "غير محددة", "غير معروف",
    "لا يوجد", "لايوجد", "بدون", "مجهول",
    "client", "customer", "valued customer", "valued client", "unknown", "unspecified",
}

EMP_SIG_CLOSINGS = (
    "وتفضلوا بقبول خالص التحية والتقدير",
    "وتفضلوا بقبول فائق الاحترام والتقدير",
    "وتفضلوا بقبول وافر التحية والتقدير",
    "وتقبلوا فائق التحية والتقدير",
    "وتقبلوا وافر التحية والتقدير",
    "ولكم منّا خالص التحية والتقدير",
    "ولكم منا خالص التحية والتقدير",
    "مع خالص التحية والتقدير",
    "مع جزيل الشكر والتقدير",
    "مع أطيب التحيات والتقدير",
    "مع أطيب التحيات",
    "مع فائق الاحترام والتقدير",
    "مع فائق الاحترام",
    "مع الفائق الاحترام والتقدير",
    "مع خالص التقدير والاحترام",
    "شاكرين ومقدرين",
    "دمتم بخير",
)

EMP_SIG_RE = re.compile(
    r'\n*((?:' + '|'.join(EMP_SIG_CLOSINGS) + r')[،,]?\s*\n+(?:\*{1,2})?أبو فهد(?:\*{1,2})?\s*\n+HR(?:\s*\|\s*الموارد البشرية)?)\s*$'
)

DEFAULT_EMP_SIGNATURE_BLOCK = (
    "وتفضلوا بقبول خالص التحية والتقدير،\n\n"
    "*أبو فهد*\n"
    "HR | الموارد البشرية"
)

OLD_DEFAULT_EMP_MESSAGE = (
    "مرحباً {Name}،\n\n"
    "نأمل أن تكونوا بخير.\n"
    "يسعدنا خدمتكم في توفير أفضل الكوادر المهنية والعمالة المناسبة لمتطلباتكم بأسرع وقت.\n\n"
    "للتواصل والاستفسار يرجى الرد على هذه الرسالة.\n\n"
    "مع خالص التحية والتقدير،\nأبو فهد\nHR"
)

DEFAULT_EMP_MESSAGE = (
    "مرحباً أستاذ/ة {Name}،\n\n"
    "تحية طيبة وبعد،\n\n"
    "نأمل أن تكونوا بخير.\n\n"
    "يسرّنا تقديم خدماتنا في توفير الكفاءات المهنية والكوادر المؤهلة بما يتناسب مع احتياجات منشأتكم ومتطلباتها التشغيلية.\n\n"
    "نود إفادتكم بتوفر *عاملة باريستا فلبينية*، لديها خبرة عملية تمتد إلى *3 سنوات*، ومتاحة حالياً في مدينة الرياض، مع إمكانية نقل الكفالة (النقلة الأولى).\n\n"
    "نسعد بفرصة التعاون معكم، ونتطلع إلى تلبية احتياجاتكم من الكوادر البشرية بكل احترافية وسرعة.\n\n"
    "للاستفسار أو طلب مزيد من التفاصيل، نرجو التكرم بالرد على هذه الرسالة.\n\n"
    + DEFAULT_EMP_SIGNATURE_BLOCK
)

_COMPANY_HINT_RE = re.compile(
    r'(?:^|\s)(?:شركة|شركه|مؤسسة|مؤسسه|مؤسس|منشأة|منشاة|مطعم|كوفي|كافيه|مقهى|مقاهي|'
    r'مصنع|مركز|مكتب|متجر|مجموعة|معرض|فندق|منتجع|محمصة|محمصه|مخبز|حلويات|عصائر|'
    r'مشغل|صالون|عيادة|مستشفى|صيدلية|مجمع|إدارة|مخابز|مطبخ|مؤسسات|شركات)(?:\s|$)|'
    r'\b(?:company|corp|corporation|llc|ltd|est|establishment|cafe|coffee|roastery|'
    r'restaurant|bakery|group|inc|co\.?|hotel|clinic|center|centre|store|shop)\b',
    re.IGNORECASE,
)

_PERSON_TITLE_PREFIX_RE = re.compile(
    r'^(?:أستاذ\s*/\s*ة|أستاذة|أستاذ|الأستاذة|الأستاذ|المهندس|المهندسة|أ\s*[/.])\s+',
    re.IGNORECASE,
)

_COMPANY_PREFIX_RE = re.compile(r'^(?:عميلنا\s+العزيز|السادة)\s*[،,:-]?\s*')

_OPENING_GREETING_LINE_RE = re.compile(
    r'^(?P<lead>\s*)(?:'
    r'\{(?:Greeting|التحية)\}'
    r'|(?:مرحبا|مرحباً|أهلا|أهلاً|أهلاً وسهلاً|السلام عليكم(?:\s+ورحمة الله وبركاته)?|حياكم الله)?'
    r'\s*(?:عميلنا\s+العزيز|السادة)?'
    r'\s*(?:أستاذ\s*/\s*ة|أستاذة|أستاذ|الأستاذة|الأستاذ|الأخ|الأخت|السيد|السيدة|الأفاضل)?'
    r'\s*\{(?:Name|name|الاسم)\}'
    r')\s*[،,:!.]?',
    re.IGNORECASE,
)


def is_meaningful_customer_label(val) -> bool:
    """True when a company/responsible/client label carries a real non-generic value."""
    s = str(val or "").strip()
    if not s:
        return False
    if s.lower() in GENERIC_CUSTOMER_LABELS:
        return False
    if not re.sub(r'[\s\-_.,،؛:/\\|]+', '', s):
        return False
    return True


def looks_like_company_name(label: str) -> bool:
    """Heuristic detection for company/establishment/venue names when stored in a generic name field."""
    s = str(label or "").strip()
    if not s:
        return False
    return bool(_COMPANY_HINT_RE.search(s))


def _clean_company_label(label: str) -> str:
    s = _COMPANY_PREFIX_RE.sub("", str(label or "").strip()).strip()
    return s.rstrip("،, ")


def _clean_responsible_label(label: str) -> str:
    s = _PERSON_TITLE_PREFIX_RE.sub("", str(label or "").strip()).strip()
    return s.rstrip("،, ")


def classify_employer_target(target, is_ar: bool = True) -> tuple[str, str]:
    """Classify an employer target into ('company' | 'responsible' | 'generic', clean_label)."""
    if not isinstance(target, dict):
        return "generic", ""

    raw_name = str(target.get("name", "") or "").strip()
    if target.get("_name_edited") and is_meaningful_customer_label(raw_name):
        if raw_name in ("عميلنا العزيز", "Valued Customer", "Valued Client"):
            return "generic", ""
        if raw_name.startswith("عميلنا العزيز"):
            cleaned = _clean_company_label(raw_name)
            return ("company", cleaned) if is_meaningful_customer_label(cleaned) else ("generic", "")
        if looks_like_company_name(raw_name):
            return "company", _clean_company_label(raw_name)
        return "responsible", _clean_responsible_label(raw_name)

    comp = _clean_company_label(target.get("company", ""))
    if is_meaningful_customer_label(comp):
        return "company", comp

    resp = _clean_responsible_label(target.get("responsible", ""))
    if is_meaningful_customer_label(resp):
        if looks_like_company_name(resp):
            return "company", _clean_company_label(resp)
        return "responsible", resp

    if is_meaningful_customer_label(raw_name):
        if raw_name.startswith("عميلنا العزيز"):
            cleaned = _clean_company_label(raw_name)
            return ("company", cleaned) if is_meaningful_customer_label(cleaned) else ("generic", "")
        if looks_like_company_name(raw_name):
            return "company", _clean_company_label(raw_name)
        return "responsible", _clean_responsible_label(raw_name)

    return "generic", ""


def resolve_employer_display_name(
    company: str = "",
    responsible: str = "",
    name: str = "",
    is_ar: bool = True,
) -> str:
    """Resolve clean short entity display name: company -> responsible -> fallback 'عميلنا العزيز'."""
    for candidate in (company, responsible, name):
        val = str(candidate or "").strip()
        if is_meaningful_customer_label(val):
            return val
    return "عميلنا العزيز" if is_ar else "Valued Customer"


def format_employer_greeting_line(target, is_ar: bool = True) -> tuple[str, str, str]:
    """Return (kind, display_label, formatted_greeting_line) for an employer message.

    Rules:
    - Company/establishment -> 'عميلنا العزيز <اسم الشركة أو المؤسسة>،'
    - Responsible person (without company) -> 'مرحباً أستاذ/ة <اسم المسؤول>،'
    - Neither exists -> 'عميلنا العزيز،'
    """
    kind, label = classify_employer_target(target, is_ar=is_ar)
    if is_ar:
        if kind == "company":
            return kind, label, f"عميلنا العزيز {label}،"
        if kind == "responsible":
            return kind, label, f"مرحباً أستاذ/ة {label}،"
        return "generic", "عميلنا العزيز", "عميلنا العزيز،"

    if kind == "company":
        return kind, label, f"Dear Valued Client {label},"
    if kind == "responsible":
        return kind, label, f"Hello Mr./Ms. {label},"
    return "generic", "Valued Customer", "Dear Valued Customer,"


def normalize_whatsapp_bold(text: str) -> str:
    """Convert Markdown double-asterisks **word** into single-asterisk WhatsApp bold *word*."""
    if not text:
        return ""
    return re.sub(r'\*\*([^\n*]+?)\*\*', r'*\1*', str(text))


class MessageVariationEngine:
    """
    محرك صياغة المتغيرات والمعاني للرسائل (Anti-Ban Paraphrasing Engine)
    يتعرف على الكلمات والعبارات باللغتين العربية والإنجليزي ويرتب مرادفات متكافئة بالمعنى.
    """

    # قاموس المرادفات العربية الحافظة للمعنى
    AR_SYNONYMS = [
        # التحيات
        (r'\b(مرحبا|مرحباً|أهلاً|اهلا|أهلا|تحية طيبة|السلام عليكم|السلام عليكم ورحمة الله وبركاته)\b', 
         ['مرحباً بك', 'أهلاً وسهلاً', 'تحية طيبة وبعد', 'السلام عليكم ورحمة الله وبركاته', 'أهلاً بك', 'حياكم الله', 'السلام عليكم']),
        
        # السؤال عن الحال والافتتاحية
        (r'(أتمنى أن تكون بخير|نأمل أن تكون بأتم الصحة|أتمنى لك دوام الصحة والعافية|نأمل أن تكون بأفضل حال|أتمنى لك يوماً سعيداً)',
         ['أتمنى أن تكون بأفضل حال', 'نأمل أن تكون بأتم الصحة والعافية', 'أتمنى لك يوماً موفقاً وسعيداً', 'نأمل أن تكون بخير وعافية', 'أتمنى لك دوام الصحة والعافية']),
        
        # التقييم والفحص
        (r'(نعلمكم بأنا نقيّم|نعمل على تقييم|نقوم بمراجعة|فريقنا يفحص حالياً|نعمل حالياً على مطابقة|يجري حالياً فحص|نحن بصدد مراجعة|نعمل على مراجعة)',
         ['فريقنا يعمل حالياً على تقييم', 'نقوم بمراجعة وفحص', 'يجري حالياً تقييم ومطابقة', 'نعمل بجدية على مراجعة', 'يسعدنا فحص وتقييم']),
        
        # المتقدمين / المرشحين
        (r'\b(المرشحين|المتقدمين|الكوادر|الكفاءات|السير الذاتية|طلبات التوظيف)\b',
         ['المرشحين', 'المتقدمين للعمل', 'الكوادر والخبرات', 'الكفاءات المتقدمة', 'الملفات والكوادر']),
        
        # الوظائف / الشواغر
        (r'(الوظائف المتاحة|الفرص الوظيفية|الشواغر الوظيفية|عروض العمل|المناصب الشاغرة|فرص العمل المتاحة)',
         ['الفرص الوظيفية المتاحة لديّنا', 'الشواغر الوظيفية الحالية', 'عروض وفرص العمل المتوفرة', 'المناصب الوظيفية المتاحة', 'فرص العمل الجديدة']),
        
        # الاستفسار والرغبة
        (r'(لمعرفة ما إذا كنت باحثاً عن عمل|لتأكيد مدى تفرغك حالياً|لمعرفة رغبتك بالانضمام|للتأكد من إمكانية انضمامك|لتحديد مدى جاهزيتك للعمل|للتحقق من رغبتك بالتوظيف)',
         ['ولمعرفة مدى رغبتك وتفرغك للانضمام', 'وللتأكد مما إذا كنت ما زلت باحثاً عن فرصة عمل', 'ولمعرفة مدى جاهزيتك وتواجدك حالياً', 'وللتأكد من رغبتك في متابعة إجراءات التوظيف']),

        # الطلب والرجاء
        (r'\b(يرجى|نرجو|برجاء|تكرم بـ|لطفاً|نأمل تكرمك بـ|نرجو تكرمكم بـ)\b',
         ['يرجى التكرم بـ', 'نرجو منكم', 'نأمل تكرمكم بـ', 'لطفاً', 'برجاء تكرمكم بـ']),
         
        # الرد والتأكيد
        (r'(الرد بـ|الإجابة بـ|التأكيد بـ|إفادتنا بـ|إرسال رد بـ)',
         ['التأكيد بإرسال', 'الرد عبر اختيار', 'إفادتنا بـ', 'الإجابة بكلمة']),

        # خيارات الرد
        (r'(نعم – يرجى الاستمرار|نعم – مهتم ومتاح|نعم – أنا متاح|نعم – ارغب بالتواصل)',
         ['نعم – استمر معي', 'نعم – مهتم ومتاح حالياً', 'نعم – أنا متاح للعمل', 'نعم – أرغب بالمتابعة']),

        (r'(لا – غير متاح حالياً|لا – غير مهتم|لا – لست متاحاً|لا – لست باحثاً عن عمل)',
         ['لا – غير متاح في الوقت الحالي', 'لا – لست باحثاً عن فرصة حالياً', 'لا – غير مهتم حالياً', 'لا – لا تناسبني حالياً']),

        # مشاركة الرسالة
        (r'(في حال عدم رغبتك، يسعدنا مشاركة الرسالة مع صديق|إذا لم تكن باحثاً عن عمل، نرجو تكرمك بإعادة إرسال الرسالة|إذا كنت غير متاح، يسعدنا تحويل هذه الفرصة لأحد أصدقائك)',
         ['في حال عدم تفرغك، نقدّر جداً مشاركة هذه الفرصة مع زميل أو صديق يبحث عن عمل', 'إذا لم تكن باحثاً عن عمل حالياً، يسعدنا إرسال الرسالة لأحد معارفك المهتمين بالتوظيف', 'في حال عدم رغبتك بالانضمام، نرجو التكرم بمشاركة الإعلان مع أصدقائك الباحثين عن عمل']),

        # خاتمة الشكر والتوقيع
        (r'(مع جزيل الشكر والتقدير|مع أطيب التحيات|دمتم بخير|شاكرين ومقدرين|مع خالص التحية والتقدير|مع الفائق الاحترام والتقدير|مع فائق الاحترام)',
         ['مع جزيل الشكر والتقدير', 'مع أطيب التحيات وأرقها', 'شاكرين ومقدرين حسن تعاونكم', 'مع خالص التقدير والاحترام', 'دمتم بكل خير وعافية', 'مع فائق الاحترام والتقدير']),
    ]

    # قاموس المرادفات الإنجليزية الحافظة للمعنى
    EN_SYNONYMS = [
        (r'\b(Hello|Hi|Greetings|Dear)\b',
         ['Hello', 'Hi', 'Greetings', 'Dear', 'Good day']),
        
        (r'(I hope you are doing well|I hope this message finds you well|Wishing you a productive day|Hope you are having a great day|Trust you are doing well)',
         ['I hope you are doing well.', 'I hope this message finds you in good health.', 'Wishing you a productive and successful day.', 'Trust you are having a great day ahead.', 'Hope all is well with you.']),
        
        (r'\b(evaluating|reviewing|assessing|considering|matching)\b',
         ['evaluating', 'reviewing', 'assessing', 'considering', 'matching']),
        
        (r'\b(candidates|applicants|profiles|talents)\b',
         ['candidates', 'applicants', 'profiles', 'talents']),
        
        (r'(job opportunities|career opportunities|open positions|available roles)',
         ['job opportunities', 'career opportunities', 'open positions', 'available roles']),
        
        (r'(if you are still looking for a position|if you are still open to new opportunities|if you are currently seeking employment|if you are available for hire)',
         ['if you are still actively seeking a position.', 'if you are currently open to new job opportunities.', 'if you are available for new employment options.', 'if you are still interested in a new role.']),

        (r'(Best regards|Kind regards|Warm regards|Sincerely|With respect)',
         ['Best regards', 'Kind regards', 'Warm regards', 'Sincerely', 'With respect']),
    ]

    # قوالب تنويع رسائل العملاء والشركات مع الحفاظ التام على المعنى والبنية العربية السليمة
    AR_EMPLOYER_CLAUSES = [
        # 1. التحية الافتتاحية بعد السطر الأول
        (r'(?m)^[ \t]*(?:تحية طيبة وبعد|السلام عليكم ورحمة الله وبركاته|تحية طيبة عطرة وبعد|نهديكم أطيب التحيات|أطيب التحيات وبعد)[،,]?[ \t]*$', [
            "تحية طيبة وبعد،",
            "السلام عليكم ورحمة الله وبركاته،",
            "تحية طيبة عطرة وبعد،",
            "نهديكم أطيب التحيات،",
            "أطيب التحيات وبعد،",
        ]),
        # 2. جملة السؤال عن الحال
        (r'نأمل أن تكونوا بخير\.?', [
            "نأمل أن تكونوا بخير.",
            "نأمل أن تكونوا بأتم الصحة والعافية.",
            "نتمنى لكم دوام الصحة والتوفيق.",
            "نرجو أن تكونوا في أفضل حال.",
            "آملين أن تكونوا بخير وعافية.",
            "نتمنى لكم يوماً موفقاً ومثمراً.",
        ]),
        # 3. فقرة التعريف بالخدمات (3 مقاطع متوافقة نحوياً بالكامل)
        (r'يسر[ّ]?نا تقديم خدماتنا في', [
            "يسرّنا تقديم خدماتنا في",
            "يسعدنا دعم منشأتكم عبر",
            "نتشرف بخدمتكم في مجال",
            "يسرّنا أن نضع بين أيديكم خدماتنا في",
            "يسعدنا التعاون معكم في",
        ]),
        (r'توفير الكفاءات المهنية والكوادر المؤهلة', [
            "توفير الكفاءات المهنية والكوادر المؤهلة",
            "استقطاب الكفاءات المهنية والكوادر المؤهلة",
            "تأمين أفضل الكوادر المؤهلة والخبرات المهنية",
            "ترشيح الكفاءات المدربة والكوادر البشرية المؤهلة",
            "توفير الكوادر العملية والخبرات المهنية المميزة",
        ]),
        (r'بما يتناسب مع احتياجات منشأتكم ومتطلباتها التشغيلية\.?', [
            "بما يتناسب مع احتياجات منشأتكم ومتطلباتها التشغيلية.",
            "بما يلبّي احتياجات منشأتكم ومتطلبات التشغيل لديكم.",
            "بما يتوافق مع احتياجات منشأتكم ومتطلباتها العملية.",
            "وفقاً لمتطلبات العمل واحتياجات منشأتكم التشغيلية.",
            "بما يواكب تطلعات منشأتكم ومتطلباتها التشغيلية.",
        ]),
        # 4. فقرة عرض الكادر المتاح (تحافظ على نوع الكادر، الجنسية، الخبرة، المدينة، نقل الكفالة بدقة)
        (r'نود إفادتكم بتوفر', [
            "نود إفادتكم بتوفر",
            "يسعدنا إبلاغكم بتوفر",
            "نحيطكم علماً بتوفر",
            "يسرّنا إشعاركم بتوفر",
            "نود إعلامكم حالياً بتوفر",
        ]),
        (r'لديها خبرة عملية تمتد إلى', [
            "لديها خبرة عملية تمتد إلى",
            "تتمتع بخبرة عملية تصل إلى",
            "تمتلك خبرة مهنية تمتد إلى",
            "لديها خبرة ميدانية قدرها",
            "ذات خبرة عملية تبلغ",
        ]),
        (r'لديه خبرة عملية تمتد إلى', [
            "لديه خبرة عملية تمتد إلى",
            "يتمتع بخبرة عملية تصل إلى",
            "يمتلك خبرة مهنية تمتد إلى",
            "لديه خبرة ميدانية قدرها",
        ]),
        (r'ومتاحة حالياً في', [
            "ومتاحة حالياً في",
            "وهي متواجدة حالياً في",
            "وجاهزة للعمل حالياً في",
            "وموجودة في الوقت الحالي في",
            "ومتوفرة حالياً في",
        ]),
        (r'ومتاح حالياً في', [
            "ومتاح حالياً في",
            "وهو متواجد حالياً في",
            "وجاهز للعمل حالياً في",
            "وموجود في الوقت الحالي في",
            "ومتوفر حالياً في",
        ]),
        (r'مع إمكانية نقل الكفالة\s*\(النقلة الأولى\)\.?', [
            "مع إمكانية نقل الكفالة (النقلة الأولى).",
            "وتتوفر إمكانية نقل الكفالة (النقلة الأولى).",
            "مع توفر خيار نقل الكفالة (النقلة الأولى).",
            "علماً بإمكانية نقل الكفالة (النقلة الأولى).",
            "بالإضافة إلى إمكانية نقل الكفالة (النقلة الأولى).",
        ]),
        (r'مع إمكانية نقل الكفالة\.?', [
            "مع إمكانية نقل الكفالة.",
            "وتتوفر إمكانية نقل الكفالة.",
            "مع توفر خيار نقل الكفالة.",
            "علماً بإمكانية نقل الكفالة.",
        ]),
        # 5. فقرة التعاون والجاهزية
        (r'نسعد بفرصة التعاون معكم[،,]?', [
            "نسعد بفرصة التعاون معكم،",
            "يسعدنا كثيراً التعاون المثمر معكم،",
            "نرحب دوماً بفرصة التعاون معكم،",
            "نتشرف بالتعاون والشراكة معكم،",
            "يسرّنا دائماً العمل والتعاون معكم،",
        ]),
        (r'ونتطلع إلى تلبية احتياجاتكم من الكوادر البشرية بكل احترافية وسرعة\.?', [
            "ونتطلع إلى تلبية احتياجاتكم من الكوادر البشرية بكل احترافية وسرعة.",
            "ونحرص على تلبية متطلباتكم من الكفاءات المهنية بأعلى سرعة واحترافية.",
            "ونتطلع لخدمتكم في توفير احتياجاتكم من الكوادر المؤهلة بكل مهنية.",
            "ونلتزم بتوفير احتياجاتكم من الكفاءات البشرية بدقة وسرعة.",
            "ونسعى دائماً لتغطية احتياجاتكم من الكوادر المهنية بأفضل جودة وسرعة.",
        ]),
        # 6. فقرة الدعوة للتواصل والرد
        (r'للاستفسار أو طلب مزيد من التفاصيل[،,]?', [
            "للاستفسار أو طلب مزيد من التفاصيل،",
            "لأي استفسار أو لمعرفة تفاصيل أكثر،",
            "لطلب تفاصيل إضافية أو لأي استفسار،",
            "في حال رغبتكم في الاستفسار أو معرفة المزيد،",
            "للتواصل وطلب مزيد من التفاصيل،",
        ]),
        (r'نرجو التكرم بالرد على هذه الرسالة\.?', [
            "نرجو التكرم بالرد على هذه الرسالة.",
            "يرجى التكرم بالرد مباشرة على هذه الرسالة.",
            "يسعدنا استقبال ردكم عبر هذه الرسالة.",
            "نأمل التكرم بإفادتنا عبر الرد على هذه الرسالة.",
            "نتشرف بتواصلكم من خلال الرد على هذه المحادثة.",
        ]),
        # 7. خاتمة التوقيع (تتنوع مع بقاء توقيع أبو فهد ثابتاً أسفلها)
        (r'(?m)^[ \t]*(?:وتفضلوا بقبول خالص التحية والتقدير|مع خالص التحية والتقدير|وتفضلوا بقبول فائق الاحترام والتقدير|وتقبلوا وافر التحية والتقدير|ولكم من[ّ]?ا خالص التحية والتقدير)[،,]?[ \t]*$', [
            "وتفضلوا بقبول خالص التحية والتقدير،",
            "وتفضلوا بقبول فائق الاحترام والتقدير،",
            "مع خالص التحية والتقدير،",
            "وتقبلوا فائق التحية والتقدير،",
            "ولكم منّا خالص التحية والتقدير،",
        ]),
    ]

    # بدائل عامة آمنة في حال كتب المستخدم نصاً مخصصاً بالكامل لرسائل العملاء
    _CUSTOM_AR_FALLBACK_SYNONYMS = [
        (r'(?:يسعدنا|يسر[ّ]?نا)\s+(?:خدمتكم|التعاون معكم)', [
            "يسعدنا خدمتكم", "يسرّنا التعاون معكم", "نتشرف بخدمتكم", "يسرّنا دعمكم",
        ]),
        (r'(?:أفضل الكوادر المهنية|الكفاءات المهنية والعمالة)', [
            "أفضل الكوادر المهنية", "الكفاءات المؤهلة", "أبرز الخبرات المهنية", "الكوادر المدربة",
        ]),
        (r'(?:بأسرع وقت|في أسرع وقت)', [
            "بأسرع وقت", "في أقرب وقت", "بسرعة واحترافية", "بأعلى سرعة ممكنة",
        ]),
        (r'(?:للتواصل والاستفسار|للاستفسار والتواصل)', [
            "للتواصل والاستفسار", "لأي استفسار أو تواصل", "لمزيد من التفاصيل والاستفسار",
        ]),
        (r'(?:يرجى الرد على هذه الرسالة|نرجو الرد على هذه الرسالة)', [
            "يرجى الرد على هذه الرسالة", "نرجو التكرم بالرد على هذه الرسالة", "يسعدنا تلقي ردكم على هذه المحادثة",
        ]),
    ]

    @classmethod
    def parse_spintax(cls, text: str, rng: random.Random = None) -> str:
        """تحليل الـ Spintax المكتوب مثل {خيار1|خيار2|خيار3} واختيار خيار عشوائي"""
        if not text:
            return ""
        picker = rng.choice if rng is not None else random.choice
        pattern = r'\{([^{}]+)\}'
        while re.search(pattern, text):
            def repl(match):
                options = match.group(1).split('|')
                return picker(options)
            text = re.sub(pattern, repl, text)
        return text

    @classmethod
    def clean_text(cls, text: str) -> str:
        """إزالة أي رموز غير مرئية قد تؤدي لحظر الحساب"""
        if not text: return ""
        for ch in ['\u200b', '\u200c', '\u200d', '\ufeff', '\u200e', '\u200f', '\u202a', '\u202b', '\u202c', '\u202d', '\u202e', '\u2066', '\u2067', '\u2068', '\u2069']:
            text = text.replace(ch, '')
        return text

    @classmethod
    def _build_rng(cls, seed_key: str = None, msg_index: int = None, attempt: int = 0) -> random.Random:
        if seed_key is None and msg_index is None:
            return random.Random()
        raw_seed = f"{seed_key or ''}:{msg_index if msg_index is not None else ''}:{attempt}"
        digest = int(hashlib.sha256(raw_seed.encode("utf-8")).hexdigest()[:16], 16)
        return random.Random(digest)

    @classmethod
    def paraphrase_employer_message(
        cls,
        text: str,
        seed_key: str = None,
        msg_index: int = 0,
        exclude_hashes: set = None,
        vary: bool = True,
    ) -> str:
        """إعادة صياغة رسائل العملاء تلقائياً مع الحفاظ الكامل على المعنى لمنع حظر واتساب.

        تحمي سطر الترحيب الأول، وتوقيع أبو فهد الثابت، والمتغيرات والروابط، وتضمن تغيّر
        الصياغة بين الرسائل المتتالية عند تمرير ``msg_index`` أو ``exclude_hashes``.
        """
        if not text or not text.strip():
            return text

        cleaned_src = normalize_whatsapp_bold(cls.clean_text(str(text).replace("\r\n", "\n")))
        if not vary:
            return cls.parse_spintax(cleaned_src).strip()

        def _render_once(attempt: int) -> str:
            rng = cls._build_rng(seed_key=seed_key, msg_index=msg_index, attempt=attempt)
            lines = cleaned_src.split("\n")

            # 1) عزل سطر التحية الافتتاحي كي تبقى قواعد اسم الشركة/المسؤول/عميلنا العزيز دقيقة 100%
            first_idx = next((i for i, ln in enumerate(lines) if ln.strip()), None)
            greeting_line = ""
            if first_idx is not None:
                greeting_line = lines[first_idx]
                work_text = "\n".join(lines[first_idx + 1:])
            else:
                work_text = cleaned_src

            protected_tokens = []

            def protect_match(match):
                idx = len(protected_tokens)
                token = f"___EMP_PROT_{idx}___"
                protected_tokens.append(match.group(0))
                return token

            # حماية سطر توقيع أبو فهد الثابت وHR | الموارد البشرية مع الإبقاء على جملة الخاتمة قابلة للتنويع
            work_text = re.sub(
                r'(?m)^[ \t]*(?:\*{1,2})?أبو فهد(?:\*{1,2})?[ \t]*(?:\n+[ \t]*HR(?:\s*\|\s*الموارد البشرية)?[ \t]*)?$',
                protect_match,
                work_text,
            )
            # حماية الروابط والمتغيرات المربعة مثل {Name} أو {CV} (باستثناء Spintax المحتوي على |)
            work_text = re.sub(r'\{[^{}|]+\}', protect_match, work_text)
            work_text = re.sub(r'https?://[^\s]+', protect_match, work_text)

            matched_clauses = 0
            for clause_idx, (pattern, options) in enumerate(cls.AR_EMPLOYER_CLAUSES):
                def replace_clause(m, _opts=options, _cidx=clause_idx):
                    nonlocal matched_clauses
                    matched_clauses += 1
                    idx_pick = (int(msg_index or 0) + _cidx + attempt + rng.randrange(len(_opts))) % len(_opts)
                    chosen = _opts[idx_pick]
                    idx = len(protected_tokens)
                    token = f"___EMP_PROT_{idx}___"
                    protected_tokens.append(chosen)
                    return token

                work_text = re.sub(pattern, replace_clause, work_text)

            # إذا كانت الرسالة مخصصة بالكامل ولم تطابق القالب القياسي، فعّل مرادفات عامة آمنة
            if matched_clauses < 2:
                for clause_idx, (pattern, options) in enumerate(cls._CUSTOM_AR_FALLBACK_SYNONYMS):
                    def replace_fallback(m, _opts=options, _cidx=clause_idx):
                        idx_pick = (int(msg_index or 0) + _cidx + attempt + rng.randrange(len(_opts))) % len(_opts)
                        chosen = _opts[idx_pick]
                        idx = len(protected_tokens)
                        token = f"___EMP_PROT_{idx}___"
                        protected_tokens.append(chosen)
                        return token

                    work_text = re.sub(pattern, replace_fallback, work_text)

            work_text = cls.parse_spintax(work_text, rng=rng)
            for idx, original_val in enumerate(protected_tokens):
                work_text = work_text.replace(f"___EMP_PROT_{idx}___", original_val)

            full = f"{greeting_line}\n{work_text}" if greeting_line else work_text
            full = re.sub(r'\n{3,}', '\n\n', full)
            body_norm = re.sub(r'\n{3,}', '\n\n', normalize_whatsapp_bold(cls.clean_text(work_text))).strip()
            return normalize_whatsapp_bold(cls.clean_text(full)).strip(), body_norm

        candidate, body_norm = _render_once(attempt=0)
        if exclude_hashes is not None:
            for attempt in range(1, 12):
                b_hash = hashlib.sha256(body_norm.encode("utf-8")).hexdigest()[:16]
                if b_hash not in exclude_hashes:
                    break
                candidate, body_norm = _render_once(attempt=attempt)
        return candidate

    @classmethod
    def paraphrase(cls, text: str, seed_key: str = None) -> str:
        """
        الدالة الرئيسية لتغيير صياغة وتوليد مظهر فريد وطبيعي لكل رسالة مع الحفاظ الكامل على المعنى الأصلي.
        تتأكد من:
        1. حماية الروابط وأرقام الهواتف والمتغيرات {Name} و {CV}
        2. تطبيق استبدال المرادفات الذكية (Synonym Swapping)
        3. تحليل Spintax إن وجد
        4. تنظيف النص من أي أحرف مخفية
        """
        if not text or not text.strip():
            return text

        # التعرف التلقائي على رسائل العملاء/المنشآت لتفادي تداخل قاموس الباحثين عن عمل معها
        if any(marker in text for marker in ("توفير الكفاءات", "منشأتكم", "نقل الكفالة", "نود إفادتكم بتوفر", "عميلنا العزيز", "أستاذ/ة")):
            return cls.paraphrase_employer_message(text, seed_key=seed_key, vary=True)

        # 1. حماية المتغيرات والروابط عبر استبدالها بأسماء مؤقتة
        protected_tokens = []

        def protect_match(match):
            idx = len(protected_tokens)
            token = f"___PROT_TOKEN_{idx}___"
            protected_tokens.append(match.group(0))
            return token

        # حماية المتغيرات {Name}, {name}, {CV}, {cv}, إلخ
        temp_text = re.sub(r'\{[^{}|]+\}', protect_match, text)

        # حماية الروابط URLs
        temp_text = re.sub(r'https?://[^\s]+', protect_match, temp_text)

        # 2. تطبيق استبدال المرادفات العربية
        for pattern, options in cls.AR_SYNONYMS:
            def replace_ar(m):
                return random.choice(options)
            temp_text = re.sub(pattern, replace_ar, temp_text, flags=re.IGNORECASE)

        # 3. تطبيق استبدال المرادفات الإنجليزية
        for pattern, options in cls.EN_SYNONYMS:
            def replace_en(m):
                return random.choice(options)
            temp_text = re.sub(pattern, replace_en, temp_text, flags=re.IGNORECASE)

        # 4. تحليل Spintax المكتوب صراحة
        temp_text = cls.parse_spintax(temp_text)

        # 5. تنظيف أي أحرف مخفية
        temp_text = cls.clean_text(temp_text)

        # 6. استعادة المتغيرات والروابط المحمية
        for idx, original_val in enumerate(protected_tokens):
            token = f"___PROT_TOKEN_{idx}___"
            temp_text = temp_text.replace(token, original_val)

        return temp_text.strip()


def compose_employer_message(
    template_text: str,
    target,
    vary: bool = True,
    msg_index: int = 0,
    seed_key: str = None,
    exclude_hashes: set = None,
    is_ar: bool = True,
) -> str:
    """تركيب رسالة العميل النهائية بتطبيق قواعد الترحيب (الشركة / المسؤول / عميلنا العزيز)
    ثم تنويع الصياغة تلقائياً بنفس المعنى وضمان التوقيع المعتمد دون تكرار."""
    msg = str(template_text or "").replace("\r\n", "\n")
    msg = MessageVariationEngine.clean_text(normalize_whatsapp_bold(msg))
    if not msg.strip():
        return ""

    _msg_is_ar = True if re.search(r'[\u0600-\u06FF]', msg) else bool(is_ar)
    _kind, short_label, greeting_line = format_employer_greeting_line(target, is_ar=_msg_is_ar)

    if _OPENING_GREETING_LINE_RE.match(msg):
        msg = _OPENING_GREETING_LINE_RE.sub(lambda m: m.group("lead") + greeting_line, msg, count=1)
    else:
        msg = msg.replace("{Greeting}", greeting_line).replace("{التحية}", greeting_line)

    # استبدال أي {Name} متبقٍ داخل متن الرسالة باسم قصير مناسب دون تكرار "أستاذ/ة"
    inline_name = short_label if _kind in ("company", "responsible") else ("عميلنا العزيز" if _msg_is_ar else "Valued Customer")
    msg = (
        msg.replace("{Name}", inline_name)
        .replace("{name}", inline_name)
        .replace("{الاسم}", inline_name)
    )

    # التأكد من وجود التوقيع مرة واحدة فقط قبل التنويع حتى تتوافق البصمة وتتنوع جملة الخاتمة أيضاً
    if msg.strip() and not EMP_SIG_RE.search(msg):
        msg = msg.rstrip() + "\n\n" + DEFAULT_EMP_SIGNATURE_BLOCK

    # تنويع متن الرسالة مع حماية التحية وتوقيع أبو فهد
    msg = MessageVariationEngine.paraphrase_employer_message(
        msg,
        seed_key=seed_key,
        msg_index=msg_index,
        exclude_hashes=exclude_hashes,
        vary=vary,
    )

    return msg.strip()


def employer_body_hash(msg: str) -> str:
    """Hash of an employer message body (excluding opening greeting) to prevent duplicates."""
    lines = str(msg or "").replace("\r\n", "\n").split("\n")
    first_idx = next((i for i, ln in enumerate(lines) if ln.strip()), None)
    body = "\n".join(lines[first_idx + 1:]) if first_idx is not None else str(msg or "")
    body_norm = re.sub(
        r'\n{3,}', '\n\n', normalize_whatsapp_bold(MessageVariationEngine.clean_text(body))
    ).strip()
    return hashlib.sha256(body_norm.encode("utf-8")).hexdigest()[:16]
