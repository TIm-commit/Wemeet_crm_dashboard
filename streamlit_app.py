"""Streamlit Cloud 배포용 대시보드.

FastAPI 없이 Streamlit 네이티브로 대시보드를 렌더링합니다.
SQLAlchemy로 직접 DB를 조회하고, 백그라운드 스레드로 동기화를 실행합니다.
"""

import os
import sys
import threading
import asyncio
import time
from datetime import datetime

# backend를 import 경로에 추가
_this_dir = os.path.dirname(os.path.abspath(__file__)) if "__file__" in dir() else os.getcwd()
# Streamlit Cloud에서는 /mount/src/wemeet_crm_dashboard
if os.path.exists("/mount/src/wemeet_crm_dashboard"):
    _this_dir = "/mount/src/wemeet_crm_dashboard"
sys.path.insert(0, os.path.join(_this_dir, "backend"))
os.chdir(_this_dir)

import streamlit as st

# ── Streamlit secrets → 환경변수 ──
try:
    for key in ["HUBSPOT_ACCESS_TOKEN", "JWT_SECRET_KEY", "SLACK_WEBHOOK_URL",
                 "DATABASE_URL", "JWT_EXPIRE_HOURS", "BACKUP_RETENTION_DAYS", "ADMIN_PASSWORD"]:
        if key in st.secrets:
            os.environ[key] = str(st.secrets[key])
except Exception:
    pass  # secrets 미설정 시 무시

os.makedirs("data", exist_ok=True)
os.makedirs("logs", exist_ok=True)
if "DATABASE_URL" not in os.environ:
    os.environ["DATABASE_URL"] = "sqlite:///data/hubspot.db"

# users.yaml 자동 생성
if not os.path.exists("users.yaml"):
    pw = os.environ.get("ADMIN_PASSWORD", "wemeet123!")
    with open("users.yaml", "w", encoding="utf-8") as f:
        f.write(f"users:\n  admin:\n    name: 관리자\n    password: {pw}\n    role: admin\n")

# ── DB 초기화 ──
from app.db.base import Base
from app.db.session import engine, SessionLocal
Base.metadata.create_all(bind=engine)

# ── 백그라운드 동기화 ──
from app.sync.engine import incremental_sync
from app.services.transform import run_full_transform

def bg_sync():
    """백그라운드에서 동기화 + Transform 실행."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        for obj in ["deals", "contacts", "companies", "meetings", "calls"]:
            loop.run_until_complete(incremental_sync(obj))
        run_full_transform()
    except Exception as e:
        print(f"Sync error: {e}")
    finally:
        loop.close()

if "sync_done" not in st.session_state:
    # 첫 로드 시 기존 데이터로 Transform
    try:
        run_full_transform()
    except Exception:
        pass
    # 백그라운드 동기화 시작
    threading.Thread(target=bg_sync, daemon=True).start()
    st.session_state.sync_done = True

# ── 로그인 ──
from app.auth import verify_password

st.set_page_config(page_title="HubSpot Sales Dashboard", page_icon="📊", layout="wide")

if "authenticated" not in st.session_state:
    st.session_state.authenticated = False
    st.session_state.user = None

if not st.session_state.authenticated:
    st.markdown("<h1 style='text-align:center;margin-top:100px;'>Sales Dashboard</h1>", unsafe_allow_html=True)
    st.markdown("<p style='text-align:center;color:gray;'>로그인하여 대시보드에 접속하세요</p>", unsafe_allow_html=True)
    col1, col2, col3 = st.columns([1, 1, 1])
    with col2:
        with st.form("login"):
            username = st.text_input("아이디")
            password = st.text_input("비밀번호", type="password")
            submitted = st.form_submit_button("로그인", use_container_width=True)
            if submitted:
                user = verify_password(username, password)
                if user:
                    st.session_state.authenticated = True
                    st.session_state.user = user
                    st.rerun()
                else:
                    st.error("아이디 또는 비밀번호가 올바르지 않습니다.")
    st.stop()

# ── 인증 후 대시보드 ──
from app.models.mart import (
    MartMonthlyRevenue, MartOwnerPotentialRevenue,
    MartDailyLeads, MartOwnerActivity, MartUncontactedLead,
)
from app.models.staging import StgDeal
from app.models.sync_metadata import SyncMetadata

db = SessionLocal()

# Header
col_title, col_user = st.columns([4, 1])
with col_title:
    st.title("📊 Sales Dashboard")
with col_user:
    st.markdown(f"**{st.session_state.user['name']}** ", unsafe_allow_html=True)
    if st.button("로그아웃", type="secondary"):
        st.session_state.authenticated = False
        st.session_state.user = None
        st.rerun()

# Sync status
sync_meta = db.query(SyncMetadata).filter_by(object_type="deals").first()
if sync_meta and sync_meta.last_successful_sync_at:
    st.caption(f"최종 동기화: {sync_meta.last_successful_sync_at.strftime('%Y-%m-%d %H:%M')}")

# 탭
tab_sales, tab_marketing, tab_activity = st.tabs(["📈 Sales", "🎯 Marketing", "⚡ Activity"])

# ═══════════════ SALES TAB ═══════════════
with tab_sales:
    # KPI
    revenue_rows = db.query(MartMonthlyRevenue).all()
    total_revenue = sum(float(r.total_amount) for r in revenue_rows)
    current_year = datetime.now().year
    current_month = f"{current_year}-{datetime.now().month:02d}"
    ytd_rows = [r for r in revenue_rows if r.year == current_year]
    ytd_revenue = sum(float(r.total_amount) for r in ytd_rows)
    mtd_rows = [r for r in revenue_rows if r.year_month == current_month]
    mtd_revenue = sum(float(r.total_amount) for r in mtd_rows)

    pot_rows = db.query(MartOwnerPotentialRevenue).all()
    total_pipeline = sum(float(r.total_amount) for r in pot_rows)
    open_deals = sum(r.deal_count for r in pot_rows)

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("이번 달 매출", f"{mtd_revenue/10000:,.0f}만원")
    k2.metric("연간 누적 (YTD)", f"{ytd_revenue/10000:,.0f}만원")
    k3.metric("파이프라인", f"{total_pipeline/10000:,.0f}만원", f"{open_deals}건")
    k4.metric("총 누적 매출", f"{total_revenue/10000:,.0f}만원")

    # 월별 매출 차트
    import pandas as pd
    monthly_data = {}
    for r in [r for r in revenue_rows if r.year == current_year]:
        ym = r.year_month
        prod = r.product_type or "(미지정)"
        if ym not in monthly_data:
            monthly_data[ym] = {}
        monthly_data[ym][prod] = monthly_data[ym].get(prod, 0) + float(r.total_amount)

    if monthly_data:
        df_monthly = pd.DataFrame(monthly_data).T.fillna(0).sort_index()
        st.subheader("월별 매출 추이 (Closed Won)")
        st.bar_chart(df_monthly)

    # 담당자별 성과
    st.subheader("담당자별 성과")
    owner_data = []
    won_by_owner = {}
    pipe_by_owner = {}
    for r in ytd_rows:
        name = r.owner_name or "(미지정)"
        won_by_owner[name] = won_by_owner.get(name, 0) + float(r.total_amount)
    for r in [r for r in pot_rows if r.year == current_year]:
        name = r.owner_name or "(미지정)"
        pipe_by_owner[name] = pipe_by_owner.get(name, 0) + float(r.total_amount)

    all_owners = set(list(won_by_owner.keys()) + list(pipe_by_owner.keys()))
    for name in sorted(all_owners):
        if name == "(미지정)":
            continue
        owner_data.append({
            "담당자": name,
            "확보매출": won_by_owner.get(name, 0),
            "파이프라인": pipe_by_owner.get(name, 0),
        })
    if owner_data:
        df_owner = pd.DataFrame(owner_data).set_index("담당자")
        st.bar_chart(df_owner)

    # 파이프라인 퍼널
    st.subheader("파이프라인별 거래수 및 전환율")
    all_deals = db.query(StgDeal).filter(
        (StgDeal.close_year == current_year) | (StgDeal.create_year == current_year)
    ).all()
    stage_counts = {}
    for d in all_deals:
        s = d.dealstage_label or "(미지정)"
        stage_counts[s] = stage_counts.get(s, 0) + 1
    stage_order = ["Qualified Lead", "Discovery", "Appointment", "Opportunity", "Proposal", "Negotiation", "Closed Won"]
    funnel_data = [{"단계": s, "건수": stage_counts.get(s, 0)} for s in stage_order]
    if funnel_data:
        df_funnel = pd.DataFrame(funnel_data).set_index("단계")
        st.bar_chart(df_funnel)

# ═══════════════ MARKETING TAB ═══════════════
with tab_marketing:
    lead_rows = db.query(MartDailyLeads).all()
    total_leads = sum(r.lead_count for r in lead_rows)
    total_mql = sum(r.mql_count for r in lead_rows)
    mtd_leads = sum(r.lead_count for r in lead_rows if r.year_month == current_month)

    k1, k2, k3 = st.columns(3)
    k1.metric("이번 달 리드", f"{mtd_leads}건")
    k2.metric("총 리드", f"{total_leads}건")
    k3.metric("MQL 전환율", f"{total_mql/total_leads*100:.1f}%" if total_leads else "0%")

    # 채널별
    st.subheader("채널별 리드")
    channel_data = {}
    for r in lead_rows:
        ch = r.source_label or "(미지정)"
        channel_data[ch] = channel_data.get(ch, 0) + r.lead_count
    if channel_data:
        df_ch = pd.DataFrame({"채널": list(channel_data.keys()), "리드수": list(channel_data.values())}).set_index("채널").sort_values("리드수", ascending=False)
        st.bar_chart(df_ch)

# ═══════════════ ACTIVITY TAB ═══════════════
with tab_activity:
    # MQL 미전환
    uncontacted_count = db.query(MartUncontactedLead).count()
    urgent_count = db.query(MartUncontactedLead).filter(MartUncontactedLead.is_urgent == True).count()

    if uncontacted_count > 0:
        st.error(f"⚠️ MQL 미전환 리드: **{uncontacted_count}건** ({urgent_count}건 긴급 - 30일+)")

    # 활동 KPI
    act_rows = db.query(MartOwnerActivity).all()
    iso = datetime.now().isocalendar()
    cw = f"{iso[0]}-W{iso[1]:02d}"
    this_week = [r for r in act_rows if r.year_week == cw]
    total_meetings = sum(r.meeting_count for r in this_week)
    total_calls = sum(r.call_count for r in this_week)

    k1, k2, k3 = st.columns(3)
    k1.metric("이번 주 활동", f"{total_meetings + total_calls}건")
    k2.metric("미팅", f"{total_meetings}건")
    k3.metric("통화", f"{total_calls}건")

    # 미전환 리드 테이블
    if uncontacted_count > 0:
        st.subheader("MQL 미전환 리드 리스트")
        uc_rows = db.query(MartUncontactedLead).order_by(MartUncontactedLead.days_since_created.desc()).limit(50).all()
        uc_data = [{
            "이름": r.full_name or "-",
            "회사": r.company or "-",
            "이메일": r.email or "-",
            "담당자": r.owner_name or "(미배정)",
            "채널": r.original_source_label or "-",
            "체류일": r.days_since_created,
        } for r in uc_rows]
        st.dataframe(pd.DataFrame(uc_data), use_container_width=True)

db.close()
