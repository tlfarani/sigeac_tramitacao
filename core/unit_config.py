"""Carregador multi-UF de configurações de unidade (Camada 3: /SIGEAC/unidades/<UF>/config.json)."""

import copy
from typing import Any, Dict, Optional

DEFAULT_UNIT_CONFIG: Dict[str, Any] = {
    "schema_version": "1.0",
    "uf": "SP",
    "sigla_unidade": "NUPAEM",
    "divisao_superior": "Dipam",
    "superintendencia": "Superintendência do Ibama",
    "endereco_unidade": "[Configurar endereço em /SIGEAC/unidades/<UF>/config.json]",
    "email_unidade": "emergenciasambientais@ibama.gov.br",
    "email_sede": "emergenciasambientais.sede@ibama.gov.br",
    "prefixo_id": "SGC",
    "jurisdicoes_sede": [],
    "bacias_jurisdicao": [],
    "redirecionamento_bacias": {},
    "oema_sigla": "OEMA",
    "oema_portal_url": "",
    "blocos_assinatura": {
        "superior": {"id": "", "nome": "Bloco Divisão Superior"},
        "unidade": {"id": "", "nome": "Bloco NUPAEM"},
    },
    "contatos_externos": {
        "marinha_capitania": "Capitania dos Portos da jurisdição",
        "marinha_email": "",
        "funai_emails": "",
    },
    "equipe_padrao": {
        "responsavel_nome": "RESPONSÁVEL PELO NUPAEM",
        "responsavel_cargo": "Responsável pelo NUPAEM",
        "apoio_nome": "Apoio Administrativo",
        "apoio_cargo": "Apoio Administrativo",
        "fauna_responsavel": "Servidor Designado",
    },
    "distribuicao_finais_sei": {},
    "processos_consolidados_ids": [],
    "templates_locais_email": [],
    "templates_locais_sei": [],
    "blocos_locais_produto": [],
    "blocos_locais_bacia": [],
    "governanca": {
        "prazo_1a_diligencia_dias": 30,
        "prazo_valvula_escape_dias": 45,
        "peso_dias_prio": 2.0,
        "peso_dias_nao_prio": 0.5,
        "periodo_meta_inicio": "2026-06-01",
        "periodo_meta_fim": "2027-05-31",
    },
}


def deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def build_unit_config(uf: str, loaded_json: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Mescla o config.json vindo do SharePoint/local sobre o schema neutro padrão."""
    uf_clean = str(uf or "SP").strip().upper() or "SP"
    cfg = copy.deepcopy(DEFAULT_UNIT_CONFIG)
    cfg["uf"] = uf_clean
    cfg["sigla_unidade"] = f"NUPAEM-{uf_clean}"
    cfg["prefixo_id"] = f"SGC-{uf_clean}"
    cfg["jurisdicoes_sede"] = [uf_clean.lower()]
    if isinstance(loaded_json, dict):
        cfg = deep_merge(cfg, loaded_json)
    return cfg
