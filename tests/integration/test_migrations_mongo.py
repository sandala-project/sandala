from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Event
from uuid import uuid4

from bson import ObjectId
from jsonschema import Draft7Validator, FormatChecker
import pytest

from sandala.core.services.node_service import NodeService
from sandala.core.validation.schema_validator import build_effective_node_schema
from sandala.migrations import MigrationContext, MigrationError, MigrationRunner
from sandala.migrations.context import Migration
from sandala.migrations import m0001_node_positions
from sandala.storage.mongo.entity_repository import EntityRepository
from sandala.storage.mongo.migration_repository import MIGRATION_COLLECTION, MigrationRepository
from sandala.storage.mongo.node_repository import NodeRepository
from tests.integration.helpers import mongo_services


pytestmark = pytest.mark.integration
_MIGRATION_ID = "0001_node_positions"
_OWNER = "10000000-0000-4000-8000-000000000001"
_GROUP = "10000000-0000-4000-8000-000000000002"


@pytest.fixture(scope="module")
def migration_client():
    with mongo_services(mongo_db="migration_test_support") as (_, _, nodes):
        client = nodes._db.client
        try:
            yield client
        finally:
            client.close()


@pytest.fixture
def database(migration_client):
    name = "sandala_migration_it_" + uuid4().hex
    db = migration_client[name]
    try:
        yield db
    finally:
        migration_client.drop_database(name)


def _schema(entity="Book"):
    return {
        "title": entity, "type": "object", "additionalProperties": False, "required": [],
        "properties": {"name": {"type": "string", "x-meta": {
            "semantic-type": "String", "visibility-mode": "all", "write-mode": "all",
        }}},
        "x-meta": {"children": {"entities": []}, "perm": {"default": {
            role: {"r": True, "w": True, "p": True} for role in ("owner", "group", "others")
        }}},
    }


def _node(index, public_index, *, parent=None, deleted=False, entity="Book"):
    return {
        "_id": ObjectId(f"{index:024x}"),
        "id": f"61000000-0000-4610-8610-{public_index:012d}", "entity": entity,
        "parent": parent, "ancestors": [] if parent is None else [parent], "depth": 0 if parent is None else 1,
        "deleted": deleted, "owner": _OWNER, "group": _GROUP,
        "perm": {role: {"r": True, "w": True, "p": True} for role in ("owner", "group", "others")},
        "cdate": "2026-01-01T00:00:00Z", "mdate": "2026-01-02T00:00:00Z", "name": f"node-{index}",
    }


def _legacy(database):
    database["_modules"].insert_one({"name": "library"})
    database["_entities"].insert_many([
        {"module": "library", "entity": entity, "schema": _schema(entity)} for entity in ("Book", "Article")
    ])
    documents = [_node(1, 3), _node(2, 1, deleted=True, entity="Article"), _node(3, 2)]
    documents.extend([_node(4, 5, parent=documents[0]["id"]), _node(5, 4, parent=documents[0]["id"])])
    database["library"].insert_many(documents)
    database["library"].create_index("id", name="sandala_id_unique", unique=True)
    database["library"].create_index(
        [("entity", 1), ("deleted", 1), ("_id", 1)], name="sandala_entity_deleted_id",
    )
    database["library"].create_index(
        [("parent", 1), ("deleted", 1), ("_id", 1)], name="sandala_parent_deleted_id",
    )
    database["library"].create_index("name", name="integrator_name", unique=True)
    return documents


def _runner(database, migrations=None):
    context = MigrationContext({}, MigrationRepository(database))
    return MigrationRunner(context) if migrations is None else MigrationRunner(context, migrations)


def test_position_migration_preserves_data_and_order_and_updates_only_owned_indexes(database):
    before = _legacy(database)
    runner = _runner(database)
    assert database[MIGRATION_COLLECTION].find_one() is None
    with pytest.raises(MigrationError, match="migration is required"):
        runner.ensure_compatible()
    assert database[MIGRATION_COLLECTION].find_one() is None
    assert runner.upgrade() == [_MIGRATION_ID]
    runner.ensure_compatible()
    assert runner.upgrade() == []

    after = list(database["library"].find().sort("_id", 1))
    assert [doc["position"] for doc in after] == [1024, 2048, 3072, 1024, 2048]
    for old, new in zip(before, after):
        assert {key: value for key, value in new.items() if key != "position"} == old
        effective_schema = build_effective_node_schema(_schema(new["entity"]))
        Draft7Validator(effective_schema, format_checker=FormatChecker()).validate({key: value for key, value in new.items() if key != "_id"})
    indexes = database["library"].index_information()
    assert set(indexes) == {
        "_id_", "sandala_id_unique", "sandala_entity_deleted_position_id",
        "sandala_parent_deleted_position_id", "integrator_name",
    }
    assert indexes["integrator_name"]["unique"]
    assert indexes["sandala_parent_deleted_position_id"]["key"] == [
        ("parent", 1), ("deleted", 1), ("position", 1), ("_id", 1),
    ]
    service = NodeService(EntityRepository(database), NodeRepository(database), None)
    assert service.query("library", {"filter": {"parent": None}, "project": ["id"]}) == [
        {"id": before[index]["id"]} for index in (0, 2)
    ]


def test_position_migration_restarts_after_partial_batch_and_preserves_existing_positions(database, monkeypatch):
    before = _legacy(database)
    database["library"].update_one({"id": before[-1]["id"]}, {"$set": {"position": -99}})
    repository = MigrationRepository(database)
    original_fill = repository.fill_positions
    monkeypatch.setattr(m0001_node_positions, "_BATCH_SIZE", 1)
    calls = []

    def fail_after_first_batch(module, updates):
        result = original_fill(module, updates)
        calls.append(len(updates))
        if len(calls) == 1:
            raise RuntimeError("injected after committed batch")
        return result

    monkeypatch.setattr(repository, "fill_positions", fail_after_first_batch)
    runner = MigrationRunner(MigrationContext({}, repository))
    with pytest.raises(MigrationError, match="not been rolled back"):
        runner.upgrade()
    assert runner.status().applied == ()
    assert runner.status().running == _MIGRATION_ID
    assert runner.status().lock is None
    assert database["library"].count_documents({"position": {"$exists": True}}) == 2
    assert runner.upgrade() == [_MIGRATION_ID]
    assert database["library"].find_one({"id": before[-1]["id"]})["position"] == -99
    assert all(doc["mdate"] == before[0]["mdate"] for doc in database["library"].find())


@pytest.mark.parametrize("conflict", ["schema-field", "old-index", "new-index"])
def test_position_migration_preflight_does_not_change_nodes_or_indexes_on_conflict(database, conflict):
    _legacy(database)
    if conflict == "schema-field":
        database["_entities"].insert_one({
            "module": "users", "entity": "user", "schema": {"properties": {"position": {"type": "string"}}},
        })
    else:
        name = "sandala_parent_deleted_id" if conflict == "old-index" else "sandala_parent_deleted_position_id"
        if conflict == "old-index":
            database["library"].drop_index(name)
        database["library"].create_index("name", name=name)
    before_nodes = list(database["library"].find())
    before_indexes = deepcopy(database["library"].index_information())
    with pytest.raises(MigrationError, match="conflicts|unexpected definition"):
        _runner(database).upgrade()
    assert list(database["library"].find()) == before_nodes
    assert database["library"].index_information() == before_indexes


def test_orphaned_deleted_nodes_and_empty_owned_collections_are_not_treated_as_fresh(database):
    database["retired"].insert_one(_node(1, 1, deleted=True))
    for name in ("retired", "empty_retired"):
        database[name].create_index("id", name="sandala_id_unique", unique=True)
    assert not _runner(database).status().fresh
    _runner(database).upgrade()
    assert database["retired"].find_one()["position"] == 1024
    assert "sandala_parent_deleted_position_id" in database["empty_retired"].index_information()


def test_status_and_fresh_bootstrap_ignore_unrelated_collections(database):
    database["integrator_data"].insert_one({"value": "untouched"})
    runner = _runner(database)
    names = database.list_collection_names()
    assert runner.status().fresh
    assert database.list_collection_names() == names
    runner.ensure_compatible()
    assert runner.status().pending == ()
    assert database["integrator_data"].find_one()["value"] == "untouched"


def test_lock_acquisition_is_atomic_between_migration_runners(database):
    _legacy(database)
    entered, release = Event(), Event()

    def step(context):
        entered.set()
        assert release.wait(10)

    migrations = (Migration("0001_wait", step),)
    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(_runner(database, migrations).upgrade)
        try:
            assert entered.wait(10)
            with pytest.raises(MigrationError, match="Cannot acquire"):
                _runner(database, migrations).upgrade()
            with pytest.raises(MigrationError, match="migration lock"):
                _runner(database, migrations).ensure_compatible()
        finally:
            release.set()
        assert first.result(timeout=10) == ["0001_wait"]
    assert _runner(database, migrations).status().lock is None


def test_stale_lock_is_not_expired_and_requires_matching_explicit_recovery(database):
    _legacy(database)
    repository = MigrationRepository(database)
    repository.ensure_state()
    assert repository.acquire_lock({"owner": "stopped-owner", "acquired_at": "1900-01-01T00:00:00Z"})
    runner = _runner(database)
    with pytest.raises(MigrationError, match="Cannot acquire"):
        runner.upgrade()
    with pytest.raises(MigrationError, match="Cannot acquire"):
        runner.upgrade(resume_lock="wrong-owner")
    assert runner.upgrade(resume_lock="stopped-owner") == [_MIGRATION_ID]


def test_newer_revision_and_metadata_collection_conflicts_are_rejected_without_writes(database):
    database[MIGRATION_COLLECTION].insert_one({
        "_id": "state", "format_version": 1, "applied": [{"id": "9999_future"}], "lock": None,
    })
    before = list(database[MIGRATION_COLLECTION].find())
    for operation in (_runner(database).ensure_compatible, _runner(database).upgrade):
        with pytest.raises(MigrationError, match="unsupported"):
            operation()
    assert list(database[MIGRATION_COLLECTION].find()) == before


@pytest.mark.parametrize("position", [None, True, "1024", 2**53, -(2**53)])
def test_invalid_existing_positions_are_not_silently_rewritten_or_marked_applied(database, position):
    documents = _legacy(database)
    database["library"].update_one({"id": documents[0]["id"]}, {"$set": {"position": position}})
    with pytest.raises(MigrationError, match="invalid existing position"):
        _runner(database).upgrade()
    assert database["library"].find_one({"id": documents[0]["id"]})["position"] == position
    assert _runner(database).status().applied == ()


def test_empty_internal_collections_still_require_migration(database):
    database["_entities"].create_index("module")
    runner = _runner(database)
    assert not runner.status().fresh
    with pytest.raises(MigrationError, match="migration is required"):
        runner.ensure_compatible()
    assert runner.upgrade() == [_MIGRATION_ID]


def test_lost_reply_after_atomic_completion_remains_recoverable(database, monkeypatch):
    _legacy(database)
    repository = MigrationRepository(database)
    complete = repository.complete_migration

    def lose_reply(owner, migration_id, applied_at):
        assert complete(owner, migration_id, applied_at)
        raise OSError("reply lost after completion")

    monkeypatch.setattr(repository, "complete_migration", lose_reply)
    runner = MigrationRunner(MigrationContext({}, repository))
    with pytest.raises(MigrationError):
        runner.upgrade()
    assert runner.status().pending == ()
    assert runner.status().running is None
    assert runner.upgrade() == []
