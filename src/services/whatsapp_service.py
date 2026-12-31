import os
import time
import shutil
import base64
import io
import random
import subprocess
import re
import json
import logging
from datetime import datetime, date, timedelta

# إعداد logging للكتابة إلى ملف
LOG_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'whatsapp_debug.log')
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(message)s',
    handlers=[
        logging.FileHandler(LOG_FILE, encoding='utf-8'),
        logging.StreamHandler()  # أيضاً يطبع في terminal
    ]
)
logger = logging.getLogger(__name__)

def wa_username_key(username) -> str:
    """Sanitized per-user key for isolated WhatsApp data (safe for paths)."""
    try:
        key = re.sub(r'[^a-z0-9_]', '_', str(username or '').lower().strip())
    except Exception:
        key = ""
    return (key or "shared")[:32]


def wa_session_id_for(username) -> str:
    """Chrome profile dir name for a given app username: user_<name>/."""
    return f"user_{wa_username_key(username)}"



def _copy_text_to_clipboard(text: str) -> bool:
    """نسخ النص إلى حافظة ويندوز بدعم كامل لليونيكود واللغة العربية والإيموجي والأسطر المتعددة"""
    try:
        p = subprocess.Popen(['clip'], stdin=subprocess.PIPE, shell=True)
        p.communicate(text.encode('utf-16le'))
        return p.returncode == 0
    except Exception:
        return False

# ============================================================
# 🛡️ LIMITES GLOBAUX DE SÉCURITÉ ANTI-BAN 2026
# Ces valeurs sont des planchers de sécurité ABSOLUS
# Même si l'utilisateur force une valeur inférieure, ce plancher sera appliqué.
# ============================================================
ANTIBAN = {
    "MIN_INTER_MESSAGE_SEC": 20,       # Ne JAMAIS descendre sous 20 secondes entre 2 messages
    "MIN_BATCH_BREAK_SEC": 300,        # 5 minutes minimum entre deux paquets
    "MIN_MESSAGES_BEFORE_BREAK": 5,    # Au moins 5 messages avant une pause
    "DAILY_HARD_LIMIT_NEW": 40,        # < 40 msg/jour pour les comptes < 7 jours
    "DAILY_HARD_LIMIT_ESTABLISHED": 180,  # < 180 msg/jour pour comptes établis
    "FAILURE_RATE_STOP_PCT": 28,       # Pause (plus arrêt définitif) si > 28% d'échecs (numéros invalides)
    "FAILURE_RATE_SLOWDOWN_PCT": 15,   # Ralentir si > 15% d'échecs
    "MAX_INVALID_IN_A_ROW": 8,         # Pause après 8 أرقام غير صالحة متتالية (كان 4)
    # ⏸️ الاستراحات المؤقتة بدل التوقف النهائي: الحملة لا تتوقف نهائياً
    # إلا بعد آخر رقم — عند تجاوز أي حد أمان يأخذ المُرسِل استراحة طويلة
    # ثم يستأنف تلقائياً من نفس الرقم (مع بقاء التأخير بين الرسائل واستراحات الدفعات كما هي)
    "SAFETY_PAUSE_FAILURE_RATE_SEC": 1800,    # 30 دقيقة عند ارتفاع نسبة الأرقام غير المسجلة
    "SAFETY_PAUSE_INVALID_SEQ_SEC": 1800,     # 30 دقيقة عند تتابع الأرقام غير الصالحة
    "SAFETY_PAUSE_JITTER_SEC": 300,           # عشوائية إضافية على مدة الاستراحة حتى لا تكون ثابتة
}

_DAILY_LOG_FILE = None  # sera initialisé par WhatsAppService

def _today_str():
    return date.today().isoformat()

# ============================================================
# ⏸️ إشارة "استراحة أمان مؤقتة" بين الخدمة والمُرسِلين (UI / العامل الخلفي)
# بدل 🛑 القديمة التي كانت توقف الحملة نهائياً عند أول حد أمان،
# تُرجع send_message هذه الإشارة مع نوع الحد ومدة الاستراحة، فيعرض المُرسِل
# عدّاداً تنازلياً ثم يستأنف تلقائياً من نفس الرقم. التوقف النهائي الوحيد
# هو انتهاء قائمة الأرقام (آخر رقم) أو أمر إيقاف صريح من المستخدم.
# ============================================================
SAFETY_PAUSE_PREFIX = "⏸️ SAFETY_PAUSE"

def format_safety_pause(kind: str, seconds: int, reason: str) -> str:
    """بناء رسالة إشارة الاستراحة: PREFIX:kind:seconds:reason"""
    return f"{SAFETY_PAUSE_PREFIX}:{kind}:{int(seconds)}:{reason}"

def parse_safety_pause(message):
    """تحليل رسالة إشارة الاستراحة. يُرجع (kind, seconds, reason) أو None."""
    if not message or not str(message).startswith(SAFETY_PAUSE_PREFIX):
        return None
    rest = str(message)[len(SAFETY_PAUSE_PREFIX):].lstrip(":")
    parts = rest.split(":", 2)
    if len(parts) < 3:
        return None
    try:
        return parts[0].strip(), int(parts[1]), parts[2].strip()
    except (TypeError, ValueError):
        return None

# --- Helper obfuscation functions (Module-level) ---
def _pid_alive(pid):
    """Checks whether a process id is currently running (stale-lock detection)."""
    try:
        pid = int(pid)
    except Exception:
        return False
    try:
        if os.name == 'nt':
            import subprocess
            out = subprocess.check_output(
                ['tasklist', '/FI', f'PID eq {pid}', '/FO', 'CSV'],
                stderr=subprocess.DEVNULL, text=True, timeout=10)
            return str(pid) in out
        os.kill(pid, 0)
        return True
    except Exception:
        return False

def parse_spintax(text: str) -> str:
    """تحليل Spintax مثل {مرحباً|أهلاً|السلام عليكم} واختيار إحدى الخيارات عشوائياً"""
    if not text: return ""
    pattern = r'\{([^{}]+)\}'
    while re.search(pattern, text):
        def repl(match):
            options = match.group(1).split('|')
            return random.choice(options)
        text = re.sub(pattern, repl, text)
    return text

def strip_zero_width_chars(text: str) -> str:
    """إزالة الرموز المخفية تماماً لمنع اكتشاف الرسالة كسبام أو احتيال من خوارزميات ميتا"""
    if not text: return ""
    for ch in ['\u200b', '\u200c', '\u200d', '\ufeff', '\u200e', '\u200f', '\u202a', '\u202b', '\u202c', '\u202d', '\u202e', '\u2066', '\u2067', '\u2068', '\u2069']:
        text = text.replace(ch, '')
    return text

# --- توقيع العملاء العربي: نص ثابت حرفياً + محاذاة لليسار في آخر الرسالة ---
EMP_SIG_CORE = "مع خالص التحية والتقدير،\nأبو فهد\nHR"
# LRI (U+2066) ... PDI (U+2069): عزل باتجاه LTR ثابت — يجعل واتساب يعرض
# الكتلة يساراً. (كانت LRE/PDF لكن بعض العملاء يتجاهلها؛ العوازل أحدث وأثبت)
EMP_SIG_LEFT = "\n\n\u2066مع خالص التحية والتقدير،\nأبو فهد\nHR\u2069"

# عائلة صيغ الخاتمة المعتمدة (أي واحدة + أبو فهد + HR تُحفظ حرفياً ولا تُنوَّع)
_EMP_CLOSINGS = (
    "مع خالص التحية والتقدير",
    "مع جزيل الشكر والتقدير",
    "مع أطيب التحيات",
    "مع فائق الاحترام",
    "مع فائق الاحترام والتقدير",
    "مع الفائق الاحترام والتقدير",
    "مع خالص التقدير والاحترام",
    "شاكرين ومقدرين",
    "دمتم بخير",
)
_EMP_SIG_RE = re.compile(
    r'\n*((?:' + '|'.join(_EMP_CLOSINGS) + r')[،,]?\nأبو فهد\nHR)\s*$'
)

def split_emp_signature(message: str):
    """يفصل التوقيع العربي من نهاية الرسالة (أي صيغة معتمدة) ليعاد إرفاقه
    حرفياً بمحاذاة يسارية بعد التنويع والتنظيف (اللذين يعيدان صياغته أو يجردانه).
    يُرجع (النص_بدون_التوقيع, كتلة_التوقيع_اليسارية أو "")."""
    if not message:
        return message, ""
    body = message
    for _mk in ("\u202A", "\u202C", "\u2066", "\u2069"):
        body = body.replace(_mk, "")
    m = _EMP_SIG_RE.search(body)
    if not m:
        return message, ""
    core = m.group(1)
    return body[:m.start()].rstrip(), "\n\n\u2066" + core + "\u2069"

_EN_SIG_RE = re.compile(
    r'\n*((?:Best regards|Kind regards|Warm regards|Sincerely|With respect),?\nAbu Fahd\nHR Manager)\s*$'
)

def split_en_signature(message: str):
    """يفصل التوقيع الإنجليزي من نهاية رسائل الماركتنج ليعاد إرفاقه حرفياً
    (التنويع كان يحوله لـ 'With respect,,' المشوهة).
    يُرجع (النص_بدون_التوقيع, كتلة_التوقيع أو "")."""
    if not message:
        return message, ""
    m = _EN_SIG_RE.search(message)
    if not m:
        return message, ""
    return message[:m.start()].rstrip(), "\n\n" + m.group(1)

def strip_bidi_controls(text: str) -> str:
    """يزيل محارف التحكم بالاتجاه المضمّنة/المعزولة (RLO/LRO/RLE/LRE/RLI/LRI/
    FSI/PDI/PDF) التي تتسرب من النسخ واللصق فتقلب محاذاة الأسطر في واتساب.
    يُبقي LRM/RLM (محايدتان) والنص نفسه دون أي تغيير مرئي."""
    if not text:
        return text
    for ch in ['\u202a', '\u202b', '\u202c', '\u202d', '\u202e',
               '\u2066', '\u2067', '\u2068', '\u2069']:
        text = text.replace(ch, '')
    return text

def obfuscate_message(text: str) -> str:
    """تحليل Spintax وتغيير صياغة الرسائل وتنظيفها لضمان نص طبيعي وبشري 100%"""
    if not text: return ""
    
    # 1. استخدام محرك تغيير الصياغة لتوليد رسالة فريدة بنفس المعنى
    try:
        from src.services.message_variation import MessageVariationEngine
        text = MessageVariationEngine.paraphrase(text)
    except Exception as e:
        print(f"[obfuscate_message] Warning: Could not use paraphrase engine: {e}")
    
    # 2. تحليل Spintax
    text = parse_spintax(text)
    
    # 3. تنظيف الرموز المخفية
    text = strip_zero_width_chars(text)
    
    return text


class WhatsAppService:
    def __init__(self, session_id="wa_pasha_stable"):
        # 2026 Persistent Session: support BOTH folders (visible & hidden)
        base_no_dot = os.path.join(os.getcwd(), "whatsapp_session")
        base_with_dot = os.path.join(os.getcwd(), ".whatsapp_session")
        if os.path.exists(base_no_dot):
            self.base_session_dir = base_no_dot
        elif os.path.exists(base_with_dot):
            self.base_session_dir = base_with_dot
        else:
            self.base_session_dir = base_no_dot  # default: visible folder for debugging
        self.session_path = os.path.join(self.base_session_dir, session_id)
        self.driver = None
        self.last_error = ""

        # 🛡️ COMPTEURS ANTI-BAN – état global de la session (per-user: isolated
        # inside the user's own session dir so users never share limits)
        self._daily_stats_file = os.path.join(self.session_path, "wa_daily_stats.json")
        self._runtime_stats_file = os.path.join(self.session_path, "wa_runtime_stats.json")
        os.makedirs(self.session_path, exist_ok=True)

    # ============================================================
    # 🛡️ GESTION DES LIMITES QUOTIDIENNES, TAUX D'ÉCHEC, ETC.
    # ============================================================
    def _load_json_file(self, path, default):
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    return json.load(f)
        except:
            pass
        return default

    def _save_json_file(self, path, data):
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            return True
        except:
            return False

    def get_daily_stats(self):
        """Retourne les statistiques du jour (msg envoyés, échoués, séquence invalide...)"""
        today = _today_str()
        data = self._load_json_file(self._daily_stats_file, {})
        if data.get("date") != today:
            data = {
                "date": today,
                "sent_ok": 0,
                "sent_fail": 0,
                "invalid_sequential": 0,
                "last_reset": datetime.now().isoformat()
            }
            self._save_json_file(self._daily_stats_file, data)
        return data

    def update_daily_stats(self, success: bool, is_invalid_number: bool = False):
        """Mise à jour des statistiques après chaque tentative d'envoi"""
        stats = self.get_daily_stats()
        if success:
            stats["sent_ok"] += 1
            stats["invalid_sequential"] = 0
        else:
            stats["sent_fail"] += 1
            if is_invalid_number:
                stats["invalid_numbers"] = stats.get("invalid_numbers", 0) + 1
                stats["invalid_sequential"] = stats.get("invalid_sequential", 0) + 1
            else:
                stats["technical_fail"] = stats.get("technical_fail", 0) + 1
                stats["invalid_sequential"] = 0
        self._save_json_file(self._daily_stats_file, stats)
        return stats

    def check_send_allowed_detailed(self) -> tuple[bool, str, str, int]:
        """🛡️ التحقق من إمكانية الإرسال اليوم مع نوع/مدة استراحة الأمان عند المنع.

        يُرجع (مسموح, السبب, نوع_الاستراحة, مدة_الاستراحة_بالثواني) حيث الأنواع:
        daily_limit (حتى اليوم التالي) / failure_rate / invalid_sequential.
        ⏸️ المنع هنا مؤقت فقط: على المُرسِل أن يأخذ الاستراحة ثم يعيد محاولة
        نفس الرقم — الحملة لا تتوقف نهائياً إلا عند انتهاء القائمة.
        """
        stats = self.get_daily_stats()
        total = stats["sent_ok"] + stats["sent_fail"]
        ok_count = stats["sent_ok"]
        fail_count = stats["sent_fail"]
        invalid_count = stats.get("invalid_numbers", 0)
        seq_invalid = stats.get("invalid_sequential", 0)
        jitter = lambda: random.randint(0, int(ANTIBAN.get("SAFETY_PAUSE_JITTER_SEC", 300)))

        # 1) الحد اليومي الأقصى (للحسابات المستقرة) — استراحة حتى اليوم التالي ثم استئناف تلقائي
        daily_limit = ANTIBAN["DAILY_HARD_LIMIT_ESTABLISHED"]
        if total >= daily_limit:
            _now = datetime.now()
            _midnight = datetime.combine(_now.date() + timedelta(days=1), datetime.min.time())
            pause_secs = max(300, int((_midnight - _now).total_seconds()) + random.randint(120, 600))
            return (False,
                    f"تم الوصول للحد اليومي ({daily_limit} رسالة). استراحة أمان حتى اليوم التالي ثم يُستأنف الإرسال تلقائياً من نفس الرقم.",
                    "daily_limit", pause_secs)

        # 2) معدل الأرقام غير المسجلة فعلياً في واتساب (وليس الأخطاء التقنية للمتصفح)
        if total >= 8 and invalid_count >= 4:
            invalid_pct = (invalid_count / total) * 100
            if invalid_pct >= ANTIBAN["FAILURE_RATE_STOP_PCT"]:
                pause_secs = int(ANTIBAN.get("SAFETY_PAUSE_FAILURE_RATE_SEC", 1800)) + jitter()
                return (False,
                        f"معدل أرقام غير مسجلة مرتفع: {invalid_pct:.0f}٪ "
                        f"({invalid_count}/{total} رقم غير مسجل). استراحة أمان {pause_secs // 60} دقيقة ثم يُستأنف الإرسال تلقائياً من نفس الرقم.",
                        "failure_rate", pause_secs)

        # 3) تسلسل أرقام غير صالحة متتالية
        if seq_invalid >= ANTIBAN["MAX_INVALID_IN_A_ROW"]:
            pause_secs = int(ANTIBAN.get("SAFETY_PAUSE_INVALID_SEQ_SEC", 1800)) + jitter()
            return (False,
                    f"تتابع {seq_invalid} أرقام متتالية غير مسجلة في واتساب. "
                    f"استراحة أمان {pause_secs // 60} دقيقة ثم يُستأنف الإرسال تلقائياً من نفس الرقم.",
                    "invalid_sequential", pause_secs)

        return True, f"مسموح ({ok_count} نجح / {fail_count} فشل / {total} إجمالي اليوم)", "", 0

    def check_send_allowed(self) -> tuple[bool, str]:
        """🛡️ التحقق من إمكانية الإرسال اليوم. يُرجع (مسموح, السبب) — للتوافق الخلفي."""
        allowed, reason, _kind, _secs = self.check_send_allowed_detailed()
        return allowed, reason

    def resume_after_safety_pause(self, pause_kind: str = "") -> bool:
        """▶️ تجهيز الاستئناف بعد انتهاء استراحة الأمان — يُستدعى من المُرسِل قبل إعادة محاولة نفس الرقم.

        - daily_limit: إحصائيات اليوم الجديد تُصفَّر تلقائياً داخل get_daily_stats().
        - failure_rate / invalid_sequential: تصفير عدّادات الفشل والأرقام غير
          الصالحة في "نافذة اليوم" الحالية (مع الحفاظ على sent_ok لعدّ الحد اليومي)،
          حتى لا يعلق الإرسال في حلقة استراحات لا نهائية لنفس السبب.
        """
        try:
            if pause_kind == "daily_limit":
                self.get_daily_stats()  # يُصفّر تلقائياً عند تبدل التاريخ
                return True
            stats = self.get_daily_stats()
            stats["invalid_sequential"] = 0
            stats["invalid_numbers"] = 0
            stats["sent_fail"] = 0
            stats["technical_fail"] = 0
            self._save_json_file(self._daily_stats_file, stats)
            print(f"[{time.strftime('%H:%M:%S')}] ▶️ تم تصفير عدّادات الفشل بعد استراحة الأمان ({pause_kind}) — الاستئناف من نفس الرقم")
            return True
        except Exception as e:
            print(f"[{time.strftime('%H:%M:%S')}] ⚠️ تحذير: فشل تجهيز الاستئناف بعد الاستراحة: {e}")
            return False

    def reset_sequential_counter(self):
        """🔄 إعادة ضبط عداد الأرقام غير الصالحة المتتالية — يُستدعى عند بدء كل حملة إرسال جديدة.
        يمنع تراكم الأخطاء من حملة سابقة وإيقاف الحملة الجديدة بشكل غير مبرر."""
        try:
            stats = self.get_daily_stats()
            stats["invalid_sequential"] = 0
            self._save_json_file(self._daily_stats_file, stats)
            print(f"[{time.strftime('%H:%M:%S')}] 🔄 تم إعادة ضبط عداد الأرقام الخاطئة المتتالية")
        except Exception as e:
            print(f"[{time.strftime('%H:%M:%S')}] ⚠️ تحذير: فشل إعادة ضبط العداد: {e}")

    def reset_daily_stats(self):
        """🔄 إعادة ضبط إحصائيات اليوم وفك أي قفل أمان مؤقت ناتج عن أخطاء تجريبية أو تقنية"""
        try:
            today = _today_str()
            stats = {
                "date": today,
                "sent_ok": 0,
                "sent_fail": 0,
                "invalid_numbers": 0,
                "technical_fail": 0,
                "invalid_sequential": 0,
                "last_reset": datetime.now().isoformat()
            }
            self._save_json_file(self._daily_stats_file, stats)
            print(f"[{time.strftime('%H:%M:%S')}] 🔄 تم إعادة ضبط إحصائيات الإرسال اليومية وفك قفل الأمان بنجاح")
            return True
        except Exception as e:
            print(f"[{time.strftime('%H:%M:%S')}] ⚠️ فشل إعادة ضبط الإحصائيات: {e}")
            return False

    def _release_start_lock(self):
        """Removes the single-instance start lock (called on success and final failure)."""
        try:
            _lp = os.path.join(self.session_path, "wa_start.lock")
            if os.path.exists(_lp):
                os.remove(_lp)
        except Exception:
            pass

    def _safe_quit_current_driver(self):
        """quit() + dereference the current driver without raising.

        Prevents: (1) zombie chrome holding the profile lock, (2) next
        attempt reusing a dead session -> 'invalid session id'."""
        drv, self.driver = self.driver, None
        if drv is not None:
            try:
                drv.quit()
            except Exception:
                pass

    def _is_session_alive(self, drv=None) -> bool:
        """True if the driver session still accepts commands."""
        d = drv if drv is not None else self.driver
        if d is None:
            return False
        try:
            _ = d.window_handles
            return True
        except Exception as e:
            msg = str(e).lower()
            # Dead-session markers -> definitely not alive (fail fast).
            if any(k in msg for k in (
                    "invalid session", "no such window", "session deleted",
                    "disconnected", "unable to receive message",
                    "target window already closed", "chrome not reachable",
                    "invalid argument: session")):
                return False
            try:
                _ = d.current_url
                return True
            except Exception:
                return False

    _DEAD_SESSION_MARKERS = (
        "invalid session id", "invalid session",
        "no such window", "session deleted",
        "disconnected", "unable to receive message",
        "target window already closed", "chrome not reachable",
    )

    # ============================================================
    # 🛡️ SIMULATION DE COMPORTEMENT HUMAIN PENDANT LA SESSION
    # ============================================================
    def simulate_human_browsing(self):
        """وقفة طبيعية قبل الإرسال لمحاكاة السلوك البشري الطبيعي"""
        if not self.driver:
            return
        time.sleep(random.uniform(0.8, 1.8))

    def _get_chrome_version(self):
        """Detect Chrome version from the system to ensure UC compatibility"""
        try:
            if os.name == 'nt':
                output = subprocess.check_output(r'reg query "HKEY_CURRENT_USER\Software\Google\Chrome\BLBeacon" /v version', shell=True)
                version = re.search(r'\d+', output.decode()).group()
                return int(version)
        except:
            pass
        return None

    def _get_random_ua(self, version=None):
        """توليد User-Agent عشوائي متوافق مع نسخة كروم الحالية"""
        ver = version or self._get_chrome_version() or 146
        common_uas = [
            f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{ver}.0.0.0 Safari/537.36",
            f"Mozilla/5.0 (Windows NT 10.0; WOW64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{ver}.0.0.0 Safari/537.36",
            f"Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{ver}.0.0.0 Safari/537.36",
            f"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{ver}.0.0.0 Safari/537.36"
        ]
        return random.choice(common_uas)

    def start_driver(self, headless=True, force_clean=False):
        if self.driver: 
            try:
                self.driver.current_url
                self._release_start_lock()
                return True, "Active"
            except: 
                self.close()

        # Single-instance guard: two concurrent launches race for the same
        # profile and BOTH exit instantly ("Chrome instance exited").
        # Stale locks (dead owner) are removed instead of blocking.
        try:
            _lock_path = os.path.join(self.session_path, "wa_start.lock")
            if os.path.exists(_lock_path):
                _owner = 0
                try:
                    with open(_lock_path, "r") as _lf:
                        _owner = int((_lf.read() or "").strip() or 0)
                except Exception:
                    _owner = 0
                _fresh = (time.time() - os.path.getmtime(_lock_path)) < 90
                if _fresh and _owner and _owner != os.getpid() and _pid_alive(_owner):
                    return False, "Engine start already in progress (another launch is running). Wait a minute and retry."
                try:
                    os.remove(_lock_path)
                except Exception:
                    pass
            with open(_lock_path, "w") as _lf:
                _lf.write(str(os.getpid()))
        except Exception:
            pass

        # --- Clean Existing Locks (always: stale locks are the #1 cause of
        # "session not created: Chrome instance exited") ---
        # Only wipe the whole profile when explicitly forced: it holds the
        # WhatsApp login session (deleting it forces a QR re-scan).
        if force_clean and os.path.exists(self.session_path):
            shutil.rmtree(self.session_path, ignore_errors=True)

        os.makedirs(self.session_path, exist_ok=True)

        # Kill leftover chromes that hold OUR profile, then drop lock files.
        # (A zombie keeps the profile locked -> every new launch exits instantly.)
        self._kill_zombies()
        self._remove_chrome_locks()
        
        # --- Stealth & Environment Setup ---
        is_cloud = "/mount/" in __file__.replace("\\", "/") or os.path.exists("/mount")
        # Cloud containers have no X server/screen: headed Chrome dies instantly
        # ("Missing X server or $DISPLAY"). Force headless there; the QR is
        # shown from screenshots (get_qr_hd), so scanning still works.
        # Local runs respect the caller's `headless` flag (worker uses
        # headless=True so sending continues in background/minimized without
        # needing the browser in the foreground).
        use_headless = True if is_cloud else bool(headless)
        ver = self._get_chrome_version()
        ua = self._get_random_ua(ver)
        binary = self._find_chrome_binary()

        def create_chrome_options(with_user_dir=True):
            from selenium.webdriver.chrome.options import Options as StdOptions
            o = StdOptions()
            if use_headless:
                o.add_argument("--headless=new")
                o.add_argument("--window-size=1366,768")
                o.add_argument("--force-device-scale-factor=1")
            else:
                # Headed background mode: keep rendering/timers alive even when
                # the window is minimized, occluded, or in the background so the
                # user can browse in another browser/tab while sending continues.
                o.add_argument("--window-size=1366,768")
            o.add_argument("--no-sandbox")
            o.add_argument("--disable-dev-shm-usage")
            o.add_argument("--disable-gpu")
            o.add_argument(f"--user-agent={ua}")
            o.add_argument("--lang=ar,en-US,en;q=0.9")
            o.add_argument("--disable-blink-features=AutomationControlled")
            o.add_argument("--use-fake-ui-for-media-stream")
            o.add_argument("--disable-notifications")
            o.add_argument("--disable-extensions")
            o.add_argument("--disable-infobars")
            o.add_argument("--ignore-certificate-errors")
            o.add_argument("--password-store=basic")
            o.add_argument("--no-first-run")
            o.add_argument("--no-default-browser-check")
            o.add_argument("--disable-crash-reporter")
            o.add_argument("--disable-features=IsolateOrigins,site-per-process,VizDisplayCompositor")
            # Background stability: never throttle/pause the WhatsApp tab when
            # the window is not in the foreground.
            o.add_argument("--disable-background-timer-throttling")
            o.add_argument("--disable-backgrounding-occluded-windows")
            o.add_argument("--disable-renderer-backgrounding")
            o.add_argument("--disable-background-media-suspend")
            o.add_argument("--disable-hang-monitor")
            o.add_argument("--memory-pressure-off")
            o.add_argument("--js-flags=--max-old-space-size=4096")
            # NOTE: no --remote-debugging-port on purpose. A fixed debug port
            # collides with zombie Chrome processes and makes every launch
            # exit instantly ("session not created"). Nothing connects to it.
            o.add_argument("--disable-software-rasterizer")
            o.add_experimental_option("excludeSwitches", ["enable-automation"])
            o.add_experimental_option('useAutomationExtension', False)
            if with_user_dir:
                o.add_argument(f"--user-data-dir={self.session_path}")
            if binary:
                o.binary_location = binary
            return o

        # 🚀 ATTEMPT 1: Standard Stealth Selenium (Fastest & 100% Reliable across Cloud & Local)
        _drv_log1 = ""
        try:
            print(f"[{time.strftime('%H:%M:%S')}] Launching Primary Stealth Engine (Headless: {use_headless})...")
            from selenium import webdriver
            from selenium_stealth import stealth
            from selenium.webdriver.chrome.service import Service
            
            std_opts = create_chrome_options(with_user_dir=True)

            # Service with verbose driver log (the log file reveals the real
            # cause when Chrome exits during session creation).
            service, _drv_log1 = self._new_service("attempt1")
            
            try:
                self.driver = webdriver.Chrome(service=service, options=std_opts)
            except Exception as e:
                print(f"[{time.strftime('%H:%M:%S')}] ⚠️ Service configuration failed: {e}, retrying without service")
                self.driver = webdriver.Chrome(options=std_opts)
            
            try:
                self.driver.execute_cdp_cmd('Page.addScriptToEvaluateOnNewDocument', {
                    'source': '''
                        Object.defineProperty(navigator, 'webdriver', {
                            get: () => undefined
                        });
                        window.navigator.chrome = {
                            runtime: {},
                        };
                        // Background stability: keep WhatsApp Web alive when the
                        // window/tab is minimized, occluded, or in background.
                        try {
                            Object.defineProperty(document, 'hidden', { get: () => false, configurable: true });
                            Object.defineProperty(document, 'visibilityState', { get: () => 'visible', configurable: true });
                            Object.defineProperty(document, 'hasFocus', { value: () => true, configurable: true });
                        } catch (e) {}
                    '''
                })
            except Exception:
                pass

            stealth(self.driver,
                languages=["en-US", "en"],
                vendor="Google Inc.",
                platform="Win32",
                webgl_vendor="Intel Inc.",
                renderer="Intel Iris OpenGL Engine",
                fix_hairline=True,
            )
            
            self.driver.get("https://web.whatsapp.com")
            self._wait_for_qr_or_login(timeout=15)
            if not self._is_session_alive():
                raise RuntimeError("invalid session id: Chrome session died right after navigation (renderer crash or profile lock)")
            print(f"[{time.strftime('%H:%M:%S')}] Engine Ready!")
            self._release_start_lock()
            return True, "Ready (Stealth Engine) [b1010d]"
        except Exception as e1:
            print(f"[{time.strftime('%H:%M:%S')}] Attempt 1 Error: {e1}")
            self.last_error = f"Primary Engine Err: {str(e1)[:500]}"
            _tail1 = self._driver_log_tail(_drv_log1)
            if _tail1:
                self.last_error += f" | driverlog: {_tail1}"
            # Dead/half-launched driver must be quit before retry, otherwise
            # its zombie chrome holds the profile lock and the next attempt
            # fails (or the stale session raises 'invalid session id').
            self._safe_quit_current_driver()

        # 🚀 ATTEMPT 2: Scoped zombie cleanup & retry (keeps the WhatsApp login)
        _drv_log2 = ""
        try:
            print(f"[{time.strftime('%H:%M:%S')}] Retrying with zombie cleanup (profile kept)...")
            self._kill_zombies()
            self._remove_chrome_locks()
            
            from selenium import webdriver
            from selenium_stealth import stealth
            from selenium.webdriver.chrome.service import Service
            
            std_opts = create_chrome_options(with_user_dir=True)

            service, _drv_log2 = self._new_service("attempt2")
            
            try:
                self.driver = webdriver.Chrome(service=service, options=std_opts)
            except Exception as e:
                print(f"[{time.strftime('%H:%M:%S')}] ⚠️ Service configuration failed in retry: {e}, retrying without service")
                self.driver = webdriver.Chrome(options=std_opts)
            
            try:
                self.driver.execute_cdp_cmd('Page.addScriptToEvaluateOnNewDocument', {
                    'source': '''
                        Object.defineProperty(navigator, 'webdriver', {
                            get: () => undefined
                        });
                        window.navigator.chrome = {
                            runtime: {},
                        };
                        // Background stability: keep WhatsApp Web alive when the
                        // window/tab is minimized, occluded, or in background.
                        try {
                            Object.defineProperty(document, 'hidden', { get: () => false, configurable: true });
                            Object.defineProperty(document, 'visibilityState', { get: () => 'visible', configurable: true });
                            Object.defineProperty(document, 'hasFocus', { value: () => true, configurable: true });
                        } catch (e) {}
                    '''
                })
            except Exception:
                pass

            stealth(self.driver,
                languages=["en-US", "en"],
                vendor="Google Inc.",
                platform="Win32",
                webgl_vendor="Intel Inc.",
                renderer="Intel Iris OpenGL Engine",
                fix_hairline=True,
            )
            self.driver.get("https://web.whatsapp.com")
            self._wait_for_qr_or_login(timeout=15)
            if not self._is_session_alive():
                raise RuntimeError("invalid session id on retry: Chrome session died right after navigation")
            self._release_start_lock()
            return True, "Ready (Fresh Session Engine) [b1010d]"
        except Exception as e2:
            print(f"[{time.strftime('%H:%M:%S')}] Attempt 2 Error: {e2}")
            self.last_error += f" | Attempt 2 Err: {str(e2)[:500]}"
            _tail2 = self._driver_log_tail(_drv_log2)
            if _tail2:
                self.last_error += f" | driverlog2: {_tail2}"
            self._safe_quit_current_driver()

        # 🚀 ATTEMPT 3: Undetected Chromedriver (UC) Fallback
        # NOTE: uc's patched driver rejects selenium *experimental options*
        # ("unrecognized chrome option: excludeSwitches"), so UC gets an
        # args-only options object (uc injects its own stealth switches).
        try:
            import sys as _sys
            try:
                import distutils.version  # noqa: F401
            except ImportError:
                # Python 3.12+ without setuptools shim: uc 3.5.5 still does
                # `from distutils.version import LooseVersion`. Provide a
                # minimal compatible replacement so the import below works.
                import types as _types

                def _loose_parts(v):
                    return [int(x) if x.isdigit() else x
                            for x in re.split(r'(\d+)', str(v)) if x and x != '.']

                class _LooseVersion:
                    def __init__(self, vstring):
                        self.vstring = str(vstring)
                        self.version = _loose_parts(vstring)

                    def __hok(self, other, op):
                        o = other.version if isinstance(other, _LooseVersion) else _loose_parts(other)
                        return op(self.version, o)

                    def __eq__(self, o): return self.__hok(o, lambda a, b: a == b)
                    def __ne__(self, o): return self.__hok(o, lambda a, b: a != b)
                    def __lt__(self, o): return self.__hok(o, lambda a, b: a < b)
                    def __le__(self, o): return self.__hok(o, lambda a, b: a <= b)
                    def __gt__(self, o): return self.__hok(o, lambda a, b: a > b)
                    def __ge__(self, o): return self.__hok(o, lambda a, b: a >= b)
                    def __repr__(self): return f"LooseVersion('{self.vstring}')"

                _dv = _types.ModuleType("distutils.version")
                _dv.LooseVersion = _LooseVersion
                _du = _types.ModuleType("distutils")
                _du.version = _dv
                _sys.modules.setdefault("distutils", _du)
                _sys.modules.setdefault("distutils.version", _dv)
            import undetected_chromedriver as uc
            from selenium.webdriver.chrome.options import Options as _UCOpts
            print(f"[{time.strftime('%H:%M:%S')}] UC Fallback Engine...")
            uc_opts = _UCOpts()
            for _a in [
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
                f"--user-agent={ua}",
                "--lang=ar,en-US,en;q=0.9",
                "--disable-blink-features=AutomationControlled",
                "--disable-notifications",
                "--disable-infobars",
                "--password-store=basic",
            ]:
                uc_opts.add_argument(_a)
            self.driver = uc.Chrome(
                options=uc_opts,
                user_data_dir=self.session_path,
                browser_executable_path=binary,
                headless=use_headless,
                version_main=ver
            )
            self.driver.get("https://web.whatsapp.com")
            self._wait_for_qr_or_login(timeout=15)
            if not self._is_session_alive():
                raise RuntimeError("invalid session id on UC engine: session died after navigation")
            self._release_start_lock()
            return True, "Ready (UC Engine) [b1010d]"
        except Exception as e3:
            print(f"[{time.strftime('%H:%M:%S')}] UC Fallback Error: {e3}")
            self.last_error += f" | UC Err: {str(e3)[:500]}"
            self._safe_quit_current_driver()

        # 🚀 ATTEMPT 4: Fresh temporary profile (diagnostic last resort).
        # Proves whether the saved profile itself is the blocker. WhatsApp
        # login will need a QR re-scan here, but the engine will run.
        try:
            import tempfile as _tf
            print(f"[{time.strftime('%H:%M:%S')}] Trying fresh temporary profile...")
            self._kill_zombies()
            _tmp_profile = _tf.mkdtemp(prefix="wa_fresh_")
            from selenium import webdriver as _wd
            from selenium.webdriver.chrome.service import Service as _Svc
            _fresh_opts = create_chrome_options(with_user_dir=False)
            _fresh_opts.add_argument(f"--user-data-dir={_tmp_profile}")
            if binary:
                _fresh_opts.binary_location = binary
            _svc4 = _Svc()
            if os.name == 'nt':
                _svc4.creation_flags = 0x08000000
            self.driver = _wd.Chrome(service=_svc4, options=_fresh_opts)
            self.driver.get("https://web.whatsapp.com")
            self._wait_for_qr_or_login(timeout=15)
            if not self._is_session_alive():
                raise RuntimeError("invalid session id on temp profile: session died after navigation")
            self._release_start_lock()
            return True, "Ready (Fresh Temp Profile — rescan QR) [b1010d]"
        except Exception as e4:
            print(f"[{time.strftime('%H:%M:%S')}] Attempt 4 Error: {e4}")
            self.last_error += f" | TempProfile Err: {str(e4)[:500]}"
            self._safe_quit_current_driver()
            self._release_start_lock()
            return False, self.last_error

    def _wait_for_qr_or_login(self, timeout=15):
        """انتظار تحميل الباركود أو تسجيل الدخول في المتصفح لضمان الجاهزية الفورية.

        Fail-fast: if the session is dead (invalid session id / closed
        window / disconnected) return False immediately instead of looping
        the full timeout — the caller must retry with a fresh driver.
        """
        from selenium.webdriver.common.by import By
        start_t = time.time()
        while time.time() - start_t < timeout:
            try:
                if not self.driver:
                    return False
                elements = self.driver.find_elements(By.XPATH, '//*[@id="side"] | //div[@id="main"] | //div[@contenteditable="true"] | //div[@data-tab="3"]')
                qr_elements = self.driver.find_elements(By.XPATH, '//canvas | //*[@data-ref] | //*[contains(@data-testid, "qr")] | //*[contains(@aria-label, "QR")] | //*[contains(@aria-label, "Scan")]')
                if elements or qr_elements:
                    return True
            except Exception as e:
                msg = str(e).lower()
                if any(k in msg for k in self._DEAD_SESSION_MARKERS):
                    return False
            time.sleep(0.4)
        # Timeout: still verify the session answers before reporting success.
        return self._is_session_alive()

    def _find_chrome_binary(self):
        if os.name == 'nt':
            win_paths = [
                os.environ.get("PROGRAMFILES", "C:\\Program Files") + "\\Google\\Chrome\\Application\\chrome.exe",
                os.environ.get("PROGRAMFILES(X86)", "C:\\Program Files (x86)") + "\\Google\\Chrome\\Application\\chrome.exe",
                os.environ.get("LOCALAPPDATA", "") + "\\Google\\Chrome\\Application\\chrome.exe"
            ]
            for b in win_paths:
                if os.path.exists(b): return b
        else:
            linux_paths = [
                "/usr/bin/google-chrome",
                "/usr/bin/chromium",
                "/usr/bin/chromium-browser",
                "/usr/bin/google-chrome-stable"
            ]
            for b in linux_paths:
                if os.path.exists(b): return b
            try:
                import subprocess
                for cmd in ['google-chrome', 'chromium', 'google-chrome-stable']:
                    path = subprocess.check_output(['which', cmd]).decode().strip()
                    if path: return path
            except: pass
            
        return None

    def _new_service(self, tag="run"):
        """ChromeDriver Service with a verbose log file.

        When Chrome exits during session creation, the driver log reveals
        the real cause (the exception message alone rarely does).
        Returns (service, log_path).
        """
        from selenium.webdriver.chrome.service import Service
        log_path = os.path.join(self.session_path, f"chromedriver_{tag}.log")
        try:
            os.makedirs(self.session_path, exist_ok=True)
            service = Service(service_args=["--verbose"], log_output=log_path)
        except Exception:
            service = Service()
            log_path = ""
        if os.name == 'nt':
            try:
                service.creation_flags = 0x08000000  # CREATE_NO_WINDOW
            except Exception:
                pass
        return service, log_path

    def _driver_log_tail(self, log_path, n=12):
        """Returns the last lines of the chromedriver verbose log.

        Chrome's real crash reason (stderr) lives here, not in the
        selenium exception message.
        """
        try:
            if log_path and os.path.exists(log_path):
                with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
                    lines = [ln.strip() for ln in f.readlines() if ln.strip()]
                tail = " / ".join(lines[-n:])
                return tail[-800:]
        except Exception:
            pass
        return ""

    def _remove_chrome_locks(self):
        """Removes stale Chrome profile lock files (keeps login data intact)."""
        try:
            os.makedirs(self.session_path, exist_ok=True)
            for lf in ["SingletonLock", "SingletonSocket", "SingletonCookie",
                       "lockfile", "DevToolsActivePort"]:
                p = os.path.join(self.session_path, lf)
                try:
                    if os.path.exists(p):
                        os.remove(p)
                except Exception:
                    pass
            # Default/ sub-profile may hold its own locks
            for lf in ["SingletonLock", "SingletonSocket", "SingletonCookie",
                       "lockfile", "DevToolsActivePort"]:
                p = os.path.join(self.session_path, "Default", lf)
                try:
                    if os.path.exists(p):
                        os.remove(p)
                except Exception:
                    pass
        except Exception:
            pass

    def _kill_zombies(self):
        """Kills leftover chromedriver/chrome processes belonging ONLY to THIS
        user's own session dir (other app users' browsers are never touched)."""
        try:
            me = os.path.abspath(self.session_path).lower()
            if os.name == 'nt':
                cmdlines = []
                try:
                    out = subprocess.check_output(
                        ['powershell', '-NoProfile', '-Command',
                         "Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'chrome.exe' -or $_.Name -eq 'chromedriver.exe' } | "
                         "ForEach-Object { \"$($_.Name)|$($_.ProcessId)|$($_.CommandLine)\" }"],
                        stderr=subprocess.DEVNULL, text=True, errors='ignore',
                        timeout=20)
                    cmdlines = out.splitlines()
                except Exception:
                    try:
                        out = subprocess.check_output(
                            ['wmic', 'process', 'get', 'Name,ProcessId,CommandLine', '/format:csv'],
                            stderr=subprocess.DEVNULL, text=True, errors='ignore',
                            timeout=15)
                        cmdlines = out.splitlines()
                    except Exception:
                        cmdlines = []
                killed = 0
                for line in cmdlines:
                    ll = line.lower()
                    if me not in ll:
                        continue
                    parts = line.strip().rsplit('|', 2)
                    pid = parts[1].strip() if len(parts) == 3 else line.strip().rsplit(',', 1)[-1].strip()
                    if pid.isdigit():
                        os.system(f'taskkill /F /PID {pid} /T >nul 2>&1')
                        killed += 1
                time.sleep(3 if killed else 1)
            else:
                try:
                    import shlex
                    os.system(f'pkill -f {shlex.quote(me)} > /dev/null 2>&1')
                except Exception:
                    pass
                time.sleep(1)
        except Exception:
            pass

    def keep_alive(self):
        """Pings Chrome JavaScript engine to prevent tab sleeping, renderer suspension, and DevTools timeout"""
        if not self.driver: return False
        try:
            self.driver.execute_script("return document.readyState;")
            return True
        except Exception as e:
            print(f"[{time.strftime('%H:%M:%S')}] Keep-alive check failed: {e}")
            return False

    def get_status(self):
        from selenium.webdriver.common.by import By
        import streamlit as st
        if not self.driver: return "Disconnected"
        try:
            _ = self.driver.window_handles
        except:
            self.driver = None
            return "Disconnected"

        try:
            # Check for active WhatsApp DOM elements (Logged in)
            elements = self.driver.find_elements(By.XPATH, '//*[@id="side"] | //div[@id="main"] | //div[@contenteditable="true"] | //div[@data-tab="3"]')
            if elements:
                return "Connected"
            
            # Check for QR / Login elements
            qr_elements = self.driver.find_elements(By.XPATH, '//canvas | //*[@data-ref] | //*[contains(@data-testid, "qr")] | //*[contains(@aria-label, "QR")] | //*[contains(@aria-label, "Scan")]')
            if qr_elements:
                return "Awaiting Login"

            # If sending loop is running, maintain Connected status
            if st.session_state.get('wa_running', False):
                return "Connected"

            # Fallback for loading state on WhatsApp URL
            if self.driver.current_url and "web.whatsapp.com" in self.driver.current_url.lower():
                return "Awaiting Login"

            return "Loading..."
        except:
            if st.session_state.get('wa_running', False) and self.driver:
                return "Connected"
            return "Disconnected"

    def wait_for_connection(self, timeout=30):
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        from selenium.webdriver.support import expected_conditions as EC
        if not self.driver: return False
        try:
            WebDriverWait(self.driver, timeout).until(
                EC.presence_of_element_located((By.XPATH, '//*[@id="side"] | //div[@id="main"]'))
            )
            return True
        except:
            return False

    def _auto_click_qr_reload(self):
        """تفريغ التنبيه والتثبيت بالنقر التلقائي على زر إعادة تحميل الباركود إذا انتهت صلاحيته"""
        if not self.driver: return
        from selenium.webdriver.common.by import By
        try:
            reload_btns = self.driver.find_elements(
                By.XPATH, 
                '//button[contains(., "Reload") or contains(., "إعادة") or contains(., "انقر")] | '
                '//span[@data-icon="refresh"] | '
                '//div[contains(@class, "qr")]//button | '
                '//div[@data-ref]//button'
            )
            if reload_btns:
                print(f"[{time.strftime('%H:%M:%S')}] Auto-clicking QR reload button...")
                reload_btns[0].click()
                time.sleep(1.0)
        except Exception: pass

    def get_qr_hd(self):
        if not self.driver: return None
        from selenium.webdriver.common.by import By
        from PIL import Image, ImageOps

        # Check & auto-click QR reload button if expired
        self._auto_click_qr_reload()

        for _ in range(3):
            # --- Method 1: JS Canvas dataURL ---
            try:
                data_url = self.driver.execute_script(
                    """
                    let c = document.querySelector('canvas');
                    if (c) return c.toDataURL('image/png');
                    let container = document.querySelector('div[data-ref], div[data-testid="qrcode"], [aria-label*="QR"], [aria-label*="Scan"]');
                    if (container) {
                        let c2 = container.querySelector('canvas');
                        if (c2) return c2.toDataURL('image/png');
                    }
                    return null;
                    """
                )
                if data_url and len(data_url) > 100:
                    header, b64data = data_url.split(",", 1)
                    raw_bytes = base64.b64decode(b64data)
                    img = Image.open(io.BytesIO(raw_bytes))
                    
                    img = img.convert("L") # Greyscale
                    img = ImageOps.autocontrast(img, cutoff=2)
                    
                    new_size = (img.width * 4, img.height * 4)
                    img_big = img.resize(new_size, Image.NEAREST)
                    border = 30
                    final = Image.new("RGB", (img_big.width + border*2, img_big.height + border*2), "white")
                    final.paste(img_big, (border, border))
                    buf = io.BytesIO()
                    final.save(buf, format="PNG", optimize=True)
                    buf.seek(0)
                    return base64.b64encode(buf.read()).decode()
            except Exception: pass
            
            # --- Method 2: Element Screenshot ---
            try:
                elements = self.driver.find_elements(
                    By.XPATH,
                    '//canvas | //div[@data-ref] | //div[contains(@data-testid, "qr")] | //*[contains(@aria-label, "QR")] | //*[contains(@aria-label, "Scan")]'
                )
                for elem in elements:
                    b64_str = elem.screenshot_as_base64
                    if b64_str and len(b64_str) > 100:
                        return b64_str
            except Exception: pass

            time.sleep(0.4)

        # --- Method 3: Full Page Diagnostic Screenshot Fallback ---
        try:
            return self.get_diagnostic_screenshot()
        except Exception: pass

        return None

    def get_diagnostic_screenshot(self):
        if not self.driver: return None
        try: return self.driver.get_screenshot_as_base64()
        except: return None

    def _type_human_like(self, element, text):
        """كتابة بشرية حرفاً بحرف (أو بمقاطع صغيرة) عبر الكيبورد الحقيقي —
        تُظهر للطرف الآخر مؤشر 'يكتب...' بدل اللصق الفوري.

        - '\\n' يُكتب بـ Shift+Enter حتى لا يُرسل مبكراً
        - سرعة تكيفية: الرسائل الطويلة تُكتب بمقاطع 2-4 أحرف لتقليل الوقت
          مع بقاء الطابع التدريجي (typing indicator يظهر للطرف الآخر)
        - تعمل في الخلفية عبر CDP طالما التبويب نشط (لا تحتاج نافذة أمامية)
        """
        from selenium.webdriver.common.keys import Keys
        if not text:
            return
        n = len(text)
        # سرعة تكيفية حسب الطول حتى لا تستغرق الرسائل الطويلة دقائق
        if n > 400:
            min_d, max_d, chunk_max = 0.015, 0.045, 4
        elif n > 150:
            min_d, max_d, chunk_max = 0.02, 0.07, 3
        else:
            min_d, max_d, chunk_max = 0.03, 0.11, 2

        # وقفة افتتاحية قصيرة كأن المستخدم يجهّز للكتابة (تُظهر بدء الكتابة)
        time.sleep(random.uniform(0.4, 0.9))

        i = 0
        while i < n:
            ch = text[i]
            # سطر جديد: Shift+Enter موجّه للعنصر نفسه
            if ch == '\n':
                try:
                    element.send_keys(Keys.SHIFT + Keys.ENTER)
                except Exception:
                    try:
                        self.driver.execute_script(
                            "arguments[0].focus();"
                            "arguments[0].dispatchEvent(new KeyboardEvent('keydown', {bubbles:true, key:'Enter', code:'Enter', keyCode:13, shiftKey:true}));",
                            element)
                    except Exception:
                        pass
                time.sleep(random.uniform(0.15, 0.4))
                i += 1
                continue

            # مقطع صغير (1- chunk_max أحرف) — لا نقطع عند \n
            chunk_len = random.randint(1, chunk_max)
            chunk = text[i:i + chunk_len].split('\n')[0]
            if not chunk:
                continue
            try:
                element.send_keys(chunk)
                i += len(chunk)
            except Exception:
                try:
                    self.driver.execute_script(
                        """
                        arguments[0].focus();
                        document.execCommand('insertText', false, arguments[1]);
                        arguments[0].dispatchEvent(new InputEvent('input', {bubbles:true, inputType:'insertText', data: arguments[1]}));
                        """,
                        element, chunk
                    )
                    i += len(chunk)
                except Exception:
                    i += len(chunk)
                    pass

            # تأخير واقعي متنوع لمحاكاة الكتابة البشرية
            base_delay = random.uniform(min_d, max_d)
            last = chunk[-1] if chunk else ''
            # تأخير إضافي للرموز والمسافات (وقفة كلمة)
            if last in [" ", ".", ",", "!", "?", "،", "؛", ":", "؟"]:
                base_delay += random.uniform(0.08, 0.28)
            elif last.isupper():
                base_delay += random.uniform(0.04, 0.15)
            elif last.isdigit():
                base_delay += random.uniform(0.03, 0.12)

            time.sleep(base_delay)

            # وقفات عشوائية أثناء الكتابة لمحاكاة التفكير (تُطيل مؤشر يكتب...)
            r = random.random()
            if r < 0.02:
                time.sleep(random.uniform(0.3, 0.9))
            elif r < 0.028:
                time.sleep(random.uniform(0.6, 1.3))

    def _js_type_human_like(self, element, text) -> bool:
        """كتابة بشرية تدريجية عبر JS (مقطع كل ~120ms) — بديل يعمل في الخلفية
        تماماً ويُظهر 'يكتب...' للطرف الآخر لأنه يُدخل النص على دفعات مع
        أحداث input الحقيقية بدل اللصق دفعة واحدة."""
        if not element or not text:
            return False
        try:
            self.driver.execute_script("arguments[0].focus();", element)
        except Exception:
            pass
        # تفريغ أولاً
        try:
            self.driver.execute_script("""
                var el = arguments[0];
                el.focus();
                document.execCommand('selectAll', false, null);
                document.execCommand('delete', false, null);
            """, element)
        except Exception:
            pass
        time.sleep(0.25)
        # إدخال تدريجي: كلمة-كلمتين كل مرة
        words = text.replace('\n', ' \n ').split(' ')
        buf_ok = True
        try:
            for wi, w in enumerate(words):
                token = w if wi == 0 else (' ' + w)
                # التعامل مع علامة السطر
                parts = token.split('\n')
                for pi, part in enumerate(parts):
                    if part:
                        self.driver.execute_script("""
                            var el = arguments[0], s = arguments[1];
                            el.focus();
                            document.execCommand('insertText', false, s);
                            el.dispatchEvent(new InputEvent('beforeinput', {bubbles:true, cancelable:true, data:s, inputType:'insertText'}));
                            el.dispatchEvent(new InputEvent('input', {bubbles:true, cancelable:true, data:s, inputType:'insertText'}));
                        """, element, part)
                        time.sleep(random.uniform(0.09, 0.28))
                    if pi < len(parts) - 1:
                        # سطر جديد: Shift+Enter عبر حدث كيبورد (لا يرسل)
                        try:
                            from selenium.webdriver.common.keys import Keys as _K
                            element.send_keys(_K.SHIFT + _K.ENTER)
                        except Exception:
                            self.driver.execute_script("""
                                var el = arguments[0];
                                el.dispatchEvent(new KeyboardEvent('keydown', {bubbles:true, cancelable:true, key:'Enter', code:'Enter', keyCode:13, shiftKey:true}));
                            """, element)
                        time.sleep(random.uniform(0.15, 0.35))
                if random.random() < 0.06:
                    time.sleep(random.uniform(0.3, 0.7))
            time.sleep(0.4)
            curr = self.driver.execute_script(
                "return (arguments[0].innerText || arguments[0].textContent || '').trim();", element)
            return len(curr or "") > 0
        except Exception:
            return False
        return buf_ok

    def _find_attachment_send_button(self):
        """العثور على زر إرسال المرفق في شاشة المعاينة (media preview drawer).

        يُرجع أقرب عنصر قابل للنقر (button أو div[role=button]) حول أيقونة
        الإرسال — النقر على العنصر الداخلي نفسه غالباً لا يفعل شيئاً.
        """
        from selenium.webdriver.common.by import By
        if not self.driver:
            return None

        # Selectors تُرجع حاوية قابلة للنقر مباشرة (مرتبة بالأحدث أولاً)
        selectors = [
            '//*[@data-icon="send"]/ancestor::*[@role="button"][1]',
            '//*[@data-icon="send"]/ancestor::button[1]',
            '//span[contains(@data-icon,"send")]/ancestor::*[@role="button"][1]',
            '//span[contains(@data-icon,"send")]/ancestor::button[1]',
            '//span[contains(@data-icon,"wds-ic-send")]/ancestor::*[@role="button"][1]',
            '//span[contains(@data-icon,"wds-ic-send")]/ancestor::button[1]',
            '//*[@aria-label="Send" or @aria-label="إرسال" or @aria-label="ارسل"]/ancestor::*[@role="button"][1]',
            '//*[@aria-label="Send" or @aria-label="إرسال" or @aria-label="ارسل"]',
            '//div[@role="dialog"]//*[@data-icon="send"]/ancestor::*[@role="button"][1]',
            '//div[@role="dialog"]//span[contains(@data-icon,"send")]/ancestor::*[@role="button"][1]',
            '//div[@role="dialog"]//span[contains(@data-icon,"wds-ic-send")]/ancestor::*[@role="button"][1]',
            '//div[contains(@data-testid, "media")]//*[@role="button"][.//*[@data-icon="send" or .//span[contains(@data-icon,"send")] or .//span[contains(@data-icon,"wds-ic-send")]]]',
            '//div[contains(@data-testid, "drawer")]//*[@role="button"][.//*[@data-icon="send" or .//span[contains(@data-icon,"send")] or .//span[contains(@data-icon,"wds-ic-send")]]]',
            '//div[contains(@data-testid, "media-caption")]//*[@role="button"][.//*[@data-icon="send" or .//span[contains(@data-icon,"send")] or .//span[contains(@data-icon,"wds-ic-send")]]]',
            '//div[contains(@data-testid, "media-send-button")]',
            '//div[contains(@data-testid, "drawer")]//button[contains(@data-testid, "send")]',
            '//div[contains(@data-testid, "media-preview")]//button[contains(@data-testid, "send")]',
            '//footer//button[@data-testid="compose-btn-send"]',
            '//footer//button[contains(@data-testid, "send")]',
            '//footer//*[@role="button"][@aria-label="Send" or @aria-label="إرسال" or @aria-label="ارسل"]',
            '//span[@data-icon="send"]/parent::button',
            '//span[@data-icon="send"]/parent::*',
            '//span[contains(@data-icon,"send")]/parent::*[@role="button"]',
            '//span[contains(@data-icon,"send")]/parent::*',
            '//span[contains(@data-icon,"wds-ic-send")]/parent::*[@role="button"]',
            '//span[contains(@data-icon,"wds-ic-send")]/parent::*',
        ]

        for i, sel in enumerate(selectors):
            try:
                elems = self.driver.find_elements(By.XPATH, sel)
                for e in elems:
                    try:
                        if e.is_displayed():
                            print(f"[{time.strftime('%H:%M:%S')}] ✅ _find_attachment_send_button: Found clickable with selector {i+1}: {sel}")
                            return e
                    except Exception:
                        continue
            except Exception:
                continue

        # Fallback أخير: أي زر إرسال ظاهر في الصفحة (قد يكون داخل معاينة المرفق)
        try:
            candidates = self.driver.find_elements(By.XPATH,
                '//*[@role="button" or self::button][.//span[contains(@data-icon,"send")] or .//*[@data-icon="send"] or .//span[contains(@data-icon,"wds-ic-send")] or @aria-label="Send" or @aria-label="إرسال" or @aria-label="ارسل"]'
            )
            visible = []
            for e in candidates:
                try:
                    if e.is_displayed() and e.is_enabled():
                        visible.append(e)
                except Exception:
                    continue
            if visible:
                # آخر زر ظاهر عادة هو زر إرسال معاينة المرفق
                e = visible[-1]
                print(f"[{time.strftime('%H:%M:%S')}] ✅ _find_attachment_send_button: Found via broad fallback (visible send buttons={len(visible)})")
                return e
        except Exception:
            pass

        # Fallback JS: اضغط مباشرة على أيقونة/زر الإرسال الظاهر داخل المعاينة
        try:
            clicked = self.driver.execute_script("""
                const sels = [
                    '[data-testid="media-send-button"]',
                    '[aria-label="Send"]',
                    '[aria-label="إرسال"]',
                    '[aria-label="ارسل"]',
                    'span[data-icon="send"]',
                    'span[data-icon="wds-ic-send-filled"]',
                    'span[data-icon="wds-ic-send"]',
                    'span[data-testid="send"]',
                    '[data-icon="send"]'
                ];
                const nodes = [];
                for (const sel of sels) {
                    for (const n of document.querySelectorAll(sel)) nodes.push(n);
                }
                // Prefer nodes inside dialog/drawer/media preview
                const inPreview = nodes.filter(n => n.closest('[role="dialog"], [data-testid*="media"], [data-testid*="drawer"], [data-testid*="attachment"]'));
                const pool = inPreview.length ? inPreview : nodes;
                const visible = pool.filter(n => {
                    const r = n.getBoundingClientRect();
                    const st = window.getComputedStyle(n);
                    return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none';
                });
                if (!visible.length) return false;
                const n = visible[visible.length - 1];
                const btn = n.closest('[role="button"],button,[aria-label="Send"],[aria-label="إرسال"]') || n;
                btn.scrollIntoView({block:'center'});
                const r = btn.getBoundingClientRect();
                const opts = {bubbles:true,cancelable:true,clientX:r.left+r.width/2,clientY:r.top+r.height/2,view:window};
                for (const type of ['pointerdown','mousedown','pointerup','mouseup','click']) {
                    try {
                        if (type.startsWith('pointer')) btn.dispatchEvent(new PointerEvent(type, Object.assign({}, opts, {pointerType:'mouse'})));
                        else btn.dispatchEvent(new MouseEvent(type, opts));
                    } catch(e) {}
                }
                try { btn.click(); } catch(e) {}
                return true;
            """)
            if clicked:
                print(f"[{time.strftime('%H:%M:%S')}] ✅ _find_attachment_send_button: JS fallback click dispatched")
                return "JS_CLICKED"
        except Exception as e:
            print(f"[{time.strftime('%H:%M:%S')}] ⚠️ _find_attachment_send_button: JS fallback failed: {e}")

        print(f"[{time.strftime('%H:%M:%S')}] ❌ _find_attachment_send_button: No attachment send button found")
        return None

    def _click_all_preview_send_candidates(self):
        """النقر على كل عناصر التحكم المرشحة كزر إرسال داخل معاينة المرفق.

        الأولوية لما داخل الحوار/الدرج/المعاينة، مع أحداث Pointer/Mouse كاملة.
        يُرجع عدد العناصر التي تم النقر عليها (قد يكون الزر الصحيح بينها حتى
        لو تعذّر تمييزه بشكل موثوق عبر XPath واحد).
        """
        if not self.driver:
            return 0
        try:
            clicked = self.driver.execute_script("""
                const sels = [
                    '[data-testid*="media-send"]',
                    '[data-icon*="send"]',
                    '[data-testid="send"]',
                    '[aria-label="Send"]',
                    '[aria-label="إرسال"]',
                    '[aria-label="ارسل"]',
                    '[data-testid="compose-btn-send"]'
                ];
                const seen = new Set();
                const items = [];
                function clickable(el) {
                    return el.closest('[role="button"],button,[data-testid*="media-send"],[aria-label="Send"],[aria-label="إرسال"]') || el;
                }
                for (const sel of sels) {
                    for (const n of document.querySelectorAll(sel)) {
                        const btn = clickable(n);
                        if (seen.has(btn)) continue;
                        seen.add(btn);
                        const r = btn.getBoundingClientRect();
                        const st = window.getComputedStyle(btn);
                        if (r.width <= 0 || r.height <= 0 || st.display === 'none' || st.visibility === 'hidden') continue;
                        if (btn.disabled || btn.getAttribute('aria-disabled') === 'true') continue;
                        const inPreview = !!btn.closest('[role="dialog"],[data-testid*="media"],[data-testid*="drawer"],[data-testid*="attachment"],[data-testid*="caption"]');
                        const inFooter = !!btn.closest('footer');
                        let score = 0;
                        if (inPreview) score += 100;
                        if (!inFooter) score += 10;
                        score += r.top;
                        items.push({btn: btn, score: score});
                    }
                }
                items.sort(function(a, b) { return b.score - a.score; });
                let clicked = 0;
                for (const item of items) {
                    const btn = item.btn;
                    try {
                        btn.scrollIntoView({block: 'center'});
                        const r = btn.getBoundingClientRect();
                        const opts = {bubbles: true, cancelable: true, clientX: r.left + r.width / 2, clientY: r.top + r.height / 2, view: window};
                        for (const t of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {
                            try {
                                if (t.indexOf('pointer') === 0) btn.dispatchEvent(new PointerEvent(t, Object.assign({}, opts, {pointerType: 'mouse'})));
                                else btn.dispatchEvent(new MouseEvent(t, opts));
                            } catch (e) {}
                        }
                        try { btn.click(); } catch (e) {}
                        clicked++;
                    } catch (e) {}
                }
                return clicked;
            """)
            print(f"[{time.strftime('%H:%M:%S')}] 🔘 _click_all_preview_send_candidates: clicked={clicked}")
            return int(clicked or 0)
        except Exception as e:
            print(f"[{time.strftime('%H:%M:%S')}] ⚠️ _click_all_preview_send_candidates failed: {e}")
            return 0

    def _js_click(self, el):
        """نقرة JavaScript كاملة (mousedown/mouseup/click) — الأنجح مع React."""
        try:
            self.driver.execute_script("""
                var el = arguments[0];
                el.scrollIntoView({block:'center'});
                var r = el.getBoundingClientRect();
                var opts = {bubbles: true, cancelable: true, clientX: r.left + r.width/2, clientY: r.top + r.height/2};
                el.dispatchEvent(new MouseEvent('mousedown', opts));
                el.dispatchEvent(new MouseEvent('mouseup', opts));
                el.dispatchEvent(new MouseEvent('click', opts));
            """, el)
            return True
        except Exception as e:
            print(f"[{time.strftime('%H:%M:%S')}] ⚠️ _js_click failed: {e}")
            return False

    def _find_preview_caption(self):
        """Visible caption box inside the preview drawer (fresh each call).

        The old lookup (presence_of_element_located) returned HIDDEN composer
        templates, so injection/ENTER went nowhere. This only accepts
        displayed boxes, preferring ones inside the preview drawer.
        """
        from selenium.webdriver.common.by import By
        if not self.driver:
            return None
        try:
            boxes = []
            for e in self.driver.find_elements(By.XPATH, '//div[@contenteditable="true"]'):
                try:
                    if e.is_displayed():
                        boxes.append(e)
                except Exception:
                    continue
            if not boxes:
                for e in self.driver.find_elements(By.XPATH, '//div[@role="textbox"]'):
                    try:
                        if e.is_displayed():
                            boxes.append(e)
                    except Exception:
                        continue
            if not boxes:
                return None
            for e in boxes:
                try:
                    anc = e.find_elements(By.XPATH,
                        './ancestor::div[contains(@data-testid,"media-caption")'
                        ' or contains(@data-testid,"media-preview")'
                        ' or contains(@data-testid,"drawer")][1]')
                    if anc:
                        return e
                except Exception:
                    continue
            return boxes[-1]
        except Exception:
            return None

    def _preview_still_open(self):
        """هل ما زالت معاينة المرفق ظاهرة؟"""
        from selenium.webdriver.common.by import By
        try:
            previews = self.driver.find_elements(By.XPATH,
                '//div[contains(@data-testid, "media-preview")] | '
                '//div[contains(@data-testid, "media-caption-input-container")] | '
                '//div[contains(@data-testid, "drawer-middle")]'
            )
            return bool(previews and any(p.is_displayed() for p in previews))
        except Exception:
            return False

    def _wait_preview_gone(self, before_toasts, timeout=40.0):
        """انتظار صبور لإغلاق المعاينة بعد أمر الإرسال (الرفع للخوادم
        يستغرق ثواني — إعلان الفشل المبكر هو ما كان يكذب التقرير).
        يُرجع: 'closed' | 'toast' (رفض صريح) | 'timeout'."""
        from selenium.webdriver.common.by import By
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                els = self.driver.find_elements(By.XPATH,
                    '//div[contains(@data-testid,"toast") or @role="alert"'
                    ' or contains(@data-testid,"notification") or contains(@data-testid,"modal")]'
                    '//*[contains(text(),"غير مدعوم") or contains(text(),"not supported") or contains(text(),"can\'t send") or contains(text(),"Couldn\'t send")]')
                after = [e for e in els if e.is_displayed()]
                if any(t not in (before_toasts or []) for t in after):
                    return "toast"
            except Exception:
                pass
            if not self._preview_still_open():
                return "closed"
            time.sleep(1.5)
        return "timeout" if self._preview_still_open() else "closed"

    def _find_send_button(self):
        """العثور على زر إرسال المرفق في شاشة المعاينة (media preview drawer)"""
        from selenium.webdriver.common.by import By
        if not self.driver:
            return None
        
        # Selectors الخاصة بزر إرسال المرفق في شاشة المعاينة
        selectors = [
            # زر الإرسال في شاشة معاينة الوسائط
            '//div[contains(@data-testid, "media-send-button")]',
            '//div[contains(@data-testid, "drawer")]//button[contains(@data-testid, "send")]',
            '//div[contains(@data-testid, "media-preview")]//button[contains(@data-testid, "send")]',
            '//div[contains(@class, "media-send")]//button',
            '//button[@data-icon="send"]/ancestor::div[contains(@class, "drawer")]',
            '//button[@data-icon="send"]/ancestor::div[contains(@data-testid, "media-preview")]',
            # أزرار الإرسال العامة في footer (بديل)
            '//footer//button[@data-testid="compose-btn-send"]',
            '//footer//button[contains(@data-testid, "send")]',
            '//span[@data-icon="send"]/parent::button',
        ]
        
        for sel in selectors:
            try:
                elems = self.driver.find_elements(By.XPATH, sel)
                for e in elems:
                    try:
                        if e.is_displayed():
                            return e
                    except Exception:
                        continue
            except Exception:
                continue
        return None
        """العثور على زر الإرسال الحقيقي لواتساب ويب (نسخة 2024-2026) مع استبعاد أزرار الميكروفون والإيموجي والإرفاق تماماً"""
        from selenium.webdriver.common.by import By
        if not self.driver:
            return None
        selectors = [
            # === الـ selectors الرسمية لزر الإرسال الحقيقي ===
            '//button[@data-testid="compose-btn-send"]',
            '//div[@data-testid="compose-btn-send"]',
            '//button[contains(@data-testid, "compose-btn-send")]',
            '//footer//button[contains(@data-testid, "send")]',
            '//footer//*[@data-testid="send"]',
            # Span/SVG بأيقونة send الصريحة
            '//span[@data-icon="send"]/parent::button',
            '//span[@data-icon="send"]/ancestor::button',
            '//span[@data-icon="send"]/ancestor::*[@role="button"]',
            '//span[@data-icon="send"]/parent::*',
            '//span[@data-testid="send"]/ancestor::button',
            '//span[@data-testid="send"]/ancestor::*[@role="button"]',
            '//span[@data-testid="send"]/parent::*',
            # تسميات أزرار الإرسال الصريحة في الفوتر
            '//footer//button[@aria-label="Send" or @aria-label="إرسال" or @aria-label="ارسل"]',
            '//footer//*[@role="button"][@aria-label="Send" or @aria-label="إرسال" or @aria-label="ارسل"]',
            '//*[name()="svg" and contains(@data-icon, "send")]/ancestor::*[self::button or @role="button"][1]',
            '//div[contains(@data-testid, "media-send-button")]',
        ]
        for sel in selectors:
            try:
                elems = self.driver.find_elements(By.XPATH, sel)
                for e in elems:
                    try:
                        if not e.is_displayed() or not e.is_enabled():
                            continue
                        size = e.size
                        if size.get("width", 0) < 10 or size.get("height", 0) < 10:
                            continue
                        # حماية قصوى: التأكد من أنه ليس زر الميكروفون أو الإيموجي أو الإرفاق
                        aria = (e.get_attribute("aria-label") or "").lower()
                        dicon = (e.get_attribute("data-icon") or "").lower()
                        if any(mic in aria for mic in ["voice", "audio", "صوتي", "ميكروفون", "تسجيل"]):
                            continue
                        if any(mic in dicon for mic in ["ptt", "mic"]):
                            continue
                        if any(em in aria for em in ["emoji", "smiley", "ملصق", "رمز تعبيري", "تعبيرية"]):
                            continue
                        if any(em in dicon for em in ["emoji", "smiley", "sticker"]):
                            continue
                        if any(att in aria for att in ["attach", "إرفاق", "مرفق"]):
                            continue
                        return e
                    except Exception:
                        continue
            except Exception:
                continue
        return None

    def _find_input_box(self):
        """العثور على صندوق كتابة الرسالة في المحادثة (داخل الفوتر أو main حصراً) مع استبعاد شريط البحث في side"""
        from selenium.webdriver.common.by import By
        if not self.driver:
            return None
        selectors = [
            # 1. المعرف الرسمي لـ compose box
            '//footer//*[@data-testid="conversation-compose-box-input"]',
            '//*[@id="main"]//footer//*[@data-testid="conversation-compose-box-input"]',
            '//*[@data-testid="conversation-compose-box-input"]',
            # 2. حقول contenteditable داخل الفوتر
            '//footer//div[@contenteditable="true"][@data-tab="10"]',
            '//*[@id="main"]//footer//div[@contenteditable="true"]',
            '//footer//div[@contenteditable="true"]',
            '//footer//*[@role="textbox"][@contenteditable="true"]',
            # 3. أي contenteditable داخل main مع استبعاد الشريط الجانبي
            '//*[@id="main"]//*[@contenteditable="true"]',
        ]
        for sel in selectors:
            try:
                elems = self.driver.find_elements(By.XPATH, sel)
                for e in elems:
                    try:
                        if not e.is_displayed():
                            continue
                        size = e.size
                        if size.get("width", 0) < 20 or size.get("height", 0) < 10:
                            continue
                        # التأكد القاطع من أنه ليس حقل البحث
                        data_tab = (e.get_attribute("data-tab") or "").strip()
                        if data_tab == "3":
                            continue
                        data_testid = (e.get_attribute("data-testid") or "").lower()
                        if "search" in data_testid:
                            continue
                        # التأكد من أنه ليس داخل #side (الشريط الجانبي)
                        is_in_side = self.driver.execute_script(
                            "return Boolean(arguments[0].closest('#side'));", e
                        )
                        if is_in_side:
                            continue
                        return e
                    except Exception:
                        continue
            except Exception:
                continue
        return None

    def _inject_text_to_input(self, msg_input, text: str) -> bool:
        """إدخال النص ككتابة بشرية من الكيبورد (وليس لصقاً فورياً).

        الترتيب الجديد (كتابة بشرية أولاً حتى يظهر 'يكتب...' للطرف الآخر):
        1) كتابة بشرية حقيقية عبر send_keys (حرف/مقطع + Shift+Enter) — تُظهر typing.
        2) كتابة تدريجية عبر JS على دفعات (تعمل في الخلفية تماماً) — تُظهر typing.
        3) JS insertText دفعة واحدة — احتياطي سريع فقط (لا يُظهر typing مطولاً).
        4) الحافظة Ctrl+V — احتياطي أخير فقط.
        """
        from selenium.webdriver.common.keys import Keys
        from selenium.webdriver.common.action_chains import ActionChains

        if not msg_input or not text:
            return False
        # Never operate on hidden template nodes (injection would vanish)
        try:
            if not msg_input.is_displayed():
                print("[inject_text] target not displayed, refusing")
                return False
        except Exception:
            return False

        # التركيز عبر JS فقط (يعمل في الخلفية — بدون click() فيزيائي يحتاج واجهة)
        try:
            self.driver.execute_script("arguments[0].focus();", msg_input)
        except Exception:
            pass
        time.sleep(0.2)

        # تفريغ أي نص موجود مسبقاً (JS فقط) — لأن رابط Prefill قد يكون ملأ الصندوق لصقاً
        try:
            self.driver.execute_script("""
                var el = arguments[0];
                el.focus();
                document.execCommand('selectAll', false, null);
                document.execCommand('delete', false, null);
            """, msg_input)
        except Exception:
            pass
        time.sleep(0.25)

        # الطريقة الأولى (الأساسية): كتابة بشرية حقيقية من الكيبورد
        try:
            print("[inject_text] ⌨️ typing human-like via keyboard...")
            self._type_human_like(msg_input, text)
            time.sleep(0.5)
            curr_text = self.driver.execute_script("return (arguments[0].innerText || arguments[0].textContent || '').trim();", msg_input)
            if len(curr_text) > 0:
                print("[inject_text] ✅ human keyboard typing done")
                return True
        except Exception as e:
            print(f"[inject_text] human typing note: {e}")

        # الطريقة الثانية: كتابة تدريجية عبر JS (خلفية 100% + تُظهر typing)
        try:
            print("[inject_text] ⌨️ typing progressively via JS chunks...")
            if self._js_type_human_like(msg_input, text):
                return True
        except Exception:
            pass

        # الطريقة الثالثة (احتياطي سريع فقط — لصق دفعة واحدة، لا يُظهر typing مطولاً):
        try:
            encoded = json.dumps(text)
            self.driver.execute_script(f"""
                var el = arguments[0];
                var str = {encoded};
                el.focus();
                document.execCommand('selectAll', false, null);
                document.execCommand('insertText', false, str);
                el.dispatchEvent(new InputEvent('beforeinput', {{ bubbles: true, cancelable: true, data: str, inputType: 'insertText' }}));
                el.dispatchEvent(new InputEvent('input', {{ bubbles: true, cancelable: true, data: str, inputType: 'insertText' }}));
                el.dispatchEvent(new Event('change', {{ bubbles: true }}));
            """, msg_input)
            time.sleep(0.5)
            curr_text = self.driver.execute_script("return (arguments[0].innerText || arguments[0].textContent || '').trim();", msg_input)
            if len(curr_text) > 0:
                return True
        except Exception:
            pass

        # الطريقة الرابعة (تعمل في الخلفية عبر CDP): send_keys سطر بسطر
        try:
            lines = text.split("\n")
            for l_idx, line in enumerate(lines):
                if line:
                    msg_input.send_keys(line)
                if l_idx < len(lines) - 1:
                    # Shift+Enter موجّه للعنصر نفسه (يعمل في الخلفية)
                    msg_input.send_keys(Keys.SHIFT + Keys.ENTER)
                time.sleep(0.04)
            time.sleep(0.5)
            curr_text = self.driver.execute_script("return (arguments[0].innerText || arguments[0].textContent || '').trim();", msg_input)
            if len(curr_text) > 0:
                return True
        except Exception:
            pass

        # الطريقة الخامسة (احتياطي أخير — تتطلب نافذة أمامية): Clipboard Paste
        try:
            copied = _copy_text_to_clipboard(text)
            if copied:
                try:
                    self.driver.execute_script("arguments[0].focus();", msg_input)
                except Exception:
                    pass
                ActionChains(self.driver).move_to_element(msg_input).click().key_down(Keys.CONTROL).send_keys('v').key_up(Keys.CONTROL).perform()
                time.sleep(0.5)
                curr_text = self.driver.execute_script("return (arguments[0].innerText || arguments[0].textContent || '').trim();", msg_input)
                if len(curr_text) > 0:
                    return True
        except Exception as e:
            print(f"[inject_text] Clipboard attempt note: {e}")

        return False

    def _dismiss_modals(self):
        """إغلاق أي نوافذ منبثقة أو تنبيهات أرقام غير صالحة بأمان فقط عند وجود نافذة منبثقة دون المساس بالمحادثة"""
        from selenium.webdriver.common.by import By
        try:
            modal_containers = self.driver.find_elements(By.XPATH,
                '//div[@data-animate-modal-popup="true"] | '
                '//div[@role="alertdialog"] | '
                '//div[@role="dialog"] | '
                '//div[contains(@data-testid, "popup-modal")] | '
                '//div[contains(@data-testid, "modal")]'
            )
            for modal in modal_containers:
                try:
                    if not modal.is_displayed():
                        continue
                    btns = modal.find_elements(By.XPATH, './/button | .//*[@role="button"]')
                    for btn in btns:
                        try:
                            if not btn.is_displayed():
                                continue
                            txt = (btn.text or "").strip().lower()
                            aria = (btn.get_attribute("aria-label") or "").strip().lower()
                            data_icon = btn.find_elements(By.XPATH, './/span[@data-icon="x" or @data-icon="X"]')
                            if txt in ["ok", "موافق", "حسناً", "حسنا", "close", "إغلاق", "dismiss"] or \
                               aria in ["close", "إغلاق", "ok", "موافق"] or len(data_icon) > 0:
                                try: btn.click()
                                except: self.driver.execute_script("arguments[0].click();", btn)
                                time.sleep(0.4)
                                return
                        except Exception:
                            continue
                except Exception:
                    continue
        except Exception:
            pass

    def _verify_message_sent(self, baseline_msgout_count: int = -1, prev_last_msgout_text: str = "",
                              expected_msg_fragment: str = "", is_attachment: bool = False) -> bool:
        """
        🛡️ التحقق الصارم الفعلي من نجاح الإرسال (افتراضياً False = غير مُرسل حتى يثبت العكس!).
        — القاعدة الذهبية: لا يعيد True أبداً بدون دليل مادي في الـ DOM يثبت ظهور رسالة جديدة.
        :param baseline_msgout_count: عدد الرسائل الصادرة قبل محاولة الإرسال
        :param prev_last_msgout_text: نص آخر رسالة صادرة قبل الإرسال (للمقارنة)
        :param expected_msg_fragment: مقطع من نص الرسالة المتوقع ظهوره بعد الإرسال (بعد تنظيف الرموز المخفية)
        :param is_attachment: هل هي مرفق (يبحث عن وسائط بدلاً من النص)
        :return: True فقط إذا وُجد دليل حقيقي على إرسال رسالة جديدة
        """
        from selenium.webdriver.common.by import By
        try:
            if not self.driver:
                return False

            _msgout_xpath = '//div[contains(@data-testid, "msg-out")] | //div[contains(@class, "message-out")] | //div[contains(@data-testid, "message-out")]'
            _current_msgouts = self.driver.find_elements(By.XPATH, _msgout_xpath)
            _current_count = len(_current_msgouts)

            # ─────────────────────────────────────────────────────────────────
            # 🔴 مستوى 1 (الأقوى فعلياً): زيادة عدد الرسائل الصادرة عن BASELINE
            # ─────────────────────────────────────────────────────────────────
            if baseline_msgout_count >= 0 and _current_count > baseline_msgout_count:
                return True

            # ─────────────────────────────────────────────────────────────────
            # 🟠 مستوى 2 (قوي): نص آخر رسالة صادرة يطابق الرسالة المتوقعة
            # ─────────────────────────────────────────────────────────────────
            if _current_msgouts:
                try:
                    _last_e = _current_msgouts[-1]
                    # استخدام JS للحصول على النص الحقيقي من DOM بدون React artifacts
                    _last_norm = self.driver.execute_script("""
                        (function(el){
                            if (!el) return '';
                            var t = (el.innerText || el.textContent || '').toString();
                            // إزالة الرموز المخفية والمسافات الزائدة
                            t = t.replace(/[\\u200B-\\u200F\\u202A-\\u202E\\u00AD\\u2060\\uFEFF]/g, '');
                            t = t.replace(/\\s+/g, ' ').trim();
                            return t.toLowerCase();
                        })(arguments[0]);
                    """, _last_e)

                    if expected_msg_fragment and len(expected_msg_fragment) > 3:
                        if expected_msg_fragment in _last_norm:
                            # التأكد أنها رسالة جديدة وليست رسالة قديمة بنفس المحتوى
                            _prev_norm = re.sub(r'[\u200B-\u200F\u202A-\u202E\u00AD\u2060\uFEFF\s]', '',
                                                prev_last_msgout_text or '').lower()
                            _expected_in_prev = expected_msg_fragment in _prev_norm
                            if not _expected_in_prev or (baseline_msgout_count >= 0 and _current_count > baseline_msgout_count):
                                return True
                            # حتى لو تطابق المحتوى القديم: تأكد أن الـ DOM changed
                            if _last_norm != _prev_norm:
                                return True

                    # للمرفقات: نتحقق من وجود وسائط (IMG / VIDEO / PDF preview) في آخر رسالة صادرة
                    if is_attachment:
                        try:
                            has_media_children = self.driver.execute_script("""
                                (function(el){
                                    if (!el) return false;
                                    // البحث عن صورة، فيديو، مستند، أو أيقونة ملف
                                    var has = el.querySelector('img, video, [data-testid*="image"], [data-testid*="video"], [data-testid*="document"], [aria-label*="file"], [data-testid*="media"]');
                                    if (has) return true;
                                    // البحث عن اسم ملف أو حجم الملف
                                    var html = el.innerHTML || '';
                                    if ((html.indexOf('.pdf') > -1 || html.indexOf('.docx') > -1 || html.indexOf('.xlsx') > -1)
                                        && (html.indexOf('KB') > -1 || html.indexOf('MB') > -1 || html.indexOf('bytes') > -1)) return true;
                                    return false;
                                })(arguments[0]);
                            """, _last_e)
                            if has_media_children and (_last_norm != (prev_last_msgout_text or '').strip().lower()
                                                      or (baseline_msgout_count >= 0 and _current_count > baseline_msgout_count)):
                                return True
                        except Exception:
                            pass
                except Exception:
                    pass

            # ─────────────────────────────────────────────────────────────────
            # 🟡 مستوى 3 (متوسط): علامات الحالة في آخر رسالة صادرة فقط
            #   — لا نعتبر مجرد وجود أي msg-out كنجاح (هذا هو خطأ سابقة)
            #   — نبحث عن علامات msg-time/check/dblcheck DIRECTLY داخل آخر msg-out فقط
            # ─────────────────────────────────────────────────────────────────
            if _current_msgouts:
                try:
                    _last_e = _current_msgouts[-1]
                    _icons = _last_e.find_elements(By.XPATH,
                        './/*[contains(@data-icon, "msg-time") or contains(@data-icon, "msg-check") or contains(@data-icon, "msg-dblcheck")]')
                    if _icons:
                        # التأكد من أنها ليست نفس رسالة قديمة (محتوى جديد أو زيادة في العدد)
                        _is_new_content = (baseline_msgout_count >= 0 and _current_count > baseline_msgout_count)
                        try:
                            if not _is_new_content:
                                _last_txt = (_last_e.text or "").strip()
                                _prev_txt = (prev_last_msgout_text or "").strip()
                                if _last_txt and _prev_txt and _last_txt != _prev_txt:
                                    _is_new_content = True
                                elif expected_msg_fragment and len(expected_msg_fragment) > 3:
                                    _ln = (_last_txt or '').lower()
                                    _pn = (_prev_txt or '').lower()
                                    if expected_msg_fragment in _ln and expected_msg_fragment not in _pn:
                                        _is_new_content = True
                        except Exception:
                            pass
                        if _is_new_content:
                            return True
                except Exception:
                    pass

            # ─────────────────────────────────────────────────────────────────
            # 🔵 مستوى 4 (ضعيف جداً): نجاح في مصدر الصفحة
            #   — فقط إذا كان هناك فشل مؤكد، نعيد False
            #   — الافتراضي نعيد False صارمة! لا نعطي نجاح ساهل
            # ─────────────────────────────────────────────────────────────────
            try:
                src_last = (self.driver.page_source or "")[-8000:].lower()
                bad_words = [
                    "couldn't send", "can't send this message",
                    "غير قادر على الإرسال", "فشل إرسال الرسالة",
                    "failed to send", "message not delivered",
                    "only admins can send", "blocked", "you need to save",
                    "you are blocked", "تم حظرك", "لا يمكن الإرسال",
                    "red clock", "error",
                ]
                if any(w in src_last for w in bad_words):
                    return False  # فشل مؤكد
            except Exception:
                pass

            # ===== ⚠️ افتراضي صارم: False (لا نجاح بدون دليل قاطع!) =====
            return False
        except Exception:
            return False

    def _normalize_phone(self, phone: str) -> str:
        """Standardize phone to international digits format (e.g. 9665XXXXXXXX)."""
        if not phone:
            return ""
        # 1. استخدام formatter الذكي من phone_utils إن أمكن
        try:
            from src.utils.phone_utils import format_phone_number
            fmt = format_phone_number(phone)
            if fmt:
                clean_fmt = "".join(filter(str.isdigit, str(fmt)))
                if len(clean_fmt) >= 8:
                    return clean_fmt
        except Exception:
            pass

        # 2. تنظيف مباشر للأرقام
        clean = "".join(filter(str.isdigit, str(phone)))
        if not clean:
            return ""
        # Local Saudi numbers
        if clean.startswith("05") and len(clean) == 10:
            return "966" + clean[1:]
        if clean.startswith("5") and len(clean) == 9:
            return "966" + clean
        if clean.startswith("00"):
            return clean[2:]
        return clean

    def _auto_handle_popups(self):
        """Automatically dismiss or accept common WhatsApp Web popups (Use Here, etc.) — 2026 Edition."""
        if not self.driver: return
        from selenium.webdriver.common.by import By
        try:
            # 1. 'Use Here' / 'استخدام هنا' popup — أحدث النسخ 2024-2026
            use_here_selectors = [
                '//button[contains(normalize-space(.), "Use Here") or contains(normalize-space(.), "استخدام هنا") or contains(normalize-space(.), "استخدم هنا") or contains(normalize-space(.), "Use on this device") or contains(normalize-space(.), "استخدم على هذا الجهاز")]',
                '//div[@role="button"][contains(normalize-space(.), "Use Here") or contains(normalize-space(.), "استخدام هنا") or contains(normalize-space(.), "استخدم هنا") or contains(normalize-space(.), "Use on this device") or contains(normalize-space(.), "استخدم على هذا الجهاز")]',
                # data-testid الجديد لـ Use Here
                '//*[contains(@data-testid, "use-here")]//button',
                '//*[contains(@data-testid, "use-here")]//*[@role="button"]',
            ]
            for sel in use_here_selectors:
                use_here_btns = self.driver.find_elements(By.XPATH, sel)
                for btn in use_here_btns:
                    try:
                        if btn.is_displayed():
                            try:
                                btn.click()
                            except:
                                try:
                                    self.driver.execute_script("arguments[0].click();", btn)
                                except:
                                    pass
                            time.sleep(1.0)
                            return
                    except: pass
            # 2. إشعارات الواتساب (Turn on notifications / تفعيل الإشعارات)
            try:
                notif_close_selectors = [
                    '//div[contains(@data-testid, "popup-notification")]//span[@data-icon="x"]/parent::*',
                    '//*[contains(@data-testid, "notification-attention")]//*[@role="button" and contains(@aria-label,"Close")]',
                ]
                for sel in notif_close_selectors:
                    btns = self.driver.find_elements(By.XPATH, sel)
                    for btn in btns:
                        try:
                            if btn.is_displayed():
                                btn.click()
                                time.sleep(0.8)
                        except: pass
            except Exception: pass
        except Exception: pass

    def send_message(self, phone, message, attachment_path=None, verbatim=False):
        """إرسال رسالة واتساب مع مرفقات اختيارية.

        verbatim=True (رسائل العملاء المخصصة): يُرسل النص كما هو حرفياً —
        يُحل Spintax فقط دون تنويع الصياغة أو تنظيف، مع حماية التوقيع.
        verbatim=False (الوضع الافتراضي للتسويق): تنويع كامل ضد الحظر.
        """
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.common.keys import Keys
        from selenium.webdriver.common.action_chains import ActionChains
        import urllib.parse

        print(f"[{time.strftime('%H:%M:%S')}] ========== STARTING SEND MESSAGE ==========")
        print(f"[{time.strftime('%H:%M:%S')}] Phone: {phone}")
        print(f"[{time.strftime('%H:%M:%S')}] Has attachment: {attachment_path is not None}")
        print(f"[{time.strftime('%H:%M:%S')}] Message length: {len(message) if message else 0}")

        if not self.driver:
            print(f"[{time.strftime('%H:%M:%S')}] ❌ FAILED: Engine Offline (المحرك غير متصل)")
            return False, "Engine Offline (المحرك غير متصل)"
        try:
            _ = self.driver.window_handles
            print(f"[{time.strftime('%H:%M:%S')}] ✅ OPEN_CHAT: Driver is connected")
        except Exception as e:
            self.driver = None
            print(f"[{time.strftime('%H:%M:%S')}] ❌ FAILED: Engine Disconnected - {e}")
            return False, "Engine Disconnected (المتصفح مغلق)"

        # 🛡️ 1. فحص حدود الأمان — ⏸️ عند المنع: استراحة أمان مؤقتة ثم استئناف من نفس الرقم
        # (لا إيقاف نهائي للحملة هنا أبداً؛ العدّاد والاستراحة بيد المُرسِل الذي يملك زر الإيقاف)
        allowed, allow_reason, pause_kind, pause_secs = self.check_send_allowed_detailed()
        if not allowed:
            self.last_error = f"SAFETY PAUSE ({pause_kind}): {allow_reason}"
            print(f"[{time.strftime('%H:%M:%S')}] ⏸️ SAFETY PAUSE {pause_kind} for {pause_secs}s: {allow_reason}")
            return False, format_safety_pause(pause_kind, pause_secs, allow_reason)

        self.simulate_human_browsing()

        try:
            clean_phone = self._normalize_phone(phone)
            # 🕌 إخراج توقيع العملاء جانباً قبل التنويع/التنظيف ثم إعادته حرفياً
            # بمحاذاة يسارية في الربع الأخير من الرسالة
            _sig_block = ""
            _sig_en = ""
            if message:
                message, _sig_block = split_emp_signature(message)
                message, _sig_en = split_en_signature(message)
                if verbatim:
                    # نص العميل حرفياً: Spintax فقط، بلا تنويع ولا تنظيف
                    message = parse_spintax(message)
                else:
                    message = strip_bidi_controls(message)
                    message = obfuscate_message(message)
                if _sig_en:
                    message = (message.rstrip() + _sig_en) if message.strip() else _sig_en.lstrip()
                if _sig_block:
                    message = (message.rstrip() + _sig_block) if message.strip() else _sig_block.lstrip()

            if len(clean_phone) < 8:
                self.update_daily_stats(False, is_invalid_number=True)
                print(f"[{time.strftime('%H:%M:%S')}] ❌ FAILED: Invalid phone number ({phone})")
                return False, f"رقم غير صالح ({phone})"

            # إغلاق أي نوافذ منبثقة سابقة
            self._auto_handle_popups()
            self._dismiss_modals()
            time.sleep(0.4)

            # 🌐 2. التنقل لرابط المحادثة WITHOUT نص مسبق — حتى تُكتب الرسالة
            # حرفاً بحرف من الكيبورد (تُظهر 'يكتب...' للطرف الآخر) بدل اللصق الفوري
            # ملاحظة: ?text= في الرابط كان يملأ الصندوق لصقاً دفعة واحدة — أُلغي عمداً
            target_url = f"https://web.whatsapp.com/send/?phone={clean_phone}"
            print(f"[{time.strftime('%H:%M:%S')}] 🚀 OPEN_CHAT: Navigating to: {clean_phone}... (human-typing mode)")

            # محاولة التنقل الداخلي لتجنب إعادة تحميل الصفحة الكاملة
            navigated = False
            try:
                curr_url = self.driver.current_url or ""
                if "web.whatsapp.com" in curr_url:
                    self.driver.execute_script(f"""
                        var a = document.getElementById('__wa_nav_link');
                        if (!a) {{
                            a = document.createElement('a');
                            a.id = '__wa_nav_link';
                            a.style.display = 'none';
                            document.body.appendChild(a);
                        }}
                        a.href = '{target_url}';
                        a.click();
                    """)
                    navigated = True
                    print(f"[{time.strftime('%H:%M:%S')}] ✅ OPEN_CHAT: Navigated via JS link")
            except Exception as e:
                print(f"[{time.strftime('%H:%M:%S')}] ⚠️ OPEN_CHAT: JS navigation failed: {e}")
                navigated = False

            if not navigated:
                try:
                    self.driver.get(target_url)
                    print(f"[{time.strftime('%H:%M:%S')}] ✅ OPEN_CHAT: Navigated via driver.get()")
                except Exception as e_nav:
                    print(f"[{time.strftime('%H:%M:%S')}] ⚠️ OPEN_CHAT: Navigation retry via JS: {e_nav}")
                    self.driver.execute_script(f"window.location.href = '{target_url}';")

            # فترة انتظار أولية لتهيئة واجهة المحادثة
            time.sleep(random.uniform(2.5, 4.0))
            print(f"[{time.strftime('%H:%M:%S')}] ✅ OPEN_CHAT: Navigation completed, waiting for chat to load")

            # ⏳ 3. حلقة انتظار ظهور صندوق الكتابة أو نافذة خطأ الرقم غير المسجل (حتى 35 ثانية)
            wait_start = time.time()
            msg_input = None
            is_invalid_num = False
            invalid_reason = "رقم غير مسجل في الواتساب"
            invalid_detection_count = 0  # عداد للتحقق المتعدد من الرقم غير الصالح

            while time.time() - wait_start < 35:
                self._auto_handle_popups()

                # A. التحقق من ظهور نافذة رقم غير مسجل (مع تحقق متعدد لتجنب الأخطاء)
                try:
                    dialogs = self.driver.find_elements(By.XPATH,
                        '//div[@data-animate-modal-popup="true"] | '
                        '//div[@role="alertdialog"] | //div[@role="dialog"] | '
                        '//div[contains(@data-testid, "popup-modal")] | '
                        '//div[contains(@data-testid, "modal")]'
                    )
                    bad_phrases = [
                        "phone number shared via url is invalid",
                        "this phone number is not on whatsapp",
                        "رقم الهاتف غير مسجل في الواتساب",
                        "رقم الهاتف الذي شاركته عبر الرابط غير صالح",
                        "رقم الهاتف الذي تمت مشاركته عبر رابط غير صالح",
                        "الرقم غير مسجل في الواتساب",
                        "الرقم غير مسجل في واتساب",
                        "الرقم الذي أدخلته غير صالح",
                        "رقم الهاتف غير صالح",
                        "not on whatsapp",
                        "url is invalid",
                        "invalid url",
                        "هذا الرقم ليس مسجلاً",
                    ]
                    for d in dialogs:
                        try:
                            if not d.is_displayed():
                                continue
                            d_text = (d.text or "").strip().lower()
                            if len(d_text) < 8:
                                continue
                            if any(bp in d_text for bp in bad_phrases):
                                invalid_detection_count += 1
                                # نحتاج للتحقق مرتين متتاليتين لتجنب الأخطاء المؤقتة
                                if invalid_detection_count >= 2:
                                    is_invalid_num = True
                                    invalid_reason = "رقم غير مسجل في الواتساب"
                                    break
                        except Exception:
                            continue
                    if is_invalid_num:
                        break
                except Exception:
                    pass

                # B. التحقق من ظهور صندوق كتابة المحادثة (داخل الفوتر حصراً)
                msg_input = self._find_input_box()
                if msg_input is not None and msg_input.is_displayed():
                    # إذا وجد صندوق الكتابة، الرقم صالح - إلغاء أي اكتشاف خاطئ للرقم غير الصالح
                    is_invalid_num = False
                    invalid_detection_count = 0
                    break

                # إذا لم يبدأ التنقل الداخلي، استخدام driver.get كإجراء احتياطي
                if time.time() - wait_start > 6 and not msg_input:
                    try:
                        curr = self.driver.current_url or ""
                        if clean_phone not in curr:
                            self.driver.get(target_url)
                            time.sleep(2.0)
                    except Exception:
                        pass

                time.sleep(0.5)

            # معالجة الرقم غير المسجل
            if is_invalid_num:
                self._dismiss_modals()
                self.update_daily_stats(False, is_invalid_number=True)
                print(f"[{time.strftime('%H:%M:%S')}] ❌ رقم غير مسجل: {clean_phone}")
                return False, invalid_reason

            # فحص أخير إذا لم يتم العثور على صندوق الكتابة
            if not msg_input:
                msg_input = self._find_input_box()

            if not msg_input:
                self._dismiss_modals()
                self.update_daily_stats(False, is_invalid_number=False)
                print(f"[{time.strftime('%H:%M:%S')}] ❌ FAILED: Could not find message input box")
                return False, "فشل في فتح المحادثة أو العثور على صندوق الرسائل (يرجى التأكد من استقرار الإنترنت)"
            
            print(f"[{time.strftime('%H:%M:%S')}] ✅ MESSAGE_BOX_FOUND: Message input box found and ready")

            time.sleep(0.5)

            # 📊 قياس عدد الرسائل الصادرة في هذه المحادثة قبل الإرسال (Baseline)
            _baseline_xpath = '//div[contains(@data-testid, "msg-out")] | //div[contains(@class, "message-out")] | //div[contains(@class, "message-sent")] | //div[contains(@class, "outgoing")]'
            try:
                _baseline_count = len(self.driver.find_elements(By.XPATH, _baseline_xpath))
                print(f"[{time.strftime('%H:%M:%S')}] 📊 Baseline message count: {_baseline_count}")
            except Exception as e:
                print(f"[{time.strftime('%H:%M:%S')}] ⚠️ Error getting baseline count: {e}")
                _baseline_count = -1

            # 📊 خط أساس لرسائل الوسائط/المستندات وحدها — حتى لا يخدعنا
            # مستند قديم في المحادثة فيُعتبر إرسالاً ناجحاً زوراً
            _media_xpath = ('//div[contains(@data-testid, "msg-out")]//div[contains(@class, "message-document")] | '
                            '//div[contains(@data-testid, "msg-out")]//div[contains(@class, "message-image")] | '
                            '//div[contains(@data-testid, "msg-out")]//div[contains(@class, "message-video")] | '
                            '//div[contains(@data-testid, "msg-out")]//div[contains(@class, "document")]')
            try:
                _media_baseline = len(self.driver.find_elements(By.XPATH, _media_xpath))
                print(f"[{time.strftime('%H:%M:%S')}] 📊 Baseline media count: {_media_baseline}")
            except Exception as e:
                print(f"[{time.strftime('%H:%M:%S')}] ⚠️ Error getting media baseline: {e}")
                _media_baseline = -1

            # 📎 4. التعامل مع المرفقات (سواء ملف واحد أو قائمة ملفات PDF، فيديو، صور)
            raw_attachments = []
            _requested_attachments = []
            if attachment_path:
                print(f"[{time.strftime('%H:%M:%S')}] 📎 ATTACHMENT_STARTED: Processing attachments...")
                if isinstance(attachment_path, (list, tuple, set)):
                    _requested_attachments = [str(p) for p in attachment_path if p]
                elif isinstance(attachment_path, str):
                    _requested_attachments = [attachment_path]
                raw_attachments = [p for p in _requested_attachments if os.path.exists(p)]
                _missing_attachments = [p for p in _requested_attachments if not os.path.exists(p)]
                print(f"[{time.strftime('%H:%M:%S')}] 📎 ATTACHMENT_STARTED: Found {len(raw_attachments)} attachments (requested {len(_requested_attachments)})")
                # 🛡️ لا تُرسل الرسالة نصية فقط إذا طُلبت مرفقات ولم تعد ملفاتها موجودة
                # (مثلاً بعد إعادة تشغيل الخادم أو حذف الملفات المؤقتة) — أفشل بوضوح بدلاً من الإرسال الناقص
                if _missing_attachments:
                    _missing_names = ", ".join(os.path.basename(p) or p for p in _missing_attachments[:3])
                    self.update_daily_stats(False, is_invalid_number=False)
                    msg_missing = f"ملفات المرفقات غير متوفرة: {_missing_names}"
                    print(f"[{time.strftime('%H:%M:%S')}] ❌ ATTACHMENT_MISSING: {msg_missing}")
                    return False, msg_missing

            if raw_attachments:
                temp_dir = os.path.join(self.session_path, "temp_uploads")
                os.makedirs(temp_dir, exist_ok=True)

                attach_selectors = [
                    '//*[contains(@data-testid, "conversation-attach-button")]',
                    '//div[contains(@data-testid, "conversation-attach-button")]',
                    '//span[@data-icon="attach-menu-plus"]/parent::*',
                    '//span[@data-icon="attach-menu-plus"]',
                    '//span[@data-icon="plus"]/parent::*',
                    '//span[@data-icon="plus"]',
                    '//button[contains(@aria-label, "Attach")]',
                    '//button[contains(@aria-label, "إرفاق")]',
                    '//div[@title="Attach"]',
                    '//div[@title="إرفاق"]',
                ]

                def _open_attach_menu():
                    # Background-safe: JS click أولاً (يعمل والمتصفح في الخلفية)
                    for sel in attach_selectors:
                        try:
                            btns = self.driver.find_elements(By.XPATH, sel)
                            if btns and btns[0].is_displayed():
                                try:
                                    self.driver.execute_script(
                                        "arguments[0].scrollIntoView({block:'center'}); arguments[0].click();",
                                        btns[0])
                                except Exception:
                                    try:
                                        btns[0].click()
                                    except Exception:
                                        try:
                                            ActionChains(self.driver).move_to_element(btns[0]).pause(0.2).click().perform()
                                        except Exception:
                                            continue
                                return True
                        except Exception:
                            continue
                    return False

                def _select_document_option():
                    """النقر على خيار 'مستند' لتفعيل مسار المستندات في واتساب.

                    ملاحظة: هذا النقر يفتح نافذة ملفات النظام — تُغلق برمجياً
                    بعد تسليم الملف (لا حاجة لأي تدخل يدوي).
                    """
                    document_selectors = [
                        '//span[text()="مستند"]/ancestor::*[@role="button"][1]',
                        '//span[text()="Document"]/ancestor::*[@role="button"][1]',
                        '//li[@role="button"][.//span[contains(text(), "مستند") or contains(text(), "Document")]]',
                        '//span[contains(text(), "مستند")]/parent::button',
                        '//span[contains(text(), "Document")]/parent::button',
                        '//div[@title="Document"]',
                        '//div[@title="مستند"]',
                        '//button[contains(@aria-label, "Document")]',
                        '//button[contains(@aria-label, "مستند")]',
                        '//span[text()="مستند"]',
                        '//span[text()="Document"]',
                    ]
                    for sel in document_selectors:
                        try:
                            btns = self.driver.find_elements(By.XPATH, sel)
                            for b in btns:
                                try:
                                    if b.is_displayed():
                                        try:
                                            self.driver.execute_script("arguments[0].click();", b)
                                        except Exception:
                                            b.click()
                                        print(f"[{time.strftime('%H:%M:%S')}] ✅ ATTACHMENT_SELECTED: Document option clicked ({sel[:60]})")
                                        return True
                                except Exception:
                                    continue
                        except Exception:
                            continue
                    print(f"[{time.strftime('%H:%M:%S')}] ⚠️ ATTACHMENT_SELECTED: Document option not found")
                    return False

                def _close_native_dialog():
                    """إغلاق نافذة ملفات النظام بعد تسليم الملف برمجياً.

                    التسليم يتم عبر send_keys (لا يحتاج النافذة مفتوحة) —
                    والإغلاق هنا مثبت عملياً أنه لا يلغي الرفع (نجاح كامل
                    موثق). تُغلق النافذة نفسها فقط بعنوان فتح/Open.
                    """
                    if os.name != 'nt':
                        return False
                    try:
                        import ctypes
                        user32 = ctypes.windll.user32
                        for _title in ["Open", "فتح"]:
                            try:
                                hwnd = user32.FindWindowW("#32770", _title)
                            except Exception:
                                hwnd = 0
                            if hwnd:
                                try:
                                    user32.PostMessageW(hwnd, 0x0010, 0, 0)
                                except Exception:
                                    pass
                                time.sleep(0.8)
                                return True
                        return False
                    except Exception:
                        return False

                media_exts = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.mp4', '.mov', '.avi', '.mkv', '.3gp'}
                document_exts = {'.pdf', '.doc', '.docx', '.txt', '.xls', '.xlsx', '.ppt', '.pptx', '.rtf', '.odt', '.ods', '.odp', '.csv', '.zip', '.rar', '.7z', '.mp3', '.wav', '.m4a', '.ogg', '.aac'}

                def _get_target_file_input(ext):
                    ext_lower = ext.lower()
                    is_media = ext_lower in media_exts
                    is_document = ext_lower in document_exts
                    file_inputs = self.driver.find_elements(By.XPATH, '//input[@type="file"]')
                    if not file_inputs:
                        return None
                    
                    msg = f"🔍 _get_target_file_input: Found {len(file_inputs)} file inputs"
                    print(f"[{time.strftime('%H:%M:%S')}] {msg}")
                    logger.info(msg)
                    
                    for i, finp in enumerate(file_inputs):
                        try:
                            acc = (finp.get_attribute("accept") or "").lower()
                            msg = f"🔍 File input {i+1}: accept='{acc}'"
                            print(f"[{time.strftime('%H:%M:%S')}] {msg}")
                            logger.info(msg)
                        except Exception as e:
                            msg = f"⚠️ Error getting accept attribute: {e}"
                            print(f"[{time.strftime('%H:%M:%S')}] {msg}")
                            logger.info(msg)
                    
                    # للمستندات: جرب جميع inputs من الأخير إلى الأول
                    if is_document:
                        msg = f"🔍 _get_target_file_input: Document file, trying inputs from last to first"
                        print(f"[{time.strftime('%H:%M:%S')}] {msg}")
                        logger.info(msg)
                        # عكس القائمة لنجرب من الأخير إلى الأول
                        for finp in reversed(file_inputs):
                            acc = (finp.get_attribute("accept") or "").lower()
                            # تجنب inputs للصور فقط أو الفيديو فقط
                            if "image" in acc and "video" not in acc and "document" not in acc and "*" not in acc:
                                continue
                            if "video" in acc and "image" not in acc and "document" not in acc and "*" not in acc:
                                continue
                            msg = f"✅ _get_target_file_input: Selected document input with accept='{acc}'"
                            print(f"[{time.strftime('%H:%M:%S')}] {msg}")
                            logger.info(msg)
                            return finp
                        # Fallback: آخر input
                        msg = f"⚠️ _get_target_file_input: No suitable document input, using last input"
                        print(f"[{time.strftime('%H:%M:%S')}] {msg}")
                        logger.info(msg)
                        return file_inputs[-1]
                    
                    # للصور/الفيديو: ابحث عن input للصور/الفيديو
                    if is_media:
                        for finp in file_inputs:
                            acc = (finp.get_attribute("accept") or "").lower()
                            if "image" in acc or "video" in acc:
                                msg = f"✅ _get_target_file_input: Selected media input with accept='{acc}'"
                                print(f"[{time.strftime('%H:%M:%S')}] {msg}")
                                logger.info(msg)
                                return finp
                        msg = f"⚠️ _get_target_file_input: No media input, using first input"
                        print(f"[{time.strftime('%H:%M:%S')}] {msg}")
                        logger.info(msg)
                        return file_inputs[0]
                    
                    # للملفات الأخرى: استخدام last input
                    msg = f"⚠️ _get_target_file_input: Unknown file type, using last input"
                    print(f"[{time.strftime('%H:%M:%S')}] {msg}")
                    logger.info(msg)
                    return file_inputs[-1]

                caption_injected = False
                created_temp_subfolders = []

                try:
                    for att_idx, single_att in enumerate(raw_attachments):
                        print(f"[{time.strftime('%H:%M:%S')}] 📎 ATTACHMENT_SELECTED: Processing attachment {att_idx + 1}/{len(raw_attachments)}: {os.path.basename(single_att)}")
                        ext = os.path.splitext(single_att)[1].lower()
                        # baseline خاص بهذا المرفق (حتى لا يُعتبر مرفق لاحق "مرسل" بسبب مرفق سابق)
                        try:
                            _att_media_baseline = len(self.driver.find_elements(By.XPATH, _media_xpath))
                        except Exception:
                            _att_media_baseline = _media_baseline

                        # وقفة طبيعية لمحاكاة السلوك البشري إذا كان هناك أكثر من مرفق
                        if att_idx > 0:
                            time.sleep(random.uniform(2.5, 4.0))

                        # فتح قائمة الإرفاق وجعل file inputs تظهر
                        print(f"[{time.strftime('%H:%M:%S')}] 📎 ATTACHMENT_SELECTED: Opening attach menu to reveal file inputs...")
                        opened = _open_attach_menu()
                        if not opened:
                            print(f"[{time.strftime('%H:%M:%S')}] ⚠️ ATTACHMENT_SELECTED: First attempt failed, retrying...")
                            time.sleep(0.8)
                            opened = _open_attach_menu()
                        if not opened:
                            print(f"[{time.strftime('%H:%M:%S')}] ❌ ATTACHMENT_SELECTED: Failed to find attach button")
                            self.update_daily_stats(False, is_invalid_number=False)
                            return False, "فشل العثور على زر الإرفاق"
                        print(f"[{time.strftime('%H:%M:%S')}] ✅ ATTACHMENT_SELECTED: Attach menu opened")

                        # الحفاظ على الاسم الأصلي للملف داخل مجلد مؤقت فريد
                        orig_name = os.path.basename(single_att)
                        send_subfolder = os.path.join(temp_dir, f"send_{int(time.time()*1000)}_{random.randint(100, 999)}")
                        os.makedirs(send_subfolder, exist_ok=True)
                        created_temp_subfolders.append(send_subfolder)
                        ready_path = os.path.join(send_subfolder, orig_name)
                        shutil.copy2(single_att, ready_path)
                        print(f"[{time.strftime('%H:%M:%S')}] ✅ ATTACHMENT_UPLOAD_STARTED: File copied to temp: {ready_path}")
                        # تثبيت الملف: انتظر استقرار الحجم (مضاد الفيروسات قد
                        # يفحص النسخة لحظة إنشائها فيقرأها المتصفح ناقصة فيُرفض)
                        try:
                            _stable_ok = False
                            _last_sz = -1
                            for _st in range(6):
                                _sz = os.path.getsize(ready_path)
                                if _sz == _last_sz and _sz > 0:
                                    with open(ready_path, "rb") as _fh:
                                        _magic = _fh.read(5)
                                    if _magic.startswith(b"%PDF") or ext.lower() != ".pdf":
                                        _stable_ok = True
                                        break
                                _last_sz = _sz
                                time.sleep(0.5)
                            print(f"[{time.strftime('%H:%M:%S')}] 📄 file stable: {_stable_ok} size={_last_sz}")
                            if not _stable_ok:
                                self.update_daily_stats(False, is_invalid_number=False)
                                return False, "تعذر تجهيز الملف (غير مستقر/تالف)"
                        except Exception as e:
                            print(f"[{time.strftime('%H:%M:%S')}] ⚠️ file stability check note: {e}")

                        # ملاحظة هامة: لا ننقر خيار 'مستند' أبداً — نقره يفتح
                        # نافذة ملفات النظام وتعطل الأتمتة. نرفع عبر مدخل الملف
                        # الصحيح مباشرة (التحديد البرمجي لا يفتح أي نافذة).
                        def _visible_toasts():
                            """عناصر تنبيه 'غير مدعوم' الظاهرة حالياً (بهوية العنصر
                            لا بالنص فقط — حتى لا يلوث تنبيه قديم فحص محاولة جديدة)."""
                            try:
                                els = self.driver.find_elements(By.XPATH,
                                    '//div[contains(@data-testid,"toast") or @role="alert"'
                                    ' or contains(@data-testid,"notification") or contains(@data-testid,"modal")'
                                    ' or contains(@data-testid,"media-preview") or contains(@data-testid,"drawer")]'
                                    '//*[contains(text(),"غير مدعوم") or contains(text(),"not supported")]')
                                return [e for e in els if e.is_displayed()]
                            except Exception:
                                return []

                        def _wait_no_toasts(timeout=6.0):
                            _t0 = time.time()
                            while time.time() - _t0 < timeout:
                                if not _visible_toasts():
                                    return
                                time.sleep(0.5)

                        def _doc_preview_now():
                            try:
                                rts = self.driver.find_elements(By.XPATH,
                                    '//div[contains(@data-testid,"media-preview")] | //div[contains(@data-testid,"drawer-middle")]')
                                return bool(rts and any(r.is_displayed() for r in rts))
                            except Exception:
                                return False

                        def _dismiss_layer():
                            try:
                                ActionChains(self.driver).send_keys(Keys.ESCAPE).perform()
                            except Exception:
                                pass
                            time.sleep(1.5)

                        def _input_doc_score(finp):
                            try:
                                acc = (finp.get_attribute("accept") or "").lower()
                            except Exception:
                                acc = ""
                            if any(k in acc for k in [".pdf", "application/", ".doc", "text/", ".xls", ".ppt", ".zip"]):
                                return 0
                            if "*" in acc and "image" not in acc and "video" not in acc:
                                return 1
                            if not acc.strip():
                                return 2
                            if "image" in acc and "video" not in acc:
                                return 4
                            if "video" in acc and "image" not in acc:
                                return 4
                            return 3

                        is_doc = ext.lower() in document_exts
                        if is_doc:
                            # مسار المستندات: (1) النقر على خيار 'مستند' لتفعيل
                            # المسار الصحيح، (2) الرفع عبر أحدث مدخل (الذي كشفه
                            # النقر)، (3) إغلاق نافذة النظام برمجياً فوراً —
                            # ثم التحقق من المعاينة. التنبيهات القديمة تُتجاهل.
                            _doc_mode = _select_document_option()
                            if not _doc_mode:
                                time.sleep(0.8)
                                _doc_mode = _select_document_option()
                            time.sleep(1.0)
                            _uploaded = False
                            _need_menu = False
                            _trail = []
                            for _round in range(3):
                                if _need_menu:
                                    _open_attach_menu()
                                    time.sleep(1.0)
                                _wait_no_toasts(6.0)
                                try:
                                    _inputs = self.driver.find_elements(By.XPATH, '//input[@type="file"]')
                                except Exception:
                                    _inputs = []
                                if not _inputs:
                                    print(f"[{time.strftime('%H:%M:%S')}] ❌ ATTACHMENT_UPLOAD: No file inputs (round {_round + 1})")
                                    _trail.append(f"r{_round + 1}:no-input")
                                    _need_menu = True
                                    continue
                                if _round == 0 and _doc_mode:
                                    # أول محاولة: أحدث مدخل (مدخل المستندات المكشوف)
                                    _ordered = [_inputs[-1]]
                                else:
                                    _ordered = sorted(_inputs, key=_input_doc_score)
                                _cand = _ordered[0]
                                _before = _visible_toasts()
                                # الرفع المباشر عبر المدخل (لا يفتح نافذة نظام) —
                                # النقر على 'مستند' كشف مدخل المستندات مسبقاً
                                try:
                                    _cand.send_keys(ready_path)
                                    print(f"[{time.strftime('%H:%M:%S')}] ⬆️ ATTACHMENT_UPLOAD: path sent (round {_round + 1})")
                                except Exception as e:
                                    print(f"[{time.strftime('%H:%M:%S')}] ⚠️ ATTACHMENT_UPLOAD: send_keys failed: {e}")
                                    _trail.append(f"r{_round + 1}:sendkeys-fail")
                                    _need_menu = True
                                    continue
                                time.sleep(1.0)
                                # إغلاق نافذة النظام (فتحها النقر على 'مستند') —
                                # الملف سُلّم برمجياً والإغلاق لا يلغيه (مثبت عملياً)
                                _close_native_dialog()
                                # انتظار صبور حتى 15 ثانية: لا نهدم (Escape) رفعاً
                                # قد يكون ما زال يُعالج — فقط الرفض الصريح يعيد المحاولة
                                _t0 = time.time()
                                _round_done = False
                                while time.time() - _t0 < 15:
                                    try:
                                        _after = _visible_toasts()
                                        _new_toast = [t for t in _after if t not in _before]
                                    except Exception:
                                        _new_toast = []
                                    if _new_toast:
                                        print(f"[{time.strftime('%H:%M:%S')}] ❌ ATTACHMENT_UPLOAD: rejected as unsupported, trying next input...")
                                        _trail.append(f"r{_round + 1}:toast")
                                        _dismiss_layer()
                                        _need_menu = True
                                        _round_done = True
                                        break
                                    if _doc_preview_now():
                                        _uploaded = True
                                        _trail.append(f"r{_round + 1}:preview-ok")
                                        print(f"[{time.strftime('%H:%M:%S')}] ✅ ATTACHMENT_UPLOAD: document preview visible")
                                        break
                                    time.sleep(1.0)
                                if _uploaded or _round_done:
                                    if _uploaded:
                                        break
                                    continue
                                print(f"[{time.strftime('%H:%M:%S')}] ⚠️ ATTACHMENT_UPLOAD: slow/no preview after 15s, resetting layer...")
                                _trail.append(f"r{_round + 1}:timeout")
                                _dismiss_layer()
                                _need_menu = True
                            _close_native_dialog()
                            if not _uploaded:
                                self.update_daily_stats(False, is_invalid_number=False)
                                return False, "تعذر رفع المستند [" + "|".join(_trail) + "]"
                            time.sleep(2.5)
                            print(f"[{time.strftime('%H:%M:%S')}] ⏳ PDF_UPLOAD_STARTED: Waiting for preview to settle...")
                        else:
                            # الوسائط (صور/فيديو): جرّب مداخل الملفات بالتوالي حتى تظهر
                            # المعاينة، وإن تعذّر جرّب مدخل المستندات (نفس مسار PDF
                            # الناجح) كاحتياط أخير حتى لا يُفقد الفيديو أبداً.
                            _media_uploaded = False
                            _media_trail = []
                            for _m_round in range(4):
                                if _m_round > 0:
                                    try:
                                        _dismiss_layer()
                                    except Exception:
                                        pass
                                    time.sleep(1.0)
                                    try:
                                        _open_attach_menu()
                                    except Exception:
                                        pass
                                    time.sleep(1.0)
                                try:
                                    _inputs_now = self.driver.find_elements(By.XPATH, '//input[@type="file"]')
                                except Exception:
                                    _inputs_now = []
                                if not _inputs_now:
                                    _media_trail.append(f"r{_m_round + 1}:no-input")
                                    continue
                                if _m_round == 0:
                                    _first_inp = _get_target_file_input(ext)
                                    _cand_list = [_first_inp] if _first_inp is not None else _inputs_now[:1]
                                elif _m_round == 1:
                                    _cand_list = [f for f in _inputs_now if ("image" in (f.get_attribute("accept") or "").lower() or "video" in (f.get_attribute("accept") or "").lower())][:1] or _inputs_now[:1]
                                elif _m_round == 2:
                                    _cand_list = sorted(_inputs_now, key=_input_doc_score)[:1]
                                else:
                                    _cand_list = list(reversed(_inputs_now))[:1]
                                _mf = _cand_list[0]
                                try:
                                    _mf_acc = (_mf.get_attribute("accept") or "")
                                except Exception:
                                    _mf_acc = ""
                                try:
                                    _before_m = _visible_toasts()
                                except Exception:
                                    _before_m = []
                                try:
                                    _mf.send_keys(ready_path)
                                    print(f"[{time.strftime('%H:%M:%S')}] ✅ MEDIA_UPLOAD: path sent (round {_m_round + 1}, accept='{_mf_acc}')")
                                except Exception as e:
                                    print(f"[{time.strftime('%H:%M:%S')}] ⚠️ MEDIA_UPLOAD: send_keys failed (round {_m_round + 1}): {e}")
                                    _media_trail.append(f"r{_m_round + 1}:sendkeys-fail")
                                    continue
                                time.sleep(1.0)
                                _mt0 = time.time()
                                _m_rejected = False
                                while time.time() - _mt0 < 15:
                                    if _doc_preview_now():
                                        _media_uploaded = True
                                        break
                                    try:
                                        _vids = self.driver.find_elements(By.XPATH, '//video[contains(@src,"blob:")] | //img[contains(@src,"blob:")]')
                                        if _vids and any(v.is_displayed() for v in _vids):
                                            _media_uploaded = True
                                            break
                                    except Exception:
                                        pass
                                    try:
                                        _new_mt = [t for t in _visible_toasts() if t not in _before_m]
                                    except Exception:
                                        _new_mt = []
                                    if _new_mt:
                                        _media_trail.append(f"r{_m_round + 1}:toast")
                                        _m_rejected = True
                                        break
                                    time.sleep(1.0)
                                if _media_uploaded:
                                    print(f"[{time.strftime('%H:%M:%S')}] ✅ MEDIA_UPLOAD: preview visible (round {_m_round + 1})")
                                    break
                                if not _m_rejected:
                                    _media_trail.append(f"r{_m_round + 1}:no-preview")
                            if not _media_uploaded:
                                print(f"[{time.strftime('%H:%M:%S')}] ❌ MEDIA_UPLOAD: no preview after all rounds {_media_trail}")
                                self.update_daily_stats(False, is_invalid_number=False)
                                return False, "تعذر رفع المرفق [" + "|".join(_media_trail) + "]"
                            time.sleep(2.5)
                            print(f"[{time.strftime('%H:%M:%S')}] ⏳ PDF_UPLOAD_STARTED: Waiting for preview to appear...")
                        
                        # فحص أخير محدود النطاق قبل المتابعة (المسار التجريبي أعلاه
                        # تحقق مسبقاً؛ هذا للإجهاض الصريح فقط)
                        try:
                            if _visible_toasts():
                                print(f"[{time.strftime('%H:%M:%S')}] ❌ PDF_UPLOAD_STARTED: WhatsApp shows scoped 'file not supported' error")
                                self.update_daily_stats(False, is_invalid_number=False)
                                return False, "الملف غير مدعوم من WhatsApp"
                        except Exception as e:
                            print(f"[{time.strftime('%H:%M:%S')}] ⚠️ PDF_UPLOAD_STARTED: Error checking for error message: {e}")

                        # فحص شاشة المعاينة وصندوق النص المرفق (مرئي فقط —
                        # العناصر المخفية كانت تبتلع الحقن والضغط سابقاً)
                        caption_input = None
                        for _cap_try in range(5):
                            caption_input = self._find_preview_caption()
                            if caption_input is not None:
                                print(f"[{time.strftime('%H:%M:%S')}] ✅ PDF_UPLOAD_COMPLETED: Visible caption input found")
                                break
                            time.sleep(2.0)
                        if caption_input is None:
                            print(f"[{time.strftime('%H:%M:%S')}] ⚠️ PDF_UPLOAD_COMPLETED: No visible caption input (document may have no caption box)")

                        # 💬 حقن الرسالة كتعليق (Caption) مع المرفق الأول فقط:
                        # إرسال واحد للمرفق + النص معاً — يمنع تكرار الرسالة.
                        # إن تعذر الحقن نرسل النص بعده منفصلاً.
                        if message and (not caption_injected) and caption_input is not None:
                            try:
                                if self._inject_text_to_input(caption_input, message):
                                    caption_injected = True
                                    print(f"[{time.strftime('%H:%M:%S')}] ✅ CAPTION_INJECTED: Message injected as attachment caption (single send)")
                                else:
                                    print(f"[{time.strftime('%H:%M:%S')}] ⚠️ CAPTION_INJECTED: Caption injection failed, will send text separately after")
                                time.sleep(1.0)
                            except Exception as e:
                                print(f"[{time.strftime('%H:%M:%S')}] ⚠️ CAPTION_INJECTED: Caption injection error: {e}")

                        # التحقق من ظهور معاينة المرفق قبل البحث عن زر الإرسال
                        print(f"[{time.strftime('%H:%M:%S')}] 🔍 PDF_PREVIEW_VISIBLE: Checking for attachment preview...")
                        preview_visible = False
                        max_wait = 35 if ext in ['.mp4', '.mov', '.avi', '.mkv', '.3gp', '.webm'] else 20
                        check_interval = 2.0
                        waited = 0
                        
                        while waited < max_wait and not preview_visible:
                            try:
                                previews = self.driver.find_elements(By.XPATH,
                                    '//div[contains(@data-testid, "media-preview")] | '
                                    '//div[contains(@data-testid, "media-caption-input-container")] | '
                                    '//div[contains(@data-testid, "drawer-middle")] | '
                                    '//div[@data-testid="media-container"] | '
                                    '//div[contains(@data-testid, "attachment-panel")]'
                                )
                                if previews and any(p.is_displayed() for p in previews):
                                    preview_visible = True
                                    print(f"[{time.strftime('%H:%M:%S')}] ✅ PDF_PREVIEW_VISIBLE: Attachment preview is visible after {waited}s")
                                    break
                                else:
                                    print(f"[{time.strftime('%H:%M:%S')}] ⚠️ PDF_PREVIEW_VISIBLE: Preview not visible, waiting {check_interval}s... (total waited: {waited}s)")
                                    time.sleep(check_interval)
                                    waited += check_interval
                            except Exception as e:
                                print(f"[{time.strftime('%H:%M:%S')}] ⚠️ PDF_PREVIEW_VISIBLE: Error checking preview: {e}")
                                time.sleep(check_interval)
                                waited += check_interval

                        if not preview_visible:
                            # حاول البحث عن المعاينة بطريقة مختلفة - صورة/فيديو مرفوع (blob)
                            try:
                                preview_img = self.driver.find_elements(By.XPATH, '//img[contains(@src, "blob:")] | //video[contains(@src, "blob:")]')
                                if preview_img and any(p.is_displayed() for p in preview_img):
                                    preview_visible = True
                                    print(f"[{time.strftime('%H:%M:%S')}] ✅ PDF_PREVIEW_VISIBLE: Found blob image/video preview (alternative method)")
                            except Exception:
                                pass

                        if not preview_visible:
                            print(f"[{time.strftime('%H:%M:%S')}] ❌ PDF_SEND_FAILED: Attachment preview not visible after {max_wait}s (upload/preview failed), cannot send")
                            self.update_daily_stats(False, is_invalid_number=False)
                            return False, f"تعذر إرسال المرفق ({orig_name}) — لم تظهر معاينة المرفق (فشل الرفع)"

                        # مهلة أمان إضافية بحسب حجم الملف ونوعه (فيديوهات / مستندات PDF) لضمان تسليمه لخوادم واتساب
                        try:
                            file_size_mb = os.path.getsize(ready_path) / (1024 * 1024)
                        except Exception:
                            file_size_mb = 1.0

                        if ext in ['.mp4', '.mov', '.avi', '.mkv'] or file_size_mb > 5:
                            print(f"[{time.strftime('%H:%M:%S')}] ⏳ PDF_UPLOAD_COMPLETED: Video/large file, waiting {min(10.0, 4.0 + file_size_mb * 0.5):.1f}s")
                            time.sleep(min(10.0, 4.0 + file_size_mb * 0.5))
                        elif ext in ['.pdf', '.doc', '.docx']:
                            print(f"[{time.strftime('%H:%M:%S')}] ⏳ PDF_UPLOAD_COMPLETED: Document, waiting {min(7.0, 3.0 + file_size_mb * 0.4):.1f}s")
                            time.sleep(min(7.0, 3.0 + file_size_mb * 0.4))
                        else:
                            print(f"[{time.strftime('%H:%M:%S')}] ⏳ PDF_UPLOAD_COMPLETED: Other file, waiting 3.0s")
                            time.sleep(3.0)
                        
                        # تأخير إضافي لضمان استقرار WhatsApp قبل الإرسال
                        print(f"[{time.strftime('%H:%M:%S')}] ⏳ PDF_UPLOAD_COMPLETED: Waiting for WhatsApp to stabilize before send...")
                        time.sleep(2.0)

                        # مهلة أمان إضافية بحسب حجم الملف ونوعه (فيديوهات / مستندات PDF) لضمان تسليمه لخوادم واتساب
                        try:
                            file_size_mb = os.path.getsize(ready_path) / (1024 * 1024)
                        except Exception:
                            file_size_mb = 1.0

                        if ext in ['.mp4', '.mov', '.avi', '.mkv'] or file_size_mb > 5:
                            print(f"[{time.strftime('%H:%M:%S')}] ⏳ PDF_UPLOAD_COMPLETED: Video/large file, waiting {min(10.0, 4.0 + file_size_mb * 0.5):.1f}s")
                            time.sleep(min(10.0, 4.0 + file_size_mb * 0.5))
                        elif ext in ['.pdf', '.doc', '.docx']:
                            print(f"[{time.strftime('%H:%M:%S')}] ⏳ PDF_UPLOAD_COMPLETED: Document, waiting {min(7.0, 3.0 + file_size_mb * 0.4):.1f}s")
                            time.sleep(min(7.0, 3.0 + file_size_mb * 0.4))
                        else:
                            print(f"[{time.strftime('%H:%M:%S')}] ⏳ PDF_UPLOAD_COMPLETED: Other file, waiting 3.0s")
                            time.sleep(3.0)
                        
                        # تأخير إضافي لضمان استقرار WhatsApp قبل الإرسال
                        print(f"[{time.strftime('%H:%M:%S')}] ⏳ PDF_UPLOAD_COMPLETED: Waiting for WhatsApp to stabilize before send...")
                        time.sleep(2.0)

                        # النقر على زر إرسال المرفق — عدة موجات باستراتيجيات متنوعة،
                        # والنجاح = إغلاق المعاينة فعلياً. ملاحظة: لا نضغط ESCAPE أثناء
                        # بقاء المعاينة مفتوحة بين الموجات (قد يُلغي المرفق دون إرساله).
                        sent_att_ok = False
                        _wave_note = ""
                        for _wave in range(3):
                            if not self._preview_still_open():
                                sent_att_ok = True
                                print(f"[{time.strftime('%H:%M:%S')}] ✅ ATTACHMENT_SEND: preview already closed (wave {_wave + 1})")
                                break
                            try:
                                _w_before = _visible_toasts()
                            except Exception:
                                _w_before = []
                            # A. ENTER (أو Ctrl+ENTER في الموجات اللاحقة) على صندوق تعليق طازج
                            try:
                                _fresh_cap = self._find_preview_caption()
                                if _fresh_cap is not None:
                                    try:
                                        self.driver.execute_script("arguments[0].focus(); arguments[0].click();", _fresh_cap)
                                    except Exception:
                                        pass
                                    time.sleep(0.5)
                                    if _wave == 0:
                                        _fresh_cap.send_keys(Keys.ENTER)
                                        print(f"[{time.strftime('%H:%M:%S')}] ✅ ATTACHMENT_SEND: ENTER pressed on fresh caption (wave {_wave + 1})")
                                    else:
                                        try:
                                            ActionChains(self.driver).key_down(Keys.CONTROL).send_keys(Keys.ENTER).key_up(Keys.CONTROL).perform()
                                        except Exception:
                                            _fresh_cap.send_keys(Keys.ENTER)
                                        print(f"[{time.strftime('%H:%M:%S')}] ✅ ATTACHMENT_SEND: Ctrl+ENTER pressed on fresh caption (wave {_wave + 1})")
                            except Exception as e:
                                print(f"[{time.strftime('%H:%M:%S')}] ⚠️ ATTACHMENT_SEND: ENTER on caption note: {e}")
                            _wr = self._wait_preview_gone(_w_before, timeout=12.0)
                            if _wr == "closed":
                                sent_att_ok = True
                                print(f"[{time.strftime('%H:%M:%S')}] ✅ ATTACHMENT_SEND: preview closed after ENTER (wave {_wave + 1})")
                                break
                            if _wr == "toast":
                                _wave_note = "toast"
                                print(f"[{time.strftime('%H:%M:%S')}] ❌ ATTACHMENT_SEND: rejected toast, retrying (wave {_wave + 1})")
                                _dismiss_layer()
                                continue
                            # B. زر إرسال المعاينة (XPath/JS finder)
                            media_send_btn = self._find_attachment_send_button()
                            print(f"[{time.strftime('%H:%M:%S')}] 🔘 ATTACHMENT_SEND: button found: {media_send_btn is not None} (wave {_wave + 1})")
                            if media_send_btn == "JS_CLICKED":
                                print(f"[{time.strftime('%H:%M:%S')}] ✅ ATTACHMENT_SEND: JS fallback click was dispatched inside finder")
                            elif media_send_btn is not None:
                                if self._js_click(media_send_btn):
                                    print(f"[{time.strftime('%H:%M:%S')}] ✅ ATTACHMENT_SEND: JS click dispatched")
                                try:
                                    ActionChains(self.driver).move_to_element(media_send_btn).pause(0.3).click().perform()
                                except Exception as e:
                                    print(f"[{time.strftime('%H:%M:%S')}] ⚠️ ATTACHMENT_SEND: ActionChains click note: {e}")
                            _wr2 = self._wait_preview_gone(_w_before, timeout=12.0)
                            if _wr2 == "closed":
                                sent_att_ok = True
                                print(f"[{time.strftime('%H:%M:%S')}] ✅ ATTACHMENT_SEND: preview closed after button (wave {_wave + 1})")
                                break
                            if _wr2 == "toast":
                                _wave_note = "toast"
                                print(f"[{time.strftime('%H:%M:%S')}] ❌ ATTACHMENT_SEND: rejected toast after button, retrying (wave {_wave + 1})")
                                _dismiss_layer()
                                continue
                            # C. النقر على كل مرشحي زر الإرسال داخل المعاينة (الأقوى للفيديو)
                            try:
                                _ncand = self._click_all_preview_send_candidates()
                                print(f"[{time.strftime('%H:%M:%S')}] 🔘 ATTACHMENT_SEND: JS candidates clicked={_ncand} (wave {_wave + 1})")
                            except Exception as e:
                                print(f"[{time.strftime('%H:%M:%S')}] ⚠️ ATTACHMENT_SEND: JS candidates note: {e}")
                            _wr3 = self._wait_preview_gone(_w_before, timeout=12.0)
                            if _wr3 == "closed":
                                sent_att_ok = True
                                print(f"[{time.strftime('%H:%M:%S')}] ✅ ATTACHMENT_SEND: preview closed after JS candidates (wave {_wave + 1})")
                                break
                            if _wr3 == "toast":
                                _wave_note = "toast"
                                print(f"[{time.strftime('%H:%M:%S')}] ❌ ATTACHMENT_SEND: rejected toast after JS candidates, retrying (wave {_wave + 1})")
                                _dismiss_layer()
                                continue
                            _wave_note = "stuck"
                            time.sleep(2.0)

                        if not sent_att_ok:
                            self.update_daily_stats(False, is_invalid_number=False)
                            print(f"[{time.strftime('%H:%M:%S')}] ❌ PDF_SEND_FAILED: فشل في الضغط على زر إرسال المرفق ({orig_name})")
                            # تنظيف المعاينة العالقة حتى لا تُفسد المحاولة التالية
                            try:
                                _dismiss_layer()
                            except Exception:
                                pass
                            if _wave_note == "stuck":
                                return False, f"تعذر إرسال المرفق ({orig_name}) — المعاينة بقيت مفتوحة دون خطأ"
                            return False, f"فشل في الضغط على زر إرسال المرفق ({orig_name})"

                        # ⏳ الانتظار حتى اكتمال رفع الوسائط وإغلاق شاشة المعاينة بعد الإرسال
                        up_start = time.time()
                        print(f"[{time.strftime('%H:%M:%S')}] ⏳ PDF_SEND_CONFIRMED: Waiting for attachment preview to close (message sent)...")
                        preview_closed = False
                        while time.time() - up_start < 45:  # زيادة من 30 إلى 45 ثانية
                            previews = self.driver.find_elements(By.XPATH,
                                '//div[contains(@data-testid, "media-preview")] | '
                                '//div[contains(@data-testid, "media-caption-input-container")] | '
                                '//div[contains(@data-testid, "drawer-middle")]'
                            )
                            if not previews or not any(p.is_displayed() for p in previews):
                                print(f"[{time.strftime('%H:%M:%S')}] ✅ PDF_SEND_CONFIRMED: Attachment preview closed, PDF sent successfully")
                                preview_closed = True
                                break
                            time.sleep(1.0)  # زيادة من 0.5 إلى 1.0 ثانية
                        else:
                            print(f"[{time.strftime('%H:%M:%S')}] ⚠️ PDF_SEND_CONFIRMED: Preview still visible after timeout, but assuming sent")
                            # Consider it sent anyway to avoid blocking
                        
                        # فحص إلزامي مركب: زيادة عدد الوسائط أو ظهور اسم الملف
                        # في رسالة صادرة — أيهما يثبت وصول المستند فعلاً
                        media_ok = False
                        _proof = ""
                        if preview_closed:
                            _media_deadline = time.time() + 25
                            while time.time() < _media_deadline:
                                try:
                                    # البحث عن رسالة المرفق في المحادثة
                                    _now_media = self.driver.find_elements(By.XPATH, _media_xpath)
                                    _mb = _att_media_baseline if '_att_media_baseline' in locals() else _media_baseline
                                    if _mb >= 0:
                                        if len(_now_media) > _mb:
                                            media_ok = True
                                            _proof = f"media {_mb}->{len(_now_media)}"
                                            print(f"[{time.strftime('%H:%M:%S')}] ✅ PDF_SEND_CONFIRMED: {_proof} (new attachment in chat)")
                                            break
                                    elif _now_media:
                                        media_ok = True
                                        _proof = f"media={len(_now_media)}"
                                        print(f"[{time.strftime('%H:%M:%S')}] ✅ PDF_SEND_CONFIRMED: Found {len(_now_media)} attachment messages in chat")
                                        break
                                    # الدليل الأقوى: اسم الملف ظاهر في رسالة صادرة
                                    # (يعمل مهما تغيرت أصناف واتساب)
                                    try:
                                        for _m in self.driver.find_elements(By.XPATH, '//div[contains(@data-testid, "msg-out")]'):
                                            try:
                                                _t = _m.text or ""
                                            except Exception:
                                                continue
                                            if orig_name and orig_name in _t:
                                                media_ok = True
                                                _proof = f"filename:{orig_name[:30]}"
                                                print(f"[{time.strftime('%H:%M:%S')}] ✅ PDF_SEND_CONFIRMED: filename found in sent message")
                                                break
                                        if media_ok:
                                            break
                                    except Exception:
                                        pass
                                except Exception as e:
                                    print(f"[{time.strftime('%H:%M:%S')}] ⚠️ PDF_SEND_CONFIRMED: Error checking attachment messages: {e}")
                                time.sleep(2.0)
                        if raw_attachments and not media_ok:
                            self.update_daily_stats(False, is_invalid_number=False)
                            try:
                                _now_m = len(self.driver.find_elements(By.XPATH, _media_xpath))
                            except Exception:
                                _now_m = -1
                            print(f"[{time.strftime('%H:%M:%S')}] ❌ PDF_SEND_FAILED: No attachment message found in chat — send did not complete")
                            return False, f"لم يصل المستند إلى المحادثة (وسائط {_media_baseline}>{_now_m}) — أعد المحاولة"

                    # لا نرسل الرسالة مرة أخرى في صندوق المحادثة إذا تم إرسالها كـ Caption مع المرفق
                    # لأن الضغط على زر الإرسال في شاشة المعاينة يرسل الرسالة + المرفق معاً
                    if message and not caption_injected:
                        print(f"[{time.strftime('%H:%M:%S')}] 📝 MESSAGE_TYPED: Message not injected as caption, sending in chat box...")
                        time.sleep(3.0)  # Wait for preview to close fully - زيادة من 2.0 إلى 3.0
                        chat_box = self._find_input_box()
                        if chat_box:
                            print(f"[{time.strftime('%H:%M:%S')}] ✅ MESSAGE_TYPED: Chat box found after preview closed")
                            if self._inject_text_to_input(chat_box, message):
                                print(f"[{time.strftime('%H:%M:%S')}] ✅ MESSAGE_TYPED: Message injected into chat box")
                                time.sleep(1.5)  # زيادة من 0.8 إلى 1.5
                                snd = self._find_send_button()
                                if snd:
                                    print(f"[{time.strftime('%H:%M:%S')}] 🔘 SEND_CLICKED: Clicking send button in chat box...")
                                    try: 
                                        snd.click()
                                        print(f"[{time.strftime('%H:%M:%S')}] ✅ SEND_CLICKED: Send button clicked")
                                        # Wait for send to complete
                                        time.sleep(3.0)  # زيادة من 2.0 إلى 3.0
                                    except Exception as e:
                                        print(f"[{time.strftime('%H:%M:%S')}] ⚠️ SEND_CLICKED: Click failed: {e}, trying ENTER...")
                                        chat_box.send_keys(Keys.ENTER)
                                        print(f"[{time.strftime('%H:%M:%S')}] ✅ SEND_CLICKED: ENTER pressed")
                                        time.sleep(3.0)  # زيادة من 2.0 إلى 3.0
                                else:
                                    print(f"[{time.strftime('%H:%M:%S')}] ⚠️ SEND_CLICKED: Send button not found, trying ENTER...")
                                    chat_box.send_keys(Keys.ENTER)
                                    print(f"[{time.strftime('%H:%M:%S')}] ✅ SEND_CLICKED: ENTER pressed")
                                    time.sleep(3.0)  # زيادة من 2.0 إلى 3.0
                            else:
                                print(f"[{time.strftime('%H:%M:%S')}] ❌ MESSAGE_TYPED: Failed to inject message into chat box")
                        else:
                            print(f"[{time.strftime('%H:%M:%S')}] ❌ MESSAGE_TYPED: Chat box not found after preview closed")
                    else:
                        print(f"[{time.strftime('%H:%M:%S')}] ℹ️ MESSAGE_TYPED: No message to send or already sent separately")
                        # Wait a bit to ensure attachment processing is complete
                        time.sleep(2.0)
                    
                    print(f"[{time.strftime('%H:%M:%S')}] ✅ ATTACHMENT_SEND_COMPLETED: All attachments processed successfully")
                    
                    # 🔍 التحقق من الإرسال بعد معالجة المرفقات
                    print(f"[{time.strftime('%H:%M:%S')}] 🔍 SEND_CONFIRMED: Verifying message send after attachments...")
                    verify_start = time.time()
                    VERIFY_TIMEOUT = 30
                    sent_verified = False
                    
                    # Wait a bit first for the message to appear
                    time.sleep(2.0)
                    
                    while time.time() - verify_start < VERIFY_TIMEOUT:
                        _count_increased = False
                        try:
                            _now_msgs = self.driver.find_elements(By.XPATH, _baseline_xpath)
                            if _baseline_count >= 0 and len(_now_msgs) > _baseline_count:
                                _count_increased = True
                                print(f"[{time.strftime('%H:%M:%S')}] ✅ SEND_CONFIRMED: Message count increased from {_baseline_count} to {len(_now_msgs)}")
                            else:
                                print(f"[{time.strftime('%H:%M:%S')}] ⏳ SEND_CONFIRMED: Current count: {len(_now_msgs)}, Baseline: {_baseline_count}")
                        except Exception as e:
                            print(f"[{time.strftime('%H:%M:%S')}] ⚠️ SEND_CONFIRMED: Error checking message count: {e}")
                            _count_increased = False
                        
                        if _count_increased:
                            sent_verified = True
                            print(f"[{time.strftime('%H:%M:%S')}] ✅ SEND_CONFIRMED: Message count increased, send verified")
                            break
                        
                        time.sleep(1.0)
                    
                    if not sent_verified:
                        print(f"[{time.strftime('%H:%M:%S')}] ❌ SEND_CONFIRMED: Could not verify send after {VERIFY_TIMEOUT}s, message not confirmed sent")
                        self.update_daily_stats(False, is_invalid_number=False)
                        return False, "فشل التحقق من الإرسال، الرسالة لم تُرسل"
                    
                    # Return success after attachments
                    self.update_daily_stats(True, is_invalid_number=False)
                    print(f"[{time.strftime('%H:%M:%S')}] ✅ SEND_CONFIRMED: تم الإرسال بنجاح إلى: {clean_phone}")
                    return True, "تم الإرسال بنجاح"
                finally:
                    # تنظيف المجلدات المؤقتة المنشأة لهذا الإرسال
                    for sub in created_temp_subfolders:
                        try: shutil.rmtree(sub, ignore_errors=True)
                        except Exception: pass

            else:
                # 💬 5. إرسال الرسالة النصية
                if not message:
                    return False, "الرسالة فارغة"

                print(f"[{time.strftime('%H:%M:%S')}] 📝 Typing message via keyboard (length: {len(message)} chars)...")

                # كتابة بشرية دائماً من الصفر — لا نعتمد على أي نص مسبق (Prefill)
                # لأن النص المسبق يظهر كلصق فوري ولا يُظهر 'يكتب...' للطرف الآخر
                injected = self._inject_text_to_input(msg_input, message)
                if not injected:
                    print(f"[{time.strftime('%H:%M:%S')}] ⚠️ First typing failed, retrying...")
                    time.sleep(0.5)
                    injected = self._inject_text_to_input(msg_input, message)

                if not injected:
                    print(f"[{time.strftime('%H:%M:%S')}] ❌ FAILED: All injection methods failed")
                    return False, "فشل في إدخال الرسالة في صندوق الكتابة"

                print(f"[{time.strftime('%H:%M:%S')}] ✅ MESSAGE_TYPED: Message ready in input box")
                time.sleep(random.uniform(0.6, 1.2))

                # إرسال الرسالة: يعمل في الخلفية — JS أولاً (لا يحتاج واجهة أمامية)
                sent_ok = False
                send_btn = self._find_send_button()
                print(f"[{time.strftime('%H:%M:%S')}] 🔘 SEND_CLICKED: Send button found: {send_btn is not None}")

                if send_btn and send_btn.is_displayed():
                    # 1) نقرة JS كاملة (background-safe — تعمل والمتصفح مصغّر/مغطّى)
                    if self._js_click(send_btn):
                        sent_ok = True
                        print(f"[{time.strftime('%H:%M:%S')}] ✅ SEND_CLICKED: Clicked send button via JS")
                    # 2) نقرة مباشرة
                    if not sent_ok:
                        try:
                            send_btn.click()
                            sent_ok = True
                            print(f"[{time.strftime('%H:%M:%S')}] ✅ SEND_CLICKED: Clicked send button directly")
                        except Exception as e2:
                            print(f"[{time.strftime('%H:%M:%S')}] ⚠️ SEND_CLICKED: Direct click failed: {e2}")
                    # 3) ActionChains (يتطلب واجهة — احتياط أخير فقط)
                    if not sent_ok:
                        try:
                            ActionChains(self.driver).move_to_element(send_btn).pause(0.2).click().perform()
                            sent_ok = True
                            print(f"[{time.strftime('%H:%M:%S')}] ✅ SEND_CLICKED: Clicked send button via ActionChains")
                        except Exception as e:
                            print(f"[{time.strftime('%H:%M:%S')}] ⚠️ SEND_CLICKED: ActionChains click failed: {e}")
                else:
                    print(f"[{time.strftime('%H:%M:%S')}] ⚠️ SEND_CLICKED: Send button not found or not visible")

                # إذا لم يكن زر الإرسال متاحاً أو فشل النقر عليه، نستخدم ENTER (يعمل في الخلفية عبر CDP)
                if not sent_ok:
                    print(f"[{time.strftime('%H:%M:%S')}] 🔑 SEND_CLICKED: Trying ENTER key as fallback...")
                    try:
                        self.driver.execute_script("arguments[0].focus();", msg_input)
                        time.sleep(0.2)
                        # ENTER عبر JS أولاً (background-safe)، ثم send_keys
                        try:
                            self.driver.execute_script("""
                                var el = arguments[0];
                                el.dispatchEvent(new KeyboardEvent('keydown', {bubbles: true, cancelable: true, key: 'Enter', code: 'Enter', keyCode: 13}));
                                el.dispatchEvent(new KeyboardEvent('keypress', {bubbles: true, cancelable: true, key: 'Enter', code: 'Enter', keyCode: 13}));
                                el.dispatchEvent(new KeyboardEvent('keyup', {bubbles: true, cancelable: true, key: 'Enter', code: 'Enter', keyCode: 13}));
                            """, msg_input)
                        except Exception:
                            pass
                        msg_input.send_keys(Keys.ENTER)
                        sent_ok = True
                        print(f"[{time.strftime('%H:%M:%S')}] ✅ SEND_CLICKED: Pressed ENTER key on input box")
                    except Exception as e:
                        print(f"[{time.strftime('%H:%M:%S')}] ⚠️ SEND_CLICKED: ENTER key failed: {e}")
                        try:
                            ActionChains(self.driver).move_to_element(msg_input).click().send_keys(Keys.ENTER).perform()
                            sent_ok = True
                            print(f"[{time.strftime('%H:%M:%S')}] ✅ SEND_CLICKED: Pressed ENTER via ActionChains")
                        except Exception as e2:
                            print(f"[{time.strftime('%H:%M:%S')}] ❌ SEND_CLICKED: ENTER via ActionChains failed: {e2}")

                print(f"[{time.strftime('%H:%M:%S')}] 📊 SEND_CLICKED: Send operation completed: {sent_ok}")

            # 🔍 6. حلقة التحقق المحسّن من الإرسال الفعلي (أكثر تساهلاً ودقة)
            sent_verified = False
            verify_start = time.time()
            VERIFY_TIMEOUT = 30  # زيادة وقت التحقق إلى 30 ثانية
            
            print(f"[{time.strftime('%H:%M:%S')}] 🔍 SEND_CONFIRMED: Starting verification loop (text message path)...")

            while time.time() - verify_start < VERIFY_TIMEOUT:
                # أ. فحص تفريغ صندوق الكتابة
                _input_empty = True
                _current_input_text = ""
                try:
                    if msg_input:
                        _current_input_text = self.driver.execute_script("return (arguments[0].innerText || arguments[0].textContent || '').trim();", msg_input)
                        _input_empty = (len(_current_input_text or "") == 0)
                except Exception:
                    _input_empty = False

                # ب. فحص زيادة عدد الرسائل الصادرة
                _count_increased = False
                try:
                    _now_msgs = self.driver.find_elements(By.XPATH, _baseline_xpath)
                    if _baseline_count >= 0 and len(_now_msgs) > _baseline_count:
                        _count_increased = True
                        print(f"[{time.strftime('%H:%M:%S')}] ✅ SEND_CONFIRMED: Message count increased from {_baseline_count} to {len(_now_msgs)}")
                except Exception:
                    _count_increased = False

                # ج. فحص وجود أيقونة الإرسال (الساعة أو الصح) في آخر رسالة
                _has_send_icon = False
                try:
                    _now_msgs = self.driver.find_elements(By.XPATH, _baseline_xpath)
                    if _now_msgs:
                        _last_m = _now_msgs[-1]
                        _icons = _last_m.find_elements(By.XPATH, './/*[contains(@data-icon, "msg-time") or contains(@data-icon, "msg-check") or contains(@data-icon, "msg-dblcheck")]')
                        if _icons:
                            _has_send_icon = True
                except Exception:
                    _has_send_icon = False

                # د. فحص اختفاء زر الإرسال (رجوعه لزر الميكروفون)
                _send_btn_gone = False
                try:
                    _sb = self._find_send_button()
                    _send_btn_gone = (_sb is None or not _sb.is_displayed())
                except Exception:
                    _send_btn_gone = True

                # هـ. فحص وجود رسالة صادرة جديدة في الـ DOM
                _has_new_msgout = False
                try:
                    _now_msgs = self.driver.find_elements(By.XPATH, _baseline_xpath)
                    if _now_msgs and _baseline_count >= 0:
                        if len(_now_msgs) > _baseline_count:
                            _has_new_msgout = True
                        elif len(_now_msgs) > 0:
                            _has_new_msgout = True
                except Exception:
                    _has_new_msgout = False

                # المعايير الحاسمة للتحقق (أكثر تساهلاً ودقة):
                # 1. زيادة عدد الرسائل الصادرة (أقوى دليل)
                if _count_increased:
                    sent_verified = True
                    break

                # 2. اختفاء زر الإرسال (تحول إلى ميكروفون) بعد إرسال الرسالة
                if _send_btn_gone and (_input_empty or (time.time() - verify_start > 2)):
                    sent_verified = True
                    break

                # 3. تفريغ الصندوق مع وجود رسالة صادرة أو أيقونة إرسال
                if _input_empty and (_has_new_msgout or _has_send_icon):
                    sent_verified = True
                    break

                # 4. تفريغ الصندوق فقط بعد ثانيتين
                if _input_empty and (time.time() - verify_start > 2):
                    sent_verified = True
                    break

                # 5. وجود أيقونة الإرسال في آخر رسالة
                if _has_send_icon and (time.time() - verify_start > 2):
                    sent_verified = True
                    break

                # 6. إذا فرغ معظم الصندوق (أقل من 5 أحرف)
                if len(_current_input_text or "") < 5 and (time.time() - verify_start > 5):
                    sent_verified = True
                    break

                time.sleep(0.8)

            if sent_verified:
                self.update_daily_stats(True, is_invalid_number=False)
                print(f"[{time.strftime('%H:%M:%S')}] ✅ SEND_CONFIRMED: تم الإرسال بنجاح إلى: {clean_phone}")
                return True, "تم الإرسال بنجاح"
            else:
                self.update_daily_stats(False, is_invalid_number=False)
                print(f"[{time.strftime('%H:%M:%S')}] ❌ FAILED: فشل التحقق من الإرسال إلى: {clean_phone}")
                print(f"[{time.strftime('%H:%M:%S')}] 🔍 Debug: sent_ok={sent_ok}, _count_increased={_count_increased}, _send_btn_gone={_send_btn_gone}, _has_new_msgout={_has_new_msgout}, _has_send_icon={_has_send_icon}")
                return False, "فشل الإرسال (لم يتم إرسال الرسالة من المتصفح)"

        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            print(f"[{time.strftime('%H:%M:%S')}] ❌ EXCEPTION in send_message: {e}")
            print(f"[{time.strftime('%H:%M:%S')}] Traceback: {tb}")
            short_err = str(e)[:120]
            self.last_error = f"send_message: {short_err}"
            self.update_daily_stats(False, is_invalid_number=False)
            return False, f"خطأ: {short_err}"

    def close(self):
        if self.driver:
            try: self.driver.quit()
            except: pass
            self.driver = None
        try:
            _lp = os.path.join(self.session_path, "wa_start.lock")
            if os.path.exists(_lp):
                os.remove(_lp)
        except Exception:
            pass
