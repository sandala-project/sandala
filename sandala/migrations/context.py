from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

from .errors import MigrationError

if TYPE_CHECKING:
    from sandala.storage.mongo.migration_repository import MigrationRepository


@dataclass(frozen=True)
class MigrationContext:
    config: dict[str, Any]
    repository: MigrationRepository
    lock_owner: str | None = None

    def require_lock(self) -> None:
        if self.lock_owner is None or not self.repository.owns_lock(self.lock_owner):
            raise MigrationError("Migration lock was lost; stop this process before attempting recovery")


@dataclass(frozen=True)
class Migration:
    id: str
    upgrade: Callable[[MigrationContext], None]
