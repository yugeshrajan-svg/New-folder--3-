param([Parameter(Mandatory=$true)][string]$ReceiptPath)

$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
$receipt=Get-Content -LiteralPath $ReceiptPath -Raw|ConvertFrom-Json
$install=[IO.Path]::GetFullPath($receipt.installed)
$extension=[IO.Path]::GetFullPath($receipt.extension_directory)
$backup=(Resolve-Path -LiteralPath $receipt.backup).ProviderPath
if($install -ne 'C:\Users\yuges\WinGoAIResearch-release\WinGoAIResearch' -or
   $extension -ne 'C:\Users\yuges\Downloads\wingo-ai-research-chrome-extension'){
    throw 'Unexpected rollback destination'
}
function Assert-Child([string]$Path,[string]$Parent){
    $prefix=[IO.Path]::GetFullPath($Parent).TrimEnd('\')+'\'
    $full=[IO.Path]::GetFullPath($Path).TrimEnd('\')
    if(-not $full.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase)){throw "Rollback path outside intended parent: $full"}
    if(Test-Path -LiteralPath $full){
        $resolved=(Resolve-Path -LiteralPath $full).ProviderPath.TrimEnd('\')
        if(-not $resolved.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase)){throw 'Resolved rollback path outside intended parent'}
        if((Get-Item -LiteralPath $full -Force).LinkType -in @('SymbolicLink','Junction')){throw 'Refusing redirected rollback path'}
    }
}
# The backup and receipt remain in the explicit workspace named by the backup's location.
$backupParent=Split-Path -Parent $backup
if((Split-Path -Leaf $backupParent) -ne 'local-simulation'){throw 'Unexpected backup location'}
$source=Join-Path $backup 'application'
$inventory=Get-Content -LiteralPath (Join-Path $backup 'inventory.json') -Raw|ConvertFrom-Json
if(-not(Test-Path -LiteralPath (Join-Path $source 'WinGoAIResearch.exe'))){throw 'Application backup missing'}
$releaseRoot=Split-Path -Parent $install
$suffix=[Guid]::NewGuid().ToString('N')
$stage=Join-Path $releaseRoot "WinGoAIResearch.rollback-stage-$suffix"
$retained=Join-Path $releaseRoot "WinGoAIResearch.after-sync-$suffix"
foreach($path in @($install,$stage,$retained)){Assert-Child $path $releaseRoot}
Copy-Item -LiteralPath $source -Destination $stage -Recurse
foreach($file in $inventory.files){
    if($file.path -like 'application\*'){
        $relative=$file.path.Substring('application\'.Length)
        $target=Join-Path $stage $relative
        Assert-Child $target $stage
        if((Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash -ne $file.sha256){throw "Rollback application hash mismatch: $relative"}
    }
}
foreach($process in @(Get-Process -Name WinGoAIResearch -ErrorAction SilentlyContinue)){
    if($process.Path -ne (Join-Path $install 'WinGoAIResearch.exe')){throw 'A different WinGo workspace is running; close it before rollback'}
    if(-not $process.CloseMainWindow() -or -not $process.WaitForExit(30000)){
        throw 'WinGo is still saving; rollback stopped without replacing the installation'
    }
}
[IO.Directory]::Move($install,$retained)
try{[IO.Directory]::Move($stage,$install)}
catch{[IO.Directory]::Move($retained,$install);throw}
foreach($file in (Get-ChildItem -LiteralPath (Join-Path $backup 'extension') -File)){
    $target=Join-Path $extension $file.Name
    Assert-Child $target $extension
    Copy-Item -LiteralPath $file.FullName -Destination $target -Force
    if((Get-FileHash -LiteralPath $target).Hash -ne (Get-FileHash -LiteralPath $file.FullName).Hash){throw 'Extension rollback file mismatch'}
}
Write-Output "Previous application and extension files restored. Updated application retained at $retained"
Write-Output 'Production databases, records, models, features, registry preferences, and Chrome storage were not restored or deleted.'
Write-Output 'Reload the same Chrome extension, reopen WinGo, and pair through its normal controls.'
