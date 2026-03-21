# HubSpot Dashboard 배포 가이드

## 사전 준비

- Linux 서버 (Ubuntu 22.04+ 권장)
- Docker + Docker Compose 설치
- HubSpot Private App Access Token

## 1. 서버에 파일 전송

```bash
# 로컬에서 서버로 전송
scp -r hubspot-dashboard/ user@server:/opt/hubspot-dashboard/
```

## 2. 환경 설정

```bash
cd /opt/hubspot-dashboard

# .env 파일 생성
cp .env.example .env
nano .env
```

필수 설정:
```
HUBSPOT_ACCESS_TOKEN=pat-na2-실제토큰
JWT_SECRET_KEY=랜덤시크릿키
```

JWT 시크릿 키 생성:
```bash
python3 -c "import secrets; print(secrets.token_hex(32))"
```

## 3. 사용자 설정

```bash
nano users.yaml
```

```yaml
users:
  admin:
    name: 관리자
    password: 비밀번호입력
    role: admin
  팀원아이디:
    name: 팀원이름
    password: 비밀번호
    role: viewer
```

## 4. 컨테이너 실행

```bash
# 빌드 + 실행
docker compose up -d --build

# 로그 확인
docker compose logs -f

# 상태 확인
docker compose ps
```

접속: `http://서버IP:8000`

## 5. 운영 관리

```bash
# 서버 재시작
docker compose restart

# 로그 확인
docker compose logs --tail 50

# 컨테이너 중지
docker compose down

# 업데이트 (코드 변경 후)
docker compose up -d --build

# DB 백업 수동 실행
curl -X POST http://localhost:8000/api/backup
```

## 6. HTTPS 설정 (선택)

Nginx reverse proxy + Let's Encrypt:

```bash
sudo apt install nginx certbot python3-certbot-nginx
```

`/etc/nginx/sites-available/hubspot`:
```nginx
server {
    listen 80;
    server_name dashboard.example.com;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

```bash
sudo ln -s /etc/nginx/sites-available/hubspot /etc/nginx/sites-enabled/
sudo certbot --nginx -d dashboard.example.com
sudo systemctl restart nginx
```

## 7. 자동 동기화 스케줄

컨테이너 시작 시 자동 활성화:

| 대상 | 주기 |
|------|------|
| Deals | 10분 |
| Contacts | 10분 |
| Companies | 1시간 |
| Meetings | 1시간 |
| Calls | 1시간 |
| DB 백업 | 매일 00:00 |
| 스냅샷 | 매주 월 09:00 |

## 8. 보안 체크리스트

- [x] .env 파일이 Docker 이미지에 포함되지 않음 (볼륨 마운트)
- [x] users.yaml이 Docker 이미지에 포함되지 않음 (볼륨 마운트)
- [x] JWT HttpOnly 쿠키 (XSS 방어)
- [x] 비인증 API 요청 차단 (401)
- [ ] HTTPS 설정 (Nginx + Let's Encrypt)
- [ ] 방화벽에서 8000 포트 차단 (Nginx만 접근)

## 디렉토리 구조 (서버)

```
/opt/hubspot-dashboard/
├── .env              ← 민감 정보 (볼륨 마운트)
├── users.yaml        ← 사용자 정보 (볼륨 마운트)
├── docker-compose.yml
├── Dockerfile
├── backend/          ← 앱 코드
├── data/             ← SQLite DB (영구 볼륨)
│   ├── hubspot.db
│   └── backups/
└── logs/             ← 로그 파일 (영구 볼륨)
    └── sync.log
```
