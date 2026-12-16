@echo off
setlocal EnableExtensions
cd /d "%~dp0"
chcp 65001 >nul
echo ============================================
echo   DANG NHAP GOOGLE FLOW CHO AUTODUBVN
echo ============================================
echo.
echo  Mo Edge/Chrome voi ho so rieng "browser_profile_flow".
echo  Dang nhap tai khoan Google co goi AI Ultra/Pro, mo Flow 1 lan,
echo  roi DONG HET cua so do truoc khi tao video trong AutoDubVN.
echo.

set "PROFILE=%~dp0browser_profile_flow"
if not exist "%PROFILE%" mkdir "%PROFILE%"

set "BROWSER="
if exist "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" set "BROWSER=%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"
if not defined BROWSER if exist "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" set "BROWSER=%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
if not defined BROWSER if exist "%LocalAppData%\Microsoft\Edge\Application\msedge.exe" set "BROWSER=%LocalAppData%\Microsoft\Edge\Application\msedge.exe"
if not defined BROWSER if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" set "BROWSER=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if not defined BROWSER if exist "%LocalAppData%\Google\Chrome\Application\chrome.exe" set "BROWSER=%LocalAppData%\Google\Chrome\Application\chrome.exe"

if not defined BROWSER (
  echo [LOI] Khong thay Microsoft Edge hoac Google Chrome.
  pause
  exit /b 1
)

echo Dang mo: %BROWSER%
start "" "%BROWSER%" --user-data-dir="%PROFILE%" --start-maximized --new-window "https://flow.google.com/"
echo.
echo Da mo Google Flow. Dang nhap xong thi dong het cua so trinh duyet do.
if not "%~1"=="--no-pause" pause
endlocal
