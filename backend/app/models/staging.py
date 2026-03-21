from __future__ import annotations

"""Staging Layer - raw 데이터를 정제/변환한 비즈니스 테이블.

변환 내용:
- enum 코드 → 한글 라벨 (owner, stage, product, lead source)
- 날짜 → year_month, year, week_number 추출
- archived 레코드 필터 (is_archived=False만)
- 중복 제거 (hs_object_id PK)
"""

from datetime import datetime

from sqlalchemy import BigInteger, String, Numeric, DateTime, Boolean, Integer, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class StgContact(Base):
    """Staging Layer - Contacts 정제 테이블."""

    __tablename__ = "stg_contacts"

    hs_object_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)

    firstname: Mapped[str | None] = mapped_column(String(200))
    lastname: Mapped[str | None] = mapped_column(String(200))
    full_name: Mapped[str | None] = mapped_column(String(400))
    email: Mapped[str | None] = mapped_column(String(300))
    phone: Mapped[str | None] = mapped_column(String(50))
    company: Mapped[str | None] = mapped_column(String(300))
    jobtitle: Mapped[str | None] = mapped_column(String(300))

    # 라벨 매핑
    owner_id: Mapped[str | None] = mapped_column(String(50))
    owner_name: Mapped[str | None] = mapped_column(String(100))
    lifecyclestage: Mapped[str | None] = mapped_column(String(100))
    lead_status: Mapped[str | None] = mapped_column(String(50))

    # 채널/소스
    original_source: Mapped[str | None] = mapped_column(String(100))
    original_source_label: Mapped[str | None] = mapped_column(String(100))
    latest_source: Mapped[str | None] = mapped_column(String(100))
    latest_source_label: Mapped[str | None] = mapped_column(String(100))
    latest_source_detail: Mapped[str | None] = mapped_column(String(500))

    num_conversion_events: Mapped[int | None] = mapped_column(Integer)
    recent_conversion: Mapped[str | None] = mapped_column(String(500))

    # 날짜 분해
    createdate: Mapped[datetime | None] = mapped_column(DateTime)
    create_date_str: Mapped[str | None] = mapped_column(String(10), index=True, comment="YYYY-MM-DD")
    create_year_month: Mapped[str | None] = mapped_column(String(7))
    create_year: Mapped[int | None] = mapped_column(Integer)
    create_week: Mapped[int | None] = mapped_column(Integer)
    create_year_week: Mapped[str | None] = mapped_column(String(8), comment="YYYY-Wnn")

    hs_lastmodifieddate: Mapped[datetime | None] = mapped_column(DateTime)
    transformed_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class StgEngagement(Base):
    """Staging Layer - Meetings + Calls 통합 활동 테이블."""

    __tablename__ = "stg_engagements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    hs_object_id: Mapped[int] = mapped_column(BigInteger, index=True)

    engagement_type: Mapped[str] = mapped_column(String(20), comment="meeting|call")
    title: Mapped[str | None] = mapped_column(String(500))
    outcome: Mapped[str | None] = mapped_column(String(100))
    owner_id: Mapped[str | None] = mapped_column(String(50))
    owner_name: Mapped[str | None] = mapped_column(String(100))

    activity_date: Mapped[datetime | None] = mapped_column(DateTime)
    activity_date_str: Mapped[str | None] = mapped_column(String(10), index=True)
    activity_year_month: Mapped[str | None] = mapped_column(String(7))
    activity_year: Mapped[int | None] = mapped_column(Integer)
    activity_week: Mapped[int | None] = mapped_column(Integer)
    activity_year_week: Mapped[str | None] = mapped_column(String(8))

    duration_ms: Mapped[int | None] = mapped_column(BigInteger, comment="calls only")

    transformed_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class StgDeal(Base):
    __tablename__ = "stg_deals"

    hs_object_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)

    # 기본 정보
    dealname: Mapped[str | None] = mapped_column(String(500))
    amount: Mapped[float | None] = mapped_column(Numeric(15, 2))
    deal_currency_code: Mapped[str | None] = mapped_column(String(10))

    # 라벨 매핑된 컬럼
    owner_id: Mapped[str | None] = mapped_column(String(50))
    owner_name: Mapped[str | None] = mapped_column(String(100))
    dealstage_code: Mapped[str | None] = mapped_column(String(100))
    dealstage_label: Mapped[str | None] = mapped_column(String(100))
    stage_order: Mapped[int | None] = mapped_column(Integer)
    pipeline_code: Mapped[str | None] = mapped_column(String(100))
    pipeline_label: Mapped[str | None] = mapped_column(String(100))
    product_type_code: Mapped[str | None] = mapped_column(String(100))
    product_type_label: Mapped[str | None] = mapped_column(String(100))
    lead_source_code: Mapped[str | None] = mapped_column(String(100))
    lead_source_label: Mapped[str | None] = mapped_column(String(100))

    # 상태 플래그
    is_closed: Mapped[bool | None] = mapped_column(Boolean)
    is_closed_won: Mapped[bool | None] = mapped_column(Boolean)
    deal_probability: Mapped[float | None] = mapped_column(Numeric(5, 2))
    projected_amount: Mapped[float | None] = mapped_column(Numeric(15, 2))
    acv: Mapped[float | None] = mapped_column(Numeric(15, 2))
    arr: Mapped[float | None] = mapped_column(Numeric(15, 2))
    mrr: Mapped[float | None] = mapped_column(Numeric(15, 2))
    tcv: Mapped[float | None] = mapped_column(Numeric(15, 2))

    # 정규화된 날짜
    closedate: Mapped[datetime | None] = mapped_column(DateTime)
    close_year: Mapped[int | None] = mapped_column(Integer)
    close_month: Mapped[int | None] = mapped_column(Integer)
    close_year_month: Mapped[str | None] = mapped_column(
        String(7), index=True, comment="YYYY-MM"
    )

    createdate: Mapped[datetime | None] = mapped_column(DateTime)
    create_year: Mapped[int | None] = mapped_column(Integer)
    create_month: Mapped[int | None] = mapped_column(Integer)
    create_year_month: Mapped[str | None] = mapped_column(String(7))
    create_week: Mapped[int | None] = mapped_column(
        Integer, comment="ISO week number"
    )

    # 동기화 추적
    hs_lastmodifieddate: Mapped[datetime | None] = mapped_column(DateTime)
    transformed_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
