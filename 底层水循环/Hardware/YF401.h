/**
 * YF401.h — YF-S401 霍尔水流量传感器驱动
 *
 * 接线：红 5V / 黑 GND / 黄 PA8（开集输出，内部上拉）。
 * 标定：Q(L/min) = 每秒脉冲数 / 98（config.h 的 YF401_FREQ_TO_FLOW）。
 */
#ifndef __YF401_H
#define __YF401_H

#include "stm32f10x.h"
#include "config.h"

void  YF401_Init(void);                 /* PA8 + EXTI + TIM1 捕获 + TIM4 初始化 */
float YF401_GetFlowRate(void);          /* 瞬时流量 L/min */
void  YF401_SetEnabled(uint8_t on);     /* 泵门控：关 = 停止计数并归零 */

#endif
