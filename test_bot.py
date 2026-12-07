from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import bot
import schedule_parser
import storage


class FakeTelegramClient:
    """In-memory mock of TelegramClient recording all outgoing calls."""

    def __init__(self, updates: list[dict[str, Any]] | None = None) -> None:
        self.updates: list[dict[str, Any]] = list(updates or [])
        self.sent_messages: list[dict[str, Any]] = []
        self.sent_photos: list[dict[str, Any]] = []
        self.sent_documents: list[dict[str, Any]] = []
        self.callback_answers: list[tuple[str, str]] = []
        self.edited_texts: list[dict[str, Any]] = []
        self.edited_markups: list[dict[str, Any]] = []

    def get_updates(self, offset: int | None = None) -> list[dict[str, Any]]:
        if offset is None:
            return list(self.updates)
        return [u for u in self.updates if int(u["update_id"]) >= offset]

    def send_message(
        self,
        chat_id: int | str,
        text: str,
        reply_markup: dict[str, Any] | None = None,
        reply_to_message_id: int | None = None,
    ) -> list[dict[str, Any]]:
        msg = {
            "message_id": 1000 + len(self.sent_messages),
            "chat_id": chat_id,
            "text": text,
            "reply_markup": reply_markup,
            "reply_to_message_id": reply_to_message_id,
        }
        self.sent_messages.append(msg)
        return [msg]

    def send_photo(
        self,
        chat_id: int | str,
        photo: str,
        caption: str = "",
        reply_markup: dict[str, Any] | None = None,
        reply_to_message_id: int | None = None,
    ) -> dict[str, Any]:
        item = {
            "chat_id": chat_id,
            "photo": photo,
            "caption": caption,
            "reply_markup": reply_markup,
            "reply_to_message_id": reply_to_message_id,
        }
        self.sent_photos.append(item)
        return item

    def send_document(
        self,
        chat_id: int | str,
        document: str,
        caption: str = "",
        reply_markup: dict[str, Any] | None = None,
        reply_to_message_id: int | None = None,
    ) -> dict[str, Any]:
        item = {
            "chat_id": chat_id,
            "document": document,
            "caption": caption,
            "reply_markup": reply_markup,
            "reply_to_message_id": reply_to_message_id,
        }
        self.sent_documents.append(item)
        return item

    def answer_callback_query(self, callback_query_id: str, text: str = "") -> None:
        self.callback_answers.append((callback_query_id, text))

    def edit_message_text(
        self,
        chat_id: int | str,
        message_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> bool:
        self.edited_texts.append(
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "text": text,
                "reply_markup": reply_markup,
            }
        )
        return True

    def edit_message_reply_markup(
        self,
        chat_id: int | str,
        message_id: int,
        reply_markup: dict[str, Any] | None = None,
    ) -> bool:
        self.edited_markups.append(
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "reply_markup": reply_markup,
            }
        )
        return True


def _base_data() -> dict[str, Any]:
    return {
        "last_update_id": 0,
        "subjects": [
            "Инженерная графи",
            "Математические м",
            "Основы электронн",
            "Физика",
        ],
        "homeworks": [],
    }


def _photo_msg(
    msg_id: int,
    file_id: str,
    date_ts: int = 1000,
    caption: str = "",
    media_group_id: str | None = None,
    user_id: int = 123,
) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "message_id": msg_id,
        "from": {"id": user_id},
        "chat": {"id": user_id},
        "date": date_ts,
        "photo": [{"file_id": file_id}],
    }
    if caption:
        msg["caption"] = caption
    if media_group_id is not None:
        msg["media_group_id"] = media_group_id
    return msg


def _doc_msg(
    msg_id: int,
    file_id: str,
    file_name: str,
    date_ts: int = 1000,
    caption: str = "",
    media_group_id: str | None = None,
    user_id: int = 123,
) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "message_id": msg_id,
        "from": {"id": user_id},
        "chat": {"id": user_id},
        "date": date_ts,
        "document": {"file_id": file_id, "file_name": file_name},
    }
    if caption:
        msg["caption"] = caption
    if media_group_id is not None:
        msg["media_group_id"] = media_group_id
    return msg


def _text_msg(
    msg_id: int,
    text: str,
    date_ts: int = 1000,
    user_id: int = 123,
) -> dict[str, Any]:
    return {
        "message_id": msg_id,
        "from": {"id": user_id},
        "chat": {"id": user_id},
        "date": date_ts,
        "text": text,
    }


class AlbumGroupingTests(unittest.TestCase):
    def test_album_with_caption_on_first_item_binds_all_photos(self) -> None:
        data = _base_data()
        updates = [
            {"update_id": 1, "message": _photo_msg(10, "p1", caption="Инженер: лист 1", media_group_id="g1")},
            {"update_id": 2, "message": _photo_msg(11, "p2", media_group_id="g1")},
            {"update_id": 3, "message": _photo_msg(12, "p3", media_group_id="g1")},
        ]
        tg = FakeTelegramClient(updates)
        changed, _ = bot.run_sync(tg, data, 123, "ТЭТ-22")

        self.assertTrue(changed)
        self.assertEqual(len(data["homeworks"]), 1)
        hw = data["homeworks"][0]
        self.assertEqual(hw["subject"], "Инженерная графи")
        self.assertEqual(hw["text"], "лист 1")
        self.assertEqual([a["file_id"] for a in hw["attachments"]], ["p1", "p2", "p3"])
        self.assertEqual(len(tg.sent_messages), 1)
        self.assertIsNone(tg.sent_messages[0]["reply_markup"])
        self.assertIn("📷×3", tg.sent_messages[0]["text"])

    def test_album_with_caption_on_middle_item_binds_all_photos(self) -> None:
        data = _base_data()
        updates = [
            {"update_id": 1, "message": _photo_msg(10, "p1", media_group_id="g2")},
            {"update_id": 2, "message": _photo_msg(11, "p2", caption="Физика: параграф 5", media_group_id="g2")},
            {"update_id": 3, "message": _photo_msg(12, "p3", media_group_id="g2")},
        ]
        tg = FakeTelegramClient(updates)
        bot.run_sync(tg, data, 123, "ТЭТ-22")

        self.assertEqual(len(data["homeworks"]), 1)
        hw = data["homeworks"][0]
        self.assertEqual(hw["subject"], "Физика")
        self.assertEqual(hw["text"], "параграф 5")
        self.assertEqual(len(hw["attachments"]), 3)
        self.assertEqual(len(tg.sent_messages), 1)
        self.assertIsNone(tg.sent_messages[0]["reply_markup"])

    def test_album_without_caption_prompts_once_and_button_assigns_whole_album(self) -> None:
        data = _base_data()
        updates = [
            {"update_id": 1, "message": _photo_msg(20, "p1", media_group_id="g3")},
            {"update_id": 2, "message": _photo_msg(21, "p2", media_group_id="g3")},
            {"update_id": 3, "message": _photo_msg(22, "p3", media_group_id="g3")},
        ]
        tg1 = FakeTelegramClient(updates)
        bot.run_sync(tg1, data, 123, "ТЭТ-22")

        self.assertEqual(len(data["homeworks"]), 1)
        hw = data["homeworks"][0]
        self.assertIsNone(hw["subject"])
        self.assertEqual(hw["text"], "Фото (3 шт.)")
        self.assertEqual(len(hw["attachments"]), 3)
        self.assertEqual(len(tg1.sent_messages), 1)
        prompt_msg = tg1.sent_messages[0]
        self.assertIn(f"/set_{hw['id']}_4", prompt_msg["text"])
        self.assertIn("keyboard", prompt_msg["reply_markup"])

        hw_id = hw["id"]
        tg2 = FakeTelegramClient(
            [{"update_id": 4, "message": _text_msg(23, f"📚 #{hw_id}: Физика", date_ts=1010)}]
        )
        bot.run_sync(tg2, data, 123, "ТЭТ-22")

        self.assertEqual(len(data["homeworks"]), 1)
        self.assertEqual(data["homeworks"][0]["subject"], "Физика")
        self.assertEqual(len(data["homeworks"][0]["attachments"]), 3)
        self.assertEqual(len(tg2.sent_messages), 1)
        self.assertIn("Физика", tg2.sent_messages[0]["text"])
        self.assertEqual(tg2.sent_messages[0]["reply_markup"], {"remove_keyboard": True})

    def test_edited_message_on_existing_album_item_moves_entire_album(self) -> None:
        data = _base_data()
        tg1 = FakeTelegramClient(
            [
                {"update_id": 1, "message": _photo_msg(30, "p1", media_group_id="g4")},
                {"update_id": 2, "message": _photo_msg(31, "p2", media_group_id="g4")},
            ]
        )
        bot.run_sync(tg1, data, 123, "ТЭТ-22")
        self.assertIsNone(data["homeworks"][0]["subject"])

        tg2 = FakeTelegramClient(
            [
                {
                    "update_id": 3,
                    "edited_message": _photo_msg(
                        31, "p2", caption="Матем: номера 1-4", media_group_id="g4"
                    ),
                }
            ]
        )
        bot.run_sync(tg2, data, 123, "ТЭТ-22")

        self.assertEqual(len(data["homeworks"]), 1)
        hw = data["homeworks"][0]
        self.assertEqual(hw["subject"], "Математические м")
        self.assertEqual(hw["text"], "номера 1-4")
        self.assertEqual([a["file_id"] for a in hw["attachments"]], ["p1", "p2"])
        self.assertEqual(len(tg2.sent_messages), 1)
        self.assertIn("перенесено", tg2.sent_messages[0]["text"])

    def test_in_batch_edited_message_folds_into_album_before_buttons(self) -> None:
        data = _base_data()
        updates = [
            {"update_id": 1, "message": _photo_msg(40, "p1", media_group_id="g5")},
            {"update_id": 2, "message": _photo_msg(41, "p2", media_group_id="g5")},
            {
                "update_id": 3,
                "edited_message": _photo_msg(
                    40, "p1", caption="Физика: задача 7", media_group_id="g5"
                ),
            },
        ]
        tg = FakeTelegramClient(updates)
        bot.run_sync(tg, data, 123, "ТЭТ-22")

        self.assertEqual(len(data["homeworks"]), 1)
        self.assertEqual(data["homeworks"][0]["subject"], "Физика")
        self.assertEqual(len(data["homeworks"][0]["attachments"]), 2)
        self.assertEqual(len(tg.sent_messages), 1)
        self.assertIsNone(tg.sent_messages[0]["reply_markup"])


class HeaderBindingTests(unittest.TestCase):
    def test_header_without_text_binds_subsequent_docs_and_album_within_5_minutes(self) -> None:
        data = _base_data()
        updates = [
            {"update_id": 1, "message": _text_msg(10, "Инженер:", date_ts=1000)},
            {"update_id": 2, "message": _doc_msg(11, "d1", "a.pdf", date_ts=1005)},
            {"update_id": 3, "message": _doc_msg(12, "d2", "b.pdf", date_ts=1010, media_group_id="mg1")},
            {"update_id": 4, "message": _doc_msg(13, "d3", "c.pdf", date_ts=1010, media_group_id="mg1")},
        ]
        tg = FakeTelegramClient(updates)
        bot.run_sync(tg, data, 123, "ТЭТ-22")

        self.assertEqual(len(data["homeworks"]), 1)
        hw = data["homeworks"][0]
        self.assertEqual(hw["subject"], "Инженерная графи")
        self.assertEqual(hw["text"], "a.pdf, b.pdf, c.pdf")
        self.assertEqual([a["file_id"] for a in hw["attachments"]], ["d1", "d2", "d3"])
        self.assertTrue(all(m["reply_markup"] is None for m in tg.sent_messages))

    def test_header_with_text_keeps_text_and_attaches_uncaptioned_photos(self) -> None:
        data = _base_data()
        updates = [
            {"update_id": 1, "message": _text_msg(10, "Инженер: распечатать", date_ts=1000)},
            {"update_id": 2, "message": _photo_msg(11, "p1", date_ts=1020, media_group_id="mg2")},
            {"update_id": 3, "message": _photo_msg(12, "p2", date_ts=1020, media_group_id="mg2")},
        ]
        tg = FakeTelegramClient(updates)
        bot.run_sync(tg, data, 123, "ТЭТ-22")

        self.assertEqual(len(data["homeworks"]), 1)
        hw = data["homeworks"][0]
        self.assertEqual(hw["subject"], "Инженерная графи")
        self.assertEqual(hw["text"], "распечатать")
        self.assertEqual([a["file_id"] for a in hw["attachments"]], ["p1", "p2"])

    def test_header_only_without_files_does_not_create_empty_homework(self) -> None:
        data = _base_data()
        tg = FakeTelegramClient(
            [{"update_id": 1, "message": _text_msg(10, "Инженер:", date_ts=1000)}]
        )
        changed, _ = bot.run_sync(tg, data, 123, "ТЭТ-22")

        self.assertTrue(changed)
        self.assertEqual(data["homeworks"], [])
        self.assertEqual(data["subject_context"]["subject"], "Инженерная графи")
        self.assertEqual(len(tg.sent_messages), 1)
        self.assertIn("выбран", tg.sent_messages[0]["text"])

    def test_header_binding_persists_across_syncs_and_expires_after_5_minutes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "homework.json"
            data = _base_data()
            tg1 = FakeTelegramClient(
                [{"update_id": 1, "message": _text_msg(10, "Физика:", date_ts=2000)}]
            )
            bot.run_sync(tg1, data, 123, "ТЭТ-22")
            storage.save_data(data, path)

            loaded = storage.load_data(path)
            tg2 = FakeTelegramClient(
                [
                    {"update_id": 2, "message": _photo_msg(11, "p_ok", date_ts=2299)},
                    {"update_id": 3, "message": _photo_msg(12, "p_late", date_ts=2301)},
                ]
            )
            bot.run_sync(tg2, loaded, 123, "ТЭТ-22")

            self.assertEqual(len(loaded["homeworks"]), 2)
            self.assertEqual(loaded["homeworks"][0]["subject"], "Физика")
            self.assertEqual(loaded["homeworks"][0]["attachments"][0]["file_id"], "p_ok")
            self.assertIsNone(loaded["homeworks"][1]["subject"])
            self.assertEqual(loaded["homeworks"][1]["attachments"][0]["file_id"], "p_late")
            self.assertIsNotNone(tg2.sent_messages[1]["reply_markup"])

    def test_plain_text_after_header_is_not_swallowed(self) -> None:
        data = _base_data()
        updates = [
            {"update_id": 1, "message": _text_msg(10, "Физика:", date_ts=1000)},
            {"update_id": 2, "message": _text_msg(11, "выучить стих", date_ts=1010)},
        ]
        tg = FakeTelegramClient(updates)
        bot.run_sync(tg, data, 123, "ТЭТ-22")

        self.assertEqual(len(data["homeworks"]), 1)
        self.assertIsNone(data["homeworks"][0]["subject"])
        self.assertEqual(data["homeworks"][0]["text"], "выучить стих")


class TomorrowAndLegacyTests(unittest.TestCase):
    def test_tomorrow_command_uses_cache_when_rgkript_down(self) -> None:
        data = _base_data()
        data["schedule_cache"] = {
            "group_name": "ТЭТ-22",
            "week_header": "Неделя 1",
            "updated_at": "2026-12-03T18:00:00",
            "days": {
                "Пятница": [
                    {
                        "slot_num": 1,
                        "time_str": "08:30-10:00",
                        "display": "Физика",
                        "subjects": ["Физика"],
                    }
                ]
            },
        }
        tg = FakeTelegramClient(
            [{"update_id": 1, "message": _text_msg(10, "/tomorrow", date_ts=1000)}]
        )
        fake_now = datetime(2026, 12, 3, 19, 0, tzinfo=storage.MSK_TZ)

        _, tomorrow_requested = bot.run_sync(tg, data, 123, "ТЭТ-22")
        self.assertTrue(tomorrow_requested)

        with (
            patch.object(bot, "now_msk", return_value=fake_now),
            patch.object(bot, "fetch_shared_schedule_data", return_value=None),
            patch.object(bot, "get_tomorrow_schedule", side_effect=RuntimeError("down")),
        ):
            bot.send_tomorrow_summary(tg, data, 123, "ТЭТ-22")

        self.assertEqual(len(tg.sent_messages), 1)
        self.assertIn(bot.CACHE_FALLBACK_NOTICE, tg.sent_messages[0]["text"])
        self.assertIn("Физика", tg.sent_messages[0]["text"])

    def test_load_existing_homework_json_is_valid(self) -> None:
        real_path = Path(__file__).resolve().parent / "data" / "homework.json"
        loaded = storage.load_data(real_path)
        self.assertIn("homeworks", loaded)
        self.assertGreaterEqual(loaded["last_update_id"], 0)


class ScheduleCacheFallbackTests(unittest.TestCase):
    def test_cache_populated_on_success_and_used_when_rgkript_down(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "homework.json"
            data = _base_data()
            data["homeworks"].append(
                {
                    "id": "1",
                    "subject": "Физика",
                    "text": "решить тест",
                    "status": "active",
                    "created_at": "2026-12-03T10:00:00+03:00",
                    "done_at": None,
                    "parts": [{"message_id": 1, "text": "решить тест", "attachment": None}],
                    "attachments": [],
                }
            )

            # 2026-12-03 is Thursday -> tomorrow is 2026-12-04 (Friday / Пятница)
            fake_now = datetime(2026, 12, 3, 18, 45, tzinfo=storage.MSK_TZ)
            weekly_grid = {
                "Понедельник": [
                    schedule_parser.LessonSlot(1, "08:30-10:00", "Математика", ["Математические м"])
                ],
                "Пятница": [
                    schedule_parser.LessonSlot(1, "08:30-10:00", "Физика (а.204)", ["Физика"])
                ],
            }
            live_info = {
                "day_name": "Пятница",
                "week_header": "Неделя 01.12.2026 - 06.12.2026",
                "slots": list(weekly_grid["Пятница"]),
                "subjects_tomorrow": ["Физика"],
                "all_subjects": data["subjects"],
                "replacement_notes": [],
                "replacement_title": None,
                "schedule_by_day": weekly_grid,
            }

            tg1 = FakeTelegramClient()
            with (
                patch.object(bot, "now_msk", return_value=fake_now),
                patch.object(bot, "fetch_shared_schedule_data", return_value=None),
                patch.object(bot, "get_tomorrow_schedule", return_value=live_info),
            ):
                changed = bot.send_tomorrow_summary(tg1, data, 123, "ТЭТ-22")

            self.assertTrue(changed)
            self.assertIn("schedule_cache", data)
            self.assertEqual(data["schedule_cache"]["week_header"], "Неделя 01.12.2026 - 06.12.2026")
            self.assertIn("Пятница", data["schedule_cache"]["days"])
            storage.save_data(data, path)

            # Reload from disk and simulate rgkript.ru outage
            reloaded = storage.load_data(path)
            tg2 = FakeTelegramClient()
            with (
                patch.object(bot, "now_msk", return_value=fake_now),
                patch.object(bot, "fetch_shared_schedule_data", return_value=None),
                patch.object(bot, "get_tomorrow_schedule", side_effect=RuntimeError("rgkript.ru timeout")),
            ):
                bot.send_tomorrow_summary(tg2, reloaded, 123, "ТЭТ-22")

            self.assertEqual(len(tg2.sent_messages), 1)
            text = tg2.sent_messages[0]["text"]
            self.assertIn(bot.CACHE_FALLBACK_NOTICE, text)
            self.assertIn("Физика (а.204)", text)
            self.assertIn("решить тест", text)
            self.assertIn("Неделя 01.12.2026 - 06.12.2026", text)

    def test_rgkript_down_without_cache_sends_graceful_notice(self) -> None:
        data = _base_data()
        fake_now = datetime(2026, 12, 3, 18, 45, tzinfo=storage.MSK_TZ)
        tg = FakeTelegramClient()
        with (
            patch.object(bot, "now_msk", return_value=fake_now),
            patch.object(bot, "fetch_shared_schedule_data", return_value=None),
            patch.object(bot, "get_tomorrow_schedule", side_effect=OSError("network unreachable")),
        ):
            changed = bot.send_tomorrow_summary(tg, data, 123, "ТЭТ-22")

        self.assertFalse(changed)
        self.assertEqual(len(tg.sent_messages), 1)
        self.assertIn("Не удалось получить расписание", tg.sent_messages[0]["text"])


class ClearCommandTests(unittest.TestCase):
    def test_clear_command_marks_all_active_done_and_clears_context(self) -> None:
        data = _base_data()
        storage.add_or_merge_homework(data, "задача 1", subject="Физика", source_message_id=1)
        storage.add_or_merge_homework(
            data, "без предмета", subject=None, source_message_id=2, pending_choices=list(data["subjects"])
        )
        done_hw, _ = storage.add_or_merge_homework(data, "уже сделано", subject="Инженерная графи", source_message_id=3)
        storage.mark_homework_done(data, done_hw["id"])
        data["subject_context"] = {"subject": "Физика", "date": 1000}

        tg = FakeTelegramClient(
            [{"update_id": 10, "message": _text_msg(20, "/clear", date_ts=1050)}]
        )
        changed, tomorrow_req = bot.run_sync(tg, data, 123, "ТЭТ-22")

        self.assertTrue(changed)
        self.assertFalse(tomorrow_req)
        self.assertEqual(storage.get_active_homeworks(data), [])
        self.assertNotIn("subject_context", data)
        for hw in data["homeworks"]:
            self.assertEqual(hw["status"], "done")
            self.assertIsNotNone(hw["done_at"])
            self.assertNotIn("pending_choices", hw)
        self.assertEqual(len(tg.sent_messages), 1)
        self.assertIn("Все активные долги завершены (2)", tg.sent_messages[0]["text"])
        self.assertIn("задача 1", tg.sent_messages[0]["text"])
        self.assertIn("без предмета", tg.sent_messages[0]["text"])

    def test_doneall_alias_works_when_no_active_homeworks(self) -> None:
        data = _base_data()
        tg = FakeTelegramClient(
            [{"update_id": 11, "message": _text_msg(21, "/doneall@shaipalah_hw_bot", date_ts=1060)}]
        )
        changed, _ = bot.run_sync(tg, data, 123, "ТЭТ-22")

        self.assertTrue(changed)  # last_update_id updated
        self.assertEqual(len(tg.sent_messages), 1)
        self.assertIn("Активных долгов нет", tg.sent_messages[0]["text"])


class LegacyCallbackTests(unittest.TestCase):
    def test_legacy_inline_callbacks_still_work_and_prune_stale_buttons(self) -> None:
        data = _base_data()
        hw1, _ = storage.add_or_merge_homework(data, "задача 1", subject=None, source_message_id=1)
        hw2, _ = storage.add_or_merge_homework(data, "задача 2", subject="Инженерная графи", source_message_id=2)
        orig_markup = {
            "inline_keyboard": [
                [{"text": "Done 2", "callback_data": f"d:{hw2['id']}"}],
                [{"text": "Done missing", "callback_data": "d:999"}],
            ]
        }
        tg = FakeTelegramClient(
            [
                {
                    "update_id": 1,
                    "callback_query": {
                        "id": "cq1",
                        "from": {"id": 123},
                        "data": f"s:{hw1['id']}:3",
                        "message": {"chat": {"id": 123}, "message_id": 500},
                    },
                },
                {
                    "update_id": 2,
                    "callback_query": {
                        "id": "cq2",
                        "from": {"id": 123},
                        "data": f"d:{hw2['id']}",
                        "message": {"chat": {"id": 123}, "message_id": 501, "reply_markup": orig_markup},
                    },
                },
                {
                    "update_id": 3,
                    "callback_query": {
                        "id": "cq3",
                        "from": {"id": 123},
                        "data": "d:999",
                        "message": {"chat": {"id": 123}, "message_id": 501, "reply_markup": orig_markup},
                    },
                },
            ]
        )
        changed, _ = bot.run_sync(tg, data, 123, "ТЭТ-22")

        self.assertTrue(changed)
        self.assertEqual(hw1["subject"], "Физика")
        self.assertEqual(hw2["status"], "done")
        self.assertEqual(len(tg.edited_texts), 1)
        self.assertEqual(len(tg.edited_markups), 1)
        self.assertEqual(tg.edited_markups[0]["reply_markup"], {"inline_keyboard": []})


class ReliableDoneAndSubjectCommandTests(unittest.TestCase):
    def test_done_reply_button_and_commands_mark_done_without_creating_homework(self) -> None:
        data = _base_data()
        hw1, _ = storage.add_or_merge_homework(data, "лаба 1", subject="Физика", source_message_id=1)
        hw2, _ = storage.add_or_merge_homework(data, "чертёж", subject="Инженерная графи", source_message_id=2)
        hw3, _ = storage.add_or_merge_homework(data, "матрицы", subject="Математические м", source_message_id=3)
        hw4, _ = storage.add_or_merge_homework(data, "диоды", subject="Основы электронн", source_message_id=4)

        tg = FakeTelegramClient(
            [
                {"update_id": 10, "message": _text_msg(100, f"✅ Сделано #{hw1['id']}: Физика")},
                {"update_id": 11, "message": _text_msg(101, f"/done_{hw2['id']}@shaipalah_hw_bot")},
                {"update_id": 12, "message": _text_msg(102, f"/done {hw3['id']}")},
                {"update_id": 13, "message": _text_msg(103, "/done Основы электронн")},
            ]
        )
        changed, _ = bot.run_sync(tg, data, 123, "ТЭТ-22")

        self.assertTrue(changed)
        self.assertEqual(len(data["homeworks"]), 4)
        self.assertEqual(storage.get_active_homeworks(data), [])
        self.assertEqual(len(tg.sent_messages), 1)
        self.assertIn("Отмечено выполненным", tg.sent_messages[0]["text"])
        self.assertEqual(tg.sent_messages[0]["reply_markup"], {"remove_keyboard": True})

        # /start done_<id> and bare /done
        hw5, _ = storage.add_or_merge_homework(data, "задача 5", subject="Физика", source_message_id=5)
        tg2 = FakeTelegramClient(
            [
                {"update_id": 14, "message": _text_msg(104, f"/start done_{hw5['id']}")},
                {"update_id": 15, "message": _text_msg(105, "/done")},
            ]
        )
        bot.run_sync(tg2, data, 123, "ТЭТ-22")
        self.assertEqual(hw5["status"], "done")
        self.assertEqual(len(data["homeworks"]), 5)
        self.assertEqual(len(tg2.sent_messages), 2)
        self.assertIn("Укажи номер или предмет", tg2.sent_messages[0]["text"])
        self.assertIn("Отмечено выполненным", tg2.sent_messages[1]["text"])

    def test_set_command_assigns_subject_and_all_uses_reply_keyboard(self) -> None:
        data = _base_data()
        tg1 = FakeTelegramClient(
            [{"update_id": 1, "message": _photo_msg(10, "p1", date_ts=1000)}]
        )
        bot.run_sync(tg1, data, 123, "ТЭТ-22")
        hw = data["homeworks"][0]
        self.assertIsNone(hw["subject"])
        self.assertIn(f"/set_{hw['id']}_4", tg1.sent_messages[0]["text"])

        tg2 = FakeTelegramClient(
            [{"update_id": 2, "message": _text_msg(11, f"/set_{hw['id']}_4@shaipalah_hw_bot", date_ts=1010)}]
        )
        bot.run_sync(tg2, data, 123, "ТЭТ-22")
        self.assertEqual(hw["subject"], "Физика")
        self.assertEqual(tg2.sent_messages[0]["reply_markup"], {"remove_keyboard": True})

        tg3 = FakeTelegramClient(
            [{"update_id": 3, "message": _text_msg(12, "/all", date_ts=1020)}]
        )
        bot.run_sync(tg3, data, 123, "ТЭТ-22")
        self.assertEqual(len(tg3.sent_messages), 1)
        self.assertIn(f"/done_{hw['id']}", tg3.sent_messages[0]["text"])
        self.assertIn("keyboard", tg3.sent_messages[0]["reply_markup"])
        self.assertEqual(len(tg3.sent_photos), 1)
        self.assertIn(f"/done_{hw['id']}", tg3.sent_photos[0]["caption"])
        self.assertIsNone(tg3.sent_photos[0]["reply_markup"])


class ReplacementResolutionAndCooperationTests(unittest.TestCase):
    def test_extract_subjects_ignores_teacher_with_room(self) -> None:
        self.assertEqual(schedule_parser.extract_subjects_from_lines(["Самойлова Т.А. 113"]), [])
        self.assertEqual(schedule_parser.extract_subjects_from_lines(["Самойлова Т.А. а.113"]), [])

    def test_apply_replacements_resolves_teacher_handles_bz_and_preserves_room_only(self) -> None:
        slots = [
            schedule_parser.LessonSlot(1, "08.00-09.30", "Математические м (а.234)", ["Математические м"]),
            schedule_parser.LessonSlot(4, "13.30-15.00", "Основы финансово (а.134)", ["Основы финансово"]),
            schedule_parser.LessonSlot(5, "15.10-16.40", "Основы электронн (а.113)", ["Основы электронн"]),
        ]
        entries = [
            {
                "pair_nums": [1],
                "scheduled": "Иванов И.И.",
                "replacement": "а.204",
                "raw_line": "1п: Иванов И.И. → а.204",
                "is_cancellation": False,
                "subjects": [],
            },
            {
                "pair_nums": [4],
                "scheduled": "Шибаева Н.А.",
                "replacement": "Самойлова Т.А. 113",
                "raw_line": "4п: Шибаева Н.А. → Самойлова Т.А. 113",
                "is_cancellation": False,
                "subjects": [],
            },
            {
                "pair_nums": [5],
                "scheduled": "Самойлова Т.А.",
                "replacement": "б/з",
                "raw_line": "5п: Самойлова Т.А. → б/з",
                "is_cancellation": True,
                "subjects": [],
            },
        ]
        teachers = {"Самойлова Т.А.": ["Основы электронн"]}

        merged, subjects_tomorrow, notes = schedule_parser.apply_replacements_to_slots(
            slots, entries, teachers=teachers
        )
        self.assertEqual(len(notes), 3)
        self.assertEqual(merged[0].subjects, ["Математические м"])  # preserved on room-only
        self.assertEqual(merged[1].subjects, ["Основы электронн"])  # resolved via teacher
        self.assertIn("Основы электронн — Самойлова Т.А. 113", merged[1].display)
        self.assertTrue(merged[2].is_cancelled)
        self.assertEqual(merged[2].subjects, [])
        self.assertIn("❌ Отмена", merged[2].display)
        self.assertEqual(subjects_tomorrow, ["Математические м", "Основы электронн"])

    def test_shared_data_used_in_sync_and_summary_fallback_and_merged_when_live_lacks_pdf(self) -> None:
        data = _base_data()
        storage.add_or_merge_homework(data, "конспект диодов", subject="Основы электронн", source_message_id=1)
        storage.add_or_merge_homework(data, "бюджет", subject="Основы финансово", source_message_id=2)

        # 2026-12-06 is Sunday -> tomorrow is 2026-12-07 (Monday)
        fake_now = datetime(2026, 12, 6, 18, 45, tzinfo=storage.MSK_TZ)
        shared_payload = {
            "schema_version": 1,
            "group_name": "ТЭТ-22",
            "updated_at": "2026-12-06T18:15:00+03:00",
            "xls": {
                "week_header": "Неделя 01.12.2026",
                "subjects": ["Основы финансово", "Основы электронн"],
                "days": {
                    "Понедельник": [
                        {
                            "slot_num": 4,
                            "time_str": "13.30-15.00",
                            "display": "Основы финансово (а.134)",
                            "subjects": ["Основы финансово"],
                        },
                        {
                            "slot_num": 5,
                            "time_str": "15.10-16.40",
                            "display": "Основы электронн (а.113)",
                            "subjects": ["Основы электронн"],
                        },
                    ]
                },
                "teachers": {"Самойлова Т.А.": ["Основы электронн"]},
                "other_teachers": {},
            },
            "replacements": {
                "2026-12-07": {
                    "date": "2026-12-07",
                    "title": "ЗАМЕНЫ на 07.12.2026 г.",
                    "entries": [
                        {
                            "pair_nums": [4],
                            "scheduled": "Шибаева Н.А.",
                            "replacement": "Самойлова Т.А. 113",
                            "raw_line": "4п: Шибаева Н.А. → Самойлова Т.А. 113",
                            "is_cancellation": False,
                            "subjects": [],
                        },
                        {
                            "pair_nums": [5],
                            "scheduled": "Самойлова Т.А.",
                            "replacement": "б/з",
                            "raw_line": "5п: Самойлова Т.А. → б/з",
                            "is_cancellation": True,
                            "subjects": [],
                        },
                    ],
                }
            },
        }

        # 1) sync /tomorrow (allow_live_fetch=False) uses shared data directly
        tg_sync = FakeTelegramClient()
        with (
            patch.object(bot, "now_msk", return_value=fake_now),
            patch.object(bot, "fetch_shared_schedule_data", return_value=shared_payload),
            patch.object(bot, "get_tomorrow_schedule", side_effect=AssertionError("Playwright must not run in sync")),
        ):
            changed = bot.send_tomorrow_summary(tg_sync, data, 123, "ТЭТ-22", allow_live_fetch=False)

        self.assertTrue(changed)
        msg_text = tg_sync.sent_messages[0]["text"]
        self.assertIn(bot.SHARED_FALLBACK_NOTICE, msg_text)
        self.assertIn("Основы электронн — Самойлова Т.А. 113", msg_text)
        self.assertIn("❌ Отмена", msg_text)
        self.assertIn("конспект диодов", msg_text)
        self.assertNotIn("бюджет", msg_text)  # replaced away on Monday!
        self.assertIn("keyboard", tg_sync.sent_messages[0]["reply_markup"])

        # 2) summary mode: live fetch succeeds WITHOUT replacements -> merges shared replacements
        live_no_pdf = {
            "day_name": "Понедельник",
            "week_header": "Неделя 01.12.2026",
            "slots": [
                schedule_parser.LessonSlot(4, "13.30-15.00", "Основы финансово (а.134)", ["Основы финансово"]),
                schedule_parser.LessonSlot(5, "15.10-16.40", "Основы электронн (а.113)", ["Основы электронн"]),
            ],
            "subjects_tomorrow": ["Основы финансово", "Основы электронн"],
            "all_subjects": ["Основы финансово", "Основы электронн"],
            "replacement_notes": [],
            "replacement_title": None,
            "schedule_by_day": {
                "Понедельник": [
                    schedule_parser.LessonSlot(4, "13.30-15.00", "Основы финансово (а.134)", ["Основы финансово"]),
                    schedule_parser.LessonSlot(5, "15.10-16.40", "Основы электронн (а.113)", ["Основы электронн"]),
                ]
            },
            "teachers": {"Самойлова Т.А.": ["Основы электронн"]},
            "other_teachers": {},
            "replacements_by_date": {},
        }
        tg_merge = FakeTelegramClient()
        with (
            patch.object(bot, "now_msk", return_value=fake_now),
            patch.object(bot, "fetch_shared_schedule_data", return_value=shared_payload),
            patch.object(bot, "get_tomorrow_schedule", return_value=live_no_pdf),
        ):
            bot.send_tomorrow_summary(tg_merge, data, 123, "ТЭТ-22", allow_live_fetch=True)

        merge_text = tg_merge.sent_messages[0]["text"]
        self.assertNotIn(bot.SHARED_FALLBACK_NOTICE, merge_text)
        self.assertIn("ЗАМЕНЫ на 07.12.2026 г.", merge_text)
        self.assertIn("Основы электронн — Самойлова Т.А. 113", merge_text)
        self.assertIn("конспект диодов", merge_text)
        self.assertNotIn("бюджет", merge_text)


if __name__ == "__main__":
    unittest.main()
