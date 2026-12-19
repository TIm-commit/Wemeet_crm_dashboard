from __future__ import annotations

"""Marketing & Activity API 엔드포인트 (PRD 3.2.1, 3.2.3)."""

import json
import re
import unicodedata
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.lookups import HUBSPOT_PORTAL_ID, LIFECYCLE_LABEL_MAP, TEAM_OWNERS
from app.models.mart import MartDailyLeads, MartOwnerActivity, MartUncontactedLead
from app.models.raw import RawCompany, RawContact, RawDealContact
from app.models.staging import StgContact
from app.models.sync_metadata import SyncMetadata
from app.services.transform import MQL_STAGES, contact_deal_counts, contact_deal_stages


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


# ─── M3: 회사 기준 MQL → SQL ─────────────────────────────────────
_CORP_MARKS = [r"\(주\)", "㈜", "주식회사", r"\(유\)", "유한회사"]


def _norm_company(name: str | None) -> str:
    """연결 회사가 없는 연락처용: 회사명 텍스트를 표기 차이 없이 비교하기 위한 키."""
    s = unicodedata.normalize("NFKC", name or "").strip()
    m = re.match(r"^\s*\[([^\]]*)\]\s*(.*)$", s)
    if m:
        s = m.group(2) or m.group(1)
    s = s.lower()
    for mark in _CORP_MARKS:
        s = re.sub(mark, "", s)
    return re.sub(r"[\s\.\,\-\_\(\)\[\]'\"·&/]", "", s)


def _contact_company_ids(db: Session) -> dict:
    """연락처 ID → HubSpot 연결 회사 ID (associatedcompanyid)."""
    out = {}
    for cid, props in db.query(RawContact.hs_object_id, RawContact.raw_properties).filter(
        RawContact.is_archived == False  # noqa: E712
    ):
        if isinstance(props, str):
            try:
                props = json.loads(props)
            except ValueError:
                props = {}
        value = (props or {}).get("associatedcompanyid")
        if value:
            out[cid] = str(value)
    return out


def _mql_companies(db: Session) -> tuple[list[dict], int]:
    """첫 MQL이 나온 회사 목록 (전체 기간).

    - MQL: lifecycle이 MQL 이상인 연락처
    - 회사: 연락처의 연결 회사, 없으면 회사명 텍스트(표기 차이 무시)
    - 첫 MQL 시점: 그 회사 MQL 연락처 중 가장 먼저 생성된 연락처의 생성일
    - SQL: 그 회사 연락처 중 딜카드와 연결된 연락처가 있음
    반환: (회사 목록, 회사를 알 수 없는 MQL 연락처 수)
    """
    comp_ids = _contact_company_ids(db)
    names = {str(i): n for i, n in db.query(RawCompany.hs_object_id, RawCompany.name)}
    deal_cnt = contact_deal_counts(db)
    comps: dict[str, dict] = {}
    unknown = 0
    for c in db.query(StgContact).all():
        is_mql = c.lifecyclestage in MQL_STAGES
        cid = comp_ids.get(c.hs_object_id)
        key = f"id:{cid}" if cid else (f"name:{_norm_company(c.company)}" if _norm_company(c.company) else None)
        if not key:
            unknown += int(is_mql)
            continue
        co = comps.setdefault(key, {
            "company_id": cid, "name": names.get(cid) or (c.company or "").strip() or "(회사명 없음)",
            "mql": [], "deal_contacts": [],
        })
        if is_mql and c.create_date_str:
            co["mql"].append(c)
        if deal_cnt.get(c.hs_object_id):
            co["deal_contacts"].append(c.hs_object_id)

    stages = contact_deal_stages(db, [x for co in comps.values() if co["mql"] for x in co["deal_contacts"]])
    result = []
    for co in comps.values():
        if not co["mql"]:
            continue
        co["mql"].sort(key=lambda c: c.create_date_str)
        first = co["mql"][0]
        deals: dict[str, str] = {}
        for x in co["deal_contacts"]:
            for d in stages.get(x, []):
                deals.setdefault(d["dealname"] or "", d["stage"])
        result.append({
            "company_id": co["company_id"],
            "name": co["name"],
            "first_mql_date": first.create_date_str,
            "first_mql_ym": first.create_year_month,
            "owner_name": first.owner_name,
            "mql_count": len(co["mql"]),
            "mql_names": [c.full_name or c.email or "(이름 없음)" for c in co["mql"][:5]],
            "is_sql": bool(co["deal_contacts"]),
            "deal_count": len(deals),
            "deal_stages": [{"stage": st, "dealname": nm} for nm, st in deals.items()],
        })
    return result, unknown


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
    for row in months.values():
        row.update({"mql_contact_count": 0, "co_mql": 0, "co_sql": 0, "co_mql_contacts": 0})
    for c, _n, is_sql in _year_contacts(db, target_year):
        if not c.create_year_month:
            continue
        row = months[int(c.create_year_month[5:7])]
        row["lead_count"] += 1
        row["mql_count"] += 1
        row["sql_count"] += int(is_sql)
        row["mql_contact_count"] += int(c.lifecyclestage in MQL_STAGES)  # M2: lifecycle MQL 이상
        ch = c.original_source_label or "(미입력)"  # 연락처 '유입 채널'
        row["channels"][ch] = row["channels"].get(ch, 0) + 1

    # M3: 첫 MQL이 나온 월 기준 회사 수 / 그중 SQL(딜카드) 회사 수
    companies, unknown_mql = _mql_companies(db)
    for co in companies:
        ym = co["first_mql_ym"] or ""
        if ym[:4] != str(target_year):
            continue
        row = months[int(ym[5:7])]
        row["co_mql"] += 1
        row["co_sql"] += int(co["is_sql"])
        row["co_mql_contacts"] += co["mql_count"]

    def pct(a, b):
        return round(a / b * 100, 1) if b else None

    data = []
    for row in months.values():
        row["sql_rate"] = pct(row["sql_count"], row["mql_count"])
        row["lead_mql_rate"] = pct(row["mql_contact_count"], row["lead_count"])  # M2
        row["co_rate"] = pct(row["co_sql"], row["co_mql"])  # M3
        row["co_avg_mql"] = round(row["co_mql_contacts"] / row["co_mql"], 1) if row["co_mql"] else None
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
        # M2 / M3 연간 합계
        "total_mql_contacts": sum(r["mql_contact_count"] for r in data),
        "total_lead_mql_rate": pct(sum(r["mql_contact_count"] for r in data), sum(r["lead_count"] for r in data)),
        "total_co_mql": sum(r["co_mql"] for r in data),
        "total_co_sql": sum(r["co_sql"] for r in data),
        "total_co_rate": pct(sum(r["co_sql"] for r in data), sum(r["co_mql"] for r in data)),
        "unknown_company_mql": unknown_mql,
        **_deal_link_status(db),
    }


@router.get("/marketing/mql-leads")
def mql_leads(
    year: int | None = Query(None),
    month: int | None = Query(None),
    db: Session = Depends(get_db),
):
    """M3 근거: 첫 MQL이 나온 회사 목록 + SQL(딜카드) 여부. month 생략 시 연도 전체."""
    target_year = year or datetime.now().year
    companies, _unknown = _mql_companies(db)
    rows = []
    for co in companies:
        ym = co["first_mql_ym"] or ""
        if ym[:4] != str(target_year) or (month and int(ym[5:7]) != month):
            continue
        rows.append({**co, "month": int(ym[5:7])})
    rows.sort(key=lambda r: r["first_mql_date"])
    return {"year": target_year, "month": month, "portal_id": HUBSPOT_PORTAL_ID, "data": rows}


@router.get("/marketing/channel-leads")
def channel_leads(
    year_month: str | None = Query(None),
    year: int | None = Query(None),
    db: Session = Depends(get_db),
):
    """채널별 리드 생성 수 + MQL 전환율. year를 주면 그해 생성 리드만."""
    q = db.query(MartDailyLeads)
    if year_month:
        q = q.filter(MartDailyLeads.year_month == year_month)
    elif isinstance(year, int):  # 함수로 직접 부를 때 기본값(Query 객체)은 무시
        q = q.filter(MartDailyLeads.year_month.like(f"{year}-%"))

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
