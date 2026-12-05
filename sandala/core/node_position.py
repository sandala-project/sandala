from __future__ import annotations

from sandala.core.errors import (
    ConflictError,
    PositionAnchorInvalidError,
    PositionPatchPayloadInvalidError,
    ValidationError,
)


POSITION_STEP = 1024
MAX_POSITION = 2**53 - 1
MIN_POSITION = -MAX_POSITION


def plan_append_position(node_repo, module: str, parent_id: str | None) -> tuple[int, list[dict]]:
    """Plan an append without changing stored nodes or dispatching read hooks."""
    last = node_repo.find_sibling_positions(module, parent_id, descending=True, limit=1)
    if not last:
        return POSITION_STEP, []

    last_position = last[0].get("position")
    _validate_stored_position(last_position)
    if last_position <= MAX_POSITION - POSITION_STEP:
        return last_position + POSITION_STEP, []

    siblings = node_repo.find_sibling_positions(module, parent_id)
    if (len(siblings) + 1) * POSITION_STEP > MAX_POSITION:
        raise ConflictError("Sibling positions cannot fit in the supported integer range")

    return (len(siblings) + 1) * POSITION_STEP, _plan_rebalance(siblings)


def validate_position_payload(payload: dict) -> None:
    if len(payload) != 1 or not set(payload) <= {"before", "after"}:
        raise PositionPatchPayloadInvalidError()
    anchor_id = next(iter(payload.values()))
    if anchor_id is not None and (not isinstance(anchor_id, str) or not anchor_id):
        raise PositionPatchPayloadInvalidError()


def plan_reposition(node_repo, module: str, current: dict, payload: dict) -> tuple[int | None, list[dict]]:
    """Return a new key and technical sibling updates, or None for a logical no-op."""
    validate_position_payload(payload)
    _validate_stored_position(current.get("position"))
    before = "before" in payload
    anchor_id = next(iter(payload.values()))
    parent_id = current.get("parent")

    if anchor_id is not None:
        if anchor_id == current["id"]:
            raise PositionAnchorInvalidError()
        anchor, neighbor = node_repo.find_position_anchor_and_neighbor(module, parent_id, anchor_id, before=before)
        if anchor is None or anchor.get("parent") != parent_id:
            raise PositionAnchorInvalidError()
        _validate_stored_position(anchor.get("position"))
        if neighbor is not None and neighbor["id"] == current["id"]:
            return None, []
        left, right = (neighbor, anchor) if before else (anchor, neighbor)
    else:
        # No anchor: before the open end, or after the open beginning.
        boundary = node_repo.find_sibling_positions(module, parent_id, descending=before, limit=1)
        neighbor = boundary[0] if boundary else None
        if neighbor is not None and neighbor["id"] == current["id"]:
            return None, []
        left, right = (neighbor, None) if before else (None, neighbor)

    for neighbor in (left, right):
        if neighbor is not None:
            _validate_stored_position(neighbor.get("position"))
    if left is None and right is not None and right["position"] >= MIN_POSITION + POSITION_STEP:
        return right["position"] - POSITION_STEP, []
    if right is None and left is not None and left["position"] <= MAX_POSITION - POSITION_STEP:
        return left["position"] + POSITION_STEP, []
    if left is not None and right is not None and right["position"] - left["position"] > 1:
        return (left["position"] + right["position"]) // 2, []

    siblings = node_repo.find_sibling_positions(module, parent_id)
    reordered = [sibling for sibling in siblings if sibling["id"] != current["id"]]
    if anchor_id is None:
        index = len(reordered) if before else 0
    else:
        index = next(i for i, sibling in enumerate(reordered) if sibling["id"] == anchor_id)
        if not before:
            index += 1
    reordered.insert(index, {"id": current["id"], "position": current["position"]})
    updates = _plan_rebalance(reordered)
    return (index + 1) * POSITION_STEP, [update for update in updates if update["id"] != current["id"]]


def _plan_rebalance(siblings: list[dict]) -> list[dict]:
    if len(siblings) * POSITION_STEP > MAX_POSITION:
        raise ConflictError("Sibling positions cannot fit in the supported integer range")
    updates = []
    for index, sibling in enumerate(siblings, start=1):
        _validate_stored_position(sibling.get("position"))
        position = index * POSITION_STEP
        if sibling["position"] != position:
            updates.append({"id": sibling["id"], "fields": {"position": position}})
    return updates


def _validate_stored_position(value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not MIN_POSITION <= value <= MAX_POSITION:
        raise ValidationError("Stored node position is missing or outside the supported integer range")
