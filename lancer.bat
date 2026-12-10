@echo off
rem Repondeur H - lancement (installe les dependances au premier demarrage)
rem Ensuite, utilise le raccourci "Responder H" : il ouvre l'app sans aucune fenetre noire.
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Premiere installation, patiente quelques secondes...
    python -m venv .venv || (echo Python introuvable. Installe-le depuis https://www.python.org & pause & exit /b 1)
    ".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
    ".venv\Scripts\python.exe" -m pip install --quiet -r requirements.txt || (pause & exit /b 1)
)

rem Raccourci "Responder H.lnk" (pythonw = sans console) cree s'il manque
if not exist "Responder H.lnk" (
    powershell -NoProfile -ExecutionPolicy Bypass -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('%~dp0Responder H.lnk'); $s.TargetPath='%~dp0.venv\Scripts\pythonw.exe'; $s.Arguments='app.py'; $s.WorkingDirectory='%~dp0'; $s.IconLocation='%~dp0assets\responder.ico,0'; $s.Description='Responder H'; $s.Save()"
)
rem Raccourci "VM Desk.lnk" (ecrans, clavier/souris de la VM, reseau) cree s'il manque
if not exist "VM Desk.lnk" (
    powershell -NoProfile -ExecutionPolicy Bypass -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('%~dp0VM Desk.lnk'); $s.TargetPath='%~dp0.venv\Scripts\pythonw.exe'; $s.Arguments='\"%~dp0vmdesk\desk.py\"'; $s.WorkingDirectory='%~dp0vmdesk'; $s.IconLocation='%~dp0assets\vmdesk.ico,0'; $s.Description='VM Desk'; $s.Save()"
)

start "" ".venv\Scripts\pythonw.exe" app.py
