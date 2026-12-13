@echo off
setlocal
cd /d "%~dp0"
echo NXNative Windows setup
echo Installs missing Python packages, .NET 10, LLVM, Vulkan SDK and Zstandard.
echo WinGet package and source agreements will be accepted. Apple downloads are separate.
choice /M "Continue"
if errorlevel 2 exit /b 1
py -3.14 -c "import tkinter" >nul 2>&1
if not errorlevel 1 goto ready
python -c "import sys,tkinter;sys.exit(sys.version_info[:2] != (3,14))" >nul 2>&1
if not errorlevel 1 goto python
winget install --id Python.Python.3.14 --exact --source winget --scope user --accept-source-agreements --accept-package-agreements
if errorlevel 1 goto fail
set "PATH=%LocalAppData%\Programs\Python\Python314;%LocalAppData%\Programs\Python\Launcher;%PATH%"
py -3.14 -c "import tkinter" >nul 2>&1
if errorlevel 1 goto python
:ready
py -3.14 scripts\setup_windows.py --apply --arm32
goto finished
:python
python scripts\setup_windows.py --apply --arm32
:finished
if errorlevel 1 goto fail
echo Setup complete. Open Build-IPA-GUI.bat to start.
pause
exit /b 0
:fail
echo Check the steps above. Reopen setup after installation or restart if requested.
pause
exit /b 1
