@echo off
rem Lanza una búsqueda completa. Pensado para el Programador de tareas de Windows.
cd /d "%~dp0"
if not exist data mkdir data
".venv\Scripts\python.exe" -m jobhunt buscar >> data\buscar.log 2>&1
