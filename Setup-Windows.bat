@echo off
setlocal
cd /d "%~dp0"
set "PY_CHECK=import sys; import tkinter; sys.exit(0 if sys.version_info >= (3, 12) else 1)"
echo NXNative Windows setup
echo Installs missing Python packages, .NET 10, LLVM, Vulkan SDK and Zstandard.
echo WinGet package and source agreements will be accepted. Apple downloads are separate.
choice /M "Continue"
if errorlevel 2 exit /b 1
call :find_python
if defined PY_VER goto run_py
if defined PY_EXE goto run_exe
where winget >nul 2>&1
if errorlevel 1 goto no_winget
winget install --id Python.Python.3.14 --exact --source winget --scope user --accept-source-agreements --accept-package-agreements
if errorlevel 1 goto fail
set "PATH=%LocalAppData%\Programs\Python\Python314;%LocalAppData%\Programs\Python\Launcher;%PATH%"
call :find_python
if defined PY_VER goto run_py
if defined PY_EXE goto run_exe
goto fail

:run_py
py %PY_VER% scripts\setup_windows.py --apply --arm32
goto finished

:run_exe
"%PY_EXE%" scripts\setup_windows.py --apply --arm32

:finished
if errorlevel 3 goto fail
if errorlevel 2 goto manual_only
if errorlevel 1 goto fail
echo Setup complete. Open Build-IPA-GUI.bat to start.
pause
exit /b 0
:manual_only
echo Automated setup complete.
echo Manual Apple downloads still required: Metal Developer Tools for Windows and Xcode (.xip).
echo Open Build-IPA-GUI.bat to check tools and extract the iPhoneOS SDK.
pause
exit /b 0
:no_winget
echo WinGet was not found. Install or update App Installer from the Microsoft Store, then reopen setup.
pause
exit /b 1
:fail
echo Check the steps above. Reopen setup after installation or restart if requested.
pause
exit /b 1

:find_python
set "PY_VER="
set "PY_EXE="
where py >nul 2>&1
if not errorlevel 1 (
    for %%V in (-3.14 -3.13 -3.12 -3) do (
        call :check_py %%V
        if not errorlevel 1 (
            set "PY_VER=%%V"
            exit /b 0
        )
    )
)
for %%D in (
    "%LocalAppData%\Programs\Python\Python314"
    "%LocalAppData%\Programs\Python\Python313"
    "%LocalAppData%\Programs\Python\Python312"
    "%ProgramFiles%\Python314"
    "%ProgramFiles%\Python313"
    "%ProgramFiles%\Python312"
) do (
    call :check_dir "%%~D"
    if not errorlevel 1 (
        set "PY_EXE=%%~D\python.exe"
        exit /b 0
    )
)
for /f "delims=" %%P in ('where python 2^>nul') do (
    call :check_path_python "%%~fP"
    if not errorlevel 1 (
        set "PY_EXE=%%~fP"
        exit /b 0
    )
)
exit /b 1

:check_py
py %~1 -c "%PY_CHECK%" >nul 2>&1
exit /b %errorlevel%

:check_dir
if not exist "%~1\python.exe" exit /b 1
"%~1\python.exe" -c "%PY_CHECK%" >nul 2>&1
exit /b %errorlevel%

:check_path_python
if not exist "%~1" exit /b 1
if /i "%~dp1"=="%LocalAppData%\Microsoft\WindowsApps\" exit /b 1
set "CAND=%~1"
if /i not "%CAND:\Microsoft\WindowsApps\=%"=="%CAND%" exit /b 1
"%~1" -c "%PY_CHECK%" >nul 2>&1
exit /b %errorlevel%
