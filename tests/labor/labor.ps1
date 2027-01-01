# Arx-Labor: zwei nachgestellte Raspberry Pi mit echtem Installer, Funk, Heimnetz und Shellys.
#   labor.ps1 -Installer C:\...\arx-installer.img.xz    beim ersten Mal, danach ohne
#   labor.ps1 -Stories [-Nur neu,gemischt] [-Vorbereiten]
#   labor.ps1 -Aus
param([string]$Installer, [switch]$Stories, [string[]]$Nur = @(), [switch]$Vorbereiten, [switch]$Aus)
$repo = (Resolve-Path "$PSScriptRoot\..\..").Path
if ($Aus) { docker rm -f labor; exit }
if ($Installer) {
    $f = Get-Item $Installer
    docker build -q -t arx-qemu $PSScriptRoot
    docker run --rm -v arx-pi:/v -v "$($f.DirectoryName):/ein:ro" arx-qemu sh -c 'case "$1" in *.xz) xz -dc "/ein/$1" ;; *) cat "/ein/$1" ;; esac > /v/installer.img' sh $f.Name
    if ($LASTEXITCODE) { exit 1 }
}
if (-not (docker ps -q -f name=^labor$)) {
    docker rm -f labor 2>$null | Out-Null
    docker run -d --name labor --privileged -p 127.0.0.1:8100:8100 -p 127.0.0.1:8090:8090 -v arx-pi:/v -v "${repo}:/bc:ro" arx-qemu python3 -u /bc/tests/labor/labor.py | Out-Null
    Start-Sleep 5
}
if ($Stories) {
    $a = @($Nur); if ($Vorbereiten) { $a = @('--vorbereiten') + $a }
    docker exec labor python3 -u /bc/tests/labor/stories.py @a
    exit $LASTEXITCODE
}
Write-Host 'Bedienen: http://127.0.0.1:8100   Nur zuschauen: http://127.0.0.1:8100/?zuschauen'
