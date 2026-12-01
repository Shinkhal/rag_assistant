"""Initialize a NEW database. Existing v1 databases need a separate migration/reindex."""
from sqlalchemy import text, inspect
from backend.database import Base, session_factory
from backend import models

def main():
    engine = session_factory().kw["bind"]
    with engine.begin() as connection:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        inspector = inspect(connection)
        if inspector.has_table("document_chunks"):
            columns = {c["name"] for c in inspector.get_columns("document_chunks")}
            if not {"page", "chunk_index"} <= columns:
                raise RuntimeError("Legacy v1 database detected. Use a new database and reindex your documents; see README.")
        Base.metadata.create_all(connection)
        connection.execute(text(
            "ALTER TABLE worker_heartbeat ADD COLUMN IF NOT EXISTS last_seen TIMESTAMPTZ NOT NULL DEFAULT now()"
        ))
        connection.execute(text(
            "ALTER TABLE worker_heartbeat ADD COLUMN IF NOT EXISTS current_job_id INTEGER"
        ))
        connection.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS token_version INTEGER NOT NULL DEFAULT 0"))
        connection.execute(text("ALTER TABLE documents ADD COLUMN IF NOT EXISTS user_id INTEGER"))
        connection.execute(text("ALTER TABLE ingestion_jobs ADD COLUMN IF NOT EXISTS user_id INTEGER"))
        connection.execute(text("ALTER TABLE documents ADD COLUMN IF NOT EXISTS storage_key VARCHAR(512)"))
        connection.execute(text("ALTER TABLE ingestion_jobs ADD COLUMN IF NOT EXISTS storage_key VARCHAR(512)"))
        if not any("user_id" in fk.get("constrained_columns", [])
                   for fk in inspect(connection).get_foreign_keys("documents")):
            connection.execute(text(
                "ALTER TABLE documents ADD CONSTRAINT fk_documents_user "
                "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL"
            ))
        if not any("user_id" in fk.get("constrained_columns", [])
                   for fk in inspect(connection).get_foreign_keys("ingestion_jobs")):
            connection.execute(text(
                "ALTER TABLE ingestion_jobs ADD CONSTRAINT fk_ingestion_jobs_user "
                "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL"
            ))
        # Legacy shared documents/jobs have no reliable uploader attribution.
        # Leave them ownerless (and therefore invisible to users and RAG)
        # instead of assigning potentially private content to an arbitrary user.
        # Replace the old global content hash uniqueness with per-user
        # deduplication. Different accounts may independently upload a file.
        for constraint in inspect(connection).get_unique_constraints("documents"):
            if constraint.get("column_names") == ["sha256"] and constraint.get("name"):
                name = connection.dialect.identifier_preparer.quote(constraint["name"])
                connection.execute(text(f"ALTER TABLE documents DROP CONSTRAINT IF EXISTS {name}"))
        connection.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_documents_user_sha256 "
            "ON documents(user_id, sha256)"
        ))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_documents_user_id ON documents(user_id)"))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_ingestion_jobs_user_id ON ingestion_jobs(user_id)"))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_document_chunks_cosine ON document_chunks USING hnsw (embedding vector_cosine_ops)"))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_document_chunks_fts ON document_chunks USING gin (to_tsvector('simple', content))"))
if __name__ == "__main__":
    main()
