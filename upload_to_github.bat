@echo off
setlocal enabledelayedexpansion

:: ================================================================
::  سكربت رفع الملفات المعدلة إلى GitHub
::  الملف: upload_to_github.bat
::  المسار: C:\app\upload_to_github.bat
:: ================================================================

title رفع الملفات إلى GitHub - نظام السعيد الوزان
color 0A

echo.
echo ================================================================
echo   بدء عملية رفع الملفات إلى GitHub
echo ================================================================
echo.

:: التحقق من وجود Git
where git >nul 2>&1
if %errorlevel% neq 0 (
    echo [خطأ] لم يتم العثور على Git على هذا الجهاز.
    echo   يرجى تثبيت Git من: https://git-scm.com/
    echo.
    pause
    exit /b 1
)

:: الانتقال إلى مجلد البرنامج
cd /d "%~dp0"

:: التحقق من أننا في مجلد Git
if not exist ".git" (
    echo [خطأ] هذا المجلد ليس مستودع Git.
    echo   يرجى تهيئة المجلد أولاً أو clone من GitHub.
    echo.
    pause
    exit /b 1
)

echo [معلومات] تم العثور على Git ومستودع Git الحالي.
echo.

:: عرض حالة الملفات الحالية (الملفات المعدلة والجديدة)
echo [معلومات] فحص حالة الملفات...
git status --short

echo.
echo ================================================================
echo   تحذير: الملفات التالية لا يجب رفعها أبداً (حساسة):
echo   - users.json, login_history.json, whatsapp_history*.json
echo   - credentials.json, service_account.json
echo   - node_modules/, whatsapp_session/, __pycache__/
echo   - .env, *.key, *.pem, *.p12
echo ================================================================
echo.

:: التحقق من وجود ملفات حساسة في التغييرات قبل الرفع
echo [معلومات] فحص الملفات الحساسة في التغييرات...
set "SENSITIVE_FOUND=0"
git status --short | findstr /i "users.json login_history.json whatsapp_history credentials.json service_account.json .env *.key *.pem *.p12" >nul 2>&1
if %errorlevel% equ 0 (
    echo [تحذير] تم العثور على ملفات حساسة في التغييرات!
    git status --short | findstr /i "users.json login_history.json whatsapp_history credentials.json service_account.json .env *.key *.pem *.p12"
    set "SENSITIVE_FOUND=1"
)

:: فحص المجلدات الحساسة
git status --short | findstr /i "node_modules whatsapp_session __pycache__" >nul 2>&1
if %errorlevel% equ 0 (
    echo [تحذير] تم العثور على مجلدات حساسة في التغييرات!
    git status --short | findstr /i "node_modules whatsapp_session __pycache__"
    set "SENSITIVE_FOUND=1"
)

if "%SENSITIVE_FOUND%"=="1" (
    echo.
    echo [خطأ] تم اكتشاف ملفات أو مجلدات حساسة في التغييرات.
    echo   يرجى إزالة هذه الملفات من Areaステージ أو استعادتها قبل المتابعة.
    echo   أمثلة:
    echo     git restore users.json
    echo     git rm -r --cached node_modules
    echo.
    pause
    exit /b 1
)

echo [معلومات] لا توجد ملفات حساسة في التغييرات. متابعة...
echo.

:: السؤال عن رسالة commit
set /p commit_msg="أدخل رسالة commit (أو اضغط Enter للاستخدام الافتراضي): "
if "%commit_msg%"=="" set commit_msg="تعديل: تحديث الملفات وتحسين الأداء"

echo.
echo [معلومات] إضافة الملفات إلى منطقة الاستعداد (Staging Area)...
git add .

echo.
echo [م informações] عرض الملفات التي ستُرفع:
git diff --cached --name-only

echo.
echo [معلومات] إنشاء Commit...
git commit -m "%commit_msg%"

if %errorlevel% neq 0 (
    echo [تحذير] لم يتم إنشاء Commit (قد لا توجد تغييرات جديدة).
) else (
    echo [نجاح] تم إنشاء Commit بنجاح.
    echo.
    echo [معلومات] رفع التغييرات إلى GitHub...
    git push

    if %errorlevel% equ 0 (
        echo.
        echo ================================================================
        echo   [تم بنجاح] تم رفع جميع الملفات المعدلة إلى GitHub!
        echo ================================================================
    ) else (
        echo.
        echo [خطأ] فشل في الرفع إلى GitHub.
        echo   تأكد من أن لديك صلاحيات الكتابة للمستودع.
        echo   وحاول تسجيل الدخول مرة أخرى باستخدام: git config --global credential.helper cache
    )
)

echo.
echo اكتمل العملية.
pause
endlocal