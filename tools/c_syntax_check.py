#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""无编译器环境下的 C 源码粗检：剥掉注释与字符串后核对括号配对。

本机没有 ARM 编译器，固件改动无法真正编译。这个脚本用来兜底：
把注释、字符/字符串字面量剔除后再数 {} 和 ()，能抓到绝大多数
"改代码时手滑漏括号"的问题（printf 里的 JSON 花括号不会误报）。

用法：
    python tools/c_syntax_check.py <文件...>
    python tools/c_syntax_check.py 底层水循环/Hardware/*.c 底层水循环/User/*.c

退出码：全部配对返回 0，有不配对返回 1。
"""

import glob
import sys


def strip_literals(src):
    """剔除注释、字符串与字符字面量，只留可参与配对的代码。"""
    out = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c == '/' and i + 1 < n and src[i + 1] == '*':
            j = src.find('*/', i + 2)
            i = n if j < 0 else j + 2
        elif c == '/' and i + 1 < n and src[i + 1] == '/':
            j = src.find('\n', i)
            i = n if j < 0 else j
        elif c in ('"', "'"):
            quote = c
            i += 1
            while i < n:
                if src[i] == '\\':
                    i += 2
                    continue
                if src[i] == quote:
                    i += 1
                    break
                i += 1
        else:
            out.append(c)
            i += 1
    return ''.join(out)


def check(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as fh:
            code = strip_literals(fh.read())
    except OSError as exc:
        print(f'[ERR ] {path}: {exc}')
        return False

    pairs = [('{', '}'), ('(', ')')]
    ok = True
    detail = []
    for left, right in pairs:
        n_l, n_r = code.count(left), code.count(right)
        detail.append(f'{left}{right}={n_l}/{n_r}')
        if n_l != n_r:
            ok = False
    tag = 'OK   ' if ok else 'MISMATCH'
    print(f'[{tag}] {path}  ' + '  '.join(detail))
    return ok


def main():
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return 2

    files = [p for pattern in args for p in (glob.glob(pattern) or [pattern])]
    all_ok = True
    for path in files:
        all_ok &= check(path)
    print('\n全部配对正常' if all_ok else '\n存在括号不配对，请检查上面 MISMATCH 的文件')
    return 0 if all_ok else 1


if __name__ == '__main__':
    sys.exit(main())
