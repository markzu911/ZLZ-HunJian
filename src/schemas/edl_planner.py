from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class VisualDescription(BaseModel):
    path: Optional[str] = Field(default=None, description="Material path this visual note belongs to")
    timestamp: Optional[float] = Field(default=None, ge=0.0, description="Source timestamp in seconds")
    description: str = Field(..., description="Natural-language visual description")


class PlanEdlWithGlmRequest(BaseModel):
    analysis_goal: Optional[str] = Field(default=None, description="User editing goal")
    target_duration: float = Field(default=30.0, ge=3.0, description="Target output duration in seconds")
    width: int = Field(default=1080, ge=1, description="Output canvas width")
    height: int = Field(default=1920, ge=1, description="Output canvas height")
    materials_dir: Optional[str] = Field(default=None, description="Directory containing materials")
    analysis: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Existing material analysis containing clips, transcripts, metadata, and optional visual descriptions",
    )
    materials: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Material records when analysis is not supplied",
    )
    visual_descriptions: List[VisualDescription] = Field(
        default_factory=list,
        description="Frame/shot descriptions supplied by the user or another analyzer",
    )
    approved_copy: Optional[str] = Field(default=None, description="User-edited copy/script to drive the EDL")
    content_brief: Optional[Dict[str, Any]] = Field(default=None, description="Content-analysis brief generated before EDL planning")
    model: Optional[str] = Field(default=None, description="GLM model name")
    api_base: Optional[str] = Field(default=None, description="GLM OpenAI-compatible API base")
    api_key: Optional[str] = Field(default=None, description="GLM API key; omit to use GLM_API_KEY")
    temperature: float = Field(default=0.2, ge=0.0, le=2.0, description="Planner temperature")


class PlanEdlWithGlmResponse(BaseModel):
    model: str = Field(..., description="Planner model used")
    edl: Dict[str, Any] = Field(..., description="Normalized editing decision list")
    clips: List[Dict[str, Any]] = Field(default_factory=list, description="Normalized timeline clips")
    summary: str = Field(default="", description="Planner summary")
    planner_path: Optional[str] = Field(default=None, description="Saved normalized EDL path")
    prompt_path: Optional[str] = Field(default=None, description="Saved prompt input path")
    raw_response_path: Optional[str] = Field(default=None, description="Saved raw model response path")
