#!/usr/bin/env python3
"""image-to-video 技能自带脚本：图生视频统一 CLI（混元默认 + 多 provider 扩展）。

本脚本随 Skill zip 包上传（scripts/i2v_tool.py），由 ADP 运行环境直接执行，
无需在控制台单独创建自定义代码工具。仅使用 Python 标准库。

提供商（--provider）：
- hunyuan（默认）：腾讯云混元自有图生视频
  SubmitHunyuanToVideoJob / DescribeHunyuanToVideoJob；仅 720p；提示词必填
  且 ≤200 字符；不支持指定模型与时长（官方接口无 Model/Duration 字段，
  生成时长固定 5 秒）。
- hunyuan-general：腾讯云混元通用能力图生视频
  SubmitImageToVideoGeneralJob / DescribeImageToVideoGeneralJob；
  支持 480p / 720p / 1080p 与帧率 Fps（16 / 24 / 30，默认 30）；
  提示词可选；同样不支持指定模型与时长。
- dashscope：阿里云百炼 DashScope wan 系 i2v 模型，支持 --model / --duration。

混元两条路径共用端点 vclm.tencentcloudapi.com（API 版本 2024-05-23，
TC3-HMAC-SHA256 签名，service 名 vclm），X-TC-Region 仅支持 ap-guangzhou。
接入新模型/新提供商时，新增一个 provider 适配器并在 PROVIDERS 注册即可。

安全要求：
- 密钥只从环境变量读取，严禁写入代码、Skill、提示词：
  混元：TENCENTCLOUD_SECRET_ID / TENCENTCLOUD_SECRET_KEY
        （临时密钥可加 TENCENTCLOUD_SESSION_TOKEN）
  DashScope：DASHSCOPE_API_KEY
- 本脚本不保存用户图片，图片以 URL 形式透传给底层 API。

用法：
  i2v_tool.py --action submit --image-url <URL> [--provider hunyuan]
              --prompt 文本 [--resolution 720P] [--fps 30]
              [--model 模型名] [--duration N]   # model/duration 仅 dashscope
  i2v_tool.py --action query --task-id <TASK_ID> [--provider hunyuan]

输出约定（与 references/tool-contract.md 一致，成功/失败均为完整 5 字段信封）：
- 成功：stdout 输出 JSON {"ok": true, "task_id", "status", "video_url", "error": null}
- 失败：stderr 输出 JSON {"ok": false, "task_id": "", "status": "FAILED",
  "video_url": "", "error": {"code", "message"}} 且退出码 2

状态枚举统一为：PENDING / RUNNING / SUCCEEDED / FAILED / CANCELED；
混元原生状态枚举为 WAIT / RUN / FAIL / DONE，由适配器映射到统一枚举，
不输出枚举之外的值。混元完成后 ResultVideoUrl 有效期 24 小时。

风险提示：腾讯云计费文档载明混元相关功能将逐步迁移至 TokenHub，原平台停止
新增模型能力，已购服务可继续使用；接口细节以腾讯云官方文档为准。
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# ---------------------------------------------------------------------------
# 公共约定
# ---------------------------------------------------------------------------

TASK_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
ALLOWED_RESOLUTIONS = {"480P", "720P", "1080P"}
ALLOWED_FPS = {16, 24, 30}

ERROR_CODES = ("InvalidArguments", "AuthError", "QuotaError",
               "ContentBlocked", "Timeout", "ServiceError")


def json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def fail(message: str, *, code: str = "ServiceError", task_id: str = "") -> int:
    """失败输出：与契约一致的完整 5 字段信封，写入 stderr 并返回退出码 2。"""
    print(
        json_text({"ok": False, "task_id": task_id, "status": "FAILED",
                   "video_url": "", "error": {"code": code, "message": message}}),
        file=sys.stderr,
    )
    return 2


def emit(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False))


def watermark_enabled() -> bool:
    """水印开关：环境变量 I2V_WATERMARK=1 强制开启；未显式开启时默认关闭。"""
    return os.getenv("I2V_WATERMARK", "0").strip() == "1"


# ---------------------------------------------------------------------------
# 腾讯云混元（vclm 端点，hunyuan 与 hunyuan-general 两条路径共用）
# ---------------------------------------------------------------------------

# 官方事实（腾讯云官方文档核实）：混元图生视频走 vclm 端点而非 hunyuan 端点，
# API 版本 2024-05-23，TC3 签名 service 名 vclm，X-TC-Region 仅支持 ap-guangzhou。
VCLM_HOST = "vclm.tencentcloudapi.com"
VCLM_SERVICE = "vclm"
VCLM_VERSION = "2024-05-23"
VCLM_REGION = "ap-guangzhou"

# 混元自有路径（默认 provider=hunyuan）
HUNYUAN_SUBMIT_ACTION = "SubmitHunyuanToVideoJob"
HUNYUAN_QUERY_ACTION = "DescribeHunyuanToVideoJob"
HUNYUAN_PROMPT_MAX_CHARS = 200  # 官方限制：Prompt ≤200 utf-8 字符

# 混元通用能力路径（provider=hunyuan-general）
GENERAL_SUBMIT_ACTION = "SubmitImageToVideoGeneralJob"
GENERAL_QUERY_ACTION = "DescribeImageToVideoGeneralJob"
GENERAL_DEFAULT_FPS = 30


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def vclm_sign(payload: bytes, action: str, secret_id: str,
              secret_key: str, timestamp: int) -> str:
    """TC3-HMAC-SHA256 签名（纯标准库，service=vclm）。

    注意：签名用 Date 由 X-TC-Timestamp 按 UTC+0 计算；客户端时间戳与服务器
    相差超过 5 分钟时签名必然失败（表现为 AuthFailure.SignatureFailure）。
    """
    date = dt.datetime.fromtimestamp(timestamp, dt.timezone.utc).strftime("%Y-%m-%d")
    canonical_headers = (
        "content-type:application/json; charset=utf-8\n"
        f"host:{VCLM_HOST}\n"
        f"x-tc-action:{action.lower()}\n"
    )
    signed_headers = "content-type;host;x-tc-action"
    canonical_request = "\n".join(
        ["POST", "/", "", canonical_headers, signed_headers, sha256_hex(payload)]
    )
    credential_scope = f"{date}/{VCLM_SERVICE}/tc3_request"
    string_to_sign = "\n".join(
        ["TC3-HMAC-SHA256", str(timestamp), credential_scope,
         sha256_hex(canonical_request.encode("utf-8"))]
    )
    secret_date = hmac.new(("TC3" + secret_key).encode("utf-8"),
                           date.encode("utf-8"), hashlib.sha256).digest()
    secret_service = hmac.new(secret_date, VCLM_SERVICE.encode("utf-8"),
                              hashlib.sha256).digest()
    secret_signing = hmac.new(secret_service, b"tc3_request", hashlib.sha256).digest()
    signature = hmac.new(secret_signing, string_to_sign.encode("utf-8"),
                         hashlib.sha256).hexdigest()
    return (
        "TC3-HMAC-SHA256 "
        f"Credential={secret_id}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )


def vclm_get_credentials() -> tuple[str, str]:
    secret_id = os.getenv("TENCENTCLOUD_SECRET_ID", "").strip()
    secret_key = os.getenv("TENCENTCLOUD_SECRET_KEY", "").strip()
    if not secret_id or not secret_key:
        missing = [name for name, value in (
            ("TENCENTCLOUD_SECRET_ID", secret_id),
            ("TENCENTCLOUD_SECRET_KEY", secret_key)) if not value]
        raise PermissionError("缺少环境变量：" + "、".join(missing) +
                              "，请由管理员在 ADP 环境变量中配置。")
    return secret_id, secret_key


def classify_vclm_error(status_code: int, code: str, message: str) -> str:
    """腾讯云 vclm 错误码映射为契约错误码（官方错误码表核实）。"""
    # HTTP 429（限流/额度）按状态码直接判定，不依赖响应体关键词。
    if status_code == 429:
        return "QuotaError"
    raw = f"{code} {message}"
    text = raw.lower()
    # 鉴权失败：AuthFailure.SignatureFailure / SignatureExpire 等
    if ("authfailure" in text or "signatureexpire" in text
            or "unauthorizedoperation" in text):
        return "AuthError"
    # 限流：RequestLimitExceeded / RequestLimitExceeded.JobNumExceed（可重试）
    if "requestlimitexceeded" in text:
        return "QuotaError"
    # 内容审核拒绝：FailedOperation.ModerationFailed
    if "moderationfailed" in text or "审核" in message:
        return "ContentBlocked"
    # 任务不存在：FailedOperation.JobNotExist / JobNotFound
    if "jobnotexist" in text or "jobnotfound" in text:
        return "InvalidArguments"
    # 开通/计费问题：ResourceUnavailable.IsOpening /
    # ResourcesSoldOut.ChargeStatusException
    if ("resourceunavailable.isopening" in text
            or "resourcessoldout.chargestatusexception" in text
            or "charge" in text or "arrears" in text):
        return "ServiceError"
    if "invalidparameter" in text or "invalidparameter" in code.lower():
        return "InvalidArguments"
    return "ServiceError"


def vclm_request(action: str, payload_object: dict, timeout: int) -> dict:
    secret_id, secret_key = vclm_get_credentials()
    timestamp = int(time.time())
    payload = json_text(payload_object).encode("utf-8")
    headers = {
        "Authorization": vclm_sign(payload, action, secret_id, secret_key, timestamp),
        "Content-Type": "application/json; charset=utf-8",
        "Host": VCLM_HOST,
        "X-TC-Action": action,
        "X-TC-Version": VCLM_VERSION,
        "X-TC-Timestamp": str(timestamp),
        # 官方限制：该服务 X-TC-Region 必填且仅支持 ap-guangzhou。
        "X-TC-Region": VCLM_REGION,
    }
    session_token = os.getenv("TENCENTCLOUD_SESSION_TOKEN", "").strip()
    if session_token:
        headers["X-TC-Token"] = session_token

    request = urllib.request.Request(f"https://{VCLM_HOST}", data=payload,
                                     headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        code, message = "", raw[:500]
        try:
            data = json.loads(raw)
            err = data.get("Response", {}).get("Error") if isinstance(data, dict) else None
            if isinstance(err, dict):
                code = str(err.get("Code", ""))
                message = str(err.get("Message", raw[:500]))
        except json.JSONDecodeError:
            pass
        raise RuntimeError(json_text(
            {"code": classify_vclm_error(exc.code, code, message),
             "message": f"混元 HTTP {exc.code}：{message}"})) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(json_text(
            {"code": "Timeout", "message": f"无法连接混元接口：{exc.reason}"})) from exc
    except TimeoutError as exc:
        raise RuntimeError(json_text(
            {"code": "Timeout", "message": "混元请求超时"})) from exc

    try:
        return json.loads(body)
    except json.JSONDecodeError as exc:
        raise RuntimeError(json_text(
            {"code": "ServiceError", "message": "混元返回了无法解析的响应。"})) from exc


def vclm_check_response_error(data: dict) -> tuple[str, str] | None:
    """检查腾讯云通用 Response.Error；返回 (code, message) 或 None。"""
    response = data.get("Response", {}) if isinstance(data, dict) else {}
    if not isinstance(response, dict):
        return ("ServiceError", "混元响应结构异常。")
    err = response.get("Error")
    if isinstance(err, dict):
        code = str(err.get("Code", ""))
        message = str(err.get("Message", "混元接口调用失败。"))
        return (classify_vclm_error(200, code, message), message)
    return None


def vclm_reject_unsupported(args: argparse.Namespace) -> int | None:
    """混元两条路径均不支持指定模型与时长，显式传入时本地拒绝。"""
    if args.model:
        return fail("混元图生视频官方接口不支持指定模型（无 Model 字段），"
                    "请去掉 --model 参数；需要指定模型时可改用 "
                    "--provider dashscope。", code="InvalidArguments")
    if args.duration is not None:
        return fail("混元图生视频官方接口不支持指定时长（无 Duration 字段），"
                    "生成时长固定 5 秒；需要指定时长时可改用 "
                    "--provider dashscope。", code="InvalidArguments")
    return None


def vclm_submit_common(action: str, payload_object: dict,
                       args: argparse.Namespace) -> int:
    try:
        data = vclm_request(action, payload_object, args.timeout)
    except PermissionError as exc:
        return fail(str(exc), code="AuthError")
    except RuntimeError as exc:
        err = json.loads(str(exc))
        return fail(err["message"], code=err["code"])

    checked = vclm_check_response_error(data)
    if checked:
        return fail(checked[1], code=checked[0])

    response = data.get("Response", {})
    # 提交成功返回 Response.JobId（雪花 ID 字符串）。
    task_id = str(response.get("JobId", ""))
    if not task_id:
        return fail("混元提交成功但未返回任务标识（JobId），响应异常。",
                    code="ServiceError")
    emit({"ok": True, "task_id": task_id, "status": "PENDING",
          "video_url": "", "error": None})
    return 0


# ---------------------------------------------------------------------------
# 提供商一：腾讯云混元自有路径（默认 provider=hunyuan）
# ---------------------------------------------------------------------------


def hunyuan_submit(args: argparse.Namespace) -> int:
    rejected = vclm_reject_unsupported(args)
    if rejected is not None:
        return rejected
    # Prompt 必填且 ≤200 utf-8 字符（官方限制）。
    prompt = (args.prompt or "").strip()
    if not prompt:
        return fail("混元自有路径（SubmitHunyuanToVideoJob）要求 Prompt 必填"
                    "（≤200 utf-8 字符），请提供 --prompt；"
                    "不需要提示词时可改用 --provider hunyuan-general。",
                    code="InvalidArguments")
    if len(prompt) > HUNYUAN_PROMPT_MAX_CHARS:
        return fail(f"Prompt 超过 {HUNYUAN_PROMPT_MAX_CHARS} 字符上限"
                    "（混元官方限制），请精简描述。", code="InvalidArguments")
    # 分辨率仅支持 720p（官方限制，默认 720p）。
    if args.resolution.upper() != "720P":
        return fail("混元自有路径仅支持 720P；需要 480P / 1080P 时请改用 "
                    "--provider hunyuan-general。", code="InvalidArguments")

    payload_object: dict = {
        "Prompt": prompt,
        # Image 结构支持 Url 或 Base64；本脚本一律传 URL（≤10MB，
        # jpg/png/jpeg/webp/bmp/tiff，单边 50~5000 像素，长宽比 1:4~4:1）。
        "Image": {"Url": args.image_url},
        "Resolution": "720p",
        # LogoAdd 官方默认 1（加水印）；I2V_WATERMARK=1 时显式加水印，
        # 未显式开启时传 0 关闭水印，与脚本整体水印默认保持一致。
        "LogoAdd": 1 if watermark_enabled() else 0,
    }
    return vclm_submit_common(HUNYUAN_SUBMIT_ACTION, payload_object, args)


# ---------------------------------------------------------------------------
# 提供商二：腾讯云混元通用能力路径（provider=hunyuan-general）
# ---------------------------------------------------------------------------


def hunyuan_general_submit(args: argparse.Namespace) -> int:
    rejected = vclm_reject_unsupported(args)
    if rejected is not None:
        return rejected
    if args.fps is not None and args.fps not in ALLOWED_FPS:
        return fail("fps 只支持 16 / 24 / 30（默认 30）。", code="InvalidArguments")

    payload_object: dict = {
        # Image 必填，Url 与 Base64 至少一个（都给则以 Url 为准，url≤8MB）；
        # 本脚本一律传 URL。
        "Image": {"Url": args.image_url},
        "Resolution": args.resolution.lower(),
        "Fps": args.fps if args.fps is not None else GENERAL_DEFAULT_FPS,
        "LogoAdd": 1 if watermark_enabled() else 0,
    }
    if args.prompt:
        payload_object["Prompt"] = args.prompt
    return vclm_submit_common(GENERAL_SUBMIT_ACTION, payload_object, args)


# ---------------------------------------------------------------------------
# 混元查询（两条路径共用状态机：WAIT / RUN / FAIL / DONE）
# ---------------------------------------------------------------------------

# 官方状态枚举：WAIT / RUN / FAIL / DONE；映射到统一枚举，
# 未识别状态一律按进行中（RUNNING）处理，不输出枚举外的值。
VCLM_STATUS_MAP = {
    "WAIT": "PENDING",
    "RUN": "RUNNING",
    "DONE": "SUCCEEDED",
    "FAIL": "FAILED",
}


def vclm_query_common(action: str, args: argparse.Namespace) -> int:
    try:
        data = vclm_request(action, {"JobId": args.task_id}, args.timeout)
    except PermissionError as exc:
        return fail(str(exc), code="AuthError", task_id=args.task_id)
    except RuntimeError as exc:
        err = json.loads(str(exc))
        return fail(err["message"], code=err["code"], task_id=args.task_id)

    checked = vclm_check_response_error(data)
    if checked:
        return fail(checked[1], code=checked[0], task_id=args.task_id)

    response = data.get("Response", {}) if isinstance(data, dict) else {}
    if not isinstance(response, dict):
        return fail("混元响应结构异常。", code="ServiceError", task_id=args.task_id)

    raw_status = str(response.get("Status", ""))
    if not raw_status:
        return fail("混元响应缺少任务状态字段。",
                    code="ServiceError", task_id=args.task_id)
    status = VCLM_STATUS_MAP.get(raw_status.upper())
    if status is None:
        # 未识别但非空的状态按进行中处理，不向调用方泄露枚举外取值。
        status = "RUNNING"

    if status == "FAILED":
        # FAIL 时 ErrorCode 非空（如 FailedOperation.DriverFailed）。
        error_code = str(response.get("ErrorCode", "") or "")
        error_message = str(response.get("ErrorMessage", "") or "")
        message = f"{error_code}：{error_message}" if error_message else (
            error_code or "视频生成任务失败。")
        return fail(message, code=classify_vclm_error(200, error_code, error_message),
                    task_id=args.task_id)

    # DONE 时 ResultVideoUrl 才有值，且有效期 24 小时。
    video_url = str(response.get("ResultVideoUrl", ""))
    if status == "SUCCEEDED" and not video_url:
        return fail("任务成功但响应中没有视频地址（ResultVideoUrl）。",
                    code="ServiceError", task_id=args.task_id)

    emit({"ok": True, "task_id": args.task_id, "status": status,
          "video_url": video_url, "error": None})
    return 0


def hunyuan_query(args: argparse.Namespace) -> int:
    return vclm_query_common(HUNYUAN_QUERY_ACTION, args)


def hunyuan_general_query(args: argparse.Namespace) -> int:
    return vclm_query_common(GENERAL_QUERY_ACTION, args)


# ---------------------------------------------------------------------------
# 提供商三：阿里云百炼 DashScope（wan 系 i2v，扩展位）
# ---------------------------------------------------------------------------

# 待核实：提交/查询端点遵循 DashScope 异步视频生成接口惯例，
# 部署前请对照百炼官方最新文档确认。
DASHSCOPE_HOST = "https://dashscope.aliyuncs.com"
DASHSCOPE_SUBMIT_URL = f"{DASHSCOPE_HOST}/api/v1/services/aigc/video-generation/video-synthesis"
DASHSCOPE_DEFAULT_MODEL = "wan2.7-i2v"


def dashscope_get_api_key() -> str:
    api_key = os.getenv("DASHSCOPE_API_KEY", "").strip()
    if not api_key:
        raise PermissionError("缺少环境变量 DASHSCOPE_API_KEY，"
                              "请由管理员在 ADP 环境变量中配置。")
    return api_key


def classify_dashscope_error(status_code: int, code: str, message: str) -> str:
    """DashScope 错误映射为契约错误码。"""
    # HTTP 429（限流/额度）按状态码直接判定，不依赖响应体关键词。
    if status_code == 429:
        return "QuotaError"
    text = f"{code} {message}".lower()
    if (status_code in (401, 403) or "invalidapikey" in text or "accessdenied" in text
            or "unauthorized" in text):
        return "AuthError"
    if ("quota" in text or "throttling" in text or "insufficient" in text
            or "balance" in text or "arrears" in text):
        return "QuotaError"
    if ("datainspection" in text or "sensitiveword" in text or "audit" in text
            or "审核" in message):
        return "ContentBlocked"
    if "invalidparameter" in text or "invalidurl" in text or "unsupported" in text:
        return "InvalidArguments"
    return "ServiceError"


def dashscope_http_json(url: str, api_key: str, payload: bytes | None,
                        timeout: int) -> dict:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    if payload is not None:
        # DashScope 异步任务提交必须携带该头，表示创建异步任务。
        headers["X-DashScope-Async"] = "enable"
    request = urllib.request.Request(url, data=payload, headers=headers,
                                     method="POST" if payload is not None else "GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            data = json.loads(raw)
            err = data.get("error") if isinstance(data, dict) else None
            code = str(err.get("code", "")) if isinstance(err, dict) else ""
            message = str(err.get("message", raw[:500])) if isinstance(err, dict) else raw[:500]
        except json.JSONDecodeError:
            code, message = "", raw[:500]
        raise RuntimeError(json_text(
            {"code": classify_dashscope_error(exc.code, code, message),
             "message": f"DashScope HTTP {exc.code}：{message}"})) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(json_text(
            {"code": "Timeout", "message": f"无法连接 DashScope 接口：{exc.reason}"})) from exc
    except TimeoutError as exc:
        raise RuntimeError(json_text(
            {"code": "Timeout", "message": "DashScope 请求超时"})) from exc

    try:
        return json.loads(body)
    except json.JSONDecodeError as exc:
        raise RuntimeError(json_text(
            {"code": "ServiceError", "message": "DashScope 返回了无法解析的响应。"})) from exc


def dashscope_build_submit_payload(model: str, image_url: str, prompt: str,
                                   duration: int | None, resolution: str) -> dict:
    """按模型代际组装提交参数。

    wan2.7-i2v：input.media 为数组 [{"type": "first_frame", "url": ...}]
    旧版模型（wan2.6 / wan2.2 / wanx2.1 等）：input.media 为 URL 字符串
    """
    input_block: dict = {"media": [{"type": "first_frame", "url": image_url}]
                         if model.startswith("wan2.7") else image_url}
    if prompt:
        input_block["prompt"] = prompt

    parameters: dict = {"resolution": resolution}
    if duration is not None:
        parameters["duration"] = duration
    # 水印参数：原项目提交任务时包含；默认关闭，如需强制水印由工具配置决定。
    parameters["watermark"] = watermark_enabled()

    return {"model": model, "input": input_block, "parameters": parameters}


def dashscope_submit(args: argparse.Namespace) -> int:
    model = args.model or DASHSCOPE_DEFAULT_MODEL
    try:
        api_key = dashscope_get_api_key()
    except PermissionError as exc:
        return fail(str(exc), code="AuthError")

    payload = dashscope_build_submit_payload(model, args.image_url, args.prompt or "",
                                             args.duration, args.resolution)
    try:
        data = dashscope_http_json(DASHSCOPE_SUBMIT_URL, api_key,
                                   json_text(payload).encode("utf-8"), args.timeout)
    except RuntimeError as exc:
        err = json.loads(str(exc))
        return fail(err["message"], code=err["code"])

    output = data.get("output", {}) if isinstance(data, dict) else {}
    task_id = str(output.get("task_id", "")) if isinstance(output, dict) else ""
    if not task_id:
        return fail("DashScope 提交成功但未返回 task_id，响应异常。", code="ServiceError")
    emit({"ok": True, "task_id": task_id,
          "status": str(output.get("task_status", "PENDING")),
          "video_url": "", "error": None})
    return 0


def dashscope_query(args: argparse.Namespace) -> int:
    try:
        api_key = dashscope_get_api_key()
    except PermissionError as exc:
        return fail(str(exc), code="AuthError", task_id=args.task_id)

    query_url = f"{DASHSCOPE_HOST}/api/v1/tasks/{urllib.parse.quote(args.task_id, safe='')}"
    try:
        data = dashscope_http_json(query_url, api_key, None, args.timeout)
    except RuntimeError as exc:
        err = json.loads(str(exc))
        return fail(err["message"], code=err["code"], task_id=args.task_id)

    output = data.get("output", {}) if isinstance(data, dict) else {}
    if not isinstance(output, dict):
        return fail("DashScope 响应结构异常。", code="ServiceError",
                    task_id=args.task_id)
    status = str(output.get("task_status", ""))

    # task_status 为空/缺失属于响应异常，直接报 ServiceError，
    # 不输出契约枚举之外的状态值。
    if not status:
        return fail("DashScope 响应缺少 task_status 字段。",
                    code="ServiceError", task_id=args.task_id)

    if status == "FAILED" or status == "CANCELED":
        # 失败原因来自 output.message 或 task_metrics.FAILED。
        message = str(output.get("message", ""))
        metrics = output.get("task_metrics") or {}
        if isinstance(metrics, dict) and not message:
            message = str(metrics.get("FAILED", "任务失败"))
        return fail(message or "视频生成任务失败。",
                    code=classify_dashscope_error(200, "", message),
                    task_id=args.task_id)

    video_url = str(output.get("video_url", ""))
    if not video_url:
        results = output.get("results")
        if isinstance(results, list) and results and isinstance(results[0], dict):
            video_url = str(results[0].get("url", ""))

    if status == "SUCCEEDED" and not video_url:
        return fail("任务成功但响应中没有视频地址。",
                    code="ServiceError", task_id=args.task_id)

    emit({"ok": True, "task_id": args.task_id, "status": status,
          "video_url": video_url, "error": None})
    return 0


# ---------------------------------------------------------------------------
# provider 注册表：接入新模型时新增适配器函数并在本表注册即可
# ---------------------------------------------------------------------------

PROVIDERS = {
    "hunyuan": {"submit": hunyuan_submit, "query": hunyuan_query},
    "hunyuan-general": {"submit": hunyuan_general_submit,
                        "query": hunyuan_general_query},
    "dashscope": {"submit": dashscope_submit, "query": dashscope_query},
}

# 混元两条路径（共用 vclm 端点与凭证）
HUNYUAN_PROVIDERS = {"hunyuan", "hunyuan-general"}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="image-to-video 技能自带脚本（混元默认，多 provider 可扩展）")
    parser.add_argument("--action", required=True, choices=["submit", "query"],
                        help="submit=提交生成任务；query=轮询同一任务状态")
    parser.add_argument("--provider", choices=sorted(PROVIDERS), default="hunyuan",
                        help="服务提供商，默认 hunyuan（腾讯混元自有路径）；"
                             "hunyuan-general=混元通用能力（480p/720p/1080p、帧率）；"
                             "dashscope=阿里云百炼 wan 系 i2v")
    parser.add_argument("--image-url", help="公网 HTTP(S) 或 oss:// 图片地址（submit 必填）")
    parser.add_argument("--prompt", default="",
                        help="画面运动与镜头描述；混元自有路径必填且 ≤200 字符，"
                             "其余路径可选")
    parser.add_argument("--model", default="",
                        help="模型名，仅 dashscope 支持；混元两条路径官方接口"
                             "无 Model 字段，传入会被拒绝")
    parser.add_argument("--duration", type=int, default=None,
                        help="视频时长，仅 dashscope 支持；混元两条路径官方接口"
                             "无 Duration 字段（固定 5 秒），传入会被拒绝")
    parser.add_argument("--resolution", default="720P",
                        help="480P / 720P / 1080P，默认 720P；"
                             "混元自有路径仅支持 720P")
    parser.add_argument("--fps", type=int, default=None,
                        help="帧率，仅 hunyuan-general 支持：16 / 24 / 30，默认 30")
    parser.add_argument("--task-id", help="submit 返回的任务标识（query 必填）")
    parser.add_argument("--timeout", type=int, default=60, help="HTTP 超时秒数")
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    # 公共前置校验：非法输入本地即拒绝，不消耗真实 API 调用。
    if args.action == "submit":
        if not args.image_url:
            return fail("submit 必须提供 --image-url。", code="InvalidArguments")
        if not (args.image_url.startswith("http://")
                or args.image_url.startswith("https://")
                or args.image_url.startswith("oss://")):
            return fail("image_url 必须是公网 HTTP(S) 或 oss:// 地址；"
                        "图生视频 API 不接受 base64 或本地路径。",
                        code="InvalidArguments")
        if args.resolution.upper() not in ALLOWED_RESOLUTIONS:
            return fail("resolution 只支持 480P / 720P / 1080P。",
                        code="InvalidArguments")
        if args.provider == "dashscope":
            # duration 本地校验（仅 dashscope 支持）：非空时必须 >0 且不超过 30。
            if args.duration is not None and not (0 < args.duration <= 30):
                return fail("duration 必须为正数且不超过 30 秒。",
                            code="InvalidArguments")
    else:
        if not args.task_id:
            return fail("query 必须提供 --task-id。", code="InvalidArguments")
        # task_id 前置校验：仅允许字母、数字、-、_；非法输入直接拒绝。
        if not TASK_ID_PATTERN.match(args.task_id):
            return fail("task-id 仅允许字母、数字以及 - _ 字符。",
                        code="InvalidArguments")

    adapter = PROVIDERS[args.provider][args.action]
    return adapter(args)


if __name__ == "__main__":
    raise SystemExit(main())
