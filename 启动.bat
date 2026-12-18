@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在启动收藏夹 DJ，浏览器会自动打开；使用期间请不要关闭这个窗口。
echo 同一 WiFi / 校园网下的其他电脑或手机：用浏览器打开下方显示的 Network URL。
echo.
"..\ff_env\Scripts\streamlit.exe" run app.py
pause
