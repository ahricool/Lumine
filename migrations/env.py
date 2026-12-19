"""Use the same libpq environment as the application, without storing a URL."""

import psycopg
from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

if context.is_offline_mode():
    raise RuntimeError("首次迁移需要读取旧任务，请连接 PostgreSQL 执行迁移。")

dsn = context.config.attributes.get("dsn", "")
engine = create_engine(
    "postgresql+psycopg://",
    creator=lambda: psycopg.connect(dsn, connect_timeout=4),
    poolclass=NullPool,
    hide_parameters=True,
)
with engine.connect() as connection:
    context.configure(connection=connection)
    with context.begin_transaction():
        # Serialize concurrent container starts before Alembic reads the revision.
        connection.exec_driver_sql(
            "SELECT pg_advisory_xact_lock(hashtext('lumine.alembic'))"
        )
        context.run_migrations()
