@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo [1/3] 安装依赖...
python -m pip install -r requirements.txt
if errorlevel 1 goto :fail

echo [2/3] 打包 exe（单文件，首次打包较慢，请耐心等待）...
python -m PyInstaller --noconfirm --clean --onefile --noconsole --windowed --name ChameleonOverlay main.py
if errorlevel 1 goto :fail

echo [3/3] 复制 config.ini 到 dist...
copy /y "config.ini" "dist\config.ini" >nul

echo.
echo 打包完成：dist\ChameleonOverlay.exe
echo 交付时把 ChameleonOverlay.exe 和 config.ini 放在同一个文件夹即可。
pause
exit /b 0

:fail
echo.
echo 打包失败，请检查上面的报错信息。
pause
exit /b 1
