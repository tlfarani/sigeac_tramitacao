# 🛡️ SIGEAC Tramitação (v1.2 — Arquitetura em 3 Camadas)

Módulo de **Triagem, Gestão de Risco, Controle de SLA e Minutas SEI** do **SIGEAC** (*Sistema Integrado de Gestão de Emergências Ambientais e Climáticas*), projetado para operação **multi-UF** sem engessar outras unidades nas regras ou modelos de SP.

## Arquitetura em 3 Camadas
1. **Núcleo Comum (`subir_no_github/` — este repositório):** código Python, autenticação unificada com o SisPNAPA (`core/auth.py` com PBKDF2, OTP CSPRNG e RBAC de 4 perfis), parser ZIP/PDF do SEI, motor de risco duplo (Lei nº 9.966/2000 + ONU/GHS), roteador declarativo genérico (`core/router.py`), mapa Plotly offline, `onu_ghs.csv` e arquivos `.example`. **Zero dados reais, zero regras hardcoded de SP, zero `.db`/`.xlsx`/`.pdf`.**
2. **Biblioteca Técnica de Referência (`biblioteca_nacional/` no SharePoint — opt-in):** modelos federais reaproveitáveis (`M09`, `M12`–`M17`), `licencas_federais.json`, blocos fatiados por **Produto** e por **Bacia/Bioma** indexados por `catalogo_biblioteca.json`. Outra UF adota como referência ou clona para sua pasta sem afetar o original.
3. **Pacote da Unidade (`unidades/<UF>/` no SharePoint):** `config.json`, `fluxos.json` (regras declarativas exclusivas da UF; se ausente/inativo, o app abre em **Modo Livre**), `blocos_local/` e `templates/` locais.

## Como publicar e testar
1. Suba o conteúdo de `subir_no_github/` para o GitHub e conecte ao Streamlit Cloud (ver `.streamlit/secrets.toml.example`).
2. Arraste `subir_no_sharepoint/SIGEAC/` para a Biblioteca de Documentos do SharePoint e siga `LEIAME_SHAREPOINT_E_POWER_AUTOMATE.md` para criar `URL_FLOW_INCIDENTES` e `URL_FLOW_ARQUIVOS`.
3. **Teste rápido offline (sem SharePoint):**
   ```bash
   python3 -m venv .venv && source .venv/bin/activate
   pip install -r requirements.txt
   SIGEAC_LOCAL_MODE=1 SIGEAC_DATA_DIR="../subir_no_sharepoint/SIGEAC" streamlit run app.py
