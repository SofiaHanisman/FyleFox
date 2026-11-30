# Backend (FastAPI)

## Run

```powershell
cd backend
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env   # first time only; edit as needed
uvicorn app.main:app --reload
```

- API docs: http://localhost:8000/docs
- Health: `GET /health`
- Example: `GET /api/items`, `GET /api/items/{id}`, `POST /api/items`

## Database

The schema lives in `db/schema.sql` (PostgreSQL, re-runnable). Fill in the `DATABASE_*`
values in `.env`, then from `backend/`:

```powershell
python -m scripts.apply_schema --dry-run   # validate, then roll back
python -m scripts.apply_schema             # apply
```

## Structure

Requests flow **router → controller → service → repository**, wired with FastAPI `Depends`:

```
app/
  main.py            # app, CORS, router registration
  core/config.py     # settings loaded from .env (CORS_ORIGINS, ...)
  routers/           # HTTP routes only; delegate to controllers
  controllers/       # map HTTP <-> service, translate domain errors to status codes
  services/          # business logic, no HTTP knowledge
  repositories/      # data access (in-memory for now)
  schemas/           # Pydantic models
```

To add a feature, create one file per layer (see `items`) and register the router in `main.py`.
