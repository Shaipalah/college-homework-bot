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
    fetch_subjects_only,
    get_tomorrow_schedule,
)
from storage import (
    DEFAULT_DATA_FILE,
    add_homework,
    find_homework,
    fuzzy_match_subject,
    get_active_homeworks,
    load_data,
    mark_homework_done,
    now_msk,
    save_data,
    subjects_match,
)
from telegram_client import TelegramClient


def _truncate(text: str, max_len: int = 42) -> str:
    single = re.sub(r"\s+", " ", text).strip()
    if len(single) <= max_len:
        return single
    return single[: max_len - 1].rstrip() + "…"


def _format_hw_line(hw: dict[str, Any]) -> str:
    subj = hw.get("subject") or "Без предмета"
    photo_badge = "📷 " if hw.get("photo_file_id") else ""
    text = str(hw.get("text") or "").strip()
    return f"• <b>{html.escape(subj)}</b>: {photo_badge}{html.escape(text)}"


def _build_done_keyboard(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not items:
        return None
    rows: list[list[dict[str, str]]] = []
    for hw in items:
        subj = hw.get("subject") or "Без предмета"
        label = _truncate(f"✅ Сделано: {subj} — {hw.get('text', '')}", max_len=48)
        rows.append([{"text": label, "callback_data": f"d:{hw['id']}"}])
    return {"inline_keyboard": rows}


def _build_subject_keyboard(hw_id: str, subjects: list[str]) -> dict[str, Any]:
    rows = [
        [{"text": subj[:60], "callback_data": f"s:{hw_id}:{idx}"}]
        for idx, subj in enumerate(subjects)
    ]
    return {"inline_keyboard": rows}


def _try_split_subject_and_task(raw_text: str) -> tuple[str, str] | None:
    if ":" not in raw_text:
        return None
    head, tail = raw_text.split(":", 1)
    head = head.strip()
    tail = tail.strip()
    if not head or not tail or "\n" in head or len(head) > 80:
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


def _send_help(tg: TelegramClient, chat_id: int | str) -> None:
    msg = (
        "<b>Бот учёта домашних заданий</b>\n\n"
        "• Напиши <code>Предмет: текст задания</code> — предмет определится автоматически.\n"
        "• Отправь просто текст или фото с подписью — пришлю кнопки для выбора предмета.\n"
        "• /all — список всех невыполненных заданий.\n"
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
    data_changed = False
    tomorrow_requested = False
    max_update_id = last_id

    # Track done callbacks to update keyboards and send a single concise summary.
    done_messages_to_prune: dict[tuple[int | str, int], tuple[dict[str, Any] | None, set[str]]] = {}
    newly_completed: list[dict[str, Any]] = []

    for upd in updates:
        upd_id = int(upd["update_id"])
        if upd_id > max_update_id:
            max_update_id = upd_id

        if "callback_query" in upd:
            cq = upd["callback_query"]
            from_id = cq.get("from", {}).get("id")
            cq_id = str(cq.get("id", ""))
            if from_id != allowed_user_id:
                print(f"Ignored callback_query from unauthorized user {from_id}.")
                continue

            cb_data = str(cq.get("data") or "")
            cq_msg = cq.get("message") or {}
            msg_chat_id = cq_msg.get("chat", {}).get("id", allowed_user_id)
            msg_id = cq_msg.get("message_id")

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
                            hw["subject"] = chosen
                            hw.pop("pending_choices", None)
                            data_changed = True
                            tg.answer_callback_query(cq_id, f"✅ Предмет: {chosen}")
                            photo_badge = "📷 " if hw.get("photo_file_id") else ""
                            updated_text = (
                                f"📝 Сохранено по предмету <b>{html.escape(chosen)}</b>:\n"
                                f"{photo_badge}{html.escape(str(hw.get('text', '')))}"
                            )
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
                hw, changed = mark_homework_done(data, hw_id)
                if hw is None:
                    tg.answer_callback_query(cq_id, "Задание не найдено.")
                elif not changed:
                    tg.answer_callback_query(cq_id, "Уже отмечено выполненным ✅")
                    if msg_id is not None:
                        key = (msg_chat_id, int(msg_id))
                        entry = done_messages_to_prune.setdefault(
                            key, (cq_msg.get("reply_markup"), set())
                        )
                        entry[1].add(hw_id)
                else:
                    data_changed = True
                    newly_completed.append(hw)
                    tg.answer_callback_query(cq_id, "✅ Отмечено выполненным!")
                    if msg_id is not None:
                        key = (msg_chat_id, int(msg_id))
                        entry = done_messages_to_prune.setdefault(
                            key, (cq_msg.get("reply_markup"), set())
                        )
                        entry[1].add(hw_id)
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
        raw_text = (msg.get("text") or msg.get("caption") or "").strip()
        photos = msg.get("photo") or []
        photo_file_id = str(photos[-1]["file_id"]) if photos else None

        if not raw_text and not photo_file_id:
            continue

        cmd = raw_text.split()[0].split("@")[0].lower() if raw_text.startswith("/") else ""
        if cmd in {"/start", "/help"}:
            _send_help(tg, chat_id)
            continue
        if cmd == "/all":
            _send_all_homeworks(tg, chat_id, data)
            continue
        if cmd == "/tomorrow":
            tomorrow_requested = True
            continue

        # Regular homework message (text or photo+caption)
        subjects, subjects_changed = _ensure_subjects(data, group_name)
        if subjects_changed:
            data_changed = True

        task_text = raw_text or "[Фото без подписи]"
        photo_badge = "📷 " if photo_file_id else ""
        matched_subject: str | None = None

        split_res = _try_split_subject_and_task(raw_text) if raw_text else None
        if split_res and subjects:
            subj_query, candidate_task = split_res
            matched_subject = fuzzy_match_subject(subj_query, subjects)
            if matched_subject:
                task_text = candidate_task

        if matched_subject:
            add_homework(
                data,
                text=task_text,
                subject=matched_subject,
                photo_file_id=photo_file_id,
                source_message_id=msg_id,
            )
            data_changed = True
            tg.send_message(
                chat_id,
                f"📝 Сохранено по предмету <b>{html.escape(matched_subject)}</b>:\n"
                f"{photo_badge}{html.escape(task_text)}",
                reply_to_message_id=msg_id,
            )
        else:
            hw = add_homework(
                data,
                text=task_text,
                subject=None,
                photo_file_id=photo_file_id,
                source_message_id=msg_id,
                pending_choices=list(subjects) if subjects else None,
            )
            data_changed = True
            if subjects:
                tg.send_message(
                    chat_id,
                    f"📚 Выбери предмет для задания:\n<i>{photo_badge}{html.escape(_truncate(task_text, 200))}</i>",
                    reply_markup=_build_subject_keyboard(hw["id"], subjects),
                    reply_to_message_id=msg_id,
                )
            else:
                tg.send_message(
                    chat_id,
                    f"📝 Задание сохранено без предмета (список предметов пока недоступен):\n"
                    f"{photo_badge}{html.escape(task_text)}",
                    reply_to_message_id=msg_id,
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

    try:
        info = get_tomorrow_schedule(tomorrow, group_name)
    except Exception as exc:
        print(f"Error fetching schedule for tomorrow: {exc}", file=sys.stderr)
        tg.send_message(
            chat_id,
            f"⚠️ Не удалось получить расписание с rgkript.ru на {date_label}.\n"
            f"Посмотреть все долги вручную: /all",
        )
        return False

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

    if tomorrow.weekday() == 6 or (not slots and not replacement_notes):
        tg.send_message(
            chat_id,
            f"📅 <b>Завтра: {html.escape(day_name)}, {date_label}</b>\nПар нет 🎉",
        )
        return data_changed

    lines: list[str] = [
        f"📅 <b>Завтра: {html.escape(day_name)}, {date_label}</b> (группа {html.escape(group_name)})",
    ]
    if week_header:
        lines.append(f"<i>{html.escape(week_header)}</i>")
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
    changed_summary = False

    if args.mode == "summary" or tomorrow_requested:
        changed_summary = send_tomorrow_summary(tg, data, allowed_user_id, group_name)

    if changed_sync or changed_summary:
        save_data(data, DEFAULT_DATA_FILE)
        print(f"Saved {DEFAULT_DATA_FILE}.")
    else:
        print("No changes to data/homework.json.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
