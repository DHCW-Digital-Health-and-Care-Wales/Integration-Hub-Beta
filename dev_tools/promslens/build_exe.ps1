<#
.SYNOPSIS
    Builds a standalone Windows executable (dist\PromsLens.exe) using PyInstaller.
.DESCRIPTION
    Packages PromsLens together with xml_fhir_proms_transformer so testers can
    run the GUI (including offline Round-Trip Verify) without installing Python or uv.
#>
$ErrorActionPreference = "Stop"

Set-Location $PSScriptRoot

Write-Host "Syncing dependencies including PyInstaller..." -ForegroundColor Cyan
uv sync --group bundle

Write-Host "Building dist\PromsLens.exe..." -ForegroundColor Cyan
uv run pyinstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --name "PromsLens" `
    --paths "..\..\transformers\xml_fhir_proms_transformer" `
    --collect-submodules "xml_fhir_proms_transformer" `
    --collect-submodules "fhir.resources.R4B" `
    --collect-submodules "fhir_core" `
    --collect-all "hl7apy" `
    app.py

Write-Host "Build complete: $PSScriptRoot\dist\PromsLens.exe" -ForegroundColor Green
