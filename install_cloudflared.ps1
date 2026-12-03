$ErrorActionPreference = 'Stop'
$targetDir = Join-Path $PSScriptRoot 'tools'
$target = Join-Path $targetDir 'cloudflared.exe'
$download = Join-Path $targetDir 'cloudflared.download'
New-Item -ItemType Directory -Force -Path $targetDir | Out-Null
try {
    Invoke-WebRequest -Uri 'https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe' -OutFile $download
    if ((Get-Item -LiteralPath $download).Length -lt 1000000) { throw 'Downloaded file is too small' }
    $signature = Get-AuthenticodeSignature -LiteralPath $download
    if ($signature.Status -ne 'Valid') { throw "Invalid cloudflared signature: $($signature.Status)" }
    Move-Item -LiteralPath $download -Destination $target -Force
    Write-Host 'HTTPS tunnel installed.'
} catch {
    Remove-Item -LiteralPath $download -ErrorAction SilentlyContinue
    Write-Error $_
    exit 1
}
