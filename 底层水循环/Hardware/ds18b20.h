/**
 * ds18b20.h — 双路 DS18B20 温度驱动（PA1 进水 / PB5 出水）
 */
#ifndef __DS18B20_H
#define __DS18B20_H

#include "stm32f10x.h"
#include "config.h"

#define DS18B20_1_PORT  PIN_DS18B20_1_PORT
#define DS18B20_1_PIN   PIN_DS18B20_1_PIN
#define DS18B20_1_CLK   PIN_DS18B20_1_CLK

#define DS18B20_2_PORT  PIN_DS18B20_2_PORT
#define DS18B20_2_PIN   PIN_DS18B20_2_PIN
#define DS18B20_2_CLK   PIN_DS18B20_2_CLK

#define DS18B20_ERROR_TEMP  (-999.0f)

void  DS18B20_Init(void);
void  DS18B20_SetYieldCallback(void (*cb)(void));
void  DS18B20_StartConvert(uint8_t ch);     /* 启动单路转换，不等待 */
void  DS18B20_WaitConvertPub(void);         /* 等转换完成（750ms，期间 yield） */
float DS18B20_ReadConverted(uint8_t ch);    /* 读已转换的温度 */

#endif
