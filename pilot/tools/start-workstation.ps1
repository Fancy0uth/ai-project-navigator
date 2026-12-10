param([string]$LanIP, [int]$LocalPort=8743,[int]$LanPort=8744)
$ErrorActionPreference='Stop'
$root=(Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$rt=Join-Path $root '.trial'; $py=Join-Path $root '.venv/Scripts/python.exe';$svc=Join-Path $root 'pilot/tools/serve_trial.py'
& $py (Join-Path $PSScriptRoot 'boot_db.py');if($LASTEXITCODE){throw 'Database not ready'}
if($LanIP){
 $ip=[Net.IPAddress]::Parse($LanIP);if($ip.AddressFamily -ne 'InterNetwork' -or $LanIP -notmatch '^(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.)'){throw 'Choose a private IPv4 address'}
 $c=Get-Content (Join-Path $rt 'config.json') -Encoding UTF8 -Raw|ConvertFrom-Json
 $c.PILOT_HOSTS="localhost,127.0.0.1,$LanIP"
 [IO.File]::WriteAllText((Join-Path $rt 'config.json'),($c|ConvertTo-Json -Compress),[Text.UTF8Encoding]::new($false))
 $tls=Join-Path $rt 'tls';New-Item -Type Directory -Force $tls|Out-Null
 $ssl=(Get-Command openssl.exe -ErrorAction SilentlyContinue|Select-Object -First 1 -ExpandProperty Source)
 if(!$ssl){$ssl=Join-Path $env:ProgramFiles 'Git/usr/bin/openssl.exe'}
 if(!(Test-Path (Join-Path $tls 'crt.pem')) -or (Get-Content (Join-Path $tls 'host.txt') -ErrorAction SilentlyContinue) -ne $LanIP){
   & $ssl req -x509 -newkey rsa:3072 -sha256 -nodes -days 60 -subj "/CN=Puchuang Trial LAN" -addext "subjectAltName=IP:$LanIP,IP:127.0.0.1,DNS:localhost" -keyout "$tls/key.pem" -out "$tls/crt.pem" 2> "$tls/cert-generation.log"
   if($LASTEXITCODE){throw "Could not create LAN TLS certificate; see cert-generation.log"}
   Set-Content "$tls/host.txt" $LanIP
 }
}
& $py (Join-Path $root 'pilot/manage.py') migrate --noinput;if($LASTEXITCODE){throw 'Migration failed'}
& $py (Join-Path $root 'pilot/manage.py') seed_trial;if($LASTEXITCODE){throw 'Seed failed'}
function Launch($mode,$bindIP,$port){
 $log=Join-Path $rt "$mode.stderr.log"
 $socket=New-Object Net.Sockets.TcpClient
 try{$socket.Connect($bindIP,$port);Write-Output "Port $port already in use; skipped launch.";return}catch{}finally{$socket.Dispose()}
 $proc=Start-Process -FilePath $py -ArgumentList @('-u',"`"$svc`"",'--mode',$mode,'--host',$bindIP,'--port',"$port") -WorkingDirectory $root -WindowStyle Hidden -RedirectStandardOutput (Join-Path $rt "$mode.stdout.log") -RedirectStandardError $log -PassThru
 Set-Content (Join-Path $rt "$mode.pid") $proc.Id
}
Launch 'local' '127.0.0.1' $LocalPort
if($LanIP){Launch 'lan' $LanIP $LanPort}
