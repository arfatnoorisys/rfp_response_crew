# Database Architecture & Setup (`Neon PostgreSQL` + `pgvector` + `Alembic`)

## 1. Database Architecture

RFP Response Crew uses **Neon PostgreSQL** with **SQLAlchemy 2.x** (`postgresql+psycopg` / Psycopg 3), **Alembic** for application schema migrations, **pgvector** for vector storage, and **`langgraph-checkpoint-postgres`** (`PostgresSaver`) for durable workflow state.

All database modules live under `src/database/`:

- `src/database/base.py`: `DeclarativeBase`, deterministic constraint naming convention, `UUIDPrimaryKeyMixin`, and `TimestampMixin`.
- `src/database/engine.py`: `DATABASE_URL` resolution, Psycopg 3 dialect normalization, and `create_db_engine()`.
- `src/database/session.py`: Lazily initialized engine/sessionmaker (`get_engine()`, `get_session_factory()`), `session_scope()`, and `get_db_session()`.
- `src/database/checkpoint.py`: `PostgresSaver` integration (`open_checkpointer()`, `setup_checkpointer()`) with strict Msgpack deserialization.
- `src/database/models/`: Seven SQLAlchemy 2.x ORM models.

## 2. Neon Setup & Connection Strategy

- **Project / Database**: Neon PostgreSQL (`neondb`, SSL enforced via `sslmode=require&channel_binding=require`).
- **Single Connection Variable (`DATABASE_URL`)**: Used for SQLAlchemy sessions, Alembic migrations (`NullPool`), and LangGraph checkpointing (`autocommit=True`, `prepare_threshold=0`, `row_factory=dict_row` for Neon pooler compatibility).

## 3. Environment Variables

```dotenv
DATABASE_URL=
```

## 4. `pgvector` Activation

`pgvector` is enabled via:

```sql
CREATE EXTENSION IF NOT EXISTS vector;
```

The initial Alembic migration executes `CREATE EXTENSION IF NOT EXISTS vector` automatically.

### Vector Dimensionality & Indexing Decision

- `library_chunks.embedding` uses an unconstrained `vector` column (`pgvector.sqlalchemy.Vector()`) because the multilingual (English/French) embedding model has not yet been finalized.
- No dimension-specific HNSW index is created in Phase 2 (`pgvector` requires a fixed dimension or cast expression for HNSW indexes). The HNSW index will be added in the Knowledge Base phase once the embedding dimension is selected.

## 5. Application Schema (10 Tables)

| Table | Purpose | Key Constraints & Relationships |
|---|---|---|
| `runs` | Tender processing runs | PK `id` (UUID); checks on `status`, `language` (`en`/`fr`), `total_cost_usd >= 0`; cascade deletes child rows |
| `run_steps` | Agent execution audit & costs | FK `run_id -> runs.id` (`CASCADE`); unique `(run_id, idempotency_key)`; JSONB `input_data`/`output_data` |
| `requirements` | Extracted Must/Should items | FK `run_id -> runs.id` (`CASCADE`); unique `(run_id, requirement_id)`; checks on `priority` & `status` |
| `drafts` | Versioned proposal sections | FK `run_id -> runs.id` (`CASCADE`); unique `(run_id, section, version)`; checks on `language` & `status` |
| `approvals` | Human approval checkpoints | FK `run_id -> runs.id` (`CASCADE`); unique `(run_id, checkpoint_type)` |
| `library_documents` | Tenders, proposals, case studies & benchmarks | Unique `storage_key`, `content_hash`; checks on `document_type`, `data_classification`, `approval_status`, `ingestion_status`; versioning & `associated_tender_id` |
| `library_chunks` | Chunks & pgvector embeddings | FK `document_id -> library_documents.id` (`CASCADE`); unique `(document_id, chunk_index)`; `content_hash`, `embedding_model`, `embedding_dimensions`, `embedding_fingerprint`, `vector` `embedding` |
| `rate_cards` | Versioned USD hourly rate cards | Checks on `version >= 1` & `status`; JSONB `entries` |
| `estimation_templates` | Versioned `Modules × Roles × Hours` templates | Checks on `version >= 1` & `contingency_pct`; JSONB `items` |
| `proposal_templates` | Versioned fixed-section proposal templates | Check on `version >= 1`; JSONB `sections` |

Deleting a `Run` cascades only to run-owned tables (`run_steps`, `requirements`, `drafts`, `approvals`) and never affects `library_documents` or `library_chunks`.

## 6. Migration Commands

```bash
# Apply all migrations
uv run alembic upgrade head

# Inspect current revision
uv run alembic current

# View migration history
uv run alembic history

# Autogenerate a new migration after model changes (always inspect before applying)
uv run alembic revision --autogenerate -m "describe change"
```

## 7. LangGraph Checkpoint Configuration

LangGraph's `PostgresSaver` manages its own internal tables (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations`). `alembic/env.py` explicitly excludes these tables via `include_object` so Alembic and LangGraph migration histories remain independent.

- `setup_checkpointer()` initializes LangGraph's tables idempotently.
- `JsonPlusSerializer(allowed_msgpack_modules=None)` enforces strict Msgpack deserialization in code so only safe Msgpack types can be deserialized.
- Large binary files (PDFs, `.docx`) must **never** be stored in graph checkpoint state; store S3 object keys and database UUIDs instead.

## 8. Testing & Backup Considerations

- **Unit tests**: `uv run pytest tests/unit`
- **Database integration tests**: `uv run pytest tests/integration/test_database_connection.py tests/integration/test_database_schema.py tests/integration/test_pgvector.py tests/integration/test_checkpoint_persistence.py`
- **Backups**: Rely on Neon's automated point-in-time recovery (PITR) and branch snapshots before destructive schema changes. Never run `alembic downgrade` against production data without an explicit backup/branch snapshot.

## 9. Known Limitations

- HNSW vector indexing on `library_chunks.embedding` is deferred until the multilingual embedding model dimension is finalized.
