@echo off
setlocal
rem NXNative Windows Builder: pick NSP files and prod.keys, then Build IPA File
cd /d "%~dp0"
py -3 -c "import sys,tkinter;sys.exit(0 if sys.version_info >= (3,12) else 1)" >nul 2>&1
if not errorlevel 1 (
    start "" pyw -3 "%~dp0win\gui.pyw"
    exit /b 0
)
for %%V in (3.14 3.13 3.12) do (
    py -%%V -c "import tkinter" >nul 2>&1
    if not errorlevel 1 (
        start "" pyw -%%V "%~dp0win\gui.pyw"
        exit /b 0
    )
)
python -c "import sys,tkinter;sys.exit(0 if sys.version_info >= (3,12) else 1)" >nul 2>&1
if not errorlevel 1 (
    for /f "delims=" %%P in ('python -c "import pathlib,sys; e=pathlib.Path(sys.executable); w=e.with_name('pythonw.exe'); print(w if w.exists() else e)"') do (
        start "" "%%P" "%~dp0win\gui.pyw"
        exit /b 0
    )
)
for %%D in (Python314 Python313 Python312) do (
    if exist "%LocalAppData%\Programs\Python\%%D\python.exe" (
        "%LocalAppData%\Programs\Python\%%D\python.exe" -c "import sys,tkinter;sys.exit(0 if sys.version_info >= (3,12) else 1)" >nul 2>&1
        if not errorlevel 1 (
            if exist "%LocalAppData%\Programs\Python\%%D\pythonw.exe" (
                start "" "%LocalAppData%\Programs\Python\%%D\pythonw.exe" "%~dp0win\gui.pyw"
            ) else (
                start "" "%LocalAppData%\Programs\Python\%%D\python.exe" "%~dp0win\gui.pyw"
            )
            exit /b 0
        )
    )
)
echo Python 3.12 or later with tkinter was not found.
echo Run Setup-Windows.bat first to install Python and the required Windows tools.
pause
exit /b 1
