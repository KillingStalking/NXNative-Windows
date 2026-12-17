@echo off
setlocal
rem NXNative Windows Builder: pick NSP files and prod.keys, then Build IPA File
cd /d "%~dp0"
set "GUI=%~dp0win\gui.pyw"
set "PY_CHECK=import sys; import tkinter; sys.exit(0 if sys.version_info >= (3, 12) else 1)"

where py >nul 2>&1
if not errorlevel 1 (
    where pyw >nul 2>&1
    if not errorlevel 1 (
        for %%V in (-3.14 -3.13 -3.12 -3) do (
            call :try_py %%V
            if not errorlevel 1 exit /b 0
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
    call :try_dir "%%~D"
    if not errorlevel 1 exit /b 0
)

for /f "delims=" %%P in ('where python 2^>nul') do (
    call :try_path_python "%%~fP"
    if not errorlevel 1 exit /b 0
)

goto fail

:try_py
py %~1 -c "%PY_CHECK%" >nul 2>&1
if errorlevel 1 exit /b 1
start "" pyw %~1 "%GUI%"
exit /b 0

:try_dir
if not exist "%~1\python.exe" exit /b 1
if not exist "%~1\pythonw.exe" exit /b 1
"%~1\python.exe" -c "%PY_CHECK%" >nul 2>&1
if errorlevel 1 exit /b 1
start "" "%~1\pythonw.exe" "%GUI%"
exit /b 0

:try_path_python
if not exist "%~1" exit /b 1
if /i "%~dp1"=="%LocalAppData%\Microsoft\WindowsApps\" exit /b 1
set "CAND=%~1"
if /i not "%CAND:\Microsoft\WindowsApps\=%"=="%CAND%" exit /b 1
"%~1" -c "%PY_CHECK%" >nul 2>&1
if errorlevel 1 exit /b 1
set "PYW_EXE="
if exist "%~dp1pythonw.exe" set "PYW_EXE=%~dp1pythonw.exe"
if not defined PYW_EXE (
    for /f "delims=" %%W in ('call "%~1" -c "import pathlib, sys; p = pathlib.Path(sys.executable).with_name('pythonw.exe'); print(p if p.exists() else '')" 2^>nul') do (
        if exist "%%~W" set "PYW_EXE=%%~W"
    )
)
if defined PYW_EXE (
    start "" "%PYW_EXE%" "%GUI%"
    exit /b 0
)
start "" "%~1" "%GUI%"
exit /b 0

:fail
echo Could not find Python 3.12 or later with tkinter (Tk).
echo Run Setup-Windows.bat to install dependencies, or install Python 3.12+ with Tcl/Tk support and try again.
pause
exit /b 1
