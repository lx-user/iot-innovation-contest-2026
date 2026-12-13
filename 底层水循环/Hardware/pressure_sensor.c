/**
 * pressure_sensor.c
 * 压力传感器驱动实现 — 商家公式版
 * PA6模拟输入，ADC1通道6
 * 商家公式: P(Kpa) = 6.2672 × V(伏)
 * V = ADC × 3.3 / 4096
 * P(Kpa) = ADC × 6.2672 × 3.3 / 4096.0f
 * 采样策略: 20次取平均，每次间隔5ms，滤除50Hz工频干扰
 */

#include "pressure_sensor.h"
#include "config.h"
#include "Delay.h"

/* yield 回调: 20次采样共100ms 等待期间, 周期性调用保持系统响应 */
static void (*g_pressure_yield_cb)(void) = 0;

void PressureADC_SetYieldCallback(void (*cb)(void))
{
    g_pressure_yield_cb = cb;
}

/* 超时阈值 */
#define ADC_TIMEOUT         100000
#define SAMPLE_COUNT        20      /* 采样次数: 20次取平均 */
#define SAMPLE_INTERVAL_MS  5       /* 采样间隔: 5ms, 滤工频噪声 */

/* 零点基准: 上电时(管道不通水/零压)自动采样, 之后读数为相对零压的表压 */
#define ZERO_SAMPLE_NUM    20
static uint16_t g_zero_adc = 0;

/* 前置声明: Pressure_CalZero 在 ReadOnce 定义之前调用它 */
static uint16_t PressureADC_ReadOnce(void);

/* 上电零点校准 (必须在管道不通水/零压状态下调用)  多次采样取平均, 作为 g_zero_adc */
static void Pressure_CalZero(void)
{
    uint32_t sum = 0;
    uint16_t i;

    for (i = 0; i < ZERO_SAMPLE_NUM; i++)
    {
        sum += PressureADC_ReadOnce();
        Delay_ms(5);
    }
    g_zero_adc = (uint16_t)(sum / ZERO_SAMPLE_NUM);
}

/* 初始化ADC（用于读取压力传感器） */
void PressureADC_Init(void) {
    GPIO_InitTypeDef GPIO_InitStruct;
    ADC_InitTypeDef  ADC_InitStruct;

    /* 开启时钟 */
    RCC_APB2PeriphClockCmd(PRESSURE_ADC_CLK | RCC_APB2Periph_ADC1, ENABLE);
    RCC_ADCCLKConfig(RCC_PCLK2_Div6);  // ADC时钟 = 72MHz / 6 = 12MHz

    /* GPIO配置：模拟输入 */
    GPIO_InitStruct.GPIO_Pin  = PRESSURE_ADC_PIN;
    GPIO_InitStruct.GPIO_Mode = GPIO_Mode_AIN;
    GPIO_Init(PRESSURE_ADC_PORT, &GPIO_InitStruct);

    /* ADC配置 */
    ADC_InitStruct.ADC_Mode               = ADC_Mode_Independent;
    ADC_InitStruct.ADC_ScanConvMode       = DISABLE;
    ADC_InitStruct.ADC_ContinuousConvMode = DISABLE;
    ADC_InitStruct.ADC_ExternalTrigConv   = ADC_ExternalTrigConv_None;
    ADC_InitStruct.ADC_DataAlign          = ADC_DataAlign_Right;
    ADC_InitStruct.ADC_NbrOfChannel       = 1;
    ADC_Init(ADC1, &ADC_InitStruct);

    /* 配置ADC通道，采样时间239.5周期（足够长，保证精度） */
    ADC_RegularChannelConfig(ADC1, PRESSURE_ADC_CH, 1, ADC_SampleTime_239Cycles5);

    /* 使能ADC并校准（带超时保护） */
    ADC_Cmd(ADC1, ENABLE);

    uint32_t timeout;

    ADC_ResetCalibration(ADC1);
    timeout = ADC_TIMEOUT;
    while (ADC_GetResetCalibrationStatus(ADC1) && timeout) {
        timeout--;
    }

    ADC_StartCalibration(ADC1);
    timeout = ADC_TIMEOUT;
    while (ADC_GetCalibrationStatus(ADC1) && timeout) {
        timeout--;
    }

    /* 上电零点校准: 此时管道必须不通水(零压) */
    Pressure_CalZero();
}

/* 单次ADC读取（内部函数）  返回 ADC 值 0-4095，超时返回 0xFFFF */
static uint16_t PressureADC_ReadOnce(void) {
    uint32_t timeout = ADC_TIMEOUT;

    ADC_SoftwareStartConvCmd(ADC1, ENABLE);

    /* 等待转换完成（带超时） */
    while (!ADC_GetFlagStatus(ADC1, ADC_FLAG_EOC)) {
        if (--timeout == 0) {
            return 0xFFFF;  /* 超时返回哨兵值 */
        }
    }

    return ADC_GetConversionValue(ADC1);
}

/* 读取ADC值（20次采样取平均 + 5ms间隔，滤除工频噪声）  返回 0-4095，全部超时返回 0xFFFF */
static uint16_t PressureADC_Read(void) {
    uint32_t sum = 0;
    uint8_t  valid_count = 0;
    uint8_t  i;

    for (i = 0; i < SAMPLE_COUNT; i++) {
        uint16_t val = PressureADC_ReadOnce();
        if (val != 0xFFFF) {  /* 0xFFFF 表示超时，0 是合法的零压力值 */
            sum += val;
            valid_count++;
        }
        if (g_pressure_yield_cb) g_pressure_yield_cb();  /* 采样等待期间 yield */
        Delay_ms(SAMPLE_INTERVAL_MS);   /* 5ms间隔，20次共100ms */
    }

    if (valid_count == 0) return 0xFFFF;  /* 全部超时，返回错误哨兵 */

    return (uint16_t)(sum / valid_count);
}

/* 商家公式：P(Kpa) = 6.2672 × V(伏) = ADC × 6.2672 × 3.3 / 4096
 * （商家按 5V 供电标定，若改 3.3V 供电需乘 5/3.3 补偿，见 PRESS_SUPPLY_COMP） */
float Pressure_GetKpa(void)
{
    uint16_t adc = PressureADC_Read();

    if (adc == 0xFFFF) return -1.0f;   /* 故障哨兵值，区分"零压力"和"无读数" */

    /* 扣除上电零点，读数为相对零压的表压 */
    if (adc > g_zero_adc)
        adc -= g_zero_adc;
    else
        adc = 0;

    /* 商家公式 + 供电补偿 */
    float kpa = (float)adc * 6.2672f * 3.3f / 4096.0f * PRESS_SUPPLY_COMP;

    if (kpa < 0.0f) kpa = 0.0f;  /* 截断负值（传感器零点漂移极小概率出现） */

    return kpa;
}
