"""
JWT 认证模块
支持注册、登录、token 刷新、权限校验

========== 认证流程 ==========
1. 用户注册：POST /api/auth/register
   → 密码用 bcrypt 哈希存储（不可逆）
   → 自动创建默认设备并注册到MQTT管理器

2. 用户登录：POST /api/auth/login
   → 验证用户名+密码
   → 返回 access_token（7天有效）+ refresh_token（30天有效）

3. 访问API：请求头带 Authorization: Bearer <access_token>
   → @jwt_required 装饰器自动验证
   → 验证通过后 g.user_id 和 g.username 可用

4. Token刷新：POST /api/auth/refresh
   → 用 refresh_token 换新的 access_token + refresh_token
   → 无需重新输入密码

========== 安全设计 ==========
- 密码用 bcrypt 哈希（带盐），数据库里不存明文
- JWT_SECRET 优先从环境变量读取，比赛环境用固定回退值
- access_token 和 refresh_token 分开，access 短期（7天），refresh 长期（30天）
- 装饰器 @jwt_required 统一校验，未认证返回 401
"""

import jwt
import bcrypt
import os
import time
from functools import wraps
from datetime import datetime, timedelta
from flask import request, jsonify, g

# JWT 配置 — 优先从环境变量读取，比赛环境用固定回退值
JWT_SECRET = os.environ.get('JWT_SECRET', 'iot-competition-secret-key-2026-safe')
JWT_ALGORITHM = 'HS256'
# Token过期时间（秒）
# access_token: 访问API用，默认7天（比赛期间不会过期）
# refresh_token: 用于自动续期，默认30天
ACCESS_TOKEN_EXPIRE = int(os.environ.get('ACCESS_TOKEN_EXPIRE', 7 * 86400))     # 7天
REFRESH_TOKEN_EXPIRE = int(os.environ.get('REFRESH_TOKEN_EXPIRE', 30 * 86400))  # 30天


def hash_password(password):
    """密码哈希"""
    return bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')


def check_password(password, hashed):
    """验证密码"""
    return bcrypt.checkpw(password.encode('utf-8'), hashed.encode('utf-8'))


DEFAULT_USERNAME = 'admin'
DEFAULT_PASSWORD = 'admin123'


def ensure_default_user(username=DEFAULT_USERNAME, password=DEFAULT_PASSWORD):
    """确保数据库至少有一个用户，返回 dict（失败返回 None）。

    全新库 users 为空时直接建设备会触发外键约束，这里先补默认账号；仅 users 空时创建。
    """
    from models import get_db, get_user_by_username, create_user

    # 已有任意用户 → 复用 id 最小的那个作为设备归属
    conn = get_db()
    try:
        row = conn.execute('SELECT * FROM users ORDER BY id LIMIT 1').fetchone()
    finally:
        conn.close()
    if row:
        return dict(row)

    ok, _msg = create_user(username, f'{username}@local', hash_password(password))
    if not ok:
        return None
    return get_user_by_username(username)


def generate_tokens(user_id, username):
    """生成 access_token 和 refresh_token"""
    now = int(time.time())

    access_payload = {
        'user_id': user_id,
        'username': username,
        'type': 'access',
        'iat': now,
        'exp': now + ACCESS_TOKEN_EXPIRE
    }

    refresh_payload = {
        'user_id': user_id,
        'username': username,
        'type': 'refresh',
        'iat': now,
        'exp': now + REFRESH_TOKEN_EXPIRE
    }

    return {
        'access_token': jwt.encode(access_payload, JWT_SECRET, algorithm=JWT_ALGORITHM),
        'refresh_token': jwt.encode(refresh_payload, JWT_SECRET, algorithm=JWT_ALGORITHM),
    }


def decode_token(token):
    """解码并验证 token"""
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        return payload
    except jwt.ExpiredSignatureError:
        return None
    except jwt.InvalidTokenError:
        return None


def jwt_required(f):
    """JWT 认证装饰器"""
    @wraps(f)
    def decorated(*args, **kwargs):
        token = None

        # 从 Authorization header 获取 token
        auth_header = request.headers.get('Authorization', '')
        if auth_header.startswith('Bearer '):
            token = auth_header[7:]

        if not token:
            return jsonify({'success': False, 'message': '缺少认证token'}), 401

        payload = decode_token(token)
        if not payload or payload.get('type') != 'access':
            return jsonify({'success': False, 'message': 'token无效或已过期'}), 401

        # 将用户信息存入 g 对象
        g.user_id = payload['user_id']
        g.username = payload['username']

        return f(*args, **kwargs)
    return decorated


# ========== API 路由 ==========

def register_routes(app, mqtt_manager=None, on_data=None):
    """注册认证路由。mqtt_manager/on_data 由启动方注入，避免循环导入。"""

    @app.route('/api/auth/register', methods=['POST'])
    def auth_register():
        """用户注册

        流程：校验输入 → bcrypt哈希密码 → 存入数据库 → 自动创建默认设备
        注册成功后自动为新用户创建一个设备，方便直接登录使用
        """
        from models import create_user, get_user_by_username, create_device

        data = request.get_json(silent=True)
        if not data:
            return jsonify({'success': False, 'message': '缺少请求数据'}), 400

        username = data.get('username', '').strip()
        email = data.get('email', '').strip() or f'{username}@local'  # 邮箱可选，默认生成
        password = data.get('password', '')

        # 输入校验
        if not username or len(username) < 3 or len(username) > 20:
            return jsonify({'success': False, 'message': '用户名长度3-20个字符'}), 400
        if not password or len(password) < 6:
            return jsonify({'success': False, 'message': '密码至少6个字符'}), 400

        # 密码哈希后存储（数据库里永远不存明文密码）
        password_hash = hash_password(password)
        success, message = create_user(username, email, password_hash)

        if success:
            # 自动为新用户创建默认设备并注册到MQTT管理器
            # 这样用户登录后就能直接看到设备，不用手动创建
            user = get_user_by_username(username)
            if user:
                device_id = create_device('水循环监控系统01', user_id=user['id'])
                try:
                    if mqtt_manager is not None:
                        mqtt_manager.add_device(device_id, on_data=on_data)
                except Exception:
                    pass  # MQTT管理器未初始化时不阻塞注册
            return jsonify({'success': True, 'message': message}), 201
        return jsonify({'success': False, 'message': message}), 409

    @app.route('/api/auth/login', methods=['POST'])
    def auth_login():
        """用户登录

        流程：查找用户 → bcrypt验证密码 → 生成JWT双token → 返回
        返回的 access_token 用于API认证（7天有效）
        返回的 refresh_token 用于无感续期（30天有效）
        前端收到token后存入 localStorage，后续请求带 Authorization header
        """
        from models import get_user_by_username

        data = request.get_json(silent=True)
        if not data:
            return jsonify({'success': False, 'message': '缺少请求数据'}), 400

        username = data.get('username', '')
        password = data.get('password', '')

        # 查找用户并验证密码（bcrypt.checkpw 做恒定时间比较，防时序攻击）
        user = get_user_by_username(username)
        if not user or not check_password(password, user['password_hash']):
            return jsonify({'success': False, 'message': '用户名或密码错误'}), 401

        # 生成双token：access_token(短期) + refresh_token(长期)
        tokens = generate_tokens(user['id'], user['username'])
        return jsonify({
            'success': True,
            'message': '登录成功',
            'data': {
                **tokens,
                'user': {
                    'id': user['id'],
                    'username': user['username'],
                    'email': user['email'],
                    'created_at': user['created_at']
                }
            }
        })

    @app.route('/api/auth/me', methods=['GET'])
    @jwt_required
    def auth_me():
        from models import get_user_by_id

        user = get_user_by_id(g.user_id)
        if not user:
            return jsonify({'success': False, 'message': '用户不存在'}), 404

        return jsonify({
            'success': True,
            'data': {
                'id': user['id'],
                'username': user['username'],
                'email': user['email'],
                'created_at': user['created_at']
            }
        })

    @app.route('/api/auth/refresh', methods=['POST'])
    def auth_refresh():
        from models import get_user_by_id

        data = request.get_json(silent=True)
        if not data:
            return jsonify({'success': False, 'message': '缺少请求数据'}), 400

        refresh_token = data.get('refresh_token', '')
        payload = decode_token(refresh_token)

        if not payload or payload.get('type') != 'refresh':
            return jsonify({'success': False, 'message': 'refresh_token无效或已过期'}), 401

        user = get_user_by_id(payload['user_id'])
        if not user:
            return jsonify({'success': False, 'message': '用户不存在'}), 404

        tokens = generate_tokens(user['id'], user['username'])
        return jsonify({
            'success': True,
            'message': 'token已刷新',
            'data': tokens
        })
