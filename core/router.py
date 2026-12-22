"""
Motor genérico de roteamento declarativo do SIGEAC Tramitação (v1.2).
ZERO regras específicas de SP (ou de qualquer UF) no código Python!
As regras são lidas de /SIGEAC/unidades/<UF>/fluxos.json.
Se a unidade não tiver fluxos.json ativo, opera automaticamente em 'MODO_LIVRE' (Só Biblioteca Técnica).
"""

import re
import unicodedata
from typing import Any, Dict, List, Optional


def _norm(txt: Any) -> str:
    s = unicodedata.normalize("NFKD", str(txt or "")).encode("ASCII", "ignore").decode("ASCII")
    return " ".join(s.lower().strip().split())


def _ultimo_digito_sei(processo_sei: str) -> str:
    digits = re.findall(r"\d", str(processo_sei or ""))
    return digits[-1] if digits else ""


def _resolver_servidor_final(processo_sei: str, unit_cfg: Dict[str, Any]) -> str:
    d = _ultimo_digito_sei(processo_sei)
    dist = unit_cfg.get("distribuicao_finais_sei") or {}
    resp = (unit_cfg.get("equipe_padrao") or {}).get("responsavel_nome", "Responsável pelo NUPAEM")
    return str(dist.get(d, resp))


def _match_condicoes(quando: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    """Avalia todas as condições do bloco 'quando' (AND entre chaves)."""
    if not quando:
        return True

    if "licenciamento_in" in quando:
        permitidos = {_norm(x) for x in quando["licenciamento_in"]}
        if _norm(ctx["licenciamento"]) not in permitidos:
            return False

    if "origem_eq" in quando:
        if _norm(ctx["origem"]) != _norm(quando["origem_eq"]):
            return False

    if "origem_in" in quando:
        origs = {_norm(x) for x in quando["origem_in"]}
        if _norm(ctx["origem"]) not in origs:
            return False

    if "bacia_contem" in quando:
        if _norm(quando["bacia_contem"]) not in _norm(ctx["bacia"]):
            return False

    if "prioritario" in quando:
        if bool(ctx["prioritario"]) != bool(quando["prioritario"]):
            return False

    for flag in ("sinal_exsudacao", "sinal_mancha_orfa", "sinal_fauna_oleada", "sinal_vandalismo"):
        if flag in quando and bool(ctx[flag]) != bool(quando[flag]):
            return False

    # Match empresa por CNPJ prefixo OU substring (OR se ambos presentes)
    has_cnpj_rule = "empresa_cnpj_prefixo" in quando
    has_name_rule = "empresa_contem" in quando
    if has_cnpj_rule or has_name_rule:
        cnpj_ok = False
        name_ok = False
        if has_cnpj_rule:
            pref = re.sub(r"\D", "", str(quando["empresa_cnpj_prefixo"]))
            cnpj_dig = re.sub(r"\D", "", str(ctx["cnpj"]))
            cnpj_ok = bool(pref and cnpj_dig.startswith(pref))
        if has_name_rule:
            termo = _norm(quando["empresa_contem"])
            name_ok = bool(termo and termo in _norm(ctx["empresa"]))
        if not (cnpj_ok or name_ok):
            return False

    if "municipio_in" in quando:
        mun_norm = _norm(ctx["municipio"])
        muns = [_norm(m) for m in quando["municipio_in"] if _norm(m)]
        if not mun_norm or not any(m in mun_norm or mun_norm == m for m in muns):
            return False

    if "eh_sede_uf" in quando:
        if bool(ctx["eh_sede_uf"]) != bool(quando["eh_sede_uf"]):
            return False

    return True


def _formatar_texto_seguro(texto: str, fmt_vars: Dict[str, Any]) -> str:
    try:
        return str(texto).format(**fmt_vars)
    except Exception:
        return str(texto)


def route_incident(
    inc: Dict[str, Any],
    risk: Dict[str, Any],
    unit_cfg: Optional[Dict[str, Any]] = None,
    fluxos_cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Executa as regras declarativas de fluxos.json em ordem crescente de 'ordem'.
    Se não houver fluxos.json ativo, retorna 'MODO_LIVRE' (triagem + risco + biblioteca opt-in).
    """
    cfg = unit_cfg or {}
    uf = str(cfg.get("uf", "")).upper()
    sigla = cfg.get("sigla_unidade", f"NUPAEM-{uf}" if uf else "NUPAEM")
    eq = cfg.get("equipe_padrao") or {}
    resp_nome = eq.get("responsavel_nome", f"Responsável pelo {sigla}")
    apoio_nome = eq.get("apoio_nome", "Apoio Administrativo")
    fauna_srv = eq.get("fauna_responsavel", resp_nome)
    oema = cfg.get("oema_sigla", "OEMA")
    oema_url = cfg.get("oema_portal_url", "")
    funai_emails = (cfg.get("contatos_externos") or {}).get("funai_emails", "")
    blocos = cfg.get("blocos_assinatura") or {}
    prazo_padrao = int((cfg.get("governanca") or {}).get("prazo_1a_diligencia_dias", 30))

    origem = str(inc.get("origem") or "").strip()
    jurisdicao = str(inc.get("jurisdicao") or "").strip()
    sedes_norm = {_norm(s) for s in (cfg.get("jurisdicoes_sede") or [])}
    sedes_norm.add("")
    if uf:
        sedes_norm.add(_norm(uf))
    eh_sede_uf = _norm(jurisdicao) in sedes_norm

    processo = str(inc.get("processo_origem_sei") or inc.get("processo_sei") or "").strip()
    srv_final = _resolver_servidor_final(processo, cfg)

    ctx = {
        "licenciamento": str(inc.get("licenciamento") or "Federal").strip(),
        "origem": origem,
        "bacia": str(inc.get("bacia") or "").strip(),
        "prioritario": risk.get("prioridade") == "Prioritário",
        "sinal_exsudacao": bool(inc.get("sinal_exsudacao")) or origem == "Exsudação em Poço",
        "sinal_mancha_orfa": bool(inc.get("sinal_mancha_orfa")) or origem in {"Mancha Órfã", "Feição Suspeita"},
        "sinal_fauna_oleada": bool(inc.get("sinal_fauna_oleada")) or origem == "Fauna Oleada",
        "sinal_vandalismo": bool(inc.get("sinal_vandalismo")) or "vandalismo" in _norm(inc.get("causa_1")),
        "cnpj": str(inc.get("cnpj") or "").strip(),
        "empresa": str(inc.get("empresa") or "").strip(),
        "municipio": str(inc.get("municipio") or "").strip(),
        "eh_sede_uf": eh_sede_uf,
    }

    regras_raw: List[Dict[str, Any]] = []
    if fluxos_cfg and fluxos_cfg.get("ativo", False):
        regras_raw = list(fluxos_cfg.get("regras") or [])

    if not regras_raw:
        return {
            "fluxo_id": "MODO_LIVRE",
            "fluxo_nome": "Modo Livre — Só Triagem, Risco e Biblioteca Técnica",
            "modo_livre": True,
            "marcadores_sei": [origem] if origem else [],
            "email_modelo": None,
            "despachos": [],
            "bloco_assinatura": (blocos.get("unidade") or {}).get("nome", f"Bloco {sigla}"),
            "atribuicao_sugerida": "A definir pela unidade",
            "prazo_dias": prazo_padrao,
            "alertar_chefe": ctx["prioritario"],
            "acoes": [
                "Esta unidade não possui fluxos.json ativo — nenhuma regra de outra UF foi imposta.",
                "Classificação de risco calculada normalmente; escolha livremente os modelos na aba Minutas SEI ou Laudo Modular.",
                "Para adotar fluxos próprios, edite /SIGEAC/unidades/<UF>/fluxos.json (ou clone o de outra UF).",
            ],
        }

    regras_ord = sorted(regras_raw, key=lambda r: int(r.get("ordem", 999)))
    for regra in regras_ord:
        if not _match_condicoes(regra.get("quando") or {}, ctx):
            continue
        ac = regra.get("acao") or {}
        bloco_key = ac.get("bloco_key", "unidade")
        bloco_obj = blocos.get(bloco_key) or blocos.get("unidade") or {}
        bloco_nome = bloco_obj.get("nome", f"Bloco {sigla}")
        bloco_id = bloco_obj.get("id", "")
        prazo_val = prazo_padrao if ac.get("prazo_dias") is None else int(ac.get("prazo_dias", 0))

        at_tipo = str(ac.get("atribuicao_tipo", "responsavel"))
        if at_tipo == "apoio":
            atribuicao = apoio_nome
        elif at_tipo == "fauna":
            atribuicao = fauna_srv
        elif at_tipo == "final_sei":
            atribuicao = srv_final
        elif at_tipo == "ut_jurisdicao":
            atribuicao = f"UT-{jurisdicao}" if jurisdicao else resp_nome
        elif at_tipo == "texto":
            atribuicao = str(ac.get("atribuicao_valor", resp_nome))
        else:
            atribuicao = resp_nome

        fmt_vars = {
            "uf": uf,
            "sigla_unidade": sigla,
            "origem": origem or "Acidente Ambiental",
            "jurisdicao": jurisdicao or uf,
            "responsavel": resp_nome,
            "apoio": apoio_nome,
            "fauna": fauna_srv,
            "servidor": srv_final,
            "prazo_dias": prazo_val,
            "oema": oema,
            "oema_url": oema_url,
            "bloco": bloco_nome,
            "bloco_id": bloco_id,
            "processo_consolidado": ac.get("processo_consolidado", ""),
            "funai_emails": funai_emails,
        }

        return {
            "fluxo_id": str(regra.get("fluxo_id", regra.get("id", "REGRA"))),
            "fluxo_nome": _formatar_texto_seguro(regra.get("fluxo_nome", "Fluxo Configurado"), fmt_vars),
            "modo_livre": False,
            "marcadores_sei": [_formatar_texto_seguro(m, fmt_vars) for m in (ac.get("marcadores_sei") or [])],
            "email_modelo": ac.get("email_modelo"),
            "despachos": list(ac.get("despachos") or []),
            "bloco_assinatura": f"{bloco_nome} ({bloco_id})" if bloco_id else bloco_nome,
            "processo_consolidado": ac.get("processo_consolidado", ""),
            "emails_override": ac.get("emails_override", ""),
            "estado_forcado": ac.get("estado_forcado", ""),
            "atribuicao_sugerida": atribuicao,
            "prazo_dias": prazo_val,
            "alertar_chefe": bool(ac.get("alertar_chefe", False)),
            "acoes": [_formatar_texto_seguro(a, fmt_vars) for a in (ac.get("acoes") or [])],
        }

    # Nenhuma regra casou -> fallback Modo Livre seguro
    return {
        "fluxo_id": "SEM_REGRA",
        "fluxo_nome": "Nenhuma regra local correspondente — Avaliação Manual",
        "modo_livre": True,
        "marcadores_sei": [origem] if origem else [],
        "email_modelo": None,
        "despachos": [],
        "bloco_assinatura": (blocos.get("unidade") or {}).get("nome", f"Bloco {sigla}"),
        "atribuicao_sugerida": resp_nome,
        "prazo_dias": prazo_padrao,
        "alertar_chefe": True,
        "acoes": ["Alertar o responsável pela unidade para definir o encaminhamento adequado."],
    }
