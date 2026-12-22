# Integração Microsoft 365 (`SIGEAC v1.2`)

## Webhooks utilizados
- **Reaproveitados do SisPNAPA:** `URL_FLOW_EQUIPES`, `URL_FLOW_UNIDADES`, `URL_FLOW_OTP` (header `X-SisPNAPA-Key`).
- **Novos do SIGEAC Tramitação:**
  1. `URL_FLOW_INCIDENTES`: CRUD + lotes (40 itens) + paginação `$skiptoken` na lista `SIGEAC_Incidentes` (criar índices em `Title`, `UFUnidade`, `EstadoInvestigacao`, `NumeroSIEMA` e `DataIncidente` por causa do limiar de **5.000 itens** do SharePoint).
  2. `URL_FLOW_ARQUIVOS`: leitura/escrita allowlisted da biblioteca `/SIGEAC/` (`biblioteca_nacional/` e `unidades/<UF>/`), validando `UF` nas 27 siglas, bloqueando `..` e `\`, permitindo apenas `.json`, `.html` e `.txt` (limite prático ~70–80 MB Base64 / 100 MB HTTP).

O passo a passo completo está em `subir_no_sharepoint/LEIAME_SHAREPOINT_E_POWER_AUTOMATE.md`.
