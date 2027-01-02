function Get-IllustratorEnvironmentStatus {
    <#
    .SYNOPSIS
    Read-only, non-launching preflight check of Windows COM registration,
    installed Illustrator executable version, and whether a visible Illustrator
    window is currently open. Never launches or controls Illustrator.
    #>
    $progIdPath = 'HKLM:\SOFTWARE\Classes\Illustrator.Application'
    $clsidPath = Join-Path $progIdPath 'CLSID'
    $comRegistered = Test-Path -LiteralPath $progIdPath
    $clsid = $null
    $localServerRaw = $null
    $executablePath = $null
    $executableFound = $false
    $productVersion = $null
    $versionSupported = $false

    if ($comRegistered -and (Test-Path -LiteralPath $clsidPath)) {
        try {
            $clsid = [string](Get-ItemProperty -LiteralPath $clsidPath -ErrorAction Stop).'(default)'
        } catch { $clsid = $null }
    }
    if (-not [string]::IsNullOrWhiteSpace($clsid)) {
        $serverKey = "HKLM:\SOFTWARE\Classes\CLSID\$clsid\LocalServer32"
        if (Test-Path -LiteralPath $serverKey) {
            try {
                $localServerRaw = [string](Get-ItemProperty -LiteralPath $serverKey -ErrorAction Stop).'(default)'
            } catch { $localServerRaw = $null }
        }
    }
    if (-not [string]::IsNullOrWhiteSpace($localServerRaw)) {
        $trimmed = $localServerRaw.Trim()
        if ($trimmed -match '^"([^"]+\.exe)"') {
            $executablePath = $Matches[1]
        } elseif ($trimmed -match '^(.+?\.exe)(?:\s|$)') {
            $executablePath = $Matches[1].Trim()
        }
    }
    if (-not [string]::IsNullOrWhiteSpace($executablePath) -and (Test-Path -LiteralPath $executablePath -PathType Leaf)) {
        $executableFound = $true
        try {
            $verRaw = [string](Get-Item -LiteralPath $executablePath).VersionInfo.ProductVersion
            if ($verRaw -match '(\d+\.\d+(?:\.\d+)?)') {
                $productVersion = $Matches[1]
                $versionSupported = ([version]$productVersion -ge [version]'23.0')
            }
        } catch { }
    }

    $visibleProcess = Get-Process -ErrorAction SilentlyContinue | Where-Object {
        $_.MainWindowHandle -ne 0 -and ($_.ProcessName -match 'Illustrator' -or $_.MainWindowTitle -match 'Illustrator')
    } | Select-Object -First 1

    return [ordered]@{
        com_registered = [bool]$comRegistered
        prog_id = 'Illustrator.Application'
        clsid = $clsid
        executable_found = [bool]$executableFound
        executable_path = $executablePath
        product_version = $productVersion
        minimum_supported_version = '23.0'
        version_supported = [bool]$versionSupported
        process_running = ($null -ne $visibleProcess)
        process_id = if ($null -ne $visibleProcess) { [int]$visibleProcess.Id } else { $null }
        illustrator_launched = $false
    }
}

function Connect-RunningIllustrator {
    $visible = Get-Process -ErrorAction SilentlyContinue | Where-Object {
        $_.MainWindowHandle -ne 0 -and ($_.ProcessName -match 'Illustrator' -or $_.MainWindowTitle -match 'Illustrator')
    } | Select-Object -First 1
    if ($null -eq $visible) {
        throw 'AI_NOT_RUNNING|Open Illustrator and the target document yourself; this Skill never starts or controls the Illustrator window.'
    }

    # The unversioned ProgID resolves to the currently registered Illustrator
    # and attaches to the process already verified above instead of requiring
    # a hard-coded yearly COM registration such as Application.30.
    $illustrator = New-Object -ComObject 'Illustrator.Application'
    # Minimum supported release: CC 2019 (23.x). Live quality gates are verified
    # on CC 2019 (23.0.2) and Illustrator 2020 (24.2.3).
    if ([version]$illustrator.Version -lt [version]'23.0') {
        [void][Runtime.InteropServices.Marshal]::ReleaseComObject($illustrator)
        throw "Illustrator CC 2019 or newer is required; connected version is $($illustrator.Version)."
    }
    return $illustrator
}
