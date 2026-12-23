"""
Importador incremental de planilhas (.xlsx) para a data de corte (v1.8):
Aceita tanto:
  A) Planilha no padrão SharePoint 'SIGEAC_Incidentes_CargaInicial.xlsx' (53 colunas PascalCase)
  B) Planilha histórica original do NUPAEM (aba 'Investigação do Acidente')
Filtra automaticamente qualquer registro cujo ID, SIEMA ou Processo SEI já exista na base viva,
retornando apenas os incidentes genuinamente novos com IDs sequenciais prontos para Upsert.
"""

import io
import re
from datetime import date
from typing import Any, Dict, List, Optional, Set, Tuple
import pandas as pd

from core.database import calcular_estado_investigacao, generate_next_id
from core.sharepoint_store import SP_TO_INTERNAL

_ORIGEM_CANON = {
    "porto": "Terminal/portos/ancoradouros/etc",
    "pier": "Terminal/portos/ancoradouros/etc",
    "solo": "Outro(s)",
    "praia": "Outro(s)",
    "diverso": "Outro(s)",
    "solo/rio/córrego": "Outro(s)",
    "aeroporto": "Outro(s)",
}
_UNID_CANON = {"m3": "m3", "m³": "m3", "m4": "m3", "m5": "m3", "t": "t", "unidade": "unidade"}


def _cstr(v: Any) -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)) or pd.isna(v):
        return ""
    s = str(v).replace("_x000D_", " ").replace("\r", " ").replace("\n", " ").strip()
    s = re.sub(r"\s+", " ", s)
    return "" if s.lower() in {"#n/a", "nan", "none", "nat"} else s


def _cdate(v: Any) -> str:
    if v is None or pd.isna(v):
        return ""
    dt = pd.to_datetime(v, errors="coerce", dayfirst=True)
    if pd.isna(dt) or dt.year < 1995 or dt.year > 2035:
        return ""
    return dt.strftime("%Y-%m-%d")


def _cfloat(v: Any) -> Optional[float]:
    if v is None or pd.isna(v):
        return None
    try:
        return float(str(v).replace(",", ".").strip())
    except Exception:
        return None


def _norm_siema(s: str) -> str:
    s2 = re.sub(r"\.0$", "", _cstr(s)).strip()
    if not s2 or "fora do ar" in s2.lower() or s2.lower() in {"n/a", "-", "não informado"}:
        return ""
    return s2


def _norm_proc(s: str) -> str:
    return _cstr(s).strip()


def extrair_novos_registros_excel(
    excel_bytes: bytes,
    df_existente: pd.DataFrame,
    uf_sigla: str = "SP",
    prefixo_id: str = "SGC-SP",
    processos_consolidados: Optional[Set[str]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Lê bytes de um .xlsx e retorna (lista_de_novos_incidentes_internos, stats).
    Não altera nem sobrescreve nenhum registro já existente na base.
    """
    cons_set = set(processos_consolidados or set())
    stats: Dict[str, Any] = {
        "ok": False, "formato": "", "total_planilha": 0,
        "ja_existentes": 0, "novos": 0, "erro": "",
    }

    try:
        xls = pd.ExcelFile(io.BytesIO(excel_bytes))
    except Exception as exc:
        stats["erro"] = f"Não foi possível abrir o arquivo Excel: {exc}"
        return [], stats

    # Conjuntos de deduplicação da base viva
    exist_ids: Set[str] = set()
    exist_siemas: Set[str] = set()
    exist_procs: Set[str] = set()
    all_existing_id_list: List[str] = []

    if df_existente is not None and not df_existente.empty:
        for _, er in df_existente.iterrows():
            eid = _cstr(er.get("id_incidente"))
            if eid:
                exist_ids.add(eid.upper())
                all_existing_id_list.append(eid)
            es = _norm_siema(er.get("nro_siema"))
            if es:
                exist_siemas.add(es)
            for pc in ("processo_origem_sei", "processo_tramitacao_sei"):
                ep = _norm_proc(er.get(pc))
                if ep and ep not in cons_set:
                    exist_procs.add(ep)

    candidatos: List[Dict[str, Any]] = []

    # Formato A: Planilha SharePoint (53 colunas PascalCase)
    if "SIGEAC_Incidentes" in xls.sheet_names:
        stats["formato"] = "SIGEAC_Incidentes (SharePoint 53 colunas)"
        df_raw = pd.read_excel(xls, sheet_name="SIGEAC_Incidentes")
        for _, r in df_raw.iterrows():
            rec: Dict[str, Any] = {}
            for sp_col, int_col in SP_TO_INTERNAL.items():
                val = r.get(sp_col)
                if int_col == "cetesb_atuou":
                    rec[int_col] = 1 if _cstr(val).lower() in {"1", "true", "sim"} else 0
                elif int_col in {"score_risco", "quantidade", "lat_dec", "lon_dec", "dist_costa_km", "prazo_relatorio_dias", "valor_multa"}:
                    rec[int_col] = _cfloat(val)
                elif int_col.startswith("data_"):
                    rec[int_col] = _cdate(val)
                else:
                    rec[int_col] = _cstr(val)
            rec["nro_siema"] = re.sub(r"\.0$", "", rec.get("nro_siema", ""))
            rec["uf_unidade"] = rec.get("uf_unidade") or uf_sigla
            if rec.get("processo_origem_sei") or rec.get("processo_tramitacao_sei") or rec.get("nro_siema"):
                candidatos.append(rec)

    # Formato B: Planilha histórica original ('Investigação do Acidente')
    elif "Investigação do Acidente" in xls.sheet_names:
        stats["formato"] = "Planilha Histórica (Investigação do Acidente)"
        df_raw = pd.read_excel(xls, sheet_name="Investigação do Acidente", header=1)
        est_col = next((c for c in df_raw.columns if "Estado da Investigação" in str(c)), None)
        proc_ai_col = next((c for c in df_raw.columns if "Auto de Infração" in str(c) and "Processo" in str(c)), None)
        for _, r in df_raw.iterrows():
            proc = _cstr(r.get("Processo"))
            siema = re.sub(r"\.0$", "", _cstr(r.get("N.º SIEMA")))
            if not proc and not siema:
                continue
            orig_raw = _cstr(r.get("Origem do Acidente"))
            orig = _ORIGEM_CANON.get(orig_raw.lower(), orig_raw)
            unid_raw = _cstr(r.get("Unidade de Medida"))
            unid = _UNID_CANON.get(unid_raw.lower(), unid_raw) or "m3"
            obs = _cstr(r.get("Observações"))
            proc_origem = proc
            if proc in cons_set:
                m_o = re.search(r"(\d{5}\.\d{6}/\d{4}-\d{2})", obs)
                if m_o:
                    proc_origem = m_o.group(1)
            prod = _cstr(r.get("Nome Comercial Harmonizado")) or _cstr(r.get("Resíduo Potenc./Efet."))
            rec = {
                "id_incidente": "",
                "uf_unidade": uf_sigla,
                "processo_origem_sei": proc_origem,
                "processo_tramitacao_sei": proc,
                "nro_siema": siema,
                "validacao": _cstr(r.get("Validação")),
                "cadinc": _cstr(r.get("CADINC")),
                "prioridade": _cstr(r.get("Prioridade")),
                "nivel_risco": _cstr(r.get("Prioridade")),
                "score_risco": None,
                "fluxo_id": "",
                "servidor_responsavel": _cstr(r.get("Servidor Responsável")),
                "estado_investigacao": _cstr(r.get(est_col)) if est_col else "",
                "origem": orig,
                "ambiente_sensivel": _cstr(r.get("Ambiente Sensível")) or _cstr(r.get("Ambiente Atingido")),
                "empresa": _cstr(r.get("Empresa")),
                "cnpj": _cstr(r.get("CNPJ")),
                "licenciamento": _cstr(r.get("Licenciamento")),
                "produto_harmonizado": prod,
                "residuo_potencial": prod,
                "nro_onu": _cstr(r.get("Nº ONU")),
                "classe_perigo_9966": _cstr(r.get("Classe de Perigo")) or _cstr(r.get("Nocividade")),
                "quantidade": _cfloat(r.get("Quantidade")),
                "unidade": unid,
                "municipio": _cstr(r.get("Município")),
                "jurisdicao": _cstr(r.get("Jurisdição")),
                "localidade": _cstr(r.get("Localidade")),
                "bacia": _cstr(r.get("Bacia")),
                "lat_dec": _cfloat(r.get("Latitude")),
                "lon_dec": _cfloat(r.get("Longitude")),
                "dist_costa_km": _cfloat(r.get("Dist_Mun_Costa(Km)")),
                "profundidade": _cstr(r.get("Profundidade")),
                "cetesb_atuou": 1 if _cstr(r.get("CETESB Atuou?")).lower() in {"1", "true", "sim"} else 0,
                "data_incidente": _cdate(r.get("Data do Incidente")),
                "data_1a_remessa": _cdate(r.get("Data 1ª Remessa")) or date.today().isoformat(),
                "data_1a_diligencia": _cdate(r.get("Data 1ª Diligência")),
                "sei_1a_diligencia": _cstr(r.get("Doc. SEI 1ª Diligência")),
                "autor_1a_diligencia": _cstr(r.get("Autor 1ª Diligência")),
                "data_relatorio_recebido": _cdate(r.get("Data Relatório Recebido")),
                "sei_relatorio_empresa": _cstr(r.get("Relatório da Empresa")),
                "sei_vistoria": _cstr(r.get("Relatório de Vistoria")),
                "sei_doc_final": _cstr(r.get("Doc. Análise Final")),
                "data_doc_final": _cdate(r.get("Data Doc. Final")),
                "tipo_doc_final": _cstr(r.get("Tipo Doc. Final")),
                "autor_doc_final": _cstr(r.get("Autor Doc. Final")),
                "unidade_doc_final": _cstr(r.get("Unidade Doc. Final")),
                "data_arquivamento": _cdate(r.get("Data Arquivamento")),
                "prazo_relatorio_dias": 30,
                "observacoes": obs,
                "nro_auto": _cstr(r.get("Auto de Infração Ibama")),
                "fiscal": _cstr(r.get("Fiscal")),
                "data_multa": _cdate(r.get("Data da Multa")),
                "valor_multa": _cfloat(r.get("Valor da Multa")),
                "processo_ai": _cstr(r.get(proc_ai_col)) if proc_ai_col else "",
            }
            candidatos.append(rec)
    else:
        stats["erro"] = f"Aba não reconhecida. Esperado 'SIGEAC_Incidentes' ou 'Investigação do Acidente' (abas encontradas: {', '.join(xls.sheet_names)})."
        return [], stats

    stats["total_planilha"] = len(candidatos)
    novos: List[Dict[str, Any]] = []
    vistos_siema_lote: Set[str] = set()
    vistos_proc_lote: Set[str] = set()

    for rec in candidatos:
        rid = _cstr(rec.get("id_incidente")).upper()
        siema_k = _norm_siema(rec.get("nro_siema"))
        p_orig = _norm_proc(rec.get("processo_origem_sei"))
        p_tram = _norm_proc(rec.get("processo_tramitacao_sei"))

        ja_tem = False
        if rid and rid in exist_ids:
            ja_tem = True
        elif siema_k and (siema_k in exist_siemas or siema_k in vistos_siema_lote):
            ja_tem = True
        elif p_orig and p_orig not in cons_set and (p_orig in exist_procs or p_orig in vistos_proc_lote):
            ja_tem = True
        elif p_tram and p_tram not in cons_set and (p_tram in exist_procs or p_tram in vistos_proc_lote):
            ja_tem = True

        if ja_tem:
            stats["ja_existentes"] += 1
            continue

        if not rec.get("id_incidente"):
            novo_id = generate_next_id(prefixo_id=prefixo_id, existing_ids=all_existing_id_list)
            rec["id_incidente"] = novo_id
            all_existing_id_list.append(novo_id)
        else:
            all_existing_id_list.append(rec["id_incidente"])

        if not rec.get("estado_investigacao"):
            rec["estado_investigacao"] = calcular_estado_investigacao(rec)
        if not rec.get("residuo_potencial"):
            rec["residuo_potencial"] = rec.get("produto_harmonizado", "")

        if siema_k:
            vistos_siema_lote.add(siema_k)
        if p_orig and p_orig not in cons_set:
            vistos_proc_lote.add(p_orig)
        if p_tram and p_tram not in cons_set:
            vistos_proc_lote.add(p_tram)

        novos.append(rec)

    stats["novos"] = len(novos)
    stats["ok"] = True
    return novos, stats
