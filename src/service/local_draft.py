import json
import os
import re
import shutil
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

import config
from exceptions import CustomException, CustomError
from src.utils.draft_downloader import trigger_directory_scan_with_robocopy
from src.utils.logger import logger


_DRAFT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,64}$")
_SETTINGS_PATH = os.path.join(config.PROJECT_ROOT, "config", "local_settings.json")


def get_local_config() -> dict:
    return {
        "draft_save_path": _get_draft_save_path(),
        "download_url": config.DOWNLOAD_URL,
    }


def update_local_config(draft_save_path: Optional[str] = None) -> dict:
    settings = _load_settings()
    if draft_save_path is not None:
        clean_path = os.path.abspath(os.path.expanduser(draft_save_path.strip()))
        if not clean_path:
            raise CustomException(CustomError.PARAM_VALIDATION_FAILED, "draft_save_path is empty")
        os.makedirs(clean_path, exist_ok=True)
        settings["draft_save_path"] = clean_path
        config.DRAFT_SAVE_PATH = clean_path
    _save_settings(settings)
    return get_local_config()


def install_draft(
    draft_url: Optional[str] = None,
    draft_id: Optional[str] = None,
    target_dir: Optional[str] = None,
) -> dict:
    resolved_draft_id = _resolve_draft_id(draft_url=draft_url, draft_id=draft_id)
    source_dir = _safe_child_dir(config.DRAFT_DIR, resolved_draft_id)
    if not os.path.isdir(source_dir):
        logger.info("draft source dir does not exist: %s", source_dir)
        raise CustomException(CustomError.INVALID_DRAFT_URL)

    target_root = os.path.abspath(os.path.expanduser(target_dir or _get_draft_save_path()))
    installed_path = os.path.abspath(os.path.join(target_root, resolved_draft_id))
    os.makedirs(target_root, exist_ok=True)

    shutil.copytree(source_dir, installed_path, dirs_exist_ok=True)
    _rewrite_installed_draft_paths(source_dir, installed_path)
    trigger_directory_scan_with_robocopy(installed_path)

    logger.info("Installed local draft %s to %s", resolved_draft_id, installed_path)
    return {
        "draft_id": resolved_draft_id,
        "target_dir": target_root,
        "installed_path": installed_path,
        "success": True,
    }


def _resolve_draft_id(draft_url: Optional[str], draft_id: Optional[str]) -> str:
    value = (draft_id or "").strip()
    if not value and draft_url:
        parsed = urlparse(draft_url.strip())
        values = parse_qs(parsed.query).get("draft_id")
        value = values[0].strip() if values else ""

    if not value or not _DRAFT_ID_RE.match(value):
        raise CustomException(CustomError.INVALID_DRAFT_URL)
    return value


def _get_draft_save_path() -> str:
    settings = _load_settings()
    path = settings.get("draft_save_path") or config.DRAFT_SAVE_PATH
    config.DRAFT_SAVE_PATH = path
    return path


def _load_settings() -> dict:
    try:
        if os.path.isfile(_SETTINGS_PATH):
            with open(_SETTINGS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Failed to load local settings: %s", exc)
    return {}


def _save_settings(settings: dict) -> None:
    os.makedirs(os.path.dirname(_SETTINGS_PATH), exist_ok=True)
    with open(_SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump(settings, f, ensure_ascii=False, indent=2)


def _safe_child_dir(root: str, child: str) -> str:
    root_abs = os.path.abspath(root)
    child_abs = os.path.abspath(os.path.join(root_abs, child))
    if os.path.commonpath([root_abs, child_abs]) != root_abs:
        raise CustomException(CustomError.INVALID_DRAFT_URL)
    return child_abs


def _rewrite_installed_draft_paths(source_dir: str, installed_path: str) -> None:
    source_abs = os.path.abspath(source_dir)
    target_abs = os.path.abspath(installed_path)
    for filename in ("draft_content.json", "draft_info.json"):
        file_path = os.path.join(target_abs, filename)
        if not os.path.isfile(file_path):
            continue
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            data = _rewrite_value(data, source_abs, target_abs)
            with open(file_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed to rewrite installed draft JSON paths: %s, %s", file_path, exc)


def _rewrite_value(value: Any, source_abs: str, target_abs: str) -> Any:
    if isinstance(value, dict):
        return {key: _rewrite_value(item, source_abs, target_abs) for key, item in value.items()}
    if isinstance(value, list):
        return [_rewrite_value(item, source_abs, target_abs) for item in value]
    if isinstance(value, str):
        return _rewrite_path_string(value, source_abs, target_abs)
    return value


def _rewrite_path_string(value: str, source_abs: str, target_abs: str) -> str:
    candidates = (
        source_abs,
        source_abs.replace("\\", "/"),
    )
    for prefix in candidates:
        if value == prefix:
            return target_abs
        prefix_with_slash = prefix.rstrip("/\\") + ("/" if "/" in prefix else "\\")
        if value.startswith(prefix_with_slash):
            suffix = value[len(prefix_with_slash):].replace("/", os.sep).replace("\\", os.sep)
            return os.path.join(target_abs, suffix)
    return value
