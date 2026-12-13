/**
 * relay.c — 加热棒继电器驱动（仅一路）
 *
 * 上电默认断开，确保 220V 加热棒安全。
 * 
 */
#include "stm32f10x.h"
#include "relay.h"

static uint8_t g_heater_track = 0;

void Relay_SetHeaterTrack(uint8_t on) { g_heater_track = on; }
uint8_t Relay_GetHeaterTrack(void)     { return g_heater_track; }

void Relay_Init(void)
{
    GPIO_InitTypeDef s;

    RCC_APB2PeriphClockCmd(PIN_HEATER_CLK, ENABLE);
    s.GPIO_Pin   = PIN_HEATER_PIN;
    s.GPIO_Mode  = GPIO_Mode_Out_PP;
    s.GPIO_Speed = GPIO_Speed_50MHz;
    GPIO_Init(PIN_HEATER_PORT, &s);

    HEATER_OFF();   /* 上电默认断开 */
}

/* 主循环每 ~20ms 调用：按意图状态重写加热棒 GPIO，纠正 EMI 翻转 */
void Relay_Refresh(void)
{
    if (g_heater_track)
        GPIO_SetBits(  PIN_HEATER_PORT, PIN_HEATER_PIN);
    else
        GPIO_ResetBits(PIN_HEATER_PORT, PIN_HEATER_PIN);
}
