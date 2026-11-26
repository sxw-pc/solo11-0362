"""Run a command, replay the ledger, or inspect a local projection."""

import argparse
import json
import sqlite3
from contextlib import closing

from .audit import audit, snapshot
from .demo import demo
from .store import connect, dispatch, initialize
from .validation import Rejected, loads


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("demo")
    sub.add_parser("audit")
    snap = sub.add_parser("snapshot")
    snap.add_argument("projection", nargs="?")
    cmd = sub.add_parser("command")
    cmd.add_argument("request_id")
    cmd.add_argument("kind")
    args_input = cmd.add_mutually_exclusive_group(required=True)
    args_input.add_argument("--json")
    args_input.add_argument("--file", type=argparse.FileType("r", encoding="utf-8"))
    args = parser.parse_args(argv)
    try:
        if args.action == "audit":
            result = audit(args.db)
            status = 0 if result["verified"] else 1
        elif args.action == "snapshot":
            result, status = snapshot(args.db, args.projection), 0
        else:
            with closing(connect(args.db)) as db:
                initialize(db)
                if args.action == "demo":
                    result, status = demo(db), 0
                else:
                    if args.file:
                        with args.file:
                            raw = args.file.read(262_145)
                    else:
                        raw = args.json
                    result = dispatch(db, args.request_id, args.kind, loads(raw))
                    status = int(result.get("status") == "rejected")
    except Rejected as error:
        result, status = error.result, 1
    except (OSError, sqlite3.Error, ValueError) as error:
        result, status = {"status": "error", "message": str(error)}, 1
    print(json.dumps(result, ensure_ascii=True, sort_keys=True))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
