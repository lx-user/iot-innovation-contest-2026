import React, { useEffect, useRef, useState, useCallback } from 'react';
import {
  View, Text, TouchableOpacity, TextInput, Modal, Alert,
  StyleSheet, BackHandler, Keyboard, TouchableWithoutFeedback,
  ActivityIndicator,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { StatusBar } from 'expo-status-bar';
import { WebView } from 'react-native-webview';
import AsyncStorage from '@react-native-async-storage/async-storage';

// ★ 默认服务器地址（后端网页，端口 8080）
const DEFAULT_URL = 'http://192.168.137.1:8080';
const STORE_KEY = 'webview_server_url';

/**
 * 规范化用户输入的地址：
 *   - 省略协议时自动补 http://（现场手输 IP 时最常忘的就是这个）
 *   - 去掉结尾多余的 /
 * 返回 null 表示格式非法。
 */
function normalizeUrl(raw: string): string | null {
  const t = (raw || '').trim();
  if (!t) return null;
  let u = /^https?:\/\//i.test(t) ? t : `http://${t}`;
  u = u.replace(/\/+$/, '');
  if (!/^https?:\/\/[^\s]+$/i.test(u)) return null;
  return u;
}

export default function App() {
  const webviewRef = useRef<WebView>(null);
  const canGoBackRef = useRef(false);

  const [url, setUrl] = useState(DEFAULT_URL);
  const [ready, setReady] = useState(false);
  const [showSetting, setShowSetting] = useState(false);
  const [inputUrl, setInputUrl] = useState(DEFAULT_URL);

  // 启动时读取上次保存的服务器地址（读失败也必须能进主界面，否则会永远卡在"加载中"）
  useEffect(() => {
    let alive = true;
    AsyncStorage.getItem(STORE_KEY)
      .then((saved) => {
        if (!alive) return;
        const n = saved ? normalizeUrl(saved) : null;
        if (n) {
          setUrl(n);
          setInputUrl(n);
        }
      })
      .catch(() => {})
      .finally(() => {
        if (alive) setReady(true);
      });
    return () => {
      alive = false;
    };
  }, []);

  // Android 物理返回键：优先回退网页
  useEffect(() => {
    const sub = BackHandler.addEventListener('hardwareBackPress', () => {
      if (canGoBackRef.current && webviewRef.current) {
        webviewRef.current.goBack();
        return true;
      }
      return false;
    });
    return () => sub.remove();
  }, []);

  // 打开设置：把输入框重置为"当前生效地址"，避免残留上次没保存的内容
  const openSetting = useCallback(() => {
    setInputUrl(url);
    setShowSetting(true);
  }, [url]);

  const closeSetting = useCallback(() => {
    Keyboard.dismiss();
    setShowSetting(false);
  }, []);

  // 保存。即使地址没变也刷新一次，让"保存"有明确反馈
  const saveSetting = useCallback(() => {
    const n = normalizeUrl(inputUrl);
    if (!n) {
      Alert.alert('地址格式错误', '请输入形如 http://192.168.1.101:8080 的地址（http:// 可省略）');
      return;
    }
    Keyboard.dismiss();
    const changed = n !== url;
    setUrl(n);
    setInputUrl(n);
    AsyncStorage.setItem(STORE_KEY, n).catch(() => {});
    setShowSetting(false);
    if (!changed) {
      setTimeout(() => webviewRef.current?.reload(), 150);
    }
  }, [inputUrl, url]);

  if (!ready) {
    return (
      <View style={styles.center}>
        <Text style={styles.tip}>加载中…</Text>
      </View>
    );
  }

  return (
    <SafeAreaView style={styles.container} edges={['top']}>
      <StatusBar style="light" />

      <View style={styles.toolbar}>
        <TouchableOpacity style={styles.btn} onPress={() => webviewRef.current?.reload()}>
          <Text style={styles.btnText}>🔄 刷新</Text>
        </TouchableOpacity>
        <Text style={styles.url} numberOfLines={1}>{url}</Text>
        <TouchableOpacity style={styles.btn} onPress={openSetting}>
          <Text style={styles.btnText}>⚙️ 地址</Text>
        </TouchableOpacity>
      </View>

      <WebView
        ref={webviewRef}
        source={{ uri: url }}
        style={styles.webview}
        javaScriptEnabled
        domStorageEnabled
        allowsInlineMediaPlayback
        mixedContentMode="always"
        setSupportMultipleWindows={false}
        startInLoadingState
        renderLoading={() => (
          <View style={styles.center}>
            <ActivityIndicator size="large" color="#4158d0" />
            <Text style={styles.tip}>页面加载中…</Text>
          </View>
        )}
        renderError={(_domain, _code, description) => (
          <View style={styles.center}>
            <Text style={styles.errTitle}>连不上后端</Text>
            <Text style={styles.errMsg}>{description}</Text>
            <Text style={styles.errHint}>
              逐条检查：{'\n'}
              ① 手机和电脑是不是连的同一个路由器{'\n'}
              ② 右上角「⚙️ 地址」是否和手机 IP 同网段{'\n'}
              ③ 电脑上后端是否已启动（:8080）
            </Text>
            <TouchableOpacity style={styles.retryBtn} onPress={() => webviewRef.current?.reload()}>
              <Text style={styles.retryText}>🔄 重试</Text>
            </TouchableOpacity>
            <TouchableOpacity style={styles.retryBtnGhost} onPress={openSetting}>
              <Text style={styles.retryTextGhost}>⚙️ 修改地址</Text>
            </TouchableOpacity>
          </View>
        )}
        onNavigationStateChange={(nav) => {
          canGoBackRef.current = nav.canGoBack;
        }}
      />

      <Modal
        visible={showSetting}
        transparent
        animationType="fade"
        onRequestClose={closeSetting}
      >
        <View style={styles.mask}>
          {/* 点空白处收键盘 */}
          <TouchableWithoutFeedback onPress={Keyboard.dismiss} accessible={false}>
            <View style={StyleSheet.absoluteFill} />
          </TouchableWithoutFeedback>

          <View style={styles.modal}>
            <Text style={styles.modalTitle}>服务器地址</Text>
            <Text style={styles.modalHint}>形如 http://192.168.1.101:8080（http:// 可省略）</Text>
            <TextInput
              style={styles.input}
              value={inputUrl}
              onChangeText={setInputUrl}
              autoCapitalize="none"
              autoCorrect={false}
              keyboardType="url"
              returnKeyType="done"
              onSubmitEditing={saveSetting}
              placeholder="http://192.168.137.1:8080"
              placeholderTextColor="#aaa"
            />
            <View style={styles.row}>
              <TouchableOpacity
                style={[styles.modalBtn, styles.modalBtnGhost]}
                onPress={closeSetting}
              >
                <Text style={styles.modalBtnGhostText}>取消</Text>
              </TouchableOpacity>
              <TouchableOpacity style={[styles.modalBtn, styles.modalBtnPrimary]} onPress={saveSetting}>
                <Text style={styles.modalBtnPrimaryText}>保存并连接</Text>
              </TouchableOpacity>
            </View>
          </View>
        </View>
      </Modal>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: '#f5f6fa' },
  center: { flex: 1, alignItems: 'center', justifyContent: 'center', paddingHorizontal: 24 },
  tip: { color: '#888', fontSize: 15, marginTop: 10 },

  // 顶部工具栏（蓝底白字）
  toolbar: {
    flexDirection: 'row', alignItems: 'center',
    backgroundColor: '#4158d0', paddingHorizontal: 10, paddingVertical: 8,
  },
  btn: {
    backgroundColor: 'rgba(255,255,255,0.2)', borderRadius: 6,
    paddingHorizontal: 12, paddingVertical: 6, minHeight: 34, justifyContent: 'center',
  },
  btnText: { color: '#fff', fontSize: 14, fontWeight: '600' },
  url: { flex: 1, color: '#fff', fontSize: 12, marginHorizontal: 8, textAlign: 'center' },
  webview: { flex: 1 },

  // 加载失败面板
  errTitle: { color: '#333', fontSize: 17, fontWeight: '700' },
  errMsg: { color: '#d00', fontSize: 13, marginTop: 8, textAlign: 'center' },
  errHint: { color: '#666', fontSize: 13, lineHeight: 22, marginTop: 16, alignSelf: 'stretch' },
  retryBtn: {
    backgroundColor: '#4158d0', borderRadius: 8, paddingHorizontal: 24, paddingVertical: 11,
    marginTop: 24, minWidth: 160, alignItems: 'center',
  },
  retryText: { color: '#fff', fontSize: 15, fontWeight: '600' },
  retryBtnGhost: {
    backgroundColor: '#eef0f5', borderRadius: 8, paddingHorizontal: 24, paddingVertical: 11,
    marginTop: 10, minWidth: 160, alignItems: 'center',
  },
  retryTextGhost: { color: '#333', fontSize: 15, fontWeight: '600' },

  // 地址弹窗。卡片靠上摆，中文输入法（带候选栏/工具条）较高，居中时容易盖住底部按钮
  mask: {
    flex: 1, backgroundColor: 'rgba(0,0,0,0.4)',
    alignItems: 'center', justifyContent: 'flex-start',
    paddingHorizontal: 24, paddingTop: 88,
  },
  modal: { width: '100%', backgroundColor: '#fff', borderRadius: 12, padding: 20 },
  modalTitle: { fontSize: 16, fontWeight: '700', marginBottom: 6, color: '#222' },
  modalHint: { fontSize: 12, color: '#999', marginBottom: 14, lineHeight: 18 },
  input: {
    borderWidth: 1, borderColor: '#ddd', borderRadius: 8,
    paddingHorizontal: 12, paddingVertical: 10, fontSize: 15, marginBottom: 18,
    color: '#222', backgroundColor: '#fafafa',
  },
  row: { flexDirection: 'row', justifyContent: 'flex-end', gap: 12 },
  // ★ 弹窗里必须用白底专用的按钮配色。原来复用工具栏的 btn/btnText（白底 + 白字）导致按钮隐形
  modalBtn: {
    borderRadius: 8, paddingHorizontal: 18, paddingVertical: 11,
    minHeight: 44, minWidth: 96, alignItems: 'center', justifyContent: 'center',
  },
  modalBtnPrimary: { backgroundColor: '#4158d0' },
  modalBtnPrimaryText: { color: '#fff', fontSize: 15, fontWeight: '600' },
  modalBtnGhost: { backgroundColor: '#eef0f5' },
  modalBtnGhostText: { color: '#333', fontSize: 15, fontWeight: '600' },
});
