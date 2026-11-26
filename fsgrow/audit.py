"""Read-only snapshot and independent reconstruction using original commands."""

import json
import sqlite3
from contextlib import closing

from .store import connect, dispatch, initialize, many, transaction
from .validation import Rejected, loads, need

BOOK = ("command_journal", "command_outputs", "command_tip")


def rows(db, name):
    columns = db.execute(f'PRAGMA table_info("{name}")').fetchall()
    key = sorted((row[5], row[1]) for row in columns if row[5])
    if not key:
        raise ValueError(f"Missing projection identity for {name}")
    order = ", ".join('"' + column.replace('"', '""') + '"' for _, column in key)
    return many(db, f'SELECT * FROM "{name}" ORDER BY {order}')


def snapshot(path, projection=None):
    from .routes import PROJECTIONS

    allowed = (*PROJECTIONS, *BOOK)
    need(projection is None or projection in allowed, "unknown_projection", projection=projection)
    with closing(connect(path, readonly=True)) as db, transaction(db):
        if projection is not None:
            return {projection: rows(db, projection)}
        return {name: rows(db, name) for name in allowed}


def audit(path):
    from .routes import PROJECTIONS

    differences = []
    try:
        with closing(connect(path, readonly=True)) as original, transaction(original):
            with closing(connect(":memory:")) as rebuilt:
                initialize(rebuilt)
                commands = rows(original, "command_journal")
                for index, command in enumerate(commands, 1):
                    if command["seq"] != index:
                        differences.append({"table": "command_journal", "missing_sequence": index})
                        break
                    try:
                        dispatch(rebuilt, command["request_id"], command["kind"], loads(command["payload"]))
                    except (Rejected, ValueError, sqlite3.Error) as error:
                        differences.append({"table": "command_journal", "sequence": index,
                                            "error": str(error)})
                        break
                for name in (*PROJECTIONS, *BOOK):
                    expected = rows(rebuilt, name)
                    actual = rows(original, name)
                    if expected != actual:
                        differences.append({"table": name, "replayed_rows": len(expected),
                                            "stored_rows": len(actual)})
    except (sqlite3.Error, ValueError) as error:
        differences.append({"table": "database", "error": str(error)})
        commands = []
    return {"verified": not differences, "differences": differences,
            "original_commands": len(commands), "compared_projections": list(PROJECTIONS),
            "compared_output_log": "command_outputs"}


def demo_outputs(db):
    return [json.loads(row["outcome"]) for row in rows(db, "command_outputs")]
