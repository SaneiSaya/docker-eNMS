"""Exercise the scanner and watchdog handler without starting eNMS services."""

import ast
from logging import getLogger
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock


REPO = Path(__file__).resolve().parents[2]


def load_method(file, cls, method, scope):
    parsed = ast.parse((REPO / "eNMS" / file).read_text())
    klass = next(node for node in parsed.body if isinstance(node, ast.ClassDef) and node.name == cls)
    function = next(node for node in klass.body if isinstance(node, ast.FunctionDef) and node.name == method)
    exec(compile(ast.Module(body=[function], type_ignores=[]), file, "exec"), scope)
    return scope[method]


class FilesManagerTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "files"
        self.root.mkdir()
        self.model = Mock()
        self.db = Mock()
        self.records = {}
        self.db.factory.side_effect = self.register
        self.db.fetch.side_effect = lambda kind, path, **kwargs: self.records.get(path)
        self.db.session.query.return_value.filter.return_value.all.side_effect = (
            lambda: list(self.records.values())
        )
        observer = Mock()
        scope = dict(
            Path=Path, db=self.db, env=Mock(), getLogger=getLogger,
            exists=lambda path: Path(path).exists(),
            vs=SimpleNamespace(file_path=self.root, models={"file": self.model},
                               settings={"files": {"ignored_types": [".tmp"], "log_events": False}}),
            FileSystemEventHandler=object, PollingObserver=lambda: observer,
            StaleDataError=type("StaleDataError", (Exception,), {}),
            IntegrityError=type("IntegrityError", (Exception,), {}),
        )
        self.scan = load_method("controller.py", "Controller", "scan_folder", scope)
        load_method("environment.py", "Environment", "monitor_filesystem", scope)(None)
        self.handler = observer.schedule.call_args.args[0]

    def register(self, kind, path):
        def move(path, move_file):
            self.assertFalse(move_file)
            self.records[path] = self.records.pop(record.path)
            record.path = path
            record.full_path = str(self.root / path.lstrip("/"))

        record = SimpleNamespace(path=path, full_path=str(self.root / path.lstrip("/")),
                                 kind=kind, status=None, update=move)
        self.records[path] = record
        return record

    def event(self, event_type, src, dest="", is_directory=False):
        self.handler.on_any_event(SimpleNamespace(
            event_type=event_type, src_path=str(self.root / src) if src else str(self.root),
            dest_path=str(self.root / dest) if dest else "", is_directory=is_directory,
        ))

    def test_root_and_existing_folders_are_scanned(self):
        (self.root / "playbooks/nested").mkdir(parents=True)
        (self.root / "playbooks/nested/latest.yml").touch()
        (self.root / "root.txt").touch()
        (self.root / "skip.tmp").touch()
        existing = self.register("folder", "/playbooks")
        missing = self.register("file", "/gone.txt")

        self.assertIsNone(self.scan(None, ">"))
        self.assertIs(self.records["/playbooks"], existing)
        self.assertEqual(missing.status, "Not Found")
        self.assertEqual(self.records["/playbooks/nested"].kind, "folder")
        self.assertEqual(self.records["/playbooks/nested/latest.yml"].kind, "file")
        self.assertIn("/root.txt", self.records)
        self.assertNotIn("/skip.tmp", self.records)
        self.assertNotIn("/", self.records)

    def test_nested_scan_keeps_segment_boundaries(self):
        folder = self.root / "playbooks"
        folder.mkdir()
        (folder / "new.yml").touch()
        self.assertIsNone(self.scan(None, ">playbooks"))
        self.assertIn("/playbooks/new.yml", self.records)
        self.model.full_path.startswith.assert_called_once_with(f"{folder}/", autoescape=True)

    def test_scanner_and_watcher_skip_symbolic_links(self):
        outside = self.root.parent / "other"
        outside.mkdir()
        (outside / "unmanaged.txt").touch()
        (self.root / "link").symlink_to(outside, target_is_directory=True)
        self.assertIn("error", self.scan(None, ">link"))
        self.scan(None)
        self.event("created", "link", is_directory=True)
        self.assertEqual(self.records, {})

    def test_watcher_handles_lifecycle(self):
        self.event("modified", "", is_directory=True)
        self.assertEqual(self.records, {})
        self.event("created", "draft.txt")
        self.assertEqual(self.records["/draft.txt"].status, "Created")
        self.event("modified", "draft.txt")
        self.assertEqual(self.records["/draft.txt"].status, "Modified")
        self.event("moved", "draft.txt", "final.txt")
        self.assertNotIn("/draft.txt", self.records)
        self.assertEqual(self.records["/final.txt"].status, "Moved")
        self.event("deleted", "final.txt")
        self.assertEqual(self.records["/final.txt"].status, "Deleted")

    def test_watcher_recovers_after_failed_event(self):
        self.db.factory.side_effect = ValueError("synthetic dispatch failure")
        with self.assertLogs(level="ERROR"):
            self.event("created", "bad.txt")
        self.db.session.rollback.assert_called_once()
        self.db.session.remove.assert_called_once()

        self.db.factory.side_effect = self.register
        self.event("created", "next.txt")
        self.assertEqual(self.records["/next.txt"].status, "Created")


if __name__ == "__main__":
    main()
