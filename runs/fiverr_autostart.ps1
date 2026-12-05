param(
    [string]$PythonPath = 'D:/coding-agents/tools/python311/python.exe',
    [string]$Directory = (Join-Path (Split-Path -Parent $PSScriptRoot) 'data/fiverr/catalogue'),
    [ValidateRange(1, 64)][int]$Workers = 8,
    [ValidateRange(1, 256)][int]$MediaWorkers = 4,
    [ValidateRange(1, 2147483647)][int]$BatchRequests = 32,
    [ValidateScript({ $_ -ge 0 -and -not [double]::IsNaN($_) -and -not [double]::IsInfinity($_) })][double]$Pause = 0.5,
    [string[]]$Category,
    [switch]$Start,
    [switch]$Remove
)
$ErrorActionPreference = 'Stop'
$taskName = 'Earnings Fiverr Catalogue'
$projectRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$runner = Join-Path (Split-Path -Parent $PSScriptRoot) 'run.py'
$collection = (Resolve-Path -LiteralPath $Directory).Path
$rootPrefix = $projectRoot.TrimEnd('\', '/') + [IO.Path]::DirectorySeparatorChar
if (-not $collection.StartsWith($rootPrefix, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Collection must be inside the earnings project.'
}
# The production collection keeps its results in the earnings root (see catalogue.py).
$earningsRoot = Split-Path -Parent $projectRoot
$production = Join-Path (Split-Path -Parent $PSScriptRoot) 'data/fiverr/catalogue'
$observations = Join-Path $collection 'observations.sqlite'
if ((Test-Path -LiteralPath $production) -and $collection -eq (Resolve-Path -LiteralPath $production).Path) {
    $observations = Join-Path $earningsRoot 'fiverr-catalogue.sqlite'
}
foreach ($path in @((Join-Path $collection 'collection.json'), (Join-Path $collection 'queue.sqlite'), $observations)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw 'An existing collection with its original databases is required.'
    }
}
$python = (Resolve-Path -LiteralPath $PythonPath).Path
$windowless = Join-Path (Split-Path -Parent $python) 'pythonw.exe'
if (-not (Test-Path -LiteralPath $windowless -PathType Leaf)) {
    throw 'pythonw.exe not found beside PythonPath.'
}
$categoryArguments = ''
if ($Category.Count -gt 0) {
    $scopeValidator = @'
import base64, json, runpy, subprocess, sys
runpy.run_path(sys.argv[1], run_name='fiverr_scope_validation')
from fl_curiosity.fiverr.internals.scope import validate_categories
try:
    categories = validate_categories(json.loads(base64.b64decode(sys.argv[2]).decode('utf-8')))
except ValueError:
    raise SystemExit('Invalid Fiverr category sources.')
arguments = subprocess.list2cmdline([part for url in categories for part in ('--category', url)])
print(json.dumps({'categories': categories, 'arguments': arguments}))
'@
    $scopeInput = ConvertTo-Json -InputObject @($Category) -Compress
    $encodedScope = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($scopeInput))
    $scopeJson = & $python -X utf8 -B -c $scopeValidator $runner $encodedScope
    if ($LASTEXITCODE -ne 0) { throw 'Invalid Fiverr category sources.' }
    $scope = ConvertFrom-Json -InputObject ($scopeJson -join "`n")
    $Category = @($scope.categories)
    $categoryArguments = $scope.arguments
}
$baseArguments = '-X utf8 -B "' + $runner + '" --module fl_curiosity.runs.fiverr_collect --directory "' + $collection + '"'
# A task installed before the move to runs/ started the same supervisor under its old module name.
$previousArguments = $baseArguments.Replace('fl_curiosity.runs.fiverr_collect', 'fl_curiosity.fiverr.service')
$pauseArgument = $Pause.ToString('R', [Globalization.CultureInfo]::InvariantCulture)
$arguments = $baseArguments + ' --workers ' + $Workers + ' --media-workers ' + $MediaWorkers + ' --batch-requests ' + $BatchRequests + ' --pause ' + $pauseArgument + ' --solve-challenges'
if ($categoryArguments) { $arguments += ' ' + $categoryArguments }
$existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($existing) {
    $actions = @($existing.Actions)
    if ($actions.Count -ne 1 -or $actions[0].Execute -ne $windowless -or
        $actions[0].WorkingDirectory -ne $projectRoot -or
        -not ($actions[0].Arguments.StartsWith($baseArguments + ' ') -or $actions[0].Arguments.StartsWith($previousArguments + ' '))) {
        throw 'A different task uses this name; refusing to overwrite it.'
    }
}
if ($Remove) {
    if ($existing) { Unregister-ScheduledTask -TaskName $taskName -Confirm:$false }
    Write-Output 'Fiverr autostart removed; running collection is not stopped.'
    exit
}
$account = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute $windowless -Argument $arguments -WorkingDirectory $projectRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $account
$principal = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$settings.Priority = 6
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description 'Fiverr: resume the original CAPTCHA-only collection after logon; preserve STOP and unknown paid outcomes.' -Force | Out-Null
if ($Start) { Start-ScheduledTask -TaskName $taskName }
Get-ScheduledTask -TaskName $taskName | Select-Object TaskName, State
