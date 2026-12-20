param(
    [Parameter(Mandatory = $true)]
    [string]$PlanPath
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$plan = Get-Content -LiteralPath $PlanPath -Raw | ConvertFrom-Json
$workspace = (Resolve-Path -LiteralPath $plan.workspace).ProviderPath.TrimEnd('\')
$source = (Resolve-Path -LiteralPath $plan.source).ProviderPath
$install = [IO.Path]::GetFullPath($plan.install)
$releaseRoot = Split-Path -Parent $install
$archive = [IO.Path]::GetFullPath($plan.archive)
$preparedArchive = Join-Path $workspace 'build\WinGoAIResearch-release-latest.zip'
$python = Join-Path $workspace '.venv\Scripts\python.exe'
$receiptPath = Join-Path $workspace 'build\wingo-install-receipt.json'
$id = [Guid]::NewGuid().ToString('N')
$stage = Join-Path $releaseRoot "WinGoAIResearch.update-$id"
$previous = Join-Path $releaseRoot "WinGoAIResearch.previous-$id"

function Assert-ChildPath([string]$Path, [string]$Parent) {
    $full = [IO.Path]::GetFullPath($Path).TrimEnd('\')
    $prefix = [IO.Path]::GetFullPath($Parent).TrimEnd('\') + '\'
    if (-not $full.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Path is outside its approved directory: $full"
    }
    if (Test-Path -LiteralPath $full) {
        $resolved = (Resolve-Path -LiteralPath $full).ProviderPath.TrimEnd('\')
        if (-not $resolved.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
            throw "Resolved path is outside its approved directory: $resolved"
        }
        $item = Get-Item -LiteralPath $full -Force
        if ($item.LinkType -in @('SymbolicLink', 'Junction')) {
            throw "Refusing to replace a linked directory: $full"
        }
    }
}

function Assert-NoDatabase([string]$Path) {
    if (Test-Path -LiteralPath $Path -PathType Container) {
        $data = @(Get-ChildItem -LiteralPath $Path -Recurse -File -Force |
            Where-Object { $_.Name -match '\.(sqlite3?|db)(-wal|-shm)?$|\.pairing$' })
        if ($data.Count) {
            throw "Saved data found in an application folder; retaining it: $Path"
        }
    }
}

function Assert-Package([string]$Path) {
    foreach ($file in $plan.files) {
        $target = Join-Path $Path $file.path
        Assert-ChildPath $target $Path
        if (-not (Test-Path -LiteralPath $target -PathType Leaf)) {
            throw "Missing package file: $target"
        }
        if ((Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash -ne $file.sha256) {
            throw "Package file differs from the verified build: $target"
        }
    }
}

function Data-Fingerprints {
    $dataRoot = 'C:\Users\yuges\AppData\Local\WinGo AI Research'
    $values = @{}
    if (Test-Path -LiteralPath $dataRoot) {
        foreach ($file in (Get-ChildItem -LiteralPath $dataRoot -Recurse -File -Force |
            Where-Object { $_.Name -match '\.(sqlite3?|db)(-wal|-shm)?$' })) {
            $values[$file.FullName] = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash
        }
    }
    return $values
}

# Fixed installation roots and an explicit allowlist keep recursive cleanup scoped.
if ($install -ne 'C:\Users\yuges\WinGoAIResearch-release\WinGoAIResearch' -or
    $archive -ne 'C:\Users\yuges\WinGoAIResearch-release.zip') {
    throw 'The deployment plan names an unexpected installation.'
}
Assert-ChildPath $source $workspace
Assert-ChildPath $install $releaseRoot
Assert-ChildPath $stage $releaseRoot
Assert-ChildPath $previous $releaseRoot
$allowedOldPaths = @(
    'dist\estimates\WinGoAIResearch',
    'dist\estimates\WinGoAIResearch-AutoEstimates',
    'dist\estimates\WinGoAIResearch-AutoEstimates.zip',
    'build\release\WinGoAIResearch'
) | ForEach-Object { [IO.Path]::GetFullPath((Join-Path $workspace $_)) }
foreach ($old in $plan.remove_obsolete) {
    if ($old -notin $allowedOldPaths) { throw "Unapproved cleanup target: $old" }
    Assert-ChildPath $old $workspace
    Assert-NoDatabase $old
}
if (-not (Test-Path -LiteralPath $preparedArchive -PathType Leaf)) {
    throw 'Prepare and verify the updated release ZIP before installation.'
}
Assert-NoDatabase $install
if (Test-Path -LiteralPath $install) {
    $extra = @(Get-ChildItem -LiteralPath $install -Force |
        Where-Object { $_.Name -notin @('WinGoAIResearch.exe', '_internal') })
    if ($extra.Count) { throw 'The old install contains additional files; retain them before updating.' }
}

foreach ($process in @(Get-Process -Name WinGoAIResearch -ErrorAction SilentlyContinue)) {
    if (-not $process.CloseMainWindow()) { throw 'Close the running WinGo app before reinstalling.' }
    if (-not $process.WaitForExit(30000)) { throw 'WinGo is still saving or running; installation stopped.' }
}
$before = Data-Fingerprints
Write-Output 'Copying and verifying the updated Windows application...'
Copy-Item -LiteralPath $source -Destination $stage -Recurse
Assert-Package $stage
$swapped = $false
$verified = $false
try {
    if (Test-Path -LiteralPath $install) {
        Assert-ChildPath $install $releaseRoot
        Assert-ChildPath $previous $releaseRoot
        Move-Item -LiteralPath $install -Destination $previous
    }
    Assert-ChildPath $stage $releaseRoot
    Assert-ChildPath $install $releaseRoot
    Move-Item -LiteralPath $stage -Destination $install
    $swapped = $true
    $executable = Join-Path $install 'WinGoAIResearch.exe'
    & $python (Join-Path $workspace 'scripts\check_frozen.py') $executable
    if ($LASTEXITCODE -ne 0) { throw 'The installed application failed its packaged checks.' }
    Assert-Package $install
    $after = Data-Fingerprints
    if ($after.Count -ne $before.Count) { throw 'Saved database files changed during installation.' }
    foreach ($key in $before.Keys) {
        if (-not $after.ContainsKey($key) -or $after[$key] -ne $before[$key]) {
            throw "Saved database changed during installation: $key"
        }
    }
    $verified = $true
} catch {
    if ($swapped -and (Test-Path -LiteralPath $install)) {
        Assert-ChildPath $install $releaseRoot
        Remove-Item -LiteralPath $install -Recurse -Force
    }
    if (Test-Path -LiteralPath $previous) {
        Assert-ChildPath $previous $releaseRoot
        Assert-ChildPath $install $releaseRoot
        Move-Item -LiteralPath $previous -Destination $install
    }
    throw
}

if (-not $verified) { throw 'Installation must pass verification before cleanup.' }
$shell = New-Object -ComObject WScript.Shell
$shortcutRoots = @(
    'C:\Users\yuges\OneDrive\Desktop',
    'C:\Users\yuges\AppData\Roaming\Microsoft\Windows\Start Menu',
    'C:\Users\yuges\AppData\Roaming\Microsoft\Internet Explorer\Quick Launch',
    'C:\Users\Public\Desktop',
    'C:\ProgramData\Microsoft\Windows\Start Menu'
)
$shortcuts = @($plan.shortcuts)
foreach ($root in $shortcutRoots) {
    if (Test-Path -LiteralPath $root) {
        foreach ($file in (Get-ChildItem -LiteralPath $root -Filter '*.lnk' -Recurse -Force)) {
            $link = $shell.CreateShortcut($file.FullName)
            if ($file.Name -match 'WinGo' -or $link.TargetPath -match 'WinGoAIResearch') {
                $shortcuts += $file.FullName
            }
        }
    }
}
foreach ($path in ($shortcuts | Select-Object -Unique)) {
    $link = $shell.CreateShortcut($path)
    $link.TargetPath = $executable
    $link.WorkingDirectory = $install
    $link.IconLocation = "$executable,0"
    $link.Description = 'WinGo AI Research - updated floating dashboard'
    $link.Save()
}
Copy-Item -LiteralPath $preparedArchive -Destination $archive -Force
if ((Get-FileHash -LiteralPath $archive).Hash -ne (Get-FileHash -LiteralPath $preparedArchive).Hash) {
    throw 'The updated release archive did not copy correctly; retaining old folders.'
}

$removed = @()
if (Test-Path -LiteralPath $previous) {
    Assert-ChildPath $previous $releaseRoot
    Assert-NoDatabase $previous
    Remove-Item -LiteralPath $previous -Recurse -Force
    $removed += $previous
}
foreach ($old in $plan.remove_obsolete) {
    if (Test-Path -LiteralPath $old) {
        Assert-ChildPath $old $workspace
        Assert-NoDatabase $old
        Remove-Item -LiteralPath $old -Recurse -Force
        $removed += $old
    }
}
$receipt = [ordered]@{
    installed_at = [DateTime]::UtcNow.ToString('o')
    executable = $executable
    executable_sha256 = (Get-FileHash -LiteralPath $executable).Hash
    package_files_verified = @($plan.files).Count
    saved_database_files_unchanged = $before.Count
    shortcuts = @($shortcuts | Select-Object -Unique)
    release_archive = $archive
    obsolete_packages_removed = $removed
    packaged_checks = 'passed'
}
$receipt | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $receiptPath -Encoding UTF8
$receipt | ConvertTo-Json -Depth 5
