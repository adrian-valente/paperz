"""SQLAlchemy models. Owned by T1; T0 only provides the declarative base.

Every model module must be imported here so that Alembic autogenerate sees it.
"""

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

# Deterministic constraint names, so migrations written in parallel branches agree.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


# Import every model module so the tables register on ``Base.metadata`` (Alembic env imports
# this package).
from paperz.models import (  # noqa: E402
    analysis,
    annotations,
    enums,
    labels,
    llm,
    ops,
    papers,
    queue,
    references,
    reviews,
    sessions,
    source_breakers,
    source_usage,
    users,
)

__all__ = [
    "NAMING_CONVENTION",
    "Base",
    "analysis",
    "annotations",
    "enums",
    "labels",
    "llm",
    "ops",
    "papers",
    "queue",
    "references",
    "reviews",
    "sessions",
    "source_breakers",
    "source_usage",
    "users",
]
