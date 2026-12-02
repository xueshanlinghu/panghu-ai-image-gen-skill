# 双站点图片接口及内部参数

## 统一入口与模型

`python scripts/generate.py`，工作目录为技能根目录。对普通用户隐藏内部命令。

| 模型（统一内部命名） | Nbility API ID | 胖狐 AI API ID |
|---|---|---|
| gpt-image-2 | gpt-image-2 | gpt-image-2 |
| gpt-image-2.5-flare | gpt-image-2-5-flare | gpt-image-2.5-flare |
| gpt-image-2.5-sunburst | gpt-image-2-5-sunburst | gpt-image-2.5-sunburst |
| gpt-image-2.6 | gpt-image-2-6 | — |
| gpt-image-2.6-flare | gpt-image-2-6-flare | — |
| gpt-image-2.6-sunburst | gpt-image-2-6-sunburst | — |

接受两种 2.x 拼写。Nbility 默认 2.6 Flare/Sunburst；胖狐默认 2.5 Flare/Sunburst。两个站点使用各自 Key。仅当前模型被明确拒绝时自动切换，详见 SKILL.md。

## 参数

| CLI | 格式/说明 |
|---|---|
| --prompt | 必需，非空；Nbility 1360 字符实测通过，未确认上限；胖狐原限制 32000 |
| --image | 主图路径（JPG/JPEG/PNG/WebP） |
| --image-extra | 每个额外参考图重复一次；必须同时传主图 |
| --provider | auto / nbility / panghu；显式站点不切换 |
| --model | 单次模型覆盖，不能静默降级 |
| --set-text-model / --set-edit-model | 设置当前服务商长期偏好 |
| --show-model-config | 查看两站独立偏好 |
| --check-config / --list-models | 本地配置检查 / 只读模型查询 |
| --size | auto 或宽x高；默认静态 3840x2160、GIF/SVG auto；显式宽高均为正整数及 16 的倍数，最长边 ≤3840、总像素 ≤8294400 |
| --quality | auto/high/medium/low，默认 high |
| --background | auto/transparent/opaque，默认 auto |
| --output_format / --output-format | png/jpeg/webp/gif/svg；默认保留真实静态编码；GIF/SVG 原生输出 |
| --exact-size | 对明确宽高静态图，比例偏差不超过 1% 时本地调整 |
| --save | 自定义路径，后缀按实际编码，多文件加序号 |
| --no-save | 静态 URL-only；Base64、GIF/SVG、精确尺寸任务仍保存验证 |
| --no-fallback | 禁止此次自动切换 |
| --list-tasks / --resume [LOCAL_ID] | 查看本地任务及恢复，无新 POST |
| --resume-task NBILITY_TASK_ID | 本地记录缺失时通过原服务端 ID 恢复 |
| --poll-timeout | 异步查询上限（秒），默认 1800 |
| --dry-run | 与正式生成共用本地参数（含尺寸）校验，输出脱敏请求体，不发送生成请求 |
| --allow-untested-native-edit | 仅供明确确认的 GIF/SVG 参考图编辑实测；日常不启用 |

两站统一在创建任务及提交前校验显式输出尺寸；`auto` 保持可用。此校验不限制参考图片原始尺寸或服务端实际输出尺寸。

模型偏好仍使用 `.panghu-image-models.json`，原顶层字段保留，`nbility` 对象保存对应独立偏好。任务数据库在 `.tasks/` 中，不应提交 Git。

## 胖狐 AI 兼容接口

- 文生图：POST `https://api.ace.324567.xyz/openai/images/generations`，JSON。
- 图生图/编辑：POST `https://api.ace.324567.xyz/openai/images/edits`，multipart/form-data。
- 认证 `Authorization: Bearer <PANGHU_API_KEY>`；保留原 `n: "1"`、`response_format: "url"`、`background`、`output_format` 与 `moderation` 参数。
- 同步提交读取超时 1800 秒；返回 `success: true` 与 `data` 图片列表，附带可选 `elapsed/cost/usage/task_id`。不假定同步超时即失败；不支持远程任务查询，已保存的 URL 或 Base64 结果可恢复下载。

## 多图上传与错误处理

两站均使用主图字段 `image`，其余参考图逐个重复 `image[]`。MIME 按真实输入格式校验，不能根据输出格式决定。局部修改优先单图；不要无意义叠加参考图。已明确返回无原因 400 时可检查输入是否错误（如 JPEG 转 PNG），在明确未受理且用户需要重试时再提交，不能盲目重试。

下载独立于付费提交。仅对 GET 执行有限重试；认证头绝不传入 CDN 请求。返回多图时优先使用 URL 列表去重。下载、校验失败保留任务，支持原任务恢复。
