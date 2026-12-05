"""Run dbt build and publish its lineage to an existing local DataGuard workspace."""

import argparse
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from .dbt_lineage import DBT_ENGINES, MAX_ARTIFACT_BYTES, import_artifacts, matching_outputs
from .workspace import RequestError, State


EXPORT_ERROR = 3


def load_run(folder):
    remaining = MAX_ARTIFACT_BYTES
    pair = []
    for name in ("manifest.json", "run_results.json"):
        with (folder / name).open("rb") as stream:
            data = stream.read(remaining + 1)
        if len(data) > remaining:
            raise ValueError("Артефакты dbt превышают общий лимит 16 МБ.")
        remaining -= len(data)
        try:
            pair.append(json.loads(data))
        except (ValueError, RecursionError) as error:
            raise ValueError(f"Не удалось разобрать {name}.") from error
    return tuple(pair)


def monitor_build(state, owner, profile, executable, options):
    with TemporaryDirectory(prefix="dataguard-dbt-") as place:
        folder = Path(place).resolve()
        command = [executable, "build", *options, "--target-path", str(folder), "--write-json"]
        try:
            code = subprocess.run(command, check=False).returncode
        except OSError:
            print("DataGuard: команда dbt не запустилась. Проверь путь в --dbt.", file=sys.stderr)
            return EXPORT_ERROR
        if code < 0:
            code = 128 - code

        try:
            snapshot = import_artifacts(*load_run(folder), profile["engine"])
            if not any(matching_outputs(snapshot, profile)):
                raise ValueError("В сборке dbt нет выходных моделей в базе и схеме выбранного подключения.")
            added = state.save_dbt_lineage(owner, profile, snapshot)
        except RequestError as error:
            print(f"DataGuard: {error}", file=sys.stderr)
            return code or (0 if error.status == 409 else EXPORT_ERROR)
        except ValueError as error:
            print(f"DataGuard: {error}", file=sys.stderr)
            return code or EXPORT_ERROR
        except (OSError, sqlite3.Error):
            print("DataGuard: не удалось прочитать артефакты запуска или записать результат.", file=sys.stderr)
            return code or EXPORT_ERROR
        status = "сохранён" if added else "уже сохранён"
        print(f"DataGuard: запуск dbt {status} ({snapshot['invocation_id']}).", file=sys.stderr)
        return code


def saved_connection(state, owner, name):
    if name.isascii() and name.isdecimal():
        return state.connection(owner, int(name))
    matches = [profile for profile in state.connections(owner) if profile["label"] == name]
    if not matches:
        raise ValueError("Подключение с таким названием не найдено.")
    if len(matches) > 1:
        ids = ", ".join(str(profile["id"]) for profile in matches)
        raise ValueError(f"Есть несколько подключений с таким названием. Укажи ID в --connection: {ids}.")
    return matches[0]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=Path("var/workspace.sqlite3"))
    parser.add_argument("--owner", required=True, help="Workspace account")
    parser.add_argument("--connection", required=True, help="Saved connection name or ID")
    parser.add_argument("--dbt", default="dbt", help="Path to the dbt executable")
    parser.add_argument("dbt_options", nargs=argparse.REMAINDER, help="dbt build options after --")
    args = parser.parse_args(argv)
    options = args.dbt_options
    if options[:1] == ["--"]:
        options = options[1:]
    if any(option.split("=", 1)[0] in {"--target-path", "--no-write-json"} for option in options):
        parser.error("DataGuard задаёт --target-path и --write-json для изоляции артефактов каждой сборки.")
    if not args.state.is_file():
        print("DataGuard: база рабочего пространства не найдена. Проверь --state.", file=sys.stderr)
        return 2
    try:
        state = State(args.state)
        with state.transaction() as db:
            account = db.execute("SELECT id FROM users WHERE username = ?", (args.owner.strip().casefold(),)).fetchone()
        if account is None:
            raise ValueError("Аккаунт рабочего пространства не найден.")
        owner = account[0]
        profile = saved_connection(state, owner, args.connection)
        if profile["engine"] not in DBT_ENGINES:
            raise ValueError("Для импорта dbt выбери подключение PostgreSQL, Greenplum или Impala.")
    except (ValueError, RequestError) as error:
        print(f"DataGuard: {error}", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error):
        print("DataGuard: не удалось открыть базу рабочего пространства.", file=sys.stderr)
        return 2
    try:
        return monitor_build(state, owner, profile, args.dbt, options)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
