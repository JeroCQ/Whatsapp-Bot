"""Install additive inbox indexes without taking the message writer offline."""

from sqlalchemy import literal_column, text

from crm_service.central_copy import CRM_SCHEMA
from crm_service.central_copy_connection import CopyError
from crm_service.inbox_search import normalized_search_value


_LOCK = "hashtextextended('chatty_crm.inbox_search_indexes', 0)"
_EXTENSION_NAMESPACE = text("""
    SELECT n.nspname FROM pg_extension e
    JOIN pg_namespace n ON n.oid = e.extnamespace WHERE e.extname = 'pg_trgm'
""")
_INDEX_STATE = text("""
    SELECT i.indisready AND i.indisvalid AS ready,
           i.indrelid = to_regclass(:table_name) AND am.amname = 'gin'
               AND i.indnkeyatts = 1 AND i.indexprs IS NOT NULL AND i.indpred IS NULL
               AND op.opcname = 'gin_trgm_ops' AND n.nspname = :opclass_schema AS expected
    FROM pg_class idx JOIN pg_index i ON i.indexrelid = idx.oid
    JOIN pg_am am ON am.oid = idx.relam JOIN pg_opclass op ON op.oid = i.indclass[0]
    JOIN pg_namespace n ON n.oid = op.opcnamespace
    WHERE idx.oid = to_regclass(:index_name)
""")


def _ensure_index(connection, extension_schema, index, table, column):
    table_name = f"{CRM_SCHEMA}.{table}"
    index_name = f"{CRM_SCHEMA}.{index}"
    identity = {"table_name": table_name, "index_name": index_name, "opclass_schema": extension_schema}
    existing = connection.execute(_INDEX_STATE, identity).mappings().one_or_none()
    if existing is not None:
        if not existing["expected"]:
            raise CopyError(f"El índice de búsqueda {index} existe con una definición inesperada.")
        if existing["ready"]:
            return
        # PostgreSQL can leave an invalid index after an interrupted concurrent build.
        connection.exec_driver_sql(f"DROP INDEX CONCURRENTLY {index_name}")

    expression = normalized_search_value(literal_column(column)).compile(
        dialect=connection.dialect, compile_kwargs={"literal_binds": True},
    )
    opclass_schema = connection.dialect.identifier_preparer.quote_identifier(extension_schema)
    connection.exec_driver_sql(
        f"CREATE INDEX CONCURRENTLY {index} ON {table_name} USING gin (({expression}) {opclass_schema}.gin_trgm_ops)"
    )
    installed = connection.execute(_INDEX_STATE, identity).mappings().one_or_none()
    if installed is None or not installed["expected"] or not installed["ready"]:
        raise CopyError(f"PostgreSQL no confirmó el índice de búsqueda {index}.")


def install_inbox_search_indexes(engine):
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.exec_driver_sql("SET search_path = pg_catalog")
        connection.exec_driver_sql("SET lock_timeout = '5s'")
        connection.exec_driver_sql("SET statement_timeout = '180s'")
        if not connection.exec_driver_sql(f"SELECT pg_try_advisory_lock({_LOCK})").scalar_one():
            raise CopyError("Ya se está preparando la búsqueda del CRM central.")
        try:
            extension_schema = connection.execute(_EXTENSION_NAMESPACE).scalar_one_or_none()
            if extension_schema is None:
                connection.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS extensions")
                connection.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA extensions")
                extension_schema = connection.execute(_EXTENSION_NAMESPACE).scalar_one()
            _ensure_index(connection, extension_schema, "ix_source_messages_inbox_trgm", "source_messages", "content")
            _ensure_index(connection, extension_schema, "ix_source_conversations_inbox_trgm", "source_conversations", "name")
        finally:
            connection.exec_driver_sql(f"SELECT pg_advisory_unlock({_LOCK})")
