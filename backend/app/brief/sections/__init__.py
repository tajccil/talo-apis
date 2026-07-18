"""Daily Brief section builders (Epic E3 — full brief).

Each module here builds ONE section of the full ``GET /api/brief`` envelope
(calendar, tasks, reminders, email) from a real data source, and degrades to an
empty/neutral value on any failure so a single flaky provider never fails the
whole brief. They are deliberately small and side-effect-light (no HTTP writes,
read-only) so they unit-test in isolation and fan out concurrently.
"""
