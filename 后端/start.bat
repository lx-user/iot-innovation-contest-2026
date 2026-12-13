@echo off
chcp 65001 >nul 2>&1
echo ========================================
echo    水循环监控系统 v4.0 (MQTT版) - 启动
echo ========================================
echo.

echo [1/5] 检查 Python...
python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] 未找到 Python！请先安装 Python 3.8+
    pause
    exit /b 1
)
echo [OK] Python 已安装

echo.
echo [2/5] 检查依赖...
python -c "import flask, flask_socketio, flask_cors, jwt, bcrypt, paho.mqtt.client" >nul 2>&1
if errorlevel 1 (
    echo [INFO] 缺少依赖，正在从离线包安装...
    if exist "wheels" (
        python -m pip install --no-index --find-links wheels -r requirements.txt
        if errorlevel 1 (
            echo [ERROR] 安装失败！请检查 wheels 目录是否完整
            pause
            exit /b 1
        )
        echo [OK] 离线依赖安装完成
    ) else (
        echo [ERROR] 未找到 wheels 目录！
        echo 请确保 wheels 文件夹与本脚本在同一目录
        pause
        exit /b 1
    )
) else (
    echo [OK] 依赖已就绪
)

echo.
echo [3/5] 检查 Mosquitto...
sc query Mosquitto >nul 2>&1
if errorlevel 1 (
    echo [WARN] 未检测到 Mosquitto 服务！
    echo     请先安装并启动 Mosquitto MQTT Broker
    echo     下载: https://mosquitto.org/download/
    echo.
    echo     安装后运行: net start Mosquitto
    echo.
    pause
    exit /b 1
)
echo [OK] Mosquitto 服务已安装

echo.
echo [4/5] 检查数据库...
if not exist "data.db" (
    echo [INFO] 首次运行，将自动创建数据库
)

echo.
echo [5/5] 启动服务器...
echo.
echo ========================================
echo    主页: http://localhost:8080
echo    登录: http://localhost:8080/login
echo    大屏: http://localhost:8080/dashboard
echo    API:  http://localhost:8080/api/system/info
echo    按 Ctrl+C 停止
echo ========================================
echo.
echo    提示: 先运行 test_mqtt.bat 可测试MQTT连接
echo ========================================
echo.

python server.py

pause
