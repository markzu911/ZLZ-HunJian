"""Schema for HyperFrames optimization endpoints."""

from pydantic import BaseModel, Field
from typing import Any, Dict, List, Optional


class HyperFramesOptimizeRequest(BaseModel):
    draft_url: str = Field(..., description="Draft URL of the already-created CapCut draft to optimize")
    job_id: Optional[str] = Field(default=None, description="AI Mix job id. Reads plan.json and optimizes selected material videos when available.")
    style: str = Field(default="cinematic visual packaging, crisp motion graphics, orange accents", description="Visual packaging style directive")
    width: int = Field(default=1080, ge=1, description="Canvas width")
    height: int = Field(default=1920, ge=1, description="Canvas height")
    overlay_clips: Optional[List[dict]] = Field(default=None, description="Explicit visual accent specs only. AI Mix jobs no longer derive HyperFrames overlays from subtitles.")
    quality: str = Field(default="standard", description="Render quality: 'draft', 'standard', or 'high'")
    auto_add_to_draft: bool = Field(default=True, description="Automatically add rendered optimized material clips to the draft as video clips")


class OverlayResult(BaseModel):
    overlay_path: str = Field(default="", description="Path to the rendered overlay video file")
    optimized_video_path: Optional[str] = Field(default=None, description="Path to the rendered full optimized MP4 material clip")
    composition_path: Optional[str] = Field(default=None, description="Path to the generated HTML composition")
    render_log_path: Optional[str] = Field(default=None, description="Path to the HyperFrames render log")
    preprocess_log_path: Optional[str] = Field(default=None, description="Path to the FFmpeg preprocessing log for material clips")
    beat: Optional[str] = Field(default=None, description="Beat label for this overlay")
    timestamp: float = Field(default=0.0, description="Start time in the output timeline")
    duration: float = Field(default=0.0, description="Overlay duration in seconds")
    start_us: Optional[int] = Field(default=None, description="Start time in the output timeline, microseconds")
    end_us: Optional[int] = Field(default=None, description="End time in the output timeline, microseconds")
    duration_us: Optional[int] = Field(default=None, description="Duration in microseconds")
    source_path: Optional[str] = Field(default=None, description="Original source media path")
    rendered: bool = Field(default=False, description="Whether HyperFrames rendered this overlay to a video file")
    render_error: Optional[str] = Field(default=None, description="Render failure reason")
    added_to_draft: bool = Field(default=False, description="Whether this overlay was added to the CapCut draft")
    add_error: Optional[str] = Field(default=None, description="Draft insertion failure reason")
    design: Optional[Dict[str, Any]] = Field(default=None, description="Material animation design data used to build the HTML")


class HyperFramesOptimizeResponse(BaseModel):
    success: bool = Field(default=True, description="Whether the optimization succeeded")
    work_dir: str = Field(..., description="Working directory for HyperFrames outputs")
    composition_path: Optional[str] = Field(default=None, description="Path to the generated HTML composition file")
    overlays: List[OverlayResult] = Field(default_factory=list, description="Rendered overlay results")
    optimized_videos: List[OverlayResult] = Field(default_factory=list, description="Rendered full MP4 material clip results")
    draft_url: Optional[str] = Field(default=None, description="Updated draft URL (if overlays were added)")
    message: str = Field(default="", description="Status message")
