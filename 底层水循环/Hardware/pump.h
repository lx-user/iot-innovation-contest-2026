/**
 * pump.h — 双水泵驱动（N-MOSFET，高电平导通）
 *
 *   泵1  PB3   水槽1 → 水槽2
 *   泵2  PB13  水槽2 → 水槽1（串流量传感器）
 *
 * 三挡调速 0/50/100，两泵共用 TIM3 1kHz 中断 2 分频出 500Hz 载波。
 * 两泵独立启停，可同时运行（双水槽互循环）。引脚见 config.h。
 */
#ifndef __PUMP_H
#define __PUMP_H

#include "stm32f10x.h"
#include "config.h"

#define PUMP_GEAR_STOP   0u
#define PUMP_GEAR_HALF   1u
#define PUMP_GEAR_FULL   2u

void     Pump_PWM_ISR(void);       /* TIM3 更新中断里调用 */

void     Pump_Init(void);          /* 初始化两泵（默认都关） */

void     Pump1_Start(void);        /* 以上次非零挡位启动 */
void     Pump1_Stop(void);
uint8_t  Pump1_GetState(void);     /* 软件记录的意图状态 */
uint8_t  Pump1_GetSpeed(void);     /* 当前百分比 0/50/100 */
void     Pump1_SetSpeed(uint8_t percent);   /* 任意百分比吸附到三挡，0=停 */

void     Pump2_Start(void);
void     Pump2_Stop(void);
uint8_t  Pump2_GetState(void);
uint8_t  Pump2_GetSpeed(void);
void     Pump2_SetSpeed(uint8_t percent);

void     Pump_Refresh(void);       /* 按意图状态重写 GPIO（抗 EMI） */

#endif /* __PUMP_H */
