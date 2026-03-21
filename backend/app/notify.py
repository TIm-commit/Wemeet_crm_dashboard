from __future__ import annotations

"""Slack Webhook 알림 모듈.

동기화 실패, 토큰 만료, 백업 실패 등 중요 이벤트를 Slack으로 알림.
SLACK_WEBHOOK_URL이 비어있으면 로그만 출력.
"""

import logging
from datetime import datetime

import httpx

from app.config import settings

logger = logging.getLogger(__name__)


async def send_slack(message: str, level: str = "warning"):
    """Slack Webhook으로 메시지 전송."""
    url = settings.slack_webhook_url
    if not url:
        logger.info("[Slack 미설정] %s", message)
        return

    emoji = {"error": ":red_circle:", "warning": ":warning:", "info": ":large_blue_circle:"}.get(level, ":warning:")
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    payload = {
        "text": f"{emoji} *HubSpot Dashboard*\n{message}\n`{timestamp}`",
    }

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(url, json=payload)
            if resp.status_code != 200:
                logger.error("Slack webhook failed: %d %s", resp.status_code, resp.text)
    except Exception as e:
        logger.error("Slack webhook error: %s", str(e))


def send_slack_sync(message: str, level: str = "warning"):
    """동기식 Slack 전송 (백업 등 non-async 컨텍스트용)."""
    url = settings.slack_webhook_url
    if not url:
        logger.info("[Slack 미설정] %s", message)
        return

    emoji = {"error": ":red_circle:", "warning": ":warning:", "info": ":large_blue_circle:"}.get(level, ":warning:")
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    payload = {
        "text": f"{emoji} *HubSpot Dashboard*\n{message}\n`{timestamp}`",
    }

    try:
        with httpx.Client(timeout=10) as client:
            resp = client.post(url, json=payload)
            if resp.status_code != 200:
                logger.error("Slack webhook failed: %d %s", resp.status_code, resp.text)
    except Exception as e:
        logger.error("Slack webhook error: %s", str(e))
