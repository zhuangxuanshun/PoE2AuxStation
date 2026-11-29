@echo off
REM ===================================================================
REM  PoE2 国际服全能辅助台 —— Windows 一键打包脚本
REM  双击本文件即可打包出 dist\PoE2AuxStation\PoE2AuxStation.exe
REM ===================================================================
setlocal enabledelayedexpansion
cd /d "%~dp0"

REM Windows 控制台默认 GBK，中文输出会乱码/报错，强制 UTF-8
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

echo ==========================================
echo   PoE2 国际服全能辅助台 - Windows 打包
echo ==========================================
echo.

REM ---- 1. 检查 Python ----
where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] 找不到 python，请先安装 Python 3.12 并勾选 "Add to PATH"
    echo         下载地址：https://www.python.org/downloads/
    pause
    exit /b 1
)

for /f "tokens=2" %%v in ('python --version 2^>^&1') do set PYVER=%%v
echo [1/5] Python 版本: !PYVER!
python -c "import sys; sys.exit(0 if sys.version_info>=(3,12) else 1)"
if errorlevel 1 (
    echo [ERROR] 需要 Python 3.12 或更高版本
    pause
    exit /b 1
)

REM ---- 2. 创建虚拟环境 ----
echo.
echo [2/5] 准备虚拟环境 .venv ...
if not exist ".venv" (
    python -m venv .venv
)
call .venv\Scripts\activate.bat

REM ---- 3. 安装依赖 ----
echo.
echo [3/5] 安装依赖（首次约需 1-3 分钟）...
python -m pip install --upgrade pip --quiet
python -m pip install -r requirements.txt --quiet
if errorlevel 1 (
    echo [ERROR] 依赖安装失败，请检查网络
    pause
    exit /b 1
)

REM ---- 4. 打包 ----
echo.
echo [4/5] 打包中（约 1-2 分钟）...
python scripts\build_exe.py --clean --no-upx
if errorlevel 1 (
    echo.
    echo [ERROR] 打包失败，请把上面的日志发出来。
    pause
    exit /b 1
)

REM ---- 5. 自检 ----
echo.
echo [5/5] 对打包好的 exe 跑自检 ...
dist\PoE2AuxStation\PoE2AuxStation.exe --check
set CHECKCODE=%errorlevel%

echo.
if exist "dist\PoE2AuxStation\data\logs\selfcheck.txt" (
    echo ---- 自检报告 ----
    type "dist\PoE2AuxStation\data\logs\selfcheck.txt"
    echo -----------------
)

echo.
if "%CHECKCODE%"=="0" (
    echo [OK] 自检通过！
    echo.
    echo 产物位置：
    echo   %cd%\dist\PoE2AuxStation\
    echo.
    echo 把整个 PoE2AuxStation 文件夹压缩成 zip，
    echo 拷到目标 Windows 机器上解压，双击 PoE2AuxStation.exe 即可运行。
) else (
    echo [WARN] 自检有失败项（退出码 %CHECKCODE%），请查看上面的报告。
)
echo.
pause
endlocal
