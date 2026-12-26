param(
    [string]$LanIP,
    [ValidateRange(1,65535)][int]$LocalPort=8743,
    [ValidateRange(1,65535)][int]$LanPort=8744,
    [switch]$Demo,
    [switch]$Restart
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
$runtime = Join-Path $root '.trial'
$py = (Resolve-Path -LiteralPath (Join-Path $root '.venv/Scripts/python.exe')).Path
$svc = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot 'serve_trial.py')).Path
$manage = Join-Path $root 'pilot/manage.py'

function Test-PortalPort([string]$ListenIP,[int]$Port) {
    $socket = New-Object Net.Sockets.TcpClient
    try { $socket.Connect($ListenIP,$Port); return $true }
    catch { return $false }
    finally { $socket.Dispose() }
}

function Read-PortalChatCredential([string]$ConfigRoot) {
    $file = Join-Path $ConfigRoot 'chat-key.dpapi'
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { return }
    $config = Get-Content -LiteralPath (Join-Path $ConfigRoot 'config.json') -Encoding UTF8 -Raw | ConvertFrom-Json
    $scope = $config.PILOT_CHAT_SCOPE
    if ($null -ne $env:PILOT_CHAT_SCOPE) { $scope = $env:PILOT_CHAT_SCOPE }
    if ($scope -cnotin @('demo','all')) { return }
    $base = 'https://api.deepseek.com'
    if ($null -ne $config.PILOT_CHAT_BASE_URL) { $base = $config.PILOT_CHAT_BASE_URL }
    if ($null -ne $env:PILOT_CHAT_BASE_URL) { $base = $env:PILOT_CHAT_BASE_URL }
    # Require the exact HTTPS endpoint recorded with this Windows account's credential.
    $credential = Import-Clixml -LiteralPath $file
    if ($credential -isnot [PSCredential] -or $base -notmatch '^https://' -or
        $credential.UserName -cne $base.TrimEnd('/') -or -not $credential.Password.Length) {
        throw 'The saved chat credential is invalid or belongs to another endpoint.'
    }
    return $credential
}

function Start-PortalWeb([string]$Mode,[string]$ListenIP,[int]$Port) {
    $log = Join-Path $runtime "$Mode.stderr.log"
    $arguments = @('-u',"`"$svc`"",'--mode',$Mode,'--host',$ListenIP,'--port',"$Port")
    if ($Demo) { $arguments += '--demo' }
    $proc = Start-Process -FilePath $py -ArgumentList $arguments -WorkingDirectory $root -WindowStyle Hidden -RedirectStandardOutput (Join-Path $runtime "$Mode.stdout.log") -RedirectStandardError $log -PassThru
    Set-Content -LiteralPath (Join-Path $runtime "$Mode.pid") -Value $proc.Id -Encoding ASCII
    for ($attempt=0; $attempt -lt 30; $attempt++) {
        if ($proc.HasExited) { throw "Portal $Mode exited. See $log" }
        if (Test-PortalPort $ListenIP $Port) {
            $scheme = if ($Mode -eq 'lan') { 'https' } else { 'http' }
            Write-Output ("Portal ready at {0}://{1}:{2}/" -f $scheme,$ListenIP,$Port)
            return
        }
        Start-Sleep -Milliseconds 250
    }
    throw "Portal $Mode did not start. See $log"
}

if ($LanIP) {
    $ip=[Net.IPAddress]::Parse($LanIP)
    if ($ip.AddressFamily -ne 'InterNetwork' -or $LanIP -notmatch '^(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.)') {
        throw 'Choose a private IPv4 address.'
    }
    if (-not (Get-NetIPAddress -IPAddress $LanIP -AddressFamily IPv4 -ErrorAction SilentlyContinue)) {
        throw "Address $LanIP is not assigned to this workstation."
    }
}
$previousDemo = $env:PILOT_DEMO
$previousUtf8 = $env:PYTHONUTF8
try {
    $env:PYTHONUTF8='1'
    $env:PILOT_DEMO = if ($Demo) { '1' } else { '0' }
    & $py (Join-Path $PSScriptRoot 'boot_db.py')
    if ($LASTEXITCODE) { throw 'Database not ready' }
    & $py $manage check
    if ($LASTEXITCODE) { throw 'Django checks failed' }
    if ($LanIP) {
        $config = Join-Path $runtime 'config.json'
        $c = Get-Content -LiteralPath $config -Encoding UTF8 -Raw | ConvertFrom-Json
        $c.PILOT_HOSTS="localhost,127.0.0.1,$LanIP"
        [IO.File]::WriteAllText($config,($c | ConvertTo-Json -Compress),[Text.UTF8Encoding]::new($false))
        $tls = Join-Path $runtime 'tls'
        New-Item -ItemType Directory -Force -Path $tls | Out-Null
        $ssl = Get-Command openssl.exe -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source
        if (-not $ssl) { $ssl = Join-Path $env:ProgramFiles 'Git/usr/bin/openssl.exe' }
        $renew = -not (Test-Path -LiteralPath "$tls/crt.pem") -or -not (Test-Path -LiteralPath "$tls/key.pem") -or (Get-Content -LiteralPath "$tls/host.txt" -ErrorAction SilentlyContinue) -ne $LanIP
        if (-not $renew) {
            & $ssl x509 -in "$tls/crt.pem" -noout -checkend 86400 | Out-Null
            $renew = $LASTEXITCODE -ne 0
        }
        if ($renew) {
            & $ssl req -x509 -newkey rsa:3072 -sha256 -nodes -days 60 -subj "/CN=Puchuang LAN" -addext "subjectAltName=IP:$LanIP,IP:127.0.0.1,DNS:localhost" -keyout "$tls/key.pem" -out "$tls/crt.pem" 2> "$tls/cert-generation.log"
            if ($LASTEXITCODE) { throw 'Unable to create LAN TLS certificate. See cert-generation.log.' }
            Set-Content -LiteralPath "$tls/host.txt" -Value $LanIP -Encoding ASCII
        }
        & $ssl x509 -in "$tls/crt.pem" -noout -fingerprint -sha256
    }
    if ($Restart) { & (Join-Path $PSScriptRoot 'stop-workstation.ps1') }
    if ((Test-PortalPort '127.0.0.1' $LocalPort) -or ($LanIP -and (Test-PortalPort $LanIP $LanPort))) {
        throw 'Port occupied. Use -Restart only to restart this portal, or choose another port.'
    }
    & $py $manage migrate --noinput
    if ($LASTEXITCODE) { throw 'Migration failed' }
    & $py $manage setup_center
    if ($LASTEXITCODE) { throw 'Center setup failed' }
    if ($Demo) {
        & $py $manage seed_trial
        if ($LASTEXITCODE) { throw 'Demo initialization failed' }
        & $py $manage seed_trial --assistants
        if ($LASTEXITCODE) { throw 'Assistant examples failed' }
    }
    # Inject a saved key only into the web processes, never the database or migration tools.
    $previousChatKey = $env:PILOT_CHAT_API_KEY
    $previousChatScope = $env:PILOT_CHAT_SCOPE
    try {
        if ($null -eq $previousChatKey) {
            try {
                $credential = Read-PortalChatCredential $runtime
                if ($credential) {
                    $env:PILOT_CHAT_API_KEY = $credential.GetNetworkCredential().Password
                    $credential.Password.Dispose()
                }
            } catch {
                $env:PILOT_CHAT_SCOPE = 'off'
                Write-Warning 'Chat disabled. Check the Windows user, chat endpoint and saved credential.'
            }
        }
        Start-PortalWeb 'local' '127.0.0.1' $LocalPort
        if ($LanIP) { Start-PortalWeb 'lan' $LanIP $LanPort }
    } finally {
        $env:PILOT_CHAT_API_KEY = $previousChatKey
        $env:PILOT_CHAT_SCOPE = $previousChatScope
    }
} finally {
    $env:PILOT_DEMO=$previousDemo
    $env:PYTHONUTF8=$previousUtf8
}
