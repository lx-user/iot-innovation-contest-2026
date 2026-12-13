/**
 * relay.h — 加热棒驱动（继电器，220V）
 *
 *   加热棒 PB15，高电平吸合。220V 必须用继电器隔离。
 * 软件状态变量记录意图状态，刷新时按它恢复，抗继电器 EMI。
 */
#ifndef __RELAY_H
#define __RELAY_H

#include "stm32f10x.h"
#include "config.h"

/* 宏操作 GPIO + 同步更新软件状态（用于 EMI 后恢复） */
#define HEATER_ON()    do { GPIO_SetBits(  PIN_HEATER_PORT, PIN_HEATER_PIN); \
                            Relay_SetHeaterTrack(1); } while(0)
#define HEATER_OFF()   do { GPIO_ResetBits(PIN_HEATER_PORT, PIN_HEATER_PIN); \
                            Relay_SetHeaterTrack(0); } while(0)
#define HEATER_READ()  Relay_GetHeaterTrack()   /* 读软件状态，不受 EMI 干扰 */

void     Relay_Init(void);
void     Relay_Refresh(void);                 /* 按意图状态重写 GPIO（抗 EMI） */
void     Relay_SetHeaterTrack(uint8_t on);
uint8_t  Relay_GetHeaterTrack(void);

#endif /* __RELAY_H */
