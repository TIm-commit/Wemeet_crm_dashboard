"""Streamlit Cloud 배포용 대시보드."""
from __future__ import annotations

import os
import sys
import asyncio
from datetime import datetime

# backend를 import 경로에 추가
_this_dir = os.path.dirname(os.path.abspath(__file__)) if "__file__" in dir() else os.getcwd()
if os.path.exists("/mount/src/wemeet_crm_dashboard"):
    _this_dir = "/mount/src/wemeet_crm_dashboard"
sys.path.insert(0, os.path.join(_this_dir, "backend"))
os.chdir(_this_dir)

import streamlit as st
import pandas as pd

# ── Streamlit secrets → 환경변수 ──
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

# users.yaml 자동 생성
if not os.path.exists("users.yaml"):
    pw = os.environ.get("ADMIN_PASSWORD", "wemeet123!")
    with open("users.yaml", "w", encoding="utf-8") as f:
        f.write(f"users:\n  admin:\n    name: 관리자\n    password: {pw}\n    role: admin\n")

# ── DB 초기화 ──
from app.db.base import Base
from app.db.session import engine, SessionLocal
Base.metadata.create_all(bind=engine)

from app.sync.engine import incremental_sync
from app.services.transform import run_full_transform
from app.auth import verify_password
from app.models.mart import (
    MartMonthlyRevenue, MartOwnerPotentialRevenue,
    MartDailyLeads, MartOwnerActivity, MartUncontactedLead,
)
from app.models.staging import StgDeal
from app.models.sync_metadata import SyncMetadata
from app.models.raw import RawDeal

# ── 페이지 설정 ──
st.set_page_config(page_title="HubSpot Sales Dashboard", page_icon="📊", layout="wide")

# ── 로그인 ──
if "authenticated" not in st.session_state:
    st.session_state.authenticated = False
    st.session_state.user = None

if not st.session_state.authenticated:
    st.markdown("<h1 style='text-align:center;margin-top:80px;'>📊 Sales Dashboard</h1>", unsafe_allow_html=True)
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


# ═══════════════════════════════════════════════════════════════
# 동기화 함수
# ═══════════════════════════════════════════════════════════════

def run_sync():
    """HubSpot 데이터 동기화 + Transform."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        objects = ["deals", "contacts", "companies", "meetings", "calls"]
        progress = st.progress(0, text="HubSpot 데이터 동기화 중...")

        for i, obj in enumerate(objects):
            progress.progress((i) / len(objects), text=f"동기화 중: {obj}...")
            try:
                result = loop.run_until_complete(incremental_sync(obj))
                st.caption(f"  ✅ {obj}: {result.get('fetched', 0)}건 가져옴")
            except Exception as e:
                import traceback
                st.warning(f"⚠️ {obj} 동기화 실패: {str(e)[:200]}")
                st.code(traceback.format_exc()[-500:], language="text")

        progress.progress(0.9, text="데이터 변환 중...")
        try:
            run_full_transform()
        except Exception as e:
            st.warning(f"Transform 실패: {str(e)[:200]}")
        progress.progress(1.0, text="완료!")
        return True
    except Exception as e:
        import traceback
        st.error(f"동기화 오류: {str(e)[:300]}")
        st.code(traceback.format_exc()[-800:], language="text")
        return False
    finally:
        loop.close()


# ═══════════════════════════════════════════════════════════════
# 인증 후 — 데이터 확인 + 동기화
# ═══════════════════════════════════════════════════════════════

db = SessionLocal()

# 데이터 존재 여부 확인
raw_count = db.query(RawDeal).count()
has_data = raw_count > 0

# Header
col_title, col_sync, col_user = st.columns([3, 1, 1])
with col_title:
    st.title("📊 Sales Dashboard")
with col_sync:
    sync_clicked = st.button("🔄 데이터 동기화", type="primary")
with col_user:
    st.markdown(f"**{st.session_state.user['name']}**")
    if st.button("로그아웃"):
        st.session_state.authenticated = False
        st.rerun()

# 토큰 확인
token = os.environ.get("HUBSPOT_ACCESS_TOKEN", "")
if not token or token.startswith("pat-xx"):
    st.error("⚠️ HubSpot Access Token이 설정되지 않았습니다. Streamlit Cloud > Settings > Secrets에 `HUBSPOT_ACCESS_TOKEN`을 추가하세요.")
    st.stop()

# 동기화 버튼 클릭 또는 첫 방문 시 데이터 없음
if sync_clicked or not has_data:
    if not has_data:
        st.info("📡 첫 접속입니다. HubSpot에서 데이터를 가져옵니다...")
    run_sync()
    st.rerun()

# Sync status
sync_meta = db.query(SyncMetadata).filter_by(object_type="deals").first()
if sync_meta and sync_meta.last_successful_sync_at:
    st.caption(f"✅ 최종 동기화: {sync_meta.last_successful_sync_at.strftime('%Y-%m-%d %H:%M')} | Raw Deals: {raw_count}건")
else:
    st.caption(f"데이터: {raw_count}건")

# ═══════════════════════════════════════════════════════════════
# 탭
# ═══════════════════════════════════════════════════════════════

tab_sales, tab_marketing, tab_activity = st.tabs(["📈 Sales", "🎯 Marketing", "⚡ Activity"])

current_year = datetime.now().year
current_month = f"{current_year}-{datetime.now().month:02d}"

# ═══════════════ SALES ═══════════════
with tab_sales:
    revenue_rows = db.query(MartMonthlyRevenue).all()
    total_revenue = sum(float(r.total_amount) for r in revenue_rows)
    ytd_rows = [r for r in revenue_rows if r.year == current_year]
    ytd_revenue = sum(float(r.total_amount) for r in ytd_rows)
    mtd_rows = [r for r in revenue_rows if r.year_month == current_month]
    mtd_revenue = sum(float(r.total_amount) for r in mtd_rows)

    pot_rows = db.query(MartOwnerPotentialRevenue).all()
    total_pipeline = sum(float(r.total_amount) for r in pot_rows)
    open_deals = sum(r.deal_count for r in pot_rows)

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("이번 달 매출", f"{mtd_revenue/10000:,.0f}만원")
    k2.metric("YTD 매출", f"{ytd_revenue/10000:,.0f}만원")
    k3.metric("파이프라인", f"{total_pipeline/10000:,.0f}만원", f"{open_deals}건")
    k4.metric("총 매출", f"{total_revenue/10000:,.0f}만원")

    # 월별 매출
    monthly_data = {}
    for r in [r for r in revenue_rows if r.year == current_year]:
        ym = r.year_month
        prod = r.product_type or "(미지정)"
        if ym not in monthly_data:
            monthly_data[ym] = {}
        monthly_data[ym][prod] = monthly_data[ym].get(prod, 0) + float(r.total_amount)

    if monthly_data:
        st.subheader("월별 매출 추이 (Closed Won) — 제품별")
        df_m = pd.DataFrame(monthly_data).T.fillna(0).sort_index()
        st.bar_chart(df_m)
    else:
        st.info("매출 데이터가 없습니다. 동기화 버튼을 클릭하세요.")

    # 담당자별 성과
    won_by = {}
    pipe_by = {}
    for r in ytd_rows:
        n = r.owner_name or "(미지정)"
        won_by[n] = won_by.get(n, 0) + float(r.total_amount)
    for r in [r for r in pot_rows if r.year == current_year]:
        n = r.owner_name or "(미지정)"
        pipe_by[n] = pipe_by.get(n, 0) + float(r.total_amount)

    owners = sorted(set(list(won_by.keys()) + list(pipe_by.keys())) - {"(미지정)"})
    if owners:
        st.subheader("담당자별 성과")
        df_o = pd.DataFrame([{
            "담당자": n,
            "확보매출": won_by.get(n, 0),
            "파이프라인": pipe_by.get(n, 0),
        } for n in owners]).set_index("담당자")
        st.bar_chart(df_o)

    # 퍼널
    all_deals = db.query(StgDeal).filter(
        (StgDeal.close_year == current_year) | (StgDeal.create_year == current_year)
    ).all()
    if all_deals:
        st.subheader("파이프라인별 거래수 및 전환율")
        sc = {}
        for d in all_deals:
            s = d.dealstage_label or "(미지정)"
            sc[s] = sc.get(s, 0) + 1
        stages = ["Qualified Lead", "Discovery", "Appointment", "Opportunity", "Proposal", "Negotiation", "Closed Won"]
        df_f = pd.DataFrame([{"단계": s, "건수": sc.get(s, 0)} for s in stages]).set_index("단계")
        st.bar_chart(df_f)

        # 전환율
        ql = sc.get("Qualified Lead", 0)
        disc = sc.get("Discovery", 0)
        appt = sc.get("Appointment", 0)
        opp = sc.get("Opportunity", 0)
        prop = sc.get("Proposal", 0)
        nego = sc.get("Negotiation", 0)
        won = sc.get("Closed Won", 0)

        rates = {}
        if ql + disc > 0: rates["Discovery"] = f"{disc/(ql+disc)*100:.1f}%"
        if disc + appt > 0: rates["Appointment"] = f"{appt/(disc+appt)*100:.1f}%"
        if appt + opp > 0: rates["Opportunity"] = f"{opp/(appt+opp)*100:.1f}%"
        if opp + prop > 0: rates["Proposal"] = f"{prop/(opp+prop)*100:.1f}%"
        if nego + prop > 0: rates["Negotiation"] = f"{nego/(nego+prop)*100:.1f}%"
        if won + nego > 0: rates["Closed Won"] = f"{won/(won+nego)*100:.1f}%"

        if rates:
            cols = st.columns(len(rates))
            for i, (stage, rate) in enumerate(rates.items()):
                cols[i].metric(stage, rate)

    # Deal 리스트
    if all_deals:
        st.subheader("Deal 상세 리스트")
        deal_data = [{
            "거래명": d.dealname or f"ID:{d.hs_object_id}",
            "금액": float(d.amount or 0),
            "단계": d.dealstage_label or "-",
            "담당자": d.owner_name or "-",
            "제품": d.product_type_label or "-",
            "마감일": d.closedate.strftime("%Y-%m-%d") if d.closedate else "-",
        } for d in sorted(all_deals, key=lambda x: x.stage_order or 0)]
        st.dataframe(pd.DataFrame(deal_data), use_container_width=True, hide_index=True)

# ═══════════════ MARKETING ═══════════════
with tab_marketing:
    lead_rows = db.query(MartDailyLeads).all()
    total_leads = sum(r.lead_count for r in lead_rows)
    total_mql = sum(r.mql_count for r in lead_rows)
    mtd_leads = sum(r.lead_count for r in lead_rows if r.year_month == current_month)

    k1, k2, k3 = st.columns(3)
    k1.metric("이번 달 리드", f"{mtd_leads}건")
    k2.metric("총 리드", f"{total_leads}건")
    k3.metric("MQL 전환율", f"{total_mql/total_leads*100:.1f}%" if total_leads else "0%")

    if lead_rows:
        # 채널별
        st.subheader("채널별 리드")
        ch = {}
        for r in lead_rows:
            c = r.source_label or "(미지정)"
            ch[c] = ch.get(c, 0) + r.lead_count
        df_ch = pd.DataFrame({"채널": list(ch.keys()), "리드수": list(ch.values())}).set_index("채널").sort_values("리드수", ascending=False)
        st.bar_chart(df_ch)
    else:
        st.info("리드 데이터가 없습니다. 동기화 버튼을 클릭하세요.")

# ═══════════════ ACTIVITY ═══════════════
with tab_activity:
    uncontacted_count = db.query(MartUncontactedLead).count()
    urgent_count = db.query(MartUncontactedLead).filter(MartUncontactedLead.is_urgent == True).count()

    if uncontacted_count > 0:
        st.error(f"⚠️ MQL 미전환 리드: **{uncontacted_count}건** ({urgent_count}건 긴급 - 30일+)")

    act_rows = db.query(MartOwnerActivity).all()
    iso = datetime.now().isocalendar()
    cw = f"{iso[0]}-W{iso[1]:02d}"
    tw = [r for r in act_rows if r.year_week == cw]

    k1, k2, k3 = st.columns(3)
    k1.metric("이번 주 활동", f"{sum(r.total_activity for r in tw)}건")
    k2.metric("미팅", f"{sum(r.meeting_count for r in tw)}건")
    k3.metric("통화", f"{sum(r.call_count for r in tw)}건")

    if uncontacted_count > 0:
        st.subheader("MQL 미전환 리드 리스트")
        uc = db.query(MartUncontactedLead).order_by(MartUncontactedLead.days_since_created.desc()).all()
        st.dataframe(pd.DataFrame([{
            "이름": r.full_name or "-",
            "회사": r.company or "-",
            "이메일": r.email or "-",
            "담당자": r.owner_name or "(미배정)",
            "채널": r.original_source_label or "-",
            "MQL 체류일": r.days_since_created,
        } for r in uc]), use_container_width=True, hide_index=True)

db.close()
