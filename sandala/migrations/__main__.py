from __future__ import annotations

import argparse
import sys
import traceback

from sandala.config import build_config
from sandala.storage.mongo.client import create_mongo_database
from sandala.storage.mongo.migration_repository import MigrationRepository

from .context import MigrationContext
from .errors import MigrationError
from .runner import MigrationRunner


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect or upgrade Sandala's persistent installation state.")
    parser.add_argument("--verbose", action="store_true", help="Print diagnostic tracebacks, which may contain sensitive data")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="Show migration history and pending work without changing the database")
    upgrade = commands.add_parser("upgrade", help="Apply pending migrations with all application writers stopped")
    upgrade.add_argument(
        "--resume-lock", metavar="OWNER",
        help="Replace this exact lock owner only after confirming its process has stopped",
    )
    args = parser.parse_args(argv)
    db = None
    try:
        config = build_config()
        db = create_mongo_database(config)
        runner = MigrationRunner(MigrationContext(config, MigrationRepository(db)))
        if args.command == "status":
            status = runner.status()
            print("Applied: " + (", ".join(status.applied) or "none"))
            print("Pending: " + (", ".join(status.pending) or "none"))
            if status.fresh:
                print("Fresh installation: normal bootstrap initializes the current revision automatically")
            if status.running:
                print(f"Incomplete: {status.running}")
            if status.lock:
                print(f"Lock owner: {status.lock['owner']}")
                print("Before recovery, verify that the previous migration process has stopped")
        else:
            for migration_id in runner.upgrade(resume_lock=args.resume_lock):
                print(f"Applied: {migration_id}")
            print("Installation is current")
        return 0
    except MigrationError as exc:
        if args.verbose:
            traceback.print_exc()
        else:
            print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        if args.verbose:
            traceback.print_exc()
        else:
            print(
                f"Migration command failed ({type(exc).__name__}); check MongoDB connectivity, permissions and configuration. "
                "Use --verbose before the command for a diagnostic traceback",
                file=sys.stderr,
            )
        return 1
    finally:
        if db is not None:
            db.client.close()


if __name__ == "__main__":
    raise SystemExit(main())
