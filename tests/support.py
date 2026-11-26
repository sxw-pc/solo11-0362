import itertools
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory


from fsgrow.store import connect, dispatch, initialize


class LedgerCase(unittest.TestCase):
    def open_ledger(self):
        temp = self.enterContext(TemporaryDirectory(dir=Path(__file__).parents[1]))
        path = Path(temp) / "data.sqlite"
        db = self.enterContext(closing(connect(path)))
        initialize(db)
        count = itertools.count(1)

        def call(kind, **payload):
            return dispatch(db, f"command-{next(count):03}", kind, payload)

        return db, path, call

    def setUp(self):
        self.db, self.path, self.call = self.open_ledger()

    def assertCode(self, result, code):
        self.assertEqual(result.get("status"), "rejected", result)
        self.assertEqual(result.get("code"), code, result)
