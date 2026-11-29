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

    return {
        "last_update_id": last_update_id,
        "subjects": subjects,
        "homeworks": homeworks,
    }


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


def add_homework(
    data: dict[str, Any],
    text: str,
    subject: str | None = None,
    photo_file_id: str | None = None,
    source_message_id: int | None = None,
    pending_choices: list[str] | None = None,
) -> dict[str, Any]:
    """Create and append a new homework item."""
    item: dict[str, Any] = {
        "id": next_homework_id(data),
        "subject": subject,
        "text": text,
        "status": "active",
        "created_at": now_msk().isoformat(timespec="seconds"),
        "done_at": None,
    }
    if photo_file_id:
        item["photo_file_id"] = photo_file_id
    if source_message_id is not None:
        item["source_message_id"] = source_message_id
    if pending_choices:
        item["pending_choices"] = pending_choices

    data.setdefault("homeworks", []).append(item)
    return item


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
