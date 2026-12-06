"""Ordered, append-only registry; IDs do not follow package versions."""

from .context import Migration
from .m0001_node_positions import upgrade as upgrade_node_positions


MIGRATIONS = (Migration("0001_node_positions", upgrade_node_positions),)
