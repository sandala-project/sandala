# Changelog

Notable user-facing changes to Sandala are recorded here. Changes not yet
released are collected under `Unreleased`.

## [Unreleased]

## [0.2.0] - 2026-12-06

### Added

- System-managed sibling ordering through the `position` field and
  `PATCH /nodes/{module}/{id}/position/`, with dedicated
  `before_position_patch` and `after_position_patch` hooks.
  ([#2](https://github.com/sandala-project/sandala/pull/2))
- Drag-and-drop sibling reordering in the admin UI tree.
  ([#4](https://github.com/sandala-project/sandala/pull/4))
- Versioned installation migrations shared by the Python package and Docker
  image, with `status` and `upgrade` commands, migration locking, and recovery
  after interruption.
  ([#6](https://github.com/sandala-project/sandala/pull/6))

### Changed

- Node queries without an explicit sort use sibling position as their primary
  ordering key, with a stable tie-breaker. Explicitly requested sorts retain
  their existing behavior.
- Application startup checks the installation revision before bootstrap or
  index changes. Existing installations with pending migrations cannot start
  until upgraded; fresh installations initialize the current revision
  automatically.

### Fixed

- Allow restrictive visibility and write modes for `Image`, `Video`, and `File`
  in the entity schema editor, including nullable fields and array items.
  Built-in descriptor properties are no longer treated as fields with their
  own access modes. ([#7](https://github.com/sandala-project/sandala/issues/7))

### Upgrade notes

Existing installations require a migration before starting the updated
application. Stop all application instances and other writers, back up the
database, and run these commands using the **target Sandala version** and the
installation's database settings:

```bash
python -m sandala.migrations status
python -m sandala.migrations upgrade
```

The `0001_node_positions` migration assigns missing positions in the previous
default sibling order, including on soft-deleted nodes. Existing valid
positions are retained. It updates Sandala's node indexes
without changing node timestamps or removing integrator indexes.

The top-level node field `position` and the module name `_sandala_migrations`
are now reserved. Resolve existing naming conflicts before upgrading; the
migration stops rather than overwriting conflicting user data.

See [Upgrading](https://sandala-project.github.io/sandala/getting-started/upgrading/)
for Python and Docker procedures, backups, and interruption recovery.

## [0.1.0] - 2026-11-08

### Added

- Initial public release of Sandala, a MongoDB-based headless CMS with a
  schema-driven REST API and bundled admin UI.

[Unreleased]: https://github.com/sandala-project/sandala/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/sandala-project/sandala/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/sandala-project/sandala/releases/tag/v0.1.0
