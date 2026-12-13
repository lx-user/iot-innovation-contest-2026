/**
 * Serial.c — USART2 串口驱动 + 环形缓冲区
 *
 * PA2=TX(复用推挽), PA3=RX(浮空输入), 115200-8N1。
 * 接收中断把字节塞进环形缓冲，主循环用 USART2_ReadLine 取整行。
 */
#include "Serial.h"
#include <string.h>

#define RX_BUF_SIZE  1024       /* 必须是 2 的幂 */
#define RB_MASK      (RX_BUF_SIZE - 1)

typedef struct {
    uint8_t  buffer[RX_BUF_SIZE];
    volatile uint16_t head;     /* 写指针（ISR） */
    volatile uint16_t tail;     /* 读指针（主循环） */
} RingBuffer_t;

static RingBuffer_t rx_ring;

/* 入队（ISR 调用），满时丢最旧字节 */
static void rb_push(uint8_t byte)
{
    uint16_t next = (rx_ring.head + 1) & RB_MASK;

    if (next == rx_ring.tail)
        rx_ring.tail = (rx_ring.tail + 1) & RB_MASK;

    rx_ring.buffer[rx_ring.head] = byte;
    rx_ring.head = next;
}

/* 出队（主循环调用），空时返回 0 */
static uint8_t rb_pop(uint8_t *byte)
{
    if (rx_ring.head == rx_ring.tail) return 0;

    *byte = rx_ring.buffer[rx_ring.tail];
    rx_ring.tail = (rx_ring.tail + 1) & RB_MASK;
    return 1;
}

void USART2_Init(uint32_t baud)
{
    GPIO_InitTypeDef GPIO_InitStructure;
    USART_InitTypeDef USART_InitStructure;
    NVIC_InitTypeDef NVIC_InitStructure;

    RCC_APB2PeriphClockCmd(RCC_APB2Periph_GPIOA, ENABLE);
    RCC_APB1PeriphClockCmd(RCC_APB1Periph_USART2, ENABLE);

    /* PA2=TX(AF_PP), PA3=RX(IN_FLOATING) */
    GPIO_InitStructure.GPIO_Speed = GPIO_Speed_50MHz;

    GPIO_InitStructure.GPIO_Pin  = GPIO_Pin_2;
    GPIO_InitStructure.GPIO_Mode = GPIO_Mode_AF_PP;
    GPIO_Init(GPIOA, &GPIO_InitStructure);

    GPIO_InitStructure.GPIO_Pin  = GPIO_Pin_3;
    GPIO_InitStructure.GPIO_Mode = GPIO_Mode_IN_FLOATING;
    GPIO_Init(GPIOA, &GPIO_InitStructure);

    /* 8N1，无流控，双工 */
    USART_InitStructure.USART_BaudRate            = baud;
    USART_InitStructure.USART_WordLength          = USART_WordLength_8b;
    USART_InitStructure.USART_StopBits            = USART_StopBits_1;
    USART_InitStructure.USART_Parity              = USART_Parity_No;
    USART_InitStructure.USART_HardwareFlowControl = USART_HardwareFlowControl_None;
    USART_InitStructure.USART_Mode                = USART_Mode_Rx | USART_Mode_Tx;
    USART_Init(USART2, &USART_InitStructure);

    /* 接收中断优先级给最高，串口数据不能丢 */
    NVIC_InitStructure.NVIC_IRQChannel                   = USART2_IRQn;
    NVIC_InitStructure.NVIC_IRQChannelPreemptionPriority = 1;
    NVIC_InitStructure.NVIC_IRQChannelSubPriority        = 1;
    NVIC_InitStructure.NVIC_IRQChannelCmd                = ENABLE;
    NVIC_Init(&NVIC_InitStructure);

    USART_ITConfig(USART2, USART_IT_RXNE, ENABLE);
    USART_Cmd(USART2, ENABLE);

    rx_ring.head = 0;
    rx_ring.tail = 0;
}

/* 收到字节入环形缓冲*/
void USART2_IRQHandler(void)
{
    if (USART_GetITStatus(USART2, USART_IT_RXNE) != RESET)
    {
        uint8_t ch = (uint8_t)USART_ReceiveData(USART2);
        rb_push(ch);
        USART_ClearITPendingBit(USART2, USART_IT_RXNE);
    }

    /* ORE 溢出：读 DR 清标志，否则中断反复触发卡死 */
    if (USART_GetITStatus(USART2, USART_IT_ORE) != RESET)
        (void)USART_ReceiveData(USART2);
}

/* 阻塞发送单字节 */
static void usart2_send_byte(uint8_t ch)
{
    while (USART_GetFlagStatus(USART2, USART_FLAG_TXE) == RESET);
    USART_SendData(USART2, ch);
    while (USART_GetFlagStatus(USART2, USART_FLAG_TC) == RESET);
}

/* 读一行（\n 分隔），非阻塞。
 * 半行暂存装配区不丢弃，下次继续凑；\r 丢弃兼容 CRLF；超长丢整行防错位 */
#define LINE_BUF  64
static char     s_line[LINE_BUF];
static uint16_t s_line_len = 0;

uint16_t USART2_ReadLine(char *buf, uint16_t max_len)
{
    uint8_t byte;

    if (max_len < 2) return 0;

    while (rb_pop(&byte))
    {
        if (byte == '\r') continue;                    /* 兼容 CRLF */

        if (byte == '\n' || byte == 0x00)
        {
            uint16_t copy = (s_line_len > max_len - 1) ? (max_len - 1) : s_line_len;
            memcpy(buf, s_line, copy);
            buf[copy] = '\0';
            s_line_len = 0;
            return copy;
        }

        if (s_line_len < LINE_BUF - 1)
            s_line[s_line_len++] = (char)byte;         /* 半行暂存 */
        else
            s_line_len = 0;                            /* 超长丢整行 */
    }

    return 0;
}

/* printf 重定向 → USART2（Keil 需勾选 MicroLIB） */
int fputc(int ch, FILE *f)
{
    (void)f;
    usart2_send_byte((uint8_t)ch);
    return ch;
}
