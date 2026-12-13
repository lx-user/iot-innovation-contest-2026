/**
 * pump.c — 双水泵驱动（N-MOSFET，高电平导通）
 * 泵1 = PB3（需关 JTAG），泵2 = PB13。
 * 三挡调速 0/50/100：推挽 GPIO + TIM3 1kHz 中断 2 分频 → 500Hz 载波
 */
#include "pump.h"

/* 当前挡位：主循环写，TIM3 ISR 读（8 位访问在 M3 上原子） */
static volatile uint8_t pump1_gear = PUMP_GEAR_STOP;
static volatile uint8_t pump2_gear = PUMP_GEAR_STOP;

/* 上次非零挡位，Start 恢复用 */
static uint8_t pump1_last_gear = PUMP_GEAR_FULL;
static uint8_t pump2_last_gear = PUMP_GEAR_FULL;

/* PWM 相位：ISR 每次取反 → 半速挡 50% 占空比 */
static volatile uint8_t pwm_phase = 0;

static uint8_t gear_to_percent(uint8_t gear)
{
    if (gear >= PUMP_GEAR_FULL) return PUMP_GEAR_FULL_PCT;
    if (gear == PUMP_GEAR_HALF) return PUMP_GEAR_HALF_PCT;
    return 0;
}

static uint8_t percent_to_gear(uint8_t percent)
{
    if (percent == 0)               return PUMP_GEAR_STOP;
    if (percent >= PUMP_GEAR_SPLIT) return PUMP_GEAR_FULL;
    return PUMP_GEAR_HALF;
}

static void GPIO_OutInit(GPIO_TypeDef *port, uint16_t pin, uint32_t clk)
{
    GPIO_InitTypeDef s;

    RCC_APB2PeriphClockCmd(clk, ENABLE);
    s.GPIO_Pin   = pin;
    s.GPIO_Mode  = GPIO_Mode_Out_PP;
    s.GPIO_Speed = GPIO_Speed_50MHz;
    GPIO_Init(port, &s);
}

/* 按"当前挡位 + PWM 相位"刷新两泵输出。
 * TIM3 ISR 和主循环 Pump_Refresh 都会调，纯写操作可重入 */
static void pump_write_gpio(void)
{
    uint8_t half_on = (pwm_phase == 0u);

    uint8_t p1 = (pump1_gear >= PUMP_GEAR_FULL) ||
                 (pump1_gear == PUMP_GEAR_HALF && half_on);
    uint8_t p2 = (pump2_gear >= PUMP_GEAR_FULL) ||
                 (pump2_gear == PUMP_GEAR_HALF && half_on);

    if (p1) GPIO_SetBits(  PIN_MOSFET_PUMP1_PORT, PIN_MOSFET_PUMP1_PIN);
    else    GPIO_ResetBits(PIN_MOSFET_PUMP1_PORT, PIN_MOSFET_PUMP1_PIN);

    if (p2) GPIO_SetBits(  PIN_MOSFET_PUMP2_PORT, PIN_MOSFET_PUMP2_PIN);
    else    GPIO_ResetBits(PIN_MOSFET_PUMP2_PORT, PIN_MOSFET_PUMP2_PIN);
}

/* TIM3 更新中断（1kHz），2 分频 → 500Hz 载波 */
void Pump_PWM_ISR(void)
{
    pwm_phase ^= 1u;
    pump_write_gpio();
}

static void Pump_PWM_Init(void)
{
    TIM_TimeBaseInitTypeDef TIM_InitStruct;
    NVIC_InitTypeDef        NVIC_InitStruct;

    RCC_APB1PeriphClockCmd(RCC_APB1Periph_TIM3, ENABLE);

    /* 72MHz/72 = 1MHz，周期 1000 → 1kHz 更新中断 */
    TIM_InitStruct.TIM_Prescaler         = 71;
    TIM_InitStruct.TIM_CounterMode       = TIM_CounterMode_Up;
    TIM_InitStruct.TIM_Period            = 999;
    TIM_InitStruct.TIM_ClockDivision     = TIM_CKD_DIV1;
    TIM_InitStruct.TIM_RepetitionCounter = 0;
    TIM_TimeBaseInit(TIM3, &TIM_InitStruct);

    TIM_ITConfig(TIM3, TIM_IT_Update, ENABLE);

    NVIC_InitStruct.NVIC_IRQChannel                   = TIM3_IRQn;
    NVIC_InitStruct.NVIC_IRQChannelPreemptionPriority = 3;
    NVIC_InitStruct.NVIC_IRQChannelSubPriority        = 2;
    NVIC_InitStruct.NVIC_IRQChannelCmd                = ENABLE;
    NVIC_Init(&NVIC_InitStruct);

    TIM_Cmd(TIM3, ENABLE);
}

void Pump_Init(void)
{
    /* PB3 默认被 JTAG 占用，先关 JTAG（保留 SWD 下载调试） */
    RCC_APB2PeriphClockCmd(RCC_APB2Periph_AFIO, ENABLE);
    GPIO_PinRemapConfig(GPIO_Remap_SWJ_JTAGDisable, ENABLE);

    GPIO_OutInit(PIN_MOSFET_PUMP1_PORT, PIN_MOSFET_PUMP1_PIN, PIN_MOSFET_PUMP1_CLK);
    GPIO_OutInit(PIN_MOSFET_PUMP2_PORT, PIN_MOSFET_PUMP2_PIN, PIN_MOSFET_PUMP2_CLK);

    Pump1_Stop();
    Pump2_Stop();
    pump_write_gpio();      /* 上电立即拉低，双泵保持停止 */

    Pump_PWM_Init();        /* 载波中断最后开，避免误输出 */
}

void Pump1_Start(void)       { Pump1_SetSpeed(gear_to_percent(pump1_last_gear)); }
void Pump1_Stop(void)        { Pump1_SetSpeed(0); }
uint8_t Pump1_GetState(void) { return (pump1_gear != PUMP_GEAR_STOP) ? 1u : 0u; }
uint8_t Pump1_GetSpeed(void) { return gear_to_percent(pump1_gear); }
void Pump1_SetSpeed(uint8_t percent)
{
    uint8_t gear;

    if (percent > 100) percent = 100;
    gear = percent_to_gear(percent);
    if (gear != PUMP_GEAR_STOP) pump1_last_gear = gear;
    pump1_gear = gear;
}

void Pump2_Start(void)       { Pump2_SetSpeed(gear_to_percent(pump2_last_gear)); }
void Pump2_Stop(void)        { Pump2_SetSpeed(0); }
uint8_t Pump2_GetState(void) { return (pump2_gear != PUMP_GEAR_STOP) ? 1u : 0u; }
uint8_t Pump2_GetSpeed(void) { return gear_to_percent(pump2_gear); }
void Pump2_SetSpeed(uint8_t percent)
{
    uint8_t gear;

    if (percent > 100) percent = 100;
    gear = percent_to_gear(percent);
    if (gear != PUMP_GEAR_STOP) pump2_last_gear = gear;
    pump2_gear = gear;
}

/* 主循环每圈调用：按意图挡位重写 GPIO，纠正 EMI 翻转 */
void Pump_Refresh(void)
{
    pump_write_gpio();
}
