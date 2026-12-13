# -*- coding: utf-8 -*-
"""把 技能赛提交文件/*.svg 转成 PDF + PNG。

为什么用浏览器无头模式:
    本机没有 ImageMagick / rsvg-convert / inkscape，也没有 cairosvg 需要的
    libcairo；但 Chrome/Edge 一定在。用它们的 --headless --print-to-pdf /
    --screenshot 渲染矢量图，中文由系统字体提供，零额外依赖。
    ⚠ 注意 Windows 自带的 C:\\Windows\\System32\\convert.exe 是"磁盘格式转换"
      工具，不是 ImageMagick，千万别拿它转图。

用法:
    python docs/_svg2pdf.py              # 转换 技能赛提交文件/ 下所有 .svg
    python docs/_svg2pdf.py <a.svg> ...  # 只转指定文件
"""
import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, '技能赛提交文件')

BROWSERS = [
    r'C:\Program Files\Google\Chrome\Application\chrome.exe',
    r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
    r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
    r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
]

VIEWBOX_RE = re.compile(r'viewBox="0 0 ([\d.]+) ([\d.]+)"')


def find_browser():
    for p in BROWSERS:
        if os.path.isfile(p):
            return p
    return None


def wrap_html(svg_text, w, h):
    """把 SVG 内联进一个按像素定尺寸的页面，避免任何留白/缩放"""
    return (
        '<!doctype html><html><head><meta charset="utf-8"><style>'
        '@page {{ size: %dpx %dpx; margin: 0; }}'
        'html,body {{ margin:0; padding:0; background:#ffffff; }}'
        'svg {{ display:block; width:%dpx; height:%dpx; }}'
        '</style></head><body>%s</body></html>' % (w, h, w, h, svg_text)
    )


def run(cmd, timeout=120):
    return subprocess.run(cmd, capture_output=True, timeout=timeout)


def convert_one(browser, svg_path, tmp_dir):
    name = os.path.splitext(os.path.basename(svg_path))[0]
    with open(svg_path, 'r', encoding='utf-8') as f:
        svg_text = f.read()

    m = VIEWBOX_RE.search(svg_text)
    w, h = (float(m.group(1)), float(m.group(2))) if m else (1240.0, 880.0)
    w, h = int(w), int(h)

    # ⚠ 临时文件全部放在纯 ASCII 路径下：把中文路径当命令行参数传给
    #   Chrome 这种原生程序，在这套 Git Bash 环境里容易出编码问题。
    html_path = os.path.join(tmp_dir, 'page.html')
    pdf_tmp = os.path.join(tmp_dir, 'out.pdf')
    png_tmp = os.path.join(tmp_dir, 'out.png')

    with open(html_path, 'w', encoding='utf-8') as f:
        f.write(wrap_html(svg_text, w, h))

    url = 'file:///' + html_path.replace('\\', '/')

    base = ['--headless=new', '--disable-gpu', '--hide-scrollbars',
            '--no-sandbox', '--force-device-scale-factor=1',
            '--virtual-time-budget=3000']

    r1 = run([browser] + base +
             ['--no-pdf-header-footer', '--print-to-pdf=' + pdf_tmp, url])
    r2 = run([browser] + base +
             ['--screenshot=' + png_tmp, '--window-size=%d,%d' % (w, h), url])

    ok = []
    if os.path.isfile(pdf_tmp) and os.path.getsize(pdf_tmp) > 0:
        shutil.copyfile(pdf_tmp, os.path.join(SRC, name + '.pdf'))
        ok.append('PDF %d KB' % (os.path.getsize(pdf_tmp) // 1024))
    else:
        ok.append('PDF 失败 (%s)' % (r1.stderr[-200:] if r1.stderr else 'no output'))

    if os.path.isfile(png_tmp) and os.path.getsize(png_tmp) > 0:
        shutil.copyfile(png_tmp, os.path.join(SRC, name + '.png'))
        ok.append('PNG %d KB' % (os.path.getsize(png_tmp) // 1024))
    else:
        ok.append('PNG 失败')

    return ok


def main():
    browser = find_browser()
    if not browser:
        print('找不到 Chrome / Edge，无法转换')
        return 1
    print('渲染器:', browser)

    args = sys.argv[1:]
    if args:
        targets = args
    else:
        targets = sorted(glob.glob(os.path.join(SRC, '*.svg')))
    if not targets:
        print('没有找到 .svg')
        return 1

    with tempfile.TemporaryDirectory() as tmp_dir:
        for t in targets:
            res = convert_one(browser, t, tmp_dir)
            print('[OK   ] %s  ->  %s' % (os.path.basename(t), ' | '.join(res)))
    print('\n输出目录:', SRC)
    return 0


if __name__ == '__main__':
    sys.exit(main())
