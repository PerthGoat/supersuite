@echo off
setlocal
pushd "%~dp0" || exit /b 1
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m superwrite %*
) else (
    py -m superwrite %*
)
set "result=%errorlevel%"
popd
exit /b %result%
