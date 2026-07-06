"""HyperFrames optimization service.

The optimized-material workflow renders each planned video clip as two
parts: FFmpeg prepares the original video, HyperFrames renders only the
transparent HTML animation layer, then FFmpeg composites both into the
final MP4 that is added back to the draft as the main visual track.
"""

import json
import os
import re
import hashlib
import shutil
import subprocess
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

import config
import src.pyJianYingDraft as draft
from src.service.add_videos import _add_videos_internal
from src.service.save_draft import save_draft
from src.utils.draft_cache import DRAFT_CACHE
from src.utils.logger import logger

# Path to the hyperframes project root
DEFAULT_HYPERFRAMES_DIR = Path(__file__).resolve().parents[3] / "hyperframes"
HYPERFRAMES_DIR = os.environ.get("HYPERFRAMES_DIR", str(DEFAULT_HYPERFRAMES_DIR))

FFMPEG_ENV = "HYPERFRAMES_FFMPEG_PATH"
FFPROBE_ENV = "HYPERFRAMES_FFPROBE_PATH"
DEFAULT_PARALLEL_RENDERS = int(os.environ.get("HYPERFRAMES_PARALLEL_RENDERS", "2") or "2")
DEFAULT_RENDER_WORKERS = int(os.environ.get("HYPERFRAMES_RENDER_WORKERS", "2") or "2")
RENDER_CACHE_DIR = Path(config.TEMP_DIR) / "hyperframes_cache"
PREENCODE_CACHE_DIR = Path(config.TEMP_DIR) / "hyperframes_preencode_cache"
MAX_INFO_STEPS = 3
MAX_INFO_METRICS = 2


def optimize_with_hyperframes(
    draft_url: str,
    job_id: Optional[str] = None,
    style: str = "cinematic visual packaging, crisp motion graphics, orange accents",
    width: int = 1080,
    height: int = 1920,
    overlay_clips: Optional[List[dict]] = None,
    quality: str = "standard",
    auto_add_to_draft: bool = True,
) -> Dict[str, Any]:
    """Generate HyperFrames optimized material clips and add them to the draft.

    For AI Mix jobs, each planned video clip is pre-encoded to the target
    canvas, placed in HTML as a muted ``<video>`` layer, combined with
    data-driven animation, rendered to MP4, then inserted as the main
    visual video track in Jianying/CapCut. Captions remain a separate
    Jianying/CapCut text track.

    Manual ``overlay_clips`` are still accepted only for explicit callers.
    """
    # Create work directory
    hf_job_id = datetime.now().strftime("%Y%m%d%H%M%S") + "-hf"
    work_dir = Path(config.TEMP_DIR) / "hyperframes_jobs" / hf_job_id
    work_dir.mkdir(parents=True, exist_ok=True)

    plan = _load_plan_from_job(job_id, work_dir)
    material_clips = _load_material_clip_specs_from_plan(plan)

    if material_clips:
        logger.info("Generating %d HyperFrames optimized material clips in %s", len(material_clips), work_dir)
        optimized_videos = _generate_optimized_materials(
            clips=material_clips,
            plan=plan or {},
            work_dir=work_dir,
            width=width,
            height=height,
            style=style,
            quality=quality,
        )
        draft_id = _extract_draft_id(draft_url)

        if auto_add_to_draft and draft_id:
            added_count = _add_optimized_videos_to_draft(
                draft_url=draft_url,
                draft_id=draft_id,
                optimized_videos=optimized_videos,
                plan=plan,
            )
            if added_count:
                save_draft(draft_url)
        else:
            added_count = 0

        summary_path = work_dir / "optimization_result.json"
        rendered_count = sum(1 for item in optimized_videos if item.get("rendered"))
        result = {
            "success": rendered_count > 0 and (not auto_add_to_draft or added_count > 0),
            "work_dir": str(work_dir),
            "composition_path": optimized_videos[0].get("composition_path") if optimized_videos else None,
            "overlays": optimized_videos,
            "optimized_videos": optimized_videos,
            "draft_url": draft_url,
            "message": (
                f"Generated {rendered_count}/{len(optimized_videos)} optimized MP4 material clip(s), {added_count} added to draft"
                if rendered_count
                else "HyperFrames did not render any optimized material clip. Check render logs in the work_dir."
            ),
        }
        summary_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result

    # Compatibility fallback for callers that still pass manual overlay specs.
    if overlay_clips is None:
        overlay_clips = _load_overlay_specs_from_job(job_id, work_dir)

    if not overlay_clips:
        return {
            "success": False,
            "work_dir": str(work_dir),
            "composition_path": None,
            "overlays": [],
            "draft_url": draft_url,
            "message": "No overlay specs found. Provide overlay_clips or a valid job_id.",
        }

    logger.info("Generating %d HyperFrames overlays in %s", len(overlay_clips), work_dir)

    # Render all planned overlays in one browser/FFmpeg pass.
    overlays: List[Dict[str, Any]] = [
        _generate_and_render_combined(
            specs=overlay_clips,
            work_dir=work_dir,
            width=width,
            height=height,
            style=style,
            quality=quality,
        )
    ]
    draft_id = _extract_draft_id(draft_url)

    # Add overlays to draft
    if auto_add_to_draft and draft_id:
        for overlay in overlays:
            if overlay["overlay_path"] and os.path.isfile(overlay["overlay_path"]):
                try:
                    _add_overlay_to_draft(
                        draft_url=draft_url,
                        draft_id=draft_id,
                        overlay_path=overlay["overlay_path"],
                        timestamp=overlay["timestamp"],
                        duration=overlay["duration"],
                    )
                    overlay["added_to_draft"] = True
                    logger.info("Added overlay %s to draft", overlay["overlay_path"])
                except Exception as exc:
                    logger.warning("Failed to add overlay to draft: %s", exc)
                    overlay["added_to_draft"] = False
                    overlay["add_error"] = str(exc)

        if any(overlay.get("added_to_draft") for overlay in overlays):
            save_draft(draft_url)

    # Write summary
    summary_path = work_dir / "optimization_result.json"
    rendered_count = sum(1 for overlay in overlays if overlay.get("rendered"))
    added_count = sum(1 for overlay in overlays if overlay.get("added_to_draft"))
    result = {
        "success": rendered_count > 0 and (not auto_add_to_draft or added_count > 0),
        "work_dir": str(work_dir),
        "composition_path": overlays[0].get("composition_path") if overlays else None,
        "overlays": overlays,
        "draft_url": draft_url,
        "message": (
            f"Generated {rendered_count}/{len(overlays)} rendered overlay file(s) from {len(overlay_clips)} planned item(s), {added_count} added to draft"
            if rendered_count
            else "HyperFrames did not render any overlay. Check CLI installation/build output in the work_dir."
        ),
    }
    summary_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    return result


def _load_plan_from_job(job_id: Optional[str], work_dir: Path) -> Optional[Dict[str, Any]]:
    """Load AI Mix plan.json for material-level optimization."""
    if not job_id:
        return None

    ai_mix_dir = Path(config.TEMP_DIR) / "ai_mix_jobs" / job_id
    if not ai_mix_dir.is_dir():
        logger.warning("AI Mix job directory not found: %s", ai_mix_dir)
        return None

    plan_path = ai_mix_dir / "plan.json"
    if not plan_path.exists():
        logger.warning("plan.json not found in %s", ai_mix_dir)
        return None

    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Failed to parse plan.json: %s", exc)
        return None

    _copy_hyperframes_brief(ai_mix_dir, work_dir)
    _write_style_reference(plan, work_dir)
    return plan if isinstance(plan, dict) else None


def _load_material_clip_specs_from_plan(plan: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Convert plan clips into local video clip specs for full MP4 rendering."""
    if not plan:
        return []

    specs: List[Dict[str, Any]] = []
    for index, clip in enumerate(plan.get("clips") or []):
        if not isinstance(clip, dict):
            continue
        source = str(clip.get("path") or "").strip()
        if not source:
            continue
        if not source.startswith(("http://", "https://")) and not Path(source).expanduser().is_file():
            logger.warning("Skipping HyperFrames clip because source does not exist: %s", source)
            continue

        start_us = _to_us_value(clip.get("start", 0))
        end_us = _to_us_value(clip.get("end", start_us + clip.get("duration", 0)))
        if end_us <= start_us:
            duration_us = _to_us_value(clip.get("duration", 0))
            end_us = start_us + duration_us
        duration_us = max(1, end_us - start_us)

        # 读取 AI Mix 计划中已锁定的素材裁剪参数。
        source_start_us = _to_us_value(clip.get("source_start", 0))
        source_end_us = _to_us_value(clip.get("source_end", 0))

        # 如果没有明确的 source_end，使用 source_start + duration 作为素材裁剪终点。
        # duration 是时间轴上的显示时长，也是需要从素材中裁出的时长。
        if source_end_us <= source_start_us:
            source_end_us = source_start_us + duration_us

        # 确保 source_duration 始终为正数。
        source_duration_us = max(1, source_end_us - source_start_us)

        specs.append(
            {
                "index": int(clip.get("index", index) or index),
                "path": source,
                "start_us": start_us,
                "end_us": end_us,
                "duration_us": duration_us,
                "timestamp": start_us / 1_000_000,
                "duration": duration_us / 1_000_000,
                "source_start_us": source_start_us,
                "source_end_us": source_end_us,
                "source_start": source_start_us / 1_000_000,
                "source_duration": source_duration_us / 1_000_000,
                "caption": str(clip.get("caption") or "").strip(),
                "caption_count": int(clip.get("caption_count") or 1),
                "captions": [str(item).strip() for item in list(clip.get("captions") or []) if str(item or "").strip()],
                "beat": str(clip.get("beat") or f"CLIP {index + 1}").strip(),
                "volume": float(clip.get("volume", 1.0) or 0.0),
                "visual_intent": str(clip.get("visual_intent") or "").strip(),
                "info_card": bool(clip.get("info_card", True)),
                "emphasis_style": str(clip.get("emphasis_style") or "").strip(),
                "card_focus": str(clip.get("card_focus") or "").strip(),
                "focus_candidates": [
                    str(item).strip()
                    for item in list(clip.get("focus_candidates") or [])
                    if str(item or "").strip()
                ],
                "forbidden_focuses": [
                    str(item).strip()
                    for item in list(clip.get("forbidden_focuses") or [])
                    if str(item or "").strip()
                ],
                "match_score": clip.get("match_score"),
                "match_type": str(clip.get("match_type") or "").strip(),
                "reason": str(clip.get("reason") or "").strip(),
            }
        )

    if specs:
        logger.info("Using %d locked EDL clip(s) for HyperFrames optimization", len(specs))
        return specs

    selected_specs = _load_selected_material_specs_from_plan(plan)
    if selected_specs:
        logger.info("Using %d selected material video(s) for HyperFrames optimization", len(selected_specs))
        return selected_specs

    return []


def _load_selected_material_specs_from_plan(plan: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Use every selected material video as the optimization source timeline."""
    paths = plan.get("selected_material_paths") or []
    if not isinstance(paths, list) or not paths:
        return []

    specs: List[Dict[str, Any]] = []
    cursor_us = 0
    for index, value in enumerate(paths):
        source = str(value or "").strip()
        if not source or source.startswith(("http://", "https://")):
            continue
        path = Path(source).expanduser()
        if not path.is_file():
            logger.warning("Skipping selected HyperFrames material because source does not exist: %s", source)
            continue
        if not _looks_like_video_file(path):
            logger.info("Skipping non-video selected material for HyperFrames optimization: %s", path.name)
            continue

        duration_us = _probe_video_duration_us(path)
        if duration_us <= 0:
            logger.warning("Skipping selected HyperFrames material because duration is unknown: %s", path)
            continue

        start_us = cursor_us
        end_us = start_us + duration_us
        cursor_us = end_us
        specs.append(
            {
                "index": len(specs),
                "path": str(path),
                "start_us": start_us,
                "end_us": end_us,
                "duration_us": duration_us,
                "timestamp": start_us / 1_000_000,
                "duration": duration_us / 1_000_000,
                "source_start_us": 0,
                "source_end_us": duration_us,
                "source_start": 0.0,
                "source_duration": duration_us / 1_000_000,
                "caption": "",
                "beat": f"素材 {len(specs) + 1}",
                "volume": 0.0,
            }
        )

    return specs


def _looks_like_video_file(path: Path) -> bool:
    return path.suffix.lower() in {
        ".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm", ".flv", ".wmv", ".mpeg", ".mpg", ".ts", ".gif"
    }


def _probe_video_duration_us(path: Path) -> int:
    env = _hyperframes_env()
    ffprobe = env.get(FFPROBE_ENV) or shutil.which("ffprobe.exe") or shutil.which("ffprobe")
    if ffprobe:
        try:
            result = subprocess.run(
                [
                    str(ffprobe),
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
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
                env=env,
            )
            if result.returncode == 0 and result.stdout:
                data = json.loads(result.stdout)
                duration = float((data.get("format") or {}).get("duration") or 0)
                if duration > 0:
                    return int(round(duration * 1_000_000))
        except Exception as exc:
            logger.warning("ffprobe duration check failed for %s: %s", path, exc)

    try:
        material = draft.VideoMaterial(str(path))
        if getattr(material, "material_type", "") == "video" and int(material.duration) > 0:
            return int(material.duration)
    except Exception as exc:
        logger.warning("VideoMaterial duration check failed for %s: %s", path, exc)
    return 0


def _generate_optimized_materials(
    clips: List[Dict[str, Any]],
    plan: Dict[str, Any],
    work_dir: Path,
    width: int,
    height: int,
    style: str,
    quality: str,
) -> List[Dict[str, Any]]:
    designs = _build_material_designs(plan=plan, clips=clips, style=style, work_dir=work_dir)
    max_workers = _parallel_render_count(len(clips))
    logger.info("Rendering optimized HyperFrames materials with concurrency=%d", max_workers)
    results: List[Optional[Dict[str, Any]]] = [None] * len(clips)

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_map = {}
        for render_index, clip in enumerate(clips):
            design = designs[render_index] if render_index < len(designs) else _default_material_design(clip, render_index, style)
            future = executor.submit(
                _generate_and_render_material_clip,
                spec=clip,
                design=design,
                render_index=render_index,
                work_dir=work_dir,
                width=width,
                height=height,
                style=style,
                quality=quality,
            )
            future_map[future] = render_index

        for future in as_completed(future_map):
            render_index = future_map[future]
            try:
                results[render_index] = future.result()
            except Exception as exc:
                logger.warning("HyperFrames material render task failed for index %s: %s", render_index, exc)
                clip = clips[render_index]
                results[render_index] = {
                    "overlay_path": "",
                    "optimized_video_path": "",
                    "composition_path": None,
                    "render_log_path": None,
                    "composite_log_path": None,
                    "beat": clip.get("beat") or f"CLIP {render_index + 1}",
                    "clip_index": int(clip.get("index", render_index) or render_index),
                    "timestamp": float(clip.get("timestamp") or 0.0),
                    "duration": float(clip.get("duration") or 0.0),
                    "start_us": int(clip.get("start_us") or 0),
                    "end_us": int(clip.get("end_us") or 0),
                    "duration_us": int(clip.get("duration_us") or 0),
                    "source_path": clip.get("path"),
                    "base_video_path": "",
                    "rendered": False,
                    "overlay_rendered": False,
                    "fallback_used": False,
                    "render_error": str(exc),
                    "added_to_draft": False,
                }

    return [item for item in results if item is not None]


def _parallel_render_count(clip_count: int) -> int:
    configured = max(1, DEFAULT_PARALLEL_RENDERS)
    return max(1, min(clip_count or 1, configured))


def _build_material_designs(
    plan: Dict[str, Any],
    clips: List[Dict[str, Any]],
    style: str,
    work_dir: Path,
) -> List[Dict[str, Any]]:
    """Build per-material animation design data.

    This is deliberately structured data rather than arbitrary HTML, so the
    render path stays deterministic.  A later model call can replace these
    dictionaries without changing the HyperFrames renderer.
    """
    default_designs = _build_default_material_designs(plan=plan, clips=clips, style=style)
    model_designs = _try_build_material_designs_with_glm(
        plan=plan,
        clips=clips,
        style=style,
        work_dir=work_dir,
        base_designs=default_designs,
    )
    # GLM 优先，失败时使用本地规则
    if model_designs:
        logger.info("Using GLM-generated designs for %d clips", len(model_designs))
        designs = model_designs
    else:
        logger.info("GLM unavailable or failed, using local rule-based designs for %d clips", len(default_designs))
        designs = default_designs
    designs = _apply_cross_material_uniqueness(
        designs=designs,
        base_designs=default_designs,
        clips=clips,
        style=style,
        plan=plan,
    )
    design_path = work_dir / "material_designs.json"
    design_path.write_text(json.dumps(designs, ensure_ascii=False, indent=2), encoding="utf-8")
    return designs


def _try_build_material_designs_with_glm(
    plan: Dict[str, Any],
    clips: List[Dict[str, Any]],
    style: str,
    work_dir: Path,
    base_designs: Optional[List[Dict[str, Any]]] = None,
) -> Optional[List[Dict[str, Any]]]:
    key = config.GLM_API_KEY or os.getenv("ZHIPUAI_API_KEY")
    if not key:
        return None

    prompt_input = {
        "task": (
            "Design HyperFrames HTML animation parameters for each short-video material. "
            "Do not output HTML. Return one strict JSON object whose root has a top-level designs array."
        ),
        "output_contract": {
            "root_object": "The JSON root object must be exactly {\"designs\": [...]} with no answer/content/clips wrapper.",
            "design_count": len(clips),
            "invalid_wrappers": ["answer", "content", "result", "data", "clips"],
        },
        "style": style,
        "project_name": plan.get("project_name"),
        "analysis_goal": plan.get("analysis_goal"),
        "approved_copy_length": len(str(plan.get("approved_copy") or "")),
        "media_summary": (plan.get("media_analysis") or {}).get("summary"),
        "canvas": {"width": plan.get("width"), "height": plan.get("height")},
        "clips": [
            {
                "index": index,
                "beat": clip.get("beat"),
                "caption": clip.get("caption"),
                "caption_count": clip.get("caption_count"),
                "captions": clip.get("captions") or [],
                "duration": clip.get("duration"),
                "source_start": clip.get("source_start"),
                "source_duration": clip.get("source_duration"),
                "visual_intent": clip.get("visual_intent"),
                "info_card": clip.get("info_card", True),
                "emphasis_style": clip.get("emphasis_style"),
                "card_focus": clip.get("card_focus"),
                "focus_candidates": clip.get("focus_candidates") or [],
                "forbidden_focuses": clip.get("forbidden_focuses") or [],
                "match_score": clip.get("match_score"),
                "match_type": clip.get("match_type"),
                "reason": clip.get("reason"),
                # 移除 source_name，不传递文件名给 GLM
                "inferred_perspective": _infer_material_perspective(clip),
            }
            for index, clip in enumerate(clips)
        ],
        "schema": {
            "designs": [
                {
                    "index": 0,
                    "motion": "pulse|edge",
                    "theme_hint": "warm|tech|fresh",
                    "layout": "left-right|right-left|bottom-focus",
                    "kicker": "Product showcase",
                    "steps": [{"label": "Shot", "title": "Key detail"}],
                    "metrics": [{"value": "Sealed leak-proof", "label": "Cup lid"}],
                }
            ]
        },
    }
    prompt_path = work_dir / "glm_hyperframes_design_prompt.json"
    raw_path = work_dir / "glm_hyperframes_design_raw.txt"
    prompt_path.write_text(json.dumps(prompt_input, ensure_ascii=False, indent=2), encoding="utf-8")

    try:
        import requests
        from src.service.glm_edl_planner import _chat_completions_endpoint, _extract_json_object

        endpoint = _chat_completions_endpoint(config.GLM_API_BASE)
        payload = {
            "model": config.GLM_MODEL,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are a motion designer for short-video overlays. "
                        "Output strict JSON only, no Markdown. "
                        "The root JSON object MUST contain a top-level key named designs. "
                        "Do not wrap the result in answer, content, result, data, clips, or any other object. "
                        "The only accepted root shape is: {\"designs\": [ ... ]}. "
                        "Design a distinct HyperFrames wrapper for each clip. "
                        "\n\n"
                        "Analyze each clip's perspective (closeup/function/scenario/detail) "
                        "based on caption, visual_intent, card_focus, and inferred_perspective. "
                        "\n\n"
                        "Each clip must have UNIQUE info-card content that matches its specific angle and focus. "
                        "Examples:\n"
                        "- Closeup shots: highlight material details, craftsmanship, texture\n"
                        "- Function demos: emphasize performance metrics, features, results\n"
                        "- Scenario clips: showcase use cases, applications, user benefits\n"
                        "\n\n"
                        "Any info-card text must match the current clip and material, not generic product copy. "
                        "Keep the copy short and specific to the clip. "
                        "DO NOT repeat content across different clips. "
                        "Return exactly one design object for each input clip, in the same order."
                    ),
                },
                {"role": "user", "content": json.dumps(prompt_input, ensure_ascii=False)},
            ],
            "temperature": config.GLM_TEMPERATURE,
            "response_format": {"type": "json_object"},
            "thinking": {"type": "disabled"},
        }
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        response = requests.post(
            endpoint,
            headers=headers,
            json=payload,
            timeout=90,
        )
        for param_name in ("thinking", "response_format"):
            if response.status_code != 400 or param_name not in response.text or param_name not in payload:
                continue
            payload.pop(param_name, None)
            response = requests.post(
                endpoint,
                headers=headers,
                json=payload,
                timeout=90,
            )
        if response.status_code >= 400:
            logger.warning("GLM HyperFrames design failed: HTTP %s, falling back to local rules", response.status_code)
            raw_path.write_text(response.text or "", encoding="utf-8")
            return None
        data = response.json()
        raw_text = data["choices"][0]["message"]["content"]
        raw_path.write_text(raw_text, encoding="utf-8")
        parsed = _extract_json_object(raw_text)
        logger.info("GLM HyperFrames design request successful")
    except Exception as exc:
        logger.warning("GLM HyperFrames design unavailable, using local design fallback: %s", exc)
        return None

    raw_designs = _extract_strict_top_level_designs(parsed, expected_count=len(clips))
    if raw_designs is None:
        logger.warning("GLM returned invalid top-level designs format, using local fallback")
        return None

    designs: List[Dict[str, Any]] = []
    for index, clip in enumerate(clips):
        base = base_designs[index] if base_designs and index < len(base_designs) else _default_material_design(clip, index, style, plan)
        patch = raw_designs[index] if index < len(raw_designs) and isinstance(raw_designs[index], dict) else {}
        designs.append(_merge_model_design(base, patch, index, style))
    return designs


def _extract_strict_top_level_designs(parsed: Any, expected_count: int) -> Optional[List[Dict[str, Any]]]:
    """Accept only the agreed GLM response shape: {"designs": [...]}."""
    if not isinstance(parsed, dict):
        return None

    invalid_wrappers = {"answer", "content", "result", "data", "clips"}
    if "designs" not in parsed:
        wrapper_keys = sorted(key for key in parsed.keys() if key in invalid_wrappers)
        if wrapper_keys:
            logger.warning("GLM HyperFrames response used unsupported wrapper(s): %s", ", ".join(wrapper_keys))
        return None

    raw_designs = parsed.get("designs")
    if not isinstance(raw_designs, list) or not raw_designs:
        return None

    if len(raw_designs) != expected_count:
        logger.warning(
            "GLM HyperFrames response design count mismatch: expected=%d actual=%d",
            expected_count,
            len(raw_designs),
        )

    designs: List[Dict[str, Any]] = []
    for item in raw_designs[:expected_count]:
        if not isinstance(item, dict):
            return None
        designs.append(item)
    return designs


def _merge_model_design(base: Dict[str, Any], patch: Dict[str, Any], index: int, style: str) -> Dict[str, Any]:
    result = dict(base)
    theme_hint = str(patch.get("theme_hint") or "")
    result["theme"] = _theme_for_index(index, f"{style} {theme_hint}")
    if bool(base.get("lock_card_copy")):
        result["model_designed"] = True
        return result
    kicker = patch.get("kicker")
    if isinstance(kicker, str) and kicker.strip():
        result["kicker"] = _compact_text(kicker, 12)
    layout = patch.get("layout")
    if isinstance(layout, str) and layout.strip():
        result["layout"] = _normalize_material_layout(layout, index)
    step_texts = set()
    value = patch.get("steps")
    if isinstance(value, list) and value:
        result["steps"] = _sanitize_design_items(value, "steps", MAX_INFO_STEPS)
        step_texts = {str(item.get("title") or "") for item in result["steps"]}
    value = patch.get("metrics")
    if isinstance(value, list) and value:
        result["metrics"] = _sanitize_design_items(value, "metrics", MAX_INFO_METRICS, exclude=step_texts)
    result["model_designed"] = True
    return result


def _build_default_material_designs(
    plan: Dict[str, Any],
    clips: List[Dict[str, Any]],
    style: str,
) -> List[Dict[str, Any]]:
    designs: List[Dict[str, Any]] = []
    used_terms: set[str] = set()
    for index, clip in enumerate(clips):
        design = _default_material_design(clip, index, style, plan, used_terms)
        designs.append(design)
        _remember_design_collection(design, used_terms)
    return designs


def _apply_cross_material_uniqueness(
    designs: List[Dict[str, Any]],
    base_designs: List[Dict[str, Any]],
    clips: List[Dict[str, Any]],
    style: str,
    plan: Dict[str, Any],
) -> List[Dict[str, Any]]:
    unique_designs: List[Dict[str, Any]] = []
    used_terms: set[str] = set()
    for index, design in enumerate(designs):
        clip = clips[index] if index < len(clips) else {}
        base = (
            base_designs[index]
            if index < len(base_designs)
            else _default_material_design(clip, index, style, plan, used_terms)
        )
        if bool(design.get("lock_card_copy")) or bool(base.get("lock_card_copy")):
            locked = dict(design if design.get("lock_card_copy") else base)
            unique_designs.append(locked)
            _remember_design_collection(locked, used_terms)
            continue
        merged = dict(design)
        merged["steps"] = _blend_unique_design_items(
            list(merged.get("steps") or []),
            list(base.get("steps") or []),
            "steps",
            MAX_INFO_STEPS,
            used_terms,
        )
        step_titles = {str(item.get("title") or "") for item in merged["steps"]}
        merged["metrics"] = _blend_unique_design_items(
            list(merged.get("metrics") or []),
            list(base.get("metrics") or []),
            "metrics",
            MAX_INFO_METRICS,
            used_terms,
            exclude=step_titles,
        )
        kicker = str(merged.get("kicker") or "").strip()
        if not kicker:
            merged["kicker"] = base.get("kicker") or kicker
        unique_designs.append(merged)
        _remember_design_collection(merged, used_terms)
    return unique_designs


def _blend_unique_design_items(
    primary_items: List[Any],
    fallback_items: List[Any],
    key: str,
    max_items: int,
    used_terms: set[str],
    exclude: Optional[set[str]] = None,
) -> List[Any]:
    merged: List[Any] = []
    blocked = set(used_terms or set()) | set(exclude or set())
    first_pass = _sanitize_design_items(primary_items, key, max_items, exclude=blocked)
    merged.extend(first_pass)
    seen_values = {
        str(item.get("title") or item.get("value") or "")
        for item in merged
        if isinstance(item, dict)
    }
    if len(merged) < max_items:
        second_pass = _sanitize_design_items(
            fallback_items,
            key,
            max_items,
            exclude=blocked | seen_values,
        )
        for item in second_pass:
            if len(merged) >= max_items:
                break
            value = str(item.get("title") or item.get("value") or "")
            if value in seen_values:
                continue
            seen_values.add(value)
            merged.append(item)
    return merged


def _remember_design_collection(design: Dict[str, Any], seen: set[str]) -> None:
    for item in list(design.get("steps") or []):
        if isinstance(item, dict):
            _remember_design_text(str(item.get("title") or ""), seen)
    for item in list(design.get("metrics") or []):
        if isinstance(item, dict):
            _remember_design_text(str(item.get("value") or ""), seen)


def _default_material_design(
    clip: Dict[str, Any],
    index: int,
    style: str,
    plan: Optional[Dict[str, Any]] = None,
    used_terms: Optional[set[str]] = None,
) -> Dict[str, Any]:
    theme = _theme_for_index(index, style)
    beat = str(clip.get("beat") or "").strip()
    visual_intent = str(clip.get("visual_intent") or "").strip()
    emphasis_style = str(clip.get("emphasis_style") or "").strip()
    show_info_cards = bool(clip.get("info_card", True))
    card_focus = str(clip.get("card_focus") or "").strip()
    focus_candidates = [str(item).strip() for item in list(clip.get("focus_candidates") or []) if str(item or "").strip()]
    forbidden_focuses = [str(item).strip() for item in list(clip.get("forbidden_focuses") or []) if str(item or "").strip()]
    approved_copy = str((plan or {}).get("approved_copy") or "")
    media_summary = str(((plan or {}).get("media_analysis") or {}).get("summary") or "")

    # 不使用字幕内容，只基于焦点候选、产品特征和节奏标签
    context = " ".join([beat, visual_intent, card_focus, " ".join(focus_candidates), approved_copy, media_summary])

    # 推断拍摄视角
    perspective = _infer_material_perspective(clip)
    product = _infer_material_product(context)
    if _is_closing_info_card_clip(clip):
        return {
            "kicker": "收尾",
            "layout": _layout_for_material(product, index),
            "steps": [{"label": "收尾", "title": "小巧清凉"}],
            "metrics": [
                {"value": "桌面随手可用", "label": "场景"},
                {"value": "风感轻松到位", "label": "体验"},
            ],
            "theme": theme,
            "style": style,
            "visual_intent": visual_intent,
            "emphasis_style": emphasis_style,
            "show_info_cards": show_info_cards,
            "card_focus": card_focus,
            "focus_candidates": focus_candidates,
            "lock_card_copy": True,
        }
    # 传递视角信息给特征推断函数
    features = _rank_features_for_intent(
        _dedupe_feature_pairs(_infer_material_features(context, product, perspective), product),
        visual_intent,
        "",  # 不传递字幕内容
        preferred_terms=[card_focus] + focus_candidates,
        banned_terms=set(used_terms or set()) | set(forbidden_focuses),
    )

    # 优先使用 card_focus 或 focus_candidates，不使用字幕
    primary_caption = _compact_text((card_focus or (focus_candidates[0] if focus_candidates else (features[0][0] if features else product))), 14)
    beat_label = _compact_text(_display_beat_label(beat, index), 8)

    step_candidates = [{"label": beat_label, "title": primary_caption}]
    step_candidates.extend(
        {"label": "\u91cd\u70b9", "title": candidate}
        for candidate in focus_candidates
        if _normalize_design_text(candidate) != _normalize_design_text(primary_caption)
    )
    step_labels = ["\u5356\u70b9", "\u7ec6\u8282", "\u4f53\u9a8c", "\u573a\u666f"]
    step_candidates.extend(
        {"label": step_labels[min(feature_index, len(step_labels) - 1)], "title": value}
        for feature_index, (value, _label) in enumerate(features)
    )
    step_candidates.extend(
        [
            {"label": "\u5356\u70b9", "title": product},
            {"label": "\u8d28\u611f", "title": "\u6750\u8d28\u7a81\u51fa"},
            {"label": "\u573a\u666f", "title": "\u7535\u5546\u5c55\u793a"},
        ]
    )
    steps = _sanitize_design_items(step_candidates, "steps", MAX_INFO_STEPS, exclude=set(used_terms or set()))
    metrics = _sanitize_design_items(
        [{"value": value, "label": label} for value, label in features],
        "metrics",
        MAX_INFO_METRICS,
        exclude=set(used_terms or set()) | {str(item.get("title") or "") for item in steps},
    )
    if len(metrics) < MAX_INFO_METRICS and focus_candidates:
        metrics.extend(
            _sanitize_design_items(
                [{"value": candidate, "label": _kicker_for_material(visual_intent, product)} for candidate in focus_candidates],
                "metrics",
                MAX_INFO_METRICS,
                exclude=set(used_terms or set())
                | {str(item.get("title") or "") for item in steps}
                | {str(item.get("value") or "") for item in metrics},
            )[: max(0, MAX_INFO_METRICS - len(metrics))]
        )
    return {
        "kicker": _compact_text(card_focus or _kicker_for_material(visual_intent, product), 12),
        "layout": _layout_for_material(product, index),
        "steps": steps,
        "metrics": metrics,
        "theme": theme,
        "style": style,
        "visual_intent": visual_intent,
        "emphasis_style": emphasis_style,
        "show_info_cards": show_info_cards,
        "card_focus": card_focus,
        "focus_candidates": focus_candidates,
    }


def _sanitize_design_items(
    items: List[Any],
    key: str,
    max_items: int,
    exclude: Optional[set[str]] = None,
) -> List[Any]:
    """Return a cleaned list of step/metric cards."""
    sanitized: List[Any] = []
    seen: set[str] = {_normalize_design_text(item) for item in (exclude or set()) if item}
    for item in items:
        if len(sanitized) >= max_items:
            break
        if not isinstance(item, dict):
            continue
        if key == "steps":
            label = _compact_text(_display_beat_label(str(item.get("label") or "\u91cd\u70b9"), 0), 8)
            title = _compact_text(str(item.get("title") or ""), 14)
            if title and _remember_design_text(title, seen):
                sanitized.append({"label": label, "title": title})
        elif key == "metrics":
            value = _compact_text(str(item.get("value") or item.get("title") or ""), 8)
            label = _compact_text(str(item.get("label") or "\u4ea7\u54c1\u7ec6\u8282"), 10)
            if value and _remember_design_text(value, seen):
                sanitized.append({"value": value, "label": label})
    return sanitized


def _remember_design_text(value: str, seen: set[str]) -> bool:
    key = _normalize_design_text(value)
    if not key or key in seen:
        return False
    seen.add(key)
    return True


def _normalize_design_text(value: str) -> str:
    return re.sub(r"[\s\W_]+", "", str(value or "").lower())


def _compact_text(value: Any, limit: int) -> str:
    text = str(value or "").strip().strip(" \t\r\n，。！？；、,.!?;:：…")
    if limit <= 0:
        return text
    if len(text) <= limit:
        return text
    return text[: max(1, limit)].rstrip("，。！？；、,.!?;:：… ")


def _is_closing_info_card_clip(clip: Dict[str, Any]) -> bool:
    beat = str(clip.get("beat") or "").strip().upper()
    if beat == "CTA":
        return True
    raw = " ".join(
        str(clip.get(key) or "")
        for key in ("beat", "card_focus", "caption", "visual_intent")
    )
    return any(token in raw for token in ("收尾", "结尾", "收束"))


def _has_any(text: str, needles: Any) -> bool:
    haystack = str(text or "").lower()
    candidates = (needles,) if isinstance(needles, str) else (needles or [])
    return any(str(item or "").lower() in haystack for item in candidates if str(item or "").strip())


def _normalize_material_layout(layout: str, index: int) -> str:
    allowed = ("left-right", "right-left", "bottom-focus")
    value = str(layout or "").strip().lower()
    return value if value in allowed else allowed[index % len(allowed)]


def _dedupe_feature_pairs(features: List[tuple[str, str]], product: str, limit: int = 4) -> List[tuple[str, str]]:
    result: List[tuple[str, str]] = []
    seen: set[str] = set()
    fallbacks = _default_material_features(product) + [
        ("\u8d28\u611f\u7a81\u51fa", product),
        ("\u7ec6\u8282\u653e\u5927", "\u7279\u5199"),
        ("\u573a\u666f\u6c14\u56f4", "\u5c55\u793a"),
    ]
    for value, label in list(features or []) + fallbacks:
        if _remember_design_text(value, seen):
            result.append((value, label))
        if len(result) >= limit:
            break
    return result


def _rank_features_for_intent(
    features: List[tuple[str, str]],
    visual_intent: str,
    caption: str,
    preferred_terms: Optional[List[str]] = None,
    banned_terms: Optional[set[str]] = None,
) -> List[tuple[str, str]]:
    intent_needles = {
        "function": ("\u9632\u6f0f", "\u5bc6\u5c01", "\u4fdd\u6e29", "\u4fdd\u51b7", "\u5bb9\u91cf", "\u4f7f\u7528", "\u529f\u80fd"),
        "detail": ("\u676f\u76d6", "\u676f\u8eab", "\u6750\u8d28", "\u7eb9\u7406", "\u7ec6\u8282", "\u7279\u5199"),
        "scenario": ("\u573a\u666f", "\u901a\u52e4", "\u6237\u5916", "\u53a8\u623f", "\u65e5\u5e38", "\u65c5\u884c"),
        "atmosphere": ("\u8d28\u611f", "\u9ad8\u7ea7", "\u6e05\u723d", "\u7b80\u7ea6", "\u6c14\u56f4"),
        "comparison": ("\u5bf9\u6bd4", "\u5347\u7ea7", "\u4e0d\u540c", "\u5dee\u522b", "\u524d\u540e"),
        "selling_point": ("\u5356\u70b9", "\u4eae\u70b9", "\u4f18\u52bf", "\u6838\u5fc3"),
    }
    needles = intent_needles.get(str(visual_intent or ""), ())
    caption_text = str(caption or "")
    preferred = [str(item or "").strip() for item in list(preferred_terms or []) if str(item or "").strip()]
    banned = {_normalize_design_text(item) for item in (banned_terms or set()) if item}

    def score(pair: tuple[str, str]) -> float:
        value, label = pair
        text = f"{value} {label}"
        total = 0.0
        if _has_any(text, needles):
            total += 3.0
        if _has_any(caption_text, tuple(item for item in (value, label) if item)):
            total += 4.0
        if _has_any(text, tuple(_split_meaningful_terms(caption_text))):
            total += 1.5
        if preferred and _has_any(text, tuple(preferred)):
            total += 5.0
        if banned and (_normalize_design_text(value) in banned or _normalize_design_text(label) in banned):
            total -= 6.0
        return total

    return sorted(features, key=score, reverse=True)


def _kicker_for_material(visual_intent: str, product: str) -> str:
    mapping = {
        "function": "\u529f\u80fd\u4eae\u70b9",
        "detail": "\u7ec6\u8282\u7279\u5199",
        "scenario": "\u4f7f\u7528\u573a\u666f",
        "atmosphere": "\u6c14\u56f4\u8d28\u611f",
        "comparison": "\u5bf9\u6bd4\u91cd\u70b9",
        "selling_point": "\u6838\u5fc3\u5356\u70b9",
    }
    return mapping.get(str(visual_intent or ""), product or "\u4ea7\u54c1\u5c55\u793a")


def _split_meaningful_terms(text: str) -> List[str]:
    terms = re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z0-9]{3,}", str(text or ""))
    return [item for item in terms if item]


def _infer_material_perspective(clip: Dict[str, Any]) -> str:
    """
    \u6839\u636e\u7d20\u6750\u4fe1\u606f\u63a8\u65ad\u62cd\u6444\u89c6\u89d2
    \u8fd4\u56de\uff1acloseup(\u7279\u5199)/function(\u529f\u80fd)/scenario(\u573a\u666f)/detail(\u7ec6\u8282)/medium(\u4e2d\u666f)
    """
    visual_intent = str(clip.get("visual_intent") or "").strip().lower()
    caption = str(clip.get("caption") or "").strip()
    card_focus = str(clip.get("card_focus") or "").strip()
    beat = str(clip.get("beat") or "").strip()

    # \u4f18\u5148\u6839\u636e visual_intent \u5224\u65ad
    if visual_intent == "detail":
        return "closeup"
    elif visual_intent == "function":
        return "function"
    elif visual_intent == "scenario":
        return "scenario"
    elif visual_intent == "atmosphere":
        return "atmosphere"
    elif visual_intent == "comparison":
        return "comparison"

    # \u6839\u636e card_focus \u548c caption \u5173\u952e\u8bcd\u5224\u65ad
    context = f"{card_focus} {caption} {beat}".lower()

    # \u7279\u5199\uff1a\u6750\u8d28\u3001\u7ec6\u8282\u3001\u5de5\u827a\u3001\u7ed3\u6784
    if any(kw in context for kw in ["\u7ec6\u8282", "\u7279\u5199", "\u6750\u8d28", "\u5de5\u827a", "\u7ed3\u6784", "\u7eb9\u7406", "\u8d28\u611f"]):
        return "closeup"

    # \u529f\u80fd\uff1a\u529f\u80fd\u3001\u6548\u679c\u3001\u6d4b\u8bd5\u3001\u6f14\u793a\u3001\u6027\u80fd\u3001\u4fdd\u6e29\u3001\u9632\u6f0f
    if any(kw in context for kw in ["\u529f\u80fd", "\u6548\u679c", "\u6d4b\u8bd5", "\u6f14\u793a", "\u6027\u80fd", "\u4fdd\u6e29", "\u9632\u6f0f", "\u4fdd\u51b7"]):
        return "function"

    # \u573a\u666f\uff1a\u573a\u666f\u3001\u4f7f\u7528\u3001\u642d\u914d\u3001\u9002\u7528\u3001\u529e\u516c\u3001\u8fd0\u52a8\u3001\u65c5\u884c\u3001\u65e5\u5e38
    if any(kw in context for kw in ["\u573a\u666f", "\u4f7f\u7528", "\u642d\u914d", "\u9002\u7528", "\u529e\u516c", "\u8fd0\u52a8", "\u65c5\u884c", "\u65e5\u5e38", "\u4fbf\u643a"]):
        return "scenario"

    # \u9ed8\u8ba4\uff1a\u4e2d\u666f
    return "medium"


def _infer_material_product(text: str) -> str:
    if _has_any(text, ("\u4fdd\u6e29\u676f", "\u6c34\u676f", "\u676f\u5b50", "\u676f\u76d6", "\u676f\u8eab", "\u4e0d\u9508\u94a2")):
        return "\u4fdd\u6e29\u676f"
    if _has_any(text, ("\u5bb6\u5c45", "\u6536\u7eb3", "\u53a8\u623f", "\u62a4\u7406")):
        return "\u5bb6\u5c45\u7528\u54c1"
    if _has_any(text, ("\u996d\u83dc", "\u5f00\u7092", "\u70b9\u5fc3", "\u7092\u83dc", "\u98df\u6750")):
        return "\u70e4\u996e\u9910\u996e\u98df"
    return "\u4ea7\u54c1\u5c55\u793a"


def _infer_material_features(text: str, product: str, perspective: Optional[str] = None) -> List[tuple[str, str]]:
    """
    \u6839\u636e\u4ea7\u54c1\u7c7b\u578b\u548c\u62cd\u6444\u89c6\u89d2\u63a8\u65ad\u6750\u6599\u7279\u5f81
    """
    if product == "\u4fdd\u6e29\u676f":
        features = [
            ("\u5bc6\u5c01\u9632\u6f0f", "\u676f\u76d6\u7ec6\u8282"),
            ("\u4fdd\u6e29\u4fdd\u51b7", "\u529f\u80fd\u5173\u952e"),
            ("\u676f\u8eab\u7ec6\u8282", "\u6750\u8d28\u7279\u5199"),
            ("\u4fbf\u643a\u65e5\u5e38", "\u4f7f\u7528\u573a\u666f"),
        ]
    elif product == "\u5bb6\u5c45\u7528\u54c1":
        features = [
            ("\u6536\u7eb3\u6574\u7406", "\u7a7a\u95f4\u6548\u679c"),
            ("\u8d28\u611f\u5916\u89c2", "\u89c6\u89c9\u91cd\u70b9"),
            ("\u5b9e\u7528\u65e5\u5e38", "\u529f\u80fd\u70b9"),
            ("\u5bb6\u5c45\u6c14\u56f4", "\u573a\u666f\u8868\u8fbe"),
        ]
    elif product == "\u70e4\u996e\u9910\u996e\u98df":
        features = [
            ("\u98df\u6750\u4eae\u70b9", "\u98df\u7269\u7279\u5199"),
            ("\u706b\u5019\u4e0a\u7092", "\u5236\u4f5c\u8282\u594f"),
            ("\u9999\u6c14\u51fa\u6765", "\u5473\u89c9\u7ed3\u679c"),
            ("\u70b9\u5fc3\u4e0a\u684c", "\u573a\u666f\u7ed3\u5c3e"),
        ]
    else:
        features = [
            ("\u7ec6\u8282\u653e\u5927", "\u7279\u5199"),
            ("\u573a\u666f\u8868\u8fbe", "\u5c55\u793a"),
            ("\u8d28\u611f\u7a81\u51fa", "\u89c6\u89c9\u91cd\u70b9"),
        ]

    # \u6839\u636e\u89c6\u89d2\u8c03\u6574\u7279\u5f81\u6807\u7b7e
    if perspective == "closeup" and features:
        features[0] = (features[0][0], "\u7ec6\u8282\u7279\u5199")
    elif perspective == "function" and len(features) > 1:
        features[1] = (features[1][0], "\u529f\u80fd\u6f14\u793a")
    elif perspective == "scenario" and len(features) > 2:
        features[-1] = (features[-1][0], "\u4f7f\u7528\u573a\u666f")

    if _has_any(text, ("\u4fbf\u643a", "\u987a\u624b")):
        features.insert(0, ("\u4fbf\u643a\u4f7f\u7528", "\u65e5\u5e38\u573a\u666f"))
    return _dedupe_feature_pairs(features, product)


def _default_material_features(product: str) -> List[tuple[str, str]]:
    defaults: Dict[str, List[tuple[str, str]]] = {
        "\u4fdd\u6e29\u676f": [
            ("\u5bc6\u5c01\u9632\u6f0f", "\u676f\u76d6\u7ec6\u8282"),
            ("\u4fdd\u6e29\u4fdd\u51b7", "\u529f\u80fd\u70b9"),
            ("\u676f\u8eab\u6750\u8d28", "\u4ea7\u54c1\u7279\u5199"),
            ("\u4fbf\u643a\u4f7f\u7528", "\u65e5\u5e38\u573a\u666f"),
        ],
        "\u5bb6\u5c45\u7528\u54c1": [
            ("\u6536\u7eb3\u6574\u7406", "\u7a7a\u95f4\u6548\u679c"),
            ("\u8d28\u611f\u5916\u89c2", "\u89c6\u89c9\u91cd\u70b9"),
            ("\u5b9e\u7528\u65e5\u5e38", "\u529f\u80fd\u70b9"),
        ],
        "\u70e4\u996e\u9910\u996e\u98df": [
            ("\u98df\u6750\u4eae\u70b9", "\u98df\u7269\u7279\u5199"),
            ("\u706b\u5019\u4e0a\u7092", "\u5236\u4f5c\u8282\u594f"),
            ("\u9999\u6c14\u51fa\u6765", "\u5473\u89c9\u7ed3\u679c"),
        ],
    }
    return list(defaults.get(product, [
        ("\u7ec6\u8282\u653e\u5927", "\u7279\u5199"),
        ("\u573a\u666f\u8868\u8fbe", "\u5c55\u793a"),
        ("\u8d28\u611f\u7a81\u51fa", "\u89c6\u89c9\u91cd\u70b9"),
    ]))


def _layout_for_material(product: str, index: int) -> str:
    layouts: Dict[str, List[str]] = {
        "\u4fdd\u6e29\u676f": ["left-right", "right-left"],
        "\u5bb6\u5c45\u7528\u54c1": ["bottom-focus", "left-right"],
        "\u70e4\u996e\u9910\u996e\u98df": ["left-right", "bottom-focus"],
    }
    choices = layouts.get(product, ["left-right", "right-left", "bottom-focus"])
    return choices[index % len(choices)]


def _display_beat_label(beat: str, index: int) -> str:
    labels = {
        "HOOK": "\u5f00\u5934",
        "INTRO": "\u8fc7\u6e21",
        "CTA": "\u6536\u5c3e",
    }
    key = str(beat or "").strip().upper()
    if key in labels:
        return labels[key]
    if re.match(r"^POINT\d*$", key):
        return "\u91cd\u70b9"
    return beat or f"\u7ec6\u8282 {index + 1}"
def _theme_for_index(index: int, style: str) -> Dict[str, str]:
    style_text = (style or "").lower()
    if any(word in style_text for word in ("blue", "tech", "cyan", "digital")):
        palettes = [
            {"accent": "#67e8f9", "accent2": "#facc15", "panel": "rgba(8, 19, 34, 0.78)", "light": "#e0f7ff"},
            {"accent": "#38bdf8", "accent2": "#fb7185", "panel": "rgba(10, 16, 30, 0.78)", "light": "#e9f8ff"},
        ]
    elif any(word in style_text for word in ("warm", "orange", "cinematic", "food", "fresh")):
        palettes = [
            {"accent": "#ffcf4d", "accent2": "#ff7a59", "panel": "rgba(16, 18, 24, 0.78)", "light": "#fff5cf"},
            {"accent": "#86efac", "accent2": "#f97316", "panel": "rgba(12, 23, 18, 0.76)", "light": "#efffec"},
        ]
    else:
        palettes = [
            {"accent": "#ffcf4d", "accent2": "#ff7a59", "panel": "rgba(16, 18, 24, 0.78)", "light": "#fff5cf"},
            {"accent": "#7dd3fc", "accent2": "#fde047", "panel": "rgba(9, 21, 29, 0.76)", "light": "#e8fbff"},
            {"accent": "#86efac", "accent2": "#f97316", "panel": "rgba(12, 23, 18, 0.76)", "light": "#efffec"},
        ]
    return palettes[index % len(palettes)]

def _generate_and_render_material_clip(
    spec: Dict[str, Any],
    design: Dict[str, Any],
    render_index: int,
    work_dir: Path,
    width: int,
    height: int,
    style: str,
    quality: str,
) -> Dict[str, Any]:
    beat = str(spec.get("beat") or f"CLIP {render_index + 1}")
    comp_name = f"material_{render_index:03d}_{_safe_filename(beat)}"
    comp_dir = work_dir / comp_name
    comp_dir.mkdir(parents=True, exist_ok=True)

    source_path = str(spec["path"])
    staged_video = comp_dir / "source.mp4"
    preprocess_log_path = comp_dir / "preprocess.log"

    # 渲染前先把原始素材预处理到目标画布和裁剪时长。
    # HyperFrames 只负责叠加 HTML 动画和信息卡，音频和字幕保持独立轨道。
    duration = max(0.1, float(spec.get("duration") or 0.0))

    comp_path = comp_dir / "index.html"
    output_path = comp_dir / f"{comp_name}.mp4"
    overlay_path = comp_dir / f"{comp_name}-overlay.webm"
    render_log_path = comp_dir / "render.log"
    composite_log_path = comp_dir / "composite.log"
    cache_key = _material_cache_key(spec=spec, design=design, width=width, height=height, style=style, quality=quality)
    cached_path = _cache_video_path(cache_key)

    if _restore_cached_material(cached_path, output_path, comp_path, render_log_path):
        logger.info("Reused cached HyperFrames material clip: %s", output_path.name)
        return _material_result(
            rendered=output_path,
            overlay_path=None,
            comp_path=comp_path,
            render_log_path=render_log_path,
            composite_log_path=composite_log_path,
            preprocess_log_path=preprocess_log_path,
            beat=beat,
            spec=spec,
            duration=duration,
            source_path=source_path,
            base_video_path=staged_video,
            design=design,
            cache_key=cache_key,
            cache_hit=True,
            overlay_rendered=False,
            fallback_used=False,
        )

    preencoded = _preencode_source_clip(
        source=source_path,
        output_path=staged_video,
        source_start=float(spec.get("source_start") or 0.0),
        duration=duration,
        width=width,
        height=height,
        log_path=preprocess_log_path,
    )

    if not preencoded:
        return {
            "overlay_path": "",
            "optimized_video_path": "",
            "composition_path": str(comp_path),
            "render_log_path": str(render_log_path),
            "composite_log_path": str(composite_log_path),
            "preprocess_log_path": str(preprocess_log_path),
            "beat": beat,
            "clip_index": int(spec.get("index", render_index) or render_index),
            "timestamp": float(spec.get("timestamp") or 0.0),
            "duration": duration,
            "start_us": int(spec.get("start_us") or 0),
            "end_us": int(spec.get("end_us") or 0),
            "duration_us": int(spec.get("duration_us") or 0),
            "source_path": source_path,
            "base_video_path": "",
            "rendered": False,
            "overlay_rendered": False,
            "fallback_used": False,
            "render_error": f"FFmpeg preprocessing failed. See {preprocess_log_path}",
            "added_to_draft": False,
            "cache_key": cache_key,
            "cache_hit": False,
        }

    html = _build_material_composition_html(
        video_src=preencoded.name,
        design=design,
        width=width,
        height=height,
        duration=duration,
        clip_index=render_index,
    )
    comp_path.write_text(html, encoding="utf-8")

    render_timeout = max(120, min(900, int(duration * 10) + 90))
    rendered_overlay = _render_composition(
        comp_path=comp_path,
        output_path=overlay_path,
        log_path=render_log_path,
        width=width,
        height=height,
        quality=quality,
        timeout_seconds=render_timeout,
        output_format="webm",
    )

    fallback_used = False
    render_error: Optional[str] = None
    rendered: Optional[Path] = None

    if rendered_overlay:
        rendered = _composite_base_and_overlay(
            base_path=preencoded,
            overlay_path=rendered_overlay,
            output_path=output_path,
            duration=duration,
            width=width,
            height=height,
            log_path=composite_log_path,
        )
        if not rendered:
            fallback_used = True
            render_error = f"FFmpeg composite failed. See {composite_log_path}; using preencoded source video fallback."
            rendered = _copy_base_video_fallback(
                base_path=preencoded,
                output_path=output_path,
                log_path=composite_log_path,
                reason=render_error,
            )
    else:
        fallback_used = True
        render_error = f"HyperFrames overlay render failed. See {render_log_path}; using preencoded source video fallback."
        rendered = _copy_base_video_fallback(
            base_path=preencoded,
            output_path=output_path,
            log_path=composite_log_path,
            reason=render_error,
        )

    if rendered and rendered_overlay and not fallback_used:
        _store_cached_material(rendered, cached_path)

    return _material_result(
        rendered=rendered,
        overlay_path=rendered_overlay,
        comp_path=comp_path,
        render_log_path=render_log_path,
        composite_log_path=composite_log_path,
        preprocess_log_path=preprocess_log_path,
        beat=beat,
        spec=spec,
        duration=duration,
        source_path=source_path,
        base_video_path=preencoded,
        design=design,
        cache_key=cache_key,
        cache_hit=False,
        overlay_rendered=bool(rendered_overlay),
        fallback_used=fallback_used,
        render_error=render_error,
    )


def _material_result(
    rendered: Optional[Path],
    overlay_path: Optional[Path],
    comp_path: Path,
    render_log_path: Path,
    composite_log_path: Path,
    preprocess_log_path: Path,
    beat: str,
    spec: Dict[str, Any],
    duration: float,
    source_path: str,
    base_video_path: Path,
    design: Dict[str, Any],
    cache_key: str,
    cache_hit: bool,
    overlay_rendered: bool,
    fallback_used: bool,
    render_error: Optional[str] = None,
) -> Dict[str, Any]:
    return {
        "overlay_path": str(overlay_path) if overlay_path else "",
        "optimized_video_path": str(rendered) if rendered else "",
        "composition_path": str(comp_path),
        "render_log_path": str(render_log_path),
        "composite_log_path": str(composite_log_path),
        "preprocess_log_path": str(preprocess_log_path),
        "beat": beat,
        "clip_index": int(spec.get("index", spec.get("clip_index", 0)) or 0),
        "timestamp": float(spec.get("timestamp") or 0.0),
        "duration": duration,
        "start_us": int(spec.get("start_us") or 0),
        "end_us": int(spec.get("end_us") or 0),
        "duration_us": int(spec.get("duration_us") or round(duration * 1_000_000)),
        "source_path": source_path,
        "base_video_path": str(base_video_path) if base_video_path else "",
        "rendered": bool(rendered),
        "overlay_rendered": bool(overlay_rendered),
        "fallback_used": bool(fallback_used),
        "render_error": render_error if render_error else (None if rendered else f"HyperFrames render failed. See {render_log_path}"),
        "added_to_draft": False,
        "design": design,
        "cache_key": cache_key,
        "cache_hit": cache_hit,
    }


def _preencode_source_clip(
    source: str,
    output_path: Path,
    source_start: float,
    duration: float,
    width: int,
    height: int,
    log_path: Path,
) -> Optional[Path]:
    """Trim and normalize one source clip for browser-based rendering."""
    env = _hyperframes_env()
    ffmpeg = env.get(FFMPEG_ENV) or shutil.which("ffmpeg.exe") or shutil.which("ffmpeg")
    if not ffmpeg:
        _write_render_log(log_path, "FFmpeg not found. Cannot prepare source video for HyperFrames.")
        return None

    source_path = Path(source)
    canvas_w = max(2, int(width) // 2 * 2)
    canvas_h = max(2, int(height) // 2 * 2)
    stream_info = _probe_video_stream_info(source_path)
    if _can_use_source_without_preencode(
        source_path=source_path,
        source_start=source_start,
        duration=duration,
        width=canvas_w,
        height=canvas_h,
        stream_info=stream_info,
    ):
        try:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_path, output_path)
            _write_render_log(
                log_path,
                (
                    "Skipped FFmpeg preprocessing: source already matches HyperFrames canvas.\n"
                    f"Source: {source_path}\n"
                    f"Copied to: {output_path.resolve()}\n"
                    f"Stream info: {json.dumps(stream_info, ensure_ascii=False, sort_keys=True)}"
                ),
            )
            logger.info("Skipped HyperFrames FFmpeg preprocessing for compatible source: %s", source_path.name)
            return output_path
        except OSError as exc:
            logger.warning("Failed to copy compatible HyperFrames source %s: %s", source_path, exc)

    preencode_cache_key = _preencode_cache_key(
        source=source,
        source_start=source_start,
        duration=duration,
        width=canvas_w,
        height=canvas_h,
    )
    cached_preencode = _preencode_cache_path(preencode_cache_key)
    if _restore_cached_preencode(cached_preencode, output_path, log_path):
        logger.info("Reused cached HyperFrames preencoded source: %s", output_path.name)
        return output_path

    vf = (
        f"scale={canvas_w}:{canvas_h}:force_original_aspect_ratio=decrease,"
        f"pad={canvas_w}:{canvas_h}:(ow-iw)/2:(oh-ih)/2:color=black,"
        "setsar=1,fps=30"
    )
    cmd = [
        str(ffmpeg),
        "-y",
        "-hide_banner",
        "-loglevel",
        "warning",
    ]
    if source_start > 0:
        cmd.extend(["-ss", f"{source_start:.6f}"])
    cmd.extend(
        [
            "-i",
            source,
            "-t",
            f"{max(0.1, duration):.6f}",
            "-vf",
            vf,
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "slow",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            "-g",
            "30",
            "-keyint_min",
            "30",
            str(output_path.resolve()),
        ]
    )

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(120, min(1800, int(duration * 20) + 120)),
            env=env,
        )
        _write_render_log(
            log_path,
            f"Command: {' '.join(cmd)}\n\nSTDOUT:\n{result.stdout or ''}\n\nSTDERR:\n{result.stderr or ''}",
        )
        if result.returncode != 0:
            logger.warning("FFmpeg preprocessing failed for %s: %s", source, (result.stderr or result.stdout or "")[:500])
            return None
        if output_path.exists() and output_path.stat().st_size > 0:
            _store_cached_preencode(output_path, cached_preencode)
            return output_path
    except subprocess.TimeoutExpired:
        _write_render_log(log_path, f"FFmpeg preprocessing timed out after {duration:.2f}s source duration.")
    except Exception as exc:
        _write_render_log(log_path, f"FFmpeg preprocessing error: {exc}\n\nTRACEBACK:\n{traceback.format_exc()}")
    return None


def _composite_base_and_overlay(
    base_path: Path,
    overlay_path: Path,
    output_path: Path,
    duration: float,
    width: int,
    height: int,
    log_path: Path,
) -> Optional[Path]:
    """Composite a prepared source clip with a transparent HyperFrames overlay."""
    env = _hyperframes_env()
    ffmpeg = env.get(FFMPEG_ENV) or shutil.which("ffmpeg.exe") or shutil.which("ffmpeg")
    if not ffmpeg:
        _write_render_log(log_path, "FFmpeg not found. Cannot composite HyperFrames overlay with source video.")
        return None
    if not base_path.is_file() or base_path.stat().st_size <= 0:
        _write_render_log(log_path, f"Base video is missing or empty: {base_path}")
        return None
    if not overlay_path.is_file() or overlay_path.stat().st_size <= 0:
        _write_render_log(log_path, f"Overlay video is missing or empty: {overlay_path}")
        return None

    canvas_w = max(2, int(width) // 2 * 2)
    canvas_h = max(2, int(height) // 2 * 2)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    filter_complex = (
        f"[0:v]scale={canvas_w}:{canvas_h}:force_original_aspect_ratio=decrease,"
        f"pad={canvas_w}:{canvas_h}:(ow-iw)/2:(oh-ih)/2:color=black,"
        "setsar=1,fps=30,eq=contrast=1.04:saturation=1.07[base];"
        f"[1:v]scale={canvas_w}:{canvas_h}:flags=bicubic,format=rgba[overlay];"
        "[base][overlay]overlay=0:0:format=auto:eof_action=pass,format=yuv420p[v]"
    )
    cmd = [
        str(ffmpeg),
        "-y",
        "-hide_banner",
        "-loglevel",
        "warning",
        "-i",
        str(base_path.resolve()),
        "-c:v",
        "libvpx-vp9",
        "-i",
        str(overlay_path.resolve()),
        "-t",
        f"{max(0.1, float(duration or 0.0)):.6f}",
        "-filter_complex",
        filter_complex,
        "-map",
        "[v]",
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        "-g",
        "30",
        "-keyint_min",
        "30",
        str(output_path.resolve()),
    ]

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(90, min(1200, int(float(duration or 0.0) * 16) + 90)),
            env=env,
        )
        _write_render_log(
            log_path,
            f"Command: {' '.join(cmd)}\n\nSTDOUT:\n{result.stdout or ''}\n\nSTDERR:\n{result.stderr or ''}",
        )
        if result.returncode != 0:
            logger.warning("FFmpeg composite failed for %s: %s", overlay_path, (result.stderr or result.stdout or "")[:500])
            return None
        if output_path.exists() and output_path.stat().st_size > 0:
            logger.info("Composited HyperFrames material clip: %s (%d KB)", output_path.name, output_path.stat().st_size // 1024)
            return output_path
    except subprocess.TimeoutExpired:
        _write_render_log(log_path, f"FFmpeg composite timed out after {duration:.2f}s source duration.")
    except Exception as exc:
        _write_render_log(log_path, f"FFmpeg composite error: {exc}\n\nTRACEBACK:\n{traceback.format_exc()}")
    return None


def _copy_base_video_fallback(base_path: Path, output_path: Path, log_path: Path, reason: str) -> Optional[Path]:
    """Keep the visual timeline complete when animation rendering or compositing fails."""
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if output_path.exists():
            output_path.unlink()
        shutil.copy2(base_path, output_path)
        _write_render_log(
            log_path,
            (
                f"{reason}\n"
                f"Fallback copied preencoded source video to final output.\n"
                f"Source: {base_path.resolve()}\n"
                f"Output: {output_path.resolve()}\n"
            ),
        )
        logger.warning("Using source-video fallback for HyperFrames material clip: %s", output_path.name)
        return output_path if output_path.exists() and output_path.stat().st_size > 0 else None
    except OSError as exc:
        _write_render_log(log_path, f"{reason}\nFallback copy failed: {exc}\n\nTRACEBACK:\n{traceback.format_exc()}")
        return None


def _probe_video_stream_info(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        return {}
    env = _hyperframes_env()
    ffprobe = env.get(FFPROBE_ENV) or shutil.which("ffprobe.exe") or shutil.which("ffprobe")
    if not ffprobe:
        return {}
    try:
        result = subprocess.run(
            [
                str(ffprobe),
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=codec_name,width,height,pix_fmt,r_frame_rate,avg_frame_rate",
                "-show_entries",
                "format=duration,format_name",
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
            env=env,
        )
        if result.returncode != 0 or not result.stdout:
            return {}
        data = json.loads(result.stdout)
        stream = ((data.get("streams") or [{}])[0] or {}) if isinstance(data, dict) else {}
        fmt = (data.get("format") or {}) if isinstance(data, dict) else {}
        return {
            "codec_name": str(stream.get("codec_name") or "").lower(),
            "width": int(stream.get("width") or 0),
            "height": int(stream.get("height") or 0),
            "pix_fmt": str(stream.get("pix_fmt") or "").lower(),
            "fps": _parse_fps(stream.get("avg_frame_rate") or stream.get("r_frame_rate")),
            "duration": float(fmt.get("duration") or 0),
            "format_name": str(fmt.get("format_name") or "").lower(),
        }
    except Exception as exc:
        logger.warning("ffprobe stream check failed for %s: %s", path, exc)
        return {}


def _parse_fps(value: Any) -> float:
    text = str(value or "").strip()
    if not text or text == "0/0":
        return 0.0
    try:
        if "/" in text:
            numerator, denominator = text.split("/", 1)
            den = float(denominator or 0)
            return float(numerator) / den if den else 0.0
        return float(text)
    except (TypeError, ValueError, ZeroDivisionError):
        return 0.0


def _can_use_source_without_preencode(
    source_path: Path,
    source_start: float,
    duration: float,
    width: int,
    height: int,
    stream_info: Dict[str, Any],
) -> bool:
    if not source_path.is_file() or source_path.suffix.lower() not in {".mp4", ".m4v"}:
        return False
    if abs(float(source_start or 0.0)) > 0.01:
        return False
    source_duration = float(stream_info.get("duration") or 0.0)
    if source_duration <= 0 or abs(source_duration - float(duration or 0.0)) > 0.25:
        return False
    fps = float(stream_info.get("fps") or 0.0)
    return (
        int(stream_info.get("width") or 0) == int(width)
        and int(stream_info.get("height") or 0) == int(height)
        and str(stream_info.get("codec_name") or "").lower() in {"h264", "avc1"}
        and str(stream_info.get("pix_fmt") or "").lower() in {"yuv420p", "yuvj420p"}
        and 29.0 <= fps <= 31.0
    )


def _preencode_cache_key(source: str, source_start: float, duration: float, width: int, height: int) -> str:
    source_meta: Dict[str, Any] = {"url": source} if source.startswith(("http://", "https://")) else {}
    if source and not source.startswith(("http://", "https://")):
        path = Path(source)
        try:
            stat = path.stat()
            source_meta.update(
                {
                    "name": path.name,
                    "size": stat.st_size,
                    "fingerprint": _file_content_fingerprint(path, stat.st_size),
                }
            )
        except OSError:
            source_meta.update({"missing": True, "path": source})
    payload = {
        "version": 1,
        "source": source_meta,
        "source_start": round(float(source_start or 0.0), 6),
        "duration": round(float(duration or 0.0), 6),
        "width": int(width),
        "height": int(height),
        "fps": 30,
        "codec": "libx264",
        "preset": "slow",
        "crf": 18,
        "pix_fmt": "yuv420p",
        "fit": "contain-pad-black",
    }
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _preencode_cache_path(cache_key: str) -> Path:
    return PREENCODE_CACHE_DIR / cache_key[:2] / f"{cache_key}.mp4"


def _restore_cached_preencode(cached_path: Path, output_path: Path, log_path: Path) -> bool:
    if not cached_path.is_file() or cached_path.stat().st_size <= 0:
        return False
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(cached_path, output_path)
        _write_render_log(log_path, f"Preencode cache hit: {cached_path}\nCopied to: {output_path.resolve()}\n")
        return output_path.is_file() and output_path.stat().st_size > 0
    except OSError as exc:
        logger.warning("Failed to restore HyperFrames preencode cache %s: %s", cached_path, exc)
        return False


def _store_cached_preencode(output_path: Path, cached_path: Path) -> None:
    try:
        cached_path.parent.mkdir(parents=True, exist_ok=True)
        if not cached_path.exists() or cached_path.stat().st_size != output_path.stat().st_size:
            temp_path = cached_path.with_suffix(".tmp")
            shutil.copy2(output_path, temp_path)
            os.replace(temp_path, cached_path)
        logger.info("Stored HyperFrames preencode cache: %s", cached_path)
    except OSError as exc:
        logger.warning("Failed to store HyperFrames preencode cache %s: %s", cached_path, exc)


def _material_cache_key(
    spec: Dict[str, Any],
    design: Dict[str, Any],
    width: int,
    height: int,
    style: str,
    quality: str,
) -> str:
    source = str(spec.get("path") or "")
    source_meta: Dict[str, Any] = {"url": source} if source.startswith(("http://", "https://")) else {}
    if source and not source.startswith(("http://", "https://")):
        try:
            stat = Path(source).stat()
            source_meta.update(
                {
                    "name": Path(source).name,
                    "size": stat.st_size,
                    "fingerprint": _file_content_fingerprint(Path(source), stat.st_size),
                }
            )
        except OSError:
            source_meta.update({"missing": True})

    payload = {
        "version": 16,
        "source": source_meta,
        "source_start_us": int(spec.get("source_start_us") or 0),
        "source_end_us": int(spec.get("source_end_us") or 0),
        "duration_us": int(spec.get("duration_us") or 0),
        "width": int(width),
        "height": int(height),
        "fps": 30,
        "style": style,
        "quality": quality,
        "design": design,
        "preencode": {
            "codec": "libx264",
            "crf": 18,
            "preset": "slow",
            "pix_fmt": "yuv420p",
            "fit": "contain-pad-black",
            "cache": True,
            "skip_if_source_matches_canvas": True,
        },
        "render": {"pipeline": "separate-transparent-overlay-v1", "overlay_format": "webm", "final_format": "mp4"},
    }
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _file_content_fingerprint(path: Path, size: int) -> str:
    """Build a stable fingerprint across temp copies without hashing huge files fully."""
    digest = hashlib.sha256()
    digest.update(str(size).encode("ascii", errors="ignore"))
    try:
        with path.open("rb") as handle:
            head = handle.read(4 * 1024 * 1024)
            digest.update(head)
            if size > 4 * 1024 * 1024:
                handle.seek(max(0, size - 4 * 1024 * 1024))
                digest.update(handle.read(4 * 1024 * 1024))
    except OSError:
        digest.update(str(path).encode("utf-8", errors="ignore"))
    return digest.hexdigest()


def _cache_video_path(cache_key: str) -> Path:
    return RENDER_CACHE_DIR / cache_key[:2] / f"{cache_key}.mp4"


def _restore_cached_material(cached_path: Path, output_path: Path, comp_path: Path, log_path: Path) -> bool:
    if not cached_path.is_file() or cached_path.stat().st_size <= 0:
        return False
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(cached_path, output_path)
        comp_path.write_text(
            "<!DOCTYPE html><html><body>Reused cached HyperFrames material.</body></html>",
            encoding="utf-8",
        )
        _write_render_log(log_path, f"Cache hit: {cached_path}\nCopied to: {output_path}\n")
        return True
    except OSError as exc:
        logger.warning("Failed to restore HyperFrames render cache %s: %s", cached_path, exc)
        return False


def _store_cached_material(rendered_path: Path, cached_path: Path) -> None:
    try:
        cached_path.parent.mkdir(parents=True, exist_ok=True)
        if not cached_path.exists() or cached_path.stat().st_size != rendered_path.stat().st_size:
            temp_path = cached_path.with_suffix(".tmp")
            shutil.copy2(rendered_path, temp_path)
            os.replace(temp_path, cached_path)
        logger.info("Stored HyperFrames material render cache: %s", cached_path)
    except OSError as exc:
        logger.warning("Failed to store HyperFrames render cache %s: %s", cached_path, exc)


def _build_material_composition_html(
    video_src: str,
    design: Dict[str, Any],
    width: int,
    height: int,
    duration: float,
    clip_index: int,
) -> str:
    """Build a transparent full-frame HTML animation overlay for one source clip."""
    _ = video_src
    theme = design.get("theme") or {}
    accent = escape(str(theme.get("accent") or "#ffcf4d"), quote=True)
    total_duration = max(0.1, float(duration))
    layout = _normalize_material_layout(str(design.get("layout") or ""), clip_index)
    if layout == "right-left":
        side_left = int(width * 0.707)
        side_top = int(height * 0.15)
        metric_right = int(width * 0.705)
        metric_top = int(height * 0.25)
        step_enter_x = 34
        metric_enter_x = -34
    elif layout == "bottom-focus":
        side_left = int(width * 0.055)
        side_top = int(height * 0.57)
        metric_right = int(width * 0.055)
        metric_top = int(height * 0.12)
        step_enter_x = -22
        metric_enter_x = 28
    else:
        side_left = int(width * 0.038)
        side_top = int(height * 0.15)
        metric_right = int(width * 0.04)
        metric_top = int(height * 0.25)
        step_enter_x = -34
        metric_enter_x = 34
    steps = _sanitize_design_items(list(design.get("steps") or []), "steps", MAX_INFO_STEPS)
    metrics = _sanitize_design_items(list(design.get("metrics") or []), "metrics", MAX_INFO_METRICS)
    show_info_cards = bool(design.get("show_info_cards", True))
    focus_candidates = [str(item).strip() for item in list(design.get("focus_candidates") or []) if str(item or "").strip()]
    card_focus = str(design.get("card_focus") or "").strip()
    if show_info_cards:
        focus_step_fill = _sanitize_design_items(
            [{"label": "\u91cd\u70b9", "title": item} for item in ([card_focus] + focus_candidates) if item],
            "steps",
            MAX_INFO_STEPS,
            exclude={str(item.get("title") or "") for item in steps},
        )
        for item in focus_step_fill:
            if len(steps) >= MAX_INFO_STEPS:
                break
            steps.append(item)
        focus_metric_fill = _sanitize_design_items(
            [{"value": item, "label": _compact_text(card_focus or "\u5185\u5bb9\u91cd\u70b9", 10)} for item in focus_candidates if item],
            "metrics",
            MAX_INFO_METRICS,
            exclude={str(item.get("title") or "") for item in steps} | {str(item.get("value") or "") for item in metrics},
        )
        for item in focus_metric_fill:
            if len(metrics) >= MAX_INFO_METRICS:
                break
            metrics.append(item)
    else:
        steps = []
        metrics = []
    step_html = "\n    ".join(
        (
            f'<div class="step-card" id="step{index}">'
            f'<div class="step-label">{escape(str(item["label"]), quote=False)}</div>'
            f'<div class="step-title">{escape(str(item["title"]), quote=False)}</div>'
            f'</div>'
        )
        for index, item in enumerate(steps[:MAX_INFO_STEPS])
    )
    metric_html = "\n    ".join(
        (
            f'<div class="metric" id="metric{index + 1}">'
            f'<strong>{escape(str(item["value"]), quote=False)}</strong>'
            f'<span>{escape(str(item["label"]), quote=False)}</span>'
            f'</div>'
        )
        for index, item in enumerate(metrics[:MAX_INFO_METRICS])
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width={width}, height={height}, initial-scale=1.0" />
<style>
  * {{ box-sizing: border-box; }}
  html, body {{
    width: {width}px;
    height: {height}px;
    margin: 0;
    background: transparent;
    overflow: hidden;
    font-family: Inter, Montserrat, Arial, "Microsoft YaHei", sans-serif;
  }}
  #stage {{
    position: relative;
    width: {width}px;
    height: {height}px;
    overflow: hidden;
    background: transparent;
  }}
  .vignette, .edge-light {{
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
  }}
  .vignette {{
    background:
      radial-gradient(circle at 50% 34%, rgba(255, 255, 255, 0.08), transparent 28%),
      linear-gradient(180deg, rgba(0,0,0,0.42), transparent 22%, transparent 68%, rgba(0,0,0,0.48));
    opacity: 0;
  }}
  .edge-light {{
    border: {max(2, int(width * 0.006))}px solid {accent};
    opacity: 0;
    transform: scale(1.08);
    box-shadow: inset 0 0 {int(width * 0.07)}px rgba(255, 255, 255, 0.08);
  }}
  .side-stack {{
    position: absolute;
    left: {side_left}px;
    top: {side_top}px;
    width: {int(width * 0.255)}px;
  }}
  .step-card {{
    min-height: {int(height * 0.064)}px;
    margin-bottom: {int(height * 0.012)}px;
    padding: {int(height * 0.012)}px {int(width * 0.024)}px;
    border-radius: {int(width * 0.020)}px;
    color: #fff;
    background: rgba(10, 13, 18, 0.66);
    border: 1px solid rgba(255, 255, 255, 0.22);
    box-shadow: 0 {int(height * 0.014)}px {int(width * 0.05)}px rgba(0, 0, 0, 0.28);
    opacity: 0;
    transform: translateX(-34px);
  }}
  .step-label {{
    color: {accent};
    font-size: {max(12, int(width * 0.017))}px;
    font-weight: 900;
  }}
  .step-title {{
    margin-top: 5px;
    font-size: {max(18, int(width * 0.031))}px;
    font-weight: 900;
    line-height: 1.1;
  }}
  .right-callout {{
    position: absolute;
    right: {metric_right}px;
    top: {metric_top}px;
    width: {int(width * 0.255)}px;
    display: grid;
    gap: {int(height * 0.011)}px;
  }}
  .metric {{
    min-height: {int(height * 0.056)}px;
    padding: {int(height * 0.010)}px {int(width * 0.020)}px;
    border-radius: {int(width * 0.018)}px;
    background: rgba(255, 255, 255, 0.88);
    color: #171717;
    box-shadow: 0 {int(height * 0.016)}px {int(width * 0.05)}px rgba(0, 0, 0, 0.26);
    opacity: 0;
    transform: translateX(34px);
  }}
  .metric strong {{
    display: block;
    font-size: {max(17, int(width * 0.027))}px;
    line-height: 1.08;
  }}
  .metric span {{
    display: block;
    margin-top: 5px;
    color: #564300;
    font-size: {max(12, int(width * 0.017))}px;
    font-weight: 800;
  }}
</style>
</head>
<body>
<div id="stage" data-composition-id="optimized-material-{clip_index}" data-start="0" data-duration="{total_duration:.3f}" data-width="{width}" data-height="{height}">
  <div class="vignette" id="vignette"></div>
  <div class="edge-light" id="edgeLight"></div>
  <div class="side-stack">
    {step_html}
  </div>
  <div class="right-callout">
    {metric_html}
  </div>
</div>
<script>
  const duration = {total_duration:.6f};
  const stepEnterX = {step_enter_x};
  const metricEnterX = {metric_enter_x};
  const ids = ["vignette","edgeLight","step0","step1","step2","metric1","metric2"];
  const el = Object.fromEntries(ids.map((id) => [id, document.getElementById(id)]));
  function clamp(v, min = 0, max = 1) {{ return Math.min(max, Math.max(min, v)); }}
  function out(t) {{ t = clamp(t); return 1 - Math.pow(1 - t, 3); }}
  function gate(time, start, end, fade = 0.35) {{
    return Math.min(clamp((time - start) / fade), clamp((end - time) / fade));
  }}
  function reset() {{
    // Only reset if cards should be hidden, keep them visible if show_info_cards is true
    const shouldShow = {str(show_info_cards).lower()};
    ["step0","step1","step2","metric1","metric2","edgeLight"].forEach((id) => {{
      if (el[id]) {{
        if (shouldShow) {{
          // Keep visible for info cards
          el[id].style.opacity = el[id].style.opacity || "1";
        }} else {{
          el[id].style.opacity = "0";
        }}
      }}
    }});
  }}
  function move(node, opacity, x, y, scale) {{
    if (!node) return;
    node.style.opacity = String(clamp(opacity));
    node.style.transform = `translate(${{x}}px, ${{y}}px) scale(${{scale}})`;
  }}
  function seek(time) {{
    reset();
    const t = clamp(time, 0, duration);
    const exitFade = Math.min(0.45, Math.max(0.22, duration * 0.12));
    const visibleUntil = Math.max(0.08, duration - 0.08);
    const entranceDuration = Math.min(0.52, Math.max(0.28, duration * 0.10));
    const sequenceStart = Math.min(0.18, duration * 0.06);
    const revealCompleteAt = Math.min(
      Math.max(sequenceStart + entranceDuration, duration * 0.30),
      Math.max(sequenceStart + entranceDuration, visibleUntil - exitFade * 0.35)
    );
    const sequenceSpan = Math.max(0, revealCompleteAt - sequenceStart - entranceDuration);
    el.vignette.style.opacity = "0.76";
    el.edgeLight.style.opacity = String(gate(t, 0.2, Math.min(duration, 1.8), 0.25) * 0.7);
    el.edgeLight.style.transform = `scale(${{1.08 - out((t - 0.2) / 1.1) * 0.08}})`;

    const cards = [
      ["step0", stepEnterX],
      ["metric1", metricEnterX],
      ["step1", stepEnterX],
      ["metric2", metricEnterX],
      ["step2", stepEnterX],
    ].filter(([id]) => el[id]);
    cards.forEach(([id, enterX], index) => {{
      const spacing = cards.length > 1 ? sequenceSpan / Math.max(1, cards.length - 1) : 0;
      const start = cards.length > 1 ? sequenceStart + index * spacing : Math.max(0, revealCompleteAt - entranceDuration);
      const p = out((t - start) / entranceDuration);
      move(el[id], gate(t, start, visibleUntil, exitFade), (1 - p) * enterX, 0, 0.98 + p * 0.02);
    }});
  }}
  window.__timelines = window.__timelines || {{}};
  window.__timelines["optimized-material-{clip_index}"] = {{ duration: () => duration, pause: () => {{}}, seek }};
  window.__hf = {{ duration, seek }};
  seek(0);
</script>
</body>
</html>"""


def _add_optimized_videos_to_draft(
    draft_url: str,
    draft_id: str,
    optimized_videos: List[Dict[str, Any]],
    plan: Dict[str, Any],
) -> int:
    ready_items = [
        item
        for item in optimized_videos
        if item.get("optimized_video_path") and os.path.isfile(str(item["optimized_video_path"]))
    ]
    if not ready_items:
        return 0

    draft_video_dir = Path(config.DRAFT_DIR) / draft_id / "assets" / "videos"
    draft_video_dir.mkdir(parents=True, exist_ok=True)

    # 从 plan 中读取原始片段元数据，用于保留转场和动画配置。
    original_clips = plan.get("clips", [])
    logger.info(f"Building HyperFrames video infos with original clip metadata (clips count: {len(original_clips)})")

    video_infos: List[Dict[str, Any]] = []
    for index, item in enumerate(ready_items):
        source_path = Path(str(item["optimized_video_path"]))
        target_path = draft_video_dir / f"hf-optimized-{index + 1:03d}-{source_path.name}"
        if not target_path.exists() or target_path.stat().st_size != source_path.stat().st_size:
            shutil.copy2(source_path, target_path)

        start_us = int(item.get("start_us") or round(float(item.get("timestamp", 0.0)) * 1_000_000))
        duration_us = int(item.get("duration_us") or round(float(item.get("duration", 0.0)) * 1_000_000))
        end_us = int(item.get("end_us") or (start_us + duration_us))
        duration_us = max(1, end_us - start_us)

        # 保留原始片段上的转场配置，以免 HyperFrames 视频导入后丢失节奏。
        try:
            original_index = int(item.get("clip_index", index) or index)
        except (TypeError, ValueError):
            original_index = index
        original_clip = original_clips[original_index] if 0 <= original_index < len(original_clips) else {}
        transition = original_clip.get("transition") if "transition" in original_clip else plan.get("video_transition")
        transition_duration = original_clip.get("transition_duration", plan.get("transition_duration", 300000))

        video_info = {
            "video_url": str(target_path),
            "local_video_path": str(target_path),
            "start": start_us,
            "end": end_us,
            "duration": duration_us,
            "original_start": start_us,
            "original_end": end_us,
            "source_start": 0,
            "source_end": duration_us,
            "volume": 0.0,
            "transition": transition,
            "transition_duration": transition_duration,
            # 保留剪映动画字段；如果用户清空动画，这里会继续传递空值。
            "in_animation": original_clip.get("in_animation"),
            "out_animation": original_clip.get("out_animation"),
            "loop_animation": original_clip.get("loop_animation"),
            "in_animation_duration": original_clip.get("in_animation_duration"),
            "out_animation_duration": original_clip.get("out_animation_duration"),
            "loop_animation_duration": original_clip.get("loop_animation_duration"),
        }

        if transition:
            logger.info(f"HyperFrames video {index}: preserving transition '{transition}' with duration {transition_duration}us")

        video_infos.append(video_info)

    # 添加 HyperFrames 主轨视频前，移除原始视频轨道。
    # 这样剪映草稿只保留渲染后的 HF MP4 作为主轨画面。
    script = DRAFT_CACHE.get(draft_id)
    if script:
        imported_video_count = sum(
            1
            for track in getattr(script, "imported_tracks", [])
            if getattr(track, "track_type", None) == draft.TrackType.video
        )
        if imported_video_count:
            script.imported_tracks = [
                track
                for track in script.imported_tracks
                if getattr(track, "track_type", None) != draft.TrackType.video
            ]
            logger.info(
                "Removed %d imported template video track(s) before adding HyperFrames videos",
                imported_video_count,
            )
        original_video_tracks = [
            name for name, track in list(script.tracks.items())
            if track.track_type == draft.TrackType.video
        ]
        for track_name in original_video_tracks:
            del script.tracks[track_name]
            logger.info(f"Removed original video track '{track_name}' before adding HyperFrames videos")

    try:
        _, optimized_track_id, _, _, _ = _add_videos_internal(
            draft_url=draft_url,
            video_infos=json.dumps(video_infos, ensure_ascii=False),
            scene_timelines=None,
            prepared_videos=video_infos,
        )
    except Exception as exc:
        logger.warning("Failed to add optimized HyperFrames videos to draft: %s", exc)
        for item in ready_items:
            item["added_to_draft"] = False
            item["add_error"] = str(exc)
        return 0

    for item in ready_items:
        item["added_to_draft"] = True

    # 确保优化后的视频轨道命名为 main_track。
    _rename_optimized_track_to_main(draft_id, optimized_track_id)
    _promote_text_tracks_to_top(draft_id)
    logger.info("Added %d optimized HyperFrames material clips to draft %s", len(video_infos), draft_id)
    return len(video_infos)


def _rename_optimized_track_to_main(draft_id: str, optimized_track_id: str) -> None:
    """Rename the optimized track to main_track."""
    script = DRAFT_CACHE.get(draft_id)
    if not script or not optimized_track_id:
        return

    # 查找刚导入的 HyperFrames 视频轨道。
    optimized_track = None
    optimized_track_name = None
    for name, track in script.tracks.items():
        if track.track_id == optimized_track_id:
            optimized_track = track
            optimized_track_name = name
            break

    if not optimized_track:
        logger.warning(f"Could not find optimized track with ID {optimized_track_id}")
        return

    # 如果导入时轨道名不是 main_track，则重命名为 main_track。
    if optimized_track_name != "main_track":
        del script.tracks[optimized_track_name]
        optimized_track.name = "main_track"
        script.tracks["main_track"] = optimized_track
        logger.info(f"Renamed optimized track from '{optimized_track_name}' to 'main_track'")
        script.save()


def _promote_text_tracks_to_top(draft_id: str) -> None:
    """Keep Jianying subtitle/text tracks above optimized video tracks."""
    script = DRAFT_CACHE.get(draft_id)
    if not script:
        return

    text_tracks = [track for track in script.tracks.values() if track.track_type == draft.TrackType.text]
    if not text_tracks:
        return

    next_index = max(track.render_index for track in script.tracks.values()) + 1
    for track in text_tracks:
        track.render_index = next_index
        next_index += 1
    script.save()
    logger.info("Promoted %d text track(s) above optimized video tracks for draft %s", len(text_tracks), draft_id)


def _load_overlay_specs_from_job(job_id: Optional[str], work_dir: Path) -> List[dict]:
    """Do not derive HyperFrames overlays from subtitle text.

    Subtitles belong to the editable Jianying text track.  Returning no
    fallback specs prevents older jobs from rendering subtitle-like HTML
    overlays when the material-level optimization plan is unavailable.
    """
    if not job_id:
        return []

    ai_mix_dir = Path(config.TEMP_DIR) / "ai_mix_jobs" / job_id
    if not ai_mix_dir.is_dir():
        logger.warning("AI Mix job directory not found: %s", ai_mix_dir)
        return []

    plan_path = ai_mix_dir / "plan.json"
    if not plan_path.exists():
        logger.warning("plan.json not found in %s", ai_mix_dir)
        return []

    logger.info("Skipping subtitle-derived HyperFrames overlay fallback for job %s", job_id)
    return []


def _copy_hyperframes_brief(ai_mix_dir: Path, work_dir: Path) -> None:
    brief_path = ai_mix_dir / "hyperframes-brief.md"
    if brief_path.exists():
        shutil.copy2(brief_path, work_dir / "hyperframes-brief.md")


def _write_style_reference(plan: Dict[str, Any], work_dir: Path) -> None:
    hf_config = plan.get("hyperframes", {})
    if hf_config.get("style"):
        (work_dir / "style.txt").write_text(hf_config["style"], encoding="utf-8")


def _to_us_value(value: Any) -> int:
    """Accept seconds or microseconds and return microseconds."""
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        return 0
    if abs(number) < 10_000:
        return int(round(number * 1_000_000))
    return int(round(number))


def _generate_and_render_one(
    spec: dict,
    index: int,
    work_dir: Path,
    width: int,
    height: int,
    style: str,
    quality: str,
) -> Dict[str, Any]:
    """Generate HTML composition and render one overlay."""
    text = spec.get("text", "")
    beat = spec.get("beat", f"CLIP{index}")
    timestamp = spec.get("timestamp", 0.0)
    duration = spec.get("duration", 3.0)

    # Generate HTML composition
    comp_name = f"overlay_{index:03d}_{_safe_filename(str(beat))}"
    comp_dir = work_dir / comp_name
    comp_dir.mkdir(parents=True, exist_ok=True)
    comp_path = comp_dir / "index.html"

    html = _build_composition_html(
        text=text,
        beat=beat,
        width=width,
        height=height,
        duration=duration,
        style=style,
    )
    comp_path.write_text(html, encoding="utf-8")

    # Render via hyperframes CLI
    output_path = comp_dir / f"{comp_name}.webm"
    render_log_path = comp_dir / "render.log"
    rendered = _render_composition(
        comp_path=comp_path,
        output_path=output_path,
        log_path=render_log_path,
        width=width,
        height=height,
        quality=quality,
    )

    return {
        "overlay_path": str(rendered) if rendered else "",
        "composition_path": str(comp_path),
        "render_log_path": str(render_log_path),
        "beat": beat,
        "timestamp": timestamp,
        "duration": duration,
        "rendered": bool(rendered),
        "render_error": None if rendered else f"HyperFrames render failed. See {render_log_path}",
        "added_to_draft": False,
    }


def _generate_and_render_combined(
    specs: List[dict],
    work_dir: Path,
    width: int,
    height: int,
    style: str,
    quality: str,
) -> Dict[str, Any]:
    """Generate and render one timeline-wide transparent overlay."""
    normalized_specs = _normalize_overlay_specs(specs)
    total_duration = max(
        (item["timestamp"] + item["duration"] for item in normalized_specs),
        default=0.8,
    )
    total_duration = max(total_duration, 0.8)

    comp_name = "all_overlays"
    comp_dir = work_dir / comp_name
    comp_dir.mkdir(parents=True, exist_ok=True)
    comp_path = comp_dir / "index.html"

    html = _build_combined_composition_html(
        specs=normalized_specs,
        width=width,
        height=height,
        duration=total_duration,
        style=style,
    )
    comp_path.write_text(html, encoding="utf-8")

    output_path = comp_dir / f"{comp_name}.webm"
    render_log_path = comp_dir / "render.log"
    render_timeout = max(300, min(1800, int(total_duration * 12) + 120))
    rendered = _render_composition(
        comp_path=comp_path,
        output_path=output_path,
        log_path=render_log_path,
        width=width,
        height=height,
        quality=quality,
        timeout_seconds=render_timeout,
    )

    return {
        "overlay_path": str(rendered) if rendered else "",
        "composition_path": str(comp_path),
        "render_log_path": str(render_log_path),
        "beat": "ALL",
        "timestamp": 0.0,
        "duration": total_duration,
        "rendered": bool(rendered),
        "render_error": None if rendered else f"HyperFrames render failed. See {render_log_path}",
        "added_to_draft": False,
        "overlay_count": len(normalized_specs),
    }


def _normalize_overlay_specs(specs: List[dict]) -> List[Dict[str, Any]]:
    normalized: List[Dict[str, Any]] = []
    for index, spec in enumerate(specs):
        text = str(spec.get("text") or "").strip()
        if not text:
            continue

        timestamp = max(0.0, _to_seconds_value(spec.get("timestamp", spec.get("start", 0))))
        duration = _to_seconds_value(spec.get("duration", 2.0))
        if duration <= 0:
            end_value = spec.get("end")
            if end_value is not None:
                duration = _to_seconds_value(end_value) - timestamp
        duration = max(0.35, duration)

        normalized.append({
            "index": index,
            "beat": str(spec.get("beat") or f"CAPTION-{index + 1}"),
            "timestamp": timestamp,
            "duration": duration,
            "text": text,
        })
    return normalized


def _to_seconds_value(value: Any) -> float:
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    if abs(number) > 10_000:
        return number / 1_000_000
    return number


def _safe_filename(value: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in value.strip())
    cleaned = "-".join(part for part in cleaned.split("-") if part)
    return cleaned[:40] or "caption"


def _build_composition_html(
    text: str,
    beat: str,
    width: int,
    height: int,
    duration: float,
    style: str,
) -> str:
    """Build a deterministic HyperFrames HTML composition for a visual accent overlay."""
    safe_beat = beat.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    total_duration = max(float(duration) + 0.45, 0.8)

    return f"""<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="UTF-8">
<style>
  * {{ margin: 0; padding: 0; box-sizing: border-box; }}
    body {{
    width: {width}px;
    height: {height}px;
    background: transparent;
    overflow: hidden;
    font-family: 'Microsoft YaHei', 'PingFang SC', 'Noto Sans CJK SC', 'SimHei', Arial, sans-serif;
  }}
  .clip {{
    position: absolute;
    top: 0; left: 0;
    width: 100%; height: 100%;
  }}
  .overlay-container {{
    position: absolute;
    left: 7%;
    right: 7%;
    bottom: 12%;
    height: 18%;
  }}
  .beat-label {{
    position: absolute;
    left: 0;
    top: 0;
    display: none !important;
    font-size: 18px;
    font-weight: 600;
    color: #ff8c00;
    text-transform: uppercase;
    letter-spacing: 4px;
    opacity: 0;
    transform: translateY(18px);
  }}
  .pulse-card {{
    position: absolute;
    left: 0;
    top: 42px;
    width: 190px;
    height: 64px;
    border: 1px solid rgba(255,255,255,0.38);
    border-radius: 14px;
    background: rgba(12, 16, 24, 0.54);
    box-shadow: 0 18px 52px rgba(0,0,0,0.34), inset 0 0 38px rgba(255,140,0,0.16);
    opacity: 0;
    transform: translateX(-24px) scale(0.96);
  }}
  .accent-line {{
    width: 0;
    height: 4px;
    background: linear-gradient(90deg, #ff8c00, #ffd700);
    margin: 16px auto 0;
    border-radius: 2px;
  }}
  .corner {{
    position: absolute;
    right: 0;
    bottom: 0;
    width: 120px;
    height: 120px;
    border-right: 3px solid #ffd700;
    border-bottom: 3px solid #ff8c00;
    opacity: 0;
    transform: translate(18px, 18px);
  }}
</style>
</head>
<body>
<div class="clip" id="overlay" data-composition-id="visual-accent-overlay" data-start="0" data-duration="{total_duration:.3f}" data-width="{width}" data-height="{height}">
  <div class="overlay-container">
    <div class="beat-label" id="beatLabel"></div>
    <div class="pulse-card" id="pulseCard"></div>
    <div class="accent-line" id="accentLine"></div>
    <div class="corner" id="corner"></div>
  </div>
</div>
<script>
  window.__timelines = window.__timelines || {{}};
  const totalDuration = {total_duration:.3f};
  const beatLabel = document.getElementById("beatLabel");
  const pulseCard = document.getElementById("pulseCard");
  const accentLine = document.getElementById("accentLine");
  const corner = document.getElementById("corner");
  const overlay = document.getElementById("overlay");

  function clamp(value, min, max) {{
    return Math.min(max, Math.max(min, value));
  }}

  function easeOutCubic(value) {{
    const t = clamp(value, 0, 1);
    return 1 - Math.pow(1 - t, 3);
  }}

  function easeBack(value) {{
    const t = clamp(value, 0, 1);
    const c1 = 1.70158;
    const c3 = c1 + 1;
    return 1 + c3 * Math.pow(t - 1, 3) + c1 * Math.pow(t - 1, 2);
  }}

  function seek(time) {{
    const t = clamp(time, 0, totalDuration);
    const beatIn = easeOutCubic(t / 0.3);
    const cardIn = clamp(easeBack((t - 0.15) / 0.5), 0, 1);
    const lineIn = easeOutCubic((t - 0.5) / 0.4);
    const fadeOut = clamp((totalDuration - t) / 0.3, 0, 1);

    beatLabel.style.opacity = String(beatIn * fadeOut);
    beatLabel.style.transform = `translateY(${{(1 - beatIn) * 18}}px)`;
    pulseCard.style.opacity = String(cardIn * fadeOut);
    pulseCard.style.transform = `translateX(${{(1 - cardIn) * -24}}px) scale(${{0.96 + cardIn * 0.04}})`;
    accentLine.style.width = `${{lineIn * 60}}%`;
    corner.style.opacity = String(lineIn * fadeOut);
    corner.style.transform = `translate(${{(1 - lineIn) * 18}}px, ${{(1 - lineIn) * 18}}px)`;
    overlay.style.opacity = String(fadeOut);
  }}

  window.__timelines["visual-accent-overlay"] = {{
    duration: () => totalDuration,
    pause: () => {{}},
    seek,
  }};
  window.__hf = {{
    duration: totalDuration,
    seek,
  }};
  seek(0);
</script>
</body>
</html>"""


def _build_combined_composition_html(
    specs: List[Dict[str, Any]],
    width: int,
    height: int,
    duration: float,
    style: str,
) -> str:
    """Build one timeline-wide HyperFrames HTML composition."""
    safe_style = escape(style, quote=True)
    safe_specs_json = json.dumps(specs, ensure_ascii=False).replace("</", "<\\/")
    overlay_nodes = []
    for item in specs:
        index = int(item["index"])
        overlay_nodes.append(f"""
  <div class="clip variant-{index % 3}" id="overlay-{index}" data-track-index="{index}" data-start="{item['timestamp']:.3f}" data-duration="{item['duration']:.3f}">
    <div class="overlay-container">
      <div class="beat-label" id="beatLabel-{index}"></div>
      <div class="pulse-card" id="pulseCard-{index}"></div>
      <div class="accent-line" id="accentLine-{index}"></div>
      <div class="corner" id="corner-{index}"></div>
    </div>
  </div>""")
    overlays_html = "".join(overlay_nodes)

    return f"""<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="UTF-8">
<style>
  * {{ margin: 0; padding: 0; box-sizing: border-box; }}
  body {{
    width: {width}px;
    height: {height}px;
    background: transparent;
    overflow: hidden;
    font-family: 'Microsoft YaHei', 'PingFang SC', 'Noto Sans CJK SC', 'SimHei', Arial, sans-serif;
  }}
  .stage, .clip {{
    position: absolute;
    top: 0;
    left: 0;
    width: 100%;
    height: 100%;
  }}
  .clip {{
    opacity: 0;
    pointer-events: none;
  }}
  .overlay-container {{
    position: absolute;
    left: 7%;
    right: 7%;
    bottom: 12%;
    height: 18%;
  }}
  .beat-label {{
    position: absolute;
    left: 0;
    top: 0;
    display: none !important;
    font-size: 18px;
    font-weight: 600;
    color: #ff8c00;
    text-transform: uppercase;
    letter-spacing: 4px;
    opacity: 0;
    transform: translateY(18px);
  }}
  .pulse-card {{
    position: absolute;
    left: 0;
    top: 42px;
    width: 190px;
    height: 64px;
    border: 1px solid rgba(255,255,255,0.38);
    border-radius: 14px;
    background: rgba(12, 16, 24, 0.54);
    box-shadow: 0 18px 52px rgba(0,0,0,0.34), inset 0 0 38px rgba(255,140,0,0.16);
    opacity: 0;
    transform: translateX(-24px) scale(0.96);
  }}
  .accent-line {{
    width: 0;
    height: 4px;
    background: linear-gradient(90deg, #ff8c00, #ffd700);
    margin: 16px auto 0;
    border-radius: 2px;
  }}
  .corner {{
    position: absolute;
    right: 0;
    bottom: 0;
    width: 120px;
    height: 120px;
    border-right: 3px solid #ffd700;
    border-bottom: 3px solid #ff8c00;
    opacity: 0;
    transform: translate(18px, 18px);
  }}
  .variant-1 .overlay-container {{
    top: 62%;
  }}
  .variant-2 .overlay-container {{
    top: 40%;
  }}
</style>
</head>
<body>
<div class="stage" id="stage" data-composition-id="all-overlays" data-start="0" data-duration="{duration:.3f}" data-width="{width}" data-height="{height}" data-style="{safe_style}">
{overlays_html}
</div>
<script id="overlaySpecs" type="application/json">{safe_specs_json}</script>
<script>
  window.__timelines = window.__timelines || {{}};
  const totalDuration = {duration:.3f};
  const specs = JSON.parse(document.getElementById("overlaySpecs").textContent || "[]");
  const nodes = specs.map((spec) => {{
    const index = spec.index;
    return {{
      root: document.getElementById("overlay-" + index),
      beat: document.getElementById("beatLabel-" + index),
      card: document.getElementById("pulseCard-" + index),
      line: document.getElementById("accentLine-" + index),
      corner: document.getElementById("corner-" + index),
    }};
  }});

  function clamp(value, min, max) {{
    return Math.min(max, Math.max(min, value));
  }}

  function easeOutCubic(value) {{
    const t = clamp(value, 0, 1);
    return 1 - Math.pow(1 - t, 3);
  }}

  function easeBack(value) {{
    const t = clamp(value, 0, 1);
    const c1 = 1.70158;
    const c3 = c1 + 1;
    return 1 + c3 * Math.pow(t - 1, 3) + c1 * Math.pow(t - 1, 2);
  }}

  function hide(node) {{
    if (!node.root) return;
    node.root.style.opacity = "0";
  }}

  function seek(time) {{
    for (let i = 0; i < specs.length; i += 1) {{
      const spec = specs[i];
      const node = nodes[i];
      if (!node.root) continue;

      const total = Math.max(Number(spec.duration) || 0, 0.35);
      const local = time - (Number(spec.timestamp) || 0);
      if (local < 0 || local > total) {{
        hide(node);
        continue;
      }}

      const fadeDuration = Math.max(0.12, Math.min(0.35, total * 0.45));
      const beatIn = easeOutCubic(local / Math.min(0.3, total));
      const cardIn = clamp(easeBack((local - 0.12) / Math.min(0.5, total)), 0, 1);
      const lineIn = easeOutCubic((local - 0.35) / Math.min(0.4, total));
      const fadeOut = clamp((total - local) / fadeDuration, 0, 1);

      node.root.style.opacity = String(fadeOut);
      node.beat.style.opacity = String(beatIn * fadeOut);
      node.beat.style.transform = "translateY(" + ((1 - beatIn) * 18) + "px)";
      node.card.style.opacity = String(cardIn * fadeOut);
      node.card.style.transform = "translateX(" + ((1 - cardIn) * -24) + "px) scale(" + (0.96 + cardIn * 0.04) + ")";
      node.line.style.width = (lineIn * 60) + "%";
      node.corner.style.opacity = String(lineIn * fadeOut);
      node.corner.style.transform = "translate(" + ((1 - lineIn) * 18) + "px, " + ((1 - lineIn) * 18) + "px)";
    }}
  }}

  window.__timelines["all-overlays"] = {{
    duration: () => totalDuration,
    pause: () => {{}},
    seek,
  }};
  window.__hf = {{
    duration: totalDuration,
    seek,
  }};
  seek(0);
</script>
</body>
</html>"""


def _render_composition(
    comp_path: Path,
    output_path: Path,
    log_path: Path,
    width: int,
    height: int,
    quality: str,
    timeout_seconds: int = 120,
    output_format: str = "webm",
) -> Optional[Path]:
    """Call HyperFrames CLI to render a composition."""
    # Determine the hyperframes command prefix
    cmd_prefix, cmd_label = _find_hyperframes_cmd()
    if not cmd_prefix:
        logger.warning("HyperFrames CLI not found. Expected npx hyperframes or hyperframes binary.")
        logger.warning("Skipping render. Composition saved at %s", comp_path)
        _write_render_log(log_path, _hyperframes_not_found_message())
        return None

    # Build render command
    cmd = cmd_prefix + [
        "render",
        str(comp_path.parent.resolve()),
        "-c", comp_path.name,
        "--output", str(output_path.resolve()),
        "--format", output_format,
        "--fps", "30",
        "--quality", quality,
        "--workers", str(max(1, DEFAULT_RENDER_WORKERS)),
        "--no-browser-gpu",
        "--low-memory-mode",
        "--browser-timeout", "180",
        "--protocol-timeout", "600000",
        "--player-ready-timeout", "120000",
    ]

    try:
        logger.info("Rendering HyperFrames composition via %s: %s", cmd_label, comp_path.name)
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            cwd=str(_hyperframes_cwd(cmd_label, comp_path)),
            env=_hyperframes_env(),
        )
        stdout = result.stdout or ""
        stderr = result.stderr or ""
        _write_render_log(log_path, f"Command: {' '.join(cmd)}\n\nSTDOUT:\n{stdout}\n\nSTDERR:\n{stderr}")
        if result.returncode != 0:
            logger.warning("HyperFrames render failed (exit %s): %s", result.returncode, stderr[:500] or stdout[:500] or "(no output)")
            return None

        if output_path.exists():
            logger.info("Rendered overlay: %s (%d KB)", output_path.name, output_path.stat().st_size // 1024)
            return output_path
        else:
            # Check for .mp4 fallback
            mp4_path = output_path.with_suffix(".mp4")
            if mp4_path.exists():
                logger.info("Rendered overlay (mp4 fallback): %s", mp4_path.name)
                return mp4_path
            logger.warning("Output file not found after render")
            return None
    except subprocess.TimeoutExpired:
        logger.warning("HyperFrames render timed out for %s", comp_path.name)
        _write_render_log(log_path, f"HyperFrames render timed out after {timeout_seconds} seconds.")
        return None
    except FileNotFoundError:
        logger.warning("HyperFrames binary not found: %s", cmd_prefix[0])
        _write_render_log(log_path, f"HyperFrames binary not found: {cmd_prefix[0]}")
        return None
    except Exception as exc:
        logger.warning("HyperFrames render error: %s", exc)
        _write_render_log(log_path, f"HyperFrames render error: {exc}\n\nTRACEBACK:\n{traceback.format_exc()}")
        return None


def _write_render_log(log_path: Path, content: str) -> None:
    try:
        log_path.write_text(content, encoding="utf-8")
    except OSError as exc:
        logger.warning("Failed to write HyperFrames render log %s: %s", log_path, exc)


def _find_hyperframes_cmd() -> Tuple[Optional[list], str]:
    """Find the hyperframes CLI command prefix.

    Returns a list like ["node", "/path/to/cli.js"] or ["npx", "--yes", "hyperframes"]
    or ["hyperframes"], or None if not found.
    """
    root = Path(HYPERFRAMES_DIR).expanduser()

    # Check if hyperframes is in the local project
    cli_path = root / "packages" / "cli" / "dist" / "cli.js"
    if cli_path.is_file():
        command = ["node", str(cli_path)]
        if _command_available(*command, "--version", cwd=root, timeout=30):
            return command, "local build"
        logger.warning("HyperFrames local build failed preflight: %s", " ".join(command))

    # Also check for a bin symlink in node_modules
    for name in ("hyperframes.cmd", "hyperframes"):
        bin_path = root / "node_modules" / ".bin" / name
        if bin_path.is_file():
            command = [str(bin_path)]
            if _command_available(*command, "--version", cwd=root, timeout=30):
                return command, "local node_modules"
            logger.warning("HyperFrames local bin failed preflight: %s", " ".join(command))

    # Check npx
    npx_cmd = _npx_command()
    if npx_cmd and _command_available(*npx_cmd, "--yes", "hyperframes", "--version", timeout=30):
        return [*npx_cmd, "--yes", "hyperframes"], "npx"

    # Check global install
    for name in ("hyperframes.cmd", "hyperframes"):
        if _command_available(name, "--version", timeout=10):
            return [name], "global"

    return None, ""


def _command_available(*cmd: str, cwd: Optional[Path] = None, timeout: int = 10) -> bool:
    try:
        result = subprocess.run(
            list(cmd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            cwd=str(cwd) if cwd else None,
            env=_hyperframes_env(),
        )
        return result.returncode == 0
    except Exception:
        return False


def _hyperframes_env() -> Dict[str, str]:
    env = {**os.environ, "NODE_OPTIONS": "--max-old-space-size=4096"}
    root = Path(HYPERFRAMES_DIR).expanduser()
    cache_root = root.parent / ".cache"
    hyperframes_cache = cache_root / "hyperframes"
    puppeteer_cache = cache_root / "puppeteer"
    hyperframes_cache.mkdir(parents=True, exist_ok=True)
    puppeteer_cache.mkdir(parents=True, exist_ok=True)
    env.setdefault("HYPERFRAMES_CACHE_DIR", str(hyperframes_cache))
    env.setdefault("PUPPETEER_CACHE_DIR", str(puppeteer_cache))

    ffmpeg_path = _find_usable_media_tool("ffmpeg", FFMPEG_ENV, _ffmpeg_candidates(root))
    ffprobe_path = _find_usable_media_tool("ffprobe", FFPROBE_ENV, _ffprobe_candidates(root))

    if ffmpeg_path:
        env[FFMPEG_ENV] = str(ffmpeg_path)
    else:
        env.pop(FFMPEG_ENV, None)

    if ffprobe_path:
        env[FFPROBE_ENV] = str(ffprobe_path)
    else:
        env.pop(FFPROBE_ENV, None)

    env.setdefault("PRODUCER_BROWSER_GPU_MODE", "software")
    env.setdefault("PRODUCER_LOW_MEMORY_MODE", "true")
    env.setdefault("PRODUCER_PAGE_NAVIGATION_TIMEOUT_MS", "180000")
    env.setdefault("PRODUCER_PUPPETEER_PROTOCOL_TIMEOUT_MS", "600000")
    env.setdefault("PRODUCER_PLAYER_READY_TIMEOUT_MS", "120000")

    return env


def _ffmpeg_candidates(root: Path) -> List[Path]:
    return [
        Path(config.PROJECT_ROOT) / "tools" / "ffmpeg.exe",
        Path(config.PROJECT_ROOT).parent / "video-use" / ".venv" / "Scripts" / "ffmpeg.exe",
        Path(config.PROJECT_ROOT).parent / "video-edit-agent" / ".python_packages" / "static_ffmpeg" / "bin" / "win32" / "ffmpeg.exe",
        *[
            path
            for path in [
                _find_bundled_binary(
                    root,
                    package_prefix="ffmpeg-static",
                    relative_parts=("node_modules", "ffmpeg-static", "ffmpeg.exe"),
                )
            ]
            if path
        ],
    ]


def _ffprobe_candidates(root: Path) -> List[Path]:
    return [
        Path(config.PROJECT_ROOT) / "tools" / "ffprobe.exe",
        Path(config.PROJECT_ROOT).parent / "video-use" / ".venv" / "Scripts" / "ffprobe.exe",
        Path(config.PROJECT_ROOT).parent / "video-edit-agent" / ".python_packages" / "static_ffmpeg" / "bin" / "win32" / "ffprobe.exe",
        *[
            path
            for path in [
                _find_bundled_binary(
                    root,
                    package_prefix="ffprobe-static",
                    relative_parts=("node_modules", "ffprobe-static", "bin", "win32", "x64", "ffprobe.exe"),
                )
            ]
            if path
        ],
    ]


def _find_usable_media_tool(binary_name: str, env_name: str, candidates: List[Path]) -> Optional[Path]:
    configured = os.environ.get(env_name, "").strip()
    if configured:
        configured_path = Path(configured)
        if _media_tool_works(configured_path):
            return configured_path
        logger.warning("Ignoring unusable %s=%s", env_name, configured)

    for candidate in candidates:
        if _media_tool_works(candidate):
            return candidate
        if candidate.is_file():
            logger.warning("Skipping unusable %s candidate: %s", binary_name, candidate)

    path_name = f"{binary_name}.exe" if os.name == "nt" else binary_name
    on_path = shutil.which(path_name) or shutil.which(binary_name)
    if on_path and _media_tool_works(Path(on_path)):
        return Path(on_path)
    return None


def _media_tool_works(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        result = subprocess.run(
            [str(path), "-version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        return result.returncode == 0
    except Exception:
        return False


def _find_bundled_binary(root: Path, package_prefix: str, relative_parts: Tuple[str, ...]) -> Optional[Path]:
    bun_dir = root / "node_modules" / ".bun"
    if not bun_dir.is_dir():
        return None
    try:
        package_dirs = sorted(
            (path for path in bun_dir.iterdir() if path.is_dir() and path.name.startswith(f"{package_prefix}@")),
            key=lambda path: path.name,
            reverse=True,
        )
    except OSError:
        return None
    for package_dir in package_dirs:
        candidate = package_dir.joinpath(*relative_parts)
        if candidate.is_file():
            return candidate
    return None


def _npx_command() -> Optional[List[str]]:
    for name in ("npx.cmd", "npx"):
        if shutil.which(name):
            return [name]
    return None


def _hyperframes_cwd(cmd_label: str, comp_path: Path) -> Path:
    if cmd_label.startswith("local"):
        return Path(HYPERFRAMES_DIR).expanduser()
    return comp_path.parent


def _hyperframes_not_found_message() -> str:
    return (
        "HyperFrames CLI not found or failed preflight.\n"
        f"Configured HYPERFRAMES_DIR: {HYPERFRAMES_DIR}\n"
        "Checked local build packages/cli/dist/cli.js, local node_modules/.bin, "
        "local `bun run --filter @hyperframes/cli dev`, npx, and global hyperframes.\n"
        "Fix: build/install HyperFrames in that directory, or set HYPERFRAMES_DIR to the directory "
        "that works in your local terminal."
    )


def _extract_draft_id(draft_url: str) -> Optional[str]:
    """Extract draft_id from a draft URL."""
    if not draft_url:
        return None
    parsed = urlparse(draft_url)
    values = parse_qs(parsed.query).get("draft_id")
    return values[0] if values else None


def _add_overlay_to_draft(
    draft_url: str,
    draft_id: str,
    overlay_path: str,
    timestamp: float,
    duration: float,
) -> None:
    """Add a rendered overlay video to the CapCut draft as a video clip."""
    # Copy overlay to draft assets
    draft_overlay_dir = Path(config.DRAFT_DIR) / draft_id / "assets" / "overlays"
    draft_overlay_dir.mkdir(parents=True, exist_ok=True)
    overlay_filename = Path(overlay_path).name
    target_path = draft_overlay_dir / overlay_filename
    if not target_path.exists():
        shutil.copy2(overlay_path, target_path)

    # Build video info for add_videos
    start_us = int(timestamp * 1_000_000)  # microseconds
    end_us = int((timestamp + duration) * 1_000_000)
    duration_us = int(duration * 1_000_000)

    video_infos = [{
        "video_url": str(target_path),
        "local_video_path": str(target_path),
        "start": start_us,
        "end": end_us,
        "duration": duration_us,
        "original_start": 0,
        "original_end": duration_us,
        "source_start": 0,
        "source_end": duration_us,
        "volume": 0.0,
        "transition": None,
        "transition_duration": 300000,
    }]

    _add_videos_internal(
        draft_url=draft_url,
        video_infos=json.dumps(video_infos, ensure_ascii=False),
        scene_timelines=None,
        prepared_videos=video_infos,
    )

