import json
import sqlite3
from contextlib import closing

from fsgrow.audit import audit, snapshot
from fsgrow.demo import demo
from tests.support import LedgerCase


class Reconstruction(LedgerCase):
    def test_reconstruction_uses_empty_database_and_keeps_source_read_only(self):
        result = demo(self.db)
        before = self.path.read_bytes()
        stored = snapshot(self.path)
        report = audit(self.path)
        self.assertTrue(report["verified"], report)
        self.assertEqual(report["original_commands"], result["commands"])
        self.assertEqual([json.loads(item["outcome"]) for item in stored["command_outputs"]], result["outcomes"])
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(stored, snapshot(self.path))

    def test_missing_input_changed_output_and_deleted_projections_are_detected_independently(self):
        demo(self.db)
        changes = {
            "device_attempts": "DELETE FROM device_attempts",
            "filesystem_attempts": "DELETE FROM filesystem_attempts",
            "plan_nodes": "DELETE FROM plan_nodes",
            "command_journal": "DELETE FROM command_journal WHERE seq=(SELECT MIN(seq) FROM command_journal)",
            "command_outputs": "UPDATE command_outputs SET outcome='{}' WHERE seq=1",
        }
        for table, sql in changes.items():
            with self.subTest(table=table):
                path = self.path.with_name(f"altered-{table}.sqlite")
                with closing(sqlite3.connect(path)) as altered:
                    self.db.backup(altered)
                    altered.execute(sql)
                    altered.commit()
                before = path.read_bytes()
                report = audit(path)
                self.assertFalse(report["verified"], report)
                self.assertIn(table, {item["table"] for item in report["differences"]})
                self.assertEqual(before, path.read_bytes())
