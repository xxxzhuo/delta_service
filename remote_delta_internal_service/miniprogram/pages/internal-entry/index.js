// Internal-entry launcher for dispatchers/admins/engineers using the existing
// web portals. The URLs come from rendered runtime config so each machine can
// point to its own deployment without editing code.
const runtimeConfig = require('../../utils/runtime-config.js');

function ensureUrl(url) {
  if (!url || url === '__RENDER_REQUIRED__') {
    throw new Error('缺少内部入口配置，请先执行 `bash deploy/render.sh` 或 `bash deploy/start.sh`。');
  }
  return url;
}

Page({
  data: {
    opsBaseUrl: '',
    adminBaseUrl: '',
    engineerBaseUrl: '',
  },

  onLoad() {
    try {
      const publicOrigin = ensureUrl(runtimeConfig.publicOrigin);
      this.setData({
        opsBaseUrl: ensureUrl(runtimeConfig.opsBaseUrl || `${publicOrigin}/ops`),
        adminBaseUrl: ensureUrl(runtimeConfig.adminBaseUrl || `${publicOrigin}/admin`),
        engineerBaseUrl: ensureUrl(runtimeConfig.engineerBaseUrl || `${publicOrigin}/engineer`),
      });
    } catch (error) {
      wx.showModal({
        title: '运行时配置缺失',
        content: error.message,
        showCancel: false,
      });
    }
  },

  openDispatcher() {
    wx.navigateTo({
      url: `/pages/internal-webview/index?title=${encodeURIComponent('调度台')}&target=${encodeURIComponent(this.data.opsBaseUrl)}`,
    });
  },

  openAdmin() {
    wx.navigateTo({
      url: `/pages/internal-webview/index?title=${encodeURIComponent('管理台')}&target=${encodeURIComponent(this.data.adminBaseUrl)}`,
    });
  },

  openEngineer() {
    wx.navigateTo({
      url: `/pages/internal-webview/index?title=${encodeURIComponent('工程师端')}&target=${encodeURIComponent(this.data.engineerBaseUrl)}`,
    });
  },
});
