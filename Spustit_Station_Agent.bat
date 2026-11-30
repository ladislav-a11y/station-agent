@echo off
setlocal enabledelayedexpansion
title Station Agent

rem This launcher works with the portable StationAgent.exe
rem It ensures config.yaml exists (copies from example) and launches the app

set "EXE_DIR=%~dp0"
set "EXE_PATH=%EXE_DIR%StationAgent.exe"
set "CONFIG_FILE=%EXE_DIR%config.yaml"
set "EXAMPLE_CONFIG=%EXE_DIR%config.example.yaml"
set "URL=http://127.0.0.1:8765"

if not exist "%EXE_PATH%" (
    echo.
    echo CHYBA: Nenasel jsem StationAgent.exe ve stejne slozce jako tento skript.
    echo.
    pause
    goto :eof
)

if not exist "%CONFIG_FILE%" (
    if exist "%EXAMPLE_CONFIG%" (
        echo Vytvarim config.yaml z prikladu...
        copy "%EXAMPLE_CONFIG%" "%CONFIG_FILE%" >nul
        echo.
        echo DULEZITE: Uprav config.yaml - nastav sve callsign a QTH locator!
        echo Oteviram v poznámkovém bloku...
        echo.
        timeout /t 3 /nobreak >nul
        notepad "%CONFIG_FILE%"
    ) else (
        echo.
        echo CHYBA: Chybi config.yaml i config.example.yaml
        echo.
        pause
        goto :eof
    )
)

echo Spoustim Station Agent...
echo Az server nabehne, ve vychozim prohlizeci se automaticky otevre %URL%
echo.

rem Open browser after short delay
start "" /min cmd /c "ping -n 5 127.0.0.1 >nul && start %URL%"

"%EXE_PATH%" --config "%CONFIG_FILE%"
set "EXITCODE=%errorlevel%"

echo.
if not "%EXITCODE%"=="0" (
    echo Station Agent skoncil s chybou (navratovy kod %EXITCODE%).
    echo Viz vypis chyby vyse.
) else (
    echo Station Agent byl ukoncen.
)

echo.
echo Okno zustava otevrene, aby bylo videt pripadnou chybu. Zavri ho rucne
echo nebo stiskni libovolnou klavesu pro ukonceni.
pause >nul
endlocal