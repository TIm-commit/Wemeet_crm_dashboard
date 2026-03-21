from __future__ import annotations

"""주간 스냅샷 + 부정적 신호 감지.

- 매주 월요일 파이프라인 스냅샷 기록
- 동기화마다 단계 후퇴 / 금액 감소 Deal 감지
"""

import logging
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.staging import StgDeal
from app.models.mart import MartWeeklySnapshot, MartDealAlert

logger = logging.getLogger(__name__)


# ─── 주간 스냅샷 ────────────────────────────────────────────────


def take_weekly_snapshot():
    """현재 파이프라인 상태를 스냅샷으로 기록."""
    db = SessionLocal()
    try:
        now = datetime.now(timezone.utc)
        date_str = now.strftime("%Y-%m-%d")
        iso = now.isocalendar()
        year_week = f"{iso[0]}-W{iso[1]:02d}"

        # 이미 오늘 스냅샷이 있으면 스킵
        existing = db.query(MartWeeklySnapshot).filter_by(snapshot_date=date_str).first()
        if existing:
            logger.info("이미 오늘 스냅샷이 존재합니다: %s", date_str)
            return

        # Open Deals
        open_deals = (
            db.query(StgDeal)
            .filter((StgDeal.is_closed == False) | (StgDeal.is_closed.is_(None)))
            .all()
        )
        pipeline_amount = sum(float(d.amount or 0) for d in open_deals)
        pipeline_count = len(open_deals)

        # 이번 주 Closed Won
        won_deals = (
            db.query(StgDeal)
            .filter(
                StgDeal.is_closed_won == True,
                StgDeal.close_year_month.isnot(None),
            )
            .all()
        )
        # 올해 기준 won
        current_year = now.year
        ytd_won = [d for d in won_deals if d.close_year == current_year]
        won_amount = sum(float(d.amount or 0) for d in ytd_won)
        won_count = len(ytd_won)

        # 이번 주 신규 Deal
        new_deals = (
            db.query(StgDeal)
            .filter(StgDeal.create_year_month.isnot(None))
            .all()
        )
        this_week = [d for d in new_deals if d.create_week == iso[1] and d.create_year == iso[0]]

        snapshot = MartWeeklySnapshot(
            snapshot_date=date_str,
            year_week=year_week,
            total_pipeline_amount=pipeline_amount,
            total_pipeline_deals=pipeline_count,
            total_won_amount=won_amount,
            total_won_deals=won_count,
            total_expected_amount=0,  # 필요 시 전환율 적용 계산 추가
            new_deals_count=len(this_week),
            created_at=now,
        )
        db.add(snapshot)
        db.commit()
        logger.info(
            "Weekly snapshot recorded: %s | pipeline=%.0f (%d deals) | won=%.0f (%d)",
            date_str, pipeline_amount, pipeline_count, won_amount, won_count,
        )
    finally:
        db.close()


def get_growth_rates() -> dict:
    """WoW / MoM 성장률을 계산."""
    db = SessionLocal()
    try:
        snapshots = (
            db.query(MartWeeklySnapshot)
            .order_by(MartWeeklySnapshot.snapshot_date.desc())
            .limit(10)
            .all()
        )

        result = {
            "wow_pipeline": None,
            "wow_won": None,
            "mom_pipeline": None,
            "mom_won": None,
            "snapshots": [],
        }

        if not snapshots:
            return result

        latest = snapshots[0]
        result["snapshots"] = [
            {
                "date": s.snapshot_date,
                "pipeline": float(s.total_pipeline_amount),
                "won": float(s.total_won_amount),
                "deals": s.total_pipeline_deals,
            }
            for s in snapshots
        ]

        # WoW (1주 전 대비)
        if len(snapshots) >= 2:
            prev = snapshots[1]
            if float(prev.total_pipeline_amount) > 0:
                result["wow_pipeline"] = round(
                    (float(latest.total_pipeline_amount) - float(prev.total_pipeline_amount))
                    / float(prev.total_pipeline_amount) * 100, 1
                )
            if float(prev.total_won_amount) > 0:
                result["wow_won"] = round(
                    (float(latest.total_won_amount) - float(prev.total_won_amount))
                    / float(prev.total_won_amount) * 100, 1
                )

        # MoM (4주 전 대비)
        if len(snapshots) >= 5:
            prev_month = snapshots[4]
            if float(prev_month.total_pipeline_amount) > 0:
                result["mom_pipeline"] = round(
                    (float(latest.total_pipeline_amount) - float(prev_month.total_pipeline_amount))
                    / float(prev_month.total_pipeline_amount) * 100, 1
                )
            if float(prev_month.total_won_amount) > 0:
                result["mom_won"] = round(
                    (float(latest.total_won_amount) - float(prev_month.total_won_amount))
                    / float(prev_month.total_won_amount) * 100, 1
                )

        return result
    finally:
        db.close()


# ─── 부정적 신호 감지 ────────────────────────────────────────────


# Deal별 이전 상태를 저장하는 인메모리 캐시
# (서버 재시작 시 DB에서 복원)
_prev_deal_state: dict[int, dict] = {}


def _load_prev_state(db: Session):
    """stg_deals에서 현재 상태를 이전 상태 캐시로 로드."""
    global _prev_deal_state
    if _prev_deal_state:
        return  # 이미 로드됨

    deals = db.query(StgDeal).all()
    for d in deals:
        _prev_deal_state[d.hs_object_id] = {
            "stage": d.dealstage_label,
            "stage_order": d.stage_order or 0,
            "amount": float(d.amount or 0),
        }
    logger.info("Deal 이전 상태 캐시 로드: %d건", len(_prev_deal_state))


def detect_deal_alerts(db: Session) -> int:
    """단계 후퇴 또는 금액 감소 Deal을 감지."""
    _load_prev_state(db)

    # 기존 알림 삭제 후 재생성 (최신 상태 기준)
    db.execute(text("DELETE FROM mart_deal_alerts"))

    current_deals = db.query(StgDeal).filter(
        (StgDeal.is_closed == False) | (StgDeal.is_closed.is_(None))
    ).all()

    now = datetime.now(timezone.utc)
    alerts = []

    for d in current_deals:
        prev = _prev_deal_state.get(d.hs_object_id)
        if not prev:
            continue

        curr_stage = d.dealstage_label
        curr_order = d.stage_order or 0
        curr_amount = float(d.amount or 0)
        prev_order = prev["stage_order"]
        prev_amount = prev["amount"]
        prev_stage = prev["stage"]

        # 단계 후퇴 감지 (Lost/Pending 제외, 같은 단계 무시)
        if curr_order < prev_order and prev_order > 0 and curr_order > 0:
            alerts.append(MartDealAlert(
                hs_object_id=d.hs_object_id,
                dealname=d.dealname,
                owner_name=d.owner_name,
                product_type=d.product_type_label,
                alert_type="stage_regression",
                prev_stage=prev_stage,
                prev_stage_order=prev_order,
                prev_amount=prev_amount,
                curr_stage=curr_stage,
                curr_stage_order=curr_order,
                curr_amount=curr_amount,
                change_description=f"{prev_stage} → {curr_stage} (단계 후퇴)",
                detected_at=now,
            ))

        # 금액 감소 감지 (10% 이상 감소, 0원 제외)
        if prev_amount > 0 and curr_amount < prev_amount * 0.9:
            decrease_pct = round((1 - curr_amount / prev_amount) * 100, 1)
            alerts.append(MartDealAlert(
                hs_object_id=d.hs_object_id,
                dealname=d.dealname,
                owner_name=d.owner_name,
                product_type=d.product_type_label,
                alert_type="amount_decrease",
                prev_stage=prev_stage,
                prev_stage_order=prev_order,
                prev_amount=prev_amount,
                curr_stage=curr_stage,
                curr_stage_order=curr_order,
                curr_amount=curr_amount,
                change_description=f"{prev_amount:,.0f} → {curr_amount:,.0f} ({decrease_pct}% 감소)",
                detected_at=now,
            ))

    for a in alerts:
        db.add(a)
    db.commit()

    # 현재 상태를 캐시에 업데이트
    for d in current_deals:
        _prev_deal_state[d.hs_object_id] = {
            "stage": d.dealstage_label,
            "stage_order": d.stage_order or 0,
            "amount": float(d.amount or 0),
        }

    logger.info("Deal 부정적 신호 감지: %d건", len(alerts))
    return len(alerts)
