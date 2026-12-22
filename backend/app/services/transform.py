from __future__ import annotations

"""Raw → Staging → Mart 변환 파이프라인.

ETL 흐름:
  raw_deals     →  stg_deals      →  mart_monthly_revenue / mart_owner_potential_revenue
  raw_contacts  →  stg_contacts   →  mart_daily_leads / mart_uncontacted_leads
  raw_meetings  ┐
  raw_calls     ┘→ stg_engagements → mart_owner_activity
"""

import json
import logging
from datetime import datetime, timezone, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.lookups import (
    OWNER_MAP,
    DEALSTAGE_MAP,
    PIPELINE_MAP,
    PRODUCT_TYPE_MAP,
    LEAD_SOURCE_MAP,
    STAGE_ORDER,
)
from app.models.raw import RawDeal, RawContact, RawMeeting, RawCall
from app.models.staging import StgDeal, StgContact, StgEngagement
from app.models.mart import (
    MartMonthlyRevenue,
    MartOwnerPotentialRevenue,
    MartDailyLeads,
    MartOwnerActivity,
    MartUncontactedLead,
)

# 트래픽 소스 코드 → 한글 라벨
SOURCE_LABEL_MAP = {
    "ORGANIC_SEARCH": "Organic Search",
    "PAID_SEARCH": "Paid Search",
    "EMAIL_MARKETING": "Email Marketing",
    "SOCIAL_MEDIA": "Organic Social",
    "REFERRALS": "Referrals",
    "OTHER_CAMPAIGNS": "Other Campaigns",
    "DIRECT_TRAFFIC": "Direct Traffic",
    "OFFLINE": "Offline Sources",
    "PAID_SOCIAL": "Paid Social",
    "AI_REFERRALS": "AI Referrals",
}

# lifecycle 순서: 리드 → MQL → 고객 접촉(3030325982) → SQL → 영업 기회 → Customer
#                → Churn customer(3071150781) → Evangelist(other)
# SQL 이상 lifecyclestage
SQL_STAGES = {
    "salesqualifiedlead", "opportunity", "customer", "3071150781", "other",
}
# MQL 이상 lifecyclestage
MQL_STAGES = {"marketingqualifiedlead", "3030325982"} | SQL_STAGES

logger = logging.getLogger(__name__)


# ─── Raw → Staging ───────────────────────────────────────────────


CHANNEL_EMPTY_LABEL = "(미입력)"


def _contact_channel(raw) -> str:
    """연락처 '유입 채널' 값. raw_properties가 문자열로 이중 저장된 경우도 처리."""
    props = raw.raw_properties
    if isinstance(props, str):
        try:
            props = json.loads(props)
        except ValueError:
            props = {}
    value = (props or {}).get("yuib_chaeneol")
    return (value or "").strip() or CHANNEL_EMPTY_LABEL


def _parse_dt(value) -> datetime | None:
    """다양한 형태의 날짜 값을 datetime으로 변환."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def transform_raw_to_staging(db: Session) -> int:
    """raw_deals → stg_deals 변환.

    - archived 레코드 제외
    - enum 코드 → 라벨 매핑
    - 날짜 분해 (year, month, year_month, week)
    - hs_object_id 기준 중복 제거 (REPLACE)
    """
    raw_deals = db.query(RawDeal).filter(RawDeal.is_archived == False).all()
    logger.info("raw_deals 조회: %d건 (archived 제외)", len(raw_deals))

    count = 0
    for raw in raw_deals:
        closedate = _parse_dt(raw.closedate)
        createdate = _parse_dt(raw.createdate)
        stage_label = DEALSTAGE_MAP.get(raw.dealstage or "", raw.dealstage)

        stg = StgDeal(
            hs_object_id=raw.hs_object_id,
            dealname=raw.dealname,
            amount=raw.amount or 0,
            deal_currency_code=raw.deal_currency_code,

            # Owner
            owner_id=raw.hubspot_owner_id,
            owner_name=OWNER_MAP.get(raw.hubspot_owner_id or "", raw.hubspot_owner_id),

            # Stage
            dealstage_code=raw.dealstage,
            dealstage_label=stage_label,
            stage_order=STAGE_ORDER.get(stage_label or "", 0),

            # Pipeline
            pipeline_code=raw.pipeline,
            pipeline_label=PIPELINE_MAP.get(raw.pipeline or "", raw.pipeline),

            # Product
            product_type_code=raw.panmae_jepum_yuhyeong,
            product_type_label=PRODUCT_TYPE_MAP.get(
                raw.panmae_jepum_yuhyeong or "", raw.panmae_jepum_yuhyeong
            ),

            # Lead Source
            lead_source_code=raw.lideu_chulcheoyuib_gyeonglo,
            lead_source_label=LEAD_SOURCE_MAP.get(
                raw.lideu_chulcheoyuib_gyeonglo or "", raw.lideu_chulcheoyuib_gyeonglo
            ),

            # Flags
            is_closed=raw.hs_is_closed,
            is_closed_won=raw.hs_is_closed_won,
            deal_probability=raw.hs_deal_stage_probability,
            projected_amount=raw.hs_projected_amount,
            acv=raw.hs_acv,
            arr=raw.hs_arr,
            mrr=raw.hs_mrr,
            tcv=raw.hs_tcv,

            # Close date 분해
            closedate=closedate,
            close_year=closedate.year if closedate else None,
            close_month=closedate.month if closedate else None,
            close_year_month=(
                f"{closedate.year}-{closedate.month:02d}" if closedate else None
            ),

            # Create date 분해
            createdate=createdate,
            create_year=createdate.year if createdate else None,
            create_month=createdate.month if createdate else None,
            create_year_month=(
                f"{createdate.year}-{createdate.month:02d}" if createdate else None
            ),
            create_week=createdate.isocalendar()[1] if createdate else None,

            hs_lastmodifieddate=_parse_dt(raw.hs_lastmodifieddate),
            transformed_at=datetime.now(timezone.utc),
        )

        db.merge(stg)  # hs_object_id PK 기준 upsert
        count += 1

    db.commit()
    logger.info("stg_deals 변환 완료: %d건", count)
    return count


# ─── Staging → Mart (월매출) ─────────────────────────────────────


def aggregate_monthly_revenue(db: Session) -> int:
    """stg_deals → mart_monthly_revenue 집계.

    PRD 3.2.2: 월별 제품별, 담당별 매출 (Closed Won 기준).
    close_year_month 기준으로 GROUP BY.
    """
    # 기존 데이터 삭제 후 재집계 (full refresh)
    db.execute(text("DELETE FROM mart_monthly_revenue"))

    closed_won_deals = (
        db.query(StgDeal)
        .filter(StgDeal.is_closed_won == True, StgDeal.close_year_month.isnot(None))
        .all()
    )

    # Python 집계 (SQLite 호환)
    buckets: dict[tuple, list] = {}
    for deal in closed_won_deals:
        key = (
            deal.close_year_month,
            deal.close_year,
            deal.close_month,
            deal.owner_name,
            deal.product_type_label,
            deal.pipeline_label,
        )
        buckets.setdefault(key, []).append(deal)

    count = 0
    now = datetime.now(timezone.utc)
    for key, deals in buckets.items():
        ym, year, month, owner, product, pipeline = key
        amounts = [float(d.amount or 0) for d in deals]
        total = sum(amounts)
        avg = total / len(amounts) if amounts else 0

        row = MartMonthlyRevenue(
            year_month=ym,
            year=year,
            month=month,
            owner_name=owner,
            product_type=product,
            pipeline=pipeline,
            deal_count=len(deals),
            total_amount=total,
            avg_amount=avg,
            total_acv=sum(float(d.acv or 0) for d in deals),
            total_arr=sum(float(d.arr or 0) for d in deals),
            total_mrr=sum(float(d.mrr or 0) for d in deals),
            aggregated_at=now,
        )
        db.add(row)
        count += 1

    db.commit()
    logger.info("mart_monthly_revenue 집계 완료: %d 그룹", count)
    return count


# ─── Staging → Mart (잠재매출) ───────────────────────────────────


def aggregate_potential_revenue(db: Session) -> int:
    """stg_deals → mart_owner_potential_revenue 집계.

    PRD 3.2.2: 제품별 담당별 연간 잠재매출 (미결 거래, stage 가중치 적용).
    """
    db.execute(text("DELETE FROM mart_owner_potential_revenue"))

    # 미결 거래 = is_closed가 False이거나 None, AE 파이프라인만 (KPI S4 기준, Archive 제외)
    open_deals = (
        db.query(StgDeal)
        .filter((StgDeal.is_closed == False) | (StgDeal.is_closed.is_(None)))
        .filter(StgDeal.pipeline_code == "1949790931")
        .all()
    )

    buckets: dict[tuple, list] = {}
    for deal in open_deals:
        # 연도 기준: closedate가 있으면 close_year, 없으면 create_year
        year = deal.close_year or deal.create_year or datetime.now().year
        key = (year, deal.owner_name, deal.product_type_label, deal.dealstage_label)
        buckets.setdefault(key, []).append(deal)

    count = 0
    now = datetime.now(timezone.utc)
    for key, deals in buckets.items():
        year, owner, product, stage = key
        total = sum(float(d.amount or 0) for d in deals)
        weighted = sum(
            # hs_deal_stage_probability는 0~1 값이라 100으로 나누지 않는다
            float(d.amount or 0) * float(d.deal_probability or 0)
            for d in deals
        )

        row = MartOwnerPotentialRevenue(
            year=year,
            owner_name=owner,
            product_type=product,
            dealstage=stage,
            deal_count=len(deals),
            total_amount=total,
            weighted_amount=weighted,
            aggregated_at=now,
        )
        db.add(row)
        count += 1

    db.commit()
    logger.info("mart_owner_potential_revenue 집계 완료: %d 그룹", count)
    return count


# ─── Raw → Staging (Contacts) ────────────────────────────────────


def transform_contacts_to_staging(db: Session) -> int:
    """raw_contacts → stg_contacts 변환."""
    raw_contacts = db.query(RawContact).filter(RawContact.is_archived == False).all()
    logger.info("raw_contacts 조회: %d건", len(raw_contacts))

    count = 0
    for raw in raw_contacts:
        createdate = _parse_dt(raw.createdate)

        stg = StgContact(
            hs_object_id=raw.hs_object_id,
            firstname=raw.firstname,
            lastname=raw.lastname,
            full_name=f"{raw.lastname or ''} {raw.firstname or ''}".strip() or None,
            email=raw.email,
            phone=raw.phone,
            company=raw.company,
            jobtitle=raw.jobtitle,
            owner_id=raw.hubspot_owner_id,
            owner_name=OWNER_MAP.get(raw.hubspot_owner_id or "", raw.hubspot_owner_id),
            lifecyclestage=raw.lifecyclestage,
            lead_status=raw.hs_lead_status,
            original_source=raw.hs_analytics_source,
            # 채널은 HubSpot 연락처의 '유입 채널'(yuib_chaeneol) 기준
            original_source_label=_contact_channel(raw),
            latest_source=raw.hs_latest_source,
            latest_source_label=SOURCE_LABEL_MAP.get(raw.hs_latest_source or "", raw.hs_latest_source),
            latest_source_detail=raw.hs_latest_source_data_1,
            num_conversion_events=raw.num_conversion_events,
            recent_conversion=raw.recent_conversion_event_name,
            createdate=createdate,
            create_date_str=createdate.strftime("%Y-%m-%d") if createdate else None,
            create_year_month=f"{createdate.year}-{createdate.month:02d}" if createdate else None,
            create_year=createdate.year if createdate else None,
            create_week=createdate.isocalendar()[1] if createdate else None,
            create_year_week=f"{createdate.isocalendar()[0]}-W{createdate.isocalendar()[1]:02d}" if createdate else None,
            hs_lastmodifieddate=_parse_dt(raw.hs_lastmodifieddate),
            transformed_at=datetime.now(timezone.utc),
        )
        db.merge(stg)
        count += 1

    db.commit()
    logger.info("stg_contacts 변환 완료: %d건", count)
    return count


# ─── Raw → Staging (Engagements) ────────────────────────────────


def transform_engagements_to_staging(db: Session) -> int:
    """raw_meetings + raw_calls → stg_engagements 통합 변환."""
    db.execute(text("DELETE FROM stg_engagements"))

    count = 0

    # Meetings
    meetings = db.query(RawMeeting).filter(RawMeeting.is_archived == False).all()
    for m in meetings:
        dt = _parse_dt(m.hs_timestamp) or _parse_dt(m.hs_meeting_start_time)
        stg = StgEngagement(
            hs_object_id=m.hs_object_id,
            engagement_type="meeting",
            title=m.hs_meeting_title,
            outcome=m.hs_meeting_outcome,
            owner_id=m.hubspot_owner_id,
            owner_name=OWNER_MAP.get(m.hubspot_owner_id or "", m.hubspot_owner_id),
            activity_date=dt,
            activity_date_str=dt.strftime("%Y-%m-%d") if dt else None,
            activity_year_month=f"{dt.year}-{dt.month:02d}" if dt else None,
            activity_year=dt.year if dt else None,
            activity_week=dt.isocalendar()[1] if dt else None,
            activity_year_week=f"{dt.isocalendar()[0]}-W{dt.isocalendar()[1]:02d}" if dt else None,
            duration_ms=None,
            transformed_at=datetime.now(timezone.utc),
        )
        db.add(stg)
        count += 1

    # Calls
    calls = db.query(RawCall).filter(RawCall.is_archived == False).all()
    for c in calls:
        dt = _parse_dt(c.hs_timestamp)
        stg = StgEngagement(
            hs_object_id=c.hs_object_id,
            engagement_type="call",
            title=c.hs_call_title,
            outcome=c.hs_call_disposition,
            owner_id=c.hubspot_owner_id,
            owner_name=OWNER_MAP.get(c.hubspot_owner_id or "", c.hubspot_owner_id),
            activity_date=dt,
            activity_date_str=dt.strftime("%Y-%m-%d") if dt else None,
            activity_year_month=f"{dt.year}-{dt.month:02d}" if dt else None,
            activity_year=dt.year if dt else None,
            activity_week=dt.isocalendar()[1] if dt else None,
            activity_year_week=f"{dt.isocalendar()[0]}-W{dt.isocalendar()[1]:02d}" if dt else None,
            duration_ms=c.hs_call_duration,
            transformed_at=datetime.now(timezone.utc),
        )
        db.add(stg)
        count += 1

    db.commit()
    logger.info("stg_engagements 변환 완료: %d건 (meetings=%d, calls=%d)", count, len(meetings), len(calls))
    return count


# ─── Staging → Mart (일자별 리드) ────────────────────────────────


def contact_deal_counts(db: Session, ids: list | None = None) -> dict:
    """연락처 ID → 연결된 딜카드 수 (raw_deal_contacts, HubSpot associations 기준).

    ids가 None이면 연결된 모든 연락처를 반환.
    """
    from sqlalchemy import func as sa_func
    from app.models.raw import RawDealContact

    q = db.query(RawDealContact.contact_id, sa_func.count(sa_func.distinct(RawDealContact.deal_id)))
    if ids is None:
        return dict(q.group_by(RawDealContact.contact_id).all())
    counts: dict = {}
    for i in range(0, len(ids), 900):
        chunk = ids[i:i + 900]
        counts.update(dict(
            q.filter(RawDealContact.contact_id.in_(chunk)).group_by(RawDealContact.contact_id).all()
        ))
    return counts


def contact_deal_stages(db: Session, ids: list) -> dict:
    """연락처 ID → 연결된 딜카드 목록 [{stage, dealname}] (퍼널 순서, raw_deal_contacts + stg_deals)."""
    from app.models.raw import RawDealContact

    result: dict = {}
    for i in range(0, len(ids), 900):
        chunk = ids[i:i + 900]
        rows = (
            db.query(RawDealContact.contact_id, StgDeal.dealstage_label, StgDeal.stage_order, StgDeal.dealname)
            .join(StgDeal, StgDeal.hs_object_id == RawDealContact.deal_id)
            .filter(RawDealContact.contact_id.in_(chunk))
            .all()
        )
        for cid, stage, order, name in rows:
            result.setdefault(cid, []).append((order if order is not None else 99, stage or "(단계 없음)", name))
    return {
        cid: [{"stage": st, "dealname": nm} for _o, st, nm in sorted(v, key=lambda x: x[0])]
        for cid, v in result.items()
    }


def aggregate_daily_leads(db: Session) -> int:
    """stg_contacts → mart_daily_leads 집계 (PRD 3.2.1)."""
    db.execute(text("DELETE FROM mart_daily_leads"))

    contacts = db.query(StgContact).filter(StgContact.create_date_str.isnot(None)).all()

    buckets: dict[tuple, list] = {}
    for c in contacts:
        key = (c.create_date_str, c.create_year_month, c.create_year_week, c.original_source_label)
        buckets.setdefault(key, []).append(c)

    count = 0
    now = datetime.now(timezone.utc)
    for key, leads in buckets.items():
        date_str, ym, yw, source = key
        total = len(leads)
        # MQL = 모든 연락처 (SQL = 딜카드 연결 연락처는 marketing API에서 계산)
        mql = total
        rate = round(mql / total * 100, 2) if total > 0 else 0

        db.add(MartDailyLeads(
            date_str=date_str,
            year_month=ym,
            year_week=yw,
            source_label=source,
            lead_count=total,
            mql_count=mql,
            mql_rate=rate,
            aggregated_at=now,
        ))
        count += 1

    db.commit()
    logger.info("mart_daily_leads 집계 완료: %d 그룹", count)
    return count


# ─── Staging → Mart (담당자별 활동) ─────────────────────────────


def aggregate_owner_activity(db: Session) -> int:
    """stg_engagements → mart_owner_activity 집계 (PRD 3.2.3)."""
    db.execute(text("DELETE FROM mart_owner_activity"))

    engagements = db.query(StgEngagement).filter(StgEngagement.activity_year_week.isnot(None)).all()

    buckets: dict[tuple, list] = {}
    for e in engagements:
        key = (e.activity_year_week, e.owner_name)
        buckets.setdefault(key, []).append(e)

    count = 0
    now = datetime.now(timezone.utc)
    for key, items in buckets.items():
        yw, owner = key
        meetings = [i for i in items if i.engagement_type == "meeting"]
        calls = [i for i in items if i.engagement_type == "call"]
        total_dur = sum(int(c.duration_ms or 0) for c in calls) / 60000  # ms → min

        db.add(MartOwnerActivity(
            year_week=yw,
            owner_name=owner,
            meeting_count=len(meetings),
            call_count=len(calls),
            total_activity=len(items),
            total_call_duration_min=round(total_dur, 1),
            aggregated_at=now,
        ))
        count += 1

    db.commit()
    logger.info("mart_owner_activity 집계 완료: %d 그룹", count)
    return count


# ─── 미처리 리드 감지 ────────────────────────────────────────────


def detect_uncontacted_leads(db: Session) -> int:
    """MQL 미전환 리드 추출 (핵심 페인포인트).

    판단 기준 (딜카드 기준):
    - MQL 리드(lifecycle MQL 이상) 중 연락처에 연결된 딜이 0개인 리드
      (딜이 있으면 SQL 전환으로 보고 제외, 회사에만 연결된 딜은 세지 않음)
    - 생성 후 30일 이상 경과하면 is_urgent=True
    """
    db.execute(text("DELETE FROM mart_uncontacted_leads"))

    candidates = (
        db.query(StgContact)
        .filter(
            StgContact.createdate.isnot(None),
            StgContact.lifecyclestage.in_(MQL_STAGES),
        )
        .all()
    )
    deal_counts = contact_deal_counts(db, [c.hs_object_id for c in candidates])
    uncontacted = [c for c in candidates if deal_counts.get(c.hs_object_id, 0) == 0]

    count = 0
    now = datetime.now(timezone.utc)
    for c in uncontacted:
        cdate = c.createdate
        if cdate and cdate.tzinfo is None:
            cdate = cdate.replace(tzinfo=timezone.utc)
        days = (now - cdate).days if cdate else 0

        db.add(MartUncontactedLead(
            hs_object_id=c.hs_object_id,
            full_name=c.full_name,
            email=c.email,
            company=c.company,
            phone=c.phone,
            owner_name=c.owner_name,
            lifecyclestage=c.lifecyclestage,
            lead_status=c.lead_status,
            original_source_label=c.original_source_label,
            createdate=c.createdate,
            days_since_created=days,
            is_urgent=(days >= 30),
            detected_at=now,
        ))
        count += 1

    db.commit()
    logger.info("mart_uncontacted_leads 감지 완료: %d건 (MQL 미전환)", count)
    return count


# ─── 전체 파이프라인 실행 ────────────────────────────────────────


def run_full_transform() -> dict:
    """Raw → Staging → Mart 전체 파이프라인 실행."""
    db = SessionLocal()
    try:
        # Staging
        stg_deals = transform_raw_to_staging(db)
        stg_contacts = transform_contacts_to_staging(db)
        stg_engagements = transform_engagements_to_staging(db)

        # Mart - Sales
        revenue_count = aggregate_monthly_revenue(db)
        potential_count = aggregate_potential_revenue(db)

        # Mart - Marketing
        daily_leads = aggregate_daily_leads(db)

        # Mart - Activity
        activity_count = aggregate_owner_activity(db)
        uncontacted = detect_uncontacted_leads(db)

        # Deal 부정적 신호 감지
        from app.services.snapshots import detect_deal_alerts
        alert_count = detect_deal_alerts(db)

        return {
            "stg_deals": stg_deals,
            "stg_contacts": stg_contacts,
            "stg_engagements": stg_engagements,
            "mart_monthly_revenue": revenue_count,
            "mart_potential_revenue": potential_count,
            "mart_daily_leads": daily_leads,
            "mart_owner_activity": activity_count,
            "mart_uncontacted_leads": uncontacted,
            "mart_deal_alerts": alert_count,
        }
    finally:
        db.close()
