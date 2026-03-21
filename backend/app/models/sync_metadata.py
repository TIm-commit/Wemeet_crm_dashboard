from __future__ import annotations

from datetime import datetime

from sqlalchemy import String, DateTime, Integer, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class SyncMetadata(Base):
    """각 HubSpot 객체 유형별 동기화 커서를 관리하는 테이블.

    PRD 4.6: sync_metadata 테이블에 각 객체별 last_successful_sync_at 기록.
    다음 실행 시 해당 기록을 호출하여 API의 filters 파라미터에 적용.
    """

    __tablename__ = "sync_metadata"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # 동기화 대상 객체 유형: deals, contacts, companies, meetings, calls
    object_type: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)

    # 마지막 성공한 동기화 시점 (hs_lastmodifieddate 커서)
    last_successful_sync_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # 동기화 상태: idle, running, failed
    status: Mapped[str] = mapped_column(String(20), default="idle")

    # 마지막 동기화에서 처리된 레코드 수
    last_sync_count: Mapped[int] = mapped_column(Integer, default=0)

    # 실패 시 에러 메시지
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    # 레코드 관리 타임스탬프
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
