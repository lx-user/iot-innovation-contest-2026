/**
 * Serial.h — USART2 串口驱动
 */
#ifndef __SERIAL_H
#define __SERIAL_H

#include "stm32f10x.h"
#include <stdint.h>
#include <stdio.h>

void     USART2_Init(uint32_t baud);
uint16_t USART2_ReadLine(char *buf, uint16_t max_len);  /* 非阻塞读一行，返回长度 */

int fputc(int ch, FILE *f);      /* printf 重定向 */

#endif /* __SERIAL_H */
