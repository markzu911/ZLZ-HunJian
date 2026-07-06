"""GLM-backed EDL planner.

The planner turns material analysis into a normalized editing decision list
that can be consumed by the existing CapCut/Jianying draft pipeline.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import requests

import config
from exceptions import CustomError, CustomException
from src.utils.logger import logger


VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".flv", ".webm", ".m4v"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".gif"}
AUDIO_EXTS = {".mp3", ".wav", ".aac", ".m4a", ".flac", ".ogg"}


def plan_edl_with_glm(
    *,
    analysis: Dict[str, Any],
    analysis_goal: Optional[str],
    target_duration: float,
    visual_descriptions: Optional[List[Dict[str, Any]]] = None,
    approved_copy: Optional[str] = None,
    content_brief: Optional[Dict[str, Any]] = None,
    width: int = 1080,
    height: int = 1920,
    model: Optional[str] = None,
    api_base: Optional[str] = None,
    api_key: Optional[str] = None,
    temperature: Optional[float] = None,
    work_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Ask GLM to produce an EDL and normalize it for local draft creation."""
    model_name = model or config.GLM_MODEL
    temp_value = temperature if temperature is not None else config.GLM_TEMPERATURE
    materials = _collect_materials(analysis)
    if not materials:
        raise ValueError("No materials are available for GLM EDL planning")

    prompt_input = {
        "user_goal": analysis_goal or analysis.get("goal") or "生成一条节奏清晰的短视频混剪",
        "target_duration": target_duration,
        "canvas": {"width": width, "height": height},
        "materials_dir": analysis.get("materials_dir"),
        "materials": [_material_for_prompt(item) for item in materials],
        "visual_descriptions": _normalize_visual_descriptions(
            visual_descriptions or analysis.get("visual_descriptions") or []
        ),
        "approved_copy": approved_copy or analysis.get("approved_copy") or "",
        "content_brief": content_brief or analysis.get("content_brief") or {},
    }

    job_dir = _ensure_work_dir(work_dir)
    prompt_path = job_dir / "glm_prompt_input.json"
    raw_response_path = job_dir / "glm_raw_response.txt"
    planner_path = job_dir / "glm_edl.json"
    prompt_path.write_text(json.dumps(prompt_input, ensure_ascii=False, indent=2), encoding="utf-8")

    raw_text = _call_glm(
        prompt_input=prompt_input,
        model=model_name,
        api_base=api_base,
        api_key=api_key,
        temperature=temp_value,
    )
    raw_response_path.write_text(raw_text, encoding="utf-8")

    raw_edl = _extract_json_object(raw_text)
    normalized_edl = _normalize_edl(
        raw_edl,
        materials=materials,
        target_duration=target_duration,
        analysis_goal=prompt_input["user_goal"],
    )
    planner_path.write_text(json.dumps(normalized_edl, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "model": model_name,
        "edl": normalized_edl,
        "clips": normalized_edl.get("clips", []),
        "summary": normalized_edl.get("strategy", ""),
        "planner_path": str(planner_path),
        "prompt_path": str(prompt_path),
        "raw_response_path": str(raw_response_path),
    }


def merge_glm_edl_into_analysis(
    analysis: Dict[str, Any],
    planner_result: Dict[str, Any],
    analysis_goal: Optional[str] = None,
) -> Dict[str, Any]:
    """Convert normalized GLM EDL into the shape expected by AI Mix."""
    edl = planner_result.get("edl") or {}
    total_duration = float(edl.get("total_duration") or 0.0)
    clips = []
    image_clips = []
    audio_tracks = []

    for index, clip in enumerate(edl.get("clips", [])):
        file_type = clip.get("file_type") or _infer_file_type(clip.get("path", ""))
        if file_type == "image":
            image_clips.append(
                {
                    "index": len(image_clips),
                    "path": clip["path"],
                    "start": _to_us(clip["timeline_start"]),
                    "end": _to_us(clip["timeline_end"]),
                    "width": None,
                    "height": None,
                    "in_animation": "渐显",
                    "out_animation": "渐隐",
                    "loop_animation": "轻微放大",
                    "caption": clip.get("caption") or "",
                    "beat": clip.get("beat") or f"IMAGE {len(image_clips) + 1}",
                    "reason": clip.get("reason"),
                }
            )
            continue

        if file_type == "audio":
            audio_tracks.append(
                {
                    "index": len(audio_tracks),
                    "path": clip["path"],
                    "start": _to_us(clip["timeline_start"]),
                    "end": _to_us(clip["timeline_end"]),
                    "volume": float(clip.get("volume", 0.28)),
                    "audio_effect": None,
                }
            )
            continue

        clips.append(
            {
                "index": len(clips),
                "path": clip["path"],
                "file_type": "video",
                "start": clip["timeline_start"],
                "end": clip["timeline_end"],
                "source_start": clip.get("source_start", 0.0),
                "source_end": clip.get("source_end"),
                "caption": clip.get("caption") or "",
                "beat": clip.get("beat") or f"CLIP {len(clips) + 1}",
                "volume": float(clip.get("volume", 1.0)),
                "reason": clip.get("reason"),
            }
        )

    for index, audio in enumerate(edl.get("audio_tracks", [])):
        path = audio.get("path")
        if not path:
            continue
        audio_tracks.append(
            {
                "index": len(audio_tracks),
                "path": path,
                "start": _to_us(_float_or(audio.get("timeline_start"), 0.0)),
                "end": _to_us(_float_or(audio.get("timeline_end"), edl.get("total_duration", 30.0))),
                "volume": float(audio.get("volume", 0.28)),
                "audio_effect": audio.get("audio_effect"),
            }
        )

    planner_path = planner_result.get("planner_path")
    return {
        "job_id": analysis.get("job_id") or "glm-edl",
        "work_dir": analysis.get("work_dir") or (str(Path(planner_path).parent) if planner_path else ""),
        "analysis_path": analysis.get("analysis_path") or planner_path or "",
        "method": "video-use analysis + GLM EDL planner",
        "materials_dir": analysis.get("materials_dir"),
        "goal": analysis_goal or analysis.get("goal"),
        "videos": [item for item in _collect_materials(analysis) if item["file_type"] == "video"],
        "images": [item for item in _collect_materials(analysis) if item["file_type"] == "image"],
        "audios": [item for item in _collect_materials(analysis) if item["file_type"] == "audio"],
        "clips": clips,
        "image_clips": image_clips,
        "audio_tracks": audio_tracks,
        "total_duration": total_duration,
        "summary": planner_result.get("summary") or edl.get("strategy") or "GLM EDL planning completed.",
        "recommended_effects": _string_list(edl.get("effects")),
        "recommended_filters": _string_list(edl.get("filters")),
        "strategy": [
            edl.get("strategy") or "GLM 已根据用户目标、转录、画面描述和素材信息生成 EDL。",
            "视频片段包含 source_start/source_end，可从原素材中间位置裁切。",
            "字幕、特效和 HyperFrames 叠加层可继续基于该 EDL 精修。",
        ],
        "edl": edl,
        "planner_model": planner_result.get("model"),
        "planner_path": planner_result.get("planner_path"),
        "prompt_path": planner_result.get("prompt_path"),
        "raw_response_path": planner_result.get("raw_response_path"),
    }


def _call_glm(
    *,
    prompt_input: Dict[str, Any],
    model: str,
    api_base: Optional[str],
    api_key: Optional[str],
    temperature: float,
) -> str:
    key = api_key or config.GLM_API_KEY or os.getenv("ZHIPUAI_API_KEY")
    if not key:
        raise CustomException(
            CustomError.PARAM_VALIDATION_FAILED,
            "缺少 GLM_API_KEY，请在后端环境变量或 .env 中设置 GLM_API_KEY。",
        )

    endpoint = _chat_completions_endpoint(api_base or config.GLM_API_BASE)
    messages = [
        {
            "role": "system",
            "content": _system_prompt(),
        },
        {
            "role": "user",
            "content": json.dumps(prompt_input, ensure_ascii=False),
        },
    ]
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "response_format": {"type": "json_object"},
    }
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }

    logger.info("Calling GLM EDL planner: model=%s endpoint=%s", model, endpoint)
    try:
        response = requests.post(endpoint, headers=headers, json=payload, timeout=120)
    except requests.Timeout as exc:
        raise CustomException(
            CustomError.MODEL_RATE_LIMIT,
            "GLM EDL 规划超时，已超过 120 秒未返回；本次将使用本地素材分析继续生成。",
        ) from exc
    except requests.RequestException as exc:
        raise CustomException(
            CustomError.PARAM_VALIDATION_FAILED,
            f"GLM EDL 规划网络异常：{_truncate(str(exc), 300)}",
        ) from exc
    if response.status_code == 400 and "response_format" in response.text:
        payload.pop("response_format", None)
        try:
            response = requests.post(endpoint, headers=headers, json=payload, timeout=120)
        except requests.Timeout as exc:
            raise CustomException(
                CustomError.MODEL_RATE_LIMIT,
                "GLM EDL 规划超时，已超过 120 秒未返回；本次将使用本地素材分析继续生成。",
            ) from exc
        except requests.RequestException as exc:
            raise CustomException(
                CustomError.PARAM_VALIDATION_FAILED,
                f"GLM EDL 规划网络异常：{_truncate(str(exc), 300)}",
            ) from exc
    _raise_for_glm_response(response, "GLM EDL 规划")
    data = response.json()
    try:
        return data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"Unexpected GLM response shape: {data}") from exc


def _raise_for_glm_response(response: requests.Response, action: str) -> None:
    if response.status_code == 429:
        raise CustomException(
            CustomError.MODEL_RATE_LIMIT,
            (
                f"{action}请求过于频繁。请稍后重试；如果只想先完成素材识别，"
                "可以先关闭“使用 GLM 生成 EDL”。"
            ),
        )
    try:
        response.raise_for_status()
    except requests.HTTPError as exc:
        raise CustomException(
            CustomError.PARAM_VALIDATION_FAILED,
            f"{action}调用失败：HTTP {response.status_code}，{_glm_response_preview(response)}",
        ) from exc


def _glm_response_preview(response: requests.Response) -> str:
    text = (response.text or "").strip().replace("\n", " ")
    return _truncate(text, 500) if text else "empty response"


def _system_prompt() -> str:
    return (
        "你是一个短视频剪辑导演。你会读取用户目标、素材转录、画面描述和素材信息，"
        "如果输入里有 approved_copy，必须把它作为成片主线和字幕/口播依据，"
        "只允许为了节奏和画面匹配做轻微拆分，不要改写核心意思。"
        "输出严格 JSON，不要 Markdown，不要解释。"
        "JSON 结构必须是："
        "{"
        '"version":1,'
        '"strategy":"一句话剪辑策略",'
        '"clips":[{"path":"必须使用输入 materials 中的原始 path","file_type":"video|image",'
        '"source_start":0.0,"source_end":3.0,"timeline_start":0.0,"timeline_end":3.0,'
        '"caption":"短字幕","beat":"HOOK|铺垫|亮点|证明|转折|收束","volume":1.0,"reason":"选择原因"}],'
        '"audio_tracks":[{"path":"音频 path","timeline_start":0.0,"timeline_end":30.0,"volume":0.28}],'
        '"effects":["特效名"],"filters":["滤镜名"],'
        '"overlays":[{"type":"title|keyword|cta","text":"文字","timeline_start":0.0,"duration":2.0}],'
        '"total_duration":30.0'
        "}。"
        "规则：path 必须精确匹配输入；视频裁切尽量落在转录词边界；不要虚构不存在的素材；"
        "timeline 不要重叠；总时长尽量接近 target_duration；字幕要短、有信息量。"
    )


def _collect_materials(analysis: Dict[str, Any]) -> List[Dict[str, Any]]:
    seen = set()
    materials: List[Dict[str, Any]] = []

    for key, file_type in (("videos", "video"), ("images", "image"), ("audios", "audio")):
        for item in analysis.get(key) or []:
            normalized = _normalize_material({**item, "file_type": item.get("file_type") or item.get("type") or file_type})
            if normalized and normalized["path"] not in seen:
                seen.add(normalized["path"])
                materials.append(normalized)

    for item in analysis.get("clips") or []:
        normalized = _normalize_material(item)
        if normalized and normalized["path"] not in seen:
            seen.add(normalized["path"])
            materials.append(normalized)

    return materials


def _normalize_material(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    path = item.get("path") or item.get("video_url") or item.get("image_url") or item.get("audio_url")
    if not path:
        return None
    file_type = item.get("file_type") or item.get("type") or _infer_file_type(path)
    duration = _float_or(item.get("duration"), None)
    transcript_text = item.get("transcript_text") or item.get("text")
    return {
        "path": str(path),
        "file_type": file_type,
        "duration": duration,
        "width": item.get("width"),
        "height": item.get("height"),
        "transcript_text": transcript_text,
        "phrases": _pack_word_phrases(item.get("words") or []),
        "audio_events": item.get("audio_events") or [],
        "speaker_count": item.get("speaker_count"),
        "caption": item.get("caption"),
        "beat": item.get("beat"),
    }


def _material_for_prompt(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "path": item["path"],
        "file_type": item["file_type"],
        "duration": item.get("duration"),
        "width": item.get("width"),
        "height": item.get("height"),
        "transcript_text": _truncate(item.get("transcript_text") or "", 1600),
        "phrases": item.get("phrases", [])[:80],
        "audio_events": item.get("audio_events") or [],
        "speaker_count": item.get("speaker_count"),
        "existing_caption": item.get("caption"),
        "existing_beat": item.get("beat"),
    }


def _pack_word_phrases(words: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    phrases = []
    current = []
    start = None
    prev_end = None
    for word in words:
        text = str(word.get("text") or "").strip()
        if not text:
            continue
        w_start = _float_or(word.get("start"), None)
        w_end = _float_or(word.get("end"), None)
        if w_start is None or w_end is None:
            continue
        if current and prev_end is not None and w_start - prev_end > 0.5:
            phrases.append({"start": start, "end": prev_end, "text": " ".join(current)})
            current = []
            start = None
        if start is None:
            start = w_start
        current.append(text)
        prev_end = w_end
        if len(current) >= 18:
            phrases.append({"start": start, "end": prev_end, "text": " ".join(current)})
            current = []
            start = None
            prev_end = None
        if len(phrases) >= 100:
            break
    if current and start is not None and prev_end is not None:
        phrases.append({"start": start, "end": prev_end, "text": " ".join(current)})
    return phrases


def _normalize_edl(
    raw_edl: Dict[str, Any],
    *,
    materials: List[Dict[str, Any]],
    target_duration: float,
    analysis_goal: str,
) -> Dict[str, Any]:
    materials_by_path = {item["path"]: item for item in materials}
    ordered = sorted(raw_edl.get("clips") or [], key=lambda item: _float_or(item.get("timeline_start"), 0.0))
    normalized_clips: List[Dict[str, Any]] = []
    cursor = 0.0

    for index, clip in enumerate(ordered):
        path = str(clip.get("path") or "")
        material = materials_by_path.get(path)
        if material is None:
            material = _match_material_by_name(path, materials)
        if material is None:
            logger.warning("Skipping GLM clip with unknown path: %s", path)
            continue

        file_type = clip.get("file_type") or material["file_type"]
        source_start = max(0.0, _float_or(clip.get("source_start"), 0.0))
        material_duration = _float_or(material.get("duration"), None)
        fallback_duration = _float_or(clip.get("duration"), None)
        timeline_duration = _float_or(clip.get("timeline_end"), 0.0) - _float_or(clip.get("timeline_start"), 0.0)
        requested_duration = _positive_first(
            timeline_duration,
            fallback_duration,
            _float_or(clip.get("source_end"), 0.0) - source_start,
            3.0 if file_type == "image" else 5.0,
        )

        if cursor >= target_duration:
            break
        duration = min(requested_duration, max(0.2, target_duration - cursor))

        if file_type == "image":
            source_start = 0.0
            source_end = duration
        else:
            if material_duration is not None:
                source_start = min(source_start, max(0.0, material_duration - 0.2))
            source_end = _float_or(clip.get("source_end"), source_start + duration)
            if source_end <= source_start:
                source_end = source_start + duration
            if material_duration is not None:
                source_end = min(source_end, material_duration)
            source_duration = max(0.2, source_end - source_start)
            duration = min(duration, source_duration, max(0.2, target_duration - cursor))
            source_end = source_start + duration

        normalized_clips.append(
            {
                "index": len(normalized_clips),
                "path": material["path"],
                "file_type": file_type,
                "source_start": round(source_start, 3),
                "source_end": round(source_end, 3),
                "timeline_start": round(cursor, 3),
                "timeline_end": round(cursor + duration, 3),
                "caption": str(clip.get("caption") or material.get("caption") or ""),
                "beat": str(clip.get("beat") or material.get("beat") or f"CLIP {index + 1}"),
                "volume": _clamp(_float_or(clip.get("volume"), 1.0), 0.0, 10.0),
                "reason": str(clip.get("reason") or ""),
            }
        )
        cursor += duration

    if not normalized_clips:
        normalized_clips = _fallback_clips(materials, target_duration)
        cursor = normalized_clips[-1]["timeline_end"] if normalized_clips else 0.0

    edl = {
        "version": 1,
        "strategy": str(raw_edl.get("strategy") or f"根据目标「{analysis_goal}」自动挑选高信息密度片段。"),
        "clips": normalized_clips,
        "audio_tracks": _normalize_audio_tracks(raw_edl.get("audio_tracks"), materials, cursor),
        "effects": _string_list(raw_edl.get("effects")),
        "filters": _string_list(raw_edl.get("filters")),
        "overlays": _normalize_overlays(raw_edl.get("overlays"), cursor),
        "total_duration": round(cursor, 3),
    }
    return edl


def _fallback_clips(materials: List[Dict[str, Any]], target_duration: float) -> List[Dict[str, Any]]:
    clips = []
    cursor = 0.0
    usable = [item for item in materials if item["file_type"] in {"video", "image"}]
    for index, material in enumerate(usable):
        if cursor >= target_duration:
            break
        duration = 3.0 if material["file_type"] == "image" else min(_float_or(material.get("duration"), 5.0), 5.0)
        duration = min(duration, target_duration - cursor)
        if duration <= 0:
            break
        clips.append(
            {
                "index": index,
                "path": material["path"],
                "file_type": material["file_type"],
                "source_start": 0.0,
                "source_end": round(duration, 3),
                "timeline_start": round(cursor, 3),
                "timeline_end": round(cursor + duration, 3),
                "caption": str(material.get("caption") or Path(material["path"]).stem),
                "beat": material.get("beat") or f"CLIP {index + 1}",
                "volume": 1.0,
                "reason": "GLM EDL did not contain usable clips; used safe sequential fallback.",
            }
        )
        cursor += duration
    return clips


def _normalize_audio_tracks(raw_tracks: Any, materials: List[Dict[str, Any]], total_duration: float) -> List[Dict[str, Any]]:
    tracks = []
    audio_paths = {item["path"] for item in materials if item["file_type"] == "audio"}
    for item in raw_tracks or []:
        path = item.get("path") if isinstance(item, dict) else None
        if not path or path not in audio_paths:
            continue
        tracks.append(
            {
                "path": path,
                "timeline_start": _clamp(_float_or(item.get("timeline_start"), 0.0), 0.0, total_duration),
                "timeline_end": _clamp(_float_or(item.get("timeline_end"), total_duration), 0.0, total_duration),
                "volume": _clamp(_float_or(item.get("volume"), 0.28), 0.0, 10.0),
            }
        )
    return [track for track in tracks if track["timeline_end"] > track["timeline_start"]]


def _normalize_overlays(raw_overlays: Any, total_duration: float) -> List[Dict[str, Any]]:
    overlays = []
    for item in raw_overlays or []:
        if not isinstance(item, dict):
            continue
        start = _clamp(_float_or(item.get("timeline_start"), 0.0), 0.0, total_duration)
        duration = _clamp(_float_or(item.get("duration"), 2.0), 0.2, max(0.2, total_duration - start))
        overlays.append(
            {
                "type": str(item.get("type") or "title"),
                "text": str(item.get("text") or ""),
                "timeline_start": round(start, 3),
                "duration": round(duration, 3),
            }
        )
    return overlays


def _normalize_visual_descriptions(items: Iterable[Any]) -> List[Dict[str, Any]]:
    normalized = []
    for item in items:
        if hasattr(item, "model_dump"):
            item = item.model_dump()
        if not isinstance(item, dict):
            continue
        description = str(item.get("description") or "").strip()
        if not description:
            continue
        normalized.append(
            {
                "path": item.get("path"),
                "timestamp": item.get("timestamp"),
                "description": _truncate(description, 500),
            }
        )
    return normalized


def _extract_json_object(text: str) -> Dict[str, Any]:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped, flags=re.IGNORECASE)
        stripped = re.sub(r"\s*```$", "", stripped)
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", stripped, re.S)
        if not match:
            raise
        data = json.loads(match.group(0))
    if not isinstance(data, dict):
        raise ValueError("GLM EDL response must be a JSON object")
    return data


def _chat_completions_endpoint(api_base: str) -> str:
    base = api_base.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


def _ensure_work_dir(work_dir: Optional[str]) -> Path:
    if work_dir:
        path = Path(work_dir)
    else:
        path = Path(config.TEMP_DIR) / "glm_edl_jobs" / f"{datetime.now().strftime('%Y%m%d%H%M%S')}-glm-edl"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _infer_file_type(path: str) -> str:
    suffix = Path(path).suffix.lower()
    if suffix in IMAGE_EXTS:
        return "image"
    if suffix in AUDIO_EXTS:
        return "audio"
    if suffix in VIDEO_EXTS:
        return "video"
    return "video"


def _match_material_by_name(path: str, materials: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not path:
        return None
    wanted = Path(path).name.lower()
    for item in materials:
        if Path(item["path"]).name.lower() == wanted:
            return item
    return None


def _string_list(value: Any) -> List[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [value]
    result = []
    for item in value:
        if isinstance(item, str):
            text = item.strip()
        elif isinstance(item, dict):
            text = str(item.get("name") or item.get("title") or item.get("effect_title") or item.get("filter_title") or "").strip()
        else:
            text = str(item).strip()
        if text:
            result.append(text)
    return result[:8]


def _float_or(value: Any, default: Optional[float]) -> Optional[float]:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _positive_first(*values: Optional[float]) -> float:
    for value in values:
        if value is not None and value > 0:
            return value
    return 1.0


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _truncate(value: str, limit: int) -> str:
    value = value.strip()
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def _to_us(seconds: float) -> int:
    return int(round(float(seconds) * 1_000_000))
