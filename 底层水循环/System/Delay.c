#include "stm32f10x.h"

/* 微秒级延时（轮询模式，不影响其他外设）  xus 延时时长，范围：0~233015 */
void Delay_us(uint32_t xus)
{
    SysTick->LOAD = 72 * xus;
    SysTick->VAL = 0x00;
    SysTick->CTRL = 0x00000005;              // HCLK + 使能，不产生中断
    while (!(SysTick->CTRL & 0x00010000));   // 等待 COUNTFLAG
    SysTick->CTRL = 0x00000004;              // 关闭定时器
}

/* 毫秒级延时  xms 延时时长 */
void Delay_ms(uint32_t xms)
{
    while (xms--)
    {
        Delay_us(1000);
    }
}

/* 秒级延时  xs 延时时长 */
void Delay_s(uint32_t xs)
{
    while (xs--)
    {
        Delay_ms(1000);
    }
}
