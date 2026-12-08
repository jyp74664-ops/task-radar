@echo off
chcp 65001 >nul
cd /d "%~dp0"
where python >nul 2>nul
if %errorlevel%==0 (
    python app.py
    goto :end
)
where py >nul 2>nul
if %errorlevel%==0 (
    py app.py
    goto :end
)
echo 未找到 Python，请先安装 Python 3.10 及以上版本并加入 PATH
:end
pause