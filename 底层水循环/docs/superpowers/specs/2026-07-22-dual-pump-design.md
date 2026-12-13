# Dual Pump + Manual Key Control Design

> 历史设计说明：本文件记录 2026-07-22 的 PA8/PA9 双泵改线方案，不是当前固件的接线依据。当前工程以 `User/config.h` 和 `User/main.c` 为准：水泵1=`PB3`、水泵2=`PB13`、加热棒=`PB15`、流量传感器=`PA8`。请勿按本文件改线。

**Date:** 2026-07-22
**Project:** STM32F103 水循环监控系统
**Goal:** 添加第二个水泵（抽水），引脚均衡分布到两块面包板，手动模式下按键独立控制各设备

---

## 一、引脚映射（最终）

### 左排 Header → 面包板A

| 引脚 | 功能 | 类型 | 说明 |
|---|---|---|---|
| PA8 | Pump_Fill（注水泵） | DO | GPIO 直驱，高电平有效 |
| PA9 | Pump_Drain（抽水泵） | DO | GPIO 直驱，高电平有效 |
| PA10 | KEY_PUMP_FILL | DI | 上拉输入，注水泵启停按键 |
| PA11 | KEY_PUMP_DRAIN | DI | 上拉输入，抽水泵启停按键 |
| PB12 | KEY2（加热棒） | DI | 上拉输入，加热棒启停按键 |
| PB15 | Relay/Heater | DO | 低电平触发，光耦隔离 |
| PB5 | DS18B20_2（出水温度） | OneWire | 4.7kΩ 上拉 |
| PB6 | OLED_SCL | DO | 软件 I2C |
| PB7 | OLED_SDA | OD | 软件 I2C |
| PB8 | HX711_SCK（预留） | DO | 称重传感器 |
| PB9 | HX711_DT（预留） | DI | 称重传感器 |

### 右排 Header → 面包板B

| 引脚 | 功能 | 类型 | 说明 |
|---|---|---|---|
| PA1 | DS18B20_1（进水温度） | OneWire | 4.7kΩ 上拉 |
| PA2 | USART2_TX → ESP8266 | AF | 硬件固定 |
| PA3 | USART2_RX ← ESP8266 | AF | 硬件固定 |
| PA4 | ESP8266_RST | DO | 低电平复位 |
| PA6 | Pressure ADC | AI | ADC1_CH6，硬件固定 |
| PB1 | KEY1（模式切换） | DI | 上拉输入 |
| PB0 | YF401（流量传感器） | DI | 上拉输入 + EXTI0 |
| PB10 | DHT11（预留） | I/O | 温湿度传感器 |

### 统计

- 左排: 11 脚（含 2 预留）
- 右排: 8 脚
- 右排大部分为硬件固定脚（USART2/ADC/EXTI），无法移动，已是最优分布

---

## 二、按键布局与功能（共 4 键）

| 按键 | 引脚 | 面包板 | 功能 |
|---|---|---|---|
| KEY1 | PB1 | B | 短按：手动/自动模式切换 |
| KEY2 | PB12 | A | 手动模式下：加热棒 启/停 toggle |
| KEY_PUMP_FILL | PA10 | A | 手动模式下：注水泵 启/停 toggle |
| KEY_PUMP_DRAIN | PA11 | A | 手动模式下：抽水泵 启/停 toggle |

按键逻辑：
- 短按 toggle 对应设备
- 消抖 20ms，防重触发
- 手动→自动切换时，两个水泵自动停止（安全复位）

---

## 三、控制模式

### 手动模式（MODE_MANUAL）
- KEY2 → toggle 加热棒（继电器）
- KEY_PUMP_FILL → toggle 注水泵
- KEY_PUMP_DRAIN → toggle 抽水泵
- **两泵互锁**：启动任一泵前自动停止另一泵，禁止同时运行

### 自动模式（MODE_AUTO）
- 加热棒：温度阈值自动控制（逻辑不变）
- 水泵：不自动控制，进入自动模式时两泵自动停止

---

## 四、软件改动文件

### 4.1 `User/config.h` — 引脚宏

新增/修改：
```c
/* 注水泵 (PA8) */
#define PIN_PUMP_FILL_PORT    GPIOA
#define PIN_PUMP_FILL_PIN     GPIO_Pin_8
#define PIN_PUMP_FILL_CLK     RCC_APB2Periph_GPIOA

/* 抽水泵 (PA9) */
#define PIN_PUMP_DRAIN_PORT   GPIOA
#define PIN_PUMP_DRAIN_PIN    GPIO_Pin_9
#define PIN_PUMP_DRAIN_CLK    RCC_APB2Periph_GPIOA

/* 按键 KEY2 移至 PB12 */
#define PIN_KEY2_PIN          GPIO_Pin_12   // 原 PB11

/* 注水泵按键 (PA10) */
#define PIN_KEY_PUMP_FILL_PORT   GPIOA
#define PIN_KEY_PUMP_FILL_PIN    GPIO_Pin_10
#define PIN_KEY_PUMP_FILL_CLK    RCC_APB2Periph_GPIOA

/* 抽水泵按键 (PA11) */
#define PIN_KEY_PUMP_DRAIN_PORT  GPIOA
#define PIN_KEY_PUMP_DRAIN_PIN   GPIO_Pin_11
#define PIN_KEY_PUMP_DRAIN_CLK   RCC_APB2Periph_GPIOA
```

删除：
```c
// #define PIN_PUMP_PORT / PIN_PUMP_PIN / PIN_PUMP_CLK  → 删除旧水泵定义
```

功能开关更新：
```c
#define ACTUATOR_PUMP_DUAL  1   // 双泵模式（替代旧的单泵）
#define FEATURE_KEY_CONTROL 1   // 按键控制（原来是 0）
```

### 4.2 `Hardware/pump.h` — 双泵 API

```c
/* ---- 注水泵 ---- */
#define PUMP_FILL_ON()   GPIO_SetBits(PIN_PUMP_FILL_PORT, PIN_PUMP_FILL_PIN)
#define PUMP_FILL_OFF()  GPIO_ResetBits(PIN_PUMP_FILL_PORT, PIN_PUMP_FILL_PIN)

void Pump_Fill_Init(void);
void Pump_Fill_Start(void);
void Pump_Fill_Stop(void);
uint8_t Pump_Fill_GetState(void);

/* ---- 抽水泵 ---- */
#define PUMP_DRAIN_ON()  GPIO_SetBits(PIN_PUMP_DRAIN_PORT, PIN_PUMP_DRAIN_PIN)
#define PUMP_DRAIN_OFF() GPIO_ResetBits(PIN_PUMP_DRAIN_PORT, PIN_PUMP_DRAIN_PIN)

void Pump_Drain_Init(void);
void Pump_Drain_Start(void);
void Pump_Drain_Stop(void);
uint8_t Pump_Drain_GetState(void);

/* ---- 统一初始化 ---- */
void Pump_Init(void);  // 内部调用 Fill_Init + Drain_Init
```

### 4.3 `Hardware/pump.c` — 双泵实现

- 两套独立状态变量
- 互锁：Pump_Fill_Start() 内部先调用 Pump_Drain_Stop()，反之亦然
- 删除 Pump_AutoControl（自动模式不再控泵）

### 4.4 `Hardware/Key.h/.c` — 4 键扩展

```c
void     Key_Init(void);                  // 初始化全部 4 键
uint8_t  Key1_IsPressed(void);            // PB1  模式切换
uint8_t  Key2_IsPressed(void);            // PB12 加热棒
uint8_t  Key_PumpFill_IsPressed(void);    // PA10 注水泵
uint8_t  Key_PumpDrain_IsPressed(void);   // PA11 抽水泵
```

改动：KEY2 引脚从 PB11→PB12，新增 PA10/PA11 两个按键初始化

### 4.5 `Hardware/mode.h/.c` — 模式控制

- `Mode_AutoHandle()`：删除水泵压力控制代码，只保留加热棒温度逻辑
- 新增 `Mode_ManualKeyHandler()`：
  ```
  if KEY2 pressed          → RELAY_ON/OFF toggle
  if KEY_PUMP_FILL pressed → Pump_Fill toggle (先停 Drain)
  if KEY_PUMP_DRAIN pressed→ Pump_Drain toggle (先停 Fill)
  ```
- `Mode_Set(MODE_AUTO)` 时停两泵；`Mode_Set(MODE_MANUAL)` 时所有设备停

### 4.6 `User/main.c` — 主循环

- `Pump_Init()` 改为初始化双泵
- 主循环中调用 `Mode_ManualKeyHandler()`
- `Data_Upload()` 上报 `pump_fill` + `pump_drain` 两个状态
- `OLED_Update()` 改动：
  ```
  L1: Event | Mode
  L2: Ti:xx.x To:xx.x
  L3: Flow:xx.x L/min
  L4: PF:x PD:x HT:x   ← 泵状态
  ```

---

## 五、不修改的文件

- `relay.c/h` — PB15 不变
- `ds18b20.c/h` — PA1/PB5 不变
- `ESP8266.c/h`、`MQTT.c/h`、`HTTP.c/h`、`onenet.c/h`
- `YF401.c/h` — PB0 不变
- `pressure_sensor.c/h` — PA6 不变
- `event.c/h` — 不变

---

## 六、自检清单

- [x] 引脚无重复占用
- [ ] 新增 GPIO 时钟在 Init 中使能
- [ ] PA2/PA3 不与水泵/按键冲突
- [ ] 两泵软件互锁
- [ ] 模式切换时设备状态复位
- [ ] 旧单泵宏 PIN_PUMP_* 全部清理
