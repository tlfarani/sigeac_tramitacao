# 🛡️ SIGEAC Tramitação (v1.7 — SharePoint Live + 3 Camadas)

Módulo de **Triagem, Gestão de Risco, Andamento, KPIs de Tramitação e Minutas SEI** do **SIGEAC** (*Sistema Integrado de Gestão de Emergências Ambientais e Climáticas*), integrado diretamente às **SharePoint Lists** e à autenticação unificada do **SisPNAPA**.

## Novidades da v1.3
- **SharePoint Live CRUD em todas as abas (`SIGEAC_Incidentes`):** Triagem (`Upsert`), Andamento/Edição (`Upsert` + Patch Delta em memória), Exclusão (Admin), Laudo Modular (item `2.5` dinâmico), KPIs, Mapa e Metas GDAEM leem e gravam direto na lista `SIGEAC_Incidentes` via `URL_FLOW_INCIDENTES` (com fallback automático para SQLite em `SIGEAC_LOCAL_MODE=1`).
- **Nova coluna `DataRelatorioRecebido` + Autos de Infração flat (53 colunas):** 1 única lista no SharePoint sustenta todos os KPIs, Metas Individuais (Meta 1, Meta 2 e Autos) e SLA por empresa.
- **KPIs de Tramitação (substituindo o Relatório Trimestral fixo):** Triagem interna, Espera externa, Instrução Técnica, Ciclo Total (Prioritário vs. Não Prioritário), Envelhecimento do Estoque (`0–30d`, `31–60d`, `61–180d`, `>180d`), Ranking de Produtos & Volumes e Taxa de Resposta por Empresa (insumo DILIC), além de botão **Gerar Resumo do Período (Excel 4 abas)** com mascaramento LGPD.
- **Zero abas acessórias no SharePoint:** `jurisdicoes.json` e `vocabulario.json` carregam direto de `/Aplicativos/SIGEAC/unidades/<UF>/` via `URL_FLOW_ARQUIVOS`.
- **`scripts/migrar_planilha.py` v1.3:** resgata coordenadas DMS de `Distancia Costa`/`Lat_Lon_Todos_Siemas`, limpa `Tabela de Situações`, gera `jurisdicoes.json`, `vocabulario.json` e `SIGEAC_Incidentes_CargaInicial.xlsx` pronto para **"Nova Lista → A partir do Excel"**.

## Novidades da v1.7
- **Motor espacial terrestre (`core/geo_terrestre.py`):** consulta sob demanda os GeoParquets do **ViaPrev** diretamente do GitHub (com cache em `/tmp/viaprev_cache/`, suporte a repositório privado e fallback automático para Git LFS) usando filtro `bbox` leve (±0,05°), calculando automaticamente o nível Geo (0 a 4) na Triagem (Terras Indígenas, UCs de Proteção Integral/ZA/APA, Hidrografia ANA por UF, Áreas de Risco CPRM e Pátios Ferroviários).
