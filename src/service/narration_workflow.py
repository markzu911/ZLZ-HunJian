"""Build voiceover audio and caption timings from the approved script."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional

from exceptions import CustomError, CustomException
from src.service.wusound import synthesize_wusound
from src.utils.logger import logger


SECTION_ALIASES = {
    "HOOK": "HOOK",
    "开场": "HOOK",
    "开头": "HOOK",
    "引子": "HOOK",
    "INTRO": "INTRO",
    "导入": "INTRO",
    "介绍": "INTRO",
    "中间": "INTRO",
    "正文": "INTRO",
    "POINT": "POINT",
    "POINT1": "POINT1",
    "POINT2": "POINT2",
    "POINT3": "POINT3",
    "POINT4": "POINT4",
    "POINT5": "POINT5",
    "卖点": "POINT",
    "要点": "POINT",
    "第一点": "POINT1",
    "第二点": "POINT2",
    "第三点": "POINT3",
    "结尾": "CTA",
    "收尾": "CTA",
    "CTA": "CTA",
    "CALLTOACTION": "CTA",
    # 添加叙事位置标签
    "铺垫": "INTRO",
    "转折": "POINT",
    "证明": "POINT",
    "收束": "CTA",
    "亮点": "POINT",
}

CAPTION_TRAILING_PUNCT = "，。！？；、,.!?;:：…"

DEFAULT_SECTION_ORDER = ["HOOK", "INTRO", "POINT1", "POINT2", "POINT3", "CTA"]

VISIBLE_SECTION_LABELS = set(SECTION_ALIASES.keys()) | {
    "核心信息",
    "核心卖点",
    "产品信息",
    "主体信息",
    "亮点",
    "卖点信息",
    "重点信息",
}


def build_narration_from_copy(
    *,
    approved_copy: str,
    work_dir: str,
    engine: str = "windows_sapi",
    voice: Optional[str] = None,
    rate: int = 0,
    playback_speed: float = 1.2,
    volume: int = 100,
    caption_max_chars: int = 13,
    tone_effect: Optional[str] = None,
) -> Dict[str, Any]:
    """Create local voiceover wav plus caption timing JSON from approved copy."""
    text = (approved_copy or "").strip()
    if not text:
        raise CustomException(CustomError.PARAM_VALIDATION_FAILED, "确认文案为空，无法生成配音。")

    if engine not in {"windows_sapi", "wusound"}:
        raise CustomException(CustomError.PARAM_VALIDATION_FAILED, f"暂不支持配音引擎：{engine}")

    sections = split_approved_copy(text)
    if not sections:
        raise CustomException(CustomError.PARAM_VALIDATION_FAILED, "无法从确认文案拆分出可配音段落。")

    narration_dir = Path(work_dir) / "narration"
    narration_dir.mkdir(parents=True, exist_ok=True)

    gap_us = 80_000
    segment_records: List[Dict[str, Any]] = []
    wav_paths: List[Path] = []
    cursor_us = 0

    for index, section in enumerate(sections):
        section_text = section["text"].strip()
        if not section_text:
            continue

        wav_path = narration_dir / f"{index + 1:02d}-{_slug(section['beat'])}.wav"
        if engine == "wusound":
            synthesize_wusound(
                text=section_text,
                output_path=wav_path,
                voice_id=voice or "",
                style_id=tone_effect,
                speech_rate=1.0,
            )
        else:
            _synthesize_windows_sapi(
                text=section_text,
                output_path=wav_path,
                voice=voice,
                rate=rate,
                volume=volume,
            )
        duration_us = _wav_duration_us(wav_path)
        if duration_us <= 0:
            raise CustomException(CustomError.AUDIO_ADD_FAILED, f"配音文件时长无效：{wav_path}")

        start_us = cursor_us
        end_us = start_us + duration_us
        segment_records.append(
            {
                "index": len(segment_records),
                "beat": section["beat"],
                "text": section_text,
                "audio_path": str(wav_path),
                "start": start_us,
                "end": end_us,
                "duration": duration_us,
            }
        )
        wav_paths.append(wav_path)
        cursor_us = end_us + gap_us

    if not segment_records:
        raise CustomException(CustomError.PARAM_VALIDATION_FAILED, "确认文案没有可配音内容。")

    voiceover_path = narration_dir / "voiceover.wav"
    _concat_wavs(wav_paths, voiceover_path, gap_us=gap_us)
    total_duration_us = _wav_duration_us(voiceover_path)

    playback_speed = _normalize_playback_speed(playback_speed)
    playback_total_duration_us = int(round(total_duration_us / playback_speed))
    timed_segment_records = _scale_segment_timings(segment_records, playback_speed)
    captions = _build_caption_items(timed_segment_records, caption_max_chars=caption_max_chars)
    character_timings = _build_character_timings(timed_segment_records)

    result = {
        "engine": engine,
        "voice": voice or "",
        "tone_effect": tone_effect or "",
        "rate": rate,
        "playback_speed": playback_speed,
        "volume": volume,
        "voiceover_path": str(voiceover_path),
        "timeline_path": str(narration_dir / "narration_timeline.json"),
        "captions_path": str(narration_dir / "captions.json"),
        "source_duration": round(total_duration_us / 1_000_000, 3),
        "source_duration_us": total_duration_us,
        "total_duration": round(playback_total_duration_us / 1_000_000, 3),
        "total_duration_us": playback_total_duration_us,
        "segments": timed_segment_records,
        "caption_items": captions,
        "character_timings": character_timings,
        "audio_tracks": [
            {
                "index": 0,
                "path": str(voiceover_path),
                "start": 0,
                "end": playback_total_duration_us,
                "duration": total_duration_us,
                "speed": playback_speed,
                "volume": 1.0,
                "audio_effect": tone_effect,
                "role": "voiceover",
            }
        ],
    }

    Path(result["captions_path"]).write_text(json.dumps(captions, ensure_ascii=False, indent=2), encoding="utf-8")
    Path(result["timeline_path"]).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("Built narration voiceover: %s, duration=%sus", voiceover_path, total_duration_us)
    return result


def split_approved_copy(approved_copy: str) -> List[Dict[str, str]]:
    """Split edited copy into labeled sections such as HOOK, INTRO, POINT1, CTA."""
    text = strip_visible_section_labels(approved_copy)
    if not text:
        return []

    marked = re.sub(r"【([^】]+)】", r"\n\1\n", text)
    marked = re.sub(r"\[([^\]]+)\]", r"\n\1\n", marked)
    raw_lines = [line.strip() for line in marked.splitlines() if line.strip()]

    sections: List[Dict[str, str]] = []
    current_label: Optional[str] = None
    current_lines: List[str] = []

    def flush() -> None:
        nonlocal current_label, current_lines
        content = " ".join(line.strip() for line in current_lines if line.strip()).strip()
        if content:
            sections.append(
                {
                    "beat": current_label or _default_label(len(sections)),
                    "text": content,
                }
            )
        current_label = None
        current_lines = []

    for line in raw_lines:
        label, remainder = _extract_line_label(line)
        if label:
            flush()
            current_label = label
            if remainder:
                current_lines.append(remainder)
            continue

        if current_label is None and not current_lines:
            current_label = _default_label(len(sections))
        current_lines.append(line)

    flush()

    if sections:
        return sections

    return [
        {"beat": _default_label(index), "text": part}
        for index, part in enumerate(_split_plain_copy(text))
        if part
    ]


def _extract_line_label(line: str) -> tuple[Optional[str], str]:
    stripped = line.strip()
    direct = _normalize_label(stripped)
    if direct and len(stripped) <= 24:
        return direct, ""

    match = re.match(r"^([A-Za-z0-9_\-\u4e00-\u9fff]{2,16})\s*[:：]\s*(.+)$", stripped)
    if match:
        label = _normalize_label(match.group(1))
        if label:
            return label, match.group(2).strip()

    match = re.match(r"^(HOOK|INTRO|POINT\d*|CTA)\s+(.+)$", stripped, flags=re.IGNORECASE)
    if match:
        return _normalize_label(match.group(1)), match.group(2).strip()

    return None, stripped


def strip_visible_section_labels(text: str) -> str:
    """Remove editor/planner section labels so voiceover and captions stay clean."""
    value = str(text or "").strip()
    if not value:
        return ""

    def replace_bracket_label(match: re.Match[str]) -> str:
        label = match.group(1).strip()
        return " " if _is_visible_section_label(label) else match.group(0)

    value = re.sub(r"【([^】]{1,16})】", replace_bracket_label, value)
    value = re.sub(r"\[([^\]]{1,16})\]", replace_bracket_label, value)
    value = re.sub(
        r"(?m)^\s*([A-Za-z0-9_\-\u4e00-\u9fff]{2,16})\s*[:：]\s*",
        lambda match: "" if _is_visible_section_label(match.group(1)) else match.group(0),
        value,
    )
    return re.sub(r"\s+", " ", value).strip()


def _is_visible_section_label(label: str) -> bool:
    key = re.sub(r"[\s_\-:：\[\]【】（）()]+", "", str(label or "")).upper()
    chinese_key = re.sub(r"[\s_\-:：\[\]【】（）()]+", "", str(label or ""))
    return key in VISIBLE_SECTION_LABELS or chinese_key in VISIBLE_SECTION_LABELS or _normalize_label(label) is not None


def _normalize_label(value: str) -> Optional[str]:
    key = re.sub(r"[\s_\-:：\[\]【】（）()]+", "", value.strip()).upper()
    if key in SECTION_ALIASES:
        return SECTION_ALIASES[key]
    if re.match(r"^POINT\d+$", key):
        return key
    chinese_key = re.sub(r"[\s_\-:：\[\]【】（）()]+", "", value.strip())
    return SECTION_ALIASES.get(chinese_key)


def _split_plain_copy(text: str) -> List[str]:
    parts = []
    for item in re.split(r"(?<=[。！？!?；;])\s*", text):
        item = item.strip()
        if item:
            parts.append(item)
    return parts or [text.strip()]


def _default_label(index: int) -> str:
    if index < len(DEFAULT_SECTION_ORDER):
        return DEFAULT_SECTION_ORDER[index]
    return f"POINT{index}"


def _synthesize_windows_sapi(
    *,
    text: str,
    output_path: Path,
    voice: Optional[str],
    rate: int,
    volume: int,
) -> None:
    if os.name != "nt":
        raise CustomException(CustomError.AUDIO_ADD_FAILED, "本地 SAPI 配音仅支持 Windows。")

    text_path = output_path.with_suffix(".txt")
    text_path.write_text(text, encoding="utf-8")

    powershell = _powershell_path()
    script = f"""
Add-Type -AssemblyName System.Speech
$text = Get-Content -LiteralPath {_ps_quote(str(text_path))} -Raw -Encoding UTF8
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
$synth.Rate = {max(-10, min(10, int(rate)))}
$synth.Volume = {max(0, min(100, int(volume)))}
$voice = {_ps_quote(voice or "")}
if ($voice -and $voice.Trim().Length -gt 0) {{
    $match = $synth.GetInstalledVoices() | Where-Object {{ $_.VoiceInfo.Name -eq $voice }} | Select-Object -First 1
    if ($match) {{ $synth.SelectVoice($voice) }}
}}
$synth.SetOutputToWaveFile({_ps_quote(str(output_path))})
$synth.Speak($text)
$synth.Dispose()
"""
    result = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if result.returncode != 0 or not output_path.exists() or output_path.stat().st_size <= 0:
        detail = (result.stderr or result.stdout or "unknown SAPI error").strip()
        raise CustomException(CustomError.AUDIO_ADD_FAILED, f"本地配音生成失败：{detail[:500]}")


def _powershell_path() -> str:
    found = shutil.which("powershell")
    if found:
        return found
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    return str(Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _wav_duration_us(path: Path) -> int:
    with wave.open(str(path), "rb") as wav:
        frames = wav.getnframes()
        rate = wav.getframerate()
        if rate <= 0:
            return 0
        return int(round(frames / rate * 1_000_000))


def _normalize_playback_speed(value: float) -> float:
    try:
        speed = float(value)
    except (TypeError, ValueError):
        speed = 1.2
    return max(0.5, min(2.0, speed))


def _scale_segment_timings(segment_records: List[Dict[str, Any]], playback_speed: float) -> List[Dict[str, Any]]:
    scaled: List[Dict[str, Any]] = []
    for segment in segment_records:
        item = dict(segment)
        item["source_start"] = int(segment["start"])
        item["source_end"] = int(segment["end"])
        item["source_duration"] = int(segment["duration"])
        item["start"] = int(round(int(segment["start"]) / playback_speed))
        item["end"] = int(round(int(segment["end"]) / playback_speed))
        item["duration"] = max(0, item["end"] - item["start"])
        scaled.append(item)
    return scaled


def _concat_wavs(paths: List[Path], output_path: Path, gap_us: int) -> None:
    if not paths:
        raise CustomException(CustomError.AUDIO_ADD_FAILED, "没有可合并的配音片段。")

    first_params = None
    frames_list: List[bytes] = []
    for path in paths:
        with wave.open(str(path), "rb") as wav:
            params = wav.getparams()
            if first_params is None:
                first_params = params
            elif params[:3] != first_params[:3]:
                raise CustomException(CustomError.AUDIO_ADD_FAILED, "配音片段 wav 参数不一致，无法合并。")
            frames_list.append(wav.readframes(wav.getnframes()))

    assert first_params is not None
    gap_frames = int(round(first_params.framerate * gap_us / 1_000_000))
    silence = b"\x00" * gap_frames * first_params.nchannels * first_params.sampwidth

    with wave.open(str(output_path), "wb") as out:
        out.setparams(first_params)
        for index, frames in enumerate(frames_list):
            if index:
                out.writeframes(silence)
            out.writeframes(frames)


def _build_caption_items(segment_records: List[Dict[str, Any]], caption_max_chars: int) -> List[Dict[str, Any]]:
    captions: List[Dict[str, Any]] = []
    for segment in segment_records:
        chunks = _split_caption_text(segment["text"], caption_max_chars)
        if not chunks:
            continue
        weights = [_text_weight(chunk) for chunk in chunks]
        total_weight = max(1, sum(weights))
        cursor = int(segment["start"])
        duration = int(segment["end"]) - int(segment["start"])
        for index, chunk in enumerate(chunks):
            if index == len(chunks) - 1:
                end = int(segment["end"])
            else:
                chunk_duration = max(120_000, int(round(duration * weights[index] / total_weight)))
                end = min(int(segment["end"]), cursor + chunk_duration)
            if end > cursor:
                captions.append(
                    {
                        "start": cursor,
                        "end": end,
                        "text": chunk,
                        "beat": segment["beat"],
                    }
                )
            cursor = end
    return captions


def _build_character_timings(segment_records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    timings: List[Dict[str, Any]] = []
    for segment in segment_records:
        chars = [char for char in segment["text"] if not char.isspace()]
        if not chars:
            continue
        duration = int(segment["end"]) - int(segment["start"])
        per_char = duration / len(chars)
        for index, char in enumerate(chars):
            start = int(round(int(segment["start"]) + per_char * index))
            end = int(round(int(segment["start"]) + per_char * (index + 1)))
            timings.append({"char": char, "start": start, "end": end, "beat": segment["beat"]})
    return timings


def _split_caption_text(text: str, max_chars: int) -> List[str]:
    text = re.sub(r"\s+", " ", text.strip())
    if not text:
        return []

    pieces: List[str] = []
    current = ""
    tokens = re.findall(r"[^，。！？；,.!?;]+[，。！？；,.!?;]?", text)
    for token in tokens or [text]:
        token = token.strip()
        if not token:
            continue
        if len(current) + len(token) <= max_chars:
            current += token
            continue
        if current:
            pieces.append(current.strip())
            current = ""
        pieces.extend(_hard_wrap_smart(token, max_chars)[:-1])
        current = _hard_wrap_smart(token, max_chars)[-1]
    if current:
        pieces.append(current.strip())
    return [item for item in (_clean_caption_piece(piece, max_chars) for piece in pieces) if item]


def _hard_wrap(text: str, max_chars: int) -> List[str]:
    return [text[index : index + max_chars].strip() for index in range(0, len(text), max_chars) if text[index : index + max_chars].strip()]


def _hard_wrap_smart(text: str, max_chars: int) -> List[str]:
    """Smart wrap that avoids breaking inside quotes and tries to break at natural boundaries."""
    if len(text) <= max_chars:
        return [text.strip()] if text.strip() else []

    result = []
    remaining = text

    while remaining:
        if len(remaining) <= max_chars:
            if remaining.strip():
                result.append(remaining.strip())
            break

        # Try to find a good breaking point within max_chars
        chunk = remaining[:max_chars]

        # Check if we're inside quotes
        quote_chars = ['"', '"', '"', "'", ''', ''']
        in_quote = False
        quote_start = -1

        for i, char in enumerate(chunk):
            if char in quote_chars:
                # Check if there's a matching close quote
                close_quote_pos = chunk.find(char, i + 1)
                if close_quote_pos == -1:
                    # No closing quote in this chunk, try to include it
                    close_in_remaining = remaining.find(char, i + 1)
                    if close_in_remaining != -1 and close_in_remaining < max_chars + 20:
                        # Extend chunk to include the closing quote
                        chunk = remaining[:close_in_remaining + 1]
                        break

        # Find natural break points (punctuation or space)
        break_point = max_chars

        # Try to break at punctuation
        for i in range(len(chunk) - 1, max(0, len(chunk) - 10), -1):
            if chunk[i] in '，。！？；,.!?;':
                break_point = i + 1
                break

        # If no punctuation, try to break at space
        if break_point == max_chars:
            for i in range(len(chunk) - 1, max(0, len(chunk) - 10), -1):
                if chunk[i] == ' ':
                    break_point = i
                    break

        # Avoid breaking quotes
        if break_point > 0:
            piece = remaining[:break_point].strip()
            # Check if we're breaking a quote pair
            for qchar in quote_chars:
                open_count = piece.count(qchar)
                if open_count % 2 == 1:  # Odd number means unclosed quote
                    # Try to find the closing quote
                    close_pos = remaining.find(qchar, break_point)
                    if close_pos != -1 and close_pos - break_point < 10:
                        break_point = close_pos + 1
                        piece = remaining[:break_point].strip()
                        break

        if break_point <= 0:
            break_point = max_chars

        piece = remaining[:break_point].strip()
        if piece:
            result.append(piece)
        remaining = remaining[break_point:].lstrip()

    return result if result else [text.strip()]


def _clean_caption_piece(text: str, max_chars: int) -> str:
    text = strip_visible_section_labels(text)
    text = _strip_caption_edge_punctuation(text)
    if text and all(char in CAPTION_TRAILING_PUNCT for char in text):
        return ""
    if len(text) >= max_chars and text[-1] in CAPTION_TRAILING_PUNCT:
        return _strip_caption_edge_punctuation(text[:-1].rstrip())
    return text


def _strip_caption_edge_punctuation(text: str) -> str:
    return str(text or "").strip().strip(CAPTION_TRAILING_PUNCT + " \t\r\n")


def _text_weight(text: str) -> int:
    return max(1, len(re.sub(r"\s+", "", text)))


def _slug(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip()).strip("-._")
    return value[:80] or "section"
