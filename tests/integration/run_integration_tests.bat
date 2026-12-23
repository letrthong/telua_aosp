@echo off
setlocal
cd /d "%~dp0\..\.."

echo ==============================================================================
echo   Telua AOSP — Integration ^& Search Quality Test Suite
echo   Directory: tests\integration\
echo ==============================================================================
echo.
if "%TELUA_MCP_URL%"=="" (
    echo [Tip] To also run live LAN MCP smoke test, set TELUA_MCP_URL first, e.g.:
    echo       set TELUA_MCP_URL=http://192.168.124.129:8788/mcp
    echo.
) else (
    echo [Live MCP Target] %TELUA_MCP_URL%
    echo.
)

python -m unittest discover -s tests/integration -p "test_*.py" -v
set EXIT_CODE=%ERRORLEVEL%

echo.
echo ==============================================================================
if %EXIT_CODE%==0 (
    echo   [PASS] All integration tests passed!
) else (
    echo   [FAIL] Integration tests exited with code %EXIT_CODE%
)
echo ==============================================================================
echo.
pause
exit /b %EXIT_CODE%
