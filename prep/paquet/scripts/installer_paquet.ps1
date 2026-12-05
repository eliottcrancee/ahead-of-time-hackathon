# Installe l'environnement Python hors ligne depuis le paquet, sans reseau ni droits admin.
# Ne touche ni au systeme ni au registre. Termine par une prevision Timestral de controle.
# Usage : powershell -ExecutionPolicy Bypass -File installer_paquet.ps1 [-Cpu] [-Venv <dossier>]
param([switch]$Cpu, [string]$Venv = "")
$ErrorActionPreference = "Continue"
$P = Split-Path -Parent $PSScriptRoot
if (-not $Venv) { $Venv = Join-Path $P "venv" }
$uv = Join-Path $P "uv.exe"
# Vrai dossier seulement : uv cree aussi une jonction "cpython-3.13-..." vers un chemin absolu du PC d'origine,
# cassee apres copie sur un autre PC.
$py = Get-ChildItem (Join-Path $P "python") -Directory -Filter "cpython-3.13.*" |
      Where-Object { -not ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) } | Select-Object -First 1
if (-not $py) { throw "Python 3.13 introuvable dans $P\python" }
$nv = $false
if (-not $Cpu) { $nv = [bool](Get-CimInstance Win32_VideoController | Where-Object { $_.Name -match "NVIDIA" }) }
$tdir = if ($nv) { Join-Path $P "wheelhouse-torch-cu126" } else { Join-Path $P "wheelhouse-torch-cpu" }
$wh = Join-Path $P "wheelhouse"
Write-Host "Paquet : $P"; Write-Host "torch : $tdir"; Write-Host "venv : $Venv"

& $uv venv --python (Join-Path $py.FullName "python.exe") $Venv
if ($LASTEXITCODE -ne 0) { throw "creation du venv en echec" }
$vpy = Join-Path $Venv "Scripts\python.exe"
& $uv pip install --python $vpy --offline --no-index --find-links $tdir torch
if ($LASTEXITCODE -ne 0) { throw "installation de torch en echec" }
$pkgs = @("timestral","huggingface_hub","numpy","safetensors","pandas","pyarrow","polars","streamlit","fastapi","uvicorn",
          "httpx","python-dotenv","jinja2","plotly","altair","langfuse","mistralai","clickhouse-connect","pymodbus",
          "pyserial","transformers","tokenizers","sentencepiece","accelerate")
& $uv pip install --python $vpy --offline --no-index --find-links $wh --find-links $tdir @pkgs
if ($LASTEXITCODE -ne 0) { throw "installation des roues en echec" }

$env:HF_HOME = Join-Path $P "models"
$env:HF_HUB_OFFLINE = "1"
$csv = Join-Path $P "data\genissiat-tr\V126402401_Q.csv"
$chk = @((Join-Path $PSScriptRoot "verifier_timestral.py"), $csv)
if ($Cpu) { $chk += "--cpu" }
& $vpy -I -X utf8 @chk
if ($LASTEXITCODE -ne 0) { throw "prevision de controle en echec" }
Write-Host "Installation OK. Dans une nouvelle fenetre, avant Python :" -ForegroundColor Green
Write-Host "  `$env:HF_HOME = '$($env:HF_HOME)'; `$env:HF_HUB_OFFLINE = '1'"
