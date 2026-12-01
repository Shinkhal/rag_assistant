from fastapi import FastAPI, Depends, Request
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.orm import Session
from backend.database import get_db
from backend.auth import admin_required
from backend.api import auth, documents, conversations
from web.routes import admin as web_admin, auth as web_auth, chat as web_chat
from web.routes import home as web_home, library as web_library
from web.security import SignInRequired, sign_in_required_handler
from web.templating import STATIC_DIR

app = FastAPI(title="Conversational Document Intelligence Assistant", version="2.1.0")
app.include_router(auth.router)
app.include_router(documents.router)
app.include_router(conversations.router)

# Server-rendered workspace (Jinja templates, no JS build step). Runs in the
# same process as the JSON API so pages do not pay for a second HTTP hop.
app.include_router(web_home.router)
app.include_router(web_auth.router)
app.include_router(web_chat.router)
app.include_router(web_library.router)
app.include_router(web_admin.router)
app.add_exception_handler(SignInRequired, sign_in_required_handler)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
    if request.url.scheme == "https":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    if not request.url.path.startswith(("/docs", "/redoc", "/openapi.json", "/static")):
        response.headers["Cache-Control"] = "no-store"
    return response

@app.get("/health")
def health(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"status": "healthy", "database": "connected"}

@app.get("/system/status", dependencies=[Depends(admin_required)])
def system_status(db: Session = Depends(get_db)):
    return health(db)
