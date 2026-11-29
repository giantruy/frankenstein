@echo off
rem Frankenstein setup guide for Windows. Double-click it, or run:  setup.cmd   (a .cmd works even where
rem PowerShell scripts are blocked). Extra options are passed on, e.g.  setup.cmd --answers setup-answers.json
cd /d "%~dp0"
where py >nul 2>nul && (py -3 setup.py %* & goto :end)
where python >nul 2>nul && (python setup.py %* & goto :end)
echo Python 3.9+ is needed. Install it from https://www.python.org/downloads/ (tick "Add python.exe to PATH"),
echo or run:  winget install Python.Python.3.12
:end
if "%~1"=="" pause
