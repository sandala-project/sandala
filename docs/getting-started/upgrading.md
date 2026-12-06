# Upgrading

Sandala upgrades persistent installation state through explicit migrations.
The Python package and Docker image contain the same migration modules and
commands. Migration IDs are independent of package versions: a release can
add migrations or use the same revision as its predecessor.

Application startup checks compatibility before bootstrap or index changes.
Pending or incomplete migrations, an active migration lock, and unsupported
history stop startup with an explanation. A fresh installation initializes
the current revision automatically; an existing installation without history
requires an explicit upgrade, even if some of its data already has the new
fields.

## Prepare an upgrade

Read the target release's notes and use the **same target version** for the
migration command and the application that starts afterward. Replace
`TARGET_VERSION` in the examples below with that release's version.

Stop every application replica and other writer, including integration jobs.
Back up MongoDB and the asset binaries as appropriate for the migration, and
make sure the backup can be restored. Keep writers stopped until all steps
have completed and the target application is ready to start.

The migration lock serializes migration commands. It does not stop an already
running application, an older Sandala process, or direct MongoDB writes.
Migrations are not a transaction across the installation, and completed
operations are not automatically rolled back after a failure.

## Python package

After stopping the application, install the target package into the
application's Python environment:

```bash
python -m pip install --upgrade 'sandala==TARGET_VERSION'
```

Use the same exported `SANDALA_*` settings as the application, particularly
`SANDALA_MONGO_URI` and `SANDALA_MONGO_DB`, then inspect and apply the migrations:

```bash
python -m sandala.migrations status
python -m sandala.migrations upgrade
```

`status` is read-only and exits successfully when it can report the state,
including when migrations are pending. `upgrade` exits unsuccessfully if it
cannot finish safely. Restart the application only after a successful upgrade.
Embedded Python applications follow this procedure before calling
`build_container()` too.

## Docker

Pull the target image and stop the application containers. Run the migration
command in a temporary container, using the database network and configuration
from [Deployment](deployment.md#docker):

```bash
docker pull ghcr.io/sandala-project/sandala:TARGET_VERSION

docker run --rm \
  --network sandala-local \
  --env-file /etc/sandala/sandala.env \
  ghcr.io/sandala-project/sandala:TARGET_VERSION \
  python -m sandala.migrations upgrade
```

Replace the last command with `python -m sandala.migrations status` to inspect
the state without applying changes. This overrides the image's normal startup
command: it does not bootstrap the application or start Gunicorn.

After success, recreate the application container with that same image and
its usual configuration and storage mounts. Merely restarting an old container
does not switch it to a new image.

## Recover an interrupted upgrade

When a migration fails normally, Sandala retains its incomplete record and
releases its lock. Fix the reported cause and rerun `upgrade` with all writers
still stopped. Completed migrations are skipped; the interrupted migration
resumes through its repeat-safe implementation.

For a diagnostic traceback, put `--verbose` before the command, for example
`python -m sandala.migrations --verbose upgrade`. Diagnostic output can include
sensitive database details; do not share it without redaction.

A killed process or lost database connection can leave a persistent lock.
It does not expire automatically. Run `status`, inspect the lock owner, and
**verify that the previous migration process has stopped** before replacing
that exact lock:

```bash
python -m sandala.migrations upgrade --resume-lock OWNER_FROM_STATUS
```

In Docker, pass the same command after the target image name. Do not use this
option to bypass a migration that may still be running. Do not edit history
to mark unfinished work as applied.

There is no automatic downgrade command. Reinstalling an older package or
image does not undo data changes. Recovery to an earlier state can require
restoring its matching database and asset backups as well as application code.
