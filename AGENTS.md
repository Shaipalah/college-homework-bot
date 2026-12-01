# AGENTS.md — college-homework-bot

- **Purpose:** Telegram bot (`@shaipalah_hw_bot`) tracking student homework (default `ТЭТ-22`, `rgkript.ru`) linked to class schedule and substitutions.
- **Stack:** Python 3.12 (`requests`, `beautifulsoup4`, `xlrd`, `pandas`, `pdfplumber`), runs in GitHub Actions without DB.
- **Entrypoint:** `bot.py --mode sync|summary`; modules: `schedule_parser.py` (`.xls` + `.pdf`), `storage.py`, `telegram_client.py`.
- **Output:** State, pending tasks, subject cache, and `last_update_id` persisted and committed to `data/homework.json`.
- **Dependencies & CI:** Secrets `TELEGRAM_TOKEN`, `TELEGRAM_USER_ID` (optional `GROUP_NAME`); cron `.github/workflows/bot.yml` (`7,27,47 * * * *` sync, `45 15 * * 0-5` summary).
- **Parsing Rules:** Parse `rgkript.ru` `.pdf` substitutions (short year without leading zero) and filter building tags.

## Recent Changes
- 2026-12-01 (`c4cef3d`): Merged homework per subject, added `edited_message` handling, photo/document support, and `sync` isolation.
- 2026-11-30 (`4c6bd3c`): Shifted evening `summary` schedule to Sun–Fri (`45 15 * * 0-5` UTC / 18:45 MSK).
- 2026-11-29 (`ac517cf`): Added display-only week parity (`week_header`) and PDF date matching.
- 2026-11-29 (`200987c`): Filtered building tags and improved abbreviated subject name matching.
