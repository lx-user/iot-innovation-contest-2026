"""
水循环监控系统 - 比赛版后端（全功能升级版）
包含：JWT认证、多设备管理、WebSocket实时推送、数据分析

========== 架构总览 ==========
本文件是整个后端的入口和核心，负责：
1. 启动 Flask Web 服务器 + WebSocket(SocketIO)
2. 启动 MQTT 客户端，通过 Mosquitto Broker 与 ESP8266 通信
3. 提供 RESTful API 给 Web 前端和 React Native APP 调用
4. 实时数据推送：MQTT → 后端处理 → WebSocket → 前端页面

========== 数据流向 ==========
传感器 → STM32 → ESP8266(WiFi) → Mosquitto Broker → 本后端 → Web/APP

========== 模块依赖 ==========
- models.py    : SQLite 数据库操作（用户、设备、传感器数据、报警配置）
- auth.py      : JWT 认证（注册、登录、token刷新）
- mqtt_manager.py : MQTT 设备管理（连接Broker、收发消息、设备状态）

========== API 路由总览 ==========
认证相关（auth.py）:
  POST /api/auth/register  - 用户注册
  POST /api/auth/login     - 用户登录（返回 access_token + refresh_token）
  POST /api/auth/refresh   - 刷新 token
  GET  /api/auth/me        - 获取当前用户信息

设备管理:
  GET    /api/devices           - 获取当前用户的设备列表
  POST   /api/devices           - 创建新设备
  GET    /api/devices/<id>      - 获取单个设备详情
  PUT    /api/devices/<id>      - 更新设备信息
  DELETE /api/devices/<id>      - 删除设备
  POST   /api/devices/<id>/connect    - 注册设备到MQTT
  POST   /api/devices/<id>/disconnect - 从MQTT移除设备

传感器数据:
  POST /api/devices/<id>/data        - 上传单条传感器数据
  GET  /api/devices/<id>/data        - 查询历史数据（支持分页和时间范围）
  POST /api/devices/<id>/data/batch  - 批量上传数据（最多1000条）
  GET  /api/data                     - 兼容旧版：获取第一个设备的最新数据

设备控制:
  POST /api/devices/<id>/control - 发送控制命令（水泵/加热器/模式切换等）

报警配置:
  GET  /api/devices/<id>/alarm/config  - 获取报警阈值
  POST /api/devices/<id>/alarm/config  - 更新报警阈值

统计与报表:
  GET /api/devices/<id>/stats          - 统计信息（均值/最大/最小）
  GET /api/devices/<id>/export         - 导出CSV
  GET /api/devices/<id>/reports/daily  - 日报
  GET /api/devices/<id>/reports/summary - 汇总报表

智能判定:
  GET  /api/judge/config       - 获取判定服务配置
  POST /api/judge/config       - 更新判定服务配置
  POST /api/judge/submit       - 手动上报数据到判定服务
  GET  /api/judge/history      - 获取上报历史
  POST /api/judge/toggle       - 开关自动上报
  GET/POST /api/judge/thresholds - 判定阈值（写判定服务 thresholds.json, 单一真源）

WebSocket 事件:
  'sensor_update' - 服务端主动推送传感器数据到前端
"""

import os

# 加载config.env配置文件（优先级低于系统环境变量）
def load_env_file(filepath):
    if not os.path.exists(filepath):
        return
    with open(filepath, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            if '=' in line:
                key, value = line.split('=', 1)
                key, value = key.strip(), value.strip()
                if key not in os.environ:  # 不覆盖系统环境变量
                    os.environ[key] = value

load_env_file(os.path.join(os.path.dirname(__file__), 'config.env'))

from flask import Flask, jsonify, request, render_template, Response, g
from flask_socketio import SocketIO, emit
from flask_cors import CORS
from werkzeug.exceptions import HTTPException
import threading
import queue
import time
import math
import csv
import io
import sqlite3
from datetime import datetime, timedelta

# 导入自定义模块
import models   # 需要 models 模块名本身(用 models.DB_PATH 等), 仅 from import 不会绑定模块名
from models import (
    init_db, save_sensor_data, get_sensor_data, get_latest_data,
    get_stats, get_devices, get_device, create_device, update_device,
    delete_device, get_alarm_config, update_alarm_config, archive_old_data,
    get_db_size, save_judge_record, get_judge_records,
    save_alarm_history, get_alarm_history, resolve_alarm_history,
    resolve_stale_alarm_history,
    get_setting, set_setting
)
from auth import register_routes as register_auth_routes, jwt_required
from mqtt_manager import MqttManager

app = Flask(__name__, static_folder='static')
app.config['TEMPLATES_AUTO_RELOAD'] = True
CORS(app)


@app.after_request
def add_no_cache_for_html(resp):
    """HTML 响应不缓存，前端改动刷新即生效；静态资源靠 ?v= 版本号控制。"""
    try:
        if resp.mimetype == 'text/html':
            resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
            resp.headers['Pragma'] = 'no-cache'
            resp.headers['Expires'] = '0'
    except Exception:
        pass
    return resp


socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading')

# 全局MQTT管理器 — 整个系统只有一个实例，负责与 Mosquitto Broker 通信
# 启动后自动连接 Broker，订阅 water/sensor 和 water/status 主题
mqtt_manager = MqttManager()

# 设备报警状态缓存（线程安全）
# 结构: {device_id: {'temp_high': True/False, 'temp_low': True/False, ...}}
# 用于滞回防抖：报警触发后，值必须回落到"阈值±死区"才解除
alarm_cache = {}
alarm_lock = threading.Lock()

# 数据队列：MQTT 回调线程只入队，主循环出队处理（解耦线程安全）
data_queue = queue.Queue(maxsize=500)


# ==================== 物理量转换 ====================

# 物理量约束：STM32 已按商家公式直接输出 kPa，后端不再进行 ADC 换算。
TEMP_MIN = -50.0
TEMP_MAX = 150.0
PRESSURE_MIN = 0.0
PRESSURE_MAX = 20.7
FLOW_MIN = 0.0

def adc_to_kpa(value):
    """STM32 已输出 kPa，此处仅校验透传；故障哨兵 -1 原样透传。"""
    try:
        kpa = float(value)
        if kpa == -1.0:
            return -1.0
        if kpa < 0:
            return 0.0
        return round(kpa, 1)
    except (TypeError, ValueError):
        return 0.0


def normalize_sensor_data(data):
    """校验并归一化一帧传感器数据（兼容全名/短字段），过滤非法值。"""
    if not isinstance(data, dict):
        raise ValueError('传感器数据必须是 JSON 对象')

    def number(*keys, default=None):
        value = next((data.get(key) for key in keys if data.get(key) is not None), default)
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise ValueError(f'字段 {keys[0]} 必须是数值')
        if not math.isfinite(value):
            raise ValueError(f'字段 {keys[0]} 不能是 NaN 或无穷值')
        return value

    temp_in = number('temperature_in', 'temp_in', 'temperature')
    temp_out = number('temperature_out', 'temp_out', 'temperature')
    pressure = number('pressure')
    flow = number('flow')
    if not TEMP_MIN <= temp_in <= TEMP_MAX or not TEMP_MIN <= temp_out <= TEMP_MAX:
        raise ValueError(f'温度必须在 {TEMP_MIN}~{TEMP_MAX} °C')
    if not PRESSURE_MIN <= pressure <= PRESSURE_MAX:
        raise ValueError(f'压力必须在 {PRESSURE_MIN}~{PRESSURE_MAX} kPa')
    if flow < FLOW_MIN:
        raise ValueError('流量不能为负数')

    def binary(*keys):
        value = next((data.get(key) for key in keys if key in data), 0)
        if isinstance(value, str):
            return 1 if value.strip().lower() in ('1', 'true', 'on') else 0
        return 1 if value else 0

    result = dict(data)
    result.update({
        'temperature_in': temp_in,
        'temperature_out': temp_out,
        'temperature': round((temp_in + temp_out) / 2, 2),
        'pressure': round(pressure, 3),
        'flow': round(flow, 3),
        'event': str(data.get('event') or '正常'),
        'mode': str(data.get('mode') or '手动'),
        'pump1': binary('pump1', 'pump'),
        'pump1_speed': result.get('pump1_speed', 100 if binary('pump1') else 0),
        'pump2': binary('pump2'),
        'pump2_speed': result.get('pump2_speed', 100 if binary('pump2') else 0),
        'heater': binary('heater', 'relay'),
        'timestamp': str(data.get('timestamp') or datetime.now().strftime('%Y-%m-%d %H:%M:%S')),
    })
    return result


# ==================== 辅助函数 ====================

# 报警配置缓存: {device_id: (ts, cfg)}
_alarm_cfg_cache = {}


def get_alarm_config_cached(device_id, ttl=5.0):
    """读取报警配置(带缓存, ttl内不重复查库)"""
    ent = _alarm_cfg_cache.get(device_id)
    if ent and time.time() - ent[0] < ttl:
        return ent[1]
    cfg = get_alarm_config(device_id)
    _alarm_cfg_cache[device_id] = (time.time(), cfg)
    return cfg


def invalidate_alarm_config_cache(device_id):
    """报警配置更新后清缓存"""
    _alarm_cfg_cache.pop(device_id, None)


def get_live_device_status(device_id):
    """合并数据库状态和MQTT运行状态，供前端展示。"""
    dev = mqtt_manager.get_device(device_id)
    if not dev:
        return {
            'connected': False,
            'serial_running': False,
            'latest_data': None,
            'data_status': 'no_data',
            'last_seen': None,
        }
    data_status = 'online' if dev.connected and dev.latest_data else ('offline' if dev.last_seen else 'no_data')
    latest = None
    if dev.latest_data:
        latest = dict(dev.latest_data)
        latest['pressure'] = adc_to_kpa(latest.get('pressure', 0))
    return {
        'connected': bool(dev.connected),
        'serial_running': bool(dev.connected),
        'latest_data': latest,
        'data_status': data_status,
        'last_seen': datetime.fromtimestamp(dev.last_seen).isoformat(timespec='seconds') if dev.last_seen else None,
    }


def enrich_device(device):
    """给设备记录追加实时连接状态。"""
    if not device:
        return None
    enriched = dict(device)
    enriched.update(get_live_device_status(device['id']))
    return enriched


def get_owned_device(device_id):
    """按当前登录用户校验设备归属。"""
    device = get_device(device_id)
    if not device:
        return None, wrap_response(message='设备不存在', success=False, status=404)
    if device.get('user_id') not in (None, g.user_id):
        return None, wrap_response(message='无权访问该设备', success=False, status=403)
    return device, None


def connect_mqtt_device(device_id):
    """注册设备到MQTT管理器。"""
    return mqtt_manager.add_device(device_id, on_data=on_device_data)


def connect_saved_devices():
    """服务启动时注册所有设备到MQTT管理器。"""
    connected = 0
    for device in get_devices():
        connect_mqtt_device(device['id'])
        connected += 1
    return connected


# 报警滞回死区（防止报警横幅在阈值附近反复闪烁）
ALARM_HYSTERESIS_TEMP = 1.0      # 温度死区 ±1°C
ALARM_HYSTERESIS_PRESSURE = 1.5  # 压力死区 ±1.5 kPa（量程0~20.7 Kpa，死区约7%）
ALARM_HYSTERESIS_FLOW = 0.02     # 流量死区 ±0.02 L/min
# 报警解除阈值 = flow_low + 死区
#   本机实测 100% 挡 0.40、50% 挡 0.09 L/min。若死区仍取旧的 0.2，那么
#   flow_low=0.05 时需涨到 0.25 才解除 ⇒ 50% 挡（0.09）永远解除不了，报警常亮。
#   取 0.02 ≈ 2 个脉冲 (1/98=0.0102)，既能扛读数抖动又不卡死。

def check_alarm(device_id, data):
    """检查是否触发报警（带滞回防抖，温度按水槽分别判断）

    水槽01 (进水温度 temp_in) → temp_high_1 / temp_low_1
    水槽02 (出水温度 temp_out) → temp_high_2 / temp_low_2

    滞回逻辑：
    - 报警触发：值超过阈值
    - 报警解除：值回落到阈值 ± 死区 以下
    - 中间区域：保持上一报警状态，不反复切换
    """
    try:
        config = get_alarm_config_cached(device_id)
        def _safe_temp(key, fallback=None):
            v = data.get(key)
            if v is not None and v != '':
                return float(v)
            if fallback is not None:
                return float(fallback)
            return 0.0
        temp_in  = _safe_temp('temperature_in', data.get('temperature'))
        temp_out = _safe_temp('temperature_out', data.get('temperature'))
        flow     = float(data.get('flow') or 0)
        pressure = float(data.get('pressure') or 0)

        temp_high_th = float(config.get('temp_high', 47))
        temp_low_th = float(config.get('temp_low', 43))
        temp_safe_high_th = float(config.get('temp_safe_high', 50))
        pressure_high_th = float(config.get('pressure_high', 15))
        flow_low_th = float(config.get('flow_low', 0.05))

        with alarm_lock:
            previous_alarm = dict(alarm_cache.get(device_id, {}))
        prev = previous_alarm

        # 水槽01 温度过高 (进水温度)
        th1 = prev.get('temp_high_1', False)
        if temp_in > temp_high_th:
            th1 = True
        elif temp_in < temp_high_th - ALARM_HYSTERESIS_TEMP:
            th1 = False

        # 水槽02 温度过高 (出水温度)
        th2 = prev.get('temp_high_2', False)
        if temp_out > temp_high_th:
            th2 = True
        elif temp_out < temp_high_th - ALARM_HYSTERESIS_TEMP:
            th2 = False

        # 水槽01 温度过低 (进水温度)
        tl1 = prev.get('temp_low_1', False)
        if temp_in < temp_low_th:
            tl1 = True
        elif temp_in > temp_low_th + ALARM_HYSTERESIS_TEMP:
            tl1 = False

        # 水槽02 温度过低 (出水温度)
        tl2 = prev.get('temp_low_2', False)
        if temp_out < temp_low_th:
            tl2 = True
        elif temp_out > temp_low_th + ALARM_HYSTERESIS_TEMP:
            tl2 = False

        # 压力过高
        pressure_alarm = prev.get('pressure_high', False)
        if pressure > pressure_high_th:
            pressure_alarm = True
        elif pressure < pressure_high_th - ALARM_HYSTERESIS_PRESSURE:
            pressure_alarm = False

        # 流量过低（阈值≤0 或泵2停转视为正常）
        pump2_running = bool(data.get('pump2'))
        flow_alarm = prev.get('flow_low', False)
        if flow_low_th <= 0 or not pump2_running:
            flow_alarm = False
        elif flow < flow_low_th:
            flow_alarm = True
        elif flow > flow_low_th + ALARM_HYSTERESIS_FLOW:
            flow_alarm = False

        # 超温保护 (温度超过安全上限, 独立于闭环控制上限)
        t_max = max(temp_in, temp_out)
        overtemp = prev.get('temp_safe_high', False)
        if temp_safe_high_th <= 0:
            overtemp = False
        elif t_max > temp_safe_high_th:
            overtemp = True
        elif t_max < temp_safe_high_th - ALARM_HYSTERESIS_TEMP:
            overtemp = False

        alarm = {
            'temp_high_1': th1,     # 水槽01 温度过高
            'temp_high_2': th2,     # 水槽02 温度过高
            'temp_low_1': tl1,      # 水槽01 温度过低
            'temp_low_2': tl2,      # 水槽02 温度过低
            'pressure_high': pressure_alarm,
            'flow_low': flow_alarm,
            'temp_safe_high': overtemp,   # 超温 (安全上限)
            # 兼容旧前端: 合并水槽报警
            'temp_high': th1 or th2,
            'temp_low': tl1 or tl2,
        }

        with alarm_lock:
            alarm_cache[device_id] = alarm

        # 报警历史：上升沿记"触发"、下降沿记"解除"；持续期间不重复写（防刷屏）
        for alarm_type, current_state, threshold, alarm_val in [
            ('temp_high_1', th1, temp_high_th, temp_in),
            ('temp_high_2', th2, temp_high_th, temp_out),
            ('temp_low_1', tl1, temp_low_th, temp_in),
            ('temp_low_2', tl2, temp_low_th, temp_out),
            ('pressure_high', pressure_alarm, pressure_high_th, pressure),
            ('flow_low', flow_alarm, flow_low_th, flow),
            ('temp_safe_high', overtemp, temp_safe_high_th, t_max),
        ]:
            was_active = previous_alarm.get(alarm_type, False)
            if current_state and not was_active:
                try:
                    save_alarm_history(device_id, alarm_type,
                                      float(alarm_val),
                                      float(threshold))
                except Exception:
                    pass
            elif was_active and not current_state:
                try:
                    resolve_alarm_history(device_id, alarm_type)
                except Exception:
                    pass

        return alarm
    except (TypeError, ValueError, KeyError) as e:
        print(f"[WARN] 报警检查异常 (device {device_id}): {e}")
        with alarm_lock:
            return alarm_cache.get(device_id, {})


def on_device_data(device_id, data):
    """设备数据回调（MQTT 线程）：仅入队，主循环出队处理，避免跨线程操作 DB/WS。"""
    on_device_data.drops = getattr(on_device_data, 'drops', 0)
    try:
        data_queue.put_nowait((device_id, data))
    except queue.Full:
        # 队列满丢弃并计数
        on_device_data.drops += 1
        now_t = int(time.time())
        if now_t != getattr(on_device_data, '_last_drop_log', 0):
            on_device_data._last_drop_log = now_t
            print(f"[WARN] data_queue 已满, 丢弃 {on_device_data.drops} 帧 (最近1分钟)")


def process_data_queue():
    """在 SocketIO 后台任务中消费数据队列 — 这是数据处理的"主循环"

    执行流程（每条数据）：
    1. 从队列取出原始数据
    2. 校验 STM32 已输出的 kPa 物理量
    3. 保存到 SQLite 数据库
    4. 检查是否触发报警（带滞回防抖）
    5. 通过 WebSocket 实时推送到前端页面

    这个函数在 SocketIO 后台线程中运行，与 Flask 主线程共享 SocketIO 实例。
    """
    while True:
        try:
            device_id, data = data_queue.get(timeout=1)
        except queue.Empty:
            continue

        try:
            # 复制一份再校验，不改原始引用
            data = normalize_sensor_data(dict(data))

            # 保存到数据库（pressure 已是 kPa）
            save_sensor_data(device_id, data['temperature'], data['flow'],
                             data['pressure'], data.get('event', '正常'), data.get('mode', '手动'),
                             data.get('temperature_in'), data.get('temperature_out'))

            # 检查报警
            alarm = check_alarm(device_id, data)
            runtime_device = mqtt_manager.get_device(device_id)
            last_seen = (datetime.fromtimestamp(runtime_device.last_seen)
                          .isoformat(timespec='seconds')
                          if runtime_device and runtime_device.last_seen else None)
            data['data_status'] = 'online'
            data['last_seen'] = last_seen

            # 通过 WebSocket 实时推送（pressure 已是 kPa）
            socketio.emit('sensor_update', {
                'device_id': device_id,
                'data': data,
                'alarm': alarm,
                'connected': True,
                'data_status': 'online',
                'last_seen': last_seen
            })
        except Exception as e:
            print(f"[ERROR] 数据处理失败: {e}")


def on_device_status_change(device_id, status, last_seen=0):
    """设备上线/离线 → WebSocket 推 device_status（串口断开后无帧，靠本事件判离线）。"""
    try:
        socketio.emit('device_status', {
            'device_id': device_id,
            'data_status': status,          # 'online' / 'offline'
            'last_seen': (datetime.fromtimestamp(last_seen).isoformat(timespec='seconds')
                          if last_seen else None),
        })
    except Exception as exc:
        print(f"[WARN] 推送设备状态失败: {exc}")


mqtt_manager.add_status_listener(on_device_status_change)


def wrap_response(data=None, message='操作成功', success=True, status=200):
    """统一响应格式"""
    resp = {'success': success, 'message': message}
    if data is not None:
        resp['data'] = data
    return jsonify(resp), status


# ==================== 全局异常处理 ====================

@app.errorhandler(Exception)
def handle_exception(e):
    """全局异常捕获，返回统一 JSON 格式"""
    if isinstance(e, HTTPException):
        return wrap_response(message=e.description, success=False, status=e.code)
    return wrap_response(message=f'服务器内部错误: {str(e)}', success=False, status=500)


# ==================== 页面路由 ====================

@app.route('/')
def index():
    return render_template('index.html')


@app.route('/login')
def login_page():
    return render_template('login.html')


@app.route('/dashboard')
def dashboard_page():
    return render_template('dashboard.html')


# ==================== 设备管理 API ====================

@app.route('/api/devices', methods=['GET'])
@jwt_required
def api_get_devices():
    devices = [enrich_device(device) for device in get_devices(g.user_id)]
    return wrap_response(devices)


@app.route('/api/devices', methods=['POST'])
@jwt_required
def api_create_device():
    data = request.get_json(silent=True)
    if not data or not data.get('device_name'):
        return wrap_response(message='缺少设备名称', success=False, status=400)

    device_id = create_device(
        device_name=data['device_name'],
        user_id=g.user_id,
        device_type=data.get('device_type', 'water_monitor'),
        location=data.get('location', ''),
        serial_port=data.get('serial_port', '')
    )

    device = get_device(device_id)
    connect_mqtt_device(device_id)

    return wrap_response(enrich_device(device), '设备创建成功', status=201)


@app.route('/api/devices/<int:device_id>', methods=['GET'])
@jwt_required
def api_get_device(device_id):
    device, error = get_owned_device(device_id)
    if error:
        return error
    return wrap_response(enrich_device(device))


@app.route('/api/devices/<int:device_id>', methods=['PUT'])
@jwt_required
def api_update_device(device_id):
    device, error = get_owned_device(device_id)
    if error:
        return error

    data = request.get_json(silent=True)
    if not data:
        return wrap_response(message='缺少请求数据', success=False, status=400)

    # 只允许修改安全字段，不允许前端直接改 status
    allowed_fields = {k: data[k] for k in ['device_name', 'device_type', 'location', 'serial_port'] if k in data}
    update_device(device_id, **allowed_fields)

    if 'serial_port' in allowed_fields:
        mqtt_manager.remove_device(device_id)
        connect_mqtt_device(device_id)

    return wrap_response(enrich_device(get_device(device_id)), '设备更新成功')


@app.route('/api/devices/<int:device_id>', methods=['DELETE'])
@jwt_required
def api_delete_device(device_id):
    device, error = get_owned_device(device_id)
    if error:
        return error

    mqtt_manager.remove_device(device_id)
    with alarm_lock:
        alarm_cache.pop(device_id, None)
    delete_device(device_id)
    return wrap_response(message='设备已删除')


@app.route('/api/devices/<int:device_id>/connect', methods=['POST'])
@jwt_required
def api_connect_device(device_id):
    device, error = get_owned_device(device_id)
    if error:
        return error

    connect_mqtt_device(device_id)
    return wrap_response(enrich_device(get_device(device_id)), 'MQTT连接已注册')


@app.route('/api/devices/<int:device_id>/disconnect', methods=['POST'])
@jwt_required
def api_disconnect_device(device_id):
    device, error = get_owned_device(device_id)
    if error:
        return error

    mqtt_manager.remove_device(device_id)
    return wrap_response(enrich_device(get_device(device_id)), '设备已移除')


# ==================== 传感器数据 API ====================

@app.route('/api/devices/<int:device_id>/data', methods=['POST'])
@jwt_required
def api_upload_data(device_id):
    device, error = get_owned_device(device_id)
    if error:
        return error

    data = request.get_json(silent=True)
    if not data:
        return wrap_response(message='缺少请求数据', success=False, status=400)

    try:
        data = normalize_sensor_data(data)
        temperature = data['temperature']

        save_sensor_data(
            device_id,
            temperature,
            data['flow'], data['pressure'], data['event'], data['mode'],
            data['temperature_in'], data['temperature_out']
        )
        return wrap_response(message='数据上传成功', status=201)
    except (ValueError, KeyError) as e:
        return wrap_response(message=f'数据格式错误: {e}', success=False, status=400)


@app.route('/api/devices/<int:device_id>/data', methods=['GET'])
@jwt_required
def api_get_data(device_id):
    """查询传感器数据 — 赛题表1-4: 支持水槽编号、传感器类型、时间范围筛选

    Query params:
        start/end: 时间范围 (YYYY-MM-DD HH:MM:SS, 精确到秒)
        sensor_type: 传感器类型 — temp_in(进水温度) / temp_out(出水温度) / flow(流量) / pressure(压力)
                     不传则返回全部传感器
        page/per_page: 分页
    """
    device, error = get_owned_device(device_id)
    if error:
        return error

    start = request.args.get('start')
    end = request.args.get('end')
    sensor_type = request.args.get('sensor_type', '').strip()
    page = request.args.get('page', 1, type=int)
    per_page = min(request.args.get('per_page', 100, type=int), 1000)

    result = get_sensor_data(device_id, start, end, page, per_page)

    # 传感器类型筛选: 前端传 temp_in/temp_out/flow/pressure,
    # 后端只保留对应字段, 其他字段置为 null (前端图表可据此切换 Y 轴)
    if sensor_type and result.get('data'):
        if sensor_type in ('temp_in', 'temperature_in'):
            for row in result['data']:
                row['_sensor_value'] = row.get('temperature_in') or row.get('temperature')
                row['_sensor_label'] = '进水温度 (°C)'
        elif sensor_type in ('temp_out', 'temperature_out'):
            for row in result['data']:
                row['_sensor_value'] = row.get('temperature_out') or row.get('temperature')
                row['_sensor_label'] = '出水温度 (°C)'
        elif sensor_type == 'flow':
            for row in result['data']:
                row['_sensor_value'] = row.get('flow', 0)
                row['_sensor_label'] = '流量 (L/min)'
        elif sensor_type == 'pressure':
            for row in result['data']:
                row['_sensor_value'] = row.get('pressure', 0)
                row['_sensor_label'] = '压力 (kPa)'

    return wrap_response(result)


@app.route('/api/devices/<int:device_id>/data/batch', methods=['POST'])
@jwt_required
def api_batch_upload(device_id):
    device, error = get_owned_device(device_id)
    if error:
        return error

    data = request.get_json(silent=True)
    if not isinstance(data, list) or len(data) > 1000:
        return wrap_response(message='数据格式错误或超过上限(1000条)', success=False, status=400)

    uploaded = 0
    errors = []
    for i, item in enumerate(data):
        try:
            item = normalize_sensor_data(item)
            temperature = item['temperature']

            save_sensor_data(
                device_id,
                temperature,
                item['flow'], item['pressure'], item['event'], item['mode'],
                item['temperature_in'], item['temperature_out']
            )
            uploaded += 1
        except Exception as e:
            errors.append({'index': i, 'errors': str(e)})

    return wrap_response({
        'uploaded': uploaded,
        'errors': errors if errors else None
    }, f'批量上传完成: {uploaded}/{len(data)}')


# ==================== 设备控制 API ====================
# 前端/APP 发送控制命令的入口
# 流程：前端 → 本API → mqtt_manager.send_command() → MQTT publish → ESP8266 → STM32

# 三挡调速：水泵统一为 0(停) / 50(半速) / 100(全速)。
# 与固件 config.h 的 PUMP_GEAR_SPLIT=75 保持一致；后端也做一次吸附，
# 保证无论前端滑块还是判定联动下发什么百分比，落到设备上的都是三挡之一。
PUMP_GEAR_SPLIT = 75


def snap_pump_gear(speed):
    """把 0-100 的百分比吸附到三挡 0/50/100。"""
    if speed <= 0:
        return 0
    return 50 if speed < PUMP_GEAR_SPLIT else 100


@app.route('/api/devices/<int:device_id>/control', methods=['POST'])
@jwt_required
def api_control_device(device_id):
    device, error = get_owned_device(device_id)
    if error:
        return error

    data = request.get_json(silent=True)
    if not data or 'action' not in data:
        return wrap_response(message='缺少action参数', success=False, status=400)

    action = data['action']

    # 命令映射表：前端 action → pass-through 给 mqtt_manager
    # mqtt_manager 负责将 action 转为 STM32 期望的 MQTT JSON
    # 只保留 STM32 实际支持的命令，其余拒绝
    cmd_map = {
        'pump1_on': 'pump1_on', 'pump1_off': 'pump1_off',
        'pump2_on': 'pump2_on', 'pump2_off': 'pump2_off',
        'heater_on': 'heater_on', 'heater_off': 'heater_off',
    }

    cmd = cmd_map.get(action)

    # 泵1调速: {"action":"pump1_speed","speed":60} → "pump1_speed:50"(吸附到三挡)
    if action == 'pump1_speed':
        try:
            speed = int(data.get('speed', 0))
        except (TypeError, ValueError):
            return wrap_response(message='speed 必须为 0-100 的整数', success=False, status=400)
        if not 0 <= speed <= 100:
            return wrap_response(message='speed 必须为 0-100 的整数', success=False, status=400)
        cmd = f'pump1_speed:{snap_pump_gear(speed)}'

    # 泵2调速: {"action":"pump2_speed","speed":60} → "pump2_speed:50"(吸附到三挡)
    if action == 'pump2_speed':
        try:
            speed = int(data.get('speed', 0))
        except (TypeError, ValueError):
            return wrap_response(message='speed 必须为 0-100 的整数', success=False, status=400)
        if not 0 <= speed <= 100:
            return wrap_response(message='speed 必须为 0-100 的整数', success=False, status=400)
        cmd = f'pump2_speed:{snap_pump_gear(speed)}'

    if not cmd:
        return wrap_response(message=f'未知操作: {action}', success=False, status=400)

    runtime_device = mqtt_manager.get_device(device_id)
    if not mqtt_manager.connected or not runtime_device or not runtime_device.connected:
        return wrap_response(message='设备当前离线，无法发送控制命令', success=False, status=503)

    success = mqtt_manager.send_command(device_id, cmd)
    if success:
        # 手动优先窗口：手动操作后 X 秒内，自动控制/判定联动不覆盖
        manual_hold[device_id] = time.time() + MANUAL_HOLD_S
        return wrap_response(message=f'命令已发送: {action}')
    return wrap_response(message='设备未连接', success=False, status=503)


# ==================== 报警配置 API ====================

@app.route('/api/devices/<int:device_id>/alarm/config', methods=['GET'])
@jwt_required
def api_get_alarm_config(device_id):
    device, error = get_owned_device(device_id)
    if error:
        return error
    config = get_alarm_config(device_id)
    return wrap_response(config)


@app.route('/api/devices/<int:device_id>/alarm/config', methods=['POST'])
@jwt_required
def api_update_alarm_config(device_id):
    device, error = get_owned_device(device_id)
    if error:
        return error

    data = request.get_json(silent=True)
    if not data:
        return wrap_response(message='缺少请求数据', success=False, status=400)

    try:
        kwargs = {}
        if 'temp_high' in data: kwargs['temp_high'] = float(data['temp_high'])
        if 'temp_low' in data: kwargs['temp_low'] = float(data['temp_low'])
        if 'temp_safe_high' in data: kwargs['temp_safe_high'] = float(data['temp_safe_high'])
        if 'pressure_high' in data: kwargs['pressure_high'] = float(data['pressure_high'])
        if 'flow_low' in data: kwargs['flow_low'] = float(data['flow_low'])
        if 'temp_diff' in data: kwargs['temp_diff'] = float(data['temp_diff'])
        # 基于合并后的完整配置校验
        current_cfg = get_alarm_config(device_id)
        merged_high = kwargs.get('temp_high', current_cfg.get('temp_high', 47))
        merged_low = kwargs.get('temp_low', current_cfg.get('temp_low', 43))
        merged_safe = kwargs.get('temp_safe_high', current_cfg.get('temp_safe_high', 50))
        if merged_high <= merged_low:
            raise ValueError('温度上限必须大于温度下限')
        if merged_safe <= merged_high:
            raise ValueError('超温安全上限必须大于温度控制上限')
        if 'pressure_high' in kwargs and not 0 <= kwargs['pressure_high'] <= PRESSURE_MAX:
            raise ValueError(f'压力上限必须在 0~{PRESSURE_MAX} kPa')
        if 'flow_low' in kwargs and kwargs['flow_low'] < 0:
            raise ValueError('流量下限不能为负数')
        update_alarm_config(device_id, **kwargs)
        invalidate_alarm_config_cache(device_id)   # 更新后清缓存
    except (ValueError, TypeError, OverflowError) as e:
        return wrap_response(message=f'参数格式错误: {e}', success=False, status=400)

    return wrap_response(get_alarm_config(device_id), '报警配置已更新')


# ==================== 实时数据 API（兼容旧版，需认证） ====================

@app.route('/api/data')
@jwt_required
def api_realtime_data():
    """兼容旧版：获取当前用户第一个设备的最新数据"""
    devices = get_devices(g.user_id)
    if not devices:
        return jsonify({
            'temperature': None, 'flow': None, 'pressure': None,
            'temperature_in': None, 'temperature_out': None,
            'event': '暂无数据', 'mode': '手动', 'timestamp': '',
            'connected': False, 'data_status': 'no_data', 'last_seen': None, 'alarm': {}
        })

    device_id = devices[0]['id']
    dev = mqtt_manager.get_device(device_id)
    if dev and dev.latest_data:
        latest = dict(dev.latest_data)  # 复制一份不改原始
    else:
        latest = {
            'temperature': None, 'flow': None, 'pressure': None,
            'temperature_in': None, 'temperature_out': None,
            'event': '暂无数据', 'mode': '手动', 'timestamp': ''
        }
    latest['connected'] = dev.connected if dev else False
    latest['data_status'] = 'online' if dev and dev.connected and dev.latest_data else ('offline' if dev and dev.last_seen else 'no_data')
    latest['last_seen'] = datetime.fromtimestamp(dev.last_seen).isoformat(timespec='seconds') if dev and dev.last_seen else None
    with alarm_lock:
        latest['alarm'] = alarm_cache.get(device_id, {})
    # STM32 已输出 kPa，仅做兼容性清洗。
    if latest.get('pressure') is not None:
        latest['pressure'] = adc_to_kpa(latest['pressure'])
    return jsonify(latest)


# ==================== 统计 API ====================

@app.route('/api/devices/<int:device_id>/stats')
@jwt_required
def api_get_stats(device_id):
    device, error = get_owned_device(device_id)
    if error:
        return error
    hours = request.args.get('hours', 1, type=int)
    stats = get_stats(device_id, hours)
    return wrap_response(stats)


# ==================== 导出 API ====================

@app.route('/api/devices/<int:device_id>/export')
@jwt_required
def api_export_csv(device_id):
    """导出传感器数据为 CSV（支持 start/end 时间段，默认最新 limit 条，按时间升序）。"""
    device, error = get_owned_device(device_id)
    if error:
        return error
    limit = request.args.get('limit', 1000, type=int)
    start = request.args.get('start') or None
    end = request.args.get('end') or None
    result = get_sensor_data(device_id, start=start, end=end, per_page=limit)
    rows = list(reversed(result['data']))  # 查询是 DESC, 导出翻成升序

    # 「事件」列由 alarm_history 回填（±1s 匹配当时报警，多个用 | 连接），无记录写「正常」
    event_labels = {
        'temp_high_1': '水槽01温度过高', 'temp_high_2': '水槽02温度过高',
        'temp_low_1': '水槽01温度过低', 'temp_low_2': '水槽02温度过低',
        'temp_high': '温度过高', 'temp_low': '温度过低',
        'pressure_high': '压力过高', 'flow_low': '流量过低',
        'temp_safe_high': '超温保护',
    }
    alarms_by_sec = {}
    try:
        for rec in get_alarm_history(device_id, start, end, 1, models.PAGE_SIZE_MAX)['data']:
            try:
                key = int(datetime.strptime(str(rec.get('alarm_time')), '%Y-%m-%d %H:%M:%S').timestamp())
            except (TypeError, ValueError):
                continue
            label = event_labels.get(rec.get('alarm_type'), rec.get('alarm_type') or '异常')
            bucket = alarms_by_sec.setdefault(key, [])
            if label not in bucket:
                bucket.append(label)
    except Exception as e:
        log.warning(f"导出事件列回填跳过 (device {device_id}): {e}")

    def event_of(timestamp):
        """该行时间点(±1s)命中的报警标签, 无命中返回 '正常'"""
        try:
            sec = int(datetime.strptime(str(timestamp), '%Y-%m-%d %H:%M:%S').timestamp())
        except (TypeError, ValueError):
            return '正常'
        hit = []
        for offset in (-1, 0, 1):
            for label in alarms_by_sec.get(sec + offset, ()):
                if label not in hit:
                    hit.append(label)
        return '|'.join(hit) if hit else '正常'

    output = io.StringIO()
    output.write('﻿')  # BOM for Excel
    writer = csv.writer(output)
    writer.writerow(['时间', '平均温度(°C)', '进水温度(°C)', '出水温度(°C)', '温差(°C)', '流量(L/min)', '压力(kPa)', '事件', '模式'])
    for row in rows:
        temp_in = row.get('temperature_in')
        if temp_in is None:
            temp_in = row['temperature']
        temp_out = row.get('temperature_out')
        if temp_out is None:
            temp_out = row['temperature']
        temp_diff = round(abs(temp_in - temp_out), 2) if (temp_in is not None and temp_out is not None) else 0
        # pressure 已在入库时转换为 kPa，直接使用
        writer.writerow([row['timestamp'], row['temperature'],
                         temp_in, temp_out, temp_diff, row['flow'],
                         row['pressure'], event_of(row['timestamp']), row['mode']])

    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={'Content-Disposition': f'attachment; filename=device_{device_id}_data.csv'}
    )


# ==================== 报表 API ====================

def _num_list(values):
    """过滤 None / 非数值，返回 float 列表。

    传感器入库允许存 NULL（如某路温度未接、压力缺帧），
    直接对含 None 的列表做 min/max/sum 会抛 TypeError → 500。
    """
    out = []
    for v in values:
        if v is None:
            continue
        try:
            out.append(float(v))
        except (TypeError, ValueError):
            continue
    return out


def _agg(values, ndigits=1):
    """对一组可能含空值的样本做聚合，返回 {avg,min,max}。

    无有效样本时三个字段均为 None（前端显示"--"），而不是 500。
    """
    nums = _num_list(values)
    if not nums:
        return {'avg': None, 'min': None, 'max': None}
    return {
        'avg': round(sum(nums) / len(nums), ndigits),
        'min': min(nums),
        'max': max(nums),
    }


def _temp_series(data):
    """取出进/出水量温序列：优先用进/出水温度，缺失时回退到平均温度。

    返回 (temp_in_list, temp_out_list, temp_diff_list)，
    temp_diff 仅在两路都有值时才计入。
    """
    temp_in, temp_out, diffs = [], [], []
    for d in data:
        a = d.get('temperature_in')
        b = d.get('temperature_out')
        if a is None:
            a = d.get('temperature')
        if b is None:
            b = d.get('temperature')
        temp_in.append(a)
        temp_out.append(b)
        na, nb = _num_list([a]), _num_list([b])
        if na and nb:
            diffs.append(abs(na[0] - nb[0]))
    return temp_in, temp_out, diffs


@app.route('/api/devices/<int:device_id>/reports/daily')
@jwt_required
def api_daily_report(device_id):
    device, error = get_owned_device(device_id)
    if error:
        return error
    date = request.args.get('date', datetime.now().strftime('%Y-%m-%d'))
    start = f'{date} 00:00:00'
    end = f'{date} 23:59:59'

    result = get_sensor_data(device_id, start, end, per_page=86400)
    data = result['data']

    if not data:
        return wrap_response({'date': date, 'message': '无数据'})

    temps = [d['temperature'] for d in data]
    temps_in, temps_out, temp_diffs = _temp_series(data)
    flows = [d['flow'] for d in data]
    pressures = [d['pressure'] for d in data]

    return wrap_response({
        'date': date,
        'sample_count': len(data),
        'temperature': _agg(temps),
        'temperature_in': _agg(temps_in),
        'temperature_out': _agg(temps_out),
        'temperature_diff': _agg(temp_diffs, ndigits=2),
        'flow': _agg(flows),
        'pressure': _agg(pressures),
    })


@app.route('/api/devices/<int:device_id>/reports/summary')
@jwt_required
def api_summary_report(device_id):
    device, error = get_owned_device(device_id)
    if error:
        return error
    days = request.args.get('days', 7, type=int)
    reports = []
    for i in range(days):
        date = (datetime.now() - timedelta(days=i)).strftime('%Y-%m-%d')
        start = f'{date} 00:00:00'
        end = f'{date} 23:59:59'
        result = get_sensor_data(device_id, start, end, per_page=86400)
        data = result['data']
        if data:
            temps = _num_list([d['temperature'] for d in data])
            temps_in, temps_out, temp_diffs = _temp_series(data)
            temps_in = _num_list(temps_in)
            temps_out = _num_list(temps_out)
            reports.append({
                'date': date,
                'count': len(data),
                'temp_avg': round(sum(temps)/len(temps), 1) if temps else None,
                'temp_min': min(temps) if temps else None,
                'temp_max': max(temps) if temps else None,
                'temp_in_avg': round(sum(temps_in)/len(temps_in), 1) if temps_in else None,
                'temp_out_avg': round(sum(temps_out)/len(temps_out), 1) if temps_out else None,
                'temp_diff_avg': round(sum(temp_diffs)/len(temp_diffs), 2) if temp_diffs else None,
            })
    return wrap_response(reports)


# ==================== 智能判定 API ====================

import json
import urllib.request
import urllib.error

# 判定服务配置（从环境变量或配置文件读取）
JUDGE_API_URL = os.environ.get('JUDGE_API_URL', '')
JUDGE_API_KEY = os.environ.get('JUDGE_API_KEY', '')
JUDGE_CONFIG_FILE = os.path.join(os.path.dirname(__file__), 'judge_config.json')

# 自动上报配置
JUDGE_AUTO_SUBMIT = False          # 自动上报开关（默认关）
JUDGE_AUTO_INTERVAL = 10           # 自动上报间隔（秒）
JUDGE_RETRY_COUNT = 3              # 失败重试次数
JUDGE_RETRY_DELAY = 2              # 重试间隔（秒）
JUDGE_TIMEOUT = 10                 # HTTP 超时（秒）

# 判定历史记录（内存缓存，最近50条）
judge_history = []
judge_history_lock = threading.Lock()


def load_judge_config():
    """加载判定服务配置"""
    global JUDGE_API_URL, JUDGE_API_KEY, JUDGE_AUTO_SUBMIT, JUDGE_AUTO_INTERVAL
    try:
        if os.path.exists(JUDGE_CONFIG_FILE):
            with open(JUDGE_CONFIG_FILE, 'r', encoding='utf-8') as f:
                config = json.load(f)
                JUDGE_API_URL = config.get('api_url', JUDGE_API_URL)
                JUDGE_API_KEY = config.get('api_key', JUDGE_API_KEY)
                JUDGE_AUTO_SUBMIT = config.get('auto_submit', JUDGE_AUTO_SUBMIT)
                JUDGE_AUTO_INTERVAL = config.get('auto_interval', JUDGE_AUTO_INTERVAL)
    except Exception:
        pass
    return {
        'api_url': JUDGE_API_URL,
        'api_key': JUDGE_API_KEY,
        'auto_submit': JUDGE_AUTO_SUBMIT,
        'auto_interval': JUDGE_AUTO_INTERVAL
    }


def save_judge_config(api_url, api_key='', auto_submit=None, auto_interval=None):
    """保存判定服务配置"""
    global JUDGE_API_URL, JUDGE_API_KEY, JUDGE_AUTO_SUBMIT, JUDGE_AUTO_INTERVAL
    JUDGE_API_URL = api_url
    JUDGE_API_KEY = api_key
    if auto_submit is not None:
        JUDGE_AUTO_SUBMIT = auto_submit
    if auto_interval is not None:
        JUDGE_AUTO_INTERVAL = max(5, int(auto_interval))  # 最小 5 秒
    try:
        with open(JUDGE_CONFIG_FILE, 'w', encoding='utf-8') as f:
            json.dump({
                'api_url': JUDGE_API_URL,
                'api_key': JUDGE_API_KEY,
                'auto_submit': JUDGE_AUTO_SUBMIT,
                'auto_interval': JUDGE_AUTO_INTERVAL
            }, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[WARN] 保存判定配置失败: {e}")


def add_judge_history(success, message, data=None):
    """添加判定历史记录"""
    global judge_history
    record = {
        'time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'success': success,
        'message': message,
        'data': data
    }
    with judge_history_lock:
        judge_history.insert(0, record)
        if len(judge_history) > 50:
            judge_history = judge_history[:50]


def build_judge_payload(device_id):
    """组装判定上报数据。现场适配点：以官方接口文档为准，对照改返回字段。

    当前字段（模拟服务）：temp1=进水温度℃, temp2=出水温度℃, pressure=kPa, flow=L/min
    """
    device = get_device(device_id)
    if not device:
        return None

    dev = mqtt_manager.get_device(device_id)
    if not dev or not dev.latest_data:
        return None

    latest = dev.latest_data

    temp_in = float(latest.get('temperature_in', latest.get('temperature', 0)))
    temp_out = float(latest.get('temperature_out', latest.get('temperature', 0)))
    flow = float(latest.get('flow', 0))
    pressure = float(adc_to_kpa(latest.get('pressure', 0)))

    return {
        'temp1': temp_in,       # 水槽01水温 (进水温度)
        'temp2': temp_out,      # 水槽02水温 (出水温度)
        'pressure': pressure,   # 管道压力 (kPa)
        'flow': flow,           # 管道流量 (L/min)
    }


def submit_to_judge(payload, retry_count=None, device_id=None):
    """发送数据到判定服务（带重试 + 联动控制 + 记录持久化）

    赛题表2: 10分调用接口 + 5分联动控制 + 5分记录查询

    Args:
        payload: dict, 上报数据 {temp1, temp2, pressure, flow}
        retry_count: int, 重试次数
        device_id: int, 设备ID (用于联动控制和记录持久化)

    Returns:
        (success: bool, message: str, result: dict|None)
    """
    if not JUDGE_API_URL:
        return False, '未配置判定服务URL', None

    retries = retry_count if retry_count is not None else JUDGE_RETRY_COUNT

    for attempt in range(1, retries + 1):
        try:
            req_data = json.dumps(payload).encode('utf-8')
            headers = {'Content-Type': 'application/json'}
            if JUDGE_API_KEY:
                headers['Authorization'] = f'Bearer {JUDGE_API_KEY}'

            req = urllib.request.Request(
                JUDGE_API_URL,
                data=req_data,
                headers=headers,
                method='POST'
            )
            with urllib.request.urlopen(req, timeout=JUDGE_TIMEOUT) as resp:
                result = json.loads(resp.read().decode('utf-8'))

                # 现场适配点 2/3：读取官方返回的 status/message/action，字段名不同仅改这里的 key；
                # 取值集合若不同，同步改 execute_linkage 的 cmd_map 与前端 JUDGE_STATUS_MAP/JUDGE_ACTION_MAP。

                msg = f'上报成功(第{attempt}次)' if attempt > 1 else '上报成功'
                add_judge_history(True, msg, result)
                print(f"[JUDGE] {msg} → {JUDGE_API_URL}")

                # ---- 赛题表2-3: 判定记录持久化 ----
                # 幂等守卫: 与上一条判定相同状态且间隔<60s → 去重, 不重复入库
                # (防止自动上报周期内同一状态反复刷记录, 尤其低速死循环场景)
                #
                # 提前预置默认值: device_id 为空(如未选设备的手动上报)或
                # get_judge_records 抛异常时, 下面的 if 分支不会赋值,
                # 而后续联动控制(need_link/prev_status)要无条件读这三个变量,
                # 不预置会抛 UnboundLocalError 使整次上报失败。
                judge_status = result.get('status', 'unknown')
                judge_action = result.get('action', 'keep')
                last_row = None
                if device_id is not None:
                    try:
                        last_records = get_judge_records(device_id, per_page=1)
                        last_row = last_records.get('data')[0] if last_records.get('data') else None
                        dedup = False
                        if last_row and last_row.get('judge_status') == judge_status:
                            try:
                                from datetime import datetime as _dt
                                last_t = _dt.strptime(str(last_row['submit_time']), '%Y-%m-%d %H:%M:%S')
                                if (_dt.now() - last_t).total_seconds() < 60:
                                    dedup = True
                            except Exception:
                                pass
                        if not dedup:
                            save_judge_record(
                                device_id=device_id,
                                temp1=payload.get('temp1', 0),
                                temp2=payload.get('temp2', 0),
                                pressure=payload.get('pressure', 0),
                                flow=payload.get('flow', 0),
                                judge_status=judge_status,
                                judge_message=result.get('message', ''),
                                judge_action=judge_action,
                                linkage_executed=0
                            )
                    except Exception as e:
                        print(f"[JUDGE] 记录保存失败: {e}")

                # ---- 赛题表2-2: 实时推送判定结果到前端 (10分) ----
                try:
                    socketio.emit('judge_update', {
                        'device_id': device_id,
                        'status': result.get('status', 'unknown'),
                        'message': result.get('message', ''),
                        'action': result.get('action', 'keep'),
                        'time': datetime.now().strftime('%H:%M:%S')
                    })
                    print(f"[JUDGE] 已推送判定结果到前端: {result.get('status')}")
                except Exception as e:
                    print(f"[JUDGE] 推送失败: {e}")

                # ---- 赛题表2-3: 联动控制 (5分) ----
                # 联动执行策略:
                #   - 自动上报开启(托管模式): 始终联动, 含 normal+keep 的安全复位
                #   - 自动上报关闭: 仅执行明确的动作指令(stop_heating/start_pump 等),
                #     手动上报不执行 normal+keep 全关复位
                # 跳变门控: normal+keep 复位仅在"异常→正常"的第一个周期执行,
                #   防止连续 normal 周期反复空发复位(与 execute_linkage 的幂等守卫双保险)
                need_link = (JUDGE_AUTO_SUBMIT or judge_action != 'keep')
                prev_status = last_row.get('judge_status') if last_row else None
                if need_link and not (judge_action == 'keep' and judge_status == 'normal'
                                      and prev_status in ('normal', None)):
                    execute_linkage(device_id, result)

                return True, msg, result

        except urllib.error.URLError as e:
            msg = f'连接失败(第{attempt}/{retries}次): {str(e)}'
            print(f"[JUDGE] {msg}")
            if attempt < retries:
                time.sleep(JUDGE_RETRY_DELAY)
                continue
            add_judge_history(False, msg)
            return False, msg, None

        except Exception as e:
            msg = f'上报异常(第{attempt}/{retries}次): {str(e)}'
            print(f"[JUDGE] {msg}")
            if attempt < retries:
                time.sleep(JUDGE_RETRY_DELAY)
                continue
            add_judge_history(False, msg)
            return False, msg, None

    return False, '重试次数已用完', None


# 保护类联动动作：始终自动执行，不等用户确认（防过热/超压/欠流）
PROTECTED_ACTIONS = ('stop_heating', 'stop_pump', 'start_pump')
# 待确认联动：device_id -> {'action','title','message','ts'}（非保护类动作先推送等确认）
pending_linkage = {}
# 联动模式：True=手动确认（非保护类等确认）/ False=自动联动
LINKAGE_CONFIRM_MODE = True


def _mark_linkage_executed(device_id):
    """把最新一条判定记录标记为已联动"""
    try:
        records = get_judge_records(device_id, per_page=1)
        if records.get('data'):
            latest_id = records['data'][0]['id']
            conn = sqlite3.connect(models.DB_PATH)
            conn.execute('UPDATE judge_records SET linkage_executed = 1 WHERE id = ?', (latest_id,))
            conn.commit()
            conn.close()
    except Exception:
        pass


def _do_linkage(device_id, action):
    """执行单个联动动作（保护类自动执行 / 用户确认后执行共用）"""
    # 安全复位（keep+normal）：关加热 + 关双泵
    if action == 'reset':
        mqtt_manager.send_command(device_id, 'heater_off')
        time.sleep(0.3)
        mqtt_manager.send_command(device_id, 'pump1_off')
        time.sleep(0.3)
        mqtt_manager.send_command(device_id, 'pump2_off')
        print(f"[LINKAGE] 联动控制完成: reset → 安全复位")
        _mark_linkage_executed(device_id)
        return True, '安全复位'

    cmd_map = {
        'stop_heating':  'heater_off',
        'start_heating': 'heater_on',
        'start_pump':    'pump1_on',   # 水槽一 水泵1 (MOSFET PB3)
        'stop_pump':     'pump1_off',
    }
    cmd = cmd_map.get(action)
    if not cmd:
        return False, f'未知动作 {action}'

    # 安全联锁优先于判定建议：判定要开加热，但超温/欠流联锁正在禁止加热 → 忽略
    if action == 'start_heating':
        forbidden, reason = _heater_interlock(device_id)
        if forbidden:
            print(f"[LINKAGE] 判定建议 start_heating, 但安全联锁生效({reason}), 已忽略")
            return False, reason

    success = mqtt_manager.send_command(device_id, cmd)

    # start_pump / stop_pump 需要同时控制两个水槽的水泵
    if action == 'start_pump':
        time.sleep(0.3)
        mqtt_manager.send_command(device_id, 'pump2_on')   # 水槽二 水泵2 (继电器 PB13, 串流量传感器)
    elif action == 'stop_pump':
        time.sleep(0.3)
        mqtt_manager.send_command(device_id, 'pump2_off')

    if success:
        print(f"[LINKAGE] 联动控制完成: {action} → {cmd}")
    _mark_linkage_executed(device_id)
    return bool(success), cmd


def _request_linkage_confirm(device_id, action, title, message):
    """非保护类建议动作：生成待确认 + 推送前端，不立即执行"""
    existing = pending_linkage.get(device_id)
    if existing and existing.get('action') == action:
        return  # 幂等：同一动作已在待确认中，不重复弹
    pending_linkage[device_id] = {'action': action, 'title': title, 'message': message, 'ts': time.time()}
    try:
        socketio.emit('linkage_confirm', {
            'device_id': device_id,
            'action': action,
            'title': title,
            'message': message,
            'time': datetime.now().strftime('%H:%M:%S')
        })
        print(f"[LINKAGE] 待确认联动已推送: {action} - {title}")
    except Exception as e:
        print(f"[LINKAGE] 推送待确认失败: {e}")


def execute_linkage(device_id, judge_result):
    """赛题表2-3: 联动控制。保护类动作自动执行，非保护类动作等用户确认。

    动作分类:
        保护类(stop_heating/stop_pump/start_pump): 始终自动执行, 防过热/超压/欠流
        非保护类(start_heating、keep+normal 安全复位): 推送前端等用户确认后再执行

    手动优先窗口（manual_hold_active）:
        - 保护类 stop_heating/stop_pump: 始终放行
        - 其余动作: 让位（手动优先）
    """
    status = judge_result.get('status', 'normal')
    action = judge_result.get('action', 'keep')

    # 手动优先窗口: 保护类放行, 其余让位
    # (start_pump 非保护类：用户关泵时判定不重开)
    if manual_hold_active(device_id) and action not in ('stop_heating', 'stop_pump'):
        return

    # keep + normal: 安全复位（非保护类 → 等确认）
    if action == 'keep' and status == 'normal':
        if get_auto_control(device_id):
            return
        dev = mqtt_manager.get_device(device_id)
        if not (dev and (dev.heater_on or dev.pump1_on or dev.pump2_on)):
            return
        _request_linkage_confirm(device_id, 'reset', '安全复位',
                                 '判定恢复"正常"，建议关闭加热棒与双泵') if LINKAGE_CONFIRM_MODE \
            else _do_linkage(device_id, 'reset')
        return

    if action == 'keep':
        return  # 非 normal 的 keep: 保持现状

    # 保护类动作: 自动执行
    if action in PROTECTED_ACTIONS:
        print(f"[LINKAGE] 判定建议(保护类): {action}, 自动执行联动控制...")
        _do_linkage(device_id, action)
        return

    # 非保护类动作: 按模式决定 等确认 / 自动执行
    if action == 'start_heating':
        # 幂等：加热棒已经在加热 → 无需再建议/执行。
        # 判定服务无状态，水温低于下限会每个周期都返回 start_heating，
        # 若不检查执行器状态，加热开启后仍会反复弹窗"建议启动加热"。
        dev = mqtt_manager.get_device(device_id)
        if dev and dev.heater_on:
            return
        if LINKAGE_CONFIRM_MODE:
            _request_linkage_confirm(device_id, action, '启动加热',
                                     '水温低于下限，建议启动加热棒')
        else:
            _do_linkage(device_id, action)
        return


# ==================== 自动控制（温度闭环 + 安全联锁） ====================

# 自动控制开关（设备维度，内存缓存 + SQLite 持久化，重启不丢失）
AUTO_CONTROL = {}              # {device_id: bool}，默认关闭
AUTO_CONTROL_LOCK = threading.Lock()
AUTO_CONTROL_INTERVAL = 2      # 控制巡检间隔（秒），略小于固件 3 秒上报周期

# 手动优先窗口：手动操作后一段时间内，自动控制/判定联动不覆盖
MANUAL_HOLD_S = 15             # 手动操作后 15 秒内，自动逻辑让位
manual_hold = {}               # {device_id: expiry_ts}

# 链路心跳间隔（秒）：支撑固件的断网保护
# 固件没有网络栈，只能靠"最近有没有收到下行报文"判断链路是否可信，
# 超时（固件侧 LINK_TIMEOUT_MS）就强制断加热棒。所以心跳必须由后端发出。
LINK_HEARTBEAT_INTERVAL = 2


def manual_hold_active(device_id):
    """判断设备是否处于手动优先窗口内（自动控制/联动应让位）"""
    return time.time() < manual_hold.get(device_id, 0)


def _ac_key(device_id):
    return 'auto_control_%s' % device_id


def set_auto_control(device_id, enabled):
    """设置设备自动控制（温度闭环）开关。安全联锁始终生效，不受此开关影响。"""
    enabled = bool(enabled)
    with AUTO_CONTROL_LOCK:
        AUTO_CONTROL[device_id] = enabled
    try:
        set_setting(_ac_key(device_id), '1' if enabled else '0')
    except Exception as e:
        print(f"[WARN] 自动控制状态持久化失败: {e}")


def get_auto_control(device_id):
    """读取开关：内存缓存未命中时从数据库懒加载"""
    with AUTO_CONTROL_LOCK:
        if device_id in AUTO_CONTROL:
            return AUTO_CONTROL[device_id]
    try:
        v = (get_setting(_ac_key(device_id), '0') == '1')
    except Exception:
        v = False
    with AUTO_CONTROL_LOCK:
        AUTO_CONTROL[device_id] = v
    return v


def _control_heater(device_id, desired_on, reason):
    """按期望状态控制加热棒，仅状态变化时下发。"""
    dev = mqtt_manager.get_device(device_id)
    if not dev or dev.heater_on == desired_on:
        return
    cmd = 'heater_on' if desired_on else 'heater_off'
    mqtt_manager.send_command(device_id, cmd)
    print(f"[AUTO] {reason} → {cmd}")


def _control_pumps(device_id, desired_on, reason):
    """按期望状态控制双泵，仅在状态变化时下发命令。"""
    dev = mqtt_manager.get_device(device_id)
    if not dev:
        return
    if dev.pump1_on != desired_on:
        mqtt_manager.send_command(device_id, 'pump1_on' if desired_on else 'pump1_off')
        print(f"[AUTO] {reason} → pump1_{'on' if desired_on else 'off'}")
    if dev.pump2_on != desired_on:
        mqtt_manager.send_command(device_id, 'pump2_on' if desired_on else 'pump2_off')
        print(f"[AUTO] {reason} → pump2_{'on' if desired_on else 'off'}")


def _heater_interlock(device_id):
    """加热禁止联锁（只读判定）：超温（t_max > temp_safe_high）禁止加热。

    欠流保护已移除（仍保留报警层 flow_low 报警），不再用于禁止开加热。
    用途：判定联动 start_heating 前、温度闭环安全联锁共用。
    """
    dev = mqtt_manager.get_device(device_id)
    data = dev.latest_data if dev else None
    if not data:
        return False, ''
    config = get_alarm_config_cached(device_id)
    temp_in = float(data.get('temperature_in', data.get('temperature', 0)) or 0)
    temp_out = float(data.get('temperature_out', data.get('temperature', 0)) or 0)
    t_max = max(temp_in, temp_out)
    temp_safe_high = float(config.get('temp_safe_high', 50))

    if temp_safe_high > 0 and t_max > temp_safe_high:
        return True, f'超温保护 t_max={t_max:.1f}℃>{temp_safe_high}℃'
    return False, ''


def apply_auto_control(device_id):
    """单次控制判定。

    手动优先窗口：manual_hold_active 时跳过温度闭环。
    安全联锁（始终生效）：超温切断加热、超压停双泵。
    温度闭环（自动控制开启 + 非手动窗口 + 未禁加热时）：
        均值 < temp_low 开加热+开泵；> temp_high 停加热+停泵；区间内保持。
    """
    dev = mqtt_manager.get_device(device_id)
    data = dev.latest_data if dev else None
    if not data:
        return
    config = get_alarm_config_cached(device_id)

    temp_in = float(data.get('temperature_in', data.get('temperature', 0)) or 0)
    temp_out = float(data.get('temperature_out', data.get('temperature', 0)) or 0)
    temp_avg = (temp_in + temp_out) / 2.0
    pressure = float(data.get('pressure', 0) or 0)

    temp_high = float(config.get('temp_high', 47))
    temp_low = float(config.get('temp_low', 43))
    pressure_high = float(config.get('pressure_high', 15))

    # ---- 安全联锁: 超温禁止加热（优先级最高，可覆盖闭环） ----
    # 判定条件抽到 _heater_interlock(), 与判定联动的 start_heating 共用
    heater_forbidden, forbid_reason = _heater_interlock(device_id)
    if heater_forbidden:
        _control_heater(device_id, False, forbid_reason)

    # ---- 安全联锁: 超压停泵（独立于加热控制） ----
    if pressure_high > 0 and pressure > pressure_high:
        _control_pumps(device_id, False, f'超压保护 pressure={pressure:.1f}>{pressure_high}kPa')

    # ---- 温度闭环（自动控制开启 + 非手动窗口 + 未被安全联锁禁止加热时） ----
    if manual_hold_active(device_id):
        return                                    # 手动优先窗口: 闭环让位
    if not get_auto_control(device_id) or heater_forbidden:
        return

    if temp_avg < temp_low:
        # 加热需循环，开双泵
        _control_pumps(device_id, True, f'温度闭环 temp={temp_avg:.1f}℃<{temp_low}℃，开泵循环')
        _control_heater(device_id, True, f'温度闭环 temp={temp_avg:.1f}℃<{temp_low}℃，开加热')
    elif temp_avg > temp_high:
        _control_heater(device_id, False, f'温度闭环 temp={temp_avg:.1f}℃>{temp_high}℃，停加热')
        _control_pumps(device_id, False, f'温度闭环 temp={temp_avg:.1f}℃>{temp_high}℃，停泵')
    # 滞环区间 [temp_low, temp_high] 内保持现状


def auto_control_loop():
    """自动控制后台线程：周期性巡检所有设备。"""
    print("[AUTO] 自动控制线程已启动 (安全联锁始终生效, 温度闭环由自动控制开关控制)")
    while True:
        try:
            with mqtt_manager.lock:
                device_ids = list(mqtt_manager.devices.keys())
            for did in device_ids:
                try:
                    apply_auto_control(did)
                except Exception as e:
                    print(f"[AUTO] 设备 {did} 控制异常: {e}")
        except Exception as e:
            print(f"[AUTO] 控制线程异常: {e}")
        time.sleep(AUTO_CONTROL_INTERVAL)


def link_heartbeat_loop():
    """链路心跳线程：周期性下发心跳，支撑固件断网保护。

    固件无网络栈，靠"最近是否收到下行报文"判断链路可信，超时强制断加热棒；
    心跳必须由后端发出（后端→MQTT→bridge→串口全链路都活才到得了固件）。
    """
    print(f"[LINK] 链路心跳线程已启动 (间隔 {LINK_HEARTBEAT_INTERVAL}s)")
    while True:
        try:
            with mqtt_manager.lock:
                device_ids = list(mqtt_manager.devices.keys())
            for did in device_ids:
                try:
                    mqtt_manager.send_heartbeat(did)
                except Exception as e:
                    print(f"[LINK] 设备 {did} 心跳发送异常: {e}")
        except Exception as e:
            # 心跳线程绝不能因为异常退出：固件侧收不到心跳会直接断热
            print(f"[LINK] 心跳线程异常: {e}")
        time.sleep(LINK_HEARTBEAT_INTERVAL)


@app.route('/api/devices/<int:device_id>/auto-control', methods=['GET', 'POST'])
@jwt_required
def api_auto_control(device_id):
    """查询/切换设备自动控制（温度闭环）开关"""
    device, error = get_owned_device(device_id)
    if error:
        return error
    if request.method == 'GET':
        return wrap_response({'enabled': get_auto_control(device_id)})
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or 'enabled' not in data:
        return wrap_response(message='缺少 enabled 参数（应为 true/false）',
                             success=False, status=400)
    enabled = bool(data['enabled'])
    set_auto_control(device_id, enabled)
    return wrap_response({'enabled': enabled}, f'自动控制已{"开启" if enabled else "关闭"}')


def judge_auto_submit_loop():
    """自动上报后台线程（仅在开关打开时运行）"""
    print("[JUDGE] 自动上报线程已启动")
    while True:
        try:
            if JUDGE_AUTO_SUBMIT and JUDGE_API_URL:
                # 遍历所有在线设备，逐个上报
                for device in get_devices():
                    dev = mqtt_manager.get_device(device['id'])
                    if dev and dev.connected and dev.latest_data:
                        payload = build_judge_payload(device['id'])
                        if payload:
                            # 自动上报只重试 1 次，不阻塞太久
                            submit_to_judge(payload, retry_count=1, device_id=device['id'])
            # 等待指定间隔（每次检查开关状态，支持动态启停）
            for _ in range(JUDGE_AUTO_INTERVAL):
                time.sleep(1)
        except Exception as e:
            print(f"[JUDGE] 自动上报线程异常: {e}")
            time.sleep(5)


# ==================== 智能判定路由 ====================

@app.route('/api/judge/config', methods=['GET'])
@jwt_required
def api_get_judge_config():
    """获取判定服务配置"""
    config = load_judge_config()
    return wrap_response(config)


@app.route('/api/judge/config', methods=['POST'])
@jwt_required
def api_update_judge_config():
    """更新判定服务配置"""
    data = request.get_json(silent=True)
    if not data:
        return wrap_response(message='缺少请求数据', success=False, status=400)

    api_url = data.get('api_url', '').strip()
    api_key = data.get('api_key', '').strip()
    auto_submit = data.get('auto_submit')
    auto_interval = data.get('auto_interval')
    save_judge_config(api_url, api_key, auto_submit, auto_interval)
    return wrap_response({
        'api_url': JUDGE_API_URL,
        'api_key': JUDGE_API_KEY,
        'auto_submit': JUDGE_AUTO_SUBMIT,
        'auto_interval': JUDGE_AUTO_INTERVAL
    }, '判定服务配置已更新')


@app.route('/api/judge/history', methods=['GET'])
@jwt_required
def api_judge_history():
    """获取判定历史记录"""
    with judge_history_lock:
        return wrap_response(list(judge_history))


@app.route('/api/judge/submit', methods=['POST'])
@jwt_required
def api_judge_submit():
    """手动上报数据到智能判定服务（带重试）"""
    if not JUDGE_API_URL:
        return wrap_response(message='未配置判定服务URL', success=False, status=400)

    data = request.get_json(silent=True)
    if not data or not data.get('device_id'):
        return wrap_response(message='缺少设备ID', success=False, status=400)

    device_id = data['device_id']
    device, error = get_owned_device(device_id)
    if error:
        return error

    payload = build_judge_payload(device_id)
    if not payload:
        return wrap_response(message='设备无数据', success=False, status=400)

    success, msg, result = submit_to_judge(payload, device_id=device_id)

    if success:
        return wrap_response({
            'submitted': True,
            'judge_result': result,
            'submit_data': payload
        }, msg)
    return wrap_response(message=msg, success=False, status=503)


@app.route('/api/judge/toggle', methods=['POST'])
@jwt_required
def api_judge_toggle():
    """开关自动上报"""
    data = request.get_json(silent=True)
    if not data:
        return wrap_response(message='缺少请求数据', success=False, status=400)

    v = data.get('auto_submit', False)
    auto_submit = v if isinstance(v, bool) else str(v).lower() in ('true', '1', 'yes', 'on')
    auto_interval = data.get('auto_interval')
    save_judge_config(JUDGE_API_URL, JUDGE_API_KEY, auto_submit, auto_interval)
    status_text = '已开启' if JUDGE_AUTO_SUBMIT else '已关闭'
    return wrap_response({
        'auto_submit': JUDGE_AUTO_SUBMIT,
        'auto_interval': JUDGE_AUTO_INTERVAL
    }, f'自动上报{status_text}')


# ==================== 智能判定阈值接口 (完整版) ====================

JUDGE_THRESHOLDS_DEFAULT = {
    'temp_low': 43.0, 'temp_high': 47.0, 'temp_safe_high': 50.0,
    'pressure_high': 15.0, 'flow_low': 0.05,
}
JUDGE_THRESHOLDS_FILE = os.path.join(
    os.path.dirname(__file__), '..', '模拟智能判定服务', 'thresholds.json')


def load_judge_thresholds():
    """读取判定服务阈值配置文件（不存在则返回默认值）"""
    th = dict(JUDGE_THRESHOLDS_DEFAULT)
    try:
        if os.path.exists(JUDGE_THRESHOLDS_FILE):
            with open(JUDGE_THRESHOLDS_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict):
                for key in JUDGE_THRESHOLDS_DEFAULT:
                    try:
                        th[key] = float(data[key])
                    except (TypeError, ValueError, KeyError):
                        pass
    except Exception as e:
        print(f"[WARN] 读取判定阈值配置失败: {e}")
    return th


def save_judge_thresholds(th):
    """保存判定服务阈值到配置文件"""
    try:
        os.makedirs(os.path.dirname(JUDGE_THRESHOLDS_FILE), exist_ok=True)
        with open(JUDGE_THRESHOLDS_FILE, 'w', encoding='utf-8') as f:
            json.dump(th, f, ensure_ascii=False, indent=2)
        return True, '判定阈值已保存'
    except Exception as e:
        return False, f'保存判定阈值失败: {e}'


@app.route('/api/judge/thresholds', methods=['GET'])
@jwt_required
def api_get_judge_thresholds():
    """获取判定服务阈值"""
    return wrap_response(load_judge_thresholds())


@app.route('/api/judge/thresholds', methods=['POST'])
@jwt_required
def api_update_judge_thresholds():
    """更新判定服务阈值（支持部分更新，校验基于合并后的完整配置）"""
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not data:
        return wrap_response(message='缺少请求数据', success=False, status=400)

    th = load_judge_thresholds()
    try:
        for key in JUDGE_THRESHOLDS_DEFAULT:
            if key in data:
                value = float(data[key])
                if not math.isfinite(value):
                    raise ValueError(f'{key} 不能是 NaN 或无穷值')
                th[key] = value
        if th['temp_high'] <= th['temp_low']:
            raise ValueError('温度上限必须大于温度下限')
        if 'temp_safe_high' in th and th['temp_safe_high'] <= th['temp_high']:
            raise ValueError('超温安全上限必须高于温度控制上限')
        if not 0 <= th['pressure_high'] <= PRESSURE_MAX:
            raise ValueError(f'压力上限必须在 0~{PRESSURE_MAX} kPa')
        if th['flow_low'] < 0:
            raise ValueError('流量下限不能为负')
    except (ValueError, TypeError, OverflowError) as e:
        return wrap_response(message=f'参数错误: {e}', success=False, status=400)

    ok, msg = save_judge_thresholds(th)
    if not ok:
        return wrap_response(message=msg, success=False, status=500)
    return wrap_response(th, msg)


@app.route('/api/judge/linkage/mode', methods=['GET'])
@jwt_required
def api_get_linkage_mode():
    """获取联动模式（confirm_mode: True=手动确认 / False=自动联动）"""
    return wrap_response({'confirm_mode': LINKAGE_CONFIRM_MODE})


@app.route('/api/judge/linkage/mode', methods=['POST'])
@jwt_required
def api_set_linkage_mode():
    """设置联动模式（现场可切换自动联动 / 手动确认）"""
    data = request.get_json(silent=True) or {}
    global LINKAGE_CONFIRM_MODE
    LINKAGE_CONFIRM_MODE = bool(data.get('confirm_mode', True))
    return wrap_response({'confirm_mode': LINKAGE_CONFIRM_MODE})


@app.route('/api/judge/linkage/confirm', methods=['POST'])
@jwt_required
def api_confirm_linkage():
    """用户确认执行待确认的联动动作"""
    data = request.get_json(silent=True) or {}
    try:
        device_id = int(data.get('device_id'))
    except (TypeError, ValueError):
        return wrap_response(message='无效设备', success=False, status=400)
    pending = pending_linkage.get(device_id)
    if not pending:
        return wrap_response(message='没有待确认的联动', success=False, status=400)
    act = data.get('action') or pending['action']
    ok, detail = _do_linkage(device_id, act)
    pending_linkage.pop(device_id, None)
    if not ok:
        return wrap_response(message=f'执行失败: {detail}', success=False, status=400)
    return wrap_response(message='联动已执行')


@app.route('/api/judge/linkage/reject', methods=['POST'])
@jwt_required
def api_reject_linkage():
    """用户拒绝待确认的联动动作"""
    data = request.get_json(silent=True) or {}
    try:
        device_id = int(data.get('device_id'))
    except (TypeError, ValueError):
        return wrap_response(message='无效设备', success=False, status=400)
    pending_linkage.pop(device_id, None)
    return wrap_response(message='已忽略')


# ==================== 判定记录查询 (赛题表2-3) ====================

@app.route('/api/devices/<int:device_id>/judge/records', methods=['GET'])
@jwt_required
def api_judge_records(device_id):
    """查询判定记录（支持时间范围"精确到秒"筛选）"""
    device, error = get_owned_device(device_id)
    if error:
        return error
    start = request.args.get('start')  # YYYY-MM-DD HH:MM:SS
    end = request.args.get('end')
    page = request.args.get('page', 1, type=int)
    per_page = min(request.args.get('per_page', 20, type=int), 100)
    result = get_judge_records(device_id, start, end, page, per_page)
    return wrap_response(result)


# ==================== 报警历史查询 (赛题表1-5) ====================

@app.route('/api/devices/<int:device_id>/alarm/history', methods=['GET'])
@jwt_required
def api_alarm_history(device_id):
    """查询报警历史（支持时间范围筛选）"""
    device, error = get_owned_device(device_id)
    if error:
        return error
    start = request.args.get('start')
    end = request.args.get('end')
    page = request.args.get('page', 1, type=int)
    per_page = min(request.args.get('per_page', 20, type=int), 100)
    result = get_alarm_history(device_id, start, end, page, per_page)
    return wrap_response(result)


# ==================== 全局异常处理（已在文件顶部定义）====================


# ==================== 大屏免登录模式 ====================

# 大屏只读Token（可通过环境变量配置）
DASHBOARD_READONLY_TOKEN = os.environ.get('DASHBOARD_READONLY_TOKEN', 'dashboard-readonly-2026')

@app.route('/api/dashboard/token')
def api_get_dashboard_token():
    """获取大屏只读Token（无需登录）"""
    return wrap_response({
        'token': DASHBOARD_READONLY_TOKEN,
        'expires': 'never',
        'permissions': ['read']
    })

def dashboard_jwt_required(f):
    """大屏专用认证：支持只读Token或正常JWT"""
    from functools import wraps
    @wraps(f)
    def decorated(*args, **kwargs):
        # 检查是否携带只读Token
        auth_header = request.headers.get('Authorization', '')
        if auth_header.startswith('Bearer '):
            token = auth_header[7:]
            if token == DASHBOARD_READONLY_TOKEN:
                # 只读Token，设置为只读用户
                g.user_id = 0
                g.readonly = True
                return f(*args, **kwargs)

        # 否则使用正常JWT认证
        return jwt_required(f)(*args, **kwargs)
    return decorated

@app.route('/api/dashboard/devices')
@dashboard_jwt_required
def api_dashboard_devices():
    """大屏获取设备列表（支持只读Token）"""
    devices = get_devices()
    result = []
    for dev in devices:
        enriched = enrich_device(dev)
        result.append(enriched)
    return wrap_response(result)

@app.route('/api/dashboard/devices/<int:device_id>/data')
@dashboard_jwt_required
def api_dashboard_device_data(device_id):
    """大屏获取设备数据（支持只读Token）"""
    per_page = request.args.get('per_page', 30, type=int)
    result = get_sensor_data(device_id, per_page=per_page)
    return wrap_response(result)

@app.route('/api/dashboard/devices/<int:device_id>/stats')
@dashboard_jwt_required
def api_dashboard_device_stats(device_id):
    """大屏获取统计数据（支持只读Token）"""
    hours = request.args.get('hours', 1, type=int)
    stats = get_stats(device_id, hours)
    return wrap_response(stats)


# ==================== 系统信息 API ====================

@app.route('/api/system/info')
def api_system_info():
    config = load_judge_config()
    mqtt_info = mqtt_manager.get_config_info()
    return wrap_response({
        'name': '水循环监控系统 API',
        'version': '4.0.0',
        'features': ['JWT认证', 'MQTT通信', '双路温度采集', 'WebSocket实时推送', '数据分析报表', '离线静态资源', '智能判定接口', '大屏免登录'],
        'mqtt': mqtt_info,
        'db_size_mb': get_db_size(),
        'device_count': len(get_devices()),
        'connected_devices': sum(1 for s in mqtt_manager.get_all_status().values() if s['connected']),
        'judge_api_configured': bool(config.get('api_url')),
        'judge_auto_submit': JUDGE_AUTO_SUBMIT,
        'judge_auto_interval': JUDGE_AUTO_INTERVAL
    })


# ==================== MQTT/串口兼容 API ====================

@app.route('/api/serial/ports')
@jwt_required
def api_detect_ports():
    ports = MqttManager.auto_detect_ports()
    return wrap_response(ports)


@app.route('/api/serial/auto-detect')
@jwt_required
def api_auto_detect_stm32():
    # MQTT模式下不需要自动检测，返回MQTT连接状态
    return wrap_response({'port': 'MQTT', 'connected': mqtt_manager.connected})


# ==================== WebSocket 事件 ====================
# WebSocket 用于服务端主动推送数据到前端（无需前端轮询）
# 前端通过 socket.io 库连接，收到 'sensor_update' 事件时刷新界面

@socketio.on('connect')
def handle_connect():
    """前端页面打开时触发"""
    print(f"[WS] 客户端已连接")
    emit('connected', {'status': 'ok'})


@socketio.on('disconnect')
def handle_disconnect():
    """前端页面关闭时触发"""
    print(f"[WS] 客户端已断开")


@socketio.on('subscribe')
def handle_subscribe(data):
    """客户端订阅设备数据 — 前端连接后发送 subscribe 请求，立即推送一次最新数据"""
    device_id = data.get('device_id')
    if device_id:
        dev = mqtt_manager.get_device(device_id)
        if dev and dev.latest_data:
            # latest_data 中 pressure 已是 kPa，仅做兼容性清洗
            latest = dict(dev.latest_data)
            latest['pressure'] = adc_to_kpa(latest.get('pressure', 0))
            with alarm_lock:
                alarm = alarm_cache.get(device_id, {})
            data_status = 'online' if dev.connected else ('offline' if dev.last_seen else 'no_data')
            last_seen = (datetime.fromtimestamp(dev.last_seen).isoformat(timespec='seconds')
                         if dev.last_seen else None)
            emit('sensor_update', {
                'device_id': device_id,
                'data': latest,
                'alarm': alarm,
                'connected': dev.connected,
                'data_status': data_status,
                'last_seen': last_seen
            })
        else:
            emit('sensor_update', {
                'device_id': device_id,
                'data': {'data_status': 'no_data', 'last_seen': None},
                'alarm': {},
                'connected': False,
                'data_status': 'no_data',
                'last_seen': None
            })


# ==================== 数据归档定时任务 ====================

def archive_scheduler():
    """每天凌晨执行数据归档（带日期防重入）"""
    last_run_date = None
    while True:
        try:
            now = datetime.now()
            if now.hour == 3 and last_run_date != now.date():
                last_run_date = now.date()
                try:
                    deleted = archive_old_data(days=7)
                    print(f"[ARCHIVE] 归档完成，清理 {deleted} 条旧数据")
                    size = get_db_size()
                    if size > 100:
                        print(f"[WARN] 数据库大小: {size}MB，建议清理")
                except Exception as e:
                    print(f"[ERROR] 数据归档失败: {e}")
        except Exception as e:
            print(f"[ERROR] 归档调度器异常: {e}")
        time.sleep(30)


# ==================== 启动 ====================
# 启动顺序很重要，按以下顺序执行：
# 1. 初始化数据库（创建表结构）
# 2. 注册认证路由（登录/注册/token刷新）
# 3. 启动MQTT客户端（连接Mosquitto Broker）
# 4. 注册已有设备到MQTT管理器
# 5. 启动数据处理队列消费者
# 6. 启动后台定时任务（归档、判定上报）

if __name__ == '__main__':
    print("=" * 60)
    print("   水循环监控系统 v4.0 - MQTT版")
    print("=" * 60)

    # 步骤1: 初始化SQLite数据库（如果表不存在则创建，如果表结构过时则迁移）
    init_db()
    print("[OK] 数据库初始化完成")

    # 步骤1.5: 收口上一进程遗留的"未解除"报警
    # 滞回状态 alarm_cache 是内存变量、不落盘 ⇒ 重启后若有报警仍在, 几秒内会重新
    # 触发一条新记录; 旧进程留下的 resolved=0 那条再没有下降沿来配对, 会永远显示
    # "报警中"。启动瞬间还没有新数据进入, 此刻统一收口最安全(不编造解除时刻)。
    try:
        stale = resolve_stale_alarm_history()
        if stale:
            print(f"[OK] 已收口上次运行遗留的未解除报警 {stale} 条")
    except Exception as e:
        print(f"[WARN] 遗留报警收口跳过: {e}")

    # 步骤2: 注册认证相关的API路由（/api/auth/*）
    register_auth_routes(app, mqtt_manager=mqtt_manager, on_data=on_device_data)
    print("[OK] JWT认证系统已加载")

    # 步骤3: 启动MQTT客户端，连接本地 Mosquitto Broker (localhost:1883)
    # on_data=on_device_data 表示收到传感器数据时调用 on_device_data 函数
    mqtt_ok = mqtt_manager.start(on_data=on_device_data)
    if mqtt_ok:
        print("[OK] MQTT客户端已启动")
    else:
        print("[WARN] MQTT连接失败，请检查Mosquitto是否运行")

    # 步骤4: 把数据库里已有的设备都注册到MQTT管理器
    # 这样 ESP8266 上线后发送数据，后端才能识别是哪个设备
    restored = connect_saved_devices()
    if restored:
        print(f"[OK] 已注册 {restored} 个设备到MQTT管理器")
    else:
        # 数据库无设备时自动创建默认设备；devices.user_id 是外键，先确保默认账号存在
        try:
            from models import get_devices as _get_devices
            from auth import ensure_default_user
            existing = _get_devices()
            if not existing:
                owner = ensure_default_user()
                owner_id = owner['id'] if owner else None
                did = create_device("水循环监控系统", user_id=owner_id)
                mqtt_manager.add_device(did, on_data=on_device_data)
                print(f"[OK] 已自动创建设备 (ID={did})")
                if owner:
                    print(f"[OK] 已创建默认账号: {owner['username']} / admin123 (请登录后尽快修改)")
        except Exception as e:
            # 自动建默认设备只是便利功能，失败也不能让后端起不来
            print(f"[WARN] 自动创建默认设备失败(不影响启动): {e}")

    print("[OK] 等待ESP8266上线...")

    # 步骤5: 启动数据处理队列消费者（在 SocketIO 后台线程中运行）
    # 这个线程不断从 data_queue 取数据，处理后通过 WebSocket 推送到前端
    socketio.start_background_task(process_data_queue)
    print("[OK] 数据处理队列已启动")

    # 步骤6: 启动后台定时任务
    # - archive_scheduler: 每天凌晨3点归档7天前的数据（按小时聚合，节省空间）
    # - judge_auto_submit_loop: 自动上报数据到判定服务（可选功能）
    archive_thread = threading.Thread(target=archive_scheduler, daemon=True)
    archive_thread.start()
    print("[OK] 数据归档定时任务已启动")

    judge_cfg = load_judge_config()
    if judge_cfg.get('api_url'):
        print(f"[OK] 判定服务已配置: {judge_cfg['api_url']}")
    judge_thread = threading.Thread(target=judge_auto_submit_loop, daemon=True)
    judge_thread.start()
    print(f"[OK] 智能判定自动上报线程已启动 (开关: {'ON' if JUDGE_AUTO_SUBMIT else 'OFF'}, 间隔: {JUDGE_AUTO_INTERVAL}s)")

    # 步骤7: 启动自动控制后台线程（温度闭环 + 安全联锁）
    # 安全联锁（超温/欠流/超压）始终生效；温度闭环由前端/API 的自动控制开关控制。
    auto_thread = threading.Thread(target=auto_control_loop, daemon=True)
    auto_thread.start()

    # 步骤8: 启动链路心跳线程（断网保护）
    # 固件收不到下行报文超过 LINK_TIMEOUT_MS 就会强制断加热棒，
    # 所以这个线程必须持续运行；它内部已做异常兜底，不会退出。
    link_thread = threading.Thread(target=link_heartbeat_loop, daemon=True)
    link_thread.start()

    print(f"\n[OK] 系统已启动")


    print(f"  主页: http://localhost:8080")
    print(f"  登录: http://localhost:8080/login")
    print(f"  大屏: http://localhost:8080/dashboard")
    print(f"  API:  http://localhost:8080/api/system/info")
    print("=" * 60)

    # 启动 Flask + SocketIO，监听全网卡 8080（与判定服务 5000 错开）
    socketio.run(app, host='0.0.0.0', port=8080, debug=False, allow_unsafe_werkzeug=True)
