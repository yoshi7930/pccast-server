@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === PCCastServer.exe (GUI・HTTPS・H.264高画質・DPI修正版) をビルドします ===
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean PCCastServer.spec
echo.
if exist "dist\PCCastServer.exe" (
    echo ビルド完了: dist\PCCastServer.exe
) else (
    echo ビルドに失敗しました。
)
pause
