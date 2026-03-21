from __future__ import annotations

"""SQLite DB 자동 백업.

매일 자정에 data/hubspot.db → data/backups/hubspot_YYYYMMDD_HHMMSS.db 복사.
설정된 보관일수(기본 7일)를 초과한 백업 파일은 자동 삭제.
"""

import logging
import os
import shutil
from datetime import datetime, timedelta
from pathlib import Path

from app.config import settings
from app.notify import send_slack_sync

logger = logging.getLogger(__name__)

BACKUP_DIR = Path("data/backups")
DB_PATH = Path("data/hubspot.db")


def run_backup():
    """DB 파일을 백업하고, 오래된 백업을 정리."""
    try:
        # 백업 디렉토리 생성
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)

        if not DB_PATH.exists():
            logger.warning("DB 파일이 없습니다: %s", DB_PATH)
            return

        # 백업 파일명: hubspot_20260321_000000.db
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = BACKUP_DIR / f"hubspot_{timestamp}.db"

        # 복사
        shutil.copy2(DB_PATH, backup_path)
        size_mb = backup_path.stat().st_size / (1024 * 1024)
        logger.info("DB 백업 완료: %s (%.1fMB)", backup_path, size_mb)

        # 오래된 백업 정리
        cleaned = cleanup_old_backups()

        send_slack_sync(
            f"DB 백업 완료\n파일: `{backup_path.name}` ({size_mb:.1f}MB)\n정리: {cleaned}개 삭제",
            level="info",
        )

    except Exception as e:
        logger.exception("DB 백업 실패: %s", str(e))
        send_slack_sync(f"DB 백업 실패\n```{str(e)}```", level="error")


def cleanup_old_backups() -> int:
    """보관일수 초과한 백업 파일 삭제."""
    if not BACKUP_DIR.exists():
        return 0

    cutoff = datetime.now() - timedelta(days=settings.backup_retention_days)
    deleted = 0

    for f in BACKUP_DIR.glob("hubspot_*.db"):
        if f.stat().st_mtime < cutoff.timestamp():
            f.unlink()
            logger.info("오래된 백업 삭제: %s", f.name)
            deleted += 1

    return deleted
