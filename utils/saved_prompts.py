from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any


CATEGORY = "chat_prompts"
FIELD = "saved_prompts"


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize_prompt(raw: Any, index: int = 0) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None

    name = str(raw.get("name") or "").strip()
    text = str(raw.get("text") or "")
    if not name and not text.strip():
        return None

    prompt_id = str(raw.get("id") or "").strip() or uuid.uuid4().hex
    updated_at = str(raw.get("updated_at") or "").strip() or _now_iso()
    try:
        sort_order = int(raw.get("sort_order", index))
    except Exception:
        sort_order = index

    return {
        "id": prompt_id,
        "name": name or "Untitled Prompt",
        "text": text,
        "is_starting_prompt": bool(raw.get("is_starting_prompt")),
        "sort_order": sort_order,
        "updated_at": updated_at,
    }


def normalize_prompts(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []

    prompts: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        prompt = normalize_prompt(item, index)
        if prompt is not None:
            prompts.append(prompt)

    prompts.sort(key=lambda item: (int(item.get("sort_order", 0)), str(item.get("name") or "").lower()))
    for index, prompt in enumerate(prompts):
        prompt["sort_order"] = index
    return prompts


def get_saved_prompts(config_manager) -> list[dict[str, Any]]:
    return normalize_prompts(config_manager.get_setting(CATEGORY, FIELD))


def set_saved_prompts(config_manager, prompts: list[dict[str, Any]]) -> None:
    normalized = normalize_prompts(prompts)
    stamp = _now_iso()
    for index, prompt in enumerate(normalized):
        prompt["sort_order"] = index
        prompt["updated_at"] = str(prompt.get("updated_at") or stamp)
    config_manager.set_setting(CATEGORY, FIELD, normalized)
    config_manager.save_settings()


def get_starting_prompts(config_manager) -> list[dict[str, Any]]:
    return [prompt for prompt in get_saved_prompts(config_manager) if prompt.get("is_starting_prompt")]


def find_prompt(config_manager, prompt_id: str) -> dict[str, Any] | None:
    needle = str(prompt_id or "").strip()
    for prompt in get_saved_prompts(config_manager):
        if prompt.get("id") == needle:
            return prompt
    return None
