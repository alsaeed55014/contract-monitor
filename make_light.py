# -*- coding: utf-8 -*-
"""Build light_program.zip containing only runtime files (no .git/sessions/logs/tests/secrets).

Usage:
    python make_light.py                  # light zip for deployment (Streamlit Cloud / sharing)
    python make_light.py --clean          # also delete __pycache__ + chromedriver logs (regenerable)
    python make_light.py --with-local-data     # + local data files (credentials/users/state) - private use only
    python make_light.py --with-session        # + whatsapp_session minus logs/caches (keeps WA login, still large)
"""
import os
import py_compile
import sys
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "light_program.zip")

# Files/dirs required at runtime (verified against config.py / app.py references)
INCLUDE_FILES = [
    "app.py", "main.py", "requirements.txt", "packages.txt",
    ".streamlit/config.toml", "alsaeed.jpg",
    "bengali_data.json", "whatsapp_templates.json", "README.md",
]
INCLUDE_DIRS = ["src", "fonts", "image", "cv_background"]  # __pycache__/*.log filtered below; .txt in image/ excluded
LOCAL_DATA_FILES = [
    "credentials.json", "service_account.json", "users.json",
    "state.json", "ignored_rows.json", "notification_state.json",
]
SESSION_EXCLUDE_NAMES = {  # regenerable Chrome caches/logs inside whatsapp_session
    "chromedriver_attempt1.log", "chromedriver_attempt2.log",
    "ScriptCache", "Cache", "Code Cache", "GrShaderCache", "ShaderCache",
    "BrowserMetrics-spare.pma", "WasmTtsEngine", "OnDeviceHeadSuggestModel",
}


def add_file(zf, rel):
    path = os.path.join(ROOT, rel)
    if os.path.isfile(path):
        zf.write(path, rel.replace(os.sep, "/"))
        return os.path.getsize(path)
    print(f"  ! missing (skipped): {rel}")
    return 0


def add_dir(zf, rel, exclude_names=frozenset()):
    total = 0
    base = os.path.join(ROOT, rel)
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d != "__pycache__" and d not in exclude_names]
        for name in filenames:
            if name.endswith((".pyc", ".log")) or name in exclude_names:
                continue
            if rel == "image" and name.endswith(".txt"):
                continue  # alsaeed_b64.txt: unreferenced base64 dump of alsaeed.jpg
            if rel == "fonts" and name.lower().endswith(".ttf") and \
                    os.path.getsize(os.path.join(dirpath, name)) < 100:
                print(f"  ! broken font skipped (<100 bytes): {name}")
                continue
            path = os.path.join(dirpath, name)
            zf.write(path, os.path.relpath(path, ROOT).replace(os.sep, "/"))
            total += os.path.getsize(path)
    return total


def clean():
    freed = 0
    locked = 0
    for dirpath, dirnames, filenames in os.walk(ROOT):
        parts = os.path.relpath(dirpath, ROOT).split(os.sep)
        if ".git" in parts:
            continue
        for d in list(dirnames):
            if d == "__pycache__":
                p = os.path.join(dirpath, d)
                for dp, _, fns in os.walk(p):
                    for fn in fns:
                        try:
                            fp = os.path.join(dp, fn)
                            freed += os.path.getsize(fp)
                            os.remove(fp)
                        except OSError:
                            locked += 1
                dirnames.remove(d)
        for fn in filenames:
            if fn.startswith("chromedriver_attempt") and fn.endswith(".log") or \
                    fn in ("streamlit_test.log", "whatsapp_debug.log"):
                p = os.path.join(dirpath, fn)
                try:
                    freed += os.path.getsize(p)
                    os.remove(p)
                except OSError:
                    locked += 1
    print(f"Clean: freed {freed / 1024 / 1024:.1f} MB" + (f", skipped {locked} locked file(s) - close Chrome and retry" if locked else ""))


def main():
    args = sys.argv[1:]
    if "--clean" in args:
        clean()

    print("Checking syntax (py_compile)...")
    for target in ["app.py", "main.py"]:
        py_compile.compile(os.path.join(ROOT, target), doraise=True)
    for dirpath, _, filenames in os.walk(os.path.join(ROOT, "src")):
        if "__pycache__" in dirpath:
            continue
        for fn in filenames:
            if fn.endswith(".py"):
                py_compile.compile(os.path.join(dirpath, fn), doraise=True)
    print("  OK - all files compile")

    total_in = 0
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel in INCLUDE_FILES:
            total_in += add_file(zf, rel)
        for rel in INCLUDE_DIRS:
            total_in += add_dir(zf, rel)
        if "--with-local-data" in args:
            for rel in LOCAL_DATA_FILES:
                total_in += add_file(zf, rel)
        if "--with-session" in args:
            total_in += add_dir(zf, "whatsapp_session", SESSION_EXCLUDE_NAMES)

    zip_mb = os.path.getsize(OUT) / 1024 / 1024
    print(f"\nDone: light_program.zip = {zip_mb:.2f} MB (uncompressed inputs {total_in / 1024 / 1024:.2f} MB)")
    print("Excluded by design: .git, whatsapp_session (unless --with-session), __pycache__, *.log,")
    print("test_* files, archive_legacy/, legacy_attendance_php/, secrets/state (unless --with-local-data).")


if __name__ == "__main__":
    main()
