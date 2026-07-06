"""Video-use material analysis service.

Integrates the video-use skill's transcription and analysis capabilities
into capcut-mate. Calls video-use's transcribe.py via subprocess to
obtain word-level transcripts, then auto-fills captions, beat labels,
and content-aware suggestions for AI Mix.
"""

import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import config
from src.utils.logger import logger

# Path to the video-use project root
DEFAULT_VIDEO_USE_DIR = Path(__file__).resolve().parents[3] / "video-use"
VIDEO_USE_DIR = os.environ.get("VIDEO_USE_DIR", str(DEFAULT_VIDEO_USE_DIR))
TRANSCRIBE_SCRIPT = os.path.join(VIDEO_USE_DIR, "helpers", "transcribe.py")

# Supported file extensions
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".flv", ".webm", ".m4v"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".gif"}
AUDIO_EXTS = {".mp3", ".wav", ".aac", ".m4a", ".flac", ".ogg"}

# Beat labels for auto-assignment (narrative arc)
BEAT_LABELS = ["HOOK", "铺垫", "亮点", "转折", "证明", "收束"]

# Effect/filter suggestions based on content analysis
EFFECT_BY_MOOD = {
    "energetic": ["动感", "复古DV", "光效"],
    "calm": ["柔和", "清透", "自然"],
    "dramatic": ["电影感", "暗角", "胶片"],
    "playful": ["可爱", "泡泡", "彩虹"],
}
FILTER_BY_MOOD = {
    "energetic": ["清透", "鲜艳"],
    "calm": ["柔和", "自然"],
    "dramatic": ["电影感", "黑白"],
    "playful": ["明亮", "糖果色"],
}


def analyze_materials(
    materials_dir: str,
    language: Optional[str] = None,
    num_speakers: Optional[int] = None,
    target_duration: float = 30.0,
    analysis_goal: Optional[str] = None,
    auto_fill_captions: bool = True,
    auto_fill_beats: bool = True,
) -> Dict[str, Any]:
    """Scan materials_dir, transcribe videos via video-use, and return
    auto-filled clip data ready for AI Mix."""
    materials_path = Path(materials_dir).expanduser().resolve()
    if not materials_path.is_dir():
        raise FileNotFoundError(f"Materials directory not found: {materials_dir}")

    job_id = datetime.now().strftime("%Y%m%d%H%M%S") + "-analyze"
    work_dir = Path(config.TEMP_DIR) / "video_use_jobs" / job_id
    edit_dir = work_dir / "edit"
    edit_dir.mkdir(parents=True, exist_ok=True)

    # Scan for media files
    files = _scan_media_files(materials_path)
    if not files:
        raise ValueError(f"No supported media files found in {materials_dir}")

    logger.info("Found %d media files in %s", len(files), materials_dir)

    # Analyze each file
    clips: List[Dict[str, Any]] = []
    timeline_cursor = 0.0  # seconds

    for index, (file_path, file_type) in enumerate(files):
        clip = _analyze_one_file(
            file_path=file_path,
            file_type=file_type,
            edit_dir=edit_dir,
            index=index,
            timeline_cursor=timeline_cursor,
            target_duration=target_duration,
            language=language,
            num_speakers=num_speakers,
            auto_fill_captions=auto_fill_captions,
            auto_fill_beats=auto_fill_beats,
            total_files=len(files),
        )
        clips.append(clip)
        timeline_cursor = clip["end"]

    total_duration = timeline_cursor
    mood = _detect_mood(clips)

    analysis = {
        "job_id": job_id,
        "work_dir": str(work_dir),
        "analysis_path": str(work_dir / "analysis.json"),
        "clips": clips,
        "total_duration": total_duration,
        "summary": _build_summary(clips, total_duration, mood, analysis_goal),
        "suggested_effects": EFFECT_BY_MOOD.get(mood, ["清透"]),
        "suggested_filters": FILTER_BY_MOOD.get(mood, ["清透"]),
    }

    # Persist analysis JSON
    analysis_path = work_dir / "analysis.json"
    analysis_path.write_text(json.dumps(analysis, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("Analysis saved to %s", analysis_path)

    return analysis


def _scan_media_files(directory: Path) -> List[Tuple[Path, str]]:
    """Return list of (path, file_type) for all supported media files."""
    results = []
    for entry in sorted(directory.iterdir()):
        if not entry.is_file():
            continue
        ext = entry.suffix.lower()
        if ext in VIDEO_EXTS:
            results.append((entry, "video"))
        elif ext in IMAGE_EXTS:
            results.append((entry, "image"))
        elif ext in AUDIO_EXTS:
            results.append((entry, "audio"))
    return results


def _analyze_one_file(
    file_path: Path,
    file_type: str,
    edit_dir: Path,
    index: int,
    timeline_cursor: float,
    target_duration: float,
    language: Optional[str],
    num_speakers: Optional[int],
    auto_fill_captions: bool,
    auto_fill_beats: bool,
    total_files: int,
) -> Dict[str, Any]:
    """Analyze a single media file and return structured clip data."""
    # Get duration via ffprobe
    duration = _get_duration(file_path)
    # Plan segment duration: distribute target_duration across clips
    segment_duration = min(duration if duration > 0 else 5.0, max(3.0, target_duration / max(total_files, 1)))
    if file_type == "image":
        segment_duration = 3.0
        duration = 3.0

    start = timeline_cursor
    end = start + segment_duration

    clip = {
        "path": str(file_path),
        "file_type": file_type,
        "duration": duration,
        "start": start,
        "end": end,
        "source_start": 0.0,
        "source_end": segment_duration,
        "caption": None,
        "beat": None,
        "volume": 1.0,
        "transcript_text": None,
        "words": None,
        "audio_events": None,
        "speaker_count": None,
    }

    # Transcribe video files
    if file_type == "video" and auto_fill_captions:
        transcript = _transcribe_video(file_path, edit_dir, language, num_speakers)
        if transcript:
            clip["transcript_text"] = transcript.get("text")
            clip["words"] = transcript.get("words")
            clip["audio_events"] = transcript.get("audio_events")
            clip["speaker_count"] = transcript.get("speaker_count")
            # Auto-generate caption from first meaningful phrase
            caption = _generate_caption(transcript)
            if caption:
                clip["caption"] = caption

    # Auto-assign beat labels
    if auto_fill_beats:
        clip["beat"] = _assign_beat(index, total_files)

    # For images, derive caption from filename
    if file_type == "image" and not clip["caption"]:
        clip["caption"] = _caption_from_filename(file_path)

    return clip


def _transcribe_video(
    video_path: Path,
    edit_dir: Path,
    language: Optional[str],
    num_speakers: Optional[int],
) -> Optional[Dict[str, Any]]:
    """Call video-use's transcribe.py to transcribe a video, then parse
    the transcript JSON into structured data."""
    # Check if video-use is available
    if not os.path.isfile(TRANSCRIBE_SCRIPT):
        logger.warning("video-use transcribe.py not found at %s, skipping transcription", TRANSCRIBE_SCRIPT)
        return None

    # Build command
    cmd = [sys.executable, TRANSCRIBE_SCRIPT, str(video_path), "--edit-dir", str(edit_dir)]
    if language:
        cmd.extend(["--language", language])
    if num_speakers:
        cmd.extend(["--num-speakers", str(num_speakers)])

    try:
        logger.info("Transcribing %s via video-use...", video_path.name)
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,  # 5 min timeout
            env=_subprocess_env_with_media_tools(),
        )
        if result.returncode != 0:
            logger.warning("Transcription failed for %s: %s", video_path.name, result.stderr[:500])
            return None
    except subprocess.TimeoutExpired:
        logger.warning("Transcription timed out for %s", video_path.name)
        return None
    except Exception as exc:
        logger.warning("Transcription error for %s: %s", video_path.name, exc)
        return None

    # Parse transcript JSON
    transcript_path = edit_dir / "transcripts" / f"{video_path.stem}.json"
    if not transcript_path.exists():
        logger.warning("Transcript JSON not found at %s", transcript_path)
        return None

    try:
        data = json.loads(transcript_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Failed to parse transcript JSON: %s", exc)
        return None

    return _parse_transcript(data)


def _parse_transcript(data: Dict[str, Any]) -> Dict[str, Any]:
    """Parse a Scribe transcript JSON into structured data."""
    words_raw = data.get("words", [])
    words = []
    audio_events = []
    speakers = set()
    full_text_parts = []

    for w in words_raw:
        wtype = w.get("type", "word")
        text = (w.get("text") or "").strip()
        if not text:
            continue
        start = w.get("start")
        end = w.get("end")
        speaker = w.get("speaker_id")

        if wtype == "audio_event":
            audio_events.append(text)
            full_text_parts.append(f"({text})")
        elif wtype == "word":
            words.append({
                "text": text,
                "start": start,
                "end": end,
                "speaker": speaker,
            })
            full_text_parts.append(text)
            if speaker:
                speakers.add(speaker)

    full_text = " ".join(full_text_parts)
    full_text = full_text.replace(" ,", ",").replace(" .", ".").replace(" (", " (")

    return {
        "text": full_text,
        "words": words,
        "audio_events": audio_events,
        "speaker_count": len(speakers) if speakers else None,
    }


def _generate_caption(transcript: Dict[str, Any]) -> Optional[str]:
    """Generate a short caption from the first meaningful phrase in the transcript."""
    words = transcript.get("words", [])
    if not words:
        return None

    # Take first 8-15 words as caption, break at phrase boundary
    phrase_words = []
    prev_end = None
    for w in words[:20]:
        start = w.get("start", 0)
        end = w.get("end", 0)
        # Break on silence > 0.5s
        if prev_end and start - prev_end > 0.5 and len(phrase_words) >= 4:
            break
        phrase_words.append(w["text"])
        prev_end = end
        if len(phrase_words) >= 12:
            break

    caption = " ".join(phrase_words)
    return caption if caption.strip() else None


def _assign_beat(index: int, total: int) -> str:
    """Assign a narrative beat label based on position in the timeline."""
    if total <= 1:
        return BEAT_LABELS[0]
    # Map index to beat label proportionally
    position = index / max(total - 1, 1)
    beat_idx = int(position * (len(BEAT_LABELS) - 1))
    return BEAT_LABELS[min(beat_idx, len(BEAT_LABELS) - 1)]


def _caption_from_filename(path: Path) -> Optional[str]:
    """Derive a human-readable caption from a filename."""
    stem = path.stem
    # Remove common prefixes/suffixes
    for prefix in ("IMG_", "DSC_", "clip_", "video_"):
        if stem.lower().startswith(prefix.lower()):
            stem = stem[len(prefix):]
    # Replace underscores/dashes with spaces
    stem = stem.replace("_", " ").replace("-", " ").strip()
    return stem if stem else None


def _get_duration(path: Path) -> float:
    """Get media duration in seconds via ffprobe."""
    ffprobe = _ffprobe_path()
    try:
        result = subprocess.run(
            [ffprobe, "-v", "quiet", "-print_format", "json", "-show_format", str(path)],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode == 0:
            data = json.loads(result.stdout)
            return float(data.get("format", {}).get("duration", 0))
    except Exception:
        pass
    return 0.0


def _ffprobe_path() -> str:
    for candidate in _media_tool_candidates(
        env_var="FFPROBE_PATH",
        tool_name="ffprobe.exe",
        hyperframes_parts=(
            "ffprobe-static@3.1.0",
            "node_modules",
            "ffprobe-static",
            "bin",
            "win32",
            "x64",
            "ffprobe.exe",
        ),
    ):
        if candidate and os.path.isfile(str(candidate)):
            return str(candidate)
    return "ffprobe"


def _ffmpeg_path() -> str:
    for candidate in _media_tool_candidates(
        env_var="FFMPEG_PATH",
        tool_name="ffmpeg.exe",
        hyperframes_parts=("ffmpeg-static@5.3.0", "node_modules", "ffmpeg-static", "ffmpeg.exe"),
    ):
        if candidate and os.path.isfile(str(candidate)):
            return str(candidate)
    return "ffmpeg"


def _media_tool_candidates(env_var: str, tool_name: str, hyperframes_parts: Tuple[str, ...]) -> List[Path | str | None]:
    workspace_root = Path(config.PROJECT_ROOT).parent
    return [
        os.getenv(env_var),
        Path(config.PROJECT_ROOT) / "tools" / tool_name,
        workspace_root / "video-use" / ".venv" / "Scripts" / tool_name,
        workspace_root / "video-edit-agent" / ".python_packages" / "static_ffmpeg" / "bin" / "win32" / tool_name,
        workspace_root / "hyperframes" / "node_modules" / ".bun" / Path(*hyperframes_parts),
        Path(config.PROJECT_ROOT) / "hyperframes" / "node_modules" / ".bun" / Path(*hyperframes_parts),
    ]


def _subprocess_env_with_media_tools() -> Dict[str, str]:
    env = {**os.environ, "PYTHONUTF8": "1"}
    tool_dirs = []
    for tool_path in (_ffmpeg_path(), _ffprobe_path()):
        if tool_path in {"ffmpeg", "ffprobe"}:
            continue
        tool_dirs.append(str(Path(tool_path).parent))

    if tool_dirs:
        existing_path = env.get("PATH", "")
        unique_dirs = list(dict.fromkeys(tool_dirs))
        env["PATH"] = os.pathsep.join([*unique_dirs, existing_path])
    return env


def _detect_mood(clips: List[Dict[str, Any]]) -> str:
    """Detect content mood from transcript analysis for effect suggestions."""
    has_laughter = False
    has_applause = False
    has_multiple_speakers = False

    for clip in clips:
        events = clip.get("audio_events") or []
        if any("laugh" in e.lower() for e in events):
            has_laughter = True
        if any("applause" in e.lower() or "clap" in e.lower() for e in events):
            has_applause = True
        if (clip.get("speaker_count") or 0) > 1:
            has_multiple_speakers = True

    if has_applause:
        return "energetic"
    if has_laughter:
        return "playful"
    if has_multiple_speakers:
        return "dramatic"
    return "calm"


def _build_summary(
    clips: List[Dict[str, Any]],
    total_duration: float,
    mood: str,
    goal: Optional[str],
) -> str:
    """Build a text summary of the analysis."""
    video_count = sum(1 for c in clips if c["file_type"] == "video")
    image_count = sum(1 for c in clips if c["file_type"] == "image")
    audio_count = sum(1 for c in clips if c["file_type"] == "audio")
    transcribed = sum(1 for c in clips if c.get("transcript_text"))

    parts = [
        f"分析完成：{video_count}个视频、{image_count}张图片、{audio_count}个音频",
        f"总时长约{total_duration:.1f}秒",
        f"成功转录{transcribed}个视频",
        f"内容风格：{mood}",
    ]
    if goal:
        parts.append(f"编辑目标：{goal}")
    return "，".join(parts) + "。"
