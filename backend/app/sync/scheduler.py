from __future__ import annotations

"""APScheduler 기반 동기화 스케줄러 (PRD 4.5).

동기화 주기:
- High-Priority (Deals): 10분
- Mid-Priority (Contacts, Companies, Meetings, Calls): 1시간
- 동기화 완료 후 자동으로 Raw → Staging → Mart 변환 실행
"""

import logging

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.config import settings
from app.sync.engine import incremental_sync

logger = logging.getLogger(__name__)

scheduler = AsyncIOScheduler()


async def sync_and_transform(object_type: str):
    """동기화 + Transform 파이프라인을 한 번에 실행."""
    try:
        result = await incremental_sync(object_type)
        fetched = result.get("fetched", 0)

        # 딜 동기화 때마다 딜카드 ↔ 연락처 연결 갱신 (SQL 전환 기준)
        if object_type == "deals":
            from app.sync.engine import sync_deal_contact_associations, sync_deal_stage_history
            await sync_deal_contact_associations()
            await sync_deal_stage_history()
            fetched = max(fetched, 1)  # 연결 변경 반영 위해 Transform 실행
        # 통화 동기화 때마다 통화 ↔ 연락처 연결 갱신 (KPI D1·D2)
        if object_type == "calls":
            from app.sync.engine import sync_call_contact_associations
            await sync_call_contact_associations()

        # 새 데이터가 있을 때만 Transform 실행 (불필요한 연산 방지)
        if fetched > 0:
            from app.services.transform import run_full_transform
            transform_result = run_full_transform()
            logger.info(
                "[%s] Sync + Transform 완료: fetched=%d, stg_deals=%d, mart_revenue=%d",
                object_type,
                fetched,
                transform_result.get("stg_deals", 0),
                transform_result.get("mart_monthly_revenue", 0),
            )
        else:
            logger.info("[%s] 변경 없음, Transform 스킵", object_type)

    except PermissionError:
        # 토큰 만료 — 이미 client에서 Slack 알림 전송됨
        logger.error("[%s] 토큰 만료로 동기화 중단", object_type)
    except Exception as e:
        logger.exception("[%s] sync_and_transform 실패: %s", object_type, str(e))
        from app.notify import send_slack
        await send_slack(
            f"동기화 실패: `{object_type}`\n```{str(e)[:500]}```",
            level="error",
        )


def setup_scheduler() -> AsyncIOScheduler:
    """각 객체 유형별 동기화 잡을 스케줄러에 등록."""
    job_configs = [
        ("deals", settings.sync_interval_deals),
        ("contacts", settings.sync_interval_contacts),
        ("companies", settings.sync_interval_companies),
        ("meetings", settings.sync_interval_meetings),
        ("calls", settings.sync_interval_calls),
    ]

    for object_type, interval_seconds in job_configs:
        scheduler.add_job(
            sync_and_transform,
            trigger="interval",
            seconds=interval_seconds,
            args=[object_type],
            id=f"sync_{object_type}",
            name=f"Sync {object_type}",
            replace_existing=True,
            max_instances=1,  # 동일 잡 중복 실행 방지
        )
        mins = interval_seconds // 60
        logger.info(
            "Scheduled sync for '%s' every %d min", object_type, mins
        )

    # 매일 자정 DB 백업
    from app.backup import run_backup
    scheduler.add_job(
        run_backup,
        trigger="cron",
        hour=0,
        minute=0,
        id="daily_backup",
        name="Daily DB Backup",
        replace_existing=True,
    )
    logger.info("Scheduled daily backup at 00:00")

    # 매주 월요일 09:00 파이프라인 스냅샷
    from app.services.snapshots import take_weekly_snapshot
    scheduler.add_job(
        take_weekly_snapshot,
        trigger="cron",
        day_of_week="mon",
        hour=9,
        minute=0,
        id="weekly_snapshot",
        name="Weekly Pipeline Snapshot",
        replace_existing=True,
    )
    logger.info("Scheduled weekly snapshot: Mon 09:00")

    return scheduler
