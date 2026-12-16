@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0\.."

rem ============================================================
rem  Build AutoDubVN.exe (trinh khoi dong mot file, khong console).
rem  Ket qua duoc chep ra thu muc goc: AutoDubVN.exe
rem ============================================================

set "PY=venv\Scripts\python.exe"
if not exist "%PY%" (
  echo [x] Chua co venv. Chay install.bat truoc.
  pause & exit /b 1
)

"%PY%" -c "import PyInstaller" 2>nul
if errorlevel 1 (
  echo [i] Cai PyInstaller...
  "%PY%" -m pip install "pyinstaller>=6,<7"
  if errorlevel 1 goto :failed
)

echo [i] Dang build AutoDubVN.exe...
"%PY%" -m PyInstaller gui\AutoDubVN.spec --noconfirm --clean --distpath build\dist --workpath build\work
if errorlevel 1 goto :failed

copy /y build\dist\AutoDubVN.exe AutoDubVN.exe >nul
if errorlevel 1 goto :failed
rmdir /s /q build 2>nul

echo.
echo [ok] Xong: %CD%\AutoDubVN.exe  (nhap dup de mo app)
if not "%~1"=="--no-pause" pause
endlocal
exit /b 0

:failed
echo [x] Build that bai. Xem loi o tren.
if not "%~1"=="--no-pause" pause
endlocal
exit /b 1
