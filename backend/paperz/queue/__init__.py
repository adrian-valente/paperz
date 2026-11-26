"""Paper queue and dispatcher (T6, design §4.6, §6.7).

Kept import-light on purpose: ``paperz.pipeline.base`` imports ``paperz.queue.enqueue`` and
``paperz.queue.events``, so this package's ``__init__`` must not import the dispatcher or the
runner back (that would be a circular import). Import from the submodules::

    from paperz.queue.dispatcher import Dispatcher
    from paperz.queue.enqueue import PgEnqueuer
    from paperz.queue.events import PgEventPublisher
    from paperz.queue.service import get_overview, pause, resume, bump, drop, retry, cancel_run
    from paperz.queue.fakes import FakeStep, fake_steps
    from paperz.pipeline.base import Pipeline
"""
