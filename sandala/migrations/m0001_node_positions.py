"""Backfill system-managed positions and replace the former node-query indexes.

Published migration modules are immutable; subsequent changes need a new ID.
"""
from __future__ import annotations

from sandala.storage.mongo.migration_repository import INTERNAL_COLLECTIONS

from .context import MigrationContext
from .errors import MigrationError


_OLD_INDEXES = {
    "sandala_entity_deleted_id": [("entity", 1), ("deleted", 1), ("_id", 1)],
    "sandala_parent_deleted_id": [("parent", 1), ("deleted", 1), ("_id", 1)],
}
_NEW_INDEXES = {
    "sandala_id_unique": ([("id", 1)], True),
    "sandala_entity_deleted_position_id": ([("entity", 1), ("deleted", 1), ("position", 1), ("_id", 1)], False),
    "sandala_parent_deleted_position_id": ([("parent", 1), ("deleted", 1), ("position", 1), ("_id", 1)], False),
}
# These are the target format of this migration, not mutable runtime defaults.
_POSITION_STEP = 1024
_MAX_POSITION = 2**53 - 1
_MIN_POSITION = -_MAX_POSITION
_BATCH_SIZE = 500


def upgrade(context: MigrationContext) -> None:
    repository = context.repository
    # Check every schema before changing any node, including schemas in users.
    for document in repository.iter_schemas():
        schema = document.get("schema", {})
        if "position" in schema.get("properties", {}) or "position" in schema.get("required", []):
            raise MigrationError(
                f"User-defined field 'position' conflicts with the system field in "
                f"{document.get('module')}/{document.get('entity')}; resolve the conflict before upgrading"
            )

    modules = repository.node_collections()
    for module in modules:
        if module in INTERNAL_COLLECTIONS or module.startswith("system."):
            raise MigrationError(f"Module '{module}' conflicts with an internal collection; resolve it before upgrading")
        indexes = repository.indexes(module)
        expected_indexes = {name: (keys, False) for name, keys in _OLD_INDEXES.items()} | _NEW_INDEXES
        for name, (expected, unique) in expected_indexes.items():
            index = indexes.get(name)
            if index is not None and (
                list(index.get("key", [])) != expected or bool(index.get("unique", False)) != unique
                or index.get("sparse") or index.get("partialFilterExpression")
            ):
                raise MigrationError(f"Index '{module}.{name}' has an unexpected definition; it will not be changed")

    for module in modules:
        context.require_lock()
        repository.create_index(module, "sandala_id_unique", [("id", 1)], unique=True)
        previous_parent = object()
        rank = 0
        updates: list[dict] = []
        for node in repository.iter_position_metadata(module):
            if not isinstance(node.get("id"), str) or not node["id"] or "parent" not in node or (
                node["parent"] is not None and not isinstance(node["parent"], str)
            ):
                raise MigrationError(f"Collection '{module}' contains invalid node identity or parent metadata")
            if node["parent"] != previous_parent:
                previous_parent = node["parent"]
                rank = 0
            rank += 1
            if "position" in node:
                value = node["position"]
                if isinstance(value, bool) or not isinstance(value, int) or not _MIN_POSITION <= value <= _MAX_POSITION:
                    raise MigrationError(f"Node '{module}/{node['id']}' has an invalid existing position")
                continue
            position = rank * _POSITION_STEP
            if position > _MAX_POSITION:
                raise MigrationError(f"Sibling group in '{module}' exceeds the supported position range")
            updates.append({"id": node["id"], "position": position})
            if len(updates) >= _BATCH_SIZE:
                context.require_lock()
                _fill_batch(context, module, updates)
                updates = []
        context.require_lock()
        _fill_batch(context, module, updates)
        # Create replacements first, so a failed creation does not remove old indexes.
        for name, (keys, unique) in _NEW_INDEXES.items():
            context.require_lock()
            repository.create_index(module, name, keys, unique=unique)
        for name in _OLD_INDEXES:
            if name in repository.indexes(module):
                context.require_lock()
                repository.drop_index(module, name)


def _fill_batch(context: MigrationContext, module: str, updates: list[dict]) -> None:
    if context.repository.fill_positions(module, updates) != len(updates):
        raise MigrationError(f"Nodes in '{module}' changed during migration; stop every writer before retrying")
