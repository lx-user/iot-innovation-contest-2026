/* pressure_sensor.h  压力传感器驱动（商家公式校准 + 上电零点校准）  模拟量采集，PA6(ADC1_CH6)  商家公式: P(Kpa) = 6.2672 × V(伏)  即 P(Kpa) = ADC × 6.2672 × 3.3 / 4096  上电时自动校准零点(管道不通水), 之后读数为相对零压的表压 */

#ifndef __PRESSURE_SENSOR_H
#define __PRESSURE_SENSOR_H

#include "stm32f10x.h"

/* 引脚定义 */
#define PRESSURE_ADC_PORT   GPIOA
#define PRESSURE_ADC_PIN    GPIO_Pin_6
#define PRESSURE_ADC_CLK    RCC_APB2Periph_GPIOA
#define PRESSURE_ADC_CH     ADC_Channel_6

/* 函数声明 */
void     PressureADC_Init(void);        /* 初始化ADC                          */
float    Pressure_GetKpa(void);         /* 读取压力值 (Kpa), 商家公式转换       */

/* yield 回调: 采样等待期间调用 (保持串口命令/系统响应) */
void     PressureADC_SetYieldCallback(void (*cb)(void));

#endif
