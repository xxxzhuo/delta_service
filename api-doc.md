# DELTA 维修请求系统接口文档

更新时间：2026-06-18  
服务地址：http://119.91.218.45  
API 基础路径：http://119.91.218.45/customer_request/api

## 1. 调用约定

- 返回格式：除企业微信校验类接口外，默认返回 `application/json`。
- 鉴权方式：内部人员接口使用请求头 `Authorization: Bearer <access_token>`。
- 未登录页面会先通过 `/public/runtime-config` 获取运行配置。
- 校验失败通常返回 `422`，结构为 FastAPI 标准 `detail` 数组。

## 2. 公共接口

### GET /health

健康检查。

示例响应：

```json
{"status":"ok"}
```

### GET /customer_request/api/public/runtime-config

获取浏览器端安全运行配置。

主要返回字段：

| 字段 | 说明 |
| --- | --- |
| appName | 应用名称 |
| browserOrigin | 浏览器访问源 |
| publicOrigin | 公网源地址 |
| apiBaseUrl | API 基础地址 |
| opsBaseUrl | 调度台地址 |
| adminBaseUrl | 管理后台地址 |
| engineerBaseUrl | 工程师端地址 |
| customerBaseUrl | 客户中心地址 |
| reviewEntryUrl | 审核入口地址 |
| requestStatuses | 请求状态枚举 |
| workOrderStatuses | 工单状态枚举 |
| deltaProcessor | Delta 处理器公开配置 |
| internalUsers | 可公开展示的内部人员列表 |

## 3. 客户/小程序接口

### POST /customer_request/api/mini/requests

提交维修请求。

请求体：

```json
{
  "customer_name": "张三",
  "customer_phone": "13800138000",
  "vehicle_plate": "粤B12345",
  "location": "深圳某园区",
  "problem_type": "车辆故障",
  "problem_desc": "无法启动",
  "service_suspension": true,
  "attachments": [],
  "wechat_openid": ""
}
```

必填字段：`customer_name`、`customer_phone`、`location`、`problem_type`、`problem_desc`。

### GET /customer_request/api/mini/requests

查询客户提交的维修请求。

Query 参数：

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| phone | 否 | 客户手机号 |

### GET /customer_request/api/mini/requests/{request_id}

查询单个维修请求详情。

Path 参数：

| 参数 | 说明 |
| --- | --- |
| request_id | 维修请求 ID |

### POST /customer_request/api/mini/attachments

上传客户附件。

Content-Type：`multipart/form-data`

表单字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| file | binary | 上传文件 |

返回字段：

| 字段 | 说明 |
| --- | --- |
| name | 文件名 |
| url | 可访问地址 |
| size | 文件大小 |

### GET /customer_request/api/mini/work-orders

按手机号查询相关工单。

Query 参数：

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| phone | 是 | 客户手机号 |

### GET /customer_request/api/mini/work-orders/{work_order_id}

查询单个工单详情。

## 4. 登录与角色接口

### POST /customer_request/api/auth/login

内部人员登录。

请求体：

```json
{
  "user_id": "wecom_userid",
  "password": "password",
  "target_role": "ops"
}
```

字段说明：

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| user_id | 是 | 企业微信 userid 或配置中的内部账号 |
| password | 是 | MVP 登录密码 |
| target_role | 否 | 多角色账号指定目标角色 |

响应主要字段：

| 字段 | 说明 |
| --- | --- |
| access_token | 访问令牌 |
| token_type | 通常为 bearer |
| user_id | 用户 ID |
| name | 姓名 |
| role | 当前角色 |
| need_role_selection | 是否需要选择角色 |
| available_roles | 可选角色 |

### POST /customer_request/api/auth/switch-role

切换当前登录用户角色。

请求头：

```http
Authorization: Bearer <access_token>
```

请求体：

```json
{"role":"engineer"}
```

## 5. 调度/管理接口

以下接口通常需要 `Authorization: Bearer <access_token>`。

### GET /customer_request/api/ops/reviews

查询待审核请求。

Query 参数：

| 参数 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| status | 否 | PENDING_REVIEW | 审核状态 |

### GET /customer_request/api/ops/reviews/{request_id}

获取单个审核详情，包含候选方案和历史决策。

### POST /customer_request/api/ops/reviews/{request_id}/decision

提交审核决策并生成工单。

请求体：

```json
{
  "decision_type": "USE_A",
  "base_plan_code": "A",
  "reviewer_name": "调度员",
  "reviewer_user_id": "userid",
  "comment": "同意方案 A",
  "final_plan": null
}
```

`decision_type` 可选值：`USE_A`、`USE_B`、`USE_C`、`CUSTOM`。

### GET /customer_request/api/ops/requests

查询全部维修请求。

Query 参数：

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| status | 否 | 请求状态 |
| phone | 否 | 客户手机号 |

### GET /customer_request/api/ops/requests/{request_id}

查询维修请求详情，供调度/管理弹窗使用。

### GET /customer_request/api/ops/requests/{request_id}/material-options

查询当前车辆可用物料选项，用于自定义审核方案。

### POST /customer_request/api/ops/requests/{request_id}/reprocess

手动触发等待备件请求重新处理。

请求体：

```json
{"reason":"manual_reprocess"}
```

### GET /customer_request/api/ops/dashboard/summary

获取调度/管理首页统计数据。

### GET /customer_request/api/ops/work-orders

查询工单列表。

Query 参数：

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| status | 否 | 工单状态 |
| engineer_name | 否 | 工程师姓名 |

### GET /customer_request/api/ops/work-orders/{work_order_id}

查询工单详情，包含来源请求与事件历史。

### POST /customer_request/api/ops/work-orders/{work_order_id}/redispatch

重新派单。

请求体：

```json
{
  "operator_name": "管理员",
  "engineer_name": "工程师姓名",
  "engineer_wecom_userid": "userid",
  "scheduled_at": "2026-06-18 10:00",
  "remark": "重新安排",
  "task_content": "处理车辆启动故障"
}
```

必填字段：`engineer_name`、`scheduled_at`。

### POST /customer_request/api/ops/work-orders/{work_order_id}/cancel

取消未完成工单。

请求体：

```json
{"remark":"客户取消"}
```

## 6. 工程师接口

以下接口通常需要工程师角色 token。

### GET /customer_request/api/engineer/work-orders

查询当前工程师自己的工单。

Query 参数：

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| status | 否 | 工单状态 |

### GET /customer_request/api/engineer/work-orders/{work_order_id}

查询当前工程师名下的单个工单详情。

### POST /customer_request/api/engineer/work-orders/{work_order_id}/progress

更新工单进度。

请求体：

```json
{
  "status": "IN_PROGRESS",
  "remark": "已到场处理"
}
```

`status` 可选值：`IN_PROGRESS`、`DONE`。

## 7. 内部 Worker 接口

### POST /customer_request/api/internal/worker/run-once

运行一次本地 worker 处理周期。主要用于本地演示和集成测试。

### POST /customer_request/api/internal/worker/enqueue-waiting-spare-reprocess

库存快照刷新后，将等待备件的请求加入重新处理队列。

## 8. 企业微信回调接口

### GET /customer_request/api/wecom/callback

企业微信 URL 校验。

Query 参数：

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| msg_signature | 是 | 企业微信签名 |
| timestamp | 是 | 时间戳 |
| nonce | 是 | 随机串 |
| echostr | 是 | 加密校验字符串 |

### POST /customer_request/api/wecom/callback

接收企业微信加密回调消息。

Query 参数：

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| msg_signature | 是 | 企业微信签名 |
| timestamp | 是 | 时间戳 |
| nonce | 是 | 随机串 |

成功后返回 `success`。

## 9. 前端页面入口

| 页面 | 地址 |
| --- | --- |
| 主站首页 | http://119.91.218.45/ |
| 维修系统入口 | http://119.91.218.45/customer_request/ |
| 客户服务中心 | http://119.91.218.45/customer_request/customer/ |
| 提交维修请求 | http://119.91.218.45/customer_request/customer/submit/ |
| 查询我的请求 | http://119.91.218.45/customer_request/customer/requests/ |
| 调度工作台 | http://119.91.218.45/customer_request/ops/ |
| 管理后台 | http://119.91.218.45/customer_request/admin/ |
| 工程师端 | http://119.91.218.45/customer_request/engineer/ |

## 10. 常用状态说明

请求状态和工单状态以后端 `/public/runtime-config` 返回值为准。前端启动时会读取该接口，因此如果状态枚举调整，应优先更新后端配置并重新部署。
