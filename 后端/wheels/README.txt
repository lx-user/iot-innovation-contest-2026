========================================
离线依赖包说明
========================================

本目录包含水循环监控系统所需的全部 Python 依赖包。

使用方法：
--------
1. 确保已安装 Python 3.8+
2. 双击运行上级目录的 start.bat
3. 脚本会自动检测并安装依赖

手动安装：
--------
cd 后端目录
python -m pip install --no-index --find-links wheels -r requirements.txt

包含的包：
--------
- flask              Web框架
- flask-socketio     WebSocket支持
- flask-cors         跨域支持
- pyjwt              JWT认证
- bcrypt             密码加密
- paho-mqtt          MQTT客户端（替代pyserial）
- 及其所有依赖包

注意事项：
--------
1. bcrypt 包为 Windows 64位版本，仅支持64位系统
2. 如需32位版本，请联网执行：
   pip download -d wheels --platform win32 bcrypt

更新依赖：
--------
如需更新包版本，在有网络环境下执行：
pip download -d wheels -r requirements.txt
