@echo off
cd /d "%~dp0"
title 牛牛心流

set "URL=http://127.0.0.1:8000"
set "PY=C:\Users\Administrator\AppData\Local\Programs\Python\Python312\python.exe"
if not exist "%PY%" set "PY=python"

netstat -ano | findstr ":8000" | findstr "LISTENING" >nul 2>nul
if %errorlevel%==0 goto openpage

echo 正在启动服务，请稍等...
start "牛牛心流服务" /min "%PY%" "%~dp0app.py"

set "N=0"
:wait
if %N% geq 45 goto fail
set /a N+=1
ping -n 2 127.0.0.1 >nul
netstat -ano | findstr ":8000" | findstr "LISTENING" >nul 2>nul
if %errorlevel%==0 goto openpage
goto wait

:fail
echo.
echo [失败] 服务没有启动起来，页面打不开。
echo 请把当前目录下 app.py 拖到 python.exe 上运行，看报什么错。
pause
exit /b 1

:openpage
echo 启动成功，正在打开页面 %URL%
start "" "%URL%"
exit /b 0