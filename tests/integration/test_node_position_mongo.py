from __future__ import annotations

from copy import deepcopy

import pytest
from flask import Flask

from sandala.api.routes_node import register_node_routes
from sandala.core.errors import NotFoundError, PositionAnchorInvalidError, ValidationError
from sandala.core.node_position import MAX_POSITION, MIN_POSITION
from tests.integration.helpers import mongo_services
from tests.integration.node_patch_fixtures import node, seed_book_entity, seed_entities


def _seed(repo, positions):
    ids = [f"61000000-0000-4610-8610-{index:012d}" for index in range(len(positions))]
    repo.collection("library").insert_many([
        node(node_id, "Category", None, 0, [], name=str(index), position=position)
        for index, (node_id, position) in enumerate(zip(ids, positions))
    ])
    return ids


@pytest.mark.integration
@pytest.mark.parametrize("positions,key,anchor,order", [
    ([1024, 2048, 3072, 4096], "before", 1, [0, 3, 1, 2]),
    ([1024, 1025, 3072, 4096], "before", 1, [0, 3, 1, 2]),
    ([0, 0, 0, 0], "before", 1, [0, 3, 1, 2]),
    ([MIN_POSITION, -1024, 0, 1024], "after", None, [3, 0, 1, 2]),
])
def test_position_patch_gap_rebalance_and_duplicate_keys(positions, key, anchor, order):
    with mongo_services() as (entities, service, repo):
        seed_entities(entities)
        ids = _seed(repo, positions)
        before = {doc["id"]: deepcopy(doc) for doc in repo.collection("library").find({}, {"_id": 0})}
        events = []
        for event in ("before_position_patch", "after_position_patch", "before_patch", "after_patch"):
            service.hooks.register(event, lambda context: events.append((context.event, context.node_id)), module="library")
        result = service.patch_position("library", ids[3], {key: ids[anchor] if anchor is not None else None})
        assert result["updated_count"] == 1
        assert events == [("before_position_patch", ids[3]), ("after_position_patch", ids[3])]
        assert [doc["id"] for doc in repo.find_sibling_positions("library", None)] == [ids[i] for i in order]
        assert service.query("library", {"project": ["id"]}) == [{"id": ids[i]} for i in order]
        assert [doc["id"] for doc in service.list_entity("library", "Category", {})] == [ids[i] for i in order]
        assert "_id" not in result["node"]
        for doc in repo.collection("library").find({}, {"_id": 0}):
            ignored = {"position", "mdate"} if doc["id"] == ids[3] else {"position"}
            assert {k: v for k, v in doc.items() if k not in ignored} == {
                k: v for k, v in before[doc["id"]].items() if k not in ignored
            }


@pytest.mark.integration
def test_position_anchor_and_neighbor_are_metadata_only_and_preserve_validation():
    with mongo_services() as (entities, service, repo):
        seed_entities(entities)
        ids = _seed(repo, [0, 0, 0, 0])
        for before, neighbor_index in [(True, 0), (False, 2)]:
            assert repo.find_position_anchor_and_neighbor("library", None, ids[1], before=before) == (
                {"id": ids[1], "parent": None, "position": 0},
                {"id": ids[neighbor_index], "position": 0},
            )
        collection = repo.collection("library")
        for fields in [{"deleted": True}, {"parent": "another-parent"}]:
            collection.update_one({"id": ids[1]}, {"$set": fields})
            with pytest.raises(PositionAnchorInvalidError):
                service.patch_position("library", ids[3], {"before": ids[1]})
            collection.update_one({"id": ids[1]}, {"$set": {"parent": None, "deleted": False}})
        collection.update_one({"id": ids[1]}, {"$unset": {"position": ""}})
        before_documents = list(collection.find())
        with pytest.raises(ValidationError, match="Stored node position"):
            service.patch_position("library", ids[3], {"before": ids[1]})
        assert list(collection.find()) == before_documents


@pytest.mark.integration
def test_position_noops_are_detected_using_stable_order_even_for_equal_keys():
    with mongo_services() as (entities, service, repo):
        seed_entities(entities)
        ids = _seed(repo, [0, 0, 0, 0])
        before = list(repo.collection("library").find())
        after_events = []
        service.hooks.register("after_position_patch", lambda context: after_events.append(context.node_id))
        for moving, payload in [
            (ids[0], {"after": None}), (ids[3], {"before": None}),
            (ids[1], {"before": ids[2]}), (ids[1], {"after": ids[0]}),
        ]:
            assert service.patch_position("library", moving, payload)["updated_count"] == 0
        assert list(repo.collection("library").find()) == before
        assert after_events == []


@pytest.mark.integration
def test_position_uses_all_active_siblings_but_requires_only_target_write_access():
    with mongo_services() as (entities, service, repo):
        seed_entities(entities)
        seed_book_entity(entities)
        category_schema = entities.get_schema("library", "Category")
        category_schema["x-meta"]["children"]["entities"].append("Book")
        entities.update("library", "Category", category_schema)
        ids = _seed(repo, [1024, 2048, 3072, 4096])
        collection = repo.collection("library")
        parent_id = "62000000-0000-4620-8620-000000000000"
        denied = {scope: {"r": False, "w": False, "p": False} for scope in ("owner", "group", "others")}
        collection.update_many({}, {"$set": {
            "parent": parent_id, "depth": 1, "ancestors": [parent_id], "perm": denied,
        }})
        collection.update_one({"id": ids[3]}, {"$set": {"perm.others.r": True, "perm.others.w": True}})
        collection.update_one({"id": ids[1]}, {"$set": {"entity": "Book", "secret": "hidden"}})
        collection.insert_one(node(parent_id, "Category", None, 0, [], name="Parent", perm=denied))
        deleted_id = "63000000-0000-4630-8630-000000000000"
        collection.insert_one(node(deleted_id, "Category", parent_id, 1, [parent_id], name="Deleted", deleted=True, position=MAX_POSITION))
        query_calls = []
        def restrict_query(context):
            query_calls.append(context.path)
            context.add_required_filter({"id": ids[3]})
        service.hooks.register("before_query", restrict_query, module="library")
        result = service.patch_position("library", ids[3], {"before": ids[1]})
        assert result["node"]["position"] == 1536
        assert result["node"]["parent"] == parent_id
        assert [doc["id"] for doc in repo.find_sibling_positions("library", parent_id)] == [ids[0], ids[3], ids[1], ids[2]]
        assert query_calls == [""]
        assert repo.find_by_id("library", deleted_id)["position"] == MAX_POSITION
        assert repo.find_by_id("library", parent_id)["position"] == 1024


@pytest.mark.integration
def test_position_endpoint_and_hook_validation_errors_leave_data_unchanged():
    with mongo_services() as (entities, service, repo):
        seed_entities(entities)
        ids = _seed(repo, [1024, 2048, 3072, 4096])
        app = Flask(__name__)
        register_node_routes(app, service)
        client = app.test_client()
        url = f"/api/v1/nodes/library/{ids[3]}/position/"
        response = client.patch(url, json={"position": {"after": None}})
        assert response.status_code == 200
        assert response.get_json()["node"]["position"] == 0
        assert response.get_json()["updated_count"] == 1
        before = list(repo.collection("library").find())
        for payload, code in [
            ({}, "position_patch_payload_invalid"),
            ({"before": ids[3]}, "position_anchor_invalid"),
            ({"before": None, "after": None}, "position_patch_payload_invalid"),
        ]:
            response = client.patch(url, json={"position": payload})
            assert response.status_code == 400
            assert response.get_json()["error"] == code
            assert list(repo.collection("library").find()) == before
        def invalid_hook(context):
            context.payload["before"] = context.node_id
        service.hooks.register("before_position_patch", invalid_hook)
        with pytest.raises(PositionAnchorInvalidError):
            service.patch_position("library", ids[3], {"before": ids[0]})
        assert list(repo.collection("library").find()) == before
        with pytest.raises(NotFoundError):
            service.patch_position("library", "missing", {"before": None})


@pytest.mark.integration
def test_position_unique_index_violation_returns_conflict_instead_of_internal_error():
    with mongo_services() as (entities, service, repo):
        seed_entities(entities)
        ids = _seed(repo, [1024, 1025, 3072, 4096])
        repo.collection("library").create_index("position", unique=True, name="integrator_unique_position")
        app = Flask(__name__)
        register_node_routes(app, service)
        response = app.test_client().patch(
            f"/api/v1/nodes/library/{ids[3]}/position/",
            json={"position": {"before": ids[1]}},
        )
        assert response.status_code == 409
        assert response.get_json() == {
            "error": "conflict", "error_description": "Node violates a unique index constraint",
        }
