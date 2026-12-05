# Diagnostic du portable, lecture seule : rien n'est installe ni modifie.
# Ecrit un rapport texte a cote du script et affiche le verdict.
$ErrorActionPreference = "SilentlyContinue"
$env:WSL_UTF8 = "1"
$out = Join-Path $PSScriptRoot ("diagnostic-" + $env:COMPUTERNAME + "-" + (Get-Date -Format "yyyyMMdd-HHmm") + ".txt")
$L = New-Object System.Collections.Generic.List[string]
function Add($t) { $L.Add([string]$t) }

$os = Get-CimInstance Win32_OperatingSystem
$cs = Get-CimInstance Win32_ComputerSystem
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
Add "OS : $($os.Caption) $($os.Version)"
Add ("RAM : {0:N1} Go total, {1:N1} Go libre" -f ($os.TotalVisibleMemorySize/1MB), ($os.FreePhysicalMemory/1MB))
Add "CPU : $($cpu.Name), $($cpu.NumberOfCores) coeurs, virtualisation firmware = $($cpu.VirtualizationFirmwareEnabled), hyperviseur actif = $($cs.HypervisorPresent)"

$nv = $false
foreach ($g in Get-CimInstance Win32_VideoController) { Add "GPU : $($g.Name), pilote $($g.DriverVersion)"; if ($g.Name -match "NVIDIA") { $nv = $true } }
$smi = Get-Command nvidia-smi
if ($smi) { Add ("nvidia-smi : " + (& nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader)) }

foreach ($d in Get-PSDrive -PSProvider FileSystem) { if ($d.Used -ne $null) { Add ("Disque {0}: {1:N1} Go libres" -f $d.Name, ($d.Free/1GB)) } }

$wsl = (& wsl.exe --status 2>&1 | Out-String).Trim()
Add "WSL status : $wsl"
Add ("WSL distributions : " + ((& wsl.exe -l -v 2>&1 | Out-String).Trim()))
$dk = Get-Command docker
$dkv = $null
if ($dk) { $dkv = (& docker version --format "{{.Server.Version}}" 2>&1 | Out-String).Trim() }
Add "Docker : commande=$([bool]$dk), moteur=$dkv"

Add ("py launcher : " + ((& py -0p 2>&1 | Out-String).Trim()))
foreach ($c in "python","uv","git","vibe") { $x = Get-Command $c; Add "$c : $($x.Source)" }

foreach ($h in "api.mistral.ai","huggingface.co","github.com","cloud.langfuse.com") {
    $ok = Test-NetConnection $h -Port 443 -InformationLevel Quiet -WarningAction SilentlyContinue
    Add "Reseau ${h}:443 : $ok"
}

Add ""
Add "VERDICT"
if ($nv) { Add "- torch : roues CUDA cu126 (GPU NVIDIA vu)" } else { Add "- torch : roues CPU (pas de GPU NVIDIA)" }
if ($dkv -match "^\d") { Add "- ClickHouse : Docker possible" } elseif ($wsl -match "2") { Add "- ClickHouse : binaire Linux dans WSL" } else { Add "- ClickHouse : ni Docker ni WSL vus, a regler en premier" }

$L | Set-Content -Path $out -Encoding UTF8
$L | ForEach-Object { Write-Host $_ }
Write-Host "Rapport : $out" -ForegroundColor Green
