@echo off
python -X utf8 -B "%~dp0ai_adb.py" %*
exit /b %errorlevel%
