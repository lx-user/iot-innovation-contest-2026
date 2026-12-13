# 水循环监控系统 — 前后端对接文档

## 一、硬件引脚总览

### 执行器

| 名称 | 引脚 | 驱动方式 | 控制逻辑 |
|------|------|----------|----------|
| **水泵1** | PB3 | N-MOSFET 低端驱动（普通推挽 GPIO） | 三挡调速 0 / 50 / 100 % |
| **水泵2** | PB13 | N-MOSFET 低端驱动（普通推挽 GPIO） | 三挡调速 0 / 50 / 100 %，串联流量传感器 |
| **加热棒** | PB15 | 继电器 | 高电平=吸合, 低电平=断开 |

> ⚠️ 历史版本 README 曾写「水泵2=PB14 继电器」或「水泵2=TIM1_CH1N 硬件 PWM」，**均已过时**。
> 当前以 `config.h` / `pump.h` 为准：两泵都是**普通推挽 GPIO**，共用一个 TIM3 1kHz 更新中断
> （ISR 内 2 分频 → 500Hz 载波）实现三挡调速；**TIM1 已完全空闲，其 CH1 改用于流量输入捕获**（见下）。

### 传感器

| 传感器 | 引脚 | 说明 |
|--------|------|------|
| DS18B20 #1 | PA1 | 进水温度 |
| DS18B20 #2 | PB5 | 出水温度 |
| YF401 流量 | PA8 | 霍尔脉冲：EXTI8 记下降沿 + TIM1_CH1 捕获上升沿测脉宽（≥60µs 才计数），Q(L/min)=每秒脉冲÷98 |
| 压力传感器 | PA6 | ADC1_CH6 |

### 通信

| 模块 | 引脚 | 说明 |
|------|------|------|
| USART2 → USB-TTL | PA2/PA3 | 115200-8N1 |
| OLED | PB6/PB7 | 软件 I2C 128x64 |

---

## 二、网络配置

| 项目 | 值 | 说明 |
|------|-----|------|
| 串口 | USB-TTL | STM32 USART2 → 队友电脑 bridge.py |
| 波特率 | 115200 | |
| MQTT Broker | 队友电脑 IP | bridge 转发到 Mosquitto |
| MQTT 端口 | 1883 | |

---

## 三、MQTT 主题

| 方向 | 主题 | 用途 |
|------|------|------|
| 设备→云端 | `device/{id}/data` | 传感器数据上报 (每 3 秒) |
| 云端→设备 | `device/{id}/cmd` | 远程控制指令下发 |

---

## 四、数据上报格式 (设备 → 云端)

**Topic:** `device/{id}/data`
**周期:** 每 3 秒

> ⚠️ 以下为固件 `main.c` `Data_Upload()` 的**实际输出**（全名字段，无 msgId/event/mode）。

```json
{
  "temp_in": 25.0,
  "temp_out": 26.5,
  "pressure": 12.0,
  "flow": 3.50,
  "pump1": 1,
  "pump2": 0,
  "p2s": 100,
  "heater": 0
}
```

| 字段 | 类型 | 说明 |
|------|------|------|
| `temp_in` | float | 进水温度 ℃ |
| `temp_out` | float | 出水温度 ℃ |
| `pressure` | float | 压力 kPa |
| `flow` | float | 瞬时流量 L/min |
| `pump1` | int | 水泵1 0=关 1=开 |
| `pump2` | int | 水泵2 0=关 1=开 (speed>0 即为开) |
| `p2s` | int | 水泵2 当前占空比 0-100 |
| `heater` | int | 加热棒 0=关 1=开 |

> 固件**不上报** `event`/`mode`/`msgId`——事件与模式由服务器端判定逻辑负责。

---

## 五、远程控制指令 (云端 → 设备)

**Topic:** `device/{id}/cmd`

### 5.1 控制执行器

```json
// 水泵1
{"cmd":"pump1", "val":1}   // 开
{"cmd":"pump1", "val":0}   // 关

// 水泵2 (数字开关)
{"cmd":"pump2", "val":1}   // 开(恢复上次速度)
{"cmd":"pump2", "val":0}   // 关

// 水泵2 调速：固件把任意百分比吸附到三挡 (0<x<75→50, >=75→100, <=0→0)
{"cmd":"pump2_speed", "val":60}   // 实际按 50% 挡运行

// 加热棒
{"cmd":"heater", "val":1}  // 开
{"cmd":"heater", "val":0}  // 关
```

### 5.2 切换工作模式（⚠️ 当前简化版固件不支持，见下）

```json
{"cmd":"mode", "val":"auto"}     // 自动模式 (加热棒温控, 水泵手动)
{"cmd":"mode", "val":"manual"}   // 手动模式 (全部手动控制)
```

> 说明：当前 `main.c` 的 `UART_ProcessCommand` 只解析 `pump1/pump2/pump2_speed/heater`，
> **不支持 mode/threshold 命令**。工作模式与阈值判定全部在服务器端完成，固件只上报数据 + 执行执行器命令。

### 5.3 修改阈值（⚠️ 当前简化版固件不支持）

```json
{
  "cmd": "threshold",
  "tempHigh": 50,
  "tempLow": 5,
  "pressureHigh": 15
}
```

> 说明：阈值修改请走后端 API `/api/devices/<id>/alarm/config`，由服务器保存并用于判定/报警，
> 不下发给 STM32。

---

## 六、工作模式说明

> 当前简化版固件没有本地模式状态机（无按键/无 mode 命令）。"手动/自动"只是传感器数据里
> 上报给服务器的一个只读字段，模式与自动控制逻辑（加热温控、联动）全部在服务器端完成。

- 固件默认上报 `mode:"Manual"`，恒定为手动，由服务器端 `Mode_Set` / 判定联动逻辑控制执行器。

---

## 七、赛场快速配置

修改 `User/config.h` 中以下宏即可:

```c
#define UART_BAUDRATE       115200   // 串口波特率（bridge 对接）
#define REPORT_INTERVAL_S   3        // 上报周期 (秒)
#define YF401_FREQ_TO_FLOW  98.0f    // 流量计: Q(L/min)=每秒脉冲÷98（YF-S401 规格 5880 脉冲/升）
#define YF401_MIN_VALID_LPM 0.05f    // 低于此值按 0 显示（⚠ 别填 1.0，那是量程下限不是截止点）
#define YF401_MIN_PULSE_US      60u  // 有效脉冲最小低电平宽度（TIM1_CH1 捕获测宽，抗 EMI）
#define YF401_MAX_PULSE_US      60000u // 有效脉冲最大低电平宽度（>60ms 判陈旧捕获/配错边沿）
#define YF401_MIN_INTERVAL_US   200u // 相邻有效脉冲最小间隔（抗成串干扰脉冲）
#define YF401_GATE_PUMP2_ONLY   1    // 只在泵2运行时计流量（1=开 0=旧行为）
#define PUMP_GEAR_HALF_PCT   50      // 半速挡
#define PUMP_GEAR_FULL_PCT   100     // 满速挡
#define PUMP_GEAR_SPLIT      75      // 分界：0<x<75 → 半速；>=75 → 满速
#define PUMP_PWM_ISR_HZ      1000    // TIM3 更新中断 1kHz；ISR 内 2 分频 → 500Hz 载波
#define LINK_PROTECT_ENABLE  1       // 串口心跳断链保护（断链 10s 强制断加热棒）
#define LINK_TIMEOUT_MS      10000u  // 心跳超时（后端每 2s 发一次 hb）
#define DISPLAY_OLED_ENABLE  1       // OLED 本地显示开关
```

> 报警阈值不在固件里，改后端 `/api/devices/<id>/alarm/config`。

---

## 八、注意事项

1. **PB3 已关闭 JTAG**: 代码中关闭了 JTAG 保留 SWD，用 ST-Link 烧录调试不受影响。
2. **两泵都是三挡调速**: PB3 / PB13 均为普通推挽 GPIO，共用一个 TIM3 1kHz 更新中断（ISR 内 2 分频 → 500Hz 载波），
   挡位 0 / 50 / 100。**TIM1 已不再用于水泵**，其 CH1 改作流量输入捕获。
3. **流量传感器**: 没接水管时水泵启动可能因电机 EMI 出假读数。已做四道过滤（2026-09-18 由三道扩充）：
   ① **配对校验**（上升沿之前必须先来下降沿，挡"陈旧时刻戳绕回"的假脉冲）
   ② **脉宽区间** `[60µs, 60ms]`（TIM1_CH1 捕获测宽，ISR 内零忙等；下界挡毛刺、上界挡陈旧捕获）
   ③ **间隔消抖**（相邻有效脉冲 <200µs 丢弃）
   ④ `YF401_GATE_PUMP2_ONLY` 门控（只在泵2 运行时计时，泵停读数立即归零）。
   **现场验证：开泵2 有读数、只开泵1 必须恒 0.00。**
4. **串口心跳断链保护**: 后端每 2s 下发 `{"cmd":"hb","val":1}`，固件超 `LINK_TIMEOUT_MS`(10s) 未收到就强制关加热棒
   （**水泵保留**继续散热），链路恢复后**不自动重开**加热。⚠ 心跳由**后端**发，故后端重启 >10s 会触发断热；
   升级到带心跳的固件时**必须同时重启 bridge**（旧 bridge 不认 `hb` 会丢弃）。
5. **上报协议**: STM32 → USB-TTL(bridge.py) → MQTT `device/{id}/data`，命令走 `device/{id}/cmd`。
