from __future__ import annotations

"""Mart Layer - 대시보드에서 직접 조회하는 사전 집계 테이블.

PRD 3.2.2 매출 지표:
- mart_monthly_revenue: 월별 제품별, 담당별 매출 (Closed Won 기준)
- mart_owner_potential_revenue: 제품별 담당별 연간 잠재매출 (미결 거래)
"""

from datetime import datetime

from sqlalchemy import BigInteger, String, Numeric, Integer, DateTime, Boolean, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class MartMonthlyRevenue(Base):
    """월별 제품별/담당별 매출 집계 (Closed Won 기준).

    PRD 3.2.2:
    - 월별 제품별, 담당별 매출
    - 월별 제품별 매출(신규)
    """

    __tablename__ = "mart_monthly_revenue"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    year_month: Mapped[str] = mapped_column(String(7), index=True, comment="YYYY-MM")
    year: Mapped[int] = mapped_column(Integer)
    month: Mapped[int] = mapped_column(Integer)

    owner_name: Mapped[str | None] = mapped_column(String(100))
    product_type: Mapped[str | None] = mapped_column(String(100))
    pipeline: Mapped[str | None] = mapped_column(String(100))

    # 집계 지표
    deal_count: Mapped[int] = mapped_column(Integer, default=0)
    total_amount: Mapped[float] = mapped_column(Numeric(15, 2), default=0)
    avg_amount: Mapped[float | None] = mapped_column(Numeric(15, 2))
    total_acv: Mapped[float] = mapped_column(Numeric(15, 2), default=0)
    total_arr: Mapped[float] = mapped_column(Numeric(15, 2), default=0)
    total_mrr: Mapped[float] = mapped_column(Numeric(15, 2), default=0)

    aggregated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )


class MartOwnerPotentialRevenue(Base):
    """담당별/제품별 잠재매출 집계 (파이프라인 미결 거래).

    PRD 3.2.2:
    - 제품별 담당별 연간 잠재매출 (Stage별 가중치 적용)
    - 제품별 담당별 연간 확보매출
    """

    __tablename__ = "mart_owner_potential_revenue"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    year: Mapped[int] = mapped_column(Integer, index=True)
    owner_name: Mapped[str | None] = mapped_column(String(100))
    product_type: Mapped[str | None] = mapped_column(String(100))
    dealstage: Mapped[str | None] = mapped_column(String(100))

    # 집계 지표
    deal_count: Mapped[int] = mapped_column(Integer, default=0)
    total_amount: Mapped[float] = mapped_column(Numeric(15, 2), default=0)
    weighted_amount: Mapped[float] = mapped_column(
        Numeric(15, 2), default=0, comment="amount * stage probability"
    )

    aggregated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )


# ═══════════════════════════════════════════════════════════════
# PRD 3.2.1 마케팅 지표
# ═══════════════════════════════════════════════════════════════


class MartDailyLeads(Base):
    """일자별/채널별 리드 생성 수 (PRD 3.2.1)."""

    __tablename__ = "mart_daily_leads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    date_str: Mapped[str] = mapped_column(String(10), index=True, comment="YYYY-MM-DD")
    year_month: Mapped[str] = mapped_column(String(7))
    year_week: Mapped[str | None] = mapped_column(String(8))
    source_label: Mapped[str | None] = mapped_column(String(100))

    lead_count: Mapped[int] = mapped_column(Integer, default=0)
    mql_count: Mapped[int] = mapped_column(Integer, default=0, comment="lifecyclestage=MQL 이상")
    mql_rate: Mapped[float | None] = mapped_column(Numeric(5, 2), comment="MQL/total %")

    aggregated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# ═══════════════════════════════════════════════════════════════
# PRD 3.2.3 주간업무 - 활동 지표
# ═══════════════════════════════════════════════════════════════


class MartOwnerActivity(Base):
    """담당자별 주간 활동 수 (Call + Meeting)."""

    __tablename__ = "mart_owner_activity"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    year_week: Mapped[str] = mapped_column(String(8), index=True, comment="YYYY-Wnn")
    owner_name: Mapped[str | None] = mapped_column(String(100))

    meeting_count: Mapped[int] = mapped_column(Integer, default=0)
    call_count: Mapped[int] = mapped_column(Integer, default=0)
    total_activity: Mapped[int] = mapped_column(Integer, default=0)
    total_call_duration_min: Mapped[float] = mapped_column(Numeric(10, 1), default=0)

    aggregated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class MartUncontactedLead(Base):
    """미처리 리드 - 3일 이상 경과, engagement 0건 (PRD 3.2.3 핵심 페인포인트)."""

    __tablename__ = "mart_uncontacted_leads"

    hs_object_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    full_name: Mapped[str | None] = mapped_column(String(400))
    email: Mapped[str | None] = mapped_column(String(300))
    company: Mapped[str | None] = mapped_column(String(300))
    phone: Mapped[str | None] = mapped_column(String(50))
    owner_name: Mapped[str | None] = mapped_column(String(100))
    lifecyclestage: Mapped[str | None] = mapped_column(String(100))
    lead_status: Mapped[str | None] = mapped_column(String(50))
    original_source_label: Mapped[str | None] = mapped_column(String(100))

    createdate: Mapped[datetime | None] = mapped_column(DateTime)
    days_since_created: Mapped[int | None] = mapped_column(Integer)
    is_urgent: Mapped[bool] = mapped_column(Boolean, default=False, comment="7일 이상 미처리")

    detected_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# ═══════════════════════════════════════════════════════════════
# 주간 스냅샷 + 부정적 신호
# ═══════════════════════════════════════════════════════════════


class MartWeeklySnapshot(Base):
    """매주 월요일 파이프라인 전체 상태 스냅샷."""

    __tablename__ = "mart_weekly_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    snapshot_date: Mapped[str] = mapped_column(String(10), index=True, comment="YYYY-MM-DD")
    year_week: Mapped[str] = mapped_column(String(8), comment="YYYY-Wnn")

    # 파이프라인 집계
    total_pipeline_amount: Mapped[float] = mapped_column(Numeric(15, 2), default=0)
    total_pipeline_deals: Mapped[int] = mapped_column(Integer, default=0)
    total_won_amount: Mapped[float] = mapped_column(Numeric(15, 2), default=0)
    total_won_deals: Mapped[int] = mapped_column(Integer, default=0)
    total_expected_amount: Mapped[float] = mapped_column(Numeric(15, 2), default=0)
    new_deals_count: Mapped[int] = mapped_column(Integer, default=0)

    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class MartDealAlert(Base):
    """부정적 신호 Deal — 단계 후퇴 또는 금액 감소."""

    __tablename__ = "mart_deal_alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    hs_object_id: Mapped[int] = mapped_column(BigInteger, index=True)

    dealname: Mapped[str | None] = mapped_column(String(500))
    owner_name: Mapped[str | None] = mapped_column(String(100))
    product_type: Mapped[str | None] = mapped_column(String(100))

    alert_type: Mapped[str] = mapped_column(String(30), comment="stage_regression|amount_decrease")

    # 이전 상태
    prev_stage: Mapped[str | None] = mapped_column(String(100))
    prev_stage_order: Mapped[int | None] = mapped_column(Integer)
    prev_amount: Mapped[float | None] = mapped_column(Numeric(15, 2))

    # 현재 상태
    curr_stage: Mapped[str | None] = mapped_column(String(100))
    curr_stage_order: Mapped[int | None] = mapped_column(Integer)
    curr_amount: Mapped[float | None] = mapped_column(Numeric(15, 2))

    change_description: Mapped[str | None] = mapped_column(String(500))

    detected_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
