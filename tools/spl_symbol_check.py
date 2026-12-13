#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
spl_symbol_check.py — 无 ARM 编译器时的"未定义 SPL 宏"体检

为什么需要它:
    本机没有 armcc/armclang/arm-none-eabi-gcc，固件改动无法真正编译。
    tools/c_syntax_check.py 只能查括号配对，**查不出拼错的宏名**
    —— 例如把 TIM_ICPSC_DIV1 写成 TIM_ICPrescaler_DIV1，括号完全配对，
    但一编译就是 "identifier not declared"。
    这个脚本把这类错误在改完代码的当场就抓出来。

原理（启发式，不是编译器）:
    1. 从目标 .c（连同它 include 的本地 .h）里收集所有形如
       TIM_xxx / EXTI_xxx / GPIO_xxx / RCC_xxx / ... 的大写标识符；
    2. 把工程里 Library/ + Start/ + 各本地 .h 的全部内容拼成"已知符号池"；
    3. 任何在池子里**完全找不到**的标识符就报出来。

忽略:
    - 后面跟 '(' 的（函数调用，如 TIM_ICInit）
    - 前面是 '.' 或 '->' 的（结构体成员赋值）
    - 本文件自己 #define 出来的名字与纯数字/字符串

用法:
    python tools/spl_symbol_check.py                # 扫 User/ Hardware/ 下所有 .c
    python tools/spl_symbol_check.py <file.c> ...   # 只扫指定文件
退出码: 0 = 全部通过, 1 = 有可疑符号
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FW = os.path.join(ROOT, '底层水循环')

# 只关心外设前缀，避免把普通常量名也扫进来
PREFIXES = ('TIM', 'EXTI', 'GPIO', 'RCC', 'ADC', 'NVIC', 'USART', 'IWDG',
            'SPI', 'I2C', 'DMA', 'FLASH', 'PWR', 'BKP', 'RTC')
TOKEN_RE = re.compile(r'\b((?:%s)_[A-Za-z0-9_]+)\b' % '|'.join(PREFIXES))

# 本地头文件目录（工程自己的）
LOCAL_H_DIRS = [os.path.join(FW, 'User'), os.path.join(FW, 'Hardware'),
                os.path.join(FW, 'System'), os.path.join(FW, 'Library'),
                os.path.join(FW, 'Start')]

STRIP_BLOCK_COMMENT = re.compile(r'/\*.*?\*/', re.S)
STRIP_LINE_COMMENT = re.compile(r'//[^\n]*')
STRIP_STRING = re.compile(r'"(\\.|[^"\\])*"|\'(\\.|[^\'\\])*\'')

# 局部变量声明：`XxxTypeDef 变量名` —— 变量名也带外设前缀（GPIO_InitStructure），
# 必须排除掉，否则全是误报
LOCAL_VAR_RE = re.compile(r'\b\w*TypeDef\s*\**\s*(\w+)\s*(?=[;=\[,])')


def strip_code(text):
    """去掉注释和字符串字面量，保留换行以维持行号大致可用"""
    text = STRIP_BLOCK_COMMENT.sub(lambda m: '\n' * m.group(0).count('\n'), text)
    text = STRIP_LINE_COMMENT.sub('', text)
    text = STRIP_STRING.sub('""', text)
    return text


def build_known_pool():
    """把 Library/Start + 所有本地 .h 全文拼成已知符号池"""
    pool = []
    roots = [os.path.join(FW, 'Library'), os.path.join(FW, 'Start')]
    for r in roots:
        if os.path.isdir(r):
            for name in os.listdir(r):
                if name.endswith(('.h', '.s')):
                    try:
                        with open(os.path.join(r, name), 'r',
                                  encoding='utf-8', errors='ignore') as f:
                            pool.append(f.read())
                    except OSError:
                        pass
    # 本地头文件
    for d in LOCAL_H_DIRS:
        if os.path.isdir(d):
            for name in os.listdir(d):
                if name.endswith('.h'):
                    try:
                        with open(os.path.join(d, name), 'r',
                                  encoding='utf-8', errors='ignore') as f:
                            pool.append(f.read())
                    except OSError:
                        pass
    return '\n'.join(pool)


def collect_local_defines(text):
    """本文件自己 #define 的名字（也算合法）"""
    return set(re.findall(r'#\s*define\s+([A-Za-z_]\w*)', text))


def find_suspects(path, known):
    with open(path, 'r', encoding='utf-8', errors='ignore') as f:
        raw = f.read()
    code = strip_code(raw)
    local_defs = collect_local_defines(raw)
    local_vars = set(LOCAL_VAR_RE.findall(code))

    suspects = {}
    for lineno, line in enumerate(code.splitlines(), 1):
        # 结构体成员赋值（.X = / ->X =）不算
        cleaned = re.sub(r'(?:\.|->)\s*[A-Za-z_]\w*', '', line)
        for m in TOKEN_RE.finditer(cleaned):
            name = m.group(1)
            end = m.end()
            # 后面跟 '(' 的是函数名
            if cleaned[end:end + 1] == '(':
                continue
            if name in local_defs or name in local_vars:
                continue
            if name in known:
                continue
            suspects.setdefault(name, lineno)

    return suspects


def main():
    args = sys.argv[1:]
    if args:
        targets = [a for a in args if a.endswith('.c')]
    else:
        targets = []
        for d in ('User', 'Hardware', 'System'):
            full = os.path.join(FW, d)
            if not os.path.isdir(full):
                continue
            for name in sorted(os.listdir(full)):
                # test_pump_oled.c 等死代码也一起扫，无害
                if name.endswith('.c'):
                    targets.append(os.path.join(full, name))

    if not targets:
        print('没找到要检查的 .c 文件')
        return 1

    known = build_known_pool()
    bad_total = 0

    for path in targets:
        try:
            rel = os.path.relpath(path, ROOT)
        except ValueError:
            rel = path          # 跨盘符时 relpath 会抛异常，直接用原路径
        suspects = find_suspects(path, known)
        if suspects:
            bad_total += len(suspects)
            print('[FAIL ] %s' % rel)
            for name, lineno in sorted(suspects.items(), key=lambda kv: kv[1]):
                print('         第 %-5d 行  找不到定义: %s' % (lineno, name))
        else:
            print('[OK   ] %s' % rel)

    print()
    if bad_total:
        print('⚠ 共 %d 处可疑符号 —— 库头文件里完全找不到，'
              '极可能是拼错的宏名，请逐个核对。' % bad_total)
        return 1
    print('全部通过：没有发现库头文件里不存在的宏/符号')
    return 0


if __name__ == '__main__':
    sys.exit(main())
