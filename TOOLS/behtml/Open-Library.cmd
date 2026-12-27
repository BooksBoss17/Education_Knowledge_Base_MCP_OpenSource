@echo off
setlocal DisableDelayedExpansion
set "EKB_READER_ROOT=%~dp0..\.."
set "EKB_READER_DIR=%~dp0"
set "EKB_READER_SPACE=%~1"
powershell.exe -NoProfile -NonInteractive -Command "$ErrorActionPreference='Stop';$r=(Resolve-Path -LiteralPath $env:EKB_READER_ROOT).ProviderPath;$config=Get-Content -LiteralPath (Join-Path $r '.local/runtime-selection.json') -Encoding UTF8 -Raw | ConvertFrom-Json;$py=(Resolve-Path -LiteralPath (Join-Path $r $config.python)).ProviderPath;if(-not $py.StartsWith((Join-Path $r '.local\runtimes\'),[StringComparison]::OrdinalIgnoreCase) -or (Split-Path -Leaf $py) -ne 'python.exe'){throw 'Invalid interpreter'};$entry=Join-Path $env:EKB_READER_DIR 'launch_reader.py';if($env:EKB_READER_SPACE -eq '--check'){& $py -IB -X utf8 $entry --check}elseif($env:EKB_READER_SPACE){& $py -IB -X utf8 $entry --workspace $env:EKB_READER_SPACE}else{& $py -IB -X utf8 $entry};exit $LASTEXITCODE"
if errorlevel 1 pause
endlocal
