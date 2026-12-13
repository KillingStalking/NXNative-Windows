@echo off
rem NXNative Windows Builder: pick NSP files and prod.keys, then Build IPA File
cd /d "%~dp0"
py -3.14 -c "import tkinter" >nul 2>&1
if not errorlevel 1 (
    start "" pyw -3.14 "%~dp0win\gui.pyw"
) else if exist "%LocalAppData%\Programs\Python\Python314\pythonw.exe" (
    start "" "%LocalAppData%\Programs\Python\Python314\pythonw.exe" "%~dp0win\gui.pyw"
) else (
    start "" pythonw "%~dp0win\gui.pyw"
)
