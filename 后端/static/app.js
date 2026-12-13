/**
 * app.js — 水循环监控系统 共享前端逻辑 (v6 — 多页签 + 智能判定独立页)
 *
 * 页面: 总览 / 智能判定 / 历史查询 / 数据导出
 * 功能: 实时推送、阈值可视化、判定上报与联动、记录查询、CSV导出、日报
 * 注: 设备管理页（设备列表/添加设备）已移除 —— 现场是单机设备，设备行由
 *     auth.ensure_default_user() 在空库首次启动时自动创建，页面上的增删无意义。
 *     后端 /api/devices 接口保留（总览页的设备选择器仍在用 GET）。
 */

(function () {
    'use strict';

    var C = window.APP_CONFIG || {};
    var DEFAULT_BASE = C.defaultBaseUrl || window.location.origin;
    var LOGIN_URL = C.loginUrl || '/login';

    // ========== 全局状态 ==========
    var currentDeviceId = parseInt(localStorage.getItem('current_device'), 10) || 1;
    var currentTank = 1;          // 1=水槽01, 2=水槽02
    var currentView = 'overview'; // overview | detail | judge | history | devices
    var token = localStorage.getItem('access_token');
    var deviceList = [];
    var latestData = null;
    var alarmConfig = null;       // 报警阈值缓存
    var judgeConfig = null;       // 判定服务配置缓存
    var judgeThresholds = null;   // 判定阈值缓存
    var judgeResult = null;       // 最近一次判定结果
    var autoControlOn = false;    // 自动控制开关真实状态（不靠读按钮文字）
    var autoControlBusy = false;  // 防连点竞态
    var stateLock = {};           // { pump1: ts, pump2: ts, heater: ts } 手动操作后防旧帧回跳
    var STATE_LOCK_MS = 1500;     // 锁定期(ms): 只需挡住"生成于命令前"的在途旧帧,
                                  // 收到设备回执即提前解锁(见 sensor_update)

    function lockState(field, ms) { stateLock[field] = Date.now() + (ms || STATE_LOCK_MS); }

    // 顶部设备状态指示（设备选择器旁）。统一入口，避免各处文案/配色不一致。
    function setNavStatus(status) {
        var ns = document.getElementById('nav-status');
        if (!ns) return;
        if (status === 'online') { ns.textContent = '🟢 在线'; ns.style.color = 'var(--green)'; }
        else if (status === 'offline') { ns.textContent = '🔴 设备离线'; ns.style.color = 'var(--red)'; }
        else { ns.textContent = ''; }
    }
    var lastFrameAt = 0;          // 最近一次收到设备数据帧的时刻(ms)
    var STALE_MS = 15000;         // 兜底: 超过这么久没有帧就把界面按"离线"显示
                                  // (要大于后端 DEVICE_OFFLINE_TIMEOUT=10s, 让后端推送先到)
    var chartList = null;
    var chartDetail = null;
    var chartHistory = null;
    var socket = null;
    var toastTimer = null;

    // ========== 认证 ==========
    var apiBaseUrl = localStorage.getItem('server_url') || DEFAULT_BASE;
    if (!token) window.location.href = LOGIN_URL;

    function getApiUrl(path) {
        if (path.indexOf('http') === 0) return path;
        return apiBaseUrl + path;
    }
    function getHeaders() {
        return { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token };
    }

    async function apiFetch(url, options) {
        options = options || {};
        var fullUrl = getApiUrl(url);
        options.headers = Object.assign({}, getHeaders(), options.headers || {});
        var r = await fetch(fullUrl, options);
        if (r.status === 401) {
            var refresh = localStorage.getItem('refresh_token');
            if (refresh) {
                var rr = await fetch(getApiUrl('/api/auth/refresh'), {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ refresh_token: refresh })
                });
                var rd = await rr.json();
                if (rd.success) {
                    token = rd.data.access_token;
                    localStorage.setItem('access_token', token);
                    localStorage.setItem('refresh_token', rd.data.refresh_token);
                    options.headers = Object.assign({}, getHeaders(), options.headers || {});
                    return fetch(fullUrl, options);
                }
            }
            window.location.href = LOGIN_URL;
        }
        return r;
    }

    // ========== 工具函数 ==========
    function showToast(text, type) {
        type = type || 'info';
        var t = document.getElementById('toast');
        if (!t) return;
        t.textContent = text;
        t.className = 'toast show ' + type;
        clearTimeout(toastTimer);
        toastTimer = setTimeout(function () { t.className = 'toast'; }, 3000);
    }
    function fmtNumber(value, digits) {
        digits = digits || 1;
        if (value === null || value === undefined || value === '') return '--';
        var n = Number(value);
        return Number.isFinite(n) ? n.toFixed(digits) : '--';
    }
    function fmtTime(iso) {
        if (!iso) return '--';
        return String(iso).replace('T', ' ');
    }
    function relTime(iso) {
        if (!iso) return '--';
        var t = new Date(String(iso).replace(' ', 'T')).getTime();
        if (isNaN(t)) return '--';
        var diff = Math.max(0, Math.floor((Date.now() - t) / 1000));
        if (diff < 5) return '刚刚';
        if (diff < 60) return diff + ' 秒前';
        if (diff < 3600) return Math.floor(diff / 60) + ' 分钟前';
        return Math.floor(diff / 3600) + ' 小时前';
    }
    function dtLocal(d) {
        function pad(n) { return String(n).padStart(2, '0'); }
        return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) +
            'T' + pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds());
    }

    // ========== 页面切换 ==========
    function switchTab(name) {
        var pages = ['overview', 'detail', 'judge', 'history', 'devices'];
        pages.forEach(function (p) {
            var el = document.getElementById('page-' + p);
            if (el) el.classList.toggle('active', p === name);
        });
        document.querySelectorAll('.nav-tabs .nav-btn').forEach(function (b) {
            b.classList.toggle('active', b.getAttribute('data-page') === name);
        });
        // 移动端底部导航同步高亮
        document.querySelectorAll('.mobile-nav .mobile-nav-item').forEach(function (b) {
            b.classList.toggle('active', b.getAttribute('data-page') === name);
        });
        // 顶部栏标题随页面切换
        var titles = { overview: '总览', detail: '设备详情', judge: '智能判定', history: '历史查询', devices: '数据导出' };
        var pt = document.getElementById('page-title');
        if (pt) pt.textContent = titles[name] || '总览';
        currentView = name;
        if (name === 'judge') {
            loadJudgeConfig();
            loadJudgeRecords();
            loadJudgeThresholds();
            updateJudgeMetrics();
            updateLocalPreview();
        }
        if (name === 'history') { if (!chartHistory) initHistoryChart(); }
        if (name === 'devices') { loadDailyReport(); }
        setTimeout(resizeCharts, 130);
    }

    function resizeCharts() {
        [chartList, chartDetail, chartHistory].forEach(function (c) {
            if (c) c.resize();
        });
    }

    // ========== 设备 ==========
    async function loadDevices() {
        try {
            var r = await apiFetch('/api/devices');
            var d = await r.json();
            if (!d.success) return;
            deviceList = d.data || [];
            var sel = document.getElementById('device-select');
            if (!sel) return;
            sel.innerHTML = '';      /* 清空旧选项, 防止重复 append */
            var found = false;
            deviceList.forEach(function (dev) {
                var opt = document.createElement('option');
                opt.value = dev.id;
                opt.textContent = dev.device_name || ('设备 ' + dev.id);
                if (Number(dev.id) === Number(currentDeviceId)) { opt.selected = true; found = true; }
                sel.appendChild(opt);
            });
            if (!found && deviceList.length) {
                currentDeviceId = deviceList[0].id;
                localStorage.setItem('current_device', currentDeviceId);
                sel.value = currentDeviceId;
            }
            // 设备列表就绪后再同步开关状态（避免用可能过期的 currentDeviceId 拉错设备）
            loadAutoControl();
        } catch (e) {}
    }

    async function onDeviceChange(id) {
        currentDeviceId = Number(id);
        localStorage.setItem('current_device', currentDeviceId);
        latestData = null;
        stateLock = {};          // 切换设备时清掉上一台设备的乐观锁, 否则新设备前 1.5s 会显示旧状态
        lastFrameAt = 0;         // 同时复位数据新鲜度, 避免用上一台设备的时间戳判断新设备是否离线
        if (socket && socket.connected) socket.emit('subscribe', { device_id: currentDeviceId });
        clearChartCache();
        loadOverviewHistory();
        loadAlarmConfig(true);
        loadAutoControl();
        updateOverview();
        updateJudgeMetrics();
        loadDailyReport();
        showToast('已切换到设备 ' + currentDeviceId, 'info');
    }

    function clearChartCache() {
        if (chartList) chartList.cache = { labels: [], tempIn: [], tempOut: [], flow: [], pressure: [] };
        if (chartDetail) chartDetail.cache = { labels: [], tempData: [] };
    }

    // ========== 报警配置 ==========
    async function loadAlarmConfig(force) {
        if (alarmConfig && !force) return alarmConfig;
        try {
            var r = await apiFetch('/api/devices/' + currentDeviceId + '/alarm/config');
            var d = await r.json();
            if (d.success) { alarmConfig = d.data; updateOverview(); updateJudgeMetrics(); }
        } catch (e) {}
        return alarmConfig;
    }

    function showAlarmConfig() {
        document.getElementById('alarm-modal').classList.add('show');
        loadAlarmConfig(true).then(function (cfg) {
            cfg = cfg || {};
            document.getElementById('temp-high').value = cfg.temp_high;
            document.getElementById('temp-low').value = cfg.temp_low;
            document.getElementById('pressure-high').value = cfg.pressure_high;
            document.getElementById('flow-low').value = cfg.flow_low;
            document.getElementById('temp-safe-high').value = (cfg.temp_safe_high != null) ? cfg.temp_safe_high : 50;
        });
    }
    function closeAlarmConfig() { document.getElementById('alarm-modal').classList.remove('show'); }
    async function saveAlarmConfig() {
        try {
            var body = {
                temp_high: document.getElementById('temp-high').value,
                temp_low: document.getElementById('temp-low').value,
                pressure_high: document.getElementById('pressure-high').value,
                flow_low: document.getElementById('flow-low').value,
                temp_safe_high: document.getElementById('temp-safe-high').value
            };
            var r = await apiFetch('/api/devices/' + currentDeviceId + '/alarm/config', {
                method: 'POST', body: JSON.stringify(body)
            });
            var d = await r.json();
            if (!d.success) { showToast(d.message || '保存失败', 'error'); return; }
            alarmConfig = d.data;
            closeAlarmConfig();
            updateOverview();
            updateJudgeMetrics();
            showToast('报警配置已保存', 'success');
        } catch (e) { showToast('保存失败', 'error'); }
    }

    // ========== 自动控制（温度闭环）开关 ==========
    function updateAutoControlButton(enabled) {
        autoControlOn = !!enabled;
        var btn = document.getElementById('auto-control-btn');
        if (!btn) return;
        btn.textContent = autoControlOn ? '运行中' : '已关闭';
        btn.className = autoControlOn ? 'btn btn-green' : 'btn';
        btn.disabled = false;
    }
    async function loadAutoControl() {
        try {
            var r = await apiFetch('/api/devices/' + currentDeviceId + '/auto-control');
            if (!r.ok) return;   // 403/404 静默，切换设备后会重取
            var d = await r.json();
            if (d && d.success && d.data) updateAutoControlButton(!!d.data.enabled);
        } catch (e) { /* 启动期网络未就绪，静默 */ }
    }
    async function toggleAutoControl() {
        if (autoControlBusy) return;
        autoControlBusy = true;
        var btn = document.getElementById('auto-control-btn');
        if (btn) btn.disabled = true;
        try {
            var r = await apiFetch('/api/devices/' + currentDeviceId + '/auto-control', {
                method: 'POST',
                body: JSON.stringify({ enabled: !autoControlOn })
            });
            var d = null;
            try { d = await r.json(); } catch (e2) { d = null; }
            if (!r.ok || !d || !d.success) {
                showToast((d && d.message) || ('操作失败 (HTTP ' + r.status + ')'), 'error');
                return;
            }
            updateAutoControlButton(!!(d.data && d.data.enabled));
            showToast(d.message || (autoControlOn ? '自动控制已开启' : '自动控制已关闭'),
                      'success');
        } catch (e) {
            showToast('网络错误：' + (e && e.message ? e.message : '请检查后端是否运行'), 'error');
        } finally {
            autoControlBusy = false;
            if (btn) btn.disabled = false;
        }
    }

    // ========== 报警历史 ==========
    function showAlarmHistory() {
        document.getElementById('alarm-history-modal').classList.add('show');
        var now = new Date();
        document.getElementById('ah-start').value = now.getFullYear() + '-' +
            String(now.getMonth() + 1).padStart(2, '0') + '-' + String(now.getDate()).padStart(2, '0') + 'T00:00:00';
        document.getElementById('ah-end').value = dtLocal(now);
        loadAlarmHistory();
    }
    function closeAlarmHistory() { document.getElementById('alarm-history-modal').classList.remove('show'); }
    async function loadAlarmHistory() {
        if (!currentDeviceId) return;
        var start = (document.getElementById('ah-start').value || '').replace('T', ' ');
        var end = (document.getElementById('ah-end').value || '').replace('T', ' ');
        var params = 'per_page=50';
        if (start) params += '&start=' + encodeURIComponent(start);
        if (end) params += '&end=' + encodeURIComponent(end);
        try {
            var r = await apiFetch('/api/devices/' + currentDeviceId + '/alarm/history?' + params);
            var d = await r.json();
            var tbody = document.getElementById('alarm-history-tbody');
            tbody.innerHTML = '';
            var rows = d.data && d.data.data ? d.data.data : (d.data || []);
            var tm = { 'temp_high': '温度过高', 'temp_low': '温度过低',
                'temp_high_1': '水槽01温度过高', 'temp_high_2': '水槽02温度过高',
                'temp_low_1': '水槽01温度过低', 'temp_low_2': '水槽02温度过低',
                'pressure_high': '压力过高', 'flow_low': '流量过低',
                'temp_safe_high': '超温保护' };
            rows.forEach(function (item) {
                var tr = document.createElement('tr');
                [fmtTime(item.alarm_time), tm[item.alarm_type] || item.alarm_type || '--',
                 fmtNumber(item.alarm_value, 2), fmtNumber(item.alarm_threshold, 2)].forEach(function (text) {
                    var td = document.createElement('td');
                    td.textContent = text;
                    tr.appendChild(td);
                });
                // 状态列: 报警记录只有"触发"一条时无法判断现在是否仍在报警,
                // 所以后端在"异常→正常"下降沿补写 resolved/resolved_time。
                // resolved_time 为空的是历史遗留记录(解除时刻未知, 已由迁移统一收口)。
                var tdStatus = document.createElement('td');
                if (!('resolved_time' in item)) {
                    tdStatus.textContent = '--';   // 后端还没升级/还没重启: 不臆测状态
                } else if (item.resolved) {
                    tdStatus.textContent = item.resolved_time ? ('已解除 ' + fmtTime(item.resolved_time).slice(11)) : '已解除';
                    tdStatus.style.color = 'var(--text-secondary)';
                } else {
                    tdStatus.textContent = '报警中';
                    tdStatus.style.color = 'var(--red)';
                }
                tr.appendChild(tdStatus);
                tbody.appendChild(tr);
            });
            if (!rows.length) {
                tbody.innerHTML = '<tr class="empty-row"><td colspan="5">暂无报警记录</td></tr>';
            }
        } catch (e) { showToast('加载失败', 'error'); }
    }

    // ========== 判定 (智能判定页) ==========
    async function loadJudgeConfig() {
        try {
            var r = await apiFetch('/api/judge/config');
            var d = await r.json();
            if (!d.success) return;
            judgeConfig = d.data;
            document.getElementById('judge-api-url').value = d.data.api_url || '';
            document.getElementById('judge-auto-submit').checked = !!d.data.auto_submit;
            document.getElementById('judge-auto-interval').value = d.data.auto_interval || 10;
            var tag = document.getElementById('judge-auto-tag');
            tag.textContent = '自动上报: ' + (d.data.auto_submit ? '开' : '关');
            tag.className = 'tag ' + (d.data.auto_submit ? 'tag-green' : 'tag-gray');
            loadLinkageMode();
        } catch (e) {}
    }

    async function saveJudgeConfig(silent) {
        var url = document.getElementById('judge-api-url').value.trim();
        var autoSubmit = document.getElementById('judge-auto-submit').checked;
        var interval = parseInt(document.getElementById('judge-auto-interval').value) || 10;
        try {
            var r = await apiFetch('/api/judge/config', {
                method: 'POST',
                body: JSON.stringify({ api_url: url, auto_submit: autoSubmit, auto_interval: interval })
            });
            var d = await r.json();
            if (d.success) {
                judgeConfig = d.data;
                var tag = document.getElementById('judge-auto-tag');
                tag.textContent = '自动上报: ' + (d.data.auto_submit ? '开' : '关');
                tag.className = 'tag ' + (d.data.auto_submit ? 'tag-green' : 'tag-gray');
                if (!silent) showToast(autoSubmit ? '自动上报已开启' : '配置已保存', 'success');
            } else {
                if (!silent) showToast(d.message || '保存失败', 'error');
            }
        } catch (e) { if (!silent) showToast('保存失败', 'error'); }
    }

    // ========== 联动模式开关（自动联动 / 手动确认） ==========
    async function loadLinkageMode() {
        try {
            var r = await apiFetch('/api/judge/linkage/mode');
            var d = await r.json();
            if (!d.success) return;
            var el = document.getElementById('linkage-auto');
            if (el) el.checked = !d.data.confirm_mode;  // confirm_mode=false → 自动联动 → 勾选
        } catch (e) {}
    }

    async function toggleLinkageMode(checked) {
        try {
            var r = await apiFetch('/api/judge/linkage/mode', {
                method: 'POST',
                body: JSON.stringify({ confirm_mode: !checked })
            });
            var d = await r.json();
            if (!d.success) { showToast(d.message || '切换失败', 'error'); return; }
            showToast(checked ? '已切换为自动联动（判定建议自动执行）' : '已切换为手动确认（非保护类动作等确认）', 'success');
        } catch (e) { showToast('切换失败', 'error'); }
    }

    async function submitToJudge() {
        var url = document.getElementById('judge-api-url').value.trim();
        if (!url) { showToast('请先填写判定服务URL', 'error'); return; }
        await saveJudgeConfig(true);   // 静默保存配置, 避免连弹两个 toast
        try {
            showToast('正在上报...', 'info');
            var r = await apiFetch('/api/judge/submit', {
                method: 'POST', body: JSON.stringify({ device_id: currentDeviceId })
            });
            var d = await r.json();
            var pre = document.getElementById('judge-result-content');
            pre.style.display = 'block';
            pre.textContent = d.success ? JSON.stringify(d.data, null, 2) : ('错误: ' + (d.message || '未知'));
            showToast(d.message || (d.success ? '上报成功' : '上报失败'), d.success ? 'success' : 'error');
            if (d.success) setTimeout(loadJudgeRecords, 500);
        } catch (e) { showToast('上报失败', 'error'); }
    }

    var JUDGE_STATUS_MAP = {
        'normal': ['正常', 'tag-green'],
        'temp_high': ['水温过高', 'tag-red'],
        'temp_high_1': ['水槽01水温过高', 'tag-red'],
        'temp_high_2': ['水槽02水温过高', 'tag-red'],
        'temp_low': ['水温过低', 'tag-amber'],
        'temp_low_1': ['水槽01水温过低', 'tag-amber'],
        'temp_low_2': ['水槽02水温过低', 'tag-amber'],
        'pressure_abnormal': ['压力异常', 'tag-red'],
        'flow_abnormal': ['流量异常', 'tag-red']
    };
    var JUDGE_ACTION_MAP = {
        'keep': ['保持现状', 'tag-primary'],
        'stop_heating': ['停止加热', 'tag-red'],
        'start_heating': ['启动加热', 'tag-amber'],
        'start_pump': ['启动水泵', 'tag-green'],
        'stop_pump': ['停止水泵', 'tag-red']
    };

    function updateJudgeUI(msg) {
        judgeResult = msg;
        var s = JUDGE_STATUS_MAP[msg.status] || [msg.status || '--', 'tag-primary'];
        var a = JUDGE_ACTION_MAP[msg.action] || [msg.action || '--', 'tag-primary'];
        var normal = msg.status === 'normal';

        // 判定页
        var ring = document.getElementById('judge-ring');
        if (ring) {
            ring.className = 'judge-ring ' + (normal ? 'normal' : 'abnormal');
            ring.textContent = normal ? '✅' : '⚠️';
        }
        var sb = document.getElementById('judge-status-big');
        if (sb) { sb.textContent = s[0]; sb.style.color = normal ? 'var(--green)' : (msg.status === 'temp_low' ? 'var(--amber)' : 'var(--red)'); }
        var mb = document.getElementById('judge-msg-big');
        if (mb) mb.textContent = msg.message || '';
        var tb = document.getElementById('judge-time-big');
        if (tb) tb.textContent = msg.time || '--';
        var at = document.getElementById('judge-action-big-tag');
        if (at) { at.textContent = a[0]; at.className = 'tag ' + a[1]; }

        // 总览页判定条
        var st = document.getElementById('judge-status-tag-list');
        if (st) { st.textContent = s[0]; st.className = 'tag ' + s[1]; }
        var at2 = document.getElementById('judge-action-tag-list');
        if (at2) { at2.textContent = a[0]; at2.className = 'tag ' + a[1]; }
        var tl = document.getElementById('judge-time-list');
        if (tl) tl.textContent = (msg.time || '--') + (normal ? ' · 系统正常' : ' · 需要关注');
    }

    // ========== 判定记录 ==========
    async function loadJudgeRecords() {
        if (!currentDeviceId) return;
        var start = (document.getElementById('jh-start').value || '').replace('T', ' ');
        var end = (document.getElementById('jh-end').value || '').replace('T', ' ');
        var params = 'per_page=50';
        if (start) params += '&start=' + encodeURIComponent(start);
        if (end) params += '&end=' + encodeURIComponent(end);
        try {
            var r = await apiFetch('/api/devices/' + currentDeviceId + '/judge/records?' + params);
            var d = await r.json();
            var tbody = document.getElementById('judge-records-tbody');
            tbody.innerHTML = '';
            var rows = d.data && d.data.data ? d.data.data : (d.data || []);
            rows.forEach(function (item) {
                var tr = document.createElement('tr');
                [fmtTime(item.submit_time), fmtNumber(item.temp1), fmtNumber(item.temp2),
                 fmtNumber(item.pressure), fmtNumber(item.flow),
                 (JUDGE_STATUS_MAP[item.judge_status] || [item.judge_status || '--'])[0],
                 (JUDGE_ACTION_MAP[item.judge_action] || [item.judge_action || '--'])[0],
                 item.linkage_executed ? '✅' : '—'].forEach(function (text) {
                    var td = document.createElement('td');
                    td.textContent = text;
                    tr.appendChild(td);
                });
                tbody.appendChild(tr);
            });
            if (!rows.length) {
                tbody.innerHTML = '<tr class="empty-row"><td colspan="8">暂无判定记录</td></tr>';
            }
        } catch (e) { showToast('加载失败', 'error'); }
    }

    // ========== 判定阈值 (完整版) ==========
    async function loadJudgeThresholds() {
        try {
            var r = await apiFetch('/api/judge/thresholds');
            var d = await r.json();
            if (!d.success) return;
            judgeThresholds = d.data;
            var dl = d.data || {};
            document.getElementById('jt-temp-low').value = dl.temp_low;
            document.getElementById('jt-temp-high').value = dl.temp_high;
            document.getElementById('jt-temp-safe').value = (dl.temp_safe_high != null) ? dl.temp_safe_high : 50;
            document.getElementById('jt-pressure-high').value = dl.pressure_high;
            document.getElementById('jt-flow-low').value = dl.flow_low;
            updateJudgeMetrics();
            updateLocalPreview();
        } catch (e) {}
    }

    async function saveJudgeThresholds() {
        var body = {
            temp_low: document.getElementById('jt-temp-low').value,
            temp_high: document.getElementById('jt-temp-high').value,
            temp_safe_high: document.getElementById('jt-temp-safe').value,
            pressure_high: document.getElementById('jt-pressure-high').value,
            flow_low: document.getElementById('jt-flow-low').value
        };
        try {
            var r = await apiFetch('/api/judge/thresholds', {
                method: 'POST', body: JSON.stringify(body)
            });
            var d = await r.json();
            if (!d.success) { showToast(d.message || '保存失败', 'error'); return; }
            judgeThresholds = d.data;
            updateJudgeMetrics();
            updateLocalPreview();
            showToast('判定阈值已保存，判定服务立即生效', 'success');
        } catch (e) { showToast('保存失败', 'error'); }
    }

    // ========== 本地实时判定预览 (纯前端，不依赖判定服务) ==========
    var LOCAL_JUDGE_STATUS = {
        'pressure_abnormal': ['压力异常', 'tag-red'],
        'flow_abnormal': ['流量异常', 'tag-red'],
        'temp_high': ['水温过高', 'tag-red'],
        'temp_low': ['水温过低', 'tag-amber'],
        'normal': ['正常', 'tag-green']
    };
    var LOCAL_JUDGE_ACTION = {
        'stop_pump': ['停止水泵', 'tag-red'],
        'start_pump': ['启动水泵', 'tag-green'],
        'stop_heating': ['停止加热', 'tag-red'],
        'start_heating': ['启动加热', 'tag-amber'],
        'keep': ['保持现状', 'tag-primary']
    };

    function judgeLocally(tempIn, tempOut, pressure, flow, th) {
        // 与 judge_server.py 判定顺序/阈值完全一致:
        //   超压 > 欠流 > 超温安全 > 低温 > 闭环上限 > 正常
        th = th || {};
        var pressHigh = isFinite(th.pressure_high)   ? Number(th.pressure_high)   : 15;
        var flowLow   = isFinite(th.flow_low)        ? Number(th.flow_low)        : 0.05;
        var tempHigh  = isFinite(th.temp_high)       ? Number(th.temp_high)       : 47;
        var tempLow   = isFinite(th.temp_low)        ? Number(th.temp_low)        : 43;
        var safeHigh  = isFinite(th.temp_safe_high)  ? Number(th.temp_safe_high)  : 50;
        if (pressHigh > 0 && pressure > pressHigh) return { status: 'pressure_abnormal', action: 'stop_pump' };
        if (flowLow  > 0 && flow < flowLow)        return { status: 'flow_abnormal',    action: 'start_pump' };
        var tMax = Math.max(tempIn, tempOut), tMin = Math.min(tempIn, tempOut);
        if (safeHigh > 0 && tMax > safeHigh)       return { status: 'temp_high',        action: 'stop_heating' };
        if (tempLow  > 0 && tMin < tempLow)        return { status: 'temp_low',         action: 'start_heating' };
        if (tempHigh > 0 && tMax > tempHigh)       return { status: 'temp_high',        action: 'stop_heating' };
        return { status: 'normal', action: 'keep' };
    }

    function updateLocalPreview() {
        var st = document.getElementById('local-judge-status');
        var at = document.getElementById('local-judge-action');
        if (!st || !at) return;
        var d = latestData;
        if (!d || (d.temperature_in == null && d.temperature == null)) {
            st.textContent = '--'; st.className = 'tag tag-gray';
            at.textContent = '--'; at.className = 'tag tag-gray';
            return;
        }
        var tempIn = d.temperature_in != null ? Number(d.temperature_in) : Number(d.temperature);
        var tempOut = d.temperature_out != null ? Number(d.temperature_out) : Number(d.temperature);
        var r = judgeLocally(tempIn, tempOut, Number(d.pressure) || 0, Number(d.flow) || 0, judgeThresholds);
        var s = LOCAL_JUDGE_STATUS[r.status] || [r.status || '--', 'tag-gray'];
        var a = LOCAL_JUDGE_ACTION[r.action] || [r.action || '--', 'tag-gray'];
        st.textContent = s[0]; st.className = 'tag ' + s[1];
        at.textContent = a[0]; at.className = 'tag ' + a[1];
    }

    // ========== 阈值可视化 (智能判定页) ==========
    function pctOf(v, range) {
        return Math.min(100, Math.max(0, ((v - range[0]) / (range[1] - range[0])) * 100));
    }

    function metricBar(item) {
        var range = item.range;
        var minPct = pctOf(item.min, range);
        var maxPct = pctOf(item.max, range);
        var hasVal = item.value !== null && item.value !== undefined && isFinite(item.value);
        var valPct = hasVal ? pctOf(item.value, range) : null;
        var outside = hasVal && (item.value < item.min || item.value > item.max);
        var valText = hasVal ? fmtNumber(item.value, item.dec) + ' ' + item.unit : '--';
        return '<div class="metric">' +
            '<div class="metric-head"><span class="metric-name">' + item.label + '</span>' +
            '<span class="metric-val num ' + (outside ? 'alarm' : '') + '">' + valText + '</span></div>' +
            '<div class="th-track">' +
                '<div class="th-line min" style="left:' + minPct + '%"></div>' +
                '<div class="th-line max" style="left:' + maxPct + '%"></div>' +
                (hasVal ? '<div class="th-marker ' + (outside ? 'alarm' : '') + '" style="left:' + valPct + '%"></div>' : '') +
            '</div>' +
            '<div class="metric-scale"><span class="num">下限 ' + fmtNumber(item.min, item.dec) + ' ' + item.unit + '</span>' +
            '<span class="num">上限 ' + fmtNumber(item.max, item.dec) + ' ' + item.unit + '</span></div>' +
            '</div>';
    }

    function updateJudgeMetrics() {
        var box = document.getElementById('metric-bars');
        if (!box) return;
        var cfg = judgeThresholds || alarmConfig || {};
        var d = latestData || {};
        var tempLow = Number(cfg.temp_low); tempLow = isFinite(tempLow) ? tempLow : 5;
        var tempHigh = Number(cfg.temp_high); tempHigh = isFinite(tempHigh) ? tempHigh : 50;
        var pressLow = Number(cfg.pressure_low); pressLow = isFinite(pressLow) ? pressLow : 0;
        var pressHigh = Number(cfg.pressure_high); pressHigh = isFinite(pressHigh) ? pressHigh : 15;
        var flowLow = Number(cfg.flow_low); flowLow = isFinite(flowLow) ? flowLow : 0.05;
        var flowHigh = Number(cfg.flow_high); flowHigh = isFinite(flowHigh) ? flowHigh : 0.5;

        var items = [
            { key: 'temp_in', label: '进水温度 · 水槽01', unit: '°C', dec: 1,
              value: d.temperature_in != null ? d.temperature_in : (d.temperature != null ? d.temperature : null),
              min: tempLow, max: tempHigh, range: [-10, 60] },
            { key: 'temp_out', label: '出水温度 · 水槽02', unit: '°C', dec: 1,
              value: d.temperature_out != null ? d.temperature_out : (d.temperature != null ? d.temperature : null),
              min: tempLow, max: tempHigh, range: [-10, 60] },
            { key: 'pressure', label: '管道压力', unit: 'kPa', dec: 1,
              value: d.pressure != null ? d.pressure : null,
              min: pressLow, max: pressHigh, range: [0, 20.7] },
            { key: 'flow', label: '管道流量', unit: 'L/min', dec: 2,
              value: d.flow != null ? d.flow : null,
              min: flowLow, max: flowHigh, range: [0, 0.5] }
        ];
        box.innerHTML = items.map(metricBar).join('');
    }

    // ========== 总览页更新 ==========
    function updateOverview() {
        var d = latestData;
        var hasData = !!(d && d.temperature !== undefined && d.temperature !== null);
        var cfg = alarmConfig || {};
        function setText(id, v) { var el = document.getElementById(id); if (el) el.textContent = v; }

        var tIn = hasData ? (d.temperature_in != null ? d.temperature_in : d.temperature) : null;
        var tOut = hasData ? (d.temperature_out != null ? d.temperature_out : d.temperature) : null;

        setText('ov-temp-in', tIn != null ? fmtNumber(tIn) + '°' : '--°');
        setText('ov-temp-out', tOut != null ? fmtNumber(tOut) + '°' : '--°');
        setText('ov-pressure', hasData ? fmtNumber(d.pressure) + ' kPa' : '-- kPa');
        setText('ov-flow', hasData ? fmtNumber(d.flow) + ' L/min' : '-- L/min');
        // 侧边栏水槽列表温度
        setText('side-temp1', tIn != null ? fmtNumber(tIn) + '°' : '--°');
        setText('side-temp2', tOut != null ? fmtNumber(tOut) + '°' : '--°');

        if (cfg.temp_high) {
            setText('ov-press-high', fmtNumber(cfg.pressure_high));
            setText('ov-flow-low', fmtNumber(cfg.flow_low));
        }
    }

    // ========== 详情页更新 ==========
    function updateDetailView() {
        if (currentView !== 'detail') return;
        var d = latestData;
        if (!d) return;

        var tempVal, heroClass;
        if (currentTank === 1) {
            tempVal = d.temperature_in != null ? d.temperature_in : d.temperature;
            heroClass = 'tank-01-hero';
            document.getElementById('hero-label').textContent = '水槽01 · 进水温度';
        } else {
            tempVal = d.temperature_out != null ? d.temperature_out : d.temperature;
            heroClass = 'tank-02-hero';
            document.getElementById('hero-label').textContent = '水槽02 · 出水温度';
        }
        var hero = document.getElementById('detail-hero');
        hero.className = 'detail-hero ' + heroClass;
        document.getElementById('hero-temp').textContent = fmtNumber(tempVal) + '°';
        document.getElementById('hero-temp').style.color = currentTank === 1 ? 'var(--primary)' : '#ff9500';
        document.getElementById('hero-time').textContent = d.timestamp || '';

        var pumpOn = currentTank === 2 ? d.pump2 : d.pump1;
        // 当前水槽对应泵的占空比
        var pumpSpeed = (currentTank === 2 ? d.pump2_speed : d.pump1_speed);
        pumpSpeed = (pumpSpeed !== undefined) ? pumpSpeed : null;
        document.getElementById('detail-pump-status').textContent =
            pumpOn ? (pumpSpeed !== null ? '运行中 ' + pumpSpeed + '% · ' + pumpGearName(pumpSpeed) : '运行中') : '已停止';
        document.getElementById('detail-pump-status').style.color = pumpOn ? 'var(--green)' : '';
        var pt = document.getElementById('detail-pump-tag');
        pt.textContent = pumpOn ? '运行中' : '已停止';
        pt.className = 'sc-status ' + (pumpOn ? 'running' : 'stopped');

        var heaterOn = d.heater;
        document.getElementById('detail-heater-status').textContent = heaterOn ? '加热中' : '已停止';
        document.getElementById('detail-heater-status').style.color = heaterOn ? 'var(--amber)' : '';
        var ht = document.getElementById('detail-heater-tag');
        ht.textContent = heaterOn ? '加热中' : '已停止';
        ht.className = 'sc-status ' + (heaterOn ? 'running' : 'stopped');

        // 当前水槽泵的占空比回显到调速滑块
        // 用户刚调速/停泵后的短暂锁定期内，不被旧数据帧覆盖，避免滑块“自动跳回旧值”
        syncPumpSpeedUI();

        document.getElementById('detail-pressure').textContent = fmtNumber(d.pressure) + ' kPa';
        document.getElementById('detail-flow').textContent = fmtNumber(d.flow) + ' L/min';
    }

    // ========== 报警横幅 ==========
    function updateAlarm(alarm) {
        var alarms = [];
        if (alarm && alarm.temp_high_1) alarms.push('水槽01水温过高');
        if (alarm && alarm.temp_high_2) alarms.push('水槽02水温过高');
        if (alarm && alarm.temp_low_1) alarms.push('水槽01水温过低');
        if (alarm && alarm.temp_low_2) alarms.push('水槽02水温过低');
        if (alarm && alarm.temp_high && !alarm.temp_high_1 && !alarm.temp_high_2) alarms.push('水温过高');
        if (alarm && alarm.temp_low && !alarm.temp_low_1 && !alarm.temp_low_2) alarms.push('水温过低');
        if (alarm && alarm.pressure_high) alarms.push('压力过高');
        if (alarm && alarm.flow_low) alarms.push('流量过低');
        if (alarm && alarm.temp_safe_high) alarms.push('超温保护');

        // 报警横幅：全站只有一份（放在 .page 容器之外，见 index.html），
        // 所以总览/智能判定/历史查询/数据导出页都能看到同一个报警。
        var bl = document.getElementById('alarm-banner-list');
        var tl = document.getElementById('alarm-text-list');
        if (bl && tl) {
            if (alarms.length) { bl.classList.add('show'); tl.textContent = alarms.join(' | '); }
            else { bl.classList.remove('show'); }
        }
    }

    // ========== WebSocket ==========
    function initSocket() {
        socket = io(apiBaseUrl, { transports: ['websocket', 'polling'] });
        socket.on('connect', function () {
            socket.emit('subscribe', { device_id: currentDeviceId });
        });

        socket.on('sensor_update', function (msg) {
            if (Number(msg.device_id) !== Number(currentDeviceId)) return;
            var d = msg.data;
            if (!d) return;
            lastFrameAt = Date.now();   // 刷新数据新鲜度(离线看门狗用)
            // 手动操作锁定期内：保留本地乐观值，不让在途旧帧把它冲回旧状态
            // （固件 3s 上报一帧，旧帧可能在 T-1s 生成，点完按钮后到达）
            // 优化: 一旦设备回执与本地值一致 → 立即解锁, 不必枯等到期;
            //       过期的锁顺手清掉。这样短锁(1.5s)就够用, 状态跟手更快。
            for (var f in stateLock) {
                if (!(Date.now() < stateLock[f])) { delete stateLock[f]; continue; }
                if (!latestData || latestData[f] === undefined) continue;
                if (d[f] === latestData[f]) { delete stateLock[f]; continue; }  // 设备已确认
                d[f] = latestData[f];
                if (f === 'pump1' && latestData.pump1_speed !== undefined) d.pump1_speed = latestData.pump1_speed;
                if (f === 'pump2' && latestData.pump2_speed !== undefined) d.pump2_speed = latestData.pump2_speed;
            }
            latestData = d;

            setNavStatus(msg.connected ? 'online' : 'offline');

            if (currentView === 'overview') {
                updateOverview();
                if (chartList && chartList.cache) { pushListChart(d); refreshListChart(); }
            } else if (currentView === 'detail') {
                updateDetailView();
                if (chartDetail && chartDetail.cache) { pushDetailChart(d); refreshDetailChart(); }
            } else if (currentView === 'judge') {
                updateJudgeMetrics();
                updateLocalPreview();
            }

            updateAlarm(msg.alarm);
        });

        socket.on('judge_update', function (msg) {
            if (Number(msg.device_id) !== Number(currentDeviceId)) return;
            updateJudgeUI(msg);
            showToast((msg.status === 'normal' ? '✅ 判定正常' : '⚠️ ' + (JUDGE_STATUS_MAP[msg.status] || [msg.status])[0]) +
                ' · ' + (JUDGE_ACTION_MAP[msg.action] || [msg.action || ''])[0], msg.status === 'normal' ? 'success' : 'info');
        });

        // 非保护类联动建议：等用户确认后再执行
        socket.on('linkage_confirm', function (msg) {
            if (Number(msg.device_id) !== Number(currentDeviceId)) return;
            var text = '⚠️ 判定建议「' + msg.title + '」：' + msg.message + '，是否执行？';
            if (window.confirm(text)) {
                apiFetch('/api/judge/linkage/confirm', {
                    method: 'POST', body: JSON.stringify({ device_id: msg.device_id, action: msg.action })
                }).then(function (r) { return r.json(); }).then(function (d) {
                    showToast(d.message || '已执行', d.success ? 'success' : 'error');
                }).catch(function () { showToast('确认失败', 'error'); });
            } else {
                apiFetch('/api/judge/linkage/reject', {
                    method: 'POST', body: JSON.stringify({ device_id: msg.device_id })
                }).catch(function () {});
                showToast('已忽略联动建议', 'info');
            }
        });

        // 设备上线/离线（后端主动推送）：bridge/串口断开后收不到 sensor_update 帧，
        // 只能靠这个事件把界面从"在线"改成"离线"。
        socket.on('device_status', function (msg) {
            if (Number(msg.device_id) !== Number(currentDeviceId)) return;
            var status = msg.data_status;
            if (!latestData) latestData = {};
            if (latestData.data_status === status) return;   // 无变化不重复处理
            latestData.data_status = status;
            if (msg.last_seen) latestData.last_seen = msg.last_seen;

            if (status === 'offline') {
                showToast('⚠️ 设备已离线：超过 10 秒没有收到数据', 'info');
            } else if (status === 'online') {
                showToast('✅ 设备已恢复在线', 'success');
            }
            setNavStatus(status);
            if (currentView === 'overview') updateOverview();
        });

        socket.on('disconnect', function () {
            var ns = document.getElementById('nav-status');
            if (ns) { ns.textContent = '🔴 断开'; ns.style.color = 'var(--red)'; }
        });
    }

    // ========== 总览图表 (双Y轴) ==========
    function initListChart() {
        var dom = document.getElementById('chart-list');
        if (!dom) return;
        chartList = echarts.init(dom);
        chartList.cache = { labels: [], tempIn: [], tempOut: [], flow: [], pressure: [] };
        chartList.setOption({
            tooltip: { trigger: 'axis' },
            legend: { data: ['水槽01水温', '水槽02水温', '流量', '压力'], top: 0, textStyle: { fontSize: 11 } },
            grid: { left: '3%', right: '5%', bottom: '3%', top: '36px', containLabel: true },
            xAxis: { type: 'category', data: [], axisLabel: { fontSize: 10 } },
            yAxis: [
                { type: 'value', name: '°C', nameTextStyle: { color: '#7a8499' }, splitLine: { lineStyle: { color: 'rgba(0,0,0,0.05)' } }, axisLabel: { fontSize: 10 } },
                { type: 'value', name: 'L/min · kPa', nameTextStyle: { color: '#7a8499' }, splitLine: { show: false }, axisLabel: { fontSize: 10 } }
            ],
            series: [
                { name: '水槽01水温', type: 'line', smooth: true, symbol: 'none', lineStyle: { width: 2, color: '#4158d0' }, yAxisIndex: 0, data: [] },
                { name: '水槽02水温', type: 'line', smooth: true, symbol: 'none', lineStyle: { width: 2, color: '#ff9500' }, yAxisIndex: 0, data: [] },
                { name: '流量', type: 'line', smooth: true, symbol: 'none', lineStyle: { width: 1.5, color: '#8b5cf6' }, yAxisIndex: 1, data: [] },
                { name: '压力', type: 'line', smooth: true, symbol: 'none', lineStyle: { width: 1.5, color: '#10b981' }, yAxisIndex: 1, data: [] }
            ],
            animation: false
        });
    }
    function refreshListChart() {
        if (!chartList) return;
        var c = chartList.cache;
        chartList.setOption({
            xAxis: { data: c.labels },
            series: [{ data: c.tempIn }, { data: c.tempOut }, { data: c.flow }, { data: c.pressure }]
        });
    }
    function pushListChart(d) {
        var c = chartList.cache;
        var now = d.timestamp ? d.timestamp.split(' ')[1] || d.timestamp : new Date().toLocaleTimeString('zh-CN', { hour12: false });
        c.labels.push(now);
        c.tempIn.push(d.temperature_in != null ? d.temperature_in : (d.temperature || 0));
        c.tempOut.push(d.temperature_out != null ? d.temperature_out : (d.temperature || 0));
        c.flow.push(d.flow || 0);
        c.pressure.push(d.pressure || 0);
        if (c.labels.length > 40) { c.labels.shift(); c.tempIn.shift(); c.tempOut.shift(); c.flow.shift(); c.pressure.shift(); }
    }
    async function loadOverviewHistory() {
        if (!currentDeviceId || !chartList) return;
        try {
            var r = await apiFetch('/api/devices/' + currentDeviceId + '/data?per_page=30');
            var d = await r.json();
            if (!d.success) return;
            var rows = (d.data && d.data.data ? d.data.data : (d.data || [])).reverse();
            chartList.cache = { labels: [], tempIn: [], tempOut: [], flow: [], pressure: [] };
            rows.forEach(function (row) {
                pushListChart(row);
            });
            refreshListChart();
        } catch (e) {}
    }

    // ========== 详情图表 ==========
    function initDetailChart() {
        var dom = document.getElementById('chart-detail');
        if (!dom) return;
        chartDetail = echarts.init(dom);
        chartDetail.cache = { labels: [], tempData: [] };
        var name = currentTank === 1 ? '水槽01水温' : '水槽02水温';
        var color = currentTank === 1 ? '#4158d0' : '#ff9500';
        chartDetail.setOption({
            tooltip: { trigger: 'axis' },
            grid: { left: '3%', right: '4%', bottom: '3%', top: '15px', containLabel: true },
            xAxis: { type: 'category', data: [], axisLabel: { fontSize: 10 } },
            yAxis: { type: 'value', splitLine: { lineStyle: { color: 'rgba(0,0,0,0.05)' } }, axisLabel: { formatter: '{value} °C', fontSize: 10 } },
            series: [{
                name: name, type: 'line', smooth: true, symbol: 'none',
                lineStyle: { width: 2.5, color: color },
                areaStyle: { color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
                    { offset: 0, color: currentTank === 1 ? 'rgba(65,88,208,0.16)' : 'rgba(255,149,0,0.16)' },
                    { offset: 1, color: 'rgba(255,255,255,0)' }
                ]) },
                data: []
            }],
            animation: false
        });
    }
    function refreshDetailChart() {
        if (!chartDetail) return;
        var c = chartDetail.cache;
        chartDetail.setOption({ xAxis: { data: c.labels }, series: [{ data: c.tempData }] });
    }
    function pushDetailChart(d) {
        if (!chartDetail) return;
        var c = chartDetail.cache;
        var now = d.timestamp ? d.timestamp.split(' ')[1] || d.timestamp : new Date().toLocaleTimeString('zh-CN', { hour12: false });
        var val = currentTank === 1
            ? (d.temperature_in != null ? d.temperature_in : (d.temperature || 0))
            : (d.temperature_out != null ? d.temperature_out : (d.temperature || 0));
        c.labels.push(now);
        c.tempData.push(val);
        if (c.labels.length > 40) { c.labels.shift(); c.tempData.shift(); }
    }
    async function loadDetailChart() {
        if (!currentDeviceId || !chartDetail) return;
        try {
            var r = await apiFetch('/api/devices/' + currentDeviceId + '/data?per_page=30');
            var d = await r.json();
            if (!d.success) return;
            var rows = (d.data && d.data.data ? d.data.data : (d.data || [])).reverse();
            chartDetail.cache = { labels: [], tempData: [] };
            rows.forEach(function (row) {
                var time = row.timestamp ? row.timestamp.split(' ')[1] || row.timestamp : '--';
                var val = currentTank === 1
                    ? (row.temperature_in != null ? row.temperature_in : row.temperature)
                    : (row.temperature_out != null ? row.temperature_out : row.temperature);
                chartDetail.cache.labels.push(time);
                chartDetail.cache.tempData.push(val || 0);
            });
            refreshDetailChart();
        } catch (e) {}
    }

    // ========== 设备控制 ==========
    async function ctrl(action) {
        if (!currentDeviceId) { showToast('请先选择设备', 'error'); return; }
        // 已关闭加热棒启动确认弹窗（如需恢复安全确认，取消下面这行注释即可）
        // if (action === 'heater_on' && !window.confirm('确认启动加热棒？请先确认水路已建立。')) return;

        var m = /^(pump1|pump2|heater)_(on|off)$/.exec(action);
        // 乐观更新提前到请求发出前：先改界面，再发请求，体感即时响应
        if (m && latestData) {
            latestData[m[1]] = (m[2] === 'on');
            lockState(m[1]);
            // 停泵时同步清零对应占空比，否则 updateDetailView 会回显关闭前的旧值(如100%)
            if (m[1] === 'pump1' && m[2] === 'off') {
                latestData.pump1_speed = 0;
                lockState('pump1');
            }
            if (m[1] === 'pump2' && m[2] === 'off') {
                latestData.pump2_speed = 0;
                lockState('pump2');
            }
            if (currentView === 'overview') updateOverview();
            else if (currentView === 'detail') updateDetailView();
        }

        // 只禁用被点的按钮（不全部禁用），避免连续操作时全部灰掉
        var clickedBtn = null;
        var buttons = Array.prototype.slice.call(document.querySelectorAll('.ctrl-btn'));
        buttons.forEach(function (b) { if (b.getAttribute('onclick') === 'ctrl(\'' + action + '\')' || b.getAttribute('onclick') === "ctrl('" + action + "')") clickedBtn = b; });
        if (!clickedBtn) clickedBtn = buttons[0];
        if (clickedBtn) clickedBtn.disabled = true;
        showToast('正在发送控制命令...', 'info');
        try {
            var r = await apiFetch('/api/devices/' + currentDeviceId + '/control', {
                method: 'POST', body: JSON.stringify({ action: action })
            });
            var d = await r.json();
            showToast(d.message || '命令已发送', d.success ? 'success' : 'error');
        } catch (e) { showToast('控制失败，请检查设备连接', 'error'); }
        finally { if (clickedBtn) clickedBtn.disabled = false; }
    }
    function ctrlPump(state) {
        var pump = currentTank === 2 ? 'pump2' : 'pump1';
        ctrl(pump + '_' + state);
    }

    // ========== 水泵流速调速（水槽1→泵1, 水槽2→泵2） ==========
    // 三挡调速：0(停) / 50(半速) / 100(全速)。
    // 与固件一致 —— 固件 Pump_SetSpeed 会把任意百分比吸附到这三挡，
    // 这里用同一个 75% 分界做前端吸附，避免"界面显示 60% 实际跑 50%"的错觉。
    // 无级 PWM 需 20kHz 中断且与 DS18B20 单总线抢时序，控制体感反而更慢，
    // 故前后端与固件统一收敛为三挡。
    var PUMP_GEAR_SPLIT = 75;   // 0<x<75 → 50; >=75 → 100; <=0 → 0
    function pumpSnap(val) {
        val = parseInt(val, 10);
        if (isNaN(val) || val <= 0) return 0;
        if (val < PUMP_GEAR_SPLIT) return 50;
        return 100;
    }
    // 挡位中文名，用于状态回显（固件回传只会是 0/50/100）
    function pumpGearName(pct) {
        pct = parseInt(pct, 10) || 0;
        if (pct <= 0) return '停止';
        if (pct < PUMP_GEAR_SPLIT) return '半速';
        return '全速';
    }
    function currentPumpName() {
        return currentTank === 2 ? 'pump2' : 'pump1';
    }
    function currentPumpSpeedKey() {
        return currentTank === 2 ? 'pump2_speed' : 'pump1_speed';
    }
    function pumpSpeedPreview(val) {
        document.getElementById('pump-speed-val').textContent = pumpSnap(val) + '%';
    }
    async function ctrlPumpSpeed(val) {
        if (!currentDeviceId) { showToast('请先选择设备', 'error'); return; }
        val = pumpSnap(val);
        var pump = currentPumpName();
        var speedKey = currentPumpSpeedKey();
        // 先预览，防止滑块闪烁
        var el = document.getElementById('pump-speed-slider');
        var disp = document.getElementById('pump-speed-val');
        if (el) el.value = val;
        if (disp) disp.textContent = val + '%';
        // 乐观更新本地模型 + 短暂锁定，防止下一帧旧数据把滑块冲回旧值(尤其 0→100)
        if (latestData) { latestData[speedKey] = val; latestData[pump] = (val > 0); }
        lockState(pump);   // 锁 pump 状态字段, sensor_update 会连带保留 pumpX_speed
        try {
            var r = await apiFetch('/api/devices/' + currentDeviceId + '/control', {
                method: 'POST',
                body: JSON.stringify({ action: pump + '_speed', speed: val })
            });
            var d = await r.json();
            showToast(d.message || '命令已发送', d.success ? 'success' : 'error');
        } catch (e) {
            showToast('控制失败，请检查设备连接', 'error');
        }
    }
    // 切换水槽时同步滑块标签与位置
    function syncPumpSpeedUI() {
        var d = latestData;
        var el = document.getElementById('pump-speed-slider');
        var disp = document.getElementById('pump-speed-val');
        var label = document.getElementById('pump-speed-label');
        if (!el) return;
        var pumpName = currentPumpName();
        if (label) label.textContent = '当前调节: ' + (pumpName === 'pump2' ? '水泵2 (水槽2)' : '水泵1 (水槽1)');
        if (!d) return;
        var speedKey = currentPumpSpeedKey();
        var speedVal = (d[speedKey] !== undefined) ? d[speedKey] : 100;
        if (!(Date.now() < stateLock[currentPumpName()])) {
            el.value = pumpSnap(speedVal);
            if (disp) disp.textContent = pumpSnap(speedVal) + '%';
        }
    }

    // ========== 详情页导航 ==========
    function openTankDetail(tankNum) {
        currentTank = tankNum;
        currentView = 'detail';
        ['overview', 'judge', 'history', 'devices'].forEach(function (p) {
            var el = document.getElementById('page-' + p);
            if (el) el.classList.remove('active');
        });
        document.getElementById('page-detail').classList.add('active');
        document.querySelectorAll('.nav-tabs .nav-btn').forEach(function (b) { b.classList.remove('active'); });
        // 侧边栏水槽项高亮
        document.querySelectorAll('.tank-list-item').forEach(function (b) {
            b.classList.toggle('active', Number(b.getAttribute('data-tank')) === Number(tankNum));
        });
        // 移动端底部导航：详情页无对应 tab，全部取消高亮
        document.querySelectorAll('.mobile-nav .mobile-nav-item').forEach(function (b) { b.classList.remove('active'); });
        updateDetailView();
        if (!chartDetail) initDetailChart();
        loadDetailChart();
        setTimeout(resizeCharts, 100);
    }

    function backToList() {
        document.getElementById('page-detail').classList.remove('active');
        document.getElementById('page-overview').classList.add('active');
        document.querySelectorAll('.nav-tabs .nav-btn').forEach(function (b) {
            b.classList.toggle('active', b.getAttribute('data-page') === 'overview');
        });
        document.querySelectorAll('.tank-list-item').forEach(function (b) { b.classList.remove('active'); });
        // 移动端底部导航回总览高亮
        document.querySelectorAll('.mobile-nav .mobile-nav-item').forEach(function (b) {
            b.classList.toggle('active', b.getAttribute('data-page') === 'overview');
        });
        currentView = 'overview';
        setTimeout(resizeCharts, 100);
    }

    // ========== 历史查询页 ==========
    function initHistoryChart() {
        var dom = document.getElementById('chart-history');
        if (!dom) return;
        chartHistory = echarts.init(dom);
        chartHistory.setOption({
            tooltip: { trigger: 'axis' },
            grid: { left: '3%', right: '4%', bottom: '3%', top: '15px', containLabel: true },
            xAxis: { type: 'category', data: [], axisLabel: { fontSize: 10 } },
            yAxis: { type: 'value', splitLine: { lineStyle: { color: 'rgba(0,0,0,0.05)' } }, axisLabel: { fontSize: 10 } },
            series: [{ type: 'line', smooth: true, symbol: 'none', lineStyle: { width: 2 }, data: [] }],
            animation: false
        });
    }

    function quickRange(name) {
        var now = new Date();
        var start, end = dtLocal(now);
        if (name === 'today') {
            start = now.getFullYear() + '-' + String(now.getMonth() + 1).padStart(2, '0') + '-' + String(now.getDate()).padStart(2, '0') + 'T00:00:00';
            document.getElementById('hs-end').value = now.getFullYear() + '-' + String(now.getMonth() + 1).padStart(2, '0') + '-' + String(now.getDate()).padStart(2, '0') + 'T23:59:59';
        } else {
            var hours = { '1h': 1, '3h': 3, '6h': 6 }[name] || 1;
            start = dtLocal(new Date(now.getTime() - hours * 3600 * 1000));
            document.getElementById('hs-end').value = end;
        }
        document.getElementById('hs-start').value = start;
    }

    var SENSOR_LABELS = {
        'temp_in': { label: '水槽01·进水温度', unit: '°C' },
        'temp_out': { label: '水槽02·出水温度', unit: '°C' },
        'flow': { label: '管道流量', unit: 'L/min' },
        'pressure': { label: '管道压力', unit: 'kPa' }
    };

    async function loadHistoryQuery() {
        if (!currentDeviceId) { showToast('请先选择设备', 'error'); return; }
        var sensor = document.getElementById('hs-sensor').value;
        var start = (document.getElementById('hs-start').value || '').replace('T', ' ');
        var end = (document.getElementById('hs-end').value || '').replace('T', ' ');
        var params = 'per_page=500&sensor_type=' + encodeURIComponent(sensor);
        if (start) params += '&start=' + encodeURIComponent(start);
        if (end) params += '&end=' + encodeURIComponent(end);

        try {
            var r = await apiFetch('/api/devices/' + currentDeviceId + '/data?' + params);
            var d = await r.json();
            if (!d.success) { showToast(d.message || '查询失败', 'error'); return; }
            var rows = (d.data && d.data.data ? d.data.data : (d.data || []));
            rows.reverse();

            var info = SENSOR_LABELS[sensor] || { label: sensor, unit: '' };

            var tbody = document.getElementById('history-tbody');
            tbody.innerHTML = '';
            rows.forEach(function (item) {
                var val = item._sensor_value != null ? item._sensor_value : '';
                var tr = document.createElement('tr');
                [item.timestamp || '--', info.label, fmtNumber(val, 2), info.unit,
                 item.event || '正常', item.mode || '手动'].forEach(function (text) {
                    var td = document.createElement('td');
                    td.textContent = text;
                    tr.appendChild(td);
                });
                tbody.appendChild(tr);
            });
            document.getElementById('history-count').textContent = '共 ' + rows.length + ' 条记录';
            if (!rows.length) {
                tbody.innerHTML = '<tr class="empty-row"><td colspan="6">无数据，请调整筛选条件</td></tr>';
            }

            if (!chartHistory) initHistoryChart();
            var labels = [], values = [];
            rows.forEach(function (item) {
                labels.push(item.timestamp ? item.timestamp.split(' ')[1] || item.timestamp : '--');
                values.push(item._sensor_value != null ? item._sensor_value : 0);
            });
            var lineColor = sensor === 'temp_in' ? '#4158d0' : sensor === 'temp_out' ? '#ff9500' : sensor === 'flow' ? '#8b5cf6' : '#10b981';
            chartHistory.setOption({
                xAxis: { data: labels, axisLabel: { rotate: labels.length > 20 ? 45 : 0, fontSize: 10 } },
                yAxis: { axisLabel: { formatter: '{value} ' + info.unit, fontSize: 10 } },
                series: [{ name: info.label, data: values, lineStyle: { color: lineColor }, itemStyle: { color: lineColor } }]
            });

            showToast('查询完成: ' + rows.length + ' 条', 'success');
        } catch (e) { showToast('查询失败', 'error'); }
    }

    // ========== 数据导出 / 报表 ==========
    function exportRangeParam() {
        // 时间段留空 ⇒ 维持旧行为"最新 500 条"; 填了就按时间段导(后端 start/end 含端点)
        var s = document.getElementById('ex-start');
        var e = document.getElementById('ex-end');
        var q = 'limit=500';
        if (s && s.value) q += '&start=' + encodeURIComponent(s.value.replace('T', ' '));
        if (e && e.value) q += '&end=' + encodeURIComponent(e.value.replace('T', ' '));
        return q;
    }
    function resetExportRange() {
        var s = document.getElementById('ex-start');
        var e = document.getElementById('ex-end');
        if (s) s.value = '';
        if (e) e.value = '';
        showToast('已清空时间段：将导出最新 500 条', 'info');
    }
    async function exportCsv() {
        if (!currentDeviceId) return;
        try {
            showToast('正在导出...', 'info');
            var r = await fetch(getApiUrl('/api/devices/' + currentDeviceId + '/export?' + exportRangeParam()), {
                headers: { 'Authorization': 'Bearer ' + token }
            });
            if (!r.ok) { showToast('导出失败', 'error'); return; }
            var blob = await r.blob();
            var a = document.createElement('a');
            a.href = URL.createObjectURL(blob);
            a.download = 'device_' + currentDeviceId + '_data.csv';
            document.body.appendChild(a);
            a.click();
            setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 500);
            showToast('CSV 已导出', 'success');
        } catch (e) { showToast('导出失败', 'error'); }
    }

    async function loadDailyReport() {
        if (!currentDeviceId) return;
        try {
            var date = new Date();
            var today = date.getFullYear() + '-' + String(date.getMonth() + 1).padStart(2, '0') + '-' + String(date.getDate()).padStart(2, '0');
            var r = await apiFetch('/api/devices/' + currentDeviceId + '/reports/daily?date=' + today);
            var d = await r.json();
            var box = document.getElementById('daily-report');
            if (!d.success || !d.data || d.data.message) {
                box.innerHTML = '<div class="empty-row" style="grid-column:1/-1;">今日暂无数据</div>';
                return;
            }
            var data = d.data;
            box.innerHTML =
                '<div class="ov-item"><div class="ov-label">样本数</div><div class="ov-value num">' + (data.sample_count || 0) + '</div></div>' +
                '<div class="ov-item"><div class="ov-label">平均温度</div><div class="ov-value num">' + fmtNumber(data.temperature && data.temperature.avg, 1) + ' °C</div>' +
                '<div class="ov-sub">' + fmtNumber(data.temperature && data.temperature.min, 1) + ' ~ ' + fmtNumber(data.temperature && data.temperature.max, 1) + ' °C</div></div>' +
                '<div class="ov-item"><div class="ov-label">流量 / 压力均值</div><div class="ov-value num" style="font-size:15px;">' +
                fmtNumber(data.flow && data.flow.avg, 2) + ' L/min</div>' +
                '<div class="ov-sub">压力 ' + fmtNumber(data.pressure && data.pressure.avg, 1) + ' kPa</div></div>';
        } catch (e) { showToast('日报加载失败', 'error'); }
    }

    // ========== 用户 ==========
    async function loadUserInfo() {
        try { await apiFetch('/api/auth/me'); } catch (e) {}
    }
    function logout() {
        localStorage.removeItem('access_token');
        localStorage.removeItem('refresh_token');
        window.location.href = LOGIN_URL;
    }

    // ========== 暴露全局 ==========
    window.switchTab = switchTab;
    window.openTankDetail = openTankDetail;
    window.backToList = backToList;
    window.ctrl = ctrl;
    window.ctrlPump = ctrlPump;
    window.ctrlPumpSpeed = ctrlPumpSpeed;
    window.pumpSpeedPreview = pumpSpeedPreview;
    window.toggleAutoControl = toggleAutoControl;
    window.onDeviceChange = onDeviceChange;
    window.showAlarmConfig = showAlarmConfig;
    window.closeAlarmConfig = closeAlarmConfig;
    window.saveAlarmConfig = saveAlarmConfig;
    window.showAlarmHistory = showAlarmHistory;
    window.closeAlarmHistory = closeAlarmHistory;
    window.loadAlarmHistory = loadAlarmHistory;
    window.saveJudgeConfig = saveJudgeConfig;
    window.submitToJudge = submitToJudge;
    window.toggleLinkageMode = toggleLinkageMode;
    window.saveJudgeThresholds = saveJudgeThresholds;
    window.loadJudgeRecords = loadJudgeRecords;
    window.loadHistoryQuery = loadHistoryQuery;
    window.quickRange = quickRange;
    window.exportCsv = exportCsv;
    window.resetExportRange = resetExportRange;
    window.loadDailyReport = loadDailyReport;
    window.logout = logout;
    window.showToast = showToast;
    window.fmtNumber = fmtNumber;

    // ========== 初始化 ==========
    loadUserInfo();
    initListChart();
    initDetailChart();
    initSocket();
    loadDevices();          // 内部会在设备列表就绪后调用 loadAutoControl()
    loadAlarmConfig();
    loadJudgeThresholds();
    loadOverviewHistory();

    // 初始化判定页默认时间范围 (今天)
    var today = new Date();
    var ymd = today.getFullYear() + '-' + String(today.getMonth() + 1).padStart(2, '0') + '-' + String(today.getDate()).padStart(2, '0');
    document.getElementById('jh-start').value = ymd + 'T00:00:00';
    document.getElementById('jh-end').value = dtLocal(today);

    // 轮询兜底 (WebSocket断开时)
    setInterval(function () {
        if (!socket || !socket.connected) {
            apiFetch('/api/devices/' + currentDeviceId).then(function (r) { return r.json(); }).then(function (d) {
                if (!d.success || !d.data || !d.data.latest_data) return;
                var row = d.data.latest_data;
                var fake = {
                    temperature: row.temperature,
                    temperature_in: row.temperature_in != null ? row.temperature_in : row.temperature,
                    temperature_out: row.temperature_out != null ? row.temperature_out : row.temperature,
                    flow: row.flow, pressure: row.pressure,
                    event: row.event, mode: row.mode, timestamp: row.timestamp,
                    pump1: row.pump1, pump2: row.pump2, heater: row.heater,
                    data_status: d.data.data_status, last_seen: d.data.last_seen
                };
                latestData = fake;
                if (currentView === 'overview') { updateOverview(); if (chartList) { pushListChart(fake); refreshListChart(); } }
                else if (currentView === 'detail') updateDetailView();
                else if (currentView === 'judge') { updateJudgeMetrics(); updateLocalPreview(); }
                // 报警横幅不在此更新: 轮询数据不含 alarm, 会误清正在报警的横幅。报警以 WebSocket 为唯一来源。
            }).catch(function () {});
        }
    }, 5000);

    // 离线兜底看门狗：WebSocket 本身还连着、但设备不再上报(如 bridge 崩溃/串口掉了)
    // 时后端会推 device_status；万一那次推送丢了，这里到点也把界面标成离线。
    setInterval(function () {
        if (!latestData || !lastFrameAt) return;
        if (Date.now() - lastFrameAt < STALE_MS) return;
        if (latestData.data_status === 'offline') return;
        latestData.data_status = 'offline';
        setNavStatus('offline');
        if (currentView === 'overview') updateOverview();
    }, 2000);

    window.addEventListener('resize', resizeCharts);
})();
