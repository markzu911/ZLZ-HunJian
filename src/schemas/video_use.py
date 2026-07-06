"""Schema for video-use material analysis endpoints."""

from pydantic import BaseModel, Field
from typing import Any, Dict, List, Optional

from src.schemas.edl_planner import VisualDescription


class AnalyzeMaterialsRequest(BaseModel):
    materials_dir: str = Field(..., description="Directory containing video/image/audio files to analyze")
    language: Optional[str] = Field(default=None, description="Optional ISO language code (e.g., 'zh', 'en'). Omit to auto-detect.")
    num_speakers: Optional[int] = Field(default=None, description="Optional number of speakers for diarization")
    target_duration: float = Field(default=30.0, ge=3.0, description="Target output duration in seconds for planning")
    width: int = Field(default=1080, ge=1, description="Output canvas width")
    height: int = Field(default=1920, ge=1, description="Output canvas height")
    analysis_goal: Optional[str] = Field(default=None, description="Editing goal, e.g., 'social media short video'")
    auto_fill_captions: bool = Field(default=True, description="Auto-generate caption text from transcript")
    auto_fill_beats: bool = Field(default=True, description="Auto-assign beat labels based on content analysis")
    use_glm_planner: bool = Field(default=False, description="Use GLM to turn analysis into a structured EDL")
    visual_descriptions: List[VisualDescription] = Field(
        default_factory=list,
        description="Optional frame/shot descriptions used by the GLM EDL planner",
    )
    glm_model: Optional[str] = Field(default=None, description="GLM model name")
    glm_api_base: Optional[str] = Field(default=None, description="GLM OpenAI-compatible API base")
    glm_api_key: Optional[str] = Field(default=None, description="GLM API key; omit to use GLM_API_KEY")
    glm_temperature: Optional[float] = Field(default=None, ge=0.0, le=2.0, description="GLM planner temperature; omit to use backend config")


class TranscriptWord(BaseModel):
    text: str = Field(..., description="Word text")
    start: float = Field(..., description="Start time in seconds")
    end: float = Field(..., description="End time in seconds")
    speaker: Optional[Any] = Field(default=None, description="Speaker label if diarized (may be string or int from API)")


class AnalyzedClip(BaseModel):
    path: str = Field(..., description="File path")
    file_type: str = Field(..., description="'video', 'image', or 'audio'")
    duration: float = Field(default=0.0, description="Duration in seconds")
    start: float = Field(default=0.0, description="Suggested start time in output timeline")
    end: float = Field(default=0.0, description="Suggested end time in output timeline")
    source_start: Optional[float] = Field(default=None, description="Suggested source in-point in seconds")
    source_end: Optional[float] = Field(default=None, description="Suggested source out-point in seconds")
    caption: Optional[str] = Field(default=None, description="Auto-generated caption text")
    beat: Optional[str] = Field(default=None, description="Auto-assigned beat label")
    volume: float = Field(default=1.0, description="Suggested volume")
    reason: Optional[str] = Field(default=None, description="Planner reason for choosing this clip")
    transcript_text: Optional[str] = Field(default=None, description="Full transcript text for this clip")
    words: Optional[List[TranscriptWord]] = Field(default=None, description="Word-level timestamps")
    audio_events: Optional[List[str]] = Field(default=None, description="Detected audio events (laughter, applause, etc.)")
    speaker_count: Optional[int] = Field(default=None, description="Number of speakers detected")


class AnalyzeMaterialsResponse(BaseModel):
    job_id: str = Field(..., description="Analysis job id")
    work_dir: str = Field(..., description="Working directory for analysis outputs")
    analysis_path: str = Field(..., description="Path to analysis JSON file")
    clips: List[AnalyzedClip] = Field(default_factory=list, description="Analyzed clips with auto-filled data")
    total_duration: float = Field(default=0.0, description="Total planned duration")
    summary: str = Field(default="", description="Text summary of the analysis")
    suggested_effects: List[str] = Field(default_factory=list, description="Suggested effect names")
    suggested_filters: List[str] = Field(default_factory=list, description="Suggested filter names")
    edl: Optional[Dict[str, Any]] = Field(default=None, description="GLM-generated normalized EDL")
    planner_model: Optional[str] = Field(default=None, description="GLM model used for EDL planning")
    planner_path: Optional[str] = Field(default=None, description="Saved GLM EDL path")
    prompt_path: Optional[str] = Field(default=None, description="Saved GLM prompt input path")
    raw_response_path: Optional[str] = Field(default=None, description="Saved raw GLM response path")
