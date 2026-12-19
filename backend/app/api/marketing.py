from __future__ import annotations

"""Marketing & Activity API 엔드포인트 (PRD 3.2.1, 3.2.3)."""

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.lookups import HUBSPOT_PORTAL_ID, LIFECYCLE_LABEL_MAP, TEAM_OWNERS
from app.models.mart import MartDailyLeads, MartOwnerActivity, MartUncontactedLead
from app.models.raw import RawDealContact
from app.models.staging import StgContact
from app.models.sync_metadata import SyncMetadata
from app.services.transform import contact_deal_counts, contact_deal_stages


def _iso_week_to_display(year_week: str) -> str:
    """'2026-W12' → '2026-03-W3' (해당 주의 월 + 월내 주차)."""
    try:
        parts = year_week.split("-W")
        year, week = int(parts[0]), int(parts[1])
        # ISO week의 월요일 날짜 계산
        jan4 = datetime(year, 1, 4)
        start = jan4 - timedelta(days=jan4.weekday())
        monday = start + timedelta(weeks=week - 1)
        month = monday.month
        # 월 내 주차 계산
        first_of_month = monday.replace(day=1)
        week_in_month = (monday.day - 1) // 7 + 1
        return f"{year}-{month:02d}-W{week_in_month}"
    except Exception:
        return year_week

router = APIRouter(prefix="/api/dashboard", tags=["marketing"])


# ═══════════════════════════════════════════════════════════════
# Marketing (PRD 3.2.1)
# ═══════════════════════════════════════════════════════════════


@router.get("/marketing/summary")
def marketing_summary(db: Session = Depends(get_db)):
    """마케팅 KPI 요약."""
    all_leads = db.query(MartDailyLeads).all()
    total_leads = sum(r.lead_count for r in all_leads)
    total_mql = sum(r.mql_count for r in all_leads)

    # 이번 달
    cm = f"{datetime.now().year}-{datetime.now().month:02d}"
    mtd = [r for r in all_leads if r.year_month == cm]
    mtd_leads = sum(r.lead_count for r in mtd)
    mtd_mql = sum(r.mql_count for r in mtd)

    # 이번 주
    now = datetime.now()
    cw = f"{now.isocalendar()[0]}-W{now.isocalendar()[1]:02d}"
    weekly = [r for r in all_leads if r.year_week == cw]
    weekly_leads = sum(r.lead_count for r in weekly)

    # 미처리 리드
    uncontacted = db.query(MartUncontactedLead).count()
    urgent = db.query(MartUncontactedLead).filter(MartUncontactedLead.is_urgent == True).count()

    return {
        "total_leads": total_leads,
        "total_mql": total_mql,
        "overall_mql_rate": round(total_mql / total_leads * 100, 1) if total_leads else 0,
        "mtd_leads": mtd_leads,
        "mtd_mql": mtd_mql,
        "weekly_leads": weekly_leads,
        "uncontacted_count": uncontacted,
        "urgent_count": urgent,
    }


@router.get("/marketing/daily-leads")
def daily_leads(
    year_month: str | None = Query(None),
    source: str | None = Query(None),
    db: Session = Depends(get_db),
):
    """일자별 리드(MQL) 생성 수 + SQL(딜카드 연결) 수."""
    if year_month:
        y, m = int(year_month[:4]), int(year_month[5:7])
        daily_rows: dict[str, dict] = {}
        for c, _n, is_sql in _year_contacts(db, y, m):
            if source and c.original_source_label != source:
                continue
            d = daily_rows.setdefault(c.create_date_str, {
                "date": c.create_date_str, "lead_count": 0, "mql_count": 0, "sql_count": 0,
                "companies": []})
            d["lead_count"] += 1
            d["mql_count"] += 1
            d["sql_count"] += int(is_sql)
            # 차트 hover 팝업용 회사명 (SQL 여부 포함)
            d["companies"].append({"name": (c.company or "").strip() or "(회사 미입력)", "is_sql": is_sql})
        return {"data": [daily_rows[k] for k in sorted(daily_rows)]}

    q = db.query(MartDailyLeads)
    if year_month:
        q = q.filter(MartDailyLeads.year_month == year_month)
    else:
        # 기본: 최근 3개월
        q = q.order_by(desc(MartDailyLeads.date_str))
    if source:
        q = q.filter(MartDailyLeads.source_label == source)

    rows = q.order_by(MartDailyLeads.date_str).all()

    # 일자별 합산
    daily: dict[str, dict] = {}
    for r in rows:
        d = r.date_str
        if d not in daily:
            daily[d] = {"date": d, "lead_count": 0, "mql_count": 0}
        daily[d]["lead_count"] += r.lead_count
        daily[d]["mql_count"] += r.mql_count

    return {"data": list(daily.values())}


# ─── MQL / SQL 기준 ───────────────────────────────────────────
# - MQL: 모든 연락처 (생성월 기준)
# - SQL: 그중 딜카드와 연결된 연락처 (HubSpot 딜 ↔ 연락처 연결, raw_deal_contacts)
# - 전환율 = SQL / MQL


def _deal_link_status(db: Session) -> dict:
    """딜-연락처 연결 데이터 상태 (0건이면 화면에 경고)."""
    meta = db.query(SyncMetadata).filter(SyncMetadata.object_type == "deal_contacts").first()
    return {
        "deal_link_count": db.query(RawDealContact).count(),
        "deal_link_synced_at": meta.last_successful_sync_at.isoformat() if meta and meta.last_successful_sync_at else None,
        "deal_link_error": meta.last_error if meta else None,
    }


def _year_contacts(db: Session, year: int, month: int | None = None):
    """연도(·월) 생성 연락처 + 연결 딜 수 + SQL 여부."""
    q = db.query(StgContact).filter(StgContact.create_year == year)
    if month:
        q = q.filter(StgContact.create_year_month == f"{year}-{month:02d}")
    contacts = q.order_by(StgContact.createdate).all()
    deals = contact_deal_counts(db, [c.hs_object_id for c in contacts])
    return [(c, deals.get(c.hs_object_id, 0), deals.get(c.hs_object_id, 0) > 0) for c in contacts]


@router.get("/marketing/monthly-leads")
def monthly_leads(
    year: int | None = Query(None),
    db: Session = Depends(get_db),
):
    """월별(1~12월) MQL(연락처) 수 + SQL(딜카드 연결) 수 + 전환율 (생성월 기준)."""
    target_year = year or datetime.now().year

    months = {
        m: {"month": m, "year_month": f"{target_year}-{m:02d}",
            "lead_count": 0, "mql_count": 0, "sql_count": 0, "channels": {}}
        for m in range(1, 13)
    }
    for c, _n, is_sql in _year_contacts(db, target_year):
        if not c.create_year_month:
            continue
        row = months[int(c.create_year_month[5:7])]
        row["lead_count"] += 1
        row["mql_count"] += 1
        row["sql_count"] += int(is_sql)
        ch = c.original_source_label or "(미입력)"  # 연락처 '유입 채널'
        row["channels"][ch] = row["channels"].get(ch, 0) + 1

    data = []
    for row in months.values():
        row["sql_rate"] = round(row["sql_count"] / row["mql_count"] * 100, 1) if row["mql_count"] else None
        data.append(row)

    total_mql = sum(r["mql_count"] for r in data)
    total_sql = sum(r["sql_count"] for r in data)
    return {
        "year": target_year,
        "data": data,
        "total_leads": sum(r["lead_count"] for r in data),
        "total_mql": total_mql,
        "total_sql": total_sql,
        "total_sql_rate": round(total_sql / total_mql * 100, 1) if total_mql else None,
        **_deal_link_status(db),
    }


@router.get("/marketing/mql-leads")
def mql_leads(
    year: int | None = Query(None),
    month: int | None = Query(None),
    db: Session = Depends(get_db),
):
    """월별 MQL 전환율 근거: 생성월 기준 연락처(MQL) 목록 + 딜카드 연결(SQL) 여부.

    month 생략 시 해당 연도 전체 (화면에서 월별로 필터링).
    """
    target_year = year or datetime.now().year
    rows = _year_contacts(db, target_year, month)
    # SQL 연락처는 현재 단계 대신 연결된 딜카드 단계 표시
    deal_stages = contact_deal_stages(db, [c.hs_object_id for c, _n, is_sql in rows if is_sql])

    return {
        "year": target_year,
        "month": month,
        "portal_id": HUBSPOT_PORTAL_ID,
        "data": [
            {
                "id": str(c.hs_object_id),
                "month": int(c.create_year_month[5:7]) if c.create_year_month else None,
                "createdate": c.create_date_str,
                "name": c.full_name or c.email or "(이름 없음)",
                "company": c.company,
                "email": c.email,
                "owner_name": c.owner_name,
                "stage": LIFECYCLE_LABEL_MAP.get(c.lifecyclestage or "", c.lifecyclestage),
                "deal_count": n,
                "deal_stages": deal_stages.get(c.hs_object_id, []),
                "is_sql": is_sql,
                "source": c.original_source_label,
            }
            for c, n, is_sql in rows
        ],
    }


@router.get("/marketing/channel-leads")
def channel_leads(
    year_month: str | None = Query(None),
    db: Session = Depends(get_db),
):
    """채널별 리드 생성 수 + MQL 전환율."""
    q = db.query(MartDailyLeads)
    if year_month:
        q = q.filter(MartDailyLeads.year_month == year_month)

    rows = q.all()

    by_channel: dict[str, dict] = {}
    for r in rows:
        ch = r.source_label or "(미지정)"
        if ch not in by_channel:
            by_channel[ch] = {"source": ch, "lead_count": 0, "mql_count": 0}
        by_channel[ch]["lead_count"] += r.lead_count
        by_channel[ch]["mql_count"] += r.mql_count

    result = []
    for ch in sorted(by_channel.values(), key=lambda x: -x["lead_count"]):
        ch["mql_rate"] = round(ch["mql_count"] / ch["lead_count"] * 100, 1) if ch["lead_count"] else 0
        result.append(ch)

    return {"data": result}


# ═══════════════════════════════════════════════════════════════
# Activity (PRD 3.2.3)
# ═══════════════════════════════════════════════════════════════


@router.get("/activity/weekly")
def weekly_activity(
    owner: str | None = Query(None),
    db: Session = Depends(get_db),
):
    """주간 담당자별 활동 수 (YYYY-MM-Wn 포맷)."""
    q = db.query(MartOwnerActivity)
    if owner:
        q = q.filter(MartOwnerActivity.owner_name == owner)

    rows = q.order_by(MartOwnerActivity.year_week).all()

    # 주차별 합산
    weekly: dict[str, dict] = {}
    for r in rows:
        w = r.year_week
        if w not in weekly:
            weekly[w] = {
                "year_week": w,
                "display_week": _iso_week_to_display(w),
                "meetings": 0, "calls": 0, "total": 0,
            }
        weekly[w]["meetings"] += r.meeting_count
        weekly[w]["calls"] += r.call_count
        weekly[w]["total"] += r.total_activity

    return {"data": list(weekly.values())}


@router.get("/activity/owner-breakdown")
def owner_activity_breakdown(
    year_week: str | None = Query(None),
    db: Session = Depends(get_db),
):
    """특정 주차 담당자별 활동 상세 (기간 표시 포함)."""
    q = db.query(MartOwnerActivity)
    if year_week:
        target_week = year_week
    else:
        now = datetime.now()
        target_week = f"{now.isocalendar()[0]}-W{now.isocalendar()[1]:02d}"

    q = q.filter(MartOwnerActivity.year_week == target_week)
    by_owner = {r.owner_name: r for r in q.all() if r.owner_name in TEAM_OWNERS}

    # 대시보드 담당자 6명은 활동이 없어도 0으로 표시, 활동 많은 순 정렬
    owner_rows = []
    for name in TEAM_OWNERS:
        r = by_owner.get(name)
        owner_rows.append({
            "owner_name": name,
            "year_week": target_week,
            "meeting_count": r.meeting_count if r else 0,
            "call_count": r.call_count if r else 0,
            "total_activity": r.total_activity if r else 0,
            "call_duration_min": float(r.total_call_duration_min) if r else 0.0,
        })
    owner_rows.sort(key=lambda x: -x["total_activity"])

    # 조회 기간 계산
    today = datetime.now().date()
    date_from = today - timedelta(days=6)
    period_label = f"{date_from.strftime('%Y-%m-%d')} ~ {today.strftime('%Y-%m-%d')} (D-7)"

    return {
        "year_week": target_week,
        "display_week": _iso_week_to_display(target_week),
        "period": period_label,
        "data": owner_rows,
    }


# ═══════════════════════════════════════════════════════════════
# 미처리 리드 (핵심 페인포인트)
# ═══════════════════════════════════════════════════════════════


@router.get("/activity/uncontacted-leads")
def uncontacted_leads(
    owner: str | None = Query(None),
    urgent_only: bool = Query(False),
    limit: int = Query(0, description="0=전체"),
    db: Session = Depends(get_db),
):
    """MQL 미전환 리드 리스트 (MQL 리드 중 연락처에 연결된 딜 없음)."""
    q = db.query(MartUncontactedLead)
    if owner:
        q = q.filter(MartUncontactedLead.owner_name == owner)
    if urgent_only:
        q = q.filter(MartUncontactedLead.is_urgent == True)

    total_count = q.count()
    q = q.order_by(desc(MartUncontactedLead.days_since_created))
    if limit > 0:
        q = q.limit(limit)
    rows = q.all()

    return {
        "count": len(rows),
        "total_count": total_count,
        "data": [
            {
                "hs_object_id": r.hs_object_id,
                "full_name": r.full_name,
                "email": r.email,
                "company": r.company,
                "phone": r.phone,
                "owner_name": r.owner_name,
                "lifecyclestage": r.lifecyclestage,
                "stage_label": LIFECYCLE_LABEL_MAP.get(r.lifecyclestage or "", r.lifecyclestage),
                "lead_status": r.lead_status,
                "source": r.original_source_label,
                "createdate": r.createdate.isoformat() if r.createdate else None,
                "days_since_created": r.days_since_created,
                "is_urgent": r.is_urgent,
            }
            for r in rows
        ],
    }
