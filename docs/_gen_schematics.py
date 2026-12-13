# -*- coding: utf-8 -*-
"""生成水循环系统原理图 + 控制系统接线图 (SVG)，再转 PDF/PNG 交付。

更新内容 (与实际硬件/固件一致, 2026-09-17 核对):
  - 水泵1 = PB3  N-MOSFET 低端驱动, 三挡调速 0/50/100
  - 水泵2 = PB13 N-MOSFET 低端驱动, 与水泵1 共用同一条 500Hz 载波
          (两泵都由 TIM3 1kHz 中断内 2 分频驱动, 只有 0/50/100 三挡)
          ⚠ 旧的"泵1 软件PWM + 泵2 TIM1_CH1N 硬件PWM"方案已废弃:
            20kHz 中断抢 DS18B20 时序, 且 CH1N 是 OC1REF 反相、占空比语义反了。
  - 压力传感器 = MSP20, AO 输出 0~3V 接 PA6 (ADC1_CH6), 上电零点校准
  - 流量传感器 = YF401, PA8
          ⚠ 旧的"EXTI 下降沿 + ISR 里忙等 6µs 测脉宽"已废弃, 改为:
            PA8 接 TIM1_CH1 输入捕获(上升沿), 配 EXTI(下降沿)记时刻,
            两者相减 = 低电平宽度, >= 60µs 才计一个脉冲(ISR 零忙等)
  - 加热棒 = 220V 继电器 PB15
  - 双 DS18B20 温度 (PA1 / PB5), OLED (PB6/PB7), USART2 (PA2/PA3)
"""
import os

OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "技能赛提交文件")
OUT_DIR = os.path.abspath(OUT_DIR)
os.makedirs(OUT_DIR, exist_ok=True)

FONT = "'Microsoft YaHei','PingFang SC','Noto Sans CJK SC',sans-serif"
PIPE = "#1e88e5"
PIPE_W = 5
TANK_FILL = "#e3f2fd"
TANK_STROKE = "#1565c0"
CTRL = "#546e7a"
CTRL_DASH = "#757575"

COMP = {
    "pump":  {"fill": "#fff3e0", "stroke": "#ef6c00", "icon": "🚰"},
    "pump2": {"fill": "#ffe0b2", "stroke": "#e65100", "icon": "🚰"},
    "flow":  {"fill": "#e8f5e9", "stroke": "#2e7d32", "icon": "💧"},
    "press": {"fill": "#fce4ec", "stroke": "#c62828", "icon": "📊"},
    "heat":  {"fill": "#ffebee", "stroke": "#d32f2f", "icon": "🔥"},
    "temp":  {"fill": "#e0f7fa", "stroke": "#00838f", "icon": "🌡"},
    "relay": {"fill": "#f3e5f5", "stroke": "#6a1b9a", "icon": "⚡"},
    "mcu":   {"fill": "#eef1f5", "stroke": "#263238", "icon": "🖥"},
    "oled":  {"fill": "#ede7f6", "stroke": "#4527a0", "icon": "🖥"},
}


def _e(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class Svg:
    """带阴影/渐变/图例等美化能力的 SVG 画布"""

    def __init__(self, w, h):
        self.w, self.h = w, h
        self.parts = []
        self.defs = []
        self.defs.append(
            '<marker id="arrow" viewBox="0 0 10 10" refX="8" refY="5" '
            'markerWidth="8" markerHeight="8" orient="auto-start-reverse">'
            '<path d="M 0 0 L 10 5 L 0 10 z" fill="%s"/></marker>' % PIPE
        )
        self.defs.append(
            '<marker id="arrow2" viewBox="0 0 10 10" refX="8" refY="5" '
            'markerWidth="8" markerHeight="8" orient="auto">'
            '<path d="M 0 0 L 10 5 L 0 10 z" fill="%s"/></marker>' % PIPE
        )
        self.defs.append(
            '<filter id="shadow" x="-10%" y="-10%" width="130%" height="130%">'
            '<feDropShadow dx="2" dy="3" stdDeviation="3" flood-color="#00000033"/></filter>'
        )
        self.defs.append(
            '<linearGradient id="bg" x1="0" y1="0" x2="0" y2="1">'
            '<stop offset="0%" stop-color="#ffffff"/>'
            '<stop offset="100%" stop-color="#f2f7fb"/></linearGradient>'
        )

    def text(self, x, y, s, size=14, anchor="middle", weight="normal",
             fill="#1a1a1a", rotate=None, family=None):
        fam = family or FONT
        rot = f' transform="rotate({rotate} {x} {y})"' if rotate else ""
        self.parts.append(
            f'<text x="{x}" y="{y}" font-family="{fam}" font-size="{size}" '
            f'text-anchor="{anchor}" font-weight="{weight}" fill="{fill}"{rot}>{_e(s)}</text>'
        )

    def rect(self, x, y, w, h, fill="#fff", stroke="#333", sw=2, rx=6, dash=None,
             shadow=False, grad=False):
        d = f' stroke-dasharray="{dash}"' if dash else ""
        sh = ' filter="url(#shadow)"' if shadow else ""
        fl = ' url(#bg)' if grad else fill
        self.parts.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" '
            f'fill="{fl}" stroke="{stroke}" stroke-width="{sw}"{d}{sh}/>'
        )

    def line(self, x1, y1, x2, y2, color=PIPE, w=PIPE_W, dash=None, arrow=None):
        d = f' stroke-dasharray="{dash}"' if dash else ""
        a = f' marker-end="url(#{arrow})"' if arrow else ""
        self.parts.append(
            f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" '
            f'stroke="{color}" stroke-width="{w}" stroke-linecap="round"{d}{a}/>'
        )

    def poly(self, pts, color, w=2, dash=None, arrow=None):
        d = f' stroke-dasharray="{dash}"' if dash else ""
        a = f' marker-end="url(#{arrow})"' if arrow else ""
        p = " ".join(f"{x},{y}" for x, y in pts)
        self.parts.append(
            f'<polyline points="{p}" fill="none" stroke="{color}" '
            f'stroke-width="{w}" stroke-linejoin="round"{d}{a}/>'
        )

    def circle(self, x, y, r, fill="#fff", stroke=PIPE, sw=2.5):
        self.parts.append(
            f'<circle cx="{x}" cy="{y}" r="{r}" fill="{fill}" stroke="{stroke}" '
            f'stroke-width="{sw}" filter="url(#shadow)"/>'
        )

    def component(self, cx, cy, w, h, kind, name, sub=None, size=15, badge=None):
        c = COMP.get(kind, {"fill": "#fff", "stroke": "#333"})
        self.rect(cx - w / 2, cy - h / 2, w, h, fill=c["fill"], stroke=c["stroke"],
                  sw=2, shadow=True)
        self.text(cx, cy - (8 if sub else 2), name, size=size, weight="bold", fill=c["stroke"])
        if sub:
            self.text(cx, cy + 16, sub, size=11.5, fill="#555")
        if badge:
            self.text(cx, cy + h / 2 + 18, badge, size=11, fill=c["stroke"], weight="bold")

    def save(self, name):
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.w} {self.h}" '
            f'width="{self.w}" height="{self.h}">'
            "<defs>" + "".join(self.defs) + "</defs>"
            f'<rect x="0" y="0" width="100%" height="100%" fill="url(#bg)"/>'
            + "".join(self.parts) + "</svg>"
        )
        path = os.path.join(OUT_DIR, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(svg)
        print("生成:", path)


def _header(s, title, subtitle):
    s.rect(0, 0, s.w, 110, fill="#0d3c61", stroke="#0d3c61", sw=0, rx=0)
    s.text(s.w / 2, 50, title, size=27, weight="bold", fill="#ffffff")
    s.text(s.w / 2, 78, subtitle, size=15, fill="#cfe3f5")


# ============================ 图1：水循环系统原理图 ============================
def gen_loop():
    s = Svg(1240, 840)
    _header(s, "小型闭环水循环加热与监测处理系统 · 原理图",
            "2026 湖南省物联网应用创新竞赛 · 技能赛 B 套")
    top, bot = 180, 560

    # ---- 双水槽 ----
    s.rect(40, 165, 190, 330, fill=TANK_FILL, stroke=TANK_STROKE, sw=3, rx=14, shadow=True)
    s.text(135, 315, "水槽01", size=22, weight="bold", fill=TANK_STROKE)
    s.text(135, 340, "进水侧", size=12, fill="#555")
    s.circle(135, 165, 9)
    s.text(135, 148, "进水口", size=12, fill=TANK_STROKE)
    s.circle(135, 495, 9)
    s.text(135, 530, "出水口", size=12, fill=TANK_STROKE)

    s.rect(1010, 165, 190, 330, fill="#e8f5e9", stroke="#2e7d32", sw=3, rx=14, shadow=True)
    s.text(1105, 315, "水槽02", size=22, weight="bold", fill="#2e7d32")
    s.text(1105, 340, "出水侧", size=12, fill="#555")
    s.circle(1105, 165, 9)
    s.text(1105, 148, "进水口", size=12, fill="#2e7d32")
    s.circle(1105, 495, 9)
    s.text(1105, 530, "出水口", size=12, fill="#2e7d32")

    # ---- 主管路 (水槽01出水 → 右侧元件 → 水槽02 → 底部回水 → 水槽01) ----
    s.line(135, 495, 135, bot)                    # 槽01 出水下行
    s.line(135, bot, 1105, bot, arrow="arrow")    # 底部主管 (左→右)
    s.line(1105, bot, 1105, 495)                  # 槽02 底部上行 → 出水口
    # 回水支路: 槽02 顶部 → 左侧顶部 → 槽01 进水口
    s.line(1105, 165, 1105, top, dash="8,5")      # 槽02 顶部上行
    s.line(1105, top, 135, top, arrow="arrow", dash="8,5")  # 顶部回水 (右→左)
    s.line(135, top, 135, 165)                    # 槽01 进水下行

    # ---- 主回路元件 (水槽01 → 水槽02 方向) ----
    s.component(300, bot, 120, 66, "pump", "水泵1", sub="PB3 N-MOSFET", badge="三挡调速 0/50/100")
    s.component(455, bot, 120, 66, "flow", "流量传感器", sub="YF401 · PA8", badge="脉冲÷98")
    s.component(610, bot, 120, 66, "press", "压力传感器", sub="MSP20 · PA6", badge="5V供电·0~3V")
    s.component(775, bot, 120, 66, "heat", "加热模块", sub="加热棒 PB15", badge="220V继电器")
    s.component(930, bot, 120, 66, "temp", "出水温度", sub="DS18B20 #2 · PB5")

    # ---- 回水支路元件 ----
    s.component(300, top, 120, 66, "pump2", "水泵2", sub="PB13 N-MOSFET", badge="三挡调速 0/50/100")
    s.component(610, top, 120, 66, "temp", "进水温度", sub="DS18B20 #1 · PA1")

    # ---- 控制部分 ----
    s.rect(300, 630, 120, 44, fill=COMP["relay"]["fill"], stroke=COMP["relay"]["stroke"], sw=2)
    s.text(360, 658, "继电器 K1 · 加热", size=13, weight="bold", fill=COMP["relay"]["stroke"])
    s.rect(930, 630, 120, 44, fill=COMP["relay"]["fill"], stroke=COMP["relay"]["stroke"], sw=2)
    s.text(990, 658, "继电器 · 泵1 MOSFET", size=12, weight="bold", fill=COMP["relay"]["stroke"])

    s.rect(430, 715, 380, 96, fill=COMP["mcu"]["fill"], stroke=COMP["mcu"]["stroke"],
           sw=2.5, rx=12, shadow=True)
    s.text(620, 752, "控制器 STM32F103C8T6", size=18, weight="bold", fill="#263238")
    s.text(620, 778, "采集传感数据 · 温度闭环 · 安全联锁 · 下发控制", size=12, fill="#555")

    # 控制信号 (虚线)
    s.line(360, 620, 360, 630, color=CTRL_DASH, w=2, dash="5,4")
    s.line(990, 620, 990, 630, color=CTRL_DASH, w=2, dash="5,4")
    s.poly([(360, 674), (360, 690), (520, 690), (520, 715)], CTRL_DASH, w=2, dash="5,4")
    s.poly([(990, 674), (990, 690), (700, 690), (700, 715)], CTRL_DASH, w=2, dash="5,4")
    s.text(530, 694, "加热通断", size=11, fill=CTRL_DASH)
    s.text(690, 694, "泵1/泵2 驱动", size=11, fill=CTRL_DASH)

    # ---- 图例 ----
    lx, ly = 900, 630
    s.rect(lx - 10, ly - 10, 330, 120, fill="#fafafa", stroke="#bbb", sw=1.5, rx=8)
    s.text(lx + 6, ly + 12, "图例", size=14, weight="bold", fill="#333", anchor="start")
    s.line(lx, ly + 34, lx + 34, ly + 34, color=PIPE, w=4, arrow="arrow2")
    s.text(lx + 46, ly + 39, "水管 / 水流方向", size=12, fill="#333", anchor="start")
    s.line(lx, ly + 58, lx + 34, ly + 58, color=PIPE, w=4, dash="8,5")
    s.text(lx + 46, ly + 63, "回水管", size=12, fill="#333", anchor="start")
    s.line(lx, ly + 82, lx + 34, ly + 82, color=CTRL_DASH, w=2, dash="5,4")
    s.text(lx + 46, ly + 87, "控制信号线", size=12, fill="#333", anchor="start")
    s.text(lx + 6, ly + 108, "⚡ = 带继电器/MOS 功率驱动", size=12, fill="#555", anchor="start")

    s.save("水循环系统原理图.svg")


# ============================ 图2：控制系统电气接线图 ============================
def gen_wiring():
    s = Svg(1240, 880)
    _header(s, "控制系统电气接线图 (STM32F103C8T6)",
            "2026 湖南省物联网应用创新竞赛 · 技能赛 B 套")

    mcu_x, mcu_y, mcu_w, mcu_h = 430, 130, 380, 600
    s.rect(mcu_x, mcu_y, mcu_w, mcu_h, fill=COMP["mcu"]["fill"], stroke=COMP["mcu"]["stroke"],
           sw=3, rx=12, shadow=True)
    s.text(mcu_x + mcu_w / 2, mcu_y + 32, "STM32F103C8T6", size=20, weight="bold", fill="#263238")
    s.text(mcu_x + mcu_w / 2, mcu_y + 58, "主控制器", size=13, fill="#555")

    pins_in = [
        ("PA1", "进水温度 DS18B20 #1", 185),
        ("PB5", "出水温度 DS18B20 #2", 250),
        ("PA6", "压力 MSP20 (ADC1_CH6)", 315),
        ("PA8", "流量 YF401 (TIM1_CH1 捕获)", 380),
        ("PB6/PB7", "OLED 显示屏 (I2C)", 445),
        ("PA2/PA3", "USART2 → USB-TTL", 510),
    ]
    pins_out = [
        ("PB3", "水泵1 (N-MOSFET·三挡)", 185),
        ("PB13", "水泵2 (N-MOSFET·三挡)", 250),
        ("PB15", "加热棒 (220V继电器)", 315),
    ]

    for pin, name, y in pins_in:
        s.line(mcu_x, y, mcu_x - 60, y, color=CTRL, w=2)
        s.circle(mcu_x, y, 5, fill=CTRL, stroke=CTRL)
        s.text(mcu_x - 70, y + 4, pin, size=13, weight="bold", fill="#0d3c61", anchor="end")
    for pin, name, y in pins_out:
        s.line(mcu_x + mcu_w, y, mcu_x + mcu_w + 60, y, color=CTRL, w=2)
        s.circle(mcu_x + mcu_w, y, 5, fill=CTRL, stroke=CTRL)
        s.text(mcu_x + mcu_w + 70, y + 4, pin, size=13, weight="bold", fill="#0d3c61", anchor="start")

    # 左侧传感器
    s.component(150, 185, 170, 60, "temp", "进水温度传感器", sub="DS18B20 #1 · PA1")
    s.component(150, 250, 170, 60, "temp", "出水温度传感器", sub="DS18B20 #2 · PB5")
    s.component(150, 315, 170, 60, "press", "压力传感器", sub="MSP20 · PA6", badge="5V供电·0~3V")
    s.component(150, 380, 170, 60, "flow", "流量传感器", sub="YF401 · PA8", badge="Q=脉冲÷98")
    s.component(150, 445, 170, 60, "oled", "OLED 显示屏", sub="PB6/PB7 I2C")
    s.component(150, 510, 170, 60, "press", "USB-TTL", sub="PA2/PA3", badge="→ bridge.py")

    # 右侧执行器
    s.component(1070, 185, 170, 60, "pump", "水泵1 驱动", sub="PB3 N-MOSFET", badge="三挡调速 0/50/100")
    s.component(1070, 250, 170, 60, "pump2", "水泵2 驱动", sub="PB13 N-MOSFET", badge="三挡调速 0/50/100")
    s.component(1070, 315, 170, 60, "relay", "加热棒继电器", sub="PB15", badge="220V 大功率")

    # 连线
    for i, (_, name, y) in enumerate(pins_in):
        s.line(150 + 85, y, mcu_x - 60, y, color=CTRL, w=1.8)
    for i, (_, name, y) in enumerate(pins_out):
        s.line(mcu_x + mcu_w + 60, y, 1070 - 85, y, color=CTRL, w=1.8)

    s.text(150, 130, "传感器输入", size=15, weight="bold", fill="#0d3c61")
    s.text(1070, 130, "执行器输出", size=15, weight="bold", fill="#0d3c61")

    # ---- 底部接线说明 (更新为实际硬件) ----
    s.rect(60, 620, 1120, 240, fill="#fafafa", stroke="#bbb", sw=1.5, rx=10)
    notes = [
        "接线说明（与实际硬件一致）：",
        "① 两路 DS18B20 单总线各接 4.7kΩ 上拉到 3.3V，分别接 PA1（进水）/ PB5（出水）。",
        "② 压力传感器 MSP20：5V 供电，AO 输出 0~3V 接 PA6 (ADC1_CH6)，P(kPa)=ADC×6.2672×3.3÷4096（零点上电校准，表压）。",
        "③ 流量传感器 YF401：5V 供电，霍尔脉冲输出接 PA8（TIM1_CH1 输入捕获测脉宽，内部上拉），脉宽 ≥60µs 才计一个脉冲，Q(L/min)=每秒脉冲÷98。",
        "④ 水泵1 = PB3 N-MOSFET 低端驱动，三挡调速 0/50/100（TIM3 1kHz 中断内 2 分频 → 500Hz 载波）。",
        "⑤ 水泵2 = PB13 N-MOSFET 低端驱动，与水泵1 共用同一条 500Hz 载波；管路串联流量传感器 YF401。",
        "⑥ 加热棒为 220V 大功率负载，必须经继电器（PB15 高电平吸合）控制，注意用电安全。",
        "⑦ USART2 (PA2/PA3) 经 USB-TTL 连接上位机 bridge.py，再转发至 MQTT (Mosquitto)。",
    ]
    for i, n in enumerate(notes):
        s.text(90, 660 + i * 26, n, size=13, fill="#333", anchor="start")

    s.save("控制系统电气接线图.svg")


if __name__ == "__main__":
    gen_loop()
    gen_wiring()
    print("全部生成到:", OUT_DIR)
