@echo off
setlocal EnableExtensions

:: Resolve drive-letter-agnostic root path (strips trailing backslash)
set "USB_ROOT=%~dp0"
if "%USB_ROOT:~-1%"=="\" set "USB_ROOT=%USB_ROOT:~0,-1%"

set "SERVER_BIN=%USB_ROOT%\bin\win-x64\llama-server.exe"
set "MODEL_4B=%USB_ROOT%\models\Qwen3-4B-Q4_K_M.gguf"
set "MODEL_8B=%USB_ROOT%\models\Qwen3-8B-Q4_K_M.gguf"
set "HOST=127.0.0.1"
set "PORT=8080"

if not exist "%SERVER_BIN%" (
    echo [ERROR] Missing binary: "%SERVER_BIN%"
    pause
    exit /b 1
)

for /f %%i in ('powershell -NoProfile -Command "[math]::Floor((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB)"') do set "RAM_GB=%%i"
for /f %%i in ('powershell -NoProfile -Command "[int]$c=(Get-CimInstance Win32_Processor | Measure-Object -Property NumberOfCores -Sum).Sum; if ($c -le 2) {2} elseif ($c -gt 8) {8} else {$c - 2}"') do set "THREADS=%%i"

if not defined RAM_GB set "RAM_GB=8"
if not defined THREADS set "THREADS=4"

echo ========================================================
echo  Portable Offline AI  ^|  Host RAM: %RAM_GB% GB  ^|  Threads: %THREADS%
echo ========================================================
echo  [1] Auto-Select (Recommended for this PC)
echo  [2] Qwen3-4B  (Fast / 8GB RAM minimum, 4K context)
echo  [3] Qwen3-8B  (High Quality / 16GB+ RAM, 8K context)
echo ========================================================
choice /c 123 /n /t 8 /d 1 /m "Select profile [1-3] (Auto-selecting [1] in 8s): "
set "CHOICE=%errorlevel%"

if "%CHOICE%"=="2" (
    set "MODEL_PATH=%MODEL_4B%"
    set "CTX_SIZE=4096"
) else if "%CHOICE%"=="3" (
    set "MODEL_PATH=%MODEL_8B%"
    set "CTX_SIZE=8192"
) else (
    if %RAM_GB% GEQ 15 (
        set "MODEL_PATH=%MODEL_8B%"
        set "CTX_SIZE=8192"
    ) else (
        set "MODEL_PATH=%MODEL_4B%"
        set "CTX_SIZE=4096"
    )
)

if not exist "%MODEL_PATH%" (
    echo [ERROR] Model file not found: "%MODEL_PATH%"
    pause
    exit /b 1
)

echo.
echo [INFO] Loading model: %MODEL_PATH%
echo [INFO] Server URL:    http://%HOST%:%PORT%
echo [INFO] Keep this window open while chatting. Close it or press Ctrl+C to stop.
echo.

start "" /b powershell -NoProfile -WindowStyle Hidden -Command ^
  "$u='http://%HOST%:%PORT%/health'; for($i=0;$i -lt 120;$i++){ try{ $r=Invoke-WebRequest -UseBasicParsing -Uri $u -TimeoutSec 2; if($r.StatusCode -eq 200){ Start-Process 'http://%HOST%:%PORT%'; break } }catch{} Start-Sleep -Milliseconds 500 }"

"%SERVER_BIN%" ^
  --model "%MODEL_PATH%" ^
  --host %HOST% ^
  --port %PORT% ^
  --ctx-size %CTX_SIZE% ^
  --threads %THREADS% ^
  --threads-batch %THREADS% ^
  --parallel 1 ^
  --cache-ram 1024

endlocal
