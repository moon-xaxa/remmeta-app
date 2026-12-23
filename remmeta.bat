@echo off
rem Startet das remmeta-Fenster ohne Konsole. Dateien/Ordner koennen auf diese .bat gezogen werden.
rem -P: keine Module aus dem aktuellen Ordner laden.
rem (pythonw.exe statt remmeta.exe: die von pip erzeugte .exe blockiert Smart App Control.)
start "" "%~dp0.venv\Scripts\pythonw.exe" -P -m remmeta app %*
