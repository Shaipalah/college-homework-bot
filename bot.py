from __future__ import annotations

import argparse
import html
import os
import re
import sys
from datetime import timedelta
from typing import Any

from schedule_parser import (
    DEFAULT_GROUP,
    build_schedule_from_cache,
    fetch_subjects_only,
    get_tomorrow_schedule,
    serialize_schedule_cache,
)
from storage import (
    DEFAULT_DATA_FILE,
    add_or_merge_parts,
    assign_homework_subject,
    describe_attachments,
    find_homework,
    find_part_by_message_id,
    fuzzy_match_subject,
    get_active_homeworks,
    get_homework_attachments,
    load_data,
    mark_all_homeworks_done,
    mark_homework_done,
    now_msk,
    save_data,
    subjects_match,
    update_homework_parts_batch,
)
from telegram_client import TelegramClient

SUBJECT_CONTEXT_TTL_SECONDS = 300
CACHE_FALLBACK_NOTICE = "⚠️ Сайт rgkript.ru недоступен, расписание взято из кэша"


def _truncate(text: str, max_len: int = 42) -> str:
    single = re.sub(r"\s+", " ", text).strip()
    if len(single) <= max_len:
        return single
    return single[: max_len - 1].rstrip() + "…"


def _format_attachment_badges(atts: list[dict[str, Any]]) -> str:
    if not atts:
        return ""
    photos = sum(1 for a in atts if a.get("type") == "photo")
    docs = sum(1 for a in atts if a.get("type") == "document")
    badges: list[str] = []
    if photos:
        badges.append("📷" if photos == 1 else f"📷×{photos}")
    if docs:
        badges.append("📎" if docs == 1 else f"📎×{docs}")
    return (" ".join(badges) + " ") if badges else ""


def _attachment_badges(hw: dict[str, Any]) -> str:
    return _format_attachment_badges(get_homework_attachments(hw))


def _format_hw_line(hw: dict[str, Any]) -> str:
    subj = hw.get("subject") or "Без предмета"
    badges = _attachment_badges(hw)
    text = str(hw.get("text") or "").strip()
    return f"• <b>{html.escape(subj)}</b>: {badges}{html.escape(text)}"


def _build_done_keyboard(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not items:
        return None
    rows: list[list[dict[str, str]]] = []
    for hw in items:
        subj = hw.get("subject") or "Без предмета"
        label = _truncate(f"✅ Сделано: {subj} — {hw.get('text', '')}", max_len=48)
        rows.append([{"text": label, "callback_data": f"d:{hw['id']}"}])
    return {"inline_keyboard": rows}


def _build_single_done_keyboard(hw: dict[str, Any]) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [{"text": "✅ Сделано", "callback_data": f"d:{hw['id']}"}]
        ]
    }


def _build_media_caption(hw: dict[str, Any], max_len: int = 1024) -> str:
    subj = hw.get("subject") or "Без предмета"
    text = str(hw.get("text") or "").strip()
    prefix_html = f"📚 <b>[{html.escape(subj)}]</b> "
    budget = max_len - len(prefix_html)
    if budget <= 0:
        return html.escape(f"📚 [{subj}]")[:max_len]
    if len(html.escape(text)) <= budget:
        return prefix_html + html.escape(text)
    cut = text
    while cut and len(html.escape(cut + "…")) > budget:
        step = max(1, len(cut) // 10)
        cut = cut[:-step]
    return prefix_html + html.escape((cut.rstrip() + "…") if cut else "…")


def _send_homework_attachments(
    tg: TelegramClient,
    chat_id: int | str,
    homeworks: list[dict[str, Any]],
) -> None:
    """Send attached photos and documents for each homework with caption and Done button."""
    for hw in homeworks:
        atts = get_homework_attachments(hw)
        if not atts:
            continue
        caption = _build_media_caption(hw)
        markup = _build_single_done_keyboard(hw)
        for att in atts:
            file_id = att.get("file_id")
            if not file_id:
                continue
            att_type = att.get("type")
            try:
                if att_type == "photo":
                    tg.send_photo(chat_id, str(file_id), caption=caption, reply_markup=markup)
                elif att_type == "document":
                    tg.send_document(chat_id, str(file_id), caption=caption, reply_markup=markup)
            except Exception as exc:
                print(
                    f"Warning: failed to send {att_type} for homework {hw.get('id')}: {exc}",
                    file=sys.stderr,
                )


def _build_subject_keyboard(hw_id: str, subjects: list[str]) -> dict[str, Any]:
    rows = [
        [{"text": subj[:60], "callback_data": f"s:{hw_id}:{idx}"}]
        for idx, subj in enumerate(subjects)
    ]
    return {"inline_keyboard": rows}


def _try_split_subject_and_task(
    raw_text: str,
    allow_empty_tail: bool = False,
) -> tuple[str, str] | None:
    if ":" not in raw_text:
        return None
    head, tail = raw_text.split(":", 1)
    head = head.strip()
    tail = tail.strip()
    if not head or "\n" in head or len(head) > 80:
        return None
    if not allow_empty_tail and not tail:
        return None
    if head.lower() in {"http", "https", "ftp"}:
        return None
    return head, tail


def _ensure_subjects(data: dict[str, Any], group_name: str) -> tuple[list[str], bool]:
    """Return cached subjects or fetch from rgkript.ru if empty. Returns (subjects, changed)."""
    cached: list[str] = data.get("subjects") or []
    if cached:
        return cached, False
    try:
        fresh = fetch_subjects_only(group_name)
    except Exception as exc:
        print(f"Warning: failed to fetch subjects from rgkript.ru ({exc})", file=sys.stderr)
        return [], False
    if fresh:
        data["subjects"] = fresh
        return fresh, True
    return [], False


def _send_all_homeworks(tg: TelegramClient, chat_id: int | str, data: dict[str, Any]) -> None:
    active = get_active_homeworks(data)
    if not active:
        tg.send_message(chat_id, "🎉 Активных долгов нет! Все задания выполнены.")
        return

    # Telegram inline keyboards allow up to 100 buttons per message; chunk at 30 for readability.
    chunk_size = 30
    total = len(active)
    for start in range(0, total, chunk_size):
        chunk = active[start : start + chunk_size]
        header = (
            f"📚 <b>Активные домашние задания ({total}):</b>\n"
            if start == 0
            else f"📚 <b>Продолжение списка ({start + 1}–{start + len(chunk)}):</b>\n"
        )
        lines = [header] + [_format_hw_line(hw) for hw in chunk]
        tg.send_message(
            chat_id,
            "\n".join(lines),
            reply_markup=_build_done_keyboard(chunk),
        )

    _send_homework_attachments(tg, chat_id, active)


def _clear_all_homeworks(tg: TelegramClient, chat_id: int | str, data: dict[str, Any]) -> bool:
    had_ctx = "subject_context" in data
    completed = mark_all_homeworks_done(data)
    if not completed:
        tg.send_message(chat_id, "🎉 Активных долгов нет — завершать нечего.")
        return had_ctx
    lines = [f"🧹 <b>Все активные долги завершены ({len(completed)}):</b>"] + [
        _format_hw_line(hw) for hw in completed
    ]
    tg.send_message(chat_id, "\n".join(lines))
    return True


def _send_help(tg: TelegramClient, chat_id: int | str) -> None:
    msg = (
        "<b>Бот учёта домашних заданий</b>\n\n"
        "• Напиши <code>Предмет: текст задания</code> — предмет определится автоматически.\n"
        "• Повторные сообщения по тому же предмету добавляются в общий долг.\n"
        "• Отправь текст, фото или документ (PDF, DOCX и т.д.) — при необходимости пришлю кнопки выбора предмета.\n"
        "• Редактирование сообщения автоматически обновляет задание.\n"
        "• /all — список всех невыполненных заданий.\n"
        "• /clear (или /doneall) — завершить и очистить все активные долги.\n"
        "• /tomorrow — расписание на завтра с учётом замен и долги по завтрашним парам."
    )
    tg.send_message(chat_id, msg)


def _prune_inline_keyboard(
    original_markup: dict[str, Any] | None,
    removed_hw_ids: set[str],
) -> dict[str, Any]:
    if not original_markup:
        return {"inline_keyboard": []}
    new_rows: list[list[dict[str, Any]]] = []
    for row in original_markup.get("inline_keyboard", []):
        kept_row = [
            btn
            for btn in row
            if not (
                isinstance(btn.get("callback_data"), str)
                and btn["callback_data"].startswith("d:")
                and btn["callback_data"][2:] in removed_hw_ids
            )
        ]
        if kept_row:
            new_rows.append(kept_row)
    return {"inline_keyboard": new_rows}


def _extract_message_content(msg: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    """Extract text/caption and optional photo or document attachment from a Telegram message."""
    raw_text = (msg.get("text") or msg.get("caption") or "").strip()
    attachment: dict[str, Any] | None = None
    photos = msg.get("photo") or []
    doc = msg.get("document")
    if photos:
        attachment = {
            "type": "photo",
            "file_id": str(photos[-1]["file_id"]),
            "file_name": None,
        }
    elif isinstance(doc, dict) and doc.get("file_id"):
        file_name = str(doc.get("file_name") or "").strip() or None
        attachment = {
            "type": "document",
            "file_id": str(doc["file_id"]),
            "file_name": file_name,
        }
    return raw_text, attachment


def _resolve_task_and_subject(
    raw_text: str,
    attachment: dict[str, Any] | None,
    subjects: list[str],
) -> tuple[str, str | None]:
    """Resolve storage text and optional matched subject from message content."""
    task_text = raw_text.strip()
    matched_subject: str | None = None
    split_res = _try_split_subject_and_task(raw_text, allow_empty_tail=True) if raw_text else None
    if split_res and subjects:
        subj_query, candidate_task = split_res
        matched_subject = fuzzy_match_subject(subj_query, subjects)
        if matched_subject:
            task_text = candidate_task
    return task_text, matched_subject


def _format_parts_summary(part_specs: list[dict[str, Any]]) -> str:
    """Format concise summary text for one or more newly received parts."""
    texts = [str(p.get("text") or "").strip() for p in part_specs if str(p.get("text") or "").strip()]
    if texts:
        return texts[0] if len(texts) == 1 else texts[0] + "".join(f"\n• {t}" for t in texts[1:])
    atts = [p["attachment"] for p in part_specs if p.get("attachment")]
    return describe_attachments(atts)


def _is_uncaptioned_media_event(ev: dict[str, Any]) -> bool:
    items = ev.get("items") or []
    return bool(items) and all(it.get("attachment") is not None and not it.get("raw_text") for it in items)


def _has_upcoming_uncaptioned_media(
    events: list[dict[str, Any]],
    start_idx: int,
    header_date: int | None,
    subjects: list[str],
) -> bool:
    """Check if a pending uncaptioned media event follows within TTL before another subject header."""
    if not isinstance(header_date, int):
        return False
    for nxt in events[start_idx + 1 :]:
        kind = nxt.get("kind")
        if kind not in {"single", "album"}:
            continue
        nxt_items = nxt.get("items") or []
        nxt_date = nxt_items[0].get("date") if nxt_items else None
        if isinstance(nxt_date, int) and nxt_date - header_date > SUBJECT_CONTEXT_TTL_SECONDS:
            return False
        if _is_uncaptioned_media_event(nxt):
            return True
        for it in nxt_items:
            _, subj = _resolve_task_and_subject(it.get("raw_text", ""), it.get("attachment"), subjects)
            if subj:
                return False
    return False


def _coalesce_updates(
    updates: list[dict[str, Any]],
    allowed_user_id: int,
) -> tuple[list[dict[str, Any]], int]:
    """Group media_group_id updates and fold in-batch edited_messages before processing."""
    events: list[dict[str, Any]] = []
    in_batch_mg: dict[tuple[int | str, str], dict[str, Any]] = {}
    in_batch_msg_index: dict[int, tuple[dict[str, Any], int]] = {}
    in_batch_edited_mg: dict[tuple[int | str, str], dict[str, Any]] = {}
    max_update_id = 0

    for upd in updates:
        upd_id = int(upd["update_id"])
        if upd_id > max_update_id:
            max_update_id = upd_id

        if "callback_query" in upd:
            cq = upd["callback_query"]
            from_id = cq.get("from", {}).get("id")
            if from_id != allowed_user_id:
                print(f"Ignored callback_query from unauthorized user {from_id}.")
                continue
            events.append({"kind": "callback", "cq": cq})
            continue

        if "edited_message" in upd:
            edited_msg = upd["edited_message"]
            from_id = edited_msg.get("from", {}).get("id")
            if from_id != allowed_user_id:
                print(f"Ignored edited_message from unauthorized user {from_id}.")
                continue
            chat_id = edited_msg.get("chat", {}).get("id", allowed_user_id)
            msg_id = edited_msg.get("message_id")
            raw_text, attachment = _extract_message_content(edited_msg)
            if not raw_text and attachment is None:
                continue

            if msg_id in in_batch_msg_index:
                target_ev, item_idx = in_batch_msg_index[msg_id]
                target_ev["items"][item_idx]["raw_text"] = raw_text
                target_ev["items"][item_idx]["attachment"] = attachment
                continue

            mg_raw = edited_msg.get("media_group_id")
            mg_id = str(mg_raw) if mg_raw else None
            edit_item = {
                "msg_id": msg_id,
                "date": edited_msg.get("date"),
                "raw_text": raw_text,
                "attachment": attachment,
                "media_group_id": mg_id,
            }
            if mg_id:
                key = (chat_id, mg_id)
                if key in in_batch_edited_mg:
                    existing_items = in_batch_edited_mg[key]["items"]
                    replaced = False
                    for i, prev in enumerate(existing_items):
                        if prev["msg_id"] == msg_id:
                            existing_items[i] = edit_item
                            replaced = True
                            break
                    if not replaced:
                        existing_items.append(edit_item)
                else:
                    ev = {
                        "kind": "edited_album",
                        "chat_id": chat_id,
                        "media_group_id": mg_id,
                        "items": [edit_item],
                    }
                    in_batch_edited_mg[key] = ev
                    events.append(ev)
            else:
                events.append({"kind": "edited_single", "chat_id": chat_id, "items": [edit_item]})
            continue

        msg = upd.get("message")
        if not msg:
            continue

        from_id = msg.get("from", {}).get("id")
        if from_id != allowed_user_id:
            print(f"Ignored message from unauthorized user {from_id}.")
            continue

        chat_id = msg.get("chat", {}).get("id", allowed_user_id)
        msg_id = msg.get("message_id")
        raw_text, attachment = _extract_message_content(msg)
        if not raw_text and attachment is None:
            continue

        cmd = raw_text.split()[0].split("@")[0].lower() if raw_text.startswith("/") else ""
        if cmd in {"/start", "/help", "/all", "/tomorrow", "/clear", "/doneall"}:
            events.append({"kind": "command", "cmd": cmd, "chat_id": chat_id})
            continue

        mg_raw = msg.get("media_group_id")
        mg_id = str(mg_raw) if mg_raw else None
        item = {
            "msg_id": msg_id,
            "date": msg.get("date"),
            "raw_text": raw_text,
            "attachment": attachment,
            "media_group_id": mg_id,
        }
        if mg_id:
            key = (chat_id, mg_id)
            if key in in_batch_mg:
                ev = in_batch_mg[key]
                ev["items"].append(item)
                if msg_id is not None:
                    in_batch_msg_index[msg_id] = (ev, len(ev["items"]) - 1)
            else:
                ev = {
                    "kind": "album",
                    "chat_id": chat_id,
                    "media_group_id": mg_id,
                    "items": [item],
                }
                in_batch_mg[key] = ev
                if msg_id is not None:
                    in_batch_msg_index[msg_id] = (ev, 0)
                events.append(ev)
        else:
            ev = {"kind": "single", "chat_id": chat_id, "items": [item]}
            if msg_id is not None:
                in_batch_msg_index[msg_id] = (ev, 0)
            events.append(ev)

    return events, max_update_id


def _handle_callback_query(
    tg: TelegramClient,
    data: dict[str, Any],
    cq: dict[str, Any],
    allowed_user_id: int,
    done_messages_to_prune: dict[tuple[int | str, int], tuple[dict[str, Any] | None, set[str]]],
    newly_completed: list[dict[str, Any]],
) -> bool:
    cq_id = str(cq.get("id", ""))
    cb_data = str(cq.get("data") or "")
    cq_msg = cq.get("message") or {}
    msg_chat_id = cq_msg.get("chat", {}).get("id", allowed_user_id)
    msg_id = cq_msg.get("message_id")
    changed = False

    if cb_data.startswith("s:"):
        parts = cb_data.split(":", 2)
        if len(parts) == 3:
            hw_id, idx_str = parts[1], parts[2]
            hw = find_homework(data, hw_id)
            try:
                idx = int(idx_str)
            except ValueError:
                idx = -1

            if hw is not None:
                choices = hw.get("pending_choices") or data.get("subjects") or []
                if 0 <= idx < len(choices):
                    chosen = choices[idx]
                    result_hw, merged = assign_homework_subject(data, hw_id, chosen)
                    changed = True
                    tg.answer_callback_query(cq_id, f"✅ Предмет: {chosen}")
                    assert result_hw is not None
                    badges = _attachment_badges(result_hw)
                    action_line = (
                        f"➕ Добавлено к долгу по предмету <b>{html.escape(chosen)}</b>:"
                        if merged
                        else f"📝 Сохранено по предмету <b>{html.escape(chosen)}</b>:"
                    )
                    updated_text = f"{action_line}\n{badges}{html.escape(str(result_hw.get('text', '')))}"
                    if msg_id is not None:
                        edited = tg.edit_message_text(
                            msg_chat_id,
                            msg_id,
                            updated_text,
                            reply_markup={"inline_keyboard": []},
                        )
                        if not edited:
                            tg.send_message(msg_chat_id, updated_text)
                    else:
                        tg.send_message(msg_chat_id, updated_text)
                else:
                    tg.answer_callback_query(cq_id, "Предмет не найден.")
            else:
                tg.answer_callback_query(cq_id, "Задание не найдено.")

    elif cb_data.startswith("d:"):
        hw_id = cb_data[2:]
        hw, done_changed = mark_homework_done(data, hw_id)
        if hw is None:
            tg.answer_callback_query(cq_id, "Задание не найдено.")
        elif not done_changed:
            tg.answer_callback_query(cq_id, "Уже отмечено выполненным ✅")
            if msg_id is not None:
                key = (msg_chat_id, int(msg_id))
                entry = done_messages_to_prune.setdefault(key, (cq_msg.get("reply_markup"), set()))
                entry[1].add(hw_id)
        else:
            changed = True
            newly_completed.append(hw)
            tg.answer_callback_query(cq_id, "✅ Отмечено выполненным!")
            if msg_id is not None:
                key = (msg_chat_id, int(msg_id))
                entry = done_messages_to_prune.setdefault(key, (cq_msg.get("reply_markup"), set()))
                entry[1].add(hw_id)

    return changed


def _handle_edited_event(
    tg: TelegramClient,
    data: dict[str, Any],
    ev: dict[str, Any],
    group_name: str,
) -> bool:
    items = ev["items"]
    chat_id = ev["chat_id"]
    mg_id = ev.get("media_group_id")

    subjects, subjects_changed = _ensure_subjects(data, group_name)
    changed = subjects_changed

    matched_subject: str | None = None
    updates_by_hw: dict[int, tuple[dict[str, Any], dict[int, tuple[str, dict[str, Any] | None]]]] = {}
    reply_target_msg_id: int | None = None

    for it in items:
        msg_id = it.get("msg_id")
        if reply_target_msg_id is None and msg_id is not None:
            reply_target_msg_id = msg_id
        task_text, subj = _resolve_task_and_subject(it["raw_text"], it["attachment"], subjects)
        if subj:
            matched_subject = subj
        found = find_part_by_message_id(data, msg_id)
        if found is None:
            print(f"Edited message {msg_id} not found in homeworks; ignoring.")
            continue
        hw, part_idx = found
        entry = updates_by_hw.setdefault(id(hw), (hw, {}))
        entry[1][part_idx] = (task_text, it["attachment"])

    if not updates_by_hw:
        return changed

    for hw, upd_map in updates_by_hw.values():
        dest_hw, moved, _ = update_homework_parts_batch(
            data,
            hw,
            updates_by_idx=upd_map,
            new_subject=matched_subject,
            media_group_id=mg_id,
        )
        changed = True
        subj_label = str(dest_hw.get("subject") or "Без предмета")
        atts = [att for _, att in upd_map.values() if att]
        badges = _format_attachment_badges(atts) if len(atts) <= 1 and not mg_id else _attachment_badges(dest_hw)
        texts = [t for t, _ in upd_map.values() if t]
        display_text = (
            texts[0] if len(texts) == 1 else (texts[0] + "".join(f"\n• {t}" for t in texts[1:]))
            if texts
            else str(dest_hw.get("text") or "")
        )
        prefix = (
            f"✏️ Задание обновлено и перенесено в <b>{html.escape(subj_label)}</b>:"
            if moved
            else f"✏️ Задание обновлено (<b>{html.escape(subj_label)}</b>):"
        )
        tg.send_message(
            chat_id,
            f"{prefix}\n{badges}{html.escape(display_text)}",
            reply_to_message_id=reply_target_msg_id,
        )

    return changed


def _resolve_active_subject_context(data: dict[str, Any], ev_date: int | None) -> tuple[str | None, bool]:
    """Return active subject from recent header if within TTL, pruning expired context."""
    ctx = data.get("subject_context")
    if not isinstance(ctx, dict):
        return None, False
    subj = str(ctx.get("subject") or "").strip()
    ctx_date = ctx.get("date")
    if not subj or not isinstance(ctx_date, int) or not isinstance(ev_date, int):
        return None, False
    age = ev_date - ctx_date
    if 0 <= age <= SUBJECT_CONTEXT_TTL_SECONDS:
        return subj, False
    if age > SUBJECT_CONTEXT_TTL_SECONDS:
        data.pop("subject_context", None)
        return None, True
    return None, False


def run_sync(
    tg: TelegramClient,
    data: dict[str, Any],
    allowed_user_id: int,
    group_name: str,
) -> tuple[bool, bool]:
    """
    Process pending Telegram updates.
    Returns (data_changed, tomorrow_command_triggered).
    """
    last_id = int(data.get("last_update_id") or 0)
    offset = last_id + 1 if last_id > 0 else None
    updates = tg.get_updates(offset=offset)

    if not updates:
        print("No new Telegram updates.")
        return False, False

    print(f"Fetched {len(updates)} Telegram update(s).")
    events, batch_max_id = _coalesce_updates(updates, allowed_user_id)
    max_update_id = max(last_id, batch_max_id)
    data_changed = False
    tomorrow_requested = False

    done_messages_to_prune: dict[tuple[int | str, int], tuple[dict[str, Any] | None, set[str]]] = {}
    newly_completed: list[dict[str, Any]] = []

    for ev_idx, ev in enumerate(events):
        kind = ev["kind"]

        if kind == "callback":
            if _handle_callback_query(
                tg, data, ev["cq"], allowed_user_id, done_messages_to_prune, newly_completed
            ):
                data_changed = True
            continue

        if kind == "command":
            cmd = ev["cmd"]
            chat_id = ev["chat_id"]
            if cmd in {"/start", "/help"}:
                _send_help(tg, chat_id)
            elif cmd == "/all":
                _send_all_homeworks(tg, chat_id, data)
            elif cmd in {"/clear", "/doneall"}:
                if _clear_all_homeworks(tg, chat_id, data):
                    data_changed = True
            elif cmd == "/tomorrow":
                tomorrow_requested = True
            continue

        if kind in {"edited_single", "edited_album"}:
            if _handle_edited_event(tg, data, ev, group_name):
                data_changed = True
            continue

        # single or album homework event
        items = ev["items"]
        chat_id = ev["chat_id"]
        first_msg_id = items[0]["msg_id"]
        ev_date = next((it.get("date") for it in items if isinstance(it.get("date"), int)), None)

        subjects, subjects_changed = _ensure_subjects(data, group_name)
        if subjects_changed:
            data_changed = True

        matched_subject: str | None = None
        part_specs: list[dict[str, Any]] = []
        for it in items:
            task_text, subj = _resolve_task_and_subject(it["raw_text"], it["attachment"], subjects)
            if subj:
                matched_subject = subj
            part_specs.append(
                {
                    "message_id": it["msg_id"],
                    "text": task_text,
                    "attachment": it["attachment"],
                    "media_group_id": it.get("media_group_id"),
                }
            )

        if matched_subject:
            if isinstance(ev_date, int):
                data["subject_context"] = {"subject": matched_subject, "date": ev_date}
                data_changed = True

            is_header_only = (
                len(part_specs) == 1
                and part_specs[0]["attachment"] is None
                and not str(part_specs[0]["text"]).strip()
            )
            if is_header_only:
                if not _has_upcoming_uncaptioned_media(events, ev_idx, ev_date, subjects):
                    tg.send_message(
                        chat_id,
                        f"📌 Предмет <b>{html.escape(matched_subject)}</b> выбран. "
                        f"Отправь фото или документы в течение 5 минут — привяжу автоматически.",
                        reply_to_message_id=first_msg_id,
                    )
                continue

            _, merged = add_or_merge_parts(data, part_specs, subject=matched_subject)
            data_changed = True
            atts = [p["attachment"] for p in part_specs if p.get("attachment")]
            badges = _format_attachment_badges(atts)
            summary = _format_parts_summary(part_specs)
            header = (
                f"➕ Добавлено к долгу по предмету <b>{html.escape(matched_subject)}</b>:"
                if merged
                else f"📝 Сохранено по предмету <b>{html.escape(matched_subject)}</b>:"
            )
            tg.send_message(
                chat_id,
                f"{header}\n{badges}{html.escape(summary)}",
                reply_to_message_id=first_msg_id,
            )
            continue

        # No explicit subject prefix in this message/album: check active 5-min header context for uncaptioned files.
        bound_subject: str | None = None
        if _is_uncaptioned_media_event(ev):
            bound_subject, ctx_pruned = _resolve_active_subject_context(data, ev_date)
            if ctx_pruned:
                data_changed = True

        if bound_subject:
            _, merged = add_or_merge_parts(data, part_specs, subject=bound_subject)
            data_changed = True
            atts = [p["attachment"] for p in part_specs if p.get("attachment")]
            badges = _format_attachment_badges(atts)
            summary = _format_parts_summary(part_specs)
            header = (
                f"➕ Добавлено к долгу по предмету <b>{html.escape(bound_subject)}</b>:"
                if merged
                else f"📝 Сохранено по предмету <b>{html.escape(bound_subject)}</b>:"
            )
            tg.send_message(
                chat_id,
                f"{header}\n{badges}{html.escape(summary)}",
                reply_to_message_id=first_msg_id,
            )
            continue

        # Unassigned homework (single or entire album with one button prompt)
        hw, _ = add_or_merge_parts(
            data,
            part_specs,
            subject=None,
            pending_choices=list(subjects) if subjects else None,
        )
        data_changed = True
        badges = _attachment_badges(hw)
        display_text = str(hw.get("text") or "")
        if subjects:
            tg.send_message(
                chat_id,
                f"📚 Выбери предмет для задания:\n<i>{badges}{html.escape(_truncate(display_text, 200))}</i>",
                reply_markup=_build_subject_keyboard(hw["id"], subjects),
                reply_to_message_id=first_msg_id,
            )
        else:
            tg.send_message(
                chat_id,
                f"📝 Задание сохранено без предмета (список предметов пока недоступен):\n"
                f"{badges}{html.escape(display_text)}",
                reply_to_message_id=first_msg_id,
            )

    for (msg_chat_id, msg_id), (orig_markup, removed_ids) in done_messages_to_prune.items():
        pruned = _prune_inline_keyboard(orig_markup, removed_ids)
        tg.edit_message_reply_markup(msg_chat_id, msg_id, reply_markup=pruned)

    if newly_completed:
        lines = ["✅ <b>Отмечено выполненным:</b>"] + [
            _format_hw_line(hw) for hw in newly_completed
        ]
        tg.send_message(allowed_user_id, "\n".join(lines))

    if max_update_id > last_id:
        data["last_update_id"] = max_update_id
        data_changed = True

    return data_changed, tomorrow_requested


def send_tomorrow_summary(
    tg: TelegramClient,
    data: dict[str, Any],
    chat_id: int | str,
    group_name: str,
) -> bool:
    """Fetch tomorrow's schedule + replacements and send due homeworks. Returns True if data changed."""
    tomorrow = now_msk().date() + timedelta(days=1)
    date_label = tomorrow.strftime("%d.%m.%Y")

    from_cache = False
    try:
        info = get_tomorrow_schedule(tomorrow, group_name)
    except Exception as exc:
        print(f"Error fetching schedule for tomorrow: {exc}", file=sys.stderr)
        info = build_schedule_from_cache(
            data.get("schedule_cache"),
            tomorrow,
            group_name,
            all_subjects=data.get("subjects"),
        )
        if info is None:
            tg.send_message(
                chat_id,
                f"⚠️ Не удалось получить расписание с rgkript.ru на {date_label}.\n"
                f"Посмотреть все долги вручную: /all",
            )
            return False
        from_cache = True

    data_changed = False
    all_subjects: list[str] = info.get("all_subjects") or []
    if all_subjects and all_subjects != data.get("subjects"):
        data["subjects"] = all_subjects
        data_changed = True

    day_name: str = info["day_name"]
    week_header: str = info.get("week_header") or ""
    slots = info["slots"]
    subjects_tomorrow: list[str] = info["subjects_tomorrow"]
    replacement_notes: list[str] = info["replacement_notes"]
    replacement_title: str | None = info["replacement_title"]

    schedule_by_day = info.get("schedule_by_day")
    if not from_cache and isinstance(schedule_by_day, dict) and schedule_by_day:
        new_cache = serialize_schedule_cache(schedule_by_day, week_header, group_name)
        old_cache = data.get("schedule_cache")
        if not isinstance(old_cache, dict) or (
            old_cache.get("group_name") != new_cache["group_name"]
            or old_cache.get("week_header") != new_cache["week_header"]
            or old_cache.get("days") != new_cache["days"]
        ):
            data["schedule_cache"] = new_cache
            data_changed = True

    if tomorrow.weekday() == 6 or (not slots and not replacement_notes):
        no_class_lines = [f"📅 <b>Завтра: {html.escape(day_name)}, {date_label}</b>"]
        if from_cache:
            no_class_lines.append(CACHE_FALLBACK_NOTICE)
        no_class_lines.append("Пар нет 🎉")
        tg.send_message(chat_id, "\n".join(no_class_lines))
        return data_changed

    lines: list[str] = [
        f"📅 <b>Завтра: {html.escape(day_name)}, {date_label}</b> (группа {html.escape(group_name)})",
    ]
    if week_header:
        lines.append(f"<i>{html.escape(week_header)}</i>")
    if from_cache:
        lines.append(CACHE_FALLBACK_NOTICE)
    lines.extend(["", "<b>Пары:</b>"])
    for slot in slots:
        lines.append(f"  {slot.slot_num}. <code>{html.escape(slot.time_str)}</code> — {html.escape(slot.display)}")

    if replacement_notes:
        lines.append("")
        title_str = html.escape(replacement_title or "Замены")
        lines.append(f"🔄 <b>{title_str}:</b>")
        for note in replacement_notes:
            lines.append(f"  • {html.escape(note)}")

    active = get_active_homeworks(data)
    due_tomorrow: list[dict[str, Any]] = []
    unassigned_count = 0
    for hw in active:
        hw_subj = hw.get("subject")
        if not hw_subj:
            unassigned_count += 1
            continue
        if any(subjects_match(str(hw_subj), sched_subj) for sched_subj in subjects_tomorrow):
            due_tomorrow.append(hw)

    lines.append("")
    if due_tomorrow:
        lines.append(f"📌 <b>Долги на завтра ({len(due_tomorrow)}):</b>")
        for hw in due_tomorrow:
            lines.append(_format_hw_line(hw))
    else:
        lines.append("✅ <b>На завтрашние пары долгов нет!</b>")

    other_active = len(active) - len(due_tomorrow)
    if other_active > 0 or unassigned_count > 0:
        lines.append("")
        lines.append(f"<i>Всего активных заданий: {len(active)} (список: /all)</i>")

    tg.send_message(
        chat_id,
        "\n".join(lines),
        reply_markup=_build_done_keyboard(due_tomorrow),
    )
    _send_homework_attachments(tg, chat_id, due_tomorrow)
    return data_changed


def main() -> int:
    parser = argparse.ArgumentParser(description="College homework Telegram bot")
    parser.add_argument(
        "--mode",
        choices=["sync", "summary"],
        required=True,
        help="sync: process Telegram updates; summary: sync + send tomorrow's due homeworks",
    )
    args = parser.parse_args()

    token = os.environ.get("TELEGRAM_TOKEN", "").strip()
    user_id_raw = os.environ.get("TELEGRAM_USER_ID", "").strip()
    group_name = os.environ.get("GROUP_NAME", DEFAULT_GROUP).strip() or DEFAULT_GROUP

    if not token or not user_id_raw:
        print("Error: TELEGRAM_TOKEN and TELEGRAM_USER_ID must be set.", file=sys.stderr)
        return 1

    try:
        allowed_user_id = int(user_id_raw)
    except ValueError:
        print("Error: TELEGRAM_USER_ID must be an integer.", file=sys.stderr)
        return 1

    tg = TelegramClient(token)
    data = load_data(DEFAULT_DATA_FILE)

    changed_sync, tomorrow_requested = run_sync(tg, data, allowed_user_id, group_name)
    if changed_sync:
        save_data(data, DEFAULT_DATA_FILE)
        print(f"Saved {DEFAULT_DATA_FILE} after sync.")

    changed_summary = False
    if args.mode == "summary" or tomorrow_requested:
        try:
            changed_summary = send_tomorrow_summary(tg, data, allowed_user_id, group_name)
        except Exception as exc:
            print(f"Error in send_tomorrow_summary: {exc}", file=sys.stderr)

    if changed_summary:
        save_data(data, DEFAULT_DATA_FILE)
        print(f"Saved {DEFAULT_DATA_FILE} after summary.")
    elif not changed_sync:
        print("No changes to data/homework.json.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
