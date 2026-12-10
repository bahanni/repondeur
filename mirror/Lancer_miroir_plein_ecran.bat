@echo off
rem Lance le miroir DIRECTEMENT en plein ecran sur l'ecran secondaire,
rem accroche a la fenetre dont le titre contient le mot donne.
rem
rem Exemple :  Lancer_miroir_plein_ecran.bat "AI Studio"
rem Sans argument : plein ecran, puis clic droit pour choisir la fenetre.
start "" "%~dp0RepondeurMirror.exe" %1 /fs
