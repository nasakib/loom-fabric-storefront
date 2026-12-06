# Launch Loom Fabric Storefront (Cash App Pay + Card Checkout Server)
param(
    [string]$HostAddr = "0.0.0.0",
    [int]$Port = 8090
)

$ErrorActionPreference = "Stop"
$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$EnvFile = Join-Path $RepoDir ".env"

if (Test-Path $EnvFile) {
    Get-Content $EnvFile | ForEach-Object {
        $line = $_.Trim()
        if ($line -and -not $line.StartsWith("#") -and $line.Contains("=")) {
            $k, $v = $line.Split("=", 2)
            [Environment]::SetEnvironmentVariable($k.Trim(), $v.Trim(), "Process")
        }
    }
}

Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
Remove-Item Env:PYTHONHOME -ErrorAction SilentlyContinue
Remove-Item Env:VIRTUAL_ENV -ErrorAction SilentlyContinue

$PyExe = "c:\Users\natsa\Documents\loom-fabric\.venv\Scripts\python.exe"
if (-not (Test-Path $PyExe)) { $PyExe = "python" }
$env:PYTHONPATH = $RepoDir
Write-Host "[Loom Storefront] Serving on http://${HostAddr}:${Port} (Ctrl+C to stop)..." -ForegroundColor Green
& $PyExe -m uvicorn storefront.app:app --host $HostAddr --port $Port
