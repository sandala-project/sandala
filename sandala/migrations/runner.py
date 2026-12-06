from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
import os
import re
import socket
from uuid import uuid4

from sandala.core.time_utils import utc_now_iso
from sandala.storage.mongo.migration_repository import MIGRATION_COLLECTION

from .context import Migration, MigrationContext
from .errors import MigrationError
from .registry import MIGRATIONS


@dataclass(frozen=True)
class MigrationStatus:
    applied: tuple[str, ...]
    pending: tuple[str, ...]
    running: str | None
    lock: dict | None
    fresh: bool = False


class MigrationRunner:
    def __init__(self, context: MigrationContext, migrations: tuple[Migration, ...] = MIGRATIONS):
        self.context = context
        self.migrations = migrations
        self._ids = tuple(migration.id for migration in migrations)
        if len(set(self._ids)) != len(self._ids) or any(
            re.fullmatch(r"[0-9]{4}_[a-z0-9_]+", name) is None for name in self._ids
        ):
            raise ValueError("Migration IDs must be unique and use the form 0001_name")

    def status(self) -> MigrationStatus:
        repository = self.context.repository
        conflicts = set(repository.declared_modules()).intersection({MIGRATION_COLLECTION})
        if conflicts or repository.has_foreign_metadata():
            raise MigrationError(
                f"Installation metadata conflicts with a module or existing collection: "
                f"{', '.join(sorted(conflicts)) or MIGRATION_COLLECTION}"
            )
        state = repository.read_state()
        if state is None:
            return MigrationStatus((), self._ids, None, None, fresh=not repository.has_installation_state())
        if type(state.get("format_version")) is not int or state["format_version"] != 1:
            raise MigrationError("Unsupported migration-history format; use a compatible Sandala version")
        history = state.get("applied")
        if not isinstance(history, list) or any(not isinstance(item, dict) or not isinstance(item.get("id"), str) for item in history):
            raise MigrationError("Invalid migration history; restore or repair it before starting Sandala")
        applied = tuple(item["id"] for item in history)
        if applied != self._ids[:len(applied)]:
            raise MigrationError("Database migration history is unsupported or out of order; use a compatible Sandala version")
        pending = self._ids[len(applied):]
        running = state.get("running")
        if running is not None and (
            not isinstance(running, dict) or not pending or running.get("id") != pending[0]
        ):
            raise MigrationError("Invalid incomplete-migration record; restore or repair the migration history")
        lock = state.get("lock")
        if lock is not None and (not isinstance(lock, dict) or not isinstance(lock.get("owner"), str) or not lock["owner"]):
            raise MigrationError("Invalid migration lock; inspect the migration metadata before recovery")
        return MigrationStatus(applied, pending, running["id"] if running else None, lock)

    def ensure_compatible(self) -> None:
        """Check before any application initialization; only a fresh install is marked current."""
        status = self.status()
        if not status.fresh:
            self._require_current(status)
            return
        with self._locked() as owner:
            status = self.status()
            if not status.applied and status.running is None and not self.context.repository.has_installation_state():
                applied = [{"id": name, "applied_at": utc_now_iso(), "initialized": True} for name in self._ids]
                if not self.context.repository.initialize_current(owner, applied):
                    raise MigrationError("Installation state changed during initialization; rerun migrations status")
            else:
                self._require_current(status, own_lock=owner)

    def upgrade(self, *, resume_lock: str | None = None) -> list[str]:
        self.status()  # Validate existing history and namespace before writing metadata.
        completed: list[str] = []
        with self._locked(resume_lock=resume_lock) as owner:
            status = self.status()
            context = replace(self.context, lock_owner=owner)
            for migration in self.migrations[len(status.applied):]:
                context.require_lock()
                if not context.repository.start_migration(owner, migration.id, utc_now_iso()):
                    raise MigrationError("Migration lock was lost before execution")
                try:
                    migration.upgrade(context)
                    context.require_lock()
                    if not context.repository.complete_migration(owner, migration.id, utc_now_iso()):
                        raise MigrationError("Migration lock or progress changed before completion")
                except Exception as exc:
                    context.repository.record_failure(owner, migration.id, type(exc).__name__)
                    if isinstance(exc, MigrationError):
                        raise
                    raise MigrationError(
                        f"Migration '{migration.id}' failed ({type(exc).__name__}); "
                        "resolve the cause and rerun upgrade. Completed operations have not been rolled back"
                    ) from exc
                completed.append(migration.id)
        return completed

    def _require_current(self, status: MigrationStatus, *, own_lock: str | None = None) -> None:
        if status.lock is not None and status.lock["owner"] != own_lock:
            raise MigrationError(
                "A migration lock is present. Run 'python -m sandala.migrations status'; "
                "do not start application writers until the migration has completed"
            )
        if status.pending or status.running:
            raise MigrationError(
                "Database migration is required. Stop all application writers, back up the installation, "
                "then run 'python -m sandala.migrations upgrade' using this Sandala version"
            )

    @contextmanager
    def _locked(self, *, resume_lock: str | None = None):
        repository = self.context.repository
        repository.ensure_state()
        owner = uuid4().hex
        lock = {"owner": owner, "acquired_at": utc_now_iso(), "host": socket.gethostname(), "pid": os.getpid()}
        if not repository.acquire_lock(lock, previous_owner=resume_lock):
            raise MigrationError(
                "Cannot acquire migration lock. Inspect 'python -m sandala.migrations status'. "
                "Use 'upgrade --resume-lock OWNER' only after verifying the previous process has stopped"
            )
        try:
            yield owner
        finally:
            repository.release_lock(owner)
