# AI Visual Co-Pilot 工具契约

## 部署边界

ADP 云端不能访问开发者电脑的 `localhost`。如需调用本项目后端，应先把服务部署为受保护的公网 HTTPS 服务，再由管理员注册 ADP Plugin/Tool 并在 Agent 上显式绑定。

生产接入前至少应具备：

- HTTPS、服务端认证、租户隔离和请求审计；
- API Key 只存在于服务端密钥管理或 ADP 工具认证配置；
- 上传类型、像素、字节数、远程下载和超时限制；
- 持久化且可并发的会话/版本存储；
- 对象存储或带时效签名的图片 URL；
- 后台任务、幂等键和长耗时模型任务状态查询。

当前本地开发版使用原子写入的 JSON 版本表，可在单机重启后恢复，但不提供跨进程锁、数据库事务或多租户隔离；它适合单机联调，不应直接作为多副本 ADP 生产版本库。

## 推荐的 ADP Tool 划分

认证字段不暴露给 Agent。Tool 参数使用清晰的业务字段，避免让 Agent拼接原始 HTTP 请求。

本项目已提供 JSON 适配路径 `/api/v1/adp/*`，对应 Schema 见 `adp-plugin-openapi.yaml`。部署时必须配置 `ADP_TOOL_TOKEN` 与 `PUBLIC_BASE_URL`，并在 ADP 插件认证中把 Token 作为隐藏的 `X-Visual-Copilot-Token` 请求头。画笔 Mask 还需把 ADP 文件服务的精确 HTTPS 主机配置到 `ADP_MASK_ALLOWED_HOSTS`；不要和模型结果的 `IMAGE_DOWNLOAD_ALLOWED_HOSTS` 混用。不要把 Token 写进 Schema、Skill 或 Agent 指令。

### `visual_generate`

输入：

```json
{
  "prompt": "商业海报提示词",
  "size": "1024*1024",
  "model": "wan2.7-image",
  "allow_fallback": false
}
```

输出至少包含 `session_id`、`current_version` 和 `generation.provider`。`generation.is_fallback=true` 时不得称为真实模型结果。

### `visual_edit`

输入：

```json
{
  "session_id": "真实会话 ID",
  "parent_version_id": "真实父版本 ID",
  "user_instruction": "去掉选区内的杯子",
  "roi_bbox": {"ymin": 200, "xmin": 300, "ymax": 650, "xmax": 720},
  "mask_url": "可选；后端可访问的 HTTPS PNG Mask URL",
  "engine": "auto"
}
```

JSON 适配层负责把 `roi_bbox` 转换为后端表单字段，并在有 `mask_url` 时安全下载后转换成内部 `mask_base64`。不要让 LLM 生成大段 Base64。

可选引擎包含 `wan2.7`、`comfyui`、`sdxl`、`flux` 与 `local-preview`，但 Agent 必须以 `visual_engines` 的实时 `available` 为准。`wan2.7` 使用云端 ROI 编辑，返回的 `execution.engine` 必须仍由后端确认。

输出至少包含：

```json
{
  "version": {
    "version_id": "v2_xxxxxx",
    "parent_version_id": "v1_xxxxxx",
    "image_url": "https://..."
  },
  "intent": {"action_type": "OBJECT_REMOVE"},
  "execution": {
    "engine": "opencv-telea",
    "requested_engine": "auto",
    "is_fallback": false,
    "mask_source": "brush",
    "warnings": []
  },
  "diff_slider_url": "https://.../parent.png"
}
```

### `visual_history`

输入 `session_id`，输出全部不可变版本节点。回退操作只选择一个已有 `version_id` 作为当前版本；随后编辑会从该节点创建新分支。

### `visual_engines`

无输入，返回每个 Inpainting 引擎的 `id`、显示名与 `available`。Agent 只能选择 `available=true` 的项。

## 本地 REST 映射

开发版端点位于 `/api/v1`：

- `POST /sessions/init`
- `POST /upload`
- `POST /generate-text2image`
- `POST /smart-edit`（`multipart/form-data`）
- `GET /history/{session_id}`
- `GET /engines`
- `GET /health`

不要把本地地址、API Key 或服务端 Base URL写入 Skill 包。环境与认证属于部署配置。

ADP JSON 映射：

- `POST /api/v1/adp/generate` → `visual_generate`
- `POST /api/v1/adp/edit` → `visual_edit`
- `GET /api/v1/adp/history/{session_id}` → `visual_history`
- `GET /api/v1/adp/engines` → `visual_engines`

所有图片引用必须由适配层基于 `PUBLIC_BASE_URL` 返回绝对 HTTPS URL。若未配置公网地址或隐藏认证，端点返回 503，不降级为匿名访问。
