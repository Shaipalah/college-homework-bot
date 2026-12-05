from __future__ import annotations

import difflib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

MSK_TZ = timezone(timedelta(hours=3))
DEFAULT_DATA_FILE = Path(__file__).resolve().parent / "data" / "homework.json"


def now_msk() -> datetime:
    return datetime.now(MSK_TZ)


def normalize_text(text: str) -> str:
    """Normalize text for fuzzy subject comparison."""
    cleaned = text.casefold().replace("ё", "е")
    cleaned = re.sub(r"[^\w\s]", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def load_data(path: Path = DEFAULT_DATA_FILE) -> dict[str, Any]:
    """Load persistent state from data/homework.json."""
    default_state: dict[str, Any] = {
        "last_update_id": 0,
        "subjects": [],
        "homeworks": [],
    }
    if not path.exists():
        return default_state

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default_state

    if not isinstance(raw, dict):
        return default_state

    last_update_id = raw.get("last_update_id", 0)
    if not isinstance(last_update_id, int) or last_update_id < 0:
        last_update_id = 0

    subjects = raw.get("subjects")
    if not isinstance(subjects, list):
        subjects = []
    subjects = [str(s) for s in subjects if isinstance(s, str) and s.strip()]

    homeworks = raw.get("homeworks")
    if not isinstance(homeworks, list):
        homeworks = []

    state: dict[str, Any] = {
        "last_update_id": last_update_id,
        "subjects": subjects,
        "homeworks": homeworks,
    }
    if isinstance(raw.get("schedule_cache"), dict):
        state["schedule_cache"] = raw["schedule_cache"]
    if isinstance(raw.get("subject_context"), dict):
        state["subject_context"] = raw["subject_context"]
    return state


def save_data(data: dict[str, Any], path: Path = DEFAULT_DATA_FILE) -> None:
    """Persist state atomically-formatted as UTF-8 JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    path.write_text(serialized, encoding="utf-8")


def next_homework_id(data: dict[str, Any]) -> str:
    """Generate the next short numeric string ID (fits easily in 64-byte callback_data)."""
    max_id = 0
    for hw in data.get("homeworks", []):
        try:
            max_id = max(max_id, int(hw.get("id", 0)))
        except (TypeError, ValueError):
            continue
    return str(max_id + 1)


def _normalize_attachment(att: Any) -> dict[str, Any] | None:
    """Normalize an attachment descriptor dict."""
    if not isinstance(att, dict):
        return None
    file_id = str(att.get("file_id") or "").strip()
    att_type = str(att.get("type") or "").strip()
    if not file_id or att_type not in {"photo", "document"}:
        return None
    file_name_raw = att.get("file_name")
    file_name = str(file_name_raw).strip() if file_name_raw else None
    return {
        "type": att_type,
        "file_id": file_id,
        "file_name": file_name,
    }


def get_homework_attachments(hw: dict[str, Any]) -> list[dict[str, Any]]:
    """Return normalized attachments from parts or legacy fields without mutating hw."""
    parts = hw.get("parts")
    if isinstance(parts, list) and parts:
        found: list[dict[str, Any]] = []
        for p in parts:
            if isinstance(p, dict):
                norm = _normalize_attachment(p.get("attachment"))
                if norm:
                    found.append(norm)
        return found

    atts = hw.get("attachments")
    if isinstance(atts, list) and atts:
        return [norm for norm in (_normalize_attachment(a) for a in atts) if norm]

    legacy_photo = hw.get("photo_file_id")
    if legacy_photo:
        return [{"type": "photo", "file_id": str(legacy_photo), "file_name": None}]
    return []


def describe_attachments(attachments: list[dict[str, Any]]) -> str:
    """Build a concise display label for a list of attachments when no text caption exists."""
    if not attachments:
        return ""
    labels: list[str] = []
    unnamed_docs = 0
    photos = 0
    for att in attachments:
        att_type = att.get("type")
        if att_type == "document":
            fname = str(att.get("file_name") or "").strip()
            if fname:
                labels.append(fname)
            else:
                unnamed_docs += 1
        elif att_type == "photo":
            photos += 1
    if unnamed_docs:
        labels.append("Документ" if unnamed_docs == 1 else f"Документы ({unnamed_docs} шт.)")
    if photos:
        labels.append("Фото" if photos == 1 else f"Фото ({photos} шт.)")
    return ", ".join(labels)


def _make_part(
    message_id: int | None,
    text: str,
    attachment: dict[str, Any] | None,
    media_group_id: str | None = None,
) -> dict[str, Any]:
    part: dict[str, Any] = {
        "message_id": message_id,
        "text": str(text or ""),
        "attachment": _normalize_attachment(attachment),
    }
    if media_group_id:
        part["media_group_id"] = str(media_group_id)
    return part


def ensure_homework_parts(hw: dict[str, Any]) -> list[dict[str, Any]]:
    """Ensure hw['parts'] exists and is normalized, migrating legacy entries in place."""
    raw_parts = hw.get("parts")
    if isinstance(raw_parts, list) and raw_parts:
        normalized: list[dict[str, Any]] = []
        for p in raw_parts:
            if not isinstance(p, dict):
                continue
            normalized.append(
                _make_part(
                    p.get("message_id"),
                    str(p.get("text") or ""),
                    p.get("attachment"),
                    p.get("media_group_id"),
                )
            )
        if normalized:
            hw["parts"] = normalized
            return normalized

    legacy_atts = get_homework_attachments(hw)
    first_att = legacy_atts[0] if legacy_atts else None
    parts: list[dict[str, Any]] = [
        _make_part(hw.get("source_message_id"), str(hw.get("text") or ""), first_att)
    ]
    for extra_att in legacy_atts[1:]:
        parts.append(_make_part(None, "", extra_att))
    hw["parts"] = parts
    return parts


def rebuild_homework_fields(hw: dict[str, Any]) -> dict[str, Any]:
    """Recompute combined text and attachments list from hw['parts']."""
    parts = ensure_homework_parts(hw)
    hw["attachments"] = [p["attachment"] for p in parts if p.get("attachment")]
    texts = [str(p.get("text") or "").strip() for p in parts if str(p.get("text") or "").strip()]
    if not texts:
        hw["text"] = describe_attachments(hw["attachments"]) if hw["attachments"] else ""
    elif len(texts) == 1:
        hw["text"] = texts[0]
    else:
        hw["text"] = texts[0] + "".join(f"\n• {t}" for t in texts[1:])

    hw.pop("photo_file_id", None)
    return hw


def find_active_homework_by_subject(data: dict[str, Any], subject: str) -> dict[str, Any] | None:
    """Return the first active (not done) homework matching subject, if any."""
    if not subject:
        return None
    for hw in get_active_homeworks(data):
        hw_subj = hw.get("subject")
        if hw_subj and (hw_subj == subject or subjects_match(str(hw_subj), subject)):
            return hw
    return None


def add_or_merge_parts(
    data: dict[str, Any],
    parts_specs: list[dict[str, Any]],
    subject: str | None = None,
    pending_choices: list[str] | None = None,
) -> tuple[dict[str, Any], bool]:
    """
    Add one or more parts (e.g. an album) to an existing active homework for subject,
    or create a new homework entry. Returns (homework_item, merged).
    """
    normalized_parts = [
        _make_part(
            spec.get("message_id"),
            str(spec.get("text") or ""),
            spec.get("attachment"),
            spec.get("media_group_id"),
        )
        for spec in parts_specs
    ]
    if subject:
        existing = find_active_homework_by_subject(data, subject)
        if existing is not None:
            parts = ensure_homework_parts(existing)
            parts.extend(normalized_parts)
            rebuild_homework_fields(existing)
            return existing, True

    item: dict[str, Any] = {
        "id": next_homework_id(data),
        "subject": subject,
        "text": "",
        "status": "active",
        "created_at": now_msk().isoformat(timespec="seconds"),
        "done_at": None,
        "parts": normalized_parts,
        "attachments": [],
    }
    if pending_choices:
        item["pending_choices"] = pending_choices

    rebuild_homework_fields(item)
    data.setdefault("homeworks", []).append(item)
    return item, False


def add_or_merge_homework(
    data: dict[str, Any],
    text: str,
    subject: str | None = None,
    attachment: dict[str, Any] | None = None,
    source_message_id: int | None = None,
    pending_choices: list[str] | None = None,
    media_group_id: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """
    Add a single part to an existing active homework for the same subject, or create a new entry.
    Returns (homework_item, merged).
    """
    return add_or_merge_parts(
        data,
        parts_specs=[
            {
                "message_id": source_message_id,
                "text": text,
                "attachment": attachment,
                "media_group_id": media_group_id,
            }
        ],
        subject=subject,
        pending_choices=pending_choices,
    )


def assign_homework_subject(
    data: dict[str, Any],
    hw_id: str,
    subject: str,
) -> tuple[dict[str, Any] | None, bool]:
    """
    Assign a subject to an unassigned homework, merging into an existing active debt if present.
    Returns (resulting_homework, merged).
    """
    hw = find_homework(data, hw_id)
    if hw is None:
        return None, False

    target = find_active_homework_by_subject(data, subject)
    if target is not None and target is not hw:
        src_parts = ensure_homework_parts(hw)
        dst_parts = ensure_homework_parts(target)
        dst_parts.extend(src_parts)
        rebuild_homework_fields(target)
        data["homeworks"] = [item for item in data.get("homeworks", []) if item is not hw]
        return target, True

    hw["subject"] = subject
    hw.pop("pending_choices", None)
    rebuild_homework_fields(hw)
    return hw, False


def find_part_by_message_id(
    data: dict[str, Any],
    message_id: int | None,
) -> tuple[dict[str, Any], int] | None:
    """Locate (homework, part_index) matching a Telegram source message_id."""
    if message_id is None:
        return None
    for hw in data.get("homeworks", []):
        parts = hw.get("parts")
        if isinstance(parts, list) and parts:
            for idx, part in enumerate(parts):
                if isinstance(part, dict) and part.get("message_id") == message_id:
                    return hw, idx
        elif hw.get("source_message_id") == message_id:
            ensure_homework_parts(hw)
            return hw, 0
    return None


def find_media_group_part_indices(hw: dict[str, Any], media_group_id: str | None) -> list[int]:
    """Return indices of all parts in hw sharing media_group_id."""
    if not media_group_id:
        return []
    parts = ensure_homework_parts(hw)
    target_mg = str(media_group_id)
    return [idx for idx, part in enumerate(parts) if str(part.get("media_group_id") or "") == target_mg]


def update_homework_parts_batch(
    data: dict[str, Any],
    hw: dict[str, Any],
    updates_by_idx: dict[int, tuple[str, dict[str, Any] | None]],
    new_subject: str | None = None,
    media_group_id: str | None = None,
) -> tuple[dict[str, Any], bool, bool]:
    """
    Apply text/attachment edits to one or more parts in hw.
    If new_subject differs from hw['subject'], move the edited parts (and all parts of
    media_group_id if set) into new_subject's active homework.
    Returns (resulting_homework, moved_subject, merged_into_existing).
    """
    parts = ensure_homework_parts(hw)
    for idx, (new_text, new_attachment) in updates_by_idx.items():
        if 0 <= idx < len(parts):
            parts[idx]["text"] = new_text
            parts[idx]["attachment"] = _normalize_attachment(new_attachment)
            if media_group_id and not parts[idx].get("media_group_id"):
                parts[idx]["media_group_id"] = str(media_group_id)

    old_subject = hw.get("subject")
    subject_changed = bool(
        new_subject
        and (
            not old_subject
            or (old_subject != new_subject and not subjects_match(str(old_subject), new_subject))
        )
    )

    if subject_changed:
        move_indices = set(updates_by_idx.keys())
        if media_group_id:
            move_indices.update(find_media_group_part_indices(hw, media_group_id))
        sorted_indices = sorted(i for i in move_indices if 0 <= i < len(parts))
        moved_specs = [parts[i] for i in sorted_indices]
        for idx in reversed(sorted_indices):
            parts.pop(idx)

        if not parts:
            data["homeworks"] = [item for item in data.get("homeworks", []) if item is not hw]
        else:
            rebuild_homework_fields(hw)

        dest_hw, merged = add_or_merge_parts(data, moved_specs, subject=new_subject)
        return dest_hw, True, merged

    rebuild_homework_fields(hw)
    return hw, False, False


def update_homework_part(
    data: dict[str, Any],
    hw: dict[str, Any],
    part_idx: int,
    new_text: str,
    new_attachment: dict[str, Any] | None,
    new_subject: str | None = None,
) -> tuple[dict[str, Any], bool, bool]:
    """
    Update a single part after edited_message, moving it (or its media group) if subject changed.
    Returns (resulting_homework, moved_subject, merged_into_existing).
    """
    parts = ensure_homework_parts(hw)
    mg_id = parts[part_idx].get("media_group_id") if 0 <= part_idx < len(parts) else None
    return update_homework_parts_batch(
        data,
        hw,
        updates_by_idx={part_idx: (new_text, new_attachment)},
        new_subject=new_subject,
        media_group_id=mg_id,
    )


def find_homework(data: dict[str, Any], hw_id: str) -> dict[str, Any] | None:
    for hw in data.get("homeworks", []):
        if str(hw.get("id")) == str(hw_id):
            return hw
    return None


def get_active_homeworks(data: dict[str, Any]) -> list[dict[str, Any]]:
    return [hw for hw in data.get("homeworks", []) if hw.get("status") == "active"]


def mark_homework_done(data: dict[str, Any], hw_id: str) -> tuple[dict[str, Any] | None, bool]:
    """Mark homework as done. Returns (item, changed)."""
    hw = find_homework(data, hw_id)
    if hw is None:
        return None, False
    if hw.get("status") == "done":
        return hw, False
    hw["status"] = "done"
    hw["done_at"] = now_msk().isoformat(timespec="seconds")
    hw.pop("pending_choices", None)
    return hw, True


def mark_all_homeworks_done(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Mark all active homeworks as done and clear active subject context. Returns completed items."""
    completed: list[dict[str, Any]] = []
    done_at = now_msk().isoformat(timespec="seconds")
    for hw in data.get("homeworks", []):
        if hw.get("status") == "active":
            hw["status"] = "done"
            hw["done_at"] = done_at
            hw.pop("pending_choices", None)
            completed.append(hw)
    data.pop("subject_context", None)
    return completed


def _score_subject_match(query: str, candidate: str) -> float:
    q = normalize_text(query)
    c = normalize_text(candidate)
    if not q or not c:
        return 0.0
    if q == c:
        return 1.0

    # Exact substring or word-prefix match (handles both short queries and 16-char truncated .xls names)
    if (q in c and len(q) >= 3) or (c in q and len(c) >= 6):
        shorter, longer = min(len(q), len(c)), max(len(q), len(c))
        return 0.90 + 0.05 * (shorter / longer)

    q_tokens = q.split()
    c_tokens = c.split()
    if q_tokens and c_tokens:
        prefix_hits = sum(
            1
            for qt in q_tokens
            if any(
                ct.startswith(qt)
                or (len(ct) >= 4 and qt.startswith(ct))
                or (len(qt) >= 3 and qt in ct)
                for ct in c_tokens
            )
        )
        if prefix_hits == len(q_tokens) or prefix_hits == len(c_tokens):
            return 0.85 + 0.05 * (prefix_hits / max(len(q_tokens), len(c_tokens), 1))

    # Sequence similarity (whole string and best token/window similarity)
    full_ratio = difflib.SequenceMatcher(None, q, c).ratio()
    best_token_ratio = 0.0
    if len(q_tokens) == 1:
        for ct in c_tokens:
            r = difflib.SequenceMatcher(None, q, ct).ratio()
            if r > best_token_ratio:
                best_token_ratio = r
    else:
        token_scores = [
            max((difflib.SequenceMatcher(None, qt, ct).ratio() for ct in c_tokens), default=0.0)
            for qt in q_tokens
        ]
        if token_scores:
            best_token_ratio = sum(token_scores) / len(token_scores)

    return max(full_ratio, best_token_ratio * 0.92)


def fuzzy_match_subject(
    query: str,
    subjects: list[str],
    threshold: float = 0.58,
) -> str | None:
    """Return the best matching subject from the list, or None if below threshold."""
    if not query.strip() or not subjects:
        return None

    best_subject: str | None = None
    best_score = 0.0
    for subj in subjects:
        score = _score_subject_match(query, subj)
        if score > best_score:
            best_score = score
            best_subject = subj

    if best_score >= threshold:
        return best_subject
    return None


def subjects_match(hw_subject: str, schedule_subject: str) -> bool:
    """Check whether a homework's subject corresponds to a scheduled/replacement subject."""
    h_norm = normalize_text(hw_subject)
    s_norm = normalize_text(schedule_subject)
    if not h_norm or not s_norm:
        return False
    if h_norm == s_norm:
        return True
    if (len(h_norm) >= 4 and h_norm in s_norm) or (len(s_norm) >= 4 and s_norm in h_norm):
        return True
    return _score_subject_match(hw_subject, schedule_subject) >= 0.72
