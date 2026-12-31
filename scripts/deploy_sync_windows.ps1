param([Parameter(Mandatory=$true)][string]$PlanPath)

$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
$plan=Get-Content -LiteralPath $PlanPath -Raw|ConvertFrom-Json
$workspace=(Resolve-Path -LiteralPath $plan.workspace).ProviderPath.TrimEnd('\')
$source=(Resolve-Path -LiteralPath $plan.source).ProviderPath.TrimEnd('\')
$backup=(Resolve-Path -LiteralPath $plan.backup).ProviderPath.TrimEnd('\')
$install=[IO.Path]::GetFullPath($plan.install)
$extension=[IO.Path]::GetFullPath($plan.extension)
if($install -ne 'C:\Users\yuges\WinGoAIResearch-release\WinGoAIResearch' -or
   $extension -ne 'C:\Users\yuges\Downloads\wingo-ai-research-chrome-extension' -or
   $plan.version -notin @('0.7.1','0.7.2','0.7.3')){throw 'Unexpected deployment targets or version'}

function Assert-Child([string]$Path,[string]$Parent){
    $prefix=[IO.Path]::GetFullPath($Parent).TrimEnd('\')+'\'
    $full=[IO.Path]::GetFullPath($Path).TrimEnd('\')
    if(-not $full.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase)){throw "Target outside intended directory: $full"}
    if(Test-Path -LiteralPath $full){
        $resolved=(Resolve-Path -LiteralPath $full).ProviderPath.TrimEnd('\')
        if(-not $resolved.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase)){throw "Resolved target outside intended directory: $resolved"}
        # OneDrive files also use reparse attributes; reject actual path redirections.
        if((Get-Item -LiteralPath $full -Force).LinkType -in @('SymbolicLink','Junction')){throw "Refusing linked target: $full"}
    }
}
function Verify-Package([string]$Root){
    foreach($file in $plan.files){
        $target=Join-Path $Root $file.path
        Assert-Child $target $Root
        if(-not (Test-Path -LiteralPath $target -PathType Leaf)){throw "Missing packaged file: $target"}
        if((Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash -ne $file.sha256){throw "Packaged file differs: $target"}
    }
}
Assert-Child $source $workspace
Assert-Child $backup (Join-Path $workspace 'local-simulation')
$receiptPath=Join-Path $workspace 'local-simulation/deployment-receipt.json'
if($plan.PSObject.Properties.Name -contains 'receipt_path'){$receiptPath=[IO.Path]::GetFullPath($plan.receipt_path)}
Assert-Child $receiptPath $workspace
foreach($required in @('application','production-data','extension','baseline.json','app-config-quiescent.reg','extension-logical-state.json','extension-layout.json')){
    if(-not(Test-Path -LiteralPath (Join-Path $backup $required))){throw "Required backup missing: $required"}
}
if(Get-Process -Name WinGoAIResearch -ErrorAction SilentlyContinue){throw 'The running app must finish saving and exit before replacement'}
$releaseRoot=Split-Path -Parent $install
$suffix=[Guid]::NewGuid().ToString('N')
$stage=Join-Path $releaseRoot "WinGoAIResearch.stage-$suffix"
$previous=Join-Path $releaseRoot "WinGoAIResearch.before-sync-$suffix"
$failed=Join-Path $releaseRoot "WinGoAIResearch.failed-sync-$suffix"
foreach($path in @($install,$stage,$previous,$failed)){Assert-Child $path $releaseRoot}
Copy-Item -LiteralPath $source -Destination $stage -Recurse
Verify-Package $stage
if(Get-Process -Name WinGoAIResearch -ErrorAction SilentlyContinue){throw 'WinGo started during staging; stop it before the atomic directory swap'}
$extensionFiles=@(Get-ChildItem -LiteralPath (Join-Path $workspace 'chrome_extension') -File)
$swapped=$false
try{
    [IO.Directory]::Move($install,$previous)
    [IO.Directory]::Move($stage,$install)
    $swapped=$true
    Verify-Package $install
    foreach($file in $extensionFiles){
        $target=Join-Path $extension $file.Name
        Assert-Child $target $extension
        Copy-Item -LiteralPath $file.FullName -Destination $target -Force
        if((Get-FileHash -LiteralPath $target).Hash -ne (Get-FileHash -LiteralPath $file.FullName).Hash){throw "Extension copy differs: $($file.Name)"}
    }
}catch{
    if($swapped -and (Test-Path -LiteralPath $install)){[IO.Directory]::Move($install,$failed)}
    if((Test-Path -LiteralPath $previous) -and -not(Test-Path -LiteralPath $install)){[IO.Directory]::Move($previous,$install)}
    foreach($file in (Get-ChildItem -LiteralPath (Join-Path $backup 'extension') -File)){
        Copy-Item -LiteralPath $file.FullName -Destination (Join-Path $extension $file.Name) -Force
    }
    throw
}
$receipt=[ordered]@{
    deployed_at=[DateTime]::UtcNow.ToString('o')
    version=$plan.version
    installed=$install
    previous_application=$previous
    backup=$backup
    extension_directory=$extension
    extension_id=$plan.extension_id
    verified_package_files=@($plan.files).Count
    frozen_modules_verified=$plan.frozen_modules_verified
    executable_sha256=(Get-FileHash -LiteralPath (Join-Path $install 'WinGoAIResearch.exe')).Hash
    extension_reload_required=$true
    production_data_modified=$false
}
$receipt|ConvertTo-Json -Depth 5|Set-Content -LiteralPath $receiptPath -Encoding UTF8
$receipt|ConvertTo-Json -Depth 5
