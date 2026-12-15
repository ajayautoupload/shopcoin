param(
    [Parameter(Mandatory = $true)][string]$ProjectRoot,
    [Parameter(Mandatory = $true)][string]$CaddyExe,
    [Parameter(Mandatory = $true)][string]$Caddyfile,
    [Parameter(Mandatory = $true)][string]$NssmExe,
    [Parameter(Mandatory = $true)][string]$LogDirectory,
    [string]$CaddyServiceAccount = 'NT SERVICE\ShopCoinCaddy',
    [string]$DaphneServiceAccount = 'NT SERVICE\ShopCoinDaphne',
    [string]$WorkerServiceAccount = 'NT SERVICE\ShopCoinWhatsAppWorker',
    [switch]$Apply
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = [IO.Path]::GetFullPath($ProjectRoot)
$CaddyExe = [IO.Path]::GetFullPath($CaddyExe)
$Caddyfile = [IO.Path]::GetFullPath($Caddyfile)
$NssmExe = [IO.Path]::GetFullPath($NssmExe)
$LogDirectory = [IO.Path]::GetFullPath($LogDirectory)
$PythonExe = Join-Path $ProjectRoot 'venv\Scripts\python.exe'
$DotEnv = Join-Path $ProjectRoot '.env'
$CaddyAccessLog = (Join-Path $LogDirectory 'caddy-access.log') -replace '\\', '/'

foreach ($account in @($CaddyServiceAccount, $DaphneServiceAccount, $WorkerServiceAccount)) {
    # Accept Windows virtual service accounts or domain gMSAs only. This
    # avoids collecting or passing reusable service-account passwords.
    if ($account -notmatch '^(NT SERVICE\\[A-Za-z0-9_.-]+|[A-Za-z0-9_.-]+\\[A-Za-z0-9_.-]+\$)$') {
        throw 'Service accounts must be NT SERVICE virtual accounts or DOMAIN\account$ gMSAs.'
    }
}

foreach ($required in @($PythonExe, $CaddyExe, $Caddyfile, $NssmExe, $DotEnv)) {
    if (-not (Test-Path -LiteralPath $required -PathType Leaf)) {
        throw "Required file is missing: $required"
    }
}
if (-not (Test-Path -LiteralPath (Join-Path $ProjectRoot 'manage.py') -PathType Leaf)) {
    throw 'manage.py was not found under ProjectRoot.'
}

$services = @(
    @{ Name = 'ShopCoinCaddy'; Account = $CaddyServiceAccount; Application = $CaddyExe; Arguments = "run --config `"$Caddyfile`" --adapter caddyfile"; Directory = (Split-Path -Parent $Caddyfile); ConsoleStopMs = 15000 },
    @{ Name = 'ShopCoinDaphne'; Account = $DaphneServiceAccount; Application = $PythonExe; Arguments = '-m daphne -b 127.0.0.1 -p 8000 config.asgi:application'; Directory = $ProjectRoot; ConsoleStopMs = 20000 },
    @{ Name = 'ShopCoinWhatsAppWorker'; Account = $WorkerServiceAccount; Application = $PythonExe; Arguments = 'manage.py process_whatsapp_outbox'; Directory = $ProjectRoot; ConsoleStopMs = 20000 }
)

foreach ($service in $services) {
    if (Get-Service -Name $service.Name -ErrorAction SilentlyContinue) {
        throw "Service $($service.Name) already exists. Review it manually; this script will not replace it."
    }
}

if (-not $Apply) {
    Write-Output 'Preflight passed. No services were installed. Re-run with -Apply only after reviewing paths, .env/Caddy ACLs, service identities and stop behavior.'
    $services | ForEach-Object { Write-Output ("Planned service: {0} account={1} -> {2} {3}" -f $_.Name, $_.Account, $_.Application, $_.Arguments) }
    exit 0
}

New-Item -ItemType Directory -Path $LogDirectory -Force | Out-Null

function Invoke-Nssm {
    param([string[]]$Arguments)
    & $NssmExe @Arguments | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "NSSM operation failed for service $($Arguments[1])."
    }
}

foreach ($service in $services) {
    Invoke-Nssm @('install', $service.Name, $service.Application, $service.Arguments)
    Invoke-Nssm @('set', $service.Name, 'AppDirectory', $service.Directory)
    Invoke-Nssm @('set', $service.Name, 'AppExit', 'Default', 'Restart')
    Invoke-Nssm @('set', $service.Name, 'AppRestartDelay', '5000')
    Invoke-Nssm @('set', $service.Name, 'AppStopMethodConsole', [string]$service.ConsoleStopMs)
    Invoke-Nssm @('set', $service.Name, 'AppStopMethodWindow', '5000')
    Invoke-Nssm @('set', $service.Name, 'AppStopMethodThreads', '5000')
    Invoke-Nssm @('set', $service.Name, 'AppStdout', (Join-Path $LogDirectory ($service.Name + '.out.log')))
    Invoke-Nssm @('set', $service.Name, 'AppStderr', (Join-Path $LogDirectory ($service.Name + '.err.log')))
    Invoke-Nssm @('set', $service.Name, 'AppRotateFiles', '1')
    Invoke-Nssm @('set', $service.Name, 'AppRotateBytes', '10485760')
    if ($service.Name -eq 'ShopCoinCaddy') {
        Invoke-Nssm @('set', $service.Name, 'AppEnvironmentExtra', "SHOPCOIN_CADDY_LOG_FILE=$CaddyAccessLog")
    }
    # These accounts have Windows-managed/no reusable password. Never accept
    # a password argument or place credentials in this script/process list.
    & sc.exe config $service.Name 'obj=' $service.Account 'password=' '' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not set service identity for $($service.Name)." }
    & sc.exe config $service.Name 'start=' 'auto' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not set automatic startup for $($service.Name)." }
}

Write-Warning 'Services were registered but not started. Configure and verify least-privilege service identities and ACLs before starting them.'
Write-Output 'Service registration complete. No VPS was contacted by this local script.'
