# 0005 Schema from ORM metadata, no migration tool

Status: accepted

## Context
A POC with a seed-from-scratch workflow; the schema changed often during the build.

## Decision
SQLAlchemy ORM models are the schema source; `init_schema` creates the pgvector extension and
all tables idempotently. `make seed` rebuilds the data. No Alembic.

## Consequences
Simple and fast to iterate. Any change to an existing table needs a reseed; adopting Alembic is
the first step before real data would exist.
