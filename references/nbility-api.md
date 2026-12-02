# Nbility 实测接口与边界

官方文档：https://nbility.ai/docs/api/images
注册及获取普通分组 API Key：https://surl.id/1uNmg07bP1

## 请求合同（2026-12-02 实测）

Base URL：`https://api.nbility.ai/v1`；认证头 `Authorization: Bearer <NBILITY_API_KEY>`。模型列表：GET `/models`。

- 文生图 POST `/images/generations`（JSON），图生图 POST `/images/edits`（multipart）。
- 增加请求头 `X-New-Api-Async-Task: true`。JSON 中 `n` 为整数 1；`model` 使用连字符命名，例如 `gpt-image-2-6-flare`。静态图已验证默认 PNG，`response_format=url`，支持 4K `size=3840x2160`、`quality=high`、`background=transparent`。
- 多图参考用 `image` + 重复的 `image[]` 字段，已验证非方形 JPG 主图及 PNG 参考图。
- GIF：`output_format=gif`，`size=auto`，`response_format=url`；SVG：`output_format=svg`，`size=auto`，`response_format=both`。两者文生输出实测通过，编辑输出未验证。静态 JPEG/WebP 显式请求通过本地转换实现，避免依赖未实测的服务商编码选项。

## 异步响应

提交成功响应示意（所有 ID 均为示例）：

```json
{"code":"success","message":"success","data":{"status":"submitted","task_id":"task_example"}}
```

GET `/images/tasks/{task_id}` 查询；实测完成结构：

```json
{"code":"success","data":{"action":"generations","status":"succeeded","status_raw":"SUCCESS","progress":"100%","task_id":"task_example","image_urls":["https://cdn.nbility.ai/example/0.gif","https://cdn.nbility.ai/example/1.gif"],"data":{"image_urls":["https://cdn.nbility.ai/example/0.gif","https://cdn.nbility.ai/example/1.gif"],"model":"gpt-image-2-6-flare"},"result_url":"https://cdn.nbility.ai/example/0.gif,https://cdn.nbility.ai/example/1.gif"}}
```

即使 `n=1` 仍可能返回多个文件。优先 `image_urls`，合并重复嵌套列表；仅缺少有效列表/图片对象时尝试 `result_url`，拆分逗号拼接的 HTTPS 链接。另兼容同步 URL/Base64 结构（模拟测试覆盖）。提交只尝试一次；异步 GET 默认每 3 秒轮询，遵循有效 `Retry-After`，默认总上限 1800 秒。任务查询临时失败最多连续重试 3 次，状态仍未知时保留原任务。

## 本地任务恢复与安全切换

SQLite 存储每个本地任务和服务端任务 ID，减少 Windows 临时 JSON 文件替换冲突。媒体保存使用独立临时文件和有限权限重试。数据库记录可能含用户提示词、输入路径、原始 URL/Base64；只保存在本地。不要分享、上传或同时在多个进程恢复同一任务。

状态 `submitting/unknown` 且无服务端 ID 时不能自动确认是否扣费；需用户查站点记录，禁止再次 POST。已受理的失败任务是否退款未经真实测试，因此不切换。仅受理前明确鉴权、额度或模型权限拒绝，且备用模型/格式兼容时切换一次；显式站点/模型不静默降级。具体错误码白名单以 `scripts/providers.py` 为准，未知响应保守停止。内容审核失败不转站规避。

任务 `result_received/partial_download/download_error` 可恢复缺失文件；如果 CDN URL 失效，查询原任务获取新链接。服务端任务保留期限和 CDN 有效期未确认，应尽早保存结果。

## 真实测试结果与待验证项

- 2.6 Flare 4K：请求 3840x2160，返回 PNG 3838x2160；保留原图，用户要求精确尺寸时才本地处理。
- 2.6 Sunburst 单图、多图：输出 1536x1024 PNG，主图 JPG、参考图 PNG；多图字段兼容。
- 透明背景：PNG alpha 最小 0、最大 255。
- GIF：同一任务返回 142x125 与 438x388 两个真实 GIF，各 9 帧；首次下载的逗号拼接错误已修复，恢复任务成功。
- SVG：原生 SVG，width/height 1024，viewBox 0 0 512 512；安全检查通过。
- 提示词：1360 字符通过，最大支持长度未知，不能按文档 1000 字符强制截断。
- 七个付费任务服务端均成功，后续 GET 恢复成功；GIF 补测发生本地 Windows `WinError 5` 状态文件替换错误，改用 SQLite。
- 模型列表包含 GPT Image 2、2.5 Flare/Sunburst、2.6 基础/Flare/Sunburst；除实测两款默认模型外，其他模型真实生成仍取决于账户权限。
- 用户提供的普通分组 4K 单次价格为 0.009 元；接口测试报告未含实际扣费，实际以账户账单为准。

本版本已针对真实脱敏响应、故障切换和恢复进行离线测试；真实整合 CLI、其他错误码、备用站实况及 GIF/SVG 参考图编辑需在本地按需验证。
