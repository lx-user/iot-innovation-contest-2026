/**
 * ds18b20.c — 双路 DS18B20 温度驱动
 * 通道1 = PA1(进水)，通道2 = PB5(出水)。引脚见 config.h。
 */
#include "ds18b20.h"
#include "Delay.h"

#define TIMEOUT  1000

static GPIO_TypeDef *port = DS18B20_1_PORT;
static uint16_t      pin  = DS18B20_1_PIN;

static void (*yield_cb)(void) = 0;

static void select(uint8_t ch)
{
    if (ch == 2) { port = DS18B20_2_PORT; pin = DS18B20_2_PIN; }
    else         { port = DS18B20_1_PORT; pin = DS18B20_1_PIN; }
}

static void io_out(void)
{
    GPIO_InitTypeDef s;
    s.GPIO_Pin   = pin;
    s.GPIO_Mode  = GPIO_Mode_Out_PP;
    s.GPIO_Speed = GPIO_Speed_50MHz;
    GPIO_Init(port, &s);
}

static void io_in(void)
{
    GPIO_InitTypeDef s;
    s.GPIO_Pin   = pin;
    s.GPIO_Mode  = GPIO_Mode_IN_FLOATING;
    GPIO_Init(port, &s);
}

static uint8_t read_pin(void)
{
    return GPIO_ReadInputDataBit(port, pin);
}

static void wait_convert(void)   /* 750ms 分 15 段，每段 yield 一次 */
{
    uint8_t i;
    for (i = 0; i < 15; i++)
    {
        Delay_ms(50);
        if (yield_cb) yield_cb();
    }
}

static uint8_t reset(void)       /* 0 = 有应答 */
{
    uint32_t t;

    io_out();
    GPIO_ResetBits(port, pin);
    Delay_us(480);
    GPIO_SetBits(port, pin);
    Delay_us(60);

    io_in();
    t = TIMEOUT;
    while (read_pin() && t) t--;
    if (t == 0) return 1;

    t = TIMEOUT;
    while (!read_pin() && t) t--;
    return 0;
}

static void write_byte(uint8_t data)
{
    uint8_t i;
    io_out();
    for (i = 0; i < 8; i++)
    {
        GPIO_ResetBits(port, pin);
        Delay_us(2);
        if (data & 0x01) GPIO_SetBits(port, pin);
        else             GPIO_ResetBits(port, pin);
        Delay_us(60);
        GPIO_SetBits(port, pin);
        Delay_us(2);
        data >>= 1;
    }
}

static uint8_t read_byte(void)
{
    uint8_t i, data = 0;
    for (i = 0; i < 8; i++)
    {
        io_out();
        GPIO_ResetBits(port, pin);
        Delay_us(2);
        GPIO_SetBits(port, pin);
        Delay_us(3);

        io_in();
        if (read_pin()) data |= (1 << i);
        Delay_us(55);
    }
    return data;
}

static uint8_t crc8(uint8_t *data, uint8_t len)
{
    uint8_t crc = 0, i, j;
    for (i = 0; i < len; i++)
    {
        crc ^= data[i];
        for (j = 0; j < 8; j++)
            crc = (crc & 0x01) ? ((crc >> 1) ^ 0x8C) : (crc >> 1);
    }
    return crc;
}

void DS18B20_Init(void)
{
    GPIO_InitTypeDef s;

    RCC_APB2PeriphClockCmd(DS18B20_1_CLK | DS18B20_2_CLK, ENABLE);

    s.GPIO_Pin   = DS18B20_1_PIN;
    s.GPIO_Mode  = GPIO_Mode_Out_PP;
    s.GPIO_Speed = GPIO_Speed_50MHz;
    GPIO_Init(DS18B20_1_PORT, &s);
    GPIO_SetBits(DS18B20_1_PORT, DS18B20_1_PIN);

    s.GPIO_Pin = DS18B20_2_PIN;
    GPIO_Init(DS18B20_2_PORT, &s);
    GPIO_SetBits(DS18B20_2_PORT, DS18B20_2_PIN);
}

void DS18B20_SetYieldCallback(void (*cb)(void))
{
    yield_cb = cb;
}

void DS18B20_StartConvert(uint8_t ch)
{
    select(ch);
    if (reset()) return;
    write_byte(0xCC);   /* Skip ROM */
    write_byte(0x44);   /* 启动转换 */
}

void DS18B20_WaitConvertPub(void)
{
    wait_convert();
}

/* 读已转换通道的温度，故障返回 -999 */
float DS18B20_ReadConverted(uint8_t ch)
{
    uint8_t sp[9], i, all_zero = 1;
    int16_t raw;

    select(ch);
    if (reset()) return DS18B20_ERROR_TEMP;
    write_byte(0xCC);
    write_byte(0xBE);   /* Read Scratchpad */

    for (i = 0; i < 9; i++)
        sp[i] = read_byte();

    if (crc8(sp, 8) != sp[8]) return DS18B20_ERROR_TEMP;

    for (i = 0; i < 8; i++)
        if (sp[i] != 0) { all_zero = 0; break; }
    if (all_zero) return DS18B20_ERROR_TEMP;

    raw = (int16_t)(((uint16_t)sp[1] << 8) | sp[0]);
    if (raw == 0x0550 || raw == (int16_t)0xFFFF) return DS18B20_ERROR_TEMP;

    return raw * 0.0625f;   /* 12 位分辨率 1LSB = 0.0625℃ */
}
