/**
 * YF401.c — YF-S401 霍尔水流量传感器驱动
 *
 * TIM1 作 1MHz 秒表自由跑；EXTI 记下降沿时刻，TIM1_CH1 捕获上升沿，
 * 相减得低电平宽度。配对 / 宽度 / 间隔 / 泵门控四道过滤全过才计一个脉冲，
 * TIM4 每秒把脉冲数换算成流量。引脚与标定参数见 config.h。
 */
#include "YF401.h"

static volatile uint32_t pulse_cnt = 0;     /* 有效脉冲数，捕获中断写，TIM4 每秒取走 */

static volatile uint16_t fall_stamp = 0;    /* 最近一次下降沿时刻(µs) */
static volatile uint8_t  fall_seen  = 0;    /* 见过下降沿，上升沿才有得配 */

static volatile uint16_t last_ok_stamp = 0; /* 最近一次有效脉冲时刻(µs)，消抖用 */

static volatile uint8_t enabled = 1;        /* 泵门控，主循环写 */

static volatile float flow_rate = 0.0f;     /* 瞬时流量 L/min */

/* 真水流从 0 恢复需要连续 2 秒有脉冲（叶轮有惯性，EMI 是突发的） */
#define CONFIRM_NEED  2
static volatile uint8_t confirm_cnt = 0;
static volatile uint8_t was_zero    = 1;

/* 满量程 30L/min ≈ 2940 脉冲/s，超过按噪声丢 */
#define MAX_PULSES_PER_SEC  4000

void YF401_Init(void)
{
    GPIO_InitTypeDef        GPIO_InitStructure;
    EXTI_InitTypeDef        EXTI_InitStructure;
    TIM_TimeBaseInitTypeDef TIM_Base;
    TIM_ICInitTypeDef       TIM_IC;
    NVIC_InitTypeDef        NVIC_InitStructure;

    /* PA8 上拉输入：传感器开集输出靠内部上拉拉高；PA8 默认复用就是 TIM1_CH1 */
    RCC_APB2PeriphClockCmd(PIN_YF401_CLK | RCC_APB2Periph_AFIO, ENABLE);
    GPIO_InitStructure.GPIO_Pin   = PIN_YF401_PIN;
    GPIO_InitStructure.GPIO_Mode  = GPIO_Mode_IPU;
    GPIO_InitStructure.GPIO_Speed = GPIO_Speed_50MHz;
    GPIO_Init(PIN_YF401_PORT, &GPIO_InitStructure);

    /* EXTI 下降沿中断：只记时刻，有效性留给捕获那边判断 */
    GPIO_EXTILineConfig(GPIO_PortSourceGPIOA, GPIO_PinSource8);
    EXTI_InitStructure.EXTI_Line    = EXTI_Line8;
    EXTI_InitStructure.EXTI_Mode    = EXTI_Mode_Interrupt;
    EXTI_InitStructure.EXTI_Trigger = EXTI_Trigger_Falling;
    EXTI_InitStructure.EXTI_LineCmd = ENABLE;
    EXTI_Init(&EXTI_InitStructure);

    NVIC_InitStructure.NVIC_IRQChannel                   = EXTI9_5_IRQn;
    NVIC_InitStructure.NVIC_IRQChannelPreemptionPriority = 3;
    NVIC_InitStructure.NVIC_IRQChannelSubPriority        = 0;
    NVIC_InitStructure.NVIC_IRQChannelCmd                = ENABLE;
    NVIC_Init(&NVIC_InitStructure);

    /* TIM1: 72MHz/72 = 1µs 计数，自由跑到 65536 回绕。
     * 时间差全用 16 位无符号减法，回绕自动抵消（真实间隔 < 65.5ms） */
    RCC_APB2PeriphClockCmd(RCC_APB2Periph_TIM1, ENABLE);
    TIM_Base.TIM_Prescaler         = 71;
    TIM_Base.TIM_CounterMode       = TIM_CounterMode_Up;
    TIM_Base.TIM_Period            = 0xFFFF;
    TIM_Base.TIM_ClockDivision     = TIM_CKD_DIV1;
    TIM_Base.TIM_RepetitionCounter = 0;
    TIM_TimeBaseInit(TIM1, &TIM_Base);

    /* TIM1_CH1 捕获上升沿；IC1F=0xF 硬件滤波，挡 3.5µs 以下的毛刺 */
    TIM_IC.TIM_Channel     = TIM_Channel_1;
    TIM_IC.TIM_ICPolarity  = TIM_ICPolarity_Rising;
    TIM_IC.TIM_ICSelection = TIM_ICSelection_DirectTI;
    TIM_IC.TIM_ICPrescaler = TIM_ICPSC_DIV1;
    TIM_IC.TIM_ICFilter    = 0xF;
    TIM_ICInit(TIM1, &TIM_IC);

    fall_stamp    = 0;
    last_ok_stamp = 0;
    fall_seen     = 0;

    TIM_ClearITPendingBit(TIM1, TIM_IT_CC1);
    TIM_ITConfig(TIM1, TIM_IT_CC1, ENABLE);
    TIM_Cmd(TIM1, ENABLE);

    NVIC_InitStructure.NVIC_IRQChannel                   = TIM1_CC_IRQn;
    NVIC_InitStructure.NVIC_IRQChannelPreemptionPriority = 3;
    NVIC_InitStructure.NVIC_IRQChannelSubPriority        = 1;
    NVIC_InitStructure.NVIC_IRQChannelCmd                = ENABLE;
    NVIC_Init(&NVIC_InitStructure);

    /* TIM4: 72MHz/7200 = 10kHz，计 10000 → 1 秒一中断 */
    RCC_APB1PeriphClockCmd(RCC_APB1Periph_TIM4, ENABLE);
    TIM_Base.TIM_Prescaler     = 7199;
    TIM_Base.TIM_Period        = 9999;
    TIM_Base.TIM_ClockDivision = 0;
    TIM_Base.TIM_CounterMode   = TIM_CounterMode_Up;
    TIM_TimeBaseInit(TIM4, &TIM_Base);

    TIM_ITConfig(TIM4, TIM_IT_Update, ENABLE);

    NVIC_InitStructure.NVIC_IRQChannel                   = TIM4_IRQn;
    NVIC_InitStructure.NVIC_IRQChannelPreemptionPriority = 3;
    NVIC_InitStructure.NVIC_IRQChannelSubPriority        = 1;
    NVIC_InitStructure.NVIC_IRQChannelCmd                = ENABLE;
    NVIC_Init(&NVIC_InitStructure);

    TIM_Cmd(TIM4, ENABLE);
}

float YF401_GetFlowRate(void) { return flow_rate; }

/* 泵门控。关：清计数、读数立即归零（水静止，真实流量就是 0）；
 * 重开：时刻戳拉到当前，别拿关闭前的旧数据算出假宽度 */
void YF401_SetEnabled(uint8_t on)
{
    if (on == enabled)
        return;

    pulse_cnt   = 0;
    confirm_cnt = 0;
    was_zero    = 1;
    flow_rate   = 0.0f;

    TIM_ClearITPendingBit(TIM1, TIM_IT_CC1);
    fall_stamp    = (uint16_t)TIM1->CNT;
    last_ok_stamp = (uint16_t)TIM1->CNT;
    fall_seen     = 0;

    enabled = on;
}

/* 下降沿：记时刻 */
void EXTI9_5_IRQHandler(void)
{
    if (EXTI_GetITStatus(EXTI_Line8) == RESET)
        return;

    EXTI_ClearITPendingBit(EXTI_Line8);

    /* 泵没跑，管路里不可能有水流，直接丢 */
    if (!enabled)
        return;

    fall_stamp = (uint16_t)TIM1->CNT;
    fall_seen  = 1;
}

/* 上升沿：配对、宽度、间隔三道检查，全过才计数 */
void TIM1_CC_IRQHandler(void)
{
    uint16_t stamp, width;

    if (TIM_GetITStatus(TIM1, TIM_IT_CC1) == RESET)
        return;

    TIM_ClearITPendingBit(TIM1, TIM_IT_CC1);

    if (!enabled)
        return;

    /* 没等到下降沿就来的捕获是陈旧数据，不能用 */
    if (!fall_seen)
        return;
    fall_seen = 0;

    stamp = (uint16_t)TIM1->CCR1;
    width = (uint16_t)(stamp - fall_stamp);    /* 低电平宽度 */

    if (width > YF401_MAX_PULSE_US)            /* 过宽：陈旧捕获或接线问题 */
        return;

    if (width < YF401_MIN_PULSE_US)            /* 过窄：EMI 毛刺 */
        return;

    if ((uint16_t)(stamp - last_ok_stamp) < YF401_MIN_INTERVAL_US)   /* 挨得太近 */
        return;

    last_ok_stamp = stamp;
    pulse_cnt++;
}

/* 每秒一次：Q(L/min) = 脉冲数/98 */
void TIM4_IRQHandler(void)
{
    if (TIM_GetITStatus(TIM4, TIM_IT_Update) == RESET)
        return;

    TIM_ClearITPendingBit(TIM4, TIM_IT_Update);

    if (!enabled)   /* 泵停：水静止，读数直接归零 */
    {
        pulse_cnt   = 0;
        confirm_cnt = 0;
        was_zero    = 1;
        flow_rate   = 0.0f;
        return;
    }

    uint32_t pulses = pulse_cnt;
    pulse_cnt = 0;

    if (pulses == 0)                        /* 整秒无脉冲 */
    {
        flow_rate   = 0.0f;
        confirm_cnt = 0;
        was_zero    = 1;
    }
    else if (pulses > MAX_PULSES_PER_SEC)   /* 脉冲数异常，按噪声丢，保持上次值 */
    {
    }
    else
    {
        float rate = (float)pulses / YF401_FREQ_TO_FLOW;

        if (rate < YF401_MIN_VALID_LPM)     /* 低于下限：没水或零星毛刺 */
        {
            flow_rate   = 0.0f;
            confirm_cnt = 0;
            was_zero    = 1;
        }
        else if (was_zero)                  /* 0 → 有水：连续确认 2 秒再上报 */
        {
            if (++confirm_cnt >= CONFIRM_NEED)
            {
                flow_rate   = rate;
                was_zero    = 0;
                confirm_cnt = 0;
            }
        }
        else                                /* 稳定流动：IIR 平滑 */
        {
            flow_rate = 0.3f * rate + 0.7f * flow_rate;
        }
    }
}
