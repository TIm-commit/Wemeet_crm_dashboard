from __future__ import annotations

"""Marketing & Activity API 엔드포인트 (PRD 3.2.1, 3.2.3)."""

import json
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.lookups import DEALSTAGE_MAP, HUBSPOT_PORTAL_ID, LIFECYCLE_LABEL_MAP, OWNER_MAP, TEAM_OWNERS
from app.models.mart import MartDailyLeads, MartOwnerActivity, MartUncontactedLead
from app.models.raw import RawCall, RawCallContact, RawCompany, RawContact, RawDeal, RawDealCompany, RawDealContact
from app.models.staging import StgContact, StgDeal
from app.models.sync_metadata import SyncMetadata
from app.services.transform import contact_deal_counts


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
    """마케팅 KPI 요약. 리드 수는 M1 기준(KST 생성일, 내부 계정 제외)."""
    now = datetime.now(KST)
    contacts = [c for c, _n, _s in _year_contacts(db, now.year)]
    if now.month == 1:  # 연초 주간은 전년 12월 말이 섞일 수 있음
        contacts += [c for c, _n, _s in _year_contacts(db, now.year - 1, 12)]
    this_year = [c for c in contacts if c.create_year_month[:4] == str(now.year)]
    # 총 리드: 전체 기간 연락처 (내부 계정 제외)
    total_leads = sum(
        1 for (email,) in db.query(RawContact.email).filter(RawContact.is_archived == False)  # noqa: E712
        if not _is_internal(email)
    )
    total_mql = 0  # MQL은 M2에서 따로 계산

    # MQL: '(가입요청)리드'·'(사용문의)리드' 첫 진입일 (KST), M2와 같은 기준
    mqls = [m["mql_at"] for m in _kpi_dataset(db, now.year)["mqls"]]
    if now.month == 1:
        mqls += [m["mql_at"] for m in _kpi_dataset(db, now.year - 1)["mqls"]]
    cm = now.strftime("%Y-%m")
    cw = now.isocalendar()[:2]

    # 이번 달
    mtd_leads = sum(1 for c in this_year if c.create_year_month == cm)
    mtd_mql = sum(1 for t in mqls if t.strftime("%Y-%m") == cm)

    # 이번 주 (월~일, KST)
    weekly_leads = sum(
        1 for c in contacts
        if datetime.strptime(c.create_date_str, "%Y-%m-%d").isocalendar()[:2] == cw
    )
    weekly_mql = sum(1 for t in mqls if t.isocalendar()[:2] == cw)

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
        "weekly_mql": weekly_mql,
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


# ─── KPI 기준 (2026-12-19 확정, 구글 시트 '지표 기준' 탭과 같은 규칙) ───────────
# - 리드(M1): 그해(KST) 생성된 연락처. 내부 계정(@wemeetmobility.com) 제외. 사람 수.
# - MQL: '(가입요청)리드'·'(사용문의)리드' 단계에 처음 들어온 연락처. 두 진입일 중 이른 날.
#        전년 리드가 올해 처음 MQL이 되면 올해 MQL로 센다(이미 전년에 MQL이면 다시 세지 않음).
# - M2: 올해 MQL 연락처 ÷ 올해 리드 연락처 (사람 ÷ 사람)
# - SQL: MQL 회사에 첫 MQL 이후 AE Deal Pipeline 딜이 새로 생긴 경우 (회사 기준)
# - M3: SQL 회사 ÷ 올해 첫 MQL이 나온 회사 (회사 ÷ 회사)
# 회사 키: 연락처의 연결 회사 → 없으면 연결된 첫 AE 딜의 회사 → 그 딜에 회사가 없으면 "D"+딜ID
#          → 딜도 없으면 "C"+연락처ID(1명 = 1곳). 무료메일·공용 도메인 회사와 우리 회사는 회사가 없는 것으로 본다.
# 딜의 회사 키: 딜의 대표 회사(없으면 첫 연결 회사) → 없으면 "D"+딜ID.

KST = timezone(timedelta(hours=9))
INTERNAL_EMAIL_DOMAIN = "@wemeetmobility.com"
AE_PIPELINE_ID = "1949790931"
MQL_ENTRY_PROPS = (
    "hs_v2_date_entered_3095955138",  # (가입요청)리드
    "hs_v2_date_entered_3097725668",  # (사용문의)리드
)
# 구글 시트 '회사기준_계산'!A5:A20 과 같은 목록
EXCLUDED_COMPANY_IDS = {
    "286948052720",  # nate.com
    "286520028866",  # daum.net
    "286464944882",  # empas.com
    "286949855959",  # paran.com
    "282142801596",  # kakao.com
    "286472055529",  # korea.kr
    "381509898976",  # wemeetmobility.com (우리 회사)
    "275678471915", "381511731933", "381517051584",  # 우리 회사로 병합된 이전 ID
    "381799091929",  # nate.com (2026-12-19 병합 후 새 ID, '네이버'로 등록)
    "381437846205",  # daum.net (2026-12-19 병합 후 새 ID, '주식회사에스테크'로 등록)
}


def _is_internal(email: str | None) -> bool:
    return (email or "").strip().lower().endswith(INTERNAL_EMAIL_DOMAIN)


def _props(raw) -> dict:
    if isinstance(raw, str):
        try:
            return json.loads(raw) or {}
        except ValueError:
            return {}
    return raw or {}


def _to_kst(value) -> datetime | None:
    """HubSpot 날짜(ISO 문자열, ms 숫자, datetime) → KST datetime. 시간대가 없으면 UTC로 본다."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, datetime):
            dt = value
        elif isinstance(value, (int, float)) or str(value).isdigit():
            dt = datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc)
        else:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, OSError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(KST)


def _usable_company(cid) -> str | None:
    cid = str(cid or "").strip()
    return cid if cid.isdigit() and cid not in EXCLUDED_COMPANY_IDS else None


def _kpi_dataset(db: Session, year: int) -> dict:
    """M1·M2·M3 계산에 쓰는 연락처·회사·딜 묶음 (KST 기준)."""
    # AE 파이프라인 딜과 회사 키
    deals: dict[int, dict] = {}
    for did, created, name in db.query(RawDeal.hs_object_id, RawDeal.createdate, RawDeal.dealname).filter(
        RawDeal.is_archived == False, RawDeal.pipeline == AE_PIPELINE_ID  # noqa: E712
    ):
        deals[did] = {"created": _to_kst(created), "name": name, "key": f"D{did}"}
    links: dict[int, list] = {}
    for did, cid, primary, pos in db.query(
        RawDealCompany.deal_id, RawDealCompany.company_id, RawDealCompany.is_primary, RawDealCompany.position
    ):
        if did in deals:
            links.setdefault(did, []).append((not primary, pos, cid))
    for did, lst in links.items():
        lst.sort()
        co = _usable_company(lst[0][2])  # 대표 회사(없으면 첫 회사)가 제외 대상이면 회사 없음
        if co:
            deals[did]["key"] = co
    contact_deals: dict[int, list[int]] = {}
    for did, cid in db.query(RawDealContact.deal_id, RawDealContact.contact_id):
        if did in deals:
            contact_deals.setdefault(cid, []).append(did)

    leads: list[dict] = []
    mqls: list[dict] = []
    for cid, email, created, raw in db.query(
        RawContact.hs_object_id, RawContact.email, RawContact.createdate, RawContact.raw_properties
    ).filter(RawContact.is_archived == False):  # noqa: E712
        if _is_internal(email):
            continue
        p = _props(raw)
        created_kst = _to_kst(created) or _to_kst(p.get("createdate"))
        if created_kst and created_kst.year == year:
            leads.append({"id": cid, "created": created_kst})
        entries = [_to_kst(p.get(k)) for k in MQL_ENTRY_PROPS]
        valid = [e for e in entries if e]
        if not valid:
            continue
        mql_at = min(valid)
        if mql_at.year != year:
            continue
        key = _usable_company(p.get("associatedcompanyid"))
        via = "contact"  # 회사가 정해진 경로 (MQL 근거 탭 표시용)
        if not key:
            linked = sorted(contact_deals.get(cid, []), key=lambda d: (deals[d]["created"] or datetime.max.replace(tzinfo=KST), d))
            key = deals[linked[0]]["key"] if linked else f"C{cid}"
            via = "deal" if linked else "none"
        mqls.append({"id": cid, "mql_at": mql_at, "key": key, "via": via,
                     "signup_at": entries[0], "inquiry_at": entries[1]})

    # MQL 회사: 첫 MQL 시점, SQL = 그 뒤에 생긴 AE 딜
    deals_by_key: dict[str, list[int]] = {}
    for did, d in deals.items():
        deals_by_key.setdefault(d["key"], []).append(did)
    companies: dict[str, dict] = {}
    for m in mqls:
        co = companies.setdefault(m["key"], {"key": m["key"], "first": m["mql_at"], "contacts": []})
        co["first"] = min(co["first"], m["mql_at"])
        co["contacts"].append(m["id"])
    for co in companies.values():
        co["sql_deals"] = [
            did for did in deals_by_key.get(co["key"], [])
            if deals[did]["created"] and deals[did]["created"] >= co["first"]
        ]
        co["is_sql"] = bool(co["sql_deals"])
    return {"leads": leads, "mqls": mqls, "companies": companies, "deals": deals}


def _deal_link_status(db: Session) -> dict:
    """딜-연락처 연결 데이터 상태 (0건이면 화면에 경고)."""
    meta = db.query(SyncMetadata).filter(SyncMetadata.object_type == "deal_contacts").first()
    co_meta = db.query(SyncMetadata).filter(SyncMetadata.object_type == "deal_companies").first()
    return {
        "deal_company_count": db.query(RawDealCompany).count(),
        "deal_company_synced_at": co_meta.last_successful_sync_at.isoformat() if co_meta and co_meta.last_successful_sync_at else None,
        "deal_link_count": db.query(RawDealContact).count(),
        "deal_link_synced_at": meta.last_successful_sync_at.isoformat() if meta and meta.last_successful_sync_at else None,
        "deal_link_error": meta.last_error if meta else None,
    }


def _year_contacts(db: Session, year: int, month: int | None = None):
    """연도(·월, KST) 생성 연락처(내부 계정 제외) + 연결 딜 수 + 딜 연결 여부."""
    q = db.query(StgContact).filter(StgContact.create_year.in_([year - 1, year]))
    contacts = []
    for c in q.order_by(StgContact.createdate).all():
        if _is_internal(c.email):
            continue
        kst = _to_kst(c.createdate)
        if not kst or kst.year != year or (month and kst.month != month):
            continue
        db.expunge(c)  # 아래 표시용 값을 DB에 쓰지 않도록 세션에서 분리
        c.create_date_str = kst.strftime("%Y-%m-%d")  # 한국 시간 기준 표시용
        c.create_year_month = kst.strftime("%Y-%m")
        contacts.append(c)
    deals = contact_deal_counts(db, [c.hs_object_id for c in contacts])
    return [(c, deals.get(c.hs_object_id, 0), deals.get(c.hs_object_id, 0) > 0) for c in contacts]


def _mql_companies(db: Session, year: int) -> list[dict]:
    """M3 근거: 그해 첫 MQL이 나온 회사 목록 + SQL(첫 MQL 이후 AE 딜 생성) 여부."""
    ds = _kpi_dataset(db, year)
    ids = {cid for co in ds["companies"].values() for cid in co["contacts"]}
    stg = {c.hs_object_id: c for c in db.query(StgContact).filter(StgContact.hs_object_id.in_(list(ids)))} if ids else {}
    deal_ids = {d for co in ds["companies"].values() for d in co["sql_deals"]}
    stg_deals = {d.hs_object_id: d for d in db.query(StgDeal).filter(StgDeal.hs_object_id.in_(list(deal_ids)))} if deal_ids else {}
    names = {str(i): n for i, n in db.query(RawCompany.hs_object_id, RawCompany.name)}
    result = []
    for co in ds["companies"].values():
        contacts = sorted(co["contacts"], key=lambda i: next(m["mql_at"] for m in ds["mqls"] if m["id"] == i))
        first_c = stg.get(contacts[0])
        key = co["key"]
        if key.isdigit():
            name = names.get(key) or (first_c.company if first_c else None)
        elif key.startswith("D"):
            name = (ds["deals"].get(int(key[1:]), {}).get("name")) or (first_c.company if first_c else None)
        else:
            name = first_c.company if first_c else None
        stages = []
        for did in co["sql_deals"]:
            sd = stg_deals.get(did)
            stages.append({"stage": (sd.dealstage_label if sd else None) or "(단계 없음)",
                           "dealname": (sd.dealname if sd else ds["deals"][did]["name"]) or ""})
        result.append({
            "company_id": key if key.isdigit() else None,
            "name": (name or "").strip() or "(회사명 없음)",
            "first_mql_date": co["first"].strftime("%Y-%m-%d"),
            "first_mql_ym": co["first"].strftime("%Y-%m"),
            "owner_name": first_c.owner_name if first_c else None,
            "mql_count": len(contacts),
            "mql_names": [(stg[i].full_name or stg[i].email or "(이름 없음)") if i in stg else "(이름 없음)" for i in contacts[:5]],
            "is_sql": co["is_sql"],
            "deal_count": len(co["sql_deals"]),
            "deal_stages": stages,
        })
    return result


@router.get("/marketing/monthly-leads")
def monthly_leads(
    year: int | None = Query(None),
    db: Session = Depends(get_db),
):
    """월별(1~12월, KST) 리드·MQL·SQL과 M1·M2·M3. 기준은 파일 위쪽 'KPI 기준' 주석 참고."""
    target_year = year or datetime.now(KST).year

    months = {
        m: {"month": m, "year_month": f"{target_year}-{m:02d}",
            "lead_count": 0, "mql_count": 0, "sql_count": 0, "channels": {},
            "mql_contact_count": 0, "co_mql": 0, "co_sql": 0, "co_mql_contacts": 0}
        for m in range(1, 13)
    }
    # M1: 생성월 기준 리드 (딜 연결 여부는 기존 '딜 없음 / 딜카드 연결' 막대용)
    for c, _n, is_sql in _year_contacts(db, target_year):
        row = months[int(c.create_year_month[5:7])]
        row["lead_count"] += 1
        row["mql_count"] += 1
        row["sql_count"] += int(is_sql)
        ch = c.original_source_label or "(미입력)"  # 연락처 '유입 채널'
        row["channels"][ch] = row["channels"].get(ch, 0) + 1

    ds = _kpi_dataset(db, target_year)
    # M2 분자: MQL 진입월 기준 MQL 연락처
    for m in ds["mqls"]:
        months[m["mql_at"].month]["mql_contact_count"] += 1
    # M3: 첫 MQL월 기준 회사
    for co in ds["companies"].values():
        row = months[co["first"].month]
        row["co_mql"] += 1
        row["co_sql"] += int(co["is_sql"])
        row["co_mql_contacts"] += len(co["contacts"])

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
    # M3 경로별 (가입요청 / 사용문의): 그 경로로 MQL이 된 회사 중 그 경로 첫 진입 이후 AE 딜이 생긴 회사
    path_rates = {}
    deals_by_key: dict[str, list] = {}
    for d in ds["deals"].values():
        deals_by_key.setdefault(d["key"], []).append(d["created"])
    for label, field in (("signup", "signup_at"), ("inquiry", "inquiry_at")):
        first: dict[str, datetime] = {}
        for m in ds["mqls"]:
            t = m[field]
            if t and t.year == target_year:
                first[m["key"]] = min(first.get(m["key"], t), t)
        sql = sum(1 for k, t in first.items() if any(c and c >= t for c in deals_by_key.get(k, [])))
        path_rates[label] = {"mql_companies": len(first), "sql_companies": sql, "rate": pct(sql, len(first))}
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
        "co_mql_contacts": sum(r["co_mql_contacts"] for r in data),
        "m3_by_path": path_rates,
        "unknown_company_mql": 0,  # 새 기준에서는 회사 없는 MQL도 1명 = 1곳으로 센다
        **_deal_link_status(db),
    }


# ─── 2027 KPI (구글 시트 'KPI지표' 1번 항목) S1~S4·D1·D2 ────────────────────────
# - S1: 올해 AE 딜이 생긴 회사 중 올해 딜이 지금 Closed Won인 회사 ÷ 올해 AE 딜이 생긴 회사
# - S2: 올해(KST) 마감된 AE Closed Won 딜의 평균 소요일 (마감일 - 생성일, 음수는 0일 = HubSpot days_to_close)
# - S3: 올해 딜이 생긴 회사 중 올해 딜이 지금 4~7단계(Opportunity·Proposal·Negotiation·Closed Won)인 회사 ÷ 올해 딜이 생긴 회사
# - S4: AE 파이프라인 진행 중 딜의 금액 × 단계 확률(0~1) 합계 (현재 시점)
# - D1: 올해 MQL 연락처의 MQL 진입 → 그 뒤 첫 통화까지 평균 시간 (스코어링별 컨택시간 기준은 스코어링 확정 후 적용)
# - D2: 올해 MQL 연락처 중 MQL 이후 '연결됨' 통화가 있는 연락처 ÷ 올해 MQL 연락처
STAGE_CLOSED_WON = "3086037740"
STAGES_4_TO_7 = {"3086037736", "3086037738", "3086037739", "3086037740"}
CALL_CONNECTED = "f240bbac-87c9-4f6e-bf70-924b57d47db7"
# AE 파이프라인 1~7단계 순서 (QL → Closed Won). 회사별 '가장 높은 단계' 표시용
AE_STAGE_ORDER = ["3086037734", "3086037735", "3086037737", "3086037736", "3086037738", "3086037739", "3086037740"]


@router.get("/marketing/kpi-sales")
def kpi_sales(
    year: int | None = Query(None),
    db: Session = Depends(get_db),
):
    """2027 KPI S1·S2·S3·S4·D1·D2 (기준은 바로 위 주석). details = 카드 클릭 팝업용 근거 목록."""
    target_year = year or datetime.now(KST).year
    ds = _kpi_dataset(db, target_year)
    deal_key = {did: d["key"] for did, d in ds["deals"].items()}
    day = lambda d: d.strftime("%Y-%m-%d") if d else None  # noqa: E731
    dtm = lambda d: d.strftime("%Y-%m-%d %H:%M") if d else None  # noqa: E731
    stage_rank = {sid: i for i, sid in enumerate(AE_STAGE_ORDER)}

    # 딜 상태 (AE 파이프라인)
    s4_rows: list[dict] = []
    s2_rows: list[dict] = []
    year_companies: dict[str, dict] = {}
    for did, name, stage, created, closed, amount, prob, is_closed, owner in db.query(
        RawDeal.hs_object_id, RawDeal.dealname, RawDeal.dealstage, RawDeal.createdate, RawDeal.closedate,
        RawDeal.amount, RawDeal.hs_deal_stage_probability, RawDeal.hs_is_closed, RawDeal.hubspot_owner_id,
    ).filter(RawDeal.is_archived == False, RawDeal.pipeline == AE_PIPELINE_ID):  # noqa: E712
        c_kst, cl_kst = _to_kst(created), _to_kst(closed)
        label = DEALSTAGE_MAP.get(stage or "", stage or "-")
        own = OWNER_MAP.get(str(owner or ""), "")
        if not is_closed:
            amt, pr = float(amount or 0), float(prob or 0)
            s4_rows.append({"id": str(did), "name": name or "", "owner": own, "stage": label,
                            "amount": amt, "prob": round(pr * 100), "weighted": amt * pr})
        if stage == STAGE_CLOSED_WON and cl_kst and cl_kst.year == target_year and c_kst:
            raw = (cl_kst - c_kst).total_seconds() / 86400
            s2_rows.append({"id": str(did), "name": name or "", "owner": own, "created": day(c_kst),
                            "closed": day(cl_kst), "days": round(max(0.0, raw), 1), "clamped": raw < 0})
        if c_kst and c_kst.year == target_year:
            key = deal_key.get(did, f"D{did}")
            co = year_companies.setdefault(key, {"won": False, "adv": False, "deals": [], "top": -1, "first": None})
            if co["first"] is None or (c_kst, did) < co["first"][:2]:
                co["first"] = (c_kst, did, own)  # 회사 담당자 = 올해 첫 딜 담당자
            co["won"] |= stage == STAGE_CLOSED_WON
            co["adv"] |= stage in STAGES_4_TO_7
            co["top"] = max(co["top"], stage_rank.get(stage, -1))
            co["deals"].append({"id": str(did), "name": name or "", "stage": label, "owner": own, "created": day(c_kst)})

    n_co = len(year_companies)
    s1_num = sum(1 for c in year_companies.values() if c["won"])
    s3_num = sum(1 for c in year_companies.values() if c["adv"])
    s4_sum = sum(r["weighted"] for r in s4_rows)
    won_days = [r["days"] for r in s2_rows]

    # 회사 이름
    co_ids = [int(k) for k in year_companies if k.isdigit()]
    co_names = {str(i): n for i, n in db.query(RawCompany.hs_object_id, RawCompany.name).filter(RawCompany.hs_object_id.in_(co_ids))} if co_ids else {}
    company_rows = []
    for key, co in year_companies.items():
        if key.isdigit():
            nm = co_names.get(key) or "(회사명 없음)"
        else:
            nm = f"(회사 미연결) {co['deals'][0]['name']}"
        top = AE_STAGE_ORDER[co["top"]] if co["top"] >= 0 else None
        company_rows.append({"key": key, "company_id": key if key.isdigit() else None, "name": nm,
                             "owner": co["first"][2] if co["first"] else "",
                             "won": co["won"], "adv": co["adv"],
                             "top_stage": DEALSTAGE_MAP.get(top, "Lost·Pending") if top else "Lost·Pending",
                             "deals": sorted(co["deals"], key=lambda d: d["created"] or "", reverse=True)})
    company_rows.sort(key=lambda r: (not r["won"], not r["adv"], r["name"]))

    # 통화 (MQL 연락처에 연결된 통화)
    mql_at = {m["id"]: m["mql_at"] for m in ds["mqls"]}
    calls_by_contact: dict[int, list] = {}
    if mql_at:
        for cid, ts, disp in (
            db.query(RawCallContact.contact_id, RawCall.hs_timestamp, RawCall.hs_call_disposition)
            .join(RawCall, RawCall.hs_object_id == RawCallContact.call_id)
            .filter(RawCall.is_archived == False)  # noqa: E712
        ):
            if cid in mql_at:
                t = _to_kst(ts)
                if t and t >= mql_at[cid]:
                    calls_by_contact.setdefault(cid, []).append((t, disp))
    d1_hours = [
        (min(t for t, _ in lst) - mql_at[cid]).total_seconds() / 3600
        for cid, lst in calls_by_contact.items()
    ]
    d2_num = sum(1 for lst in calls_by_contact.values() if any(d == CALL_CONNECTED for _, d in lst))
    calls_all = sum(len(lst) for lst in calls_by_contact.values())
    calls_conn = sum(1 for lst in calls_by_contact.values() for _, d in lst if d == CALL_CONNECTED)
    link_meta = db.query(SyncMetadata).filter_by(object_type="call_contacts").first()

    # MQL 연락처 목록 (D1·D2 근거)
    mql_rows = []
    if mql_at:
        people = {cid: (fn, ln, co) for cid, fn, ln, co in db.query(
            RawContact.hs_object_id, RawContact.firstname, RawContact.lastname, RawContact.company
        ).filter(RawContact.hs_object_id.in_(list(mql_at)))}
        for cid, at in mql_at.items():
            fn, ln, co = people.get(cid, ("", "", ""))
            lst = sorted(calls_by_contact.get(cid, []))
            first = lst[0][0] if lst else None
            mql_rows.append({
                "id": str(cid), "name": (f"{ln or ''}{fn or ''}").strip() or "(이름 없음)", "company": (co or "").strip(),
                "mql_at": dtm(at), "first_call": dtm(first),
                "hours": round((first - at).total_seconds() / 3600, 1) if first else None,
                "calls": len(lst), "connected": sum(1 for _, d in lst if d == CALL_CONNECTED),
            })
        mql_rows.sort(key=lambda r: r["mql_at"] or "", reverse=True)

    def pct(n, d):
        return round(n / d * 100, 1) if d else None

    # 담당자별 S1~S4 (S1·S3 = 회사의 올해 첫 딜 담당자, S2·S4 = 딜 담당자)
    owners: dict[str, dict] = {}
    blank = lambda: {"co": 0, "won": 0, "adv": 0, "days": [], "s4": 0.0, "s4n": 0}  # noqa: E731
    for r in company_rows:
        o = owners.setdefault(r["owner"] or "(담당자 없음)", blank())
        o["co"] += 1; o["won"] += r["won"]; o["adv"] += r["adv"]  # noqa: E702
    for r in s2_rows:
        owners.setdefault(r["owner"] or "(담당자 없음)", blank())["days"].append(r["days"])
    for r in s4_rows:
        o = owners.setdefault(r["owner"] or "(담당자 없음)", blank())
        o["s4"] += r["weighted"]; o["s4n"] += 1  # noqa: E702
    order = {n: i for i, n in enumerate(TEAM_OWNERS)}
    by_owner = [{
        "owner": n,
        "S1": {"value": pct(o["won"], o["co"]), "num": o["won"], "den": o["co"]},
        "S2": {"value": round(sum(o["days"]) / len(o["days"]), 1) if o["days"] else None, "num": len(o["days"])},
        "S3": {"value": pct(o["adv"], o["co"]), "num": o["adv"], "den": o["co"]},
        "S4": {"value": round(o["s4"]), "num": o["s4n"]},
    } for n, o in sorted(owners.items(), key=lambda kv: (kv[0] not in order, order.get(kv[0], 0), -kv[1]["s4"]))]

    return {
        "year": target_year,
        "portal_id": HUBSPOT_PORTAL_ID,
        "S1": {"value": pct(s1_num, n_co), "num": s1_num, "den": n_co},
        "S2": {"value": round(sum(won_days) / len(won_days), 1) if won_days else None, "num": len(won_days)},
        "S3": {"value": pct(s3_num, n_co), "num": s3_num, "den": n_co},
        "S4": {"value": round(s4_sum), "num": len(s4_rows)},
        "D1": {"value": round(sum(d1_hours) / len(d1_hours), 1) if d1_hours else None,
               "num": len(d1_hours), "den": len(mql_at)},
        "D2": {"value": pct(d2_num, len(mql_at)), "num": d2_num, "den": len(mql_at),
               "call_rate": pct(calls_conn, calls_all), "calls": calls_all, "calls_connected": calls_conn},
        "call_links_synced": bool(link_meta and link_meta.last_successful_sync_at),
        "by_owner": by_owner,
        "details": {
            "companies": company_rows,
            "won_deals": sorted(s2_rows, key=lambda r: r["closed"] or "", reverse=True),
            "open_deals": sorted(s4_rows, key=lambda r: -r["weighted"]),
            "mqls": mql_rows,
        },
    }


@router.get("/marketing/mql-leads")
def mql_leads(
    year: int | None = Query(None),
    month: int | None = Query(None),
    db: Session = Depends(get_db),
):
    """M3 근거: 첫 MQL이 나온 회사 목록 + SQL(딜카드) 여부. month 생략 시 연도 전체."""
    target_year = year or datetime.now(KST).year
    companies = _mql_companies(db, target_year)
    rows = []
    for co in companies:
        ym = co["first_mql_ym"] or ""
        if ym[:4] != str(target_year) or (month and int(ym[5:7]) != month):
            continue
        rows.append({**co, "month": int(ym[5:7])})
    rows.sort(key=lambda r: r["first_mql_date"])
    return {"year": target_year, "month": month, "portal_id": HUBSPOT_PORTAL_ID, "data": rows}


@router.get("/marketing/mql-raw")
def mql_raw(
    year: int | None = Query(None),
    db: Session = Depends(get_db),
):
    """MQL 근거 탭: 그해 MQL 연락처(좌)와 MQL 회사(우). 회사별로 묶어 같은 줄에 나란히 보이도록 회사 단위 그룹으로 반환."""
    target_year = year if isinstance(year, int) else datetime.now(KST).year
    ds = _kpi_dataset(db, target_year)
    mq = {m["id"]: m for m in ds["mqls"]}
    stg = {c.hs_object_id: c for c in db.query(StgContact).filter(StgContact.hs_object_id.in_(list(mq)))} if mq else {}
    deal_ids = {d for co in ds["companies"].values() for d in co["sql_deals"]}
    stg_deals = {d.hs_object_id: d for d in db.query(StgDeal).filter(StgDeal.hs_object_id.in_(list(deal_ids)))} if deal_ids else {}
    co_ids = [int(k) for k in ds["companies"] if k.isdigit()]
    names = {str(i): n for i, n in db.query(RawCompany.hs_object_id, RawCompany.name).filter(RawCompany.hs_object_id.in_(co_ids))} if co_ids else {}
    day = lambda t: t.strftime("%Y-%m-%d") if t else None  # noqa: E731

    # 최근일 순: 1순위 MQL 진입일(묶음의 가장 최근 MQL, 날짜 단위), 2순위 SQL 딜 생성일(가장 최근), 둘 다 내림차순
    def recent_key(c):
        last_mql = max(mq[i]["mql_at"] for i in c["contacts"])
        last_sql = max((ds["deals"][d]["created"] for d in c["sql_deals"] if ds["deals"][d]["created"]), default=None)
        return (last_mql.date(), last_sql.timestamp() if last_sql else 0, last_mql, c["key"])

    groups = []
    for co in sorted(ds["companies"].values(), key=recent_key, reverse=True):
        cids = sorted(co["contacts"], key=lambda i: (mq[i]["mql_at"], i), reverse=True)
        first_c = stg.get(cids[0])
        key = co["key"]
        if key.isdigit():
            kind, name = "HubSpot 회사", names.get(key) or (first_c.company if first_c else None)
        elif key.startswith("D"):
            kind, name = "딜 기준 (회사 미연결)", ds["deals"].get(int(key[1:]), {}).get("name")
        else:
            kind, name = "회사 없음 (1명 = 1곳)", first_c.company if first_c else None
        contacts = []
        for i in cids:
            m, c = mq[i], stg.get(i)
            sig, inq = m["signup_at"], m["inquiry_at"]
            contacts.append({
                "id": str(i),
                "name": ((c.full_name or "").strip() if c else "") or "(이름 없음)",
                "company": ((c.company or "").strip() if c else "") or None,
                "owner": c.owner_name if c else None,
                "mql_date": day(m["mql_at"]),
                "signup_date": day(sig), "inquiry_date": day(inq),
                "via": m["via"],
            })
        deals = []
        for did in sorted(co["sql_deals"], key=lambda d: ds["deals"][d]["created"], reverse=True):
            sd = stg_deals.get(did)
            deals.append({"id": str(did), "name": (sd.dealname if sd else ds["deals"][did]["name"]) or "",
                          "stage": (sd.dealstage_label if sd else None) or "(단계 없음)",
                          "created": day(ds["deals"][did]["created"])})
        groups.append({
            "key": key, "company_id": key if key.isdigit() else None, "kind": kind,
            "name": (name or "").strip() or "(회사명 없음)",
            "first_mql_date": day(co["first"]), "mql_count": len(cids),
            "is_sql": co["is_sql"], "deals": deals, "contacts": contacts,
        })
    return {
        "year": target_year, "portal_id": HUBSPOT_PORTAL_ID, "groups": groups,
        "total_contacts": sum(len(g["contacts"]) for g in groups),
        "total_companies": len(groups), "total_sql": sum(1 for g in groups if g["is_sql"]),
    }


@router.get("/marketing/channel-leads")
def channel_leads(
    year_month: str | None = Query(None),
    year: int | None = Query(None),
    db: Session = Depends(get_db),
):
    """채널별 리드 생성 수. year·year_month를 주면 M1 기준(KST 생성일, 내부 계정 제외)으로 센다."""
    if year_month or isinstance(year, int):  # 함수로 직접 부를 때 기본값(Query 객체)은 무시
        y = int(year_month[:4]) if year_month else year
        m = int(year_month[5:7]) if year_month else None
        by_ch: dict[str, int] = {}
        for c, _n, _s in _year_contacts(db, y, m):
            ch = c.original_source_label or "(미입력)"
            by_ch[ch] = by_ch.get(ch, 0) + 1
        return {"data": [{"source": k, "lead_count": v, "mql_count": 0, "mql_rate": 0}
                         for k, v in sorted(by_ch.items(), key=lambda x: -x[1])]}

    q = db.query(MartDailyLeads)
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
