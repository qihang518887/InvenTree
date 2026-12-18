"""Private, unencrypted backup bundles for the stockroom deployment.

Only the Python standard library is used.  The package format is deliberately
small; see README.md for its security limitations and operational contract.
"""

FORMAT = "stockroom-backup/1"

__all__ = ["FORMAT"]
