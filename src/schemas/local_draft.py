from pydantic import BaseModel, Field
from typing import Any, Dict, List, Optional


class InstallDraftRequest(BaseModel):
    draft_url: Optional[str] = Field(default=None, description="Draft URL containing draft_id")
    draft_id: Optional[str] = Field(default=None, description="Draft id")
    target_dir: Optional[str] = Field(default=None, description="Jianying/CapCut draft root directory")


class InstallDraftResponse(BaseModel):
    draft_id: str = Field(..., description="Installed draft id")
    target_dir: str = Field(..., description="Jianying/CapCut draft root directory")
    installed_path: str = Field(..., description="Installed draft directory")
    success: bool = Field(default=True, description="Whether the install succeeded")


class UpdateLocalConfigRequest(BaseModel):
    draft_save_path: Optional[str] = Field(default=None, description="Backend configured Jianying/CapCut draft root")


class LocalConfigResponse(BaseModel):
    draft_save_path: str = Field(..., description="Backend configured Jianying/CapCut draft root")
    download_url: str = Field(..., description="Base URL used for generated draft file links")


class BuiltinAudioOption(BaseModel):
    id: str = Field(..., description="Configured built-in audio preset id")
    label: str = Field(..., description="Display label")
    configured: bool = Field(default=False, description="Whether this preset already has extracted material")


class BuiltinAudioOptionsResponse(BaseModel):
    options: List[BuiltinAudioOption] = Field(default_factory=list, description="Built-in audio options")
    config_path: str = Field(..., description="Config JSON path")


class WusoundVoiceStyle(BaseModel):
    id: str = Field(..., description="Wusound style id")
    label: str = Field(..., description="Wusound style display label")


class WusoundVoiceOption(BaseModel):
    id: str = Field(..., description="Wusound voice role id")
    label: str = Field(..., description="Wusound voice role display label")
    description: str = Field(default="", description="Voice role description")
    avatar: str = Field(default="", description="Voice role avatar URL")
    styles: List[WusoundVoiceStyle] = Field(default_factory=list, description="Available styles for this voice")
    raw: Dict[str, Any] = Field(default_factory=dict, description="Raw Wusound voice payload")


class WusoundVoiceOptionsResponse(BaseModel):
    configured: bool = Field(default=False, description="Whether WUSOUND_API_KEY is configured")
    options: List[WusoundVoiceOption] = Field(default_factory=list, description="Wusound voice role options")
    message: str = Field(default="", description="Status message")
    raw_count: int = Field(default=0, description="Raw voice count returned by Wusound")


class ExtractBuiltinAudioRequest(BaseModel):
    sample_draft_path: str = Field(..., description="Local Jianying draft directory containing built-in audio")


class ExtractBuiltinAudioResponse(BaseModel):
    config_path: str = Field(..., description="Updated config JSON path")
    updated: List[str] = Field(default_factory=list, description="Preset ids updated from the sample draft")
    options: List[BuiltinAudioOption] = Field(default_factory=list, description="Current built-in audio options")
