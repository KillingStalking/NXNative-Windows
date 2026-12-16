@echo off
setlocal
cd /d "%~dp0"
echo NXNative Windows setup
echo Installs missing Python packages, .NET 10, LLVM, Vulkan SDK and Zstandard.
echo WinGet package and source agreements will be accepted. Apple downloads are separate.
choice /M "Continue"
if errorlevel 2 exit /b 1
set "PY_CMD="
py -3 -c "import sys,tkinter;sys.exit(0 if sys.version_info >= (3,12) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "PY_CMD=py -3"
    goto ready
)
for %%V in (3.14 3.13 3.12) do (
    py -%%V -c "import tkinter" >nul 2>&1
    if not errorlevel 1 (
        set "PY_CMD=py -%%V"
        goto ready
    )
)
python -c "import sys,tkinter;sys.exit(0 if sys.version_info >= (3,12) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "PY_CMD=python"
    goto ready
)
winget install --id Python.Python.3.14 --exact --source winget --scope user --accept-source-agreements --accept-package-agreements
if errorlevel 1 goto fail
set "PATH=%LocalAppData%\Programs\Python\Python314;%LocalAppData%\Programs\Python\Launcher;%PATH%"
py -3.14 -c "import tkinter" >nul 2>&1
if not errorlevel 1 (
    set "PY_CMD=py -3.14"
    goto ready
)
python -c "import sys,tkinter;sys.exit(0 if sys.version_info >= (3,12) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "PY_CMD=python"
    goto ready
)
goto fail
:ready
%PY_CMD% scripts\setup_windows.py --apply --arm32
if errorlevel 3 goto fail
if errorlevel 2 goto manual
if errorlevel 1 goto fail
echo Setup complete. Open Build-IPA-GUI.bat to start.
pause
exit /b 0
:manual
echo Automated Windows setup complete. Apple downloads are still required before building IPAs.
echo Open Build-IPA-GUI.bat and click the status pill for download instructions.
pause
exit /b 0
:fail
echo Check the steps above. Reopen setup after installation or restart if requested.
pause
exit /b 1
