"""Run catalogued table checks and read their recorded observations."""

import argparse
import json
import sqlite3
import sys
import tomllib
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

from .table_checks import TableCheck, check_table, connect, profile_query


DEFAULT_HISTORY = Path("var/dataguard.sqlite3")
EXIT_CODES = {"ok": 0, "anomaly": 1, "error": 2, "inconclusive": 3}


@dataclass(frozen=True)
class Dataset:
    id: str
    product: str
    engine: str
    check: TableCheck


def load_catalog(path, target):
    with path.open("rb") as stream:
        config = tomllib.load(stream)
    definitions = config.get("datasets")
    if not isinstance(definitions, list) or not definitions:
        raise ValueError("catalog must define at least one [[datasets]] table")

    required = ("id", "product", "engine", "table", "day_column")
    optional = {"day_kind", "history_days", "alpha", "same_weekday", "null_columns", "mean_columns"}
    datasets = []
    ids = set()
    for index, definition in enumerate(definitions, start=1):
        if not isinstance(definition, dict):
            raise ValueError(f"dataset {index} must be a TOML table")
        if any(not isinstance(definition.get(key), str) or not definition[key].strip() for key in required):
            raise ValueError(f"dataset {index} requires non-empty strings: {', '.join(required)}")
        unknown = set(definition).difference(required, optional)
        if unknown:
            raise ValueError(f"dataset {index} has unknown fields: {', '.join(sorted(unknown))}")

        settings = {key: definition[key] for key in optional if key in definition}
        for key in ("null_columns", "mean_columns"):
            columns = settings.get(key, [])
            if not isinstance(columns, list) or any(not isinstance(column, str) for column in columns):
                raise ValueError(f"dataset {index}: {key} must be an array of column names")
            settings[key] = tuple(dict.fromkeys(columns))

        if "history_days" in settings and type(settings["history_days"]) is not int:
            raise ValueError(f"dataset {index}: history_days must be an integer")
        if "alpha" in settings and type(settings["alpha"]) not in {int, float}:
            raise ValueError(f"dataset {index}: alpha must be a number")
        if "same_weekday" in settings and type(settings["same_weekday"]) is not bool:
            raise ValueError(f"dataset {index}: same_weekday must be true or false")

        dataset_id = definition["id"]
        if dataset_id in ids:
            raise ValueError(f"duplicate dataset id: {dataset_id}")
        ids.add(dataset_id)
        spec = TableCheck(
            table=definition["table"],
            day_column=definition["day_column"],
            target=target,
            **settings,
        )
        engine = definition["engine"]
        try:
            profile_query(engine, spec)
        except ValueError as error:
            raise ValueError(f"dataset {dataset_id}: {error}") from error
        datasets.append(Dataset(dataset_id, definition["product"], engine, spec))
    return datasets


def initialize_history(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS table_observations (
            id INTEGER PRIMARY KEY,
            dataset_id TEXT NOT NULL,
            business_date TEXT NOT NULL,
            observation_json TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_table_observations_dataset_date
        ON table_observations(dataset_id, business_date, id DESC)
    """)


def run_catalog(datasets, history_db):
    history_db.parent.mkdir(parents=True, exist_ok=True)
    run_id = str(uuid4())
    observations = []
    statuses = set()
    with closing(sqlite3.connect(history_db)) as db:
        with db:
            initialize_history(db)
        for dataset in datasets:
            try:
                with closing(connect(dataset.engine)) as source:
                    report = check_table(source, dataset.engine, dataset.check)
            except Exception as error:
                # Driver messages may contain endpoints or authentication details.
                report = {
                    "engine": dataset.engine,
                    "table": dataset.check.table,
                    "date": dataset.check.target.isoformat(),
                    "status": "error",
                    "error_type": type(error).__name__,
                    "signals": [],
                }
            observation = {
                "run_id": run_id,
                "observed_at": datetime.now(timezone.utc).isoformat(),
                "dataset_id": dataset.id,
                "product": dataset.product,
                "report": report,
            }
            with db:
                db.execute(
                    "INSERT INTO table_observations (dataset_id, business_date, observation_json) VALUES (?, ?, ?)",
                    (dataset.id, report["date"], json.dumps(observation, ensure_ascii=False, allow_nan=False)),
                )
            observations.append(observation)
            statuses.add(report["status"])
    status = next((state for state in ("error", "anomaly", "inconclusive") if state in statuses), "ok")
    return {"run_id": run_id, "status": status, "observations": observations}


def read_history(history_db, dataset, target, limit):
    query = "SELECT observation_json FROM table_observations WHERE dataset_id = ?"
    parameters = [dataset]
    if target is not None:
        query += " AND business_date = ?"
        parameters.append(target.isoformat())
    query += " ORDER BY id DESC LIMIT ?"
    parameters.append(limit)
    with closing(sqlite3.connect(f"{history_db.resolve().as_uri()}?mode=ro", uri=True)) as db:
        return [json.loads(row[0]) for row in db.execute(query, parameters)]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    check = commands.add_parser("check", help="check the catalog for an operating day")
    check.add_argument("--catalog", type=Path, required=True)
    check.add_argument("--date", type=date.fromisoformat, required=True)
    check.add_argument("--history-db", type=Path, default=DEFAULT_HISTORY)

    history = commands.add_parser("history", help="read observations for one dataset")
    history.add_argument("--dataset", required=True)
    history.add_argument("--date", type=date.fromisoformat)
    history.add_argument("--limit", type=int, default=20)
    history.add_argument("--history-db", type=Path, default=DEFAULT_HISTORY)

    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            datasets = load_catalog(args.catalog, args.date)
            result = run_catalog(datasets, args.history_db)
            exit_code = EXIT_CODES[result["status"]]
        else:
            if args.limit < 1:
                raise ValueError("history limit must be positive")
            result = read_history(args.history_db, args.dataset, args.date, args.limit)
            exit_code = 0
    except (OSError, sqlite3.Error, ValueError) as error:
        print(f"Catalog command failed: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
