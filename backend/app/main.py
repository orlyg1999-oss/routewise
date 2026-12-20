import os

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from .api import auth, manager, surveyor
from .db import ROOT, init_db

app = FastAPI(title="RouteWise")
init_db()
app.include_router(auth.router)
app.include_router(manager.router)
app.include_router(surveyor.router)


@app.get("/health", include_in_schema=False)
def health():
    return {"ok": True}


# Local development: the backend also serves the screens, so one command runs everything.
# On Railway the frontend is its own service (frontend/Caddyfile) and this folder is absent.
FRONTEND_DIR = os.path.join(ROOT, "frontend")
if os.path.isdir(FRONTEND_DIR):
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/static/login.html")
