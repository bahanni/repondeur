<#
    Installation de Responder H + VM Desk sur un PC neuf.

    Clic droit sur ce fichier > « Exécuter avec PowerShell », ou depuis un terminal :
        powershell -NoProfile -ExecutionPolicy Bypass -File install.ps1

    Le script vérifie les prérequis, crée l'environnement .venv, installe les dépendances
    de requirements.txt et pose les deux raccourcis. Il ne touche à rien hors de ce dossier
    et n'installe aucun logiciel tout seul : ce qui manque est signalé avec la commande
    exacte pour l'ajouter.
#>

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

$script:Bloquant = @()   # empêche l'application de démarrer
$script:Optionnel = @()  # seulement certaines fonctions sont perdues

function Write-Etape($texte) { Write-Host "`n== $texte" -ForegroundColor Cyan }
function Write-Ok($texte)    { Write-Host "   [ok]  $texte" -ForegroundColor Green }
function Write-Manque($texte, $commande, $bloquant = $true) {
    $couleur = if ($bloquant) { "Red" } else { "Yellow" }
    Write-Host "   [!]   $texte" -ForegroundColor $couleur
    if ($commande) { Write-Host "         -> $commande" -ForegroundColor DarkGray }
    if ($bloquant) { $script:Bloquant += $texte } else { $script:Optionnel += $texte }
}

Write-Host "Responder H - installation" -ForegroundColor White
Write-Host "Dossier : $PSScriptRoot" -ForegroundColor DarkGray

# ---------------------------------------------------------------- 1. Windows
Write-Etape "Systeme"
$os = Get-CimInstance Win32_OperatingSystem
if ($os.Caption -notmatch "Windows 1[01]") {
    Write-Manque "teste sur Windows 10 et 11 seulement (detecte : $($os.Caption))." $null $false
} else {
    Write-Ok "$($os.Caption), build $($os.BuildNumber)"
}

# ---------------------------------------------------------------- 2. Python
# Le code utilise la syntaxe « X | None » des annotations et match/case : 3.10 minimum,
# 3.12 est la version avec laquelle le projet tourne.
Write-Etape "Python 3.12 ou plus recent"
# « py -3.12 », « py -3 » puis « python » : le premier qui repond gagne.
$candidats = @(
    @{ Exe = "py";     Prefixe = @("-3.12") },
    @{ Exe = "py";     Prefixe = @("-3")    },
    @{ Exe = "python"; Prefixe = @()        }
)
$python = $null
foreach ($c in $candidats) {
    if (-not (Get-Command $c.Exe -ErrorAction SilentlyContinue)) { continue }
    $appel = @($c.Prefixe) + @("-c", "import sys; print('%d.%d' % sys.version_info[:2])")
    try { $sortie = (& $c.Exe @appel) } catch { continue }
    if ($LASTEXITCODE -eq 0 -and $sortie) { $python = $c; $python.Version = "$sortie".Trim(); break }
}
if (-not $python) {
    Write-Manque "Python introuvable." "winget install --id Python.Python.3.12 --source winget"
} elseif ([version]$python.Version -lt [version]"3.12") {
    Write-Manque "Python $($python.Version) trouve, 3.12 minimum demande." "winget install --id Python.Python.3.12 --source winget"
} else {
    Write-Ok "Python $($python.Version) ($($python.Exe) $($python.Prefixe -join ' '))"
    # tkinter : toute l'interface en depend. Absent si « tcl/tk » a ete decoche a l'installation.
    $appelTk = @($python.Prefixe) + @("-c", "import tkinter")
    try { & $python.Exe @appelTk | Out-Null } catch { }
    if ($LASTEXITCODE -ne 0) {
        Write-Manque "tkinter absent de cette installation de Python." "reinstalle Python en cochant « tcl/tk and IDLE »"
    } else {
        Write-Ok "tkinter present (interface graphique)"
    }
}

# ---------------------------------------------------------------- 3. Environnement .venv
Write-Etape "Environnement virtuel et dependances"
$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if ($script:Bloquant.Count -gt 0) {
    Write-Host "   (ignore : corrige d'abord les points ci-dessus)" -ForegroundColor DarkGray
} else {
    if (-not (Test-Path $venvPython)) {
        Write-Host "   creation de .venv..." -ForegroundColor DarkGray
        $appelVenv = @($python.Prefixe) + @("-m", "venv", ".venv")
        & $python.Exe @appelVenv
    }
    & $venvPython -m pip install --quiet --upgrade pip
    Write-Host "   installation de requirements.txt..." -ForegroundColor DarkGray
    & $venvPython -m pip install --quiet -r requirements.txt
    if ($LASTEXITCODE -eq 0) {
        $v = (& $venvPython --version).Trim()
        Write-Ok "$v, dependances installees"
    } else {
        Write-Manque "pip n'a pas pu installer toutes les dependances." "verifie la connexion reseau puis relance ce script"
    }
}

# ---------------------------------------------------------------- 4. Cles API
Write-Etape "Cle API"
if (Test-Path ".env") {
    $contenu = Get-Content ".env" -Raw
    if ($contenu -match 'GEMINI_API_KEY\s*=\s*\S') {
        Write-Ok "fichier .env present, cle Gemini renseignee"
    } else {
        Write-Manque "fichier .env present mais GEMINI_API_KEY est vide." "l'application la demandera au premier demarrage" $false
    }
} else {
    Copy-Item ".env.example" ".env"
    Write-Manque "fichier .env cree a partir de .env.example, sans cle." "https://aistudio.google.com/apikey (ou laisse l'app te la demander)" $false
}

# ---------------------------------------------------------------- 5. Audio
Write-Etape "Audio"
# soundcard capture la sortie du PC en WASAPI loopback : il faut un peripherique de lecture actif.
if ($script:Bloquant.Count -eq 0 -and (Test-Path $venvPython)) {
    $nb = 0
    try { $nb = [int]("" + (& $venvPython -c "import soundcard; print(len(soundcard.all_speakers()))")).Trim() } catch { }
    if ($nb -gt 0) {
        Write-Ok "$nb peripherique(s) de sortie : la capture du son du PC est possible"
    } else {
        Write-Manque "aucun peripherique de sortie audio actif." "branche un casque ou active le haut-parleur, puis relance" $false
    }
}

# ---------------------------------------------------------------- 6. VMware (VM Desk)
Write-Etape "VMware Workstation (seulement pour VM Desk)"
$vmrun = @("C:\Program Files\VMware\VMware Workstation\vmrun.exe",
           "C:\Program Files (x86)\VMware\VMware Workstation\vmrun.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($vmrun) {
    Write-Ok "trouve : $vmrun"
} else {
    Write-Manque "VMware Workstation absent : Responder H fonctionne, VM Desk non." "https://www.vmware.com/products/workstation-pro.html" $false
}

# ---------------------------------------------------------------- 7. Raccourcis
Write-Etape "Raccourcis"
if (Test-Path $venvPython) {
    $shell = New-Object -ComObject WScript.Shell
    $raccourcis = @(
        @{ Nom = "Responder H.lnk"; Args = "app.py";              Dossier = $PSScriptRoot;                          Icone = "assets\responder.ico" },
        @{ Nom = "VM Desk.lnk";     Args = "`"$PSScriptRoot\vmdesk\desk.py`""; Dossier = "$PSScriptRoot\vmdesk";     Icone = "assets\vmdesk.ico" }
    )
    foreach ($r in $raccourcis) {
        $chemin = Join-Path $PSScriptRoot $r.Nom
        $lnk = $shell.CreateShortcut($chemin)
        $lnk.TargetPath = Join-Path $PSScriptRoot ".venv\Scripts\pythonw.exe"   # pythonw : aucune fenetre noire
        $lnk.Arguments = $r.Args
        $lnk.WorkingDirectory = $r.Dossier
        $lnk.IconLocation = (Join-Path $PSScriptRoot $r.Icone) + ",0"
        $lnk.Description = [IO.Path]::GetFileNameWithoutExtension($r.Nom)
        $lnk.Save()
        Write-Ok $r.Nom
    }
}

# ---------------------------------------------------------------- Bilan
Write-Host ""
if ($script:Bloquant.Count -eq 0) {
    Write-Host "Installation terminee." -ForegroundColor Green
    Write-Host "Ouvre « Responder H » (raccourci dans ce dossier) pour demarrer." -ForegroundColor Green
} else {
    Write-Host "Installation incomplete : $($script:Bloquant.Count) point(s) a corriger." -ForegroundColor Red
    $script:Bloquant | ForEach-Object { Write-Host "  - $_" -ForegroundColor Red }
}
if ($script:Optionnel.Count -gt 0) {
    Write-Host "Fonctions partiellement disponibles :" -ForegroundColor Yellow
    $script:Optionnel | ForEach-Object { Write-Host "  - $_" -ForegroundColor Yellow }
}
Write-Host ""
