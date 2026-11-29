@echo off
rem Web search service for the cluster's "web" capability (main laptop, localhost only: only n8n calls it).
rem   scripts\start_web.cmd                 DuckDuckGo (no key)
rem   scripts\start_web.cmd searxng         your own SearXNG at http://127.0.0.1:8888 (json format enabled)
rem   scripts\start_web.cmd brave           Brave Search API, key in secrets\brave.key
rem Uses the main laptop's key (secrets\main.key), like Gemma.
cd /d "%~dp0.."
set "BACKEND=%~1"
if "%BACKEND%"=="" set "BACKEND=duckduckgo"
rem Restarts by itself if it ever stops unexpectedly. Ctrl+C, then Y, stops it.
:run
py -m services.web_server --host 127.0.0.1 --port 8095 --key-file secrets\main.key --backend %BACKEND%
echo Web search stopped (exit code %errorlevel%). Restarting in 5 seconds; press Ctrl+C to stop.
timeout /t 5 /nobreak >nul
goto run
