@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo [1/2] 安装打包依赖 (pyinstaller / pywebview / pystray / pillow / httpx / imageio-ffmpeg)...
python -m pip install -q --upgrade httpx imageio-ffmpeg pywebview pyinstaller pystray pillow
if errorlevel 1 (
    echo 依赖安装失败，请检查 Python 和网络环境。
    pause
    exit /b 1
)
echo [2/2] 开始构建独立可执行程序 dist\PureDy.exe ...
python -m PyInstaller --noconfirm --clean puredy.spec
if errorlevel 1 (
    echo 构建失败。
    pause
    exit /b 1
)
echo.
echo 构建成功！独立程序路径: %~dp0dist\PureDy.exe
pause
