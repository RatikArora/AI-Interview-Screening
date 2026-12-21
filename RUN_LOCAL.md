# Run locally (macOS, no Docker)

## One-time setup

```bash
brew install uv postgresql@16 redis livekit
cp .env.example .env    # then set the values below
make setup              # uv sync --all-extras (uv fetches Python 3.14)
cd frontend && npm install && cd ..

# Postgres on :5434 with its data outside the repo
export LC_ALL=en_US.UTF-8
PG=/opt/homebrew/opt/postgresql@16/bin
$PG/initdb -D ~/.local/share/ai-screening/pg -U postgres --auth=trust
$PG/pg_ctl -D ~/.local/share/ai-screening/pg -o "-p 5434" -l ~/.local/share/ai-screening/pg.log start
$PG/psql -h localhost -p 5434 -U postgres \
  -c "CREATE ROLE screening LOGIN PASSWORD 'screening' CREATEDB;" \
  -c "CREATE DATABASE screening OWNER screening;" \
  -c "CREATE ROLE anon NOLOGIN; CREATE ROLE authenticated NOLOGIN;"
make migrate
```

The `anon` / `authenticated` roles exist on Supabase; migration `b3f21c9a5d4e`
revokes from them, so a plain local Postgres needs them created first.

`.env` values for local:

```
CANDIDATE_APP_URL=http://localhost:5173
RECRUITER_APP_URL=http://localhost:5173
LIVEKIT_URL=ws://localhost:7880
LIVEKIT_API_KEY=devkey
LIVEKIT_API_SECRET=secret
ANTHROPIC_API_KEY=...   # required
OPENAI_API_KEY=...      # required
```

## Start (one terminal tab each, from the repo root)

```bash
# 1. Postgres :5434 + Redis :6380
export LC_ALL=en_US.UTF-8
/opt/homebrew/opt/postgresql@16/bin/pg_ctl -D ~/.local/share/ai-screening/pg -o "-p 5434" -l ~/.local/share/ai-screening/pg.log start
/opt/homebrew/opt/redis/bin/redis-server --port 6380 --dir ~/.local/share/ai-screening --appendonly yes --daemonize yes

# 2. LiveKit
livekit-server --dev --bind 127.0.0.1

# 3. API        http://localhost:8000/docs
make api

# 4. Celery worker, and the scheduler that closes out stalled interviews
make worker
make beat

# 5. Voice agent
make agent

# 6. Frontend   http://localhost:5173
cd frontend && npm run dev
```

## Sign in as recruiter (local only)

The app only supports Google OAuth. Either configure `GOOGLE_CLIENT_ID` /
`GOOGLE_CLIENT_SECRET` (redirect URI `http://localhost:8000/api/v1/auth/google/callback`;
set `ALLOW_ANY_GOOGLE_ACCOUNT=true` to let personal Gmail accounts in locally),
or, on a local database only, mint a session with `screening.core.security.issue_session`
for a recruiter row and set it as the `screening_session` cookie on
http://localhost:5173. That helper is deliberately not part of the repo.

## Stop

```bash
/opt/homebrew/opt/postgresql@16/bin/pg_ctl -D ~/.local/share/ai-screening/pg stop
/opt/homebrew/opt/redis/bin/redis-cli -p 6380 shutdown
```

## Tests

```bash
make test   # pytest -m "not live"
```

## Known local limitations

- Recording (LiveKit egress) does not run with `livekit-server --dev`. The interview still works.
- After editing `.env`, restart the API, worker and agent (settings are cached).
- `ALLOWED_EMAIL_DOMAIN` only affects real Google login.
