#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""组装技能赛提交包：全部源代码 + 数据库文件 + 手机端 App。

设计要点（勿改）：
- 只收源码，排除编译/依赖产物：Objects/ build/ Listings/ DebugConfig/
  .venv/ wheels/ node_modules/ __pycache__/ .git/ .idea/ *.uvguix.* 日志与备份。
  不排除的话 底层水循环 115M + 后端 68M + app 362M 会全部灌进来。
- 数据库除 data.db 原件外，另导出 CSV，便于评委直接查看（CSV 带表头）。
- users 表含口令哈希，**不导出**。
"""
import csv
import os
import shutil
import sqlite3

ROOT = r"D:\Desktop\物联网技能赛_cd\物联网技能_cd\物联网技能_update"
OUT = os.path.join(ROOT, "技能赛提交文件")
SRC = os.path.join(OUT, "全部源代码")
DBDIR = os.path.join(OUT, "数据库文件")
APPDIR = os.path.join(OUT, "手机端App")

IGNORE = shutil.ignore_patterns(
    "__pycache__", "*.pyc", "*.pyo",
    ".venv", "venv", "wheels",
    ".idea", ".git", ".gitignore", ".expo", ".gradle",
    "node_modules",
    "Objects", "Listings", "build", "DebugConfig",
    "*.uvguix.*", "*.log", "*.bak-*", "*.apk",
    "*.o", "*.d", "*.crf", "*.axf", "*.htm", "*.lnp", "*.dep", "*.iex", "*.map",
)


def cp(rel, dst_rel=None):
    s = os.path.join(ROOT, rel)
    if not os.path.exists(s):
        print("  !! 缺失，跳过:", rel)
        return
    d = os.path.join(SRC, dst_rel or rel)
    if os.path.isdir(s):
        shutil.copytree(s, d, ignore=IGNORE, dirs_exist_ok=True)
    else:
        os.makedirs(os.path.dirname(d), exist_ok=True)
        shutil.copy2(s, d)
    print("  源码 +", rel)


def fresh(d):
    if os.path.isdir(d):
        shutil.rmtree(d)
    os.makedirs(d, exist_ok=True)


print("== 清理旧目录 ==")
for d in (SRC, DBDIR, APPDIR):
    fresh(d)

print("== 拷贝源代码 ==")
cp("底层水循环")                        # User/Hardware/Start/System/Library + uvprojx + README
cp("后端")
cp("bridge")
cp("模拟智能判定服务")
cp(r"app(webview)", r"app(webview)")    # 只留 App.tsx / app.json / package.json 等

print("== 导出数据库 ==")
dbfile = os.path.join(ROOT, "后端", "data.db")
if os.path.isfile(dbfile):
    shutil.copy2(dbfile, os.path.join(DBDIR, "data.db"))
    print("  data.db 已复制")
    con = sqlite3.connect(dbfile)
    con.row_factory = sqlite3.Row
    for tbl in ("sensor_data", "alarm_history", "judge_records",
                "alarm_config", "devices", "sensor_data_hourly"):
        try:
            rows = con.execute('SELECT * FROM "%s"' % tbl).fetchall()
        except sqlite3.Error as e:
            print("  跳过", tbl, e)
            continue
        path = os.path.join(DBDIR, tbl + ".csv")
        with open(path, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            if rows:
                w.writerow(rows[0].keys())
                w.writerows([tuple(r) for r in rows])
            else:
                cols = [d[0] for d in con.execute('SELECT * FROM "%s" LIMIT 1' % tbl).description]
                w.writerow(cols)
        print("  %-20s %5d 行 -> %s.csv" % (tbl, len(rows), tbl))
    con.close()
else:
    print("  !! 未找到 data.db")

print("== 拷贝 App 安装包 ==")
apk = os.path.join(ROOT, "app(webview)", "water-monitor-app.apk")
if os.path.isfile(apk):
    shutil.copy2(apk, os.path.join(APPDIR, "water-monitor-app.apk"))
    print("  APK 已复制 (%.1f MB)" % (os.path.getsize(apk) / 1048576))
else:
    print("  !! 未找到 APK")

print("== 体积 ==")
for d in (SRC, DBDIR, APPDIR):
    tot = sum(os.path.getsize(os.path.join(r, f))
              for r, _, fs in os.walk(d) for f in fs)
    print("  %-14s %8.2f MB" % (os.path.basename(d), tot / 1048576))
