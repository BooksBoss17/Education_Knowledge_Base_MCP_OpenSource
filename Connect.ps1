# Windows PowerShell 5.1+ / PowerShell 7. Current-user bootstrap, no Git or system Python required.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('WorkBuddy','DSH')][string]$Client,
    [ValidateSet('Connect','Status','Disconnect')][string]$Action = 'Connect',
    [string]$Workspace,
    [string]$ExistingRoot,
    [string]$PackageCache,
    [switch]$SkipModels,
    [switch]$HumanReadable
)
$ErrorActionPreference = 'Stop'
$Client = if ($Client -eq 'DSH') { 'DSH' } else { 'WorkBuddy' }
$Action = @{connect='Connect';status='Status';disconnect='Disconnect'}[$Action]
$env:PSModulePath = (Join-Path $PSHOME 'Modules') + ';' + $env:PSModulePath
if (!$PackageCache -and (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'packages') -PathType Container)) {
    $PackageCache = Join-Path $PSScriptRoot 'packages'
}
if ($env:OS -ne 'Windows_NT' -or $env:PROCESSOR_ARCHITECTURE -eq 'ARM64' -or $env:PROCESSOR_ARCHITEW6432 -eq 'ARM64' -or ![Environment]::Is64BitOperatingSystem) {
    throw 'This installer supports Windows x64.'
}
$base = Join-Path $env:LOCALAPPDATA 'EducationKnowledgeBase'
$version = 'python-3.13.11-yaml-6.0.3'
$runtime = Join-Path $base "runtimes\$version"
$exe = Join-Path $runtime 'python.exe'
if ($Action -ne 'Connect' -and !(Test-Path -LiteralPath $exe)) {
    Write-Output '{"status":"no_managed_runtime","message":"No installation managed by this connector was found."}'
    exit 0
}
$archives = @(
    @{Name='python-3.13.11-embed-amd64.zip'; Url='https://www.python.org/ftp/python/3.13.11/python-3.13.11-embed-amd64.zip'; Hash='1EC066FB61BA5E8C73E29E048CD07C26850F74585E3A116005135B31B8004890'},
    @{Name='pyyaml-6.0.3-cp313-cp313-win_amd64.whl'; Url='https://files.pythonhosted.org/packages/97/c9/39d5b874e8b28845e4ec2202b5da735d0199dbe5b8fb85f91398814a9a46/pyyaml-6.0.3-cp313-cp313-win_amd64.whl'; Hash='79005A0D97D5DDABFEEEA4CF676AF11E647E41D81C9A7722A193022ACCDB6B7C'}
)
function Get-Package($spec,$destination) {
    if ($PackageCache) {
        Copy-Item -LiteralPath (Join-Path $PackageCache $spec.Name) -Destination $destination
    } else {
        $ProgressPreference='SilentlyContinue'
        [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -UseBasicParsing -Uri $spec.Url -OutFile $destination -TimeoutSec 120
    }
    if ((Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash -ne $spec.Hash) {
        throw "Package checksum mismatch: $($spec.Name). Retry with the official package."
    }
}
[IO.Directory]::CreateDirectory($base) | Out-Null
$deadline = [DateTime]::UtcNow.AddMinutes(5)
do {
    try { $lock = [IO.File]::Open((Join-Path $base 'connect.lock'),'OpenOrCreate','ReadWrite','None'); break }
    catch [IO.IOException] {
        if ([DateTime]::UtcNow -ge $deadline) { throw 'Another installation is still running. Try again after it finishes.' }
        Start-Sleep -Milliseconds 250
    }
} while ($true)
try {
    if (!(Test-Path -LiteralPath $runtime)) {
        $parent = [IO.Directory]::CreateDirectory((Split-Path -Parent $runtime)).FullName
        # Keep temporary interpreter paths short for Windows PowerShell 5.1.
        $stagingName = '.p-' + [Guid]::NewGuid().ToString('N').Substring(0,16)
        $tmp = (New-Item -ItemType Directory -Path (Join-Path $parent $stagingName) -ErrorAction Stop).FullName
        try {
            Get-Package $archives[0] (Join-Path $tmp 'python.zip')
            Add-Type -AssemblyName System.IO.Compression.FileSystem
            $prepared = Join-Path $tmp 'ready'
            [IO.Compression.ZipFile]::ExtractToDirectory((Join-Path $tmp 'python.zip'),$prepared)
            Get-Package $archives[1] (Join-Path $prepared 'pyyaml.whl')
            [IO.File]::AppendAllText((Join-Path $prepared 'python313._pth'),[Environment]::NewLine+'pyyaml.whl'+[Environment]::NewLine)
            # A freshly extracted SQLite DLL may be briefly locked. Only retry
            # module loading, never checksum verification or client registration.
            $probe = @'
import time, yaml
assert yaml.__version__ == '6.0.3'
for attempt in range(9):
    try:
        import sqlite3
        break
    except (ImportError, OSError):
        if attempt == 8:
            raise
        time.sleep(0.25)
with sqlite3.connect(':memory:') as db:
    assert db.execute('select 1').fetchone() == (1,)
db.close()
'@
            & (Join-Path $prepared 'python.exe') -I -B -X utf8 -c $probe
            if ($LASTEXITCODE -ne 0) { throw 'Private runtime check failed.' }
            for ($attempt = 0; ; $attempt++) {
                try {
                    [IO.Directory]::Move($prepared,$runtime)
                    break
                } catch [IO.IOException], [UnauthorizedAccessException] {
                    if ($attempt -ge 8 -or (Test-Path -LiteralPath $runtime)) { throw }
                    Start-Sleep -Milliseconds 250
                }
            }
        } finally {
            $target = [IO.Path]::GetFullPath($tmp)
            if ([IO.Path]::GetDirectoryName($target) -eq $parent -and [IO.Path]::GetFileName($target) -eq $stagingName -and $stagingName -match '^\.p-[0-9a-f]{16}$') {
                for ($attempt = 0; $attempt -le 8; $attempt++) {
                    if (!(Test-Path -LiteralPath $target)) { break }
                    try {
                        Remove-Item -LiteralPath $target -Recurse -Force -ErrorAction Stop
                        break
                    } catch {
                        if ($attempt -eq 8) {
                            [Console]::Error.WriteLine("Temporary runtime cleanup deferred: $target")
                        } else {
                            Start-Sleep -Milliseconds 250
                        }
                    }
                }
            }
        }
    }
    if (!(Test-Path -LiteralPath $exe -PathType Leaf) -or (Get-FileHash -LiteralPath (Join-Path $runtime 'pyyaml.whl')).Hash -ne $archives[1].Hash) {
        throw 'Private runtime is incomplete. Restore the verified runtime before continuing.'
    }
    $params = @('-I','-B','-X','utf8',(Join-Path $PSScriptRoot 'scripts\connect_client.py'),'--client',$Client,'--action',$Action)
    if ($Workspace) { $params += @('--workspace',$Workspace) }
    if ($ExistingRoot) { $params += @('--existing-root',$ExistingRoot) }
    if ($SkipModels) { $params += '--skip-models' }
    if ($HumanReadable) { $params += '--human' }
    & $exe @params
    $exitCode = $LASTEXITCODE
} finally { $lock.Dispose() }
exit $exitCode
