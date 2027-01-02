#requires -Version 5.1
<#
.SYNOPSIS
Read-only preflight check for medfig-illustrator runtime readiness (Python +
required packages + Windows COM registration + installed Illustrator version +
whether a visible Illustrator window is open). Never launches Illustrator.
#>
[CmdletBinding()]
param(
    [switch]$RequireRunning,
    [string]$OutputReport
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'resolve_python.ps1')
. (Join-Path $PSScriptRoot 'illustrator_com.ps1')

$issues = [Collections.Generic.List[string]]::new()
$pythonExe = $null
$pythonPackages = [ordered]@{}

try {
    $pythonExe = Get-CellLctPython
    $probeArgs = Get-CellLctPythonArguments @(
        '-3', '-X', 'utf8', '-c',
        "import importlib.util, json; mods=['PIL','fontTools','numpy','scipy','yaml']; print(json.dumps({m: bool(importlib.util.find_spec(m)) for m in mods}))"
    )
    $rawProbe = & $pythonExe @probeArgs
    if ($LASTEXITCODE -ne 0) {
        $issues.Add('PYTHON_PROBE_FAILED')
    } else {
        $parsed = ($rawProbe | Select-Object -Last 1) | ConvertFrom-Json
        foreach ($prop in $parsed.PSObject.Properties) {
            $pythonPackages[$prop.Name] = [bool]$prop.Value
        }
        foreach ($req in @('PIL', 'fontTools', 'numpy', 'scipy')) {
            if (-not $pythonPackages[$req]) {
                $issues.Add("PYTHON_MISSING_PACKAGE:$req")
            }
        }
    }
} catch {
    $issues.Add("PYTHON_UNAVAILABLE:$($_.Exception.Message)")
}

$aiStatus = Get-IllustratorEnvironmentStatus
if (-not $aiStatus.com_registered) { $issues.Add('COM_PROGID_NOT_REGISTERED') }
if ($aiStatus.com_registered -and -not $aiStatus.executable_found) { $issues.Add('ILLUSTRATOR_EXECUTABLE_MISSING') }
if ($aiStatus.executable_found -and -not $aiStatus.version_supported) {
    $issues.Add("ILLUSTRATOR_VERSION_UNSUPPORTED:$($aiStatus.product_version)")
}
if ($RequireRunning -and -not $aiStatus.process_running) {
    $issues.Add('AI_NOT_RUNNING')
}

$status = if ($issues.Count -eq 0) { 'PASS' } else { 'FAIL' }
$report = [ordered]@{
    schema_version = '1.0'
    status = $status
    python = [ordered]@{
        executable = $pythonExe
        override_set = (-not [string]::IsNullOrWhiteSpace($env:CELL_LCT_PYTHON))
        packages = $pythonPackages
    }
    illustrator = $aiStatus
    require_running = [bool]$RequireRunning
    issues = @($issues)
}

if (-not [string]::IsNullOrWhiteSpace($OutputReport)) {
    $outPath = [IO.Path]::GetFullPath($OutputReport)
    $outDir = Split-Path -Parent $outPath
    if ($outDir) { New-Item -ItemType Directory -Force -Path $outDir | Out-Null }
    $report | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $outPath -Encoding UTF8
}

$json = $report | ConvertTo-Json -Depth 8 -Compress
Write-Output ("ENV_PREFLIGHT|status={0}|version={1}|running={2}|com={3}|issues={4}" -f `
    $status, ($aiStatus.product_version -as [string]), $aiStatus.process_running, $aiStatus.com_registered, ($issues -join ','))
Write-Output $json
if ($status -ne 'PASS') { exit 2 }
exit 0
