@echo off
rem Lance le miroir et accroche directement la fenetre dont le titre contient le mot donne.
rem Exemple :  Lancer_miroir.bat  "AI Studio"
rem Sans argument : le miroir s'ouvre vide, clic droit pour choisir la fenetre.
start "" "%~dp0RepondeurMirror.exe" %1
