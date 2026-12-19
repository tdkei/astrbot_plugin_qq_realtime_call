"""Validation and directory-import helpers for the profile editor page."""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from typing import Any

from .audio_validation import audio_duration_info, reference_duration_error
from .config_utils import as_float, as_str_list


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _path_ok(path_text: str) -> bool:
    if not path_text:
        return False
    try:
        return Path(path_text).is_file()
    except OSError:
        return False


def validate_profile_payload(
    profiles: Any,
    default_profiles: Any,
    emotion_refs: Any,
) -> tuple[list[dict[str, Any]], str, list[dict[str, Any]], list[str]]:
    """Validate WebUI payload.

    Returns normalized profiles, default string, the public emotion reference
    list, and errors. Emotion references are shared across instances and carry
    a ``match_instances`` multi-select (profile ids; empty means all instances).
    """

    errors: list[str] = []
    if not isinstance(profiles, list):
        return [], "", [], ["profiles 必须是列表"]
    if not isinstance(emotion_refs, list):
        return [], "", [], ["emotion_refs 必须是列表"]
    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(profiles):
        prefix = f"profile[{index}]"
        if not isinstance(raw, dict):
            errors.append(f"{prefix} 不是对象")
            continue
        profile_id = _text(raw.get("id"))
        if not profile_id:
            errors.append(f"{prefix} 的 id 不能为空")
        folded = profile_id.casefold()
        if profile_id and folded in seen_ids:
            errors.append(f"profile id「{profile_id}」重复")
        if profile_id:
            seen_ids.add(folded)
        prefix = f"profile「{profile_id or index}」"
        name = _text(raw.get("name")) or profile_id
        match_self_ids = as_str_list(raw.get("match_self_id", []))
        match_personas = as_str_list(raw.get("match_persona", []))
        gpt_path = _text(raw.get("gpt_weights_path"))
        sovits_path = _text(raw.get("sovits_weights_path"))
        if gpt_path and not _path_ok(gpt_path):
            errors.append(f"{prefix}：GPT 权重路径不存在：{gpt_path}")
        if sovits_path and not _path_ok(sovits_path):
            errors.append(f"{prefix}：SoVITS 权重路径不存在：{sovits_path}")

        normalized.append(
            {
                "__template_key": "profile",
                "id": profile_id,
                "name": name,
                "match_self_id": match_self_ids,
                "match_persona": match_personas,
                "gpt_weights_path": gpt_path,
                "sovits_weights_path": sovits_path,
            }
        )

    default_ids = as_str_list(default_profiles)
    for default_id in default_ids:
        if not any(
            _text(profile.get("id")).casefold() == default_id.casefold()
            for profile in normalized
        ):
            errors.append(f"default_profiles 指向不存在的 profile「{default_id}」")

    # profile id/name -> canonical id; both are accepted in match_instances.
    profile_lookup: dict[str, str] = {}
    for profile in normalized:
        canonical = _text(profile.get("id"))
        if not canonical:
            continue
        profile_lookup[canonical.casefold()] = canonical
        display_name = _text(profile.get("name")).casefold()
        if display_name and display_name not in profile_lookup:
            profile_lookup[display_name] = canonical

    normalized_refs: list[dict[str, Any]] = []
    for ref_index, reference in enumerate(emotion_refs):
        ref_prefix = f"emotion_refs[{ref_index}]"
        if not isinstance(reference, dict):
            errors.append(f"{ref_prefix} 不是对象")
            continue
        ref_name = _text(reference.get("name"))
        if not ref_name:
            errors.append(f"{ref_prefix} 的 name 不能为空")
        ref_path = _text(reference.get("ref_audio_path"))
        prompt_text = _text(reference.get("prompt_text"))
        if not ref_path:
            errors.append(f"{ref_prefix} 的参考音频路径不能为空")
        elif not _path_ok(ref_path):
            errors.append(f"{ref_prefix} 的参考音频不存在：{ref_path}")
        else:
            duration_error = reference_duration_error(ref_path)
            if duration_error:
                errors.append(
                    f"{ref_prefix}（{ref_name or '未命名'}）：{duration_error}"
                )
        if not prompt_text:
            errors.append(f"{ref_prefix} 的 prompt_text 不能为空")
        prompt_lang = _text(reference.get("prompt_lang")) or "ja"
        speed = as_float(reference.get("speed_factor", 1.0), 1.0, 0.1, 5.0)
        canonical_instances: list[str] = []
        seen_instances: set[str] = set()
        for raw_instance in as_str_list(reference.get("match_instances", [])):
            canonical = profile_lookup.get(raw_instance.casefold())
            if canonical is None:
                errors.append(
                    f"{ref_prefix}（{ref_name or '未命名'}）的匹配实例不存在："
                    f"{raw_instance}"
                )
                continue
            folded = canonical.casefold()
            if folded in seen_instances:
                continue
            seen_instances.add(folded)
            canonical_instances.append(canonical)
        normalized_refs.append(
            {
                "__template_key": "emotion",
                "name": ref_name,
                "match_instances": canonical_instances,
                "keywords": as_str_list(reference.get("keywords", [])),
                "ref_audio_path": ref_path,
                "prompt_text": prompt_text,
                "prompt_lang": prompt_lang,
                "speed_factor": speed,
            }
        )

    # Within one instance the emotion name must be unique, otherwise the
    # classifier could not know which reference to use. The same name can be
    # reused for *different* instances (e.g. assistant_a 开心 and assistant_b 开心).
    def _check_duplicate_names(
        applicable: list[dict[str, Any]], label: str
    ) -> None:
        seen: set[str] = set()
        for ref in applicable:
            name = _text(ref.get("name")).casefold()
            if not name:
                continue
            if name in seen:
                errors.append(f"{label}的情绪名「{ref.get('name')}」重复")
            seen.add(name)

    _check_duplicate_names(
        [ref for ref in normalized_refs if not ref["match_instances"]],
        "所有实例通用",
    )
    for profile in normalized:
        profile_id = _text(profile.get("id"))
        if not profile_id:
            continue
        applicable = [
            ref
            for ref in normalized_refs
            if not ref["match_instances"]
            or profile_id in ref["match_instances"]
        ]
        _check_duplicate_names(applicable, f"实例「{profile_id}」")

    return normalized, ",".join(default_ids), normalized_refs, errors


def scan_import_candidates(
    audio_dir: str,
    all_txt_path: str,
    *,
    search: str = "",
    limit: int = 2000,
) -> dict[str, Any]:
    """Parse ``path|group|language|text`` rows into selectable emotion entries.

    Files are looked up by basename under the supplied audio directory. The
    caller decides which returned candidates to add to a profile.
    """

    directory = Path(_text(audio_dir)).expanduser()
    txt_path = Path(_text(all_txt_path)).expanduser()
    if not directory.is_dir():
        raise ValueError(f"参考音频目录不存在：{directory}")
    if not txt_path.is_file():
        raise ValueError(f"all.txt 不存在：{txt_path}")
    limit = max(1, min(int(limit or 2000), 5000))
    needle = _text(search).casefold()
    candidates: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    total = 0
    skipped = 0
    used_names: set[str] = set()
    try:
        lines = txt_path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError as exc:
        raise ValueError(f"无法读取 all.txt：{exc}") from exc

    for line_number, line in enumerate(lines, 1):
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        parts = text.split("|", 3)
        if len(parts) != 4:
            skipped += 1
            continue
        raw_path, group, language, prompt_text = (part.strip() for part in parts)
        prompt_text = _text(prompt_text)
        if not raw_path or not prompt_text:
            skipped += 1
            continue
        total += 1
        if needle and needle not in raw_path.casefold() and needle not in prompt_text.casefold():
            continue
        filename = PurePosixPath(raw_path.replace("\\", "/")).name
        if not filename:
            skipped += 1
            continue
        candidate_path = directory / filename
        exists = candidate_path.is_file()
        if exists:
            duration_info = audio_duration_info(candidate_path)
        else:
            duration_info = {
                "duration_seconds": None,
                "duration_ok": False,
                "duration_error": None,
            }
        dedupe_key = (filename.casefold(), prompt_text)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        stem = Path(filename).stem
        name = stem
        suffix = 2
        while name.casefold() in used_names:
            name = f"{stem}_{suffix}"
            suffix += 1
        used_names.add(name.casefold())
        candidates.append(
            {
                "name": name,
                "keywords": [],
                "ref_audio_path": str(candidate_path),
                "prompt_text": prompt_text,
                "prompt_lang": _text(language).lower() or "ja",
                "speed_factor": 1.0,
                "exists": exists,
                **duration_info,
                "filename": filename,
                "group": group,
                "line": line_number,
            }
        )
        if len(candidates) >= limit:
            break
    return {
        "candidates": candidates,
        "total_lines": total,
        "skipped": skipped,
        "returned": len(candidates),
        "limit": limit,
        "truncated": len(candidates) >= limit,
        "audio_dir": str(directory),
        "all_txt": str(txt_path),
    }


def normalize_profile_id(value: Any) -> str:
    """Small helper shared by UI/JS payload tests."""

    return re.sub(r"[^a-zA-Z0-9_-]+", "-", _text(value)).strip("-") or "profile"


def migrate_legacy_emotion_refs(
    profiles: Any,
    global_refs: Any,
) -> list[dict[str, Any]]:
    """Build the editor's shared list from v1.3 per-profile refs.

    v1.3 stored emotion refs inside each profile. If no profile has legacy
    refs, the global list is returned unchanged. When legacy refs exist and
    the global list has no explicit assignments yet, their union becomes the
    shared list with ``match_instances=[profile_id]``. The live config is
    migrated separately, but this keeps opening an older config in the page
    coherent until the user saves it.
    """

    if not isinstance(profiles, list) or not isinstance(global_refs, list):
        return [dict(item) for item in global_refs if isinstance(item, dict)] if isinstance(global_refs, list) else []
    if any(isinstance(ref, dict) and ref.get("match_instances") for ref in global_refs):
        return [dict(item) for item in global_refs if isinstance(item, dict)]
    migrated: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    for profile in profiles:
        if not isinstance(profile, dict):
            continue
        profile_id = _text(profile.get("id"))
        refs = profile.get("emotion_refs") or []
        if not isinstance(refs, list):
            continue
        for ref in refs:
            if not isinstance(ref, dict):
                continue
            value = {k: v for k, v in ref.items() if k != "__template_key"}
            value["__template_key"] = "emotion"
            value["match_instances"] = [profile_id] if profile_id else []
            signature = (
                profile_id,
                value.get("name"),
                value.get("ref_audio_path"),
                value.get("prompt_text"),
                value.get("prompt_lang"),
                value.get("speed_factor"),
            )
            if signature in seen:
                continue
            seen.add(signature)
            migrated.append(value)
    if not migrated:
        return [dict(item) for item in global_refs if isinstance(item, dict)]
    return migrated
