from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Integer, String, Numeric, DateTime, Boolean, JSON, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class RawDeal(Base):
    """Raw Layer - HubSpot Deals 원본 데이터.

    hs_object_id를 PK로 사용하여 Upsert 처리 (PRD 4.3).
    raw_properties에 API 응답 전체를 JSONB로 보존.
    """

    __tablename__ = "raw_deals"

    hs_object_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    raw_properties: Mapped[dict] = mapped_column(JSON, nullable=False)

    # 주요 컬럼 추출 (쿼리 성능용)
    dealname: Mapped[str | None] = mapped_column(String(500))
    dealstage: Mapped[str | None] = mapped_column(String(100))
    pipeline: Mapped[str | None] = mapped_column(String(100))
    amount: Mapped[float | None] = mapped_column(Numeric(15, 2))
    closedate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    createdate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hubspot_owner_id: Mapped[str | None] = mapped_column(String(50))
    deal_currency_code: Mapped[str | None] = mapped_column(String(10))
    hs_is_closed: Mapped[bool | None] = mapped_column(Boolean)
    hs_is_closed_won: Mapped[bool | None] = mapped_column(Boolean)
    hs_deal_stage_probability: Mapped[float | None] = mapped_column(Numeric(5, 2))
    hs_projected_amount: Mapped[float | None] = mapped_column(Numeric(15, 2))
    hs_acv: Mapped[float | None] = mapped_column(Numeric(15, 2))
    hs_arr: Mapped[float | None] = mapped_column(Numeric(15, 2))
    hs_mrr: Mapped[float | None] = mapped_column(Numeric(15, 2))
    hs_tcv: Mapped[float | None] = mapped_column(Numeric(15, 2))

    # 커스텀 프로퍼티
    panmae_jepum_yuhyeong: Mapped[str | None] = mapped_column(
        String(100), comment="판매 제품 유형"
    )
    gwansim_seobiseujepum: Mapped[str | None] = mapped_column(
        String(100), comment="관심 서비스/제품"
    )
    lideu_chulcheoyuib_gyeonglo: Mapped[str | None] = mapped_column(
        String(100), comment="리드 출처(유입 경로)"
    )
    baesong_yuhyeong: Mapped[str | None] = mapped_column(
        String(50), comment="배송 유형"
    )
    baesong_sangpum: Mapped[str | None] = mapped_column(
        String(50), comment="배송 상품"
    )

    # 동기화 추적
    hs_lastmodifieddate: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True
    )
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False)
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class RawContact(Base):
    """Raw Layer - HubSpot Contacts 원본 데이터."""

    __tablename__ = "raw_contacts"

    hs_object_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    raw_properties: Mapped[dict] = mapped_column(JSON, nullable=False)

    firstname: Mapped[str | None] = mapped_column(String(200))
    lastname: Mapped[str | None] = mapped_column(String(200))
    email: Mapped[str | None] = mapped_column(String(300))
    phone: Mapped[str | None] = mapped_column(String(50))
    company: Mapped[str | None] = mapped_column(String(300))
    jobtitle: Mapped[str | None] = mapped_column(String(300))
    lifecyclestage: Mapped[str | None] = mapped_column(String(100))
    hs_lead_status: Mapped[str | None] = mapped_column(String(50))
    hubspot_owner_id: Mapped[str | None] = mapped_column(String(50))
    hs_analytics_source: Mapped[str | None] = mapped_column(String(100))
    hs_latest_source: Mapped[str | None] = mapped_column(String(100))
    hs_latest_source_data_1: Mapped[str | None] = mapped_column(String(500))
    num_conversion_events: Mapped[int | None] = mapped_column(BigInteger)
    recent_conversion_event_name: Mapped[str | None] = mapped_column(String(500))
    createdate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    hs_lastmodifieddate: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True
    )
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False)
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class RawCompany(Base):
    """Raw Layer - HubSpot Companies 원본 데이터."""

    __tablename__ = "raw_companies"

    hs_object_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    raw_properties: Mapped[dict] = mapped_column(JSON, nullable=False)

    name: Mapped[str | None] = mapped_column(String(500))
    domain: Mapped[str | None] = mapped_column(String(300))
    industry: Mapped[str | None] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(50))
    city: Mapped[str | None] = mapped_column(String(200))
    country: Mapped[str | None] = mapped_column(String(200))
    hubspot_owner_id: Mapped[str | None] = mapped_column(String(50))
    lifecyclestage: Mapped[str | None] = mapped_column(String(100))
    company_type: Mapped[str | None] = mapped_column(
        "type", String(50), comment="회사 유형 (Prospect, Customer 등)"
    )
    numberofemployees: Mapped[int | None] = mapped_column(BigInteger)
    annualrevenue: Mapped[float | None] = mapped_column(Numeric(15, 2))
    total_revenue: Mapped[float | None] = mapped_column(Numeric(15, 2))
    num_associated_deals: Mapped[int | None] = mapped_column(BigInteger)
    hs_num_open_deals: Mapped[int | None] = mapped_column(BigInteger)
    createdate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    hs_lastmodifieddate: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True
    )
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False)
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class RawMeeting(Base):
    """Raw Layer - HubSpot Meetings (Engagement) 원본 데이터."""

    __tablename__ = "raw_meetings"

    hs_object_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    raw_properties: Mapped[dict] = mapped_column(JSON, nullable=False)

    hs_meeting_title: Mapped[str | None] = mapped_column(String(500))
    hs_meeting_outcome: Mapped[str | None] = mapped_column(String(100))
    hs_meeting_start_time: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    hs_meeting_end_time: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    hs_timestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hubspot_owner_id: Mapped[str | None] = mapped_column(String(50))

    hs_lastmodifieddate: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True
    )
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False)
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class RawCall(Base):
    """Raw Layer - HubSpot Calls (Engagement) 원본 데이터."""

    __tablename__ = "raw_calls"

    hs_object_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    raw_properties: Mapped[dict] = mapped_column(JSON, nullable=False)

    hs_call_title: Mapped[str | None] = mapped_column(String(500))
    hs_call_disposition: Mapped[str | None] = mapped_column(
        String(100), comment="통화 결과"
    )
    hs_call_duration: Mapped[int | None] = mapped_column(
        BigInteger, comment="통화 시간(ms)"
    )
    hs_timestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hubspot_owner_id: Mapped[str | None] = mapped_column(String(50))

    hs_lastmodifieddate: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True
    )
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False)
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


# 모델 → 객체 유형 매핑 (sync engine에서 사용)
class RawDealContact(Base):
    """Raw Layer - 딜카드 ↔ 연락처 연결 (HubSpot associations v4).

    동기화 때마다 전체를 새로 받아 교체한다. SQL 전환 판단 기준(딜카드와 연결된 연락처).
    """

    __tablename__ = "raw_deal_contacts"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    deal_id: Mapped[int] = mapped_column(BigInteger, index=True)
    contact_id: Mapped[int] = mapped_column(BigInteger, index=True)
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class RawDealCompany(Base):
    """Raw Layer - 딜카드 ↔ 회사 연결 (HubSpot associations v4).

    M3(회사 기준 MQL → SQL) 판단용. 딜-연락처 연결과 함께 매번 전체를 새로 받아 교체한다.
    """

    __tablename__ = "raw_deal_companies"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    deal_id: Mapped[int] = mapped_column(BigInteger, index=True)
    company_id: Mapped[int] = mapped_column(BigInteger, index=True)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    position: Mapped[int] = mapped_column(Integer, default=0)
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class RawCallContact(Base):
    """Raw Layer - 통화 ↔ 연락처 연결 (HubSpot associations v4).

    KPI D1(첫 연락 시간)·D2(MQL 연결률) 계산용. 동기화 때마다 전체를 새로 받아 교체한다.
    """

    __tablename__ = "raw_call_contacts"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    call_id: Mapped[int] = mapped_column(BigInteger, index=True)
    contact_id: Mapped[int] = mapped_column(BigInteger, index=True)
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


RAW_MODEL_MAP = {
    "deals": RawDeal,
    "contacts": RawContact,
    "companies": RawCompany,
    "meetings": RawMeeting,
    "calls": RawCall,
}


class RawDealStageHistory(Base):
    """Raw Layer - 딜 단계(dealstage) 변경 이력 (HubSpot propertiesWithHistory).

    동기화 때마다 최근 수정된 딜의 이력을 새로 받아 교체한다. 카드현황 탭의 '최근 단계 이동' 표시용.
    """

    __tablename__ = "raw_deal_stage_history"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    deal_id: Mapped[int] = mapped_column(BigInteger, index=True)
    stage_code: Mapped[str] = mapped_column(String(100))
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
