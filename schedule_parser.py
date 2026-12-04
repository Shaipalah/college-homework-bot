from __future__ import annotations

import io
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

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
_ROOM_ONLY_RE = re.compile(
    r"^(?:а\.?\s*[\w./-]+|к\.?\s*\d+|[\w.-]+/к\.?\s*\d+|каб\.?\s*[\w./-]+|ауд\.?\s*[\w./-]+|"
    r"с/з|спорт\.?\s*зал|акт\.?\s*зал|\d{2,3}[а-яА-Я]?)$",
    re.IGNORECASE,
)
_MARKER_ONLY_RE = re.compile(
    r"^(?:нет|отмена|снята|снято|[-–—]+|числ\.?|знам\.?|числитель|знаменатель|"
    r"[12I]{1,2}\s*п/?г\.?|[12]\s*нед\.?)$",
    re.IGNORECASE,
)
_CANCEL_WORDS_RE = re.compile(
    r"^(?:нет|отмена|отменена|отменено|снята|снято|[-–—]+)$",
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
    if _ROOM_ONLY_RE.match(text) or _TEACHER_ONLY_RE.match(text) or _MARKER_ONLY_RE.match(text):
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
    if _ROOM_ONLY_RE.match(text) or _TEACHER_ONLY_RE.match(text) or _MARKER_ONLY_RE.match(text):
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
        if _ROOM_ONLY_RE.match(line) or _TEACHER_ONLY_RE.match(line) or _MARKER_ONLY_RE.match(line):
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
    nums = [int(n) for n in re.findall(r"\d+", pair_text)]
    return [n for n in nums if 1 <= n <= 8]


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
                if ("замены" in line.lower() or re.search(r"\d{2}\.\d{2}\.\d{4}", line)) and line not in headers_found:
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
                        raw_line = f"{pair}: {scheduled} → {replacement}"
                        entries.append(
                            ReplacementEntry(
                                pair_nums=pair_nums,
                                scheduled=scheduled,
                                replacement=replacement,
                                raw_line=raw_line,
                                is_cancellation=is_cancel,
                            )
                        )
                    else:
                        joined = " | ".join(parts)
                        pair_nums = _parse_pair_numbers(parts[0])
                        is_cancel = any(_CANCEL_WORDS_RE.match(p) for p in parts[1:])
                        entries.append(
                            ReplacementEntry(
                                pair_nums=pair_nums,
                                scheduled="",
                                replacement=parts[-1],
                                raw_line=joined,
                                is_cancellation=is_cancel,
                            )
                        )

            if len(entries) == entries_before:
                for raw_line in page_text.splitlines():
                    line = normalize_space(raw_line)
                    if group_pattern.search(line):
                        without_group = group_pattern.sub("", line, count=1).strip(" |:-")
                        pair_nums = _parse_pair_numbers(without_group[:6])
                        entries.append(
                            ReplacementEntry(
                                pair_nums=pair_nums,
                                scheduled="",
                                replacement=without_group,
                                raw_line=without_group or line,
                                is_cancellation="нет" in without_group.lower() or "отмен" in without_group.lower(),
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


def get_tomorrow_schedule(
    tomorrow: date,
    group_name: str = DEFAULT_GROUP,
) -> dict[str, Any]:
    """
    Fetch rgkript.ru schedule + replacements for `tomorrow`.
    Returns dict with keys:
      - day_name: str
      - slots: list[LessonSlot]
      - subjects_tomorrow: list[str]
      - all_subjects: list[str]
      - replacement_notes: list[str]
      - replacement_title: str | None
    """
    schedule_by_day: dict[str, list[LessonSlot]] = {}
    all_subjects: list[str] = []
    week_header = ""

    with ScheduleBrowserSession() as browser_session:
        html_text = browser_session.fetch_page_html(PAGE_URL)
        xls_info, pdf_links = parse_schedule_page(html_text)

        if xls_info:
            xls_bytes = browser_session.fetch_bytes(xls_info["url"])
            schedule_by_day, all_subjects, week_header = parse_xls_schedule(xls_bytes, group_name)
        if not schedule_by_day:
            raise RuntimeError(f"Schedule .xls unavailable or missing group {group_name}")

        day_name, slots = _find_day_slots(schedule_by_day, tomorrow.weekday())
        slots_by_num: dict[int, LessonSlot] = {s.slot_num: s for s in slots}

        replacement_notes: list[str] = []
        replacement_title: str | None = None
        extra_replacement_subjects: list[str] = []

        for pdf_item in pdf_links:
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
                replacement_notes.append(entry.raw_line)
                repl_subjects = [] if entry.is_cancellation else extract_subjects_from_lines([entry.replacement])

                if not entry.pair_nums and not entry.is_cancellation:
                    extra_replacement_subjects.extend(repl_subjects or [entry.replacement])
                    continue

                for p_num in entry.pair_nums:
                    if p_num in slots_by_num:
                        slot = slots_by_num[p_num]
                        slot.is_replaced = True
                        if entry.is_cancellation:
                            slot.is_cancelled = True
                            slot.subjects = []
                            slot.display = f"❌ Отмена ({slot.display})"
                        else:
                            slot.subjects = repl_subjects or [entry.replacement]
                            slot.display = f"🔄 {entry.replacement} (вместо: {slot.display})"
                    elif not entry.is_cancellation:
                        slots_by_num[p_num] = LessonSlot(
                            slot_num=p_num,
                            time_str=f"{p_num} пара",
                            display=f"🔄 {entry.replacement}",
                            subjects=repl_subjects or [entry.replacement],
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

    return {
        "day_name": day_name,
        "week_header": week_header,
        "slots": merged_slots,
        "subjects_tomorrow": subjects_tomorrow,
        "all_subjects": all_subjects,
        "replacement_notes": replacement_notes,
        "replacement_title": replacement_title,
        "schedule_by_day": schedule_by_day,
    }


def serialize_schedule_cache(
    schedule_by_day: dict[str, list[LessonSlot]],
    week_header: str = "",
    group_name: str = DEFAULT_GROUP,
    updated_at: str | None = None,
) -> dict[str, Any]:
    """Serialize weekly LessonSlot mapping into a JSON-compatible cache dict."""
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
    return {
        "group_name": group_name,
        "week_header": week_header,
        "updated_at": updated_at or datetime.now().isoformat(timespec="seconds"),
        "days": days_payload,
    }


def build_schedule_from_cache(
    cache: dict[str, Any] | None,
    tomorrow: date,
    group_name: str = DEFAULT_GROUP,
    all_subjects: list[str] | None = None,
) -> dict[str, Any] | None:
    """Reconstruct tomorrow's schedule info from cached weekly .xls grid."""
    if not isinstance(cache, dict):
        return None
    cached_group = str(cache.get("group_name") or "").strip()
    if cached_group and normalize_space(cached_group).casefold() != normalize_space(group_name).casefold():
        return None

    raw_days = cache.get("days")
    if not isinstance(raw_days, dict) or not raw_days:
        return None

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

    if not schedule_by_day:
        return None

    day_name, slots = _find_day_slots(schedule_by_day, tomorrow.weekday())
    subjects_tomorrow: list[str] = []
    seen_cf: set[str] = set()
    for slot in slots:
        for subj in slot.subjects:
            cf = subj.casefold()
            if cf not in seen_cf:
                seen_cf.add(cf)
                subjects_tomorrow.append(subj)

    return {
        "day_name": day_name,
        "week_header": str(cache.get("week_header") or ""),
        "slots": slots,
        "subjects_tomorrow": subjects_tomorrow,
        "all_subjects": list(all_subjects or []),
        "replacement_notes": [],
        "replacement_title": None,
        "from_cache": True,
    }


def fetch_subjects_only(group_name: str = DEFAULT_GROUP) -> list[str]:
    """Fetch only the master subject list from rgkript.ru .xls via Playwright."""
    with ScheduleBrowserSession(timeout_ms=30_000, max_retries=2) as browser_session:
        html_text = browser_session.fetch_page_html(PAGE_URL)
        xls_info, _ = parse_schedule_page(html_text)
        if not xls_info:
            return []
        xls_bytes = browser_session.fetch_bytes(xls_info["url"])
    _, subjects, _ = parse_xls_schedule(xls_bytes, group_name)
    return subjects
