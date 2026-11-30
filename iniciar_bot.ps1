# Arranca el backend del agente en segundo plano (sobrevive a cerrar la terminal).
# Uso: powershell -ExecutionPolicy Bypass -File iniciar_bot.ps1
$backend = Join-Path $PSScriptRoot "backend"
$activo = Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -match "uvicorn app.main:app" }
if ($activo) { Write-Output "El backend ya está corriendo (PID $($activo.ProcessId))."; exit 0 }
New-Item -ItemType Directory -Force (Join-Path $backend "data") | Out-Null
Start-Process -FilePath "python" -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000" `
    -WorkingDirectory $backend -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $backend "data\uvicorn.log") -RedirectStandardError (Join-Path $backend "data\uvicorn_err.log")
Write-Output "Backend iniciado en http://127.0.0.1:8000 (logs en backend\data). El modo activo/pausado/detenido se conserva en SQLite."
