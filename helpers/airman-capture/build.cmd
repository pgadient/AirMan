@echo off
rem Builds airman-capture.exe with the Visual Studio C++ tools (no other packages).
rem Run it from an "x64 Native Tools Command Prompt" (or after vcvars64.bat).
rem Optional argument: output file (default ..\..\bin\airman-capture.exe).
setlocal
where cl >nul 2>nul || (echo Run this from an x64 Native Tools Command Prompt & exit /b 1)
set OUT=%~1
if "%OUT%"=="" set OUT=%~dp0..\..\bin\airman-capture.exe
cl /nologo /O2 /EHsc /W4 /MT /DUNICODE /D_UNICODE "%~dp0capture.cpp" /Fe:"%OUT%" /Fo:"%TEMP%\\" ole32.lib mmdevapi.lib || exit /b 1
