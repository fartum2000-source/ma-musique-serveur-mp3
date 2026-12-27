# Serveur MP3 de Ma musique, en marche tout le temps. Lancé par les fichiers SERVEUR_H24_….bat.
#   installer : copie le serveur dans ton dossier Windows, installe ce qu'il lui faut et crée une tâche planifiée
#               (sans droits administrateur : un démarrage à l'ouverture de ta session)
#   arreter   : arrête le serveur et retire tout ce que « installer » a mis
param(
    [ValidateSet('installer', 'arreter')][string]$Action = 'installer',
    [switch]$Admin,
    [string]$Compte = [Security.Principal.WindowsIdentity]::GetCurrent().Name,
    [string]$Dossier = (Join-Path $env:LOCALAPPDATA 'MaMusique\serveur-mp3')
)
$ErrorActionPreference = 'Stop'
$Tache = 'Ma musique - serveur MP3'
$Local = 'http://127.0.0.1:8765'
$Site = 'https://ma-musique-enn.pages.dev'
$Demarrage = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$Note = Join-Path $Dossier 'mode.txt'  # demarrage ou session : tâche planifiée ; sans-admin : démarrage de ta session

function Test-Serveur([int]$Secondes) {
    $fin = (Get-Date).AddSeconds($Secondes)
    do {
        try { if ((Invoke-WebRequest "$Local/health" -UseBasicParsing -TimeoutSec 2).StatusCode -eq 200) { return $true } } catch { }
        Start-Sleep -Seconds 1
    } while ((Get-Date) -lt $fin)
    return $false
}

function Find-Python {
    foreach ($essai in @(, @('py', '-3')) + @(, @('python'))) {
        if (-not (Get-Command $essai[0] -ErrorAction SilentlyContinue)) { continue }
        $options = @($essai | Select-Object -Skip 1) + @('-c', 'import sys; print(sys.executable if sys.version_info >= (3, 11) else str())')
        $chemin = & $essai[0] @options | Select-Object -Last 1
        if ($chemin -and (Test-Path -LiteralPath $chemin)) { return $chemin }
    }
    throw "Python 3.11 ou plus récent est introuvable. Installe-le depuis https://www.python.org/downloads/ puis relance ce fichier."
}

function Get-Mode { if (Test-Path -LiteralPath $Note) { Get-Content -LiteralPath $Note } }

function Test-AvecAdmin {
    $mode = Get-Mode
    if ($mode) { return $mode -ne 'sans-admin' }
    return [bool]((whoami /groups) -match 'S-1-5-32-544')  # le groupe Administrateurs, quelle que soit la langue
}

function Start-SansAdmin {
    if (Test-Serveur 1) { throw "Un serveur MP3 tourne déjà sur ce PC. Ferme sa fenêtre, puis relance ce fichier." }
    $python = Join-Path $Dossier '.venv\Scripts\pythonw.exe'
    $suite = "`"$(Join-Path $Dossier 'server_mp3.py')`" --garde"
    Set-Content -LiteralPath $Note -Value 'sans-admin'
    if (-not (Test-Path $Demarrage)) { New-Item $Demarrage | Out-Null }
    Set-ItemProperty -Path $Demarrage -Name $Tache -Value "`"$python`" $suite"
    Start-Process -FilePath $python -ArgumentList $suite -WorkingDirectory $Dossier
}

function Stop-SansAdmin {
    Remove-ItemProperty -Path $Demarrage -Name $Tache -ErrorAction SilentlyContinue
    Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" | Where-Object { "$($_.CommandLine)" -match [regex]::Escape($Dossier) } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 2
    Remove-Item -LiteralPath $Note
}

function Start-EnAdmin {
    $suite = "-NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $Dossier 'serveur_h24.ps1')`" $Action -Admin -Compte `"$Compte`" -Dossier `"$Dossier`""
    try { Start-Process powershell.exe -Verb RunAs -Wait -ArgumentList $suite }
    catch { throw "Windows a besoin de ton accord (Oui) pour continuer. Relance ce fichier et accepte." }
}

function Stop-Tache {
    if (Get-ScheduledTask -TaskName $Tache -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $Tache
        Unregister-ScheduledTask -TaskName $Tache -Confirm:$false
        Start-Sleep -Seconds 2
    }
}

function Register-Tache([bool]$SansSession) {
    $python = Join-Path $Dossier '.venv\Scripts\pythonw.exe'
    $lancer = New-ScheduledTaskAction -Execute $python -Argument "`"$(Join-Path $Dossier 'server_mp3.py')`" --h24" -WorkingDirectory $Dossier
    # Chaque minute, Windows relance le serveur s'il est arrêté ; s'il tourne déjà, il ne fait rien.
    $verifier = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 1)
    if ($SansSession) {
        $debut = New-ScheduledTaskTrigger -AtStartup
        $qui = New-ScheduledTaskPrincipal -UserId $Compte -LogonType S4U -RunLevel Limited
    } else {
        $debut = New-ScheduledTaskTrigger -AtLogOn -User $Compte
        $qui = New-ScheduledTaskPrincipal -UserId $Compte -LogonType Interactive -RunLevel Limited
    }
    # Sans limite de durée : par défaut, Windows arrête une tâche au bout de trois jours.
    $reglages = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero)
    Register-ScheduledTask -TaskName $Tache -Action $lancer -Trigger $debut, $verifier -Principal $qui -Settings $reglages -Force | Out-Null
    Start-ScheduledTask -TaskName $Tache
}

function Install-Serveur {
    if ($Admin) {
        Stop-Tache
        $mode = 'demarrage'
        try { Register-Tache $true; $ok = Test-Serveur 40 } catch { Write-Host $_; $ok = $false }
        if (-not $ok) {
            # Certains comptes ou versions de Python refusent de tourner avant l'ouverture de session.
            Stop-Tache
            $mode = 'session'
            Register-Tache $false
        }
        Set-Content -LiteralPath $Note -Value $mode
        return
    }
    $marque = Join-Path $Dossier 'derniere_maj.txt'
    $avant = Get-Mode
    if ($avant -eq 'sans-admin') { Stop-SansAdmin }
    New-Item -ItemType Directory -Force -Path $Dossier | Out-Null
    foreach ($f in 'server_mp3.py', 'requirements-mp3.txt', 'serveur_h24.ps1') { Copy-Item -LiteralPath (Join-Path $PSScriptRoot $f) -Destination $Dossier -Force }
    if (-not (Test-Path -LiteralPath $marque)) {
        $base = Find-Python
        Write-Host "1/2  Installation (une à trois minutes)..."
        & $base -m venv (Join-Path $Dossier '.venv')
        if ($LASTEXITCODE) { throw "Python n'a pas pu préparer le dossier $Dossier." }
        & (Join-Path $Dossier '.venv\Scripts\python.exe') -m pip install --quiet --disable-pip-version-check --upgrade -r (Join-Path $Dossier 'requirements-mp3.txt')
        if ($LASTEXITCODE) { throw "Installation impossible. Vérifie ta connexion Internet puis relance ce fichier." }
        Set-Content -LiteralPath $marque -Value (Get-Date -Format 'yyyy-MM-dd HH:mm')
    }
    if (Test-AvecAdmin) {
        Write-Host "2/2  Démarrage automatique : Windows va demander ton accord, réponds Oui."
        Write-Host "     Si tu n'as pas le mot de passe administrateur, réponds Non : ça marche aussi."
        if ($avant) { Remove-Item -LiteralPath $Note -ErrorAction SilentlyContinue }
        try { Start-EnAdmin }
        catch {
            if ($avant -in 'demarrage', 'session') { Set-Content -LiteralPath $Note -Value $avant; throw }
            Start-SansAdmin
        }
    } else {
        Write-Host "2/2  Démarrage automatique, sans droits administrateur."
        Start-SansAdmin
    }
    if (-not (Get-Mode) -or -not (Test-Serveur 40)) {
        throw "Le serveur ne répond pas. Envoie-moi le fichier $(Join-Path $Dossier 'journal.txt') s'il existe."
    }
    Write-Host ""
    Write-Host "C'est en marche : $Local" -ForegroundColor Green
    if ((Get-Mode) -ne 'demarrage') { Write-Host "Après un redémarrage du PC, il repart dès que tu ouvres ta session Windows." }
    else { Write-Host "Après un redémarrage du PC, il repart tout seul, même sans ouvrir ta session." }
    Write-Host ""
    Write-Host "Dernière étape, une seule fois : dans la page qui s'ouvre, connecte-toi puis touche « Relier ce PC »."
    Write-Host "Ensuite, tu peux télécharger depuis ton téléphone. Garde SERVEUR_H24_ARRETER.bat si tu veux désinstaller un jour."
    Start-Process "$Site/#pc"
}

function Remove-Serveur {
    if ($Admin) {
        Stop-Tache
        return
    }
    if (-not (Test-Path -LiteralPath (Join-Path $Dossier 'serveur_h24.ps1'))) { Write-Host "Le serveur n'est pas installé."; return }
    $avecAdmin = Test-AvecAdmin
    # Ce PC est d'abord délié du compte : le téléphone ne comptera plus sur lui.
    try { Invoke-WebRequest "$Local/compte" -Method Post -Body '{}' -Headers @{ Origin = $Site } -UseBasicParsing -TimeoutSec 5 | Out-Null; Start-Sleep -Seconds 3 } catch { }
    if ((Get-Mode) -eq 'sans-admin') { Stop-SansAdmin }
    if ($avecAdmin) {
        Write-Host "Windows va demander ton accord, réponds Oui."
        Start-EnAdmin
    }
    if (Test-Serveur 3) { throw "Le serveur tourne encore. Relance ce fichier et réponds Oui à Windows." }
    Remove-Item -LiteralPath $Dossier -Recurse -Force
    Write-Host "Le serveur est arrêté et désinstallé. Les MP3 déjà ajoutés au site restent." -ForegroundColor Green
}

try {
    if ($Action -eq 'installer') { Install-Serveur } else { Remove-Serveur }
} catch {
    Write-Host ""
    Write-Host $_.Exception.Message -ForegroundColor Yellow
    if ($Admin) { Start-Sleep -Seconds 8 }
    exit 1
}
