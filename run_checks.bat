@echo off
setlocal
cd /d "%~dp0"
venv\Scripts\python.exe -B -X utf8 -m pytest -q tests -o faulthandler_timeout=30 --basetemp=_tmp\pytest
if errorlevel 1 exit /b %errorlevel%
for %%T in (tests\test_*.cjs) do (
  node "%%T"
  if errorlevel 1 exit /b 1
)
exit /b 0
