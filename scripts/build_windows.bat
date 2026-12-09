@echo off
rem Build the Windows client: dist\IQAgent\IQAgent.exe and dist\IQAgent-<version>-windows.zip
rem Usage: run scripts\build_windows.bat from the repository root (or double-click it).
rem Needs Python 3.9-3.12 from python.org (tick "Add python.exe to PATH" when installing).
setlocal
cd /d "%~dp0.."

if not exist .venv\Scripts\python.exe (
  echo == Creating virtual environment .venv
  py -3 -m venv .venv || python -m venv .venv || goto :fail
)
set PY=.venv\Scripts\python.exe

echo == Installing build dependencies
%PY% -m pip install -q --upgrade pip || goto :fail
%PY% -m pip install -q -e ".[build]" || goto :fail

echo == Generating icon
%PY% packaging\make_icon.py || goto :fail

echo == Building (a few minutes)
%PY% -m PyInstaller --noconfirm --clean --distpath dist --workpath packaging\build\pyinstaller packaging\IQAgent.spec || goto :fail

for /f %%v in ('%PY% -c "import iqagent; print(iqagent.__version__)"') do set VERSION=%%v
set ZIP=dist\IQAgent-%VERSION%-windows.zip
if exist "%ZIP%" del "%ZIP%"
echo == Packing %ZIP%
powershell -NoProfile -Command "Compress-Archive -Path 'dist\IQAgent' -DestinationPath '%ZIP%'" || goto :fail

echo.
echo Done:
echo   dist\IQAgent\IQAgent.exe   (double-click to run)
echo   %ZIP%   (send this to others)
exit /b 0

:fail
echo.
echo Build failed, see the messages above.
exit /b 1
