from __future__ import annotations

"""HubSpot enum 코드 → 한글 라벨 매핑 (실제 프로퍼티 옵션값 기반)."""

# 담당자 (hubspot_owner_id → 이름)
OWNER_MAP: dict[str, str] = {
    "86935329": "이원엽",
    "86939915": "박인철",
    "161691350": "민경철",
    "161691351": "신민구",
    "161691352": "전제성",
    "161691353": "이동윤",
    "161691354": "목승철",
    "161691355": "정은비",
    "161691356": "김소희",
    "161744800": "이연경",
    "161744801": "이지원",
    "161744802": "우승훈",
    "161746360": "임광혁",
    "161777934": "이정훈",
    "162158682": "김종령",
    "162315733": "이현석",
    "163177549": "박정률",
    "163805719": "진정배",
    "163893270": "이승원",
    "164957449": "김학준",
    "166683538": "김민겸",
    "168220135": "최예은",
    "168220136": "이서형",
    "168819377": "정나래",
    "168829379": "차희준",
    "169084493": "손병우",
    "172310395": "황재윤",
    "172838421": "정겨운",
}

# 대시보드 담당자 목록 (필터·담당자별 차트에 이 순서로 표시)
# 다른 담당자의 거래는 전체 합계·거래 리스트에는 포함된다.
TEAM_OWNERS: list[str] = ["민경철", "진정배", "이동윤", "정은비", "정겨운", "손병우"]

# HubSpot 포털 ID (레코드 링크용)
HUBSPOT_PORTAL_ID = "244806497"

# 연락처 lifecycle stage (code → 라벨, HubSpot 순서)
LIFECYCLE_LABEL_MAP: dict[str, str] = {
    "subscriber": "마케팅 구독자",
    "lead": "리드(파이프드라이브 이관)",
    "3206426310": "Nurturing",
    "3359854324": "박람회_nurturing",
    "3095955138": "리드(가입요청)",
    "3097725668": "리드(사용문의)",
    "marketingqualifiedlead": "MQL",
    "3030325982": "고객 접촉",
    "salesqualifiedlead": "SQL",
    "opportunity": "영업 기회",
    "customer": "Customer",
    "3071150781": "Churn customer",
    "other": "Evangelist",
}

# 거래 단계 (dealstage code → 라벨)
# AE Deal Pipeline 기준
DEALSTAGE_MAP: dict[str, str] = {
    "2878695129": "Qualified Lead",
    "2878695131": "Discovery",
    "2878695133": "Appointment",
    "2878695132": "Opportunity",
    "2878695134": "Proposal",
    "2878695135": "Negotiation",
    "2878695136": "Closed Won",
    "3050557127": "Lost",
    "3050557128": "Pending",
    # Archive pipeline
    "3086037734": "Qualified Lead",
    "3086037735": "Discovery",
    "3086037737": "Appointment",
    "3086037736": "Opportunity",
    "3086037738": "Proposal",
    "3086037739": "Negotiation",
    "3086037740": "Closed Won",
    "3090679490": "Pending",
    "3086040800": "Lost",
}

# 파이프라인 (pipeline code → 라벨)
PIPELINE_MAP: dict[str, str] = {
    "1811374829": "Archive",
    "1949790931": "AE Deal Pipeline",
}

# 판매 제품 유형 (panmae_jepum_yuhyeong)
PRODUCT_TYPE_MAP: dict[str, str] = {
    "roouty": "ROOUTY SaaS",
    "roouty_cold_eye": "ROOUTY Cold Eye",
    "roouty_pro": "ROOUTY Pro",
    "roouty_plus": "ROOUTY Plus",
    "roouty_analytics": "ROOUTY Analytics",
    "product_DX": "DX",
    "product_r/s": "R/S",
    "product_NationalBrand": "NB(National Brand)",
}

# 리드 출처 (lideu_chulcheoyuib_gyeonglo)
LEAD_SOURCE_MAP: dict[str, str] = {
    "signup": "회원가입",
    "ob": "OB",
    "product_inquiry": "사용문의",
    "referral": "소개",
    "phone_inquiry": "전화문의",
    "expo": "박람회",
    "email_inquiry": "메일문의",
    "meetup": "밋업",
    "remember": "리맴버",
    "linkedin": "링크드인",
    "report": "리포트",
    "gov_program": "정부사업",
    "other": "기타",
}

# 퍼널 순서 (단계별 전환율 계산용)
STAGE_ORDER: dict[str, int] = {
    "Qualified Lead": 1,
    "Discovery": 2,
    "Appointment": 3,
    "Opportunity": 4,
    "Proposal": 5,
    "Negotiation": 6,
    "Closed Won": 7,
    "Pending": 8,
    "Lost": 9,
}
