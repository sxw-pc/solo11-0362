"""SQLite storage and deterministic command dispatch."""

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .validation import Rejected, encode, identifier, loads

LEDGER = """
CREATE TABLE command_journal (
    seq INTEGER PRIMARY KEY CHECK(seq > 0), request_id TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL, payload TEXT NOT NULL, digest TEXT NOT NULL
);
CREATE TABLE command_outputs (
    seq INTEGER PRIMARY KEY REFERENCES command_journal(seq), outcome TEXT NOT NULL
);
CREATE TABLE command_tip (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1), last_seq INTEGER NOT NULL,
    digest TEXT NOT NULL
);
INSERT INTO command_tip VALUES (1, 0, 'genesis');
PRAGMA user_version = 1;
"""


def connect(path, readonly=False):
    source = Path(path).resolve().as_uri() + "?mode=ro" if readonly else str(path)
    db = sqlite3.connect(source, uri=readonly, isolation_level=None, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    if readonly:
        db.execute("PRAGMA query_only = ON")
    return db


@contextmanager
def transaction(db, write=False):
    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
    try:
        yield
    except BaseException:
        db.rollback()
        raise
    else:
        db.commit()


def initialize(db):
    # Serialize schema creation alongside first use by another local process.
    with transaction(db, write=True):
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == 1:
            return
        if version != 0:
            raise Rejected("unsupported_database_version", version=version)
        existing = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        if existing:
            raise Rejected("unrecognized_database")
        schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
        for statement in (schema + "\n" + LEDGER).split(";"):
            if statement.strip():
                db.execute(statement)


def one(db, sql, args=()):
    row = db.execute(sql, args).fetchone()
    return dict(row) if row is not None else None


def many(db, sql, args=()):
    return [dict(row) for row in db.execute(sql, args)]


def fingerprint(previous, seq, request_id, kind, payload):
    return hashlib.sha256(encode([previous, seq, request_id, kind, payload]).encode()).hexdigest()


def dispatch(db, request_id, kind, payload):
    from .routes import COMMANDS

    identifier(request_id, "request_id")
    identifier(kind, "command")
    raw = encode(payload)
    payload = loads(raw)
    with transaction(db, write=True):
        prior = one(db, "SELECT * FROM command_journal WHERE request_id=?", (request_id,))
        if prior:
            if (prior["kind"], prior["payload"]) != (kind, raw):
                return {"status": "rejected", "code": "request_id_in_use"}
            output = one(db, "SELECT outcome FROM command_outputs WHERE seq=?", (prior["seq"],))
            if output is None:
                raise Rejected("missing_command_output", request_id=request_id)
            return json.loads(output["outcome"])
        tip = one(db, "SELECT * FROM command_tip WHERE singleton=1")
        seq = tip["last_seq"] + 1
        db.execute("SAVEPOINT business")
        try:
            if kind not in COMMANDS:
                raise Rejected("unknown_command", command=kind)
            outcome = COMMANDS[kind](db, payload)
        except Rejected as error:
            db.execute("ROLLBACK TO business")
            outcome = error.result
        db.execute("RELEASE business")
        digest = fingerprint(tip["digest"], seq, request_id, kind, raw)
        db.execute("INSERT INTO command_journal VALUES (?,?,?,?,?)", (seq, request_id, kind, raw, digest))
        db.execute("INSERT INTO command_outputs VALUES (?,?)", (seq, encode(outcome)))
        db.execute("UPDATE command_tip SET last_seq=?, digest=? WHERE singleton=1", (seq, digest))
        return outcome
