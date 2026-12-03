@echo off
setlocal
set "HERE=%~dp0"
pushd "%HERE%..\MeshPop_data"
set "OCTOP_HOME=%CD%"
popd
cd /d "%HERE%"
echo [MeshPop] OCTOP_HOME=%OCTOP_HOME%
".venv\Scripts\octop.exe" run %*
