@echo off
rem Affiche Repondeur H sur LES DEUX ecrans :
rem   - la vraie fenetre part sur le grand ecran (HP), maximisee
rem   - le miroir s'ouvre tout seul sur l'autre ecran (le portable)
rem
rem Tu peux lancer ce fichier AVANT d'ouvrir Repondeur H :
rem le miroir attend la fenetre pendant 3 minutes et s'accroche des qu'elle apparait.
rem
rem Autre fenetre ? passe un bout de son titre :  Les_deux_ecrans.bat "AI Studio"

set "CIBLE=%~1"
if "%CIBLE%"=="" set "CIBLE=Responder H"

echo Cible : %CIBLE%
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Sur_grand_ecran.ps1" "%CIBLE%"
start "" "%~dp0RepondeurMirror.exe" "%CIBLE%"
timeout /t 3 >nul
