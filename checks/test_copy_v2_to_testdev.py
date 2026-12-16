"""Offline safety checks; no SQL Server connection is opened."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

spec = importlib.util.spec_from_file_location(
    "copy_v2", Path(__file__).resolve().parents[1] / "migration/copy_v2_to_testdev.py"
)
copy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(copy)


class CopySafetyTests(unittest.TestCase):
    def setUp(self):
        self.column = ("id", "sys", "int", 4, 10, 0, False, True, False, 0, None, 56)
        self.table = ("dbo", "users")

    def test_destination_only_tables_are_not_copied(self):
        source = {self.table: [self.column]}
        destination = {**source, ("dbo", "development"): [self.column]}
        self.assertEqual(copy.plan(source, destination), [self.table])

    def test_missing_or_different_schema_rejected(self):
        source = {self.table: [self.column]}
        for destination in ({}, {self.table: []}):
            with self.assertRaises(RuntimeError):
                copy.plan(source, destination)

    def test_empty_source_rejected(self):
        with self.assertRaises(RuntimeError):
            copy.plan({}, {})

    def test_identifier_escaping(self):
        self.assertEqual(copy.quote("a]b"), "[a]]b]")

    def test_schema_failure_rolls_back_without_mutations(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value
        cursor.execute.return_value.fetchone.return_value = (1,)
        with patch.object(copy, "catalog", side_effect=[{self.table: [self.column]}, {}]):
            with self.assertRaises(RuntimeError):
                copy.refresh(connection, apply=True)
        connection.rollback.assert_called_once()
        connection.commit.assert_not_called()
        sql = " ".join(call.args[0] for call in cursor.execute.call_args_list)
        self.assertNotIn("DELETE", sql)
        self.assertNotIn("ALTER", sql)


if __name__ == "__main__":
    unittest.main()
