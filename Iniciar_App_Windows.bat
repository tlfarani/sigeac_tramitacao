@echo off
title SIGEAC Tramitacao v1.3 - Ibama
echo ============================================================
echo   Iniciando SIGEAC Tramitacao v1.3 (SharePoint Live / Local)
echo ============================================================
if exist ".venv\Scripts\activate.bat" (
    call .venv\Scripts\activate.bat
) else (
    echo Criando ambiente virtual Python local...
    python -m venv .venv
    call .venv\Scripts\activate.bat
    pip install -r requirements.txt
)
if not exist ".streamlit\secrets.toml" (
    echo [AVISO] .streamlit\secrets.toml nao encontrado. Iniciando em MODO LOCAL OFFLINE.
    set SIGEAC_LOCAL_MODE=1
)
echo Abrindo navegador em http://localhost:8501 ...
streamlit run app.py --server.address 0.0.0.0 --server.port 8501
pause
