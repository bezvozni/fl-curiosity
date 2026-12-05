param(
    [ValidateSet('Plan', 'Install', 'Remove')][string]$Mode = 'Plan',
    [ValidateRange(1, 256)][int]$Workers = 8,
    [switch]$SolveChallenges
)

$ErrorActionPreference = 'Stop'
$taskName = 'Earnings Freelancehunt'
$projectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../..'))
$launcher = Join-Path (Split-Path $PSScriptRoot -Parent) 'run.py'
$python = [System.IO.Path]::GetFullPath((Join-Path $projectRoot '../tools/python311/pythonw.exe'))
$account = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$module = 'fl_curiosity.freelancehunt.runs.supervise'
$arguments = '-X utf8 -B "' + $launcher + '" --module ' + $module + ' --workers ' + $Workers
if ($SolveChallenges) { $arguments += ' --solve-challenges' }

$existing = Get-ScheduledTask -TaskName $taskName -TaskPath '\' -ErrorAction SilentlyContinue
if ($existing) {
    $owned = $existing.Actions.Count -eq 1 -and
        $existing.Actions[0].Execute -ieq $python -and
        $existing.Actions[0].Arguments.Contains($launcher) -and
        $existing.Actions[0].Arguments.Contains($module)
    if (-not $owned) { throw 'The existing task belongs to another command; left unchanged.' }
}
if ($Mode -eq 'Remove') {
    if ($existing) {
        Unregister-ScheduledTask -TaskName $taskName -TaskPath '\' -Confirm:$false
    }
    Write-Output 'Removed only the Freelancehunt logon registration. Existing workers are not stopped.'
    return
}
foreach ($path in @($python, $launcher)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Missing executable or launcher: $path" }
}
$action = New-ScheduledTaskAction -Execute $python -Argument $arguments -WorkingDirectory $projectRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $account
$principal = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -Hidden
$task = New-ScheduledTask -Action $action -Trigger $trigger -Principal $principal -Settings $settings `
    -Description 'Durable Freelancehunt collection after user logon. STOP persists; no duplicate workers or payment replay.'
if ($Mode -eq 'Plan') {
    $folder = Join-Path (Split-Path -Parent $PSScriptRoot) 'data/freelancehunt/watch'
    [System.IO.Directory]::CreateDirectory($folder) | Out-Null
    $plan = [ordered]@{
        task = $taskName; account = $account; executable = $python; arguments = $arguments
        working_directory = $projectRoot; logon_type = 'Interactive'; execution_limit = 'PT0S'
        multiple_instances = 'IgnoreNew'; workers = $Workers; solve_challenges = [bool]$SolveChallenges
        existing_owned_task = [bool]$existing; install_performed = $false
        settings = $settings | Select-Object ExecutionTimeLimit,MultipleInstances,RestartCount,RestartInterval,DisallowStartIfOnBatteries,StopIfGoingOnBatteries
    }
    $plan | ConvertTo-Json -Depth 5
    return
}
Register-ScheduledTask -TaskName $taskName -TaskPath '\' -InputObject $task -Force | Out-Null
Write-Output 'Installed Earnings Freelancehunt for the current user logon. No other task or worker was changed.'
