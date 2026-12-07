# AGENTS.md — college-homework-bot

- **Purpose:** Telegram bot (`@shaipalah_hw_bot`) tracking student homework (default `ТЭТ-22`, `rgkript.ru`) linked to class schedule and substitutions.
- **Stack:** Python 3.12 (`playwright` headless Chromium, `requests`, `beautifulsoup4`, `xlrd`, `pandas`, `pdfplumber`), runs in GitHub Actions without DB.
- **Entrypoint:** `bot.py --mode sync|summary`; modules: `schedule_parser.py` (Playwright `.xls` + `.pdf`), `storage.py`, `telegram_client.py`.
- **Output:** State, pending tasks, subject/schedule cache (including teacher mappings and recent replacements), and `last_update_id` persisted and committed to `data/homework.json`.
- **Dependencies & CI:** Secrets `TELEGRAM_TOKEN`, `TELEGRAM_USER_ID`, `GITHUB_TOKEN` (optional `GROUP_NAME`); `.github/workflows/bot.yml` (`workflow_dispatch`, external `cron-job.org`); Chromium installed only for `summary` runs.
- **Parsing & Cooperation Rules:** Fetch JS-rendered `rgkript.ru` page and `.xls`/`.pdf` via Playwright (`summary` mode), and cooperate with `Shaipalah/college-schedule-bot` `schedule_data.json` (`/tomorrow` in `sync`, fallback when `rgkript.ru` is down, or missing live PDFs). Resolve replacement teachers to subjects via `.xls` `'Преподаватели'`, treat `б/з` as cancellation, and use reliable message-based `/done_N`, `/set_N_K`, and `ReplyKeyboardMarkup` buttons alongside legacy `callback_query` handlers.

## Recent Changes
- 2026-12-07: Added `college-schedule-bot` `schedule_data.json` cooperation, teacher-to-subject replacement resolution, `б/з` cancellation handling, and reliable message/`ReplyKeyboardMarkup` `/done_N` and `/set_N_K` actions (avoiding Telegram's 150s `callback_query` eviction on 20-min cron polling).
- 2026-12-05: Added `/clear` (`/doneall`) command to complete all active homeworks and cleared existing homework history in `data/homework.json`.
- 2026-12-04: Migrated `rgkript.ru` scraping and `.xls`/`.pdf` downloads to Playwright headless Chromium; limited Chromium CI install to `summary` runs.
- 2026-12-01 (`c4cef3d`): Merged homework per subject, added `edited_message` handling, photo/document support, and `sync` isolation.
- 2026-11-30 (`4c6bd3c`): Shifted evening `summary` schedule to Sun–Fri (`45 15 * * 0-5` UTC / 18:45 MSK).
- 2026-11-29 (`ac517cf`): Added display-only week parity (`week_header`) and PDF date matching.
