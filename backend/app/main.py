from __future__ import annotations

"""앱 진입점 — Streamlit Cloud / FastAPI 자동 감지."""

import os
import sys

# ── Streamlit Cloud 환경 감지 → streamlit_app.py 실행 ──
_is_streamlit_cloud = os.path.exists("/mount/src") or os.environ.get("STREAMLIT_SERVER_HEADLESS")
if _is_streamlit_cloud:
    _root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    sys.path.insert(0, os.path.join(_root, "backend"))
    os.chdir(_root)

    # streamlit_app.py의 내용을 직접 실행
    _st_path = os.path.join(_root, "streamlit_app.py")
    if os.path.exists(_st_path):
        with open(_st_path, encoding="utf-8") as _f:
            exec(compile(_f.read(), _st_path, "exec"))
        raise SystemExit(0)

# ── 일반 환경: FastAPI ──
import logging
import logging.handlers
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from fastapi import Form
from fastapi.responses import RedirectResponse

from app.api.dashboard import router as dashboard_router
from app.api.marketing import router as marketing_router
from app.auth import (
    verify_password, create_token, set_auth_cookie,
    clear_auth_cookie, get_current_user,
)
from app.db.base import Base
from app.db.session import engine
from app.sync.scheduler import scheduler, setup_scheduler
from app.sync.engine import incremental_sync, full_sync, sync_all

# ── 로그 설정: 콘솔 + 파일 ──
os.makedirs("logs", exist_ok=True)

log_format = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"

# 콘솔 핸들러
console_handler = logging.StreamHandler()
console_handler.setLevel(logging.INFO)
console_handler.setFormatter(logging.Formatter(log_format))

# 파일 핸들러 (일별 로테이션, 30일 보관)
file_handler = logging.handlers.TimedRotatingFileHandler(
    filename="logs/sync.log",
    when="midnight",
    interval=1,
    backupCount=30,
    encoding="utf-8",
)
file_handler.setLevel(logging.INFO)
file_handler.setFormatter(logging.Formatter(log_format))

logging.basicConfig(
    level=logging.INFO,
    handlers=[console_handler, file_handler],
)

templates_dir = os.path.join(os.path.dirname(__file__), "templates")
templates = Jinja2Templates(directory=templates_dir)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: 테이블 생성 + 초기 Transform + 스케줄러 시작
    Base.metadata.create_all(bind=engine)

    # 기존 데이터가 있으면 Mart 갱신 (서버 재시작 시)
    try:
        from app.services.transform import run_full_transform
        result = run_full_transform()
        logging.getLogger(__name__).info("Startup Transform: %s", result)
    except Exception as e:
        logging.getLogger(__name__).warning("Startup Transform skipped: %s", e)

    setup_scheduler()
    scheduler.start()
    logging.getLogger(__name__).info(
        "Scheduler started — Deals: 10min, Others: 1hour"
    )
    yield
    # Shutdown
    scheduler.shutdown()


app = FastAPI(title="HubSpot Dashboard API", lifespan=lifespan)


# ── 인증 미들웨어 — /api/ 경로 보호 ──
from starlette.middleware.base import BaseHTTPMiddleware
from fastapi.responses import JSONResponse


class AuthMiddleware(BaseHTTPMiddleware):
    OPEN_PATHS = {"/login", "/auth/login", "/auth/logout"}

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        # 인증 불필요 경로
        if path in self.OPEN_PATHS or path.startswith("/static"):
            return await call_next(request)
        # API 및 대시보드 보호
        if path == "/" or path.startswith("/api/"):
            user = get_current_user(request)
            if not user:
                if path.startswith("/api/"):
                    return JSONResponse({"error": "Unauthorized"}, status_code=401)
                return RedirectResponse("/login", status_code=302)
        return await call_next(request)


app.add_middleware(AuthMiddleware)

# API 라우터 등록
app.include_router(dashboard_router)
app.include_router(marketing_router)


# ── 인증 라우트 ──────────────────────────────────────────────────

@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    """로그인 페이지."""
    user = get_current_user(request)
    if user:
        return RedirectResponse("/", status_code=302)
    return templates.TemplateResponse("login.html", {"request": request})


@app.post("/auth/login")
async def login(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
):
    """로그인 처리."""
    user = verify_password(username, password)
    if not user:
        return templates.TemplateResponse(
            "login.html",
            {"request": request, "error": True},
            status_code=401,
        )
    token = create_token(user)
    response = RedirectResponse("/", status_code=302)
    set_auth_cookie(response, token)
    return response


@app.get("/auth/logout")
async def logout():
    """로그아웃."""
    response = RedirectResponse("/login", status_code=302)
    clear_auth_cookie(response)
    return response


@app.get("/auth/me")
async def auth_me(request: Request):
    """현재 로그인 사용자 정보."""
    user = get_current_user(request)
    if not user:
        return {"authenticated": False}
    return {"authenticated": True, **user}


# ── 대시보드 페이지 (인증 필수) ──────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def dashboard_page(request: Request):
    """메인 대시보드 — 로그인 필수."""
    user = get_current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=302)
    return templates.TemplateResponse("dashboard.html", {"request": request, "user": user})


# ── 동기화 API ───────────────────────────────────────────────────

@app.get("/api/sync/status")
def get_sync_status():
    """모든 객체의 동기화 상태 조회."""
    from app.db.session import SessionLocal
    from app.models.sync_metadata import SyncMetadata

    db = SessionLocal()
    try:
        rows = db.query(SyncMetadata).all()
        return [
            {
                "object_type": r.object_type,
                "last_successful_sync_at": r.last_successful_sync_at,
                "status": r.status,
                "last_sync_count": r.last_sync_count,
                "last_error": r.last_error,
            }
            for r in rows
        ]
    finally:
        db.close()


@app.post("/api/sync/{object_type}")
async def trigger_sync(object_type: str, force: bool = False):
    """수동 동기화 트리거 (Admin용 Force Sync)."""
    if force:
        result = await full_sync(object_type)
    else:
        result = await incremental_sync(object_type)
    return result


@app.post("/api/sync/all")
async def trigger_sync_all():
    """전체 객체 동기화 트리거."""
    results = await sync_all()
    return results


@app.post("/api/backup")
def trigger_backup():
    """수동 DB 백업."""
    from app.backup import run_backup
    run_backup()
    return {"status": "ok"}


@app.get("/api/backup/list")
def list_backups():
    """백업 파일 목록."""
    from pathlib import Path
    backup_dir = Path("data/backups")
    if not backup_dir.exists():
        return {"backups": []}
    files = sorted(backup_dir.glob("hubspot_*.db"), key=lambda f: f.stat().st_mtime, reverse=True)
    return {
        "backups": [
            {
                "name": f.name,
                "size_mb": round(f.stat().st_size / (1024 * 1024), 1),
                "created": datetime.fromtimestamp(f.stat().st_mtime).isoformat(),
            }
            for f in files
        ]
    }
