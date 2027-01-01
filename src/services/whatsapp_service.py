import os
import time
import shutil
import base64
import io
import random
import subprocess
import re
import json
import hashlib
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

from src.services.message_variation import EMP_SIG_CLOSINGS as _MV_EMP_CLOSINGS, EMP_SIG_RE as _MV_EMP_SIG_RE

# --- توقيع العملاء العربي: نص ثابت حرفياً + محاذاة لليسار في آخر الرسالة ---
EMP_SIG_CORE = "وتفضلوا بقبول خالص التحية والتقدير،\n\n*أبو فهد*\nHR | الموارد البشرية"
# LRI (U+2066) ... PDI (U+2069): عزل باتجاه LTR ثابت — يجعل واتساب يعرض
# الكتلة يساراً. (كانت LRE/PDF لكن بعض العملاء يتجاهلها؛ العوازل أحدث وأثبت)
EMP_SIG_LEFT = "\n\nوتفضلوا بقبول خالص التحية والتقدير،\n\n\u2066*أبو فهد*\nHR | الموارد البشرية\u2069"

# عائلة صيغ الخاتمة المعتمدة (أي واحدة + أبو فهد + HR تُحفظ حرفياً ولا تُنوَّع)
_EMP_CLOSINGS = _MV_EMP_CLOSINGS
_EMP_SIG_RE = _MV_EMP_SIG_RE

def split_emp_signature(message: str):
    """يفصل التوقيع العربي من نهاية الرسالة (أي صيغة معتمدة) ليعاد إرفاقه
    حرفياً بمحاذاة يسارية بعد التنويع والتنظيف (اللذين يعيدان صياغته أو يجردانه).
    يُرجع (النص_بدون_التوقيع, كتلة_التوقيع_المعزولة أو "")."""
    if not message:
        return message, ""
    body = message
    for _mk in ("\u202A", "\u202C", "\u2066", "\u2069"):
        body = body.replace(_mk, "")
    m = _EMP_SIG_RE.search(body)
    if not m:
        return message, ""
    core = m.group(1)
    # إذا فصل سطر فارغ بين الخاتمة وكتلة التوقيع (*أبو فهد*\nHR...) نعزل كتلة التوقيع فقط
    parts = re.split(r'\n\s*\n', core, maxsplit=1)
    if len(parts) == 2:
        closing_part, author_part = parts
        sig_block = f"\n\n{closing_part.strip()}\n\n\u2066{author_part.strip()}\u2069"
    else:
        sig_block = "\n\n\u2066" + core + "\u2069"
    return body[:m.start()].rstrip(), sig_block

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
    _wa_engine_ver = 202608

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

    def _enhance_qr_data_url(self, data_url: str):
        """Convert a raw canvas dataURL into an autocontrasted crisp QR PNG (base64)."""
        if not data_url or "," not in data_url or len(data_url) <= 100:
            return None
        try:
            from PIL import Image, ImageOps
            _header, b64data = data_url.split(",", 1)
            raw_bytes = base64.b64decode(b64data)
            img = Image.open(io.BytesIO(raw_bytes))
            img = img.convert("L")  # Greyscale
            lo, hi = img.getextrema()
            if lo == hi:
                # Blank / unpainted canvas
                return None
            img = ImageOps.autocontrast(img, cutoff=2)
            new_size = (img.width * 4, img.height * 4)
            img_big = img.resize(new_size, Image.NEAREST)
            border = 30
            final = Image.new("RGB", (img_big.width + border * 2, img_big.height + border * 2), "white")
            final.paste(img_big, (border, border))
            buf = io.BytesIO()
            final.save(buf, format="PNG", optimize=True)
            buf.seek(0)
            return base64.b64encode(buf.read()).decode()
        except Exception:
            return None

    def get_qr_poll_state(self, cached_ref: str = "", cached_raw_hash: str = "") -> dict:
        """Fast single-round-trip poll for QR display and automatic post-scan login detection.

        Returns a dict with ``qr_state`` in:
        - 'connected': WhatsApp Web main workspace is ready
        - 'qr': QR canvas is visible (includes 'ref', 'raw_hash', 'b64', 'unchanged')
        - 'qr_fallback': QR canvas exists but needs element screenshot fallback
        - 'reloading': Expired QR reload button was auto-clicked
        - 'linking': Post-scan sync/progress screen is active
        - 'preparing': QR container exists but canvas not painted yet
        - 'loading': Initial WhatsApp Web boot before QR or chats appear
        - 'disconnected': Driver closed or crashed
        """
        if not self.driver:
            return {"qr_state": "disconnected"}
        try:
            _ = self.driver.window_handles
        except Exception:
            self.driver = None
            return {"qr_state": "disconnected"}

        try:
            res = self.driver.execute_script(
                """
                const cachedRef = arguments[0] || '';
                const connected = Boolean(
                    document.querySelector('#side') ||
                    document.querySelector('div#main') ||
                    document.querySelector('div[contenteditable="true"]') ||
                    document.querySelector('div[data-tab="3"]')
                );
                if (connected) {
                    return { qr_state: 'connected' };
                }

                // Auto-click expired QR reload button if visible
                const isVis = (el) => {
                    if (!el) return false;
                    const r = el.getBoundingClientRect();
                    return r && r.width > 0 && r.height > 0;
                };
                let reloadBtn = null;
                const directReload = document.querySelectorAll('div[data-ref] button, span[data-icon="refresh"]');
                for (const el of directReload) {
                    if (isVis(el)) {
                        reloadBtn = (el.tagName === 'SPAN' && el.closest('button')) ? el.closest('button') : el;
                        break;
                    }
                }
                if (!reloadBtn) {
                    const buttons = document.querySelectorAll('button');
                    for (const btn of buttons) {
                        if (!isVis(btn)) continue;
                        const txt = (btn.innerText || btn.textContent || btn.getAttribute('aria-label') || '').toLowerCase();
                        if (txt.includes('reload') || txt.includes('إعادة') || txt.includes('انقر لإعادة')) {
                            reloadBtn = btn;
                            break;
                        }
                    }
                }
                if (reloadBtn) {
                    try { reloadBtn.click(); } catch (e) {}
                    return { qr_state: 'reloading' };
                }

                const refEl = document.querySelector('div[data-ref]');
                const refVal = refEl ? (refEl.getAttribute('data-ref') || '') : '';
                const qrContainer = refEl || document.querySelector('div[data-testid="qrcode"], [aria-label*="QR"], [aria-label*="Scan"]');
                const canvas = (qrContainer && qrContainer.querySelector('canvas')) || document.querySelector('canvas');
                if (canvas && canvas.width > 40 && canvas.height > 40) {
                    if (refVal && cachedRef && refVal === cachedRef) {
                        return { qr_state: 'qr', ref: refVal, unchanged: true };
                    }
                    try {
                        const dataUrl = canvas.toDataURL('image/png');
                        if (dataUrl && dataUrl.length > 100) {
                            return { qr_state: 'qr', ref: refVal, data_url: dataUrl, unchanged: false };
                        }
                    } catch (e) {}
                    return { qr_state: 'qr_fallback', ref: refVal };
                }

                const hasProgress = Boolean(document.querySelector('progress, [role="progressbar"]'));
                const bodyTxt = ((document.body && (document.body.innerText || '')) || '').toLowerCase();
                const linkingKeywords = [
                    'loading your chats', 'logging in', 'organizing', 'syncing',
                    'جاري تحميل', 'تسجيل الدخول', 'مزامنة', 'جاري الربط'
                ];
                if (hasProgress || linkingKeywords.some((k) => bodyTxt.includes(k))) {
                    return { qr_state: 'linking' };
                }

                if (qrContainer) {
                    return { qr_state: 'preparing' };
                }
                return { qr_state: 'loading' };
                """,
                cached_ref or "",
            )
        except Exception as exc:
            msg = str(exc).lower()
            if any(k in msg for k in self._DEAD_SESSION_MARKERS):
                self.driver = None
                return {"qr_state": "disconnected"}
            return {"qr_state": "loading"}

        if not isinstance(res, dict):
            return {"qr_state": "loading"}

        state = res.get("qr_state", "loading")
        if state == "qr":
            ref_val = res.get("ref", "") or ""
            if res.get("unchanged"):
                return {"qr_state": "qr", "ref": ref_val, "raw_hash": cached_raw_hash, "unchanged": True}
            data_url = res.get("data_url", "") or ""
            raw_hash = hashlib.sha1(data_url.encode("utf-8", "ignore")).hexdigest()
            if cached_raw_hash and raw_hash == cached_raw_hash:
                return {"qr_state": "qr", "ref": ref_val, "raw_hash": raw_hash, "unchanged": True}
            b64 = self._enhance_qr_data_url(data_url)
            if not b64:
                return {"qr_state": "preparing"}
            return {"qr_state": "qr", "ref": ref_val, "raw_hash": raw_hash, "b64": b64, "unchanged": False}

        return {"qr_state": state, "ref": res.get("ref", "") or ""}

    def get_qr_hd(self):
        if not self.driver: return None
        from selenium.webdriver.common.by import By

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
                enhanced = self._enhance_qr_data_url(data_url)
                if enhanced:
                    return enhanced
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

    def _install_file_input_hook(self):
        """تثبيت خطاف خفيف لالتقاط عنصر <input type='file'> الحقيقي الذي ينشئه React
        عند النقر على خيارات قائمة الإرفاق (مستند / صور وفيديو / صوت) بدون فتح نافذة
        ملفات النظام أبداً (يعمل في الخلفية و headless و headed على حد سواء)."""
        if not self.driver:
            return
        try:
            self.driver.execute_script("""
                if (!window.__waOrigInputClick) {
                    window.__waOrigInputClick = HTMLInputElement.prototype.click;
                    HTMLInputElement.prototype.click = function() {
                        if (this && this.type === 'file' && window.__waInterceptFileClick) {
                            window.__waCapturedInput = this;
                            if (!this.isConnected) {
                                this.style.display = 'none';
                                this.setAttribute('data-wa-captured', '1');
                                document.body.appendChild(this);
                            }
                            return;
                        }
                        return window.__waOrigInputClick.apply(this, arguments);
                    };
                }
            """)
        except Exception as e:
            print(f"[{time.strftime('%H:%M:%S')}] ⚠️ _install_file_input_hook note: {e}")

    def _snapshot_chat_messages(self):
        """التقاط بصمة رسائل المحادثة الحالية (#main) — متوافق مع واتساب ويب 2026
        بما في ذلك تجميع الألبومات (Album) عند إرسال 4 صور/فيديوهات متتالية أو أكثر."""
        if not self.driver:
            return {
                "ids": set(), "data_ids": set(), "out_count": 0, "total_count": 0,
                "media_count": 0, "album_count": 0, "last_sig": "", "last_ids": []
            }
        try:
            data = self.driver.execute_script("""
                const main = document.querySelector('#main');
                if (!main) return {
                    ids: [], dataIds: [], outCount: 0, totalCount: 0,
                    mediaCount: 0, albumCount: 0, lastSig: '', lastIds: []
                };
                const convEls = Array.from(main.querySelectorAll('[data-testid^="conv-msg-"]'));
                const ids = [];
                const idSet = new Set();
                for (const el of convEls) {
                    const tid = el.getAttribute('data-testid');
                    if (tid && !idSet.has(tid)) { idSet.add(tid); ids.push(tid); }
                }
                const dataIds = [];
                const didSet = new Set();
                for (const el of main.querySelectorAll('[data-id]')) {
                    const did = el.getAttribute('data-id');
                    if (did && !didSet.has(did)) { didSet.add(did); dataIds.push(did); }
                }
                const legacyOuts = main.querySelectorAll(
                    '[data-testid*="msg-out"], [class*="message-out"], [data-testid*="message-out"]'
                ).length;
                const tailOuts = main.querySelectorAll('[data-testid="tail-out"]').length;
                const msgContainers = main.querySelectorAll('[data-testid="msg-container"]').length;

                // Media & Album metrics (handles WhatsApp grouping 4+ consecutive images/videos into one 2x2 Album!)
                const rows = Array.from(main.querySelectorAll('[role="row"]'));
                let mediaCount = 0;
                let albumCount = 0;
                for (const row of rows) {
                    const medias = Array.from(row.querySelectorAll('img[src^="blob:"], img[src^="data:image"], video, audio')).filter(m => {
                        const r = m.getBoundingClientRect();
                        return r.width >= 40 && r.height >= 40;
                    });
                    mediaCount += medias.length;
                    if (medias.length >= 2 || row.querySelector('[data-testid*="album"], [class*="album"]')) {
                        albumCount++;
                    }
                }
                // Signature of bottom rows (catches album +1/+2/+3 badge increments & album merges)
                const tailRows = rows.slice(-3);
                const lastSig = tailRows.map(r => {
                    const mCnt = r.querySelectorAll('img[src^="blob:"], img[src^="data:image"], video, audio').length;
                    const txt = (r.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 120);
                    return mCnt + '|' + txt;
                }).join(' || ');

                return {
                    ids: ids,
                    dataIds: dataIds,
                    outCount: Math.max(legacyOuts, tailOuts),
                    totalCount: Math.max(ids.length, msgContainers, legacyOuts),
                    mediaCount: mediaCount,
                    albumCount: albumCount,
                    lastSig: lastSig,
                    lastIds: ids.slice(-4)
                };
            """)
            if isinstance(data, dict):
                return {
                    "ids": set(data.get("ids") or []),
                    "data_ids": set(data.get("dataIds") or []),
                    "out_count": int(data.get("outCount") or 0),
                    "total_count": int(data.get("totalCount") or 0),
                    "media_count": int(data.get("mediaCount") or 0),
                    "album_count": int(data.get("albumCount") or 0),
                    "last_sig": str(data.get("lastSig") or ""),
                    "last_ids": list(data.get("lastIds") or []),
                }
        except Exception as e:
            print(f"[{time.strftime('%H:%M:%S')}] ⚠️ _snapshot_chat_messages note: {e}")
        return {
            "ids": set(), "data_ids": set(), "out_count": 0, "total_count": 0,
            "media_count": 0, "album_count": 0, "last_sig": "", "last_ids": []
        }

    def _has_new_outgoing_message(self, before_snap, expected_filename: str = "", is_attachment: bool = False):
        """التحقق من ظهور رسالة صادرة جديدة في #main مقارنة بالبصمة قبل الإرسال
        (يدعم الرسائل الفردية + دمج 4 صور/فيديوهات متتالية في ألبوم واحد + عدّاد +1/+2)."""
        if not self.driver:
            return False, ""
        try:
            before_ids = list(before_snap.get("ids") or [])
            before_data_ids = list(before_snap.get("data_ids") or [])
            before_out = int(before_snap.get("out_count") or 0)
            before_total = int(before_snap.get("total_count") or 0)
            before_media = int(before_snap.get("media_count") or 0)
            before_album = int(before_snap.get("album_count") or 0)
            before_last_sig = str(before_snap.get("last_sig") or "")
            before_last_ids = list(before_snap.get("last_ids") or [])
            res = self.driver.execute_script("""
                const beforeIds = new Set(arguments[0] || []);
                const beforeDataIds = new Set(arguments[1] || []);
                const beforeOut = arguments[2] || 0;
                const beforeTotal = arguments[3] || 0;
                const beforeMedia = arguments[4] || 0;
                const beforeAlbum = arguments[5] || 0;
                const beforeLastSig = arguments[6] || '';
                const beforeLastIds = arguments[7] || [];
                const expectedName = (arguments[8] || '').trim().toLowerCase();
                const isAttachment = !!arguments[9];
                const main = document.querySelector('#main');
                if (!main) return { ok: false, reason: 'no-main' };

                // 1) Check newly added conv-msg-* containers (2026 WhatsApp Web)
                const convMsgs = Array.from(main.querySelectorAll('[data-testid^="conv-msg-"]'));
                const curConvIdSet = new Set();
                for (const el of convMsgs) {
                    const tid = el.getAttribute('data-testid') || '';
                    if (tid) curConvIdSet.add(tid);
                }
                for (let i = convMsgs.length - 1; i >= 0; i--) {
                    const el = convMsgs[i];
                    const tid = el.getAttribute('data-testid') || '';
                    if (tid && !beforeIds.has(tid)) {
                        if (el.querySelector('[data-testid="system_message"], [data-testid="msg-notification-container"]')) continue;
                        if (el.querySelector('[data-testid="tail-in"]')) continue;
                        return { ok: true, reason: 'new-conv-msg:' + tid.slice(0, 28) };
                    }
                }

                // 2) Check newly added [data-id] elements
                const dataIdEls = Array.from(main.querySelectorAll('[data-id]'));
                for (let i = dataIdEls.length - 1; i >= 0; i--) {
                    const el = dataIdEls[i];
                    const did = el.getAttribute('data-id') || '';
                    if (!did || beforeDataIds.has(did)) continue;
                    if (el.querySelector('[data-testid="system_message"], [data-testid="tail-in"]')) continue;
                    if (did.startsWith('false_')) continue;
                    return { ok: true, reason: 'new-data-id:' + did.slice(0, 24) };
                }

                // 3) Album merge & media tile growth (WhatsApp merges 4+ consecutive images/videos into ONE 2x2 Album!)
                const rows = Array.from(main.querySelectorAll('[role="row"]'));
                let nowMedia = 0;
                let nowAlbum = 0;
                for (const row of rows) {
                    const medias = Array.from(row.querySelectorAll('img[src^="blob:"], img[src^="data:image"], video, audio')).filter(m => {
                        const r = m.getBoundingClientRect();
                        return r.width >= 40 && r.height >= 40;
                    });
                    nowMedia += medias.length;
                    if (medias.length >= 2 || row.querySelector('[data-testid*="album"], [class*="album"]')) {
                        nowAlbum++;
                    }
                }
                if (isAttachment) {
                    if (nowAlbum > beforeAlbum) {
                        return { ok: true, reason: 'album-created:' + beforeAlbum + '->' + nowAlbum };
                    }
                    if (nowMedia > beforeMedia) {
                        return { ok: true, reason: 'media-count:' + beforeMedia + '->' + nowMedia };
                    }
                    // Collapsed into album: >=2 of the previous bottom conv-msg IDs vanished while an album exists
                    let vanishedCount = 0;
                    for (const bid of beforeLastIds) {
                        if (!curConvIdSet.has(bid)) vanishedCount++;
                    }
                    if (vanishedCount >= 2 && nowAlbum > 0) {
                        return { ok: true, reason: 'album-merged:vanished=' + vanishedCount + ',albums=' + nowAlbum };
                    }
                    // Album +1/+2/+3 badge or bottom-row media signature changed
                    const tailRows = rows.slice(-3);
                    const nowLastSig = tailRows.map(r => {
                        const mCnt = r.querySelectorAll('img[src^="blob:"], img[src^="data:image"], video, audio').length;
                        const txt = (r.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 120);
                        return mCnt + '|' + txt;
                    }).join(' || ');
                    if (beforeLastSig && nowLastSig && nowLastSig !== beforeLastSig && nowAlbum > 0) {
                        return { ok: true, reason: 'album-updated:sig-changed' };
                    }
                }

                // 4) Legacy count increase
                const legacyOuts = main.querySelectorAll(
                    '[data-testid*="msg-out"], [class*="message-out"], [data-testid*="message-out"]'
                ).length;
                const tailOuts = main.querySelectorAll('[data-testid="tail-out"]').length;
                const nowOut = Math.max(legacyOuts, tailOuts);
                if (nowOut > beforeOut) {
                    return { ok: true, reason: 'out-count:' + beforeOut + '->' + nowOut };
                }

                const msgContainers = main.querySelectorAll('[data-testid="msg-container"]').length;
                if (msgContainers > beforeTotal) {
                    return { ok: true, reason: 'msg-containers:' + beforeTotal + '->' + msgContainers };
                }

                // 5) Expected filename visible in last message row
                if (expectedName && expectedName.length >= 4 && convMsgs.length) {
                    const last = convMsgs[convMsgs.length - 1];
                    const txt = (last.innerText || last.textContent || '').toLowerCase();
                    if (txt.includes(expectedName) && !last.querySelector('[data-testid="tail-in"]')) {
                        return { ok: true, reason: 'filename-in-last' };
                    }
                }

                return { ok: false, reason: 'pending(msgs=' + convMsgs.length + ',out=' + nowOut + ',media=' + nowMedia + ',albums=' + nowAlbum + ')' };
            """, before_ids, before_data_ids, before_out, before_total, before_media, before_album, before_last_sig, before_last_ids, expected_filename or "", bool(is_attachment))
            if isinstance(res, dict) and res.get("ok"):
                return True, str(res.get("reason") or "ok")
            return False, str((res or {}).get("reason") or "")
        except Exception as e:
            return False, f"err:{e}"

    def _wait_media_upload_settle(self, max_wait: float = 10.0):
        """انتظار وجيز إذا كانت آخر رسالة صادرة لا تزال ترفع للخادم (مؤشر ساعة أو شريط تقدم)
        حتى لا يؤدي التنقل للعميل التالي إلى قطع رفع الفيديو أو المستند الكبير."""
        if not self.driver or max_wait <= 0:
            return
        t0 = time.time()
        while time.time() - t0 < max_wait:
            try:
                uploading = self.driver.execute_script("""
                    const main = document.querySelector('#main');
                    if (!main) return false;
                    const msgs = Array.from(main.querySelectorAll('[data-testid^="conv-msg-"], [data-testid*="msg-out"], [class*="message-out"]'));
                    if (!msgs.length) return false;
                    const last = msgs[msgs.length - 1];
                    if (last.querySelector('[role="progressbar"], [data-testid*="media-state-upload"], [data-testid*="uploading"]')) return true;
                    const svgs = Array.from(last.querySelectorAll('svg title')).map(x => (x.textContent || '').toLowerCase());
                    if (svgs.some(t => t.includes('clock') || t.includes('msg-time') || t.includes('pending'))) return true;
                    if (last.querySelector('[data-icon*="msg-time"], [data-icon*="clock"]')) return true;
                    return false;
                """)
                if not uploading:
                    return
            except Exception:
                return
            time.sleep(0.8)

    def _is_chat_hydrated(self, expected_token: str = ""):
        """فحص سريع لحالة المحادثة المفتوحة وهل أُعيد تحميل الصفحة تلقائياً من واتساب ويب."""
        default_state = {
            "readyState": "",
            "tokenOk": False,
            "hasSide": False,
            "hasMain": False,
            "hasFooter": False,
            "hasCompose": False,
            "hasAttachBtn": False,
        }
        if not self.driver:
            return default_state
        try:
            st = self.driver.execute_script("""
                const expectedToken = arguments[0] || '';
                const main = document.querySelector('#main');
                const footer = main ? main.querySelector('footer') : null;
                let hasCompose = false;
                let hasAttachBtn = false;
                if (footer) {
                    const comp = footer.querySelector('[contenteditable="true"], [data-testid="conversation-compose-box-input"]');
                    if (comp) {
                        const cr = comp.getBoundingClientRect();
                        if (cr.width > 15 && cr.height > 10) hasCompose = true;
                    }
                    for (const b of footer.querySelectorAll('button, [role="button"]')) {
                        const r = b.getBoundingClientRect();
                        if (r.width <= 0 || r.height <= 0) continue;
                        const st = window.getComputedStyle(b);
                        if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') continue;
                        const aria = (b.getAttribute('aria-label') || '').toLowerCase();
                        const title = (b.getAttribute('title') || '').toLowerCase();
                        const testid = (b.getAttribute('data-testid') || '').toLowerCase();
                        const svgs = Array.from(b.querySelectorAll('svg title')).map(x => (x.textContent || '').toLowerCase()).join(' ');
                        const dicons = Array.from(b.querySelectorAll('[data-icon]')).map(x => (x.getAttribute('data-icon') || '').toLowerCase()).join(' ');
                        const all = aria + ' ' + title + ' ' + testid + ' ' + svgs + ' ' + dicons;
                        if (/emoji|smiley|sticker|gif|send|إرسال|ارسل|mic|ptt|voice|ميكروفون|صوتي|schedule|جدول/.test(all)) {
                            if (!/إرفاق|attach/.test(all)) continue;
                        }
                        if (
                            aria.includes('إرفاق') || aria.includes('attach') ||
                            title.includes('إرفاق') || title.includes('attach') ||
                            testid.includes('attach') ||
                            svgs.includes('ic-attach') || svgs.includes('attach') || svgs.includes('plus') ||
                            dicons.includes('attach') || dicons.includes('plus')
                        ) {
                            hasAttachBtn = true;
                            break;
                        }
                    }
                }
                return {
                    readyState: document.readyState || '',
                    tokenOk: !expectedToken || (window.__waActiveChatToken === expectedToken),
                    hasSide: Boolean(document.querySelector('#side')),
                    hasMain: Boolean(main),
                    hasFooter: Boolean(footer),
                    hasCompose: hasCompose,
                    hasAttachBtn: hasAttachBtn
                };
            """, expected_token or "")
            if isinstance(st, dict):
                return {
                    "readyState": str(st.get("readyState") or ""),
                    "tokenOk": bool(st.get("tokenOk")),
                    "hasSide": bool(st.get("hasSide")),
                    "hasMain": bool(st.get("hasMain")),
                    "hasFooter": bool(st.get("hasFooter")),
                    "hasCompose": bool(st.get("hasCompose")),
                    "hasAttachBtn": bool(st.get("hasAttachBtn")),
                }
        except Exception as e:
            print(f"[{time.strftime('%H:%M:%S')}] ⚠️ _is_chat_hydrated note: {e}")
        return default_state

    def _ensure_chat_open(self, target_url: str, clean_phone: str, chat_token: str, force_reopen: bool = False):
        """التحقق من بقاء محادثة العميل مفتوحة ومهيأة؛ وفي حال قام واتساب ويب بإعادة تحميل
        الصفحة تلقائياً أثناء إرسال المرفقات (مثل خطأ IndexedDB أو تحديث Service Worker)
        يتم انتظار اكتمال الإقلاع وإعادة فتح المحادثة وإعادة تثبيت خطاف الإرفاق تلقائياً.

        Returns: (ok: bool, recovered: bool)
        """
        if not self.driver:
            return False, False

        if not force_reopen:
            st = self._is_chat_hydrated(chat_token)
            if st["tokenOk"] and st["hasMain"] and st["hasFooter"] and (st["hasCompose"] or st["hasAttachBtn"]):
                return True, False
            print(
                f"[{time.strftime('%H:%M:%S')}] 🔄 CHAT_RECOVERY: Chat needs recovery for {clean_phone} "
                f"(tokenOk={st['tokenOk']}, main={st['hasMain']}, footer={st['hasFooter']}, "
                f"compose={st['hasCompose']}, attach={st['hasAttachBtn']}, ready={st['readyState']})"
            )
        else:
            print(f"[{time.strftime('%H:%M:%S')}] 🔄 CHAT_RECOVERY: Forced chat re-open for {clean_phone}...")

        # 1) انتظار انتهاء إعادة تحميل واجهة واتساب ويب الأساسية (#side أو #main)
        boot_t0 = time.time()
        while time.time() - boot_t0 < 20.0:
            self._auto_handle_popups()
            self._dismiss_modals()
            st = self._is_chat_hydrated("")
            if st["readyState"] == "complete" and (st["hasSide"] or st["hasMain"]):
                time.sleep(1.0)
                break
            time.sleep(0.5)

        # 2) إعادة فتح محادثة العميل المستهدف
        navigated = False
        try:
            curr_url = (self.driver.current_url or "").lower()
            if "web.whatsapp.com" in curr_url:
                self.driver.execute_script("""
                    var a = document.getElementById('__wa_nav_link');
                    if (!a) {
                        a = document.createElement('a');
                        a.id = '__wa_nav_link';
                        a.style.display = 'none';
                        document.body.appendChild(a);
                    }
                    a.href = arguments[0];
                    a.click();
                """, target_url)
                navigated = True
        except Exception as e:
            print(f"[{time.strftime('%H:%M:%S')}] ⚠️ CHAT_RECOVERY: JS link nav note: {e}")

        if not navigated:
            try:
                self.driver.get(target_url)
            except Exception as e:
                print(f"[{time.strftime('%H:%M:%S')}] ⚠️ CHAT_RECOVERY: driver.get note: {e}")
                try:
                    self.driver.execute_script("window.location.href = arguments[0];", target_url)
                except Exception:
                    pass

        time.sleep(2.0)

        # 3) انتظار ظهور #main + footer + صندوق الكتابة أو زر الإرفاق
        wait_t0 = time.time()
        used_get_fallback = not navigated
        hydrated_ok = False
        while time.time() - wait_t0 < 30.0:
            self._auto_handle_popups()
            self._dismiss_modals()
            st = self._is_chat_hydrated("")
            if st["hasMain"] and st["hasFooter"] and (st["hasCompose"] or st["hasAttachBtn"]):
                hydrated_ok = True
                break
            if not used_get_fallback and (time.time() - wait_t0) > 8.0:
                used_get_fallback = True
                try:
                    print(f"[{time.strftime('%H:%M:%S')}] 🔄 CHAT_RECOVERY: Fallback driver.get({target_url})")
                    self.driver.get(target_url)
                    time.sleep(2.5)
                except Exception:
                    pass
            time.sleep(0.5)

        if not hydrated_ok:
            print(f"[{time.strftime('%H:%M:%S')}] ❌ CHAT_RECOVERY: Failed to re-open chat {clean_phone}")
            return False, True

        # مهلة قصيرة لاستقرار React وتحميل سجل الرسائل بعد الاستعادة
        time.sleep(1.5)
        self._install_file_input_hook()
        try:
            self.driver.execute_script("window.__waActiveChatToken = arguments[0];", chat_token)
        except Exception:
            pass
        print(f"[{time.strftime('%H:%M:%S')}] ✅ CHAT_RECOVERY: Chat {clean_phone} recovered and hydrated")
        return True, True

    def _is_attach_menu_open(self):
        """التحقق الدقيق من أن قائمة الإرفاق (مستند / صور وفيديو / مقطع صوتي) مفتوحة فعلياً،
        وليس مجرد أي عنصر menuitem عام في شريط التنقل أو الصفحة."""
        if not self.driver:
            return False
        try:
            return bool(self.driver.execute_script("""
                const items = document.querySelectorAll(
                    '[role="menuitem"], [role="menu"] button, [role="menu"] [role="button"], ' +
                    'li[role="button"], li button, [data-animate-dropdown-item="true"]'
                );
                const svgKeys = [
                    'ic-description', 'ic-filter', 'ic-headphones', 'ic-camera', 'ic-poll',
                    'attach-document', 'attach-image', 'attach-audio', 'document'
                ];
                const textKeys = [
                    'مستند', 'document',
                    'الصور ومقاطع الفيديو', 'photos & videos', 'photos and videos',
                    'مقطع صوتي', 'audio'
                ];
                for (const el of items) {
                    if (el.closest('#side') || el.closest('footer') || el.closest('header') || el.closest('nav')) continue;
                    const r = el.getBoundingClientRect();
                    if (r.width < 20 || r.height < 15) continue;
                    const st = window.getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') continue;
                    const svgs = Array.from(el.querySelectorAll('svg title')).map(x => (x.textContent || '').toLowerCase()).join(' ');
                    const dicons = Array.from(el.querySelectorAll('[data-icon]')).map(x => (x.getAttribute('data-icon') || '').toLowerCase()).join(' ');
                    const txt = ((el.getAttribute('aria-label') || '') + ' ' + (el.innerText || '')).toLowerCase();
                    if (svgKeys.some(k => svgs.includes(k) || dicons.includes(k)) || textKeys.some(k => txt.includes(k))) {
                        return true;
                    }
                }
                return false;
            """))
        except Exception:
            return False

    def _find_attach_button(self):
        """العثور على زر الإرفاق (+) حصراً داخل شريط المحادثة السفلي (#main footer)."""
        if not self.driver:
            return None
        try:
            return self.driver.execute_script("""
                const footer = document.querySelector('#main footer');
                if (!footer) return null;
                for (const b of footer.querySelectorAll('button, [role="button"]')) {
                    const r = b.getBoundingClientRect();
                    if (r.width <= 0 || r.height <= 0) continue;
                    const st = window.getComputedStyle(b);
                    if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') continue;
                    const aria = (b.getAttribute('aria-label') || '').toLowerCase();
                    const title = (b.getAttribute('title') || '').toLowerCase();
                    const testid = (b.getAttribute('data-testid') || '').toLowerCase();
                    const svgs = Array.from(b.querySelectorAll('svg title')).map(x => (x.textContent || '').toLowerCase()).join(' ');
                    const dicons = Array.from(b.querySelectorAll('[data-icon]')).map(x => (x.getAttribute('data-icon') || '').toLowerCase()).join(' ');
                    const all = aria + ' ' + title + ' ' + testid + ' ' + svgs + ' ' + dicons;
                    if (/emoji|smiley|sticker|gif|send|إرسال|ارسل|mic|ptt|voice|ميكروفون|صوتي|schedule|جدول/.test(all)) {
                        if (!/إرفاق|attach/.test(all)) continue;
                    }
                    if (
                        aria.includes('إرفاق') || aria.includes('attach') ||
                        title.includes('إرفاق') || title.includes('attach') ||
                        testid.includes('attach') ||
                        svgs.includes('ic-attach') || svgs.includes('attach') || svgs.includes('plus') ||
                        dicons.includes('attach') || dicons.includes('plus')
                    ) {
                        return b;
                    }
                }
                return null;
            """)
        except Exception:
            return None

    def _open_attach_menu(self):
        """فتح قائمة الإرفاق (+) في شريط المحادثة السفلي مع التحقق الفعلي من ظهور عناصرها.
        - إذا كانت القائمة مفتوحة بالفعل لا يضغط الزر مجدداً (حتى لا يغلقها).
        - يجرب النقر المباشر أولاً ثم نقرة JS الكاملة (Pointer+Mouse+click).
        - لا يُرجع True أبداً إلا بعد التأكد الفعلي من ظهور عناصر قائمة الإرفاق."""
        if not self.driver:
            return False
        try:
            if self._is_attach_menu_open():
                return True

            btn = self._find_attach_button()
            if btn is None:
                return False

            # المحاولة 1: نقرة Selenium الأصلية (مع بديل _js_click عند الاستثناء)
            try:
                self.driver.execute_script("arguments[0].scrollIntoView({block:'center'});", btn)
            except Exception:
                pass
            try:
                btn.click()
            except Exception:
                self._js_click(btn)

            t0 = time.time()
            while time.time() - t0 < 2.2:
                if self._is_attach_menu_open():
                    return True
                time.sleep(0.2)

            # المحاولة 2: نقرة JS كاملة (Pointer + Mouse + click) في حال تجاهل React النقرة الأولى
            btn2 = self._find_attach_button()
            if btn2 is not None:
                self._js_click(btn2)
                t1 = time.time()
                while time.time() - t1 < 2.2:
                    if self._is_attach_menu_open():
                        return True
                    time.sleep(0.2)

            return self._is_attach_menu_open()
        except Exception as e:
            print(f"[{time.strftime('%H:%M:%S')}] ⚠️ _open_attach_menu error: {e}")
            return False

    def _is_attachment_preview_open(self):
        """التحقق الدقيق من كون شاشة معاينة المرفق مفتوحة فعلياً.

        مهم جداً: العنصر [data-testid="drawer-middle"] يبقى موجوداً ومرئياً في
        واتساب ويب 2026 حتى عندما تكون المعاينة مغلقة (حجم 880×672 فارغ تماماً)!
        لذلك نتحقق فقط من العناصر الفعلية داخل المعاينة: زر الإغلاق
        media-editor-preview-close أو صندوق الشرح media-caption-input-container
        أو زر الإرسال داخل drawer-middle أو media-preview.
        """
        if not self.driver:
            return False
        try:
            return bool(self.driver.execute_script("""
                function isVis(el) {
                    if (!el) return false;
                    const r = el.getBoundingClientRect();
                    if (r.width <= 0 || r.height <= 0) return false;
                    const st = window.getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden' && st.opacity !== '0';
                }
                // 1) Explicit preview close button or caption box or media-preview container
                const direct = document.querySelectorAll(
                    '[data-testid="media-editor-preview-close"], ' +
                    '[data-testid="media-caption-input-container"], ' +
                    '[data-testid*="media-preview"]'
                );
                for (const el of direct) {
                    if (isVis(el)) return true;
                }
                // 2) Active send button inside drawer-middle (covers audio preview with no caption box)
                const dm = document.querySelector('[data-testid="drawer-middle"]');
                if (dm) {
                    for (const b of dm.querySelectorAll('button, [role="button"]')) {
                        if (!isVis(b)) continue;
                        const aria = (b.getAttribute('aria-label') || '').toLowerCase();
                        const svgs = Array.from(b.querySelectorAll('svg title')).map(x => (x.textContent || '').toLowerCase()).join(' ');
                        const dicon = Array.from(b.querySelectorAll('[data-icon]')).map(x => (x.getAttribute('data-icon') || '').toLowerCase()).join(' ');
                        if (svgs.includes('send') || dicon.includes('send') || aria.includes('إرسال') || aria.includes('ارسل') || aria.includes('send')) {
                            return true;
                        }
                    }
                }
                return false;
            """))
        except Exception:
            return False

    def _dismiss_preview_if_open(self):
        """إغلاق شاشة معاينة المرفق بأمان عند الرغبة الصريحة في الإلغاء (عند فشل أو رفض مرفق فقط)."""
        if not self.driver:
            return
        try:
            if not self._is_attachment_preview_open():
                return
            self.driver.execute_script("""
                const closeBtn = document.querySelector('[data-testid="media-editor-preview-close"]');
                if (closeBtn) { closeBtn.click(); return; }
                const dm = document.querySelector('[data-testid="drawer-middle"]');
                if (!dm) return;
                for (const b of dm.querySelectorAll('button, [role="button"]')) {
                    const r = b.getBoundingClientRect();
                    if (r.width <= 0 || r.height <= 0) continue;
                    const aria = (b.getAttribute('aria-label') || '').toLowerCase();
                    const svgs = Array.from(b.querySelectorAll('svg title')).map(x => (x.textContent || '').toLowerCase()).join(' ');
                    if (aria === 'إغلاق' || aria === 'close' || svgs.includes('ic-close')) {
                        b.click(); return;
                    }
                }
            """)
            time.sleep(0.8)
            self.driver.execute_script("""
                for (const b of document.querySelectorAll('button, [role="button"]')) {
                    const r = b.getBoundingClientRect();
                    if (r.width <= 0 || r.height <= 0) continue;
                    const t = (b.innerText || '').trim().toLowerCase();
                    if (t === 'تجاهل' || t === 'discard' || t.includes('تجاهل') || t.includes('discard')) {
                        b.click(); break;
                    }
                }
            """)
            time.sleep(0.8)
        except Exception:
            pass

    def _find_attachment_send_button(self):
        """العثور على زر إرسال المرفق في شاشة المعاينة (يدعم واتساب ويب 2026:
        svg <title>ic-send-filled</title> و aria-label='إرسال العنصر المحدد'
        وكذلك الإصدارات الأقدم ذات data-icon='send')."""
        if not self.driver:
            return None

        try:
            el = self.driver.execute_script("""
                function isVis(e) {
                    if (!e) return false;
                    const r = e.getBoundingClientRect();
                    if (r.width < 12 || r.height < 12) return false;
                    const st = window.getComputedStyle(e);
                    if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                    if (e.disabled || e.getAttribute('aria-disabled') === 'true') return false;
                    return true;
                }
                function findInRoot(root, excludeFooter) {
                    if (!root) return null;
                    const btns = Array.from(root.querySelectorAll('button, [role="button"]'));
                    const scored = [];
                    for (const b of btns) {
                        if (!isVis(b)) continue;
                        if (b.closest('#side')) continue;
                        if (excludeFooter && b.closest('footer')) continue;
                        const aria = (b.getAttribute('aria-label') || '').toLowerCase();
                        const title = (b.getAttribute('title') || '').toLowerCase();
                        const testid = (b.getAttribute('data-testid') || '').toLowerCase();
                        const svgs = Array.from(b.querySelectorAll('svg title')).map(x => (x.textContent || '').toLowerCase()).join(' ');
                        const dicons = Array.from(b.querySelectorAll('[data-icon]')).map(x => (x.getAttribute('data-icon') || '').toLowerCase()).join(' ');
                        const ownDicon = (b.getAttribute('data-icon') || '').toLowerCase();
                        const combined = aria + ' ' + title + ' ' + testid + ' ' + svgs + ' ' + dicons + ' ' + ownDicon;

                        // Exclude close / remove / schedule / emoji / mic / attach buttons
                        if (/close|إغلاق|إزالة|remove|schedule|جدول|mood|emoji|mic|ptt|attach|إرفاق|add|إضافة/.test(combined)) {
                            if (!/send|إرسال|ارسل/.test(svgs + ' ' + dicons + ' ' + aria)) continue;
                        }

                        let score = 0;
                        if (svgs.includes('ic-send') || svgs.includes('wds-ic-send') || svgs.includes('send')) score += 100;
                        if (dicons.includes('send') || ownDicon.includes('send')) score += 90;
                        if (testid.includes('media-send') || testid === 'send') score += 95;
                        if (aria.includes('إرسال') || aria.includes('ارسل') || aria.includes('send')) score += 80;
                        if (score === 0) continue;

                        const bg = (window.getComputedStyle(b).backgroundColor || '').toLowerCase();
                        // WhatsApp green send FAB (e.g. rgb(33, 192, 99) / rgb(0, 168, 132))
                        if (bg && bg !== 'rgba(0, 0, 0, 0)' && bg !== 'transparent') score += 20;
                        if (b.closest('[data-testid="drawer-middle"]')) score += 50;
                        scored.push({ el: b, score: score });
                    }
                    if (!scored.length) return null;
                    scored.sort((a, b) => b.score - a.score);
                    return scored[0].el;
                }

                // 1) Strongly prefer drawer-middle (WhatsApp Web 2026 attachment preview)
                const dm = document.querySelector('[data-testid="drawer-middle"]');
                let found = findInRoot(dm, true);
                if (found) return found;

                // 2) Preview / dialog containers outside footer
                const containers = document.querySelectorAll('[data-testid*="media-preview"], [role="dialog"], [data-testid*="media-caption"]');
                for (const c of containers) {
                    found = findInRoot(c, true);
                    if (found) return found;
                }

                // 3) Document-wide fallback excluding #side and #main footer
                return findInRoot(document, true);
            """)
            if el is not None:
                print(f"[{time.strftime('%H:%M:%S')}] ✅ _find_attachment_send_button: Found preview send button")
                return el
        except Exception as e:
            print(f"[{time.strftime('%H:%M:%S')}] ⚠️ _find_attachment_send_button JS error: {e}")

        print(f"[{time.strftime('%H:%M:%S')}] ❌ _find_attachment_send_button: No attachment send button found")
        return None

    def _js_click(self, el):
        """نقرة JavaScript كاملة (Pointer + Mouse + click) — الأنجح مع React في الخلفية و headless."""
        try:
            self.driver.execute_script("""
                var el = arguments[0];
                el.scrollIntoView({block:'center'});
                var r = el.getBoundingClientRect();
                var opts = {
                    bubbles: true, cancelable: true, view: window,
                    clientX: r.left + r.width/2, clientY: r.top + r.height/2
                };
                try {
                    el.dispatchEvent(new PointerEvent('pointerdown', Object.assign({}, opts, {pointerType:'mouse', isPrimary:true})));
                } catch(e) {}
                el.dispatchEvent(new MouseEvent('mousedown', opts));
                try {
                    el.dispatchEvent(new PointerEvent('pointerup', Object.assign({}, opts, {pointerType:'mouse', isPrimary:true})));
                } catch(e) {}
                el.dispatchEvent(new MouseEvent('mouseup', opts));
                el.dispatchEvent(new MouseEvent('click', opts));
            """, el)
            return True
        except Exception as e:
            print(f"[{time.strftime('%H:%M:%S')}] ⚠️ _js_click failed: {e}")
            return False

    def _find_preview_caption(self):
        """صندوق الشرح التوضيحي (Caption) داخل شاشة معاينة المرفق حصراً.

        لا يرجع أبداً صندوق كتابة المحادثة الرئيسي (#main footer) — فبعض المرفقات
        مثل المقاطع الصوتية لا تحتوي على صندوق شرح، ويجب أن تُرجع الدالة None
        عندها حتى تُرسل الرسالة النصية لاحقاً بشكل صحيح.
        """
        if not self.driver:
            return None
        try:
            return self.driver.execute_script("""
                function isVis(e) {
                    if (!e) return false;
                    const r = e.getBoundingClientRect();
                    if (r.width < 15 || r.height < 10) return false;
                    const st = window.getComputedStyle(e);
                    return st.display !== 'none' && st.visibility !== 'hidden';
                }
                const dm = document.querySelector('[data-testid="drawer-middle"]');
                const scopes = [];
                if (dm) scopes.push(dm);
                for (const el of document.querySelectorAll('[data-testid*="media-caption"], [data-testid*="media-preview"]')) {
                    if (!scopes.includes(el)) scopes.push(el);
                }
                for (const scope of scopes) {
                    if (scope.getAttribute('contenteditable') === 'true' && isVis(scope) && !scope.closest('footer') && !scope.closest('#side')) {
                        return scope;
                    }
                    const editables = scope.querySelectorAll('[contenteditable="true"]');
                    for (const b of editables) {
                        if (isVis(b) && !b.closest('footer') && !b.closest('#side')) {
                            return b;
                        }
                    }
                    if (scope.getAttribute('role') === 'textbox' && isVis(scope) && !scope.closest('footer') && !scope.closest('#side')) {
                        return scope;
                    }
                    const boxes = scope.querySelectorAll('[role="textbox"]');
                    for (const b of boxes) {
                        if (isVis(b) && !b.closest('footer') && !b.closest('#side')) {
                            return b;
                        }
                    }
                }
                return null;
            """)
        except Exception:
            return None

    def _preview_still_open(self):
        """هل ما زالت معاينة المرفق مفتوحة فعلياً؟"""
        return self._is_attachment_preview_open()

    def _wait_preview_gone(self, before_toasts, timeout=40.0):
        """انتظار صبور لإغلاق المعاينة بعد أمر الإرسال.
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
            if not self._is_attachment_preview_open():
                return "closed"
            time.sleep(0.7)
        return "timeout" if self._is_attachment_preview_open() else "closed"

    def _find_send_button(self):
        """العثور على زر إرسال الرسالة النصية في شريط المحادثة (#main footer) —
        متوافق مع واتساب ويب 2026 (svg title='ic-send-filled' / aria-label='إرسال')
        والإصدارات السابقة، مع استبعاد الميكروفون والإيموجي والإرفاق والجدولة."""
        if not self.driver:
            return None
        try:
            return self.driver.execute_script("""
                function isVis(e) {
                    if (!e) return false;
                    const r = e.getBoundingClientRect();
                    if (r.width < 10 || r.height < 10) return false;
                    const st = window.getComputedStyle(e);
                    if (st.display === 'none' || st.visibility === 'hidden') return false;
                    if (e.disabled || e.getAttribute('aria-disabled') === 'true') return false;
                    return true;
                }
                const footer = document.querySelector('#main footer') || document.querySelector('footer');
                if (!footer) return null;
                const btns = Array.from(footer.querySelectorAll('button, [role="button"]'));
                for (const b of btns) {
                    if (!isVis(b)) continue;
                    const aria = (b.getAttribute('aria-label') || '').toLowerCase();
                    const testid = (b.getAttribute('data-testid') || '').toLowerCase();
                    const svgs = Array.from(b.querySelectorAll('svg title')).map(x => (x.textContent || '').toLowerCase()).join(' ');
                    const dicons = Array.from(b.querySelectorAll('[data-icon]')).map(x => (x.getAttribute('data-icon') || '').toLowerCase()).join(' ');
                    const ownDicon = (b.getAttribute('data-icon') || '').toLowerCase();
                    const all = aria + ' ' + testid + ' ' + svgs + ' ' + dicons + ' ' + ownDicon;

                    if (/voice|audio|صوتي|ميكروفون|تسجيل|ptt|mic|emoji|smiley|ملصق|تعبير|attach|إرفاق|مرفق|schedule|جدول/.test(all)) {
                        continue;
                    }
                    if (
                        svgs.includes('ic-send') || svgs.includes('wds-ic-send') || svgs.includes('send') ||
                        dicons.includes('send') || ownDicon.includes('send') ||
                        testid.includes('send') ||
                        aria === 'send' || aria === 'إرسال' || aria === 'ارسل' || aria.includes('إرسال') || aria.includes('send')
                    ) {
                        return b;
                    }
                }
                return null;
            """)
        except Exception:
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

            # 🔖 وسم جلسة المحادثة الحالية لاكتشاف أي إعادة تحميل تلقائية من واتساب ويب أثناء إرسال المرفقات
            _chat_token = f"{clean_phone}_{int(time.time() * 1000)}_{random.randint(100, 999)}"
            try:
                self.driver.execute_script("window.__waActiveChatToken = arguments[0];", _chat_token)
            except Exception:
                pass

            # 📊 التقاط بصمة رسائل المحادثة قبل الإرسال (متوافق مع واتساب ويب 2026)
            _chat_baseline_snap = self._snapshot_chat_messages()
            _baseline_xpath = '//div[contains(@data-testid, "msg-out")] | //div[contains(@class, "message-out")] | //div[contains(@class, "message-sent")] | //div[contains(@class, "outgoing")]'
            _baseline_count = _chat_baseline_snap.get("out_count", 0)
            print(f"[{time.strftime('%H:%M:%S')}] 📊 Baseline snapshot: ids={len(_chat_baseline_snap.get('ids', set()))}, out={_baseline_count}, total={_chat_baseline_snap.get('total_count', 0)}")

            # 📎 4. التعامل مع المرفقات (مستندات، فيديوهات، صور، صوت — ملف واحد أو عدة ملفات)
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
                if _missing_attachments:
                    _missing_names = ", ".join(os.path.basename(p) or p for p in _missing_attachments[:3])
                    self.update_daily_stats(False, is_invalid_number=False)
                    msg_missing = f"ملفات المرفقات غير متوفرة: {_missing_names}"
                    print(f"[{time.strftime('%H:%M:%S')}] ❌ ATTACHMENT_MISSING: {msg_missing}")
                    return False, msg_missing

            if raw_attachments:
                # 💬 4.أ — إرسال الرسالة النصية أولاً وتأكيد وصولها قبل إرسال أي مرفق
                # (يضمن وصول الرسالة النصية في البداية يليها جميع المرفقات بالترتيب دون تداخل)
                if message and str(message).strip():
                    print(f"[{time.strftime('%H:%M:%S')}] 📝 TEXT_FIRST: Sending text message FIRST before {len(raw_attachments)} attachment(s)...")
                    chat_box = self._find_input_box() or msg_input
                    if not chat_box:
                        _rec_ok, _ = self._ensure_chat_open(target_url, clean_phone, _chat_token)
                        if _rec_ok:
                            chat_box = self._find_input_box()
                    if not chat_box:
                        self.update_daily_stats(False, is_invalid_number=False)
                        return False, "تعذر العثور على صندوق الرسالة لإرسال النص أولاً — لم تُرسل المرفقات"
                    _txt_before_snap = self._snapshot_chat_messages()

                    _txt_injected = self._inject_text_to_input(chat_box, message)
                    if not _txt_injected:
                        time.sleep(0.5)
                        _txt_injected = self._inject_text_to_input(chat_box, message)
                    if not _txt_injected:
                        self.update_daily_stats(False, is_invalid_number=False)
                        return False, "فشل إدخال الرسالة النصية — لم تُرسل المرفقات"

                    time.sleep(random.uniform(0.6, 1.1))
                    snd = self._find_send_button()
                    _txt_clicked = False
                    if snd is not None:
                        try:
                            snd.click()
                            _txt_clicked = True
                            print(f"[{time.strftime('%H:%M:%S')}] ✅ TEXT_FIRST: Chat send button clicked")
                        except Exception:
                            if self._js_click(snd):
                                _txt_clicked = True
                                print(f"[{time.strftime('%H:%M:%S')}] ✅ TEXT_FIRST: Chat send button JS-clicked")
                    if not _txt_clicked:
                        try:
                            self.driver.execute_script("arguments[0].focus();", chat_box)
                            time.sleep(0.2)
                            chat_box.send_keys(Keys.ENTER)
                            print(f"[{time.strftime('%H:%M:%S')}] ✅ TEXT_FIRST: ENTER pressed on chat box")
                        except Exception as e_ent:
                            self.update_daily_stats(False, is_invalid_number=False)
                            return False, f"فشل إرسال الرسالة النصية ({e_ent}) — لم تُرسل المرفقات"

                    # التحقق الصارم من وصول الرسالة النصية قبل البدء بالمرفقات
                    _txt_confirmed = False
                    _t0_txt = time.time()
                    while time.time() - _t0_txt < 25.0:
                        _ok_t, _pr_t = self._has_new_outgoing_message(_txt_before_snap)
                        if _ok_t:
                            _txt_confirmed = True
                            print(f"[{time.strftime('%H:%M:%S')}] ✅ TEXT_FIRST_CONFIRMED: Text delivered ({_pr_t}) — proceeding to attachments")
                            break
                        if time.time() - _t0_txt > 3.0:
                            try:
                                _rem_txt = self.driver.execute_script(
                                    "return (arguments[0].innerText || arguments[0].textContent || '').trim();",
                                    chat_box
                                )
                                _sb_now = self._find_send_button()
                                if len(_rem_txt or "") == 0 and _sb_now is None:
                                    _txt_confirmed = True
                                    print(f"[{time.strftime('%H:%M:%S')}] ✅ TEXT_FIRST_CONFIRMED: Input cleared & send button gone — proceeding to attachments")
                                    break
                            except Exception:
                                pass
                        time.sleep(0.7)

                    if not _txt_confirmed:
                        self.update_daily_stats(False, is_invalid_number=False)
                        print(f"[{time.strftime('%H:%M:%S')}] ❌ TEXT_FIRST_FAILED: Text message not confirmed — aborting before attachments")
                        return False, "فشل تأكيد إرسال الرسالة النصية أولاً — لم تُرسل المرفقات"

                    # وقفة قصيرة طبيعية بعد تأكيد الرسالة النصية وقبل إرسال أول مرفق
                    time.sleep(random.uniform(1.2, 2.0))

                temp_dir = os.path.join(self.session_path, "temp_uploads")
                os.makedirs(temp_dir, exist_ok=True)
                self._install_file_input_hook()

                def _capture_input_for_category(category: str):
                    """النقر على خيار القائمة المناسب (مستند / صور وفيديو / صوت) مع اعتراض
                    input.click() لالتقاط عنصر <input type='file'> الحقيقي الذي ينشئه React
                    دون فتح نافذة ملفات النظام."""
                    cfg = {
                        "document": {
                            "svgs": ["ic-description", "document"],
                            "labels": ["مستند", "document"],
                            "accept_match": ["*"],
                        },
                        "media": {
                            "svgs": ["ic-filter", "photo", "video", "gallery"],
                            "labels": ["الصور ومقاطع الفيديو", "photos & videos", "photos and videos", "صور"],
                            "accept_match": ["video", "image/*"],
                        },
                        "audio": {
                            "svgs": ["ic-headphones", "audio"],
                            "labels": ["مقطع صوتي", "audio", "صوت"],
                            "accept_match": ["audio"],
                        },
                    }.get(category, {
                        "svgs": ["ic-description", "document"],
                        "labels": ["مستند", "document"],
                        "accept_match": ["*"],
                    })

                    self._install_file_input_hook()
                    clicked_info = None
                    try:
                        # 1) Activate click interception before clicking menu item
                        self.driver.execute_script("window.__waCapturedInput = null; window.__waInterceptFileClick = true;")
                        clicked_info = self.driver.execute_script("""
                            const svgHints = arguments[0];
                            const labelHints = arguments[1];
                            const items = Array.from(document.querySelectorAll(
                                '[role="menuitem"], [role="menu"] button, [role="menu"] [role="button"], li[role="button"], li button, [data-animate-dropdown-item="true"]'
                            ));
                            for (const el of items) {
                                const r = el.getBoundingClientRect();
                                if (r.width <= 0 || r.height <= 0 || el.closest('#side') || el.closest('footer') || el.closest('header') || el.closest('nav')) continue;
                                const svgs = Array.from(el.querySelectorAll('svg title')).map(x => (x.textContent || '').toLowerCase()).join(' ');
                                const dicons = Array.from(el.querySelectorAll('[data-icon]')).map(x => (x.getAttribute('data-icon') || '').toLowerCase()).join(' ');
                                const txt = ((el.getAttribute('aria-label') || '') + ' ' + (el.innerText || '')).toLowerCase();
                                // Check embedded static input first (older WhatsApp Web)
                                const innerInp = el.querySelector('input[type="file"]');
                                if (svgHints.some(h => svgs.includes(h) || dicons.includes(h)) || labelHints.some(h => txt.includes(h))) {
                                    if (innerInp) {
                                        window.__waCapturedInput = innerInp;
                                        return { mode: 'embedded', txt: txt.trim(), accept: innerInp.getAttribute('accept') || '' };
                                    }
                                    el.click();
                                    return { mode: 'clicked', el: el, txt: txt.trim(), svgs: svgs };
                                }
                            }
                            return null;
                        """, cfg["svgs"], cfg["labels"])

                        # Wait briefly for React to create and call .click() on the dynamic <input type="file">
                        inp = None
                        t0 = time.time()
                        while time.time() - t0 < 1.5:
                            inp = self.driver.execute_script("return window.__waCapturedInput || null;")
                            if inp is not None:
                                break
                            time.sleep(0.15)

                        # Fallback: if bare el.click() did not trigger React handler, dispatch full Pointer+Mouse click
                        if inp is None and isinstance(clicked_info, dict) and clicked_info.get("el") is not None:
                            try:
                                self._js_click(clicked_info["el"])
                            except Exception:
                                pass
                            t1 = time.time()
                            while time.time() - t1 < 1.5:
                                inp = self.driver.execute_script("return window.__waCapturedInput || null;")
                                if inp is not None:
                                    break
                                time.sleep(0.15)
                    finally:
                        try:
                            self.driver.execute_script("window.__waInterceptFileClick = false;")
                        except Exception:
                            pass

                    _log_info = {k: v for k, v in clicked_info.items() if k != "el"} if isinstance(clicked_info, dict) else clicked_info
                    if inp is not None:
                        try:
                            acc = inp.get_attribute("accept") or ""
                        except Exception:
                            acc = ""
                        msg_log = f"✅ _capture_input_for_category({category}): captured input accept='{acc}' ({_log_info})"
                        print(f"[{time.strftime('%H:%M:%S')}] {msg_log}")
                        logger.info(msg_log)
                        return inp

                    # Fallback: search existing DOM inputs by accept attribute
                    try:
                        all_inps = self.driver.find_elements(By.XPATH, '//input[@type="file"]')
                        for finp in reversed(all_inps):
                            acc = (finp.get_attribute("accept") or "").lower()
                            if category == "document" and (acc == "*" or acc == "" or "application" in acc):
                                return finp
                            if category == "media" and ("video" in acc):
                                return finp
                            if category == "audio" and ("audio" in acc):
                                return finp
                    except Exception:
                        pass

                    print(f"[{time.strftime('%H:%M:%S')}] ⚠️ _capture_input_for_category({category}): no input captured ({_log_info})")
                    return None

                def _visible_toasts():
                    """عناصر تنبيه الرفض ('غير مدعوم' / 'not supported') الظاهرة حالياً."""
                    try:
                        els = self.driver.find_elements(By.XPATH,
                            '//div[contains(@data-testid,"toast") or @role="alert"'
                            ' or contains(@data-testid,"notification") or contains(@data-testid,"modal")]'
                            '//*[contains(text(),"غير مدعوم") or contains(text(),"not supported") or contains(text(),"can\'t send") or contains(text(),"Couldn\'t send")]')
                        return [e for e in els if e.is_displayed()]
                    except Exception:
                        return []

                image_exts = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp'}
                video_exts = {'.mp4', '.mov', '.avi', '.mkv', '.webm', '.3gp', '.m4v'}
                audio_exts = {'.mp3', '.ogg', '.aac', '.m4a', '.wav', '.opus', '.amr', '.flac', '.wma'}

                def _categories_for_ext(ext_l: str):
                    """مسار الفئات المناسب لكل نوع ملف مع بديل 'مستند' التلقائي عند رفض الوسائط/الصوت."""
                    if ext_l in image_exts or ext_l in video_exts:
                        return ["media", "document"]
                    if ext_l in audio_exts:
                        return ["audio", "document"]
                    return ["document"]

                created_temp_subfolders = []
                sent_attachments_count = 0

                try:
                    for att_idx, single_att in enumerate(raw_attachments):
                        orig_name = os.path.basename(single_att)
                        ext = os.path.splitext(single_att)[1].lower()
                        is_video = ext in video_exts
                        print(f"[{time.strftime('%H:%M:%S')}] 📎 ATTACHMENT_SELECTED: Processing {att_idx + 1}/{len(raw_attachments)}: {orig_name} (ext={ext})")

                        if att_idx > 0:
                            time.sleep(random.uniform(1.8, 3.0))

                        # الحفاظ على الاسم الأصلي للملف داخل مجلد مؤقت فريد
                        send_subfolder = os.path.join(temp_dir, f"send_{int(time.time()*1000)}_{random.randint(100, 999)}")
                        os.makedirs(send_subfolder, exist_ok=True)
                        created_temp_subfolders.append(send_subfolder)
                        ready_path = os.path.join(send_subfolder, orig_name)
                        shutil.copy2(single_att, ready_path)

                        # التأكد من اكتمال كتابة الملف وثبات حجمه
                        try:
                            _stable_ok = False
                            _last_sz = -1
                            for _st in range(6):
                                _sz = os.path.getsize(ready_path)
                                if _sz == _last_sz and _sz > 0:
                                    if ext == ".pdf":
                                        with open(ready_path, "rb") as _fh:
                                            _magic = _fh.read(5)
                                        if _magic.startswith(b"%PDF"):
                                            _stable_ok = True
                                            break
                                    else:
                                        _stable_ok = True
                                        break
                                _last_sz = _sz
                                time.sleep(0.4)
                            print(f"[{time.strftime('%H:%M:%S')}] 📄 file stable: {_stable_ok} size={_last_sz}")
                            if not _stable_ok:
                                self.update_daily_stats(False, is_invalid_number=False)
                                return False, f"تعذر تجهيز الملف ({orig_name}) — الملف فارغ أو تالف"
                        except Exception as e:
                            print(f"[{time.strftime('%H:%M:%S')}] ⚠️ file stability check note: {e}")

                        try:
                            file_size_mb = os.path.getsize(ready_path) / (1024 * 1024)
                        except Exception:
                            file_size_mb = 1.0

                        # التأكد من أن المحادثة ما زالت مفتوحة ومهيأة (يُعالج إعادة التحميل التلقائي لواتساب ويب)
                        _chat_ok, _ = self._ensure_chat_open(target_url, clean_phone, _chat_token)
                        if not _chat_ok:
                            self.update_daily_stats(False, is_invalid_number=False)
                            return False, f"تعذر استعادة المحادثة قبل إرسال المرفق ({orig_name})"

                        # بصمة المحادثة قبل إرسال هذا المرفق بالذات (تُلتقط دائماً بعد التأكد من جاهزية #main)
                        _att_before_snap = self._snapshot_chat_messages()

                        # 1) رفع الملف عبر الفئة الصحيحة (مع بديل تلقائي لمستند عند الرفض مثل WAV/AVI)
                        categories = _categories_for_ext(ext)
                        _uploaded_preview = False
                        _used_category = ""
                        _upload_trail = []

                        for cat in categories:
                            if _uploaded_preview:
                                break
                            for _attempt in range(3):
                                self._dismiss_preview_if_open()
                                if _attempt > 0:
                                    if self._is_attach_menu_open():
                                        try:
                                            ActionChains(self.driver).send_keys(Keys.ESCAPE).perform()
                                        except Exception:
                                            pass
                                        time.sleep(0.4)
                                    _rec_ok, _did_rec = self._ensure_chat_open(
                                        target_url, clean_phone, _chat_token, force_reopen=(_attempt == 2)
                                    )
                                    if not _rec_ok:
                                        _upload_trail.append(f"{cat}#{_attempt+1}:chat-lost")
                                        continue
                                    if _did_rec:
                                        _att_before_snap = self._snapshot_chat_messages()

                                opened = self._open_attach_menu()
                                if not opened:
                                    time.sleep(0.8)
                                    _rec_ok2, _did_rec2 = self._ensure_chat_open(target_url, clean_phone, _chat_token)
                                    if _did_rec2:
                                        _att_before_snap = self._snapshot_chat_messages()
                                    if _rec_ok2:
                                        opened = self._open_attach_menu()
                                if not opened:
                                    _upload_trail.append(f"{cat}#{_attempt+1}:no-menu")
                                    continue

                                _before_toasts = _visible_toasts()
                                target_input = _capture_input_for_category(cat)
                                if target_input is None:
                                    _upload_trail.append(f"{cat}#{_attempt+1}:no-input")
                                    # أغلق القائمة المنسدلة فقط إذا كانت مفتوحة فعلاً قبل المحاولة التالية
                                    if self._is_attach_menu_open():
                                        try:
                                            ActionChains(self.driver).send_keys(Keys.ESCAPE).perform()
                                        except Exception:
                                            pass
                                    time.sleep(0.5)
                                    continue

                                try:
                                    target_input.send_keys(ready_path)
                                    print(f"[{time.strftime('%H:%M:%S')}] ⬆️ ATTACHMENT_UPLOAD: sent '{orig_name}' via category='{cat}' (try {_attempt+1})")
                                except Exception as e:
                                    print(f"[{time.strftime('%H:%M:%S')}] ⚠️ ATTACHMENT_UPLOAD: send_keys failed ({cat}): {e}")
                                    _upload_trail.append(f"{cat}#{_attempt+1}:sendkeys-err")
                                    continue

                                # انتظر ظهور المعاينة الفعلية + زر الإرسال داخلها (أو تنبيه رفض صريح)
                                preview_wait = 35.0 if (is_video or file_size_mb > 5) else 20.0
                                _t0 = time.time()
                                _rejected_toast = False
                                while time.time() - _t0 < preview_wait:
                                    _after_toasts = _visible_toasts()
                                    if any(t not in _before_toasts for t in _after_toasts):
                                        _rejected_toast = True
                                        print(f"[{time.strftime('%H:%M:%S')}] ⚠️ ATTACHMENT_UPLOAD: '{orig_name}' rejected by '{cat}' (unsupported format), will try fallback")
                                        _upload_trail.append(f"{cat}#{_attempt+1}:unsupported")
                                        break
                                    if self._is_attachment_preview_open() and self._find_attachment_send_button() is not None:
                                        _uploaded_preview = True
                                        _used_category = cat
                                        print(f"[{time.strftime('%H:%M:%S')}] ✅ ATTACHMENT_PREVIEW_READY: '{orig_name}' ready in preview ({cat}) after {time.time() - _t0:.1f}s")
                                        break
                                    time.sleep(0.6)

                                if _uploaded_preview:
                                    break
                                if _rejected_toast:
                                    # لا تعيد نفس الفئة المرفوضة — انتقل مباشرة للفئة البديلة (مثلاً document)
                                    time.sleep(1.0)
                                    break
                                _upload_trail.append(f"{cat}#{_attempt+1}:no-preview")
                                self._dismiss_preview_if_open()

                        if not _uploaded_preview:
                            self._dismiss_preview_if_open()
                            self.update_daily_stats(False, is_invalid_number=False)
                            err_txt = f"تعذر فتح معاينة المرفق ({orig_name}) [{'|'.join(_upload_trail)}]"
                            print(f"[{time.strftime('%H:%M:%S')}] ❌ ATTACHMENT_UPLOAD_FAILED: {err_txt}")
                            return False, err_txt

                        # 2) عدم حقن الرسالة النصية كـ Caption لأنها أُرسلت بالفعل كرسالة مستقلة في البداية
                        # مهلة استقرار قصيرة قبل الضغط على زر الإرسال (أطول قليلاً للفيديوهات الكبيرة)
                        settle_before_send = min(4.0, 1.2 + file_size_mb * 0.25) if (is_video or file_size_mb > 5) else 1.0
                        time.sleep(settle_before_send)

                        # 3) إرسال المرفق من شاشة المعاينة — النقر على زر الإرسال الأخضر (ic-send-filled) أولاً
                        sent_att_ok = False
                        _wave_note = ""
                        send_close_timeout = 45.0 if (is_video or file_size_mb > 5) else 25.0

                        for _wave in range(3):
                            if not self._is_attachment_preview_open():
                                sent_att_ok = True
                                print(f"[{time.strftime('%H:%M:%S')}] ✅ ATTACHMENT_SEND: preview already closed (wave {_wave + 1})")
                                break

                            _w_before = _visible_toasts()

                            # A) PRIMARY: Click the preview green Send button inside drawer-middle
                            media_send_btn = self._find_attachment_send_button()
                            if media_send_btn is not None:
                                if _wave == 0:
                                    try:
                                        media_send_btn.click()
                                        print(f"[{time.strftime('%H:%M:%S')}] 🔘 ATTACHMENT_SEND: native click on preview send button (wave {_wave + 1})")
                                    except Exception:
                                        self._js_click(media_send_btn)
                                        print(f"[{time.strftime('%H:%M:%S')}] 🔘 ATTACHMENT_SEND: JS click fallback on preview send button (wave {_wave + 1})")
                                elif _wave == 1:
                                    self._js_click(media_send_btn)
                                    print(f"[{time.strftime('%H:%M:%S')}] 🔘 ATTACHMENT_SEND: JS click on preview send button (wave {_wave + 1})")
                                else:
                                    try:
                                        ActionChains(self.driver).move_to_element(media_send_btn).pause(0.2).click().perform()
                                        print(f"[{time.strftime('%H:%M:%S')}] 🔘 ATTACHMENT_SEND: ActionChains click on preview send button (wave {_wave + 1})")
                                    except Exception:
                                        self._js_click(media_send_btn)

                                _wr = self._wait_preview_gone(_w_before, timeout=send_close_timeout if _wave == 0 else 15.0)
                                if _wr == "closed":
                                    sent_att_ok = True
                                    print(f"[{time.strftime('%H:%M:%S')}] ✅ ATTACHMENT_SEND: preview closed after send button (wave {_wave + 1})")
                                    break
                                if _wr == "toast":
                                    _wave_note = "toast"
                                    print(f"[{time.strftime('%H:%M:%S')}] ❌ ATTACHMENT_SEND: rejected toast after send click (wave {_wave + 1})")
                                    break

                            # B) SECONDARY: Press ENTER only on a verified in-drawer caption box
                            if self._is_attachment_preview_open():
                                _fresh_cap = self._find_preview_caption()
                                if _fresh_cap is not None:
                                    try:
                                        self.driver.execute_script("arguments[0].focus();", _fresh_cap)
                                        time.sleep(0.3)
                                        _fresh_cap.send_keys(Keys.ENTER)
                                        print(f"[{time.strftime('%H:%M:%S')}] 🔑 ATTACHMENT_SEND: ENTER pressed on preview caption (wave {_wave + 1})")
                                        _wr2 = self._wait_preview_gone(_w_before, timeout=15.0)
                                        if _wr2 == "closed":
                                            sent_att_ok = True
                                            print(f"[{time.strftime('%H:%M:%S')}] ✅ ATTACHMENT_SEND: preview closed after ENTER (wave {_wave + 1})")
                                            break
                                        if _wr2 == "toast":
                                            _wave_note = "toast"
                                            break
                                    except Exception as e:
                                        print(f"[{time.strftime('%H:%M:%S')}] ⚠️ ATTACHMENT_SEND: ENTER note: {e}")

                            _wave_note = "stuck"
                            time.sleep(1.0)

                        if not sent_att_ok:
                            self._dismiss_preview_if_open()
                            self.update_daily_stats(False, is_invalid_number=False)
                            print(f"[{time.strftime('%H:%M:%S')}] ❌ ATTACHMENT_SEND_FAILED: {orig_name} ({_wave_note})")
                            if _wave_note == "toast":
                                return False, f"رفض واتساب إرسال المرفق ({orig_name})"
                            return False, f"تعذر إرسال المرفق ({orig_name}) — المعاينة بقيت مفتوحة"

                        # 4) التحقق الفعلي من ظهور رسالة المرفق الصادرة في المحادثة (#main)
                        # مع دعم كامل لدمج 4+ صور/فيديوهات متتالية في ألبوم واحد + الاستعادة عند إعادة التحميل
                        _att_verified = False
                        _att_proof = ""
                        _ver_recovered = False
                        _ver_start = time.time()
                        _ver_deadline = _ver_start + (25.0 if (is_video or file_size_mb > 5) else 15.0)
                        while time.time() < _ver_deadline:
                            _ok_new, _proof_new = self._has_new_outgoing_message(
                                _att_before_snap, expected_filename=orig_name, is_attachment=True
                            )
                            if _ok_new:
                                _att_verified = True
                                _att_proof = _proof_new
                                print(f"[{time.strftime('%H:%M:%S')}] ✅ ATTACHMENT_DELIVERED: '{orig_name}' verified in chat ({_att_proof})")
                                break
                            # إذا اختفى #main أثناء التحقق (أعاد واتساب ويب تحميل الصفحة)، نستعيد المحادثة لنكمل التحقق
                            if _proof_new == "no-main" and not _ver_recovered:
                                _ver_recovered = True
                                print(f"[{time.strftime('%H:%M:%S')}] 🔄 ATTACHMENT_VERIFY: #main disappeared (reload) — recovering chat to verify '{orig_name}'...")
                                self._ensure_chat_open(target_url, clean_phone, _chat_token)
                                _ver_deadline = max(_ver_deadline, time.time() + 12.0)
                                continue
                            # في حال أُغلقت المعاينة بنجاح دون أي تنبيه رفض بعد 6 ثوانٍ وكان المرفق
                            # صورة/فيديو تالياً لوسائط سابقة (انضم لألبوم واتساب مخفي عن conv-msg)
                            if (time.time() - _ver_start) >= 6.0 and not self._is_attachment_preview_open():
                                _after_t = _visible_toasts()
                                if not _after_t and sent_attachments_count >= 2 and (ext in image_exts or ext in video_exts):
                                    _cur_snap = self._snapshot_chat_messages()
                                    if _cur_snap.get("last_sig") != _att_before_snap.get("last_sig") or _cur_snap.get("album_count", 0) > 0:
                                        _att_verified = True
                                        _att_proof = "album-grouped-preview-closed"
                                        print(f"[{time.strftime('%H:%M:%S')}] ✅ ATTACHMENT_DELIVERED: '{orig_name}' grouped into WhatsApp media album")
                                        break
                            time.sleep(0.8)

                        if not _att_verified:
                            self.update_daily_stats(False, is_invalid_number=False)
                            print(f"[{time.strftime('%H:%M:%S')}] ❌ ATTACHMENT_VERIFY_FAILED: '{orig_name}' did not appear in chat")
                            return False, f"لم يظهر المرفق ({orig_name}) في المحادثة بعد الإرسال — أعد المحاولة"

                        # انتظار وجيز لاكتمال رفع البايتات للخادم (مهم للفيديوهات والملفات الكبيرة)
                        self._wait_media_upload_settle(max_wait=15.0 if (is_video or file_size_mb > 3) else 5.0)
                        sent_attachments_count += 1

                    print(f"[{time.strftime('%H:%M:%S')}] ✅ ATTACHMENT_SEND_COMPLETED: Sent text first + {sent_attachments_count}/{len(raw_attachments)} attachments to {clean_phone}")
                    self.update_daily_stats(True, is_invalid_number=False)
                    if message and str(message).strip():
                        return True, f"تم الإرسال بنجاح (الرسالة النصية أولاً + {sent_attachments_count} مرفق)"
                    return True, f"تم الإرسال بنجاح ({sent_attachments_count} مرفق)"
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

                # ب. فحص زيادة عدد الرسائل الصادرة (يدعم واتساب ويب 2026 conv-msg-* والإصدارات السابقة)
                _count_increased = False
                try:
                    _ok_snap, _proof_snap = self._has_new_outgoing_message(_chat_baseline_snap)
                    if _ok_snap:
                        _count_increased = True
                        print(f"[{time.strftime('%H:%M:%S')}] ✅ SEND_CONFIRMED: New outgoing message detected ({_proof_snap})")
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
