# 维修请求处理系统 MVP

本仓库包含一个可在当前节点直接启动的维修请求处理系统 MVP，实现了以下闭环：

- 微信小程序提交维修请求
- 后端默认异步生成固定三套 mock 候选方案 `A/B/C`，也可启用真实 `delta_customer_request` 处理器读取 Delta 参考数据生成方案
- 请求进入待审核状态并记录企业微信提醒日志
- 调度员在管理端选择或修改最终方案
- 系统生成工单并再次发送派单提醒
- 管理员查看请求和工单，并可对未完成工单重派发或取消工单
- 微信小程序端提交带附件的请求，并仅按“请求”视角查看待处理、已派发、已完成三态
- 工程师通过独立工程师门户查看自己名下的全部工单，并回写处理中/已完成状态

## 仓库结构

- `backend/`：FastAPI API、SQLite 数据模型、业务服务、Worker
- `ops-web/`：内部处理和管理端页面，以及独立工程师门户，均采用零构建静态页面实现
- `customer-web/`：浏览器客户门户（方案 B），与小程序共用 `server.api_base_path + /mini/*`，路径默认 `/customer`
- 企微通知库 `../wecom-notify`：与本仓库平级的 `../wecom-notify`（独立 Git 仓库）
- 语义/LLM 通用库 `../semantic-kernel-lite`：与本仓库平级的 `../semantic-kernel-lite`（独立 Git 仓库），Delta 方案 1/2/3 通过它接入语义检索和 OpenAI-compatible LLM
- 简道云客户端 `../jdy-client`：与本仓库平级的 `../jdy-client`（独立 Git 仓库），供后续 `reference_data_provider: jiandaoyun` 的同步链路复用

本地 Python 依赖安装顺序：

```bash
pip install -e ../wecom-notify
pip install -e ../semantic-kernel-lite
pip install -e ../jdy-client
pip install -r backend/requirements-base.txt
```

本地如果要直接用 SentenceTransformers/BGE 跑 `local_model` 或
`local_model_llm`，请把第二行改成：

```bash
pip install -e "../semantic-kernel-lite[st]"
```

`backend/requirements.txt` 另含 Git 标签引用，供已推送 GitHub 的环境使用。
Docker 构建从上级 `services/` 目录 COPY 同级 `wecom-notify`、
`semantic-kernel-lite` 和 `jdy-client`（见 `deploy/docker-compose.yml` 与
`backend/Dockerfile`）。Docker 镜像会安装 `semantic-kernel-lite[st]`，因此容器
具备加载本地 SentenceTransformers 模型的 Python 依赖；模型权重本身不会打进镜像，
仍应先下载到 `../semantic-kernel-lite/.local/models/`，再通过 compose volume 挂载
给 Delta 容器读取。
镜像默认先通过 `TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu` 安装
`TORCH_PACKAGE=torch==2.5.1`，再安装 `semantic-kernel-lite[st]`；这是为了让 CPU
云节点避免被 pip 自动解析到会拉取 CUDA 大包的新版 PyTorch。GPU 节点可在
`deploy/.env` 覆盖 `TORCH_PACKAGE` 和 `TORCH_INDEX_URL`，但应和节点 CUDA/驱动环境
一起验证。
- `miniprogram/`：微信小程序代码骨架，可直接导入微信开发者工具
- `deploy/`：统一配置、Docker Compose、Caddy 与启动脚本
- `.plan/`：方案设计、配置模板、部署测试说明
- `tests/`：单元测试与本地集成测试

## 关键实现说明

### 后端与 Worker

`backend/app/main.py` 启动 API，并在启动时自动创建 SQLite 表。

`backend/app/services/request_flow.py` 是业务主线文件，负责：

- 创建维修请求并生成异步任务
- Worker 处理任务并通过 `backend/app/services/plans.py` 选择 mock 或 Delta 方案生成器
- 人工审核转最终方案
- 生成工单、重派发工单与取消工单

默认 `worker.mode: embedded`，API 进程启动后会在后台自动消费
`async_jobs`。因此本地或小规模单服务部署只需要启动 Uvicorn，客户提交后会自动
进入 `PENDING_REVIEW / WAITING_SPARE / FAILED` 等后续状态，不需要手动调用
`/api/internal/worker/run-once`。如果未来需要把任务处理独立扩容，可改为
`worker.mode: external` 并运行 `python -m worker.runner`；测试或排查时可用
`worker.mode: manual` 只保留手动 `run-once` 调试入口。

真实 Delta 模式由 `backend/app/services/delta_processor.py` 和
`backend/app/services/delta_reference_data.py` 承接：前者把内部
`RepairRequest` 映射为 `delta_customer_request.process_customer_request` 的输入，
再把 `completed / human_fallback / waiting_spare / failed` 结果映射回当前审核
流程；后者负责从 `delta_processor.reference_data_dir` 加载 Excel 快照并按配置缓存。
完整处理器结果会写入 `request_processing_results` 表，候选方案仍写入
`request_plans`，所以调度员审核和工单创建链路保持一致。

Delta 历史匹配只使用前端表单中的实际故障描述参与相似度比较；后端为展示保留的
“问题类型 / 问题描述 / 报修地点 / 提交客户”组合文本不会稀释历史检索。物料匹配默认
使用较保守的 `material_match_threshold: 0.6`。低分物料、车型物料表多候选、以及
一料多码缺口都不会直接写入自动工单，而是进入 `human_fallback`；同时 Delta 会写入
`spare_match_review`，展示历史物料名/编码、当前车型物料表命中项、当前编码、候选项
和一料多码状态，交给调度台人工删改或从当前车型物料表补录。
维修历史 Excel 中同一售后申请的空单号续行会继承上一行申请单号，以保留多行历史物料。
历史物料加载会过滤占位符、纯标点和非正数量行，例如 `.` / 空名称 / 数量 0 不会进入
`spare_in_history`。语义检索策略下，低分相似案例可以继续用于审查展示；历史证据会
同时生成 `fault_atoms` 和 `history_case_portfolio`，把案例标记为
`direct_evidence`、`analogical_evidence`、`contextual_evidence`、
`cautionary_evidence` 或 `non_applicable`。左/右、前/后等方向差异不会被简单硬排除：
例如右下摆臂故障可以参考左下摆臂历史案例的维修模式，但该案例会被标记为类比证据，
其方向敏感物料编码不能直接迁移到订单物料。历史案例进入故障分析后，还会经过
`material_relevance` 行级筛选：同一历史单里的每一条配料都会按当前请求的故障部件、
方向、症状和维修动作判断是否相关。LLM 模式下，模型只能从这些历史物料行的 id 中选择，
不能编造物料；未选中的历史物料会保留在 `material_relevance_rows` 供审计，但不会进入
后续当前车型物料匹配。
调度台处理器结果会在候选方案之前展示最多 3 条最相似历史案例，包括申请单号、问题类型
和历史配料，便于调度员审查自动分析依据。

Delta 的 `order.json` 仍按 statement_1 的紧急度规则只选择一套最终方案，但调度台
展示的是 `analysis.proposals` 中所有可供人工审核的不同候选方案。当前支持最低成本、
最快响应，以及在大工派发场景中可能出现的原负责人方案；如果两个方案选中同一个大工，
后端会去重后再分配 A/B/C 方案编号，避免调度员看到重复选项。

`backend/app/services/processing_views.py` 把原始 Delta 处理结果转换为两个稳定
前端契约：内部页面使用 `processing_view` 展示 `order_ready / material_review /
waiting_spare / error` 四类结果和下一步动作；客户网页与小程序只使用
`customer_progress`，因此不会暴露成本、利润、内部错误明细或候选方案。
处理器遇到人工兜底或非致命数据缺口时，会在原始 `processing_result` 中保留
`manual_review_reasons`、`warnings` 和 `quality_warnings`。调度台会把这些内容展示为
“人工确认原因 / 数据质量与兜底警告”，例如本地模型加载失败后的 textual fallback、
报价缺失导致零值成本、仓库距离缺失导致可用库存兜底、大工候选或排班缺失等。人工占位
方案的任务内容也会带上同一组原因，避免调度员只看到笼统的“需要人工确认”。
当开放式故障分析认为结果仍需复核，且历史证据里存在物料但无法形成可下单清单时，
后端不会生成空物料 `completed` 工单，而是返回 `human_fallback` 并给出
`MATERIAL_EVIDENCE_REVIEW_REQUIRED`。`decision_readiness` 只表示故障分析层的
证据充分度，不等同于整单已经具备自动派工/自动下单条件；最终状态仍以
`processor_status` 和 `manual_review_reasons` 为准。
LLM 物料审查层同样只做安全收束：它不能编造或直接写入可下单编码，但如果它对
deterministic matcher 的已匹配候选返回 `needs_review=true` 或低置信度，后端会把该行
降级为 `spare_unknown`，要求调度员确认，避免“已识别风险的候选”继续进入自动工单。

`WAITING_SPARE` 请求支持库存刷新后的重新处理。外部同步流程每天更新
`delta_processor.reference_data_dir` 中的 Excel 快照后，可调用
`POST /api/internal/worker/enqueue-waiting-spare-reprocess` 或执行
`python -m worker.reprocess_waiting_spare --once` 创建 `REPROCESS_WAITING_SPARE`
任务。系统会比较最新处理结果的 `data_snapshot_id` 与当前快照，快照未变化、
已有工单或已有待处理重跑任务时会跳过，避免同一库存快照下重复处理。

`backend/app/services/notifications.py` 负责业务通知编排；正式企微发送委托 **`wecom-notify`** 包（支持 userid / 部门 / 标签 / 应用群聊 / 群机器人 webhook）。`notifications.provider=serverchan|mock` 仍在本模块内，便于手机调试。

`backend/app/services/wecom_callback.py` 与 `backend/app/api/routes_wecom.py` 提供企业微信最小回调实现，专门用于当前 MVP 的企业微信联调阶段：支持后台保存回调 URL 时所需的 `GET` URL 校验，也支持企业微信事件 `POST` 的签名校验、AES 解密与最小 `success` 应答。当前回调实现的目标是打通企业微信应用配置与可信 IP 添加流程，还不承载正式业务事件处理。

### 内部网页门户（调度 / 管理 / 工程师）

同一企业微信 `userid` 可以在配置里绑定**多个角色**（`roles` 列表，或沿用旧写法多条同 `userid` 记录由加载器合并）。浏览器端按门户拆分，避免不同身份共用同一 `localStorage` 令牌：

- `ops-web/dispatcher/` + `ops-web/js/portal-app.js`：调度员门户，路径默认 `server.ops_base_path`（`/ops`）
- `ops-web/admin/` + 同一 `portal-app.js`：管理员门户，路径默认 `server.admin_base_path`（`/admin`），可执行工单重派发与取消
- `ops-web/engineer/`：工程师门户，路径 `server.engineer_base_path`
- `ops-web/index.html`：站点根入口导航（当直接访问静态根路径时）
- `ops-web/styles.css`：共享样式；FastAPI/Caddy 会将各门户路径下的 `styles.css` 映射到该文件

登录时门户会向 `POST /api/auth/login` 传入 `target_role`，与当前页面身份一致。多身份且未指定目标角色时，接口返回 `need_role_selection` 与 `available_roles`，需带 `target_role` 重试或调用 `POST /api/auth/switch-role` 在已持有令牌时切换激活角色。令牌载荷含 `role` 与 `active_role`（值相同），`GET /api/public/runtime-config` 中的 `internalUsers` 使用 `roles` 数组。

`ops-web/engineer/index.html` 与 `ops-web/engineer/app.js` 提供独立工程师门户，只展示当前登录工程师名下的工单。未登录时同样保持为空白登录页，不提前暴露工单统计或筛选信息。

### 客户入口（小程序 + 网页并行）

| 端 | 路径 | 说明 |
|----|------|------|
| 微信小程序（原生） | `miniprogram/pages/submit` 等 | 客户主入口；真机附件、微信能力 |
| 浏览器客户门户 | `server.public_origin + server.customer_base_path`（默认 `/customer`） | `customer-web/` 静态页：提交、查进度、联系客服 |
| 微信内打开网页版 | 提交页「浏览器客户入口」 | 通过 `web-view` 打开 `server.customer_base_path + /submit/`，便于内部代客填写 |

两套客户界面调用同一组 API（`POST server.api_base_path + /mini/requests`、`GET server.api_base_path + /mini/requests?phone=` 等），数据互通。本地无 Caddy 时，Uvicorn 也会在 `server.customer_base_path` 挂载 `customer-web/`。

### 小程序

`miniprogram/pages/submit` 提供客户提交页与真实附件上传入口，并支持可选车牌号和“车辆是否停运”字段。提交表单会在输入区直接显示问题类型和问题描述的字数提示，其中问题类型当前限制为最多 128 字；提交前会先执行前端字段校验，并给出可直接修改的明确提示，便于后续继续扩展到更多字段规则。启用 Delta 模式后，运行时配置会暴露 `deltaProcessor.enabled/requireVehiclePlate`，小程序和浏览器客户入口都会把车牌号改为必填；后端也会执行同样校验，因为真实处理器需要从一车一档开始匹配。客户输入的车牌会在后端统一正则化：去掉空格、点号、连字符、中点等分隔符，字母转大写，例如 `青K.DZ020` 会保存并匹配为 `青KDZ020`。

`miniprogram/pages/my-requests` 提供按手机号查询请求的页面。MVP 暂不接真实微信身份绑定，因此使用手机号作为最小可行查询键。客户详情页优先使用后端 `customer_progress`：未派单时显示“待处理”“备件准备中”或“客服将联系您”等安全文案并给出联系客服入口；已派单后仅显示预期日期和维修工程师；工程师完工后显示“已完成”和完成日期，不暴露内部候选方案、成本利润、错误栈或独立工单界面。

`miniprogram/pages/contact` 是一个极简客服说明页，复用在“待处理”和“已完成”场景中，提醒客户联系客服时携带请求编号和手机号。

`miniprogram/pages/internal-entry` 为内部人员提供三个 `web-view` 入口（调度台、管理台、工程师），地址来自渲染后的 `runtime-config`（含 `adminBaseUrl`）。

## 角色与入口

当前 MVP 使用 `security.internal_users` 中配置的企业微信 `userid` 作为内部身份标识。每个配置行必须提供 `role` **或** `roles`；多条相同 `userid` 会在加载时合并为一人多身份（`name` 与 `password` 必须一致）。

- **管理员**：`server.public_origin + server.admin_base_path`（默认 `/admin`），可查看全部请求与工单，并对未完成工单重派发或取消
- **调度员**：`server.public_origin + server.ops_base_path`（默认 `/ops`），可查看请求和工单，并对待审核请求提交人工决策；自定义方案时使用「日期 + 整点时间窗」选择出工时间，且自定义默认值会跟随当前选中的候选方案同步；在“基于选中方案修改”模式下可删除自动生成物料、调整数量，或从当前车型物料表下拉选择新增物料后填写数量
- **工程师**：`server.public_origin + server.engineer_base_path`，只能查看自己名下的工单，并可更新处理中/已完成状态
- **客户**：微信小程序或浏览器 `server.customer_base_path` 提交与查询（共用 API）；微信内也可用提交页的「浏览器客户入口」`web-view`
- **内部人员快捷入口**：小程序「内部人员入口」页可分别打开调度台、管理台、工程师网页（需在小程序后台配置业务域名）

企业微信 / Server酱 通知链接会附带 `expected_role` 查询参数，用于在打开网页时**强制落到对应门户**（例如审核链接指向调度台、工单链接指向工程师端）。各门户顶栏也提供互相跳转链接；令牌按门户分 `localStorage` 键保存，避免多身份会话互相覆盖。

## 配置方式

配置分为两层，便于换节点且避免把密钥提交到 Git：

| 层级 | 文件 | 内容 |
|------|------|------|
| 结构与内部账号 | `deploy/config/app-config.yaml` | 角色列表、**MVP 本地登录密码**（暂留，后续迁 DB）、mock 方案、路径、接收人 userid 等 |
| Delta 私有密钥 | `deploy/.env`（从 `deploy/.env.example` 复制，已 gitignore） | JWT、微信/企微/Server酱密钥、模型与 LLM 凭证 |

首次部署或换节点：

```bash
cp deploy/.env.example deploy/.env
# 编辑 deploy/.env，至少填写 REPAIR_JWT_SECRET、REPAIR_WECHAT_*，
# 以及当前 provider 所需密钥；内部用户密码仍在 app-config.yaml
```

Docker Compose 的 `api` / `worker` 服务通过 `env_file: ./.env` 注入 Delta 私有变量。统一主页/gateway 部署时，`delta_internal_service/deploy/start.sh` 会自动读取兄弟仓库 `projects/web-design-/.local/.generated/site-env.sh`，把其中的 `DELTAEV_PUBLIC_ORIGIN` / `DELTAEV_GATEWAY_SITE_LABEL` 传给本服务，因此 runtime-config、门户链接和 gateway host 会保持一致。若你跳过启动脚本、直接执行 `docker compose ... up`，则仍需自己显式导出 `DELTAEV_PUBLIC_ORIGIN`（以及需要时的 `DELTAEV_GATEWAY_SITE_LABEL`）；否则容器会回退到 YAML 里的 `server.public_origin`，浏览器页面虽然能打开，但登录、门户切换和通知链接可能跳到错误域名。

`deploy/source-env.sh` 的加载顺序是：

1. 当前 shell 中显式传入的 `DELTAEV_*` / `REPAIR_*`
2. `projects/web-design-/.local/.generated/site-env.sh`（若存在）
3. `deploy/.env`
4. `deploy/config/app-config.yaml`

如果单独测试 Delta 服务，而 `web-design-` 仓库或其生成的 `site-env.sh` 根本不存在，脚本会直接跳过该文件，不会报错，也不会阻止启动；此时 runtime-config 和门户入口会回退到 `deploy/config/app-config.yaml` 中的 `server.public_origin`。因此单独服务测试时，只要把 YAML 里的 `server.public_origin` 配成你当前访问的入口即可。

YAML 仍控制：

- 后端端口与路径
- 通知 provider（`mock` / `serverchan` / `wecom`）
- 企业微信接收人列表（非密钥）
- 默认 mock 方案模板
- Delta 处理器开关、Excel 参考数据目录、匹配阈值和建议生成策略
- 内部用户 **userid、姓名、角色、MVP 登录密码**（密码暂在 YAML，后续改 DB）
- SQLite 数据文件位置

### 主页服务 + 子路径部署

如果公司主页已经由单独轻量服务承载，可以把本服务部署到同一域名下的业务命名空间。
例如主页使用 `https://deltaev.cn/`，维修服务使用 `/custom_request`：

```yaml
server:
  public_origin: "https://deltaev.cn"
  api_base_path: "/custom_request/api"
  ops_base_path: "/custom_request/ops"
  admin_base_path: "/custom_request/admin"
  engineer_base_path: "/custom_request/engineer"
  customer_base_path: "/custom_request/customer"

storage:
  public_upload_path: "/custom_request/public/uploads"
```

这样主页服务只需要把按钮指向：

- `/custom_request/customer/`
- `/custom_request/ops/`
- `/custom_request/admin/`
- `/custom_request/engineer/`

顶层入口需要把 `/custom_request/*` 分流到本服务：Docker 部署推荐由
`projects/web-design-/gateway` 读取本服务容器 labels 自动生成路由；非 Docker
部署也可以用 Caddy/Nginx/Ingress 手动实现同样转发。本仓库自己的 FastAPI
直连挂载、生成的 Caddyfile、小程序 runtime config、通知链接和浏览器静态页面都会读取
同一组 base path。默认配置仍保持 `/api`、`/ops`、`/admin`、`/engineer`、
`/customer`，兼容旧部署。不要用 iframe 嵌入内部页面；直接跳转到对应子路径更利于
登录态、附件上传和企业微信/微信 WebView。

如果主页由平级仓库 `projects/web-design-` 提供，并希望统一暴露
`/customer_request/*`，推荐按下面方式配置：

```yaml
server:
  public_origin: "http://127.0.0.1:4173"   # 本地联调时填主站地址
  api_base_path: "/customer_request/api"
  ops_base_path: "/customer_request/ops"
  admin_base_path: "/customer_request/admin"
  engineer_base_path: "/customer_request/engineer"
  customer_base_path: "/customer_request/customer"

storage:
  public_upload_path: "/customer_request/public/uploads"
```

在这套模式下：

- `web-design-` 负责首页和通用 `gateway/` runtime
- `/customer_request/*` 由 Delta 容器自己的 Docker labels 注册到通用 gateway
- `delta_internal_service` 只监听自己的后端端口，例如容器内 `18080`
- Delta 返回给浏览器的 runtime-config、门户入口、通知链接和附件 URL 都会统一指向主站域名

到了云节点部署时，只需要把 `server.public_origin` 改成真实主站域名，例如
`https://www.deltaev.cn`；其余 `/customer_request/*` 路径可以保持不变。

### Delta 处理器模式

默认配置保持 `delta_processor.enabled: false` 与 `mode: "mock"`，不需要任何
Excel 文件。要启用真实处理器：

1. 把一车一档、一矿一档、物料、库存、报价、历史记录、距离等 Excel 快照放入
   `delta_processor.reference_data_dir`。当前 Docker 部署已把宿主机目录
   `delta_internal_service/.local/delta-reference/` 挂载到容器内的
   `/data/delta-reference`，因此上传文件时请直接放到仓库下的
   `.local/delta-reference/`，不需要再执行 `docker cp`。
2. 将 `deploy/config/app-config.yaml` 中的 `delta_processor.enabled` 改为 `true`，
   `mode` 改为 `"delta"`，`reference_data_provider` 保持 `"excel"`。
3. 重启 API 与 worker。`api` 和 `worker` 容器都会把同一个宿主机目录
   `delta_internal_service/.local/delta-reference/` 挂载到各自容器内的
   `/data/delta-reference`，因此两边读取的是同一份 Excel 快照；更新文件后无需
   `docker cp`，只需在宿主机目录替换文件并重启服务即可。

第一阶段不直接自动派单。Delta 结果在接口中同时保留原始 `processing_result`
和结构化展示字段：

| Delta 状态 | 请求流转 | Ops 展示 | 客户展示 |
|------------|----------|----------|----------|
| `completed` | 写入候选方案并进入 `PENDING_REVIEW` | `processing_view.display_kind = order_ready`，展示故障、备件、仓库、候选方案 | `customer_progress.status_text = 待处理` |
| `human_fallback` | 不生成伪 `order.json`，进入 `PENDING_REVIEW` 并提供人工方案 | `material_review`，展示未知物料、物料匹配明细、人工确认原因、质量警告和人工补录动作 | `待处理，客服将联系您` |
| `waiting_spare` | 不生成方案或工单，置为 `WAITING_SPARE` | `waiting_spare`，展示缺货原因、人工确认原因、快照和手动重跑动作 | `备件准备中` |
| `failed` | 若错误标记 `requires_human_review=true`，生成人工占位方案并进入 `PENDING_REVIEW`；否则按 retry 策略最终置为 `FAILED` | `error`，展示错误码、阶段、可重试/需人工标记、错误详情和质量警告 | `客服将联系您` |

库存刷新重跑建议由外部定时器在每天中午调用
`POST /api/internal/worker/enqueue-waiting-spare-reprocess`，随后由常规 worker
消费新建的 `REPROCESS_WAITING_SPARE` 任务。新结果会追加到
`processing_history`，不会覆盖旧结果。

调度台自定义审核的物料编辑器通过
`GET server.api_base_path + /ops/requests/{request_id}/material-options` 加载选中请求车牌对应的车型物料表。
该接口读取当前 Delta 参考数据快照中的一车一档和物料 Excel，因此调度员新增物料时
看到的下拉选项与处理器自动匹配使用同一份数据；如果车牌或车型物料表缺失，页面会保留
原候选方案物料并显示加载失败提示，接口会返回可读的 404/400 detail，避免误用其他车型物料。
对于 Delta 返回的 `spare_match_review`，调度台会显示历史物料、历史编码、当前车型表
命中物料、当前编码、一料多码是否缺失以及候选列表。若某个物料已在车型物料表中命中
但缺少一料多码映射，调度员仍能看见该候选并在“基于选中方案修改”模式中改选或补录。
在 `spare_match_review` 之前，Delta 还会输出 `material_relevance_rows`，显示每条历史
配料是否被纳入当前请求、被排除为无关物料，或因方向/类比关系需要人工确认。这一层解决
多故障历史单的“整单配料污染”问题：历史案例可以用于维修推理，但其中只有与当前请求真正
相关的物料行会进入当前车型物料表匹配。
物料候选排序会优先考虑历史编码一致、规格号一致和名称主干一致；LLM 模式下的候选
消歧会写入 `llm_candidate_review`，用于提示调度员推荐候选和复核原因，但有歧义时不
会绕过人工确认自动生成可下单物料。历史证据同时保留支持、弱相关和不可用/冲突分桶，
并额外保留更细的 `history_case_portfolio`。调度台默认仍可按分桶展示，后续也可读取
portfolio 中的 `relation_type` 和 `transferability` 解释某个历史案例是直接证据、
类比证据还是只适合风险提示。类比证据可以支持维修模式和人员判断，但不会绕过当前车型
物料表、一料多码和库存报价等确定性校验。
物料消歧的 LLM 上下文只使用同一套 review-filtered 候选，完整候选列表仍保留在
`spare_match_review` 里供调度台审计，但不会直接污染 LLM 推荐。
历史案例 LLM 审查同样遵守 guardrail：模型只接收已经排序/过滤的候选历史单号，不能
遍历全历史表或编造单号；只有当它返回有效候选 id 且置信度足够时，才会重组
supporting/weak evidence，否则仅作为审计 trace 保存。
真实 LLM/API 调用默认启用 `fallback_to_textual`：历史审查、故障分析和物料候选消歧
任一环节遇到超时、SSL EOF 或上游 JSON 异常时，会把错误写入 manifest warning 和
对应 trace 字段，然后继续使用已经产生的规则/本地模型结果进入人工审核，而不是把请求
标记为 `FAILED`。
本地 embedding/semantic search 同样按“增强而非硬依赖”处理：历史检索模型加载或检索失败
会降级到 textual rank 并记录 `history_semantic_error`。正常运行时，`local_model` 历史检索
会把语义候选和 textual top 候选合并后再排序，避免 exact 历史描述因为 embedding 初筛未命中
而丢失；物料阶段的本地模型 provider 只作为 trace 诊断，加载失败会保留确定性物料匹配结果并
记录 `material_embedding_error`。

Delta 的开放性分析阶段只使用三段式配置。三个环节分别是历史案例检索、
故障原因与维修方案分析、备件/物料名称匹配；每个环节都支持同一组模式：
`textual_rule`、`local_model`、`textual_llm`、`local_model_llm`、`llm_only`。
其中 `llm_only` 是“LLM-led with deterministic guardrails”：仍先用安全的规则/本地候选
限定上下文，再让 LLM 做选择或改写短字段；它不是把全量历史表、全量物料表直接交给裸模型。

| 环节 | YAML 路径 | 说明 |
|------|-----------|------|
| 历史案例检索 | `delta_processor.open_analysis.history_retrieval.mode` | 控制历史案例候选来源和是否用 LLM 审查证据 |
| 故障分析 | `delta_processor.open_analysis.issue_analysis.mode` | 控制确定性分析、本地模型证据和 LLM JSON 分析的组合 |
| 物料匹配 | `delta_processor.open_analysis.material_matching.mode` | 控制历史物料行级相关性筛选、候选物料生成、相似物料标记和受限 LLM 消歧 |

本地和 Docker 默认使用零模型依赖的 `textual` embedding 与 `fake` LLM，因此即使没有
模型文件或 API key，也可以完整跑通链路。要切换模式，请修改
`deploy/config/app-config.yaml`：

```yaml
delta_processor:
  open_analysis:
    history_retrieval:
      mode: "local_model"
    issue_analysis:
      mode: "local_model_llm"
      prompt_profile: "diagnostic"
      save_intermediate_steps: true
    material_matching:
      mode: "textual_llm"
      mark_similar_materials: true
```

接真实 Qwen3.6/Qwen3.7 或其它 OpenAI-compatible 网关时，在 `deploy/.env` 填写：

```bash
REPAIR_LLM_PROVIDER=openai_compatible
REPAIR_LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
REPAIR_LLM_API_KEY=sk-your-qwen-api-key
REPAIR_LLM_MODEL=qwen3.7
```

`qwen3.6` 和 `qwen3.7` 都走同一组 OpenAI-compatible 字段。没有真实密钥时保持
`REPAIR_LLM_PROVIDER=fake`，可用于本地验收和 CI。调度台的处理器结果会显示
“自动分析路径”，包含三个环节各自的 mode、provider、上下文案例数量和模型信息，
便于审查匹配结果；客户查询页不会暴露这些内部信息。
LLM 原始 JSON 会归一化为 `normalized_llm_analysis`，其中包含稳定的
`confirmed_issue`、`issue_type`、`repair_plan`、`recommended_spares`、
`confidence` 和 `needs_review` 字段；原始 `llm_analysis` 仍保留用于审计和调试。
`prompt_profile=concise` 会要求调度台短结论，`prompt_profile=diagnostic` 会要求额外的
证据说明、风险摘要和人工复核理由；两者都会通过 `semantic-kernel-lite` 把 response schema
注入 LLM 请求 payload。

本地调试可以用 capture 工具对比 open-stage 输出。无参数时使用固定参考案例并跑全部
setup；也可以从 `维修历史记录.xlsx` 按售后申请单号生成前端请求 payload。历史记录里
同一售后申请单号可能有多行物料，工具通过 grouped history loader 生成请求，summary
会保留 `history_spares` 供审计：

```bash
PYTHONPATH=backend:../semantic-kernel-lite/src ./.venv/bin/python \
  .local/tools/capture_delta_open_stage_case.py \
  --setup textual_rule \
  --history-request-id KHFK2026022705747

PYTHONPATH=backend:../semantic-kernel-lite/src ./.venv/bin/python \
  .local/tools/capture_delta_open_stage_case.py \
  --setup textual_rule \
  --history-first 10
```

LLM/API 调试耗时明显更高，建议按样本 manifest 分阶段扩展，而不是一开始跑完整
30 case × 3 setup：

```bash
# 早期：先跑前 5 个，快速暴露 prompt/schema/调用路径问题
PYTHONPATH=backend:../semantic-kernel-lite/src ./.venv/bin/python \
  .local/tools/capture_delta_open_stage_case.py \
  --setup textual_llm --setup local_model_llm --setup llm_only \
  --sample-manifest .local/.samples/delta_textual_local_model_case_ids_2026-06-08.json \
  --sample-limit 5

# 中期扩大到 10 个；接近收敛时扩大到 20 个。
# 如果 20 个暴露大量新问题，可用 --sample-id 选择更能复现问题的案例重新回到小批量。
```

批量 summary 会列出每条 case 的 `processor_status`、`request_status`、错误码、阶段、
错误消息和是否需要人工审核。历史样本中车牌不存在、车型缺少物料表等数据侧缺口会作为
人工审核型结果保留，而不是阻断整个 capture。

注意：当前 MVP 仍使用 `create_all`，新增表会自动创建，但不会自动处理所有历史
SQLite 架构漂移。启动时现在会对旧 `repair_requests` 表自动补上
`service_suspension` 列，因此这次字段升级不再要求先清空数据卷；如果未来继续给已存在
表新增列，仍建议补正式迁移脚本，或在可接受丢数时执行 `bash deploy/reset-data.sh`。

修改 YAML 或 `.env` 后，可执行：

```bash
bash deploy/render.sh
```

该命令会同步更新本机需要的派生文件：

- 小程序运行时生成文件 `miniprogram/utils/runtime-config.generated.js`
- 小程序工程配置 `miniprogram/project.config.json` 中的 `appid`
- 代理入口生成文件 `deploy/.generated/Caddyfile`

`server.public_origin` 会被原样写入运行时配置、通知链接和附件 URL。没有域名时可填
`http://公网IP`；如果你想使用 `sslip.io`，请手动填写完整的
`https://<公网IP改成短横线>.sslip.io`。系统不会再自动改写或派生 hostname。
如果本地重启或修改 `REPAIR_JWT_SECRET` 后内部网页提示“令牌签名校验失败”，说明浏览器还保存着旧 token；新版前端会自动清除当前门户 token 并回到登录页，也可手动清理浏览器 `localStorage` 中的 `repair-mvp-token-*`。

注意：

- **不要**在 `app-config.yaml` 中填写 JWT、`app_secret`、SendKey 等；应写在 `deploy/.env`（内部用户 MVP 密码暂可写在 YAML）
- 除 YAML 模板外，仓库不再提交机器专属 IP、域名或真实密钥
- 新环境必须先 `cp deploy/.env.example deploy/.env` 并填写，再执行 `bash deploy/render.sh` 或 `bash deploy/start.sh`
- `miniprogram/utils/runtime-config.js` 和 `deploy/Caddyfile` 现在只保留占位与提示，不再承载真实机器配置

## 本地启动

### 方式一：直接使用 Python 启动后端

推荐使用本地开发脚本，它会复用 `deploy/.env` 和
`APP_CONFIG_PATH`/`deploy/config/app-config.yaml`，并把 PID 与日志写入
`deploy/.generated/`：

```bash
cd projects/delta_internal_service

# 保留历史数据重启
bash deploy/local-dev.sh restart

# 清空本地 SQLite 与上传文件后重启
bash deploy/local-dev.sh restart --clean

# 使用仓库内 statement_1 Excel 输入启动真实 Delta 链路
bash deploy/local-dev.sh restart --clean --delta-fixtures

# 使用临时配置与端口
APP_CONFIG_PATH=/private/tmp/delta_internal_service_clean.yaml bash deploy/local-dev.sh restart --port 18180
```

脚本默认按顺序选择当前激活虚拟环境、项目 `.venv`、`python3.13`、`python3`，
但当前依赖要求 Python 3.10-3.13（推荐 3.13），不支持 Python 3.14。也可用
`PYTHON_BIN=/path/to/python` 覆盖。首次使用前需把后端依赖装入选中的 Python：

```bash
PYTHON_BIN=/opt/homebrew/bin/python3.13
$PYTHON_BIN -m venv .venv
./.venv/bin/pip install -r backend/requirements-base.txt
```

常用命令包括 `start`、`stop`、`restart`、`status`、`clean`；`clean` 和 `--clean`
只会删除当前配置中的 SQLite 文件及 `storage.upload_dir`，不会触碰 Docker/Caddy
volume。如果 `deploy/.env` 不存在，脚本会自动注入仅限本机使用的 JWT/微信占位值，
并通过 `REPAIR_NOTIFICATIONS_PROVIDER=mock` 关闭真实通知依赖；正式 Docker 启动仍
要求复制并填写 `deploy/.env`。默认 `deploy/config/app-config.yaml` 仍是 mock
处理器；本地要跑真实 Delta 和车型物料表，请加 `--delta-fixtures`，脚本会设置
`REPAIR_DELTA_ENABLED=true`、`REPAIR_DELTA_MODE=delta`，并把参考数据目录指向仓库内
`meta-workflow-creator/cases/customer_support_Delta/inputs`。启动后同一 API 进程会按
`server.ops_base_path`、`server.admin_base_path`、`server.engineer_base_path`、
`server.customer_base_path` 挂载门户，并在 `worker.mode: embedded`
时自动处理后台任务。
如果你在命令行或云节点编排环境中显式传入 `DELTAEV_PUBLIC_ORIGIN` 或其他 `REPAIR_*` 变量，这些值会优先于
`deploy/.env`，便于同一份 `.env` 模板在本地、预发和生产环境复用。

如果你要和 `projects/web-design-` 主站一起做共享 URL 联调，推荐在启动前额外设置：

```bash
export DELTAEV_PUBLIC_ORIGIN=http://127.0.0.1:4173
```

这样 Delta 即使实际监听在 `127.0.0.1:18080`，返回给浏览器的运行时配置和门户 URL
仍会指向主站共享入口 `/customer_request/*`。

如果要手动执行等价命令，可使用：

```bash
pip install -e ../wecom-notify
pip install -e ../semantic-kernel-lite
pip install -e ../jdy-client
cd backend
pip install -r requirements-base.txt
set -a && source ../deploy/.env && set +a
APP_CONFIG_PATH=../deploy/config/app-config.yaml PYTHONPATH=.:../../wecom-notify/src:../../semantic-kernel-lite/src:../../jdy-client/src uvicorn app.main:create_app --factory --host 0.0.0.0 --port 18080
```

同一 API 进程会按配置挂载 `ops-web` 下的调度台、管理台与工程师门户，路径与
Docker + Caddy 生成结果一致。因此在本机或内网可直接打开
`http://<主机>:18080 + server.ops_base_path` 做网页端联调，无需先拉取 Caddy 镜像。

默认 `worker.mode: embedded` 时不需要另开 worker 终端。若你明确把配置改成
`worker.mode: external`，再另开一个终端启动独立 Worker：

```bash
pip install -e ../wecom-notify
pip install -e ../semantic-kernel-lite
pip install -e ../jdy-client
cd backend
pip install -r requirements-base.txt
set -a && source ../deploy/.env && set +a
APP_CONFIG_PATH=../deploy/config/app-config.yaml PYTHONPATH=.:../../wecom-notify/src:../../semantic-kernel-lite/src:../../jdy-client/src python -m worker.runner
```

### 方式二：使用 Docker Compose 接入主站 Gateway

```bash
docker network create gateway
bash deploy/start.sh
```

`deploy/start.sh` 默认只启动 `api` 与 `worker`，并通过 Docker labels 把
`/customer_request/*` 注册给 `projects/web-design-/gateway` 中的通用 gateway。
它不会默认启动 Delta 自带的 Caddy proxy，避免和主站 gateway 抢占 80/443。

主站 gateway 与主页容器可在 `projects/web-design-` 中启动：

```bash
cd ../web-design-
cp .env.example .env
# 编辑 .env：DELTAEV_PUBLIC_ORIGIN=https://www.deltaev.cn
bash deploy/start.sh
```

没有正式域名时，只需要修改 `projects/web-design-/.env` 的 `DELTAEV_PUBLIC_ORIGIN`：

- 本地高端口联调：`DELTAEV_PUBLIC_ORIGIN=http://127.0.0.1:4173`
- 临时公网域名：`DELTAEV_PUBLIC_ORIGIN=https://203-0-113-10.sslip.io`
- 正式域名：`DELTAEV_PUBLIC_ORIGIN=https://www.deltaev.cn`

如果确实要单独部署 Delta，不经过主站 gateway，可显式启用旧 proxy profile：

```bash
docker compose -f deploy/docker-compose.yml --profile standalone-proxy up --build -d
```

## 三种启动场景

Delta 的启动说明分成三种情况，分别对应不同的部署边界。

### 1. 统一主页 + Delta

这是推荐的正式形态。主页仓库负责启动共享 gateway，Delta 仓库只负责把自己的服务挂到同一条站点路径下。

主页侧：

```bash
cd ../web-design-
cp .env.example .env
# 例如：
# DELTAEV_PUBLIC_ORIGIN=https://www.deltaev.cn
bash deploy/start.sh
```

Delta 侧：

```bash
cd ../delta_internal_service
cp deploy/.env.example deploy/.env
# 填写 REPAIR_* 密钥
bash deploy/start.sh
```

这一场景下，Delta 读取的是 `DELTAEV_PUBLIC_ORIGIN`，浏览器看到的入口会统一落到
`/customer_request/*`。

### 2. 主页已经启动，Delta 现在单独接入

这个场景适合先起主页和 gateway，再把 Delta 作为后续 service 加进去。

只需要在 Delta 仓库执行：

```bash
docker network create gateway
bash deploy/start.sh
```

前提是主页仓库已经完成：

```bash
cd ../web-design-
bash deploy/start.sh
```

Delta 不会自己启动主页，也不会修改主页配置。它只要把自己的容器加入 `gateway` 网络并声明
`/customer_request/*` 的 labels 就可以被统一入口接管。

### 3. Delta 单独测试

这个场景用于开发和本地验证，不依赖主页仓库。

此时可以直接使用 Delta 自己的配置文件里的 `server.public_origin`，例如：

```yaml
server:
  public_origin: "http://127.0.0.1:18080"
```

然后直接启动：

```bash
cd ../delta_internal_service
bash deploy/local-dev.sh restart
```

如果你只是想验证后端逻辑，也可以直接跑 Uvicorn 或本地开发脚本。这个模式下不需要主页仓库，也不需要共享 gateway。

## 配置原则

- 统一主页 + Delta：优先使用 `projects/web-design-/.env` 里的 `DELTAEV_PUBLIC_ORIGIN`
- 单独服务测试：优先使用 `deploy/config/app-config.yaml` 里的 `server.public_origin`
- Delta 不再自己推导 host 后缀，`sslip.io` 这类完整 origin 由使用者手动填写
- `deploy/.env` 只放 Delta 自己的密钥和私有运行参数，不放主页配置
- `deploy/start.sh` 只负责启动 Delta 自己的服务，不负责主页；但若检测到
  `projects/web-design-/.local/.generated/site-env.sh`，会自动继承其中的站点环境
- 如果 `site-env.sh` 不存在，启动脚本会静默回退到 `deploy/.env` 和
  `deploy/config/app-config.yaml`，这正是单独服务测试时的预期行为
- 如果直接执行 `docker compose ... up`，不会自动读取 `site-env.sh`；共享 gateway
  场景下请手动传入 `DELTAEV_PUBLIC_ORIGIN` 与 `DELTAEV_GATEWAY_SITE_LABEL`

若启动时报错 **`failed to resolve reference`** 或 **`i/o timeout`**，说明当前环境访问 **Docker Hub** 不稳定。可按下面任选其一处理后再执行启动命令：

1. **配置 Docker 镜像加速（推荐，对所有镜像拉取生效）**  
   编辑 `/etc/docker/daemon.json`（若无则新建），例如增加腾讯云加速地址后 **`sudo systemctl daemon-reload && sudo systemctl restart docker`**：

   ```json
   {
     "registry-mirrors": ["https://mirror.ccs.tencentyun.com"]
   }
   ```

   具体地址以云厂商文档为准；也可叠加其他可信镜像源。

2. **配置 `.env`（镜像 + 密钥）**  
   将 **`deploy/.env.example` 复制为 `deploy/.env`** 并填写 `REPAIR_*` 与镜像变量后再执行 `bash deploy/start.sh`（`.env` 已被 Git 忽略，勿提交）：

   ```bash
   cp deploy/.env.example deploy/.env
   ```

   也可按需修改 `CADDY_IMAGE` / `PYTHON_IMAGE`。如果启用 `local_model` 或
   `local_model_llm`，`TORCH_PACKAGE` 默认固定为 `torch==2.5.1`，并通过
   `TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu` 安装 CPU wheel；GPU 节点再
   按实际 CUDA 环境覆盖。第三方镜像前缀可能变更；若拉取仍失败，可先在能访问外网的
   机器 `docker pull … && docker save …` 再在本机 `docker load`。

启动后访问：

- 调度员门户：`server.public_origin + server.ops_base_path`
- 管理员门户：`server.public_origin + server.admin_base_path`
- 工程师门户：`server.public_origin + server.engineer_base_path`
- 浏览器直连健康检查：`server.public_origin + /health`
- 运行时配置：`server.public_origin + server.api_base_path + /public/runtime-config`

停止服务：

```bash
bash deploy/stop.sh
```

清空当前项目业务数据：

```bash
bash deploy/reset-data.sh
```

这个脚本会先停止当前项目容器，再删除当前项目的业务数据卷；它不会删除
`caddy_data` 和 `caddy_config`，因此不会把 HTTPS 证书和代理状态一起清掉。

以后推荐直接使用这两个一键脚本：

- 仅渲染配置：`bash deploy/render.sh`
- 启动或重启：`bash deploy/start.sh`
- 关闭：`bash deploy/stop.sh`
- 清空业务数据：`bash deploy/reset-data.sh`

### HTTPS / Let’s Encrypt 校验失败（`acme-challenge` 超时）

当 Caddy 日志出现 **`Timeout after connect`**、**`Fetching http://你的域名/.well-known/acme-challenge/...`** 失败时，说明 **Let’s Encrypt 从公网连不上本机 80/443**（与业务代码无关）。需要你在 **云平台 + 本机** 放行并复查：

1. **云安全组 / 网络 ACL（必查）**  
   为绑定该公网 IP 的实例所在安全组添加入站规则：**TCP 80、443** 对 **`0.0.0.0/0`**（或至少覆盖验证方来源；实践中对 80 放行公网最常见）。保存后等待几十秒再测。

2. **本机防火墙**  
   若启用 `ufw` / `firewalld`，需放行 80、443，例如：  
   `sudo ufw allow 80/tcp && sudo ufw allow 443/tcp && sudo ufw reload`（以你实际使用的防火墙为准）。

3. **确认无其它程序占用 80/443**  
   `sudo ss -tlnp | grep -E ':80|:443'` 应主要由 Docker/Caddy 监听；若被 Nginx 等占用，需二选一或改端口策略。

4. **放行后让 Caddy 重新申请证书**  
   `docker restart repair-mvp-proxy`，然后查看日志至出现证书成功或仍报错：  
   `docker logs -f repair-mvp-proxy`（可按 Ctrl+C 退出）。

5. **外网自测**  
   用手机 4G 或 `curl -I http://你的域名/.well-known/acme-challenge/` 前的 **`curl -I http://你的域名/health`** 应能返回 **200**（证明 80 对公网可达）。

若 **80 绝不能对公网开放**，则不能依赖 HTTP-01 自动证书，需改为 **DNS-01**（在 DNS 商处 API 验证）或 **手动上传证书** 到 Caddy；本仓库默认走 Caddy 自动 HTTPS，不展开 DNS-01 配置。

## 测试

当前仓库已经通过一次容器化本地验证：

- `pytest` 在容器内执行通过
- `server.public_origin + /health` 返回正常
- `server.public_origin + server.api_base_path + /public/runtime-config` 返回正常
- `server.public_origin + server.ops_base_path` 与 `server.admin_base_path` 页面可访问
- `server.public_origin + server.engineer_base_path` 页面可访问
- 已在线验证 `附件上传 -> 提交请求 -> 生成待审核 -> 人工决策 -> 生成工单 -> 工程师更新进度 -> 客户查看请求完成状态 -> 管理员重派发/取消`

运行所有测试：

```bash
docker run --rm -v "$(pwd)":/workspace -w /workspace python:3.12-slim \
  bash -lc "pip install -q -r backend/requirements.txt && pytest"
```

测试覆盖：

- 请求提交
- Worker 生成 A/B/C 方案
- 人工审核生成工单
- 工单重派发与取消
- 附件上传链路
- 角色权限控制与工程师个人工单视图/状态更新
- 仪表盘统计
- 自定义方案空值覆盖保护

## 部署和真实接入

真实企业微信和小程序的完整部署步骤见：

- [.plan/deploy-and-test.md](file:///home/ubuntu/dev/delta_internal_service/.plan/deploy-and-test.md)
- [.plan/README.md](file:///home/ubuntu/dev/delta_internal_service/.plan/README.md)

如果要接入真实环境，建议优先修改：

- 统一主页/gateway 部署：`projects/web-design-/.env` 中的 `DELTAEV_PUBLIC_ORIGIN`
- 单独服务测试：`deploy/config/app-config.yaml` 中的 `server.public_origin`
- `deploy/config/app-config.yaml` 中的 `notifications.provider`
- 如果手机调试：填写 `serverchan.send_key`
- 如果正式走企业微信：填写 `wecom.corp_id / agent_id / agent_secret`
- 如果要测试企业微信回调 URL：同时填写 `wecom.token / wecom.aes_key`
- `deploy/config/app-config.yaml` 中的调度员和工程师企业微信 `userid`

## 真实试用前要改什么

如果你要真正在手机端调试，推荐按下面顺序改配置：

1. 修改公网入口

- 统一主页/gateway 部署：在 `projects/web-design-/.env` 设置 `DELTAEV_PUBLIC_ORIGIN`，必须填完整 origin（含 `http://` 或 `https://`），例如 `https://www.deltaev.cn`
- 单独服务测试：在 `deploy/config/app-config.yaml` 设置 `server.public_origin`，例如 `http://127.0.0.1:18080`
- 如果你暂时只有公网 IP，就填 `http://公网IP`；如果要用 `sslip.io`，请手动填完整 `https://<公网IP改成短横线>.sslip.io`
- `wechat_miniprogram.app_id`：填真实小程序 `AppID`，脚本会自动同步到 `miniprogram/project.config.json`
- `server.api_base_path`：独立域名部署通常保持 `/api`；挂在公司主页子路径时可设为 `/custom_request/api`
- `server.ops_base_path`：独立域名部署通常保持 `/ops`；子路径部署可设为 `/custom_request/ops`
- `server.admin_base_path`：独立域名部署通常保持 `/admin`；子路径部署可设为 `/custom_request/admin`
- `server.engineer_base_path`：独立域名部署通常保持 `/engineer`；子路径部署可设为 `/custom_request/engineer`
- `server.customer_base_path`：独立域名部署通常保持 `/customer`；子路径部署可设为 `/custom_request/customer`
- `storage.public_upload_path`：独立域名部署通常保持 `/public/uploads`；子路径部署建议同步设为 `/custom_request/public/uploads`
- `server.review_page_hash`：通常保持 `#reviews`
- `notifications.provider`：手机调试建议改成 `serverchan`
- `serverchan.send_key`：填你个人微信对应的 Server酱 SendKey
- `security.internal_users`：按企业微信 `userid` 配置；每人可 `roles: [admin, dispatcher, engineer]` 中任意组合，也可用旧写法多条同 `userid` 合并
- `wecom.review_receivers` / `wecom.default_work_order_receivers`：legacy userid 列表（仍支持）
- `wecom.review_reminder_targets` / `wecom.work_order_targets`：结构化目标（`user` / `party` / `tag` / `app_chat` / `webhook`），见 `app-config.yaml` 注释示例

配置派生规则如下：

- 所有浏览器、小程序和通知入口都使用 `server.public_origin`
- 小程序请求地址自动等于 `server.public_origin + server.api_base_path`
- 调度员门户通知落地页使用 `server.public_origin + server.ops_base_path`，并在链接上附带 `expected_role=dispatcher` 与 `#reviews` 片段
- 管理员门户路径为 `server.public_origin + server.admin_base_path`
- 工程师端通知落地页使用 `server.public_origin + server.engineer_base_path`，并附带 `expected_role=engineer`
- 审核落地页为调度员门户地址，形如 `server.ops_base_path + /?expected_role=dispatcher#reviews`（由 `NotificationService` 生成）
- 公共上传地址自动等于 `server.public_origin + storage.public_upload_path`

2. 重新生成小程序运行时地址

```bash
python3 tools/render_runtime_config.py deploy/config/app-config.yaml
python3 tools/render_caddyfile.py deploy/config/app-config.yaml
```

3. 重新部署

```bash
bash deploy/start.sh
```

4. 配置微信小程序后台

- 如果你使用真实域名：把该 HTTPS 域名加入 `request 合法域名`
- 如果你先尝试临时真机入口：把你手动配置的 HTTPS 域名加入 `request 合法域名`
- 如果你要在小程序里使用“内部人员入口”打开管理端/工程师端，还要把同一 HTTPS 域名加入微信小程序后台的 `业务域名`
- 用微信开发者工具导入 `miniprogram/`
- 开发者工具联调时可以继续勾选“不校验合法域名”，直接请求你配置的公网 IP 或 HTTPS 域名
- 如果导入前提示缺少可用 `AppID` 或运行时报缺少运行时配置，先回到仓库执行 `bash deploy/render.sh`

5. 手机微信调试通知

- 注册并登录 [Server酱 Turbo](https://sct.ftqq.com/)
- 创建一个 `SendKey`
- 将 `serverchan.send_key` 填入配置文件
- 保持 `notifications.provider = serverchan`
- 此时审核提醒、工单提醒、取消提醒都会推送到你的个人微信

6. 如果后续切回企业微信

- 把 `notifications.provider` 改成 `wecom`（同时启用企业微信消息与 `/api/wecom/callback` 回调路由）
- 填写 `wecom.corp_id / agent_id / agent_secret`
- 如果要走 `Receive Messages via API` 前置校验，再填写 `wecom.token / wecom.aes_key`
- 保持原有 `review_receivers / default_work_order_receivers`

7. 配置企业微信应用

- 确保调度员和工程师在应用可见范围内
- 审核提醒落地页配置为 `server.public_origin + server.ops_base_path + /?expected_role=dispatcher#reviews`（与代码生成格式一致）
- 工单提醒会自动打开 `server.public_origin + server.engineer_base_path + /?expected_role=engineer#/work-orders/{id}`
- 如果当前要通过回调配置为“企业可信 IP”解锁，企业微信后台回调 URL 填 `server.public_origin + server.api_base_path + /wecom/callback`
- 回调校验使用 `app-config.yaml` 中的 `wecom.token` 与 `wecom.aes_key`
- 当前 MVP 会对企业微信回调解密后返回 `success`，足够用于后台保存 URL 和联调测试

## 小程序双路径测试

当前仓库支持两种并行测试方式：

1. 开发者工具联调

- `server.public_origin` 可直接保持 `http://公网IP`
- 执行 `bash deploy/start.sh`
- 导入 `miniprogram/`
- 在微信开发者工具勾选“不校验合法域名”
- 直接测试提交、附件上传、我的请求、联系客服入口链路
- 如需内部人员在小程序里直达网页后台，可进入首页“内部人员入口”

2. 手机真机尝试

- 同样执行 `bash deploy/start.sh`
- 启动脚本会打印最终生效的 `server.public_origin`
- API 启动日志也会记录 `public_origin`、`api/ops/admin/engineer` 四类入口 URL；如果主页能开但登录或门户切换失败，先检查这里是否仍指向旧域名
- 把这个 HTTPS 域名加入微信小程序后台的 `request 合法域名`
- 如果要从小程序内部打开管理端/工程师端，再额外把它加入 `业务域名`
- 重新预览或上传体验版后，用手机测试真实网络请求
- 如果微信后台不接受临时域名，再把 `server.public_origin` 换成你自己的 HTTPS 域名即可，其他路径不需要改第二遍

## 当前能力边界

当前代码已经能保证：

- 微信小程序提交请求
- 后端生成三套 mock 方案
- 请求进入待审核
- 管理端人工决策
- 调度员自定义方案时选择“日期 + 时间窗”而不是手填时间字符串
- 企业微信通知逻辑可运行
- 企业微信回调 URL 校验与最小事件应答可运行
- 工单生成
- 小程序上传附件并仅按请求视角查看待处理、已派发、已完成状态
- 小程序直接打开管理端和工程师端网页入口
- 工程师更新工单执行状态
- 管理端触发工单重派发与取消

需要你提供真实配置后才能真正从微信端试用的部分：

- 真实 HTTPS 域名
- 微信小程序 `AppID/AppSecret`
- 企业微信 `CorpID/AgentID/Secret`
- 企业微信接收人 user id
