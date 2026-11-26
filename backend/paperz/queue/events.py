"""Postgres-backed :class:`~paperz.contracts.pipeline.EventPublisher` (design §9.4).

Events are sent with ``pg_notify('paperz_events', payload)`` **on the caller's connection, inside
the caller's transaction**: Postgres delivers NOTIFY only when the outermost transaction
commits, so an event can never be observed for work that was rolled back. The payload is built
by :func:`paperz.contracts.events.encode_event` (which enforces the 8000-byte NOTIFY limit).
"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.events import EVENTS_CHANNEL, Event, encode_event

NOTIFY_SQL = text("SELECT pg_notify(:channel, :payload)")


class PgEventPublisher:
    """Publishes events on ``paperz_events`` through the given session's transaction.

    Construct one per transaction (the runner and the enqueuer do this); the notification is
    delivered when that transaction commits.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def __call__(self, event: Event) -> None:
        await self._session.execute(
            NOTIFY_SQL, {"channel": EVENTS_CHANNEL, "payload": encode_event(event)}
        )


async def publish(session: AsyncSession, event: Event) -> None:
    """Convenience wrapper: publish one event on ``session``'s transaction."""
    await PgEventPublisher(session)(event)
