/**
 * config.h — 集中配置
 *
 * 引脚、标定参数、功能开关，现场只改这里。
 * 报警阈值判定在服务端，固件只负责采集、控制、上报。
 *
 * 引脚：DS18B20 进 PA1 / 出 PB5；压力 PA6(ADC1_CH6)；流量 PA8
 *       泵1 PB3；泵2 PB13；加热 PB15(继电器)；USART2 PA2/PA3；OLED PB6/PB7
 */
#ifndef __CONFIG_H
#define __CONFIG_H

#include "stm32f10x.h"

/* ---- DS18B20 ×2 ---- */
#define PIN_DS18B20_1_PORT  GPIOA
#define PIN_DS18B20_1_PIN   GPIO_Pin_1
#define PIN_DS18B20_1_CLK   RCC_APB2Periph_GPIOA

#define PIN_DS18B20_2_PORT  GPIOB
#define PIN_DS18B20_2_PIN   GPIO_Pin_5
#define PIN_DS18B20_2_CLK   RCC_APB2Periph_GPIOB

/* ---- 执行器（高电平开启）---- */
#define PIN_MOSFET_PUMP1_PORT  GPIOB
#define PIN_MOSFET_PUMP1_PIN   GPIO_Pin_3
#define PIN_MOSFET_PUMP1_CLK   RCC_APB2Periph_GPIOB

#define PIN_MOSFET_PUMP2_PORT  GPIOB
#define PIN_MOSFET_PUMP2_PIN   GPIO_Pin_13
#define PIN_MOSFET_PUMP2_CLK   RCC_APB2Periph_GPIOB

#define PIN_HEATER_PORT  GPIOB
#define PIN_HEATER_PIN   GPIO_Pin_15
#define PIN_HEATER_CLK   RCC_APB2Periph_GPIOB

/* ---- 流量传感器 ---- */
#define PIN_YF401_PORT   GPIOA
#define PIN_YF401_PIN    GPIO_Pin_8
#define PIN_YF401_CLK    RCC_APB2Periph_GPIOA

/* ---- 串口与上报 ---- */
#define UART_BAUDRATE       115200
#define REPORT_INTERVAL_S   2        /* 上报周期（秒），赛题要求采集周期 ≤2s */

/* ---- 流量标定：YF-S401 规格 5880 脉冲/L，即 98 脉冲/(s·L/min) ---- */
#define YF401_FREQ_TO_FLOW  98.0f

/* ---- 流量脉冲滤波（实测真实低电平 >145µs，EMI 尖峰 <6µs）---- */
#define YF401_MIN_PULSE_US      60u     /* 有效脉冲最小宽度 */
#define YF401_MIN_INTERVAL_US   200u    /* 相邻脉冲最小间隔（满量程周期 290µs） */
#define YF401_MAX_PULSE_US      60000u  /* 宽度上界，挡陈旧捕获 */

#define YF401_MIN_VALID_LPM  0.05f      /* 低于此值报 0，压掉零星毛刺 */
#define YF401_GATE_PUMP2_ONLY   1       /* 1 = 只在泵2 运行时计流量（泵2 串流量传感器） */

/* ---- 压力传感器供电补偿：5V 供电 = 1.0，3.3V 供电 = 5/3.3 ---- */
#define PRESS_SUPPLY_COMP    1.0f

/* ---- 链路心跳 / 断网保护：超时强制断加热棒（水泵保留散热）---- */
#define LINK_PROTECT_ENABLE 1
#define LINK_TIMEOUT_MS     10000u  /* 心跳 2s 一拍，容忍连丢 4 拍 */

/* ---- 水泵三挡 0/50/100：任意百分比吸附，<75 半速，>=75 满速 ---- */
#define PUMP_GEAR_HALF_PCT   50
#define PUMP_GEAR_FULL_PCT   100
#define PUMP_GEAR_SPLIT      75
#define PUMP_PWM_ISR_HZ      1000    /* TIM3 1kHz 中断，2 分频 → 500Hz 载波 */

/* ---- 功能开关 ---- */
#define DISPLAY_OLED_ENABLE 1        /* OLED 本地显示 */

#endif /* __CONFIG_H */
