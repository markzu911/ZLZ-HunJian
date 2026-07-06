"""Add configured Jianying/CapCut built-in audio presets to a draft."""

from __future__ import annotations

import json
import os
import uuid
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, List, Optional

import config
from exceptions import CustomError, CustomException
from src.pyJianYingDraft.template_mode import import_track
from src.utils import helper
from src.utils.draft_cache import DRAFT_CACHE
from src.utils.logger import logger


CONFIG_PATH = Path(config.PROJECT_ROOT) / "config" / "jianying_builtin_audio.json"


def get_builtin_audio_options() -> List[Dict[str, Any]]:
    """Return configured two-option built-in audio presets."""
    data = _load_config()
    options = data.get("options", [])
    result: List[Dict[str, Any]] = []
    for item in options:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        result.append(
            {
                "id": str(item["id"]),
                "label": str(item.get("label") or item["id"]),
                "configured": isinstance(item.get("material"), dict),
            }
        )
    return result


def get_builtin_audio_config_path() -> str:
    return str(CONFIG_PATH)


def extract_builtin_audio_from_sample_draft(sample_draft_path: str) -> Dict[str, Any]:
    """Extract up to two built-in audio materials from a local Jianying draft."""
    draft_dir = Path(os.path.abspath(os.path.expanduser(sample_draft_path.strip())))
    if not draft_dir.is_dir():
        raise CustomException(
            CustomError.PARAM_VALIDATION_FAILED,
            f"Sample draft path does not exist: {draft_dir}",
        )

    draft_content_path = draft_dir / "draft_content.json"
    if not draft_content_path.exists():
        timelines = list(draft_dir.glob("Timelines/*/draft_content.json"))
        if timelines:
            draft_content_path = timelines[0]
    if not draft_content_path.exists():
        raise CustomException(
            CustomError.PARAM_VALIDATION_FAILED,
            f"No draft_content.json found under {draft_dir}",
        )

    try:
        draft_data = json.loads(draft_content_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CustomException(
            CustomError.PARAM_VALIDATION_FAILED,
            f"Invalid sample draft JSON: {exc.msg}",
        )

    extracted = _extract_builtin_audio_entries(draft_data)
    if not extracted:
        raise CustomException(
            CustomError.PARAM_VALIDATION_FAILED,
            (
                "No Jianying built-in audio was found in the sample draft. "
                "Please create a draft in Jianying with two free built-in music tracks first."
            ),
        )

    data = _load_config()
    options = data.get("options", [])
    updated: List[str] = []
    for option, extracted_item in zip(options, extracted[:2]):
        if not isinstance(option, dict) or not option.get("id"):
            continue
        option["material"] = extracted_item["material"]
        option["audio_effects"] = extracted_item["audio_effects"]
        option["audio_fades"] = extracted_item["audio_fades"]
        option["sound_channel_mappings"] = extracted_item["sound_channel_mappings"]
        option["beats"] = extracted_item["beats"]
        option["source_name"] = extracted_item["source_name"]
        option["source_draft"] = str(draft_dir)
        updated.append(str(option["id"]))

    _save_config(data)
    logger.info("Extracted %s Jianying built-in audio preset(s) from %s", len(updated), draft_dir)
    return {
        "config_path": str(CONFIG_PATH),
        "updated": updated,
        "options": get_builtin_audio_options(),
    }


def build_builtin_audio_plan(
    *,
    preset_id: Optional[str],
    volume: float,
    loop: bool,
    total_duration_us: int,
) -> Optional[Dict[str, Any]]:
    """Build a serializable plan entry for a selected built-in audio preset."""
    if not preset_id:
        return None

    preset = _find_preset(preset_id)
    label = preset.get("label") or preset_id
    return {
        "enabled": True,
        "preset_id": preset_id,
        "label": label,
        "volume": max(0.0, min(2.0, float(volume))),
        "loop": bool(loop),
        "start": 0,
        "end": max(0, int(total_duration_us)),
        "configured": bool(preset.get("material")),
    }


def apply_builtin_audio_to_draft(
    *,
    draft_url: str,
    preset_id: str,
    start: int,
    end: int,
    volume: float,
    loop: bool,
) -> Dict[str, Any]:
    """Inject a configured Jianying built-in audio material as an audio track."""
    draft_id = helper.get_url_param(draft_url, "draft_id")
    if not draft_id or draft_id not in DRAFT_CACHE:
        raise CustomException(CustomError.INVALID_DRAFT_URL)

    preset = _find_preset(preset_id)
    material_template = preset.get("material")
    if not isinstance(material_template, dict):
        raise CustomException(
            CustomError.PARAM_VALIDATION_FAILED,
            (
                f"Jianying built-in audio preset '{preset_id}' is not configured. "
                f"Fill {CONFIG_PATH} with the material JSON copied from a Jianying sample draft."
            ),
        )

    start_us = max(0, int(start))
    end_us = max(start_us, int(end))
    if end_us <= start_us:
        raise CustomException(CustomError.PARAM_VALIDATION_FAILED, "Built-in audio duration is empty.")

    script = DRAFT_CACHE[draft_id]
    material = _clone_audio_material(material_template)
    material_duration = _material_duration(material)
    segments, speeds = _build_audio_segments(
        material_id=str(material["id"]),
        material_duration=material_duration,
        start_us=start_us,
        end_us=end_us,
        volume=max(0.0, min(2.0, float(volume))),
        loop=loop,
    )

    track_data = {
        "attribute": 0,
        "flag": 0,
        "id": uuid.uuid4().hex,
        "is_default_name": False,
        "name": f"jianying_builtin_audio_{preset_id}",
        "segments": segments,
        "type": "audio",
    }

    script.imported_materials.setdefault("audios", []).append(material)
    script.imported_materials.setdefault("speeds", []).extend(speeds)
    for group_name in ("audio_fades", "audio_effects", "sound_channel_mappings", "beats"):
        for item in preset.get(group_name, []) or []:
            if isinstance(item, dict):
                script.imported_materials.setdefault(group_name, []).append(deepcopy(item))

    script.imported_tracks.append(import_track(track_data))
    script.duration = max(script.duration, end_us)
    script.save()

    label = preset.get("label") or preset_id
    logger.info("Applied Jianying built-in audio preset %s to draft %s", preset_id, draft_id)
    return {
        "success": True,
        "preset_id": preset_id,
        "label": label,
        "segments": len(segments),
        "duration": round((end_us - start_us) / 1_000_000, 3),
        "message": f"Applied Jianying built-in audio: {label}",
    }


def _load_config() -> Dict[str, Any]:
    if not CONFIG_PATH.exists():
        return {"options": []}
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CustomException(
            CustomError.PARAM_VALIDATION_FAILED,
            f"Invalid Jianying built-in audio config JSON: {exc.msg}",
        )


def _save_config(data: Dict[str, Any]) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _find_preset(preset_id: str) -> Dict[str, Any]:
    data = _load_config()
    for item in data.get("options", []):
        if item.get("id") == preset_id:
            return item
    raise CustomException(
        CustomError.PARAM_VALIDATION_FAILED,
        f"Unknown Jianying built-in audio preset '{preset_id}'.",
    )


def _clone_audio_material(template: Dict[str, Any]) -> Dict[str, Any]:
    material = deepcopy(template)
    old_id = str(material.get("id") or material.get("material_id") or "")
    new_id = uuid.uuid4().hex
    material["id"] = new_id
    if not material.get("name"):
        material["name"] = material.get("material_name") or "Jianying built-in audio"
    if material.get("local_material_id") in ("", None, old_id):
        material["local_material_id"] = new_id
    if material.get("material_id") == old_id:
        material["material_id"] = new_id
    if not material.get("music_id") and old_id:
        material["music_id"] = old_id
    material.setdefault("type", "extract_music")
    material.setdefault("copyright_limit_type", "none")
    material.setdefault("source_platform", 1)
    material.setdefault("wave_points", [])
    return material


def _material_duration(material: Dict[str, Any]) -> int:
    duration = material.get("duration") or material.get("audio_duration") or 0
    try:
        duration = int(duration)
    except (TypeError, ValueError):
        duration = 0
    if duration <= 0:
        raise CustomException(
            CustomError.PARAM_VALIDATION_FAILED,
            "Configured Jianying built-in audio material has no valid duration.",
        )
    return duration


def _build_audio_segments(
    *,
    material_id: str,
    material_duration: int,
    start_us: int,
    end_us: int,
    volume: float,
    loop: bool,
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    segments: List[Dict[str, Any]] = []
    speeds: List[Dict[str, Any]] = []
    cursor = start_us

    while cursor < end_us:
        duration = min(material_duration, end_us - cursor)
        if duration <= 0:
            break
        speed_id = uuid.uuid4().hex
        speeds.append({"curve_speed": None, "id": speed_id, "mode": 0, "speed": 1.0, "type": "speed"})
        segments.append(_audio_segment_json(material_id, speed_id, cursor, duration, volume))
        cursor += duration
        if not loop:
            break

    return segments, speeds


def _audio_segment_json(
    material_id: str,
    speed_id: str,
    start_us: int,
    duration_us: int,
    volume: float,
) -> Dict[str, Any]:
    return {
        "enable_adjust": True,
        "enable_color_correct_adjust": False,
        "enable_color_curves": True,
        "enable_color_match_adjust": False,
        "enable_color_wheels": True,
        "enable_lut": True,
        "enable_smart_color_adjust": False,
        "last_nonzero_volume": 1.0,
        "reverse": False,
        "track_attribute": 0,
        "track_render_index": 0,
        "visible": True,
        "id": uuid.uuid4().hex,
        "material_id": material_id,
        "target_timerange": {"start": start_us, "duration": duration_us},
        "common_keyframes": [],
        "keyframe_refs": [],
        "source_timerange": {"start": 0, "duration": duration_us},
        "speed": 1.0,
        "volume": volume,
        "extra_material_refs": [speed_id],
        "is_tone_modify": False,
        "clip": None,
        "hdr_settings": None,
        "render_index": 0,
    }


def _extract_builtin_audio_entries(draft_data: Dict[str, Any]) -> List[Dict[str, Any]]:
    materials = draft_data.get("materials") or {}
    audios = materials.get("audios") or []
    audio_effects = materials.get("audio_effects") or []
    audio_fades = materials.get("audio_fades") or []
    sound_channel_mappings = materials.get("sound_channel_mappings") or []
    beats = materials.get("beats") or []
    tracks = draft_data.get("tracks") or []

    audio_tracks = [track for track in tracks if isinstance(track, dict) and track.get("type") == "audio"]
    results: List[Dict[str, Any]] = []

    for track in audio_tracks:
        segments = track.get("segments") or []
        if not segments:
            continue
        material_ids = {str(seg.get("material_id")) for seg in segments if seg.get("material_id")}
        if len(material_ids) != 1:
            continue
        material_id = next(iter(material_ids))
        material = next((item for item in audios if str(item.get("id")) == material_id), None)
        if not isinstance(material, dict):
            continue
        if not _looks_like_builtin_audio(material):
            continue

        extra_refs = {
            str(ref)
            for seg in segments
            for ref in (seg.get("extra_material_refs") or [])
            if ref
        }
        results.append(
            {
                "material": deepcopy(material),
                "audio_effects": _filter_material_refs(audio_effects, extra_refs),
                "audio_fades": _filter_material_refs(audio_fades, extra_refs),
                "sound_channel_mappings": _filter_material_refs(sound_channel_mappings, extra_refs),
                "beats": _filter_material_refs(beats, extra_refs),
                "source_name": material.get("name") or material.get("material_name") or material_id,
            }
        )
        if len(results) >= 2:
            break

    return results


def _looks_like_builtin_audio(material: Dict[str, Any]) -> bool:
    path = str(material.get("path") or material.get("media_path") or "")
    if path:
        return False
    category_name = str(material.get("category_name") or "").lower()
    if category_name == "local":
        return False
    return bool(material.get("music_id") or material.get("resource_id") or material.get("song_id"))


def _filter_material_refs(items: List[Dict[str, Any]], refs: set[str]) -> List[Dict[str, Any]]:
    matched: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if str(item.get("id")) in refs:
            matched.append(deepcopy(item))
    return matched
