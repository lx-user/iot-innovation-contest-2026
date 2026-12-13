"""
MQTT设备管理器 — 替代serial_manager.py
通过Mosquitto Broker与STM32通信

========== 本文件职责 ==========
1. 连接 Mosquitto MQTT Broker（localhost:1883）
2. 订阅 device/+/data（接收传感器数据）和 device/+/ack（设备上下线通知）
3. 发布 device/{id}/cmd（按设备发送控制命令给STM32）
4. 管理所有设备的在线状态（30秒超时自动标记离线）
5. 将收到的传感器数据解析后回调给 server.py

========== MQTT 主题说明 ==========
device/{id}/data : STM32 → 后端，传感器数据（JSON格式，按设备）
device/{id}/cmd  : 后端 → STM32，控制命令（JSON格式，按设备下发）
device/{id}/ack  : 双向，设备上下线通知（含遗嘱消息机制，按设备）
device/backend/ack : 后端自身上下线通告（独立字面主题）

========== 数据流向 ==========
STM32 发布 device/{id}/data → Mosquitto Broker → 本模块 _on_message()
→ _handle_sensor_data() → 解析JSON → 回调 server.py 的 on_device_data()

server.py 调用 send_command() → 本模块 publish device/{id}/cmd → STM32 收到 → 执行控制

========== 命令协议（v2 三路执行器 + 泵2调速） ==========
pump1_on/off      : 水泵1 开/关 → {"cmd":"pump1","val":1/0}
pump2_on/off      : 水泵2 开/关 → {"cmd":"pump2","val":1/0}
pump2_speed:<n>   : 水泵2 调速(0-100) → {"cmd":"pump2_speed","val":n}
heater_on/off     : 加热器 开/关 → {"cmd":"heater","val":1/0}
  模式和阈值不通过 MQTT 下发；当前 STM32 固件只解析三路执行器 + 泵2调速字段。
"""

import threading
import time
import json
import os
import re
from datetime import datetime

# 设备离线超时（秒）：超过此时间未收到数据，标记为离线
# 设备上报周期是 3s → 10s 相当于允许连丢 3 帧，既能快速反映断链，又不至于偶发丢包就误判
DEVICE_OFFLINE_TIMEOUT = 10
# 离线检测轮询间隔（秒）：越小，"离线"出现得越快（最坏 = 超时 + 本间隔）
DEVICE_OFFLINE_CHECK_INTERVAL = 2

# 设备在线状态监听器：server.py 注册后用于向 WebSocket 主动推送"离线/上线"
_status_listeners = []


def add_status_listener(callback):
    """注册设备在线状态变化回调 callback(device_id, status, last_seen)。"""
    if callback not in _status_listeners:
        _status_listeners.append(callback)


def _notify_status(device_id, status, last_seen=0):
    """通知所有监听器（回调内部异常不能影响检测线程）。"""
    for cb in list(_status_listeners):
        try:
            cb(device_id, status, last_seen)
        except Exception as exc:
            print(f"[WARN] 设备状态回调失败: {exc}")

try:
    import paho.mqtt.client as mqtt
except ImportError:
    mqtt = None
    print("[WARN] paho-mqtt未安装，请运行: pip install paho-mqtt")


class DeviceState:
    """单个设备的运行状态"""

    def __init__(self, device_id):
        self.device_id = device_id
        self.connected = False       # ESP8266是否在线
        self.latest_data = None      # 最新传感器数据
        self.last_seen = 0           # 最后收到数据的时间戳
        self.on_data = None          # 数据回调
        self.pump1_on = False        # 水泵1状态 (MOSFET PB3, 水槽一)
        self.pump2_on = False        # 水泵2状态 (继电器 PB13, 水槽二, 串流量传感器)
        self.heater_on = False       # 加热器状态 (继电器 PB15)
        # 待回执窗口: 发命令后 0.8s 内传感器帧不覆盖该执行器(挡在途旧帧),
        # 收到设备回执立即关闭窗口; 窗口外的帧一律"回执为准"
        self._cmd_cooldown = {'pump1': 0.0, 'pump2': 0.0, 'heater': 0.0}
        # 期望状态 + 重试: 发命令后记录期望值, 窗口后仍不符则重发一次
        self._cmd_expected = {'pump1': None, 'pump2': None, 'heater': None}
        self._cmd_retried = {'pump1': False, 'pump2': False, 'heater': False}


class MqttManager:
    """MQTT设备管理器"""

    def __init__(self, broker_host=None, broker_port=None):
        # 从环境变量或默认值读取MQTT配置
        self.broker_host = broker_host or os.environ.get('MQTT_BROKER_HOST', 'localhost')
        self.broker_port = broker_port or int(os.environ.get('MQTT_BROKER_PORT', '1883'))
        self.devices = {}            # {device_id: DeviceState}
        self.lock = threading.RLock()
        self.client = None
        self.connected = False
        self.on_data_global = None   # 全局数据回调

        # MQTT主题 — 与队友的 ESP8266 固件保持一致
        # 队友使用 OneNET 平台的 topic 命名规范
        # 数据主题用通配符 device/+/data，从主题中的设备标识解析 device_id，
        # 支持多设备；旧设备/桥仍可用 payload 里的 device_id 字段（优先级更高）。
        # 控制命令按设备下发: device/{device_id}/cmd (命令只发给指定设备)
        self.TOPIC_SENSOR = "device/+/data"      # ESP8266/桥 → 后端，传感器数据
        self.TOPIC_CONTROL = "device/+/cmd"      # 后端 → ESP8266，控制命令(订阅通配符)
        self.TOPIC_STATUS = "device/+/ack"       # 双向，上下线通知(订阅通配符)

    def _control_topic(self, device_id):
        """按设备ID构造控制命令发布主题"""
        return f"device/{device_id}/cmd"

    def _status_topic(self, device_id):
        """按设备ID构造状态通知发布主题"""
        return f"device/{device_id}/ack"

    def start(self, on_data=None):
        """启动MQTT客户端"""
        if mqtt is None:
            print("[ERROR] paho-mqtt未安装，无法启动MQTT")
            return False

        self.on_data_global = on_data

        # 使用 MQTT v3.1.1；Paho 2.x 使用 v2 回调，旧版回退到默认构造。
        try:
            self.client = mqtt.Client(
                mqtt.CallbackAPIVersion.VERSION2,
                client_id="flask_backend",
                protocol=mqtt.MQTTv311,
            )
        except (AttributeError, TypeError):
            self.client = mqtt.Client(client_id="flask_backend", clean_session=True)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message

        # 遗嘱消息（后端状态用独立字面主题，与设备 ack 区分）
        self._backend_status_topic = "device/backend/ack"
        self.client.will_set(self._backend_status_topic,
                             json.dumps({"source": "backend", "status": "offline"}),
                             qos=1, retain=True)

        try:
            print(f"[MQTT] 连接 {self.broker_host}:{self.broker_port} ...")
            self.client.connect(self.broker_host, self.broker_port, keepalive=60)
            self.client.loop_start()
            self._start_offline_checker()
            return True
        except Exception as e:
            print(f"[MQTT] 连接失败: {e}")
            return False

    def stop(self):
        """停止MQTT客户端"""
        self._stop_checker = True
        if self.client:
            self.client.publish(self._backend_status_topic,
                                json.dumps({"source": "backend", "status": "offline"}),
                                qos=1, retain=True)
            self.client.loop_stop()
            self.client.disconnect()

    def add_status_listener(self, callback):
        """注册设备在线状态变化回调（委托给模块级同名函数，兼容实例/模块两种调用）。"""
        add_status_listener(callback)
        return True

    def _start_offline_checker(self):
        """启动离线检测线程；判定离线后通知前端（通知放锁外）。"""
        self._stop_checker = False

        def _checker():
            while not self._stop_checker:
                time.sleep(DEVICE_OFFLINE_CHECK_INTERVAL)
                now = time.time()
                went_offline = []
                with self.lock:
                    for did, dev in self.devices.items():
                        if dev.connected and dev.last_seen > 0:
                            if now - dev.last_seen > DEVICE_OFFLINE_TIMEOUT:
                                dev.connected = False
                                went_offline.append((did, dev.last_seen))
                for did, seen in went_offline:
                    print(f"[MQTT] 设备 {did} 超时离线 (>{DEVICE_OFFLINE_TIMEOUT}s未响应)")
                    _notify_status(did, 'offline', seen)

        t = threading.Thread(target=_checker, daemon=True)
        t.start()

    def _on_connect(self, client, userdata, flags, rc, properties=None):
        """连接成功回调（兼容 paho-mqtt v1 和 v2）"""
        if not getattr(rc, 'is_failure', rc != 0):
            self.connected = True
            print("[MQTT] 已连接到Mosquitto Broker")

            # 订阅传感器数据、控制命令通道和设备上下线状态
            client.subscribe(self.TOPIC_SENSOR, qos=1)
            client.subscribe(self.TOPIC_CONTROL, qos=1)
            client.subscribe(self.TOPIC_STATUS, qos=1)
            print(f"[MQTT] 已订阅: {self.TOPIC_SENSOR}, {self.TOPIC_CONTROL}, {self.TOPIC_STATUS}")

            # 发布上线消息（后端自身用独立字面主题）
            client.publish(self._backend_status_topic,
                           json.dumps({"source": "backend", "status": "online"}),
                           qos=1, retain=True)
        else:
            print(f"[MQTT] 连接失败, rc={rc}")

    def _on_disconnect(self, client, userdata, rc, *args):
        """断开连接回调"""
        self.connected = False
        if getattr(rc, 'is_failure', rc != 0):
            print(f"[MQTT] 意外断开, rc={rc}, 自动重连中...")
        else:
            print("[MQTT] 已断开")

    def _is_sensor_topic(self, topic):
        """判断是否为 device/<设备标识>/data 形式的传感器数据主题"""
        if not topic or not topic.startswith('device/') or not topic.endswith('/data'):
            return False
        middle = topic[len('device/'):-len('/data')]
        return bool(middle) and '/' not in middle

    def _is_sub_status_topic(self, topic):
        """判断是否为 device/<设备标识>/ack 形式的设备状态主题"""
        if not topic or not topic.startswith('device/') or not topic.endswith('/ack'):
            return False
        middle = topic[len('device/'):-len('/ack')]
        return bool(middle) and '/' not in middle

    @staticmethod
    def _topic_device_id(topic):
        """从 device/<设备标识>/data 主题中解析数字设备号，解析失败返回 None"""
        m = re.match(r'^device/([^/]+)/data$', topic or '')
        if not m:
            return None
        try:
            return int(m.group(1))
        except (TypeError, ValueError):
            return None

    def _on_message(self, client, userdata, msg):
        """收到消息回调"""
        try:
            topic = msg.topic
            payload = json.loads(msg.payload.decode('utf-8'))

            if self._is_sensor_topic(topic):
                self._handle_sensor_data(payload, topic)
            elif self._is_sub_status_topic(topic):
                self._handle_status(payload, topic)

        except json.JSONDecodeError:
            print(f"[MQTT] JSON解析失败: {msg.payload}")
        except Exception as e:
            print(f"[MQTT] 消息处理异常: {e}")

    def _handle_sensor_data(self, payload, topic=None):
        """处理传感器数据 — 这是整个系统数据流的核心入口

        兼容两种 JSON 格式：
        格式A（队友ESP8266）: {"msgId":54,"temp":27.0}
        格式B（完整版）: {"device_id":1,"temp_in":25.5,"temp_out":26.0,"flow":1.2,"pressure":2048,"event":"正常","mode":"自动"}

        处理流程:
        1. 安全解析浮点数（防止None/NaN/字符串导致崩溃）
        2. 计算平均温度 = (进水温度 + 出水温度) / 2
        3. 追加水泵/加热器状态（由 send_command 追踪）
        4. 更新设备状态（connected=True, last_seen=当前时间）
        5. 触发回调：server.py 的 on_device_data() → 入队 → 存库 → WebSocket推送
        """
        import math

        def safe_float(val):
            """安全浮点数转换；非法值返回 None，由整帧校验拒绝。"""
            try:
                if val is None:
                    return None
                f = float(val)
                return None if (math.isnan(f) or math.isinf(f)) else f
            except (ValueError, TypeError):
                return None

        # 兼容两种格式：队友的 {"temp":27} 和完整的 {"temp_in":25,"temp_out":26}
        if "temp" in payload and "temp_in" not in payload:
            # 队友格式：只有单个 temp，同时赋给 temp_in 和 temp_out
            temp_val = safe_float(payload.get("temp"))
            temp_in = temp_val
            temp_out = temp_val
        else:
            temp_in = safe_float(payload.get("temp_in", payload.get("temperature_in")))
            temp_out = safe_float(payload.get("temp_out", payload.get("temperature_out")))

        pressure = safe_float(payload.get("pressure"))
        flow = safe_float(payload.get("flow"))
        if (temp_in is None or temp_out is None or pressure is None or flow is None
                or not -50.0 <= temp_in <= 150.0
                or not -50.0 <= temp_out <= 150.0
                or not 0.0 <= pressure <= 20.7
                or flow < 0.0):
            print(f"[MQTT] 拒绝非法传感器数据: {payload}")
            return

        # 事件/模式兼容：STM32_1 用英文（OK/Manual/Auto），统一转为中文
        event_raw = str(payload.get("event") or "正常")
        mode_raw = str(payload.get("mode") or "手动")
        event_map = {"OK": "正常", "TempHi": "温度过高", "TempLo": "温度过低",
                     "PresHi": "压力过高", "FlowLo": "流量过低"}
        mode_map = {"Manual": "手动", "Auto": "自动"}
        event = event_map.get(event_raw, event_raw)
        mode = mode_map.get(mode_raw, mode_raw)

        data = {
            'temperature_in': temp_in,
            'temperature_out': temp_out,
            'temperature': round((temp_in + temp_out) / 2, 2),
            'flow': round(flow, 3),
            'pressure': round(pressure, 3),
            'event': event,
            'mode': mode,
            'timestamp': datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        }

        # 泵1占空比 0-100 (桥已映射 p1s→pump1_speed, 兼容直连 p1s)
        p1s_raw = payload.get("pump1_speed", payload.get("p1s"))
        try:
            p1s = int(p1s_raw) if p1s_raw is not None else (100 if payload.get("pump1") else 0)
            data['pump1_speed'] = 100 if p1s > 100 else (0 if p1s < 0 else p1s)
        except (TypeError, ValueError):
            data['pump1_speed'] = 100 if bool(payload.get("pump1")) else 0

        # 泵2占空比 0-100 (桥已映射 p2s→pump2_speed, 兼容直连 p2s)
        p2s_raw = payload.get("pump2_speed", payload.get("p2s"))
        try:
            p2s = int(p2s_raw) if p2s_raw is not None else (100 if payload.get("pump2") else 0)
            data['pump2_speed'] = 100 if p2s > 100 else (0 if p2s < 0 else p2s)
        except (TypeError, ValueError):
            data['pump2_speed'] = 100 if bool(payload.get("pump2")) else 0

        # 从 payload 或主题解析 device_id（payload 优先，主题兜底，默认 1）
        # 修复: 上行帧不带 device_id 时，按 topic device/<id>/data 归属到对应设备
        raw_id = payload.get("device_id")
        if raw_id is None:
            raw_id = self._topic_device_id(topic)
        try:
            device_id = int(raw_id) if raw_id is not None else 1
        except (TypeError, ValueError):
            print(f"[MQTT] 拒绝非法 device_id: {payload.get('device_id')}")
            return
        with self.lock:
            if device_id not in self.devices:
                self.devices[device_id] = DeviceState(device_id)
            dev = self.devices[device_id]
            # 执行器状态以硬件回执为准：
            # 1) 发命令后进入 0.8s 待回执窗口，窗口内在途旧帧不覆盖乐观值；
            # 2) 窗口内收到一致回执立即采纳（固件 ≤200ms 回一帧）。
            # 窗口外的帧一律覆盖本地跟踪值, 从根上消除"回显慢 / 状态不跟手"。
            now = time.time()
            CMD_COOLDOWN_S = 0.8   # 待回执窗口, 远小于一个 3s 上报周期
            retry_queue = []       # 锁内不能调 send_command, 先收集后执行
            for key in ('pump1', 'pump2', 'heater'):
                if key not in payload:
                    continue       # 帧里没带该字段 → 不臆造, 沿用上一状态
                hw_state  = bool(payload[key])
                expected  = dev._cmd_expected.get(key)
                retried   = dev._cmd_retried.get(key, False)
                in_window = (now - dev._cmd_cooldown.get(key, 0)) < CMD_COOLDOWN_S

                if expected is not None and hw_state == expected:
                    # 回执到达 → 立即采纳并关闭窗口
                    setattr(dev, key + '_on', hw_state)
                    dev._cmd_expected[key] = None
                    dev._cmd_retried[key]  = False
                    dev._cmd_cooldown[key] = 0
                elif in_window:
                    # 窗口内、回执尚未到达 → 暂时沿用跟踪值(挡一下在途旧帧)
                    pass
                elif expected is not None and not retried:
                    # 窗口结束仍未对上 → 重试一次(应对 EMI / 丢包)
                    dev._cmd_retried[key]  = True
                    dev._cmd_cooldown[key] = now
                    retry_queue.append((device_id, key + ('_on' if expected else '_off')))
                    print(f"[MQTT] ⚠ 状态不符, 自动重试: {key} (期望={expected}, 实际={hw_state})")
                else:
                    # 无待确认命令, 或已重试过 → 回执为准
                    setattr(dev, key + '_on', hw_state)
                    dev._cmd_expected[key] = None
                    dev._cmd_retried[key]  = False

            # 输出帧统一口径: 用"已确认的本地状态"(等于硬件回执, 仅在
            # 0.8s 待回执窗口内短暂等于乐观值), 保证前端三路字段始终齐备
            data['pump1'] = dev.pump1_on
            data['pump2'] = dev.pump2_on
            data['heater'] = dev.heater_on
            dev.latest_data = data
            recovered = not dev.connected   # 由"离线/未连"→在线, 前端需要立刻改回在线
            dev.connected = True
            dev.last_seen = time.time()

        # 锁外执行重试 (send_command 内部会获取锁, 不能嵌套)
        for did, retry_cmd in retry_queue:
            self.send_command(did, retry_cmd)

        # send_command 成功分支会复位 _cmd_retried，这里补回标记，
        # 保证"窗口结束后只重试一次，之后以硬件回执为准"
        if retry_queue:
            with self.lock:
                for did, retry_cmd in retry_queue:
                    key = retry_cmd.split('_', 1)[0]   # pump1 / pump2 / heater
                    d = self.devices.get(did)
                    if d is not None:
                        d._cmd_retried[key] = True

        # 锁外通知：首次上报 / 断链后恢复，让前端立即把状态改回"在线"
        if recovered:
            _notify_status(device_id, 'online', dev.last_seen)

        # 触发回调
        if self.on_data_global:
            self.on_data_global(device_id, data)

    def _handle_status(self, payload, topic=None):
        """处理ESP8266状态消息"""
        source = payload.get("source", "")
        status = payload.get("status", "")

        if source == "backend":
            return  # 忽略自己发的消息

        raw_id = payload.get("device_id")
        if raw_id is None:
            raw_id = self._topic_device_id(topic)
        try:
            device_id = int(raw_id) if raw_id is not None else 1  # 默认单设备
        except (TypeError, ValueError):
            device_id = 1
        changed = None
        with self.lock:
            if device_id not in self.devices:
                self.devices[device_id] = DeviceState(device_id)
            dev = self.devices[device_id]

            # 仅在状态真正翻转时通知前端，避免重复推送
            if status == "online" and not dev.connected:
                dev.connected = True
                changed = 'online'
                print(f"[MQTT] 设备 {device_id} 上线")
            elif status == "offline" and dev.connected:
                dev.connected = False
                changed = 'offline'
                print(f"[MQTT] 设备 {device_id} 离线")

        if changed:
            _notify_status(device_id, changed, dev.last_seen)

    def add_device(self, device_id, port=None, baudrate=None, on_data=None, on_alarm=None):
        """添加设备（兼容SerialManager接口，port参数忽略）"""
        with self.lock:
            if device_id not in self.devices:
                self.devices[device_id] = DeviceState(device_id)
            if on_data:
                self.devices[device_id].on_data = on_data
        print(f"[MQTT] 添加设备 {device_id}")
        return True

    def remove_device(self, device_id):
        """移除设备"""
        with self.lock:
            if device_id in self.devices:
                del self.devices[device_id]
                print(f"[MQTT] 移除设备 {device_id}")
                return True
        return False

    def get_device(self, device_id):
        """获取设备状态（线程安全）"""
        with self.lock:
            return self.devices.get(device_id)

    def send_command(self, device_id, cmd):
        """发送控制命令到ESP8266

        命令协议（action 字符串 → MQTT JSON）：
        pump1_on/off   → {"cmd":"pump1","val":1/0}
        pump1_speed    → {"cmd":"pump1_speed","val":<0-100>}  泵1调速
        pump2_on/off   → {"cmd":"pump2","val":1/0}
        pump2_speed    → {"cmd":"pump2_speed","val":<0-100>}  泵2调速
        heater_on/off  → {"cmd":"heater","val":1/0}
        模式与阈值不下发，当前固件只支持三路执行器 + 双泵调速。
        """
        if not self.client or not self.connected:
            print("[MQTT] 未连接，无法发送命令")
            return False

        # 命令映射：action 字符串 → STM32 UART_ProcessCommand 期望的 JSON
        # STM32 用 json_get_int(line, "\"pump1\"") 精确匹配字段名
        cmd_map = {
            'pump1_on':   {"cmd": "pump1", "val": 1},
            'pump1_off':  {"cmd": "pump1", "val": 0},
            'pump2_on':   {"cmd": "pump2", "val": 1},
            'pump2_off':  {"cmd": "pump2", "val": 0},
            'heater_on':  {"cmd": "heater", "val": 1},
            'heater_off': {"cmd": "heater", "val": 0},
        }

        # 泵调速命令: "pumpX_speed:<percent>"
        speed_payload = None
        if cmd.startswith('pump1_speed:'):
            try:
                speed = int(cmd.split(':', 1)[1])
            except (TypeError, ValueError):
                return False
            if not 0 <= speed <= 100:
                return False
            speed_payload = {"cmd": "pump1_speed", "val": speed}
        elif cmd.startswith('pump2_speed:'):
            try:
                speed = int(cmd.split(':', 1)[1])
            except (TypeError, ValueError):
                return False
            if not 0 <= speed <= 100:
                return False
            speed_payload = {"cmd": "pump2_speed", "val": speed}

        if speed_payload is not None:
            payload_data = speed_payload
        else:
            # 优先用映射表，找不到则用原始单字符格式
            payload_data = cmd_map.get(cmd, {"cmd": cmd})

        payload = json.dumps(payload_data)
        topic = self._control_topic(device_id)   # device/{id}/cmd 只发给指定设备
        result = self.client.publish(topic, payload, qos=1)

        if result.rc == 0:  # MQTT_ERR_SUCCESS
            print(f"[MQTT] 命令已发送: {cmd}")
            # 发送成功后才更新本地状态缓存，避免与硬件不同步
            with self.lock:
                if device_id in self.devices:
                    dev = self.devices[device_id]
                    now = time.time()
                    if cmd == 'pump1_on':   dev.pump1_on = True; dev._cmd_cooldown['pump1'] = now; dev._cmd_expected['pump1'] = True; dev._cmd_retried['pump1'] = False
                    elif cmd == 'pump1_off': dev.pump1_on = False; dev._cmd_cooldown['pump1'] = now; dev._cmd_expected['pump1'] = False; dev._cmd_retried['pump1'] = False
                    elif cmd == 'pump1_speed:0': dev.pump1_on = False; dev._cmd_cooldown['pump1'] = now; dev._cmd_expected['pump1'] = False; dev._cmd_retried['pump1'] = False
                    elif cmd.startswith('pump1_speed:'):
                        dev.pump1_on = (speed > 0); dev._cmd_cooldown['pump1'] = now; dev._cmd_expected['pump1'] = None; dev._cmd_retried['pump1'] = False
                    elif cmd == 'pump2_on':  dev.pump2_on = True; dev._cmd_cooldown['pump2'] = now; dev._cmd_expected['pump2'] = True; dev._cmd_retried['pump2'] = False
                    elif cmd == 'pump2_off': dev.pump2_on = False; dev._cmd_cooldown['pump2'] = now; dev._cmd_expected['pump2'] = False; dev._cmd_retried['pump2'] = False
                    elif cmd == 'pump2_speed:0': dev.pump2_on = False; dev._cmd_cooldown['pump2'] = now; dev._cmd_expected['pump2'] = False; dev._cmd_retried['pump2'] = False
                    elif cmd.startswith('pump2_speed:'):
                        dev.pump2_on = (speed > 0); dev._cmd_cooldown['pump2'] = now; dev._cmd_expected['pump2'] = None; dev._cmd_retried['pump2'] = False
                    elif cmd == 'heater_on': dev.heater_on = True; dev._cmd_cooldown['heater'] = now; dev._cmd_expected['heater'] = True; dev._cmd_retried['heater'] = False
                    elif cmd == 'heater_off': dev.heater_on = False; dev._cmd_cooldown['heater'] = now; dev._cmd_expected['heater'] = False; dev._cmd_retried['heater'] = False
            return True
        else:
            print(f"[MQTT] 命令发送失败: {result.rc}")
            return False

    def send_heartbeat(self, device_id):
        """下发链路心跳（断网保护依据）。

        心跳必须由后端发（后端→MQTT→bridge→串口全链路活才到得了固件）；QoS=0 尽力而为，避免断线积压。
        """
        if not self.client or not self.connected:
            return False
        payload = json.dumps({"cmd": "hb", "val": 1})
        result = self.client.publish(self._control_topic(device_id), payload, qos=0)
        return result.rc == 0

    def send_threshold(self, temp_high=None, temp_low=None, pressure_high=None, temp_diff=None):
        """保留兼容入口，但不向当前 STM32 下发未实现的阈值协议。"""
        print("[MQTT] 当前固件不支持阈值下发，阈值仅由后端保存和判断")
        return False

    def get_all_status(self):
        """获取所有设备状态"""
        with self.lock:
            return {
                did: {
                    'connected': dev.connected,
                    'port': 'MQTT',
                    'latest_data': dev.latest_data
                }
                for did, dev in self.devices.items()
            }

    @staticmethod
    def auto_detect_ports():
        """兼容接口，MQTT不需要检测串口"""
        return [{'device': 'MQTT', 'description': 'MQTT Broker连接', 'hwid': 'N/A'}]

    @staticmethod
    def auto_detect_stm32(baudrate=115200, timeout=2):
        """兼容接口，MQTT不需要自动检测"""
        return None

    def get_config_info(self):
        """获取MQTT配置信息（用于系统信息API）"""
        return {
            'broker_host': self.broker_host,
            'broker_port': self.broker_port,
            'connected': self.connected,
            'device_count': len(self.devices)
        }
