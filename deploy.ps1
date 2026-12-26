[CmdletBinding()]
param(
    [switch]$All,
    [switch]$IncludeAssets,
    [switch]$Restart,
    [switch]$DryRun,
    [string]$BoxHost = "root@192.168.1.169",
    [string]$RemotePath = "/usr/lib/enigma2/python/Plugins/Extensions/XStreamityPVR"
)

$ErrorActionPreference = "Stop"

$RootDir = $PSScriptRoot
if (-not $RootDir) { $RootDir = (Get-Location).Path }
$RootPrefix = $RootDir.TrimEnd('\') + '\'

$MarkerFile = Join-Path $env:LOCALAPPDATA "XStreamityPVR_last_deploy.txt"
$LastDeployUtc = [datetime]::MinValue
if (-not $All -and (Test-Path $MarkerFile)) {
    try {
        $LastDeployUtc = [datetime]::Parse((Get-Content $MarkerFile -Raw).Trim()).ToUniversalTime()
    } catch {
        $LastDeployUtc = [datetime]::MinValue
    }
}

$AllowedExts = @(".py")
if ($IncludeAssets) {
    $AllowedExts += @(".xml", ".txt", ".po", ".json", ".sh", ".cfg", ".in")
}

$ExcludeDirs = @(".git", ".vs", "__pycache__", "tmp", "tests")
$ExcludeRootFiles = @(
    "build_ipk.py",
    "deploy.ps1",
    "AiContextBuilderConfig.json",
    "ProjectContext.txt",
    "README.md",
    "LICENSE"
)

$FilesToSync = Get-ChildItem -Path $RootDir -Recurse -File | Where-Object {
    $full = $_.FullName
    $rel = $full.Substring($RootPrefix.Length)
    $parts = $rel -split '[\\/]'

    $inExcludedDir = $false
    foreach ($p in $parts[0..([Math]::Max(0, $parts.Length - 2))]) {
        if ($ExcludeDirs -contains $p) { $inExcludedDir = $true; break }
    }
    if ($inExcludedDir) { return $false }

    if ($parts.Length -eq 1 -and ($ExcludeRootFiles -contains $_.Name)) { return $false }
    if ($_.Name -like "*.bak*" -or $_.Name -like "*.pyc" -or $_.Name -like "*.ipk") { return $false }

    if ($AllowedExts -notcontains $_.Extension.ToLowerInvariant()) { return $false }

    if (-not $All -and $LastDeployUtc -gt [datetime]::MinValue) {
        return $_.LastWriteTimeUtc -gt $LastDeployUtc
    }
    return $true
} | Sort-Object FullName

if (-not $FilesToSync -or $FilesToSync.Count -eq 0) {
    Write-Host "No files modified since last deploy ($($LastDeployUtc.ToLocalTime())). Use -All to force full sync." -ForegroundColor Yellow
    exit 0
}

Write-Host "Files to sync ($($FilesToSync.Count)):" -ForegroundColor Cyan
foreach ($f in $FilesToSync) {
    $relUnix = $f.FullName.Substring($RootPrefix.Length).Replace('\', '/')
    Write-Host "  + $relUnix" -ForegroundColor Gray
}

if ($DryRun) {
    Write-Host "DryRun enabled: nothing uploaded." -ForegroundColor Yellow
    exit 0
}

Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem

$TempZip = Join-Path $env:TEMP "xspvr_sync.zip"
if (Test-Path $TempZip) { Remove-Item $TempZip -Force }

$SyncStartedUtc = [datetime]::UtcNow
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

$zipStream = [System.IO.File]::Open($TempZip, [System.IO.FileMode]::Create)
try {
    $archive = New-Object System.IO.Compression.ZipArchive($zipStream, [System.IO.Compression.ZipArchiveMode]::Create, $false)
    try {
        foreach ($f in $FilesToSync) {
            $relUnix = $f.FullName.Substring($RootPrefix.Length).Replace('\', '/')
            $entry = $archive.CreateEntry($relUnix, [System.IO.Compression.CompressionLevel]::Optimal)
            $entryStream = $entry.Open()
            try {
                $rawText = [System.IO.File]::ReadAllText($f.FullName)
                $lfText = $rawText.Replace("`r`n", "`n")
                $bytes = $Utf8NoBom.GetBytes($lfText)
                $entryStream.Write($bytes, 0, $bytes.Length)
            } finally {
                $entryStream.Dispose()
            }
        }
    } finally {
        $archive.Dispose()
    }
} finally {
    $zipStream.Dispose()
}

$zipSizeKb = [Math]::Round((Get-Item $TempZip).Length / 1024.0, 1)
Write-Host "`nUploading bundle ($zipSizeKb KB) to $BoxHost..." -ForegroundColor Cyan

& scp $TempZip "${BoxHost}:/tmp/xspvr_sync.zip"
if ($LASTEXITCODE -ne 0) {
    Remove-Item $TempZip -Force -ErrorAction SilentlyContinue
    throw "scp failed with exit code $LASTEXITCODE"
}
Remove-Item $TempZip -Force -ErrorAction SilentlyContinue

$RemoteCmd = "python3 -m zipfile -e /tmp/xspvr_sync.zip $RemotePath && rm -f /tmp/xspvr_sync.zip && python3 -m compileall -q $RemotePath"
if ($Restart) {
    $RemoteCmd += " && echo Restarting_Enigma2 && init 4 && sleep 3 && killall -9 enigma2 2>/dev/null; sleep 1 && init 3"
}

Write-Host "Extracting & compiling .pyc on receiver..." -ForegroundColor Cyan
& ssh $BoxHost $RemoteCmd
if ($LASTEXITCODE -ne 0) {
    throw "ssh remote command failed with exit code $LASTEXITCODE"
}

$SyncStartedUtc.ToString("o") | Set-Content -Path $MarkerFile -Encoding ASCII
Write-Host "Done! Synced $($FilesToSync.Count) file(s) successfully." -ForegroundColor Green