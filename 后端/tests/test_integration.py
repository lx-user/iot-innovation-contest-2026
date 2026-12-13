import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch


BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT_DIR = os.path.dirname(BACKEND_DIR)
sys.path.insert(0, BACKEND_DIR)
sys.path.insert(0, os.path.join(ROOT_DIR, 'bridge'))
sys.path.insert(0, os.path.join(ROOT_DIR, '模拟智能判定服务', '模拟智能判定服务'))

import models
import server
from auth import register_routes
from bridge import _convert_cmd_for_stm32
from mqtt_manager import DeviceState, MqttManager
from judge_server import judge
import judge_server

# 测试用固定阈值，避免依赖运行时 thresholds.json（会被前端"保存判定阈值"实时改写）
FIXED_JUDGE_THRESHOLDS = {
    'temp_low': 43.0, 'temp_high': 47.0, 'temp_safe_high': 50.0,
    'pressure_high': 15.0, 'flow_low': 0.05,
}


class FakeMqttClient:
    def __init__(self):
        self.messages = []

    def publish(self, topic, payload, qos=0, **kwargs):
        self.messages.append((topic, payload, qos))
        return SimpleNamespace(rc=0)


class WaterSystemIntegrationTests(unittest.TestCase):
    user_seq = 0

    @classmethod
    def setUpClass(cls):
        handle, cls.db_path = tempfile.mkstemp(prefix='water-monitor-', suffix='.db')
        os.close(handle)
        models.DB_PATH = cls.db_path
        models.init_db()
        register_routes(server.app)
        cls.client = server.app.test_client()
        server.alarm_cache.clear()

    @classmethod
    def tearDownClass(cls):
        for path in (cls.db_path, cls.db_path + '-wal', cls.db_path + '-shm'):
            if os.path.exists(path):
                os.remove(path)

    def setUp(self):
        server.alarm_cache.clear()
        server.mqtt_manager.devices.clear()
        server.mqtt_manager.connected = False

    def register_and_login(self):
        type(self).user_seq += 1
        username = 'tester%s' % self.user_seq
        response = self.client.post('/api/auth/register', json={
            'username': username,
            'email': '%s@example.com' % username,
            'password': 'secret123',
        })
        self.assertEqual(response.status_code, 201)
        response = self.client.post('/api/auth/login', json={
            'username': username, 'password': 'secret123'
        })
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        return {'Authorization': 'Bearer ' + body['data']['access_token']}

    def test_auth_upload_and_invalid_sensor_data(self):
        headers = self.register_and_login()
        response = self.client.get('/api/devices', headers=headers)
        self.assertTrue(response.get_json()['success'])
        device_id = response.get_json()['data'][0]['id']

        valid = self.client.post('/api/devices/%s/data' % device_id, headers=headers, json={
            'temperature_in': 25.0, 'temperature_out': 26.0,
            'pressure': 10.5, 'flow': 1.8,
        })
        self.assertEqual(valid.status_code, 201)

        invalid = self.client.post('/api/devices/%s/data' % device_id, headers=headers, json={
            'temperature_in': 25.0, 'temperature_out': 26.0,
            'pressure': 99.0, 'flow': 1.8,
        })
        self.assertEqual(invalid.status_code, 400)

    def test_alarm_history_uses_previous_state_and_hysteresis(self):
        device_id = models.create_device('报警测试设备', user_id=None)
        # 当前 alarm_config: temp_high=47, temp_low=43, temp_safe_high=50, flow_low=0.05
        # 用 49℃: 触发 temp_high_1(>47) 但不触发 temp_safe_high(需>50) → 只存 1 条
        normal = {'temperature_in': 45, 'temperature_out': 45, 'pressure': 10, 'flow': 2}
        alarm = {'temperature_in': 49, 'temperature_out': 45, 'pressure': 10, 'flow': 2}

        self.assertFalse(server.check_alarm(device_id, normal)['temp_high_1'])
        self.assertTrue(server.check_alarm(device_id, alarm)['temp_high_1'])
        self.assertTrue(server.check_alarm(device_id, alarm)['temp_high_1'])
        history = models.get_alarm_history(device_id)
        self.assertEqual(history['pagination']['total'], 1)
        self.assertEqual(history['data'][0]['alarm_type'], 'temp_high_1')

        between = dict(alarm, temperature_in=49.5)   # 47~50 滞回区内, 保持报警
        self.assertTrue(server.check_alarm(device_id, between)['temp_high_1'])
        recovered = dict(alarm, temperature_in=45.0)  # 回落到死区以下 → 解除
        self.assertFalse(server.check_alarm(device_id, recovered)['temp_high_1'])

        # 下降沿必须补写"解除": 只有触发端没有解除端时, 看记录无法判断
        # 这条现在还在不在报警、也算不出持续时长 (原来 resolved 从未被写过)。
        history = models.get_alarm_history(device_id)
        self.assertEqual(history['pagination']['total'], 1)
        self.assertEqual(history['data'][0]['resolved'], 1)
        self.assertIsNotNone(history['data'][0]['resolved_time'])

        # 再次触发 → 新增第二条, 且它处于"未解除"状态
        self.assertFalse(server.check_alarm(device_id, normal)['temp_high_1'])
        self.assertTrue(server.check_alarm(device_id, alarm)['temp_high_1'])
        history = models.get_alarm_history(device_id)
        self.assertEqual(history['pagination']['total'], 2)
        self.assertEqual(history['data'][0]['resolved'], 0)
        self.assertIsNone(history['data'][0]['resolved_time'])

        # 启动收口: 内存滞回状态不落盘, 上个进程遗留的"未解除"行必须被关掉,
        # 否则弹窗里会永远显示"报警中"。且不编造解除时刻。
        self.assertEqual(models.resolve_stale_alarm_history(), 1)
        history = models.get_alarm_history(device_id)
        self.assertEqual(history['data'][0]['resolved'], 1)
        self.assertIsNone(history['data'][0]['resolved_time'])
        self.assertEqual(models.resolve_stale_alarm_history(), 0)   # 幂等

    def test_export_csv_time_range_and_event_backfill(self):
        """导出: 支持 start/end 时间段; 「事件」列由 alarm_history 回填(不再是恒'正常')"""
        headers = self.register_and_login()
        device_id = self.client.get('/api/devices', headers=headers).get_json()['data'][0]['id']

        # 直接落库: HTTP 上传走 datetime.now(), 无法指定精确到秒的时间戳
        conn = models.get_db()
        conn.executemany('''INSERT INTO sensor_data
            (device_id, temperature, temperature_in, temperature_out, flow, pressure, event, mode, timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''', [
            (device_id, 25.0, 25.0, 25.0, 0.40, 5.0, '正常', '手动', '2026-01-02 08:00:10'),
            (device_id, 18.0, 18.0, 18.0, 0.00, 4.0, '正常', '手动', '2026-01-02 08:00:20'),
            (device_id, 25.0, 25.0, 25.0, 0.40, 5.0, '正常', '手动', '2026-01-02 09:00:00'),
        ])
        # 08:00:10 同秒两条不同类型; 08:00:20 只有一条
        conn.executemany('''INSERT INTO alarm_history
            (device_id, alarm_time, alarm_type, alarm_value, alarm_threshold, resolved, resolved_time)
            VALUES (?, ?, ?, ?, ?, ?, ?)''', [
            (device_id, '2026-01-02 08:00:10', 'temp_low_1', 25.0, 43.0, 0, None),
            (device_id, '2026-01-02 08:00:10', 'flow_low', 0.40, 0.85, 0, None),
            (device_id, '2026-01-02 08:00:20', 'flow_low', 0.00, 0.05, 1, '2026-01-02 08:05:00'),
        ])
        conn.commit()
        conn.close()

        # ---- 按时间段导出(含端点): 09:00 那条应被 end 排除 ----
        resp = self.client.get(
            '/api/devices/%s/export?start=2026-01-02 08:00:00&end=2026-01-02 08:59:59' % device_id,
            headers=headers)
        self.assertEqual(resp.status_code, 200)
        self.assertIn('text/csv', resp.headers['Content-Type'])
        lines = [ln for ln in resp.get_data(as_text=True).lstrip('\ufeff').strip().splitlines() if ln]
        self.assertEqual(len(lines), 3)                 # 表头 + 2 行
        self.assertIn('2026-01-02 08:00:10', lines[1])
        self.assertIn('2026-01-02 08:00:20', lines[2])  # 时间升序(不是倒序)
        # 08:00:10 同秒命中两类型 → 用 | 连接, 一个都不丢
        self.assertIn('水槽01温度过低', lines[1])
        self.assertIn('流量过低', lines[1])
        self.assertIn('|', lines[1])
        # 08:00:20 只命中 flow_low
        self.assertIn('流量过低', lines[2])
        self.assertNotIn('水槽01温度过低', lines[2])

        # ---- 不传时间段 ⇒ 仍是最新 N 条, 且无报警的行写「正常」 ----
        resp = self.client.get('/api/devices/%s/export?limit=3' % device_id, headers=headers)
        lines = [ln for ln in resp.get_data(as_text=True).lstrip('\ufeff').strip().splitlines() if ln]
        self.assertEqual(len(lines), 4)
        self.assertIn('2026-01-02 09:00:00', lines[3])
        self.assertEqual(lines[3].split(',')[7], '正常')   # 第 8 列 = 事件, 无报警记录时写「正常」

    def test_mqtt_command_and_bridge_wire_format(self):
        manager = MqttManager()
        manager.client = FakeMqttClient()
        manager.connected = True
        manager.devices[1] = DeviceState(1)
        manager.devices[1].connected = True

        self.assertTrue(manager.send_command(1, 'pump1_on'))
        topic, payload, qos = manager.client.messages[-1]
        self.assertEqual(topic, 'device/1/cmd')
        self.assertEqual(json.loads(payload), {'cmd': 'pump1', 'val': 1})
        self.assertEqual(_convert_cmd_for_stm32(payload), '{"pump1":1}')
        self.assertEqual(_convert_cmd_for_stm32('{"cmd":"heater","val":0}'), '{"heater":0}')
        self.assertEqual(_convert_cmd_for_stm32(''), '')

    def test_control_rejects_offline_device(self):
        headers = self.register_and_login()
        devices = self.client.get('/api/devices', headers=headers).get_json()['data']
        device_id = devices[0]['id']
        response = self.client.post('/api/devices/%s/control' % device_id,
                                    headers=headers, json={'action': 'pump1_on'})
        self.assertEqual(response.status_code, 503)

    def test_judge_thresholds_and_priority(self):
        # 用固定阈值测判定优先级（不依赖运行时 thresholds.json）
        with patch.object(judge_server, 'load_thresholds', return_value=FIXED_JUDGE_THRESHOLDS):
            # 温度低(40<43) + 流量低(0.02<0.05) → 温度优先，返回 temp_low 而非 flow_abnormal
            status, _, action = judge(40, 40, 10, 0.02)
            self.assertEqual((status, action), ('temp_low', 'start_heating'))

            # 温度正常(45) + 流量低(0.02) → 欠流 → flow_abnormal
            status, _, action = judge(45, 45, 10, 0.02)
            self.assertEqual((status, action), ('flow_abnormal', 'start_pump'))

            status, _, action = judge(40, 40, 16, 2)
            self.assertEqual((status, action), ('pressure_abnormal', 'stop_pump'))

            # 51 > temp_safe_high(50) → 超温保护 stop_heating
            status, _, action = judge(51, 40, 10, 2)
            self.assertEqual((status, action), ('temp_high', 'stop_heating'))

            # 4 < temp_low(43) → 低温启加热
            status, _, action = judge(4, 40, 10, 2)
            self.assertEqual((status, action), ('temp_low', 'start_heating'))

            # 30 < temp_low(43) → 低温启加热
            status, _, action = judge(30, 30, 10, 2)
            self.assertEqual((status, action), ('temp_low', 'start_heating'))

            # 45 ∈ [43,47] → 正常
            status, _, action = judge(45, 45, 10, 2)
            self.assertEqual((status, action), ('normal', 'keep'))

    def test_judge_request_validation(self):
        # judge() 对非法输入不崩溃: NaN/超量程/负流量 不会触发误判
        with patch.object(judge_server, 'load_thresholds', return_value=FIXED_JUDGE_THRESHOLDS):
            status, _, action = judge(float('nan'), 40, 10, 2)
            self.assertIn(status, ('normal', 'temp_low', 'temp_high', 'pressure_abnormal', 'flow_abnormal'))
            status, _, _ = judge(40, 40, 21, 2)   # 超压力量程
            self.assertEqual(status, 'pressure_abnormal')
            status, _, action = judge(45, 45, 10, -1)  # 温度正常 + 负流量 → 欠流
            self.assertEqual(status, 'flow_abnormal')

    def test_normalized_sensor_contract(self):
        data = server.normalize_sensor_data({
            'temperature_in': 25, 'temperature_out': 26,
            'pressure': 10.5, 'flow': 1.8, 'pump': '1', 'relay': 0,
        })
        self.assertEqual(data['pump1'], 1)
        self.assertEqual(data['pump2'], 0)
        self.assertEqual(data['heater'], 0)
        self.assertIn('timestamp', data)

    def test_judge_linkage_maps_to_both_pumps(self):
        server.mqtt_manager.client = FakeMqttClient()
        server.mqtt_manager.connected = True
        server.mqtt_manager.devices[1] = DeviceState(1)
        server.mqtt_manager.devices[1].connected = True
        with patch.object(server.time, 'sleep', return_value=None):
            server.execute_linkage(1, {'status': 'flow_abnormal', 'action': 'start_pump'})
        payloads = [json.loads(item[1]) for item in server.mqtt_manager.client.messages]
        self.assertEqual(payloads, [
            {'cmd': 'pump1', 'val': 1},
            {'cmd': 'pump2', 'val': 1},
        ])

    def test_linkage_safe_reset_yields_to_auto_control(self):
        """托管模式（自动控制开）下, normal+keep 的安全复位不得关掉加热棒。

        回归「开启自动判定后过一会就开关加热棒」:
        判定的「正常」区间(43~47)与温度闭环滞环是同一对阈值, 若安全复位照常
        执行, 水温一爬进 43 就被关加热、掉回 43 以下闭环又开, 形成与自动上报
        周期同频的开/关拉锯, 45℃ 目标永远稳不住。
        """
        server.mqtt_manager.client = FakeMqttClient()
        server.mqtt_manager.connected = True
        dev = DeviceState(1)
        dev.connected = True
        dev.heater_on = True
        server.mqtt_manager.devices[1] = dev
        server.manual_hold.pop(1, None)

        try:
            # 托管模式: 安全复位让位, 加热棒不动 => 一条命令都不该发
            server.set_auto_control(1, True)
            with patch.object(server.time, 'sleep', return_value=None):
                server.execute_linkage(1, {'status': 'normal', 'action': 'keep'})
            self.assertEqual(server.mqtt_manager.client.messages, [])

            # 未托管: 安全复位 → 生成待确认, 不自动关执行器
            server.set_auto_control(1, False)
            dev.pump1_on = True
            with patch.object(server.time, 'sleep', return_value=None):
                server.execute_linkage(1, {'status': 'normal', 'action': 'keep'})
            self.assertEqual(server.mqtt_manager.client.messages, [])
            self.assertEqual(server.pending_linkage.get(1, {}).get('action'), 'reset')
        finally:
            server.set_auto_control(1, False)
            server.AUTO_CONTROL.pop(1, None)

    def test_linkage_start_heating_awaits_confirm_and_respects_interlock(self):
        """非保护类 start_heating: 生成待确认不自动执行; 确认执行时仍过超温联锁闸。"""
        server.mqtt_manager.client = FakeMqttClient()
        server.mqtt_manager.connected = True
        dev = DeviceState(1)
        dev.connected = True
        dev.latest_data = {'temperature_in': 24.2, 'temperature_out': 23.6,
                           'flow': 0.43, 'pressure': 4.7}
        server.mqtt_manager.devices[1] = dev
        server.manual_hold.pop(1, None)
        server.pending_linkage.pop(1, None)

        cfg = {'temp_high': 47, 'temp_low': 43, 'temp_safe_high': 50,
               'flow_low': 0.05, 'pressure_high': 15}
        with patch.object(server, 'get_alarm_config_cached', return_value=cfg):
            # 非保护类: 生成待确认, 不自动发命令
            with patch.object(server.time, 'sleep', return_value=None):
                server.execute_linkage(1, {'status': 'temp_low', 'action': 'start_heating'})
            self.assertEqual(server.mqtt_manager.client.messages, [])
            self.assertEqual(server.pending_linkage.get(1, {}).get('action'), 'start_heating')

            # 超温联锁生效: 确认执行也必须被拒绝 (t_max 51 > 50)
            dev.latest_data = {'temperature_in': 51.0, 'temperature_out': 23.6,
                               'flow': 0.43, 'pressure': 4.7}
            with patch.object(server.time, 'sleep', return_value=None):
                ok, _ = server._do_linkage(1, 'start_heating')
            self.assertFalse(ok)
            self.assertEqual(server.mqtt_manager.client.messages, [])

            # 温度正常: 确认执行放行
            dev.latest_data = {'temperature_in': 24.2, 'temperature_out': 23.6,
                               'flow': 0.43, 'pressure': 4.7}
            with patch.object(server.time, 'sleep', return_value=None):
                ok, _ = server._do_linkage(1, 'start_heating')
            self.assertTrue(ok)
            payloads = [json.loads(item[1]) for item in server.mqtt_manager.client.messages]
            self.assertEqual(payloads, [{'cmd': 'heater', 'val': 1}])

    def test_linkage_start_heating_skips_when_already_on(self):
        """加热棒已开启时, 判定反复返回 start_heating 不应再弹窗/重复执行。

        判定服务无状态, 水温低于下限会每个周期都返回 start_heating;
        若加热棒已经在加热, 重复弹窗"建议启动加热"纯属骚扰, 应直接跳过。
        """
        server.mqtt_manager.client = FakeMqttClient()
        server.mqtt_manager.connected = True
        dev = DeviceState(1)
        dev.connected = True
        dev.heater_on = True   # 加热棒已在加热
        server.mqtt_manager.devices[1] = dev
        server.manual_hold.pop(1, None)
        server.pending_linkage.pop(1, None)

        with patch.object(server.time, 'sleep', return_value=None):
            server.execute_linkage(1, {'status': 'temp_low', 'action': 'start_heating'})

        self.assertEqual(server.mqtt_manager.client.messages, [])   # 不重复发命令
        self.assertNotIn(1, server.pending_linkage)                 # 不弹窗(无待确认)


if __name__ == '__main__':
    unittest.main(verbosity=2)
