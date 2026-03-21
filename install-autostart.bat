@echo off
echo ============================================
echo  Windows 시작 프로그램에 등록합니다
echo ============================================

set STARTUP=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup
set SCRIPT=%~dp0start-background.vbs

copy "%SCRIPT%" "%STARTUP%\HubSpotDashboard.vbs"

if %errorlevel%==0 (
    echo.
    echo  등록 완료!
    echo  PC를 재시작하면 자동으로 대시보드가 실행됩니다.
    echo  제거: %STARTUP%\HubSpotDashboard.vbs 삭제
) else (
    echo  등록 실패. 관리자 권한으로 실행해 주세요.
)

pause
