# Resolve a Python 3 interpreter that has Pillow and fontTools.
# Order: $env:CELL_LCT_PYTHON -> active $env:VIRTUAL_ENV -> verified py launcher -> python on PATH.
# Dot-source this file; it defines a `py` function that shadows a missing py.exe
# and drops the launcher-only `-3` flag when forwarding to python.exe.

function Test-CellLctPythonCandidate([string]$candidate, [switch]$IsLauncher) {
    if (-not $candidate -or -not (Test-Path -LiteralPath $candidate)) { return $false }
    if ($IsLauncher) {
        & $candidate -3 -c "import PIL, fontTools" 2>$null
    } else {
        & $candidate -c "import PIL, fontTools" 2>$null
    }
    return ($LASTEXITCODE -eq 0)
}

function Get-CellLctPython {
    if ($script:CellLctPython) { return $script:CellLctPython }
    # An explicit override wins over auto-discovery; reject it loudly if unusable.
    if ($env:CELL_LCT_PYTHON) {
        if (-not (Test-CellLctPythonCandidate $env:CELL_LCT_PYTHON)) {
            throw "PYTHON_OVERRIDE_UNUSABLE|CELL_LCT_PYTHON=$($env:CELL_LCT_PYTHON) is missing or lacks Pillow/fontTools."
        }
        $script:CellLctPython = $env:CELL_LCT_PYTHON; $script:CellLctIsLauncher = $false; return $script:CellLctPython
    }
    # Active virtual environment (portable across hosts with pinned skill runtimes).
    if ($env:VIRTUAL_ENV) {
        $venvPython = Join-Path $env:VIRTUAL_ENV 'Scripts\python.exe'
        if (Test-CellLctPythonCandidate $venvPython) {
            $script:CellLctPython = $venvPython; $script:CellLctIsLauncher = $false; return $venvPython
        }
    }
    $launcher = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($launcher -and (Test-CellLctPythonCandidate $launcher.Source -IsLauncher)) {
        $script:CellLctPython = $launcher.Source; $script:CellLctIsLauncher = $true; return $script:CellLctPython
    }
    $onPath = Get-Command python.exe -CommandType Application -All -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -notmatch '\\WindowsApps\\' } | ForEach-Object { $_.Source }
    foreach ($candidate in $onPath) {
        if (Test-CellLctPythonCandidate $candidate) {
            $script:CellLctPython = $candidate; $script:CellLctIsLauncher = $false; return $candidate
        }
    }
    throw 'PYTHON_NOT_FOUND|Install Python 3 with Pillow and fontTools, or set CELL_LCT_PYTHON.'
}

function Get-CellLctPythonArguments {
    param([object[]]$Arguments)
    $null = Get-CellLctPython
    if (-not $script:CellLctIsLauncher -and $Arguments.Count -gt 0 -and "$($Arguments[0])" -eq '-3') {
        if ($Arguments.Count -eq 1) { return @() }
        return $Arguments[1..($Arguments.Count - 1)]
    }
    return $Arguments
}

function py {
    $exe = Get-CellLctPython
    $forward = Get-CellLctPythonArguments $args
    & $exe @forward
}
