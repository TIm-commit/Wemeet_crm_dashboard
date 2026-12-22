"""Streamlit Cloud 배포용 — 로컬과 동일한 Chart.js 대시보드 렌더링."""
from __future__ import annotations

import json
import os
import sys
import asyncio
import logging
from datetime import datetime

# backend 동기화 로그(예: [deal_companies])를 Streamlit Cloud 로그 화면에 출력
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

_this_dir = os.path.dirname(os.path.abspath(__file__)) if "__file__" in dir() else os.getcwd()
if os.path.exists("/mount/src/wemeet_crm_dashboard"):
    _this_dir = "/mount/src/wemeet_crm_dashboard"
_backend_path = os.path.join(_this_dir, "backend")
if _backend_path not in sys.path:
    sys.path.insert(0, _backend_path)
os.chdir(_this_dir)

# ── backend 코드 변경 시 모듈 다시 불러오기 ──
# Streamlit은 이 스크립트만 다시 실행하고, 한 번 import한 backend/app 모듈은 프로세스에 남겨 둔다.
# 배포로 backend 코드가 바뀌어도 옛 코드가 계속 실행되는 것을 막기 위해, 소스 수정 시각이 바뀌면 app.* 모듈을 비운다.
import glob as _glob

import hashlib as _hashlib
import importlib as _importlib

def _backend_signature() -> str:
    # 수정 시각은 배포 환경에 따라 바뀌지 않을 수 있어 파일 내용으로 변경 여부를 확인한다.
    h = _hashlib.md5()
    for f in sorted(_glob.glob(os.path.join(_backend_path, "app", "**", "*.py"), recursive=True)):
        h.update(f.encode("utf-8"))
        with open(f, "rb") as _fh:
            h.update(_fh.read())
    return h.hexdigest()


def _purge_backend_modules() -> None:
    for _name in [m for m in list(sys.modules) if m == "app" or m.startswith("app.")]:
        del sys.modules[_name]
    _importlib.invalidate_caches()

_sig = _backend_signature()
if "app" in sys.modules and getattr(sys.modules["app"], "_code_sig", None) != _sig:
    _purge_backend_modules()
import app as _app_pkg  # noqa: E402
_app_pkg._code_sig = _sig

import streamlit as st

# ── .env 파일 로드 (로컬 실행용) ──
_env_path = os.path.join(_this_dir, ".env")
if os.path.exists(_env_path):
    with open(_env_path, encoding="utf-8") as _f:
        for _line in _f:
            _line = _line.strip()
            if _line and not _line.startswith("#") and "=" in _line:
                _k, _v = _line.split("=", 1)
                if _v and _k.strip() not in os.environ:
                    os.environ[_k.strip()] = _v.strip()

# ── Secrets → 환경변수 (Streamlit Cloud용) ──
try:
    for key in ["HUBSPOT_ACCESS_TOKEN", "JWT_SECRET_KEY", "SLACK_WEBHOOK_URL",
                 "DATABASE_URL", "JWT_EXPIRE_HOURS", "BACKUP_RETENTION_DAYS", "ADMIN_PASSWORD"]:
        if key in st.secrets:
            os.environ[key] = str(st.secrets[key])
except Exception:
    pass

os.makedirs("data", exist_ok=True)
os.makedirs("logs", exist_ok=True)
if "DATABASE_URL" not in os.environ:
    os.environ["DATABASE_URL"] = "sqlite:///data/hubspot.db"

if not os.path.exists("users.yaml"):
    pw = os.environ.get("ADMIN_PASSWORD", "wemeet123!")
    with open("users.yaml", "w", encoding="utf-8") as f:
        f.write(f"users:\n  admin:\n    name: 관리자\n    password: {pw}\n    role: admin\n")

# ── DB 초기화 ──
from app.db.base import Base
from app.db.session import engine, SessionLocal
Base.metadata.create_all(bind=engine)

from app.sync.engine import incremental_sync, sync_call_contact_associations, sync_deal_contact_associations, sync_deal_stage_history
from app.services.transform import run_full_transform
from app.auth import verify_password
from app.models.raw import RawDeal

# ── 페이지 설정 ──
st.set_page_config(page_title="HubSpot Sales Dashboard", page_icon="📊", layout="wide")

# ── 로그인 유지 쿠키 (6시간) · 20분 무동작 자동 로그아웃 ──
# 로그인 정보는 서명한 토큰을 브라우저 쿠키(wm_session)에 6시간 저장해 새로고침·재배포 뒤에도 유지한다.
# 마지막 동작 시각은 wm_last 쿠키에 남기고, 20분 동안 동작이 없으면 쿠키를 지우고 로그인 화면으로 돌아간다.
import hashlib as _hl
import time as _time
import jwt as _jwt
import streamlit.components.v1 as _components

SESSION_COOKIE = "wm_session"
LAST_COOKIE = "wm_last"
SESSION_HOURS = 6
IDLE_MINUTES = 20


def _cookie_key() -> str:
    # 기본 JWT 비밀값은 저장소에 공개돼 있으므로 HubSpot 토큰(배포 비밀값)과 섞어 서명 키를 만든다
    from app.config import settings as _settings
    raw = f"{_settings.jwt_secret_key}|{os.environ.get('HUBSPOT_ACCESS_TOKEN', '')}|{os.environ.get('ADMIN_PASSWORD', '')}"
    return _hl.sha256(raw.encode("utf-8")).hexdigest()


def _make_session_token(user: dict) -> tuple[str, int]:
    exp = int(_time.time()) + SESSION_HOURS * 3600
    tok = _jwt.encode({"sub": user["username"], "exp": exp}, _cookie_key(), algorithm="HS256")
    return tok, exp


def _user_from_cookie() -> dict | None:
    try:
        cookies = st.context.cookies
    except Exception:
        return None
    tok = cookies.get(SESSION_COOKIE)
    if not tok:
        return None
    try:
        last = int(cookies.get(LAST_COOKIE) or 0)
    except ValueError:
        last = 0
    if last and _time.time() - last / 1000 > IDLE_MINUTES * 60:
        return None  # 브라우저를 닫아 둔 사이 20분이 지났으면 다시 로그인
    try:
        data = _jwt.decode(tok, _cookie_key(), algorithms=["HS256"])
    except Exception:
        return None
    from app.auth import _load_users
    u = _load_users().get(data.get("sub"))
    if not u:
        return None
    return {"username": data["sub"], "name": u.get("name", data["sub"]), "role": u.get("role", "viewer"),
            "_token": tok, "_exp": int(data["exp"])}


def _cookie_js(body: str) -> None:
    """앱 페이지(부모 문서)에서 스크립트를 실행한다. 높이 0 iframe은 화면에서 숨긴다."""
    st.markdown('<style>.element-container:has(iframe[height="0"]), div[data-testid="stElementContainer"]:has(iframe[height="0"]) { display: none; }</style>',
                unsafe_allow_html=True)
    _components.html(f"<script>(function(){{ const P = window.parent, D = P.document; {body} }})();</script>", height=0)


def _clear_cookie_js() -> str:
    return (f"D.cookie = '{SESSION_COOKIE}=; max-age=0; path=/; SameSite=Lax';"
            f"D.cookie = '{LAST_COOKIE}=; max-age=0; path=/; SameSite=Lax';")


def _session_js(token: str, exp: int) -> str:
    """로그인 쿠키 저장 + 20분 무동작 감시 (부모 문서에 한 번만 설치)."""
    idle_ms = IDLE_MINUTES * 60 * 1000
    return f"""
    const sec = Math.max(0, {exp} - Math.floor(Date.now() / 1000));
    const secure = P.location.protocol === 'https:' ? '; Secure' : '';
    if (!D.cookie.split('; ').some(c => c === '{SESSION_COOKIE}={token}'))
        D.cookie = '{SESSION_COOKIE}={token}; max-age=' + sec + '; path=/; SameSite=Lax' + secure;
    if (P.__wmIdle) {{ P.__wmIdle.bump(); return; }}
    const s = D.createElement('script');
    s.textContent = `(function () {{
        const IDLE = {idle_ms}, D = document;
        let last = Date.now(), saved = 0;
        const save = () => {{ D.cookie = '{LAST_COOKIE}=' + last + '; max-age={SESSION_HOURS * 3600}; path=/; SameSite=Lax' + (location.protocol === 'https:' ? '; Secure' : ''); saved = last; }};
        const bump = () => {{ last = Date.now(); if (last - saved > 30000) save(); }};
        const EV = ['mousedown', 'mousemove', 'keydown', 'wheel', 'touchstart', 'scroll'];
        const hook = (doc) => {{ if (!doc || doc.__wmHooked) return; doc.__wmHooked = true; EV.forEach(e => doc.addEventListener(e, bump, {{ passive: true, capture: true }})); }};
        // 대시보드는 iframe 안에 있어 동작이 부모로 전달되지 않으므로 iframe 문서에도 감시를 단다
        const hookFrames = () => D.querySelectorAll('iframe').forEach(f => {{ try {{ hook(f.contentDocument); }} catch (e) {{}} }});
        hook(D); hookFrames(); save();
        setInterval(() => {{
            hookFrames();
            if (Date.now() - last > IDLE) {{
                D.cookie = '{SESSION_COOKIE}=; max-age=0; path=/; SameSite=Lax';
                D.cookie = '{LAST_COOKIE}=; max-age=0; path=/; SameSite=Lax';
                location.reload();
            }}
        }}, 5000);
        window.__wmIdle = {{ bump }};
    }})();`;
    D.head.appendChild(s);
    """


# ── 로그인 ──
if "authenticated" not in st.session_state:
    st.session_state.authenticated = False
    st.session_state.user = None

# 로그아웃 버튼을 누른 뒤가 아니면, 쿠키에 남은 로그인으로 바로 들어간다
if not st.session_state.authenticated and not st.session_state.get("_logged_out"):
    _cu = _user_from_cookie()
    if _cu:
        st.session_state.authenticated = True
        st.session_state.user = _cu

if not st.session_state.authenticated:
    if st.session_state.get("_logged_out"):
        _cookie_js(_clear_cookie_js())
    st.markdown("""
    <style>
    [data-testid="stAppViewContainer"] { padding-top: 0 !important; }
    [data-testid="stMainBlockContainer"] { padding-top: 0 !important; max-width: 400px; margin: 0 auto; }
    header { display: none !important; }
    </style>
    <div style="text-align:center;margin-top:20px;margin-bottom:10px;">
    <h2 style="color:#0f172a;">Sales Dashboard</h2>
    <p style="color:#475569;font-size:13px;">로그인하여 대시보드에 접속하세요</p>
    </div>
    """, unsafe_allow_html=True)
    with st.form("login"):
        username = st.text_input("아이디")
        password = st.text_input("비밀번호", type="password")
        submitted = st.form_submit_button("로그인", use_container_width=True)
        if submitted:
            user = verify_password(username, password)
            if user:
                _tok, _exp = _make_session_token(user)
                st.session_state.authenticated = True
                st.session_state.user = {**user, "_token": _tok, "_exp": _exp}
                st.session_state["_logged_out"] = False
                st.rerun()
            else:
                st.error("아이디 또는 비밀번호가 올바르지 않습니다.")
    st.stop()

# 로그인 상태: 쿠키 저장(6시간) + 20분 무동작 자동 로그아웃 감시
if st.session_state.user.get("_token"):
    _cookie_js(_session_js(st.session_state.user["_token"], st.session_state.user["_exp"]))

# ═══════════════════════════════════════════════════════════════
# 동기화
# ═══════════════════════════════════════════════════════════════

# ── 동기화 진행 표시: 컨테이너 트럭(우측 상단 실행 표시) · 택배차 배송 진행바 ──
import base64 as _b64

def _svg_uri(svg: str) -> str:
    return "data:image/svg+xml;base64," + _b64.b64encode(svg.encode("utf-8")).decode("ascii")

# 오른쪽으로 달리는 컨테이너 트럭 (짐칸 = 컨테이너, 오른쪽 = 운전석)
_CONTAINER_TRUCK = _svg_uri(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 32">'
    '<rect x="2" y="5" width="38" height="18" rx="1.5" fill="#2563eb"/>'
    '<g stroke="#1e40af" stroke-width="1.2"><line x1="9" y1="7" x2="9" y2="21"/><line x1="16" y1="7" x2="16" y2="21"/>'
    '<line x1="23" y1="7" x2="23" y2="21"/><line x1="30" y1="7" x2="30" y2="21"/></g>'
    '<rect x="2" y="23" width="56" height="2.5" fill="#334155"/>'
    '<path d="M42 23V11h9l6 6.5V23z" fill="#0ea5e9"/><path d="M45 13h5l4 4.5h-9z" fill="#e0f2fe"/>'
    '<circle cx="11" cy="27" r="3.6" fill="#0f172a"/><circle cx="11" cy="27" r="1.4" fill="#cbd5e1"/>'
    '<circle cx="20" cy="27" r="3.6" fill="#0f172a"/><circle cx="20" cy="27" r="1.4" fill="#cbd5e1"/>'
    '<circle cx="50" cy="27" r="3.6" fill="#0f172a"/><circle cx="50" cy="27" r="1.4" fill="#cbd5e1"/>'
    '</svg>')
# 택배차 (작은 탑차)
_PARCEL_TRUCK = _svg_uri(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 32">'
    '<rect x="2" y="6" width="28" height="18" rx="2" fill="#f59e0b"/>'
    '<rect x="9" y="11" width="12" height="8" rx="1" fill="#fde68a"/><path d="M15 11v8" stroke="#d97706" stroke-width="1.2"/>'
    '<path d="M31 24V12h7l6 6v6z" fill="#2563eb"/><path d="M33 14h4.5l4 4h-8.5z" fill="#dbeafe"/>'
    '<rect x="2" y="23" width="42" height="2" fill="#334155"/>'
    '<circle cx="10" cy="27" r="3.6" fill="#0f172a"/><circle cx="10" cy="27" r="1.4" fill="#cbd5e1"/>'
    '<circle cx="37" cy="27" r="3.6" fill="#0f172a"/><circle cx="37" cy="27" r="1.4" fill="#cbd5e1"/>'
    '</svg>')
# 물류센터 (창고)
_WAREHOUSE = _svg_uri(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 36">'
    '<path d="M3 14L20 4l17 10v20H3z" fill="#475569"/><path d="M3 14L20 4l17 10" fill="none" stroke="#1e293b" stroke-width="2"/>'
    '<rect x="10" y="19" width="20" height="15" fill="#e2e8f0"/>'
    '<g stroke="#94a3b8" stroke-width="1.2"><line x1="10" y1="23" x2="30" y2="23"/><line x1="10" y1="27" x2="30" y2="27"/><line x1="10" y1="31" x2="30" y2="31"/></g>'
    '</svg>')
# 고객 (집)
_CUSTOMER = _svg_uri(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 36">'
    '<path d="M6 17L20 5l14 12v17H6z" fill="#16a34a"/><path d="M3 18L20 3l17 15" fill="none" stroke="#14532d" stroke-width="2.5" stroke-linecap="round"/>'
    '<rect x="16" y="22" width="8" height="12" rx="1" fill="#fef3c7"/><circle cx="22" cy="28" r="0.9" fill="#92400e"/>'
    '</svg>')

_SYNC_CSS = f"""
<style>
/* 우측 상단 실행 표시: 기본 아이콘 대신 달리는 컨테이너 트럭 */
[data-testid="stStatusWidgetRunningIcon"] svg {{ display: none !important; }}
[data-testid="stStatusWidgetRunningIcon"] {{ position: relative; width: 64px !important; height: 30px !important; overflow: hidden; }}
[data-testid="stStatusWidgetRunningIcon"]::before {{
    content: ""; position: absolute; left: 6px; top: 0; width: 52px; height: 26px;
    background: url("{_CONTAINER_TRUCK}") no-repeat center / contain; animation: wm-bump .35s ease-in-out infinite alternate; }}
[data-testid="stStatusWidgetRunningIcon"]::after {{
    content: ""; position: absolute; left: 0; bottom: 1px; width: 200%; height: 2px;
    background: repeating-linear-gradient(90deg, #94a3b8 0 8px, transparent 8px 16px); animation: wm-road .5s linear infinite; }}
@keyframes wm-bump {{ from {{ transform: translateY(0); }} to {{ transform: translateY(-1.5px); }} }}
@keyframes wm-road {{ from {{ transform: translateX(0); }} to {{ transform: translateX(-16px); }} }}

/* 동기화 진행바: 물류센터 → 고객 배송 */
.wm-deliv {{ margin: 6px 0 14px; }}
.wm-deliv .lbl {{ font-size: 14px; color: #0f172a; margin-bottom: 6px; }}
.wm-deliv .lbl b {{ color: #2563eb; }}
.wm-deliv .row {{ display: flex; align-items: flex-end; gap: 10px; }}
.wm-deliv .end {{ display: flex; flex-direction: column; align-items: center; font-size: 12px; color: #475569; flex: 0 0 64px; }}
.wm-deliv .end img {{ width: 38px; height: 34px; }}
.wm-deliv .road {{ position: relative; flex: 1; height: 44px; }}
.wm-deliv .lane {{ position: absolute; left: 0; right: 0; bottom: 6px; height: 10px; border-radius: 5px; background: #e2e8f0; overflow: hidden; }}
.wm-deliv .lane::after {{ content: ""; position: absolute; left: 0; right: 0; top: 4px; height: 2px;
    background: repeating-linear-gradient(90deg, #ffffff 0 12px, transparent 12px 24px); }}
.wm-deliv .done {{ position: absolute; left: 0; top: 0; bottom: 0; background: linear-gradient(90deg, #93c5fd, #2563eb); border-radius: 5px; }}
.wm-deliv .truck {{ position: absolute; bottom: 12px; width: 48px; height: 32px; transform: translateX(-50%);
    animation: wm-bump .3s ease-in-out infinite alternate; }}
</style>
"""

def _delivery_html(pct: float, text: str) -> str:
    pct = max(0.0, min(1.0, pct))
    p = round(pct * 100)
    left = f"calc(24px + (100% - 48px) * {pct:.3f})"  # 트럭이 길 양 끝을 넘지 않게
    head = "배송 완료!" if p >= 100 else f"배송 진행률 <b>{p}%</b>"
    return (f'<div class="wm-deliv"><div class="lbl">📦 {head} · {text}</div><div class="row">'
            f'<div class="end"><img src="{_WAREHOUSE}" alt="">물류센터</div>'
            f'<div class="road"><div class="lane"><div class="done" style="width:{p}%"></div></div>'
            f'<img class="truck" src="{_PARCEL_TRUCK}" style="left:{left}" alt=""></div>'
            f'<div class="end"><img src="{_CUSTOMER}" alt="">고객</div></div></div>')


class _DeliveryProgress:
    """st.progress 대신 쓰는 배송 진행바 (progress(값, text=...) 호출 방식은 같음)."""
    def __init__(self, pct: float, text: str):
        self._box = st.empty()
        self.progress(pct, text=text)

    def progress(self, pct: float, text: str = ""):
        self._box.markdown(_delivery_html(pct, text), unsafe_allow_html=True)


def run_sync():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        progress = _DeliveryProgress(0, text="HubSpot 데이터 동기화 중...")
        objects = ["deals", "contacts", "companies", "meetings", "calls"]
        for i, obj in enumerate(objects):
            progress.progress(i / len(objects), text=f"동기화 중: {obj}...")
            try:
                loop.run_until_complete(incremental_sync(obj))
            except Exception as e:
                st.warning(f"{obj}: {str(e)[:150]}")
        progress.progress(0.85, text="딜카드-연락처·회사 연결 동기화 중...")
        try:
            loop.run_until_complete(sync_deal_contact_associations())
        except Exception as e:
            st.warning(f"딜-연락처·회사 연결: {str(e)[:150]}")
        progress.progress(0.88, text="딜 단계 이동 이력 동기화 중...")
        try:
            loop.run_until_complete(sync_deal_stage_history())
        except Exception as e:
            st.warning(f"딜 단계 이력: {str(e)[:150]}")
        progress.progress(0.89, text="통화-연락처 연결 동기화 중...")
        try:
            loop.run_until_complete(sync_call_contact_associations())
        except Exception as e:
            st.warning(f"통화-연락처 연결: {str(e)[:150]}")
        progress.progress(0.9, text="데이터 변환 중...")
        run_full_transform()
        progress.progress(1.0, text="모든 데이터가 반영되었습니다")
    except Exception as e:
        st.error(f"동기화 오류: {str(e)[:200]}")
    finally:
        loop.close()

db = SessionLocal()
raw_count = db.query(RawDeal).count()
from app.models.sync_metadata import SyncMetadata
# 연결 정보·단계 이력처럼 나중에 추가된 동기화 항목이 한 번도 실행되지 않았으면 자동 동기화
_link_synced = db.query(SyncMetadata).filter(
    SyncMetadata.object_type.in_(["deal_contacts", "deal_companies", "deal_stage_history", "call_contacts"]),
    SyncMetadata.last_successful_sync_at.isnot(None),
).count() >= 4
db.close()

token = os.environ.get("HUBSPOT_ACCESS_TOKEN", "")
if not token or token.startswith("pat-xx"):
    st.error("⚠️ HUBSPOT_ACCESS_TOKEN이 설정되지 않았습니다.")
    st.stop()

st.markdown(_SYNC_CSS, unsafe_allow_html=True)
# 헤더: 환영 문구는 왼쪽, 동기화·로그아웃 버튼은 오른쪽 끝에 붙임. 동기화 버튼은 회색.
st.markdown("""
<style>
div[data-testid="stColumn"]:has(.st-key-sync_btn),
div[data-testid="stColumn"]:has(.st-key-logout_btn) { display: flex; justify-content: flex-end; }
.st-key-sync_btn, .st-key-logout_btn { width: auto !important; }
.st-key-sync_btn button { background: #e2e8f0 !important; color: #0f172a !important; border: 1px solid #cbd5e1 !important; }
.st-key-sync_btn button:hover { background: #cbd5e1 !important; border-color: #94a3b8 !important; }
</style>
""", unsafe_allow_html=True)
col1, col2, col3 = st.columns([10, 1.2, 1], vertical_alignment="center")
with col1:
    st.markdown(f"**{st.session_state.user['name']}** 님 환영합니다")
with col2:
    sync_clicked = st.button("🔄 동기화", key="sync_btn")
with col3:
    if st.button("로그아웃", key="logout_btn"):
        st.session_state.authenticated = False
        st.session_state.user = None
        st.session_state["_logged_out"] = True  # 로그인 화면에서 쿠키를 지움
        st.rerun()

# 연결 정보 자동 수집은 세션당 1회만 (실패 시 무한 재실행 방지)
_auto_link = not _link_synced and not st.session_state.get("_link_sync_tried")
if _auto_link:
    st.session_state["_link_sync_tried"] = True
if sync_clicked or raw_count == 0 or _auto_link:
    if raw_count == 0:
        st.info("📡 첫 접속입니다. HubSpot에서 데이터를 가져옵니다...")
    elif _auto_link and not sync_clicked:
        st.info("📡 새로 추가된 HubSpot 정보(딜-회사 연결·MQL 진입일)를 처음 가져옵니다...")
    run_sync()
    st.rerun()

# ═══════════════════════════════════════════════════════════════
# 모든 API 데이터를 서버에서 미리 조회
# ═══════════════════════════════════════════════════════════════

try:
    from app.api.dashboard import (
        get_executive_summary, get_monthly_revenue, get_owner_performance,
        get_pipeline_funnel, get_product_revenue, get_filter_options,
        get_deal_alerts, get_owner_expected_revenue, get_weekly_new_deals,
        get_deal_board,
    )
    from app.api.marketing import (
        marketing_summary, daily_leads, monthly_leads, mql_leads, mql_raw, channel_leads, kpi_sales,
        weekly_activity, owner_activity_breakdown, uncontacted_leads,
    )
    st.session_state.pop("_import_retry", None)
except ImportError:
    # 옛 backend 모듈이 메모리에 남아 있으면 비우고 한 번만 다시 실행한다.
    if not st.session_state.get("_import_retry"):
        st.session_state["_import_retry"] = True
        _purge_backend_modules()
        st.rerun()
    raise

db = SessionLocal()

try:
    # 모든 API 응답을 dict로 수집
    # 주의: FastAPI Query() 기본값 대신 명시적으로 None 전달
    api_data = {
        "/api/dashboard/summary": get_executive_summary(db=db),
        "/api/dashboard/filter-options": get_filter_options(db=db),
        "/api/dashboard/monthly-revenue": get_monthly_revenue(owner=None, product=None, year=None, db=db),
        "/api/dashboard/owner-performance": get_owner_performance(year=None, db=db),
        "/api/dashboard/pipeline-funnel": get_pipeline_funnel(year=None, owner=None, db=db),
        "/api/dashboard/product-revenue": get_product_revenue(year=None, db=db),
        "/api/dashboard/deal-alerts": get_deal_alerts(alert_type=None, db=db),
        "/api/dashboard/weekly-new-deals": get_weekly_new_deals(db=db),
        "/api/dashboard/deal-board": get_deal_board(db=db),
        "/api/dashboard/owner-expected-revenue": get_owner_expected_revenue(owner=None, year=None, db=db),
        "/api/dashboard/marketing/summary": marketing_summary(db=db),
        "/api/dashboard/marketing/daily-leads": daily_leads(year_month=None, source=None, db=db),
        "/api/dashboard/marketing/channel-leads": channel_leads(year_month=None, db=db),
        # Activity 탭 숨김: 데이터 사전 조회 생략 (다시 쓰려면 아래 3줄 복구)
        # "/api/dashboard/activity/weekly": weekly_activity(owner=None, db=db),
        # "/api/dashboard/activity/owner-breakdown": owner_activity_breakdown(year_week=None, db=db),
        # "/api/dashboard/activity/uncontacted-leads": uncontacted_leads(owner=None, urgent_only=False, limit=0, db=db),
        "/auth/me": {
            "authenticated": True,
            "username": st.session_state.user["username"],
            "name": st.session_state.user["name"],
            "role": st.session_state.user["role"],
        },
    }

    # 일자별 리드: 현재월만
    _ym = datetime.now().strftime("%Y-%m")
    api_data[f"/api/dashboard/marketing/daily-leads?year_month={_ym}"] = daily_leads(year_month=_ym, source=None, db=db)

    # 월별 리드·MQL 전환율: 연도 필터의 모든 연도
    _years = set(api_data["/api/dashboard/filter-options"].get("years", [])) | {datetime.now().year}
    for year in _years:
        api_data[f"/api/dashboard/marketing/monthly-leads?year={year}"] = monthly_leads(year=year, db=db)
        api_data[f"/api/dashboard/marketing/channel-leads?year={year}"] = channel_leads(year_month=None, year=year, db=db)
        api_data[f"/api/dashboard/marketing/mql-leads?year={year}"] = mql_leads(year=year, month=None, db=db)
        api_data[f"/api/dashboard/marketing/mql-raw?year={year}"] = mql_raw(year=year, db=db)
        api_data[f"/api/dashboard/marketing/kpi-sales?year={year}"] = kpi_sales(year=year, db=db)

    # 필터 파라미터 조합용 추가 데이터
    for year in [datetime.now().year, datetime.now().year - 1]:
        api_data[f"/api/dashboard/monthly-revenue?year={year}"] = get_monthly_revenue(owner=None, product=None, year=year, db=db)
        api_data[f"/api/dashboard/owner-performance?year={year}"] = get_owner_performance(year=year, db=db)
        api_data[f"/api/dashboard/pipeline-funnel?year={year}"] = get_pipeline_funnel(year=year, owner=None, db=db)
        api_data[f"/api/dashboard/product-revenue?year={year}"] = get_product_revenue(year=year, db=db)
        api_data[f"/api/dashboard/owner-expected-revenue?year={year}"] = get_owner_expected_revenue(owner=None, year=year, db=db)

    # deals drilldown 기본
    from app.api.dashboard import get_deals_drilldown
    api_data["/api/dashboard/deals"] = get_deals_drilldown(
        owner=None, product=None, stage=None, year_month=None,
        is_closed_won=None, is_open=None, year=None,
        sort_by="stage", limit=0, db=db,
    )

    # growth API (try)
    try:
        from app.services.snapshots import get_growth_rates
        api_data["/api/dashboard/growth"] = get_growth_rates()
    except Exception:
        api_data["/api/dashboard/growth"] = {"wow_pipeline": None, "wow_won": None, "snapshots": []}

except Exception as e:
    st.error(f"데이터 로드 오류: {e}")
    api_data = {}
finally:
    db.close()

# ── 매출현황 탭: 매출현황 엑셀 ('대시보드'·'전사통합' 시트) ──
# 서비스 계정 설정이 없으면 매출현황 탭 위 업로드 칸에서 올린 파일을 쓴다 (app/services/sales_sheet.py).
# 10분 캐시 + 업로드 시각을 캐시 키로 써서 새로 올리면 바로 반영. 실패해도 다른 탭은 그대로 뜬다.
@st.cache_data(ttl=600, show_spinner="매출현황 엑셀을 읽는 중...")
def _load_sales_sheet(_secrets, _stamp):
    from app.services.sales_sheet import load_sales_sheet
    return load_sales_sheet(_secrets)

from app.services.sales_sheet import save_upload, upload_stamp, restore_upload, store_configured, UPLOAD_META

try:
    _secrets = st.secrets
    _ = len(_secrets)  # secrets.toml이 없으면 여기서 예외
except Exception:
    _secrets = None
# 재시작으로 data/ 가 비었으면 보관 저장소(GitHub 비공개)에서 마지막 업로드 파일을 받아 온다
try:
    if restore_upload(_secrets):
        _load_sales_sheet.clear()
except Exception as e:
    st.warning(f"매출현황 엑셀 보관본을 받아 오지 못했습니다: {e}")
_persist = store_configured(_secrets)

with st.expander("📤 매출현황 엑셀 업로드 (매출현황 탭에 표시)", expanded=upload_stamp() is None):
    if os.path.exists(UPLOAD_META):
        try:
            with open(UPLOAD_META, encoding="utf-8") as _f:
                _um = json.load(_f)
            _ut = datetime.fromisoformat(_um["uploaded_at"]).astimezone().strftime("%Y-%m-%d %H:%M")
            st.caption(f"현재 파일: {_um.get('name')} · {_um.get('uploaded_by')} · {_ut} 업로드")
        except Exception:
            pass
    st.caption("'대시보드'·'전사통합' 시트가 있는 매출현황 엑셀(.xlsx)을 올리면 모든 사용자에게 반영됩니다. "
               + ("올린 파일은 보관 저장소에도 저장돼 앱이 재시작돼도 유지됩니다." if _persist
                  else "앱이 재시작되면 파일이 지워지니 그때는 다시 올려 주세요."))
    _up = st.file_uploader("매출현황 엑셀", type=["xlsx"], label_visibility="collapsed", key="sales_xlsx")
    if _up is not None:
        _uid = getattr(_up, "file_id", None) or f"{_up.name}:{_up.size}"
        if st.session_state.get("_sales_saved") != _uid:
            try:
                _saved = save_upload(_up.getvalue(), _up.name, st.session_state.user["name"], _secrets)
                st.session_state["_sales_saved"] = _uid
                _load_sales_sheet.clear()
                st.success(f"{_up.name} 반영 완료" + (" (보관 저장소에도 저장)" if _saved else "") + ". 매출현황 탭에서 확인하세요.")
            except ValueError as e:
                st.error(f"업로드 실패: {e}")
            except Exception as e:
                st.session_state["_sales_saved"] = _uid
                _load_sales_sheet.clear()
                st.warning(str(e))

if sync_clicked:
    _load_sales_sheet.clear()
try:
    api_data["/api/dashboard/sales-sheet"] = _load_sales_sheet(_secrets, upload_stamp())
except Exception as e:
    api_data["/api/dashboard/sales-sheet"] = {"error": str(e)}

# ═══════════════════════════════════════════════════════════════
# dashboard.html 로드 + fetch() 오버라이드
# ═══════════════════════════════════════════════════════════════

html_path = os.path.join(_this_dir, "backend", "app", "templates", "dashboard.html")
with open(html_path, "r", encoding="utf-8") as f:
    html_content = f.read()

# JSON 데이터 직렬화
data_json = json.dumps(api_data, ensure_ascii=False, default=str)
# HubSpot 텍스트에 '</script>' 등이 있으면 인라인 <script>가 끊기므로 '</'를 이스케이프
data_json = data_json.replace("</", "<\\/").replace("<!--", "<\\!--")

# fetch() 오버라이드 스크립트를 <script> 태그 앞에 삽입
fetch_override = f"""
<script>
// ── Streamlit Cloud: fetch() 오버라이드 (서버에서 미리 조회한 데이터 사용) ──
const __PRELOADED = {data_json};

// deals 데이터를 클라이언트에서 필터링
function __filterDeals(params) {{
    const base = __PRELOADED['/api/dashboard/deals'];
    if (!base || !base.data) return base || {{}};

    const p = new URLSearchParams(params);
    let filtered = [...base.data];

    const owner = p.get('owner');
    const product = p.get('product');
    const stage = p.get('stage');
    const yearMonth = p.get('year_month');
    const isClosedWon = p.get('is_closed_won');
    const isOpen = p.get('is_open');
    const year = p.get('year');

    if (owner) {{
        if (owner === '(미지정)') filtered = filtered.filter(d => !d.owner_name);
        else filtered = filtered.filter(d => d.owner_name === owner);
    }}
    if (product) {{
        if (product === '(미지정)') filtered = filtered.filter(d => !d.product_type);
        else filtered = filtered.filter(d => d.product_type === product);
    }}
    if (stage) filtered = filtered.filter(d => d.dealstage === stage);
    if (yearMonth) filtered = filtered.filter(d => d.close_year_month === yearMonth);
    if (isClosedWon === 'true') filtered = filtered.filter(d => d.dealstage === 'Closed Won');
    if (isOpen === 'true') filtered = filtered.filter(d => d.dealstage !== 'Closed Won' && d.dealstage !== 'Lost');

    // sort
    const sortBy = p.get('sort_by') || 'stage';
    if (sortBy === 'amount') filtered.sort((a, b) => b.amount - a.amount);
    else if (sortBy === 'closedate') filtered.sort((a, b) => (b.closedate || '').localeCompare(a.closedate || ''));

    return {{ count: filtered.length, conversion_rates: base.conversion_rates || {{}}, data: filtered }};
}}

const __originalFetch = window.fetch;
window.fetch = async function(url, options) {{
    let path = url;
    if (path.startsWith('http')) {{
        try {{ path = new URL(url).pathname + new URL(url).search; }} catch(e) {{}}
    }}

    const basePath = path.split('?')[0];
    const queryStr = path.includes('?') ? path.split('?')[1] : '';

    // deals 요청은 클라이언트 필터링
    if (basePath === '/api/dashboard/deals') {{
        const result = __filterDeals(queryStr);
        return {{ json: async () => result, ok: true, redirected: false, status: 200 }};
    }}

    // 정확한 경로 매칭
    if (__PRELOADED[path]) {{
        return {{ json: async () => __PRELOADED[path], ok: true, redirected: false, status: 200 }};
    }}

    // 기본 경로 매칭
    if (__PRELOADED[basePath]) {{
        return {{ json: async () => __PRELOADED[basePath], ok: true, redirected: false, status: 200 }};
    }}

    console.warn('No preloaded data for:', path);
    return {{ json: async () => ({{}}), ok: true, redirected: false, status: 200 }};
}};

// 로그아웃 링크 비활성화 (Streamlit에서 처리)
document.addEventListener('DOMContentLoaded', () => {{
    const logoutLinks = document.querySelectorAll('a[href="/auth/logout"]');
    logoutLinks.forEach(a => {{ a.style.display = 'none'; }});
}});
</script>
"""

# <script src="chart.js"> 바로 뒤에 오버라이드 삽입
html_content = html_content.replace(
    '<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.4/dist/chart.umd.min.js"></script>',
    '<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.4/dist/chart.umd.min.js"></script>\n' + fetch_override,
)

# Streamlit iframe에서 높이/배경 조정
html_content = html_content.replace(
    'min-height: 100vh;',
    'min-height: 100%; background: #ffffff;',
)

# 렌더링
st.components.v1.html(html_content, height=4000, scrolling=True)
