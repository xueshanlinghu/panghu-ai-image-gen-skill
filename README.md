# 胖狐 AI 图片生成技能 v2.0.2

Hermes Agent 图片生成 Skill，支持 Nbility 主站与胖狐 AI 备用站。文生图默认 GPT Image 2.6 Flare，图生图默认 GPT Image 2.6 Sunburst。支持 4K、透明背景、多图参考、原生 GIF/SVG、异步任务及恢复。保留 v1.4.1 的模型偏好和命令入口。

## 安装及配置

Python 3.9+，Windows / macOS / Linux。

```bash
mkdir -p ~/.hermes/skills/media/
cd ~/.hermes/skills/media/
git clone https://github.com/xueshanlinghu/panghu-ai-image-gen-skill.git panghu-ai-image-gen-skill
cd panghu-ai-image-gen-skill
pip install -r requirements.txt
```

安装目录统一为 `~/.hermes/skills/media/panghu-ai-image-gen-skill/`，与 GitHub 仓库名一致。`SKILL.md` 中的 `name: panghu-ai-image-gen` 是内部技能标识，继续保留以兼容已有安装，无需将目录重命名。Windows 用户使用对应的用户目录。

从 `.env.example` 复制出 `.env`（Windows PowerShell 可用 `Copy-Item .env.example .env`），填写真实 Key：

```env
NBILITY_API_KEY=
PANGHU_API_KEY=
IMAGE_PROVIDER=auto
IMAGE_AUTO_FALLBACK=true
```

Nbility 注册及获取 Key：[https://surl.id/1uNmg07bP1](https://surl.id/1uNmg07bP1)。普通分组即可，4K 无需额外配置密钥。仅配置胖狐 AI 的老用户仍能正常使用；已有两个 Key 时默认 Nbility。请勿提交或分享 `.env`、`.tasks/` 或真实 Key。

已有安装升级时备份原目录、`.env` 和 `.panghu-image-models.json`，覆盖代码文件但保留本地配置及生成结果，然后 `pip install -r requirements.txt`。首次配置后执行 `python scripts/generate.py --check-config`。

## 常见用法

直接对 Hermes 说：“帮我生成一张4K雪山壁纸”“把这张图的小猫变成白色，其他地方不变”“参考第二张图的风格，保持第一张人物不变”“生成一只狐狸跳跃的 GIF”“生成一个 SVG 矢量狐狸 Logo”“恢复刚才断开的图片任务”。

## 手动调用

```bash
# 不发送付费请求，检查配置及模型映射
python scripts/generate.py --check-config
python scripts/generate.py --list-models
python scripts/generate.py --dry-run --prompt "雪山"

# 文生图 / 多图编辑
python scripts/generate.py --prompt "雪山壁纸" --size 3840x2160
python scripts/generate.py --prompt "保留主图人物，参考第二张图的服装" --image main.jpg --image-extra reference.png

# 原生 GIF / SVG（文生图实测通过，尺寸自动）
python scripts/generate.py --prompt "蓝色小球循环弹跳" --output_format gif
python scripts/generate.py --prompt "简约狐狸矢量Logo" --output_format svg

# 显式指定模型或站点（指定站点不自动切换）
python scripts/generate.py --prompt "产品海报" --model gpt-image-2-6-sunburst
python scripts/generate.py --prompt "产品海报" --provider panghu

# 修改长期偏好（各服务商独立）
python scripts/generate.py --provider nbility --set-text-model gpt-image-2-6-flare --set-edit-model gpt-image-2-6-sunburst
python scripts/generate.py --provider panghu --set-text-model gpt-image-2.5-flare
python scripts/generate.py --show-model-config

# 断点恢复：只查询原任务/重新下载，不提交新生图请求
python scripts/generate.py --list-tasks
python scripts/generate.py --resume
python scripts/generate.py --resume LOCAL_TASK_ID
python scripts/generate.py --resume-task NBILITY_TASK_ID
```

`--provider auto` 默认优先 Nbility；`--no-fallback` 可禁止单次故障切换。仅在明确受理前拒绝且备用站兼容时切换，任何超时、未知状态、已取得任务 ID、内容审核拒绝或下载失败都不会触发重复生成。用户指定 2.6、GIF 或 SVG 时不会自动降级为 2.5/位图。详情见 [API 说明](references/api-notes.md)。

显式指定输出尺寸时，两个站点均要求宽高为正整数且为 16 的倍数、最长边 ≤3840、总像素 ≤8294400；`--dry-run` 和正式生成共用本地校验，非法尺寸不会提交生成请求。`size=auto` 保持可用，参考图和服务端实际返回尺寸不受这项请求校验限制。

普通静态图片默认 3840x2160 + high；实测服务端有 2 像素偏差时保留原尺寸。需要精确像素可使用 `--exact-size`（比例偏差超过 1% 时不强制拉伸）。GIF/SVG 默认 `size=auto`；GIF 的多个返回文件会全部保存。SVG 仅保存通过保守安全检查的静态矢量内容。GIF/SVG 的参考图编辑输出尚未实测，默认不启用。

## 测试

离线测试不需要 Key、不会发起真实请求。GitHub Actions 对 Python 3.9、3.10、3.11、3.12 执行语法检查、CLI 启动及回归测试：

```bash
python -m unittest discover -s tests -v
```

真实接口集成验收（仅在确认付费后执行，默认五个生成任务）：

```bash
python tests/live_smoke.py --run-paid
```

该脚本验证 4K、双参考图编辑、透明背景、GIF、SVG 以及 GET-only 恢复，使用独立本地测试目录。发回 `live-test-results/<本次目录>/report.json` 即可；不要分享 `.tasks/` 或 `.env`。`--cases 4k,gif` 可缩小付费测试范围。若有中断，使用 `python tests/live_smoke.py --resume live-test-results/<本次目录>` 仅恢复既有任务。真实调用费用以站点账单为准。

## 测试边界

2026-12-02 的 Nbility API 实测覆盖 2.6 Flare/Sunburst、普通分组 4K、单图与多图编辑、透明 PNG、1360 字符提示词、GIF（两文件、每个 9 帧）、SVG 和任务查询恢复。新版已使用脱敏响应样本和模拟异常回归验证；最终 Hermes/真实 Key 集成仍需在具备外网的本地环境完成。其他模型的实际生成、WebP/JPEG 输出转换、备用站真实调用及具体账单应按需进一步验证。

## 许可证

MIT License © 2026 雪山凌狐
