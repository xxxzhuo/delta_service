/**
 * Browser submit page — same payload contract as `miniprogram/pages/submit`.
 *
 * Runtime config controls whether the real Delta processor is enabled. In that
 * mode the vehicle plate becomes a required customer field because Delta starts
 * matching from the vehicle master table.
 */
(function () {
  const FIELD_RULES = {
    customer_name: { label: '客户姓名', required: false },
    customer_phone: { label: '联系电话', required: false },
    location: { label: '报修地点', required: false },
    problem_type: { label: '问题类型', required: false, maxLength: 128 },
    problem_desc: { label: '问题描述', required: true },
  };

  const state = {
    attachments: [],
    uploading: false,
    submitting: false,
    runtimeConfig: null,
    vehicleLookupTimer: null,
  };

  const els = {
    form: document.getElementById('submit-form'),
    problemType: document.getElementById('problem_type'),
    problemTypeHint: document.getElementById('problem-type-hint'),
    problemTypeError: document.getElementById('problem_type-error'),
    vehiclePlate: document.getElementById('vehicle_plate'),
    vehiclePlateLabel: document.getElementById('vehicle-plate-label'),
    vehicleLookupHint: document.getElementById('vehicle-lookup-hint'),
    customerName: document.getElementById('customer_name'),
    location: document.getElementById('location'),
    attachmentInput: document.getElementById('attachment-input'),
    attachmentList: document.getElementById('attachment-list'),
    submitBtn: document.getElementById('submit-btn'),
    runtimeHint: document.getElementById('runtime-hint'),
  };

  function validateField(name, value) {
    const rule = FIELD_RULES[name];
    if (!rule) {
      return '';
    }
    const trimmed = String(value || '').trim();
    if (rule.required && !trimmed) {
      return `${rule.label}不能为空`;
    }
    if (rule.maxLength && trimmed.length > rule.maxLength) {
      return `${rule.label}不能超过 ${rule.maxLength} 字`;
    }
    return '';
  }

  function isVehiclePlateRequired() {
    const deltaProcessor = state.runtimeConfig?.deltaProcessor || {};
    return Boolean(deltaProcessor.enabled && deltaProcessor.requireVehiclePlate);
  }

  function collectPayload() {
    const formData = new FormData(els.form);
    return {
      customer_name: String(formData.get('customer_name') || '').trim(),
      customer_phone: String(formData.get('customer_phone') || '').trim(),
      vehicle_plate: String(formData.get('vehicle_plate') || '').trim(),
      service_suspension: formData.get('service_suspension') === 'on',
      location: String(formData.get('location') || '').trim(),
      problem_type: String(formData.get('problem_type') || '').trim(),
      problem_desc: String(formData.get('problem_desc') || '').trim(),
      attachments: [...state.attachments],
    };
  }

  function validatePayload(payload) {
    for (const key of Object.keys(FIELD_RULES)) {
      const message = validateField(key, payload[key]);
      if (message) {
        return message;
      }
    }
    if (isVehiclePlateRequired() && !String(payload.vehicle_plate || '').trim()) {
      return 'Delta 处理模式下车牌号不能为空';
    }
    return '';
  }

  function renderRuntimeValidation(config) {
    state.runtimeConfig = config;
    const required = isVehiclePlateRequired();
    els.vehiclePlate.required = required;
    els.vehiclePlateLabel.textContent = required ? '车牌号（必填）' : '车牌号（可选）';
    els.vehiclePlate.placeholder = required ? '请输入车牌号' : '如无车辆可不填';
  }

  function setVehicleLookupHint(message, tone = '') {
    if (!els.vehicleLookupHint) {
      return;
    }
    els.vehicleLookupHint.textContent = message || '';
    els.vehicleLookupHint.classList.toggle('hidden', !message);
    els.vehicleLookupHint.dataset.tone = tone;
  }

  function applyVehicleSnapshot(snapshot) {
    const vehicle = snapshot?.vehicle || {};
    const customer = snapshot?.customer || {};
    const customerName = customer.mine_name || customer.customer_name || '';
    const location = customer.location || customer.mine_name || customer.customer_name || '';
    if (customerName && !els.customerName.value.trim()) {
      els.customerName.value = customerName;
    }
    if (location && !els.location.value.trim()) {
      els.location.value = location;
    }
    const parts = [
      vehicle.vehicle_plate ? `车牌：${vehicle.vehicle_plate}` : '',
      vehicle.vin ? `车架号：${vehicle.vin}` : '',
      vehicle.car_type ? `车型：${vehicle.car_type}` : '',
      customerName ? `矿点：${customerName}` : '',
    ].filter(Boolean);
    setVehicleLookupHint(parts.length ? `已识别车辆档案：${parts.join('；')}` : '已识别车辆档案', 'success');
  }

  async function lookupVehicleByPlate() {
    const plate = els.vehiclePlate.value.trim();
    if (!plate) {
      setVehicleLookupHint('');
      return;
    }
    setVehicleLookupHint('正在识别车辆档案...', 'loading');
    try {
      const snapshot = await CustomerApi.lookupVehicle(plate);
      applyVehicleSnapshot(snapshot);
    } catch (error) {
      setVehicleLookupHint(error.message || '未找到车辆档案，请核对车牌号', 'warning');
    }
  }

  function onVehiclePlateInput() {
    window.clearTimeout(state.vehicleLookupTimer);
    state.vehicleLookupTimer = window.setTimeout(lookupVehicleByPlate, 500);
  }

  function renderAttachments() {
    els.attachmentList.innerHTML = state.attachments
      .map(
        (url, index) => `
        <div class="attachment-item">
          <span>${url}</span>
          <button type="button" class="secondary" data-index="${index}">移除</button>
        </div>`,
      )
      .join('');
    els.attachmentList.querySelectorAll('button').forEach((button) => {
      button.addEventListener('click', () => {
        const index = Number(button.dataset.index);
        state.attachments.splice(index, 1);
        renderAttachments();
      });
    });
  }

  async function onAttachmentSelected(event) {
    const files = Array.from(event.target.files || []);
    if (!files.length) {
      return;
    }
    state.uploading = true;
    els.submitBtn.disabled = true;
    try {
      for (const file of files) {
        const result = await CustomerApi.uploadAttachment(file);
        state.attachments.push(result.url);
      }
      renderAttachments();
    } catch (error) {
      window.alert(error.message || '附件上传失败');
    } finally {
      state.uploading = false;
      els.submitBtn.disabled = false;
      event.target.value = '';
    }
  }

  async function onSubmit(event) {
    event.preventDefault();
    if (state.uploading) {
      window.alert('附件上传中，请稍后');
      return;
    }
    const payload = collectPayload();
    const error = validatePayload(payload);
    if (error) {
      window.alert(error);
      return;
    }
    state.submitting = true;
    els.submitBtn.disabled = true;
    try {
      const result = await CustomerApi.createRepairRequest(payload);
      sessionStorage.setItem('repair-mvp-last-phone', payload.customer_phone);
      window.location.href = `../success/?requestNo=${encodeURIComponent(result.request_no)}&phone=${encodeURIComponent(payload.customer_phone)}`;
    } catch (submitError) {
      window.alert(submitError.message || '提交失败');
    } finally {
      state.submitting = false;
      els.submitBtn.disabled = false;
    }
  }

  function onProblemTypeInput() {
    const length = els.problemType.value.length;
    els.problemTypeHint.textContent = `${length} / 128`;
    const message = validateField('problem_type', els.problemType.value);
    els.problemTypeError.textContent = message;
    els.problemTypeError.classList.toggle('hidden', !message);
    els.problemType.classList.toggle('input-error', Boolean(message));
  }

  async function init() {
    els.form.addEventListener('submit', onSubmit);
    els.attachmentInput.addEventListener('change', onAttachmentSelected);
    els.problemType.addEventListener('input', onProblemTypeInput);
    els.vehiclePlate.addEventListener('input', onVehiclePlateInput);
    els.vehiclePlate.addEventListener('blur', lookupVehicleByPlate);
    onProblemTypeInput();
    try {
      const config = await CustomerApi.loadRuntimeConfig();
      renderRuntimeValidation(config);
      els.runtimeHint.textContent = '网页客户入口，已连接统一服务接口';
    } catch (error) {
      els.runtimeHint.textContent = error.message;
    }
  }

  init();
})();
