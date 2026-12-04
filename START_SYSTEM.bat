@echo off
title Attendance System Launcher
cd /d "%~dp0"

echo ============================================
echo   STARTING ATTENDANCE SYSTEM TERMINAL
echo ============================================

:: 1. Launch Flask Backend in a minimized window
start "Flask Attendance Backend" /min python webapp_scanner.py

:: 2. Wait 3 seconds for server and Firestore to initialize
timeout /t 3 /nobreak >nul

:: 3. Launch the Admin Dashboard
start http://127.0.0.1:5000/admin

:: 4. Launch the Registration Kiosk in clean app window (no address bar)
start msedge --app=http://127.0.0.1:5000/kiosk

echo System running cleanly!
exit