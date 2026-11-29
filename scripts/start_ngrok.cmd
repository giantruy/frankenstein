@echo off
rem Public demo URL for Frankenstein through ngrok (HTTPS). Exposes ONLY the dispatcher (port 8700): never n8n (5678),
rem Gemma (8090) or web search (8095).
rem   scripts\start_ngrok.cmd                              a random https://....ngrok-free.app address
rem   scripts\start_ngrok.cmd your-name.ngrok-free.app     your account's static domain (same URL every time)
rem Before the first use: create a free account at ngrok.com, then run ONCE (in your own terminal):
rem   ngrok config add-authtoken <your token from the ngrok dashboard>
rem Optional second gate: put "user:password" (one line) in secrets\ngrok-auth.txt and ngrok asks for it before
rem anyone reaches Frankenstein's welcome page (ngrok may require a paid plan for this).
rem Close this window (or Ctrl+C) to take the demo offline.
setlocal
cd /d "%~dp0.."
if not exist secrets\ui-password.json (
  echo No web UI password is set: anyone with the link could use the cluster and read its chats.
  echo Set one first:  py tools\set_password.py
  exit /b 1
)
set "ARGS=http 8700"
if not "%~1"=="" set "ARGS=%ARGS% --url=%~1"
if exist secrets\ngrok-auth.txt set /p NGROK_BASIC=<secrets\ngrok-auth.txt
if defined NGROK_BASIC set "ARGS=%ARGS% --basic-auth=%NGROK_BASIC%"
echo Starting the tunnel to http://localhost:8700 ... the public https address appears below as "Forwarding".
ngrok %ARGS%
