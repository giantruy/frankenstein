@echo off
rem Same as scripts\start_main.ps1, for laptops where PowerShell scripts are blocked (execution policy).
rem   scripts\start_main.cmd
rem Starts the dispatcher + job board (http://<this laptop>:8700/). Gemma (:8090) and n8n (:5678) should already run.
rem The webhook key is read from secrets\dispatcher-webhook.key into this process only (never printed).
setlocal
cd /d "%~dp0.."
if not exist config\devices.json (echo config\devices.json missing: copy config\devices.example.json and set the hosts. & exit /b 1)
if not exist secrets\dispatcher-webhook.key (echo secrets\dispatcher-webhook.key missing: run py tools\make_keys.py & exit /b 1)
set "FRANK_CONFIG=config\frankenstein.cluster.json"
set "FRANK_DEVICES=config\devices.json"
set /p FRANK_N8N_WEBHOOK_KEY=<secrets\dispatcher-webhook.key
curl.exe -s -o nul --max-time 3 http://127.0.0.1:5678/healthz || echo WARNING: n8n does not answer on :5678 yet
curl.exe -s -o nul --max-time 3 http://127.0.0.1:8090/health || echo WARNING: Gemma llama-server does not answer on :8090 yet
echo Frankenstein: http://localhost:8700/
rem Restarts by itself if it ever stops unexpectedly (runs and chats are saved on disk). Ctrl+C, then Y, stops it.
:run
py -m frankenstein.dispatcher
echo The dispatcher stopped (exit code %errorlevel%). Restarting in 5 seconds; press Ctrl+C to stop.
timeout /t 5 /nobreak >nul
goto run
