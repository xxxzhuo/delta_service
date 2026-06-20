const defaultConfig = {
  serviceHost: "127.0.0.1",
  servicePort: "8080",
  serviceProtocol: "http",
  servicePath: "/",
  filingText: "ICP备案/许可证号：粤ICP备11016955号-5"
};

const config = {
  ...defaultConfig,
  ...(window.DELTAEV_SITE_CONFIG || {})
};

function normalizePath(path) {
  if (!path) {
    return "/";
  }

  return path.startsWith("/") ? path : `/${path}`;
}

function buildServiceUrl() {
  const path = normalizePath(config.servicePath);
  const port = config.servicePort ? `:${config.servicePort}` : "";
  return `${config.serviceProtocol}://${config.serviceHost}${port}${path}`;
}

function setLink(id, href, text) {
  const element = document.getElementById(id);
  if (element) {
    element.href = href;
    if (text) {
      element.textContent = text;
    }
  }
}

function setText(id, value) {
  const element = document.getElementById(id);
  if (element) {
    element.textContent = value;
  }
}

setLink("gateway-link", buildServiceUrl(), "进入业务入口");
setText("filing-text", config.filingText);
