<#
.SYNOPSIS
  Downloads the newest Prashikshan OS update bundle for one server, checks it, and writes it to a drive.

.DESCRIPTION
  Run this on a Windows computer that has internet access. Give it the server's system report
  (Admin > Updates > Download system report on the server) and a destination such as a USB drive.

  It reads the edition, installed version, releases address and trusted release keys from the
  report; downloads prashikshan-<edition>.latest from the releases address to learn the newest
  bundle's name and SHA-256; downloads that bundle; checks its SHA-256; reads manifest.json and
  manifest.sig from the start of the bundle (nothing is unpacked or run); checks the signature with
  the release keys from the report; and only then writes the bundle and its .sha256 file to the
  destination. Carry the drive to the server and upload the bundle on the Updates page.

  It never runs anything from the bundle and never changes this computer apart from the two files
  it writes to the destination (and a temporary download it deletes).

.PARAMETER SystemReport
  The system report downloaded from the server's Updates page (system-report.json).

.PARAMETER Destination
  The folder to write to, for example E:\ for a USB drive.

.PARAMETER BaseUrl
  The releases download address. Defaults to the releases address in the system report.

.PARAMETER ClientKit
  Fetch the newest client kit bundle (full edition) instead of a release.

.PARAMETER BundlePath
  Check a bundle already on disk instead of downloading one (it is copied to Destination if given).

.EXAMPLE
  .\Get-PrashikshanUpdate.ps1 -SystemReport .\system-report.json -Destination E:\

.EXAMPLE
  .\Get-PrashikshanUpdate.ps1 -SystemReport .\system-report.json -BundlePath .\prashikshan-1.1.0-full.update
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)][string]$SystemReport,
  [string]$Destination,
  [string]$BaseUrl,
  [switch]$ClientKit,
  [string]$BundlePath
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'
$MaxManifestBytes = 65536
$MaxSignatureBytes = 4096

function Stop-WithMessage([string]$Message) {
  Write-Host "REFUSED: $Message" -ForegroundColor Red
  exit 1
}

# ---------------------------------------------------------------- small DER reader (public keys only)

function Read-DerItem([byte[]]$Bytes, [int]$Offset) {
  if ($Offset + 2 -gt $Bytes.Length) { throw 'The key is cut short.' }
  $tag = $Bytes[$Offset]
  $len = [int]$Bytes[$Offset + 1]
  $start = $Offset + 2
  if ($len -band 0x80) {
    $count = $len -band 0x7F
    if ($count -lt 1 -or $count -gt 3) { throw 'The key has an unsupported length.' }
    $len = 0
    for ($i = 0; $i -lt $count; $i++) { $len = ($len -shl 8) -bor $Bytes[$start + $i] }
    $start += $count
  }
  if ($start + $len -gt $Bytes.Length) { throw 'The key is cut short.' }
  return @{ Tag = $tag; Start = $start; Length = $len; End = $start + $len }
}

function Get-DerChildren([byte[]]$Bytes, $Item) {
  $children = @()
  $pos = $Item.Start
  while ($pos -lt $Item.End) {
    $child = Read-DerItem $Bytes $pos
    $children += , $child
    $pos = $child.End
  }
  return , $children
}

function Get-DerBytes([byte[]]$Bytes, $Item) {
  $out = New-Object byte[] $Item.Length
  [Array]::Copy($Bytes, $Item.Start, $out, 0, $Item.Length)
  return , $out
}

function Get-Unsigned([byte[]]$Value) {
  $i = 0
  while ($i -lt $Value.Length - 1 -and $Value[$i] -eq 0) { $i++ }
  $out = New-Object byte[] ($Value.Length - $i)
  [Array]::Copy($Value, $i, $out, 0, $out.Length)
  return , $out
}

function Get-Padded([byte[]]$Value, [int]$Size) {
  $v = Get-Unsigned $Value
  if ($v.Length -gt $Size) { throw 'The signature does not fit the key.' }
  $out = New-Object byte[] $Size
  [Array]::Copy($v, 0, $out, $Size - $v.Length, $v.Length)
  return , $out
}

function ConvertFrom-Pem([string]$Pem) {
  $m = [regex]::Match($Pem, '-----BEGIN PUBLIC KEY-----([A-Za-z0-9+/=\s]+)-----END PUBLIC KEY-----')
  if (-not $m.Success) { throw 'Not a public key.' }
  return , [Convert]::FromBase64String(($m.Groups[1].Value -replace '\s', ''))
}

function Get-Thumbprint([byte[]]$Der) {
  $sha = [System.Security.Cryptography.SHA256]::Create()
  $hex = -join ($sha.ComputeHash($Der) | ForEach-Object { $_.ToString('X2') })
  return (($hex -split '(.{4})' | Where-Object { $_ }) -join ' ')
}

# Verifies an RSA (PKCS#1 v1.5) or ECDSA signature over SHA-256 of $Data with a PEM public key.
function Test-Signature([string]$Pem, [byte[]]$Data, [byte[]]$Signature) {
  $der = ConvertFrom-Pem $Pem
  $spki = Read-DerItem $der 0
  $parts = Get-DerChildren $der $spki
  $alg = Get-DerChildren $der $parts[0]
  $oid = [BitConverter]::ToString((Get-DerBytes $der $alg[0]))
  $bits = Get-DerBytes $der $parts[1]
  $key = New-Object byte[] ($bits.Length - 1)
  [Array]::Copy($bits, 1, $key, 0, $key.Length)
  $sha256 = [System.Security.Cryptography.HashAlgorithmName]::SHA256
  if ($oid -eq '2A-86-48-86-F7-0D-01-01-01') {
    # rsaEncryption: SEQUENCE { modulus, exponent }
    $seq = Read-DerItem $key 0
    $ints = Get-DerChildren $key $seq
    $p = New-Object System.Security.Cryptography.RSAParameters
    $p.Modulus = Get-Unsigned (Get-DerBytes $key $ints[0])
    $p.Exponent = Get-Unsigned (Get-DerBytes $key $ints[1])
    if ($p.Modulus.Length * 8 -lt 2048) { throw 'The RSA key is shorter than 2048 bits.' }
    $rsa = New-Object System.Security.Cryptography.RSACng
    $rsa.ImportParameters($p)
    return $rsa.VerifyData($Data, $Signature, $sha256, [System.Security.Cryptography.RSASignaturePadding]::Pkcs1)
  }
  if ($oid -eq '2A-86-48-CE-3D-02-01') {
    # id-ecPublicKey with a named curve; the key is 04 || X || Y
    $curveOid = [BitConverter]::ToString((Get-DerBytes $der $alg[1]))
    switch ($curveOid) {
      '2A-86-48-CE-3D-03-01-07' { $curve = [System.Security.Cryptography.ECCurve+NamedCurves]::nistP256; $size = 32 }
      '2B-81-04-00-22' { $curve = [System.Security.Cryptography.ECCurve+NamedCurves]::nistP384; $size = 48 }
      '2B-81-04-00-23' { $curve = [System.Security.Cryptography.ECCurve+NamedCurves]::nistP521; $size = 66 }
      default { throw 'The key uses a curve this helper does not know.' }
    }
    if ($key[0] -ne 4 -or $key.Length -ne 1 + 2 * $size) { throw 'The EC key is not an uncompressed point.' }
    $p = New-Object System.Security.Cryptography.ECParameters
    $p.Curve = $curve
    $q = New-Object System.Security.Cryptography.ECPoint
    $x = New-Object byte[] $size; [Array]::Copy($key, 1, $x, 0, $size)
    $y = New-Object byte[] $size; [Array]::Copy($key, 1 + $size, $y, 0, $size)
    $q.X = $x; $q.Y = $y
    $p.Q = $q
    $ecdsa = [System.Security.Cryptography.ECDsa]::Create($p)
    # openssl writes SEQUENCE { r, s }; .NET wants r || s of fixed size
    $sigSeq = Read-DerItem $Signature 0
    $rs = Get-DerChildren $Signature $sigSeq
    $raw = (Get-Padded (Get-DerBytes $Signature $rs[0]) $size) + (Get-Padded (Get-DerBytes $Signature $rs[1]) $size)
    return $ecdsa.VerifyData($Data, [byte[]]$raw, $sha256)
  }
  throw 'The key is neither RSA nor EC.'
}

# ---------------------------------------------------------------- reading the start of a bundle

function Read-TarMember([System.IO.Stream]$Stream, [int]$MaxBytes) {
  $header = New-Object byte[] 512
  if ($Stream.Read($header, 0, 512) -ne 512) { return $null }
  $nameEnd = [Array]::IndexOf($header, [byte]0)
  if ($nameEnd -lt 0 -or $nameEnd -gt 100) { $nameEnd = 100 }
  $name = [Text.Encoding]::ASCII.GetString($header, 0, $nameEnd)
  $sizeText = [Text.Encoding]::ASCII.GetString($header, 124, 12).Trim([char]0, ' ')
  if ($sizeText -notmatch '^[0-7]+$') { return $null }
  $size = [Convert]::ToInt64($sizeText, 8)
  $type = [char]$header[156]
  if ($type -ne '0' -and $type -ne [char]0) { return @{ Name = $name; Type = $type; Data = $null } }
  if ($size -gt $MaxBytes) { return @{ Name = $name; Type = 'big'; Data = $null } }
  $data = New-Object byte[] $size
  $read = 0
  while ($read -lt $size) {
    $n = $Stream.Read($data, $read, $size - $read)
    if ($n -le 0) { return $null }
    $read += $n
  }
  $pad = (512 - ($size % 512)) % 512
  if ($pad) { [void]$Stream.Read((New-Object byte[] $pad), 0, $pad) }
  return @{ Name = $name; Type = 'file'; Data = $data }
}

# ---------------------------------------------------------------- main

if (-not (Test-Path -LiteralPath $SystemReport -PathType Leaf)) { Stop-WithMessage "No system report at $SystemReport." }
if ((Get-Item -LiteralPath $SystemReport).Length -gt 1MB) { Stop-WithMessage 'The system report is too large.' }
$report = Get-Content -LiteralPath $SystemReport -Raw -Encoding UTF8 | ConvertFrom-Json
if ($report.report -ne 'prashikshan-system-report/1') { Stop-WithMessage 'That file is not a Prashikshan OS system report.' }
$edition = [string]$report.edition
if ($edition -notin @('standalone', 'full')) { Stop-WithMessage 'The report names no edition.' }
if ($ClientKit -and $edition -ne 'full') { Stop-WithMessage 'The client kit is for the full edition only.' }
$keys = @($report.release_keys | Where-Object { $_ -and $_.pem })
Write-Host "Server: Prashikshan OS $($report.version), $edition edition$(if ($ClientKit) { ", client kit $($report.client_kit_version)" })"

$tempFile = $null
try {
  if ($BundlePath) {
    if (-not (Test-Path -LiteralPath $BundlePath -PathType Leaf)) { Stop-WithMessage "No bundle at $BundlePath." }
    $bundle = (Resolve-Path -LiteralPath $BundlePath).Path
    $name = Split-Path -Leaf $bundle
    $sidecar = "$bundle.sha256"
    $expected = $null
    if (Test-Path -LiteralPath $sidecar -PathType Leaf) {
      $expected = ((Get-Content -LiteralPath $sidecar -TotalCount 1) -split '\s+')[0].ToLowerInvariant()
    }
  } else {
    if (-not $BaseUrl) { $BaseUrl = [string]$report.releases_url }
    if ($BaseUrl -notmatch '^https://[^\s"<>]+$') { Stop-WithMessage 'No https releases address: give one with -BaseUrl.' }
    $BaseUrl = $BaseUrl.TrimEnd('/')
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $latestName = if ($ClientKit) { 'prashikshan-client-kit.latest' } else { "prashikshan-$edition.latest" }
    $latest = (Invoke-WebRequest -UseBasicParsing -Uri "$BaseUrl/$latestName").Content
    if ($latest -is [byte[]]) { $latest = [Text.Encoding]::ASCII.GetString($latest) }
    $m = [regex]::Match($latest.Trim(), '^([0-9a-fA-F]{64}) [ *]?(prashikshan-[0-9A-Za-z.+-]+\.update)$')
    if (-not $m.Success) { Stop-WithMessage "$latestName is not a checksum line." }
    $expected = $m.Groups[1].Value.ToLowerInvariant()
    $name = $m.Groups[2].Value
    $tempFile = Join-Path ([IO.Path]::GetTempPath()) ("prashikshan-" + [Guid]::NewGuid().ToString('N') + '.part')
    Write-Host "Downloading $name ..."
    Invoke-WebRequest -UseBasicParsing -Uri "$BaseUrl/$name" -OutFile $tempFile
    $bundle = $tempFile
  }

  $release = [regex]::Match($name, '^prashikshan-([0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.]+)?)-(standalone|full)\.update$')
  $kit = [regex]::Match($name, '^prashikshan-client-kit-([0-9]+\.[0-9]+\.[0-9]+)\.update$')
  if ($release.Success) {
    if ($release.Groups[3].Value -ne $edition) { Stop-WithMessage "$name is for the $($release.Groups[3].Value) edition; this server runs the $edition edition." }
  } elseif (-not $kit.Success) {
    Stop-WithMessage "$name is not an update bundle name."
  }

  $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $bundle).Hash.ToLowerInvariant()
  if ($expected) {
    if ($actual -ne $expected) { Stop-WithMessage 'The download does not match its checksum: download it again.' }
    Write-Host 'Checksum: matches.'
  } else {
    Write-Host 'Checksum: no .sha256 file beside the bundle; the signature check below still applies.'
  }

  $stream = [IO.File]::OpenRead($bundle)
  try {
    $manifest = Read-TarMember $stream $MaxManifestBytes
    if (-not $manifest -or $manifest.Name -ne 'manifest.json' -or $manifest.Type -ne 'file') { Stop-WithMessage 'The bundle has no manifest.json at its start.' }
    $sig = Read-TarMember $stream $MaxSignatureBytes
  } finally { $stream.Dispose() }
  $info = [Text.Encoding]::UTF8.GetString($manifest.Data) | ConvertFrom-Json
  if ($info.schema -ne 'prashikshan-update/2') { Stop-WithMessage 'The bundle is in a format this helper does not know.' }
  if ($info.edition -ne $edition) { Stop-WithMessage "The bundle is for the $($info.edition) edition." }
  Write-Host "Bundle: $($info.name), dated $($info.date)."

  if ($keys.Count -gt 0) {
    if (-not $sig -or $sig.Name -ne 'manifest.sig' -or $sig.Type -ne 'file') { Stop-WithMessage 'The bundle is not signed, and this server accepts signed releases.' }
    $good = $null
    foreach ($k in $keys) {
      try { if (Test-Signature $k.pem $manifest.Data $sig.Data) { $good = $k; break } } catch { Write-Verbose $_ }
    }
    if (-not $good) { Stop-WithMessage 'The signature does not match any release key in the system report: do not use this file.' }
    Write-Host "Signature: good, release key $(Get-Thumbprint (ConvertFrom-Pem $good.pem))."
  } else {
    Write-Host 'Signature: not checked; the server has no release key, so it will accept this only as a test package.' -ForegroundColor Yellow
  }
  Write-Host 'The server checks every file in the bundle again before it applies anything.'

  if ($Destination) {
    if (-not (Test-Path -LiteralPath $Destination -PathType Container)) { Stop-WithMessage "No folder at $Destination." }
    $target = Join-Path $Destination $name
    if ($bundle -ne $target) { Copy-Item -LiteralPath $bundle -Destination $target -Force }
    $copied = (Get-FileHash -Algorithm SHA256 -LiteralPath $target).Hash.ToLowerInvariant()
    if ($copied -ne $actual) { Remove-Item -LiteralPath $target -Force; Stop-WithMessage 'The copy on the destination is damaged: try another drive.' }
    [IO.File]::WriteAllText("$target.sha256", "$actual  $name`n", (New-Object Text.UTF8Encoding $false))
    Write-Host "Written: $target and $name.sha256. Upload both on the server's Updates page." -ForegroundColor Green
  } else {
    Write-Host 'Verified. Give -Destination to write it to a drive.' -ForegroundColor Green
  }
} finally {
  if ($tempFile -and (Test-Path -LiteralPath $tempFile)) { Remove-Item -LiteralPath $tempFile -Force }
}
