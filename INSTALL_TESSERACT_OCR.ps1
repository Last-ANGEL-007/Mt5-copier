#requires -Version 5.1
# Run this script once from Windows PowerShell as Administrator.
# This file is ASCII-only so Windows PowerShell 5.1 cannot misread its encoding.

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Test-IsAdministrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Find-Tesseract {
    $userPath = [Environment]::GetEnvironmentVariable('TESSERACT_PATH', 'User')
    $machinePath = [Environment]::GetEnvironmentVariable('TESSERACT_PATH', 'Machine')

    $candidates = @(
        $env:TESSERACT_PATH,
        $userPath,
        $machinePath,
        'C:\Program Files\Tesseract-OCR\tesseract.exe',
        'C:\Program Files (x86)\Tesseract-OCR\tesseract.exe',
        "$env:LOCALAPPDATA\Programs\Tesseract-OCR\tesseract.exe"
    )

    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Leaf)) {
            return (Resolve-Path -LiteralPath $candidate).Path
        }
    }

    $command = Get-Command tesseract.exe -ErrorAction SilentlyContinue
    if ($command) {
        return $command.Source
    }

    return $null
}

if (-not (Test-IsAdministrator)) {
    throw 'Run Windows PowerShell as Administrator, then run this script again.'
}

$exe = Find-Tesseract

if (-not $exe) {
    $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
    if (-not $winget) {
        throw 'winget.exe was not found. Install App Installer from Microsoft Store, or install Tesseract OCR manually.'
    }

    $packageIds = @(
        'UB-Mannheim.TesseractOCR',
        'tesseract-ocr.tesseract'
    )

    foreach ($packageId in $packageIds) {
        Write-Host "Installing Tesseract OCR package: $packageId"
        & $winget.Source install --id $packageId --exact --silent --accept-package-agreements --accept-source-agreements
        $exitCode = $LASTEXITCODE
        Start-Sleep -Seconds 2

        $exe = Find-Tesseract
        if ($exe) {
            break
        }

        Write-Warning "Package $packageId did not produce tesseract.exe in a known location. winget exit code: $exitCode"
    }
}

if (-not $exe) {
    throw 'Tesseract installation finished, but tesseract.exe was not found in a known location.'
}

$installDir = Split-Path -Path $exe -Parent
$tessdata = Join-Path -Path $installDir -ChildPath 'tessdata'
New-Item -ItemType Directory -Path $tessdata -Force | Out-Null

$arabicData = Join-Path -Path $tessdata -ChildPath 'ara.traineddata'
if (-not (Test-Path -LiteralPath $arabicData -PathType Leaf)) {
    Write-Host 'Downloading Arabic OCR language data...'
    $arabicUrl = 'https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main/ara.traineddata'
    Invoke-WebRequest -UseBasicParsing -Uri $arabicUrl -OutFile $arabicData
}

if (-not (Test-Path -LiteralPath $arabicData -PathType Leaf)) {
    throw 'Arabic language data download failed: ara.traineddata is missing.'
}

if ((Get-Item -LiteralPath $arabicData).Length -lt 100000) {
    throw 'Arabic language data looks incomplete. Delete ara.traineddata and run this script again.'
}

[Environment]::SetEnvironmentVariable('TESSERACT_PATH', $exe, 'Machine')
[Environment]::SetEnvironmentVariable('TESSDATA_PREFIX', $tessdata, 'Machine')
$env:TESSERACT_PATH = $exe
$env:TESSDATA_PREFIX = $tessdata

$machinePathValue = [Environment]::GetEnvironmentVariable('Path', 'Machine')
$pathParts = @($machinePathValue -split ';' | Where-Object { $_ })
if ($pathParts -notcontains $installDir) {
    $newMachinePath = (($pathParts + $installDir) -join ';')
    [Environment]::SetEnvironmentVariable('Path', $newMachinePath, 'Machine')
}

Write-Host ''
Write-Host "Tesseract executable: $exe"
Write-Host "Tessdata directory:   $tessdata"
Write-Host ''
& $exe --version
Write-Host ''
Write-Host 'Installed OCR languages:'
$languages = @(& $exe --list-langs 2>&1)
$languages | ForEach-Object { Write-Host $_ }

if (-not ($languages -match '^\s*ara\s*$')) {
    throw 'Tesseract is installed, but Arabic language ara is not available.'
}

Write-Host ''
Write-Host 'SUCCESS: Tesseract OCR and Arabic language data are ready.'
Write-Host 'Restart MYBOT Watchdog so the bot reloads the OCR configuration.'
