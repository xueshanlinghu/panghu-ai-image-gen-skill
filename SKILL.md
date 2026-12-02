---
name: panghu-ai-image-gen
description: "当用户需要AI画图、文生图、图生图、修改图片、多图参考、4K高清图片、透明背景、GIF动图或SVG矢量图时使用。默认对接Nbility GPT Image 2.6 Flare/Sunburst，兼容胖狐AI备用接口及GPT Image 2/2.5。支持异步任务恢复和安全站点切换，面向小白用户。"
license: MIT
metadata:
  version: v2.0.0
  author: 雪山凌狐
  hermes:
    tags: [图片生成, AI绘图, GPT-Image-2.6, Nbility, 胖狐AI, 文生图, 图生图, 多图参考, 4K, GIF, SVG]
    related_skills: [comfyui]
---

# 胖狐 AI 图片生成技能 v2.0.0

## 核心交互规则

- 面向普通用户，不返回 Python/终端命令、接口参数名等实现细节；自动完成参数适配和文件保存。需要用户自行配置或排查时，用大白话提供必要说明。
- 用户已经表达清楚时直接执行。图片内容不足或改图缺少原图时只追问必要信息。多图参考中明确哪张为主图、哪些为额外参考；不明确时只追问主图。
- 遵循用户的内容、比例、画质、模型和服务商要求；局部修改优先单图编辑，避免其他部分被重绘。不得为了提高通过率而绕过内容安全审核。
- 不承诺后台处理或提前给出生成成功结论。任务仍在进行时如实说明当前状态；需要中止时保存任务 ID，后续恢复，不重复提交。

## 配置与首次使用

工作目录为技能根目录。先运行 `python scripts/generate.py --check-config`（内部操作，不把命令展示给普通用户）。

- 主站 Nbility：读取 `NBILITY_API_KEY`，普通分组即可；不设单独 4K Key。若未配置，向用户提供注册链接：https://surl.id/1uNmg07bP1 ，引导注册并获取 API Key，配置在本地 `.env` 或环境变量中。不要在聊天、日志、GitHub 或安装包里回显、保存或上传用户密钥。
- 备用站胖狐 AI：读取原有 `PANGHU_API_KEY`。仅配置旧站时仍可生成图片，同时告知用户主站注册方式。两个 Key 都缺失时停止并引导配置。
- 默认 `IMAGE_PROVIDER=auto`，优先 Nbility；`IMAGE_AUTO_FALLBACK=true` 仅允许明确拒绝、未被接受的安全故障切换。允许用户单次指定站点（`--provider nbility/panghu`），或长期修改本地 `.env`；显式指定站点时不自动切换。
- 首次使用时用大白话说明 Flare 适合日常文生图，Sunburst 适合图生图和精细编辑；推荐采用默认值。用户确认或主动要求长期设置时写入偏好，后续沿用；旧用户不必重复选择原站点偏好。

## 模型与能力选择

| 场景 | Nbility（默认） | 胖狐 AI（备用） |
|---|---|---|
| 文生图 | GPT Image 2.6 Flare | GPT Image 2.5 Flare |
| 图生图、改图、多图参考 | GPT Image 2.6 Sunburst | GPT Image 2.5 Sunburst |
| GIF 动图、SVG 矢量图 | GPT Image 2.6 Flare（原生文生输出） | 不支持 |

Nbility 另支持 GPT Image 2、2.5 Flare/Sunburst 和 2.6 基础模型，实际以当前 Key 的模型权限为准。`gpt-image-2.6-flare` 与 `gpt-image-2-6-flare` 等两种拼写均可，脚本自动映射。GIF/SVG 参考图编辑输出尚未实测，普通流程不启用；仅在用户确认测试后使用 `--allow-untested-native-edit`。

模型优先级：用户明确单次指定（`--model`）> 当前服务商的长期偏好 > 对应默认值。旧 `.panghu-image-models.json` 顶层偏好继续用于胖狐 AI；新增 `nbility` 独立配置，不覆盖旧偏好。`--show-model-config` 查看配置；`--set-text-model` / `--set-edit-model` 修改当前服务商长期偏好，必要时显式传入 `--provider`。对于 GIF/SVG，若长期静态模型不兼容则采用 2.6 推荐模型；用户单次明确指定不兼容模型时告知，禁止静默替换。

## 尺寸、画质和输出

普通静态图片默认 4K + high，结合用途选择尺寸：

- 电脑壁纸/横屏封面：3840x2160；手机锁屏/竖屏短视频：2160x3840。
- 竖版海报/小红书：2448x3264；方形头像/贴纸：2880x2880。
- 透明背景 Logo/贴纸：适当尺寸 + `--background transparent`，JPEG 自动改用 PNG。
- GIF/SVG：`--size auto`，分别用 `--output_format gif/svg`。保留原生文件，不转换成静态位图；GIF 若返回多版本，全部保存，优先展示尺寸较大的版本。SVG 通过保守安全检查后才发送；不执行含脚本、外部资源或不安全元素的 SVG。

用户未指定尺寸时无需反复确认。4K 实测返回 3838x2160，保留实际结果并告知偏差；仅用户明确要求精确尺寸时使用 `--exact-size` 在比例接近时本地调整。不要因微小偏差重复付费生成。实际文件编码决定扩展名；显式静态格式请求可在本地转换。不要把长提示词机械截断为 1000 字符（已实测 1360 字符通过）；超长被明确拒绝时由 Agent 保留原意精简，确认原任务未被接受后再提交。

## 内部调用方式（普通用户不可见）

统一入口：`python scripts/generate.py`，技能根目录运行。参数详见 [references/api-notes.md](references/api-notes.md)；真实 Nbility 合同、测试边界及恢复说明见 [references/nbility-api.md](references/nbility-api.md)。提示词模板见 [references/prompt-templates.md](references/prompt-templates.md)。

- 文生图：`--prompt`；单图编辑：再加 `--image`；多图：主图 `--image`，每张额外参考图独立重复 `--image-extra`。不得把多张图塞入同一字段。支持 JPG/JPEG、PNG、WebP；输入 MIME 按原文件格式校验。
- 质量、尺寸、背景、格式使用 `--quality`、`--size`、`--background`、`--output_format`。默认保存到 `生成结果/`；自定义路径 `--save`。`--no-save` 仅对普通静态 URL 输出允许跳过下载，原生 GIF/SVG、Base64 和精确尺寸任务仍需保存验证。
- `--dry-run --prompt ...` 仅显示脱敏参数，绝不发送生成请求；`--list-models` 查询当前 Key 可用模型（只读）。

## 安全切换与恢复（强制规则）

1. 自动模式下，主站缺 Key 时使用已配置的备用站。主站明确在受理前拒绝请求（例如认证错误、明确额度或模型权限错误），且备用站支持该任务时，最多切换一次。用户显式指定站点、禁用切换、明确指定不兼容 2.6 模型、GIF/SVG 时不降级。无明确单次模型要求的普通图，可临时使用备用站对应 2.5 模型；不修改长期偏好。
2. 请求超时、连接异常、502/504、未知错误、内容审核拒绝均不自动重复 POST 或切换。已经取得服务端任务 ID 时坚持原站点查询。即使任务最终失败，若扣费/退款未被确认也不自动切换。禁止通过其他站点绕过审核。
3. Nbility 使用异步提交及 GET 轮询；默认轮询上限 1800 秒。胖狐 AI 保留同步调用。脚本会把本地任务 ID、站点、状态、服务端任务 ID、结果和保存记录保存在私有 `.tasks/tasks.sqlite3`。任务记录可能包含提示词、路径及图片链接，禁止分享或提交 Git。
4. 下载失败、轮询超时、进程中断时，优先 `--list-tasks` 查找原任务并运行 `--resume LOCAL_ID`（省略 ID 默认最近任务）。如果有 Nbility 服务端任务 ID 但本地记录缺失，使用 `--resume-task TASK_ID`，仍只执行 GET 查询。禁止把恢复命令改成重新生成。没有任务 ID 或已知结果、受理状态不明确时，告知用户到原站点确认，禁止盲目重试。
5. 所有下载结果校验真实编码、尺寸、GIF 帧数、透明通道与 SVG 安全性。单个文件失败保留其他成功文件，恢复时仅补下载缺失/损坏文件。失败的下载不能当作生图失败触发切换。

## 成功后的交付

如果聊天平台支持图片发送，直接发送已验证的文件；否则提供文件路径。GIF 保留完整动画，SVG 保留矢量原文件。告知实际结果数量、尺寸（必要时）、模型或站点切换及异常偏差；不要暴露密钥、接口实现、原始任务日志。费用仅在接口返回可信扣费字段或用户提供账单时报告，不猜测实际扣费。生成失败时按明确原因说明，并优先恢复已有任务。
