from __future__ import annotations

"""대시보드 API 엔드포인트 - Mart 데이터를 JSON으로 반환."""

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.lookups import DEALSTAGE_MAP, HUBSPOT_PORTAL_ID, TEAM_OWNERS
from app.models.mart import MartMonthlyRevenue, MartOwnerPotentialRevenue
from app.models.raw import RawDeal, RawDealStageHistory
from app.models.staging import StgDeal
from app.models.sync_metadata import SyncMetadata

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


# ─── Growth & Alerts ─────────────────────────────────────────────


@router.get("/growth")
def get_growth_rates_api(db: Session = Depends(get_db)):
    """WoW/MoM 성장률 + 스냅샷 이력."""
    from app.services.snapshots import get_growth_rates
    return get_growth_rates()


@router.get("/deal-alerts")
def get_deal_alerts(
    alert_type: str | None = Query(None),
    db: Session = Depends(get_db),
):
    """부정적 신호 Deal 리스트."""
    from app.models.mart import MartDealAlert
    q = db.query(MartDealAlert)
    if alert_type:
        q = q.filter(MartDealAlert.alert_type == alert_type)
    rows = q.order_by(MartDealAlert.detected_at.desc()).all()
    return {
        "count": len(rows),
        "stage_regression": sum(1 for r in rows if r.alert_type == "stage_regression"),
        "amount_decrease": sum(1 for r in rows if r.alert_type == "amount_decrease"),
        "data": [
            {
                "hs_object_id": r.hs_object_id,
                "dealname": r.dealname,
                "owner_name": r.owner_name,
                "product_type": r.product_type,
                "alert_type": r.alert_type,
                "prev_stage": r.prev_stage,
                "curr_stage": r.curr_stage,
                "prev_amount": float(r.prev_amount or 0),
                "curr_amount": float(r.curr_amount or 0),
                "change_description": r.change_description,
            }
            for r in rows
        ],
    }


@router.post("/snapshot")
def trigger_snapshot():
    """수동 스냅샷 생성."""
    from app.services.snapshots import take_weekly_snapshot
    take_weekly_snapshot()
    return {"status": "ok"}


# ─── Executive Summary ───────────────────────────────────────────


@router.get("/summary")
def get_executive_summary(db: Session = Depends(get_db)):
    """총 매출, 파이프라인 현황, 핵심 KPI 요약."""
    # 총 Closed Won 매출
    revenue_rows = db.query(MartMonthlyRevenue).all()
    total_revenue = sum(float(r.total_amount) for r in revenue_rows)
    total_won_deals = sum(r.deal_count for r in revenue_rows)

    # 올해 매출
    current_year = datetime.now().year
    ytd_rows = [r for r in revenue_rows if r.year == current_year]
    ytd_revenue = sum(float(r.total_amount) for r in ytd_rows)
    ytd_deals = sum(r.deal_count for r in ytd_rows)

    # 이번 달 매출
    current_month = f"{current_year}-{datetime.now().month:02d}"
    mtd_rows = [r for r in revenue_rows if r.year_month == current_month]
    mtd_revenue = sum(float(r.total_amount) for r in mtd_rows)

    # 파이프라인 (잠재매출)
    potential_rows = db.query(MartOwnerPotentialRevenue).all()
    total_pipeline = sum(float(r.total_amount) for r in potential_rows)
    total_weighted = sum(float(r.weighted_amount) for r in potential_rows)
    open_deals = sum(r.deal_count for r in potential_rows)

    # 최종 동기화 시각
    sync_meta = db.query(SyncMetadata).filter_by(object_type="deals").first()
    last_sync = sync_meta.last_successful_sync_at.isoformat() if sync_meta and sync_meta.last_successful_sync_at else None

    return {
        "total_revenue": total_revenue,
        "total_won_deals": total_won_deals,
        "ytd_revenue": ytd_revenue,
        "ytd_deals": ytd_deals,
        "mtd_revenue": mtd_revenue,
        "current_month": current_month,
        "total_pipeline": total_pipeline,
        "total_weighted_pipeline": total_weighted,
        "open_deals": open_deals,
        "last_sync_at": last_sync,
    }


# ─── 월별 매출 추이 ─────────────────────────────────────────────


@router.get("/monthly-revenue")
def get_monthly_revenue(
    owner: str | None = Query(None),
    product: str | None = Query(None),
    year: int | None = Query(None),
    db: Session = Depends(get_db),
):
    """월별 Closed Won 매출 - 제품별 stacked breakdown."""
    q = db.query(MartMonthlyRevenue)
    if owner:
        q = q.filter(MartMonthlyRevenue.owner_name == owner)
    if product:
        q = q.filter(MartMonthlyRevenue.product_type == product)
    if year:
        q = q.filter(MartMonthlyRevenue.year == year)

    rows = q.order_by(MartMonthlyRevenue.year_month).all()

    # 월별 + 제품별 breakdown
    months_set: set[str] = set()
    products_set: set[str] = set()
    grid: dict[tuple, float] = {}
    for r in rows:
        ym = r.year_month
        prod = r.product_type or "(미지정)"
        months_set.add(ym)
        products_set.add(prod)
        grid[(ym, prod)] = grid.get((ym, prod), 0) + float(r.total_amount)

    months = sorted(months_set)
    products = sorted(products_set)

    datasets = []
    for prod in products:
        datasets.append({
            "product": prod,
            "amounts": [grid.get((m, prod), 0) for m in months],
        })

    return {
        "months": months,
        "datasets": datasets,
        "filters": {"owner": owner, "product": product, "year": year},
    }


# ─── 담당자별 성과 ──────────────────────────────────────────────


@router.get("/owner-performance")
def get_owner_performance(
    year: int | None = Query(None),
    db: Session = Depends(get_db),
):
    """담당자별 확보매출 + 잠재매출 - 제품별 breakdown 포함."""
    target_year = year or datetime.now().year

    # 확보매출 (Closed Won)
    rev_rows = db.query(MartMonthlyRevenue).filter(
        MartMonthlyRevenue.year == target_year
    ).all()

    won_by_owner: dict[str, dict] = {}
    # 제품별 stacked 데이터
    owner_product_won: dict[tuple, float] = {}
    for r in rev_rows:
        name = r.owner_name or "(미지정)"
        prod = r.product_type or "(미지정)"
        if name not in won_by_owner:
            won_by_owner[name] = {"won_amount": 0, "won_deals": 0}
        won_by_owner[name]["won_amount"] += float(r.total_amount)
        won_by_owner[name]["won_deals"] += r.deal_count
        owner_product_won[(name, prod)] = owner_product_won.get((name, prod), 0) + float(r.total_amount)

    # 잠재매출 (Open)
    pot_rows = db.query(MartOwnerPotentialRevenue).filter(
        MartOwnerPotentialRevenue.year == target_year
    ).all()

    pipe_by_owner: dict[str, dict] = {}
    for r in pot_rows:
        name = r.owner_name or "(미지정)"
        if name not in pipe_by_owner:
            pipe_by_owner[name] = {"pipeline_amount": 0, "weighted_amount": 0, "open_deals": 0}
        pipe_by_owner[name]["pipeline_amount"] += float(r.total_amount)
        pipe_by_owner[name]["weighted_amount"] += float(r.weighted_amount)
        pipe_by_owner[name]["open_deals"] += r.deal_count

    # 통합 (대시보드 담당자 목록 기준, 지정 순서 유지)
    owners = list(TEAM_OWNERS)
    result = []
    for name in owners:
        w = won_by_owner.get(name, {"won_amount": 0, "won_deals": 0})
        p = pipe_by_owner.get(name, {"pipeline_amount": 0, "weighted_amount": 0, "open_deals": 0})
        result.append({
            "owner_name": name,
            "won_amount": w["won_amount"],
            "won_deals": w["won_deals"],
            "pipeline_amount": p["pipeline_amount"],
            "weighted_amount": p["weighted_amount"],
            "open_deals": p["open_deals"],
        })

    # 제품별 stacked 데이터
    products = sorted({k[1] for k in owner_product_won if k[0] in owners})
    stacked_datasets = []
    for prod in products:
        stacked_datasets.append({
            "product": prod,
            "amounts": [owner_product_won.get((o, prod), 0) for o in owners],
        })

    return {
        "year": target_year,
        "data": result,
        "owners": owners,
        "stacked_datasets": stacked_datasets,
    }


# ─── 제품별 매출 ────────────────────────────────────────────────


@router.get("/product-revenue")
def get_product_revenue(
    year: int | None = Query(None),
    db: Session = Depends(get_db),
):
    """제품별 확보매출 집계."""
    target_year = year or datetime.now().year

    rows = db.query(MartMonthlyRevenue).filter(
        MartMonthlyRevenue.year == target_year
    ).all()

    by_product: dict[str, dict] = {}
    for r in rows:
        name = r.product_type or "(미지정)"
        if name not in by_product:
            by_product[name] = {"total_amount": 0, "deal_count": 0}
        by_product[name]["total_amount"] += float(r.total_amount)
        by_product[name]["deal_count"] += r.deal_count

    return {
        "year": target_year,
        "data": [
            {"product": k, **v}
            for k, v in sorted(by_product.items(), key=lambda x: -x[1]["total_amount"])
        ],
    }


# ─── 파이프라인 퍼널 ────────────────────────────────────────────


@router.get("/pipeline-funnel")
def get_pipeline_funnel(
    year: int | None = Query(None),
    owner: str | None = Query(None),
    db: Session = Depends(get_db),
):
    """단계별 파이프라인 퍼널 - Closed Won 포함, 제품별 breakdown, 담당자 필터."""
    target_year = year or datetime.now().year

    stage_order = {
        "Qualified Lead": 1, "Discovery": 2, "Appointment": 3,
        "Opportunity": 4, "Proposal": 5, "Negotiation": 6,
        "Closed Won": 7, "Pending": 0, "Lost": -1,
    }

    q = db.query(StgDeal).filter(
        (StgDeal.close_year == target_year) | (StgDeal.create_year == target_year)
    )
    if owner:
        if owner == "(미지정)":
            q = q.filter(StgDeal.owner_name.is_(None))
        else:
            q = q.filter(StgDeal.owner_name == owner)
    all_deals = q.all()

    by_stage: dict[str, dict] = {}
    stage_product: dict[tuple, int] = {}
    products_set: set[str] = set()

    for d in all_deals:
        stage = d.dealstage_label or "(미지정)"
        prod = d.product_type_label or "(미지정)"
        if stage not in by_stage:
            by_stage[stage] = {"total_amount": 0, "deal_count": 0}
        by_stage[stage]["total_amount"] += float(d.amount or 0)
        by_stage[stage]["deal_count"] += 1
        stage_product[(stage, prod)] = stage_product.get((stage, prod), 0) + 1
        products_set.add(prod)

    # 퍼널 순서 정렬 (Pending, Lost 제외)
    funnel_stages = [
        s for s in sorted(by_stage.keys(), key=lambda x: stage_order.get(x, 99))
        if stage_order.get(s, 99) > 0
    ]
    products = sorted(products_set)

    stacked_datasets = []
    for prod in products:
        stacked_datasets.append({
            "product": prod,
            "counts": [stage_product.get((s, prod), 0) for s in funnel_stages],
        })

    # 전환율 계산
    sc = {s: by_stage.get(s, {}).get("deal_count", 0) for s in stage_order}
    conversion_rates = {}
    # Discovery = Discovery / (Qualified Lead + Discovery)
    if sc["Qualified Lead"] + sc["Discovery"] > 0:
        conversion_rates["Discovery"] = round(sc["Discovery"] / (sc["Qualified Lead"] + sc["Discovery"]) * 100, 1)
    # Appointment = Appointment / (Discovery + Appointment)
    if sc["Discovery"] + sc["Appointment"] > 0:
        conversion_rates["Appointment"] = round(sc["Appointment"] / (sc["Discovery"] + sc["Appointment"]) * 100, 1)
    # Opportunity = Opportunity / (Appointment + Opportunity)
    if sc["Appointment"] + sc["Opportunity"] > 0:
        conversion_rates["Opportunity"] = round(sc["Opportunity"] / (sc["Appointment"] + sc["Opportunity"]) * 100, 1)
    # Proposal = Proposal / (Opportunity + Proposal)
    if sc["Opportunity"] + sc["Proposal"] > 0:
        conversion_rates["Proposal"] = round(sc["Proposal"] / (sc["Opportunity"] + sc["Proposal"]) * 100, 1)
    # Negotiation = Negotiation / (Negotiation + Proposal)
    if sc["Negotiation"] + sc["Proposal"] > 0:
        conversion_rates["Negotiation"] = round(sc["Negotiation"] / (sc["Negotiation"] + sc["Proposal"]) * 100, 1)
    # Closed Won = Closed Won / (Closed Won + Negotiation)
    if sc["Closed Won"] + sc["Negotiation"] > 0:
        conversion_rates["Closed Won"] = round(sc["Closed Won"] / (sc["Closed Won"] + sc["Negotiation"]) * 100, 1)

    return {
        "year": target_year,
        "stages": funnel_stages,
        "data": [
            {"stage": k, "order": stage_order.get(k, 99), **by_stage[k]}
            for k in funnel_stages
        ],
        "stacked_datasets": stacked_datasets,
        "conversion_rates": conversion_rates,
        "filters": {"year": target_year, "owner": owner},
    }


# ─── 담당자별 예상매출 (실제 전환율 적용) ────────────────────────


def _calc_conversion_rates(deals: list) -> dict[str, float]:
    """Deal 리스트로부터 실제 전환율을 계산."""
    stage_order_map = {
        "Qualified Lead": 1, "Discovery": 2, "Appointment": 3,
        "Opportunity": 4, "Proposal": 5, "Negotiation": 6,
        "Closed Won": 7, "Pending": 0, "Lost": -1,
    }
    sc: dict[str, int] = {}
    for d in deals:
        stage = d.dealstage_label or "(미지정)"
        sc[stage] = sc.get(stage, 0) + 1

    rates = {}
    ql = sc.get("Qualified Lead", 0)
    disc = sc.get("Discovery", 0)
    appt = sc.get("Appointment", 0)
    opp = sc.get("Opportunity", 0)
    prop = sc.get("Proposal", 0)
    nego = sc.get("Negotiation", 0)
    won = sc.get("Closed Won", 0)

    if ql + disc > 0:
        rates["Discovery"] = round(disc / (ql + disc) * 100, 1)
    if disc + appt > 0:
        rates["Appointment"] = round(appt / (disc + appt) * 100, 1)
    if appt + opp > 0:
        rates["Opportunity"] = round(opp / (appt + opp) * 100, 1)
    if opp + prop > 0:
        rates["Proposal"] = round(prop / (opp + prop) * 100, 1)
    if nego + prop > 0:
        rates["Negotiation"] = round(nego / (nego + prop) * 100, 1)
    if won + nego > 0:
        rates["Closed Won"] = round(won / (won + nego) * 100, 1)

    return rates


@router.get("/owner-expected-revenue")
def get_owner_expected_revenue(
    owner: str | None = Query(None),
    year: int | None = Query(None),
    db: Session = Depends(get_db),
):
    """담당자별 제품x단계별 예상매출 (잠재매출 × 실제전환율).

    실제전환율 = 전체 Deal 기반 퍼널 전환율
    예상매출 = 해당 단계 잠재매출 × 해당 단계 전환율
    """
    target_year = year or datetime.now().year

    # 1) 전체 Deal로 실제 전환율 계산 (전사 기준)
    all_deals = (
        db.query(StgDeal)
        .filter((StgDeal.close_year == target_year) | (StgDeal.create_year == target_year))
        .all()
    )
    rates = _calc_conversion_rates(all_deals)

    # 2) 대상 담당자의 Open Deal 조회
    q = db.query(StgDeal).filter(
        (StgDeal.close_year == target_year) | (StgDeal.create_year == target_year),
        (StgDeal.is_closed == False) | (StgDeal.is_closed.is_(None)),
    )
    if owner:
        if owner == "(미지정)":
            q = q.filter(StgDeal.owner_name.is_(None))
        else:
            q = q.filter(StgDeal.owner_name == owner)
    open_deals = q.all()

    # 3) 제품별 × 단계별 잠재매출 + 예상매출 계산
    funnel_stages = ["Qualified Lead", "Discovery", "Appointment",
                     "Opportunity", "Proposal", "Negotiation"]
    products_set: set[str] = set()
    grid: dict[tuple, dict] = {}  # (product, stage) → {amount, expected, count}

    for d in open_deals:
        stage = d.dealstage_label or "(미지정)"
        if stage not in funnel_stages:
            continue
        prod = d.product_type_label or "(미지정)"
        products_set.add(prod)
        key = (prod, stage)
        if key not in grid:
            grid[key] = {"amount": 0, "expected": 0, "count": 0}
        amt = float(d.amount or 0)
        rate = rates.get(stage, 0) / 100
        grid[key]["amount"] += amt
        grid[key]["expected"] += amt * rate
        grid[key]["count"] += 1

    products = sorted(products_set)

    # 제품별 총 예상매출
    product_totals = []
    for prod in products:
        total_amount = sum(grid.get((prod, s), {}).get("amount", 0) for s in funnel_stages)
        total_expected = sum(grid.get((prod, s), {}).get("expected", 0) for s in funnel_stages)
        product_totals.append({
            "product": prod,
            "total_amount": total_amount,
            "total_expected": total_expected,
        })

    # 단계별 상세 (제품별 stacked)
    stage_datasets = []
    for prod in products:
        stage_datasets.append({
            "product": prod,
            "amounts": [grid.get((prod, s), {}).get("amount", 0) for s in funnel_stages],
            "expected": [grid.get((prod, s), {}).get("expected", 0) for s in funnel_stages],
        })

    grand_total_amount = sum(p["total_amount"] for p in product_totals)
    grand_total_expected = sum(p["total_expected"] for p in product_totals)

    return {
        "year": target_year,
        "owner": owner,
        "conversion_rates": rates,
        "stages": funnel_stages,
        "products": products,
        "product_totals": product_totals,
        "stage_datasets": stage_datasets,
        "grand_total_amount": grand_total_amount,
        "grand_total_expected": grand_total_expected,
    }


# ─── 필터 옵션 목록 ─────────────────────────────────────────────


@router.get("/filter-options")
def get_filter_options(db: Session = Depends(get_db)):
    """필터 드롭다운에 표시할 담당자, 제품, 연도 목록."""
    owners = list(TEAM_OWNERS)
    products = [
        r[0] for r in db.query(StgDeal.product_type_label).distinct().all()
        if r[0] is not None
    ]
    years = sorted([
        r[0] for r in db.query(StgDeal.create_year).distinct().all()
        if r[0] is not None
    ], reverse=True)

    return {"owners": owners, "products": sorted(products), "years": years}


# ─── 지난주 신규 거래 (담당자별) ──────────────────────────────────


@router.get("/weekly-new-deals")
def get_weekly_new_deals(db: Session = Depends(get_db)):
    """지난주(월~일) 신규 추가된 거래를 담당자별로 반환."""
    today = datetime.now().date()
    # 이번 주 월요일
    this_monday = today - timedelta(days=today.weekday())
    # 지난주 월~일
    last_monday = this_monday - timedelta(days=7)
    last_sunday = this_monday - timedelta(days=1)

    last_monday_dt = datetime.combine(last_monday, datetime.min.time())
    last_sunday_dt = datetime.combine(last_sunday, datetime.max.time())

    deals = (
        db.query(StgDeal)
        .filter(
            StgDeal.createdate >= last_monday_dt,
            StgDeal.createdate <= last_sunday_dt,
        )
        .order_by(StgDeal.owner_name, StgDeal.createdate.desc())
        .all()
    )

    return {
        "period": f"{last_monday.isoformat()} ~ {last_sunday.isoformat()}",
        "count": len(deals),
        "data": [
            {
                "hs_object_id": d.hs_object_id,
                "dealname": d.dealname,
                "amount": float(d.amount or 0),
                "dealstage": d.dealstage_label,
                "owner_name": d.owner_name or "(미지정)",
                "product_type": d.product_type_label or "(미지정)",
                "createdate": d.createdate.isoformat() if d.createdate else None,
                "closedate": d.closedate.isoformat() if d.closedate else None,
            }
            for d in deals
        ],
    }


# ─── Drill-down: Deal 리스트 ─────────────────────────────────────


@router.get("/deals")
def get_deals_drilldown(
    owner: str | None = Query(None),
    product: str | None = Query(None),
    stage: str | None = Query(None),
    year_month: str | None = Query(None, description="YYYY-MM"),
    is_closed_won: bool | None = Query(None),
    is_open: bool | None = Query(None),
    year: int | None = Query(None),
    sort_by: str = Query("amount", description="amount|closedate|createdate"),
    limit: int = Query(100),
    db: Session = Depends(get_db),
):
    """Drill-down용 Deal 리스트. 차트 클릭 시 해당 조건의 거래 목록 반환."""
    q = db.query(StgDeal)

    if owner:
        if owner == "(미지정)":
            q = q.filter(StgDeal.owner_name.is_(None))
        else:
            q = q.filter(StgDeal.owner_name == owner)
    if product:
        if product == "(미지정)":
            q = q.filter(StgDeal.product_type_label.is_(None))
        else:
            q = q.filter(StgDeal.product_type_label == product)
    if stage:
        q = q.filter(StgDeal.dealstage_label == stage)
    if year_month:
        q = q.filter(StgDeal.close_year_month == year_month)
    if is_closed_won is True:
        q = q.filter(StgDeal.is_closed_won == True)
    if is_open is True:
        q = q.filter((StgDeal.is_closed == False) | (StgDeal.is_closed.is_(None)))
    if year:
        q = q.filter(
            (StgDeal.close_year == year) | (StgDeal.create_year == year)
        )

    sort_map = {
        "amount": StgDeal.amount.desc(),
        "closedate": StgDeal.closedate.desc(),
        "createdate": StgDeal.createdate.desc(),
        "stage": StgDeal.stage_order.asc(),
    }
    q = q.order_by(sort_map.get(sort_by, StgDeal.stage_order.asc()), StgDeal.amount.desc())
    if limit > 0:
        deals = q.limit(limit).all()
    else:
        deals = q.all()

    # 실제 전환율 계산 (전사 기준)
    target_year_val = year or datetime.now().year
    all_deals_for_rates = (
        db.query(StgDeal)
        .filter((StgDeal.close_year == target_year_val) | (StgDeal.create_year == target_year_val))
        .all()
    )
    rates = _calc_conversion_rates(all_deals_for_rates)

    return {
        "count": len(deals),
        "conversion_rates": rates,
        "data": [
            {
                "hs_object_id": d.hs_object_id,
                "dealname": d.dealname,
                "amount": float(d.amount or 0),
                "dealstage": d.dealstage_label,
                "owner_name": d.owner_name,
                "product_type": d.product_type_label,
                "pipeline": d.pipeline_label,
                "closedate": d.closedate.isoformat() if d.closedate else None,
                "createdate": d.createdate.isoformat() if d.createdate else None,
                "close_year_month": d.close_year_month,
                "actual_rate": rates.get(d.dealstage_label or "", 0),
                "expected_amount": round(float(d.amount or 0) * rates.get(d.dealstage_label or "", 0) / 100),
            }
            for d in deals
        ],
    }


# ─── 카드현황: 담당자별 딜 카드 보드 (AE Deal Pipeline) ──────────────

AE_PIPELINE_CODE = "1949790931"
BOARD_STAGES = ["Qualified Lead", "Discovery", "Appointment", "Opportunity",
                "Proposal", "Negotiation", "Closed Won", "Pending", "Lost"]


def _raw_props(v) -> dict:
    """raw_properties는 문자열로 한 번 더 감싸 저장될 수 있어 dict로 변환."""
    import json
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return {}
    return v if isinstance(v, dict) else {}


@router.get("/deal-board")
def get_deal_board(db: Session = Depends(get_db)):
    """담당자별 딜 카드 (카드명, 거래 설명, 최근 활동일). 대시보드 담당자 6명, AE Deal Pipeline."""
    deals = (
        db.query(StgDeal)
        .filter(StgDeal.pipeline_code == AE_PIPELINE_CODE, StgDeal.owner_name.in_(TEAM_OWNERS))
        .all()
    )
    props = {
        r[0]: _raw_props(r[1])
        for r in db.query(RawDeal.hs_object_id, RawDeal.raw_properties)
        .filter(RawDeal.hs_object_id.in_([d.hs_object_id for d in deals] or [0]))
        .all()
    }
    cards = []
    for d in deals:
        p = props.get(d.hs_object_id, {})
        cards.append({
            "id": str(d.hs_object_id),
            "name": d.dealname,
            "description": (p.get("description") or "").strip() or None,
            "last_activity": p.get("notes_last_updated"),
            "stage": d.dealstage_label or "(단계 없음)",
            "owner": d.owner_name,
        })
    return {
        "owners": TEAM_OWNERS,
        "stages": BOARD_STAGES,
        "portal_id": HUBSPOT_PORTAL_ID,
        "data": cards,
        "moves": _recent_stage_moves(db, deals, props),
        "move_days": MOVE_DAYS,
        "timelines": _deal_timelines(db, deals),
    }


def _deal_timelines(db: Session, deals: list) -> list[dict]:
    """딜마다 단계 이력 [[변경 시각 ISO, 단계 이름], ...] (시간순). 카드현황 '카드 수 변화'에서
    지난 달 말·주 말 시점의 단계를 되돌려 계산하는 데 쓴다. 첫 시점은 딜 생성일이다."""
    by_id = {d.hs_object_id: d for d in deals}
    if not by_id:
        return []
    hist: dict[int, list] = {}
    for h in db.query(RawDealStageHistory).filter(RawDealStageHistory.deal_id.in_(list(by_id))).all():
        hist.setdefault(h.deal_id, []).append((_utc(h.changed_at), DEALSTAGE_MAP.get(h.stage_code, h.stage_code)))
    out = []
    for deal_id, d in by_id.items():
        steps = sorted(hist.get(deal_id, []))
        created = _utc(d.createdate) if d.createdate else None
        if not steps and created:
            steps = [(created, d.dealstage_label or "(단계 없음)")]
        elif created and steps[0][0] > created:
            # HubSpot 단계 이력은 2026-02-09(파이프라인 이전)부터 남아 있어, 그 전은 생성일부터 첫 기록 단계에 있었던 것으로 본다
            steps.insert(0, (created, steps[0][1]))
        clean = []
        for at, st in steps:  # 같은 단계가 이어지면(파이프라인만 바뀐 경우 등) 하나로
            if not clean or clean[-1][1] != st:
                clean.append((at, st))
        out.append({"id": str(deal_id), "owner": d.owner_name,
                    "steps": [[at.isoformat(), st] for at, st in clean]})
    return out


MOVE_DAYS = 30
PENDING_REASON_PROP = "a355cbd87e4dce5992bc55097a88d7f5ba223757"
PENDING_NOTE_PROP = "cf6c6d40f76b4fe443adeb474be4825b798f871a39"
PENDING_REASON_LABELS = {
    "188": "예산 부족 / 미확보",
    "189": "도입 일정 연기",
    "190": "도입 우선 순위 하락",
    "191": "고객 요청으로 보류",
    "192": "담당자 지속 무응답",
}


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def _recent_stage_moves(db: Session, deals: list, props: dict) -> list[dict]:
    """최근 MOVE_DAYS일 안의 딜 단계 이동 (이전 단계 → 새 단계). Pending 이동에는 보류 사유를 붙인다."""
    by_id = {d.hs_object_id: d for d in deals}
    if not by_id:
        return []
    history: dict[int, list] = {}
    for h in (
        db.query(RawDealStageHistory)
        .filter(RawDealStageHistory.deal_id.in_(list(by_id)))
        .all()
    ):
        history.setdefault(h.deal_id, []).append(h)
    cutoff = datetime.now(timezone.utc) - timedelta(days=MOVE_DAYS)
    moves = []
    for deal_id, rows in history.items():
        rows.sort(key=lambda r: _utc(r.changed_at))
        d = by_id[deal_id]
        p = props.get(deal_id, {})
        for i, r in enumerate(rows):
            at = _utc(r.changed_at)
            if at < cutoff:
                continue
            to_stage = DEALSTAGE_MAP.get(r.stage_code, r.stage_code)
            from_stage = DEALSTAGE_MAP.get(rows[i - 1].stage_code, rows[i - 1].stage_code) if i > 0 else None
            if from_stage == to_stage:
                continue  # 파이프라인만 바뀐 경우 등 같은 단계 이름
            reason = None
            if to_stage == "Pending":
                parts = [
                    PENDING_REASON_LABELS.get(str(p.get(PENDING_REASON_PROP) or ""), p.get(PENDING_REASON_PROP)),
                    (p.get(PENDING_NOTE_PROP) or "").strip() or None,
                ]
                reason = " - ".join(x for x in parts if x) or None
            moves.append({
                "id": str(deal_id),
                "name": d.dealname,
                "owner": d.owner_name,
                "from": from_stage,
                "to": to_stage,
                "at": at.isoformat(),
                "reason": reason,
            })
    moves.sort(key=lambda m: m["at"], reverse=True)
    return moves

