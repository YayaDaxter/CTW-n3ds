@echo off
rem CTW Builder - the fallback launcher: starts the builder's window (app\server.py --window) with a console.
rem The package's launcher is "CTW Builder.exe" (builder\launcher); this file does the same when the .exe is
rem blocked or the package has no Python of its own.  Works from the project (builder\), from the package's
rem files\ folder and from the top of a package made without the .exe (the builder is in files\ then).
rem Python: the folder's own python\python.exe when there is one, else the installed one (py -3, then python),
rem version 3.9 or newer.  -I: nothing from the user's environment; -X utf8: Russian text and any path as UTF-8.
rem This file is ASCII with CR LF line ends on purpose (cmd.exe reads it in the console's code page).
setlocal
pushd "%~dp0" 2>nul
if exist "files\app\server.py" cd files
if exist "app\server.py" goto found
echo The builder's files are not next to this file.
echo Unpack the whole archive first: right click the .zip - Extract All,
echo then start CTW Builder.bat from the unpacked folder.
echo.
echo Snachala raspakuyte ves arhiv: pravaya knopka po .zip - Izvlech vse,
echo zatem zapustite CTW Builder.bat iz raspakovannoy papki.
pause
exit /b 1
:found
set "PY="
set "CHECK=import sys; sys.exit(0 if sys.version_info[:2] >= (3, 9) else 1)"
if exist "python\python.exe" set "PY=python\python.exe"
if not defined PY py -3 -c "%CHECK%" >nul 2>&1 && set "PY=py -3"
if not defined PY python -c "%CHECK%" >nul 2>&1 && set "PY=python"
if defined PY goto run
echo Python 3 was not found (version 3.9 or newer is needed).
echo Install it from the Microsoft Store (search for Python 3) or from python.org
echo (tick "Add python.exe to PATH" in the installer), then start CTW Builder again.
echo.
echo Python 3 ne naiden (nuzhna versiya 3.9 ili novee). Ustanovite ego iz Microsoft Store
echo ili s python.org i zapustite CTW Builder snova.
pause
exit /b 1
:run
%PY% -I -X utf8 app\server.py --window %*
if errorlevel 1 pause
endlocal
