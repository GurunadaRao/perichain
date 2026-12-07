# PeriChain backend

FastAPI, PostgreSQL (row-level security) and Redis. These steps set up a local copy.

You need Python 3.11 or newer and Docker. Run everything from the project folder.
Commands are for PowerShell.

## 1. Install

```powershell
python -m venv .venv
```

```powershell
.venv\Scripts\Activate.ps1
```

```powershell
pip install -r requirements-dev.txt
```

```powershell
pip install -e . --no-deps
```

On macOS or Linux, activate with `source .venv/bin/activate`.

## 2. Settings

```powershell
Copy-Item .env.example .env
```

The defaults match `docker-compose.yml`, so nothing needs editing for local use.
`APP_ENV` is required. With `APP_ENV=local` no SMS is sent: the response that requests a
code returns it as `dev_code`.

## 3. Database

```powershell
docker compose up -d --wait postgres redis
```

```powershell
alembic upgrade head
```

Run `alembic upgrade head` again after pulling new code.

Migration `0003` makes phone numbers unique. It fails on an older database where two users
share a number; change the duplicates first.

## 4. Create the platform admin

Change the email, name and phone number to yours. You are asked for a password.

```powershell
python -m perichain.cli create-admin --email admin@example.com --name "Platform Admin" --phone +919876543210
```

## 5. Run

```powershell
uvicorn perichain.api.main:create_app --factory --reload
```

The API is at http://localhost:8000, with interactive docs at http://localhost:8000/docs.

To run the API in Docker instead (this also applies migrations):

```powershell
docker compose --profile app up --build
```

## Tests

Start Postgres and Redis first. Without them the database tests are skipped, not failed.

```powershell
python -m pytest
```

`bash scripts/verify.sh` runs lint, types and tests together.

## Staging and production

`APP_ENV=staging` or `production` refuses to start without real values. Set at least
`SECRET_KEY`, `OTP_HMAC_KEY` (different from `SECRET_KEY`, both 32 characters or more),
`ALLOWED_HOSTS`, `METRICS_TOKEN` and the three `TWILIO_*` values. The comments in
`.env.example` explain them. The Docker Compose setup above is for development only.

## More

- Contract lifecycle: `docs/designs/contract-lifecycle.md`
- Backend plan: `docs/designs/paper-backend-plan.md`
