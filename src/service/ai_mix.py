import json
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from textwrap import dedent
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

import config
from exceptions import CustomError, CustomException
from src.schemas.ai_mix import AiMixRequest
from src.service.add_audios import _add_audios_internal
from src.service.add_captions import add_captions
from src.service.add_effects import add_effects
from src.service.add_filters import add_filters
from src.service.add_images import add_image_to_draft
from src.service.add_videos import add_video_to_draft
from src.service.create_draft import create_draft
from src.service.glm_edl_planner import merge_glm_edl_into_analysis, plan_edl_with_glm
from src.service.narration_workflow import build_narration_from_copy, split_approved_copy, strip_visible_section_labels
from src.service.save_draft import save_draft
from src.service.video_use_analyzer import analyze_materials as analyze_with_video_use
import src.pyJianYingDraft as draft
from src.utils import helper
from src.utils.draft_cache import DRAFT_CACHE
from src.utils.logger import logger


PORTRAIT_CAPTION_DEFAULTS = {
    "font_size": 11,
    "transform_x": 0.0,
    "transform_y": -1150.0,
}
LANDSCAPE_CAPTION_DEFAULTS = {
    "font_size": 6,
    "transform_x": 0.0,
    "transform_y": -900.0,
}
DEFAULT_VIDEO_IN_ANIMATIONS = ["渐显", "轻微放大", "向上滑动", "动感放大"]
DEFAULT_VIDEO_OUT_ANIMATIONS = ["渐隐", "轻微放大", "向下滑动", "缩小"]
DEFAULT_VIDEO_LOOP_ANIMATIONS = ["轻微放大", "放大弹动", "左右分割", "四格滑动"]


def create_ai_mix_package(request: AiMixRequest) -> Dict[str, Any]:
    job_id = _build_job_id(request.project_name)
    work_dir = Path(config.TEMP_DIR) / "ai_mix_jobs" / job_id
    assets_dir = work_dir / "assets"
    work_dir.mkdir(parents=True, exist_ok=True)
    assets_dir.mkdir(parents=True, exist_ok=True)

    plan = _build_plan(request, job_id, str(work_dir), str(assets_dir))
    plan_path = work_dir / "plan.json"
    analysis_path = work_dir / "media_analysis.json"
    caption_material_edl_path = work_dir / "caption-material-edl.json"
    script_path = work_dir / "run_capcut_draft.py"
    video_use_brief_path = work_dir / "video-use-brief.md"
    hyperframes_brief_path = work_dir / "hyperframes-brief.md" if request.use_hyperframes else None
    if plan.get("caption_material_edl"):
        plan["caption_material_edl_path"] = str(caption_material_edl_path)

    plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    analysis_path.write_text(json.dumps(plan.get("media_analysis", {}), ensure_ascii=False, indent=2), encoding="utf-8")
    if plan.get("caption_material_edl"):
        caption_material_edl_path.write_text(json.dumps(plan["caption_material_edl"], ensure_ascii=False, indent=2), encoding="utf-8")
    script_path.write_text(_build_runner_script(), encoding="utf-8")
    video_use_brief_path.write_text(_build_video_use_brief(plan), encoding="utf-8")
    if hyperframes_brief_path:
        hyperframes_brief_path.write_text(_build_hyperframes_brief(plan), encoding="utf-8")

    hyperframes_result = None
    install_result = None
    visual_bake_enabled = request.use_hyperframes or request.auto_hyperframes or request.optimize_with_hyperframes

    if visual_bake_enabled:
        draft_url, hyperframes_result = _create_hyperframes_draft_from_plan(plan, job_id, request)
    else:
        draft_url = _create_draft_from_plan(plan)
    draft_id = _extract_draft_id(draft_url)

    should_install_draft = request.auto_install_draft and (
        not visual_bake_enabled or bool((hyperframes_result or {}).get("success"))
    )
    if should_install_draft:
        try:
            from src.service.local_draft import install_draft

            install_result = install_draft(
                draft_url=draft_url,
                draft_id=draft_id,
                target_dir=request.install_target_dir,
            )
        except Exception as exc:
            logger.warning("Automatic draft install failed: %s", exc)
            install_result = {"success": False, "message": str(exc)}
    elif request.auto_install_draft and visual_bake_enabled:
        install_result = {
            "success": False,
            "message": "HyperFrames visual bake failed, skipped installing the draft.",
        }

    logger.info("Created AI mix package %s at %s", job_id, work_dir)

    steps = [
        f"Review the edit strategy in {video_use_brief_path}",
        f"Draft created: {draft_url}",
        "Use the draft URL in the Draft Download tab to save it into the Jianying/CapCut drafts folder.",
        f"Optional fallback script: python {script_path}",
    ]
    if hyperframes_brief_path:
        steps.insert(1, f"HyperFrames visual bake brief: {hyperframes_brief_path}")
    if plan.get("caption_material_edl_path"):
        steps.insert(1, f"Caption-driven material EDL locked: {plan['caption_material_edl_path']}")
    if hyperframes_result:
        steps.append(f"Automatic HyperFrames: {hyperframes_result.get('message', hyperframes_result.get('success'))}")
    if install_result:
        steps.append(f"Automatic install: {install_result.get('installed_path') or install_result.get('message')}")
    narration = plan.get("narration") or {}
    if narration:
        steps.insert(1, f"Voiceover generated: {narration.get('voiceover_path')}")

    return {
        "job_id": job_id,
        "work_dir": str(work_dir),
        "plan_path": str(plan_path),
        "script_path": str(script_path),
        "draft_url": draft_url,
        "draft_id": draft_id,
        "hyperframes_brief_path": str(hyperframes_brief_path) if hyperframes_brief_path else None,
        "video_use_brief_path": str(video_use_brief_path),
        "analysis_path": str(analysis_path),
        "caption_material_edl_path": plan.get("caption_material_edl_path"),
        "voiceover_path": narration.get("voiceover_path"),
        "narration_timeline_path": narration.get("timeline_path"),
        "narration_total_duration": narration.get("total_duration"),
        "builtin_audio_result": None,
        "hyperframes_result": hyperframes_result,
        "install_result": install_result,
        "steps": steps,
    }


def _extract_draft_id(draft_url: Optional[str]) -> Optional[str]:
    if not draft_url:
        return None
    values = parse_qs(urlparse(draft_url).query).get("draft_id")
    return values[0] if values else None


def _create_hyperframes_draft_from_plan(
    plan: Dict[str, Any],
    job_id: str,
    request: AiMixRequest,
) -> Tuple[str, Dict[str, Any]]:
    """Create a draft whose visual main track is made only from rendered HF MP4s."""
    draft_url = create_draft(width=plan["width"], height=plan["height"])
    draft_id = _extract_draft_id(draft_url)
    if not draft_id:
        raise RuntimeError("Failed to extract draft_id from created draft URL")

    _add_plan_audio_tracks(draft_url, draft_id, plan, required=bool(plan.get("audio_tracks")))

    from src.service.hyperframes_optimizer import optimize_with_hyperframes

    result = optimize_with_hyperframes(
        draft_url=draft_url,
        job_id=job_id,
        style=request.hyperframes_style,
        width=request.width,
        height=request.height,
        quality="standard",
        auto_add_to_draft=True,
    )
    if not result.get("success"):
        raise RuntimeError(f"HyperFrames visual bake failed: {result.get('message') or 'unknown error'}")

    _add_plan_caption_track(draft_url, plan, required=bool(_build_plan_caption_sources(plan)))

    # 添加特效和滤镜轨道到剪映草稿（在 HyperFrames 渲染完成后）
    if plan.get("effects"):
        try:
            add_effects(draft_url=draft_url, effect_infos=json.dumps(plan["effects"], ensure_ascii=False))
            logger.info("Added effects track to HyperFrames draft")
        except Exception as exc:
            logger.warning("Skipping HyperFrames draft effects that could not be applied: %s", exc)

    if plan.get("filters"):
        try:
            add_filters(draft_url=draft_url, filter_infos=json.dumps(plan["filters"], ensure_ascii=False))
            logger.info("Added filters track to HyperFrames draft")
        except Exception as exc:
            logger.warning("Skipping HyperFrames draft filters that could not be applied: %s", exc)

    save_draft(draft_url)

    return draft_url, result


def _create_draft_from_plan(plan: Dict[str, Any]) -> str:
    draft_url = create_draft(width=plan["width"], height=plan["height"])
    draft_id = _extract_draft_id(draft_url)
    if not draft_id:
        raise RuntimeError("Failed to extract draft_id from created draft URL")

    prepared_videos = _prepare_plan_videos(plan, draft_id)
    prepared_images = _prepare_plan_images(plan, draft_id)
    _add_visuals_to_single_track(draft_id, prepared_videos, prepared_images)

    _add_plan_audio_tracks(draft_url, draft_id, plan, required=False)
    _add_plan_caption_track(draft_url, plan, required=False)

    if plan.get("effects"):
        try:
            add_effects(draft_url=draft_url, effect_infos=json.dumps(plan["effects"], ensure_ascii=False))
        except Exception as exc:
            logger.warning("Skipping AI mix effects that could not be applied: %s", exc)

    if plan.get("filters"):
        try:
            add_filters(draft_url=draft_url, filter_infos=json.dumps(plan["filters"], ensure_ascii=False))
        except Exception as exc:
            logger.warning("Skipping AI mix filters that could not be applied: %s", exc)

    save_draft(draft_url)
    return draft_url


def _add_plan_audio_tracks(draft_url: str, draft_id: str, plan: Dict[str, Any], *, required: bool) -> None:
    prepared_audios = _prepare_plan_audios(plan, draft_id)
    if not prepared_audios:
        return
    try:
        _add_audios_internal(
            draft_url=draft_url,
            audio_infos=json.dumps(prepared_audios, ensure_ascii=False),
            prepared_audios=prepared_audios,
        )
    except Exception as exc:
        if required:
            raise RuntimeError(f"Failed to add AI mix audio track: {exc}") from exc
        logger.warning("Skipping AI mix audio that could not be applied: %s", exc)


def _build_plan_caption_sources(plan: Dict[str, Any]) -> List[Dict[str, Any]]:
    captions_cfg = plan.get("captions", {})
    if not captions_cfg.get("enabled"):
        return []

    if captions_cfg.get("items"):
        return [
            {
                "start": item["start"],
                "end": item["end"],
                "text": item["text"],
                "font_size": captions_cfg.get("font_size", 11),
                "in_animation": captions_cfg.get("animation"),
                "in_animation_duration": 250000,
                "text_effect": captions_cfg.get("text_effect"),
            }
            for item in captions_cfg["items"]
            if item.get("text")
        ]

    caption_sources = [
        {
            "start": clip["start"],
            "end": clip["end"],
            "text": clip["caption"],
            "font_size": captions_cfg.get("font_size", 11),
            "in_animation": captions_cfg.get("animation"),
            "in_animation_duration": 250000,
            "text_effect": captions_cfg.get("text_effect"),
        }
        for clip in plan.get("clips", [])
        if clip.get("caption")
    ]
    caption_sources.extend(
        {
            "start": image["start"],
            "end": image["end"],
            "text": image["caption"],
            "font_size": captions_cfg.get("font_size", 11),
            "in_animation": captions_cfg.get("animation"),
            "in_animation_duration": 250000,
            "text_effect": captions_cfg.get("text_effect"),
        }
        for image in plan.get("image_clips", [])
        if image.get("caption")
    )
    return caption_sources


def _add_plan_caption_track(draft_url: str, plan: Dict[str, Any], *, required: bool) -> None:
    captions_cfg = plan.get("captions", {})
    caption_sources = _build_plan_caption_sources(plan)
    if not caption_sources:
        return
    try:
        add_captions(
            draft_url=draft_url,
            captions=json.dumps(caption_sources, ensure_ascii=False),
            text_color=captions_cfg.get("text_color", "#ffffff"),
            border_color=captions_cfg.get("border_color"),
            font_size=captions_cfg.get("font_size", 11),
            transform_x=captions_cfg.get("transform_x", 0.0),
            transform_y=captions_cfg.get("transform_y", 0.0),
            bold=True,
            has_shadow=True,
        )
    except Exception as exc:
        if required:
            raise RuntimeError(f"Failed to add AI mix caption track: {exc}") from exc
        logger.warning("Skipping AI mix captions that could not be applied: %s", exc)


def _prepare_plan_videos(plan: Dict[str, Any], draft_id: str) -> List[Dict[str, Any]]:
    draft_video_dir = Path(config.DRAFT_DIR) / draft_id / "assets" / "videos"
    draft_video_dir.mkdir(parents=True, exist_ok=True)
    videos = []

    for clip in plan["clips"]:
        source = str(clip["path"])
        video = {
            "video_url": source,
            "start": clip["start"],
            "end": clip["end"],
            "duration": clip["duration"],
            "source_start": clip.get("source_start", 0),
            "source_end": clip.get("source_end", clip.get("duration", 0)),
            "original_start": clip["start"],
            "original_end": clip["end"],
            "transition": clip.get("transition") if "transition" in clip else plan.get("video_transition"),
            "transition_duration": clip.get("transition_duration", plan.get("transition_duration", 300000)),
            "in_animation": clip.get("in_animation"),
            "out_animation": clip.get("out_animation"),
            "loop_animation": clip.get("loop_animation"),
            "in_animation_duration": clip.get("in_animation_duration"),
            "out_animation_duration": clip.get("out_animation_duration"),
            "loop_animation_duration": clip.get("loop_animation_duration"),
            "volume": clip.get("volume", 1.0),
        }

        if not source.startswith(("http://", "https://")):
            source_path = Path(source).expanduser()
            if not source_path.exists():
                raise FileNotFoundError(f"Media file does not exist: {source}")
            target_path = draft_video_dir / f"{clip['index'] + 1:03d}-{source_path.name}"
            if not target_path.exists() or target_path.stat().st_size != source_path.stat().st_size:
                shutil.copy2(source_path, target_path)
            video["local_video_path"] = str(target_path)

        videos.append(video)

    return videos


def _add_visuals_to_single_track(
    draft_id: str,
    prepared_videos: List[Dict[str, Any]],
    prepared_images: List[Dict[str, Any]],
) -> None:
    """Place all AI Mix visual materials on one Jianying video track."""
    if not prepared_videos and not prepared_images:
        return

    script = DRAFT_CACHE[draft_id]
    draft_dir = Path(config.DRAFT_DIR) / draft_id
    draft_video_dir = draft_dir / "assets" / "videos"
    draft_image_dir = draft_dir / "assets" / "images"
    draft_video_dir.mkdir(parents=True, exist_ok=True)
    draft_image_dir.mkdir(parents=True, exist_ok=True)

    # 使用主轨道（main_track）而不是创建新轨道
    main_track_name = "main_track"
    if main_track_name not in script.tracks:
        # 如果主轨道不存在，创建它
        script.add_track(track_type=draft.TrackType.video, track_name=main_track_name, relative_index=0)
        logger.info(f"Created main_track for AI Mix visuals")
    else:
        logger.info(f"Using existing main_track for AI Mix visuals")

    track_name = main_track_name

    timeline_items = [
        ("video", item.get("start", 0), index, dict(item))
        for index, item in enumerate(prepared_videos)
    ] + [
        ("image", item.get("start", 0), index, dict(item))
        for index, item in enumerate(prepared_images)
    ]
    timeline_items.sort(key=lambda item: (item[1], item[2]))

    current_end = 0
    for item_type, _, _, item in timeline_items:
        start = int(item.get("start") or 0)
        end = int(item.get("end") or start)
        duration = max(1, end - start)
        if start < current_end:
            item["start"] = current_end
            item["end"] = current_end + duration
            if item_type == "video":
                item["duration"] = duration

        if item_type == "video":
            add_video_to_draft(
                script,
                track_name,
                draft_video_dir=str(draft_video_dir),
                video=item,
                scene_timeline=None,
            )
        else:
            add_image_to_draft(
                script,
                track_name,
                draft_image_dir=str(draft_image_dir),
                image=item,
            )
        current_end = int(item["end"])

    script.save()


def _prepare_plan_images(plan: Dict[str, Any], draft_id: str) -> List[Dict[str, Any]]:
    draft_image_dir = Path(config.DRAFT_DIR) / draft_id / "assets" / "images"
    draft_image_dir.mkdir(parents=True, exist_ok=True)
    images = []

    for image in plan.get("image_clips", []):
        source = str(image["path"])
        item = {
            "image_url": source,
            "start": image["start"],
            "end": image["end"],
            "width": image.get("width"),
            "height": image.get("height"),
            "in_animation": image.get("in_animation"),
            "out_animation": image.get("out_animation"),
            "loop_animation": image.get("loop_animation"),
            "transition": image.get("transition"),
            "transition_duration": image.get("transition_duration", 500000),
        }

        if not source.startswith(("http://", "https://")):
            source_path = Path(source).expanduser()
            if not source_path.exists():
                raise FileNotFoundError(f"Image file does not exist: {source}")
            target_path = draft_image_dir / f"{image['index'] + 1:03d}-{source_path.name}"
            if not target_path.exists() or target_path.stat().st_size != source_path.stat().st_size:
                shutil.copy2(source_path, target_path)
            item["local_image_path"] = str(target_path)

        images.append(item)
    return images


def _prepare_plan_audios(plan: Dict[str, Any], draft_id: str) -> List[Dict[str, Any]]:
    draft_audio_dir = Path(config.DRAFT_DIR) / draft_id / "assets" / "audios"
    draft_audio_dir.mkdir(parents=True, exist_ok=True)
    audios = []

    for audio in plan.get("audio_tracks", []):
        source = str(audio["path"])

        # 修正：确保 end 和 duration 都不超过音频实际时长
        audio_duration = audio.get("duration")
        audio_start = audio["start"]
        audio_end = audio["end"]

        # 如果提供了 duration，确保 end 不超过 start + duration
        if audio_duration is not None:
            if audio_end > audio_start + audio_duration:
                logger.warning(f"Audio end {audio_end} exceeds start + duration {audio_start + audio_duration}, adjusting")
                audio_end = audio_start + audio_duration
            # 同时也确保 duration 本身是合理的（不能超过实际音频文件时长）
            # 这部分会在 add_audios 中通过实际检测的时长再次验证

        item = {
            "audio_url": source,
            "start": audio_start,
            "end": audio_end,
            "duration": None,
            "speed": audio.get("speed", 1.0),
            "volume": audio.get("volume", 0.35),
            "audio_effect": audio.get("audio_effect"),
        }
        if not source.startswith(("http://", "https://")):
            source_path = Path(source).expanduser()
            if not source_path.exists():
                raise FileNotFoundError(f"Audio file does not exist: {source}")
            target_path = draft_audio_dir / f"{audio['index'] + 1:03d}-{source_path.name}"
            if not target_path.exists() or target_path.stat().st_size != source_path.stat().st_size:
                shutil.copy2(source_path, target_path)
            item["local_audio_path"] = str(target_path)
        audios.append(item)
    return audios


def _build_job_id(project_name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", project_name.strip()).strip("-").lower()
    slug = slug or "ai-mix"
    return f"{datetime.now().strftime('%Y%m%d%H%M%S')}-{slug[:40]}"


def _append_analysis_note(summary: Optional[str], note: str) -> str:
    summary = (summary or "").strip()
    return f"{summary}\n{note}" if summary else note


def _to_us(seconds: float) -> int:
    return int(round(seconds * 1_000_000))


def _float_or(value: Any, default: Optional[float]) -> Optional[float]:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _count_words(text: str) -> int:
    """Count Chinese characters and English words, excluding punctuation."""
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


def _limit_copy_by_duration(value: Optional[str], target_duration: Optional[float], chars_per_second: float = 5.0) -> str:
    try:
        max_words = int(float(target_duration or 0) * chars_per_second)
    except (TypeError, ValueError):
        max_words = 0
    raw_text = str(value or "").strip()

    if max_words <= 0:
        return raw_text

    # Check if current text is within limit
    if _count_words(raw_text) <= max_words:
        return raw_text

    # Truncate to word limit
    return _truncate_to_word_count(raw_text, max_words)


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

    return _trim_copy_boundary(result)


def _limit_copy_by_chars(value: Optional[str], max_chars: int) -> str:
    text = re.sub(r"\s+", "", str(value or "").strip())
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    return _trim_copy_boundary(text[:max(1, max_chars)])


def _limit_copy_lines(lines: List[str], max_chars: int) -> str:
    remaining = max(1, max_chars)
    remaining_lines = len(lines)
    limited: List[str] = []
    for line in lines:
        if remaining <= 0:
            break
        budget = max(1, remaining // max(1, remaining_lines))
        piece = _trim_copy_boundary(line[: min(len(line), budget)])
        limited.append(piece)
        remaining -= len(piece)
        remaining_lines -= 1
    return "\n".join(item for item in limited if item)


def _trim_copy_boundary(cut: str) -> str:
    boundary = max(cut.rfind(mark) for mark in "。！？；，、")
    if boundary >= max(8, int(len(cut) * 0.55)):
        cut = cut[: boundary + 1]
    return cut.rstrip("，、；：")


def _truncate(value: str, limit: int) -> str:
    """Truncate a string to limit characters without leaving edge punctuation."""
    value = _strip_text_edge_punctuation(value)
    return value if len(value) <= limit else _strip_text_edge_punctuation(value[:limit].rstrip())


def _strip_text_edge_punctuation(value: Any) -> str:
    return str(value or "").strip().strip(" \t\r\n，。！？；、,.!?;:：…")


def _extract_keywords(text: str) -> set:
    """Extract meaningful keywords from Chinese/mixed text for matching.

    Enhanced to extract more granular keywords including:
    - Multi-character phrases (2+ chars)
    - Single important characters
    - English words and product names
    - Numbers
    """
    if not text:
        return set()
    keywords: set = set()

    # Extract longer Chinese phrases (4+ characters) - highest priority
    for match in re.findall(r"[\u4e00-\u9fff]{4,}", text):
        keywords.add(match)

    # Extract medium Chinese phrases (2-3 characters)
    for match in re.findall(r"[\u4e00-\u9fff]{2,3}", text):
        keywords.add(match)

    # Extract single Chinese characters (for fine-grained matching)
    for char in re.findall(r"[\u4e00-\u9fff]", text):
        keywords.add(char)

    # Extract English words and product names (case-insensitive)
    for match in re.findall(r"[a-zA-Z][a-zA-Z0-9]*", text):
        if len(match) >= 2:  # Include shorter English words
            keywords.add(match.lower())

    # Extract numbers (for product specs, quantities, etc.)
    for match in re.findall(r"\d+", text):
        keywords.add(match)

    return keywords


def _keyword_overlap_score(set_a: set, set_b: set) -> float:
    """Compute similarity score between two keyword sets, weighting longer matches.

    Enhanced scoring:
    - Longer phrases get much higher weight (more specific matching)
    - Medium phrases get good weight
    - Single characters get minimal weight (too generic)
    """
    if not set_a or not set_b:
        return 0.0
    common = set_a & set_b
    if not common:
        return 0.0

    score = 0.0
    for kw in common:
        kw_len = len(kw)
        if kw_len >= 6:
            # Very long phrases: highly specific (e.g., "\u9ed1\u8272\u63d0\u7ef3\u70b9\u7f00")
            score += 8.0
        elif kw_len >= 4:
            # Long phrases: specific (e.g., "\u5496\u5561\u676f", "Geleimei")
            score += 5.0
        elif kw_len >= 3:
            # Medium phrases: moderately specific (e.g., "\u676f\u8eab", "\u718a\u732b")
            score += 3.0
        elif kw_len == 2:
            # Short phrases: somewhat generic (e.g., "\u767d\u8272", "\u73af\u7ed5")
            score += 1.5
        else:
            # Single characters or numbers: very generic
            score += 0.2

    return score


def _classify_visual_intent(text: str, beat: str = "") -> str:
    """Classify what kind of visual support one subtitle sentence needs."""
    value = f"{beat} {text}".lower()
    if _has_any_text(value, ("对比", "相比", "不是", "不用", "更", "前后", "区别", "contrast", "vs")):
        return "comparison"
    if _has_any_text(value, ("防漏", "保温", "保冷", "续航", "容量", "密封", "功能", "解决", "适合", "耐用", "省心")):
        return "function"
    if _has_any_text(value, ("细节", "材质", "杯盖", "杯身", "做工", "纹理", "特写", "近看", "质地", "边缘")):
        return "detail"
    if _has_any_text(value, ("场景", "通勤", "户外", "办公室", "厨房", "夏天", "出门", "旅行", "随身", "日常")):
        return "scenario"
    if _has_any_text(value, ("氛围", "质感", "高级", "清凉", "舒服", "好看", "干净", "简约", "治愈")):
        return "atmosphere"
    return "selling_point"


def _has_any_text(text: str, needles: Tuple[str, ...]) -> bool:
    return any(item.lower() in text for item in needles if item)


def _intent_visual_score(intent: str, visual: Dict[str, Any]) -> float:
    """Score visual material based on intent matching.

    Increased weight from 1.5 to 3.0 to make intent matching more impactful.
    """
    haystack = " ".join(
        str(visual.get(key) or "")
        for key in ("transcript_text", "caption", "reason", "description", "usable_for", "name")
    ).lower()
    haystack += " " + Path(str(visual.get("path") or "")).stem.lower()

    intent_needles = {
        "comparison": ("对比", "前后", "变化", "区别", "compare", "contrast"),
        "function": ("功能", "防漏", "密封", "保温", "保冷", "续航", "容量", "使用", "演示", "实用"),
        "detail": ("细节", "特写", "近景", "材质", "纹理", "杯盖", "杯身", "印着", "图案", "close", "detail"),
        "scenario": ("场景", "通勤", "户外", "办公室", "日常", "旅行", "使用", "放在", "电脑前"),
        "atmosphere": ("氛围", "质感", "高级", "清凉", "干净", "美感", "展示", "好看", "治愈", "可爱", "温柔"),
        "selling_point": ("卖点", "亮点", "展示", "产品", "优势", "咖啡", "杯子"),
    }

    # Increased weight from 1.5 to 3.0 for better differentiation
    return 3.0 if _has_any_text(haystack, intent_needles.get(intent, ())) else 0.0


def _emphasis_style_for_intent(intent: str) -> str:
    return {
        "comparison": "split_compare",
        "function": "metric_card",
        "detail": "detail_callout",
        "scenario": "scene_label",
        "atmosphere": "soft_glow",
        "selling_point": "info_card",
    }.get(intent, "info_card")


def _needs_info_card(intent: str, text: str) -> bool:
    _ = intent, text
    return True


def _match_materials_to_sections(
    visuals: List[Dict[str, Any]],
    segments: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Match visual materials to narration segments by content similarity.

    Uses transcript text, caption, reason, and filename keywords to score
    each (segment, visual) pair, then assigns the best material per segment.
    Falls back to round-robin for segments with no keyword overlap.
    Returns a list aligned with segments — each element is the matched visual.
    """
    return [item["visual"] for item in _match_materials_to_sections_with_scores(visuals, segments)]


def _match_materials_to_sections_with_scores(
    visuals: List[Dict[str, Any]],
    segments: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Match each subtitle/copy segment to one visual and keep debug scores.

    Prioritizes using different materials for each segment to avoid repetition.
    """
    if not visuals or not segments:
        return []
    if len(visuals) == 1:
        return [{"visual": visuals[0], "score": 0.0, "match_type": "single_material"} for _ in segments]

    segment_keywords = [_extract_keywords(str(seg.get("text") or "")) for seg in segments]

    visual_keywords: List[set] = []
    for v in visuals:
        parts = [
            v.get("transcript_text") or "",
            v.get("caption") or "",
            v.get("reason") or "",
            v.get("description") or "",
            v.get("usable_for") or "",
            v.get("name") or "",
            Path(v.get("path", "")).stem,
        ]
        visual_keywords.append(_extract_keywords(" ".join(parts)))

    scores: List[List[float]] = []
    for si, seg_kw in enumerate(segment_keywords):
        intent = str(segments[si].get("visual_intent") or _classify_visual_intent(str(segments[si].get("text") or ""), str(segments[si].get("beat") or "")))
        row = []
        for vi, vis_kw in enumerate(visual_keywords):
            row.append(_keyword_overlap_score(seg_kw, vis_kw) + _intent_visual_score(intent, visuals[vi]))
        scores.append(row)

    # Track which visuals have been used
    used_visual_indices: set[int] = set()
    result = []

    for si, row in enumerate(scores):
        best_score = -1.0
        best_visual_index = -1
        match_type = "round_robin"

        # First pass: try to find best unused material
        for vi, score in enumerate(row):
            if vi not in used_visual_indices and score > best_score:
                best_score = score
                best_visual_index = vi
                match_type = "semantic" if score > 0 else "round_robin"

        # If all materials are used or no good match found, allow reuse
        if best_visual_index == -1:
            # Find the best score even if already used
            best_score = max(row) if row else 0.0
            if best_score > 0:
                best_visual_index = row.index(best_score)
                match_type = "semantic_reused"
            else:
                # Fallback to round-robin among least-used materials
                best_visual_index = si % len(visuals)
                match_type = "round_robin_reused"

        used_visual_indices.add(best_visual_index)

        result.append(
            {
                "visual": visuals[best_visual_index],
                "score": round(float(scores[si][best_visual_index] if scores else 0.0), 3),
                "match_type": match_type,
            }
        )
    return result


def _segments_for_visual_timeline(narration: Dict[str, Any], visuals: Any) -> List[Dict[str, Any]]:
    """Return subtitle/copy-driven sections for visual layout.

    The EDL layer is locked before HyperFrames: adjacent subtitle items can be
    grouped into one visual section, then each section decides its material,
    source trim, timeline range, intent, and emphasis style.
    """
    caption_items = [
        item
        for item in narration.get("caption_items", [])
        if item.get("text") and item.get("end", 0) > item.get("start", 0)
    ]
    visual_count = _visual_count_for_timeline(visuals)
    visual_budgets = _visual_budgets_for_timeline(visuals)
    if caption_items:
        grouped_caption_items = _group_caption_items_for_visuals(caption_items, visual_budgets)
        segments = []
        for index, group in enumerate(grouped_caption_items):
            text = str(group.get("text") or "").strip()
            beat = str(group.get("beat") or _beat_for_caption_index(index, len(grouped_caption_items)))
            intent = _classify_visual_intent(text, beat)
            segments.append(
                {
                    "index": index,
                    "beat": beat,
                    "text": text,
                    "start": int(group["start"]),
                    "end": int(group["end"]),
                    "visual_intent": intent,
                    "emphasis_style": _emphasis_style_for_intent(intent),
                    "info_card": _needs_info_card(intent, text),
                    "caption_count": int(group.get("caption_count") or 1),
                    "captions": list(group.get("captions") or []),
                }
            )
        return segments

    base_segments = [seg for seg in narration.get("segments", []) if seg.get("end", 0) > seg.get("start", 0)]
    if visual_count <= 1 or len(base_segments) >= visual_count:
        return [_enrich_visual_segment(seg, index, len(base_segments)) for index, seg in enumerate(base_segments)]

    if base_segments:
        start_us = int(base_segments[0]["start"])
        end_us = int(base_segments[-1]["end"])
    else:
        start_us = 0
        end_us = int(float(narration.get("total_duration") or 0) * 1_000_000)
    if end_us <= start_us:
        return base_segments

    text = str(base_segments[0].get("text") or "") if base_segments else ""
    split_segments = []
    for index in range(visual_count):
        seg_start = start_us + round((end_us - start_us) * index / visual_count)
        seg_end = start_us + round((end_us - start_us) * (index + 1) / visual_count)
        split_segments.append(
            _enrich_visual_segment(
                {
                    "index": index,
                    "beat": f"CLIP {index + 1}",
                    "text": text,
                    "start": seg_start,
                    "end": seg_end,
                },
                index,
                visual_count,
            )
        )
    return split_segments


def _group_caption_items_for_visuals(
    caption_items: List[Dict[str, Any]],
    visual_budgets: Optional[List[float]] = None,
) -> List[Dict[str, Any]]:
    if len(caption_items) <= 1:
        return list(caption_items)

    duration_targets = _visual_group_duration_targets(caption_items, visual_budgets or [])
    if not duration_targets:
        return list(caption_items)

    grouped: List[Dict[str, Any]] = []
    group_start_index = 0
    group_index = 0

    while group_start_index < len(caption_items):
        target_duration = duration_targets[group_index % len(duration_targets)]
        group_end_index = _caption_group_end_index(caption_items, group_start_index, target_duration)

        chunk = caption_items[group_start_index : group_end_index + 1]
        text = " ".join(
            _strip_text_edge_punctuation(str(item.get("text") or ""))
            for item in chunk
            if str(item.get("text") or "").strip()
        ).strip()
        grouped.append(
            {
                "start": int(chunk[0]["start"]),
                "end": int(chunk[-1]["end"]),
                "text": text,
                "caption_count": len(chunk),
                "captions": [str(item.get("text") or "").strip() for item in chunk if str(item.get("text") or "").strip()],
                "caption_items": list(chunk),
            }
        )
        group_start_index = group_end_index + 1
        group_index += 1

    return _ensure_min_visual_groups(grouped, caption_items, len(visual_budgets or [])) or list(caption_items)


def _target_visual_group_count(caption_count: int, visual_count: int, total_duration_us: int) -> int:
    if caption_count <= 1:
        return caption_count
    avg_caption_duration = max(1.0, total_duration_us / max(1, caption_count))
    caption_based = max(1, int(round(total_duration_us / max(1.0, avg_caption_duration * 2.0))))
    if visual_count > 0:
        return max(1, min(caption_count, round((caption_based + min(caption_count, visual_count)) / 2)))
    return max(1, min(caption_count, caption_based))


def _visual_count_for_timeline(visuals: Any) -> int:
    if isinstance(visuals, int):
        return max(0, visuals)
    if isinstance(visuals, list):
        return len(visuals)
    return 0


def _visual_budgets_for_timeline(visuals: Any) -> List[float]:
    if isinstance(visuals, int):
        return []
    budgets: List[float] = []
    for visual in visuals or []:
        if not isinstance(visual, dict):
            continue
        budget = _single_visual_budget_seconds(visual)
        if budget and budget > 0:
            budgets.append(float(budget))
    return budgets


def _visual_group_duration_targets(caption_items: List[Dict[str, Any]], visual_budgets: List[float]) -> List[int]:
    caption_durations = [
        max(1, int(item["end"]) - int(item["start"]))
        for item in caption_items
        if item.get("end", 0) > item.get("start", 0)
    ]
    if not caption_durations:
        return []

    total_duration = max(1, int(caption_items[-1]["end"]) - int(caption_items[0]["start"]))
    avg_caption_duration = total_duration / max(1, len(caption_items))
    median_caption_duration = _median_number(caption_durations)
    caption_hint = max(avg_caption_duration * 1.7, median_caption_duration * 2.1)
    lower_bound = max(250_000, median_caption_duration * 0.9)
    caption_upper = max(caption_hint * 2.2, median_caption_duration * 3.4, avg_caption_duration * 2.8)

    budget_targets: List[int] = []
    for budget in visual_budgets:
        budget_us = max(1, _to_us(float(budget)))
        blended = budget_us * 0.55 + caption_hint * 0.45
        upper_bound = min(total_duration, max(caption_hint, min(caption_upper, budget_us * 1.2)))
        budget_targets.append(int(round(_clamp_number(blended, lower_bound, max(lower_bound, upper_bound)))))

    if budget_targets:
        return budget_targets
    return [int(round(_clamp_number(caption_hint, lower_bound, min(total_duration, caption_upper))))]


def _ensure_min_visual_groups(
    groups: List[Dict[str, Any]],
    caption_items: List[Dict[str, Any]],
    visual_count: int,
) -> List[Dict[str, Any]]:
    min_groups = min(len(caption_items), max(1, visual_count or 1))
    if len(groups) >= min_groups:
        return groups

    expanded = [dict(group) for group in groups]
    while len(expanded) < min_groups:
        split_index = _best_group_to_split(expanded)
        if split_index is None:
            break
        group = expanded.pop(split_index)
        captions = list(group.get("caption_items") or [])
        if len(captions) <= 1:
            expanded.insert(split_index, group)
            break
        midpoint = max(1, len(captions) // 2)
        left = _group_from_caption_chunk(captions[:midpoint])
        right = _group_from_caption_chunk(captions[midpoint:])
        expanded[split_index:split_index] = [left, right]
    for group in expanded:
        group.pop("caption_items", None)
    return expanded


def _best_group_to_split(groups: List[Dict[str, Any]]) -> Optional[int]:
    best_index: Optional[int] = None
    best_score = 0
    for index, group in enumerate(groups):
        captions = list(group.get("caption_items") or [])
        if len(captions) <= 1:
            continue
        duration = int(group.get("end") or 0) - int(group.get("start") or 0)
        score = len(captions) * 1_000_000 + max(0, duration)
        if score > best_score:
            best_score = score
            best_index = index
    return best_index


def _group_from_caption_chunk(chunk: List[Dict[str, Any]]) -> Dict[str, Any]:
    text = " ".join(
        _strip_text_edge_punctuation(str(item.get("text") or ""))
        for item in chunk
        if str(item.get("text") or "").strip()
    ).strip()
    return {
        "start": int(chunk[0]["start"]),
        "end": int(chunk[-1]["end"]),
        "text": text,
        "caption_count": len(chunk),
        "captions": [str(item.get("text") or "").strip() for item in chunk if str(item.get("text") or "").strip()],
        "caption_items": list(chunk),
    }


def _caption_group_end_index(caption_items: List[Dict[str, Any]], start_index: int, target_duration: int) -> int:
    end_index = start_index
    start_time = int(caption_items[start_index]["start"])
    while end_index + 1 < len(caption_items):
        current_end = int(caption_items[end_index]["end"])
        next_end = int(caption_items[end_index + 1]["end"])
        current_duration = max(1, current_end - start_time)
        next_duration = max(1, next_end - start_time)

        if _caption_beat_changes(caption_items[end_index], caption_items[end_index + 1]):
            if current_duration >= target_duration * 0.55 or end_index > start_index:
                break

        if current_duration >= target_duration:
            break

        if next_duration > target_duration:
            current_gap = abs(target_duration - current_duration)
            next_gap = abs(next_duration - target_duration)
            if end_index > start_index or current_duration >= target_duration * 0.65:
                if current_gap <= next_gap or current_duration >= target_duration * 0.75:
                    break

        end_index += 1
    return end_index


def _caption_beat_changes(current: Dict[str, Any], next_item: Dict[str, Any]) -> bool:
    current_beat = str(current.get("beat") or "").strip()
    next_beat = str(next_item.get("beat") or "").strip()
    return bool(current_beat and next_beat and current_beat != next_beat)


def _median_number(values: List[float]) -> float:
    clean = sorted(float(value) for value in values if value is not None)
    if not clean:
        return 0.0
    middle = len(clean) // 2
    if len(clean) % 2:
        return clean[middle]
    return (clean[middle - 1] + clean[middle]) / 2


def _clamp_number(value: float, lower: float, upper: float) -> float:
    return min(max(value, lower), upper)


def _enrich_visual_segment(segment: Dict[str, Any], index: int, total: int) -> Dict[str, Any]:
    item = dict(segment)
    text = str(item.get("text") or "")
    beat = str(item.get("beat") or _beat_for_caption_index(index, total))
    intent = _classify_visual_intent(text, beat)
    item["index"] = int(item.get("index", index))
    item["beat"] = beat
    item["visual_intent"] = intent
    item["emphasis_style"] = _emphasis_style_for_intent(intent)
    item["info_card"] = _needs_info_card(intent, text)
    return item


def _beat_for_caption_index(index: int, total: int) -> str:
    if index == 0:
        return "HOOK"
    if total > 1 and index == total - 1:
        return "CTA"
    return f"POINT{index}"


def _caption_visual_reason(
    caption: str,
    visual: Dict[str, Any],
    intent: str,
    score: float,
    match_type: str,
) -> str:
    name = visual.get("name") or Path(str(visual.get("path") or "")).name
    if match_type == "semantic" and score > 0:
        return f"字幕“{_truncate(caption, 18)}”按{intent}意图匹配到素材“{name}”，关键词/用途得分 {score:.1f}。"
    if match_type == "single_material":
        return f"素材池只有一个可用画面，字幕“{_truncate(caption, 18)}”锁定到“{name}”。"
    return f"字幕“{_truncate(caption, 18)}”未找到强语义重合，按素材轮换锁定到“{name}”。"


def _pick_card_focus(
    caption: str,
    visual: Dict[str, Any],
    intent: str,
    used_focuses: set[str],
) -> Tuple[str, List[str]]:
    candidates = _card_focus_candidates(caption, visual, intent)
    normalized_used = set(used_focuses or set())
    chosen = ""
    for candidate in candidates:
        key = _normalize_focus_key(candidate)
        if key and key not in normalized_used:
            chosen = candidate
            break
    if not chosen:
        chosen = candidates[0] if candidates else _fallback_card_focus(intent)
    return chosen, candidates[:6]


def _card_focus_candidates(caption: str, visual: Dict[str, Any], intent: str) -> List[str]:
    """Generate card focus candidates without using caption text.

    Only use visual metadata and intent-based defaults.
    """
    haystack = " ".join(
        str(value or "")
        for value in (
            # visual.get("caption"),  # ← 移除：不使用字幕内容
            visual.get("transcript_text"),
            visual.get("description"),
            visual.get("usable_for"),
            visual.get("reason"),
            visual.get("name"),
            Path(str(visual.get("path") or "")).stem,
        )
    )
    candidates: List[str] = []
    for needle in _focus_needles_for_intent(intent):
        if needle and needle in haystack:
            candidates.append(needle)
    # 不再从字幕中提取焦点词
    # candidates.extend(_focus_terms_from_text(caption))  # 移除
    candidates.extend(_focus_terms_from_text(haystack))
    candidates.extend(_fallback_focus_candidates(intent))

    result: List[str] = []
    seen: set[str] = set()
    for value in candidates:
        cleaned = _truncate(_strip_text_edge_punctuation(value), 8)
        key = _normalize_focus_key(cleaned)
        if not cleaned or not key or key in seen:
            continue
        seen.add(key)
        result.append(cleaned)
    return result


def _focus_needles_for_intent(intent: str) -> Tuple[str, ...]:
    mapping = {
        "function": ("防漏", "密封", "保温", "保冷", "续航", "容量", "耐用", "防滑", "便携", "实用"),
        "detail": ("杯盖", "杯身", "材质", "纹理", "细节", "做工", "边缘", "特写", "不锈钢", "按键"),
        "scenario": ("通勤", "户外", "办公", "夏日", "旅行", "日常", "随身", "车载", "运动", "送礼"),
        "atmosphere": ("质感", "高级", "清爽", "简约", "配色", "氛围", "颜值", "清凉", "干净", "光泽"),
        "comparison": ("对比", "升级", "区别", "变化", "前后", "更稳", "更轻", "更能装"),
        "selling_point": ("亮点", "卖点", "核心", "重点", "设计", "体验", "场景", "功能"),
    }
    return mapping.get(str(intent or ""), ())


def _focus_terms_from_text(text: str) -> List[str]:
    stopwords = {
        "产品", "视频", "素材", "镜头", "画面", "展示", "电商", "内容", "感觉", "这个", "那个", "真的",
        "可以", "适合", "一下", "时候", "使用", "体验", "重点", "卖点", "亮点", "场景", "功能", "细节",
    }
    terms = re.findall(r"[\u4e00-\u9fff]{2,6}|[A-Za-z0-9]{3,12}", str(text or ""))
    result: List[str] = []
    for term in terms:
        cleaned = _strip_text_edge_punctuation(term)
        if len(cleaned) < 2 or cleaned in stopwords:
            continue
        result.append(cleaned)
    return result


def _fallback_focus_candidates(intent: str) -> List[str]:
    mapping = {
        "function": ["功能亮点", "密封防漏", "保温表现", "便携体验"],
        "detail": ["杯盖细节", "材质特写", "杯身纹理", "做工边缘"],
        "scenario": ["通勤场景", "户外随身", "夏日补水", "办公桌面"],
        "atmosphere": ["配色质感", "清爽氛围", "简约颜值", "高级外观"],
        "comparison": ["升级对比", "细节变化", "使用区别", "体验提升"],
        "selling_point": ["核心卖点", "重点信息", "设计亮点", "内容重点"],
    }
    return list(mapping.get(str(intent or ""), ["核心亮点", "内容重点", "画面重点"]))


def _fallback_card_focus(intent: str) -> str:
    values = _fallback_focus_candidates(intent)
    return values[0] if values else "核心亮点"


def _normalize_focus_key(value: str) -> str:
    return re.sub(r"[\s\W_]+", "", str(value or "").lower())


def _apply_narration_timeline(
    media_analysis: Dict[str, Any],
    request: AiMixRequest,
    narration: Dict[str, Any],
) -> Dict[str, Any]:
    if not request.align_timeline_to_voiceover:
        result = dict(media_analysis or {})
        result["audio_tracks"] = narration.get("audio_tracks", [])
        result["summary"] = _append_analysis_note(
            result.get("summary"),
            "已根据确认文案生成配音和字幕，但未重排画面时间轴。",
        )
        return result

    visuals = _collect_visual_sources(media_analysis or {}, request)
    if not visuals:
        result = dict(media_analysis or {})
        result["audio_tracks"] = narration.get("audio_tracks", [])
        result["summary"] = _append_analysis_note(
            result.get("summary"),
            "已根据确认文案生成配音和字幕；未找到可重排的视频/图片素材。",
        )
        return result

    _trim_narration_to_visual_budget(narration, visuals)
    segments = _segments_for_visual_timeline(narration, visuals)
    assignments = _match_materials_to_sections_with_scores(visuals, segments)
    if not assignments:
        assignments = [{"visual": visuals[index % len(visuals)], "score": 0.0, "match_type": "fallback"} for index in range(len(segments))]

    clips: List[Dict[str, Any]] = []
    image_clips: List[Dict[str, Any]] = []
    edl_segments: List[Dict[str, Any]] = []
    source_offsets: Dict[str, float] = {}
    used_card_focuses: set[str] = set()

    for index, segment in enumerate(segments):
        assignment = assignments[index] if index < len(assignments) else assignments[index % len(assignments)]
        visual = assignment["visual"]
        start_us = int(segment["start"])
        end_us = int(segment["end"])
        duration_s = max(0.2, (end_us - start_us) / 1_000_000)
        caption = str(segment.get("text") or "")
        beat = str(segment.get("beat") or f"CLIP {index + 1}")
        visual_intent = str(segment.get("visual_intent") or _classify_visual_intent(caption, beat))
        emphasis_style = str(segment.get("emphasis_style") or _emphasis_style_for_intent(visual_intent))
        info_card = bool(segment.get("info_card", _needs_info_card(visual_intent, caption)))
        match_score = float(assignment.get("score") or 0.0)
        match_type = str(assignment.get("match_type") or "fallback")
        card_focus, focus_candidates = _pick_card_focus(caption, visual, visual_intent, used_card_focuses)
        forbidden_focuses = sorted(used_card_focuses)
        used_card_focuses.add(_normalize_focus_key(card_focus))
        caption_count = int(segment.get("caption_count") or 1)
        segment_captions = [
            _strip_text_edge_punctuation(str(item))
            for item in segment.get("captions", [])
            if str(item or "").strip()
        ]
        if not segment_captions and caption:
            segment_captions = [_strip_text_edge_punctuation(caption)]

        if visual["file_type"] == "image":
            edl_item = {
                "index": index,
                "copy_index": int(segment.get("index", index)),
                "caption": _strip_text_edge_punctuation(caption),
                "beat": beat,
                "visual_intent": visual_intent,
                "path": visual["path"],
                "file_type": "image",
                "timeline_start": round(start_us / 1_000_000, 3),
                "timeline_end": round(end_us / 1_000_000, 3),
                "source_start": 0.0,
                "source_end": duration_s,
                "match_score": match_score,
                "match_type": match_type,
                "info_card": info_card,
                "emphasis_style": emphasis_style,
                "caption_count": caption_count,
                "captions": segment_captions,
                "card_focus": card_focus,
                "focus_candidates": focus_candidates,
                "forbidden_focuses": forbidden_focuses,
                "reason": _caption_visual_reason(caption, visual, visual_intent, match_score, match_type),
            }
            edl_segments.append(edl_item)
            image_clips.append(
                {
                    "index": len(image_clips),
                    "path": visual["path"],
                    "start": start_us,
                    "end": end_us,
                    "width": visual.get("width"),
                    "height": visual.get("height"),
                    "in_animation": visual.get("in_animation") or "渐显",
                    "out_animation": visual.get("out_animation") or "渐隐",
                    "loop_animation": visual.get("loop_animation") or "轻微放大",
                    "transition": request.transition,
                    "transition_duration": request.transition_duration,
                    "caption": _strip_text_edge_punctuation(caption),
                    "beat": beat,
                    "visual_intent": visual_intent,
                    "info_card": info_card,
                    "emphasis_style": emphasis_style,
                    "caption_count": caption_count,
                    "captions": segment_captions,
                    "card_focus": card_focus,
                    "focus_candidates": focus_candidates,
                    "forbidden_focuses": forbidden_focuses,
                    "match_score": match_score,
                    "match_type": match_type,
                    "reason": edl_item["reason"],
                }
            )
            continue

        # 根据配音段落时长裁剪视频素材
        # 获取视频素材的实际时长
        reason = _caption_visual_reason(caption, visual, visual_intent, match_score, match_type)
        source_slices = _build_reused_video_slices(visual, duration_s, source_offsets)
        slice_cursor_s = start_us / 1_000_000
        for slice_index, source_slice in enumerate(source_slices):
            source_start = float(source_slice["source_start"])
            source_end = float(source_slice["source_end"])
            slice_duration_s = max(0.001, source_end - source_start)
            timeline_start_s = slice_cursor_s
            if slice_index == len(source_slices) - 1:
                timeline_end_s = end_us / 1_000_000
            else:
                timeline_end_s = min(end_us / 1_000_000, timeline_start_s + slice_duration_s)
            slice_cursor_s = timeline_end_s
            slice_info_card = info_card if slice_index == 0 else False
            slice_transition = request.transition if slice_index == len(source_slices) - 1 else None

            edl_segments.append(
                {
                    "index": len(edl_segments),
                    "copy_index": int(segment.get("index", index)),
                    "caption": _strip_text_edge_punctuation(caption),
                    "beat": beat,
                    "visual_intent": visual_intent,
                    "path": visual["path"],
                    "file_type": "video",
                    "timeline_start": round(timeline_start_s, 3),
                    "timeline_end": round(timeline_end_s, 3),
                    "source_start": round(source_start, 3),
                    "source_end": round(source_end, 3),
                    "match_score": match_score,
                    "match_type": match_type,
                    "info_card": slice_info_card,
                    "emphasis_style": emphasis_style,
                    "caption_count": caption_count,
                    "captions": segment_captions,
                    "card_focus": card_focus,
                    "focus_candidates": focus_candidates,
                    "forbidden_focuses": forbidden_focuses,
                    "reason": reason,
                    "is_continuation": slice_index > 0,
                }
            )

            clips.append(
                {
                    "index": len(clips),
                    "path": visual["path"],
                    "start": timeline_start_s,
                    "end": timeline_end_s,
                    "source_start": source_start,
                    "source_end": source_end,
                    "caption": _strip_text_edge_punctuation(caption),
                    "beat": beat,
                    "volume": visual.get("volume", 0.35 if narration else 1.0),
                    "visual_intent": visual_intent,
                    "info_card": slice_info_card,
                    "emphasis_style": emphasis_style,
                    "caption_count": caption_count,
                    "captions": segment_captions,
                    "card_focus": card_focus,
                    "focus_candidates": focus_candidates,
                    "forbidden_focuses": forbidden_focuses,
                    "match_score": match_score,
                    "match_type": match_type,
                    "reason": reason,
                    "transition": slice_transition,
                    "transition_duration": request.transition_duration,
                    "is_continuation": slice_index > 0,
                }
            )

        first_slice = source_slices[0]
        last_slice = source_slices[-1]
        logger.info(
            f"瑙嗛鐗囨 {index+1}: 鏃堕棿杞?{start_us/1_000_000:.2f}s-{end_us/1_000_000:.2f}s, "
            f"绱犳潗瑁佸壀 {float(first_slice['source_start']):.2f}s-{float(last_slice['source_end']):.2f}s, 鏃堕暱 {duration_s:.2f}s, "
            f"slices={len(source_slices)}, intent={visual_intent}, card_focus={card_focus}, candidates={focus_candidates[:3]}"
        )

    result = dict(media_analysis or {})
    result["clips"] = clips
    result["image_clips"] = image_clips
    result["audio_tracks"] = narration.get("audio_tracks", [])
    result["total_duration"] = narration.get("total_duration", request.target_duration)
    result["caption_material_edl"] = {
        "version": 1,
        "locked": True,
        "source": "approved_copy_caption_items",
        "strategy": "字幕/文案分句 -> 语义意图 -> 匹配素材片段 -> 锁定 EDL -> HyperFrames 渲染",
        "segments": edl_segments,
    }
    result["summary"] = _append_analysis_note(
        result.get("summary"),
        "已按确认文案生成本地配音、字幕时间轴，并以每条字幕为单位自动匹配素材、锁定 EDL 后再进入渲染。",
    )
    strategy = result.get("strategy")
    if not isinstance(strategy, list):
        strategy = [str(strategy)] if strategy else []
    strategy.append("最终字幕来自用户确认文案；每条字幕先完成素材匹配、源素材裁剪点、视觉意图、信息卡/强调样式决策，再交给 HyperFrames 渲染。")
    result["strategy"] = strategy
    return result


def _apply_copy_timeline(
    media_analysis: Dict[str, Any],
    request: AiMixRequest,
    approved_copy: str,
) -> Dict[str, Any]:
    pseudo_narration = _estimated_narration_from_copy(
        approved_copy=approved_copy,
        target_duration=request.target_duration,
        caption_max_chars=request.caption_max_chars,
    )
    if not pseudo_narration.get("caption_items"):
        return media_analysis
    result = _apply_narration_timeline(media_analysis, request, pseudo_narration)
    result["audio_tracks"] = media_analysis.get("audio_tracks", [])
    result["summary"] = _append_analysis_note(
        result.get("summary"),
        "本次未生成配音，已按确认文案估算字幕时间轴并提前完成素材自动排版。",
    )
    edl = result.get("caption_material_edl")
    if isinstance(edl, dict):
        edl["source"] = "approved_copy_estimated_timing"
    return result


def _estimated_narration_from_copy(
    *,
    approved_copy: str,
    target_duration: float,
    caption_max_chars: int,
) -> Dict[str, Any]:
    sections = split_approved_copy(approved_copy)
    raw_items = [
        {"text": str(section.get("text") or "").strip(), "beat": str(section.get("beat") or "")}
        for section in sections
        if str(section.get("text") or "").strip()
    ]
    if not raw_items:
        return {"total_duration": target_duration, "caption_items": [], "segments": [], "audio_tracks": []}

    chunks: List[Dict[str, Any]] = []
    for item in raw_items:
        for chunk in _split_text_for_visual_captions(item["text"], caption_max_chars):
            chunks.append({"text": chunk, "beat": item["beat"]})
    if not chunks:
        return {"total_duration": target_duration, "caption_items": [], "segments": [], "audio_tracks": []}

    total_us = _to_us(max(0.2, float(target_duration or 0.0)))
    weights = [max(1, len(re.sub(r"\s+", "", item["text"]))) for item in chunks]
    total_weight = max(1, sum(weights))
    caption_items: List[Dict[str, Any]] = []
    cursor = 0
    for index, item in enumerate(chunks):
        if index == len(chunks) - 1:
            end = total_us
        else:
            end = min(total_us, cursor + max(250_000, int(round(total_us * weights[index] / total_weight))))
        if end > cursor:
            caption_items.append(
                {
                    "start": cursor,
                    "end": end,
                    "text": _strip_text_edge_punctuation(item["text"]),
                    "beat": item["beat"] or _beat_for_caption_index(index, len(chunks)),
                }
            )
        cursor = end

    return {
        "total_duration": round(total_us / 1_000_000, 3),
        "total_duration_us": total_us,
        "segments": caption_items,
        "caption_items": caption_items,
        "audio_tracks": [],
    }


def _split_text_for_visual_captions(text: str, max_chars: int) -> List[str]:
    value = re.sub(r"\s+", " ", str(text or "").strip())
    if not value:
        return []
    limit = max(1, int(max_chars or 13))
    pieces: List[str] = []
    current = ""
    for token in re.findall(r"[^，。！？；,.!?;]+[，。！？；,.!?;]?", value) or [value]:
        token = _strip_text_edge_punctuation(token)
        if not token:
            continue
        if len(current) + len(token) <= limit:
            current += token
            continue
        if current:
            pieces.append(_strip_text_edge_punctuation(current))
        while len(token) > limit:
            pieces.append(_strip_text_edge_punctuation(token[:limit]))
            token = token[limit:]
        current = token
    if current:
        pieces.append(_strip_text_edge_punctuation(current))
    return [item for item in pieces if item]


def _narration_duration_limit_seconds(request: AiMixRequest, media_analysis: Dict[str, Any]) -> Optional[float]:
    target_duration = _float_or(request.target_duration, None)
    material_duration = _visual_material_duration_seconds(request, media_analysis)
    if target_duration and material_duration:
        return max(0.2, min(target_duration, material_duration))
    return target_duration or material_duration


def _visual_material_duration_seconds(request: AiMixRequest, media_analysis: Dict[str, Any]) -> Optional[float]:
    source_budget = _visual_source_budget_seconds(media_analysis, request)
    if source_budget and source_budget > 0:
        return source_budget

    raw_video_duration = 0.0
    for item in media_analysis.get("videos", []) or []:
        duration = _float_or(item.get("duration"), 0.0) or 0.0
        raw_video_duration += max(0.0, duration)
    if raw_video_duration > 0:
        return raw_video_duration

    timeline_end = 0.0
    for item in list(media_analysis.get("clips", []) or []) + list(media_analysis.get("image_clips", []) or []):
        end_value = _float_or(item.get("timeline_end", item.get("end")), None)
        if end_value is None:
            continue
        if end_value > 10_000:
            end_value = end_value / 1_000_000
        timeline_end = max(timeline_end, end_value)
    if timeline_end > 0:
        return timeline_end

    request_end = 0.0
    for clip in request.clips:
        request_end = max(request_end, float(clip.end))
    return request_end or None


def _visual_source_budget_seconds(media_analysis: Dict[str, Any], request: AiMixRequest) -> Optional[float]:
    visuals = _collect_visual_sources(media_analysis or {}, request)
    if not visuals:
        return None

    total = 0.0
    for visual in visuals:
        budget = _single_visual_budget_seconds(visual)
        if budget and budget > 0:
            total += budget
    return total or None


def _single_visual_budget_seconds(visual: Dict[str, Any]) -> Optional[float]:
    if str(visual.get("file_type") or "") == "image":
        duration = _seconds_value(visual.get("duration"))
        return max(0.2, duration or 3.0)

    source_start = _seconds_value(visual.get("source_start")) or 0.0
    source_end = _seconds_value(visual.get("source_end"))
    if source_end is not None and source_end > source_start:
        return max(0.0, source_end - source_start)

    duration = _seconds_value(visual.get("duration"))
    if duration is not None and duration > source_start:
        return max(0.0, duration - source_start)
    return duration


def _seconds_value(value: Any) -> Optional[float]:
    seconds = _float_or(value, None)
    if seconds is None:
        return None
    if seconds > 10_000:
        seconds = seconds / 1_000_000
    return max(0.0, seconds)


def _trim_timed_items(items: List[Dict[str, Any]], max_end_us: int) -> List[Dict[str, Any]]:
    trimmed: List[Dict[str, Any]] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        start = int(item.get("start") or 0)
        end = int(item.get("end") or start)
        if start >= max_end_us:
            break
        clipped = dict(item)
        clipped["end"] = min(end, max_end_us)
        if clipped["end"] <= start:
            continue
        trimmed.append(clipped)
        if clipped["end"] >= max_end_us:
            break
    return trimmed


def _trim_narration_to_visual_budget(narration: Dict[str, Any], visuals: List[Dict[str, Any]]) -> int:
    """Calculate visual budget but do NOT trim narration.

    Allow materials to be reused infinitely until narration is fully covered.
    Returns the calculated budget for reference, but narration is not modified.
    """
    budget_s = 0.0
    for visual in visuals or []:
        budget = _single_visual_budget_seconds(visual)
        if budget and budget > 0:
            budget_s += budget
    budget_us = _to_us(budget_s)

    # 不再强制截断音频和字幕，素材将无限循环重用直到填满整个音频时长
    # narration["caption_items"] = _trim_timed_items(...)  # ← 移除
    # narration["segments"] = _trim_timed_items(...)       # ← 移除
    # narration["audio_tracks"] = _trim_timed_items(...)   # ← 移除
    # narration["total_duration"] = ...                     # ← 移除

    return budget_us


def _build_narration_with_duration_guard(
    *,
    approved_copy: str,
    max_duration_s: Optional[float],
    request: AiMixRequest,
    work_dir: str,
) -> tuple[Dict[str, Any], str]:
    narration = build_narration_from_copy(
        approved_copy=approved_copy,
        work_dir=work_dir,
        engine=request.voiceover_engine,
        voice=request.voiceover_voice,
        rate=request.voiceover_rate,
        playback_speed=request.voiceover_speed,
        volume=request.voiceover_volume,
        tone_effect=None,
        caption_max_chars=request.caption_max_chars,
    )
    last_duration = float(narration.get("total_duration") or 0.0)
    if max_duration_s and last_duration > max_duration_s + 0.05:
        logger.warning(
            "Voiceover duration %.3fs exceeds prior visual budget %.3fs; keeping full approved copy and reusing visuals to cover the full narration.",
            last_duration,
            max_duration_s,
        )
    return narration, approved_copy


def _collect_visual_sources(media_analysis: Dict[str, Any], request: AiMixRequest) -> List[Dict[str, Any]]:
    sources: List[Dict[str, Any]] = []
    seen = set()
    visual_descriptions = _visual_description_map(media_analysis)

    def add(item: Any, default_type: Optional[str] = None) -> None:
        if hasattr(item, "model_dump"):
            item = item.model_dump()
        if not isinstance(item, dict):
            return
        path = item.get("path")
        if not path:
            return
        file_type = item.get("file_type") or item.get("type") or default_type or _infer_visual_type(str(path))
        if file_type not in {"video", "image"}:
            return
        key = (str(path), file_type)
        if key in seen:
            return
        seen.add(key)
        described = visual_descriptions.get(_norm_case_path(path), {})
        sources.append(
            {
                "path": str(path),
                "file_type": file_type,
                "duration": item.get("duration"),
                "source_start": item.get("source_start"),
                "source_end": item.get("source_end"),
                "width": item.get("width"),
                "height": item.get("height"),
                "in_animation": item.get("in_animation"),
                "out_animation": item.get("out_animation"),
                "loop_animation": item.get("loop_animation"),
                "volume": item.get("volume", 0.35),
                "transcript_text": item.get("transcript_text") or item.get("text") or "",
                "words": item.get("words") or [],
                "caption": item.get("caption") or "",
                "reason": item.get("reason") or "",
                "description": item.get("description") or described.get("description") or "",
                "usable_for": item.get("usable_for") or described.get("usable_for") or "",
                "name": item.get("name") or item.get("filename") or "",
            }
        )

    for item in media_analysis.get("clips") or []:
        add(item)
    for item in media_analysis.get("image_clips") or []:
        add(item, "image")
    for item in media_analysis.get("videos") or []:
        add(item, "video")
    for item in media_analysis.get("images") or []:
        add(item, "image")
    for item in request.clips:
        add(item, "video")

    return sources


def _visual_description_map(media_analysis: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    descriptions: Dict[str, Dict[str, Any]] = {}
    candidates = list(media_analysis.get("visual_descriptions") or [])
    content_brief = media_analysis.get("content_brief") or {}
    if isinstance(content_brief, dict):
        candidates.extend(content_brief.get("visual_descriptions") or [])
    for item in candidates:
        if not isinstance(item, dict) or not item.get("path"):
            continue
        key = _norm_case_path(str(item.get("path")))
        if not key:
            continue
        descriptions[key] = {
            "description": item.get("description") or "",
            "usable_for": item.get("usable_for") or "",
            "timestamp": item.get("timestamp"),
            "shot_type": item.get("shot_type"),
        }
    return descriptions


def _norm_case_path(path: Any) -> str:
    value = str(path or "").strip()
    if not value:
        return ""
    return os.path.normcase(os.path.abspath(os.path.expanduser(value)))


def _infer_visual_type(path: str) -> str:
    suffix = Path(path).suffix.lower()
    if suffix in {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}:
        return "image"
    return "video"


def _next_source_start(visual: Dict[str, Any], duration_s: float, source_offsets: Dict[str, float]) -> float:
    path = visual["path"]
    material_duration = _float_or(visual.get("duration"), None)
    base_start = _float_or(visual.get("source_start"), 0.0)
    base_end = _float_or(visual.get("source_end"), None)
    if base_end is not None and base_end > 10_000:
        base_end = base_end / 1_000_000
    if base_start and base_start > 10_000:
        base_start = base_start / 1_000_000
    if material_duration and material_duration > 10_000:
        material_duration = material_duration / 1_000_000
    available_end = base_end or material_duration
    if available_end and available_end > base_start:
        material_duration = available_end
    cursor = source_offsets.get(path, base_start)
    if material_duration and material_duration > duration_s + 0.2:
        max_start = max(base_start, material_duration - duration_s)
        if path not in source_offsets and base_start <= 0.001:
            cursor = min(max_start, max(0.0, (material_duration - duration_s) * 0.35))
        if cursor + duration_s > material_duration:
            cursor = base_start
        source_offsets[path] = cursor + duration_s
        return round(cursor, 3)
    source_offsets[path] = cursor + duration_s
    return round(max(0.0, cursor), 3)


def _visual_source_window(visual: Dict[str, Any]) -> tuple[float, Optional[float]]:
    base_start = _float_or(visual.get("source_start"), 0.0)
    base_end = _float_or(visual.get("source_end"), None)
    material_duration = _float_or(visual.get("duration"), None)
    if base_end is not None and base_end > 10_000:
        base_end = base_end / 1_000_000
    if base_start and base_start > 10_000:
        base_start = base_start / 1_000_000
    if material_duration and material_duration > 10_000:
        material_duration = material_duration / 1_000_000
    available_end = base_end or material_duration
    if available_end is not None and available_end <= base_start:
        available_end = material_duration if material_duration and material_duration > base_start else None
    return round(max(0.0, base_start), 3), round(float(available_end), 3) if available_end is not None else None


def _build_reused_video_slices(
    visual: Dict[str, Any],
    duration_s: float,
    source_offsets: Dict[str, float],
) -> List[Dict[str, float]]:
    path = str(visual["path"])
    base_start, available_end = _visual_source_window(visual)
    total_duration = max(0.2, float(duration_s or 0.0))

    if available_end is None:
        source_start = _next_source_start(visual, total_duration, source_offsets)
        return [{"source_start": round(source_start, 3), "source_end": round(source_start + total_duration, 3)}]

    available_duration = max(0.2, available_end - base_start)
    cursor = source_offsets.get(path)
    if cursor is None:
        cursor = base_start
        if base_start <= 0.001 and available_duration > total_duration + 0.2:
            max_start = max(base_start, available_end - total_duration)
            cursor = min(max_start, max(0.0, (available_duration - total_duration) * 0.35))
    cursor = max(base_start, min(cursor, available_end))

    slices: List[Dict[str, float]] = []
    remaining = total_duration
    guard = 0
    while remaining > 0.001 and guard < 128:
        guard += 1
        if cursor >= available_end - 0.001:
            cursor = base_start

        room = max(0.0, available_end - cursor)
        if room <= 0.001:
            cursor = base_start
            room = max(0.0, available_end - cursor)

        chunk = min(remaining, room if room > 0.0 else available_duration)
        if chunk <= 0.001:
            chunk = min(remaining, available_duration)
            cursor = base_start

        source_start = round(cursor, 3)
        source_end = round(min(available_end, cursor + chunk), 3)
        actual = max(0.001, source_end - source_start)
        slices.append({"source_start": source_start, "source_end": source_end})
        remaining = max(0.0, remaining - actual)
        cursor = source_end

        if remaining > 0.001 and available_end - cursor <= 0.001:
            cursor = base_start

    source_offsets[path] = round(cursor, 3)
    return slices or [{"source_start": round(base_start, 3), "source_end": round(min(available_end, base_start + total_duration), 3)}]


def _caption_layout_for_request(request: AiMixRequest) -> Dict[str, float]:
    font_size = request.caption_font_size
    transform_x = request.caption_transform_x
    transform_y = request.caption_transform_y
    is_landscape = request.width > request.height
    uses_portrait_defaults = (
        int(font_size) == PORTRAIT_CAPTION_DEFAULTS["font_size"]
        and float(transform_x) == PORTRAIT_CAPTION_DEFAULTS["transform_x"]
        and float(transform_y) == PORTRAIT_CAPTION_DEFAULTS["transform_y"]
    )
    if is_landscape and uses_portrait_defaults:
        return dict(LANDSCAPE_CAPTION_DEFAULTS)
    return {
        "font_size": font_size,
        "transform_x": transform_x,
        "transform_y": transform_y,
    }


def _pick_video_animation(preferred: Optional[str], fallbacks: List[str], index: int) -> Optional[str]:
    value = _normalized_animation_value(preferred)
    if value is not None:
        return value
    if not fallbacks:
        return None
    return fallbacks[index % len(fallbacks)]


def _normalized_animation_value(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _resolve_video_animation(
    clip_animation: Any,
    request_animation: Optional[str],
    fallbacks: List[str],
    index: int,
) -> Optional[str]:
    if request_animation is None:
        return None
    clip_value = _normalized_animation_value(clip_animation)
    if clip_value:
        return clip_value
    return _pick_video_animation(request_animation, fallbacks, index)


def _default_names(primary: Any, suggested: Any, fallback: List[str]) -> List[str]:
    for source in (primary, suggested, fallback):
        if isinstance(source, list):
            values = [str(item).strip() for item in source if str(item or "").strip()]
            if values:
                return values
    return []


def _build_plan(request: AiMixRequest, job_id: str, work_dir: str, assets_dir: str) -> Dict[str, Any]:
    request = _request_for_selected_materials(request, work_dir)
    clean_request_copy = strip_visible_section_labels(request.approved_copy)
    approved_copy = clean_request_copy.strip()

    # Use video-use deep analysis if requested (transcription + content understanding)
    if request.auto_analyze_with_video_use and request.materials_dir:
        media_analysis = _analyze_with_video_use(request, work_dir, approved_copy)
    else:
        media_analysis = _analyze_materials(request) if request.auto_analyze_materials else {}

    narration_duration_limit = _narration_duration_limit_seconds(request, media_analysis)
    if request.use_glm_planner and not media_analysis.get("edl"):
        planner_source = media_analysis or {
            "materials_dir": request.materials_dir,
            "goal": request.analysis_goal,
            "clips": [clip.model_dump() for clip in request.clips],
        }
        if approved_copy:
            planner_source["approved_copy"] = approved_copy
        if request.content_brief:
            planner_source["content_brief"] = request.content_brief
        try:
            planner = plan_edl_with_glm(
                analysis=planner_source,
                analysis_goal=request.analysis_goal,
                target_duration=request.target_duration,
                visual_descriptions=[item.model_dump() for item in request.visual_descriptions],
                approved_copy=approved_copy,
                content_brief=request.content_brief,
                width=request.width,
                height=request.height,
                model=request.glm_model,
                api_base=request.glm_api_base,
                api_key=request.glm_api_key,
                temperature=request.glm_temperature,
                work_dir=work_dir,
            )
            media_analysis = merge_glm_edl_into_analysis(planner_source, planner, request.analysis_goal)
        except CustomException as exc:
            if exc.err is not CustomError.MODEL_RATE_LIMIT:
                raise
            logger.warning("GLM EDL planner unavailable; continuing with non-GLM plan: %s", exc.detail)
            media_analysis = dict(planner_source)
            media_analysis["summary"] = _append_analysis_note(
                media_analysis.get("summary"),
                f"GLM EDL 未生成：{exc.detail or exc.err.cn_message}",
            )
            strategy = media_analysis.get("strategy")
            if not isinstance(strategy, list):
                strategy = [str(strategy)] if strategy else []
            strategy.append("GLM EDL 不可用，本次使用基础素材分析继续生成草稿。")
            media_analysis["strategy"] = strategy

    narration = None
    if request.auto_generate_voiceover and approved_copy:
        narration, approved_copy = _build_narration_with_duration_guard(
            approved_copy=approved_copy,
            max_duration_s=narration_duration_limit,
            request=request,
            work_dir=work_dir,
        )
        media_analysis = _apply_narration_timeline(media_analysis, request, narration)
    elif approved_copy and request.align_timeline_to_voiceover:
        media_analysis = _apply_copy_timeline(media_analysis, request, approved_copy)

    has_media_analysis = any(
        key in media_analysis for key in ("clips", "image_clips", "audio_tracks", "videos", "images", "audios")
    )
    source_clips = media_analysis.get("clips", []) if has_media_analysis else request.clips

    clips: List[Dict[str, Any]] = []
    for index, clip in enumerate(source_clips):
        if isinstance(clip, dict):
            path = clip["path"]
            start = float(clip.get("timeline_start", clip["start"]))
            end = float(clip.get("timeline_end", clip["end"]))
            source_start = clip.get("source_start")
            source_end = clip.get("source_end")
            caption = clip.get("caption")
            caption_count = int(clip.get("caption_count") or 1)
            captions = list(clip.get("captions") or [])
            beat = clip.get("beat")
            volume = float(clip.get("volume", 1.0))
            in_animation = clip.get("in_animation")
            out_animation = clip.get("out_animation")
            loop_animation = clip.get("loop_animation")
            visual_intent = clip.get("visual_intent")
            info_card = clip.get("info_card")
            emphasis_style = clip.get("emphasis_style")
            match_score = clip.get("match_score")
            match_type = clip.get("match_type")
            reason = clip.get("reason")
            card_focus = clip.get("card_focus")
            focus_candidates = clip.get("focus_candidates")
            forbidden_focuses = clip.get("forbidden_focuses")
        else:
            path = clip.path
            start = clip.start
            end = clip.end
            source_start = clip.source_start
            source_end = clip.source_end
            caption = clip.caption
            caption_count = 1
            captions = []
            beat = clip.beat
            volume = clip.volume
            in_animation = None
            out_animation = None
            loop_animation = None
            visual_intent = None
            info_card = None
            emphasis_style = None
            match_score = None
            match_type = None
            reason = None
            card_focus = None
            focus_candidates = None
            forbidden_focuses = None

        start_us = _to_us(start)
        end_us = _to_us(end)
        source_start_us = _to_us(float(source_start or 0.0))
        source_end_us = _to_us(float(source_end)) if source_end is not None else source_start_us + max(0, end_us - start_us)
        if source_end_us <= source_start_us:
            source_end_us = source_start_us + max(0, end_us - start_us)
        clips.append(
            {
                "index": index,
                "path": path,
                "start": start_us,
                "end": end_us,
                "duration": max(0, end_us - start_us),
                "source_start": source_start_us,
                "source_end": source_end_us,
                "caption": caption or "",
                "caption_count": caption_count,
                "captions": captions,
                "beat": beat or f"clip-{index + 1}",
                "volume": volume,
                "in_animation": _resolve_video_animation(
                    in_animation,
                    request.video_in_animation,
                    DEFAULT_VIDEO_IN_ANIMATIONS,
                    index,
                ),
                "out_animation": _resolve_video_animation(
                    out_animation,
                    request.video_out_animation,
                    DEFAULT_VIDEO_OUT_ANIMATIONS,
                    index,
                ),
                "loop_animation": _resolve_video_animation(
                    loop_animation,
                    request.video_loop_animation,
                    DEFAULT_VIDEO_LOOP_ANIMATIONS,
                    index,
                ),
                "in_animation_duration": request.video_animation_duration,
                "out_animation_duration": request.video_animation_duration,
                "loop_animation_duration": max(end_us - start_us, request.video_animation_duration),
                "visual_intent": visual_intent,
                "info_card": True if info_card is None else bool(info_card),
                "emphasis_style": emphasis_style,
                "card_focus": card_focus,
                "focus_candidates": list(focus_candidates or []),
                "forbidden_focuses": list(forbidden_focuses or []),
                "match_score": match_score,
                "match_type": match_type,
                "reason": reason,
            }
        )

    image_clips = media_analysis.get("image_clips", [])
    audio_tracks = narration.get("audio_tracks", []) if narration else media_analysis.get("audio_tracks", [])
    total_duration = max(
        [clip["end"] for clip in clips] + [item["end"] for item in image_clips] + [item["end"] for item in audio_tracks],
        default=0,
    )
    full_timeline = [{"start": 0, "end": total_duration}] if total_duration > 0 else []
    effects = _default_names(request.effects, media_analysis.get("recommended_effects"), ["光晕"])
    filters = _default_names(request.filters, media_analysis.get("recommended_filters"), ["清透自然"])
    caption_layout = _caption_layout_for_request(request)

    return {
        "version": 1,
        "job_id": job_id,
        "project_name": request.project_name,
        "work_dir": work_dir,
        "assets_dir": assets_dir,
        "api_base_url": request.api_base_url.rstrip("/"),
        "media_port": request.media_port,
        "width": request.width,
        "height": request.height,
        "target_duration": request.target_duration,
        "analysis_goal": request.analysis_goal,
        "selected_material_paths": request.selected_material_paths,
        "approved_copy": approved_copy,
        "narration": narration,
        "media_analysis": media_analysis,
        "caption_material_edl": media_analysis.get("caption_material_edl"),
        "clips": clips,
        "image_clips": image_clips,
        "audio_tracks": audio_tracks,
        "builtin_audio": None,
        "captions": {
            "enabled": request.captions_enabled,
            "font_size": caption_layout["font_size"],
            "text_color": request.caption_color,
            "border_color": request.caption_border_color,
            "animation": request.caption_animation,
            "text_effect": request.text_effect,
            "transform_x": caption_layout["transform_x"],
            "transform_y": caption_layout["transform_y"],
            "items": narration.get("caption_items", []) if narration and request.captions_from_approved_copy else [],
        },
        "effects": [{"effect_title": effect, **full_timeline[0]} for effect in effects if full_timeline],
        "filters": [
            {"filter_title": name, "intensity": request.filter_intensity, **full_timeline[0]}
            for name in filters
            if full_timeline
        ],
        "video_transition": request.transition or "叠化",
        "transition_duration": request.transition_duration,
        "hyperframes": {
            "enabled": request.use_hyperframes or request.optimize_with_hyperframes,
            "optimize": request.optimize_with_hyperframes,
            "style": request.hyperframes_style,
        },
        "notes": [
            "EDL clips are the locked source of truth for visual-to-copy alignment.",
            "HyperFrames renders silent MP4 visual segments that become the only main video track.",
            "Voiceover/audio tracks stay independent in the Jianying/CapCut draft.",
        ],
    }


def _request_for_selected_materials(request: AiMixRequest, work_dir: str) -> AiMixRequest:
    selected = _clean_selected_paths(request.selected_material_paths)
    if not selected:
        return request

    selected_dir = Path(work_dir) / "selected_materials"
    selected_dir.mkdir(parents=True, exist_ok=True)
    copied_paths = []

    for index, source in enumerate(selected):
        source_path = Path(source).expanduser()
        if not source_path.exists() or not source_path.is_file():
            raise FileNotFoundError(f"Selected material does not exist: {source}")
        target_path = _unique_selected_material_path(selected_dir, source_path.name, index)
        if not target_path.exists() or target_path.stat().st_size != source_path.stat().st_size:
            shutil.copy2(source_path, target_path)
        copied_paths.append(str(target_path))

    return request.model_copy(
        update={
            "materials_dir": str(selected_dir),
            "selected_material_paths": copied_paths,
        }
    )


def _clean_selected_paths(paths: List[str]) -> List[str]:
    selected = []
    seen = set()
    for value in paths or []:
        path = str(value or "").strip()
        if not path:
            continue
        key = os.path.normcase(os.path.abspath(os.path.expanduser(path)))
        if key in seen:
            continue
        seen.add(key)
        selected.append(path)
    return selected


def _unique_selected_material_path(directory: Path, filename: str, index: int) -> Path:
    clean_name = re.sub(r'[<>:"/\\|?*]+', "-", Path(filename).name).strip(". ")
    clean_name = clean_name or f"material-{index + 1}"
    target = directory / clean_name
    if not target.exists():
        return target

    stem = target.stem
    suffix = target.suffix
    counter = 2
    while True:
        candidate = directory / f"{stem}-{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def _analyze_materials(request: AiMixRequest) -> Dict[str, Any]:
    if not request.materials_dir:
        return {}
    root = Path(request.materials_dir).expanduser()
    if not root.exists() or not root.is_dir():
        raise FileNotFoundError(f"Materials directory does not exist: {request.materials_dir}")

    video_exts = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}
    image_exts = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
    audio_exts = {".mp3", ".wav", ".m4a", ".aac", ".flac"}
    files = [path for path in root.rglob("*") if path.is_file()]
    videos = [_media_item(path, "video") for path in files if path.suffix.lower() in video_exts]
    images = [_media_item(path, "image") for path in files if path.suffix.lower() in image_exts]
    audios = [_media_item(path, "audio") for path in files if path.suffix.lower() in audio_exts]

    target_us = _to_us(request.target_duration)
    cursor = 0
    clips = []
    image_clips = []
    for index, item in enumerate(videos):
        if cursor >= target_us:
            break
        duration_s = max(1.0, min(float(item.get("duration") or 6.0), 6.0))
        end = min(cursor + _to_us(duration_s), target_us)
        clips.append(
            {
                "index": index,
                "path": item["path"],
                "start": cursor / 1_000_000,
                "end": end / 1_000_000,
                "caption": _caption_from_name(item["name"], index),
                "beat": _beat_name(index),
                "volume": 1.0,
            }
        )
        cursor = end

    for index, item in enumerate(images):
        if cursor >= target_us:
            break
        end = min(cursor + _to_us(3.0), target_us)
        image_clips.append(
            {
                "index": index,
                "path": item["path"],
                "start": cursor,
                "end": end,
                "width": item.get("width"),
                "height": item.get("height"),
                "in_animation": "渐显",
                "out_animation": "渐隐",
                "loop_animation": "轻微放大",
                "transition": request.transition,
                "transition_duration": request.transition_duration,
                "caption": _caption_from_name(item["name"], len(clips) + index),
                "beat": _beat_name(len(clips) + index),
            }
        )
        cursor = end

    total_end = max(cursor, _to_us(3.0))
    audio_tracks = [
        {
            "index": index,
            "path": item["path"],
            "start": 0,
            "end": total_end,
            "volume": 0.28,
            "audio_effect": None,
        }
        for index, item in enumerate(audios[:1])
    ]

    return {
        "method": "video-use inventory pass: ffprobe metadata, filenames, and timeline planning",
        "materials_dir": str(root),
        "goal": request.analysis_goal or "自动理解素材，生成短视频混剪草稿",
        "videos": videos,
        "images": images,
        "audios": audios,
        "clips": clips,
        "image_clips": image_clips,
        "audio_tracks": audio_tracks,
        "recommended_effects": ["光晕", "动感模糊"] if videos or images else [],
        "recommended_filters": ["清透自然"],
        "strategy": [
            "按文件顺序建立可编辑草稿，先视频后图片，保留每个素材的完整文件引用。",
            "自动生成短标题字幕，后续可在剪映里继续精修。",
            "HyperFrames 可用于标题、节拍强调、CTA 或画面解释性 overlay。",
        ],
    }


def _analyze_with_video_use(request: AiMixRequest, work_dir: str, approved_copy: Optional[str] = None) -> Dict[str, Any]:
    """Deep analysis using video-use transcription.

    Calls the video-use analyzer service to transcribe videos via ElevenLabs
    Scribe, auto-generate captions from transcript content, assign beat
    labels based on narrative position, and suggest effects/filters based
    on detected mood (laughter, applause, speaker count, etc.).
    """
    logger.info("Starting video-use deep analysis for %s", request.materials_dir)
    result = analyze_with_video_use(
        materials_dir=request.materials_dir,
        language=None,
        num_speakers=None,
        target_duration=request.target_duration,
        analysis_goal=request.analysis_goal,
        auto_fill_captions=True,
        auto_fill_beats=True,
    )

    if request.use_glm_planner:
        try:
            planner = plan_edl_with_glm(
                analysis=result,
                analysis_goal=request.analysis_goal,
                target_duration=request.target_duration,
                visual_descriptions=[item.model_dump() for item in request.visual_descriptions],
                approved_copy=approved_copy or request.approved_copy,
                content_brief=request.content_brief,
                width=request.width,
                height=request.height,
                model=request.glm_model,
                api_base=request.glm_api_base,
                api_key=request.glm_api_key,
                temperature=request.glm_temperature,
                work_dir=work_dir,
            )
            planned = merge_glm_edl_into_analysis(result, planner, request.analysis_goal)
            planned["analysis_path"] = result.get("analysis_path")
            return planned
        except CustomException as exc:
            if exc.err is not CustomError.MODEL_RATE_LIMIT:
                raise
            logger.warning("GLM EDL planner unavailable during video-use analysis; using base analysis: %s", exc.detail)
            result["summary"] = _append_analysis_note(
                result.get("summary"),
                f"GLM EDL 未生成：{exc.detail or exc.err.cn_message}",
            )

    # Convert analyzer output to _build_plan's expected format
    clips = []
    image_clips = []
    audio_tracks = []

    for clip in result.get("clips", []):
        if clip["file_type"] == "video":
            clips.append({
                "index": len(clips),
                "path": clip["path"],
                "start": clip["start"],
                "end": clip["end"],
                "source_start": clip.get("source_start", 0.0),
                "source_end": clip.get("source_end"),
                "caption": clip.get("caption") or "",
                "beat": clip.get("beat") or f"clip-{len(clips) + 1}",
                "volume": clip.get("volume", 1.0),
            })
        elif clip["file_type"] == "image":
            image_clips.append({
                "index": len(image_clips),
                "path": clip["path"],
                "start": _to_us(clip["start"]),
                "end": _to_us(clip["end"]),
                "width": None,
                "height": None,
                "in_animation": "渐显",
                "out_animation": "渐隐",
                "loop_animation": "轻微放大",
                "transition": request.transition,
                "transition_duration": request.transition_duration,
                "caption": clip.get("caption") or "",
                "beat": clip.get("beat") or f"image-{len(image_clips) + 1}",
            })
        elif clip["file_type"] == "audio":
            audio_tracks.append({
                "index": len(audio_tracks),
                "path": clip["path"],
                "start": 0,
                "end": _to_us(result.get("total_duration", 30.0)),
                "volume": 0.28,
                "audio_effect": None,
            })

    return {
        "method": "video-use deep analysis: ElevenLabs Scribe transcription + content-aware auto-fill",
        "materials_dir": request.materials_dir,
        "goal": request.analysis_goal or "AI自动理解视频内容，生成带字幕和特效的混剪草稿",
        "videos": [c for c in result.get("clips", []) if c["file_type"] == "video"],
        "images": [c for c in result.get("clips", []) if c["file_type"] == "image"],
        "audios": [c for c in result.get("clips", []) if c["file_type"] == "audio"],
        "clips": clips,
        "image_clips": image_clips,
        "audio_tracks": audio_tracks,
        "recommended_effects": result.get("suggested_effects", ["清透"]),
        "recommended_filters": result.get("suggested_filters", ["清透"]),
        "strategy": [
            "video-use 已通过转录理解视频内容，字幕从转录文本自动生成。",
            "节拍标签根据叙事位置自动分配（HOOK→铺垫→亮点→转折→证明→收束）。",
            f"内容风格检测：{result.get('summary', '')}",
            "HyperFrames 可基于已生成的字幕和时间轴创建动态叠加层。",
        ],
        "analysis_path": result.get("analysis_path"),
    }


def _media_item(path: Path, media_type: str) -> Dict[str, Any]:
    probe = _ffprobe(path)
    stream = (probe.get("streams") or [{}])[0]
    duration = probe.get("format", {}).get("duration") or stream.get("duration")
    try:
        duration = float(duration) if duration is not None else None
    except (TypeError, ValueError):
        duration = None
    return {
        "type": media_type,
        "path": str(path),
        "name": path.stem,
        "filename": path.name,
        "duration": duration,
        "width": stream.get("width"),
        "height": stream.get("height"),
    }


def _ffprobe(path: Path) -> Dict[str, Any]:
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration:stream=width,height,duration,codec_type",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
        if result.returncode == 0 and result.stdout:
            return json.loads(result.stdout)
    except Exception as exc:
        logger.warning("ffprobe failed for %s: %s", path, exc)
    return {}


def _caption_from_name(name: str, index: int) -> str:
    clean = re.sub(r"[_-]+", " ", name).strip()
    return clean if clean else f"精彩片段 {index + 1}"


def _beat_name(index: int) -> str:
    names = ["HOOK", "铺垫", "亮点", "转折", "证明", "收束"]
    return names[index] if index < len(names) else f"片段 {index + 1}"


def _build_runner_script() -> str:
    return dedent(
        r'''
        import functools
        import http.server
        import json
        import os
        import shutil
        import socketserver
        import sys
        import threading
        import time
        from pathlib import Path
        from urllib.parse import quote

        import requests


        ROOT = Path(__file__).resolve().parent
        PLAN_PATH = ROOT / "plan.json"


        class QuietHandler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, format, *args):
                return


        def post_json(url, payload):
            response = requests.post(url, json=payload, timeout=120)
            response.raise_for_status()
            data = response.json()
            if data.get("code") not in (None, 0):
                raise RuntimeError(f"{url} failed: {data}")
            return data


        def copy_local_assets(plan):
            assets_dir = Path(plan["assets_dir"])
            assets_dir.mkdir(parents=True, exist_ok=True)
            resolved = []
            for clip in plan["clips"]:
                source = clip["path"]
                if source.startswith(("http://", "https://")):
                    resolved.append(source)
                    continue

                source_path = Path(source).expanduser()
                if not source_path.exists():
                    raise FileNotFoundError(f"Media file does not exist: {source}")

                target_name = f"{clip['index'] + 1:03d}-{source_path.name}"
                target_path = assets_dir / target_name
                if not target_path.exists() or target_path.stat().st_size != source_path.stat().st_size:
                    shutil.copy2(source_path, target_path)
                resolved.append(f"http://127.0.0.1:{plan['media_port']}/{quote(target_name)}")
            return resolved


        def copy_local_audio_assets(plan):
            assets_dir = Path(plan["assets_dir"])
            assets_dir.mkdir(parents=True, exist_ok=True)
            resolved = []
            for index, audio in enumerate(plan.get("audio_tracks", [])):
                source = audio["path"]
                if source.startswith(("http://", "https://")):
                    resolved.append(source)
                    continue

                source_path = Path(source).expanduser()
                if not source_path.exists():
                    raise FileNotFoundError(f"Audio file does not exist: {source}")

                target_name = f"audio-{index + 1:03d}-{source_path.name}"
                target_path = assets_dir / target_name
                if not target_path.exists() or target_path.stat().st_size != source_path.stat().st_size:
                    shutil.copy2(source_path, target_path)
                resolved.append(f"http://127.0.0.1:{plan['media_port']}/{quote(target_name)}")
            return resolved


        def start_media_server(plan):
            assets_dir = Path(plan["assets_dir"])
            handler = functools.partial(QuietHandler, directory=str(assets_dir))
            server = socketserver.ThreadingTCPServer(("127.0.0.1", plan["media_port"]), handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            return server


        def main():
            plan = json.loads(PLAN_PATH.read_text(encoding="utf-8"))
            api = plan["api_base_url"]
            media_urls = copy_local_assets(plan)
            server = start_media_server(plan)
            time.sleep(0.2)

            try:
                draft = post_json(f"{api}/create_draft", {"width": plan["width"], "height": plan["height"]})
                draft_url = draft["draft_url"]
                print(f"Created draft: {draft_url}")

                video_infos = []
                scene_timelines = []
                for clip, media_url in zip(plan["clips"], media_urls):
                    item = {
                        "video_url": media_url,
                        "start": clip["start"],
                        "end": clip["end"],
                        "duration": clip["duration"],
                        "source_start": clip.get("source_start", 0),
                        "source_end": clip.get("source_end", clip.get("duration", 0)),
                        "volume": clip.get("volume", 1.0),
                        "in_animation": clip.get("in_animation"),
                        "out_animation": clip.get("out_animation"),
                        "loop_animation": clip.get("loop_animation"),
                        "in_animation_duration": clip.get("in_animation_duration"),
                        "out_animation_duration": clip.get("out_animation_duration"),
                        "loop_animation_duration": clip.get("loop_animation_duration"),
                    }
                    if "transition" in clip:
                        item["transition"] = clip.get("transition")
                        item["transition_duration"] = clip.get("transition_duration", plan.get("transition_duration", 300000))
                    elif plan.get("video_transition"):
                        item["transition"] = plan["video_transition"]
                        item["transition_duration"] = plan.get("transition_duration", 300000)
                    video_infos.append(item)
                    scene_timelines.append({"start": clip["start"], "end": clip["end"]})

                if video_infos:
                    post_json(
                        f"{api}/add_videos",
                        {
                            "draft_url": draft_url,
                            "video_infos": json.dumps(video_infos, ensure_ascii=False),
                            "scene_timelines": scene_timelines,
                        },
                    )
                    print(f"Added {len(video_infos)} video clip(s).")

                audio_urls = copy_local_audio_assets(plan)
                audio_infos = []
                for audio, audio_url in zip(plan.get("audio_tracks", []), audio_urls):
                    audio_infos.append(
                        {
                            "audio_url": audio_url,
                            "start": audio["start"],
                            "end": audio["end"],
                            "duration": audio.get("duration"),
                            "speed": audio.get("speed", 1.0),
                            "volume": audio.get("volume", 1.0),
                            "audio_effect": audio.get("audio_effect"),
                        }
                    )
                if audio_infos:
                    post_json(
                        f"{api}/add_audios",
                        {"draft_url": draft_url, "audio_infos": json.dumps(audio_infos, ensure_ascii=False)},
                    )
                    print(f"Added {len(audio_infos)} audio track item(s).")

                captions_cfg = plan.get("captions", {})
                if captions_cfg.get("enabled") and captions_cfg.get("items"):
                    captions = [
                        {
                            "start": item["start"],
                            "end": item["end"],
                            "text": item["text"],
                            "font_size": captions_cfg.get("font_size", 11),
                            "in_animation": captions_cfg.get("animation"),
                            "in_animation_duration": 250000,
                            "text_effect": captions_cfg.get("text_effect"),
                        }
                        for item in captions_cfg["items"]
                        if item.get("text")
                    ]
                else:
                    captions = [
                        {
                            "start": clip["start"],
                            "end": clip["end"],
                            "text": clip["caption"],
                            "font_size": captions_cfg.get("font_size", 11),
                            "in_animation": captions_cfg.get("animation"),
                            "in_animation_duration": 250000,
                            "text_effect": captions_cfg.get("text_effect"),
                        }
                        for clip in plan["clips"]
                        if captions_cfg.get("enabled") and clip.get("caption")
                    ]
                    captions.extend(
                        {
                            "start": image["start"],
                            "end": image["end"],
                            "text": image["caption"],
                            "font_size": captions_cfg.get("font_size", 11),
                            "in_animation": captions_cfg.get("animation"),
                            "in_animation_duration": 250000,
                            "text_effect": captions_cfg.get("text_effect"),
                        }
                        for image in plan.get("image_clips", [])
                        if captions_cfg.get("enabled") and image.get("caption")
                    )
                if captions:
                    payload = {
                        "draft_url": draft_url,
                        "captions": json.dumps(captions, ensure_ascii=False),
                        "text_color": captions_cfg.get("text_color", "#ffffff"),
                        "border_color": captions_cfg.get("border_color"),
                        "font_size": captions_cfg.get("font_size", 11),
                        "transform_x": captions_cfg.get("transform_x", 0.0),
                        "transform_y": captions_cfg.get("transform_y", 0.0),
                        "bold": True,
                        "has_shadow": True,
                    }
                    post_json(f"{api}/add_captions", payload)
                    print(f"Added {len(captions)} caption(s).")

                if plan.get("effects"):
                    post_json(
                        f"{api}/add_effects",
                        {"draft_url": draft_url, "effect_infos": json.dumps(plan["effects"], ensure_ascii=False)},
                    )
                    print(f"Added {len(plan['effects'])} effect layer(s).")

                if plan.get("filters"):
                    post_json(
                        f"{api}/add_filters",
                        {"draft_url": draft_url, "filter_infos": json.dumps(plan["filters"], ensure_ascii=False)},
                    )
                    print(f"Added {len(plan['filters'])} filter layer(s).")

                saved = post_json(f"{api}/save_draft", {"draft_url": draft_url})
                print(f"Saved draft: {saved.get('draft_url', draft_url)}")
                print("You can now download/import this draft with CapCut Mate, then open it in Jianying/CapCut.")
            finally:
                server.shutdown()


        if __name__ == "__main__":
            try:
                main()
            except Exception as exc:
                print(f"AI mix draft generation failed: {exc}", file=sys.stderr)
                raise
        '''
    ).lstrip()


def _build_video_use_brief(plan: Dict[str, Any]) -> str:
    analysis = plan.get("media_analysis", {})
    narration = plan.get("narration") or {}
    lines = [
        f"# video-use brief: {plan['project_name']}",
        "",
        f"Goal: {plan.get('analysis_goal') or analysis.get('goal') or 'turn the listed materials into a CapCut/Jianying draft.'}",
        "",
        "Approved copy:",
        plan.get("approved_copy") or "(none)",
        "",
        "Narration:",
        f"- Voiceover: {narration.get('voiceover_path') or '(none)'}",
        f"- Duration: {narration.get('total_duration') or '(not generated)'}",
        f"- Timing JSON: {narration.get('timeline_path') or '(none)'}",
        "",
        "Caption-driven material EDL:",
        f"- Locked EDL JSON: {plan.get('caption_material_edl_path') or '(not generated)'}",
        f"- Segments: {len((plan.get('caption_material_edl') or {}).get('segments', []))}",
        "",
        "Production rules to keep:",
        "- Confirm the edit strategy before cutting real footage.",
        "- Use word boundaries for speech cuts when transcripts exist.",
        "- Apply subtitles last if rendering a flattened preview.",
        "- Keep outputs in the job directory unless the user chooses another destination.",
        "",
        "Material inventory:",
        f"- Videos: {len(analysis.get('videos', []))}",
        f"- Images: {len(analysis.get('images', []))}",
        f"- Audio files: {len(analysis.get('audios', []))}",
        f"- Analysis method: {analysis.get('method', 'manual clip list')}",
        "",
        "Auto strategy:",
        *[f"- {item}" for item in analysis.get("strategy", [])],
        "",
        "Timeline:",
    ]
    for clip in plan["clips"]:
        lines.append(
            f"- {clip['beat']}: {clip['path']} [{clip['start'] / 1_000_000:.2f}s-{clip['end'] / 1_000_000:.2f}s] "
            f"source=[{clip.get('source_start', 0) / 1_000_000:.2f}s-{clip.get('source_end', clip['duration']) / 1_000_000:.2f}s] "
            f"caption={clip['caption']!r}"
        )
    for image in plan.get("image_clips", []):
        lines.append(
            f"- {image.get('beat', 'IMAGE')}: {image['path']} "
            f"[{image['start'] / 1_000_000:.2f}s-{image['end'] / 1_000_000:.2f}s] "
            f"caption={image.get('caption', '')!r}"
        )
    lines.extend(
        [
            "",
            f"Effects: {', '.join(effect['effect_title'] for effect in plan['effects']) or 'none'}",
            f"Filters: {', '.join(item['filter_title'] for item in plan['filters']) or 'none'}",
            f"Draft runner: {Path(plan['work_dir']) / 'run_capcut_draft.py'}",
        ]
    )
    return "\n".join(lines) + "\n"


def _build_hyperframes_brief(plan: Dict[str, Any]) -> str:
    return (
        f"# HyperFrames optimized material brief: {plan['project_name']}\n\n"
        f"Style: {plan['hyperframes']['style']}\n\n"
        f"Canvas: {plan['width']}x{plan['height']}\n\n"
        "Build full MP4 material packages: put the source clip into HTML as a <video> bottom layer, "
        "animate titles/cards/data accents above it, render with HyperFrames, then add the rendered MP4 clips "
        "back to the CapCut/Jianying draft as the optimized visual track.\n\n"
        "Suggested material packages:\n"
        + "\n".join(
            f"- {clip['beat']} [{clip['start'] / 1_000_000:.2f}s-{clip['end'] / 1_000_000:.2f}s]: package {Path(clip['path']).name} with animated emphasis for {clip['caption']!r}"
            for clip in plan["clips"]
        )
        + "\n"
    )

