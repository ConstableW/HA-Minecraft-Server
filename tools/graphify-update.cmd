@echo off
setlocal
rem Rebuilds graphify-out/ with the pinned Graphify version (no LLM).
rem uv caches must never land inside the project: %TEMP% is only used if it
rem lies outside the project root, otherwise %LOCALAPPDATA%\Temp, else abort.
rem Usage: tools\graphify-update.cmd [--check-temp]
rem   --check-temp  only prints the chosen uv base folder, runs no Graphify.

pushd "%~dp0.."
if errorlevel 1 exit /b 1
set "ROOT=%CD%"

set "UVBASE="
call :pick_temp "%TEMP%"
if not defined UVBASE call :pick_temp "%LOCALAPPDATA%\Temp"
if not defined UVBASE (
  echo FEHLER: Kein Temp-Ordner ausserhalb des Projekts gefunden. TEMP auf einen Ordner ausserhalb von "%ROOT%" setzen. 1>&2
  popd
  exit /b 2
)

set "UV_CACHE_DIR=%UVBASE%\hassos-uv\cache"
set "UV_TOOL_DIR=%UVBASE%\hassos-uv\tools"
set "UV_PYTHON_INSTALL_DIR=%UVBASE%\hassos-uv\python"
echo uv-Ordner: %UVBASE%\hassos-uv

if /i "%~1"=="--check-temp" (
  popd
  exit /b 0
)

rem Exclude worker infrastructure and the protected temporary folder.
uvx --from graphifyy==0.9.121 graphify extract . --code-only --no-cluster --exclude .hasec-tmp/ --exclude .hasec-cli-codex/ --exclude tmp_vr1o119/
set "graphify_exit=%errorlevel%"
echo Graphify extract exit: %graphify_exit%
if not "%graphify_exit%"=="0" goto finish

uvx --from graphifyy==0.9.121 graphify cluster-only --no-label
set "graphify_exit=%errorlevel%"
echo Graphify cluster-only exit: %graphify_exit%

:finish
popd
exit /b %graphify_exit%

rem Sets UVBASE to the given folder if it exists and lies outside ROOT.
:pick_temp
set "CAND=%~1"
if "%CAND%"=="" exit /b 0
if "%CAND%"=="\Temp" exit /b 0
for %%I in ("%CAND%") do set "CAND=%%~fI"
set "PROBE=%CAND%\"
call set "REST=%%PROBE:%ROOT%\=%%"
if /i not "%REST%"=="%PROBE%" (
  echo Hinweis: "%CAND%" liegt im Projekt und wird fuer uv nicht verwendet.
  exit /b 0
)
if not exist "%CAND%\" exit /b 0
set "UVBASE=%CAND%"
exit /b 0
