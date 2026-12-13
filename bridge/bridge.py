#!/usr/bin/env python3
"""USB-TTL to MQTT bridge for the STM32 water circulation system.

Uplink: STM32 JSON line -> canonical MQTT sensor payload (device/{id}/data).
Downlink: backend MQTT command envelope -> STM32 JSON line (device/{id}/cmd).
Commands: pump1/pump2/heater on|off, pump2_speed {val:0-100}.
"""

import json
import sys
import threading
import time

import paho.mqtt.client as mqtt
import serial


FIELD_MAP = {
    "ti": "temp_in",
    "to": "temp_out",
    "pr": "pressure",
    "fl": "flow",
    "ev": "event",
    "md": "mode",
    "p1": "pump1",
    "p1s": "pump1_speed",
    "p2": "pump2",
    "p2s": "pump2_speed",
    "ht": "heater",
}


def _control_topic(device_id):
    """按设备号构造命令订阅主题: device/{id}/cmd"""
    return f"device/{device_id}/cmd"


def _data_topic(device_id):
    """按设备号构造数据发布主题: device/{id}/data"""
    return f"device/{device_id}/data"


def remap_fields(stm32_data):
    """Map compact firmware field names to the backend-compatible names."""
    return {FIELD_MAP.get(key, key): value for key, value in stm32_data.items()}


def _convert_cmd_for_stm32(payload):
    """Convert {cmd, val} to the exact JSON fields parsed by the firmware."""
    try:
        data = json.loads(payload)
    except (TypeError, json.JSONDecodeError):
        return ""
    cmd = data.get("cmd")
    if cmd == "hb":
        # 链路心跳（后端每 2s 一条）：转成固件能识别的极简行。
        # 固件对它的唯一处理是"刷新链路计时"（见 main.c UART_ProcessCommand），
        # 字段名 hb 不匹配 pump1/pump2/heater/pumpX_speed 中任何一个，
        # 所以不会被误当成控制命令执行。
        return '{"hb":1}'
    if cmd in ("pump1_speed", "pump2_speed"):
        # 泵调速: {"cmd":"pumpX_speed","val":60} → {"pumpX_speed":60}
        try:
            speed = int(data.get("val"))
        except (TypeError, ValueError, OverflowError):
            return ""
        if not 0 <= speed <= 100:
            return ""
        return json.dumps({cmd: speed}, separators=(",", ":"))
    if cmd not in {"pump1", "pump2", "heater"}:
        return ""
    if "val" not in data or data["val"] is None:
        return ""
    value = data["val"]
    if isinstance(value, bool):
        value = int(value)
    try:
        value = int(value)
    except (TypeError, ValueError, OverflowError):
        return ""
    if value not in (0, 1):
        return ""
    return json.dumps({cmd: value}, separators=(",", ":"))


class SerialMqttBridge:
    def __init__(self, port, baudrate, broker_host, broker_port=1883):
        self.port = port
        self.baudrate = baudrate
        self.broker_host = broker_host
        self.broker_port = broker_port
        self.device_id = 1
        self.ser = None
        self.running = False
        try:
            self.mqtt = mqtt.Client(
                mqtt.CallbackAPIVersion.VERSION2,
                client_id="serial_bridge",
                protocol=mqtt.MQTTv311,
            )
        except (AttributeError, TypeError):
            self.mqtt = mqtt.Client(client_id="serial_bridge")
        self.mqtt.on_connect = self._on_connect
        self.mqtt.on_message = self._on_message

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        if not getattr(reason_code, "is_failure", reason_code != 0):
            cmd_topic = _control_topic(self.device_id)
            client.publish(cmd_topic, "", retain=True)
            client.subscribe(cmd_topic, qos=1)
            print(f"[MQTT] Connected to {self.broker_host}:{self.broker_port}")
            print(f"[MQTT] 订阅命令主题: {cmd_topic}")
        else:
            print(f"[MQTT] Connection failed: {reason_code}")

    def _on_message(self, client, userdata, msg):
        try:
            payload = msg.payload.decode("utf-8").strip()
            if not payload:
                return
            converted = _convert_cmd_for_stm32(payload)
            if not converted:
                print(f"[WARN] Ignoring invalid or unsupported command: {payload[:80]}")
                return
            if self.ser and self.ser.is_open:
                self.ser.write((converted + "\n").encode("utf-8"))
                if converted != '{"hb":1}':     # 心跳每 2s 一条，不刷日志
                    print(f"[DOWN] {payload} -> {converted}")
        except Exception as exc:
            print(f"[ERROR] Downlink failed: {exc}")

    def _ensure_serial(self):
        """检查串口连接，断开时自动重连（USB-TTL 松动后恢复）"""
        if self.ser and getattr(self.ser, 'is_open', False):
            return True
        try:
            self.ser = serial.Serial(self.port, self.baudrate, timeout=0.1)
            print(f"[SERIAL] Reconnected {self.port}")
            return True
        except serial.SerialException as exc:
            print(f"[SERIAL] Reconnect failed: {exc}")
            return False

    def _serial_reader(self):
        buffer = b""
        while self.running:
            try:
                if not self._ensure_serial():   # 断线自动重连
                    time.sleep(1)
                    continue
                waiting = self.ser.in_waiting
                buffer += self.ser.read(waiting if waiting else 1)
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    line = line.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    try:
                        payload = json.loads(line)
                    except (TypeError, json.JSONDecodeError):
                        # 固件的诊断打印（如 "[LINK] lost -> HEATER_OFF"）本来就不是
                        # JSON，属正常输出，不当异常告警，只做信息提示。
                        if line.startswith("["):
                            print(f"[FW] {line[:80]}")
                        else:
                            print(f"[WARN] Ignoring non-JSON UART line: {line[:80]}")
                        continue
                    if not isinstance(payload, dict):
                        continue
                    payload = remap_fields(payload)
                    # 注入 device_id，让后端能正确归属到对应设备（上行帧本身无此字段）
                    payload["device_id"] = self.device_id
                    self.mqtt.publish(_data_topic(self.device_id), json.dumps(payload, separators=(",", ":")), qos=1)
            except serial.SerialException as exc:
                print(f"[SERIAL] Error: {exc}")
                try:
                    if self.ser and self.ser.is_open:
                        self.ser.close()
                except Exception:
                    pass
                self.ser = None          # 触发 _ensure_serial 重连
                time.sleep(1)
            except Exception as exc:
                # 兜底：串口外的一切异常都吃掉继续循环，避免线程静默退出
                print(f"[ERROR] 串口读取线程异常, 1s 后继续: {exc!r}")
                time.sleep(1)

    def start(self):
        self.running = True
        self.ser = serial.Serial(self.port, self.baudrate, timeout=0.1)
        self.mqtt.connect(self.broker_host, self.broker_port, keepalive=60)
        self.mqtt.loop_start()
        threading.Thread(target=self._serial_reader, daemon=True).start()
        print("[BRIDGE] Running. Press Ctrl+C to stop.")
        try:
            while self.running:
                time.sleep(1)
        except KeyboardInterrupt:
            self.stop()

    def stop(self):
        self.running = False
        if self.ser and self.ser.is_open:
            self.ser.close()
        self.mqtt.loop_stop()
        self.mqtt.disconnect()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="USB-TTL to MQTT bridge for the STM32 water circulation system."
    )
    parser.add_argument("port", help="串口号，例如 COM3")
    parser.add_argument("baudrate", type=int, help="波特率，例如 115200")
    parser.add_argument("mqtt_host", help="MQTT Broker 地址")
    parser.add_argument("mqtt_port", type=int, nargs="?", default=1883, help="MQTT 端口")
    parser.add_argument("--device-id", type=int, default=1,
                        help="STM32 设备号，转发时注入 device_id 字段（默认 1）")
    args = parser.parse_args()

    bridge = SerialMqttBridge(args.port, args.baudrate, args.mqtt_host, args.mqtt_port)
    bridge.device_id = args.device_id
    bridge.start()
