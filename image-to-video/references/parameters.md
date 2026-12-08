# 图生视频参数与状态机参考

混元两条路径的事实均经腾讯云官方文档核实（端点 `vclm.tencentcloudapi.com`、API 版本 `2024-05-23`、TC3 签名 service 名 `vclm`、区域仅支持 `ap-guangzhou`），直接采用；DashScope 部分提取自原「图生视频项目」实际实现，端点一致性仍建议部署前对照百炼最新文档确认。

## 1. 提供商与路径

| 提供商（`--provider`） | 地位 | 底层接口 | 说明 |
| --- | --- | --- | --- |
| 腾讯云混元自有 `hunyuan` | **默认** | 提交 `SubmitHunyuanToVideoJob`（30 次/秒，默认并发 1）/ 查询 `DescribeHunyuanToVideoJob`（20 次/秒） | 仅 720p；Prompt 必填 ≤200 utf-8 字符；不支持指定模型与时长（固定 5 秒） |
| 腾讯云混元通用能力 `hunyuan-general` | 可选（需 480p/1080p 或帧率时） | 提交 `SubmitImageToVideoGeneralJob`（20 次/秒）/ 查询 `DescribeImageToVideoGeneralJob` | 480p / 720p / 1080p；Fps 16/24/30（默认 30）；Prompt 可选；同样不支持模型与时长 |
| 阿里云百炼 DashScope `dashscope` | 扩展位 | DashScope 异步视频生成接口 | 8 个 i2v 模型，代表模型 `wan2.7-i2v`，另有 wan2.6 / wan2.2 / wanx2.1 等旧版系列；支持 `--model` 与 `--duration` |

- 默认提供商：`hunyuan`；需要更高分辨率/帧率时用 `hunyuan-general`；用户明确要求 wan 系模型时用 `dashscope`。
- 混元两条路径**无 Model 字段、无 Duration 字段**（Model/Duration 只存在于腾讯云第三方接入接口 Kling/Vidu，本技能不实现）；生成时长固定 5 秒（计费表佐证）。
- 接入新提供商：在 `scripts/i2v_tool.py` 新增 provider 适配器并在 `PROVIDERS` 注册表登记。

## 2. 混元提交请求字段（真实字段表）

### 2.1 `hunyuan`（SubmitHunyuanToVideoJob）

| 字段 | 必填 | 取值 | 说明 |
| --- | --- | --- | --- |
| `Prompt` | 是 | ≤200 utf-8 字符 | 画面运动与镜头描述 |
| `Image` | 是 | 结构体：`Url` 或 `Base64` 二选一（本脚本一律传 Url） | url ≤10MB；格式 jpg/png/jpeg/webp/bmp/tiff；单边 50~5000 像素；长宽比 1:4~4:1 |
| `Resolution` | 否 | 仅 `720p` | 默认 720p |
| `LogoAdd` | 否 | 0/1 | 默认 1 加水印；本脚本在 `I2V_WATERMARK=1` 时传 1，否则传 0 |
| `LogoParam` | 否 | 水印参数结构 | 本脚本不传，用官方默认 |

### 2.2 `hunyuan-general`（SubmitImageToVideoGeneralJob）

| 字段 | 必填 | 取值 | 说明 |
| --- | --- | --- | --- |
| `Image` | 是 | 结构体：`Url` 与 `Base64` 至少一个，都给则以 Url 为准（本脚本一律传 Url） | url ≤8MB |
| `Prompt` | 否 | 文本 | 可选 |
| `Resolution` | 否 | `480p` / `720p` / `1080p` | — |
| `Fps` | 否 | `16` / `24` / `30` | 默认 30 |
| `LogoAdd` / `LogoParam` | 否 | 同上 | 同上 |

### 2.3 混元响应字段

| 阶段 | 字段 | 说明 |
| --- | --- | --- |
| 提交 | `Response.JobId` | 雪花 ID 字符串，作为 task_id 轮询 |
| 查询 | `Status` | 枚举 **WAIT / RUN / FAIL / DONE** |
| 查询 | `ErrorCode` / `ErrorMessage` | FAIL 时 ErrorCode 非空（如 `FailedOperation.DriverFailed`） |
| 查询 | `ResultVideoUrl` | 仅 DONE 有值，**有效期 24 小时** |

## 3. DashScope 图片参数格式（勿混用）

| 模型代际 | 参数格式 |
| --- | --- |
| `wan2.7-i2v`（新版） | `input.media` 为**数组**：`[{"type": "first_frame", "url": "<图片URL>"}]` |
| 旧版模型（wan2.6 / wan2.2 / wanx2.1 等） | `input.media` 为**字符串**：`"oss://..."` 或公网 URL |

脚本按所选模型自动选择格式；Skill 只需传 `image_url` 与 `model`，格式适配由脚本负责。

## 4. 输入图片要求

- 混元自有路径：jpg/png/jpeg/webp/bmp/tiff，url ≤10MB，单边 50~5000 像素，长宽比 1:4~4:1。
- 混元通用能力路径：url ≤8MB。
- DashScope：png/jpg/jpeg/gif/webp；原项目限制上传不超过 16 MB。
- 图生视频 API **不接收 base64 或本地文件路径**（脚本一律传 URL），必须提供公网可达 URL 或 `oss://` URL。
- ADP 场景：优先直接使用用户上传图片已有的原始带签名 ADP/COS URL；仅在没有可用 URL 且入口不能读取本地文件时调用一次 `FileToURL`。

## 5. CLI 生成参数取值与默认值

| 参数 | hunyuan | hunyuan-general | dashscope |
| --- | --- | --- | --- |
| `--prompt` | **必填**，≤200 字符 | 可选 | 可选 |
| `--resolution` | 仅 `720P` | `480P` / `720P` / `1080P`，默认 `720P` | `480P` / `720P` / `1080P`，默认 `720P` |
| `--fps` | 不支持 | `16` / `24` / `30`，默认 `30` | 不支持 |
| `--model` | 不支持（传入返回 InvalidArguments） | 不支持（同左） | 支持，默认 `wan2.7-i2v` |
| `--duration` | 不支持（固定 5 秒，传入返回 InvalidArguments） | 不支持（同左） | 支持；本地校验为正数且 ≤30 |
| 视频时长 | 固定 5 秒 | 固定 5 秒 | 随模型而定 |

## 6. 异步任务状态机

统一状态枚举（脚本把各提供商原生状态映射到该枚举，不输出枚举外的值）：

```text
PENDING ──► RUNNING ──► SUCCEEDED      （成功）
                  └──► FAILED          （失败）
                  └──► CANCELED        （已取消，仅 DashScope 出现）
```

- 混元原生状态映射：`WAIT` → PENDING、`RUN` → RUNNING、`DONE` → SUCCEEDED、`FAIL` → FAILED；未识别状态按 RUNNING 处理。
- 提交成功后返回任务标识（混元为 JobId），必须用同一 task_id 轮询，禁止重复提交。
- 生成耗时通常 1-5 分钟；轮询间隔不少于 5 秒（混元查询限频 20 次/秒，足够）。
- 混元 DONE 后视频地址在 `ResultVideoUrl`（24 小时有效）；FAIL 时失败原因取 `ErrorCode` / `ErrorMessage`。
- DashScope：`SUCCEEDED` 后视频地址在 `output.video_url`；部分模型返回在 `output.results[0].url`，两处都兼容。失败原因来自 `output.message` 或 `task_metrics.FAILED`。

## 7. 混元错误码映射（官方错误码表）

| 官方 ErrorCode | 含义 | 契约错误码 | Skill 应对 |
| --- | --- | --- | --- |
| `FailedOperation.ModerationFailed` | 内容审核拒绝 | ContentBlocked | 简要说明，不复述敏感内容 |
| `RequestLimitExceeded` / `RequestLimitExceeded.JobNumExceed` | 限流（可重试） | QuotaError | 串行重试最多 2 次 |
| `ResourceUnavailable.IsOpening` / `ResourcesSoldOut.ChargeStatusException` | 服务未开通 / 计费异常 | ServiceError | 说明需管理员在腾讯云开通混元生视频服务 |
| `FailedOperation.JobNotExist` / `JobNotFound` | 任务不存在 | InvalidArguments | 核对 task_id，不重复轮询 |
| `AuthFailure.SignatureFailure` / `SignatureExpire` | 鉴权失败（注意：客户端时间戳与服务器相差超 5 分钟签名必失败，Date 按 UTC+0 计算） | AuthError | 说明是凭证/时钟配置问题，不向用户索要密钥 |
| HTTP 429 | 限流 | QuotaError | 按状态码直判 |

通用契约错误码 6 类：InvalidArguments / AuthError / QuotaError / ContentBlocked / Timeout / ServiceError，应对方式见 SKILL.md「失败分类与处理」。另有「能力不可用」（脚本缺失/执行环境异常）属于技能包部署问题，由管理员重新导入技能包解决。

## 8. 轮询与重试上限（与 SKILL.md 一致）

- 提交后只轮询同一任务；任务成功后禁止重复提交。
- 轮询间隔不少于 5 秒。
- 任务创建前的并发/额度限制：串行重试最多 2 次。
- 任务明确返回 FAIL / FAILED，或超时后：整个请求最多重新创建 1 个任务。
- 结果 URL 访问失败：用同一 URL 重试 1 次，不重跑已成功的生成任务。
- 等待超过 30 秒时，对用户最多补充一次进度，不逐条播报内部过程。

## 9. 风险提示

腾讯云计费文档载明：混元相关功能将逐步迁移至 TokenHub，原平台停止新增模型能力，已购服务可继续使用。交付与运维沟通时应如实告知。
