/**
 * stm32f10x_it.c — 中断服务函数
 *
 * TIM2 毫秒时基、TIM3 双泵 PWM 在本文件；
 * USART2 在 Serial.c，EXTI9_5 / TIM1_CC / TIM4 在 YF401.c。
 * 优先级（数字越小越高）：USART2(1) > TIM2(2) > 其余(3)
 */
#include "stm32f10x_it.h"
#include "pump.h"    /* Pump_PWM_ISR */

/* 系统毫秒计数：TIM2 每 1ms 自增，各模块的非阻塞计时基准 */
volatile uint32_t g_sys_tick_ms = 0;

void NMI_Handler(void)           {}
void HardFault_Handler(void)     { while (1); }
void MemManage_Handler(void)     { while (1); }
void BusFault_Handler(void)      { while (1); }
void UsageFault_Handler(void)    { while (1); }
void SVC_Handler(void)           {}
void DebugMon_Handler(void)      {}
void PendSV_Handler(void)        {}
void SysTick_Handler(void)       {}    /* 时基用 TIM2，不用 SysTick */

void TIM2_IRQHandler(void)
{
    if (TIM_GetITStatus(TIM2, TIM_IT_Update) != RESET)
    {
        TIM_ClearITPendingBit(TIM2, TIM_IT_Update);
        g_sys_tick_ms++;
    }
}

/* TIM3 1kHz：推进 PWM 相位并刷新两泵输出（实现在 pump.c） */
void TIM3_IRQHandler(void)
{
    if (TIM_GetITStatus(TIM3, TIM_IT_Update) != RESET)
    {
        TIM_ClearITPendingBit(TIM3, TIM_IT_Update);
        Pump_PWM_ISR();
    }
}
