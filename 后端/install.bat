@echo off
chcp 65001 >nul 2>&1
echo ========================================
echo    离线依赖安装工具
echo ========================================
echo.

echo [1/2] 检查 Python...
python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] 未找到 Python！请先安装 Python 3.8+
    echo 下载地址: https://www.python.org/downloads/
    pause
    exit /b 1
)
python --version
echo.

echo [2/2] 安装依赖...
if not exist "wheels" (
    echo [ERROR] 未找到 wheels 目录！
    echo 请确保 wheels 文件夹与本脚本在同一目录
    pause
    exit /b 1
)

python -m pip install --no-index --find-links wheels -r requirements.txt
if errorlevel 1 (
    echo.
    echo [ERROR] 安装失败！
    echo 可能原因：
    echo   1. Python 版本过低（需要 3.8+）
    echo   2. wheels 目录文件损坏
    echo   3. 系统架构不匹配（当前 wheels 仅支持 64 位 Windows）
    pause
    exit /b 1
)

echo.
echo ========================================
echo    [OK] 依赖安装完成！
echo    现在可以运行 start.bat 启动系统
echo ========================================
pause
