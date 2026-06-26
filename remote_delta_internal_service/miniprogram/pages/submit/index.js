// Submission page for the customer-facing mini program.
// The form intentionally mirrors the backend schema so future file uploads or
// richer fields can be added without rewriting the submission flow.
const api = require('../../services/api.js');
const runtimeConfig = require('../../utils/runtime-config.js');

const FIELD_RULES = {
  customer_name: {
    label: '客户姓名',
    required: true,
  },
  customer_phone: {
    label: '联系电话',
    required: true,
  },
  location: {
    label: '报修地点',
    required: true,
  },
  problem_type: {
    label: '问题类型',
    required: true,
    maxLength: 128,
  },
  problem_desc: {
    label: '问题描述',
    required: true,
  },
};

Page({
  data: {
    customerWebUrl: '',
    vehiclePlateRequired: false,
    submitting: false,
    uploading: false,
    fieldErrors: {},
    fieldHints: {
      problem_type: '最多 128 字',
      problem_desc: '当前暂不限制字数，建议先描述关键现象',
    },
    form: {
      customer_name: '',
      customer_phone: '',
      vehicle_plate: '',
      service_suspension: false,
      location: '',
      problem_type: '',
      problem_desc: '',
      attachments: [],
    },
  },

  onLoad() {
    const deltaProcessor = runtimeConfig.deltaProcessor || {};
    this.setData({
      vehiclePlateRequired: Boolean(deltaProcessor.enabled && deltaProcessor.requireVehiclePlate),
    });
    const base = (runtimeConfig.customerBaseUrl || '').replace(/\/$/, '');
    if (base && base !== '__RENDER_REQUIRED__') {
      this.setData({ customerWebUrl: `${base}/submit/` });
    }
  },

  _validateField(field, rawValue) {
    const rule = FIELD_RULES[field];
    if (!rule) {
      return '';
    }
    const value = String(rawValue || '');
    const trimmed = value.trim();
    if (rule.required && !trimmed) {
      return `请填写${rule.label}`;
    }
    if (rule.maxLength && value.length > rule.maxLength) {
      return `${rule.label}最多 ${rule.maxLength} 字，当前已填写 ${value.length} 字，请修改后再提交`;
    }
    return '';
  },

  _validateForm(form) {
    const fieldErrors = {};
    Object.keys(FIELD_RULES).forEach((field) => {
      const error = this._validateField(field, form[field]);
      if (error) {
        fieldErrors[field] = error;
      }
    });
    // Delta mode cannot process a request without a vehicle master-table key.
    // Keep this client-side check aligned with the backend runtime flag while
    // still letting mock mode accept non-vehicle requests.
    if (this.data.vehiclePlateRequired && !String(form.vehicle_plate || '').trim()) {
      fieldErrors.vehicle_plate = '请填写车牌号';
    }
    return fieldErrors;
  },

  _showValidationMessage(message) {
    wx.showModal({
      title: '请修改后再提交',
      content: message,
      showCancel: false,
      confirmText: '我知道了',
    });
  },

  onInput(event) {
    const field = event.currentTarget.dataset.field;
    const nextForm = {
      ...this.data.form,
      [field]: event.detail.value,
    };
    const nextErrors = {
      ...this.data.fieldErrors,
      [field]: this._validateField(field, event.detail.value),
    };
    this.setData({
      form: nextForm,
      fieldErrors: nextErrors,
    });
  },

  onServiceSuspensionChange(event) {
    this.setData({
      form: {
        ...this.data.form,
        service_suspension: Boolean(event.detail.value),
      },
    });
  },

  async chooseAttachment() {
    try {
      const chooser = await new Promise((resolve, reject) => {
        wx.chooseMessageFile({
          count: 3,
          type: 'file',
          success: resolve,
          fail: reject,
        });
      });
      const files = chooser.tempFiles || [];
      if (!files.length) {
        return;
      }
      this.setData({ uploading: true });
      const uploaded = [...this.data.form.attachments];
      // Upload files one by one so users get deterministic feedback and the
      // request payload remains a simple URL list.
      for (const item of files) {
        const result = await api.uploadAttachment(item.path);
        uploaded.push(result.url);
      }
      this.setData({
        form: {
          ...this.data.form,
          attachments: uploaded,
        },
      });
      wx.showToast({ title: '附件上传成功', icon: 'success' });
    } catch (error) {
      wx.showToast({ title: error.message || '附件上传失败', icon: 'none' });
    } finally {
      this.setData({ uploading: false });
    }
  },

  removeAttachment(event) {
    const index = Number(event.currentTarget.dataset.index);
    const attachments = [...this.data.form.attachments];
    attachments.splice(index, 1);
    this.setData({
      form: {
        ...this.data.form,
        attachments,
      },
    });
  },

  async submitForm() {
    const payload = this.data.form;
    if (this.data.uploading) {
      wx.showToast({ title: '附件上传中，请稍后', icon: 'none' });
      return;
    }
    // Keep the validator table-driven so later field checks can be expanded
    // without rewriting the submit flow.
    const fieldErrors = this._validateForm(payload);
    if (Object.keys(fieldErrors).length > 0) {
      this.setData({ fieldErrors });
      const firstError = fieldErrors.problem_type
        || fieldErrors.customer_name
        || fieldErrors.customer_phone
        || fieldErrors.vehicle_plate
        || fieldErrors.location
        || fieldErrors.problem_desc
        || '请检查填写内容';
      this._showValidationMessage(firstError);
      return;
    }
    this.setData({ submitting: true });
    try {
      const result = await api.createRepairRequest(payload);
      getApp().globalData.lastRequestNo = result.request_no;
      getApp().globalData.lastPhone = payload.customer_phone;
      wx.navigateTo({ url: `/pages/success/index?requestNo=${result.request_no}` });
    } catch (error) {
      wx.showToast({ title: error.message || '提交失败', icon: 'none' });
    } finally {
      this.setData({ submitting: false });
    }
  },

  goToMyRequests() {
    wx.navigateTo({ url: '/pages/my-requests/index' });
  },

  goToInternalEntry() {
    wx.navigateTo({ url: '/pages/internal-entry/index' });
  },

  goToCustomerWeb() {
    const target = this.data.customerWebUrl;
    if (!target) {
      wx.showToast({ title: '请先执行 render 生成配置', icon: 'none' });
      return;
    }
    wx.navigateTo({
      url: `/pages/internal-webview/index?title=${encodeURIComponent('客户网页')}&target=${encodeURIComponent(target)}`,
    });
  },
});
