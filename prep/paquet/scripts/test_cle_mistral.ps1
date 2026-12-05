# Test de la cle API Mistral : un seul appel a Mistral Large, 5 jetons.
# La cle est tapee a la main, jamais affichee ni enregistree.
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$sec = Read-Host "Colle ta cle API Mistral" -AsSecureString
$ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
$key = [Runtime.InteropServices.Marshal]::PtrToStringAuto($ptr)
[Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr)
$body = @{ model = "mistral-large-latest"; max_tokens = 5; messages = @(@{ role = "user"; content = "Reply OK." }) } | ConvertTo-Json -Depth 4
try {
    $r = Invoke-RestMethod -Uri "https://api.mistral.ai/v1/chat/completions" -Method Post `
        -Headers @{ Authorization = "Bearer $key" } -ContentType "application/json" -Body $body -TimeoutSec 60
    Write-Host "OK : API ouverte. Modele servi : $($r.model)" -ForegroundColor Green
} catch {
    $code = $null
    if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode }
    $detail = "$($_.ErrorDetails.Message)"
    Write-Host "ECHEC HTTP $code" -ForegroundColor Red
    if ($detail) { Write-Host $detail }
    if ($code -eq 402 -or $detail -match "2314" -or $detail -match "1300") {
        Write-Host "=> Pas d'API sur ce compte (mode gratuit). Demander les credits de l'evenement a l'accueil."
    } elseif ($code -eq 401) {
        Write-Host "=> Cle refusee : la verifier dans la console Mistral."
    } elseif (-not $code) {
        Write-Host "=> Pas de reponse : reseau ou proxy."
    }
} finally {
    $key = $null; $sec = $null
}
