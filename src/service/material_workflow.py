"""Upload and GLM content-analysis workflow for AI Mix."""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import requests

import config
from exceptions import CustomError, CustomException
from src.service.narration_workflow import strip_visible_section_labels
from src.service.video_use_analyzer import analyze_materials as analyze_with_video_use
from src.utils.logger import logger


VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".flv", ".webm", ".m4v"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".gif"}
AUDIO_EXTS = {".mp3", ".wav", ".aac", ".m4a", ".flac", ".ogg"}
SUPPORTED_EXTS = VIDEO_EXTS | IMAGE_EXTS | AUDIO_EXTS


class GlmRateLimitError(RuntimeError):
    """Internal signal used to retry GLM calls with fewer visual samples."""


async def save_uploaded_materials(
    *,
    files: Iterable[Any],
    project_name: str = "upload",
) -> Dict[str, Any]:
    upload_id = _job_id(project_name or "upload")
    materials_dir = Path(config.TEMP_DIR) / "uploads" / upload_id / "materials"
    materials_dir.mkdir(parents=True, exist_ok=True)

    saved_files = []
    for index, upload in enumerate(files):
        original_name = Path(upload.filename or f"upload-{index}").name
        safe_name = _safe_filename(original_name)
        suffix = Path(safe_name).suffix.lower()
        if suffix not in SUPPORTED_EXTS:
            logger.warning("Skipping unsupported upload: %s", original_name)
            await upload.close()
            continue

        target = _unique_path(materials_dir / safe_name)
        size = 0
        with target.open("wb") as f:
            while True:
                chunk = await upload.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                f.write(chunk)
        await upload.close()

        saved_files.append(
            {
                "filename": original_name,
                "saved_name": target.name,
                "path": str(target),
                "file_type": _file_type(target),
                "content_type": getattr(upload, "content_type", None),
                "size": size,
            }
        )

    if not saved_files:
        raise ValueError("No supported video/image/audio files were uploaded")

    manifest = {
        "upload_id": upload_id,
        "materials_dir": str(materials_dir),
        "files": saved_files,
    }
    (materials_dir.parent / "upload_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return manifest


def analyze_content_with_glm(
    *,
    materials_dir: str,
    selected_material_paths: Optional[List[str]] = None,
    analysis_goal: Optional[str],
    target_duration: float,
    width: int = 1080,
    height: int = 1920,
    glm_model: Optional[str] = None,
    glm_vision_model: Optional[str] = None,
    glm_api_base: Optional[str] = None,
    glm_api_key: Optional[str] = None,
    glm_temperature: Optional[float] = None,
    max_visual_frames: Optional[int] = None,
) -> Dict[str, Any]:
    materials_path = Path(materials_dir).expanduser().resolve()
    if not materials_path.is_dir():
        raise FileNotFoundError(f"Materials directory does not exist: {materials_dir}")

    frames_count = max_visual_frames if max_visual_frames is not None else config.GLM_MAX_VISUAL_FRAMES
    temp_value = glm_temperature if glm_temperature is not None else config.GLM_TEMPERATURE

    job_id = _job_id("content")
    work_dir = Path(config.TEMP_DIR) / "content_jobs" / job_id
    frames_dir = work_dir / "frames"
    work_dir.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)

    analysis_materials_path, selected_paths, copied_to_original = _prepare_selected_materials(
        selected_material_paths=selected_material_paths or [],
        work_dir=work_dir,
    )
    if analysis_materials_path is None:
        analysis_materials_path = materials_path

    analysis = analyze_with_video_use(
        materials_dir=str(analysis_materials_path),
        target_duration=target_duration,
        analysis_goal=analysis_goal,
        auto_fill_captions=True,
        auto_fill_beats=True,
    )
    if copied_to_original:
        _remap_analysis_paths(analysis, copied_to_original)
    analysis["materials_dir"] = str(materials_path)
    if selected_paths:
        analysis["selected_material_paths"] = selected_paths
        analysis["analysis_materials_dir"] = str(analysis_materials_path)

    samples = _extract_visual_samples(analysis, frames_dir, frames_count)
    prompt_input = _build_content_prompt_input(
        analysis=analysis,
        samples=samples,
        analysis_goal=analysis_goal,
        target_duration=target_duration,
        width=width,
        height=height,
    )
    prompt_path = work_dir / "glm_content_prompt.json"
    raw_response_path = work_dir / "glm_content_raw_response.txt"
    content_brief_path = work_dir / "content_brief.json"

    raw_text, used_samples, prompt_input = _call_glm_for_content_with_fallback(
        base_prompt_input=prompt_input,
        samples=samples,
        vision_model=glm_vision_model or glm_model or config.GLM_VISION_MODEL,
        text_model=glm_model or config.GLM_MODEL,
        api_base=glm_api_base,
        api_key=glm_api_key,
        temperature=temp_value,
    )
    prompt_path.write_text(json.dumps(prompt_input, ensure_ascii=False, indent=2), encoding="utf-8")
    raw_response_path.write_text(raw_text, encoding="utf-8")
    model_brief = _extract_json_object(raw_text)
    normalized = _normalize_content_brief(model_brief, analysis, used_samples, target_duration)

    result = {
        "job_id": job_id,
        "work_dir": str(work_dir),
        "materials_dir": str(materials_path),
        "selected_material_paths": selected_paths,
        "analysis_path": analysis.get("analysis_path"),
        "content_brief_path": str(content_brief_path),
        "raw_response_path": str(raw_response_path),
        "content_summary": normalized["content_summary"],
        "generated_copy": normalized["generated_copy"],
        "title_options": normalized["title_options"],
        "hook_options": normalized["hook_options"],
        "storyboard": normalized["storyboard"],
        "visual_descriptions": normalized["visual_descriptions"],
        "suggested_effects": normalized["suggested_effects"],
        "suggested_filters": normalized["suggested_filters"],
        "analysis": {
            **analysis,
            "visual_descriptions": normalized["visual_descriptions"],
            "content_brief": normalized,
        },
    }
    content_brief_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def _build_content_prompt_input(
    *,
    analysis: Dict[str, Any],
    samples: List[Dict[str, Any]],
    analysis_goal: Optional[str],
    target_duration: float,
    width: int,
    height: int,
) -> Dict[str, Any]:
    materials = []
    for clip in analysis.get("clips", []):
        material_index = len(materials) + 1
        materials.append(
            {
                "index": material_index,
                "path": clip.get("path"),
                "filename": Path(str(clip.get("path") or "")).name,
                "file_type": clip.get("file_type"),
                "duration": clip.get("duration"),
                "transcript_text": _truncate(clip.get("transcript_text") or "", 1800),
                "phrases": _pack_phrases(clip.get("words") or [])[:80],
                "audio_events": clip.get("audio_events") or [],
                "caption": clip.get("caption"),
                "beat": clip.get("beat"),
            }
        )

    return {
        "user_goal": analysis_goal or "识别素材内容，生成可剪成短视频的中文文案",
        "target_duration": target_duration,
        "copy_limit": {
            "max_chars_per_second": 5,
            "max_chars": max(1, int(float(target_duration or 0) * 5)),
            "rule": "generated_copy 用于剪映字幕/口播，一秒最多 5 个中文字/英文单词（不含标点）；HyperFrames 不渲染字幕。",
        },
        "canvas": {"width": width, "height": height},
        "materials_dir": analysis.get("materials_dir"),
        "summary_from_audio": analysis.get("summary"),
        "material_count": len(materials),
        "selected_material_paths": analysis.get("selected_material_paths") or [],
        "coverage_requirement": (
            "必须覆盖 materials 列表中的每一个素材。每个素材至少对应一个 storyboard 段落；"
            "图片也必须有段落；多个视频要分别依据各自 transcript/画面写入 generated_copy，不能只围绕单个素材。"
        ),
        "materials": materials,
        "visual_samples": [
            {
                "path": item["path"],
                "timestamp": item.get("timestamp"),
                "frame_path": item.get("frame_path"),
                "sample_type": item.get("sample_type"),
            }
            for item in samples
        ],
    }


def _call_glm_for_content_with_fallback(
    *,
    base_prompt_input: Dict[str, Any],
    samples: List[Dict[str, Any]],
    vision_model: str,
    text_model: str,
    api_base: Optional[str],
    api_key: Optional[str],
    temperature: float,
) -> tuple[str, List[Dict[str, Any]], Dict[str, Any]]:
    last_error: Optional[GlmRateLimitError] = None

    for attempt_samples in _sample_retry_plan(samples):
        model = vision_model if attempt_samples else text_model
        prompt_input = _prompt_input_with_samples(base_prompt_input, attempt_samples)
        try:
            raw_text = _call_glm_for_content(
                prompt_input=prompt_input,
                samples=attempt_samples,
                model=model,
                api_base=api_base,
                api_key=api_key,
                temperature=temperature,
            )
            if len(attempt_samples) != len(samples):
                logger.info(
                    "GLM content analyzer succeeded after reducing samples: original=%d used=%d model=%s",
                    len(samples),
                    len(attempt_samples),
                    model,
                )
            return raw_text, attempt_samples, prompt_input
        except GlmRateLimitError as exc:
            last_error = exc
            logger.warning(
                "GLM content analyzer rate limited: model=%s samples=%d; trying smaller request",
                model,
                len(attempt_samples),
            )

    detail = "GLM 请求过于频繁，已自动降帧重试仍失败。请把抽帧数量调到 0-2，或稍后重试。"
    if last_error and str(last_error):
        detail += f" 上游信息：{_truncate(str(last_error), 180)}"
    raise CustomException(CustomError.MODEL_RATE_LIMIT, detail) from last_error


def _sample_retry_plan(samples: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    original_count = len(samples)
    counts: List[int] = []
    for count in (original_count, 4, 1, 0):
        count = max(0, min(original_count, count))
        if count not in counts:
            counts.append(count)
    return [samples[:count] for count in counts]


def _prompt_input_with_samples(
    base_prompt_input: Dict[str, Any],
    samples: List[Dict[str, Any]],
) -> Dict[str, Any]:
    prompt_input = dict(base_prompt_input)
    original_samples = base_prompt_input.get("visual_samples") or []
    prompt_input["visual_samples"] = [
        {
            "path": item["path"],
            "timestamp": item.get("timestamp"),
            "frame_path": item.get("frame_path"),
            "sample_type": item.get("sample_type"),
        }
        for item in samples
    ]
    if len(samples) != len(original_samples):
        prompt_input["visual_sampling_note"] = (
            f"Rate-limit fallback: attached {len(samples)} image sample(s) "
            f"out of {len(original_samples)} extracted sample(s)."
        )
    return prompt_input


def _call_glm_for_content(
    *,
    prompt_input: Dict[str, Any],
    samples: List[Dict[str, Any]],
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

    content: List[Dict[str, Any]] = [
        {
            "type": "text",
            "text": json.dumps(prompt_input, ensure_ascii=False),
        }
    ]
    for sample in samples:
        data_url = _image_data_url(sample.get("frame_path"))
        if data_url:
            content.append({"type": "image_url", "image_url": {"url": data_url}})

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": _content_system_prompt()},
            {"role": "user", "content": content},
        ],
        "temperature": temperature,
        "response_format": {"type": "json_object"},
    }
    endpoint = _chat_completions_endpoint(api_base or config.GLM_API_BASE)
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    logger.info("Calling GLM content analyzer: model=%s endpoint=%s samples=%d", model, endpoint, len(samples))
    try:
        response = requests.post(endpoint, headers=headers, json=payload, timeout=180)
    except requests.Timeout as exc:
        raise CustomException(
            CustomError.MODEL_RATE_LIMIT,
            "GLM 内容识别超时，已超过 180 秒未返回；请稍后重试，或减少抽帧/关闭 GLM 规划。",
        ) from exc
    except requests.RequestException as exc:
        raise CustomException(
            CustomError.PARAM_VALIDATION_FAILED,
            f"GLM 内容识别网络异常：{_truncate(str(exc), 300)}",
        ) from exc
    if response.status_code == 400 and "response_format" in response.text:
        payload.pop("response_format", None)
        try:
            response = requests.post(endpoint, headers=headers, json=payload, timeout=180)
        except requests.Timeout as exc:
            raise CustomException(
                CustomError.MODEL_RATE_LIMIT,
                "GLM 内容识别超时，已超过 180 秒未返回；请稍后重试，或减少抽帧/关闭 GLM 规划。",
            ) from exc
        except requests.RequestException as exc:
            raise CustomException(
                CustomError.PARAM_VALIDATION_FAILED,
                f"GLM 内容识别网络异常：{_truncate(str(exc), 300)}",
            ) from exc
    if response.status_code == 429:
        raise GlmRateLimitError(_glm_response_preview(response))
    try:
        response.raise_for_status()
    except requests.HTTPError as exc:
        raise CustomException(
            CustomError.PARAM_VALIDATION_FAILED,
            f"GLM 内容识别调用失败：HTTP {response.status_code}，{_glm_response_preview(response)}",
        ) from exc
    data = response.json()
    try:
        return data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"Unexpected GLM response shape: {data}") from exc


def _content_system_prompt() -> str:
    return (
        "你是短视频内容策划和剪辑导演。你会同时读取素材转录、素材信息和用户上传的画面抽帧，"
        "先识别画面内容，再生成用户可编辑的视频文案。只输出 JSON，不要 Markdown。"
        "JSON 必须包含："
        "{"
        '"content_summary":"素材内容总结",'
        '"visual_descriptions":[{"path":"素材路径","timestamp":0.0,"description":"画面描述","shot_type":"镜头类型","usable_for":"适合用途"}],'
        '"generated_copy":"一段可直接给用户修改的成片文案/口播/字幕脚本",'
        '"title_options":["标题1"],'
        '"hook_options":["开头钩子1"],'
        '"storyboard":[{"beat":"HOOK","copy":"该段文案","visual":"建议使用的画面","duration":3.0,"editing_note":"剪辑建议"}],'
        '"suggested_effects":["特效名"],"suggested_filters":["滤镜名"],"risk_notes":["注意事项"]'
        "}。"
        "文案要围绕用户目标，不能只复述转录；图片素材也要根据画面生成文案。"
        "必须为 materials 中每个素材生成至少一个 storyboard 段落；图片也必须有一段；"
        "多个视频都要分别依据各自 transcript/画面写入 generated_copy，不得只围绕单个素材。"
        "如果素材没有人声，也要根据画面内容生成旁白/字幕文案。"
        "generated_copy 必须是完整可直接作为字幕/口播使用的成片文本，不能写提纲，不能使用省略号、'...'、'…'、"
        "'第一...'、'第二...'、'待补充' 等占位内容。"
        "generated_copy 必须按 target_duration 控制长度，一秒最多 3 个中文字符，宁可短句留白也不要超长。"
        "如果使用【开场】【核心信息】【结尾】这类段落标记，每个标记后都必须跟完整句子。"
    )


def _extract_visual_samples(
    analysis: Dict[str, Any],
    frames_dir: Path,
    max_visual_frames: int,
) -> List[Dict[str, Any]]:
    if max_visual_frames <= 0:
        return []

    visual_items = [clip for clip in analysis.get("clips", []) if clip.get("file_type") in {"video", "image"}]
    if not visual_items:
        return []

    per_item = max(1, min(3, max_visual_frames // max(1, len(visual_items))))
    samples: List[Dict[str, Any]] = []
    for item in visual_items:
        if len(samples) >= max_visual_frames:
            break
        path = Path(item["path"])
        file_type = item.get("file_type")
        if file_type == "image":
            frame_path = frames_dir / f"{len(samples):03d}_{_slug(path.stem)}.jpg"
            extracted = _extract_image_preview(path, frame_path)
            if extracted:
                samples.append(
                    {
                        "path": str(path),
                        "timestamp": 0.0,
                        "frame_path": str(extracted),
                        "sample_type": "image",
                    }
                )
            continue

        duration = float(item.get("duration") or 0.0)
        if duration <= 0:
            timestamps = [0.0]
        elif per_item == 1:
            timestamps = [min(duration * 0.35, max(0.0, duration - 0.2))]
        else:
            timestamps = sorted({max(0.0, min(duration - 0.2, duration * ratio)) for ratio in (0.2, 0.5, 0.8)[:per_item]})

        for timestamp in timestamps:
            if len(samples) >= max_visual_frames:
                break
            frame_path = frames_dir / f"{len(samples):03d}_{_slug(path.stem)}_{timestamp:.1f}.jpg"
            extracted = _extract_video_frame(path, timestamp, frame_path)
            if extracted:
                samples.append(
                    {
                        "path": str(path),
                        "timestamp": round(timestamp, 2),
                        "frame_path": str(extracted),
                        "sample_type": "video_frame",
                    }
                )
    return samples


def _extract_video_frame(path: Path, timestamp: float, output_path: Path) -> Optional[Path]:
    ffmpeg = _ffmpeg_path()
    cmd = [
        ffmpeg,
        "-y",
        "-ss",
        f"{timestamp:.3f}",
        "-i",
        str(path),
        "-frames:v",
        "1",
        "-vf",
        "scale=768:-2:force_original_aspect_ratio=decrease",
        "-q:v",
        "3",
        str(output_path),
    ]
    return _run_ffmpeg_extract(cmd, output_path)


def _extract_image_preview(path: Path, output_path: Path) -> Optional[Path]:
    ffmpeg = _ffmpeg_path()
    cmd = [
        ffmpeg,
        "-y",
        "-i",
        str(path),
        "-frames:v",
        "1",
        "-vf",
        "scale=768:-2:force_original_aspect_ratio=decrease",
        "-q:v",
        "3",
        str(output_path),
    ]
    extracted = _run_ffmpeg_extract(cmd, output_path)
    if extracted:
        return extracted
    suffix = path.suffix.lower()
    if suffix in {".jpg", ".jpeg", ".png", ".webp"}:
        fallback = output_path.with_suffix(suffix)
        shutil.copy2(path, fallback)
        return fallback
    return None


def _run_ffmpeg_extract(cmd: List[str], output_path: Path) -> Optional[Path]:
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
        if result.returncode == 0 and output_path.exists() and output_path.stat().st_size > 0:
            return output_path
        logger.warning("ffmpeg frame extract failed: %s", result.stderr[:300])
    except Exception as exc:
        logger.warning("ffmpeg frame extract error: %s", exc)
    return None


def _image_data_url(path: Optional[str]) -> Optional[str]:
    if not path or not os.path.isfile(path):
        return None
    mime = mimetypes.guess_type(path)[0] or "image/jpeg"
    with open(path, "rb") as f:
        encoded = base64.b64encode(f.read()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _glm_response_preview(response: requests.Response) -> str:
    text = (response.text or "").strip().replace("\n", " ")
    return _truncate(text, 500) if text else "empty response"


def _prepare_selected_materials(
    *,
    selected_material_paths: List[str],
    work_dir: Path,
) -> tuple[Optional[Path], List[str], Dict[str, str]]:
    selected_paths: List[str] = []
    copied_to_original: Dict[str, str] = {}
    selected_dir = work_dir / "selected_materials"

    seen = set()
    for raw_path in selected_material_paths:
        if not raw_path:
            continue
        source = Path(str(raw_path)).expanduser().resolve()
        key = str(source).lower()
        if key in seen:
            continue
        seen.add(key)

        if not source.is_file() or source.suffix.lower() not in SUPPORTED_EXTS:
            logger.warning("Skipping invalid selected material: %s", raw_path)
            continue

        selected_dir.mkdir(parents=True, exist_ok=True)
        target_name = f"{len(selected_paths) + 1:03d}-{_safe_filename(source.name)}"
        target = _unique_path(selected_dir / target_name)
        try:
            os.link(source, target)
        except OSError:
            shutil.copy2(source, target)

        selected_paths.append(str(source))
        copied_to_original[str(target.resolve())] = str(source)

    if selected_material_paths and not selected_paths:
        raise ValueError("No valid selected material files were found")
    if not selected_paths:
        return None, [], {}
    return selected_dir, selected_paths, copied_to_original


def _remap_analysis_paths(analysis: Dict[str, Any], copied_to_original: Dict[str, str]) -> None:
    if not copied_to_original:
        return
    for clip in analysis.get("clips", []):
        path = clip.get("path")
        if not path:
            continue
        copied_path = str(Path(str(path)).expanduser().resolve())
        original_path = copied_to_original.get(copied_path)
        if original_path:
            clip["analysis_path"] = copied_path
            clip["path"] = original_path


def _normalize_content_brief(
    data: Dict[str, Any],
    analysis: Dict[str, Any],
    samples: List[Dict[str, Any]],
    target_duration: Optional[float] = None,
) -> Dict[str, Any]:
    visual_descriptions = []
    for item in data.get("visual_descriptions") or []:
        if not isinstance(item, dict):
            continue
        description = str(item.get("description") or "").strip()
        if not description:
            continue
        visual_descriptions.append(
            {
                "path": item.get("path"),
                "timestamp": _float_or(item.get("timestamp"), None),
                "description": description,
                "shot_type": item.get("shot_type"),
                "usable_for": item.get("usable_for"),
            }
        )

    if not visual_descriptions:
        for sample in samples:
            visual_descriptions.append(
                {
                    "path": sample.get("path"),
                    "timestamp": sample.get("timestamp"),
                    "description": "已抽取该画面，模型未返回具体描述。",
                    "shot_type": sample.get("sample_type"),
                    "usable_for": "待人工确认",
                }
            )

    storyboard = [item for item in data.get("storyboard") or [] if isinstance(item, dict)]
    generated_copy = str(data.get("generated_copy") or "").strip()
    if _copy_is_incomplete(generated_copy):
        generated_copy = _copy_from_storyboard(storyboard)
    if not generated_copy:
        generated_copy = _fallback_copy(analysis)
    generated_copy = _ensure_copy_covers_materials(generated_copy, storyboard, analysis, visual_descriptions)
    generated_copy = _limit_copy_by_duration(generated_copy, target_duration)
    generated_copy = strip_visible_section_labels(generated_copy)

    return {
        "content_summary": str(data.get("content_summary") or analysis.get("summary") or "").strip(),
        "generated_copy": generated_copy,
        "title_options": _string_list(data.get("title_options"))[:8],
        "hook_options": _string_list(data.get("hook_options"))[:8],
        "storyboard": storyboard,
        "visual_descriptions": visual_descriptions,
        "suggested_effects": _string_list(data.get("suggested_effects") or analysis.get("suggested_effects")),
        "suggested_filters": _string_list(data.get("suggested_filters") or analysis.get("suggested_filters")),
    }


def _copy_is_incomplete(value: str) -> bool:
    text = (value or "").strip()
    if not text:
        return True
    markers = ("...", "…", "待补充", "省略", "第一...", "第二...", "第三...")
    if any(marker in text for marker in markers):
        return True
    # Very short labelled scripts are usually model placeholders rather than usable subtitles.
    labelled_lines = [line.strip() for line in text.splitlines() if line.strip()]
    if labelled_lines and all(line.startswith(("【", "[", "(", "（")) for line in labelled_lines):
        return sum(len(line) for line in labelled_lines) < 80
    return False


def _count_words(text: str) -> int:
    """Count Chinese characters and English words, excluding punctuation."""
    # Remove all punctuation and whitespace
    import re
    # Remove common punctuation including Chinese, English, and special quotes
    # This includes: 。，！？；：、""''（）【】《》〈〉〔〕『』「」.!?,;:()"'[]{}
    content_only = re.sub(r'[^\w\s一-龥]', '', text, flags=re.UNICODE)
    content_only = re.sub(r'[_]', '', content_only)  # Remove underscore which \w includes
    # Count Chinese characters
    chinese_count = len(re.findall(r'[一-龥]', content_only))
    # Count English words (sequences of letters/numbers)
    english_words = re.findall(r'[a-zA-Z0-9]+', content_only)
    english_count = len(english_words)
    return chinese_count + english_count


def _limit_copy_by_duration(value: str, target_duration: Optional[float], chars_per_second: int = 5) -> str:
    try:
        max_words = int(float(target_duration or 0) * chars_per_second)
    except (TypeError, ValueError):
        max_words = 0
    if max_words <= 0:
        return value

    raw_text = str(value or "").strip()

    # Check if current text is within limit
    if _count_words(raw_text) <= max_words:
        return raw_text

    # If text is too long, we need to truncate
    # Build character by character until we reach the word limit
    result = ""
    word_count = 0

    for char in raw_text:
        # Check if this character is a word (Chinese char, English letter, or number)
        import re
        if re.match(r'[一-龥a-zA-Z0-9]', char):
            # For English, we need to track whole words
            if char.isalpha() or char.isdigit():
                # Look ahead to get the full word
                remaining = raw_text[len(result):]
                word_match = re.match(r'^([a-zA-Z0-9]+)', remaining)
                if word_match:
                    full_word = word_match.group(1)
                    if word_count + 1 > max_words:
                        break
                    result += full_word
                    word_count += 1
                    continue
            else:
                # Chinese character
                if word_count + 1 > max_words:
                    break
                word_count += 1

        result += char

    return _trim_to_sentence_boundary(result)


def _limit_copy_lines(lines: List[str], max_words: int) -> str:
    remaining = max(1, max_words)
    remaining_lines = len(lines)
    limited: List[str] = []
    for line in lines:
        if remaining <= 0:
            break
        budget = max(1, remaining // max(1, remaining_lines))
        # Truncate line to budget words
        truncated = _truncate_to_word_count(line, budget)
        limited.append(_trim_to_sentence_boundary(truncated))
        remaining -= _count_words(limited[-1])
        remaining_lines -= 1
    return "\n".join(item for item in limited if item)


def _truncate_to_word_count(text: str, max_words: int) -> str:
    """Truncate text to max_words, counting only Chinese chars and English words."""
    if _count_words(text) <= max_words:
        return text

    result = ""
    word_count = 0
    import re

    i = 0
    while i < len(text) and word_count < max_words:
        char = text[i]
        # Check if this is a Chinese character
        if re.match(r'[一-龥]', char):
            result += char
            word_count += 1
            i += 1
        # Check if this is the start of an English word
        elif re.match(r'[a-zA-Z0-9]', char):
            # Extract the full word
            word_match = re.match(r'[a-zA-Z0-9]+', text[i:])
            if word_match:
                word = word_match.group(0)
                if word_count + 1 > max_words:
                    break
                result += word
                word_count += 1
                i += len(word)
            else:
                i += 1
        else:
            # Punctuation or whitespace - include it
            result += char
            i += 1

    return result


def _trim_to_sentence_boundary(text: str) -> str:
    cut = text
    punctuation_positions = [cut.rfind(mark) for mark in "。！？；，、"]
    boundary = max(punctuation_positions)
    if boundary >= max(8, int(len(cut) * 0.55)):
        cut = cut[: boundary + 1]
    return cut.rstrip("，、；：")


def _ensure_copy_covers_materials(
    generated_copy: str,
    storyboard: List[Dict[str, Any]],
    analysis: Dict[str, Any],
    visual_descriptions: List[Dict[str, Any]],
) -> str:
    clips = [clip for clip in analysis.get("clips", []) if isinstance(clip, dict)]
    if len(clips) <= 1:
        return generated_copy
    if len([item for item in storyboard if isinstance(item, dict) and item.get("copy")]) >= len(clips):
        return generated_copy

    haystack_parts = [generated_copy]
    for item in storyboard:
        if not isinstance(item, dict):
            continue
        haystack_parts.extend(
            str(item.get(key) or "")
            for key in ("beat", "copy", "visual", "editing_note")
        )
    haystack = _compact_for_match("\n".join(haystack_parts))

    visual_by_path = {
        _norm_case_path(item.get("path")): str(item.get("description") or "").strip()
        for item in visual_descriptions
        if isinstance(item, dict) and item.get("path")
    }
    extra_lines = []
    for index, clip in enumerate(clips, start=1):
        if _clip_appears_covered(clip, haystack):
            continue
        line = _fallback_line_for_clip(clip, index, visual_by_path)
        if line and _compact_for_match(line) not in haystack:
            extra_lines.append(line)

    if not extra_lines:
        return generated_copy
    base = generated_copy.strip()
    return "\n".join([part for part in [base, *extra_lines] if part])


def _clip_appears_covered(clip: Dict[str, Any], haystack: str) -> bool:
    path = Path(str(clip.get("path") or ""))
    candidates = [path.name, path.stem, clip.get("caption")]
    transcript = str(clip.get("transcript_text") or "").strip()
    if transcript and not _is_non_speech_transcript(transcript):
        candidates.extend(_sentence_candidates(transcript, limit=2))

    for candidate in candidates:
        compact = _compact_for_match(str(candidate or ""))
        if compact and len(compact) >= 4 and compact in haystack:
            return True
    return False


def _fallback_line_for_clip(
    clip: Dict[str, Any],
    index: int,
    visual_by_path: Dict[str, str],
) -> str:
    transcript = str(clip.get("transcript_text") or "").strip()
    if transcript and not _is_non_speech_transcript(transcript):
        content = _limit_text_no_ellipsis(_clean_sentence(transcript), 80)
    else:
        path_key = _norm_case_path(clip.get("path"))
        content = (
            str(clip.get("caption") or "").strip()
            or visual_by_path.get(path_key, "")
            or _caption_from_path(clip.get("path"))
        )
    content = _clean_sentence(content)
    if not content:
        return ""
    return f"素材{index}：{content}"

def _is_non_speech_transcript(value: str) -> bool:
    text = _compact_for_match(value)
    if not text:
        return True
    stripped = re.sub(r"[\(\)\[\]\{\}\s]+", "", text)
    music_markers = (
        "music",
        "musica",
        "m煤sica",
        "suaramusik",
        "instrumental",
        "backgroundmusic",
        "softmusic",
        "upbeatmusic",
        "latarbelakang",
    )
    if any(marker in stripped for marker in music_markers):
        return True
    return bool(re.fullmatch(r"[\(\)\[\]\{\}\s.。！？!?,，、;；:：-]+", value or ""))


def _sentence_candidates(text: str, limit: int = 2) -> List[str]:
    parts = re.split(r"[。！？!?；;\n]+", text)
    result = []
    for part in parts:
        cleaned = _clean_sentence(part)
        if cleaned:
            result.append(cleaned)
        if len(result) >= limit:
            break
    return result


def _clean_sentence(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip(" ，,。.!！?？；;：:")


def _limit_text_no_ellipsis(value: str, limit: int) -> str:
    text = _clean_sentence(value)
    return text if len(text) <= limit else text[:limit].rstrip(" ，,。.!！?？；;：:")


def _compact_for_match(value: str) -> str:
    return re.sub(r"\s+", "", str(value or "")).lower()


def _norm_case_path(value: Any) -> str:
    if not value:
        return ""
    return str(Path(str(value)).expanduser().resolve()).lower()


def _caption_from_path(value: Any) -> str:
    if not value:
        return ""
    path = Path(str(value))
    stem = path.stem.replace("_", " ").replace("-", " ").strip()
    return stem or path.name


def _copy_from_storyboard(storyboard: List[Dict[str, Any]]) -> str:
    lines = []
    for item in storyboard:
        beat = str(item.get("beat") or "").strip()
        copy = str(item.get("copy") or "").strip()
        if not copy or _copy_is_incomplete(copy):
            continue
        label = beat if beat else f"段落{len(lines) + 1}"
        lines.append(f"【{label}】{copy}")
    return "\n".join(lines)


def _fallback_copy(analysis: Dict[str, Any]) -> str:
    captions = [str(item.get("caption") or "").strip() for item in analysis.get("clips", [])]
    captions = [item for item in captions if item]
    if captions:
        return "\n".join(captions[:8])
    return "请根据已上传素材补充成片文案。"


def _pack_phrases(words: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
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
    if current and start is not None and prev_end is not None:
        phrases.append({"start": start, "end": prev_end, "text": " ".join(current)})
    return phrases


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
        raise ValueError("GLM content response must be a JSON object")
    return data


def _chat_completions_endpoint(api_base: str) -> str:
    base = api_base.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


def _ffmpeg_path() -> str:
    workspace_root = Path(config.PROJECT_ROOT).parent
    candidates = [
        os.getenv("FFMPEG_PATH"),
        os.path.join(config.PROJECT_ROOT, "tools", "ffmpeg.exe"),
        workspace_root / "video-use" / ".venv" / "Scripts" / "ffmpeg.exe",
        workspace_root / "video-edit-agent" / ".python_packages" / "static_ffmpeg" / "bin" / "win32" / "ffmpeg.exe",
        workspace_root
        / "hyperframes"
        / "node_modules"
        / ".bun"
        / "ffmpeg-static@5.3.0"
        / "node_modules"
        / "ffmpeg-static"
        / "ffmpeg.exe",
        Path(config.PROJECT_ROOT)
        / "hyperframes"
        / "node_modules"
        / ".bun"
        / "ffmpeg-static@5.3.0"
        / "node_modules"
        / "ffmpeg-static"
        / "ffmpeg.exe",
    ]
    for candidate in candidates:
        if candidate and os.path.isfile(str(candidate)):
            return str(candidate)
    return "ffmpeg"


def _job_id(prefix: str) -> str:
    return f"{datetime.now().strftime('%Y%m%d%H%M%S')}-{_slug(prefix)}"


def _safe_filename(filename: str) -> str:
    path = Path(filename)
    stem = _slug(path.stem) or "material"
    suffix = path.suffix.lower()
    return f"{stem}{suffix}"


def _unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    for index in range(1, 1000):
        candidate = path.with_name(f"{path.stem}-{index}{path.suffix}")
        if not candidate.exists():
            return candidate
    raise FileExistsError(f"Cannot allocate unique filename for {path}")


def _file_type(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in VIDEO_EXTS:
        return "video"
    if suffix in IMAGE_EXTS:
        return "image"
    if suffix in AUDIO_EXTS:
        return "audio"
    return "other"


def _slug(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip()).strip("-._")
    return value[:80] or "item"


def _string_list(value: Any) -> List[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    result = []
    for item in value:
        text = str(item).strip()
        if text:
            result.append(text)
    return result


def _float_or(value: Any, default: Optional[float]) -> Optional[float]:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _truncate(value: str, limit: int) -> str:
    value = value.strip()
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"
