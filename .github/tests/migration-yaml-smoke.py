"""Exercise the migration parser without bootstrapping eNMS or a database."""

from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
from pathlib import Path
import unittest

from yaml import SafeLoader, YAMLError, load

ROOT = Path(__file__).resolve().parents[2]
spec = spec_from_file_location("migration_yaml", ROOT / "eNMS" / "migration_yaml.py")
migration_yaml = module_from_spec(spec)
spec.loader.exec_module(migration_yaml)


class MigrationLoaderTest(unittest.TestCase):
    def test_legacy_nested_tuples_preserve_python_types(self):
        raw = """config:
          !!python/tuple [node, 12]: !!python/tuple [name, !!python/tuple [3, 4]]
        """
        self.assertEqual(
            migration_yaml.load_migration_yaml(StringIO(raw)),
            {"config": {("node", 12): ("name", (3, 4))}},
        )

    def test_standard_yaml_types_and_aliases(self):
        raw = "a: &fixture [null, true, 1, 2.5, abc]\nb: *fixture\n"
        result = migration_yaml.load_migration_yaml(raw)
        self.assertEqual(result["a"], [None, True, 1, 2.5, "abc"])
        self.assertIs(result["a"], result["b"])

    def test_unapproved_tags_fail_closed(self):
        # Inert values: none refer to an actual module, class, or callable.
        for raw in (
            "x: !custom inert",
            "x: !!python/object:fixture.Unavailable {}",
            "x: !!python/object/new:fixture.Unavailable []",
            "x: !!python/object/apply:fixture.unavailable []",
            "x: !!python/name:fixture.unavailable ''",
            "x: !!python/tuple not-a-sequence",
            "x: !!python/tuple [!custom inert]",
        ):
            with self.subTest(raw=raw), self.assertRaises(YAMLError):
                migration_yaml.load_migration_yaml(raw)

    def test_does_not_modify_generic_safe_loader(self):
        with self.assertRaises(YAMLError):
            load("!!python/tuple [1, 2]", Loader=SafeLoader)

    def test_original_migration_exports(self):
        data = ROOT / "files" / "migrations"
        variants = sorted(path for path in data.iterdir() if path.is_dir())
        self.assertTrue(variants)
        for directory in variants:
            files = sorted(directory.glob("*.yaml"))
            self.assertTrue(files, directory)
            for path in files:
                with self.subTest(path=path.relative_to(ROOT)):
                    with path.open(encoding="utf-8") as stream:
                        result = migration_yaml.load_migration_yaml(stream)
                    if path.stem == "metadata":
                        self.assertIsInstance(result, dict)
                    else:
                        self.assertIsInstance(result, list)


if __name__ == "__main__":
    unittest.main()
