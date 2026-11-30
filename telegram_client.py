from __future__ import annotations

import json
import sys
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


class TelegramClient:
    """Thin wrapper around the Telegram Bot API using long-poll-free short requests."""

    def __init__(self, token: str) -> None:
        self.base_url = f"https://api.telegram.org/bot{token}"
        retry = Retry(
            total=3,
            connect=3,
            read=3,
            backoff_factor=1.5,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["GET", "POST"],
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry)
        self.session = requests.Session()
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)

    def _call(self, method: str, payload: dict[str, Any], timeout: int = 30) -> Any:
        url = f"{self.base_url}/{method}"
        resp = self.session.post(url, json=payload, timeout=timeout)
        resp.raise_for_status()
        body = resp.json()
        if not body.get("ok"):
            raise RuntimeError(f"Telegram API error in {method}: {body}")
        return body.get("result")

    def get_updates(self, offset: int | None = None) -> list[dict[str, Any]]:
        """Drain all pending updates starting from offset."""
        all_updates: list[dict[str, Any]] = []
        current_offset = offset
        while True:
            payload: dict[str, Any] = {
                "limit": 100,
                "timeout": 0,
                "allowed_updates": ["message", "edited_message", "callback_query"],
            }
            if current_offset is not None and current_offset > 0:
                payload["offset"] = current_offset

            batch = self._call("getUpdates", payload, timeout=30)
            if not batch:
                break

            all_updates.extend(batch)
            current_offset = max(int(u["update_id"]) for u in batch) + 1
            if len(batch) < 100:
                break

        return all_updates

    def send_message(
        self,
        chat_id: int | str,
        text: str,
        reply_markup: dict[str, Any] | None = None,
        reply_to_message_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """Send HTML-formatted message, automatically splitting chunks over 4000 chars."""
        chunks = _split_message(text, max_len=4000)
        sent: list[dict[str, Any]] = []
        for idx, chunk in enumerate(chunks):
            payload: dict[str, Any] = {
                "chat_id": chat_id,
                "text": chunk,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            }
            is_last = idx == len(chunks) - 1
            if is_last and reply_markup is not None:
                payload["reply_markup"] = reply_markup
            if idx == 0 and reply_to_message_id is not None:
                payload["reply_to_message_id"] = reply_to_message_id

            result = self._call("sendMessage", payload, timeout=30)
            if isinstance(result, dict):
                sent.append(result)
        return sent

    def _send_media(
        self,
        method: str,
        media_field: str,
        chat_id: int | str,
        media: str,
        caption: str = "",
        reply_markup: dict[str, Any] | None = None,
        reply_to_message_id: int | None = None,
    ) -> dict[str, Any] | None:
        """Send a Telegram media item (photo/document) with optional HTML caption and keyboard."""
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            media_field: media,
        }
        if caption:
            payload["caption"] = caption[:1024]
            payload["parse_mode"] = "HTML"
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        if reply_to_message_id is not None:
            payload["reply_to_message_id"] = reply_to_message_id

        result = self._call(method, payload, timeout=30)
        return result if isinstance(result, dict) else None

    def send_photo(
        self,
        chat_id: int | str,
        photo: str,
        caption: str = "",
        reply_markup: dict[str, Any] | None = None,
        reply_to_message_id: int | None = None,
    ) -> dict[str, Any] | None:
        """Send a photo by file_id or URL with optional HTML caption and inline keyboard."""
        return self._send_media(
            "sendPhoto",
            "photo",
            chat_id,
            photo,
            caption=caption,
            reply_markup=reply_markup,
            reply_to_message_id=reply_to_message_id,
        )

    def send_document(
        self,
        chat_id: int | str,
        document: str,
        caption: str = "",
        reply_markup: dict[str, Any] | None = None,
        reply_to_message_id: int | None = None,
    ) -> dict[str, Any] | None:
        """Send a document (PDF, DOCX, archive, etc.) by file_id or URL with optional HTML caption."""
        return self._send_media(
            "sendDocument",
            "document",
            chat_id,
            document,
            caption=caption,
            reply_markup=reply_markup,
            reply_to_message_id=reply_to_message_id,
        )

    def answer_callback_query(self, callback_query_id: str, text: str = "") -> None:
        """Best-effort callback ack (cron runs may exceed Telegram's query timeout)."""
        payload: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text:
            payload["text"] = text[:200]
        try:
            resp = self.session.post(
                f"{self.base_url}/answerCallbackQuery",
                json=payload,
                timeout=10,
            )
            if resp.status_code >= 400:
                return
        except requests.exceptions.RequestException as exc:
            print(f"Warning: answerCallbackQuery failed ({exc})", file=sys.stderr)

    def edit_message_text(
        self,
        chat_id: int | str,
        message_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> bool:
        """Edit an existing message's text; returns False if Telegram rejects (e.g. unchanged)."""
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text[:4096],
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup

        try:
            resp = self.session.post(
                f"{self.base_url}/editMessageText",
                json=payload,
                timeout=20,
            )
            if resp.status_code >= 400:
                return False
            return bool(resp.json().get("ok"))
        except (requests.exceptions.RequestException, json.JSONDecodeError):
            return False

    def edit_message_reply_markup(
        self,
        chat_id: int | str,
        message_id: int,
        reply_markup: dict[str, Any] | None = None,
    ) -> bool:
        """Update or clear inline keyboard on an existing message."""
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "reply_markup": reply_markup if reply_markup is not None else {"inline_keyboard": []},
        }
        try:
            resp = self.session.post(
                f"{self.base_url}/editMessageReplyMarkup",
                json=payload,
                timeout=20,
            )
            if resp.status_code >= 400:
                return False
            return bool(resp.json().get("ok"))
        except (requests.exceptions.RequestException, json.JSONDecodeError):
            return False


def _split_message(text: str, max_len: int = 4000) -> list[str]:
    if len(text) <= max_len:
        return [text]
    chunks: list[str] = []
    remaining = text
    while len(remaining) > max_len:
        split_at = remaining.rfind("\n", 0, max_len)
        if split_at <= 0:
            split_at = max_len
        chunks.append(remaining[:split_at])
        remaining = remaining[split_at:].lstrip("\n")
    if remaining:
        chunks.append(remaining)
    return chunks
