"""Build an account-scoped Qdrant index from DataGuard's owned metadata."""

import hashlib
import json
import logging
import os
import re
from http.client import HTTPException
from threading import Event, Lock, Thread
from uuid import NAMESPACE_URL, uuid5

from .local_model import local_embeddings


COLLECTION = "agent_context_v1"
DIMENSIONS = 384
LOG = logging.getLogger(__name__)


def embedding(text):
    """Deterministic lexical embeddings for identifiers and short Russian or English text."""
    vector = [0.0] * DIMENSIONS
    words = set(re.findall(r"[^\W_]+", text[:6000].casefold()))
    for word in sorted(words):
        marked = "^" + word + "$"
        features = [(word, 3.0)] + [(marked[i:i + 3], 0.5) for i in range(len(marked) - 2)]
        for token, weight in features:
            hashed = int.from_bytes(hashlib.blake2s(token.encode(), digest_size=4).digest(), "big")
            vector[(hashed >> 1) % DIMENSIONS] += weight if hashed & 1 else -weight
    return vector


def setup_revision_tracking(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS agent_revisions (
            owner INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            revision INTEGER NOT NULL DEFAULT 1,
            indexed INTEGER NOT NULL DEFAULT 0
        );
        INSERT OR IGNORE INTO agent_revisions (owner) SELECT id FROM users;
        CREATE TRIGGER IF NOT EXISTS agent_new_account AFTER INSERT ON users BEGIN
            INSERT INTO agent_revisions (owner) VALUES (NEW.id);
        END;
    """)
    # Migrate the existing on-disk collection in place. Old points are pruned on refresh.
    if "schema_version" not in {row[1] for row in db.execute("PRAGMA table_info(agent_revisions)")}:
        db.execute("ALTER TABLE agent_revisions ADD COLUMN schema_version INTEGER NOT NULL DEFAULT 2")
        db.execute("UPDATE agent_revisions SET revision=revision+1")
    for table, field in (
        ("connections", "user_id"), ("analysis_jobs", "user_id"),
        ("lineage_events", "owner"), ("investigation_reports", "owner"), ("dbt_lineage", "connection_id"),
    ):
        for action, row in (("insert", "NEW"), ("update", "NEW"), ("delete", "OLD")):
            owner = f"{row}.{field}"
            if field == "connection_id":
                owner = f"(SELECT user_id FROM connections WHERE id = {owner})"
            db.execute(f"""
                CREATE TRIGGER IF NOT EXISTS agent_{table}_{action} AFTER {action} ON {table} BEGIN
                    UPDATE agent_revisions SET revision = revision + 1 WHERE owner = {owner};
                END
            """)


def document(project, kind, key, title, summary):
    return dict(project=(project or "Общий")[:256], kind=kind, ref=str(key), title=title[:350], summary=summary[:1800])


def project_name(profile):
    return profile.get("project") or ("Личное" if profile["engine"] == "duckdb" else profile["label"])


def documents(db, owner):
    connection_projects = {}
    for key, raw in db.execute("SELECT id, profile FROM connections WHERE user_id = ?", (owner,)):
        profile = json.loads(raw)
        project = project_name(profile)
        connection_projects[key] = project
        yield document(project, "connection", key, profile["label"],
                       f'Витрины в источнике {profile["engine"]}. База {profile.get("database", "")}. Схема {profile.get("schema", "")}.')
        for sheet in profile.get("sheets", []):
            headers = ", ".join(sheet.get("headers", []))
            summary = f'Лист Excel. Строк при импорте {sheet["rows"]}, столбцов {sheet["columns"]}.'
            if headers:
                summary += f" Поля — {headers}."
            yield {**document(project, "sheet", key, f'{profile["label"]} · {sheet["table"]}', summary),
                   "ref": key, "table": sheet["table"]}

    for key, raw in db.execute("""
        SELECT l.connection_id, l.graph FROM dbt_lineage l
        JOIN connections c ON c.id=l.connection_id WHERE c.user_id=?
    """, (owner,)):
        graph = json.loads(raw)
        nodes = list(graph["nodes"].values())
        # Use the same names that the owner can inspect in the workspace.
        failed = [node["name"] for node in nodes if (node.get("result") or {}).get("status") in {"fail", "error"}]
        models = [node["name"] for node in nodes if node["kind"] == "model"]
        title = f'dbt · {connection_projects[key]}'
        yield document(connection_projects[key], "dbt", graph["invocation_id"], title,
                       f'Сборка {graph["generated_at"]}. Ошибки: {", ".join(failed[:15]) or "нет"}. '
                       f'Модели: {", ".join(models[:30])}.')

    for key, raw, status, label, connection in db.execute("""
        SELECT id, request, status, connection_label, connection_id FROM analysis_jobs
        WHERE user_id=? ORDER BY created_at DESC LIMIT 300
    """, (owner,)):
        request = json.loads(raw)
        yield document(connection_projects.get(connection, label), "job", key, f'{label} · {request.get("table", "Витрина")}',
                       f'Расчёт {request.get("kind", "monthly-cohort")} за {request.get("date", "")}. Статус {status}.')

    for key, kind, raw in db.execute("""
        SELECT id, kind, data FROM investigation_reports WHERE owner=? ORDER BY saved_at DESC LIMIT 300
    """, (owner,)):
        report = json.loads(raw)
        source = report.get("source") or report["sources"][0]
        project = connection_projects.get(source["id"], source["label"])
        label = "Паспорт закрытия" if kind == "passport" else "Сверка витрин"
        title = f'{label} · {source["table"]}'
        if kind == "passport":
            result = report["snapshot"]["report"]
            detail = f'Позиций {result.get("positions", 0)}, дублей {result.get("duplicate_keys", 0)}.'
        else:
            detail = f'Статус {report["status"]}, расходящихся групп {report.get("mismatched_buckets", 0)}.'
        yield document(project, kind, key, title, f'Бизнес-дата {report["date"]}. {detail}')

    for run, raw in db.execute("""
        WITH latest AS (
            SELECT run, data, event_at,
                ROW_NUMBER() OVER (PARTITION BY json_extract(data, '$.namespace'), json_extract(data, '$.job')
                 ORDER BY event_at DESC,
                   CASE WHEN json_extract(data, '$.status') IN ('COMPLETE','FAIL','ABORT') THEN 0 ELSE 1 END,
                   observed_at DESC) AS position
            FROM lineage_events WHERE owner=?
        ) SELECT run, data FROM latest WHERE position=1 ORDER BY event_at DESC
    """, (owner,)):
        event = json.loads(raw)
        status = {
            "FAIL": "Задача завершилась с ошибкой",
            "ABORT": "Запуск остановлен",
            "COMPLETE": "Задача завершена",
        }.get(event["status"], "Задача в работе")
        datasets = ", ".join(item["name"] for item in [*event["inputs"], *event["outputs"]][:10])
        summary = f'{status}. Время события {event["event_at"]}.'
        if datasets:
            summary += f" Входы и выходы {datasets}."
        yield document(event["namespace"], "run", run, f'Airflow · {event["job"]}',
                       summary)


def ranked_union(*rankings):
    """Reciprocal rank fusion. Compare ranks instead of unrelated cosine scores."""
    scores, matches = {}, {}
    for ranking in rankings:
        for rank, point in enumerate(ranking, start=1):
            scores[point.id] = scores.get(point.id, 0) + 1 / (60 + rank)
            matches[point.id] = point
    return [matches[key] for key in sorted(scores, key=scores.get, reverse=True)[:8]]


class AgentMemory:
    def __init__(self, state):
        from qdrant_client import QdrantClient, models

        self.state, self.models = state, models
        self.stop = Event()
        self.lock = Lock()
        self.encoder = os.environ.get("DATAGUARD_OLLAMA_EMBED_MODEL", "").strip()
        self.semantic = QdrantClient(":memory:") if self.encoder else None
        self.encoded = {}
        path = state.path.with_suffix(state.path.suffix + ".vectors")
        path.mkdir(mode=0o700, exist_ok=True)
        self.client = QdrantClient(path=str(path), force_disable_check_same_thread=True)
        try:
            exists = self.client.collection_exists(COLLECTION)
            if not exists:
                self.client.create_collection(COLLECTION, vectors_config=models.VectorParams(
                    size=DIMENSIONS, distance=models.Distance.COSINE,
                ))
            with state.transaction() as db:
                setup_revision_tracking(db)
                if not exists:
                    db.execute("UPDATE agent_revisions SET indexed=0")
            self.thread = Thread(target=self.index, name="dataguard-agent-memory", daemon=True)
            self.thread.start()
            if self.semantic:
                self.encoder_thread = Thread(target=self.encode, name="dataguard-agent-encoder", daemon=True)
                self.encoder_thread.start()
        except Exception:
            self.client.close()
            raise

    def where(self, **values):
        m = self.models
        return m.Filter(must=[m.FieldCondition(key=key, match=m.MatchValue(value=value))
                              for key, value in values.items()])

    def refresh(self, owner, revision, *, dense=False):
        target = self.semantic if dense else self.client
        with self.state.transaction() as db:
            db.execute("BEGIN")
            facts = list(documents(db, owner))
        size = 16 if dense else 64
        for start in range(0, len(facts), size):
            if self.stop.is_set():
                return
            items = facts[start:start + size]
            texts = [f'{fact["project"]} {fact["title"]} {fact["summary"]}' for fact in items]
            vectors = local_embeddings(self.encoder, texts) if dense else map(embedding, texts)
            batch = []
            for fact, vector in zip(items, vectors, strict=True):
                key = str(uuid5(NAMESPACE_URL, f'dataguard:{owner}:{revision}:{fact["kind"]}:{fact["ref"]}:{fact.get("table", "")}'))
                batch.append(self.models.PointStruct(id=key, vector=vector,
                    payload={**fact, "owner": owner, "revision": revision, "project_key": fact["project"].casefold()}))
            with self.lock:
                if dense and not target.collection_exists(COLLECTION):
                    target.create_collection(COLLECTION, vectors_config=self.models.VectorParams(
                        size=len(vectors[0]), distance=self.models.Distance.COSINE,
                    ))
                target.upsert(COLLECTION, points=batch)
        if not dense:
            with self.state.transaction() as db:
                db.execute("UPDATE agent_revisions SET indexed=? WHERE owner=? AND revision=?", (revision, owner, revision))
        selector = self.models.Filter(must=self.where(owner=owner).must,
                                       must_not=self.where(revision=revision).must)
        with self.lock:
            if target.collection_exists(COLLECTION):
                target.delete(COLLECTION, self.models.FilterSelector(filter=selector))
            if dense:
                self.encoded[owner] = revision

    def encode(self):
        """A missing or cold local model never blocks lexical indexing."""
        while not self.stop.is_set():
            try:
                with self.state.transaction() as db:
                    ready = db.execute("SELECT owner, revision FROM agent_revisions WHERE indexed=revision").fetchall()
                for owner, revision in ready:
                    if self.stop.is_set():
                        return
                    if self.encoded.get(owner) != revision:
                        self.refresh(owner, revision, dense=True)
            except Exception as error:
                LOG.warning("Semantic index delayed (%s).", type(error).__name__)
                self.stop.wait(15)
            self.stop.wait(0.5)

    def index(self):
        while not self.stop.is_set():
            try:
                with self.state.transaction() as db:
                    pending = db.execute("SELECT owner, revision FROM agent_revisions WHERE indexed<>revision").fetchall()
                for owner, revision in pending:
                    if self.stop.is_set():
                        return
                    try:
                        self.refresh(owner, revision)
                    except Exception as error:
                        LOG.warning("Agent vector index refresh failed (%s).", type(error).__name__)
            except Exception as error:
                LOG.warning("Agent vector index could not read revisions (%s).", type(error).__name__)
            self.stop.wait(0.5)

    def search(self, owner, question, project=None):
        with self.state.transaction() as db:
            revision = db.execute("SELECT revision, indexed FROM agent_revisions WHERE owner=?", (owner,)).fetchone()
        if revision is None or revision[0] != revision[1]:
            return {"status": "indexing", "evidence": []}
        filters = {"owner": owner, "revision": revision[0]}
        if project is not None:
            filters["project_key"] = project.casefold()
        vector = embedding(question)
        if not any(vector):
            return {"status": "ready", "evidence": []}
        with self.lock:
            result = self.client.query_points(COLLECTION, query=vector, query_filter=self.where(**filters),
                                              limit=8, with_payload=True, score_threshold=0.12)
        points = result.points
        from .language_search import alternate_question
        alternate = alternate_question(question)
        if alternate and alternate.casefold() != question.casefold():
            with self.lock:
                more = self.client.query_points(COLLECTION, query=embedding(alternate), query_filter=self.where(**filters),
                                                limit=8, with_payload=True, score_threshold=0.12)
            points = ranked_union(points,more.points)
        retrieval = "lexical"
        if self.semantic and self.encoded.get(owner) == revision[0]:
            try:
                dense = local_embeddings(self.encoder, [question])[0]
                with self.lock:
                    if self.semantic.collection_exists(COLLECTION):
                        hits = self.semantic.query_points(COLLECTION, query=dense, query_filter=self.where(**filters),
                                                          limit=8, with_payload=True, score_threshold=0.5)
                        points = ranked_union(points, hits.points)
                        retrieval = "hybrid"
            except (OSError, HTTPException, ValueError, TypeError, KeyError, OverflowError):
                pass
        evidence = [
            {key: point.payload[key] for key in ("project", "kind", "ref", "title", "summary", "table")
             if key in point.payload}
            for point in points if all(point.payload.get(key) == value for key, value in filters.items())
        ]
        answer = evidence[0]["summary"] if evidence else None
        return {"status": "ready", "answer": answer, "evidence": evidence, "revision": revision[0],
                "retrieval": retrieval}

    def close(self):
        self.stop.set()
        self.thread.join()
        if self.semantic:
            self.encoder_thread.join()
            self.semantic.close()
        self.client.close()
