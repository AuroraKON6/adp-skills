# 08 · ADP 技能包（Skill Pack）

面向腾讯云智能体开发平台（ADP）Claw 模式编写的四个技能包，以及联调时使用的素材目录。每个技能包均为「`SKILL.md` 说明 + `references/` 参考文档 + 可选 `scripts/` 可执行脚本」结构，可直接作为 ADP 技能安装包上传。

## 技能目录

| 技能 | 版本 | 作用 | 关键参考 |
| --- | --- | --- | --- |
| `generate-poster` | 1.0.0 | 把自然语言需求整理成可执行的海报方案，调用应用内已挂载的图片生成工具出图；负责需求补全、文案层级、版式比例、提示词与结果核验 | `references/poster-design-guide.md`、`references/tool-runtime-guide.md` |
| `image-to-video` | 1.0.0 | 自带 `scripts/i2v_tool.py`（纯标准库 + TC3-HMAC-SHA256 签名），图片转 5 秒短视频；可选混元通用能力（480p/1080p、指定帧率）与 DashScope 扩展 | `references/parameters.md`、`references/tool-contract.md` |
| `stylize-image` | 1.0.0 | 使用 ADP 原生 `image.hy` 图生图能力，把照片转成动漫、水彩、国风、素描、赛博朋克等风格 | `references/styles.md`、`references/api-constraints.md` |
| `visual-copilot` | 1.2.0 | 编排多轮局部改图：圈选区域、画笔遮罩、图钉定位、精确改字、物体消除、局部替换、版本回退与前后对比 | `references/edit-contract.md`、`references/adp-plugin-openapi.yaml`、`references/smoke-tests.md` |

三个历史版本 `visual-copilot` 1.0.0 / 1.1.0 / 1.2.0 的差异集中在能力披露规则、真实框选编辑跑通与 JSON Tool 适配层，当前工作副本为 1.2.0。

## 其它目录

| 目录 | 说明 |
| --- | --- |
| `frontend-assets/` | 应用图标等前端静态资源 |
| `live-test/` | 真实调用链路的联调截图与测试输入图 |
| `local-test-only/` | 早期本地验证脚本与已废弃的外部 API 版本（仅供参考，不再使用） |
| `adp-*.png` | ADP 控制台技能安装与配置过程截图 |

## 约定

- 任何技能都不读取、不索取、不硬编码密钥；凭证只从 ADP 运行环境变量读取。
- 根目录的 `*.zip` 是可直接上传到 ADP 的成品安装包（与源码一并保留），便于下载即用；需要重新打包时进各技能目录自行压缩。
- 技能只调用应用内真实挂载的工具，工具未提供某能力时不宣称具备该能力。
