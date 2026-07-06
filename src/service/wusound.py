from __future__ import annotations

import base64
import mimetypes
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin

import requests

import config
from exceptions import CustomError, CustomException
from src.utils.logger import logger


def get_wusound_voice_options() -> Dict[str, Any]:
    """Fetch voice roles already available in the current Wusound account."""
    if not _api_key():
        return {
            "configured": False,
            "options": [],
            "message": "Missing WUSOUND_API_KEY",
        }

    url = _endpoint(config.WUSOUND_VOICES_PATH)
    try:
        response = requests.get(url, headers=_headers(), timeout=config.WUSOUND_TIMEOUT)
        response.raise_for_status()
    except requests.RequestException as exc:
        raise CustomException(
            CustomError.PARAM_VALIDATION_FAILED,
            f"悟声角色列表获取失败：{_truncate(str(exc), 300)}",
        ) from exc

    data = _json_response(response)
    voices = _extract_list(data)
    return {
        "configured": True,
        "options": [_normalize_voice(item) for item in voices if isinstance(item, dict)],
        "message": "",
        "raw_count": len(voices),
    }


def synthesize_wusound(
    *,
    text: str,
    output_path: Path,
    voice_id: str,
    style_id: Optional[str] = None,
    speech_rate: float = 1.0,
) -> None:
    """Generate speech with Wusound and save it as a wav file."""
    if not _api_key():
        raise CustomException(
            CustomError.PARAM_VALIDATION_FAILED,
            "缺少 WUSOUND_API_KEY，请在后端 .env 中设置悟声 API Key。",
        )
    if not voice_id:
        raise CustomException(CustomError.PARAM_VALIDATION_FAILED, "请选择悟声语音角色。")

    content: Dict[str, Any] = {
        "voiceId": voice_id,
        "text": text,
        "promptId": style_id or "default",
        "preset": "balance",
        "break_clone": True,
        "language": "zh",
        "vivid": False,
        "emo_switch": [0, 0, 0, 0, 0],
        "speechRate": _normalize_speech_rate(speech_rate),
        "flash": False,
        "stream": False,
        "seed": -1,
    }
    payload: Dict[str, Any] = {
        "contents": [content],
        "srt": False,
    }

    url = _endpoint(config.WUSOUND_GENERATE_PATH)
    logger.info("Creating Wusound async TTS task: endpoint=%s voice_id=%s chars=%d", url, voice_id, len(text))
    try:
        response = requests.post(url, headers=_headers(), json=payload, timeout=config.WUSOUND_TIMEOUT)
        response.raise_for_status()
    except requests.Timeout as exc:
        raise CustomException(CustomError.AUDIO_ADD_FAILED, "悟声语音生成超时，请稍后重试或缩短文案。") from exc
    except requests.RequestException as exc:
        detail = _response_preview(getattr(exc, "response", None)) or str(exc)
        raise CustomException(CustomError.AUDIO_ADD_FAILED, f"悟声语音生成失败：{_truncate(detail, 500)}") from exc

    task = _json_response(response).get("data")
    if not isinstance(task, dict) or not task.get("id"):
        raise CustomException(CustomError.AUDIO_ADD_FAILED, f"悟声异步任务创建失败：{_truncate(response.text, 500)}")

    task = _poll_wusound_task(str(task["id"]))
    audio_url = _extract_task_audio_url(task)
    source_path = _save_audio_url(audio_url, output_path)
    if source_path != output_path:
        _convert_to_wav(source_path, output_path)

    if not output_path.exists() or output_path.stat().st_size <= 0:
        raise CustomException(CustomError.AUDIO_ADD_FAILED, "悟声语音生成失败：未得到有效音频文件。")


def _api_key() -> str:
    return (config.WUSOUND_API_KEY or os.getenv("WUSOUND_API_KEY") or "").strip()


def _api_base() -> str:
    return (config.WUSOUND_API_BASE or os.getenv("WUSOUND_API_BASE") or "").strip()


def _headers() -> Dict[str, str]:
    key = _api_key()
    auth_value = f"{config.WUSOUND_AUTH_PREFIX} {key}".strip() if config.WUSOUND_AUTH_PREFIX else key
    headers = {
        "Accept": "application/json, audio/*;q=0.9, */*;q=0.8",
        "Content-Type": "application/json",
    }
    headers[config.WUSOUND_AUTH_HEADER or "Authorization"] = auth_value
    return headers


def _endpoint(path_or_url: str) -> str:
    value = str(path_or_url or "").strip()
    if value.startswith(("http://", "https://")):
        return value
    base = _api_base()
    if not base:
        raise CustomException(CustomError.PARAM_VALIDATION_FAILED, "Missing WUSOUND_API_BASE")
    return urljoin(base.rstrip("/") + "/", value.lstrip("/"))


def _json_response(response: requests.Response) -> Dict[str, Any]:
    try:
        data = response.json()
    except ValueError as exc:
        raise CustomException(
            CustomError.PARAM_VALIDATION_FAILED,
            f"悟声返回不是 JSON：{_truncate(response.text, 300)}",
        ) from exc
    return data if isinstance(data, dict) else {"data": data}


def _extract_list(data: Any) -> List[Any]:
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return []
    for key in ("data", "items", "list", "voices", "records", "results"):
        value = data.get(key)
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            nested = _extract_list(value)
            if nested:
                return nested
    return []


def _normalize_voice(item: Dict[str, Any]) -> Dict[str, Any]:
    display_id = item.get("id") or item.get("voice_id") or item.get("voiceId") or item.get("uuid")
    generate_id = item.get("idForGenerate") or item.get("id_for_generate") or item.get("generate_id") or display_id
    if not item.get("idForGenerate") and item.get("from") == "market" and display_id:
        generate_id = f"market:{display_id}"
    name = item.get("name") or item.get("title") or item.get("nickname") or item.get("display_name") or generate_id
    metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    styles = _extract_styles(item)
    return {
        "id": str(generate_id or ""),
        "label": str(name or "未命名角色"),
        "description": str(item.get("description") or item.get("desc") or metadata.get("description") or ""),
        "avatar": item.get("avatar") or item.get("avatar_url") or item.get("cover") or metadata.get("avatar") or "",
        "styles": styles,
        "raw": {**item, "display_id": display_id, "generate_id": generate_id},
    }


def _extract_styles(item: Dict[str, Any]) -> List[Dict[str, str]]:
    metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    raw_styles = (
        item.get("styles")
        or item.get("style_list")
        or item.get("voice_styles")
        or metadata.get("prompts")
        or []
    )
    if not isinstance(raw_styles, list):
        return []
    styles = []
    for style in raw_styles:
        if not isinstance(style, dict):
            continue
        style_id = style.get("id") or style.get("style_id") or style.get("styleId") or style.get("prompt_id")
        label = style.get("name") or style.get("title") or style.get("label") or style_id
        if style_id:
            styles.append({"id": str(style_id), "label": str(label or style_id)})
    return styles


def _poll_wusound_task(task_id: str) -> Dict[str, Any]:
    url = _endpoint(f"{config.WUSOUND_GENERATE_PATH.rstrip('/')}/{task_id}")
    deadline = time.monotonic() + max(10, int(config.WUSOUND_TIMEOUT))
    interval = max(1.0, float(getattr(config, "WUSOUND_POLL_INTERVAL_SECONDS", 3)))
    last_task: Dict[str, Any] = {}

    while time.monotonic() < deadline:
        try:
            response = requests.get(url, headers=_headers(), timeout=config.WUSOUND_TIMEOUT)
            response.raise_for_status()
        except requests.RequestException as exc:
            detail = _response_preview(getattr(exc, "response", None)) or str(exc)
            raise CustomException(CustomError.AUDIO_ADD_FAILED, f"悟声任务查询失败：{_truncate(detail, 500)}") from exc

        task = _json_response(response).get("data")
        if isinstance(task, dict):
            last_task = task
            status = str(task.get("status") or "").lower()
            if status == "generated":
                return task
            if status in {"failed", "fail", "error", "canceled", "cancelled"}:
                raise CustomException(CustomError.AUDIO_ADD_FAILED, f"悟声异步生成失败：{_truncate(str(task), 500)}")

        time.sleep(interval)

    raise CustomException(CustomError.AUDIO_ADD_FAILED, f"悟声异步生成超时，最后状态：{_truncate(str(last_task), 500)}")


def _extract_task_audio_url(task: Dict[str, Any]) -> str:
    metadata = task.get("metadata") if isinstance(task.get("metadata"), dict) else {}
    contents = metadata.get("contents")
    if isinstance(contents, list):
        for item in contents:
            if isinstance(item, dict):
                audio = item.get("audio") or item.get("audio_url") or item.get("audioUrl")
                if isinstance(audio, str) and audio.strip():
                    return audio.strip()

    audio = _find_string(task, ("audio", "audio_url", "audioUrl", "url", "download_url", "file_url", "fileUrl"))
    if audio:
        return audio

    raise CustomException(CustomError.AUDIO_ADD_FAILED, f"悟声异步任务未返回音频地址：{_truncate(str(task), 500)}")


def _save_audio_url(audio_url: str, output_path: Path) -> Path:
    try:
        audio_response = requests.get(audio_url, timeout=config.WUSOUND_TIMEOUT)
        audio_response.raise_for_status()
    except requests.RequestException as exc:
        detail = _response_preview(getattr(exc, "response", None)) or str(exc)
        raise CustomException(CustomError.AUDIO_ADD_FAILED, f"悟声音频下载失败：{_truncate(detail, 500)}") from exc

    suffix = _suffix_from_content_type(audio_response.headers.get("Content-Type", "")) or Path(audio_url).suffix or ".mp3"
    target = output_path if suffix.lower() == ".wav" else output_path.with_suffix(suffix)
    target.write_bytes(audio_response.content)
    return target


def _save_audio_response(response: requests.Response, output_path: Path) -> Path:
    content_type = response.headers.get("Content-Type", "")
    if content_type.startswith("audio/") or content_type.startswith("application/octet-stream"):
        suffix = _suffix_from_content_type(content_type) or output_path.suffix or ".wav"
        target = output_path if suffix.lower() == ".wav" else output_path.with_suffix(suffix)
        target.write_bytes(response.content)
        return target

    data = _json_response(response)
    audio_url = _find_string(data, ("audio", "audio_url", "audioUrl", "url", "download_url", "file_url", "fileUrl"))
    if audio_url:
        audio_response = requests.get(audio_url, timeout=config.WUSOUND_TIMEOUT)
        audio_response.raise_for_status()
        suffix = _suffix_from_content_type(audio_response.headers.get("Content-Type", "")) or Path(audio_url).suffix or ".mp3"
        target = output_path if suffix.lower() == ".wav" else output_path.with_suffix(suffix)
        target.write_bytes(audio_response.content)
        return target

    audio_base64 = _find_string(data, ("audio_base64", "audioBase64", "base64"))
    if audio_base64:
        if "," in audio_base64 and audio_base64.strip().startswith("data:"):
            audio_base64 = audio_base64.split(",", 1)[1]
        try:
            decoded = base64.b64decode(audio_base64)
        except Exception as exc:
            raise CustomException(CustomError.AUDIO_ADD_FAILED, "悟声返回的 base64 音频无法解析。") from exc
        output_path.write_bytes(decoded)
        return output_path

    raise CustomException(CustomError.AUDIO_ADD_FAILED, f"悟声返回中未找到音频地址或音频内容：{_truncate(str(data), 500)}")


def _find_string(data: Any, keys: tuple[str, ...]) -> Optional[str]:
    if isinstance(data, dict):
        for key in keys:
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        for value in data.values():
            found = _find_string(value, keys)
            if found:
                return found
    elif isinstance(data, list):
        for item in data:
            found = _find_string(item, keys)
            if found:
                return found
    return None


def _suffix_from_content_type(content_type: str) -> Optional[str]:
    content_type = (content_type or "").split(";", 1)[0].strip().lower()
    if content_type == "audio/wav" or content_type == "audio/x-wav":
        return ".wav"
    if content_type == "audio/mpeg":
        return ".mp3"
    return mimetypes.guess_extension(content_type)


def _normalize_speech_rate(value: float) -> float:
    try:
        rate = float(value)
    except (TypeError, ValueError):
        rate = 1.0
    return max(0.5, min(2.0, round(rate, 3)))


def _convert_to_wav(source_path: Path, output_path: Path) -> None:
    ffmpeg = _ffmpeg_path()
    if not ffmpeg:
        raise CustomException(CustomError.AUDIO_ADD_FAILED, "悟声返回非 wav 音频，但未找到 ffmpeg，无法转码。")
    result = subprocess.run(
        [ffmpeg, "-y", "-i", str(source_path), "-ac", "1", "-ar", "44100", str(output_path)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if result.returncode != 0:
        raise CustomException(CustomError.AUDIO_ADD_FAILED, f"悟声音频转 wav 失败：{_truncate(result.stderr, 500)}")


def _ffmpeg_path() -> Optional[str]:
    configured = os.getenv("FFMPEG_PATH", "").strip()
    candidates = [
        configured,
        str(Path(config.PROJECT_ROOT) / "tools" / "ffmpeg.exe"),
        str(Path(config.PROJECT_ROOT).parent / "video-use" / ".venv" / "Scripts" / "ffmpeg.exe"),
        str(
            Path(config.PROJECT_ROOT).parent
            / "video-edit-agent"
            / ".python_packages"
            / "static_ffmpeg"
            / "bin"
            / "win32"
            / "ffmpeg.exe"
        ),
        "ffmpeg",
    ]
    for candidate in candidates:
        if not candidate:
            continue
        try:
            result = subprocess.run(
                [candidate, "-version"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if result.returncode == 0:
                return candidate
        except Exception:
            continue
    return None


def _response_preview(response: Optional[requests.Response]) -> str:
    if response is None:
        return ""
    return f"HTTP {response.status_code}: {_truncate(response.text, 500)}"


def _truncate(value: Any, limit: int) -> str:
    text = str(value or "")
    return text if len(text) <= limit else text[:limit] + "..."
