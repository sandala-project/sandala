from __future__ import annotations

from sandala.core.errors import ConflictError, ValidationError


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

    updates = []
    for index, sibling in enumerate(siblings, start=1):
        _validate_stored_position(sibling.get("position"))
        position = index * POSITION_STEP
        if sibling["position"] != position:
            updates.append({"id": sibling["id"], "fields": {"position": position}})
    return (len(siblings) + 1) * POSITION_STEP, updates


def _validate_stored_position(value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not MIN_POSITION <= value <= MAX_POSITION:
        raise ValidationError("Stored node position is missing or outside the supported integer range")
