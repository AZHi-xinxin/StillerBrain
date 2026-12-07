@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ========================================
echo   StillerBrain 一键更新工具
echo ========================================
echo.

if exist "%USERPROFILE%\StillerBrain-private\venv\Scripts\python.exe" (
    "%USERPROFILE%\StillerBrain-private\venv\Scripts\python.exe" -B "%~dp0scripts\update_stiller.py" %*
    goto :done
)

where py >nul 2>nul
if %errorlevel%==0 (
    py -3 -B "%~dp0scripts\update_stiller.py" %*
    goto :done
)

where python >nul 2>nul
if %errorlevel%==0 (
    python -B "%~dp0scripts\update_stiller.py" %*
    goto :done
)

echo 未检测到 Python。请确认已安装 Python，或使用 ST 私有目录中的 venv\Scripts\python.exe 运行 scripts\update_stiller.py。

:done
echo.
pause
endlocal
