@echo off
setlocal
pushd "%~dp0" || exit /b 1
chcp 65001 >nul
set "PYTHONUTF8=1"
py -3 -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 goto use_py
where python.exe 2>nul | findstr /v /i /l "\Microsoft\WindowsApps\" >nul
if errorlevel 1 goto missing_python
python -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 goto missing_python
python start.py %*
goto finished

:use_py
py -3 start.py %*
goto finished

:missing_python
echo Install Python 3.10 or newer from https://www.python.org/downloads/windows/
echo Then reopen this file. In the installer, enable Add Python to PATH.
popd
if "%~1"=="" pause
exit /b 1

:finished
set "game_exit=%errorlevel%"
popd
if not "%game_exit%"=="0" if "%~1"=="" pause
exit /b %game_exit%
