# ShopCoin VPS Read-Only Audit

**Audit date:** 2026-12-11
**Result:** The actual Windows Server 2022 VPS was not accessible from this machine. No remote connection was established. This report separates locally verified facts from VPS facts that remain unknown.

## Verified facts

| Item | Verified result |
|---|---|
| Expected VPS project path | `C:\Projects\shopcoin` is not present/visible on this machine (`Test-Path` returned false). This does not distinguish an absent folder from a non-mounted remote disk. |
| Local checkout | Current workspace is `C:\Users\offic\OneDrive\Desktop\shop`, branch `main`, HEAD `ed08ac17ba0d38254908b2fd87fee6e0820e73af`. |
| Local checkout state | The local working tree contains modifications and untracked remediation files, including `SHOPCOIN_FINAL_REVIEW.md`, the production reports, settings/health/backup work, and service documentation. The full status remains in the current working tree; no local changes were altered for this audit except this report. |
| Local remediation revision | The remediation is not represented by a dedicated commit at the current HEAD. It exists as uncommitted working-tree changes, so the commit ID alone cannot identify the complete remediation contents. |
| Manual inspection commands | All 8 PowerShell snippets included in this report parsed successfully using the local PowerShell parser. They were not executed against the VPS. |
| DNS/HTTPS from this machine | `Resolve-DnsName shopcoin.in` could not resolve a name. A TLS request to `https://shopcoin.in/healthz/` ended with curl HTTP status `000` because DNS resolution failed. This is an execution-host network/resolver limitation and **does not establish that the VPS or public website is down**. |
| Production database | No production database connection was opened. No database settings or data on the VPS were read. |
| Changes to VPS | None. No files, services, firewall rules, environment variables, database, or deployment state were modified. |

## VPS facts not verified

The following requested checks require an interactive/read-only session on the Windows Server or a mounted checkout. They are unknown, not assumed healthy or unhealthy:

- Whether `C:\Projects\shopcoin` exists on the VPS; Git branch, commit, status, remotes, and local modifications.
- Installed Python version, virtual environment, Django/Daphne/Channels/Redis/PostgreSQL client versions.
- Caddy, Daphne, NSSM, and WhatsApp worker service names, states, start modes, identities, and executable names.
- Actual Caddyfile location and contents. Caddy log path, upstream, TLS/site blocks, imports, environment placeholders, and config validity.
- Enabled Windows firewall rules and current listening ports.
- VPS process/machine/user/`.env` environment-variable presence. No values were inspected or printed.
- VPS effective database engine configuration. No database connection was made.
- Public DNS, TLS certificate, redirects, or live HTTPS response from a network that can resolve the domain.
- Comparison of VPS code with the local remediation. The VPS checkout is unavailable, and the local remediation is uncommitted.

## Safe read-only PowerShell inspection on the VPS

Run these commands in an elevated PowerShell session only if needed to read service/firewall state. They do not start, stop, register, or reconfigure services. Use the project's own virtual environment for version reporting. Do not paste environment values, full connection strings, `.env` contents, or secret-bearing command lines into chat.

### Project path and Git state

```powershell
$Project = 'C:\Projects\shopcoin'
Test-Path -LiteralPath $Project
if (Test-Path -LiteralPath $Project) {
    Get-Item -LiteralPath $Project | Select-Object FullName, Attributes, LastWriteTime
    git -C $Project status --short --branch
    git -C $Project rev-parse --abbrev-ref HEAD
    git -C $Project rev-parse HEAD
}
```

Do not run `git remote -v` for this audit; remote URLs can contain embedded credentials. If a comparison is needed, compare the commit IDs locally and on the VPS. Since this local remediation has uncommitted changes, commit-ID equality alone is insufficient; compare reviewed file hashes or a sanitized file list without printing secrets.

### Python and dependency versions

```powershell
$Project = 'C:\Projects\shopcoin'
$Python = Join-Path $Project 'venv\Scripts\python.exe'
if (Test-Path -LiteralPath $Python) {
    & $Python --version
    & $Python -m pip show Django daphne channels channels-redis redis psycopg2-binary
}
Get-Command python.exe, py.exe -ErrorAction SilentlyContinue | Select-Object Name, Source
```

`pip show` reports installed package metadata and locations; do not run `pip install` or `pip freeze` for this audit.

### Windows services and NSSM presence

This prints service metadata and executable **basenames** only. It deliberately does not print service `PathName`/arguments, which may contain sensitive values.

```powershell
$pattern = 'caddy|daphne|whatsapp|nssm'
Get-CimInstance Win32_Service |
    Where-Object { $_.Name -match $pattern -or $_.DisplayName -match $pattern -or $_.PathName -match $pattern } |
    ForEach-Object {
        $match = [regex]::Match($_.PathName, '(?i)(?:^|\")([^\"]+\.exe)')
        [pscustomobject]@{
            Name = $_.Name
            DisplayName = $_.DisplayName
            State = $_.State
            StartMode = $_.StartMode
            ServiceAccount = $_.StartName
            ProcessId = $_.ProcessId
            ExecutableName = if ($match.Success) { [IO.Path]::GetFileName($match.Groups[1].Value) } else { 'unknown' }
        }
    } | Format-Table -AutoSize

Get-Command caddy.exe, nssm.exe -ErrorAction SilentlyContinue | Select-Object Name, Source
```

NSSM may be an executable hosting a named service rather than a service named “NSSM”; therefore inspect service executable names as above. Do not query or output NSSM registry parameters wholesale.

### Caddyfile location and secret-safe summary

This locates candidate Caddyfiles and emits only booleans about expected configuration patterns. It never prints file contents or token values.

```powershell
$Project = 'C:\Projects\shopcoin'
$Candidates = Get-ChildItem -LiteralPath $Project -Filter 'Caddyfile*' -File -Recurse -ErrorAction SilentlyContinue
$Candidates | Select-Object FullName, Length, LastWriteTime
foreach ($File in $Candidates) {
    $Text = [IO.File]::ReadAllText($File.FullName)
    [pscustomobject]@{
        File = $File.FullName
        ShopCoinDomainPresent = $Text -match '(?i)shopcoin\.in'
        DaphneLoopbackUpstreamPresent = $Text -match '(?i)reverse_proxy\s+127\.0\.0\.1:8000'
        CaddyLogEnvironmentReferencePresent = $Text -match '\{\$SHOPCOIN_CADDY_LOG_FILE\}'
        TLSDirectivePresent = $Text -match '(?im)^\s*tls\b'
    }
}
```

Do not print the raw Caddyfile. If validation is later authorized, validate the actual configured Caddyfile locally on the VPS and review/redact any diagnostic output before sharing it. This audit did not run `caddy validate` because the VPS and its Caddy binary are inaccessible here.

### Firewall and listening ports

```powershell
Get-NetFirewallProfile | Select-Object Name, Enabled, DefaultInboundAction, DefaultOutboundAction

Get-NetFirewallRule -Direction Inbound -Enabled True | ForEach-Object {
    $Rule = $_
    $PortFilter = $Rule | Get-NetFirewallPortFilter
    $Ports = @($PortFilter.LocalPort | ForEach-Object { [string]$_ })
    if ($Ports -contains 'Any' -or ($Ports | Where-Object { $_ -match '^(80|443|8000|5432|6379|6380)$' })) {
        [pscustomobject]@{
            DisplayName = $Rule.DisplayName
            Action = $Rule.Action
            Profile = $Rule.Profile
            Protocol = $PortFilter.Protocol -join ','
            LocalPort = $Ports -join ','
        }
    }
} | Format-Table -AutoSize

Get-NetTCPConnection -State Listen |
    Sort-Object LocalPort |
    Select-Object LocalAddress, LocalPort, OwningProcess
```

Review that public inbound exposure is limited to the intended web ports. Daphne should normally be loopback-only; PostgreSQL and Redis should not be public listeners unless a documented network design requires it.

### Environment variable names and non-empty status only

This checks process/machine/user environment scopes and `.env` key names. It prints each expected variable name and booleans only—never values. Run from the project root so the `.env` path is correct.

```powershell
Set-Location 'C:\Projects\shopcoin'
$Names = @(
    'DJANGO_ENV', 'DJANGO_DEBUG', 'DJANGO_SECRET_KEY', 'DJANGO_ALLOWED_HOSTS',
    'DJANGO_CSRF_TRUSTED_ORIGINS', 'DATABASE_URL', 'REDIS_URL',
    'WHATSAPP_ACCESS_TOKEN', 'WHATSAPP_PHONE_NUMBER_ID', 'WHATSAPP_BILL_TEMPLATE_NAME',
    'WHATSAPP_VERIFY_TOKEN', 'META_APP_SECRET',
    'AWS_STORAGE_BUCKET_NAME', 'AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY',
    'AWS_S3_ENDPOINT_URL', 'AWS_S3_CUSTOM_DOMAIN'
)
$DotEnvPresent = @{}
if (Test-Path -LiteralPath '.env' -PathType Leaf) {
    foreach ($Line in [IO.File]::ReadLines((Join-Path (Get-Location) '.env'))) {
        if ($Line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$') {
            $Key = $Matches[1]
            $Raw = $Matches[2].Trim().Trim('"').Trim("'")
            $DotEnvPresent[$Key] = -not [string]::IsNullOrWhiteSpace($Raw)
        }
    }
}
$Results = foreach ($Name in $Names) {
    $ProcessValue = [Environment]::GetEnvironmentVariable($Name, 'Process')
    $MachineValue = [Environment]::GetEnvironmentVariable($Name, 'Machine')
    $UserValue = [Environment]::GetEnvironmentVariable($Name, 'User')
    [pscustomobject]@{
        Name = $Name
        ProcessNonEmpty = -not [string]::IsNullOrWhiteSpace($ProcessValue)
        MachineNonEmpty = -not [string]::IsNullOrWhiteSpace($MachineValue)
        UserNonEmpty = -not [string]::IsNullOrWhiteSpace($UserValue)
        DotEnvNonEmpty = [bool]$DotEnvPresent[$Name]
    }
}
$Results | Format-Table -AutoSize
```

The `.env` parser above only computes booleans in memory. Do not run `Get-Content .env`, `set`, `gci env:`, or commands that print environment values.

### Effective database engine without connecting

The settings import below reads configuration but does not call `django.setup()`, open a cursor, or connect to the database. It prints only the backend engine. Run from the project root with the venv Python; stop if importing settings fails and report only the sanitized error category.

```powershell
Set-Location 'C:\Projects\shopcoin'
$Python = '.\venv\Scripts\python.exe'
& $Python -c "from django.conf import settings; print(settings.DATABASES['default']['ENGINE'])"
```

Do not run `manage.py migrate`, `showmigrations`, database shell commands, tests, backup commands, or `check_runtime_services` as part of this read-only VPS audit. The engine-only settings read is sufficient to identify PostgreSQL versus SQLite without contacting either database.

### Domain and HTTPS without displaying headers or body

```powershell
Resolve-DnsName shopcoin.in -Type A
Resolve-DnsName shopcoin.in -Type AAAA -ErrorAction SilentlyContinue
curl.exe --silent --show-error --location --max-redirs 5 --output NUL `
    --write-out "http_status=%{http_code} remote_ip=%{remote_ip} tls_verify=%{ssl_verify_result}`n" `
    --max-time 20 https://shopcoin.in/healthz/
```

This reports resolution/HTTPS reachability metadata only, not response headers, cookies, or page contents. A failed DNS lookup from the VPS should be compared with an external resolver before concluding the domain is misconfigured.

## Mismatches and blockers

- **Access blocker:** the VPS checkout, services, firewall, environment, Caddyfile, and database settings were not reachable from this machine. Their states remain unknown.
- **Revision comparison blocker:** local `main` is at `ed08ac17ba0d38254908b2fd87fee6e0820e73af`, but remediation is uncommitted; the VPS revision is unknown. Do not treat a matching HEAD as proof that the remediation is present.
- **Network check blocker:** this execution host could not resolve `shopcoin.in`; external DNS/HTTPS status remains unknown.
- **No verified mismatch in VPS configuration:** none can be claimed without accessing the VPS.

## Safe next steps

1. Run the read-only commands above in a VPS administrator session. Capture only the sanitized outputs (especially variable names and booleans, never values or raw service command lines).
2. Provide the sanitized output or make a read-only remote session available. Then compare branch/commit/status, installed packages, services, Caddy summary, ports, firewall, and environment-variable presence.
3. Compare VPS HEAD to the local HEAD and separately verify the remediation files because the local remediation remains uncommitted.
4. Resolve any differences in a separate approved change plan. This report authorizes no installation, service change, environment edit, database connection/migration, deployment, or push.
