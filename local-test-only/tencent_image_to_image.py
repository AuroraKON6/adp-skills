#!/usr/bin/env python3
"""Call Tencent Cloud AIArt ImageToImage with only Python's standard library."""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import hmac
import json
import os
from pathlib import Path
import sys
import time
from typing import Dict, Tuple
import urllib.error
import urllib.request


HOST = "aiart.tencentcloudapi.com"
SERVICE = "aiart"
ACTION = "ImageToImage"
VERSION = "2022-12-29"
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".webp"}
MAX_BASE64_BYTES = 8 * 1024 * 1024

STYLES: Dict[str, str] = {
    "104": "水彩画",
    "107": "卡通插画",
    "116": "3D 卡通",
    "201": "日系动漫",
    "203": "唯美古风",
    "210": "2.5D 动画",
    "120": "木雕",
    "121": "黏土",
    "123": "清新日漫",
    "124": "小人书插画",
    "125": "国风工笔",
    "126": "玉石",
    "127": "瓷器",
    "135": "毛毡（亚洲版）",
    "128": "毛毡（欧美版）",
    "129": "美式复古",
    "130": "蒸汽朋克",
    "131": "赛博朋克",
    "132": "素描",
    "133": "莫奈花园",
    "134": "厚涂手绘",
}

ALIASES = {
    "水彩": "104",
    "watercolor": "104",
    "卡通": "107",
    "插画": "107",
    "cartoon": "107",
    "3d": "116",
    "3d卡通": "116",
    "动漫": "201",
    "日漫": "201",
    "anime": "201",
    "古风": "203",
    "唯美古风": "203",
    "2.5d": "210",
    "2.5d动画": "210",
    "木雕": "120",
    "黏土": "121",
    "粘土": "121",
    "清新日漫": "123",
    "小人书": "124",
    "连环画": "124",
    "国画": "125",
    "国风": "125",
    "工笔": "125",
    "玉石": "126",
    "瓷器": "127",
    "毛毡亚洲": "135",
    "毛毡欧美": "128",
    "复古": "129",
    "美式复古": "129",
    "蒸汽朋克": "130",
    "steampunk": "130",
    "赛博朋克": "131",
    "cyberpunk": "131",
    "素描": "132",
    "sketch": "132",
    "莫奈": "133",
    "印象派": "133",
    "厚涂": "134",
    "油画": "134",
}


def json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def fail(message: str, *, code: str = "SkillError", request_id: str = "") -> int:
    print(
        json_text({"ok": False, "error": {"code": code, "message": message}, "request_id": request_id}),
        file=sys.stderr,
    )
    return 2


def normalize_style(value: str) -> Tuple[str, str]:
    raw = value.strip()
    if raw in STYLES:
        return raw, STYLES[raw]

    normalized = raw.lower().replace(" ", "").replace("-", "").replace("_", "")
    for style_id, name in STYLES.items():
        if normalized == name.lower().replace(" ", ""):
            return style_id, name
    style_id = ALIASES.get(normalized)
    if style_id:
        return style_id, STYLES[style_id]
    raise ValueError(f"不支持的风格：{value}。请先使用 --list-styles 查看官方风格。")


def encode_input(value: str) -> Dict[str, str]:
    if value.startswith("https://") or value.startswith("http://"):
        return {"InputUrl": value}

    path = Path(value).expanduser().resolve()
    if not path.is_file():
        raise ValueError(f"输入图片不存在：{path}")
    if path.suffix.lower() not in ALLOWED_EXTENSIONS:
        raise ValueError("仅支持 jpg、jpeg、png、bmp、tiff、webp 图片。")

    raw = path.read_bytes()
    encoded_size = ((len(raw) + 2) // 3) * 4
    if encoded_size >= MAX_BASE64_BYTES:
        raise ValueError("图片 Base64 编码后必须小于 8 MB，请先压缩图片。")
    return {"InputImage": base64.b64encode(raw).decode("ascii")}


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sign_request(payload: bytes, secret_id: str, secret_key: str, timestamp: int) -> str:
    date = dt.datetime.fromtimestamp(timestamp, dt.timezone.utc).strftime("%Y-%m-%d")
    canonical_headers = (
        "content-type:application/json; charset=utf-8\n"
        f"host:{HOST}\n"
        f"x-tc-action:{ACTION.lower()}\n"
    )
    signed_headers = "content-type;host;x-tc-action"
    canonical_request = "\n".join(
        ["POST", "/", "", canonical_headers, signed_headers, sha256_hex(payload)]
    )
    credential_scope = f"{date}/{SERVICE}/tc3_request"
    string_to_sign = "\n".join(
        ["TC3-HMAC-SHA256", str(timestamp), credential_scope, sha256_hex(canonical_request.encode("utf-8"))]
    )

    secret_date = hmac.new(("TC3" + secret_key).encode("utf-8"), date.encode("utf-8"), hashlib.sha256).digest()
    secret_service = hmac.new(secret_date, SERVICE.encode("utf-8"), hashlib.sha256).digest()
    secret_signing = hmac.new(secret_service, b"tc3_request", hashlib.sha256).digest()
    signature = hmac.new(secret_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    return (
        "TC3-HMAC-SHA256 "
        f"Credential={secret_id}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )


def request_image(payload_object: Dict[str, object], timeout: int) -> Dict[str, object]:
    secret_id = os.getenv("TENCENTCLOUD_SECRET_ID", "").strip()
    secret_key = os.getenv("TENCENTCLOUD_SECRET_KEY", "").strip()
    if not secret_id or not secret_key:
        missing = []
        if not secret_id:
            missing.append("TENCENTCLOUD_SECRET_ID")
        if not secret_key:
            missing.append("TENCENTCLOUD_SECRET_KEY")
        raise RuntimeError("缺少环境变量：" + "、".join(missing))

    timestamp = int(time.time())
    payload = json_text(payload_object).encode("utf-8")
    headers = {
        "Authorization": sign_request(payload, secret_id, secret_key, timestamp),
        "Content-Type": "application/json; charset=utf-8",
        "Host": HOST,
        "X-TC-Action": ACTION,
        "X-TC-Version": VERSION,
        "X-TC-Timestamp": str(timestamp),
        "X-TC-Region": os.getenv("TENCENTCLOUD_REGION", "ap-guangzhou").strip() or "ap-guangzhou",
    }
    session_token = os.getenv("TENCENTCLOUD_SESSION_TOKEN", "").strip()
    if session_token:
        headers["X-TC-Token"] = session_token

    request = urllib.request.Request(
        f"https://{HOST}", data=payload, headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"腾讯云 HTTP {exc.code}：{body[:1000]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"无法连接腾讯云接口：{exc.reason}") from exc

    try:
        return json.loads(body)
    except json.JSONDecodeError as exc:
        raise RuntimeError("腾讯云返回了无法解析的响应。") from exc


def detect_extension(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    return ".jpg"


def save_result(encoded: str, output: str | None, style_id: str) -> Path:
    if encoded.startswith("data:") and "," in encoded:
        encoded = encoded.split(",", 1)[1]
    try:
        data = base64.b64decode(encoded, validate=True)
    except Exception as exc:
        raise RuntimeError("接口返回的图片 Base64 无法解码。") from exc

    extension = detect_extension(data)
    if output:
        path = Path(output).expanduser().resolve()
        if not path.suffix or path.suffix.lower() not in {extension, ".jpeg" if extension == ".jpg" else extension}:
            path = path.with_suffix(extension)
    else:
        path = (Path.cwd() / f"stylized-{style_id}-{int(time.time())}{extension}").resolve()

    if path.exists():
        raise FileExistsError(f"输出文件已存在，拒绝覆盖：{path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Tencent Hunyuan image stylization")
    parser.add_argument("--input", help="Local image path or public HTTP(S) URL")
    parser.add_argument("--style", help="Official style name, alias, or numeric style ID")
    parser.add_argument(
        "--prompt",
        default="保持原图主体、构图和主要细节，仅进行艺术风格转换",
        help="Positive prompt, up to 256 characters",
    )
    parser.add_argument("--negative-prompt", default="", help="Negative prompt, up to 256 characters")
    parser.add_argument("--strength", type=float, default=0.7, help="Value in (0, 1]")
    parser.add_argument(
        "--resolution",
        choices=["origin", "768:768", "768:1024", "1024:768"],
        default="origin",
    )
    parser.add_argument("--enhance", action="store_true", help="Enable image quality enhancement")
    parser.add_argument("--restore-face", type=int, default=0, choices=range(0, 7))
    parser.add_argument("--output", help="New output file path; existing files are never overwritten")
    parser.add_argument("--timeout", type=int, default=240, help="HTTP timeout in seconds")
    parser.add_argument("--list-styles", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.list_styles:
        print(json.dumps([{"id": key, "name": value} for key, value in STYLES.items()], ensure_ascii=False, indent=2))
        return 0
    if not args.input or not args.style:
        return fail("必须同时提供 --input 和 --style。", code="InvalidArguments")
    if not 0 < args.strength <= 1:
        return fail("--strength 必须在 (0, 1] 范围内。", code="InvalidArguments")
    if len(args.prompt) > 256 or len(args.negative_prompt) > 256:
        return fail("prompt 和 negative-prompt 各不能超过 256 个字符。", code="InvalidArguments")

    try:
        style_id, style_name = normalize_style(args.style)
        payload: Dict[str, object] = {
            **encode_input(args.input),
            "Prompt": args.prompt,
            "Styles": [style_id],
            "ResultConfig": {"Resolution": args.resolution},
            "LogoAdd": 1,
            "Strength": args.strength,
            "RspImgType": "base64",
            "EnhanceImage": 1 if args.enhance else 0,
            "RestoreFace": args.restore_face,
        }
        if args.negative_prompt:
            payload["NegativePrompt"] = args.negative_prompt

        result = request_image(payload, args.timeout)
        response = result.get("Response", {})
        if not isinstance(response, dict):
            return fail("腾讯云响应结构异常。", code="InvalidResponse")
        request_id = str(response.get("RequestId", ""))
        error = response.get("Error")
        if isinstance(error, dict):
            return fail(
                str(error.get("Message", "腾讯云接口调用失败。")),
                code=str(error.get("Code", "TencentCloudError")),
                request_id=request_id,
            )
        image = response.get("ResultImage")
        if not isinstance(image, str) or not image:
            return fail("腾讯云响应中没有 ResultImage。", code="InvalidResponse", request_id=request_id)

        output_path = save_result(image, args.output, style_id)
        print(
            json.dumps(
                {
                    "ok": True,
                    "output_path": str(output_path),
                    "request_id": request_id,
                    "style": {"id": style_id, "name": style_name},
                    "strength": args.strength,
                    "resolution": args.resolution,
                    "enhance": bool(args.enhance),
                    "restore_face": args.restore_face,
                    "ai_label": True,
                },
                ensure_ascii=False,
            )
        )
        return 0
    except (ValueError, RuntimeError, FileExistsError) as exc:
        return fail(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
