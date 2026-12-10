@echo off
rem Envoie la fenetre "Responder H" sur le grand ecran (moniteur HP) et la maximise.
rem Double-clic suffit. Les parametres d'affichage de Windows ne sont pas touches.
rem
rem Pour une autre fenetre, passe un bout de son titre :
rem    Responder_sur_grand_ecran.bat "AI Studio"

set "CIBLE=%~1"
if "%CIBLE%"=="" set "CIBLE=Responder H"

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Sur_grand_ecran.ps1" "%CIBLE%"
timeout /t 3 >nul
