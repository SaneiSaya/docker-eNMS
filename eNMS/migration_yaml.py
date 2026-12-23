"""Read migration YAML without accepting arbitrary Python objects."""

from yaml import SafeLoader, load


class MigrationLoader(SafeLoader):
    """Standard YAML data and the legacy tuple tag found in eNMS exports."""


def _construct_tuple(loader, node):
    return tuple(loader.construct_sequence(node, deep=True))


MigrationLoader.add_constructor("tag:yaml.org,2002:python/tuple", _construct_tuple)


def load_migration_yaml(stream):
    """Load a migration stream while rejecting any other Python-specific tag."""
    return load(stream, Loader=MigrationLoader)
