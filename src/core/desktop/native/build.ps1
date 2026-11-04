param([string]$OutputDirectory, [ValidateSet('x64','arm64')][string]$Architecture='x64')
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '../../../..')).Path
if (-not $OutputDirectory) { $OutputDirectory = Join-Path $root 'work/desktop-organizer/native-bin' }
$output = [IO.Path]::GetFullPath($OutputDirectory)
if ([IO.Path]::GetPathRoot($output) -ne 'D:\') { throw '原生构建输出必须位于 D 盘。' }
New-Item -ItemType Directory -Path $output -Force | Out-Null
$env:TEMP = Join-Path $output 'temp'
$env:TMP = $env:TEMP
New-Item -ItemType Directory -Path $env:TEMP -Force | Out-Null
$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio/Installer/vswhere.exe'
$installation = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $installation) { throw '构建桌面显示模块需要 MSVC C++ 工具。' }
$vcvars = Join-Path $installation 'VC/Auxiliary/Build/vcvarsall.bat'
$target = if ($Architecture -eq 'arm64') { 'amd64_arm64' } else { 'amd64' }
$source = Join-Path $PSScriptRoot 'desktop_filter.cpp'
$object = Join-Path $output 'desktop_filter.obj'
$library = Join-Path $output 'YASBDesktopFilter.lib'
$dll = Join-Path $output 'YASBDesktopFilter.dll'
& cmd.exe /d /s /c "`"$vcvars`" $target >nul && cl.exe /nologo /utf-8 /std:c++20 /LD /MT /O2 /W4 /EHsc `"$source`" /Fo`"$object`" /link /OUT:`"$dll`" /IMPLIB:`"$library`" user32.lib comctl32.lib ole32.lib oleaut32.lib shell32.lib shlwapi.lib uuid.lib crypt32.lib runtimeobject.lib advapi32.lib"
if ($LASTEXITCODE -ne 0) { throw '桌面原生显示模块构建失败。' }
