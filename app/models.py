"""Every ORM model, imported in one place.

Importing this module registers all tables on `Base.metadata`. Alembic's env.py
and the test fixtures import it; add each new module's models here.
"""

from app.core.outbox import OutboxMessage

__all__ = ["OutboxMessage"]
