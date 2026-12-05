"""Write immutable cohort detail files for the owner of an analysis."""

import hashlib
import json
import os
import re
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory


PARQUET_MIME = "application/vnd.apache.parquet"
COLUMNS = (
    ("client_id", "VARCHAR"),
    ("previous_versions", "BIGINT"),
    ("current_versions", "BIGINT"),
    ("previous_value", "VARCHAR"),
    ("current_value", "VARCHAR"),
    ("pair_status", "VARCHAR"),
    ("scale_factor", "DECIMAL(7,3)"),
)


def report_folder(state_path, owner):
    return state_path.with_name(state_path.name + ".reports") / str(owner)


def artifact_path(folder, digest):
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("Некорректный идентификатор выгрузки.")
    return folder / (digest + ".parquet")


def saved_parquet(folder, metadata):
    try:
        path = artifact_path(folder, metadata["digest"])
        if path.is_file() and path.stat().st_size == metadata["size_bytes"]:
            return path
    except (OSError, KeyError, TypeError, ValueError):
        return None
    return None


def write_cohort_parquet(folder, rows):
    import duckdb

    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="write-", dir=folder) as temp:
        stage = Path(temp).resolve()
        temporary = stage / "cohort.parquet"
        with closing(duckdb.connect(":memory:", config={
            "threads": "1", "memory_limit": "128MB", "temp_directory": "",
        })) as db:
            db.execute("SET allowed_directories = ?", [[str(stage)]])
            db.execute("SET enable_external_access = false")
            fields = ", ".join(f"{name} {kind}" for name, kind in COLUMNS)
            db.execute(f"CREATE TABLE cohort_detail ({fields})")
            if rows:
                # Import the rows in bulk. Binding separate Python values scales poorly for this volume.
                data = Path(stage) / "rows.jsonl"
                columns = tuple(name for name, _ in COLUMNS)
                with data.open("w", encoding="utf-8", newline="\n") as stream:
                    data.chmod(0o600)
                    for row in rows:
                        record = dict(zip(columns, row, strict=True))
                        stream.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
                db.execute("COPY cohort_detail FROM ? (FORMAT JSON, ARRAY FALSE)", [str(data)])
            db.execute("COPY cohort_detail TO ? (FORMAT PARQUET, COMPRESSION ZSTD)", [str(temporary)])
        with temporary.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        metadata = {"digest": digest, "size_bytes": temporary.stat().st_size, "rows": len(rows), "schema_version": 1}
        if saved_parquet(folder, metadata) is None:
            temporary.chmod(0o600)
            os.replace(temporary, artifact_path(folder, digest))
    return metadata
