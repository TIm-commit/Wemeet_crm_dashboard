"""매출현황 탭 데이터: Drive의 '위밋 전사 매출현황' 엑셀에서 '대시보드'·'전사통합' 시트를 읽는다.

- 엑셀 파일은 저장소에 넣지 않는다(공개 저장소).
- 읽는 순서
    1) SALES_XLSX_PATH (로컬 테스트용 파일 경로)
    2) Drive 서비스 계정: SALES_XLSX_FILE_ID + [gdrive_service_account] (또는 GDRIVE_SERVICE_ACCOUNT_JSON)
    3) 매출현황 탭에서 업로드한 파일: data/sales_upload.xlsx (+ 업로드 정보 data/sales_upload.json)
       Streamlit Cloud가 재시작되면 data/ 가 비워진다. 그래서 보관용 GitHub 비공개 저장소가 설정돼 있으면
       업로드할 때 거기에도 저장하고, data/ 에 파일이 없을 때 거기서 다시 받아 온다.
         SALES_STORE_GITHUB_REPO   예: "TIm-commit/wemeet-dashboard-data" (반드시 비공개 저장소)
         SALES_STORE_GITHUB_TOKEN  그 저장소에만 Contents 읽기·쓰기 권한이 있는 fine-grained 토큰
- 셀 좌표 대신 '월', '제품', '고객사', '구분' 같은 머리글 글자로 위치를 찾아, 행이 조금 밀려도 읽히게 한다.
"""
from __future__ import annotations

import io
import json
import os
import re
import warnings
from datetime import datetime, timezone

DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
UPLOAD_PATH = os.path.join("data", "sales_upload.xlsx")
UPLOAD_META = os.path.join("data", "sales_upload.json")
REQUIRED_SHEETS = ("대시보드", "전사통합")


STORE_DIR = "sales"   # 보관 저장소 안의 폴더

# 엑셀 안에서 같은 제품을 표마다 다르게 적은 이름 → 화면 표기 (사용자 결정: LOS로 통일, 2026-12-19)
PRODUCT_ALIASES = {"RS_RooutyPlus": "LOS", "LOS_RooutyPlus": "LOS"}


def _prod(name: str) -> str:
    return PRODUCT_ALIASES.get(name, name)


def _cfg(secrets, key):
    if secrets is not None:
        try:
            v = secrets.get(key)
            if v:
                return str(v)
        except Exception:
            pass
    return os.environ.get(key)


def _store(secrets):
    repo, token = _cfg(secrets, "SALES_STORE_GITHUB_REPO"), _cfg(secrets, "SALES_STORE_GITHUB_TOKEN")
    return (repo, token) if repo and token else None


def _gh(token):
    import httpx
    return httpx.Client(base_url="https://api.github.com", timeout=60, headers={
        "Authorization": f"Bearer {token}", "X-GitHub-Api-Version": "2022-11-28",
        "Accept": "application/vnd.github+json"})


def _gh_put(client, repo, path, content: bytes, message):
    import base64
    url = f"/repos/{repo}/contents/{path}"
    cur = client.get(url)
    body = {"message": message, "content": base64.b64encode(content).decode()}
    if cur.status_code == 200:
        body["sha"] = cur.json()["sha"]
    elif cur.status_code != 404:
        cur.raise_for_status()
    client.put(url, json=body).raise_for_status()


def store_configured(secrets) -> bool:
    return _store(secrets) is not None


def restore_upload(secrets) -> bool:
    """data/ 에 업로드 파일이 없으면 보관 저장소에서 받아 온다. 받아 왔으면 True."""
    st_cfg = _store(secrets)
    if not st_cfg or os.path.exists(UPLOAD_PATH):
        return False
    repo, token = st_cfg
    with _gh(token) as c:
        raw = {"Accept": "application/vnd.github.raw+json"}
        x = c.get(f"/repos/{repo}/contents/{STORE_DIR}/sales_upload.xlsx", headers=raw)
        if x.status_code == 404:
            return False
        x.raise_for_status()
        m = c.get(f"/repos/{repo}/contents/{STORE_DIR}/sales_upload.json", headers=raw)
    os.makedirs(os.path.dirname(UPLOAD_PATH), exist_ok=True)
    with open(UPLOAD_PATH, "wb") as f:
        f.write(x.content)
    if m.status_code == 200:
        with open(UPLOAD_META, "wb") as f:
            f.write(m.content)
    return True


def save_upload(data: bytes, filename: str, uploaded_by: str, secrets=None) -> bool:
    """업로드한 엑셀을 검사한 뒤 저장한다. 필요한 시트가 없으면 ValueError.
    보관 저장소가 설정돼 있으면 거기에도 저장하고 True를 돌려준다 (실패하면 RuntimeError, 로컬 저장은 유지)."""
    try:
        wb = _open_workbook(data)
    except Exception:
        raise ValueError("엑셀(.xlsx) 파일을 열 수 없습니다. 파일이 손상됐거나 다른 형식입니다.")
    missing = [n for n in REQUIRED_SHEETS if n not in wb.sheetnames]
    if missing:
        raise ValueError(f"엑셀에 {', '.join(missing)} 시트가 없습니다.")
    os.makedirs(os.path.dirname(UPLOAD_PATH), exist_ok=True)
    with open(UPLOAD_PATH, "wb") as f:
        f.write(data)
    meta = {"name": filename, "uploaded_by": uploaded_by,
            "uploaded_at": datetime.now(timezone.utc).isoformat()}
    meta_bytes = json.dumps(meta, ensure_ascii=False).encode("utf-8")
    with open(UPLOAD_META, "wb") as f:
        f.write(meta_bytes)

    st_cfg = _store(secrets)
    if not st_cfg:
        return False
    repo, token = st_cfg
    try:
        with _gh(token) as c:
            msg = f"매출현황 엑셀 업로드: {filename} ({uploaded_by})"
            _gh_put(c, repo, f"{STORE_DIR}/sales_upload.xlsx", data, msg)
            _gh_put(c, repo, f"{STORE_DIR}/sales_upload.json", meta_bytes, msg)
    except Exception as e:
        raise RuntimeError(f"화면에는 반영했지만 보관 저장소 저장에 실패했습니다 (재시작하면 사라짐): {e}")
    return True


def upload_stamp() -> float | None:
    """업로드 파일의 수정 시각 (캐시 키). 없으면 None."""
    return os.path.getmtime(UPLOAD_PATH) if os.path.exists(UPLOAD_PATH) else None


def _drive_configured(secrets) -> bool:
    fid = None
    if secrets is not None:
        try:
            fid = secrets.get("SALES_XLSX_FILE_ID")
        except Exception:
            fid = None
    return bool((fid or os.environ.get("SALES_XLSX_FILE_ID")) and _service_account_info(secrets))


# ───────────────────────── Drive ─────────────────────────

def _service_account_info(secrets=None) -> dict | None:
    if secrets is not None:
        try:
            if "gdrive_service_account" in secrets:
                return dict(secrets["gdrive_service_account"])
            if "GDRIVE_SERVICE_ACCOUNT_JSON" in secrets:
                return json.loads(str(secrets["GDRIVE_SERVICE_ACCOUNT_JSON"]))
        except Exception:
            pass
    raw = os.environ.get("GDRIVE_SERVICE_ACCOUNT_JSON")
    return json.loads(raw) if raw else None


def fetch_xlsx(secrets=None) -> tuple[bytes, dict]:
    """엑셀 바이트와 파일 정보(name, modified_time)를 돌려준다."""
    local = os.environ.get("SALES_XLSX_PATH")
    if local:
        with open(local, "rb") as f:
            data = f.read()
        mtime = datetime.fromtimestamp(os.path.getmtime(local), timezone.utc).isoformat()
        return data, {"name": os.path.basename(local), "modified_time": mtime}

    if not _drive_configured(secrets):
        if not os.path.exists(UPLOAD_PATH):
            raise RuntimeError("아직 올린 매출현황 엑셀이 없습니다. 화면 위 '📤 매출현황 엑셀 업로드'에서 파일을 올려 주세요.")
        with open(UPLOAD_PATH, "rb") as f:
            data = f.read()
        meta = {}
        if os.path.exists(UPLOAD_META):
            with open(UPLOAD_META, encoding="utf-8") as f:
                meta = json.load(f)
        return data, {"name": meta.get("name"), "uploaded_by": meta.get("uploaded_by"),
                      "uploaded_at": meta.get("uploaded_at"), "via": "upload"}

    file_id = None
    if secrets is not None:
        try:
            file_id = secrets.get("SALES_XLSX_FILE_ID")
        except Exception:
            file_id = None
    file_id = file_id or os.environ.get("SALES_XLSX_FILE_ID")
    info = _service_account_info(secrets)
    if not file_id or not info:
        raise RuntimeError("매출현황 연결 설정이 없습니다 (SALES_XLSX_FILE_ID, gdrive_service_account).")

    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession

    creds = service_account.Credentials.from_service_account_info(info, scopes=[DRIVE_SCOPE])
    s = AuthorizedSession(creds)
    base = f"https://www.googleapis.com/drive/v3/files/{file_id}"
    meta = s.get(base, params={"fields": "name,modifiedTime", "supportsAllDrives": "true"}, timeout=30)
    if meta.status_code == 404:
        raise RuntimeError(f"파일을 찾을 수 없습니다. 엑셀 파일을 서비스 계정({info.get('client_email')})에 공유했는지 확인하세요.")
    meta.raise_for_status()
    r = s.get(base, params={"alt": "media", "supportsAllDrives": "true"}, timeout=120)
    r.raise_for_status()
    m = meta.json()
    return r.content, {"name": m.get("name"), "modified_time": m.get("modifiedTime")}


# ───────────────────────── 공통 ─────────────────────────

def _num(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(",", "").strip())
    except ValueError:
        return None


def _txt(v) -> str:
    return "" if v is None else str(v).strip()


def _merged_filler(ws):
    """병합 셀은 왼쪽 위 칸에만 값이 있으므로, 좌표 → 병합 시작 칸 값 사전을 만든다."""
    fill = {}
    for rng in ws.merged_cells.ranges:
        v = ws.cell(rng.min_row, rng.min_col).value
        for r in range(rng.min_row, rng.max_row + 1):
            for c in range(rng.min_col, rng.max_col + 1):
                fill[(r, c)] = v
    return lambda r, c: fill.get((r, c), ws.cell(r, c).value)


def _find(ws, text, col=None, start=1, end=None):
    end = end or ws.max_row
    cols = [col] if col else range(1, ws.max_column + 1)
    for r in range(start, end + 1):
        for c in cols:
            if _txt(ws.cell(r, c).value) == text:
                return r, c
    return None


# ───────────────────────── '대시보드' 시트 ─────────────────────────

def parse_dashboard(ws) -> dict:
    out = {"title": _txt(ws["A1"].value), "monthly": None, "top3": [], "new_customers": []}

    # 1. 월별 제품 매출표: A열 '월' 머리글 → 오른쪽으로 '합계'까지
    hit = _find(ws, "월", col=1, end=40)
    if hit:
        hr = hit[0]
        cols = []
        c = 2
        while c <= ws.max_column and _txt(ws.cell(hr, c).value):
            cols.append((c, _prod(_txt(ws.cell(hr, c).value))))
            c += 1
        products = list(dict.fromkeys(name for _, name in cols if name != "합계"))  # 별칭 통일로 겹치면 한 번만
        total_col = next((ci for ci, name in cols if name == "합계"), None)
        rows = []
        r = hr + 1
        while r <= ws.max_row and _txt(ws.cell(r, 1).value).endswith("월"):
            vals = {}
            for ci, name in cols:
                if name != "합계":
                    vals[name] = vals.get(name, 0) + (_num(ws.cell(r, ci).value) or 0)
            total = _num(ws.cell(r, total_col).value) if total_col else None
            rows.append({"month": _txt(ws.cell(r, 1).value), "values": vals,
                         "total": total if total is not None else sum(vals.values())})
            r += 1
        # 표 제목('1. 2026 월별 매출현황 ...')에서 연도를 읽는다
        year = None
        for rr in range(hr - 1, 0, -1):
            m = re.search(r"(20\d\d)", _txt(ws.cell(rr, 1).value))
            if m:
                year = int(m.group(1))
                break
        out["monthly"] = {"year": year, "products": products, "rows": rows}

    # 3. 제품별 상위 3 고객사: '제품' | '순위' | '고객사' | '매출액' 머리글
    hit = _find(ws, "순위", col=2)
    if hit:
        hr = hit[0]
        cell = _merged_filler(ws)
        r, product = hr + 1, ""
        while r <= ws.max_row:
            a, rank = _txt(cell(r, 1)), _num(ws.cell(r, 2).value)
            if rank is None and not a:
                break
            product = _prod(a) if a else product
            cust = _txt(ws.cell(r, 3).value)
            if cust:
                out["top3"].append({"product": product, "rank": int(rank or 0), "customer": cust,
                                    "amount": _num(ws.cell(r, 4).value) or 0})
            r += 1

    # 4. 당월 신규 고객사: A열 '고객사' 머리글 아래, A열이 빌 때까지.
    #    머리글 행에서 '이번달…'·'전월…'·'제품' 열을 글자로 찾는다 (없으면 B·C열, 제품은 생략).
    hit = _find(ws, "고객사", col=1, start=(hit[0] + 1) if hit else 1)
    if hit:
        hr = hit[0]
        heads = {c: _txt(ws.cell(hr, c).value).replace(" ", "") for c in range(2, min(ws.max_column, 12) + 1)}
        col_of = lambda pred, default: next((c for c, h in heads.items() if pred(h)), default)  # noqa: E731
        c_this = col_of(lambda h: h.startswith("이번"), 2)
        c_prev = col_of(lambda h: h.startswith("전월"), 3)
        c_prod = col_of(lambda h: h == "제품", None)
        r = hr + 1
        while r <= ws.max_row and _txt(ws.cell(r, 1).value):
            out["new_customers"].append({"customer": _txt(ws.cell(r, 1).value),
                                         "product": _prod(_txt(ws.cell(r, c_prod).value)) if c_prod else "",
                                         "this_month": _num(ws.cell(r, c_this).value) or 0,
                                         "prev_month": _num(ws.cell(r, c_prev).value) or 0})
            r += 1
    return out


# ───────────────────────── '전사통합' 시트 ─────────────────────────

def parse_company(ws) -> dict:
    hit = _find(ws, "구분", end=15)
    if not hit:
        return {"years": [], "rows": [], "by_part": []}
    hr, kind_col = hit
    metric_col = kind_col + 1
    cell = _merged_filler(ws)

    # 연도 블록: 머리글 행의 '1월'~'12월' + '합계'. 연도 글자는 바로 위 행의 합계 칸에 있다.
    years, block = [], []
    for c in range(metric_col + 1, ws.max_column + 1):
        h = _txt(ws.cell(hr, c).value)
        if h.endswith("월"):
            block.append(c)
        elif h == "합계" and block:
            label = _txt(ws.cell(hr - 1, c).value).replace("년", "")
            try:
                year = int(label)
            except ValueError:
                year = (years[-1]["year"] + 1) if years else 0
            years.append({"year": year, "month_cols": block, "total_col": c})
            block = []

    def series(r):
        return {str(y["year"]): {"months": [_num(ws.cell(r, c).value) for c in y["month_cols"]],
                                 "total": _num(ws.cell(r, y["total_col"]).value)} for y in years}

    # 파트·제품별 목표/실적 행: '구분' 열 값이 '목표'/'실적'인 행. '월별' 요약이 나오면 끝.
    rows, r = [], hr + 1
    while r <= ws.max_row:
        kind = _txt(cell(r, kind_col))
        if kind in ("월별", "분기별", "반기별"):
            break
        metric = _txt(ws.cell(r, metric_col).value)
        if kind in ("목표", "실적") and metric in ("매출액", "거래처수"):
            part = _txt(cell(r, kind_col - 3)).replace("\n", " ").replace("  ", " ")
            group = _txt(cell(r, kind_col - 2))
            product = _txt(cell(r, kind_col - 1)) or group
            rows.append({"part": part, "group": group, "product": product,
                         "kind": kind, "metric": metric, "years": series(r)})
        r += 1

    # 월별 요약(파트별 실적 매출): '월별' 블록의 지표 열 이름(SaaS, LOS, DX, 해외, 제주오늘, 합계)
    by_part = []
    hit2 = _find(ws, "월별", col=kind_col, start=r - 1)
    if hit2:
        rr = hit2[0]
        while rr <= ws.max_row and _txt(cell(rr, kind_col)) in ("월별", ""):
            name = _txt(ws.cell(rr, metric_col).value)
            if not name:
                break
            by_part.append({"part": name, "years": series(rr)})
            rr += 1

    return {"years": [y["year"] for y in years], "rows": rows, "by_part": by_part}


# ───────────────────────── '담당자별' 시트 (선택) ─────────────────────────

def parse_owner(ws) -> dict | None:
    """A열 '담당자' 머리글 행 아래로 '담당자 / 제품 / 거래처 / 1월~12월 / 합계' 한 줄씩 읽는다.
    '전체 합계' 행은 건너뛰고(화면에서 다시 더함), 담당자 칸이 빈 줄에서 멈춘다."""
    import re
    hit = _find(ws, "담당자", col=1, end=15)
    if not hit:
        return None
    hr = hit[0]
    # 같은 행 오른쪽에 '담당자별 월별 합계' 표가 또 있으므로, 머리글은 처음 나온 열을 쓴다
    head = {}
    for c in range(1, min(ws.max_column, 40) + 1):
        head.setdefault(_txt(ws.cell(hr, c).value), c)
    if "제품" not in head or "거래처" not in head:
        return None
    months = []
    for m in range(1, 13):
        c = head.get(f"{m}월")
        if c:
            months.append((m, c))
    m_year = re.search(r"(20\d{2})", _txt(ws["A1"].value))
    rows = []
    for r in range(hr + 1, ws.max_row + 1):
        owner = _txt(ws.cell(r, 1).value)
        if not owner:
            break
        if owner.replace(" ", "") == "전체합계":
            continue
        vals = [_num(ws.cell(r, c).value) or 0 for _, c in months]
        rows.append({"owner": owner, "product": _prod(_txt(ws.cell(r, head["제품"]).value)) or "(제품 없음)",
                     "customer": _txt(ws.cell(r, head["거래처"]).value) or "(거래처 없음)",
                     "values": vals, "total": sum(vals)})
    return {"title": _txt(ws["A1"].value), "year": int(m_year.group(1)) if m_year else None,
            "months": [f"{m}월" for m, _ in months], "rows": rows}


# ───────────────────────── 진입점 ─────────────────────────

def _open_workbook(data: bytes):
    import openpyxl
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # 피벗 캐시 경고 등
        return openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=False)


def load_sales_sheet(secrets=None) -> dict:
    data, meta = fetch_xlsx(secrets)
    wb = _open_workbook(data)
    out = {"source": {**meta, "fetched_at": datetime.now(timezone.utc).isoformat()}}
    out["dashboard"] = parse_dashboard(wb["대시보드"]) if "대시보드" in wb.sheetnames else None
    out["company"] = parse_company(wb["전사통합"]) if "전사통합" in wb.sheetnames else None
    out["owner"] = parse_owner(wb["담당자별"]) if "담당자별" in wb.sheetnames else None
    return out
