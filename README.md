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

## Auth

JWT access tokens, delivered in an **httpOnly, Secure, SameSite=Lax cookie** (never in the
response body), so frontend JavaScript cannot read the token. Set `JWT_SECRET` in `.env`.

| Method | Path                 | Body                                             | Result                           |
| ------ | -------------------- | ------------------------------------------------ | -------------------------------- |
| POST   | `/api/auth/register` | `full_name`, `email`, `password`, `account_type`; optional `phone`, location, and landlord business/portfolio fields | 201 + user, sets cookie; 409 if email taken |
| POST   | `/api/auth/login`    | `email`, `password`                              | 200 + user, sets cookie; 401     |
| POST   | `/api/auth/logout`   | –                                                | 204, clears cookie               |
| GET    | `/api/auth/me`       | –                                                | 200 + user; 401 if not logged in |

Protect any route with `user: User = Depends(get_current_user)` from
`app.controllers.auth_controller`. Passwords are hashed with Argon2.

## Database

The schema lives in `db/schema.sql` (PostgreSQL, re-runnable). Fill in the `DATABASE_*`
values in `.env`, then from `backend/`:

```powershell
python -m scripts.apply_schema --dry-run   # validate, then roll back
python -m scripts.apply_schema             # apply
```

Apply `db/migrations/001_add_registration_profile_fields.sql` separately to add the
nullable registration profile columns to an existing database. Keep `db/schema.sql`
as the original baseline schema.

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
