from __future__ import annotations

"""인증 모듈 — JWT 쿠키 + bcrypt 해시.

- users.yaml에서 사용자 정보 로드
- 로그인 시 bcrypt로 비밀번호 검증
- JWT 토큰을 HttpOnly 쿠키에 저장
- 브라우저를 꺼도 JWT_EXPIRE_HOURS 동안 세션 유지
"""

import os
import logging
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
import yaml
from fastapi import Request, Response

from app.config import settings

logger = logging.getLogger(__name__)

COOKIE_NAME = "hubspot_session"

# users.yaml 경로 탐색: CWD → 프로젝트 루트 → /app (Docker)
def _find_users_file() -> str:
    candidates = [
        os.path.join(os.getcwd(), "users.yaml"),
        os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "users.yaml")),
        "/app/users.yaml",  # Docker 볼륨 마운트 경로
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return candidates[0]

USERS_FILE = _find_users_file()


def _load_users() -> dict:
    """users.yaml에서 사용자 정보 로드."""
    if not os.path.exists(USERS_FILE):
        logger.warning("users.yaml not found")
        return {}
    with open(USERS_FILE, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data.get("users", {})


def verify_password(username: str, password: str) -> dict | None:
    """비밀번호 검증. 성공 시 사용자 정보 반환, 실패 시 None."""
    users = _load_users()
    user = users.get(username)
    if not user:
        return None

    stored_pw = user.get("password", "")
    if password == stored_pw:
        return {
            "username": username,
            "name": user.get("name", username),
            "role": user.get("role", "viewer"),
        }
    return None


def create_token(user_info: dict) -> str:
    """JWT 토큰 생성."""
    payload = {
        "sub": user_info["username"],
        "name": user_info["name"],
        "role": user_info["role"],
        "exp": datetime.now(timezone.utc) + timedelta(hours=settings.jwt_expire_hours),
        "iat": datetime.now(timezone.utc),
    }
    return jwt.encode(payload, settings.jwt_secret_key, algorithm="HS256")


def set_auth_cookie(response: Response, token: str):
    """JWT를 HttpOnly 쿠키에 설정."""
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        httponly=True,
        max_age=settings.jwt_expire_hours * 3600,
        samesite="lax",
        path="/",
    )


def clear_auth_cookie(response: Response):
    """인증 쿠키 삭제."""
    response.delete_cookie(key=COOKIE_NAME, path="/")


def get_current_user(request: Request) -> dict | None:
    """쿠키에서 JWT를 읽어 현재 사용자 정보 반환. 실패 시 None."""
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    try:
        payload = jwt.decode(token, settings.jwt_secret_key, algorithms=["HS256"])
        return {
            "username": payload["sub"],
            "name": payload["name"],
            "role": payload["role"],
        }
    except jwt.ExpiredSignatureError:
        logger.info("JWT expired")
        return None
    except jwt.InvalidTokenError:
        logger.warning("Invalid JWT")
        return None
