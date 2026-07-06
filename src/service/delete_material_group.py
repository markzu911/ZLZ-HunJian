"""Delete material group and its associated files."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from src.utils.logger import logger
from exceptions import CustomError, CustomException


def delete_material_group(
    *,
    upload_id: str,
    materials_dir: str,
) -> dict[str, any]:
    """
    Delete a material group and all its associated files.

    Args:
        upload_id: The upload job id (material group id)
        materials_dir: Path to the materials directory to delete

    Returns:
        Dictionary with deletion result

    Raises:
        CustomException: If deletion fails
    """
    logger.info(f"Deleting material group: upload_id={upload_id}, materials_dir={materials_dir}")

    # Validate materials_dir path
    materials_path = Path(materials_dir).expanduser().resolve()

    if not materials_path.exists():
        logger.warning(f"Materials directory does not exist: {materials_dir}")
        raise CustomException(
            CustomError.PARAM_VALIDATION_FAILED,
            f"素材目录不存在：{materials_dir}"
        )

    if not materials_path.is_dir():
        logger.error(f"Materials path is not a directory: {materials_dir}")
        raise CustomException(
            CustomError.PARAM_VALIDATION_FAILED,
            f"路径不是目录：{materials_dir}"
        )

    # Safety check: only allow deletion within temp/uploads directory
    # This prevents accidental deletion of important directories
    materials_dir_str = str(materials_path).lower().replace("\\", "/")
    if "/temp/uploads/" not in materials_dir_str and "\\temp\\uploads\\" not in str(materials_path).lower():
        logger.error(f"Materials directory is outside allowed path: {materials_dir}")
        raise CustomException(
            CustomError.PARAM_VALIDATION_FAILED,
            f"只能删除 temp/uploads 目录下的素材组"
        )

    # Count files before deletion
    deleted_files_count = 0
    try:
        for item in materials_path.rglob("*"):
            if item.is_file():
                deleted_files_count += 1
    except Exception as exc:
        logger.warning(f"Failed to count files: {exc}")

    # Delete the directory and all its contents
    try:
        shutil.rmtree(materials_path)
        logger.info(f"Deleted materials directory: {materials_dir} ({deleted_files_count} files)")

        # Also try to delete the parent upload directory if it's empty
        parent_dir = materials_path.parent
        if parent_dir.exists() and parent_dir.is_dir():
            try:
                # Try to remove upload_manifest.json if exists
                manifest_file = parent_dir / "upload_manifest.json"
                if manifest_file.exists():
                    manifest_file.unlink()
                    logger.info(f"Deleted upload manifest: {manifest_file}")

                # Try to remove parent directory if empty
                if not list(parent_dir.iterdir()):
                    parent_dir.rmdir()
                    logger.info(f"Deleted empty parent directory: {parent_dir}")
            except Exception as exc:
                logger.warning(f"Failed to clean up parent directory: {exc}")

        return {
            "success": True,
            "message": f"素材组已删除，共删除 {deleted_files_count} 个文件",
            "upload_id": upload_id,
            "materials_dir": materials_dir,
            "deleted_files_count": deleted_files_count,
        }

    except Exception as exc:
        logger.error(f"Failed to delete materials directory: {exc}")
        raise CustomException(
            CustomError.PARAM_VALIDATION_FAILED,
            f"删除素材组失败：{str(exc)}"
        )
