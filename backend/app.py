"""Task-board API: Flask + Postgres.

Has no Datadog code in it: tracing comes from Single Step Instrumentation
(injected at pod start). Logs JSON to stdout for the Agent to collect, including
the dd.* trace fields that tie each log line to its trace.
"""
import json
import logging
import os
import random
import sys
import time
from contextlib import contextmanager

import psycopg2
import psycopg2.extras
import psycopg2.pool
from flask import Flask, jsonify, request
from werkzeug.exceptions import HTTPException

app = Flask(__name__)

POD_NAME = os.getenv("POD_NAME", "local")
APP_VERSION = os.getenv("APP_VERSION", "0.1.0")


# ---- JSON logging to stdout -------------------------------------------------
class JsonFormatter(logging.Formatter):
    def format(self, record):
        payload = {
            "timestamp": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "message": record.getMessage(),
            "logger": record.name,
        }
        for key in ("method", "path", "status", "duration_ms"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        # Trace correlation. The Datadog tracer (injected by Single Step
        # Instrumentation, with DD_LOGS_INJECTION=true) attaches dd.* attributes to
        # every log record, but a custom formatter only emits what it is told to,
        # so write them out. Datadog parses JSON logs automatically and links a
        # log to its trace through dd.trace_id / dd.span_id.
        dd = {k.split(".", 1)[1]: v for k, v in record.__dict__.items()
              if k.startswith("dd.") and v not in (None, "", "0")}
        if dd:
            payload["dd"] = dd
        if record.exc_info:
            payload["error"] = self.formatException(record.exc_info)
        return json.dumps(payload)


# stdout on purpose: Kubernetes marks stderr lines as errors, and Datadog follows.
_handler = logging.StreamHandler(sys.stdout)
_handler.setFormatter(JsonFormatter())
log = logging.getLogger("tasks-api")
log.setLevel(logging.INFO)
log.addHandler(_handler)
log.propagate = False

# ---- Database ---------------------------------------------------------------
DB = dict(
    host=os.getenv("DB_HOST", "localhost"),
    port=int(os.getenv("DB_PORT", "5432")),
    dbname=os.getenv("DB_NAME", "tasks"),
    user=os.getenv("DB_USER", "tasks"),
    password=os.getenv("DB_PASSWORD", "tasks"),
    connect_timeout=3,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id         SERIAL PRIMARY KEY,
    title      TEXT NOT NULL,
    done       BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""

_pool = None  # one pool per gunicorn worker, created lazily


def get_pool():
    global _pool
    if _pool is None:
        pool = psycopg2.pool.ThreadedConnectionPool(1, 8, **DB)
        conn = pool.getconn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_advisory_lock(4242)")  # workers start together
                cur.execute(SCHEMA)
                cur.execute("SELECT pg_advisory_unlock(4242)")
            conn.commit()
        finally:
            pool.putconn(conn)
        _pool = pool
        log.info("database pool ready")
    return _pool


@contextmanager
def db():
    pool = get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            yield cur
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        pool.putconn(conn)


def task_json(row):
    return {
        "id": row["id"],
        "title": row["title"],
        "done": row["done"],
        "created_at": row["created_at"].isoformat(),
    }


# ---- Request logging --------------------------------------------------------
@app.before_request
def _start_timer():
    request.environ["_start"] = time.perf_counter()


@app.after_request
def _log_request(resp):
    if request.path not in ("/healthz", "/readyz"):
        ms = round((time.perf_counter() - request.environ["_start"]) * 1000, 2)
        log.info(
            "request",
            extra={"method": request.method, "path": request.path,
                   "status": resp.status_code, "duration_ms": ms},
        )
    return resp


# ---- Health -----------------------------------------------------------------
@app.get("/healthz")
def healthz():
    """Liveness: process is up (does not touch the DB)."""
    return jsonify(status="ok")


@app.get("/readyz")
def readyz():
    """Readiness: can we reach Postgres?"""
    try:
        with db() as cur:
            cur.execute("SELECT 1")
        return jsonify(status="ready")
    except Exception as exc:  # noqa: BLE001
        return jsonify(status="not ready", error=str(exc)), 503


# ---- API --------------------------------------------------------------------
@app.get("/api/info")
def info():
    return jsonify(service="tasks-api", version=APP_VERSION, pod=POD_NAME)


@app.get("/api/tasks")
def list_tasks():
    status = request.args.get("status")  # "open" | "done" | None
    sql = "SELECT * FROM tasks"
    if status == "open":
        sql += " WHERE NOT done"
    elif status == "done":
        sql += " WHERE done"
    sql += " ORDER BY created_at DESC, id DESC LIMIT 200"
    with db() as cur:
        cur.execute(sql)
        return jsonify([task_json(r) for r in cur.fetchall()])


@app.post("/api/tasks")
def create_task():
    body = request.get_json(silent=True) or {}
    title = (body.get("title") or "").strip()
    if not title:
        return jsonify(error="title is required"), 400
    if len(title) > 200:
        return jsonify(error="title too long (max 200)"), 400
    with db() as cur:
        cur.execute("INSERT INTO tasks (title) VALUES (%s) RETURNING *", (title,))
        return jsonify(task_json(cur.fetchone())), 201


@app.get("/api/tasks/<int:task_id>")
def get_task(task_id):
    with db() as cur:
        cur.execute("SELECT * FROM tasks WHERE id = %s", (task_id,))
        row = cur.fetchone()
    if not row:
        return jsonify(error="not found"), 404
    return jsonify(task_json(row))


@app.patch("/api/tasks/<int:task_id>")
def update_task(task_id):
    body = request.get_json(silent=True) or {}
    with db() as cur:
        cur.execute(
            "UPDATE tasks SET done = COALESCE(%s, done), title = COALESCE(%s, title) "
            "WHERE id = %s RETURNING *",
            (body.get("done"), (body.get("title") or None), task_id),
        )
        row = cur.fetchone()
    if not row:
        return jsonify(error="not found"), 404
    return jsonify(task_json(row))


@app.delete("/api/tasks/<int:task_id>")
def delete_task(task_id):
    with db() as cur:
        cur.execute("DELETE FROM tasks WHERE id = %s", (task_id,))
        deleted = cur.rowcount
    if not deleted:
        return jsonify(error="not found"), 404
    return "", 204


@app.get("/api/stats")
def stats():
    with db() as cur:
        cur.execute(
            "SELECT count(*) AS total, "
            "count(*) FILTER (WHERE done) AS done FROM tasks"
        )
        row = cur.fetchone()
    return jsonify(total=row["total"], done=row["done"], open=row["total"] - row["done"])


# ---- Chaos endpoints (for practicing monitors / traces / profiling) ---------
@app.get("/api/debug/cpu")
def debug_cpu():
    """CPU-bound: naive fibonacci. ?n=30 (max 35)."""
    n = min(int(request.args.get("n", 30)), 35)

    def fib(x):
        return x if x < 2 else fib(x - 1) + fib(x - 2)

    return jsonify(n=n, result=fib(n))


@app.get("/api/debug/slow")
def debug_slow():
    """Latency: sleeps 0.2-2s, or ?ms=."""
    ms = int(request.args.get("ms", random.randint(200, 2000)))
    time.sleep(ms / 1000)
    return jsonify(slept_ms=ms)


@app.get("/api/debug/slow-query")
def debug_slow_query():
    """Slow DB call via pg_sleep, for database-side latency. ?seconds=1"""
    secs = min(float(request.args.get("seconds", 1)), 5)
    with db() as cur:
        cur.execute("SELECT pg_sleep(%s)", (secs,))
    return jsonify(slept_seconds=secs)


@app.get("/api/debug/error")
def debug_error():
    """Fails ~50% of the time (?rate=0..1)."""
    if random.random() < float(request.args.get("rate", 0.5)):
        raise RuntimeError("simulated failure")
    return jsonify(ok=True)


@app.errorhandler(Exception)
def handle_exception(exc):
    if isinstance(exc, HTTPException):  # 404/405 etc. are not server errors
        return jsonify(error=exc.description), exc.code
    log.exception("unhandled exception")
    return jsonify(error=str(exc)), 500


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080)
