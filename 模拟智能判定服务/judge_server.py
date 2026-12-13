# -*- coding: utf-8 -*-
"""
2026年物联网技能赛模拟赛题 配套：模拟智能判定服务
=================================================
仅使用 Python 标准库（无需 pip install 任何依赖，可在断网赛场运行）。

接口地址：http://127.0.0.1:5000/judge
请求方式：POST
请求体 JSON：
    temp1    : 水槽水温（数值，℃）
    temp2    : 加热模块出口水温（数值，℃）
    pressure : 管道压力（数值，kPa）
    flow     : 管道流量（数值，L/min）
返回 JSON：
    code    : 0 表示判定成功，非 0 表示判定失败
    status  : normal / temp_high / temp_low / pressure_abnormal / flow_abnormal
    message : 判定结论文字说明
    action  : keep / stop_heating / start_heating / start_pump / stop_pump

说明（接口返回 action）：
    - pressure_abnormal → stop_pump      超压保护：停泵
    - flow_abnormal     → start_pump     欠流保护：开水泵恢复循环
    - temp_high         → stop_heating   超温/温度过高：停加热
    - temp_low          → start_heating  低温：启加热
    - normal            → keep           正常：保持

    阈值配置：
        与本服务同目录的 thresholds.json（可手动编辑，或与后端 alarm_config 保持一致）。
        每次判定前都会重新读取该文件，修改后无需重启服务即可立即生效。
        若文件不存在或格式错误，则使用下方 DEFAULT_THRESHOLDS。

运行方式：
    python judge_server.py
"""

import json
import os
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ---------------- 默认阈值（与后端 alarm_config 默认值保持一致） ----------------
# 温度闭环目标 45±2℃：temp_low=43 启加热，temp_high=47 停加热（滞环）
# temp_safe_high=50 为超温安全上限（独立于闭环上限）
DEFAULT_THRESHOLDS = {
    "temp_low": 43.0,         # 水温下限（℃）
    "temp_high": 47.0,        # 水温控制上限（℃）
    "temp_safe_high": 50.0,   # 超温安全上限（℃）
    "pressure_high": 15.0,    # 压力上限（kPa）
    "flow_low": 0.05,         # 流量下限（L/min）
}

HOST = "127.0.0.1"
PORT = 5000

THRESHOLDS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "thresholds.json")


def load_thresholds():
    """读取 thresholds.json；不存在或格式错误时用默认值。

    每次判定前调用，因此修改文件后无需重启服务即可生效（模拟"用户更改阈值"）。
    """
    cfg = dict(DEFAULT_THRESHOLDS)
    try:
        with open(THRESHOLDS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        for key in cfg:
            if key in data and isinstance(data[key], (int, float)):
                cfg[key] = float(data[key])
    except (OSError, ValueError):
        pass
    return cfg


def judge(temp1, temp2, pressure, flow):
    """按优先级判定：超压 > 超温 > 低温 > 高温 > 欠流 > 正常（温度优先于流量）。"""
    th = load_thresholds()
    temp_low = th["temp_low"]
    temp_high = th["temp_high"]
    temp_safe_high = th["temp_safe_high"]
    pressure_high = th["pressure_high"]
    flow_low = th["flow_low"]

    # 1) 超压保护：压力超过上限 → 停止水泵
    if pressure_high > 0 and pressure > pressure_high:
        return ("pressure_abnormal",
                f"超压保护：管道压力 {pressure} kPa 超过上限 {pressure_high} kPa，停止水泵检查管路",
                "stop_pump")

    t_max = max(temp1, temp2)
    t_min = min(temp1, temp2)

    # 2) 超温保护：温度超过安全上限 → 立即切断加热
    if temp_safe_high > 0 and t_max > temp_safe_high:
        return ("temp_high",
                f"超温保护：水温 {t_max} ℃ 超过安全上限 {temp_safe_high} ℃，立即切断加热模块",
                "stop_heating")

    # 3) 温度闭环（下限）：水温低于下限 → 启动加热（优先于流量，不被欠流遮挡）
    if temp_low > 0 and t_min < temp_low:
        return ("temp_low",
                f"水温 {t_min} ℃ 低于下限 {temp_low} ℃，启动加热模块",
                "start_heating")

    # 4) 温度闭环（上限）：水温高于控制上限 → 停止加热
    if temp_high > 0 and t_max > temp_high:
        return ("temp_high",
                f"水温 {t_max} ℃ 高于控制上限 {temp_high} ℃，停止加热模块",
                "stop_heating")

    # 5) 欠流保护：流量低于安全阈值 → 开水泵恢复循环
    if flow_low > 0 and flow < flow_low:
        return ("flow_abnormal",
                f"欠流保护：管道流量 {flow} L/min 低于安全阈值 {flow_low} L/min，启动水泵恢复循环",
                "start_pump")

    # 6) 正常
    return ("normal",
            f"系统运行正常（水温 {temp1}/{temp2} ℃，压力 {pressure} kPa，流量 {flow} L/min）",
            "keep")


class JudgeHandler(BaseHTTPRequestHandler):
    server_version = "MockJudgeServer/1.0"

    def _send_json(self, http_code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(http_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        # 根路径显示接口说明；/thresholds 显示当前生效阈值（便于自查）
        if self.path in ("/", "/index.html"):
            th = load_thresholds()
            html = (
                "<html><head><meta charset='utf-8'><title>模拟智能判定服务</title></head><body>"
                "<h2>模拟智能判定服务已启动</h2>"
                "<p>接口地址：POST http://127.0.0.1:5000/judge</p>"
                "<p>请求体示例：{\"temp1\": 42.5, \"temp2\": 38.2, \"pressure\": 105.3, \"flow\": 1.8}</p>"
                f"<p>当前阈值：{json.dumps(th, ensure_ascii=False)}</p>"
                "<p>阈值文件：同目录 thresholds.json（编辑后即时生效）</p>"
                "</body></html>"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
        elif self.path == "/thresholds":
            self._send_json(200, {"code": 0, "thresholds": load_thresholds()})
        else:
            self._send_json(404, {"code": 404, "message": "Not Found"})

    def do_POST(self):
        if self.path != "/judge":
            self._send_json(404, {"code": 404, "message": "Not Found, please POST /judge"})
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            temp1 = float(data["temp1"])
            temp2 = float(data["temp2"])
            pressure = float(data["pressure"])
            flow = float(data["flow"])
        except Exception as exc:  # 请求体缺失/格式错误
            self._send_json(400, {
                "code": 1,
                "message": f"请求格式错误：{exc}。请求体须为 JSON，包含 temp1、temp2、pressure、flow 四个数值字段",
            })
            return

        status, message, action = judge(temp1, temp2, pressure, flow)
        result = {"code": 0, "status": status, "message": message, "action": action}
        # 控制台打印每次判定日志，模拟现场服务的运行状态
        print(f"[{datetime.now().strftime('%H:%M:%S')}] "
              f"temp1={temp1} temp2={temp2} pressure={pressure} flow={flow} "
              f"-> {status} / {action}")
        self._send_json(200, result)

    def log_message(self, fmt, *args):  # 关闭默认访问日志，保持控制台整洁
        pass


def main():
    th = load_thresholds()
    server = ThreadingHTTPServer((HOST, PORT), JudgeHandler)
    print("=" * 60)
    print(" 模拟智能判定服务已启动")
    print(f" 接口地址: http://{HOST}:{PORT}/judge  (POST)")
    print(f" 阈值: 温度 {th['temp_low']}~{th['temp_high']} ℃ (安全 {th['temp_safe_high']} ℃),"
          f" 压力 ≤{th['pressure_high']} kPa, 流量 ≥{th['flow_low']} L/min")
    print(f" 阈值文件: {THRESHOLDS_FILE}")
    print(" 修改阈值后无需重启，服务每次判定前自动重读")
    print(" 按 Ctrl+C 停止服务")
    print("=" * 60)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n服务已停止")


if __name__ == "__main__":
    main()
