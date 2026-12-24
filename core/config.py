"""Constantes institucionais neutras do SIGEAC Tramitação (arquitetura em 3 camadas)."""

APP_NAME = "SIGEAC Tramitação"
APP_SUBTITLE = "Sistema Integrado de Gestão de Emergências Ambientais e Climáticas"
APP_VERSION = "v1.14"

LISTA_UFS = [
    "AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA", "MG", "MS", "MT",
    "PA", "PB", "PE", "PI", "PR", "RJ", "RN", "RO", "RR", "RS", "SC", "SE", "SP", "TO",
]

PERFIS_SIGEAC = [
    "Administrador",
    "Editor Regional",
    "Apoio / Terceirizado",
    "Visualização",
]

ESTADOS_INVESTIGACAO = [
    "0.Aguardando Revisão",
    "1.Investigação Não Iniciada",
    "2.Investigação Iniciada",
    "3.Relatório Recebido",
    "4.Instruído",
    "5.Arquivado",
    "6.OEMA/Arquivamento Direto",
]

ORIGENS_MARINHAS = {
    "Plataforma", "Embarcação", "Exsudação em Poço", "Mancha Órfã", "Feição Suspeita", "Fauna Oleada"
}

ORIGENS_TERRESTRES = {
    "Ferrovia", "Rodovia", "Duto", "Gasoduto", "Terminal/portos/ancoradouros/etc",
    "Armazenamento/depósito", "Barragem", "Indústria", "Posto de combustível", "Refinaria", "Outro(s)"
}

DEFAULT_GOV_PARAMS = {
    "prazo_1a_diligencia_dias": 30,
    "prazo_valvula_escape_dias": 45,
    "peso_dias_prio": 2.0,
    "peso_dias_nao_prio": 0.5,
    "periodo_meta_inicio": "2026-06-01",
    "periodo_meta_fim": "2027-05-31",
    "score_corte_medio": 4,
    "score_corte_alto": 7,
}
