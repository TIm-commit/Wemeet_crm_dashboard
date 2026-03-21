from __future__ import annotations

import os

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.config import settings

# SQLite DB 파일이 저장될 디렉토리 자동 생성
db_url = settings.database_url
if db_url.startswith("sqlite:///"):
    db_path = db_url.replace("sqlite:///", "")
    os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)

engine = create_engine(
    db_url,
    connect_args={
        "check_same_thread": False,
        "timeout": 30,  # lock 대기 30초
    },
    pool_size=1,          # 단일 커넥션 풀 (lock 방지)
    max_overflow=0,
    pool_pre_ping=True,
)


# SQLite WAL 모드 + busy timeout + 외래키 활성화
@event.listens_for(engine, "connect")
def _set_sqlite_pragma(dbapi_conn, connection_record):
    cursor = dbapi_conn.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=30000")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


SessionLocal = sessionmaker(bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
