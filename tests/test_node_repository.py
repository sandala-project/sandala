from __future__ import annotations

import pytest
from pymongo.errors import BulkWriteError, ConnectionFailure, DuplicateKeyError, OperationFailure

from sandala.storage.errors import StorageQueryRejectedError
from sandala.storage.mongo.node_repository import NodeRepository


class FakeCollection:
    def __init__(self):
        self.index_calls: list[tuple[object, dict]] = []
        self.documents: list[dict] = []
        self.duplicate_on_insert = False
        self.duplicate_on_replace = False

    def create_index(self, keys, **kwargs):
        self.index_calls.append((keys, kwargs))

    def insert_one(self, node):
        if self.duplicate_on_insert:
            raise DuplicateKeyError("duplicate key")
        self.documents.append(dict(node))

    def replace_one(self, query, node, upsert=False):
        if self.duplicate_on_replace:
            raise DuplicateKeyError("duplicate key")
        for index, document in enumerate(self.documents):
            if document.get("id") == query.get("id"):
                self.documents[index] = dict(node)
                return

    def find_one(self, query, projection):
        for document in self.documents:
            if document.get("id") == query.get("id"):
                return {key: value for key, value in document.items() if key != "_id"}
        return None


class FakeDatabase:
    def __init__(self):
        self.collections: dict[str, FakeCollection] = {}

    def __getitem__(self, name: str) -> FakeCollection:
        return self.collections.setdefault(name, FakeCollection())


def test_ensure_module_indexes_creates_base_indexes():
    database = FakeDatabase()
    repository = NodeRepository(database)

    repository.ensure_module_indexes("library")

    assert database["library"].index_calls == [
        ("id", {"name": "sandala_id_unique", "unique": True}),
        ([("entity", 1), ("deleted", 1), ("position", 1), ("_id", 1)], {"name": "sandala_entity_deleted_position_id"}),
        ([("parent", 1), ("deleted", 1), ("position", 1), ("_id", 1)], {"name": "sandala_parent_deleted_position_id"}),
    ]


def test_insert_node_returns_none_for_duplicate_id():
    database = FakeDatabase()
    repository = NodeRepository(database)
    database["library"].duplicate_on_insert = True

    assert repository.insert_node("library", {"id": "node-1"}) is None


@pytest.mark.parametrize("descending,limit", [(False, None), (True, 1)])
def test_find_sibling_positions_reads_active_siblings_in_stable_order(monkeypatch, descending, limit):
    database = FakeDatabase()
    repository = NodeRepository(database)
    calls = []
    class Cursor:
        def sort(self, keys):
            calls.append(("sort", keys))
            return self
        def limit(self, value):
            calls.append(("limit", value))
            return self
        def __iter__(self):
            return iter([{"id": "node-1", "position": 1024}])
    def find(query, projection):
        calls.append(("find", query, projection))
        return Cursor()
    monkeypatch.setattr(database["library"], "find", find, raising=False)
    assert repository.find_sibling_positions("library", None, descending=descending, limit=limit) == [
        {"id": "node-1", "position": 1024},
    ]
    direction = -1 if descending else 1
    assert calls == [
        ("find", {"parent": None, "deleted": False}, {"_id": 0, "id": 1, "position": 1}),
        ("sort", [("position", direction), ("_id", direction)]),
        *([("limit", limit)] if limit is not None else []),
    ]


def test_replace_node_returns_none_for_duplicate_key():
    database = FakeDatabase()
    repository = NodeRepository(database)
    database["library"].documents.append({"id": "node-1"})
    database["library"].duplicate_on_replace = True

    assert repository.replace_node("library", {"id": "node-1"}) is None


def test_bulk_update_returns_none_for_duplicate_key_without_parsing_message(monkeypatch):
    database = FakeDatabase()
    error = BulkWriteError({"writeErrors": [{"code": 11000, "errmsg": "PRIVATE database details"}], "writeConcernErrors": []})
    def bulk_write(operations, *, ordered):
        assert ordered is True
        raise error
    monkeypatch.setattr(database["library"], "bulk_write", bulk_write, raising=False)
    assert NodeRepository(database).bulk_update_fields("library", [{"id": "node-1", "fields": {"position": 1024}}]) is None


@pytest.mark.parametrize("details", [
    {"writeErrors": [{"code": 121}]},
    {"writeErrors": [{"code": 11000}, {"code": 121}]},
    {"writeErrors": [{"code": 11000}], "writeConcernErrors": [{"code": 64}]},
    {"writeErrors": [{"errmsg": "No code"}]},
    {"writeErrors": "Unexpected shape"},
    {},
])
def test_bulk_update_preserves_unclassified_and_write_concern_errors(monkeypatch, details):
    database = FakeDatabase()
    error = BulkWriteError(details)
    def bulk_write(operations, **kwargs):
        raise error
    monkeypatch.setattr(database["library"], "bulk_write", bulk_write, raising=False)
    with pytest.raises(BulkWriteError) as caught:
        NodeRepository(database).bulk_update_fields("library", [{"id": "node-1", "fields": {"position": 1024}}])
    assert caught.value is error


def test_bulk_update_preserves_connection_failures(monkeypatch):
    database = FakeDatabase()
    error = ConnectionFailure("Unavailable")
    def bulk_write(operations, **kwargs):
        raise error
    monkeypatch.setattr(database["library"], "bulk_write", bulk_write, raising=False)
    with pytest.raises(ConnectionFailure) as caught:
        NodeRepository(database).bulk_update_fields("library", [{"id": "node-1", "fields": {"position": 1024}}])
    assert caught.value is error


@pytest.mark.parametrize("before", [False, True])
@pytest.mark.parametrize("neighbor", [None, {"id": "neighbor", "position": 1024}])
def test_find_position_anchor_and_neighbor_uses_two_metadata_reads_and_hides_storage_id(monkeypatch, before, neighbor):
    database = FakeDatabase()
    calls = []
    def find_one(query, projection, **kwargs):
        calls.append((query, projection, kwargs))
        return {"_id": "storage-id", "id": "anchor-id", "parent": "parent-id", "position": 1024} if len(calls) == 1 else neighbor
    monkeypatch.setattr(database["library"], "find_one", find_one)
    result = NodeRepository(database).find_position_anchor_and_neighbor("library", "parent-id", "anchor-id", before=before)
    comparison = "$lt" if before else "$gt"
    direction = -1 if before else 1
    assert result == ({"id": "anchor-id", "parent": "parent-id", "position": 1024}, neighbor)
    assert calls == [
        ({"id": "anchor-id", "parent": "parent-id", "deleted": False}, {"_id": 1, "id": 1, "parent": 1, "position": 1}, {}),
        ({"parent": "parent-id", "deleted": False, "$or": [
            {"position": {comparison: 1024}},
            {"position": 1024, "_id": {comparison: "storage-id"}},
        ]}, {"_id": 0, "id": 1, "position": 1}, {"sort": [("position", direction), ("_id", direction)]}),
    ]


def test_find_position_anchor_and_neighbor_stops_after_one_read_for_missing_anchor(monkeypatch):
    database = FakeDatabase()
    calls = []
    def find_one(query, projection):
        calls.append((query, projection))
        return None
    monkeypatch.setattr(database["library"], "find_one", find_one)
    assert NodeRepository(database).find_position_anchor_and_neighbor("library", None, "missing", before=True) == (None, None)
    assert len(calls) == 1


@pytest.mark.parametrize("during_iteration", [False, True])
@pytest.mark.parametrize("code,message", [
    (2, "Query contains values or operations unsupported by the database"),
    (13103, "Sort contains too many fields"),
    (51091, "Query contains an invalid regular expression"),
])
def test_aggregate_translates_known_rejections_without_exposing_mongo_details(monkeypatch, code, message, during_iteration):
    database = FakeDatabase()
    repository = NodeRepository(database)
    error = OperationFailure("PRIVATE pipeline and database details", code=code)

    def failing_cursor():
        yield {"id": "partial-result"}
        raise error

    def aggregate(pipeline):
        if during_iteration:
            return failing_cursor()
        raise error

    monkeypatch.setattr(database["library"], "aggregate", aggregate, raising=False)
    with pytest.raises(StorageQueryRejectedError) as caught:
        repository.aggregate("library", [])
    assert str(caught.value) == message
    assert caught.value.__cause__ is error


@pytest.mark.parametrize("error", [
    OperationFailure("unknown failure", code=999999),
    OperationFailure("missing code"),
    OperationFailure("database access denied", code=13),
    OperationFailure("query timed out", code=50),
    ConnectionFailure("connection lost"),
    ValueError("unclassified driver failure"),
])
def test_aggregate_preserves_unclassified_failures(monkeypatch, error):
    database = FakeDatabase()
    repository = NodeRepository(database)

    def aggregate(pipeline):
        raise error

    monkeypatch.setattr(database["library"], "aggregate", aggregate, raising=False)
    with pytest.raises(type(error)) as caught:
        repository.aggregate("library", [])
    assert caught.value is error


def test_aggregate_returns_all_cursor_results(monkeypatch):
    database = FakeDatabase()
    repository = NodeRepository(database)
    rows = [{"id": "first"}, {"id": "second"}]
    pipeline = [{"$match": {"deleted": False}}]

    def aggregate(actual_pipeline):
        assert actual_pipeline is pipeline
        return iter(rows)

    monkeypatch.setattr(database["library"], "aggregate", aggregate, raising=False)
    assert repository.aggregate("library", pipeline) == rows
