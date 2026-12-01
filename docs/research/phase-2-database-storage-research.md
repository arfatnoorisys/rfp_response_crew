# Phase 2 Research: Database, pgvector, LangGraph Checkpointing, and S3 Storage

> Primary-source technical research conducted for **Phase 2 (Database and File Storage)** of **RFP Response Crew**.
> Verified facts from official documentation and installed package APIs are explicitly separated from architectural recommendations.

---

## 1. Sources Consulted

| Topic | Source |
|---|---|
| Neon PostgreSQL & Pooling | Neon Docs — Connection Pooling, Direct vs Pooled, SSL (`https://neon.com/docs`) |
| PostgreSQL 18 Types & Constraints | PostgreSQL Documentation — UUID, JSONB, Constraints, Indexes (`https://www.postgresql.org/docs/`) |
| `pgvector` Extension & Indexing | pgvector GitHub & Docs (`https://github.com/pgvector/pgvector`) |
| SQLAlchemy 2.x & Psycopg 3 | SQLAlchemy 2.0+ Documentation (`https://docs.sqlalchemy.org/`) |
| Alembic Migrations | Alembic Documentation — `env.py`, `target_metadata`, `compare_type` (`https://alembic.sqlalchemy.org/`) |
| LangGraph PostgreSQL Checkpointer | LangGraph Checkpoint Postgres Reference (`https://reference.langchain.com/python/langgraph.checkpoint.postgres/`) & installed `langgraph-checkpoint-postgres==3.2.1` / `langgraph-checkpoint==4.3.2` |
| S3 & `boto3` | Boto3 S3 Client & Config Documentation (`https://boto3.amazonaws.com/v1/documentation/api/latest/index.html`) |

---

## 2. Relevant Official Documentation Findings (Verified)

### Neon PostgreSQL
- **Pooled vs. Direct Connections**: Neon provides a PgBouncer-backed pooled endpoint (`-pooler` in hostname, transaction-mode pooling) for standard application queries, and a direct unpooled endpoint (without `-pooler`) for schema migrations, `CREATE INDEX CONCURRENTLY`, backups, and session-level operations.
- **SSL Enforcement**: Neon enforces TLS/SSL on all connections and rejects unencrypted clients (`sslmode=require`, typically accompanied by `channel_binding=require`).
- **pgvector Support**: Neon supports `pgvector` natively (`CREATE EXTENSION IF NOT EXISTS vector;`). On the target Neon PostgreSQL 18.7 instance, `vector` `0.8.7` is available.

### pgvector & SQLAlchemy
- **Dimension-less `vector` Column**: `pgvector` allows defining a column as `vector` (without a fixed dimension) in PostgreSQL and via `pgvector.sqlalchemy.Vector()` in SQLAlchemy (`pgvector==0.5.1`).
- **Index Constraint**: HNSW and IVFFlat indexes in `pgvector` **cannot** be created directly on a dimension-less `vector` column; PostgreSQL requires either a fixed dimension `vector(N)` or an expression index casting to a fixed dimension (e.g., `embedding::vector(N)`).

### SQLAlchemy 2.x & Psycopg 3
- **Driver Dialect**: SQLAlchemy 2.x (`sqlalchemy==2.1.9`) uses `postgresql+psycopg://` for Psycopg 3 (`psycopg==3.3.9`).
- **Declarative Mapping**: `DeclarativeBase`, `Mapped[T]`, and `mapped_column(...)` are the standard SQLAlchemy 2.x typed ORM patterns, with native `sqlalchemy.dialects.postgresql.UUID(as_uuid=True)` and `JSONB`.

### Alembic
- **Programmatic Configuration**: `alembic/env.py` (`alembic==1.20.1`) can inject the database URL dynamically from application configuration rather than hardcoding credentials in `alembic.ini`, and uses `target_metadata = Base.metadata` with `compare_type=True` for autogeneration.
- **NullPool for Migrations**: Official Alembic patterns use `pool.NullPool` in `run_migrations_online()` so migration scripts do not hold pooled connections open.

### LangGraph PostgreSQL Checkpointer (`langgraph-checkpoint-postgres==3.2.1`)
- **Connection Requirements**: `PostgresSaver.from_conn_string(conn_string)` opens a `psycopg.Connection` with `autocommit=True`, `prepare_threshold=0`, and `row_factory=dict_row`.
  - `autocommit=True` is required so `.setup()` commits DDL statements.
  - `row_factory=dict_row` is required for dictionary-style row access.
  - `prepare_threshold=0` disables automatic prepared statements, avoiding errors with transaction-mode poolers (like PgBouncer).
- **Idempotent Setup**: `checkpointer.setup()` creates LangGraph's internal checkpoint tables and applies its own internal migrations idempotently.
- **Strict Msgpack Security**: In `langgraph-checkpoint==4.3.2`, `JsonPlusSerializer(allowed_msgpack_modules=None)` restricts Msgpack deserialization to `SAFE_MSGPACK_TYPES` (or honors `LANGGRAPH_STRICT_MSGPACK=true`).

### S3 & `boto3` (`boto3==1.44.16`)
- **S3-Compatible Endpoints**: `boto3.client("s3", endpoint_url=..., region_name=..., config=Config(signature_version="s3v4", s3={"addressing_style": "path"}))` supports custom S3-compatible providers (including Neon Storage / R2 / MinIO) and SigV4 presigned URLs.

---

## 3. Technology Choices & Architectural Recommendations

- **Two Connection Variables (`DATABASE_URL`, `DATABASE_URL_DIRECT`)**:
  - *Recommendation*: Use `DATABASE_URL` (pooled) for runtime SQLAlchemy sessions and `DATABASE_URL_DIRECT` (unpooled) for Alembic migrations and LangGraph checkpoint setup/operations. Fall back to `DATABASE_URL` only if `DATABASE_URL_DIRECT` is not configured, while never mutating hostnames in code.
- **Database Schema & Seven Tables**:
  - *Recommendation*: Use UUID primary keys (`uuid.uuid4`), timezone-aware `DateTime(timezone=True)` timestamps (`UTC`), `Numeric(10, 6)` for USD cost tracking (`runs.total_cost_usd`, `run_steps.cost_usd`), `JSONB` for structured payloads/metadata, and `ON DELETE CASCADE` on run-owned children (`run_steps`, `requirements`, `drafts`, `approvals`) and document-owned chunks (`library_chunks`).
- **Vector Storage Strategy**:
  - *Recommendation*: Define `library_chunks.embedding` using `pgvector.sqlalchemy.Vector()` without a fixed dimension until the multilingual (English/French) embedding model is benchmarked in a later phase. Defer HNSW index creation until the embedding dimension is finalized.
- **Checkpointer Architecture**:
  - *Recommendation*: Keep LangGraph checkpoint tables completely separate from Alembic (`include_object` filter in `alembic/env.py` ignores LangGraph's internal tables `checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations`). Use `JsonPlusSerializer(allowed_msgpack_modules=None)` by default when `LANGGRAPH_STRICT_MSGPACK=true`.
- **S3 Integration Strategy**:
  - *Recommendation*: Thin `S3Storage` class in `src/storage/s3.py` wrapping `boto3` with strict filename sanitization, path traversal rejection, generated object keys (`tenders/{run_id}/...`, `proposal-library/{document_id}/...`, `case-studies/{document_id}/...`, `generated-proposals/{run_id}/{version}/proposal.docx`), and private-by-default access.

---

## 4. Security Decisions

1. **No Secrets in Code or Logs**: Connection strings and S3 credentials are stored in `SecretStr` fields in `src/config.py` and never printed, logged, or embedded in `alembic.ini`.
2. **SSL Required**: Neon connections enforce `sslmode=require`.
3. **Strict Checkpointer Deserialization**: `LANGGRAPH_STRICT_MSGPACK=true` prevents arbitrary Python object deserialization from database checkpoint rows.
4. **Object Key Safety**: User-supplied filenames are sanitized to safe basenames; object keys are generated server-side to prevent path traversal.

---

## 5. Known Limitations & Unresolved Decisions

- **Unresolved Embedding Dimension**: `library_chunks.embedding` is currently unconstrained `vector`; an HNSW index will be added in the later Knowledge Base phase once the multilingual embedding model is chosen.
- **Direct Connection String**: `.env` currently provides `DATABASE_URL` (pooled). `DATABASE_URL_DIRECT` should be added from the Neon console for optimal migration and checkpointer isolation; until then, `prepare_threshold=0` allows `PostgresSaver` and Alembic to operate safely.
- **S3 Bucket Name**: Neon Storage is configured in `.env` (`S3_ENDPOINT_URL`, credentials, `S3_REGION`), and bucket `uploads` exists on the endpoint, though `S3_BUCKET_NAME` in `.env` is currently blank.
