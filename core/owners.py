"""Bot owner IDs - who gets the owner-only commands and full admin rights."""
import os

# Primary owner: the backup / restart DMs go here. Overridable via the env var.
ADMIN_DISCORD_ID = int(os.environ.get("ADMIN_DISCORD_ID", "1087369198801526836"))

# Everyone with owner rights. Co-owners can run every owner-only command; the
# DMs above still only go to the primary owner.
OWNER_IDS = frozenset({1087369198801526836, 1019864228913500221})
