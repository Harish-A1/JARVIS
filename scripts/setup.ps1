<#
.SYNOPSIS
  One-time setup: Python venv, UI packages, llama.cpp and the speech/language models.

.DESCRIPTION
  Safe to run again: anything already present is skipped and interrupted downloads resume.
  Downloads go to the data directory (<repo>\data, or the JARVIS_DATA_DIR environment variable,
  or [paths] data_dir in config\jarvis.local.toml). About 2.5 GB of downloads.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1
  powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -LowMemory   # also get the 0.8B model
#>
[CmdletBinding()]
param([switch]$LowMemory, [switch]$Tunnel)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$venv = Join-Path $repo 'core\.venv'
$venvPy = Join-Path $venv 'Scripts\python.exe'
$tar = Join-Path $env:SystemRoot 'System32\tar.exe'

function Step($msg) { Write-Host "[setup] $msg" -ForegroundColor Cyan }
function Assert-Ok($what) { if ($LASTEXITCODE -ne 0) { throw "$what failed (exit code $LASTEXITCODE)" } }

# --- Python -----------------------------------------------------------------
if (-not (Test-Path $venvPy)) {
    Step 'creating core\.venv (Python 3.12)'
    & py -3.12 -m venv $venv
    Assert-Ok 'creating the venv (install Python 3.12 from python.org, with the "py" launcher)'
}
Step 'installing jarvis-core and speech packages'
& $venvPy -m pip install --quiet --disable-pip-version-check -e ((Join-Path $repo 'core') + '[voice,dev]')
Assert-Ok 'pip install'

# --- UI ---------------------------------------------------------------------
if (-not (Get-Command npm.cmd -ErrorAction SilentlyContinue)) { throw 'Node.js LTS is required: https://nodejs.org' }
Step 'installing UI packages (npm install)'
Push-Location (Join-Path $repo 'ui')
try { & npm.cmd install --no-audit --no-fund; Assert-Ok 'npm install' } finally { Pop-Location }

# --- Downloads ----------------------------------------------------------------
$data = & $venvPy -c "from jarvis_core.config import load_config; print(load_config().data_dir)"
Assert-Ok 'reading the configuration'
Step "data directory: $data"

function Get-File($url, $dest) {
    if (Test-Path $dest) { Step "present: $dest"; return }
    New-Item -ItemType Directory -Force (Split-Path -Parent $dest) | Out-Null
    Step "downloading $url"
    & curl.exe -L --fail --retry 3 -C - --progress-bar -o "$dest.part" $url
    Assert-Ok "download of $url"
    Move-Item "$dest.part" $dest
}

# Download an archive and unpack it to $dest (present = $marker exists inside it).
# $inner is the top-level folder inside the archive, "" if the archive is flat.
function Get-Archive($url, $dest, $marker, $inner) {
    if (Test-Path (Join-Path $dest $marker)) { Step "present: $dest"; return }
    $archive = Join-Path $data ('downloads\' + ($url -split '/')[-1])
    Get-File $url $archive
    $tmp = "$dest.tmp"
    if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
    New-Item -ItemType Directory -Force $tmp | Out-Null
    Step "unpacking to $dest"
    & $tar -xf $archive -C $tmp
    Assert-Ok "unpacking $archive"
    if (Test-Path $dest) { Remove-Item -Recurse -Force $dest }
    if ($inner) { Move-Item (Join-Path $tmp $inner) $dest; Remove-Item -Recurse -Force $tmp }
    else { Move-Item $tmp $dest }
    Remove-Item $archive
}

$llama = 'https://github.com/ggml-org/llama.cpp/releases/download/b13171'
foreach ($v in 'vulkan', 'cpu') {
    Get-Archive "$llama/llama-b13171-bin-win-$v-x64.zip" (Join-Path $data "bin\llama-b13171-$v") 'llama-server.exe' ''
}

Get-File 'https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/resolve/f6d5376be1edb4d416d56da11e5397a961aca8ae/Qwen3.5-2B-Q4_K_M.gguf' `
    (Join-Path $data 'models\llm\Qwen3.5-2B-Q4_K_M.gguf')
if ($LowMemory) {
    Get-File 'https://huggingface.co/unsloth/Qwen3.5-0.8B-GGUF/resolve/6ab461498e2023f6e3c1baea90a8f0fe38ab64d0/Qwen3.5-0.8B-Q4_K_M.gguf' `
        (Join-Path $data 'models\llm\Qwen3.5-0.8B-Q4_K_M.gguf')
}

$sherpa = 'https://github.com/k2-fsa/sherpa-onnx/releases/download'
Get-File "$sherpa/asr-models/silero_vad.onnx" (Join-Path $data 'models\stt\silero_vad.onnx')
$stt = 'sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8'
Get-Archive "$sherpa/asr-models/$stt.tar.bz2" (Join-Path $data "models\stt\$stt") 'tokens.txt' $stt
$tts = 'kokoro-multi-lang-v1_0'
Get-Archive "$sherpa/tts-models/$tts.tar.bz2" (Join-Path $data "models\tts\$tts") 'voices.bin' $tts

if ($Tunnel) {   # only for run-jarvis.ps1 -Tunnel (access from the internet)
    Get-File 'https://github.com/cloudflare/cloudflared/releases/download/2026.12.0/cloudflared-windows-amd64.exe' `
        (Join-Path $data 'bin\cloudflared\cloudflared-windows-amd64.exe')
}

Step 'done. Start JARVIS with:  powershell -ExecutionPolicy Bypass -File .\scripts\run-jarvis.ps1'
