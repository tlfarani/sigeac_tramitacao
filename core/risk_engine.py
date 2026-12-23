"""Motor Duplo de Gestão de Risco: Marinho (Lei 9.966/2000) e Terrestre (ONU + GHS + Geo + CETESB)."""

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
) -> Dict[str, Any]:
    """Matriz Terrestre v2 (ONU ANTT 5.998/2022 + GHS NBR 14725 + Geo ViaPrev + Redutor CETESB)."""
    onu_db = load_onu_table()
    onu_clean = "".join(c for c in str(nro_onu or "") if c.isdigit())
    onu_info = onu_db.get(onu_clean)

    justificativas: List[str] = []
    gatilhos: List[str] = []

    nome_low = (produto_nome or "").lower()
    ghs_up = (frases_ghs or "").upper()
    cls_onu = (classe_onu or (onu_info["classe_onu"] if onu_info else "")).strip()

    if onu_info:
        s_prod = onu_info["score_terrestre"]
        ghs_up = ghs_up or onu_info["frases_ghs"].upper()
        justificativas.append(f"Produto ONU {onu_clean} ({onu_info['nome_produto']}, Classe {cls_onu}, GHS {ghs_up or 'N/I'}): {s_prod} pts.")
        if onu_info["gatilho_direto"] and not contido_impermeavel:
            gatilhos.append(f"ONU {onu_clean} (Classe {cls_onu}) liberado fora de contenção.")
    else:
        if cls_onu.startswith(("1", "2.3", "6.1", "7")) or any(h in ghs_up for h in ("H400", "H410", "H300", "H310", "H330")):
            s_prod = 4
            justificativas.append(f"Classe ONU '{cls_onu}' / GHS '{ghs_up}' de alta periculosidade: 4 pts.")
            if cls_onu.startswith(("1", "2.3", "6.1", "7")) and not contido_impermeavel:
                gatilhos.append(f"Classe ONU {cls_onu} liberada fora de contenção.")
        elif any(k in nome_low for k in ("diesel", "gasolina", "ácido", "acido", "soda", "hidróxido", "hidroxido", "hipoclorito", "agrotóxico", "petróleo", "querosene", "solvente")):
            s_prod = 4
            justificativas.append(f"Produto '{produto_nome}' enquadrado como perigoso/oleoso crítico: 4 pts.")
        elif cls_onu.startswith(("2.1", "3", "4", "5", "8")) or "H411" in ghs_up or any(k in nome_low for k in ("etanol", "álcool", "alcool", "enxofre", "nitrato", "glp", "gnc", "tinta")):
            s_prod = 3
            justificativas.append(f"Produto '{produto_nome}' (inflamável/corrosivo/oxidante moderado): 3 pts.")
        elif any(k in nome_low for k in ("soja", "milho", "açúcar", "acucar", "celulose", "brita", "rocha fosf", "grão", "grao", "farelo")):
            s_prod = 1
            justificativas.append(f"Granel/carga seca não perigosa (Não ONU — '{produto_nome}'): 1 pt.")
        else:
            s_prod = 2
            justificativas.append(f"Óleo lubrificante/Classe 9 leve ou produto ainda sem FDS/ONU ('{produto_nome or 'N/I'}'): 2 pts (precaução).")

    qtd = float(quantidade or 0.0)
    u = (unidade or "m3").strip().lower()
    if contido_impermeavel or qtd <= 0 or (ambiente_sensivel or "").lower() == "nenhum":
        s_vol = 0
        justificativas.append("Sem vazamento significativo ou contido em superfície impermeável: 0 pt.")
    elif u in {"m3", "m³"}:
        s_vol = 1 if qtd < 0.2 else (2 if qtd <= 2.0 else 3)
        justificativas.append(f"Volume líquido {qtd} m³: {s_vol} pt(s).")
    elif u == "t":
        if s_prod >= 3:
            s_vol = 1 if qtd < 1.0 else (2 if qtd <= 10.0 else 3)
            justificativas.append(f"Massa sólida perigosa {qtd} t: {s_vol} pt(s).")
        else:
            s_vol = 1 if qtd < 30.0 else (2 if qtd <= 150.0 else 3)
            justificativas.append(f"Massa de granel não perigoso {qtd} t: {s_vol} pt(s).")
    else:
        s_vol = 1
        justificativas.append(f"Quantidade declarada ({qtd} {u}): 1 pt.")

    s_geo = max(0, min(4, int(geo_nivel)))
    geo_labels = {
        0: "Fora de área sensível e > 500 m de drenagem (0 pt)",
        1: "Solo comum / faixa de domínio sem sensibilidade imediata (1 pt)",
        2: "Área urbana, APA (Uso Sustentável) ou 100–500 m de corpo d'água (2 pts)",
        3: "APP, < 100 m de curso d'água ou Zona de Amortecimento de UC (3 pts)",
        4: "Dentro de UC de Proteção Integral, Manancial ou Terra Indígena (4 pts)",
    }
    justificativas.append(f"Sensibilidade espacial: {geo_labels.get(s_geo, f'{s_geo} pts')}.")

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
    if s_prod == 4 and not contido_impermeavel:
        if (u in {"m3", "m³"} and qtd >= 0.5) or (u == "t" and qtd >= 5.0):
            gatilhos.append(f"Produto crítico (4 pts) com volume/massa >= limiar ({qtd} {u}) em solo não impermeabilizado.")

    redutor = 0
    if origem == "Rodovia" and cetesb_atuou and not gatilhos:
        redutor = 1
        justificativas.append("Redutor Rodovia com atuação confirmada da CETESB no local: -1 pt.")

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
        "motor": "Terrestre (ONU + GHS + Geo)",
        "prioridade": prio,
        "nivel_risco": nivel,
        "score": float(score_final),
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
