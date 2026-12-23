"""Motor Duplo de Gestão de Risco (v1.9): Marinho (Lei 9.966/2000) e Terrestre Híbrido (Foco no Risco Real)."""

import csv
import os
from typing import Any, Dict, List, Optional, Tuple
from core.config import ORIGENS_MARINHAS

ONU_CSV_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "onu_ghs.csv")

LIMITES_9966_M3 = {
    "A": 0.1,
    "Nociva - Bioacumulativa": 0.1,
    "Não Cadastrado": 0.1,
    "Inconclusivo": 0.1,
    "Sem Informação": 0.1,
    "B": 0.5,
    "Nociva - Não Bioacumulativa": 0.5,
    "C": 1.0,
    "D": 2.5,
    "Não Nociva - Bioacumulativa": 2.5,
    "OS": 12.5,
    "Não se Aplica": 12.5,
    "Não Perigoso": 12.5,
    "Não Nociva - Não Bioacumulativa": 12.5,
}

FATOR_PROFUNDIDADE = {
    "0-500": 1.0,
    "Sem Informação": 1.0,
    "501 - 1000": 24.04 / 55.27,
    "1001 - 1500": 15.64 / 55.27,
    "1501 - 2000": 10.63 / 55.27,
    "2001 - 2500": 9.57 / 55.27,
}

# Matriz Terrestre Híbrida (v1.9 — Foco no Risco Real):
# Limiar base (solo comum, geo 0–1, fora de contenção) dividido pelo fator espacial (geo 2: ÷2 | geo 3: ÷5 | geo 4: ÷10)
LIMITES_TERRESTRES_M3 = {4: 0.5, 3: 10.0, 2: 40.0, 1: 150.0}
LIMITES_TERRESTRES_T = {4: 5.0, 3: 25.0, 2: 100.0, 1: 400.0}
FATOR_ESPACIAL_TERRESTRE = {0: 1.0, 1: 1.0, 2: 2.0, 3: 5.0, 4: 10.0}


def load_onu_table() -> Dict[str, Dict[str, Any]]:
    table = {}
    if os.path.exists(ONU_CSV_PATH):
        with open(ONU_CSV_PATH, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                table[row["nro_onu"].strip()] = {
                    "nro_onu": row["nro_onu"].strip(),
                    "nome_produto": row["nome_produto"],
                    "classe_onu": row["classe_onu"],
                    "frases_ghs": row["frases_ghs"],
                    "score_terrestre": int(row["score_terrestre"]),
                    "gatilho_direto": bool(int(row["gatilho_direto"])),
                    "observacao": row["observacao"],
                }
    return table


def _classificar_produto_terrestre(
    produto_nome: str,
    onu_clean: str,
    onu_info: Optional[Dict[str, Any]],
    cls_onu: str,
    ghs_up: str,
    classe_9966: str = "",
) -> Tuple[int, str, bool]:
    """
    Retorna (s_prod [1..4], justificativa, gatilho_classe_critica).
    Ordem de prioridade:
      1) ONU oficial (onu_ghs.csv)
      2) Classe ONU / GHS informada
      3) Palavras-chave saneadas (sem falso positivo em 'coque verde' / 'óleo vegetal')
      4) Fallback opcional pela coluna legada ClassePerigo9966 (quando texto vazio/genérico)
    """
    nome_low = (produto_nome or "").lower().strip()
    c9 = (classe_9966 or "").strip()

    if onu_info:
        sp = int(onu_info["score_terrestre"])
        ghs_eff = ghs_up or onu_info["frases_ghs"].upper()
        return (
            sp,
            f"Produto ONU {onu_clean} ({onu_info['nome_produto']}, Classe {cls_onu}, GHS {ghs_eff or 'N/I'}): {sp} pts.",
            bool(onu_info["gatilho_direto"]),
        )

    if cls_onu.startswith(("1", "2.3", "6.1", "7")) or any(h in ghs_up for h in ("H400", "H410", "H300", "H310", "H330")):
        return (
            4,
            f"Classe ONU '{cls_onu}' / GHS '{ghs_up}' de alta periculosidade: 4 pts.",
            cls_onu.startswith(("1", "2.3", "6.1", "7")),
        )

    # Exclusões explícitas antes de palavras-chave perigosas (evita falso positivo em 'Coque verde de petróleo' e 'Óleo vegetal')
    if any(k in nome_low for k in (
        "coque verde", "óleo vegetal", "oleo vegetal", "soja", "milho", "açúcar", "acucar",
        "celulose", "brita", "rocha fosf", "grão", "grao", "farelo", "cloreto de pot",
        "carbonato de c", "cimento", "vinhaça", "vinhaca",
    )):
        return 1, f"Granel/carga não perigosa ('{produto_nome}'): 1 pt.", False

    if any(k in nome_low for k in ("amianto", "condensado de gás", "condensado de gas")):
        return 4, f"Substância crítica/tóxica ('{produto_nome}'): 4 pts.", True

    if any(k in nome_low for k in (
        "diesel", "gasolina", "ácido", "acido", "soda", "hidróxido", "hidroxido",
        "hipoclorito", "agrotóxico", "agrotoxico", "petróleo", "petroleo", "querosene",
        "solvente", "vlsfo", "mf-380", "combustível marítimo", "combustivel maritimo",
        "piche", "olefina", "hexeno", "metanol", "produto oleoso",
    )):
        if "fosfórico" in nome_low or "fosforico" in nome_low or "acético" in nome_low or "acetico" in nome_low:
            return 3, f"Corrosivo moderado ('{produto_nome}'): 3 pts.", False
        return 4, f"Produto '{produto_nome}' enquadrado como perigoso/oleoso crítico: 4 pts.", False

    if cls_onu.startswith(("2.1", "3", "4", "5", "8")) or "H411" in ghs_up or any(k in nome_low for k in (
        "etanol", "álcool", "alcool", "enxofre", "nitrato", "glp", "gnc",
        "tinta", "pintura", "água oxigenada", "agua oxigenada",
    )):
        return 3, f"Produto '{produto_nome}' (inflamável/corrosivo/oxidante moderado): 3 pts.", False

    # Fallback para registros históricos sem ONU e com nome vazio/genérico
    if c9 in {"A", "Nociva - Bioacumulativa"}:
        return 4, f"Classificação legada '{c9}' (sem ONU): 4 pts.", False
    if c9 in {"B", "C", "Nociva - Não Bioacumulativa"}:
        return 3, f"Classificação legada '{c9}' (sem ONU): 3 pts.", False
    if c9 in {"OS", "Não Nociva - Não Bioacumulativa", "Não Perigoso"}:
        return 1, f"Classificação legada '{c9}' (sem ONU): 1 pt.", False

    return 2, f"Óleo lubrificante/Classe 9 leve ou produto sem FDS/ONU ('{produto_nome or 'N/I'}'): 2 pts (precaução).", False


def evaluate_marine_risk(
    origem: str,
    validacao: str,
    classe_9966: str,
    quantidade_m3: float,
    profundidade: str = "0-500",
    dist_costa_km: Optional[float] = None,
    sinal_exsudacao: bool = False,
) -> Dict[str, Any]:
    """Replica e aprimora a fórmula da aba Teste_Prioridade (Lei 9.966/2000)."""
    justificativas = []

    if sinal_exsudacao or origem == "Exsudação em Poço":
        return {
            "motor": "Marinho (Lei 9.966/2000)",
            "prioridade": "Prioritário",
            "nivel_risco": "Nível 3 - Prioritário (Exsudação)",
            "score": 10.0,
            "gatilhos": ["Sinalização técnica de possível Exsudação em Poço (Fluxo 4 obrigatório)."],
            "justificativas": ["Exsudações em poços sempre exigem acompanhamento direto do responsável pelo NUPAEM."],
        }

    if origem in {"Mancha Órfã", "Feição Suspeita"}:
        return {
            "motor": "Marinho (Lei 9.966/2000)",
            "prioridade": "Prioritário",
            "nivel_risco": "Nível 3 - Prioritário (Mancha/Feição)",
            "score": 9.0,
            "gatilhos": [f"Origem '{origem}' classificada como prioritária por protocolo."],
            "justificativas": ["Requer investigação de autoria e acompanhamento direto (Fluxo 3)."],
        }

    if (validacao or "").strip().lower() == "não validado":
        return {
            "motor": "Marinho (Lei 9.966/2000)",
            "prioridade": "Não Prioritário",
            "nivel_risco": "Nível 1 - Não Validado",
            "score": 1.0,
            "gatilhos": [],
            "justificativas": ["Comunicado SIEMA Não Validado pela CENEAC."],
        }

    lim_base = LIMITES_9966_M3.get((classe_9966 or "Sem Informação").strip(), 0.1)
    fator_prof = FATOR_PROFUNDIDADE.get((profundidade or "0-500").strip(), 1.0)
    fator_costa = 10.0 if (dist_costa_km is not None and dist_costa_km <= 50.0) else 1.0
    limiar = (lim_base / fator_prof) / fator_costa

    qtd = float(quantidade_m3 or 0.0)
    eh_prio = qtd > limiar
    justificativas.append(
        f"Classe Lei 9.966: '{classe_9966}' (base {lim_base} m³) | Profundidade: {profundidade} (fator {fator_prof:.2f}) | "
        f"Distância costa: {dist_costa_km if dist_costa_km is not None else 'N/I'} km (div {int(fator_costa)}x) → Limiar: {limiar:.4f} m³ vs. Declarado: {qtd:.4f} m³."
    )

    return {
        "motor": "Marinho (Lei 9.966/2000)",
        "prioridade": "Prioritário" if eh_prio else "Não Prioritário",
        "nivel_risco": "Nível 3 - Prioritário" if eh_prio else "Nível 2 - Não Prioritário (Força Tarefa)",
        "score": round(min(10.0, (qtd / max(limiar, 1e-6)) * 5.0), 2) if eh_prio else round(min(4.9, (qtd / max(limiar, 1e-6)) * 4.0), 2),
        "gatilhos": [f"Volume ({qtd} m³) excede o limiar calculado ({limiar:.4f} m³)."] if eh_prio else [],
        "justificativas": justificativas,
    }


def evaluate_terrestrial_risk(
    origem: str,
    produto_nome: str,
    nro_onu: str = "",
    classe_onu: str = "",
    frases_ghs: str = "",
    quantidade: float = 0.0,
    unidade: str = "m3",
    contido_impermeavel: bool = False,
    ambiente_sensivel: str = "Solo",
    geo_nivel: int = 1,
    reincidencia_5km: bool = False,
    atraso_comunicacao_24h: bool = False,
    omissao_ou_recusa: bool = False,
    explosao_incendio: bool = False,
    obito_evacuacao_abastecimento: bool = False,
    cetesb_atuou: bool = False,
    classe_9966: str = "",
) -> Dict[str, Any]:
    """
    Matriz Terrestre Híbrida v1.9 ('Foco no Risco Real'):
      - Limiares base (geo 0–1): Cl.4 = 0,5 m³|5 t | Cl.3 = 10 m³|25 t | Cl.2 = 40 m³|100 t | Cl.1 = 150 m³|400 t
      - Fator espacial ViaPrev:  geo 0–1 = ÷1 | geo 2 = ÷2 | geo 3 = ÷5 | geo 4 = ÷10
      - Gatilho direto se quantidade >= limiar efetivo fora de contenção impermeável.
    """
    onu_db = load_onu_table()
    onu_clean = "".join(c for c in str(nro_onu or "") if c.isdigit())
    onu_info = onu_db.get(onu_clean)

    justificativas: List[str] = []
    gatilhos: List[str] = []

    ghs_up = (frases_ghs or (onu_info["frases_ghs"] if onu_info else "")).upper()
    cls_onu = (classe_onu or (onu_info["classe_onu"] if onu_info else "")).strip()

    s_prod, just_p, gat_classe = _classificar_produto_terrestre(
        produto_nome=produto_nome,
        onu_clean=onu_clean,
        onu_info=onu_info,
        cls_onu=cls_onu,
        ghs_up=ghs_up,
        classe_9966=classe_9966,
    )
    justificativas.append(just_p)
    if gat_classe and not contido_impermeavel:
        gatilhos.append(f"Substância crítica (ONU {onu_clean or cls_onu or produto_nome}) liberada fora de contenção.")

    s_geo = max(0, min(4, int(geo_nivel)))
    fator_esp = FATOR_ESPACIAL_TERRESTRE[s_geo]
    geo_labels = {
        0: "Fora de área sensível e > 500 m de drenagem (0 pt, ÷1)",
        1: "Solo comum / faixa de domínio sem sensibilidade imediata (1 pt, ÷1)",
        2: "Área urbana, APA (Uso Sustentável) ou 100–500 m de corpo d'água (2 pts, ÷2)",
        3: "APP, < 100 m de curso d'água ou Zona de Amortecimento de UC PI (3 pts, ÷5)",
        4: "Dentro de UC de Proteção Integral, Manancial ou Terra Indígena (4 pts, ÷10)",
    }
    justificativas.append(f"Sensibilidade espacial: {geo_labels.get(s_geo, f'{s_geo} pts')}.")

    # Volume / Massa com Limiar Efetivo (Classe × Fator Espacial)
    qtd = float(quantidade or 0.0)
    u = (unidade or "m3").strip().lower()
    limiar_efetivo: Optional[float] = None
    razao_limiar: float = 0.0

    if contido_impermeavel or qtd <= 0 or (ambiente_sensivel or "").lower() == "nenhum":
        s_vol = 0
        justificativas.append("Sem vazamento significativo ou contido em superfície impermeável: 0 pt.")
    elif u in {"m3", "m³", "t"}:
        lim_base = LIMITES_TERRESTRES_M3[s_prod] if u in {"m3", "m³"} else LIMITES_TERRESTRES_T[s_prod]
        limiar_efetivo = lim_base / fator_esp
        razao_limiar = qtd / max(limiar_efetivo, 1e-9)
        if razao_limiar >= 10.0:
            s_vol = 5
        elif razao_limiar >= 5.0:
            s_vol = 4
        elif razao_limiar >= 1.0:
            s_vol = 3
        elif razao_limiar >= 0.25:
            s_vol = 2
        else:
            s_vol = 1
        unid_lbl = "m³" if u in {"m3", "m³"} else "t"
        justificativas.append(
            f"Volume/Massa: {qtd:g} {unid_lbl} vs. limiar efetivo {limiar_efetivo:g} {unid_lbl} "
            f"(base {lim_base:g} ÷ {int(fator_esp)}) → {razao_limiar:.2f}× ({s_vol} pt(s))."
        )
        if razao_limiar >= 1.0:
            gatilhos.append(
                f"Volume/massa ({qtd:g} {unid_lbl}) atingiu ou excedeu o limiar efetivo ({limiar_efetivo:g} {unid_lbl} — {razao_limiar:.1f}×)."
            )
    else:
        s_vol = 1
        justificativas.append(f"Quantidade declarada ({qtd:g} {u}): 1 pt.")

    s_agrav = 0
    if omissao_ou_recusa:
        s_agrav = 2
        justificativas.append("Agravante: omissão de comunicação ou recusa de contenção (+2 pts).")
    elif reincidencia_5km or atraso_comunicacao_24h:
        s_agrav = 1
        motivos = []
        if reincidencia_5km:
            motivos.append("reincidência em raio de 5 km")
        if atraso_comunicacao_24h:
            motivos.append("atraso > 24h na comunicação")
        justificativas.append(f"Agravante operacional ({', '.join(motivos)}): +1 pt.")

    if explosao_incendio:
        gatilhos.append("Explosão ou Incêndio confirmado.")
    if obito_evacuacao_abastecimento:
        gatilhos.append("Óbito, evacuação de população ou suspensão de abastecimento público.")
    amb_low = (ambiente_sensivel or "").lower()
    atingiu_agua_ou_uc_pi = any(k in amb_low for k in ("rio", "córrego", "lago", "manancial", "abastecimento", "unidade de conservação federal")) or s_geo == 4
    if s_prod >= 3 and atingiu_agua_ou_uc_pi and not contido_impermeavel:
        gatilhos.append("Produto perigoso (ONU/GHS 3–4 pts) atingindo corpo hídrico, manancial, UC de Proteção Integral ou Terra Indígena.")

    redutor = 0
    if origem == "Rodovia" and cetesb_atuou and not gatilhos:
        redutor = 1
        justificativas.append("Redutor Rodovia com atuação confirmada do órgão estadual (OEMA) no local: -1 pt.")

    score_final = max(0, s_prod + s_vol + s_geo + s_agrav - redutor)

    if gatilhos or score_final >= 7:
        nivel = "Nível 3 - Alto (Prioritário)"
        prio = "Prioritário"
    elif score_final >= 4:
        nivel = "Nível 2 - Médio (Não Prioritário)"
        prio = "Não Prioritário"
    else:
        nivel = "Nível 1 - Baixo (Rito Sumário)"
        prio = "Não Prioritário"

    return {
        "motor": "Terrestre Híbrido (ONU + GHS + Limiar × Geo)",
        "prioridade": prio,
        "nivel_risco": nivel,
        "score": float(score_final),
        "limiar_efetivo": limiar_efetivo,
        "razao_limiar": round(razao_limiar, 2) if limiar_efetivo else None,
        "gatilhos": gatilhos,
        "justificativas": justificativas,
        "componentes": {"produto": s_prod, "volume": s_vol, "geo": s_geo, "agravantes": s_agrav, "redutor_cetesb": redutor},
    }


def evaluate_risk(params: Dict[str, Any]) -> Dict[str, Any]:
    origem = params.get("origem", "")
    if origem in ORIGENS_MARINHAS:
        return evaluate_marine_risk(
            origem=origem,
            validacao=params.get("validacao", "Validado"),
            classe_9966=params.get("classe_perigo_9966", "Sem Informação"),
            quantidade_m3=float(params.get("quantidade", 0) or 0),
            profundidade=params.get("profundidade", "0-500"),
            dist_costa_km=params.get("dist_costa_km"),
            sinal_exsudacao=bool(params.get("sinal_exsudacao")),
        )
    return evaluate_terrestrial_risk(
        origem=origem,
        produto_nome=params.get("produto_harmonizado") or params.get("residuo_potencial") or params.get("produto_raw") or "",
        nro_onu=params.get("nro_onu", ""),
        classe_onu=params.get("classe_onu", ""),
        frases_ghs=params.get("frases_ghs", ""),
        quantidade=float(params.get("quantidade", 0) or 0),
        unidade=params.get("unidade", "m3"),
        contido_impermeavel=bool(params.get("contido_impermeavel")),
        ambiente_sensivel=params.get("ambiente_sensivel", "Solo"),
        geo_nivel=int(params.get("geo_nivel", 1)),
        reincidencia_5km=bool(params.get("reincidencia_5km")),
        atraso_comunicacao_24h=bool(params.get("atraso_comunicacao_24h")),
        omissao_ou_recusa=bool(params.get("omissao_ou_recusa")),
        explosao_incendio=bool(params.get("explosao_incendio") or params.get("sinal_explosao_incendio")),
        obito_evacuacao_abastecimento=bool(params.get("obito_evacuacao_abastecimento")),
        cetesb_atuou=bool(params.get("cetesb_atuou")),
        classe_9966=params.get("classe_perigo_9966", ""),
    )


def evaluate_risk_multi(base_params: Dict[str, Any], produtos: List[Dict[str, Any]]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """
    Avalia o risco de cada produto envolvido no mesmo acidente e retorna:
      (resultado_pior_caso, produto_pior_caso)
    Critério: maior (prioridade == 'Prioritário', len(gatilhos) > 0, score).
    """
    if not produtos:
        return evaluate_risk(base_params), {}

    melhor_res: Optional[Dict[str, Any]] = None
    melhor_prod: Dict[str, Any] = {}
    melhor_chave = (-1, -1, -999.0)
    resumo_itens: List[str] = []

    for idx, prod in enumerate(produtos, start=1):
        nome_p = str(prod.get("produto") or "").strip()
        if not nome_p and len(produtos) > 1:
            continue
        p_eval = dict(base_params)
        p_eval["produto_harmonizado"] = nome_p
        p_eval["residuo_potencial"] = nome_p
        p_eval["nro_onu"] = str(prod.get("nro_onu") or "").strip()
        p_eval["classe_onu"] = str(prod.get("classe_onu") or "").strip()
        p_eval["frases_ghs"] = str(prod.get("frases_ghs") or "").strip()
        p_eval["classe_perigo_9966"] = str(prod.get("classe_9966") or prod.get("nocividade_pura") or "Sem Informação").strip()
        try:
            p_eval["quantidade"] = float(prod.get("quantidade") or 0.0)
        except Exception:
            p_eval["quantidade"] = 0.0
        p_eval["unidade"] = str(prod.get("unidade") or "m3").strip()

        res = evaluate_risk(p_eval)
        eh_prio = 1 if res.get("prioridade") == "Prioritário" else 0
        tem_gat = 1 if res.get("gatilhos") else 0
        score = float(res.get("score") or 0.0)
        chave = (eh_prio, tem_gat, score)
        resumo_itens.append(
            f"Produto {idx} ({nome_p or 'Não informado'} — {p_eval['quantidade']} {p_eval['unidade']}): "
            f"{res['nivel_risco']} (Score {score})"
        )
        if chave > melhor_chave:
            melhor_chave = chave
            melhor_res = res
            melhor_prod = dict(prod)

    if melhor_res is None:
        return evaluate_risk(base_params), produtos[0]

    if len(resumo_itens) > 1:
        melhor_res = dict(melhor_res)
        melhor_res["justificativas"] = [
            f"Pior caso entre {len(resumo_itens)} produtos: **{melhor_prod.get('produto') or 'Produto'}**",
            *resumo_itens,
            *(melhor_res.get("justificativas") or []),
        ]
    return melhor_res, melhor_prod
