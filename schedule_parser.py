from __future__ import annotations

import io
import json
import os
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

try:
    import requests
except ImportError:  # pragma: no cover - optional in minimal test environments
    requests = None  # type: ignore[assignment]

try:
    import pandas as pd
except ImportError:  # pragma: no cover - optional in minimal test environments
    pd = None  # type: ignore[assignment]

try:
    import pdfplumber
except ImportError:  # pragma: no cover - optional in minimal test environments
    pdfplumber = None  # type: ignore[assignment]

try:
    from bs4 import BeautifulSoup
except ImportError:  # pragma: no cover - optional in minimal test environments
    BeautifulSoup = None  # type: ignore[assignment]

PAGE_URL = "https://rgkript.ru/raspisanie-zanyatiy/"
DEFAULT_GROUP = "ТЭТ-22"
SCHEDULE_BOT_DATA_API_URL = "https://api.github.com/repos/Shaipalah/college-schedule-bot/contents/schedule_data.json"
SCHEDULE_BOT_DATA_RAW_URL = "https://raw.githubusercontent.com/Shaipalah/college-schedule-bot/main/schedule_data.json"

DAYS_OF_WEEK = [
    "Понедельник",
    "Вторник",
    "Среда",
    "Четверг",
    "Пятница",
    "Суббота",
]

RUSSIAN_MONTHS_GENITIVE = {
    1: "января",
    2: "февраля",
    3: "марта",
    4: "апреля",
    5: "мая",
    6: "июня",
    7: "июля",
    8: "августа",
    9: "сентября",
    10: "октября",
    11: "ноября",
    12: "декабря",
}

REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    )
}

_TEACHER_ONLY_RE = re.compile(
    r"^[А-ЯЁ][а-яё-]+(?:\s+[А-ЯЁ]\.\s*[А-ЯЁ]\.?|\s+[А-ЯЁ]\.[А-ЯЁ]\.?)"
    r"(?:\s*[,/]\s*[А-ЯЁ][а-яё-]+(?:\s+[А-ЯЁ]\.\s*[А-ЯЁ]\.?|\s+[А-ЯЁ]\.[А-ЯЁ]\.?))*$"
)
_TEACHER_WITH_ROOM_RE = re.compile(
    r"^[А-ЯЁ][а-яё-]+(?:\s+[А-ЯЁ]\.\s*[А-ЯЁ]\.?|\s+[А-ЯЁ]\.[А-ЯЁ]\.?)"
    r"(?:\s*(?:[,/]|\s)\s*[А-ЯЁ][а-яё-]+(?:\s+[А-ЯЁ]\.\s*[А-ЯЁ]\.?|\s+[А-ЯЁ]\.[А-ЯЁ]\.?))*"
    r"(?:\s*\([^)]{1,40}\))?"
    r"(?:\s+(?:а\.?\s*[\w./-]+|каб\.?\s*[\w./-]+|ауд\.?\s*[\w./-]+|с/з|а/к\s*\d+|\d{2,3}[а-яА-Я]?))*"
    r"(?:\s*\([^)]{1,40}\))?$",
    re.IGNORECASE,
)
_ROOM_ONLY_RE = re.compile(
    r"^(?:а\.?\s*[\w./-]+|к\.?\s*\d+|[\w.-]+/к\.?\s*\d+|каб\.?\s*[\w./-]+|ауд\.?\s*[\w./-]+|"
    r"с/з|спорт\.?\s*зал|акт\.?\s*зал|\d{2,3}[а-яА-Я]?)$",
    re.IGNORECASE,
)
_MARKER_ONLY_RE = re.compile(
    r"^(?:нет|отмена|снята|снято|б[./\\]з|без\s+замены|[-–—]+|числ\.?|знам\.?|числитель|знаменатель|"
    r"[12I]{1,2}\s*п/?г\.?|[12]\s*нед\.?)$",
    re.IGNORECASE,
)
_CANCEL_WORDS_RE = re.compile(
    r"^(?:нет|нет\s+пары|отмена|отменена|отменено|снята|снято|пара\s+снята|пара\s+отменена|"
    r"занятий\s+нет|б\s*[./\\]\s*з\.?|без\s+замен[ыа]?|[-–—]+)$",
    re.IGNORECASE,
)


@dataclass
class LessonSlot:
    slot_num: int
    time_str: str
    display: str
    subjects: list[str] = field(default_factory=list)
    is_replaced: bool = False
    is_cancelled: bool = False


@dataclass
class ReplacementEntry:
    pair_nums: list[int]
    scheduled: str
    replacement: str
    raw_line: str
    is_cancellation: bool = False
    subjects: list[str] = field(default_factory=list)


def normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


SCHEDULE_LINK_SELECTOR = 'a[href*=".xls" i], a[href*=".pdf" i]'


class ScheduleBrowserSession:
    """Headless Chromium session for loading rgkript.ru and downloading schedule files with shared cookies."""

    def __init__(self, timeout_ms: int = 45_000, max_retries: int = 3) -> None:
        self.timeout_ms = timeout_ms
        self.max_retries = max_retries
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None

    def __enter__(self) -> ScheduleBrowserSession:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise ImportError("playwright is required to fetch rgkript.ru schedule") from exc

        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=True)
        self._context = self._browser.new_context(
            user_agent=REQUEST_HEADERS["User-Agent"],
            locale="ru-RU",
            ignore_https_errors=True,
        )
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        for obj, method in (
            (self._context, "close"),
            (self._browser, "close"),
            (self._pw, "stop"),
        ):
            if obj is not None:
                try:
                    getattr(obj, method)()
                except Exception:
                    pass
        self._context = None
        self._browser = None
        self._pw = None

    def fetch_page_html(self, url: str = PAGE_URL) -> str:
        if self._context is None:
            raise RuntimeError("ScheduleBrowserSession must be used as a context manager")

        target_host = (urlparse(url).hostname or "").lower()
        blocked_types = {"image", "media", "font", "stylesheet"}

        def _handle_route(route: Any) -> None:
            req = route.request
            host = (urlparse(req.url).hostname or "").lower()
            same_site = bool(target_host) and (host == target_host or host.endswith(f".{target_host}"))
            if not same_site or req.resource_type in blocked_types:
                route.abort()
            else:
                route.continue_()

        last_exc: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            page = self._context.new_page()
            try:
                page.route("**/*", _handle_route)
                page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
                page.locator(SCHEDULE_LINK_SELECTOR).first.wait_for(
                    state="attached",
                    timeout=self.timeout_ms,
                )
                return page.content()
            except Exception as exc:
                last_exc = exc
                print(
                    f"Warning: Playwright page load attempt {attempt}/{self.max_retries} failed for {url}: {exc}",
                    file=sys.stderr,
                )
                if attempt < self.max_retries:
                    time.sleep(2 * attempt)
            finally:
                try:
                    page.close()
                except Exception:
                    pass

        raise RuntimeError(f"Failed to load {url} via Playwright after {self.max_retries} attempts: {last_exc}")

    def fetch_bytes(self, url: str) -> bytes:
        if self._context is None:
            raise RuntimeError("ScheduleBrowserSession must be used as a context manager")

        last_exc: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self._context.request.get(url, timeout=self.timeout_ms)
                if not resp.ok:
                    raise RuntimeError(f"HTTP {resp.status} {resp.status_text} for {url}")
                return resp.body()
            except Exception as exc:
                last_exc = exc
                print(
                    f"Warning: Playwright file download attempt {attempt}/{self.max_retries} failed for {url}: {exc}",
                    file=sys.stderr,
                )
                if attempt < self.max_retries:
                    time.sleep(2 * attempt)

        raise RuntimeError(f"Failed to download {url} via Playwright after {self.max_retries} attempts: {last_exc}")


def fetch_bytes(url: str, timeout_ms: int = 45_000) -> bytes:
    with ScheduleBrowserSession(timeout_ms=timeout_ms) as session:
        session.fetch_page_html(PAGE_URL)
        return session.fetch_bytes(url)


def fetch_schedule_page(
    timeout_ms: int = 45_000,
) -> tuple[dict[str, str] | None, list[dict[str, str]]]:
    """Fetch https://rgkript.ru/raspisanie-zanyatiy/ via Playwright and extract .xls and replacement .pdf links."""
    with ScheduleBrowserSession(timeout_ms=timeout_ms) as session:
        html_text = session.fetch_page_html(PAGE_URL)
    return parse_schedule_page(html_text)


def parse_schedule_page(html_text: str) -> tuple[dict[str, str] | None, list[dict[str, str]]]:
    """Adapted from Shaipalah/college-schedule-bot."""
    if BeautifulSoup is None:
        raise ImportError("beautifulsoup4 is required for parse_schedule_page")
    soup = BeautifulSoup(html_text, "html.parser")
    content = soup.select_one("#page-525 .page-content") or soup.select_one(".page-content") or soup

    xls_info: dict[str, str] | None = None
    xls_links = content.select('table a[href$=".xls"], table a[href$=".XLS"]')
    if not xls_links:
        xls_links = [
            a
            for a in content.find_all("a", href=True)
            if urlparse(a["href"]).path.lower().endswith(".xls")
        ]

    if xls_links:
        first_href = urljoin(PAGE_URL, xls_links[0]["href"].strip())
        heading_tag = None
        for h3 in content.find_all("h3"):
            h3_text = h3.get_text(" ", strip=True).lower()
            if "расписание учебных занятий" in h3_text:
                heading_tag = h3
                break
        if not heading_tag:
            for h3 in content.find_all("h3"):
                if "расписание" in h3.get_text(" ", strip=True).lower():
                    heading_tag = h3
                    break
        title = normalize_space(heading_tag.get_text(" ", strip=True)) if heading_tag else "Расписание занятий"
        xls_info = {"url": first_href, "title": title}

    pdf_links: list[dict[str, str]] = []
    seen_urls: set[str] = set()

    candidates = content.select('blockquote a[href$=".pdf"], blockquote a[href$=".PDF"]')
    if not candidates:
        candidates = [
            a
            for a in content.find_all("a", href=True)
            if urlparse(a["href"]).path.lower().endswith(".pdf")
        ]

    for a in candidates:
        href = urljoin(PAGE_URL, a["href"].strip())
        link_text = normalize_space(a.get_text())
        parent_text = normalize_space(a.parent.get_text(" ", strip=True)) if a.parent else ""
        title = link_text if "замен" in link_text.lower() else parent_text

        if "замен" not in title.lower():
            continue

        if href not in seen_urls:
            seen_urls.add(href)
            pdf_links.append({"url": href, "title": title or Path(urlparse(href).path).name})

    return xls_info, pdf_links


def format_slot_lines(lines: list[str]) -> str:
    if not lines:
        return ""
    formatted: list[str] = []
    for line in lines:
        if re.match(r"^а\.", line, re.IGNORECASE) and formatted:
            formatted[-1] = f"{formatted[-1]} ({line})"
        else:
            formatted.append(line)
    return " / ".join(formatted)


def _clean_subject_fragment(raw: str) -> str:
    """Strip room numbers, teacher initials, and subgroup prefixes from a schedule line."""
    text = normalize_space(raw)
    if not text:
        return ""
    if (
        _ROOM_ONLY_RE.match(text)
        or _TEACHER_ONLY_RE.match(text)
        or _TEACHER_WITH_ROOM_RE.match(text)
        or _MARKER_ONLY_RE.match(text)
    ):
        return ""

    # Remove parenthesized room tags like "(а.204)" or "(с/з)"
    text = re.sub(r"\((?:а\.?|каб\.?|ауд\.?)\s*[^)]*\)", "", text, flags=re.IGNORECASE)
    # Remove trailing room markers like "а.204" or "каб. 12"
    text = re.sub(r"\b(?:а\.|каб\.|ауд\.)\s*[\w./-]+$", "", text, flags=re.IGNORECASE)
    # Remove trailing teacher name "Иванов И.И."
    text = re.sub(
        r"\s+[А-ЯЁ][а-яё-]+\s+[А-ЯЁ]\.\s*[А-ЯЁ]\.?$",
        "",
        text,
    )
    # Remove leading subgroup/week prefix like "1 п/г", "2п/г:", "числ."
    text = re.sub(
        r"^(?:[12I]{1,2}\s*п/?г\.?|числ\.?|знам\.?|числитель|знаменатель)\s*[:\-–]?\s*",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = normalize_space(text).strip(" /,-–:")

    if not text or len(text) < 2:
        return ""
    if (
        _ROOM_ONLY_RE.match(text)
        or _TEACHER_ONLY_RE.match(text)
        or _TEACHER_WITH_ROOM_RE.match(text)
        or _MARKER_ONLY_RE.match(text)
    ):
        return ""
    if text.isdigit():
        return ""
    return text


def extract_subjects_from_lines(lines: list[str]) -> list[str]:
    """Extract distinct subject names from a cell's lines."""
    found: list[str] = []
    seen_cf: set[str] = set()
    for raw_line in lines:
        line = normalize_space(raw_line)
        if not line:
            continue
        if (
            _ROOM_ONLY_RE.match(line)
            or _TEACHER_ONLY_RE.match(line)
            or _TEACHER_WITH_ROOM_RE.match(line)
            or _MARKER_ONLY_RE.match(line)
        ):
            continue
        for part in re.split(r"\s*/\s*", line):
            cleaned = _clean_subject_fragment(part)
            if cleaned:
                cf = cleaned.casefold()
                if cf not in seen_cf:
                    seen_cf.add(cf)
                    found.append(cleaned)
    return found


def parse_xls_schedule(
    xls_bytes: bytes,
    group_name: str = DEFAULT_GROUP,
) -> tuple[dict[str, list[LessonSlot]], list[str], str]:
    """
    Parse the .xls schedule sheet 'Учебные группы' for the given group.
    Returns (schedule_by_day, unique_subjects, week_header).
    Note: week_header is extracted for informational display only; days are
    matched by weekday name so Sunday evening runs work with the previous week's .xls.
    """
    if pd is None:
        raise ImportError("pandas and xlrd are required for parse_xls_schedule")
    df = pd.read_excel(
        io.BytesIO(xls_bytes),
        sheet_name="Учебные группы",
        header=None,
        engine="xlrd",
        dtype=object,
    )

    target_norm = normalize_space(group_name).casefold()
    group_row: int | None = None

    for row_idx in range(len(df)):
        val = df.iat[row_idx, 1]
        if pd.isna(val):
            continue
        if normalize_space(str(val)).casefold() == target_norm:
            group_row = row_idx
            break

    if group_row is None:
        return {}, [], ""

    week_header = ""
    for r in range(max(0, group_row - 6), group_row):
        for c in range(min(df.shape[1], 7)):
            val = df.iat[r, c]
            if pd.isna(val):
                continue
            text = normalize_space(str(val))
            if any(k in text.lower() for k in ("учебных занятий", "семестр", "недел")) or re.search(
                r"\d{2}\.\d{2}\.\d{4}", text
            ):
                week_header = text
                break
        if week_header:
            break

    days_row = group_row + 1
    day_cols: list[tuple[int, str]] = []
    for c in range(1, min(df.shape[1], 8)):
        val = df.iat[days_row, c]
        if not pd.isna(val):
            day_text = normalize_space(str(val))
            if day_text:
                day_cols.append((c, day_text))

    if not day_cols:
        day_cols = [(i + 1, day) for i, day in enumerate(DAYS_OF_WEEK)]

    slots_start = days_row + 1
    schedule_by_day: dict[str, list[LessonSlot]] = {day: [] for _, day in day_cols}
    all_subjects: list[str] = []
    seen_subjects_cf: set[str] = set()

    for slot_idx in range(6):
        r0 = slots_start + slot_idx * 4
        if r0 >= len(df):
            break

        time_val = df.iat[r0, 0]
        time_str = normalize_space(str(time_val)) if not pd.isna(time_val) else f"{slot_idx + 1} пара"
        if not time_str:
            time_str = f"{slot_idx + 1} пара"

        for col_idx, day_name in day_cols:
            cell_lines: list[str] = []
            for offset in range(4):
                rr = r0 + offset
                if rr >= len(df) or col_idx >= df.shape[1]:
                    continue
                val = df.iat[rr, col_idx]
                if pd.isna(val):
                    continue
                text = normalize_space(str(val))
                if text:
                    cell_lines.append(text)

            entry = format_slot_lines(cell_lines)
            if not entry:
                continue

            slot_subjects = extract_subjects_from_lines(cell_lines)
            for subj in slot_subjects:
                cf = subj.casefold()
                if cf not in seen_subjects_cf:
                    seen_subjects_cf.add(cf)
                    all_subjects.append(subj)

            schedule_by_day[day_name].append(
                LessonSlot(
                    slot_num=slot_idx + 1,
                    time_str=time_str,
                    display=entry,
                    subjects=slot_subjects,
                )
            )

    return schedule_by_day, sorted(all_subjects, key=lambda s: s.casefold()), week_header


def _clean_table_cell(cell: Any) -> str:
    if cell is None:
        return ""
    return normalize_space(str(cell))


def _parse_pair_numbers(pair_text: str) -> list[int]:
    """Extract and expand pair numbers (e.g. '4п', '1-3', '1, 2') clamped to 1..8."""
    nums: list[int] = []
    seen: set[int] = set()
    for match in re.finditer(r"(\d+)\s*[-–—]\s*(\d+)|(\d+)", pair_text):
        if match.group(1) and match.group(2):
            start, end = int(match.group(1)), int(match.group(2))
            if 1 <= start <= end <= 8:
                for n in range(start, end + 1):
                    if n not in seen:
                        seen.add(n)
                        nums.append(n)
                continue
            for n in (start, end):
                if 1 <= n <= 8 and n not in seen:
                    seen.add(n)
                    nums.append(n)
        elif match.group(3):
            n = int(match.group(3))
            if 1 <= n <= 8 and n not in seen:
                seen.add(n)
                nums.append(n)
    return nums


def parse_pdf_replacements(
    pdf_bytes: bytes,
    group_name: str = DEFAULT_GROUP,
) -> tuple[list[str], list[ReplacementEntry]]:
    """Extract replacement headers and structured entries for group_name from a PDF."""
    if pdfplumber is None:
        raise ImportError("pdfplumber is required for parse_pdf_replacements")
    target_norm = normalize_space(group_name).casefold()
    group_pattern = re.compile(rf"(?<!\w){re.escape(group_name)}(?!\w)", re.IGNORECASE)

    headers_found: list[str] = []
    entries: list[ReplacementEntry] = []

    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page in pdf.pages:
            page_text = page.extract_text() or ""
            for raw_line in page_text.splitlines():
                line = normalize_space(raw_line)
                if ("замены" in line.lower() or re.search(r"\d{1,2}\.\d{2}\.\d{2,4}", line)) and line not in headers_found:
                    if not group_pattern.search(line):
                        headers_found.append(line)

            if not group_pattern.search(page_text):
                continue

            entries_before = len(entries)
            tables = page.extract_tables() or []
            for table in tables:
                in_group_block = False
                for row in table:
                    if not row:
                        continue
                    cleaned = [_clean_table_cell(c) for c in row]
                    if not any(cleaned):
                        continue

                    col0 = cleaned[0]
                    col0_cf = col0.casefold()
                    if col0_cf == target_norm or group_pattern.search(col0):
                        in_group_block = True
                    elif col0:
                        in_group_block = False
                        continue
                    elif not in_group_block:
                        continue

                    parts = [p for p in cleaned[1:] if p]
                    if not parts:
                        continue

                    if len(parts) >= 3:
                        pair, scheduled, *rest = parts
                        replacement = " ".join(rest)
                        pair_nums = _parse_pair_numbers(pair)
                        is_cancel = bool(_CANCEL_WORDS_RE.match(normalize_space(replacement)))
                        subjs = [] if is_cancel else extract_subjects_from_lines([replacement])
                        raw_line = f"{pair}: {scheduled} → {replacement}"
                        entries.append(
                            ReplacementEntry(
                                pair_nums=pair_nums,
                                scheduled=scheduled,
                                replacement=replacement,
                                raw_line=raw_line,
                                is_cancellation=is_cancel,
                                subjects=subjs,
                            )
                        )
                    else:
                        joined = " | ".join(parts)
                        pair_nums = _parse_pair_numbers(parts[0])
                        repl_part = parts[-1]
                        is_cancel = any(_CANCEL_WORDS_RE.match(normalize_space(p)) for p in parts[1:]) or (
                            len(parts) == 1 and bool(_CANCEL_WORDS_RE.match(normalize_space(repl_part)))
                        )
                        subjs = [] if is_cancel else extract_subjects_from_lines([repl_part])
                        entries.append(
                            ReplacementEntry(
                                pair_nums=pair_nums,
                                scheduled="",
                                replacement=repl_part,
                                raw_line=joined,
                                is_cancellation=is_cancel,
                                subjects=subjs,
                            )
                        )

            if len(entries) == entries_before:
                for raw_line in page_text.splitlines():
                    line = normalize_space(raw_line)
                    if group_pattern.search(line):
                        without_group = group_pattern.sub("", line, count=1).strip(" |:-")
                        pair_nums = _parse_pair_numbers(without_group[:6])
                        is_cancel = bool(
                            _CANCEL_WORDS_RE.match(normalize_space(without_group))
                            or re.search(
                                r"\b(?:б\s*[./\\]\s*з\.?|без\s+замен[ыа]?|отмен\w*|нет\s+пары)\b",
                                without_group,
                                re.IGNORECASE,
                            )
                        )
                        subjs = [] if is_cancel else extract_subjects_from_lines([without_group])
                        entries.append(
                            ReplacementEntry(
                                pair_nums=pair_nums,
                                scheduled="",
                                replacement=without_group,
                                raw_line=without_group or line,
                                is_cancellation=is_cancel,
                                subjects=subjs,
                            )
                        )

    return headers_found, entries


def _text_matches_date(text: str, target_date: date) -> bool:
    d_full = target_date.strftime("%d.%m.%Y")
    d_short = target_date.strftime("%d.%m.%y")
    d_unpadded = f"{target_date.day}.{target_date.month:02d}.{target_date.year}"
    d_unpadded_short = f"{target_date.day}.{target_date.month:02d}.{str(target_date.year)[2:]}"
    month_word = f"{target_date.day} {RUSSIAN_MONTHS_GENITIVE[target_date.month]}"
    lowered = text.lower()
    return (
        d_full in lowered
        or d_short in lowered
        or d_unpadded in lowered
        or d_unpadded_short in lowered
        or month_word in lowered
    )


def _find_day_slots(schedule_by_day: dict[str, list[LessonSlot]], target_weekday: int) -> tuple[str, list[LessonSlot]]:
    if target_weekday >= len(DAYS_OF_WEEK):
        return "Воскресенье", []

    expected_name = DAYS_OF_WEEK[target_weekday]
    for day_key, slots in schedule_by_day.items():
        if expected_name.casefold() in day_key.casefold():
            return day_key, [
                LessonSlot(
                    slot_num=s.slot_num,
                    time_str=s.time_str,
                    display=s.display,
                    subjects=list(s.subjects),
                )
                for s in slots
            ]
    return expected_name, []


def _normalize_teacher_key(name: str) -> str:
    return re.sub(r"[^\w\s]", " ", name.casefold().replace("ё", "е")).strip()


def _parse_teacher_tokens(name: str) -> tuple[str, str]:
    cleaned = _normalize_teacher_key(name)
    tokens = cleaned.split()
    if not tokens:
        return "", ""
    surname = tokens[0]
    initials = "".join(t[0] for t in tokens[1:] if t)
    return surname, initials


def parse_xls_teachers(
    xls_bytes: bytes,
    group_name: str = DEFAULT_GROUP,
    group_subjects: list[str] | None = None,
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Extract teacher -> subjects mappings from the 'Преподаватели' sheet if present."""
    if pd is None:
        return {}, {}
    try:
        df = pd.read_excel(
            io.BytesIO(xls_bytes),
            sheet_name="Преподаватели",
            header=None,
            engine="xlrd",
            dtype=object,
        )
    except Exception:
        return {}, {}

    if df.shape[1] < 2:
        return {}, {}

    group_pattern = re.compile(rf"(?<!\w){re.escape(group_name)}(?!\w)", re.IGNORECASE)
    group_subjects_cf = {s.casefold() for s in (group_subjects or [])}
    group_teachers: dict[str, list[str]] = {}
    all_teacher_subjects: dict[str, list[str]] = {}

    row_idx = 0
    while row_idx + 1 < len(df):
        day_check = df.iat[row_idx + 1, 1]
        teacher_val = df.iat[row_idx, 1]
        if (
            not pd.isna(day_check)
            and normalize_space(str(day_check)).casefold() == "понедельник"
            and not pd.isna(teacher_val)
        ):
            teacher_name = normalize_space(str(teacher_val))
            if teacher_name:
                slots_start = row_idx + 2
                max_col = min(df.shape[1], 7)
                t_group_subjs = group_teachers.setdefault(teacher_name, [])
                t_group_seen = {s.casefold() for s in t_group_subjs}
                t_all_subjs = all_teacher_subjects.setdefault(teacher_name, [])
                t_all_seen = {s.casefold() for s in t_all_subjs}

                for slot_idx in range(6):
                    r0 = slots_start + slot_idx * 4
                    if r0 >= len(df):
                        break
                    for c in range(1, max_col):
                        for offset in range(3):
                            rr = r0 + offset
                            if rr + 1 >= r0 + 4 or rr + 1 >= len(df):
                                break
                            cell_top = df.iat[rr, c]
                            cell_sub = df.iat[rr + 1, c]
                            if pd.isna(cell_top) or pd.isna(cell_sub):
                                continue
                            top_text = normalize_space(str(cell_top))
                            sub_text = normalize_space(str(cell_sub))
                            if not top_text or not sub_text:
                                continue
                            subjs = extract_subjects_from_lines([sub_text])
                            if not subjs:
                                continue
                            for subj in subjs:
                                cf = subj.casefold()
                                if cf not in t_all_seen:
                                    t_all_seen.add(cf)
                                    t_all_subjs.append(subj)
                            if group_pattern.search(top_text):
                                for subj in subjs:
                                    cf = subj.casefold()
                                    if cf not in t_group_seen:
                                        t_group_seen.add(cf)
                                        t_group_subjs.append(subj)
                row_idx += 26
                continue
        row_idx += 1

    filtered_group_teachers = {k: v for k, v in group_teachers.items() if v}
    other_teachers: dict[str, list[str]] = {}
    for teacher_name, subjs in all_teacher_subjects.items():
        if teacher_name in filtered_group_teachers or not subjs:
            continue
        if len(subjs) == 1 or any(s.casefold() in group_subjects_cf for s in subjs):
            other_teachers[teacher_name] = subjs

    return filtered_group_teachers, other_teachers


def _resolve_teacher_subjects(
    replacement_text: str,
    teachers: dict[str, list[str]] | None,
    other_teachers: dict[str, list[str]] | None = None,
) -> list[str]:
    """Match a teacher name in replacement_text against group teachers, then other_teachers."""
    text = normalize_space(replacement_text)
    if not text:
        return []

    candidate_pairs = list(re.finditer(r"([А-ЯЁ][а-яё-]+)\s+([А-ЯЁ])\.\s*([А-ЯЁ])\.?", text))
    word_tokens = {
        w.casefold().replace("ё", "е")
        for w in re.findall(r"[А-ЯЁа-яё-]{3,}", text)
    }

    for mapping in (teachers or {}, other_teachers or {}):
        if not mapping:
            continue
        parsed = [(_parse_teacher_tokens(k), v) for k, v in mapping.items() if v]

        # 1. Exact surname + initials match
        for m in candidate_pairs:
            q_surname = m.group(1).casefold().replace("ё", "е")
            q_init = (m.group(2) + m.group(3)).casefold().replace("ё", "е")
            for (t_surname, t_init), subjs in parsed:
                if t_surname == q_surname and (t_init == q_init or t_init.startswith(q_init[:1])):
                    return list(subjs)

        # 2. Unambiguous surname match
        surname_hits: list[list[str]] = []
        matched_surnames: set[str] = set()
        for (t_surname, _), subjs in parsed:
            if t_surname and t_surname in word_tokens:
                surname_hits.append(list(subjs))
                matched_surnames.add(t_surname)
        if len(matched_surnames) == 1 and len(surname_hits) == 1:
            return surname_hits[0]

    return []


def _normalize_replacement_entry(entry: ReplacementEntry | dict[str, Any]) -> dict[str, Any]:
    if isinstance(entry, ReplacementEntry):
        return {
            "pair_nums": list(entry.pair_nums),
            "scheduled": entry.scheduled,
            "replacement": entry.replacement,
            "raw_line": entry.raw_line,
            "is_cancellation": bool(entry.is_cancellation),
            "subjects": list(entry.subjects),
        }
    return {
        "pair_nums": [int(n) for n in (entry.get("pair_nums") or []) if isinstance(n, int)],
        "scheduled": str(entry.get("scheduled") or ""),
        "replacement": str(entry.get("replacement") or ""),
        "raw_line": str(entry.get("raw_line") or ""),
        "is_cancellation": bool(entry.get("is_cancellation")),
        "subjects": [str(s) for s in (entry.get("subjects") or []) if isinstance(s, str)],
    }


def apply_replacements_to_slots(
    slots: list[LessonSlot],
    entries: list[ReplacementEntry | dict[str, Any]],
    teachers: dict[str, list[str]] | None = None,
    other_teachers: dict[str, list[str]] | None = None,
) -> tuple[list[LessonSlot], list[str], list[str]]:
    """
    Apply replacement entries onto a day's LessonSlots, resolving teacher names to subjects.
    Returns (merged_slots, subjects_tomorrow, replacement_notes).
    """
    slots_by_num: dict[int, LessonSlot] = {
        s.slot_num: LessonSlot(
            slot_num=s.slot_num,
            time_str=s.time_str,
            display=s.display,
            subjects=list(s.subjects),
            is_replaced=s.is_replaced,
            is_cancelled=s.is_cancelled,
        )
        for s in slots
    }

    replacement_notes: list[str] = []
    extra_replacement_subjects: list[str] = []

    for raw_entry in entries:
        entry = _normalize_replacement_entry(raw_entry)
        raw_line = entry["raw_line"]
        if raw_line:
            replacement_notes.append(raw_line)

        repl_text = entry["replacement"]
        is_cancel = entry["is_cancellation"] or bool(_CANCEL_WORDS_RE.match(normalize_space(repl_text)))

        if is_cancel:
            repl_subjects: list[str] = []
        else:
            repl_subjects = (
                extract_subjects_from_lines(entry["subjects"])
                or extract_subjects_from_lines([repl_text])
                or _resolve_teacher_subjects(repl_text, teachers, other_teachers)
            )

        if not entry["pair_nums"] and not is_cancel:
            if repl_subjects:
                extra_replacement_subjects.extend(repl_subjects)
            elif repl_text and not _ROOM_ONLY_RE.match(normalize_space(repl_text)):
                extra_replacement_subjects.append(repl_text)
            continue

        for p_num in entry["pair_nums"]:
            if p_num in slots_by_num:
                slot = slots_by_num[p_num]
                orig_display = slot.display
                slot.is_replaced = True
                if is_cancel:
                    slot.is_cancelled = True
                    slot.subjects = []
                    slot.display = f"❌ Отмена ({orig_display})"
                else:
                    slot.is_cancelled = False
                    if repl_subjects:
                        slot.subjects = list(repl_subjects)
                        subj_str = ", ".join(repl_subjects)
                        if subj_str.casefold() not in repl_text.casefold():
                            slot.display = f"🔄 {subj_str} — {repl_text} (вместо: {orig_display})"
                        else:
                            slot.display = f"🔄 {repl_text} (вместо: {orig_display})"
                    else:
                        # Room-only or unresolved replacement: preserve existing slot.subjects.
                        slot.display = f"🔄 {repl_text} (вместо: {orig_display})"
            elif not is_cancel:
                if repl_subjects:
                    subj_str = ", ".join(repl_subjects)
                    disp = (
                        f"🔄 {subj_str} — {repl_text}"
                        if subj_str.casefold() not in repl_text.casefold()
                        else f"🔄 {repl_text}"
                    )
                    slots_by_num[p_num] = LessonSlot(
                        slot_num=p_num,
                        time_str=f"{p_num} пара",
                        display=disp,
                        subjects=list(repl_subjects),
                        is_replaced=True,
                    )
                else:
                    is_room = bool(_ROOM_ONLY_RE.match(normalize_space(repl_text)))
                    slots_by_num[p_num] = LessonSlot(
                        slot_num=p_num,
                        time_str=f"{p_num} пара",
                        display=f"🔄 {repl_text}",
                        subjects=[] if is_room or not repl_text else [repl_text],
                        is_replaced=True,
                    )

    merged_slots = [slots_by_num[k] for k in sorted(slots_by_num)]
    subjects_tomorrow: list[str] = []
    seen_cf: set[str] = set()
    for slot in merged_slots:
        if slot.is_cancelled:
            continue
        for subj in slot.subjects:
            cf = subj.casefold()
            if cf not in seen_cf:
                seen_cf.add(cf)
                subjects_tomorrow.append(subj)
    for subj in extra_replacement_subjects:
        cf = subj.casefold()
        if cf not in seen_cf:
            seen_cf.add(cf)
            subjects_tomorrow.append(subj)

    return merged_slots, subjects_tomorrow, replacement_notes


def _is_revision_pdf(url: str, title: str) -> bool:
    blob = f"{url} {title}".lower()
    return bool(re.search(r"(?:^|[^a-zа-яё])(?:izm|изм|испр)(?:[^a-zа-яё]|$)", blob))


def _extract_iso_date(text: str) -> date | None:
    m_full = re.search(r"(?<!\d)(\d{1,2})\.(\d{1,2})\.(\d{4})(?!\d)", text)
    if m_full:
        d, m, y = int(m_full.group(1)), int(m_full.group(2)), int(m_full.group(3))
        try:
            return date(y, m, d)
        except ValueError:
            return None
    m_short = re.search(r"(?<!\d)(\d{1,2})\.(\d{1,2})\.(\d{2})(?!\d)", text)
    if m_short:
        d, m, y2 = int(m_short.group(1)), int(m_short.group(2)), int(m_short.group(3))
        try:
            return date(2000 + y2, m, d)
        except ValueError:
            return None
    return None


def _build_stale_xls_fallback_url(xls_url: str, xls_title: str) -> str | None:
    """If the heading date is newer than the date in the .xls URL, build the expected updated URL."""
    title_date = _extract_iso_date(xls_title)
    url_date = _extract_iso_date(xls_url)
    if title_date is None or url_date is None or title_date <= url_date:
        return None
    old_full = url_date.strftime("%d.%m.%Y")
    new_full = title_date.strftime("%d.%m.%Y")
    parsed = urlparse(xls_url)
    if old_full not in parsed.path:
        return None
    new_path = parsed.path.replace(old_full, new_full, 1)
    old_ym = f"/{url_date.year}/{url_date.month:02d}/"
    new_ym = f"/{title_date.year}/{title_date.month:02d}/"
    if old_ym in new_path and new_ym != old_ym:
        new_path = new_path.replace(old_ym, new_ym, 1)
    new_path = re.sub(r"/{2,}", "/", new_path)
    return parsed._replace(path=new_path).geturl()


def _download_xls_with_fallback(browser_session: ScheduleBrowserSession, xls_info: dict[str, str]) -> bytes:
    xls_url = xls_info["url"]
    fallback_url = _build_stale_xls_fallback_url(xls_url, xls_info.get("title") or "")
    if fallback_url:
        try:
            candidate_bytes = browser_session.fetch_bytes(fallback_url)
            if candidate_bytes:
                print(
                    f"Detected stale XLS link ({xls_url}); using newer file matching title: {fallback_url}",
                    file=sys.stderr,
                )
                return candidate_bytes
        except Exception as exc:
            print(
                f"Info: newer XLS probe {fallback_url} unavailable ({exc}); falling back to linked URL.",
                file=sys.stderr,
            )
    return browser_session.fetch_bytes(xls_url)


def get_tomorrow_schedule(
    tomorrow: date,
    group_name: str = DEFAULT_GROUP,
) -> dict[str, Any]:
    """
    Fetch rgkript.ru schedule + replacements for `tomorrow`.
    Returns dict with keys:
      - day_name, week_header, slots, subjects_tomorrow, all_subjects,
        replacement_notes, replacement_title, schedule_by_day, teachers,
        other_teachers, replacements_by_date.
    """
    schedule_by_day: dict[str, list[LessonSlot]] = {}
    all_subjects: list[str] = []
    week_header = ""
    teachers: dict[str, list[str]] = {}
    other_teachers: dict[str, list[str]] = {}

    with ScheduleBrowserSession() as browser_session:
        html_text = browser_session.fetch_page_html(PAGE_URL)
        xls_info, pdf_links = parse_schedule_page(html_text)

        if xls_info:
            xls_bytes = _download_xls_with_fallback(browser_session, xls_info)
            schedule_by_day, all_subjects, week_header = parse_xls_schedule(xls_bytes, group_name)
            teachers, other_teachers = parse_xls_teachers(xls_bytes, group_name, all_subjects)
        if not schedule_by_day:
            raise RuntimeError(f"Schedule .xls unavailable or missing group {group_name}")

        day_name, slots = _find_day_slots(schedule_by_day, tomorrow.weekday())

        matched_entries: list[ReplacementEntry] = []
        replacement_title: str | None = None
        sorted_pdfs = sorted(
            enumerate(pdf_links),
            key=lambda item: (1 if _is_revision_pdf(item[1]["url"], item[1]["title"]) else 0, item[0]),
        )

        for _, pdf_item in sorted_pdfs:
            title_or_url = f"{pdf_item['title']} {pdf_item['url']}"
            title_has_any_date = bool(re.search(r"\d{1,2}\.\d{2}\.\d{2,4}", title_or_url))
            if title_has_any_date and not _text_matches_date(title_or_url, tomorrow):
                continue

            try:
                pdf_bytes = browser_session.fetch_bytes(pdf_item["url"])
            except Exception as exc:
                print(f"Warning: failed to download PDF {pdf_item['url']} ({exc})", file=sys.stderr)
                continue

            headers_found, entries = parse_pdf_replacements(pdf_bytes, group_name)
            header_blob = " ".join([pdf_item["title"], *headers_found])
            if not _text_matches_date(header_blob, tomorrow):
                continue

            replacement_title = pdf_item["title"]
            for entry in entries:
                entry_pairs = set(entry.pair_nums)
                if entry_pairs:
                    kept: list[ReplacementEntry] = []
                    for prev in matched_entries:
                        prev_pairs = set(prev.pair_nums)
                        if prev_pairs & entry_pairs:
                            remaining = [p for p in prev.pair_nums if p not in entry_pairs]
                            if remaining:
                                kept.append(
                                    ReplacementEntry(
                                        pair_nums=remaining,
                                        scheduled=prev.scheduled,
                                        replacement=prev.replacement,
                                        raw_line=prev.raw_line,
                                        is_cancellation=prev.is_cancellation,
                                        subjects=list(prev.subjects),
                                    )
                                )
                        else:
                            kept.append(prev)
                    matched_entries = kept
                matched_entries.append(entry)

    merged_slots, subjects_tomorrow, replacement_notes = apply_replacements_to_slots(
        slots,
        matched_entries,
        teachers=teachers,
        other_teachers=other_teachers,
    )
    replacements_by_date: dict[str, Any] = {}
    if replacement_title is not None:
        iso_date = tomorrow.isoformat()
        replacements_by_date[iso_date] = {
            "date": iso_date,
            "title": replacement_title,
            "entries": [asdict(e) for e in matched_entries],
        }

    return {
        "day_name": day_name,
        "week_header": week_header,
        "slots": merged_slots,
        "subjects_tomorrow": subjects_tomorrow,
        "all_subjects": all_subjects,
        "replacement_notes": replacement_notes,
        "replacement_title": replacement_title,
        "schedule_by_day": schedule_by_day,
        "teachers": teachers,
        "other_teachers": other_teachers,
        "replacements_by_date": replacements_by_date,
    }


def fetch_shared_schedule_data(timeout: int = 15) -> dict[str, Any] | None:
    """Fetch schedule_data.json exported by Shaipalah/college-schedule-bot."""
    if requests is None:
        return None

    headers: dict[str, str] = {"Accept": "application/vnd.github.raw+json"}
    gh_token = os.environ.get("GITHUB_TOKEN", "").strip()
    if gh_token:
        headers["Authorization"] = f"Bearer {gh_token}"

    for url, req_headers in (
        (SCHEDULE_BOT_DATA_API_URL, headers),
        (f"{SCHEDULE_BOT_DATA_RAW_URL}?t={int(time.time())}", {"Cache-Control": "no-cache"}),
    ):
        try:
            resp = requests.get(url, headers=req_headers, timeout=timeout)
            if resp.status_code != 200:
                continue
            payload = resp.json()
            if isinstance(payload, dict) and isinstance(payload.get("xls"), dict):
                return payload
        except Exception as exc:
            print(f"Warning: failed to fetch shared schedule data from {url}: {exc}", file=sys.stderr)
    return None


def _deserialize_schedule_days(raw_days: Any) -> dict[str, list[LessonSlot]]:
    if not isinstance(raw_days, dict):
        return {}
    schedule_by_day: dict[str, list[LessonSlot]] = {}
    for day_name, raw_slots in raw_days.items():
        if not isinstance(raw_slots, list):
            continue
        parsed_slots: list[LessonSlot] = []
        for s in raw_slots:
            if not isinstance(s, dict):
                continue
            parsed_slots.append(
                LessonSlot(
                    slot_num=int(s.get("slot_num") or 0),
                    time_str=str(s.get("time_str") or ""),
                    display=str(s.get("display") or ""),
                    subjects=[str(subj) for subj in (s.get("subjects") or []) if isinstance(subj, str)],
                )
            )
        schedule_by_day[str(day_name)] = parsed_slots
    return schedule_by_day


def build_schedule_from_shared_data(
    shared_data: dict[str, Any] | None,
    tomorrow: date,
    group_name: str = DEFAULT_GROUP,
) -> dict[str, Any] | None:
    """Reconstruct tomorrow's schedule + replacements from college-schedule-bot's schedule_data.json."""
    if not isinstance(shared_data, dict):
        return None
    shared_group = str(shared_data.get("group_name") or "").strip()
    if shared_group and normalize_space(shared_group).casefold() != normalize_space(group_name).casefold():
        return None

    xls_section = shared_data.get("xls")
    if not isinstance(xls_section, dict):
        return None

    schedule_by_day = _deserialize_schedule_days(xls_section.get("days"))
    if not schedule_by_day:
        return None

    day_name, slots = _find_day_slots(schedule_by_day, tomorrow.weekday())
    teachers = xls_section.get("teachers") if isinstance(xls_section.get("teachers"), dict) else {}
    other_teachers = (
        xls_section.get("other_teachers") if isinstance(xls_section.get("other_teachers"), dict) else {}
    )
    all_subjects = [str(s) for s in (xls_section.get("subjects") or []) if isinstance(s, str)]
    week_header = str(xls_section.get("week_header") or "")

    iso_date = tomorrow.isoformat()
    repl_section = shared_data.get("replacements")
    repl_record = repl_section.get(iso_date) if isinstance(repl_section, dict) else None
    has_replacements_record = isinstance(repl_record, dict)
    raw_entries = repl_record.get("entries") if has_replacements_record else []
    replacement_title = str(repl_record.get("title") or "") or None if has_replacements_record else None

    merged_slots, subjects_tomorrow, replacement_notes = apply_replacements_to_slots(
        slots,
        raw_entries if isinstance(raw_entries, list) else [],
        teachers=teachers,
        other_teachers=other_teachers,
    )

    replacements_by_date: dict[str, Any] = {}
    if has_replacements_record:
        replacements_by_date[iso_date] = {
            "date": iso_date,
            "title": replacement_title,
            "entries": list(raw_entries) if isinstance(raw_entries, list) else [],
        }

    return {
        "day_name": day_name,
        "week_header": week_header,
        "slots": merged_slots,
        "subjects_tomorrow": subjects_tomorrow,
        "all_subjects": all_subjects,
        "replacement_notes": replacement_notes,
        "replacement_title": replacement_title if replacement_notes else None,
        "schedule_by_day": schedule_by_day,
        "teachers": teachers,
        "other_teachers": other_teachers,
        "replacements_by_date": replacements_by_date,
        "source": "shared",
        "shared_updated_at": str(shared_data.get("updated_at") or ""),
        "has_replacements_record": has_replacements_record,
    }


def serialize_schedule_cache(
    schedule_by_day: dict[str, list[LessonSlot]],
    week_header: str = "",
    group_name: str = DEFAULT_GROUP,
    updated_at: str | None = None,
    teachers: dict[str, list[str]] | None = None,
    other_teachers: dict[str, list[str]] | None = None,
    replacements: dict[str, Any] | None = None,
    reference_date: date | None = None,
) -> dict[str, Any]:
    """Serialize weekly LessonSlot mapping, teachers, and recent replacements into cache dict."""
    days_payload: dict[str, list[dict[str, Any]]] = {}
    for day_name, slots in schedule_by_day.items():
        days_payload[day_name] = [
            {
                "slot_num": int(s.slot_num),
                "time_str": str(s.time_str),
                "display": str(s.display),
                "subjects": [str(subj) for subj in s.subjects],
            }
            for s in slots
        ]
    payload: dict[str, Any] = {
        "group_name": group_name,
        "week_header": week_header,
        "updated_at": updated_at or datetime.now().isoformat(timespec="seconds"),
        "days": days_payload,
    }
    if teachers:
        payload["teachers"] = teachers
    if other_teachers:
        payload["other_teachers"] = other_teachers
    if replacements:
        ref = reference_date or datetime.now().date()
        cutoff = (ref - timedelta(days=7)).isoformat()
        pruned = {k: v for k, v in replacements.items() if isinstance(k, str) and k >= cutoff}
        if pruned:
            payload["replacements"] = pruned
    return payload


def build_schedule_from_cache(
    cache: dict[str, Any] | None,
    tomorrow: date,
    group_name: str = DEFAULT_GROUP,
    all_subjects: list[str] | None = None,
) -> dict[str, Any] | None:
    """Reconstruct tomorrow's schedule info (with cached replacements if any) from local cache."""
    if not isinstance(cache, dict):
        return None
    cached_group = str(cache.get("group_name") or "").strip()
    if cached_group and normalize_space(cached_group).casefold() != normalize_space(group_name).casefold():
        return None

    schedule_by_day = _deserialize_schedule_days(cache.get("days"))
    if not schedule_by_day:
        return None

    day_name, slots = _find_day_slots(schedule_by_day, tomorrow.weekday())
    teachers = cache.get("teachers") if isinstance(cache.get("teachers"), dict) else {}
    other_teachers = cache.get("other_teachers") if isinstance(cache.get("other_teachers"), dict) else {}

    iso_date = tomorrow.isoformat()
    repl_section = cache.get("replacements")
    repl_record = repl_section.get(iso_date) if isinstance(repl_section, dict) else None
    raw_entries = repl_record.get("entries") if isinstance(repl_record, dict) else []
    replacement_title = str(repl_record.get("title") or "") or None if isinstance(repl_record, dict) else None

    merged_slots, subjects_tomorrow, replacement_notes = apply_replacements_to_slots(
        slots,
        raw_entries if isinstance(raw_entries, list) else [],
        teachers=teachers,
        other_teachers=other_teachers,
    )

    return {
        "day_name": day_name,
        "week_header": str(cache.get("week_header") or ""),
        "slots": merged_slots,
        "subjects_tomorrow": subjects_tomorrow,
        "all_subjects": list(all_subjects or []),
        "replacement_notes": replacement_notes,
        "replacement_title": replacement_title if replacement_notes else None,
        "from_cache": True,
    }


def fetch_subjects_only(group_name: str = DEFAULT_GROUP) -> list[str]:
    """Fetch only the master subject list from rgkript.ru .xls via Playwright."""
    with ScheduleBrowserSession(timeout_ms=30_000, max_retries=2) as browser_session:
        html_text = browser_session.fetch_page_html(PAGE_URL)
        xls_info, _ = parse_schedule_page(html_text)
        if not xls_info:
            return []
        xls_bytes = _download_xls_with_fallback(browser_session, xls_info)
    _, subjects, _ = parse_xls_schedule(xls_bytes, group_name)
    return subjects
