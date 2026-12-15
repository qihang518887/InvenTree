@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0" || exit /b 1
set "dc=docker compose -f compose.stockroom.yaml"
if /i "%~1"=="status" goto status
if /i "%~1"=="start" goto start
if /i "%~1"=="stop" goto stop
echo 试剂库房   [1] 启动   [2] 查看状态   [3] 停止   [0] 退出
choice /c 1230 /n /m "请选择（5 秒后自动启动）：" /t 5 /d 1
if errorlevel 4 exit /b 0
if errorlevel 3 goto stop
if errorlevel 2 goto status
if not errorlevel 1 exit /b 1

:start
docker desktop start --timeout 120 || goto failed
%dc% up -d --no-build --wait --wait-timeout 180 || goto failed

:status
%dc% ps -a || goto failed
echo 当前电脑 IPv4 地址：
ipconfig | findstr /i IPv4
curl.exe --noproxy "*" -fsS --max-time 4 -o NUL http://127.0.0.1:8000/api/ || goto failed
echo 本机接口访问正常
goto done

:stop
%dc% stop || goto failed
:done
if "%~1"=="" pause
exit /b 0

:failed
echo 操作未完成，请检查上方错误。
if "%~1"=="" pause
exit /b 1
