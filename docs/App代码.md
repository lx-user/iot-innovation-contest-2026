# 水循环监控系统 — 手机 App 代码

> Expo React Native WebView 壳，内嵌 Web 前端。

> 本文件由 `完整项目代码汇总.md` 拆出：§九 手机 App。

> ## ⚠️ 本快照已过期（2026-09-17 标注）—— 以磁盘源码为准
> 真源：`app(webview)/App.tsx`（以及 `app.json` / `eas.json` / `package.json`）。
> 本文档是较早时间点的摘录，可能缺少后加的改动（例如地址栏、返回键处理、
> `AsyncStorage` 键名 `webview_server_url` 等相关细节）。
> 改 App 直接看源码；本文档仅作对照。
> 另注：**改 `App.tsx` 必须重新打包 APK**（WebView 壳本身变了），
> 只改后端页面 / `app.js` 则**不用**重打包。

---

## 九、手机 App（Expo React Native WebView）

### App.tsx
```typescript
import React, { useEffect, useRef, useState } from 'react';
import {
  View, Text, TouchableOpacity, TextInput, Modal, Alert,
  StyleSheet, BackHandler,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { StatusBar } from 'expo-status-bar';
import { WebView } from 'react-native-webview';
import AsyncStorage from '@react-native-async-storage/async-storage';

// ★ 默认服务器地址（后端网页，端口 8080）
  const DEFAULT_URL = 'http://192.168.137.1:8080';
const STORE_KEY = 'webview_server_url';

export default function App() {
  const webviewRef = useRef<WebView>(null);
  const canGoBackRef = useRef(false);

  const [url, setUrl] = useState(DEFAULT_URL);
  const [ready, setReady] = useState(false);
  const [showSetting, setShowSetting] = useState(false);
  const [inputUrl, setInputUrl] = useState(DEFAULT_URL);

  // 启动时读取上次保存的服务器地址
  useEffect(() => {
    AsyncStorage.getItem(STORE_KEY).then((saved) => {
      if (saved) { setUrl(saved); setInputUrl(saved); }
      setReady(true);
    });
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

  const saveSetting = () => {
    const u = inputUrl.trim();
    if (!/^https?:\/\//i.test(u)) {
      Alert.alert('地址格式错误', '请以 http:// 或 https:// 开头');
      return;
    }
    setUrl(u);
    AsyncStorage.setItem(STORE_KEY, u);
    setShowSetting(false);
  };

  if (!ready) return <View style={styles.center}><Text style={styles.tip}>加载中…</Text></View>;

  return (
    <SafeAreaView style={styles.container} edges={['top']}>
      <StatusBar style="light" />

      <View style={styles.toolbar}>
        <TouchableOpacity style={styles.btn} onPress={() => webviewRef.current?.reload()}>
          <Text style={styles.btnText}>🔄 刷新</Text>
        </TouchableOpacity>
        <Text style={styles.url} numberOfLines={1}>{url}</Text>
        <TouchableOpacity style={styles.btn} onPress={() => setShowSetting(true)}>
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
        renderLoading={() => <View style={styles.center}><Text style={styles.tip}>页面加载中…</Text></View>}
        onNavigationStateChange={(nav) => { canGoBackRef.current = nav.canGoBack; }}
      />

      <Modal visible={showSetting} transparent animationType="fade">
        <View style={styles.mask}>
          <View style={styles.modal}>
            <Text style={styles.modalTitle}>服务器地址</Text>
            <TextInput
              style={styles.input}
              value={inputUrl}
              onChangeText={setInputUrl}
              autoCapitalize="none"
              autoCorrect={false}
              keyboardType="url"
              placeholder="http://192.168.137.1:8080"
            />
            <View style={styles.row}>
              <TouchableOpacity style={[styles.btn, styles.btnGhost]} onPress={() => setShowSetting(false)}>
                <Text style={styles.btnText}>取消</Text>
              </TouchableOpacity>
              <TouchableOpacity style={styles.btn} onPress={saveSetting}>
                <Text style={styles.btnText}>保存</Text>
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
  center: { flex: 1, alignItems: 'center', justifyContent: 'center' },
  tip: { color: '#888', fontSize: 15 },
  toolbar: {
    flexDirection: 'row', alignItems: 'center',
    backgroundColor: '#007AFF', paddingHorizontal: 10, paddingVertical: 8,
  },
  btn: {
    backgroundColor: 'rgba(255,255,255,0.2)', borderRadius: 6,
    paddingHorizontal: 12, paddingVertical: 6,
  },
  btnGhost: { backgroundColor: 'rgba(0,0,0,0.08)' },
  btnText: { color: '#fff', fontSize: 14, fontWeight: '600' },
  url: { flex: 1, color: '#fff', fontSize: 12, marginHorizontal: 8, textAlign: 'center' },
  webview: { flex: 1 },
  mask: { flex: 1, backgroundColor: 'rgba(0,0,0,0.4)', alignItems: 'center', justifyContent: 'center', padding: 24 },
  modal: { width: '100%', backgroundColor: '#fff', borderRadius: 12, padding: 20 },
  modalTitle: { fontSize: 16, fontWeight: '700', marginBottom: 12 },
  input: { borderWidth: 1, borderColor: '#ddd', borderRadius: 8, paddingHorizontal: 12, paddingVertical: 10, fontSize: 15, marginBottom: 16 },
  row: { flexDirection: 'row', justifyContent: 'flex-end', gap: 12 },
});
```

### app.json
```json
{
  "expo": {
    "name": "水循环监控系统",
    "slug": "water-monitor-app",
    "version": "1.0.0",
    "orientation": "portrait",
    "icon": "./assets/icon.png",
    "userInterfaceStyle": "light",
    "splash": {
      "backgroundColor": "#007AFF"
    },
    "assetBundlePatterns": [
      "**/*"
    ],
    "ios": {
      "supportsTablet": true,
      "bundleIdentifier": "com.watermonitor.app"
    },
    "android": {
      "adaptiveIcon": {
        "backgroundColor": "#007AFF"
      },
      "package": "com.watermonitor.app",
      "ndkVersion": "26.1.10909125",
      "usesCleartextTraffic": true,
      "newArchEnabled": false
    },
    "plugins": [
      "expo-secure-store",
      "expo-asset",
      "expo-font",
      "./plugins/withCleartextTraffic"
    ],
    "extra": {
      "eas": {
        "projectId": "5f89a0cf-9b53-4a20-940c-8e5f70f4adb3"
      }
    },
    "owner": "lx92"
  }
}
```

### package.json
```json
{
  "name": "water-monitor-app",
  "version": "1.0.0",
  "main": "expo/AppEntry.js",
  "scripts": {
    "start": "expo start",
    "android": "expo run:android",
    "ios": "expo run:ios",
    "web": "expo start --web"
  },
  "dependencies": {
    "@expo/vector-icons": "~14.0.4",
    "@react-native-async-storage/async-storage": "1.23.1",
    "@react-navigation/native": "^7.0.0",
    "@react-navigation/native-stack": "^7.18.3",
    "@react-navigation/stack": "^7.0.0",
    "axios": "^1.7.0",
    "buffer": "^6.0.3",
    "expo": "~52.0.0",
    "expo-asset": "~11.0.5",
    "expo-file-system": "~18.0.12",
    "expo-font": "~13.0.4",
    "expo-modules-core": "~2.2.3",
    "expo-secure-store": "~14.0.1",
    "expo-sharing": "~13.0.1",
    "expo-status-bar": "~2.0.1",
    "react": "18.3.1",
    "react-native": "0.76.9",
    "react-native-chart-kit": "^6.12.0",
    "react-native-gesture-handler": "~2.20.2",
    "react-native-reanimated": "~3.16.1",
    "react-native-safe-area-context": "4.12.0",
    "react-native-screens": "~4.4.0",
    "react-native-svg": "15.8.0",
    "react-native-webview": "13.12.5",
    "socket.io-client": "^4.7.0",
    "zustand": "^4.5.0"
  },
  "devDependencies": {
    "@babel/core": "^7.25.0",
    "@types/react": "~18.3.0",
    "typescript": "^5.3.0"
  },
  "private": true
}
```

### babel.config.js
```javascript
module.exports = function (api) {
  api.cache(true);
  return {
    presets: ['babel-preset-expo'],
    plugins: ['react-native-reanimated/plugin'],
  };
};
```

### eas.json
```json
{
  "cli": {
    "version": ">= 5.0.0"
  },
  "build": {
    "preview": {
      "android": {
        "buildType": "apk"
      },
      "distribution": "internal"
    },
    "production": {
      "android": {
        "buildType": "apk"
      }
    }
  }
}
```

### tsconfig.json
```json
{
  "extends": "expo/tsconfig.base",
  "compilerOptions": {
    "strict": true,
    "baseUrl": ".",
    "paths": {
      "@/*": ["src/*"]
    }
  }
}
```

### plugins/withCleartextTraffic.js
```javascript
const { withAndroidManifest } = require('expo/config-plugins');

module.exports = function withCleartextTraffic(config) {
  return withAndroidManifest(config, (config) => {
    const mainApplication = config.modResults.manifest.application?.[0];
    if (mainApplication) {
      mainApplication.$['android:usesCleartextTraffic'] = 'true';
    }
    return config;
  });
};
```



---

