"""Background incremental-sync framework: pulls connected-app data into the
knowledge base via Microsoft Graph ``/delta`` (and timestamp-watermark) queries.

A connector opts in by declaring ``SYNC_SOURCES`` (mirroring how ``CAPABILITIES``
auto-derives tools); the generic :mod:`app.integrations.sync.delta_driver` does
the rest. Connectors that declare nothing (Weather/Maps/Travel) are simply never
synced.
"""
