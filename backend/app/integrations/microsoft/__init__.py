"""Microsoft (Entra ID / Graph) integration — OAuth + read-only Outlook calendar.

Mirrors the shape of the ``google`` package: ``auth`` builds the PKCE
authorization URL and exchanges/refreshes tokens; ``calendar_connector`` reads
events from Microsoft Graph. Read-only per US-E1-API-3 (``Calendars.Read``).
"""
