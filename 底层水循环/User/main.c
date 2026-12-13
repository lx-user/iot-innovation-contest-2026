/**
 * main.c — 主程序
 *
 * 采集进水/出水温度、压力、流量，USART2 周期上报 JSON，并解析下行命令
 * 控制水泵和加热棒。报警阈值判定在服务端，固件只上报原始数据。
 *
 * 上行：{"temp_in":25.3,"temp_out":26.1,"pressure":10.5,"flow":2.1,
 *        "pump1":1,"pump2":0,"p2s":100,"heater":0}
 * 下行：{"pump1":0/1} {"pump2":0/1} {"pump1_speed":0-100}
 *       {"pump2_speed":0-100} {"heater":0/1}
 */
#include <stdio.h>
#include <string.h>
#include "stm32f10x.h"
#include "stm32f10x_it.h"   /* g_sys_tick_ms */
#include "stm32f10x_iwdg.h"
#include "config.h"
#include "Delay.h"
#include "OLED.h"
#include "pump.h"
#include "relay.h"
#include "ds18b20.h"
#include "Serial.h"
#include "pressure_sensor.h"
#include "YF401.h"

static uint32_t g_last_report = 0;   /* 上次周期上报时刻 */
static uint32_t g_last_upload = 0;   /* 上次实际发送时刻（含命令回显） */

/* 最近一次读数，命令回显时复用，不必等下次采样 */
static float g_ti = 0.0f, g_to = 0.0f, g_pr = 0.0f, g_fl = 0.0f;

#define CMD_ECHO_MIN_GAP_MS  200u    /* 命令回显最小间隔 */

/* 断网保护：固件无网络栈，只能靠"最近是否收到下行报文"判断链路是否可信 */
static uint32_t g_last_link_ms = 0;
static uint8_t  g_link_ok      = 1;

static void UART_ProcessCommand(void);
static int  json_get_int(const char *json, const char *key);
static int  json_get_int_multi(const char *json, const char *key);
static void Data_Upload(float temp_in, float temp_out, float pressure_kpa, float flow);

/* 非阻塞延时：等待期间继续轮询串口命令，降低控制延迟 */
static void Delay_Yield(uint32_t ms)
{
    uint32_t loops = ms / 10;
    for (uint32_t i = 0; i < loops; i++) {
        Delay_ms(10);
        UART_ProcessCommand();
    }
}

/* DS18B20 / 压力采样等待期间的回调，同样轮询命令 */
static void System_Yield(void)
{
    UART_ProcessCommand();
}

/* TIM2 1ms 中断 → g_sys_tick_ms 每 1ms 自增（系统时基） */
static void TIM2_Tick_Init(void)
{
    TIM_TimeBaseInitTypeDef tim;
    NVIC_InitTypeDef        nvic;

    RCC_APB1PeriphClockCmd(RCC_APB1Periph_TIM2, ENABLE);

    tim.TIM_Prescaler     = 71;    /* 72MHz / 72 = 1MHz */
    tim.TIM_Period        = 999;   /* 1MHz / 1000 = 1kHz (1ms) */
    tim.TIM_ClockDivision = TIM_CKD_DIV1;
    tim.TIM_CounterMode   = TIM_CounterMode_Up;
    TIM_TimeBaseInit(TIM2, &tim);
    TIM_ITConfig(TIM2, TIM_IT_Update, ENABLE);

    nvic.NVIC_IRQChannel                   = TIM2_IRQn;
    nvic.NVIC_IRQChannelPreemptionPriority = 2;
    nvic.NVIC_IRQChannelSubPriority        = 0;
    nvic.NVIC_IRQChannelCmd                = ENABLE;
    NVIC_Init(&nvic);

    TIM_Cmd(TIM2, ENABLE);
}

/* 独立看门狗：LSI 40kHz/64 = 625Hz，2500 计数 ≈ 4s 超时。
 * 主循环最长阻塞远小于 4s，跑飞即复位 */
static void IWDG_Init(void)
{
    IWDG_WriteAccessCmd(IWDG_WriteAccess_Enable);
    IWDG_SetPrescaler(IWDG_Prescaler_64);
    IWDG_SetReload(2500);
    IWDG_ReloadCounter();
    IWDG_Enable();
}

static void System_Init(void)
{
#if DISPLAY_OLED_ENABLE
    OLED_Init();
#endif
    Pump_Init();          /* 双泵 MOSFET */
    Relay_Init();         /* 加热棒继电器 */
    USART2_Init(UART_BAUDRATE);

    DS18B20_Init();
    DS18B20_SetYieldCallback(System_Yield);
    PressureADC_Init();
    PressureADC_SetYieldCallback(System_Yield);
    YF401_Init();

    TIM2_Tick_Init();

    IWDG_Init();          /* 外设初始化完成后再开看门狗 */
}

/* 读取全部传感器，范围外的异常值保留上次读数 */
static void Sensors_Read(float *temp_in, float *temp_out,
                         float *pressure_kpa, float *flow)
{
    /* 双路 DS18B20 并行转换，共用一次 750ms 等待 */
    DS18B20_StartConvert(1);
    DS18B20_StartConvert(2);
    DS18B20_WaitConvertPub();
    float t1 = DS18B20_ReadConverted(1);
    float t2 = DS18B20_ReadConverted(2);
    if (t1 > -50.0f && t1 < 150.0f) *temp_in  = t1;
    if (t2 > -50.0f && t2 < 150.0f) *temp_out = t2;

    float p = Pressure_GetKpa();
    if (p >= 0.0f) *pressure_kpa = p;   /* <0 表示传感器无读数 */

    *flow = YF401_GetFlowRate();

    g_ti = *temp_in;                    /* 供命令回显复用 */
    g_to = *temp_out;
    g_pr = *pressure_kpa;
    g_fl = *flow;
}

/* OLED 显示：温度 / 压力流量 / 执行器与链路 / 泵挡位 */
static void OLED_Update(float temp_in, float temp_out,
                        float pressure_kpa, float flow)
{
#if DISPLAY_OLED_ENABLE
    char buf[20];

    snprintf(buf, sizeof(buf), "Ti:%.1f To:%.1f", temp_in, temp_out);
    OLED_ShowString(1, 1, buf);

    snprintf(buf, sizeof(buf), "Pr:%.1f Fl:%.2f", pressure_kpa, flow);
    OLED_ShowString(2, 1, buf);

    /* L:0 = 链路断、加热棒被强制关 */
    snprintf(buf, sizeof(buf), "P1:%d P2:%d H%d L%d",
             Pump1_GetState(), Pump2_GetState(), HEATER_READ(), g_link_ok);
    OLED_ShowString(3, 1, buf);

    snprintf(buf, sizeof(buf), "P1:%3d%% P2:%3d%%", Pump1_GetSpeed(), Pump2_GetSpeed());
    OLED_ShowString(4, 1, buf);
#else
    (void)temp_in; (void)temp_out; (void)pressure_kpa; (void)flow;
#endif
}

/* 上报一帧 JSON；p1s/p2s 是泵挡位百分比，只会是 0/50/100 */
static void Data_Upload(float temp_in, float temp_out,
                        float pressure_kpa, float flow)
{
    printf("{\"temp_in\":%.1f,\"temp_out\":%.1f,\"pressure\":%.1f,\"flow\":%.2f,"
           "\"pump1\":%u,\"p1s\":%u,\"pump2\":%u,\"p2s\":%u,\"heater\":%u}\n",
           temp_in, temp_out, pressure_kpa, flow,
           Pump1_GetState(), Pump1_GetSpeed(), Pump2_GetState(), Pump2_GetSpeed(), HEATER_READ());
    g_last_upload = g_sys_tick_ms;
}

/* 收到命令后立即补发一帧，界面不用等下个上报周期；200ms 内只补一帧防刷屏 */
static void Actuator_Echo(void)
{
    if ((uint32_t)(g_sys_tick_ms - g_last_upload) < CMD_ECHO_MIN_GAP_MS)
        return;
    Data_Upload(g_ti, g_to, g_pr, g_fl);
    OLED_Update(g_ti, g_to, g_pr, g_fl);
}

/* 取 JSON 里 key 后面的单个数字：{"pump1":1} → 1；找不到返回 -1 */
static int json_get_int(const char *json, const char *key)
{
    const char *p = strstr(json, key);
    if (!p) return -1;

    p = strchr(p, ':');
    if (!p) return -1;
    p++;

    while (*p == ' ') p++;
    if (*p >= '0' && *p <= '9')
    {
        char next = *(p + 1);
        /* 只读一位，且后面必须是分隔符，避免 "pump1":10 误匹配 */
        if (next == ',' || next == '}' || next == '\0' || next == '\r' || next == '\n')
            return (int)(*p - '0');
    }
    return -1;
}

/* 取多位数字版本：{"pump2_speed":60} → 60；找不到返回 -1 */
static int json_get_int_multi(const char *json, const char *key)
{
    const char *p = strstr(json, key);
    int val = 0;
    if (!p) return -1;

    p = strchr(p, ':');
    if (!p) return -1;
    p++;

    while (*p == ' ') p++;
    if (*p >= '0' && *p <= '9')
    {
        while (*p >= '0' && *p <= '9')
        {
            val = val * 10 + (int)(*p - '0');
            if (val > 10000) return -1;
            p++;
        }
        return val;
    }
    return -1;
}

/* 断网保护：下行链路超时强制断加热棒（水泵保留散热），
 * 恢复后不自动重开，等后端再下发 heater_on */
static void Link_Check(void)
{
#if !LINK_PROTECT_ENABLE
    g_link_ok = 1;
    return;
#else
    /* 无符号相减，天然处理 g_sys_tick_ms 回绕 */
    if ((uint32_t)(g_sys_tick_ms - g_last_link_ms) <= LINK_TIMEOUT_MS)
    {
        if (!g_link_ok)
        {
            g_link_ok = 1;
            printf("[LINK] restored\n");
            Actuator_Echo();    /* 恢复就补一帧，让后端立刻看到真实状态 */
        }
        return;
    }

    HEATER_OFF();   /* 每圈重写一次，兼作继电器 EMI 后的状态复位 */

    if (g_link_ok)
    {
        g_link_ok = 0;
        printf("[LINK] lost -> HEATER_OFF\n");
    }
#endif
}

/* 非阻塞处理下行命令；本函数也会被采样等待期间的 yield 回调调用，
 * 所以命令执行最迟 50ms 内完成 */
static void UART_ProcessCommand(void)
{
    char line[64];
    uint8_t applied = 0;

    while (USART2_ReadLine(line, sizeof(line)) > 0)
    {
        int v;

        /* 任何下行报文（心跳或命令）都刷新链路计时 */
        g_last_link_ms = g_sys_tick_ms;

        v = json_get_int_multi(line, "\"pump1_speed\"");
        if (v >= 0 && v <= 100)
        {
            Pump1_SetSpeed((uint8_t)v);
            applied = 1;
        }

        v = json_get_int_multi(line, "\"pump2_speed\"");
        if (v >= 0 && v <= 100)
        {
            Pump2_SetSpeed((uint8_t)v);
            applied = 1;
        }

        /* 精确匹配带引号的 "pump1" */
        v = json_get_int(line, "\"pump1\"");
        if (v == 0)      { Pump1_Stop();  applied = 1; }
        else if (v == 1) { Pump1_Start(); applied = 1; }

        v = json_get_int(line, "\"pump2\"");
        if (v == 0)      { Pump2_Stop();  applied = 1; }
        else if (v == 1) { Pump2_Start(); applied = 1; }

        v = json_get_int(line, "\"heater\"");
        if (v == 0)      { HEATER_OFF();  applied = 1; }
        else if (v == 1) { HEATER_ON();   applied = 1; }
    }

    if (applied)
        Actuator_Echo();
}

int main(void)
{
    float temp_in      = 0.0f;
    float temp_out     = 0.0f;
    float pressure_kpa = 0.0f;
    float flow         = 0.0f;

    System_Init();

#if DISPLAY_OLED_ENABLE
    OLED_Clear();
    OLED_ShowString(1, 1, "Water Cycle Sys");
#endif

    g_last_report = g_sys_tick_ms;
    g_last_link_ms = g_sys_tick_ms;   /* 给链路建立留出超时窗口 */
    Delay_Yield(1000);

    while (1)
    {
        IWDG_ReloadCounter();

        /* 每圈按意图状态重写执行器 GPIO，纠正 EMI 造成的翻转 */
        Pump_Refresh();
        Relay_Refresh();

        /* 流量门控：只跟随接了流量传感器的那台泵 */
#if YF401_GATE_PUMP2_ONLY
        YF401_SetEnabled(Pump2_GetState());
#else
        YF401_SetEnabled(Pump1_GetState() || Pump2_GetState());
#endif

        UART_ProcessCommand();
        Link_Check();

        /* 每 REPORT_INTERVAL_S 秒：读传感器 → 显示 → 上报 */
        if (g_sys_tick_ms - g_last_report >= (uint32_t)REPORT_INTERVAL_S * 1000)
        {
            g_last_report = g_sys_tick_ms;

            Sensors_Read(&temp_in, &temp_out, &pressure_kpa, &flow);
            OLED_Update(temp_in, temp_out, pressure_kpa, flow);
            Data_Upload(temp_in, temp_out, pressure_kpa, flow);
        }

        Delay_Yield(20);
    }
}
