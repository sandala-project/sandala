from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest
from pymongo import MongoClient, ReadPreference

from sandala.migrations import MigrationContext, MigrationError, MigrationRunner
from sandala.migrations.context import Migration
from sandala.storage.mongo.migration_repository import MigrationRepository


@pytest.mark.parametrize("read_preference", ["secondary", "secondaryPreferred"])
def test_migration_repository_uses_primary_without_changing_application_database(read_preference):
    with MongoClient(
        f"mongodb://localhost:27017/?readPreference={read_preference}", connect=False,
    ) as client:
        database = client["migration_read_preference_test"]
        original_preference = database.read_preference
        repository = MigrationRepository(database)

        assert repository._db.client is client
        assert repository._db.read_preference == ReadPreference.PRIMARY
        assert repository._state.read_preference == ReadPreference.PRIMARY
        for name in ("_modules", "_entities", "library"):
            assert repository._db[name].read_preference == ReadPreference.PRIMARY
        assert original_preference != ReadPreference.PRIMARY
        assert database.read_preference == original_preference
        assert database["library"].read_preference == original_preference
        assert repository._db.read_concern == database.read_concern
        assert repository._db.write_concern == database.write_concern


class HistoryRepository:
    def __init__(self, *, existing=False, state=None):
        self.existing = existing
        self.state = deepcopy(state)
        self.modules = []
        self.foreign = False

    def declared_modules(self):
        return self.modules

    def has_foreign_metadata(self):
        return self.foreign

    def read_state(self):
        return deepcopy(self.state)

    def has_installation_state(self):
        return self.existing

    def ensure_state(self):
        if self.state is None:
            self.state = {"_id": "state", "format_version": 1, "applied": [], "lock": None}

    def acquire_lock(self, lock, *, previous_owner=None):
        current = self.state.get("lock")
        if (current is None and previous_owner is None) or (
            current is not None and previous_owner is not None and current["owner"] == previous_owner
        ):
            self.state["lock"] = deepcopy(lock)
            return True
        return False

    def owns_lock(self, owner):
        return self.state.get("lock") is not None and self.state["lock"]["owner"] == owner

    def release_lock(self, owner):
        if self.owns_lock(owner):
            self.state["lock"] = None

    def initialize_current(self, owner, applied):
        if not self.owns_lock(owner) or self.state["applied"] or "running" in self.state:
            return False
        self.state["applied"] = deepcopy(applied)
        return True

    def start_migration(self, owner, migration_id, started_at):
        if not self.owns_lock(owner):
            return False
        self.state["running"] = {"id": migration_id, "started_at": started_at}
        return True

    def complete_migration(self, owner, migration_id, applied_at):
        if not self.owns_lock(owner) or self.state["running"]["id"] != migration_id:
            return False
        self.state["applied"].append({"id": migration_id, "applied_at": applied_at})
        self.state.pop("running")
        return True

    def record_failure(self, owner, migration_id, error_type):
        if self.owns_lock(owner) and self.state.get("running", {}).get("id") == migration_id:
            self.state["running"]["error_type"] = error_type


def runner(repository, *functions):
    migrations = tuple(Migration(f"{index:04d}_step", function) for index, function in enumerate(functions, 1))
    return MigrationRunner(MigrationContext({"custom_setting": "value"}, repository), migrations)


def test_fresh_installation_is_marked_current_without_running_migrations():
    repository = HistoryRepository()
    calls = []
    migration_runner = runner(repository, lambda context: calls.append(context))
    assert migration_runner.status().fresh
    assert repository.state is None  # status is read-only
    migration_runner.ensure_compatible()
    assert migration_runner.status().pending == ()
    assert calls == []
    assert repository.state["applied"][0]["initialized"] is True
    assert repository.state["lock"] is None
    migration_runner.ensure_compatible()


def test_existing_untracked_installation_requires_explicit_upgrade_without_metadata_writes():
    repository = HistoryRepository(existing=True)
    migration_runner = runner(repository, lambda context: None)
    with pytest.raises(MigrationError, match="Stop all application writers"):
        migration_runner.ensure_compatible()
    assert repository.state is None


def test_upgrade_runs_only_pending_steps_with_config_and_lock():
    repository = HistoryRepository(existing=True)
    calls = []

    def first(context):
        context.require_lock()
        assert context.config["custom_setting"] == "value"
        calls.append("first")

    one_step = runner(repository, first)
    assert one_step.upgrade() == ["0001_step"]
    two_steps = runner(repository, first, lambda context: calls.append("second"))
    with pytest.raises(MigrationError, match="migration is required"):
        two_steps.ensure_compatible()
    assert two_steps.upgrade() == ["0002_step"]
    assert two_steps.upgrade() == []
    assert calls == ["first", "second"]
    assert repository.state["lock"] is None


def test_failed_migration_is_not_applied_and_can_resume_without_repeating_completed_work():
    repository = HistoryRepository(existing=True)
    writes = []
    attempts = []

    def first(context):
        if not writes:
            writes.append("partial write")
        attempts.append("first")
        if len(attempts) == 1:
            raise RuntimeError("injected failure")

    migration_runner = runner(repository, first, lambda context: attempts.append("second"))
    with pytest.raises(MigrationError, match="not been rolled back"):
        migration_runner.upgrade()
    assert repository.state["applied"] == []
    assert repository.state["running"]["id"] == "0001_step"
    assert repository.state["running"]["error_type"] == "RuntimeError"
    assert repository.state["lock"] is None
    with pytest.raises(MigrationError):
        migration_runner.ensure_compatible()
    assert migration_runner.upgrade() == ["0001_step", "0002_step"]
    assert writes == ["partial write"]
    assert attempts == ["first", "first", "second"]
    assert "running" not in repository.state


def test_persistent_lock_requires_explicit_matching_owner_and_old_owner_cannot_release_new_lock():
    repository = HistoryRepository(existing=True)
    repository.ensure_state()
    repository.state["lock"] = {"owner": "stopped-process", "acquired_at": "old"}
    owners = []

    def step(context):
        owners.append(context.lock_owner)
        repository.release_lock("stopped-process")
        context.require_lock()

    migration_runner = runner(repository, step)
    assert migration_runner.status().lock["owner"] == "stopped-process"
    with pytest.raises(MigrationError, match="migration lock"):
        migration_runner.ensure_compatible()
    for previous_owner in (None, "wrong-owner"):
        with pytest.raises(MigrationError, match="Cannot acquire"):
            migration_runner.upgrade(resume_lock=previous_owner)
    assert owners == []
    assert migration_runner.upgrade(resume_lock="stopped-process") == ["0001_step"]
    assert owners[0] != "stopped-process"


def test_lost_lock_does_not_mark_migration_complete_or_release_foreign_owner():
    repository = HistoryRepository(existing=True)

    def step(context):
        repository.state["lock"]["owner"] = "new-owner"

    with pytest.raises(MigrationError, match="lock was lost"):
        runner(repository, step).upgrade()
    assert repository.state["applied"] == []
    assert repository.state["lock"]["owner"] == "new-owner"


def test_lost_completion_reply_does_not_recreate_an_invalid_incomplete_record(monkeypatch):
    repository = HistoryRepository(existing=True)
    complete = repository.complete_migration
    calls = []

    def complete_then_lose_reply(owner, migration_id, applied_at):
        assert complete(owner, migration_id, applied_at)
        raise OSError("completion was committed but its reply was lost")

    monkeypatch.setattr(repository, "complete_migration", complete_then_lose_reply)
    migration_runner = runner(repository, lambda context: calls.append("step"))
    with pytest.raises(MigrationError):
        migration_runner.upgrade()
    assert "running" not in repository.state
    assert migration_runner.status().pending == ()
    assert migration_runner.upgrade() == []
    assert calls == ["step"]


@pytest.mark.parametrize("changes", [
    {"format_version": 2}, {"format_version": True}, {"applied": None}, {"applied": ["bad"]},
    {"applied": [{"id": "0002_future"}]},
    {"applied": [{"id": "0001_step"}, {"id": "0001_step"}]},
    {"running": {"id": "0002_future"}}, {"lock": {}},
])
def test_unsupported_or_corrupt_history_is_rejected_before_any_write(changes):
    state = {"_id": "state", "format_version": 1, "applied": [], "lock": None, **changes}
    repository = HistoryRepository(existing=True, state=state)
    migration_runner = runner(repository, lambda context: None)
    for operation in (migration_runner.status, migration_runner.ensure_compatible, migration_runner.upgrade):
        with pytest.raises(MigrationError):
            operation()
        assert repository.state == state


@pytest.mark.parametrize("conflict", ["module", "foreign-document"])
def test_metadata_namespace_conflicts_do_not_overwrite_existing_data(conflict):
    repository = HistoryRepository()
    if conflict == "module":
        repository.modules = ["_sandala_migrations"]
    else:
        repository.foreign = True
    with pytest.raises(MigrationError, match="conflicts"):
        runner(repository, lambda context: None).upgrade()
    assert repository.state is None


def test_startup_guard_runs_before_repository_constructors_and_closes_client(monkeypatch):
    import sandala.bootstrap as bootstrap

    calls = []
    db = SimpleNamespace(client=SimpleNamespace(close=lambda: calls.append("closed")))
    monkeypatch.setattr(bootstrap, "create_mongo_database", lambda config: db)
    monkeypatch.setattr(bootstrap, "MigrationRepository", lambda db: HistoryRepository(existing=True))
    monkeypatch.setattr(bootstrap, "ModuleRepository", lambda db: calls.append("module-index-created"))
    with pytest.raises(MigrationError, match="migration is required"):
        bootstrap.build_container({})
    assert calls == ["closed"]


def test_cli_status_is_read_only_and_uses_configuration_without_building_application(monkeypatch, capsys):
    from sandala.migrations import __main__ as cli

    repository = HistoryRepository(existing=True)
    calls = []
    db = SimpleNamespace(client=SimpleNamespace(close=lambda: calls.append("closed")))
    monkeypatch.setattr(cli, "build_config", lambda: {"MONGO_DB": "selected-db"})
    monkeypatch.setattr(cli, "create_mongo_database", lambda config: db if config["MONGO_DB"] == "selected-db" else None)
    monkeypatch.setattr(cli, "MigrationRepository", lambda database: repository)
    assert cli.main(["status"]) == 0
    assert "Pending: 0001_node_positions" in capsys.readouterr().out
    assert repository.state is None
    assert calls == ["closed"]


def test_cli_database_failures_do_not_print_credentials(monkeypatch, capsys):
    from sandala.migrations import __main__ as cli

    def fail(config):
        raise RuntimeError("mongodb://user:secret@host")

    monkeypatch.setattr(cli, "create_mongo_database", fail)
    assert cli.main(["status"]) == 1
    assert "secret" not in capsys.readouterr().err


def test_cli_upgrade_and_status_share_the_same_runner_and_return_failures(monkeypatch, capsys):
    from sandala.migrations import __main__ as cli

    repository = HistoryRepository(existing=True)
    db = SimpleNamespace(client=SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(cli, "create_mongo_database", lambda config: db)
    monkeypatch.setattr(cli, "MigrationRepository", lambda database: repository)
    migration_runner = runner(repository, lambda context: None)
    monkeypatch.setattr(cli, "MigrationRunner", lambda context: migration_runner)
    assert cli.main(["upgrade"]) == 0
    assert "Applied: 0001_step" in capsys.readouterr().out
    repository.state["lock"] = {"owner": "stopped"}
    assert cli.main(["upgrade"]) == 1
    assert "Cannot acquire" in capsys.readouterr().err
    assert cli.main(["upgrade", "--resume-lock", "stopped"]) == 0
    assert migration_runner.status().lock is None


def test_migration_collection_name_is_reserved_in_module_and_entity_creation():
    from sandala.core.errors import ParameterInvalidError
    from sandala.core.services.entity_service import EntityService
    from sandala.core.services.module_service import ModuleService

    actor = {"role": "superuser"}
    with pytest.raises(ParameterInvalidError, match="reserved"):
        ModuleService(None, None, None).create_module({"name": "_sandala_migrations"}, actor=actor)
    with pytest.raises(ParameterInvalidError, match="reserved"):
        EntityService(None, None, None).create("_sandala_migrations", "Book", {}, actor=actor)
