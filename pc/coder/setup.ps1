# Sets up the PC side of the Coder tool set (kit step 716). Run once as administrator; safe to run again (keeps the key, renews nothing).
# Makes: the workspace, the Coder's own standard local user (random password, never shown), the service key, coder.json, the firewall
# rule for Home Assistant's address. It starts nothing: add jarvispc-part.json to your service supervisor, or run coder_service.py yourself.
#   powershell -ExecutionPolicy Bypass -File setup.ps1 -HomeAssistant <address of Home Assistant>
#   ... -Remove    takes away the user, the firewall rule, the key and password files and the two rights (the workspace folder stays)
param(
    [string[]]$HomeAssistant = @(),
    [string]$Root = $PSScriptRoot,
    [string]$Secrets = '',
    [string]$User = 'JarvisCoder',
    [int]$Port = 8906,
    [switch]$Remove
)
$ErrorActionPreference = 'Stop'
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole('Administrators')) { throw 'Run this as administrator.' }
$Root = [IO.Path]::GetFullPath($Root).TrimEnd('\')
if (-not $Secrets) {   # a PC set up by an earlier version keeps its folder, and with it its key
    $Secrets = Join-Path $env:ProgramData 'ZoutMax'
    if (-not (Test-Path (Join-Path $Secrets "$($User.ToLower())-key.txt"))) { $Secrets = Join-Path $env:ProgramData 'JarvisCoder' }
}
$keyFile = Join-Path $Secrets "$($User.ToLower())-key.txt"
$pwFile = Join-Path $Secrets "$($User.ToLower())-user.txt"
$rule = "Jarvis Coder ($User)"
$hideKey = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon\SpecialAccounts\UserList'

function Invoke-Acl { & icacls.exe @args | Out-Null; if ($LASTEXITCODE) { throw "icacls failed: $($args[0])" } }
function Get-Parents {   # the folders between the drive and the workspace: git asks for their attributes (nothing else is readable)
    $p = Split-Path (Join-Path $Root 'workspace'); $drive = [IO.Path]::GetPathRoot($Root)
    while ($p -and $p -ne $drive) { $p; $p = Split-Path $p }
}
Add-Type -Namespace JarvisCoder -Name Acl -MemberDefinition @'
[DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)] public static extern bool SetFileSecurityW(string path, int info, byte[] sd);
'@
function Set-Attributes([string]$Path, [string[]]$Sids, [bool]$On) {   # "read the attributes of this one folder"; icacls would walk everything below it
    $sddl = (Get-Acl -LiteralPath $Path).GetSecurityDescriptorSddlForm('Access'); $new = $sddl
    foreach ($sid in $Sids) {
        $names = @($sid); if ($sid -eq 'S-1-15-2-1') { $names += 'AC' }
        foreach ($n in $names) { $new = $new.Replace("(A;;0x80;;;$n)", '').Replace("(A;;LO;;;$n)", '') }
    }
    if ($On) { $i = $new.IndexOf('('); $new = $new.Insert($i, (($Sids | ForEach-Object { "(A;;0x80;;;$_)" }) -join '')) }
    if ($new -eq $sddl) { return }
    $sd = New-Object Security.AccessControl.RawSecurityDescriptor ($new -replace '^D:(P?)(AR)?AI', 'D:$1ARAI')
    $b = New-Object byte[] $sd.BinaryLength; $sd.GetBinaryForm($b, 0)
    if (-not [JarvisCoder.Acl]::SetFileSecurityW($Path, 4, $b)) { throw "The rights of $Path could not be set." }
}
function New-Secret([int]$Bytes) {
    $b = New-Object byte[] $Bytes; $g = [Security.Cryptography.RandomNumberGenerator]::Create(); $g.GetBytes($b); $g.Dispose()
    ([Convert]::ToBase64String($b)) -replace '[+/=]', 'x'
}
function Save-Secret([string]$File, [string]$Text) {
    [IO.File]::WriteAllText($File, '')
    Invoke-Acl $File '/inheritance:r' '/grant:r' '*S-1-5-18:F' '*S-1-5-32-544:F'
    [IO.File]::WriteAllText($File, $Text)
}

if ($Remove) {
    if (Get-LocalUser -Name $User -ErrorAction SilentlyContinue) {
        $sid = (Get-LocalUser -Name $User).SID.Value
        foreach ($p in @(Get-Parents) + (Join-Path $Root 'workspace')) { if (Test-Path $p) { Set-Attributes $p @($sid, 'S-1-15-2-1') $false } }
        Get-CimInstance Win32_UserProfile -Filter "SID='$sid'" | Remove-CimInstance -ErrorAction SilentlyContinue   # stays while it is loaded
        Remove-LocalUser -Name $User
    }
    Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    if (Test-Path $hideKey) { Remove-ItemProperty -Path $hideKey -Name $User -ErrorAction SilentlyContinue }
    foreach ($f in $keyFile, $pwFile, (Join-Path $Root 'coder.json')) { if (Test-Path $f) { Remove-Item $f -Force } }
    "Removed. The workspace is still in $Root\workspace."
    exit 0
}

if (-not $HomeAssistant) { throw 'Give the address of Home Assistant: -HomeAssistant 192.0.2.10' }
foreach ($a in $HomeAssistant) { [void][Net.IPAddress]::Parse($a) }
$python = Join-Path $env:ProgramFiles 'Python312\python.exe'
if (-not (Test-Path $python)) { $c = Get-Command python.exe -ErrorAction SilentlyContinue; if ($c) { $python = $c.Source } }
if (-not (Test-Path $python) -or -not $python.StartsWith($env:ProgramFiles, 'OrdinalIgnoreCase')) { throw 'Python must be installed for all users (in Program Files): the sandbox can read it only there.' }
if (-not (Test-Path $Secrets)) {
    New-Item -ItemType Directory -Path $Secrets | Out-Null
    Invoke-Acl $Secrets '/inheritance:r' '/grant:r' '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F'
}

# 1 the user: standard, no console or remote sign-in screen entry, a password only this PC's administrators can read
$secret = New-Secret 36
$secure = ConvertTo-SecureString $secret -AsPlainText -Force
if (Get-LocalUser -Name $User -ErrorAction SilentlyContinue) {
    if (-not (Test-Path $pwFile)) { Set-LocalUser -Name $User -Password $secure; Save-Secret $pwFile $secret }
} else {
    New-LocalUser -Name $User -Password $secure -PasswordNeverExpires -UserMayNotChangePassword -AccountNeverExpires -Description 'Runs the programs of the Coder' | Out-Null
    Add-LocalGroupMember -SID 'S-1-5-32-545' -Member $User -ErrorAction SilentlyContinue
    Save-Secret $pwFile $secret
}
if (-not (Test-Path $hideKey)) { New-Item -Path $hideKey -Force | Out-Null }
New-ItemProperty -Path $hideKey -Name $User -Value 0 -PropertyType DWord -Force | Out-Null

# 2 the folders: this folder for administrators and the service only; the service gives every space its own rights
New-Item -ItemType Directory -Force -Path (Join-Path $Root 'workspace') | Out-Null
Invoke-Acl $Root '/inheritance:r' '/grant:r' '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F'
$sid = (Get-LocalUser -Name $User).SID.Value
foreach ($p in @(Get-Parents) + (Join-Path $Root 'workspace')) { Set-Attributes $p @($sid, 'S-1-15-2-1') $true }

# 3 the key and the config
if (-not (Test-Path $keyFile)) { Save-Secret $keyFile (New-Secret 36) }
$path = @('git.exe', 'node.exe' | ForEach-Object { $c = Get-Command $_ -ErrorAction SilentlyContinue; if ($c -and $c.Source.StartsWith($env:ProgramFiles, 'OrdinalIgnoreCase')) { Split-Path $c.Source } })
$conf = [ordered]@{
    port = $Port; bind = '0.0.0.0'; allow_from = @(@('127.0.0.1') + $HomeAssistant | Select-Object -Unique); key_file = $keyFile
    workspace = (Join-Path $Root 'workspace'); user = $User; user_password_file = $pwFile; log_file = (Join-Path $Root 'coder.log'); path = $path
}
$confFile = Join-Path $Root 'coder.json'   # what you added yourself stays: "limits" and "machines"
if (Test-Path $confFile) { $was = [IO.File]::ReadAllText($confFile) | ConvertFrom-Json; foreach ($k in 'limits', 'machines') { if ($null -ne $was.$k) { $conf[$k] = $was.$k } } }
[IO.File]::WriteAllText($confFile, ($conf | ConvertTo-Json -Depth 5))

# 4 the firewall: only Home Assistant may connect
Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule -DisplayName $rule -Direction Inbound -Action Allow -Protocol TCP -LocalPort $Port -RemoteAddress $HomeAssistant | Out-Null
"Ready. Key file: $keyFile (paste its content in JARVIS: Settings > Coder). Now add the part and start it."
