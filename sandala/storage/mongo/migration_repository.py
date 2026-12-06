from __future__ import annotations

from typing import Any

from pymongo import ReadPreference, UpdateOne
from pymongo.errors import DuplicateKeyError


MIGRATION_COLLECTION = "_sandala_migrations"
INTERNAL_COLLECTIONS = {
    "_modules", "_entities", "_assets", "_auth_sessions", "_pat_tokens", MIGRATION_COLLECTION,
}


class MigrationRepository:
    """Migration I/O only; constructing this repository does not modify MongoDB."""

    def __init__(self, db):
        # Both history and source data must come from the primary, not a lagging replica.
        self._db = db.with_options(read_preference=ReadPreference.PRIMARY)
        self._state = self._db[MIGRATION_COLLECTION]

    def read_state(self) -> dict | None:
        return self._state.find_one({"_id": "state"})

    def has_foreign_metadata(self) -> bool:
        return self._state.find_one({"_id": {"$ne": "state"}}, {"_id": 1}) is not None

    def declared_modules(self) -> list[str]:
        names = set(self._db["_modules"].distinct("name"))
        names.update(self._db["_entities"].distinct("module"))
        return sorted(name for name in names if isinstance(name, str) and name)

    def node_collections(self) -> list[str]:
        names = set(self.declared_modules())
        # Deleting a module can leave a collection containing soft-deleted nodes.
        for name in self._db.list_collection_names():
            if name in INTERNAL_COLLECTIONS or name.startswith("system."):
                continue
            if "sandala_id_unique" in self._db[name].index_information():
                names.add(name)
        return sorted(names)

    def has_installation_state(self) -> bool:
        # Empty owned collections can still contain indexes that require migration.
        names = set(self._db.list_collection_names())
        return bool(names.intersection(INTERNAL_COLLECTIONS - {MIGRATION_COLLECTION}) or self.node_collections())

    def ensure_state(self) -> None:
        try:
            self._state.insert_one({"_id": "state", "format_version": 1, "applied": [], "lock": None})
        except DuplicateKeyError:
            pass

    def acquire_lock(self, lock: dict, *, previous_owner: str | None = None) -> bool:
        predicate: dict[str, Any] = {"_id": "state"}
        predicate["lock.owner" if previous_owner is not None else "lock"] = previous_owner
        return self._state.update_one(predicate, {"$set": {"lock": lock}}).matched_count == 1

    def owns_lock(self, owner: str) -> bool:
        return self._state.find_one({"_id": "state", "lock.owner": owner}, {"_id": 1}) is not None

    def release_lock(self, owner: str) -> None:
        self._state.update_one({"_id": "state", "lock.owner": owner}, {"$set": {"lock": None}})

    def initialize_current(self, owner: str, applied: list[dict]) -> bool:
        return self._state.update_one(
            {"_id": "state", "lock.owner": owner, "applied": [], "running": {"$exists": False}},
            {"$set": {"applied": applied}},
        ).matched_count == 1

    def start_migration(self, owner: str, migration_id: str, started_at: str) -> bool:
        return self._state.update_one(
            {"_id": "state", "lock.owner": owner},
            {"$set": {"running": {"id": migration_id, "started_at": started_at}}},
        ).matched_count == 1

    def complete_migration(self, owner: str, migration_id: str, applied_at: str) -> bool:
        return self._state.update_one(
            {"_id": "state", "lock.owner": owner, "running.id": migration_id},
            {"$push": {"applied": {"id": migration_id, "applied_at": applied_at}}, "$unset": {"running": ""}},
        ).matched_count == 1

    def record_failure(self, owner: str, migration_id: str, error_type: str) -> None:
        self._state.update_one(
            {"_id": "state", "lock.owner": owner, "running.id": migration_id},
            {"$set": {"running.error_type": error_type}},
        )

    def iter_schemas(self):
        return self._db["_entities"].find({}, {"_id": 0, "module": 1, "entity": 1, "schema": 1})

    def iter_position_metadata(self, module: str):
        return (
            self._db[module].find({}, {"_id": 0, "id": 1, "parent": 1, "position": 1})
            .sort([("parent", 1), ("_id", 1)]).allow_disk_use(True).batch_size(1000)
        )

    def fill_positions(self, module: str, updates: list[dict]) -> int:
        if updates:
            result = self._db[module].bulk_write([
                UpdateOne({"id": item["id"], "position": {"$exists": False}}, {"$set": {"position": item["position"]}})
                for item in updates
            ], ordered=True)
            return result.matched_count
        return 0

    def indexes(self, module: str) -> dict:
        return self._db[module].index_information()

    def drop_index(self, module: str, name: str) -> None:
        self._db[module].drop_index(name)

    def create_index(self, module: str, name: str, keys: list[tuple[str, int]], *, unique: bool = False) -> None:
        self._db[module].create_index(keys, name=name, unique=unique)
