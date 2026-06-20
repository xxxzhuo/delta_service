# DELTA EV 主站基础版

这是一个用于承接 DELTA EV 品牌形象与现有子网站入口的基础主站项目。

## 本地预览

在项目目录执行：

```bash
npm start
```

默认预览地址：

```text
http://127.0.0.1:4173
```

## 前端可配置项

前端配置文件位于 [site.config.js](./site.config.js)。

可调整字段如下：

- `primaryDomain`：主站展示域名
- `linkedDomain`：关联域名
- `serviceHost`：跳转服务主机
- `servicePort`：跳转服务端口
- `serviceProtocol`：跳转服务协议
- `servicePath`：跳转服务路径
- `brandName`：品牌名称
- `brandTagline`：品牌副标题
- `filingText`：备案信息文案

## 接入说明

- 首页主按钮“进入业务入口”会根据 `site.config.js` 中的服务配置生成跳转地址。
- 当后端跳转服务迁移时，只需要修改 `serviceHost`、`servicePort`、`serviceProtocol` 与 `servicePath`。
- 当主站域名或关联域名变化时，只需要修改 `primaryDomain` 与 `linkedDomain`。
- 页面底部当前展示 `deltaev.cn` 以及备案信息 `ICP备案/许可证号：粤ICP备11016955号-5`。

## 当前项目文件

- [index.html](./index.html)：页面结构
- [styles.css](./styles.css)：视觉样式
- [app.js](./app.js)：前端配置注入
- [site.config.js](./site.config.js)：站点配置
- [server.mjs](./server.mjs)：本地静态预览服务
