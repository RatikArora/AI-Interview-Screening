"""close the Supabase Data API's access to application tables

Supabase fronts every table in `public` with PostgREST, reachable over HTTPS
with the project's publishable key, and its defaults grant `anon` and
`authenticated` full DML on each table as it is created. Alembic knows nothing
about that, so every table this project has ever added arrived readable,
writable and truncatable by anyone holding a key that is designed to be public
— candidates, transcripts, reports and the audit log included.

Nothing here uses PostgREST. The application talks to Postgres directly over
asyncpg, and the frontend has no Supabase client at all, so the whole surface
can be closed rather than narrowed with policies.

The default-privilege revocations are the half that keeps this fixed: without
them the next migration's tables are granted to `anon` again on creation, and
the hole reopens silently.

Enabling RLS on top is belt and braces, for the case where a grant is restored
by some future dashboard change. The application role (`postgres`) has
BYPASSRLS, so deny-all policies cost it nothing — verified before writing this,
not assumed.

Revision ID: b3f21c9a5d4e
Revises: 07d1d5c7e0be
Create Date: 2026-09-16 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "b3f21c9a5d4e"
down_revision: str | None = "07d1d5c7e0be"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Looped rather than listed. A security migration that names tables one by one
# is a security migration that misses the table somebody added last week.
_ENABLE_RLS = """
DO $$
DECLARE target text;
BEGIN
    FOR target IN
        SELECT c.relname
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind = 'r'
    LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', target);
    END LOOP;
END $$;
"""

_DISABLE_RLS = """
DO $$
DECLARE target text;
BEGIN
    FOR target IN
        SELECT c.relname
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind = 'r'
    LOOP
        EXECUTE format('ALTER TABLE public.%I DISABLE ROW LEVEL SECURITY', target);
    END LOOP;
END $$;
"""


def upgrade() -> None:
    for role in ("anon", "authenticated"):
        op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {role}")
        op.execute(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {role}")
        op.execute(f"REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM {role}")
        op.execute(f"REVOKE USAGE ON SCHEMA public FROM {role}")
        op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM {role}")
        op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM {role}")
        op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON FUNCTIONS FROM {role}")

    op.execute(_ENABLE_RLS)


def downgrade() -> None:
    """Restores the exposure this revision exists to remove.

    Provided for completeness only. Running it puts candidate data back on the
    public internet.
    """
    op.execute(_DISABLE_RLS)
    for role in ("anon", "authenticated"):
        op.execute(f"GRANT USAGE ON SCHEMA public TO {role}")
        op.execute(f"GRANT ALL ON ALL TABLES IN SCHEMA public TO {role}")
        op.execute(f"GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO {role}")
