/**
 * config.js — 前端全局配置
 * 后端地址默认取当前页面 origin，App 内会通过 WebView 注入实际后端地址。
 */
window.APP_CONFIG = {
    defaultBaseUrl: window.location.origin,
    loginUrl: '/login'
};
