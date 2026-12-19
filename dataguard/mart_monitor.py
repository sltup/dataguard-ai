"""Refresh an existing DataGuard mart monitor from a local scheduler."""

import argparse
import json
import os
import sqlite3
from pathlib import Path

from .table_source import SAMPLE_LIMIT, SourceError, profile_table
from .workspace import RequestError, State


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--connection-id", required=True, type=int)
    parser.add_argument("--table", required=True)
    parser.add_argument("--limit", type=int, default=300)
    args = parser.parse_args(argv)
    if not args.state.is_file():
        parser.error("Укажи существующую SQLite-базу рабочего пространства.")
    if not 1 <= args.limit <= SAMPLE_LIMIT:
        parser.error(f"Размер выборки должен быть от 1 до {SAMPLE_LIMIT} строк.")
    try:
        state = State(args.state)
        with state.transaction() as db:
            owner = db.execute("""
                SELECT c.user_id, u.username FROM mart_monitors m
                JOIN connections c ON c.id = m.connection_id
                JOIN users u ON u.id = c.user_id
                WHERE m.connection_id = ? AND m.table_name = ? AND u.username = ?
            """, (args.connection_id, args.table, args.owner.casefold())).fetchone()
        if owner is None:
            parser.exit(2, "Сначала подключи мониторинг этой витрины в рабочем пространстве.\n")
        profile = state.connection(owner[0], args.connection_id)
        if profile["engine"] == "sqlite":
            profile["_owner"] = owner[1]
        report = profile_table(profile, os.environ.get("DATAGUARD_MONITOR_PASSWORD", ""), args.table, args.limit)
        result = state.observe_mart(owner[0], args.connection_id, args.table, report, register=False,
                                    source_key=profile.get("_sandbox_key"))
        if result is None:
            parser.exit(2, "Мониторинг витрины больше недоступен.\n")
    except (RequestError, SourceError, ValueError) as error:
        parser.exit(2, str(error) + "\n")
    except ImportError:
        parser.exit(2, "Установи драйвер источника.\n")
    except (OSError, sqlite3.Error):
        parser.exit(2, "Проверь доступ к базе рабочего пространства.\n")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
