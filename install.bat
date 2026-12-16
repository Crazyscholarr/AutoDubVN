@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
echo ============================================
echo   AutoDubVN - Cai dat (Windows + RTX 3060)
echo ============================================
echo.
echo  Luu y: dung "python -m pip" (khong dung pip.exe) de tranh bi
echo  Device Guard/WDAC cua to chuc chan.
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo [x] Chua co Python. Cai Python 3.10/3.11 tu python.org roi chay lai.
  pause & exit /b 1
)

echo [1/6] Tao moi truong ao (venv)...
if not exist venv\Scripts\activate.bat python -m venv venv
if errorlevel 1 goto :failed
call venv\Scripts\activate.bat
python -m pip install --upgrade pip wheel
if errorlevel 1 goto :failed

echo.
echo [2/6] Cai nhom goi NHE (chuong trinh chay duoc ngay ca khi buoc GPU loi)...
python -m pip install pyyaml edge-tts requests yt-dlp playwright
if errorlevel 1 (
  echo [x] Cai goi nhe that bai - kiem tra mang roi chay lai.
  pause & exit /b 1
)

echo.
echo [3/6] Kiem tra PyTorch CUDA cho RTX 3060...
python -c "import torch, torchaudio; from packaging.version import Version; assert Version(torch.__version__.split('+')[0]) >= Version('2.5'); assert torch.cuda.is_available(); torch.zeros(1, device='cuda').add_(1).cpu(); print('[ok]', torch.cuda.get_device_name(0))" 2>nul
if not errorlevel 1 goto :cuda_ready
echo [i] Cai PyTorch CUDA 12.1 khi chua co runtime GPU hoat dong...
python -m pip install --upgrade "torch==2.5.1+cu121" "torchaudio==2.5.1+cu121" --index-url https://download.pytorch.org/whl/cu121
if errorlevel 1 echo [!] Torch cai loi - co the cai lai sau. Cac phan khac van chay.
:cuda_ready

echo.
echo [4/6] Cai day du Qwen3, can thoi gian, OCR va cac thu vien ung dung...
python -m pip install -r requirements.txt
if errorlevel 1 goto :failed
if not exist config.yaml copy /y config.example.yaml config.yaml >nul

echo.
echo [5/6] Kiem tra ffmpeg...
where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo [!] CHUA co ffmpeg trong PATH. Tai tai https://www.gyan.dev/ffmpeg/builds/
  echo     giai nen roi them thu muc bin vao Bien moi truong PATH.
) else (
  echo [ok] Da co ffmpeg.
)

echo.
echo [6/6] Cai thu vien APP DESKTOP (cua so rieng)...
python -m pip install -r gui\requirements-gui.txt
if errorlevel 1 goto :failed
python -m pip check
if errorlevel 1 goto :failed
python -c "import torch; from transformers import Qwen3ASRForConditionalGeneration, Qwen3ASRForTokenClassification; print('ASR GPU:', torch.cuda.is_available()); print('Qwen3 / ForcedAligner: OK')"
if errorlevel 1 goto :failed

echo.
echo ============================================
echo  XONG. Dich mac dinh dung tai khoan Gemini Pro qua Edge (khong can API key).
echo.
echo   Chay APP DESKTOP :  run_gui.bat     ^<-- khuyen dung
echo   Chay dong lenh   :  run.bat
echo ============================================
pause
exit /b 0

:failed
echo.
echo [x] Cai dat chua hoan tat. Xem loi o tren va chay lai install.bat.
pause
exit /b 1
