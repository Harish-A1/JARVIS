<#
.SYNOPSIS
  Start JARVIS with one command: llama-server + jarvis-core + the orb UI. Ctrl+C stops all of it.

.DESCRIPTION
  Settings come from config\jarvis.toml (plus the optional, git-ignored config\jarvis.local.toml).
  On first run this creates core\.venv and installs jarvis-core into it (never touches the global
  Python). If an LLM server is already listening on the configured port it is reused and left
  running on exit; everything this script starts is stopped on exit, even if the window is closed.

.EXAMPLE
  .\scripts\run-jarvis.ps1                     # as configured (desktop UI if built, else browser UI)
  .\scripts\run-jarvis.ps1 -Ui vite            # UI from the Vite dev server in your browser
  .\scripts\run-jarvis.ps1 -Backend vulkan     # use the Vulkan llama-server build
  .\scripts\run-jarvis.ps1 -Model .\data\models\llm\Qwen3.5-0.8B-Q4_K_M.gguf
  .\scripts\run-jarvis.ps1 -Profile low-memory # Qwen3.5-0.8B: ~1.4 GB less RAM, weaker answers
  .\scripts\run-jarvis.ps1 -Lan                # also allow a paired phone on your home Wi-Fi
  .\scripts\run-jarvis.ps1 -Tunnel             # also reachable from the internet (read the warnings first)
  .\scripts\run-jarvis.ps1 -Demo               # everything mocked, no model needed
#>
[CmdletBinding()]
param(
    [string]$Config,
    [ValidateSet('auto', 'exe', 'vite', 'none')][string]$Ui,
    [ValidateSet('cpu', 'vulkan')][string]$Backend,
    [string]$Model,
    [string]$Profile,
    [switch]$Demo,
    [switch]$Lan,
    [switch]$NewToken,
    [switch]$Tunnel
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$venvPy = Join-Path $repo 'core\.venv\Scripts\python.exe'

if (-not (Test-Path $venvPy)) {
    Write-Host '[run-jarvis] first run: creating core\.venv and installing jarvis-core...'
    & py -3.12 -m venv (Join-Path $repo 'core\.venv')
    if ($LASTEXITCODE -ne 0) { throw 'Python 3.12 is required (py -3.12). Install it from python.org.' }
    & $venvPy -m pip install --quiet --upgrade pip
    & $venvPy -m pip install --quiet -e ((Join-Path $repo 'core') + '[voice]')
    if ($LASTEXITCODE -ne 0) { throw 'pip install of jarvis-core failed' }
}

$launcherArgs = @('-m', 'jarvis_core.launcher')
if ($Config)  { $launcherArgs += @('--config', (Resolve-Path $Config).Path) }
if ($Ui)      { $launcherArgs += @('--ui', $Ui) }
if ($Backend) { $launcherArgs += @('--backend', $Backend) }
if ($Model)   { $launcherArgs += @('--model', $Model) }
if ($Profile) { $launcherArgs += @('--profile', $Profile) }
if ($Tunnel)   { $launcherArgs += '--tunnel' }
if ($Lan)      { $launcherArgs += '--lan' }
if ($NewToken) { $launcherArgs += '--new-token' }
if ($Demo)    { $launcherArgs += '--demo' }

& $venvPy @launcherArgs
exit $LASTEXITCODE
