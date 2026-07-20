"""Push-notification service (US-E7-API-1).

Device registry + send-eligibility engine (2/day cap, 21:00-07:00 device-local
quiet hours) behind a pluggable :class:`~app.push.push_client.PushClient`. Ships
disabled (``PUSH_ENABLED=False``) with a structured "push disabled" no-op until
FCM/APNs credentials exist.
"""
