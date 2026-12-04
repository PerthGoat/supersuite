@echo off
setlocal
pushd "%~dp0" || exit /b 1
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m superslide %*
) else (
    py -m superslide %*
)
set "result=%errorlevel%"
popd
exit /b %result%
