# Preparation is read-only by default. Registration needs explicit -Install.
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [switch]$Install,
    [string]$Python,
    [string]$Database,
    [string]$State,
    [ValidatePattern('^[a-zA-Z0-9_-]+$')]
    [string]$Provider = 'opera-pool'
)

$ErrorActionPreference = 'Stop'
$parserRoot = Split-Path -Parent $PSScriptRoot
$workspaceRoot = Split-Path -Parent $parserRoot
if (-not $Python) {
    $Python = Join-Path (Split-Path -Parent $workspaceRoot) 'tools/python311/pythonw.exe'
}
if (-not $Database) {
    # Result databases live in the earnings root, outside the checkout.
    $Database = Join-Path (Split-Path -Parent $workspaceRoot) 'upwork-orders.sqlite'
}
if (-not $State) {
    $State = Join-Path (Split-Path -Parent $PSScriptRoot) 'data/upwork/all-orders'
}
$Python = [IO.Path]::GetFullPath($Python)
$Database = [IO.Path]::GetFullPath($Database)
$State = [IO.Path]::GetFullPath($State)
$launcher = Join-Path $parserRoot 'run.py'
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw 'Python executable not found'
}
if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) {
    throw 'Native parser launcher not found'
}
$argumentTokens = @(
    '-X', 'utf8', '-B', $launcher, '--module', 'fl_curiosity.upwork.service',
    '--db', $Database, '--state', $State, '--provider', $Provider,
    '--workers', '8', '--poll', '15', '--max-poll', '60', '--per-ip', '15',
    '--solve-challenges'
)
$quotedArguments = foreach ($token in $argumentTokens) {
    # These arguments contain no embedded quotes or trailing directory separators.
    if ($token.Contains('"') -or $token.EndsWith('\')) {
        throw 'Unsupported quote or trailing backslash in task argument'
    }
    '"' + $token + '"'
}
$taskName = 'Earnings Upwork'
$runAs = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$settings = [ordered]@{
    trigger = 'AtLogOn'
    logon_type = 'Interactive'
    run_level = 'Limited'
    multiple_instances = 'IgnoreNew'
    execution_time_limit = 'PT0S'
    start_when_available = $true
    allow_start_on_battery = $true
    stop_on_battery = $false
    scheduler_restart_count = 999
    scheduler_restart_interval_seconds = 60
}
if (-not $Install) {
    [ordered]@{
        task_name = $taskName
        executable = $Python
        arguments = $quotedArguments -join ' '
        working_directory = $workspaceRoot
        run_as = $runAs
        settings = $settings
        registered = $false
    } | ConvertTo-Json -Depth 4
    return
}
if ($PSCmdlet.ShouldProcess($taskName, 'Register Upwork collector at user logon')) {
    # Do not replace an existing task or start a producer during registration.
    $action = New-ScheduledTaskAction -Execute $Python `
        -Argument ($quotedArguments -join ' ') -WorkingDirectory $workspaceRoot
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $runAs
    $principal = New-ScheduledTaskPrincipal -UserId $runAs -LogonType Interactive -RunLevel Limited
    $taskSettings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -Hidden `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -RestartCount 999 -RestartInterval (New-TimeSpan -Seconds 60)
    $task = New-ScheduledTask -Action $action -Trigger $trigger -Principal $principal `
        -Settings $taskSettings -Description 'Upwork durable queue and supervised HTTP workers'
    Register-ScheduledTask -TaskName $taskName -InputObject $task | Out-Null
    Write-Output "Registered $taskName; no producer started by this command."
}
