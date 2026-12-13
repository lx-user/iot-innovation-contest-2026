#!/usr/bin/env python3
"""用**真实 data.db 的副本**预览导出接口, 不碰生产库。

为什么需要它: 后端在跑的时候不能直接拿 `data.db` 做实验(会抢锁、也可能污染现场数据)。
本脚本把 `后端/data.db`(含 -wal/-shm) 复制到系统临时目录, 把 `models.DB_PATH` 指过去,
跑一次 `init_db()`(顺带验证迁移), 再用 Flask test_client 打真实的 `/api/devices/<id>/export`,
把结果写成项目根目录下的 CSV 预览文件。

用法:
    cd 项目根目录
    后端/.venv/Scripts/python.exe tools/_preview_export.py [device_id] [start] [end]

默认: device 1, 时间范围取 19:40:40~19:41:10(2026-09-18 那次温度+流量同秒报警, 便于肉眼比对)。
"""
import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACK = os.path.join(ROOT, '后端')
sys.path.insert(0, BACK)

DEVICE = sys.argv[1] if len(sys.argv) > 1 else '1'
START = sys.argv[2] if len(sys.argv) > 2 else '2026-09-18 19:40:40'
END = sys.argv[3] if len(sys.argv) > 3 else '2026-09-18 19:41:10'

tmp = os.path.join(tempfile.gettempdir(), 'water_preview_export.db')
for path in (tmp, tmp + '-wal', tmp + '-shm'):
    if os.path.exists(path):
        os.remove(path)
shutil.copy(os.path.join(BACK, 'data.db'), tmp)
for suffix in ('-wal', '-shm'):          # WAL 里可能还有没落主库的数据
    src = os.path.join(BACK, 'data.db' + suffix)
    if os.path.exists(src):
        shutil.copy(src, tmp + suffix)

import models
models.DB_PATH = tmp
models.init_db()                          # 顺带验证迁移(加 resolved_time + 旧行收口)

import jwt as pyjwt
import auth

import server
server.app.config['TESTING'] = True
client = server.app.test_client()

conn = models.get_db()
cols = [c[1] for c in conn.execute('PRAGMA table_info(alarm_history)')]
total = conn.execute('SELECT COUNT(*) FROM alarm_history').fetchone()[0]
resolved = conn.execute('SELECT COUNT(*) FROM alarm_history WHERE resolved=1').fetchone()[0]
owner = conn.execute('SELECT user_id FROM devices WHERE id=?', (DEVICE,)).fetchone()
old_events = [r[0] for r in conn.execute(
    'SELECT event FROM sensor_data WHERE device_id=? AND timestamp BETWEEN ? AND ?',
    (DEVICE, START, END))]
conn.close()

print('alarm_history 列:', cols)
print('报警记录: 总数=%s 已解除=%s 未解除=%s' % (total, resolved, total - resolved))
print('旧「事件」列(sensor_data.event)取值:', set(old_events), '← 恒为正常即证明该列已失效')

owner = owner[0] if owner else None
now = int(time.time())
token = pyjwt.encode({'user_id': owner, 'username': 'preview', 'type': 'access',
                      'iat': now, 'exp': now + 3600}, auth.JWT_SECRET, algorithm='HS256')

resp = client.get('/api/devices/%s/export?start=%s&end=%s' % (DEVICE, START, END),
                  headers={'Authorization': 'Bearer ' + token})
print('导出 HTTP:', resp.status_code, resp.headers.get('Content-Type'))

text = resp.get_data(as_text=True).lstrip('\ufeff')
out = os.path.join(ROOT, '导出CSV预览_%s.csv' % time.strftime('%Y%m%d'))
with open(out, 'w', encoding='utf-8-sig', newline='') as fh:
    fh.write(text)

lines = [ln for ln in text.strip().splitlines() if ln]
print('导出行数(含表头):', len(lines))
hit = [ln for ln in lines[1:] if '过低' in ln or '过高' in ln or '超温' in ln or '过高' in ln]
print('「事件」列有报警标签的行数:', len(hit))
for ln in hit[:5]:
    print('   ', ln)
print('文件:', out)
