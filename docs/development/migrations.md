# Migrations

Migrations convert Sandala-managed persistent installation state between
revisions. They have a separate lifecycle from ordinary node writes and
entity-schema replacement. Operator commands, backups, and failure recovery
are described in [Upgrading](../getting-started/upgrading.md).

## Responsibilities

`sandala/migrations/` owns the explicit registry, compatibility decisions,
execution order, and migration functions. `MigrationRepository` in `storage`
owns MongoDB reads, conditional metadata updates, index operations, and batched
node updates. Migration functions choose the transformations; they do not
import PyMongo or use Flask, node authorization, or application hooks.

Migration storage reads history and source data from the MongoDB primary,
regardless of the configured read preference. This local override shares the
same client and does not change ordinary application queries.

Each function accepts a `MigrationContext` with resolved configuration,
migration-storage access, and the current lock owner. The context is the
resource boundary, not a MongoDB connection in the function signature. The
bundled migration changes MongoDB only and does not open blob storage.

`python -m sandala.migrations` resolves the normal configuration and connects
directly to migration storage. It never calls `build_container()`: normal
bootstrap could otherwise change an installation before it is compatible.
The CLI closes its client when it finishes and does not print configuration
or connection credentials in failure messages.

## Startup gate

`build_container()` checks compatibility immediately after opening its
database, before constructing ordinary repositories. This ordering matters:
the `ModuleRepository` constructor itself creates an index.

An installation is fresh only when it has no Sandala-owned application
collections or identifiable node collections. Unrelated collections do not
prevent initialization; an empty owned collection does, because its indexes
can still need migration. Fresh startup records the current registry as
initialized without executing historical transformations. Existing untracked
installations require the explicit CLI.

An applied history must be an exact prefix of the installed registry. Unknown
IDs, duplicate or reordered entries, an unsupported metadata format, or
inconsistent progress records stop both startup and upgrade. Startup also
rejects pending or incomplete work and an outstanding lock, including when
all migrations are already applied.

## History and locking

`_sandala_migrations` contains one `state` document:

| Field | Purpose |
| --- | --- |
| `format_version` | Format of the runner's own metadata, currently `1`. |
| `applied` | Ordered entries with migration `id` and `applied_at`; fresh initialization also records `initialized: true`. |
| `running` | Optional incomplete step: `id`, `started_at`, and, after a caught failure, `error_type`. |
| `lock` | `null`, or an owner token with acquisition time, host, and process ID. |

The collection name is reserved against module and entity creation. An
untracked collection containing other document IDs is treated as a namespace
conflict, not overwritten as migration history.

A runner acquires the lock with a conditional update of the state document.
Only the recorded owner can release it or record progress. Completion appends
the history entry and clears `running` in one document update, after the
migration function returns successfully and ownership is checked again.

Locks have no expiry. Explicit recovery replaces an exact owner token; it
does not prove that the original process is dead. The operator must verify
that before recovery. A step calls `context.require_lock()` before its write
batches and significant phases, but this is not fencing for arbitrary external
writes or permission to run two migration processes concurrently.

On a caught failure, the incomplete step remains and the lock is released.
A hard interruption can retain both. Previously completed steps are not
repeated. There is no installation-wide transaction or generic undo operation.

## Add a migration

Add a separate module, for example `m0002_example.py`, exposing:

```python
def upgrade(context: MigrationContext) -> None:
    ...
```

Append its `Migration` entry to `registry.MIGRATIONS`. IDs use the form
`0002_example`, are independent of package versions, and remain in registry
order. Do not discover files dynamically, reuse an ID, reorder the registry,
or edit a published migration to change its transformation.

Keep the target format self-contained. In particular, a historical migration
must not call an evolving runtime helper to decide which indexes to create
or import mutable defaults that change its transformation in a later release.
Storage helpers used by published migrations must preserve their semantics.

Design every step for retries after partial writes. Validate conflicts before
data modification where possible, bound batches and memory, keep user-managed
data and indexes intact, and verify lock ownership at write boundaries. Record
only technical changes: ordinary hooks and timestamp updates are not implied
by migrating a document.

Cover the untracked-to-current path, a fresh installation, current and newer
history, a partial failure and retry, and competing runners. Storage-dependent
behavior needs real MongoDB coverage as well as runner unit tests. For changes
spanning database records and blobs, the step also needs an explicit safe
ordering and recovery strategy; the runner does not make those stores atomic.
