"""
数据库模型 - 多设备 IoT 系统
支持用户认证、设备管理、传感器数据存储

========== 数据库表结构 ==========
1. users           - 用户表（注册/登录用）
2. devices         - 设备表（每个用户可有多个设备）
3. sensor_data     - 传感器数据表（核心数据，每秒一条记录）
4. alarm_config    - 报警配置表（每个设备独立的阈值设置）
5. sensor_data_hourly - 数据归档表（按小时聚合，节省空间）

========== 表关系 ==========
users(1) ←→ (N)devices(1) ←→ (N)sensor_data
devices(1) ←→ (1)alarm_config
devices(1) ←→ (N)sensor_data_hourly

========== 关键设计 ==========
- SQLite WAL 模式：支持并发读写（MQTT线程写，Flask线程读）
- 外键级联删除：删除设备时自动清理关联数据
- 自动迁移：检测旧表结构，自动添加新列（device_id, temperature_in/out, event, mode）
- 数据归档：超过7天的数据按小时聚合，释放空间
"""

import sqlite3
import os
import logging
from datetime import datetime, timedelta

log = logging.getLogger(__name__)

DB_PATH = os.path.join(os.path.dirname(__file__), 'data.db')


def get_db():
    """获取数据库连接"""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


# 分页上限：防止 ?per_page=-1 之类绕过限制
#   - SQLite 中 LIMIT -1 等于"不限量"，会把整表拉出来（导出/大屏接口被放大）
#   - per_page=0 会让 pages=(total+0-1)//0 触发 ZeroDivisionError
#   - page<1 会产生负 OFFSET
# 取 100000：既能拦住"不限量"拉全表，又不会截断日报/汇总接口
# 内部按天取样用的 per_page=86400（1Hz 一天的量），必须放行。
PAGE_SIZE_MAX = 100000


def clamp_pagination(page, per_page):
    """把 page/per_page 钳制到安全范围，返回 (page, per_page)。"""
    try:
        page = int(page)
    except (TypeError, ValueError):
        page = 1
    try:
        per_page = int(per_page)
    except (TypeError, ValueError):
        per_page = 100
    page = max(1, page)
    per_page = max(1, min(per_page, PAGE_SIZE_MAX))
    return page, per_page


def init_db():
    """初始化数据库表（支持旧数据库迁移）"""
    conn = get_db()
    try:
        c = conn.cursor()

        # 用户表
        c.execute('''CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )''')

        # 设备表
        c.execute('''CREATE TABLE IF NOT EXISTS devices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_name TEXT NOT NULL,
            device_type TEXT DEFAULT 'water_monitor',
            location TEXT DEFAULT '',
            status TEXT DEFAULT 'offline',
            serial_port TEXT DEFAULT '',
            user_id INTEGER,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id)
        )''')

        # 检查旧 sensor_data 表是否需要迁移
        c.execute("PRAGMA table_info(sensor_data)")
        columns = [col[1] for col in c.fetchall()]

        if not columns:
            c.execute('''CREATE TABLE sensor_data (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id INTEGER,
                temperature REAL,
                temperature_in REAL,
                temperature_out REAL,
                flow REAL,
                pressure REAL,
                event TEXT DEFAULT '正常',
                mode TEXT DEFAULT '手动',
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE CASCADE
            )''')
        else:
            if 'device_id' not in columns:
                c.execute('ALTER TABLE sensor_data ADD COLUMN device_id INTEGER DEFAULT 1')
            if 'temperature_in' not in columns:
                c.execute('ALTER TABLE sensor_data ADD COLUMN temperature_in REAL')
                c.execute('UPDATE sensor_data SET temperature_in = temperature WHERE temperature_in IS NULL')
            if 'temperature_out' not in columns:
                c.execute('ALTER TABLE sensor_data ADD COLUMN temperature_out REAL')
                c.execute('UPDATE sensor_data SET temperature_out = temperature WHERE temperature_out IS NULL')
            if 'event' not in columns:
                c.execute("ALTER TABLE sensor_data ADD COLUMN event TEXT DEFAULT '正常'")
            if 'mode' not in columns:
                c.execute("ALTER TABLE sensor_data ADD COLUMN mode TEXT DEFAULT '手动'")
            # 修复旧数据库 pressure 列类型：INTEGER → REAL（SQLite 不支持 ALTER COLUMN，需重建表）
            try:
                c.execute("SELECT pressure FROM sensor_data LIMIT 1")
                col_info = c.execute("PRAGMA table_info(sensor_data)").fetchall()
                pressure_type = ''
                for col in col_info:
                    if col[1] == 'pressure':
                        pressure_type = (col[2] or '').upper()
                        break
                if pressure_type == 'INTEGER':
                    c.execute('''CREATE TABLE sensor_data_new (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        device_id INTEGER,
                        temperature REAL,
                        temperature_in REAL,
                        temperature_out REAL,
                        flow REAL,
                        pressure REAL,
                        event TEXT DEFAULT '正常',
                        mode TEXT DEFAULT '手动',
                        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                        FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE CASCADE
                    )''')
                    c.execute('''INSERT INTO sensor_data_new
                        SELECT id, device_id, temperature, temperature_in, temperature_out,
                               flow, pressure, event, mode, timestamp
                        FROM sensor_data''')
                    c.execute('DROP TABLE sensor_data')
                    c.execute('ALTER TABLE sensor_data_new RENAME TO sensor_data')
                    c.execute('CREATE INDEX IF NOT EXISTS idx_sensor_device_time ON sensor_data(device_id, timestamp)')
                    c.execute('CREATE INDEX IF NOT EXISTS idx_sensor_timestamp ON sensor_data(timestamp)')
                    log.info("已将 sensor_data.pressure 列从 INTEGER 迁移为 REAL")
            except Exception as e:
                log.warning(f"pressure 列迁移检查跳过: {e}")

        # 报警配置表
        c.execute('''CREATE TABLE IF NOT EXISTS alarm_config (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id INTEGER UNIQUE,
            temp_high REAL DEFAULT 47.0,
            temp_low REAL DEFAULT 43.0,
            temp_safe_high REAL DEFAULT 50.0,
            pressure_high REAL DEFAULT 15.0,
            flow_low REAL DEFAULT 0.05,
            temp_diff REAL DEFAULT 5.0,
            FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE CASCADE
        )''')

        # 数据归档表
        c.execute('''CREATE TABLE IF NOT EXISTS sensor_data_hourly (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id INTEGER,
            hour DATETIME,
            temp_avg REAL, temp_min REAL, temp_max REAL,
            flow_avg REAL, flow_min REAL, flow_max REAL,
            pressure_avg REAL, pressure_min REAL, pressure_max REAL,
            sample_count INTEGER,
            FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE CASCADE
        )''')

        # 判定记录表 (赛题表2-3: 判定记录查询)
        c.execute('''CREATE TABLE IF NOT EXISTS judge_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id INTEGER,
            submit_time DATETIME DEFAULT CURRENT_TIMESTAMP,
            temp1 REAL, temp2 REAL, pressure REAL, flow REAL,
            judge_status TEXT,      -- normal / temp_high / temp_low / pressure_abnormal / flow_abnormal
            judge_message TEXT,     -- 判定结论文字
            judge_action TEXT,      -- keep / stop_heating / start_heating / start_pump / stop_pump
            linkage_executed INTEGER DEFAULT 0,  -- 联动控制是否已执行
            FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE CASCADE
        )''')

        # 报警历史表 (赛题表1-5: 报警查询)
        c.execute('''CREATE TABLE IF NOT EXISTS alarm_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id INTEGER,
            alarm_time DATETIME DEFAULT CURRENT_TIMESTAMP,
            alarm_type TEXT,        -- temp_high_1/2, temp_low_1/2, pressure_high, flow_low, temp_safe_high
            alarm_value REAL,       -- 触发报警时的数值
            alarm_threshold REAL,   -- 报警阈值
            resolved INTEGER DEFAULT 0,     -- 1 = 已收到"恢复正常"的解除记录
            resolved_time DATETIME,         -- 解除时刻 (历史遗留行为 NULL)
            FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE CASCADE
        )''')

        # 创建索引
        c.execute('CREATE INDEX IF NOT EXISTS idx_sensor_device_time ON sensor_data(device_id, timestamp)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_sensor_timestamp ON sensor_data(timestamp)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_hourly_device_hour ON sensor_data_hourly(device_id, hour)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_judge_device_time ON judge_records(device_id, submit_time)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_alarm_device_time ON alarm_history(device_id, alarm_time)')

        # 通用键值配置表（自动控制开关等持久化用）
        c.execute('''CREATE TABLE IF NOT EXISTS kv_store (
            key TEXT PRIMARY KEY,
            value TEXT
        )''')

        # 迁移: alarm_config 表增加 temp_diff 列 (赛题温差阈值)
        try:
            c.execute("PRAGMA table_info(alarm_config)")
            ac_cols = [col[1] for col in c.fetchall()]
            if 'temp_diff' not in ac_cols:
                c.execute("ALTER TABLE alarm_config ADD COLUMN temp_diff REAL DEFAULT 5.0")
                log.info("已迁移: alarm_config 增加 temp_diff 列")
        except Exception as e:
            log.warning(f"alarm_config temp_diff 迁移跳过: {e}")

        # 迁移: alarm_config 表增加 temp_safe_high 列 (超温安全上限, 独立于闭环控制上限)
        try:
            c.execute("PRAGMA table_info(alarm_config)")
            ac_cols = [col[1] for col in c.fetchall()]
            if 'temp_safe_high' not in ac_cols:
                c.execute("ALTER TABLE alarm_config ADD COLUMN temp_safe_high REAL DEFAULT 50.0")
                log.info("已迁移: alarm_config 增加 temp_safe_high 列")
        except Exception as e:
            log.warning(f"alarm_config temp_safe_high 迁移跳过: {e}")

        # 一次性迁移旧阈值到闭环默认 43/47/50/0.05（kv_store 打标，只执行一次）
        c.execute("SELECT value FROM kv_store WHERE key = 'threshold_migrated_v2'")
        if not c.fetchone():
            c.execute(
                'UPDATE alarm_config SET temp_high = 47.0 '
                'WHERE temp_high IS NULL OR temp_high >= 50'
            )
            c.execute(
                'UPDATE alarm_config SET temp_low = 43.0 '
                'WHERE temp_low IS NULL OR temp_low <= 5'
            )
            c.execute(
                'UPDATE alarm_config SET pressure_high = 15.0 '
                'WHERE pressure_high IS NULL OR pressure_high >= 100'
            )
            c.execute(
                # 把旧错误默认值 1.0 / 非法值拉回 0.05（不碰用户自定义值）
                'UPDATE alarm_config SET flow_low = 0.05 '
                'WHERE flow_low IS NULL OR flow_low <= 0 OR flow_low = 1.0'
            )
            c.execute("INSERT OR REPLACE INTO kv_store(key, value) VALUES('threshold_migrated_v2', '1')")
            log.info("已执行阈值一次性迁移 (threshold_migrated_v2)")

        # v3 补漏：旧训练阈值（如 temp_low=17/temp_high=35）v2 谓词匹配不到，
        # 凡闭环窗口明显低于 40~50 量级（high<40 或 low<35）一律吸附回 43/47。
        c.execute("SELECT value FROM kv_store WHERE key = 'threshold_migrated_v3'")
        if not c.fetchone():
            c.execute(
                'UPDATE alarm_config SET temp_high = 47.0 '
                'WHERE temp_high IS NULL OR temp_high < 40 OR temp_high >= 50'
            )
            c.execute(
                'UPDATE alarm_config SET temp_low = 43.0 '
                'WHERE temp_low IS NULL OR temp_low < 35 OR temp_low > 45'
            )
            c.execute(
                'UPDATE alarm_config SET temp_safe_high = 50.0 '
                'WHERE temp_safe_high IS NULL OR temp_safe_high < 48'
            )
            c.execute("INSERT OR REPLACE INTO kv_store(key, value) VALUES('threshold_migrated_v3', '1')")
            log.info("已执行阈值迁移 v3 (补齐 v2 漏掉的温度窗口)")

        # ---- 迁移: alarm_history 增加 resolved_time 列 + 旧行一次性收口 ----
        # 背景: 原来只有 resolved(0/1) 而**从未被写过** ⇒ 有"触发"记录、没有"解除"记录,
        #      既看不出这条现在还在不在报警, 也算不出报警持续时长。
        #      新记录由 server.py check_alarm 的"异常→正常"下降沿写入真实解除时刻。
        try:
            c.execute("PRAGMA table_info(alarm_history)")
            ah_cols = [col[1] for col in c.fetchall()]
            if 'resolved_time' not in ah_cols:
                c.execute("ALTER TABLE alarm_history ADD COLUMN resolved_time DATETIME")
                log.info("已迁移: alarm_history 增加 resolved_time 列")
            # 只回填一次（kv 打标），避免每次启动把仍在报警的行误标为已解除
            c.execute("SELECT value FROM kv_store WHERE key = 'alarm_resolved_backfill'")
            if not c.fetchone():
                c.execute('UPDATE alarm_history SET resolved = 1 WHERE resolved = 0')
                c.execute("INSERT OR REPLACE INTO kv_store(key, value) "
                          "VALUES('alarm_resolved_backfill', '1')")
                log.info("已执行报警历史一次性收口 (旧记录标为已解除, 解除时刻未知)")
        except Exception as e:
            log.warning(f"alarm_history resolved_time 迁移跳过: {e}")

        conn.commit()
    finally:
        conn.close()


# ========== 用户操作 ==========

def create_user(username, email, password_hash):
    """创建用户"""
    conn = get_db()
    try:
        conn.execute('INSERT INTO users (username, email, password_hash) VALUES (?, ?, ?)',
                     (username, email, password_hash))
        conn.commit()
        return True, "注册成功"
    except sqlite3.IntegrityError as e:
        if 'username' in str(e):
            return False, "用户名已存在"
        return False, "邮箱已注册"
    finally:
        conn.close()


def get_user_by_username(username):
    """按用户名查找用户"""
    conn = get_db()
    try:
        user = conn.execute('SELECT * FROM users WHERE username = ?', (username,)).fetchone()
        return dict(user) if user else None
    finally:
        conn.close()


def get_user_by_id(user_id):
    """按ID查找用户"""
    conn = get_db()
    try:
        user = conn.execute('SELECT * FROM users WHERE id = ?', (user_id,)).fetchone()
        return dict(user) if user else None
    finally:
        conn.close()


# ========== 设备操作 ==========

def create_device(device_name, user_id, device_type='water_monitor', location='', serial_port=''):
    """创建设备"""
    conn = get_db()
    try:
        c = conn.cursor()
        c.execute('''INSERT INTO devices (device_name, device_type, location, serial_port, user_id)
                     VALUES (?, ?, ?, ?, ?)''',
                  (device_name, device_type, location, serial_port, user_id))
        device_id = c.lastrowid
        conn.execute('INSERT INTO alarm_config (device_id) VALUES (?)', (device_id,))
        conn.commit()
        return device_id
    finally:
        conn.close()


def get_devices(user_id=None):
    """获取设备列表"""
    conn = get_db()
    try:
        if user_id:
            devices = conn.execute('SELECT * FROM devices WHERE user_id = ?', (user_id,)).fetchall()
        else:
            devices = conn.execute('SELECT * FROM devices').fetchall()
        return [dict(d) for d in devices]
    finally:
        conn.close()


def get_device(device_id):
    """获取单个设备"""
    conn = get_db()
    try:
        device = conn.execute('SELECT * FROM devices WHERE id = ?', (device_id,)).fetchone()
        return dict(device) if device else None
    finally:
        conn.close()


def update_device(device_id, **kwargs):
    """更新设备信息"""
    conn = get_db()
    try:
        allowed = ['device_name', 'device_type', 'location', 'serial_port']
        fields = {k: v for k, v in kwargs.items() if k in allowed and v is not None}
        if not fields:
            return False
        fields['updated_at'] = datetime.now().isoformat()
        set_clause = ', '.join(f'{k} = ?' for k in fields)
        values = list(fields.values()) + [device_id]
        conn.execute(f'UPDATE devices SET {set_clause} WHERE id = ?', values)
        conn.commit()
        return True
    finally:
        conn.close()


def delete_device(device_id):
    """删除设备（级联删除关联数据）"""
    conn = get_db()
    try:
        conn.execute('DELETE FROM devices WHERE id = ?', (device_id,))
        conn.commit()
    finally:
        conn.close()


# ========== 传感器数据操作 ==========

def save_sensor_data(device_id, temperature, flow, pressure, event='正常', mode='手动',
                     temperature_in=None, temperature_out=None):
    """保存传感器数据（时间戳使用本地时间，非UTC）"""
    if temperature_in is None:
        temperature_in = temperature
    if temperature_out is None:
        temperature_out = temperature
    conn = get_db()
    try:
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')  # 北京时间
        conn.execute('''INSERT INTO sensor_data
                        (device_id, temperature, temperature_in, temperature_out, flow, pressure, event, mode, timestamp)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                     (device_id, temperature, temperature_in, temperature_out, flow, pressure, event, mode, now))
        conn.execute("UPDATE devices SET status = 'online', updated_at = ? WHERE id = ?",
                     (datetime.now().isoformat(), device_id))
        conn.commit()
    finally:
        conn.close()


def get_sensor_data(device_id, start=None, end=None, page=1, per_page=100):
    """查询传感器数据（支持时间范围和分页）"""
    page, per_page = clamp_pagination(page, per_page)
    conn = get_db()
    try:
        where = ['device_id = ?']
        params = [device_id]

        if start:
            where.append('timestamp >= ?')
            params.append(start)
        if end:
            where.append('timestamp <= ?')
            params.append(end)

        where_clause = ' AND '.join(where)

        total = conn.execute(f'SELECT COUNT(*) FROM sensor_data WHERE {where_clause}', params).fetchone()[0]

        offset = (page - 1) * per_page
        rows = conn.execute(
            f'SELECT * FROM sensor_data WHERE {where_clause} ORDER BY timestamp DESC LIMIT ? OFFSET ?',
            params + [per_page, offset]
        ).fetchall()

        pages = (total + per_page - 1) // per_page
        return {
            'data': [dict(r) for r in rows],
            'pagination': {
                'page': page,
                'per_page': per_page,
                'total': total,
                'pages': pages
            }
        }
    finally:
        conn.close()


def get_latest_data(device_id):
    """获取设备最新一条数据"""
    conn = get_db()
    try:
        row = conn.execute(
            'SELECT * FROM sensor_data WHERE device_id = ? ORDER BY timestamp DESC LIMIT 1',
            (device_id,)
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_stats(device_id, hours=1):
    """获取统计信息"""
    conn = get_db()
    try:
        cutoff = (datetime.now() - timedelta(hours=hours)).strftime('%Y-%m-%d %H:%M:%S')
        row = conn.execute('''SELECT
            AVG(temperature), MIN(temperature), MAX(temperature),
            AVG(temperature_in), MIN(temperature_in), MAX(temperature_in),
            AVG(temperature_out), MIN(temperature_out), MAX(temperature_out),
            AVG(flow), MIN(flow), MAX(flow),
            AVG(pressure), MIN(pressure), MAX(pressure),
            COUNT(*)
            FROM sensor_data
            WHERE device_id = ? AND timestamp >= ?''',
                           (device_id, cutoff)).fetchone()

        if row and row[0] is not None:
            return {
                'temperature': {'avg': round(row[0], 1), 'min': round(row[1], 1), 'max': round(row[2], 1)},
                'temperature_in': {'avg': round(row[3], 1), 'min': round(row[4], 1), 'max': round(row[5], 1)},
                'temperature_out': {'avg': round(row[6], 1), 'min': round(row[7], 1), 'max': round(row[8], 1)},
                'flow': {'avg': round(row[9], 1), 'min': round(row[10], 1), 'max': round(row[11], 1)},
                'pressure': {'avg': round(row[12], 1), 'min': row[13], 'max': row[14]},
                'count': row[15]
            }
        return {
            'temperature': {'avg': 0, 'min': 0, 'max': 0},
            'temperature_in': {'avg': 0, 'min': 0, 'max': 0},
            'temperature_out': {'avg': 0, 'min': 0, 'max': 0},
            'flow': {'avg': 0, 'min': 0, 'max': 0},
            'pressure': {'avg': 0, 'min': 0, 'max': 0},
            'count': 0
        }
    finally:
        conn.close()


# ========== 报警配置操作 ==========

def get_alarm_config(device_id):
    """获取设备报警配置"""
    conn = get_db()
    try:
        row = conn.execute('SELECT * FROM alarm_config WHERE device_id = ?', (device_id,)).fetchone()
        if row:
            return dict(row)
        return {'temp_high': 47.0, 'temp_low': 43.0, 'temp_safe_high': 50.0,
                'pressure_high': 15.0, 'flow_low': 0.05, 'temp_diff': 5.0}
    finally:
        conn.close()


def update_alarm_config(device_id, **kwargs):
    """更新报警配置"""
    conn = get_db()
    try:
        allowed = ['temp_high', 'temp_low', 'temp_safe_high', 'pressure_high', 'flow_low', 'temp_diff']
        fields = {k: v for k, v in kwargs.items() if k in allowed and v is not None}
        if not fields:
            return False
        set_clause = ', '.join(f'{k} = ?' for k in fields)
        values = list(fields.values()) + [device_id]
        conn.execute(f'UPDATE alarm_config SET {set_clause} WHERE device_id = ?', values)
        conn.commit()
        return True
    finally:
        conn.close()


# ========== 数据归档 ==========

def archive_old_data(days=7):
    """归档旧数据（按小时聚合）"""
    conn = get_db()
    try:
        # 使用本地时间，与 save_sensor_data 的时间戳一致
        cutoff = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d %H:%M:%S')

        conn.execute('''INSERT INTO sensor_data_hourly
            (device_id, hour, temp_avg, temp_min, temp_max,
             flow_avg, flow_min, flow_max,
             pressure_avg, pressure_min, pressure_max, sample_count)
            SELECT
                device_id,
                strftime('%Y-%m-%d %H:00:00', timestamp) as hour,
                AVG(temperature), MIN(temperature), MAX(temperature),
                AVG(flow), MIN(flow), MAX(flow),
                AVG(pressure), MIN(pressure), MAX(pressure),
                COUNT(*)
            FROM sensor_data
            WHERE timestamp < ?
            GROUP BY device_id, hour''', (cutoff,))

        deleted = conn.execute('DELETE FROM sensor_data WHERE timestamp < ?', (cutoff,)).rowcount
        conn.commit()
        return deleted
    finally:
        conn.close()


def get_db_size():
    """获取数据库大小（MB）"""
    if os.path.exists(DB_PATH):
        return round(os.path.getsize(DB_PATH) / 1024 / 1024, 2)
    return 0


# ========== 判定记录 (赛题表2-3) ==========

def save_judge_record(device_id, temp1, temp2, pressure, flow,
                      judge_status, judge_message, judge_action, linkage_executed=0):
    """保存判定记录到数据库（时间戳显式使用本地时间，与 sensor_data 对齐）"""
    conn = get_db()
    try:
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')  # 本地时间，与 save_sensor_data 一致
        conn.execute('''INSERT INTO judge_records
            (device_id, temp1, temp2, pressure, flow,
             judge_status, judge_message, judge_action, linkage_executed, submit_time)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
            (device_id, temp1, temp2, pressure, flow,
             judge_status, judge_message, judge_action, linkage_executed, now))
        conn.commit()
    finally:
        conn.close()


def get_judge_records(device_id, start=None, end=None, page=1, per_page=20):
    """查询判定记录（支持时间范围筛选，赛题要求"精确到秒"）

    Args:
        device_id: 设备ID
        start/end: 时间范围 (YYYY-MM-DD HH:MM:SS)
        page/per_page: 分页
    """
    conn = get_db()
    try:
        where = ['device_id = ?']
        params = [device_id]
        if start:
            where.append('submit_time >= ?')
            params.append(start)
        if end:
            where.append('submit_time <= ?')
            params.append(end)

        where_clause = ' AND '.join(where)
        total = conn.execute(
            f'SELECT COUNT(*) FROM judge_records WHERE {where_clause}', params
        ).fetchone()[0]

        offset = (page - 1) * per_page
        rows = conn.execute(
            f'SELECT * FROM judge_records WHERE {where_clause} ORDER BY submit_time DESC LIMIT ? OFFSET ?',
            params + [per_page, offset]
        ).fetchall()

        return {
            'data': [dict(r) for r in rows],
            'pagination': {'page': page, 'per_page': per_page, 'total': total,
                          'pages': (total + per_page - 1) // per_page}
        }
    finally:
        conn.close()


# ========== 报警历史 (赛题表1-5) ==========

def save_alarm_history(device_id, alarm_type, alarm_value, alarm_threshold):
    """保存报警记录（时间戳显式使用本地时间，与 sensor_data 对齐）"""
    conn = get_db()
    try:
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')  # 本地时间，与 save_sensor_data 一致
        conn.execute('''INSERT INTO alarm_history (device_id, alarm_type, alarm_value, alarm_threshold, alarm_time)
            VALUES (?, ?, ?, ?, ?)''', (device_id, alarm_type, alarm_value, alarm_threshold, now))
        conn.commit()
    finally:
        conn.close()


def resolve_alarm_history(device_id, alarm_type):
    """把该设备该类型**最近一条未解除**的报警标记为已解除。

    由 server.py check_alarm() 在"异常 → 正常"的下降沿调用，与 save_alarm_history
    的上升沿配对，这样报警记录才有"触发 + 解除"两端，能算出持续时长。
    只收口最新一条 unresolved：历史遗留的多条同类型记录不应被一次解除全部带走。
    """
    conn = get_db()
    try:
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        conn.execute('''UPDATE alarm_history SET resolved = 1, resolved_time = ?
            WHERE id = (SELECT id FROM alarm_history
                        WHERE device_id = ? AND alarm_type = ? AND resolved = 0
                        ORDER BY alarm_time DESC, id DESC LIMIT 1)''',
                     (now, device_id, alarm_type))
        conn.commit()
    finally:
        conn.close()


def resolve_stale_alarm_history():
    """收口上一进程遗留的"未解除"报警，返回收口条数（供启动时调用）。

    滞回状态在内存不落盘，重启后旧 resolved=0 行再无下降沿配对，启动时统一收口；
    不写 resolved_time（避免编造恢复时刻）。
    """
    conn = get_db()
    try:
        cur = conn.execute('UPDATE alarm_history SET resolved = 1 WHERE resolved = 0')
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def get_alarm_history(device_id, start=None, end=None, page=1, per_page=20):
    """查询报警历史（支持时间范围筛选）"""
    page, per_page = clamp_pagination(page, per_page)
    conn = get_db()
    try:
        where = ['device_id = ?']
        params = [device_id]
        if start:
            where.append('alarm_time >= ?')
            params.append(start)
        if end:
            where.append('alarm_time <= ?')
            params.append(end)

        where_clause = ' AND '.join(where)
        total = conn.execute(
            f'SELECT COUNT(*) FROM alarm_history WHERE {where_clause}', params
        ).fetchone()[0]

        offset = (page - 1) * per_page
        rows = conn.execute(
            f'SELECT * FROM alarm_history WHERE {where_clause} ORDER BY alarm_time DESC LIMIT ? OFFSET ?',
            params + [per_page, offset]
        ).fetchall()

        return {
            'data': [dict(r) for r in rows],
            'pagination': {'page': page, 'per_page': per_page, 'total': total,
                          'pages': (total + per_page - 1) // per_page}
        }
    finally:
        conn.close()


# ========== 通用键值配置 ==========

def get_setting(key, default=None):
    """读取通用配置值（不存在返回 default）"""
    conn = get_db()
    try:
        row = conn.execute('SELECT value FROM kv_store WHERE key = ?', (key,)).fetchone()
        return row['value'] if row else default
    finally:
        conn.close()


def set_setting(key, value):
    """写入通用配置值（存在则覆盖）"""
    conn = get_db()
    try:
        conn.execute('INSERT OR REPLACE INTO kv_store (key, value) VALUES (?, ?)',
                     (key, str(value)))
        conn.commit()
    finally:
        conn.close()
