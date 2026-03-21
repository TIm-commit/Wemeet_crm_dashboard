from __future__ import annotations

"""HubSpot enum 코드 → 한글 라벨 매핑 (실제 프로퍼티 옵션값 기반)."""

# 담당자 (hubspot_owner_id → 이름)
OWNER_MAP: dict[str, str] = {
    "86939915": "인철 박",
    "161691350": "경철 민",
    "161691351": "경철 민",  # alias
    "161691352": "제성 전",
    "161691353": "동윤 이",
    "161691354": "승철 목",
    "161691355": "은비 정",
    "161691356": "소희 김",
    "161744801": "지원 이",
    "161744802": "승훈 우",
    "161746360": "광혁 임",
    "161777934": "정훈 이",
    "162158682": "종령 김",
    "162315733": "현석 이",
    "163177549": "정률 박",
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
