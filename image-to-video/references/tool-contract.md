# 图生视频自带脚本 CLI 契约

本文件是「image-to-video 技能自带脚本 `scripts/i2v_tool.py`」与 Skill 编排之间的对齐契约，供脚本维护者与 Skill 编排共同遵守。

脚本随 Skill zip 包一起上传（目录结构：根目录 `SKILL.md` + `references/` + `scripts/`），由 ADP 运行环境直接执行，**不在控制台单独创建自定义代码工具**。Skill 侧不硬编码任何 PluginId、ToolId、请求地址或密钥；凭证只从 ADP 运行环境变量读取。

## 1. 脚本职责

- 以统一 CLI 封装图生视频「提交任务 + 查询任务」两段式调用，内置三个 provider：
  - `hunyuan`（**默认**）：腾讯云混元自有路径，`SubmitHunyuanToVideoJob` / `DescribeHunyuanToVideoJob`；仅 720p；Prompt 必填 ≤200 字符；不支持模型与时长（固定 5 秒）；
  - `hunyuan-general`：腾讯云混元通用能力路径，`SubmitImageToVideoGeneralJob` / `DescribeImageToVideoGeneralJob`；480p / 720p / 1080p，Fps 16/24/30（默认 30）；Prompt 可选；
  - `dashscope`：阿里云百炼 DashScope wan 系 i2v 模型，支持模型与时长。
- 混元两条路径共用端点 `vclm.tencentcloudapi.com`（API 版本 `2024-05-23`，TC3-HMAC-SHA256 签名，service 名 `vclm`，纯标准库实现；`X-TC-Region` 必填且仅支持 `ap-guangzhou`，脚本已固定）。
- 凭证只从环境变量读取，绝不写入代码、Skill、提示词或聊天记录：
  - 混元两条路径（共用）：`TENCENTCLOUD_SECRET_ID` / `TENCENTCLOUD_SECRET_KEY`（临时密钥另加 `TENCENTCLOUD_SESSION_TOKEN`；区域无需配置，服务仅支持 `ap-guangzhou`）；
  - DashScope：`DASHSCOPE_API_KEY`。
  - 缺失对应环境变量时，脚本返回 `AuthError`，不发起真实请求。
- 脚本不保存用户图片；图片以 URL 形式透传给底层 API。
- 采用 provider 适配器架构：每个提供商实现 `submit` / `query` 两个适配器函数并在脚本内 `PROVIDERS` 注册表登记；接入新模型时新增适配器即可，统一输出结构不变。

## 2. CLI 参数定义

### 2.1 公共参数

| 参数 | 必填 | 取值 | 说明 |
| --- | --- | --- | --- |
| `--action` | 是 | `submit` / `query` | 提交生成任务 / 轮询同一任务状态 |
| `--provider` | 否 | `hunyuan`（默认）/ `hunyuan-general` / `dashscope` | 服务提供商；以后接入新模型时扩展本枚举 |
| `--timeout` | 否 | 整数秒，默认 60 | 单次 HTTP 请求超时 |

### 2.2 submit — 提交生成任务

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `--image-url` | 是 | 公网 HTTP(S) 或 `oss://` 图片地址（优先原始带签名 ADP/COS URL，原样透传）；不接受 base64 或本地路径 |
| `--prompt` | hunyuan 必填 | 画面运动与镜头描述；`hunyuan` 路径必填且 ≤200 utf-8 字符，其余路径可选 |
| `--resolution` | 否 | `hunyuan` 仅 `720P`；`hunyuan-general` / `dashscope` 支持 `480P` / `720P` / `1080P`，默认 `720P` |
| `--fps` | 否 | 帧率，仅 `hunyuan-general` 支持：`16` / `24` / `30`，默认 `30` |
| `--model` | 否 | 模型名，仅 `dashscope` 支持（默认 `wan2.7-i2v`）；混元两条路径官方接口无 Model 字段，传入返回 `InvalidArguments` |
| `--duration` | 否 | 视频时长（整数），仅 `dashscope` 支持；混元两条路径官方接口无 Duration 字段（固定 5 秒），传入返回 `InvalidArguments`。dashscope 本地校验：非空时必须为正数且 ≤30 |

### 2.3 query — 查询任务状态

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `--task-id` | 是 | submit 返回的任务标识（混元为 `Response.JobId` 雪花 ID 字符串）；脚本前置校验仅允许字母、数字、`-`、`_`。必须轮询同一任务，轮询间隔不少于 5 秒 |
| `--provider` | 否 | 必须与 submit 时一致（默认 `hunyuan`） |

### 2.4 调用示例

```bash
# 提交（默认混元自有路径；Prompt 必填）
python scripts/i2v_tool.py --action submit --image-url "https://.../a.jpg" \
    --prompt "镜头缓慢推进"

# 提交（混元通用能力：1080P + 24 帧）
python scripts/i2v_tool.py --action submit --provider hunyuan-general \
    --image-url "https://.../a.jpg" --resolution 1080P --fps 24

# 提交（DashScope 指定模型与时长）
python scripts/i2v_tool.py --action submit --provider dashscope \
    --model wan2.7-i2v --duration 5 --image-url "https://.../a.jpg"

# 轮询（provider 须与提交时一致）
python scripts/i2v_tool.py --action query --task-id <JobId>
```

## 3. 统一输出结构（5 字段信封）

- 成功：退出码 `0`，**stdout** 输出完整信封；
- 失败：退出码 `2`，**stderr** 输出完整信封（`ok=false`、`status=FAILED`）。

```json
{
  "ok": true,
  "task_id": "xxxxxxxx",
  "status": "SUCCEEDED",
  "video_url": "https://.../result.mp4",
  "error": null
}
```

失败示例：

```json
{
  "ok": false,
  "task_id": "",
  "status": "FAILED",
  "video_url": "",
  "error": {"code": "ContentBlocked", "message": "FailedOperation.ModerationFailed：内容审核拒绝"}
}
```

状态枚举统一为 `PENDING` / `RUNNING` / `SUCCEEDED` / `FAILED` / `CANCELED`：混元原生状态 `WAIT` / `RUN` / `FAIL` / `DONE` 由适配器映射到该枚举（未识别状态按 `RUNNING` 处理），脚本不输出枚举之外的值。混元 DONE 时视频地址取 `ResultVideoUrl`（**有效期 24 小时**）；FAIL 时失败原因取 `ErrorCode` / `ErrorMessage`。

## 4. 错误码约定（6 类）

| code | 含义 | Skill 应对 |
| --- | --- | --- |
| `InvalidArguments` | 入参缺失或取值非法（图片 URL、分辨率、帧率、task_id 格式、混元路径误传 model/duration、`FailedOperation.JobNotExist` / `JobNotFound`） | 修正参数或请用户调整 |
| `AuthError` | 缺少环境变量凭证、密钥无效、签名错误（`AuthFailure.SignatureFailure` / `SignatureExpire`；客户端时间戳与服务器相差超 5 分钟签名必失败） | 说明是 ADP 环境变量凭证配置问题，不向用户索要密钥 |
| `QuotaError` | 额度、并发限制（HTTP 429 按状态码直判；`RequestLimitExceeded` / `RequestLimitExceeded.JobNumExceed` 可重试） | 提交前限流可串行重试最多 2 次；额度不足不重试 |
| `ContentBlocked` | 内容审核拒绝（`FailedOperation.ModerationFailed`） | 简要说明，不复述敏感内容 |
| `Timeout` | HTTP 超时或任务长期未完成 | 按上限最多重新提交 1 次 |
| `ServiceError` | 其他云服务异常或响应结构异常（含 `ResourceUnavailable.IsOpening` / `ResourcesSoldOut.ChargeStatusException` 开通/计费问题、`FailedOperation.DriverFailed` 等生成失败） | 报告真实错误，保留参数；开通/计费问题提示管理员处理 |

另有「能力不可用」（脚本缺失或执行环境异常）不属于脚本错误码，属于技能包部署问题，由管理员重新导入技能包解决。

## 5. Skill 侧调用纪律

- 提交成功拿到 `task_id` 后，只对该任务轮询 query；禁止并行重复 submit。
- 轮询间隔不少于 5 秒。
- 任务 `SUCCEEDED` 后禁止再次 submit 同一需求。
- 只有拿到非空 `video_url` 才向用户报告成功；混元结果链接 24 小时有效，须提醒用户及时下载。
- 生成耗时通常 1-5 分钟；等待超过 30 秒对用户最多补充一次进度。
- 混元路径不得传 `--model` / `--duration`（会被脚本拒绝）；用户要求指定模型或时长时先如实说明混元不支持，需要时切换 `dashscope`。
- 不向用户展示 `task_id`、内部 URL 签名参数等中间信息，除非排障需要。

## 6. 脚本内部适配要求（对维护者）

- 混元请求按官方真实字段实现：提交体 `Prompt` / `Image.Url` / `Resolution` / `Fps` / `LogoAdd`，查询体 `{"JobId": ...}`，状态映射 `WAIT/RUN/FAIL/DONE`，错误码映射见 `parameters.md` 第 7 节。
- TC3 签名 service 名为 `vclm`（不是 `hunyuan`）；签名 Date 由 `X-TC-Timestamp` 按 UTC+0 计算；`X-TC-Region` 固定 `ap-guangzhou`。
- DashScope `wan2.7-i2v`：底层 `input.media` 必须为数组 `[{"type": "first_frame", "url": "<image_url>"}]`；旧版模型（wan2.6 / wan2.2 / wanx2.1 等）必须为字符串 URL。适配由脚本完成，Skill 不感知。DashScope 提交/查询端点部署前请对照百炼官方最新文档确认。
- task_id 拼接查询 URL 时必须 URL 编码（`quote(task_id, safe='')`）。
- 模型不支持的参数组合应返回 `InvalidArguments`，不得臆造接口或参数。
- 风险提示：腾讯云计费文档载明混元相关功能将逐步迁移至 TokenHub，原平台停止新增模型能力，已购服务可继续使用。
