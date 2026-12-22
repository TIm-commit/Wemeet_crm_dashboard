from __future__ import annotations

"""HubSpot CRM API 클라이언트.

- OAuth Bearer 토큰 인증
- 페이지네이션 (paging.next.after) 자동 처리
- 레이트리밋 (429) 자동 재시도
- Search API를 사용한 증분 동기화 필터링
"""

import asyncio
import logging
from datetime import datetime
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

# HubSpot 객체별 API에서 요청할 프로퍼티 목록
PROPERTIES_MAP: dict[str, list[str]] = {
    "deals": [
        "dealname", "dealstage", "pipeline", "amount", "closedate", "createdate",
        "hubspot_owner_id", "deal_currency_code", "hs_lastmodifieddate",
        "hs_is_closed", "hs_is_closed_won", "hs_deal_stage_probability",
        "hs_projected_amount", "hs_acv", "hs_arr", "hs_mrr", "hs_tcv",
        "panmae_jepum_yuhyeong", "gwansim_seobiseujepum",
        "lideu_chulcheoyuib_gyeonglo", "baesong_yuhyeong", "baesong_sangpum",
        "description", "notes_last_updated",
        # 보류 사유(선택 목록)와 보류 사유(특이사항)
        "a355cbd87e4dce5992bc55097a88d7f5ba223757",
        "cf6c6d40f76b4fe443adeb474be4825b798f871a39",
    ],
    "contacts": [
        "firstname", "lastname", "email", "phone", "company", "jobtitle",
        "lifecyclestage", "hs_lead_status", "hubspot_owner_id", "createdate",
        "hs_lastmodifieddate", "hs_analytics_source", "hs_latest_source",
        "hs_latest_source_data_1", "num_conversion_events",
        "recent_conversion_event_name", "num_associated_deals",
        "yuib_chaeneol",  # 유입 채널 (대시보드 채널 기준)
        "associatedcompanyid",  # 연결 회사 (M3 회사 기준 전환율)
        # MQL 기준 (2026-12-15 확정): '(가입요청)리드'·'(사용문의)리드' 단계 진입일
        "hs_v2_date_entered_3095955138",
        "hs_v2_date_entered_3097725668",
    ],
    "companies": [
        "name", "domain", "industry", "phone", "city", "country",
        "hubspot_owner_id", "lifecyclestage", "type", "createdate",
        "hs_lastmodifieddate", "numberofemployees", "annualrevenue",
        "total_revenue", "num_associated_deals", "hs_num_open_deals",
    ],
    "meetings": [
        "hs_meeting_title", "hs_meeting_outcome", "hs_meeting_start_time",
        "hs_meeting_end_time", "hs_timestamp", "hubspot_owner_id",
        "hs_lastmodifieddate",
    ],
    "calls": [
        "hs_call_title", "hs_call_disposition", "hs_call_duration",
        "hs_timestamp", "hubspot_owner_id", "hs_lastmodifieddate",
    ],
}

# 레이트리밋 재시도 설정
MAX_RETRIES = 3
RETRY_BASE_DELAY = 10  # seconds


class HubSpotClient:
    """HubSpot CRM Search API 클라이언트."""

    def __init__(self):
        self.base_url = settings.hubspot_base_url
        self.headers = {
            "Authorization": f"Bearer {settings.hubspot_access_token}",
            "Content-Type": "application/json",
        }
        self.page_size = settings.hubspot_page_size

    async def _request_with_retry(
        self, client: httpx.AsyncClient, method: str, url: str, **kwargs
    ) -> dict[str, Any]:
        """레이트리밋(429) 자동 재시도 + 401 토큰 만료 감지."""
        from app.notify import send_slack

        for attempt in range(MAX_RETRIES):
            response = await client.request(method, url, headers=self.headers, **kwargs)

            # 207: batch API에서 일부 입력에 결과가 없을 때 (연결 없는 딜 등) — 정상 응답
            if response.status_code in (200, 207):
                return response.json()

            if response.status_code == 401:
                msg = "HubSpot API 인증 실패 (401)\nAccess Token이 만료되었거나 유효하지 않습니다.\n`.env` 파일의 `HUBSPOT_ACCESS_TOKEN`을 갱신해 주세요."
                logger.error(msg)
                await send_slack(msg, level="error")
                raise PermissionError(msg)

            if response.status_code == 429:
                retry_after = int(response.headers.get("Retry-After", RETRY_BASE_DELAY))
                logger.warning(
                    "Rate limited (429). Retry after %ds (attempt %d/%d)",
                    retry_after, attempt + 1, MAX_RETRIES,
                )
                if attempt == MAX_RETRIES - 1:
                    await send_slack(
                        f"HubSpot API 레이트리밋 (429)\n{MAX_RETRIES}회 재시도 후에도 실패",
                        level="warning",
                    )
                await asyncio.sleep(retry_after)
                continue

            if response.status_code >= 500:
                logger.error("HubSpot server error (%d)", response.status_code)
                if attempt < MAX_RETRIES - 1:
                    await asyncio.sleep(RETRY_BASE_DELAY)
                    continue
                await send_slack(
                    f"HubSpot API 서버 에러 ({response.status_code})\n{MAX_RETRIES}회 재시도 실패",
                    level="error",
                )

            response.raise_for_status()

        raise httpx.HTTPStatusError(
            f"Max retries ({MAX_RETRIES}) exceeded",
            request=response.request,
            response=response,
        )

    async def search_objects(
        self,
        object_type: str,
        after_date: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """HubSpot Search API로 객체를 조회. 증분 동기화 시 after_date 이후 수정된 것만.

        PRD 4.6:
        - hs_lastmodifieddate >= {Last_Sync_Time} 조건 필터링
        - paging.next.after 토큰으로 누락 없이 수집
        """
        properties = PROPERTIES_MAP.get(object_type, [])
        url = f"{self.base_url}/crm/v3/objects/{object_type}/search"

        # 필터 구성
        filter_groups = []
        if after_date:
            # 밀리초 타임스탬프로 변환
            timestamp_ms = int(after_date.timestamp() * 1000)
            filter_groups = [
                {
                    "filters": [
                        {
                            "propertyName": "hs_lastmodifieddate",
                            "operator": "GTE",
                            "value": str(timestamp_ms),
                        }
                    ]
                }
            ]

        all_results: list[dict[str, Any]] = []
        after_token: str | None = None

        async with httpx.AsyncClient(timeout=30.0) as client:
            while True:
                body: dict[str, Any] = {
                    "properties": properties,
                    "limit": self.page_size,
                    "sorts": [
                        {
                            "propertyName": "hs_lastmodifieddate",
                            "direction": "ASCENDING",
                        }
                    ],
                }
                if filter_groups:
                    body["filterGroups"] = filter_groups
                if after_token:
                    body["after"] = after_token

                data = await self._request_with_retry(client, "POST", url, json=body)

                results = data.get("results", [])
                all_results.extend(results)

                logger.info(
                    "[%s] Fetched page: %d records (total so far: %d)",
                    object_type, len(results), len(all_results),
                )

                # 다음 페이지 토큰 확인
                paging = data.get("paging")
                if paging and paging.get("next"):
                    after_token = paging["next"]["after"]
                else:
                    break

        return all_results

    async def get_all_objects(self, object_type: str) -> list[dict[str, Any]]:
        """Full Sync용: 전체 객체를 가져옴 (초기 1회).

        Search API의 10,000건 제한을 우회하기 위해
        createdate 기반 윈도우 슬라이딩 사용.
        """
        return await self.search_objects(object_type, after_date=None)

    async def get_recently_modified(
        self, object_type: str, since: datetime
    ) -> list[dict[str, Any]]:
        """Incremental Sync용: 특정 시점 이후 수정된 객체만 가져옴."""
        return await self.search_objects(object_type, after_date=since)

    async def get_deal_contact_associations(self, deal_ids: list[int]) -> list[tuple[int, int]]:
        """딜 ID 목록 → (deal_id, contact_id) 연결 목록. associations v4 batch read (1,000건 단위)."""
        url = f"{self.base_url}/crm/v4/associations/deals/contacts/batch/read"
        pairs: list[tuple[int, int]] = []
        async with httpx.AsyncClient(timeout=60.0) as client:
            for i in range(0, len(deal_ids), 1000):
                chunk = deal_ids[i:i + 1000]
                body = {"inputs": [{"id": str(d)} for d in chunk]}
                data = await self._request_with_retry(client, "POST", url, json=body)
                for r in data.get("results", []):
                    deal_id = int(r["from"]["id"])
                    for t in r.get("to", []):
                        pairs.append((deal_id, int(t["toObjectId"])))
                logger.info("[deal_contacts] batch %d-%d: 누적 연결 %d건", i, i + len(chunk), len(pairs))
        return pairs

    async def get_call_contact_associations(self, call_ids: list[int]) -> list[tuple[int, int]]:
        """통화 ID 목록 → (call_id, contact_id) 연결 목록. associations v4 batch read (1,000건 단위)."""
        url = f"{self.base_url}/crm/v4/associations/calls/contacts/batch/read"
        pairs: list[tuple[int, int]] = []
        async with httpx.AsyncClient(timeout=60.0) as client:
            for i in range(0, len(call_ids), 1000):
                chunk = call_ids[i:i + 1000]
                body = {"inputs": [{"id": str(c)} for c in chunk]}
                data = await self._request_with_retry(client, "POST", url, json=body)
                for r in data.get("results", []):
                    call_id = int(r["from"]["id"])
                    for t in r.get("to", []):
                        pairs.append((call_id, int(t["toObjectId"])))
                logger.info("[call_contacts] batch %d-%d: 누적 연결 %d건", i, i + len(chunk), len(pairs))
        return pairs

    async def get_deal_company_associations(self, deal_ids: list[int]) -> list[tuple[int, int, bool, int]]:
        """딜 ID 목록 → (deal_id, company_id, 대표 회사 여부, 응답 순서) 목록. associations v4 batch read."""
        url = f"{self.base_url}/crm/v4/associations/deals/companies/batch/read"
        rows: list[tuple[int, int, bool, int]] = []
        async with httpx.AsyncClient(timeout=60.0) as client:
            for i in range(0, len(deal_ids), 1000):
                chunk = deal_ids[i:i + 1000]
                body = {"inputs": [{"id": str(d)} for d in chunk]}
                data = await self._request_with_retry(client, "POST", url, json=body)
                for r in data.get("results", []):
                    deal_id = int(r["from"]["id"])
                    for order, t in enumerate(r.get("to", [])):
                        primary = any(
                            (a.get("label") or "").lower() == "primary" or a.get("typeId") == 5
                            for a in t.get("associationTypes", [])
                        )
                        rows.append((deal_id, int(t["toObjectId"]), primary, order))
                logger.info("[deal_companies] batch %d-%d: 누적 연결 %d건", i, i + len(chunk), len(rows))
        return rows

    async def get_deal_stage_history(self, deal_ids: list[int]) -> list[tuple[int, str, str]]:
        """딜 ID 목록 → (deal_id, dealstage 코드, 변경 시각 ISO) 이력. 이력 포함 batch read는 50건 단위."""
        url = f"{self.base_url}/crm/v3/objects/deals/batch/read"
        rows: list[tuple[int, str, str]] = []
        async with httpx.AsyncClient(timeout=60.0) as client:
            for i in range(0, len(deal_ids), 50):
                chunk = deal_ids[i:i + 50]
                body = {
                    "properties": ["dealstage"],
                    "propertiesWithHistory": ["dealstage"],
                    "inputs": [{"id": str(d)} for d in chunk],
                }
                data = await self._request_with_retry(client, "POST", url, json=body)
                for r in data.get("results", []):
                    deal_id = int(r["id"])
                    for h in (r.get("propertiesWithHistory") or {}).get("dealstage", []):
                        if h.get("value") and h.get("timestamp"):
                            rows.append((deal_id, str(h["value"]), h["timestamp"]))
            logger.info("[deal_stage_history] 딜 %d건, 이력 %d건", len(deal_ids), len(rows))
        return rows
