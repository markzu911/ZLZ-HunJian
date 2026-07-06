from pydantic import BaseModel, Field


class DeleteMaterialGroupRequest(BaseModel):
    upload_id: str = Field(..., description="Upload job id (material group id)")
    materials_dir: str = Field(..., description="Materials directory path to delete")


class DeleteMaterialGroupResponse(BaseModel):
    success: bool = Field(..., description="Whether deletion was successful")
    message: str = Field(..., description="Result message")
    upload_id: str = Field(..., description="Deleted upload job id")
    materials_dir: str = Field(..., description="Deleted materials directory")
    deleted_files_count: int = Field(default=0, description="Number of files deleted")
