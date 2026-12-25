Para usar: renomeie este arquivo para iniciar_ponte_oculta.bat e de dois cliques nele.
Sobe a ponte do Forex (127.0.0.1:5555) sem deixar janela do cmd aberta.
Usa pythonw (sem console) e grava a saida em logs\ponte.log e logs\ponte.err.log.

@echo off
cd /d "C:\Users\Lucas\.config\freebuff-desktop\local-projects\136541f9-fcc1-4b51-854b-a41c700ff39f"
if not exist logs mkdir logs
"C:\Users\Lucas\AppData\Local\Programs\Python\Python312\pythonw.exe" -u core_engine\ponte_macos.py > logs\ponte.log 2> logs\ponte.err.log
exit
