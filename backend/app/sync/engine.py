from __future__ import annotations

"""증분 동기화 엔진 (PRD 4.4 ~ 4.6).

흐름:
1. sync_metadata에서 last_successful_sync_at 조회 (커서)
2. HubSpot Search API 호출 (hs_lastmodifieddate >= 커서)
3. Raw Layer 테이블에 Upsert (hs_object_id 기준)
4. archived 레코드 처리
5. sync_metadata 업데이트
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import json

from sqlalchemy import inspect
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.hubspot.client import HubSpotClient
from app.models.raw import RAW_MODEL_MAP, RawCall, RawCallContact, RawDeal, RawDealCompany, RawDealContact, RawDealStageHistory
from app.models.sync_metadata import SyncMetadata

logger = logging.getLogger(__name__)


def _parse_value(value: Any, column_type: str) -> Any:
    """HubSpot API 응답 값을 SQLAlchemy 컬럼 타입에 맞게 변환."""
    if value is None or value == "":
        return None

    if column_type in ("BIGINT", "INTEGER"):
        try:
            return int(value)
        except (ValueError, TypeError):
            return None

    if column_type in ("NUMERIC", "FLOAT"):
        try:
            return float(value)
        except (ValueError, TypeError):
            return None

    if column_type == "BOOLEAN":
        if isinstance(value, bool):
            return value
        return str(value).lower() == "true"

    if "TIMESTAMP" in column_type or "DATETIME" in column_type:
        if isinstance(value, datetime):
            return value
        try:
            # HubSpot은 ISO 8601 또는 밀리초 타임스탬프를 반환
            if isinstance(value, (int, float)):
                return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return None

    return str(value)


def _build_upsert_row(
    record: dict[str, Any], model_class: type
) -> dict[str, Any]:
    """HubSpot API 레코드 1건을 DB row dict로 변환.

    - hs_object_id: PK
    - raw_properties: 원본 properties 전체를 JSON으로 저장
    - 나머지: 모델에 정의된 컬럼명과 매칭되는 프로퍼티를 타입 변환하여 매핑
    """
    properties = record.get("properties", {})
    mapper = inspect(model_class)

    row: dict[str, Any] = {
        "hs_object_id": int(record["id"]),
        "raw_properties": properties,
        "is_archived": record.get("archived", False),
        "synced_at": datetime.now(timezone.utc),
    }

    for column in mapper.columns:
        col_name = column.key
        if col_name in ("hs_object_id", "raw_properties", "is_archived", "synced_at"):
            continue

        # HubSpot 프로퍼티명과 DB 컬럼명 매칭
        hs_value = properties.get(col_name)
        if hs_value is not None:
            row[col_name] = _parse_value(hs_value, str(column.type))

    return row


def _get_or_create_metadata(db: Session, object_type: str) -> SyncMetadata:
    """sync_metadata 레코드를 조회하거나, 없으면 생성."""
    meta = db.query(SyncMetadata).filter_by(object_type=object_type).first()
    if not meta:
        meta = SyncMetadata(object_type=object_type, status="idle")
        db.add(meta)
        db.commit()
        db.refresh(meta)
    return meta


def _upsert_batch(
    db: Session, model_class: type, rows: list[dict[str, Any]]
) -> int:
    """SQLite ON CONFLICT DO UPDATE로 배치 Upsert 처리.

    PRD 4.3: hs_object_id를 PK로 사용하여 Upsert.
    PRD 4.6: 동일 레코드에 대해 API 응답의 수정 시각이 로컬 DB와 같거나 앞설 경우 업데이트.
    """
    if not rows:
        return 0

    table = model_class.__table__

    # SQLite JSON 컬럼은 dict를 자동 직렬화하지 않으므로 명시적 변환
    for row in rows:
        if "raw_properties" in row and isinstance(row["raw_properties"], dict):
            row["raw_properties"] = json.dumps(row["raw_properties"], ensure_ascii=False)

    total_affected = 0
    for row in rows:
        # UPDATE 대상 컬럼 (PK 제외)
        update_columns = {
            col.name: getattr(sqlite_insert(table).excluded, col.name)
            for col in table.columns
            if col.name != "hs_object_id"
        }

        stmt = (
            sqlite_insert(table)
            .values(row)
            .on_conflict_do_update(
                index_elements=["hs_object_id"],
                set_=update_columns,
                # Conflict Resolution: API 수정 시각이 로컬과 같거나 최신일 때 업데이트
                # (같을 때도 갱신: num_associated_deals 같은 계산 프로퍼티는
                #  수정 시각 변화 없이 값이 바뀔 수 있고, 백필 시 새 프로퍼티를 채워야 함)
                where=(
                    table.c.hs_lastmodifieddate.is_(None)
                    | (
                        sqlite_insert(table).excluded.hs_lastmodifieddate
                        >= table.c.hs_lastmodifieddate
                    )
                ),
            )
        )
        result = db.execute(stmt)
        total_affected += result.rowcount

    db.commit()
    return total_affected


ALWAYS_FULL_SYNC = {"deals"}

# 새 속성을 추가했을 때 기존 레코드에도 값을 채우기 위해 한 번만 전체 동기화한다.
# 값은 SyncMetadata object_type 표식 이름 (성공하면 기록되어 다음부터는 증분 동기화)
PROPERTY_BACKFILL = {"contacts": "contacts_backfill_v3_mql_entry_dates"}


async def incremental_sync(object_type: str) -> dict[str, Any]:
    """단일 객체 유형에 대한 증분 동기화 실행.

    핵심 안전 장치:
    - last_successful_sync_at은 전체 성공 시에만 갱신 (커서 보호)
    - 실패 시 커서를 건드리지 않아 다음 실행에서 같은 지점부터 재시도
    - 배치 중간 실패 시 이미 upsert된 데이터는 보존 (멱등성)
    - DB 에러 시 명시적 rollback
    """
    db = SessionLocal()
    client = HubSpotClient()

    model_class = RAW_MODEL_MAP.get(object_type)
    if not model_class:
        raise ValueError(f"Unknown object type: {object_type}")

    meta = _get_or_create_metadata(db, object_type)
    cursor_before = meta.last_successful_sync_at  # 실패 시 복원용

    # 동기화 시작 표시
    meta.status = "running"
    meta.last_error = None
    db.commit()

    sync_started_at = datetime.now(timezone.utc)

    try:
        # 1) HubSpot API 호출 (증분 또는 전체)
        #    딜은 건수가 적고 최근 활동일(notes_last_updated) 같은 계산 속성이
        #    수정 시각과 무관하게 바뀔 수 있어 매번 전체 동기화
        backfill_key = PROPERTY_BACKFILL.get(object_type)
        need_backfill = bool(backfill_key) and db.query(SyncMetadata).filter(
            SyncMetadata.object_type == backfill_key,
            SyncMetadata.last_successful_sync_at.isnot(None),
        ).first() is None
        if object_type in ALWAYS_FULL_SYNC:
            logger.info("[%s] Full sync (always)", object_type)
            records = await client.get_all_objects(object_type)
        elif need_backfill:
            logger.info("[%s] Full sync (new property backfill: %s)", object_type, backfill_key)
            records = await client.get_all_objects(object_type)
        elif meta.last_successful_sync_at:
            logger.info(
                "[%s] Incremental sync since %s",
                object_type, meta.last_successful_sync_at.isoformat(),
            )
            records = await client.get_recently_modified(
                object_type, meta.last_successful_sync_at
            )
        else:
            logger.info("[%s] Full sync (first run)", object_type)
            records = await client.get_all_objects(object_type)

        if not records:
            logger.info("[%s] No new/modified records found", object_type)
            meta.status = "idle"
            meta.last_successful_sync_at = sync_started_at
            meta.last_sync_count = 0
            db.commit()
            return {"object_type": object_type, "synced": 0, "status": "idle"}

        # 2) API 응답을 DB row로 변환
        rows = [_build_upsert_row(record, model_class) for record in records]

        # 3) 배치 Upsert (500건 단위) — 배치별 커밋으로 부분 성공 보존
        batch_size = 500
        total_upserted = 0
        for i in range(0, len(rows), batch_size):
            batch = rows[i : i + batch_size]
            try:
                upserted = _upsert_batch(db, model_class, batch)
                total_upserted += upserted
                logger.info(
                    "[%s] Upserted batch %d-%d (%d rows affected)",
                    object_type, i, i + len(batch), upserted,
                )
            except Exception as batch_err:
                db.rollback()
                logger.error(
                    "[%s] Batch %d-%d failed: %s (이전 배치까지 %d건 저장됨)",
                    object_type, i, i + len(batch), str(batch_err), total_upserted,
                )
                raise

        # 4) 전체 성공 시에만 커서 갱신
        meta.status = "idle"
        meta.last_successful_sync_at = sync_started_at
        meta.last_sync_count = total_upserted
        meta.last_error = None
        if need_backfill:
            marker = _get_or_create_metadata(db, backfill_key)
            marker.status = "idle"
            marker.last_successful_sync_at = sync_started_at
            marker.last_sync_count = total_upserted
        db.commit()

        logger.info(
            "[%s] Sync completed: %d records fetched, %d upserted",
            object_type, len(records), total_upserted,
        )

        return {
            "object_type": object_type,
            "fetched": len(records),
            "synced": total_upserted,
            "status": "idle",
        }

    except Exception as e:
        logger.exception("[%s] Sync failed: %s", object_type, str(e))
        try:
            db.rollback()
            # 커서를 실패 전 상태로 복원 (다음 실행에서 같은 지점부터 재시도)
            meta = _get_or_create_metadata(db, object_type)
            meta.status = "failed"
            meta.last_error = str(e)[:2000]
            meta.last_successful_sync_at = cursor_before  # 커서 보호
            db.commit()
        except Exception:
            logger.exception("[%s] Failed to update metadata after error", object_type)
        raise

    finally:
        db.close()


async def sync_deal_contact_associations() -> dict[str, Any]:
    """딜카드 ↔ 연락처 연결을 HubSpot에서 전체 다시 받아 raw_deal_contacts를 교체.

    SQL 전환(딜카드와 연결된 연락처) 판단용. 연락처 수정 시각과 무관하게 항상 최신.
    """
    db = SessionLocal()
    meta = _get_or_create_metadata(db, "deal_contacts")
    started = datetime.now(timezone.utc)
    try:
        deal_ids = [
            r[0] for r in db.query(RawDeal.hs_object_id)
            .filter(RawDeal.is_archived == False)  # noqa: E712
            .all()
        ]
        client = HubSpotClient()
        pairs = await client.get_deal_contact_associations(deal_ids)
        company_rows = await client.get_deal_company_associations(deal_ids)

        db.query(RawDealContact).delete()
        db.bulk_insert_mappings(
            RawDealContact,
            [{"deal_id": d, "contact_id": c, "synced_at": started} for d, c in set(pairs)],
        )
        # 딜 ↔ 회사 (M3 회사 기준 판단용)
        db.query(RawDealCompany).delete()
        db.bulk_insert_mappings(
            RawDealCompany,
            [{"deal_id": d, "company_id": c, "is_primary": p, "position": o, "synced_at": started}
             for d, c, p, o in company_rows],
        )
        meta.status = "idle"
        meta.last_successful_sync_at = started
        meta.last_sync_count = len(set(pairs))
        meta.last_error = None
        co_meta = _get_or_create_metadata(db, "deal_companies")
        co_meta.status = "idle"
        co_meta.last_successful_sync_at = started
        co_meta.last_sync_count = len(company_rows)
        co_meta.last_error = None
        db.commit()
        logger.info("[deal_contacts] 딜 %d건, 연결 %d건 저장", len(deal_ids), len(set(pairs)))
        logger.info("[deal_companies] 딜-회사 연결 %d건 저장", len(company_rows))
        return {"object_type": "deal_contacts", "deals": len(deal_ids), "links": len(set(pairs))}
    except Exception as e:
        db.rollback()
        meta = _get_or_create_metadata(db, "deal_contacts")
        meta.status = "failed"
        meta.last_error = str(e)[:2000]
        db.commit()
        logger.exception("[deal_contacts] 연결 동기화 실패: %s", e)
        raise
    finally:
        db.close()


async def sync_call_contact_associations() -> dict[str, Any]:
    """통화 ↔ 연락처 연결을 HubSpot에서 전체 다시 받아 raw_call_contacts를 교체 (KPI D1·D2용)."""
    db = SessionLocal()
    meta = _get_or_create_metadata(db, "call_contacts")
    started = datetime.now(timezone.utc)
    try:
        call_ids = [
            r[0] for r in db.query(RawCall.hs_object_id)
            .filter(RawCall.is_archived == False)  # noqa: E712
            .all()
        ]
        pairs = set(await HubSpotClient().get_call_contact_associations(call_ids))
        db.query(RawCallContact).delete()
        db.bulk_insert_mappings(
            RawCallContact,
            [{"call_id": c, "contact_id": p, "synced_at": started} for c, p in pairs],
        )
        meta.status = "idle"
        meta.last_successful_sync_at = started
        meta.last_sync_count = len(pairs)
        meta.last_error = None
        db.commit()
        logger.info("[call_contacts] 통화 %d건, 연결 %d건 저장", len(call_ids), len(pairs))
        return {"object_type": "call_contacts", "calls": len(call_ids), "links": len(pairs)}
    except Exception as e:
        db.rollback()
        meta = _get_or_create_metadata(db, "call_contacts")
        meta.status = "failed"
        meta.last_error = str(e)[:2000]
        db.commit()
        logger.exception("[call_contacts] 연결 동기화 실패: %s", e)
        raise
    finally:
        db.close()


STAGE_HISTORY_DAYS = None  # None = 모든 딜의 단계 이력을 받는다 (카드현황 '카드 수 변화'가 올해 1월부터 되돌려 계산하므로)


async def sync_deal_stage_history() -> dict[str, Any]:
    """최근 수정된 딜의 단계 변경 이력을 HubSpot에서 받아 raw_deal_stage_history를 교체."""
    db = SessionLocal()
    meta = _get_or_create_metadata(db, "deal_stage_history")
    started = datetime.now(timezone.utc)
    cutoff = started - timedelta(days=STAGE_HISTORY_DAYS) if STAGE_HISTORY_DAYS else None
    try:
        deal_ids = []
        for deal_id, modified in (
            db.query(RawDeal.hs_object_id, RawDeal.hs_lastmodifieddate)
            .filter(RawDeal.is_archived == False)  # noqa: E712
            .all()
        ):
            if modified is None:
                continue
            if modified.tzinfo is None:
                modified = modified.replace(tzinfo=timezone.utc)
            if cutoff is None or modified >= cutoff:
                deal_ids.append(deal_id)
        rows = await HubSpotClient().get_deal_stage_history(deal_ids)

        db.query(RawDealStageHistory).delete()
        db.bulk_insert_mappings(
            RawDealStageHistory,
            [
                {
                    "deal_id": d,
                    "stage_code": code,
                    "changed_at": datetime.fromisoformat(ts.replace("Z", "+00:00")),
                    "synced_at": started,
                }
                for d, code, ts in set(rows)
            ],
        )
        meta.status = "idle"
        meta.last_successful_sync_at = started
        meta.last_sync_count = len(set(rows))
        meta.last_error = None
        db.commit()
        return {"object_type": "deal_stage_history", "deals": len(deal_ids), "rows": len(set(rows))}
    except Exception as e:
        db.rollback()
        meta = _get_or_create_metadata(db, "deal_stage_history")
        meta.status = "failed"
        meta.last_error = str(e)[:2000]
        db.commit()
        logger.exception("[deal_stage_history] 단계 이력 동기화 실패: %s", e)
        raise
    finally:
        db.close()


async def full_sync(object_type: str) -> dict[str, Any]:
    """강제 전체 동기화 (커서 리셋 후 실행).

    PRD 4.4 초기 동기화: 모든 과거 데이터를 수집, 최초 1회만 실행.
    Admin의 Force Sync 버튼에서도 사용.
    """
    db = SessionLocal()
    try:
        meta = _get_or_create_metadata(db, object_type)
        meta.last_successful_sync_at = None  # 커서 리셋
        db.commit()
    finally:
        db.close()

    return await incremental_sync(object_type)


async def sync_all() -> list[dict[str, Any]]:
    """모든 객체 유형을 순차적으로 증분 동기화."""
    results = []
    for object_type in RAW_MODEL_MAP:
        result = await incremental_sync(object_type)
        results.append(result)
    return results
