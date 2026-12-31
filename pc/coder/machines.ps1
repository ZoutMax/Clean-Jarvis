# Hyper-V for the Coder's virtual machine actions (machines.py, the only caller). One JSON request as one line on stdin, one JSON answer on
# stdout. The request holds data only: nothing of it is ever run as a command, and a machine is found by its exact name.
$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'; $WarningPreference = 'SilentlyContinue'; $ConfirmPreference = 'None'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false

function Get-Machine([string]$Name) {
    $m = @(Get-VM | Where-Object { $_.Name -ceq $Name })
    if ($m.Count -ne 1) { throw "There are $($m.Count) machines with this name." }
    $m[0]
}
function Get-Point($Machine, [string]$Id) {
    $p = @(Get-VMSnapshot -VM $Machine | Where-Object { "$($_.Id)" -eq $Id })
    if ($p.Count -ne 1) { throw 'This machine has no such checkpoint.' }
    $p[0]
}
function Show-Machine($m) {
    # the service in the machine that takes "shut down" and "restart", by its fixed id: its name is translated
    $ask = @(Get-VMIntegrationService -VM $m | Where-Object { "$($_.Id)" -like '*\9F8233AC-BE49-4C79-8EE3-E7E1985B2077' })
    [ordered]@{
        name = $m.Name; state = "$($m.State)"; status = "$($m.Status)"; uptime_s = [int64]$m.Uptime.TotalSeconds; heartbeat = "$($m.Heartbeat)"
        takes_requests = [bool]($ask.Count -eq 1 -and $ask[0].Enabled -and "$($ask[0].PrimaryOperationalStatus)" -eq 'Ok')
        cpus = $m.ProcessorCount; cpu_percent = $m.CPUUsage
        memory_mb = [int64]($m.MemoryStartup / 1MB); memory_assigned_mb = [int64]($m.MemoryAssigned / 1MB); memory_demand_mb = [int64]($m.MemoryDemand / 1MB)
        dynamic_memory = [bool]$m.DynamicMemoryEnabled; memory_min_mb = [int64]($m.MemoryMinimum / 1MB); memory_max_mb = [int64]($m.MemoryMaximum / 1MB)
        starts_with_the_pc = "$($m.AutomaticStartAction)"
        checkpoints = @(Get-VMSnapshot -VM $m | Sort-Object CreationTime | ForEach-Object { [ordered]@{ id = "$($_.Id)"; name = $_.Name; made = $_.CreationTime.ToString('yyyy-MM-dd HH:mm') } })
        network = @(Get-VMNetworkAdapter -VM $m | ForEach-Object { [ordered]@{ name = $_.Name; switch = "$($_.SwitchName)"; status = "$($_.Status)"; addresses = @($_.IPAddresses) } })
    }
}

try {
    $r = [Console]::In.ReadLine() | ConvertFrom-Json
    $out = [ordered]@{ ok = $true }
    if ($r.action -ceq 'status') {
        $os = Get-CimInstance Win32_OperatingSystem
        $out.pc = [ordered]@{ processors = [Environment]::ProcessorCount; free_mb = [int64]($os.FreePhysicalMemory / 1024) }
        $all = @(Get-VM)
        $out.machines = @(foreach ($n in @($r.machines)) { $m = @($all | Where-Object { $_.Name -ceq $n }); if ($m.Count -eq 1) { Show-Machine $m[0] } else { [ordered]@{ name = $n; state = 'Missing' } } })
    } else {
        $m = Get-Machine $r.machine
        switch -CaseSensitive ($r.action) {
            'start' { Start-VM -VM $m }
            { $_ -cin 'stop', 'restart' } {
                # only asks the system inside to shut down or to restart itself, and comes back at once (Force: it closes its open programs,
                # the approver is told). Not Stop-VM -Force or a reset: they cut the power. Not Restart-VM: it waits until the system is back
                $c = @(Get-CimInstance -Namespace root\virtualization\v2 -ClassName Msvm_ShutdownComponent -Filter "SystemName='$($m.Id)'")
                if ($c.Count -ne 1) { $out = [ordered]@{ not_taken = 'The system inside does not take such a request.' }; break }
                $how = if ($r.action -ceq 'restart') { 'InitiateReboot' } else { 'InitiateShutdown' }
                $res = Invoke-CimMethod -InputObject $c[0] -MethodName $how -Arguments @{ Force = $true; Reason = 'Asked by the Coder' }
                if ($res.ReturnValue -notin 0, 4096) { $out = [ordered]@{ not_taken = "The system inside did not take the request (code $($res.ReturnValue))." } }
            }
            'off' { Stop-VM -VM $m -TurnOff -Force }
            'save' { Save-VM -VM $m }
            'checkpoint_create' { Checkpoint-VM -VM $m -SnapshotName $r.name }
            'checkpoint_apply' { Restore-VMSnapshot -VMSnapshot (Get-Point $m $r.checkpoint) }
            'checkpoint_remove' { Remove-VMSnapshot -VMSnapshot (Get-Point $m $r.checkpoint) }
            'set' {
                $size = @{}
                if ($r.cpus) { $size.ProcessorCount = [int64]$r.cpus }
                if ($r.memory_mb) { $size.MemoryStartupBytes = [int64]$r.memory_mb * 1MB }
                Set-VM -VM $m @size
            }
            default { throw 'Unknown action.' }
        }
    }
} catch { $out = [ordered]@{ error = "$($_.Exception.Message)" } }
[Console]::Out.WriteLine((ConvertTo-Json $out -Depth 6 -Compress))
