import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from starlette.middleware.sessions import SessionMiddleware

from api.modules.data import init_db
from api.modules.limiter import limiter
from api.routes.admin import router as admin_router
from api.routes.auth import router as auth_router
from api.routes.pages import router as pages_router
from api.routes.queue import router as queue_router
from api.routes.tracks import router as tracks_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    yield


app = FastAPI(
    title="Bouncer",
    description=(
        "Filtered music queue proxy for Spotify.\n\n"
        "Guest endpoints live under `/api/q/{code}/`. "
        "Host endpoints under `/api/queue/` require an active session cookie."
    ),
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_tags=[
        {"name": "tracks", "description": "Guest-facing song search and requests."},
        {"name": "queue", "description": "Host controls — session-protected."},
        {"name": "auth", "description": "Spotify OAuth flow."},
    ],
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

app.add_middleware(
    SessionMiddleware,
    secret_key=os.environ.get("SECRET_KEY", "change-me-in-production"),
    https_only=os.environ.get("ENV", "development") == "production",
)


@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception):
    return JSONResponse({"error": str(exc)}, status_code=500)


@app.get("/docs", include_in_schema=False)
async def custom_docs():
    return HTMLResponse("""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Bouncer API</title>
  <style>
    *, *::before, *::after { box-sizing: border-box; }
    body { margin: 0; padding: 0; background: #0a0a0a; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; }

    /* Redoc overrides */
    .redoc-wrap { background: #0a0a0a !important; }
    [data-section-id] { background: #0a0a0a !important; }
    .api-info h1 { color: #f9fafb !important; }
    .api-info p { color: #9ca3af !important; }
    label[for] { color: #9ca3af !important; }

    /* search */
    .search-input input { background: #141414 !important; border-color: #262626 !important; color: #f9fafb !important; }

    /* menu */
    .menu-content { background: #0d0d0d !important; border-right: 1px solid #1a1a1a !important; }
    .scrollbar-width { scrollbar-color: #262626 transparent; }

    /* operation blocks */
    .http-verb { font-weight: 700 !important; }
    td, th { color: #9ca3af !important; }

    /* code panels */
    pre, code { font-family: ui-monospace, 'Cascadia Code', 'SF Mono', monospace !important; }
    .react-tabs__tab--selected { border-color: #8B5CF6 !important; color: #8B5CF6 !important; }

    /* misc */
    a { color: #8B5CF6 !important; }
    a:hover { color: #a78bfa !important; }
    ::-webkit-scrollbar { width: 4px; height: 4px; }
    ::-webkit-scrollbar-thumb { background: #262626; border-radius: 2px; }
    ::-webkit-scrollbar-track { background: transparent; }
  </style>
</head>
<body>
  <div id="redoc-container"></div>
  <script src="https://cdn.jsdelivr.net/npm/redoc@latest/bundles/redoc.standalone.js"></script>
  <script>
    Redoc.init('/openapi.json', {
      hideDownloadButton: false,
      expandResponses: '200',
      pathInMiddlePanel: false,
      theme: {
        colors: {
          primary:  { main: '#8B5CF6' },
          success:  { main: '#22c55e' },
          warning:  { main: '#f59e0b' },
          error:    { main: '#ef4444' },
          text:     { primary: '#f9fafb', secondary: '#9ca3af' },
          border:   { dark: '#262626',  light: '#1a1a1a' },
          http: {
            get:     '#22c55e',
            post:    '#8B5CF6',
            put:     '#f59e0b',
            delete:  '#ef4444',
            patch:   '#3b82f6',
            head:    '#9ca3af',
            options: '#9ca3af'
          },
          responses: {
            success:  { color: '#22c55e', backgroundColor: 'rgba(34,197,94,0.08)'  },
            error:    { color: '#ef4444', backgroundColor: 'rgba(239,68,68,0.08)'  },
            info:     { color: '#8B5CF6', backgroundColor: 'rgba(139,92,246,0.08)' },
            redirect: { color: '#f59e0b', backgroundColor: 'rgba(245,158,11,0.08)' }
          }
        },
        schema: {
          linesColor:       '#262626',
          typeNameColor:    '#8B5CF6',
          typeTitleColor:   '#f9fafb',
          requireLabelColor:'#ef4444',
          nestedBackground: '#141414'
        },
        typography: {
          fontSize:   '14px',
          lineHeight: '1.6',
          fontFamily: "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif",
          headings: {
            fontFamily: "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif",
            fontWeight: '700'
          },
          code: {
            fontSize:        '13px',
            fontFamily:      "ui-monospace, 'Cascadia Code', 'SF Mono', monospace",
            color:           '#a78bfa',
            backgroundColor: '#141414'
          },
          links: { color: '#8B5CF6', hover: '#a78bfa', visited: '#7c3aed' }
        },
        menu: {
          width:           '260px',
          backgroundColor: '#0d0d0d',
          textColor:       '#9ca3af',
          arrow:           { color: '#9ca3af' }
        },
        rightPanel: {
          backgroundColor: '#141414',
          textColor:       '#f9fafb'
        },
        codeSample: { backgroundColor: '#0a0a0a' }
      }
    }, document.getElementById('redoc-container'))
  </script>
</body>
</html>""")


app.mount(
    "/static",
    StaticFiles(directory=Path(__file__).resolve().parent.parent / "static"),
    name="static",
)

app.include_router(auth_router)
app.include_router(admin_router, include_in_schema=False)
app.include_router(pages_router)
app.include_router(queue_router)
app.include_router(tracks_router)
