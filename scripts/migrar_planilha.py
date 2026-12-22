"""
Script de saneamento e migração (v1.3) para o SIGEAC Tramitação:
Lê a planilha histórica (ex.: '01. Incidentes NUPAEM-SP_00.xlsx') e gera:
  1) Banco SQLite local (sigeac_tramitacao.db)
  2) Planilha limpa SIGEAC_Incidentes_CargaInicial.xlsx (Tabela Excel pronta p/ "Nova Lista -> A partir do Excel" no SharePoint)
  3) jurisdicoes.json (municípios -> jurisdição UT/Supes)
  4) vocabulario.json (dropdowns limpos extraídos de 'Tabela de Situações', sem ZZ1/ZZ2 nem telefones soltos)
Inclui resgate automático de coordenadas via strings DMS das abas 'Distancia Costa' e 'Lat_Lon_Todos_Siemas'.
"""

import json
import os
import re
import sys
import warnings
from datetime import datetime
import pandas as pd
from openpyxl.worksheet.table import Table, TableStyleInfo
from openpyxl.utils import get_column_letter

warnings.filterwarnings("ignore")

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from core.database import DEFAULT_DB_PATH, _normalize_text, get_conn, init_db
from core.sharepoint_store import INTERNAL_TO_SP, SP_COLUMNS_INCIDENTES

ORIGEM_CANONICA = {
    "porto": "Terminal/portos/ancoradouros/etc",
    "pier": "Terminal/portos/ancoradouros/etc",
    "solo": "Outro(s)",
    "praia": "Outro(s)",
    "diverso": "Outro(s)",
    "solo/rio/córrego": "Outro(s)",
    "aeroporto": "Outro(s)",
}

UNIDADE_CANONICA = {
    "m3": "m3",
    "m³": "m3",
    "m4": "m3",
    "m5": "m3",
    "t": "t",
    "unidade": "unidade",
}


def clean_str(val) -> str:
    if pd.isna(val):
        return ""
    s = str(val).replace("_x000D_", " ").replace("\r", " ").replace("\n", " ").strip()
    if s in {"#N/A", "nan", "None", "NaT"}:
        return ""
    return re.sub(r"\s+", " ", s)


def clean_date(val) -> str:
    if pd.isna(val):
        return ""
    dt = pd.to_datetime(val, errors="coerce")
    if pd.isna(dt) or dt.year < 2000 or dt.year > 2030:
        return ""
    return dt.strftime("%Y-%m-%d")


def clean_float(val):
    if pd.isna(val):
        return None
    try:
        return float(str(val).replace(",", ".").strip())
    except Exception:
        return None


def parse_dms_br(raw_str) -> float | None:
    """Converte DMS brasileiro (ex.: 23°1'32.129\"S ou 45°33'4.492\"W) para graus decimais SIRGAS2000."""
    if pd.isna(raw_str) or raw_str is None:
        return None
    s = str(raw_str).strip().replace(",", ".")
    m = re.search(
        r"([NSWO])?\s*([+-]?\d{1,2})\s*[°º]\s*(\d{1,2})\s*['’′]\s*(\d{1,2}(?:\.\d+)?)\s*[\"”″]?\s*([NSWO])?",
        s, re.I,
    )
    if m:
        deg, mn, sc = float(m.group(2)), float(m.group(3)), float(m.group(4))
        val = abs(deg) + abs(mn) / 60.0 + abs(sc) / 3600.0
        hemi = (m.group(1) or m.group(5) or "").upper()
        if hemi in ("N", "E"):
            return round(val, 6)
        return round(-val, 6)
    return None


def fix_coord(val):
    v = clean_float(val)
    if v is None:
        return None
    if abs(v) > 180:
        s = str(int(abs(v)))
        v_fixed = -float(s[:2] + "." + s[2:])
        return round(v_fixed, 6)
    if v > 0:
        v = -v
    return round(v, 6)


def _valid_br_pair(lat, lon) -> bool:
    return lat is not None and lon is not None and (-35.0 <= lat <= 6.0) and (-75.0 <= lon <= -28.0)


def extract_vocabulario(excel_path: str) -> dict:
    """Extrai listas limpas de 'Tabela de Situações' ignorando marcadores ZZ1/ZZ2 e sobras fora de tabela."""
    xls = pd.ExcelFile(excel_path)
    if "Tabela de Situações" not in xls.sheet_names:
        return {}
    df_ts = pd.read_excel(excel_path, sheet_name="Tabela de Situações", header=None)

    def _slice_until(col_idx: int, r_start: int, stop_terms: tuple[str, ...]) -> list[str]:
        out, seen = [], set()
        if col_idx >= df_ts.shape[1]:
            return out
        for r in range(r_start, df_ts.shape[0]):
            v = df_ts.iat[r, col_idx]
            if pd.isna(v):
                continue
            s = re.sub(r"\s+", " ", str(v)).strip()
            if not s:
                continue
            if s.upper().startswith("ZZ") or any(s.lower().startswith(st.lower()) for st in stop_terms):
                break
            if re.match(r"^\d{2}-\d{4,5}-\d{4}", s):  # bloqueia telefones soltos
                continue
            if s.lower() not in seen:
                seen.add(s.lower())
                out.append(s)
        return out

    def _find_row(col_idx: int, label_prefix: str) -> int:
        if col_idx >= df_ts.shape[1]:
            return -1
        for r in range(df_ts.shape[0]):
            v = df_ts.iat[r, col_idx]
            if pd.notna(v) and str(v).strip().lower().startswith(label_prefix.lower()):
                return r
        return -1

    r_campos = _find_row(4, "Campos")
    r_inst = _find_row(7, "Instalações")
    r_causas = _find_row(9, "Causas")

    return {
        "proximos_passos": _slice_until(0, 1, ("Situação Auto",)),
        "tipos_documento": _slice_until(4, 1, ("Lotação",)),
        "origens": _slice_until(7, 1, ("Checagem",)),
        "ambientes": _slice_until(9, 1, ("Dist_Costa",)),
        "operacoes": _slice_until(11, 1, ("ZZ",)),
        "equipamentos": _slice_until(13, 1, ("ZZ",)),
        "causas": _slice_until(9, r_causas + 1, ("ZZ",)) if r_causas >= 0 else [],
        "campos_blocos": _slice_until(4, r_campos + 1, ("ZZ",)) if r_campos >= 0 else [],
        "instalacoes": _slice_until(7, r_inst + 1, ("ZZ",)) if r_inst >= 0 else [],
        "bacias": ["Bacia de Santos", "Bacia de Campos", "Outras Bacias"],
        "faixas_profundidade": ["0-500", "501 - 1000", "1001 - 1500", "1501 - 2000", "2001 - 2500", "Sem Informação"],
    }


def _export_sharepoint_excel(rows_internal: list[dict], out_xlsx: str) -> None:
    """Exporta planilha pronta para 'SharePoint -> Nova Lista -> A partir do Excel' (TabelaIncidentes)."""
    sp_rows = []
    for rec in rows_internal:
        sp_r = {}
        for sp_col in SP_COLUMNS_INCIDENTES:
            int_col = {v: k for k, v in INTERNAL_TO_SP.items()}.get(sp_col, "")
            # INTERNAL_TO_SP maps int_col -> sp_col
            val = rec.get(int_col, "")
            if sp_col == "CetesbAtuou":
                val = "Sim" if str(val).strip().lower() in {"1", "true", "sim"} else "Não"
            elif val is None:
                val = ""
            sp_r[sp_col] = val
        sp_rows.append(sp_r)

    df_sp = pd.DataFrame(sp_rows, columns=SP_COLUMNS_INCIDENTES)
    # Remove linhas/colunas residuais: tudo numérico fica número, datas ficam texto ISO AAAA-MM-DD
    os.makedirs(os.path.dirname(out_xlsx), exist_ok=True)
    with pd.ExcelWriter(out_xlsx, engine="openpyxl") as writer:
        df_sp.to_excel(writer, sheet_name="SIGEAC_Incidentes", index=False)
        ws = writer.sheets["SIGEAC_Incidentes"]
        last_col = get_column_letter(len(SP_COLUMNS_INCIDENTES))
        last_row = max(2, len(df_sp) + 1)
        tab = Table(displayName="TabelaIncidentes", ref=f"A1:{last_col}{last_row}")
        tab.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
        ws.add_table(tab)
        ws.freeze_panes = "B2"
        for idx, col in enumerate(SP_COLUMNS_INCIDENTES, 1):
            ws.column_dimensions[get_column_letter(idx)].width = min(40, max(14, len(col) + 3))


def migrate_excel_to_sqlite(
    excel_path: str,
    db_path: str = DEFAULT_DB_PATH,
    uf_sigla: str = "SP",
    out_sharepoint_xlsx: str = "",
    out_jurisdicoes_json: str = "",
    out_vocabulario_json: str = "",
) -> dict:
    if os.path.exists(db_path):
        os.remove(db_path)
    init_db(db_path)
    xls = pd.ExcelFile(excel_path)
    sheets = set(xls.sheet_names)

    stats = {
        "incidentes": 0, "empresas": 0, "produtos": 0, "jurisdicoes": 0, "autuacoes": 0,
        "datas_corrigidas": 0, "unidades_corrigidas": 0, "origens_padronizadas": 0,
        "coords_resgatadas_decimal_swap": 0, "coords_resgatadas_dist_costa": 0,
        "coords_resgatadas_latlon_siemas": 0, "coords_ainda_vazias": 0,
    }

    # 1. Jurisdições
    jur_rows = []
    jur_dict = {}
    if "Jurisdições" in sheets:
        df_jur = pd.read_excel(excel_path, sheet_name="Jurisdições")
        for _, r in df_jur.iterrows():
            mun = clean_str(r.get("Nome do Município"))
            jur = clean_str(r.get("Jurisdição"))
            cod = clean_str(r.get("Código"))
            if mun:
                norm = _normalize_text(mun)
                jur_rows.append((norm, mun, jur, cod))
                jur_dict[norm] = {"municipio": mun, "jurisdicao": jur, "codigo_ibge": cod}
        with get_conn(db_path) as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO jurisdicoes (municipio_norm, municipio, jurisdicao, codigo_ibge) VALUES (?, ?, ?, ?)",
                jur_rows,
            )
    stats["jurisdicoes"] = len(jur_rows)
    if out_jurisdicoes_json and jur_dict:
        os.makedirs(os.path.dirname(out_jurisdicoes_json), exist_ok=True)
        with open(out_jurisdicoes_json, "w", encoding="utf-8") as f:
            json.dump(jur_dict, f, ensure_ascii=False, indent=2)

    # 1b. Vocabulário limpo (Tabela de Situações)
    vocab = extract_vocabulario(excel_path)
    if out_vocabulario_json and vocab:
        os.makedirs(os.path.dirname(out_vocabulario_json), exist_ok=True)
        with open(out_vocabulario_json, "w", encoding="utf-8") as f:
            json.dump(vocab, f, ensure_ascii=False, indent=2)

    # 2. Dicionários DMS para resgate de coordenadas (usa colunas Lat/Lon DMS confiáveis, não os inteiros trocados)
    dc_coords = {}
    if "Distancia Costa" in sheets:
        df_dc = pd.read_excel(excel_path, sheet_name="Distancia Costa")
        for _, r in df_dc.iterrows():
            s = re.sub(r"\.0$", "", clean_str(r.get("nro_siema")))
            if not s:
                continue
            lat = parse_dms_br(r.get("Lat"))
            lon = parse_dms_br(r.get("Lon"))
            if _valid_br_pair(lat, lon):
                mc = clean_str(r.get("Mun_Costa"))
                uc = clean_str(r.get("UF_Costa"))
                mun_c = clean_str(r.get("MUN_UF"))
                if not mun_c or mun_c.startswith("="):
                    mun_c = f"{mc}-{uc}" if (mc and uc) else mc
                dist_c = clean_float(r.get("Dist_Costa_Km"))
                dc_coords[s] = (lat, lon, mun_c, round(dist_c, 2) if dist_c is not None else None)

    ll_coords = {}
    if "Lat_Lon_Todos_Siemas" in sheets:
        df_ll = pd.read_excel(excel_path, sheet_name="Lat_Lon_Todos_Siemas")
        for _, r in df_ll.iterrows():
            s = re.sub(r"\.0$", "", clean_str(r.get("nro_ocorre")))
            if not s:
                continue
            lat = parse_dms_br(r.get("Lat"))
            lon = parse_dms_br(r.get("Lon"))
            if _valid_br_pair(lat, lon):
                ll_coords[s] = (lat, lon)

    # 3. Empreendimentos / CNPJs + merge dinâmico com licencas_federais.json
    _lic_cands = [
        os.path.join(os.environ.get("SIGEAC_DATA_DIR", ""), "biblioteca_nacional", "licencas_federais.json") if os.environ.get("SIGEAC_DATA_DIR") else "",
        os.path.join(ROOT_DIR, "local_sigeac", "biblioteca_nacional", "licencas_federais.json"),
        os.path.join(os.path.dirname(ROOT_DIR), "subir_no_sharepoint", "SIGEAC", "biblioteca_nacional", "licencas_federais.json"),
        os.path.join(ROOT_DIR, "data", "licencas_federais.json"),
    ]
    lic_json_path = next((p for p in _lic_cands if p and os.path.exists(p)), "")
    lic_map = {}
    if lic_json_path:
        with open(lic_json_path, encoding="utf-8") as f:
            for item in json.load(f):
                lic_map[re.sub(r"\D", "", item["cnpj"])] = item

    emp_rows = []
    if "Lista de CNPJs" in sheets:
        df_cnpj = pd.read_excel(excel_path, sheet_name="Lista de CNPJs", header=2)
        canal_col = next((c for c in df_cnpj.columns if "Canal" in str(c)), None)
        seen_cnpj = set()
        for _, r in df_cnpj.iterrows():
            cnpj = clean_str(r.get("CNPJ"))
            emp = clean_str(r.get("Empresa"))
            if not cnpj and not emp:
                continue
            key = cnpj or f"SEM_CNPJ_{emp[:30]}"
            if key in seen_cnpj:
                continue
            seen_cnpj.add(key)
            dig = re.sub(r"\D", "", cnpj)
            lic = lic_map.get(dig) or next((v for k, v in lic_map.items() if dig and len(dig) >= 8 and k[:8] == dig[:8]), {})
            emp_rows.append((
                key, emp or lic.get("empresa", ""), clean_str(r.get("Licenciamento")),
                clean_str(r.get(canal_col)) if canal_col else "",
                clean_str(r.get("Responsável")), clean_str(r.get("Cargo")),
                clean_str(r.get("E-mail")), clean_str(r.get("Telefone")), clean_str(r.get("Endereço")),
                lic.get("tipologia", ""), lic.get("nro_lo", ""), lic.get("processo_lo", ""),
                lic.get("cond_comunicacao", ""), lic.get("cond_relatorio", ""),
                lic.get("prazo_relatorio_dias", 30), lic.get("status", ""),
            ))
    existing_digs = {re.sub(r"\D", "", row[0]) for row in emp_rows}
    for dig, lic in lic_map.items():
        if dig not in existing_digs:
            emp_rows.append((
                lic["cnpj"], lic["empresa"], "Federal", "Email SEI", "", "", "", "", "",
                lic.get("tipologia", ""), lic.get("nro_lo", ""), lic.get("processo_lo", ""),
                lic.get("cond_comunicacao", ""), lic.get("cond_relatorio", ""),
                lic.get("prazo_relatorio_dias", 30), lic.get("status", ""),
            ))
    if emp_rows:
        with get_conn(db_path) as conn:
            conn.executemany(
                """INSERT OR REPLACE INTO empreendimentos_licencas
                (cnpj, empresa, licenciamento, canal_envio, responsavel, cargo, emails, telefone, endereco,
                 tipologia, nro_lo, processo_lo, cond_comunicacao, cond_relatorio, prazo_relatorio_dias, status_lo)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                emp_rows,
            )
    stats["empresas"] = len(emp_rows)

    # 4. Produtos Químicos
    prod_rows = []
    if "Prods. Nomes Com." in sheets:
        df_prod = pd.read_excel(excel_path, sheet_name="Prods. Nomes Com.", header=1)
        noc_col = [c for c in df_prod.columns if "Nocividade" in str(c) and "Pura" in str(c)][0]
        noc_dil_col = [c for c in df_prod.columns if "Nocividade" in str(c) and "Dilu" in str(c)][0]
        seen_p = set()
        for _, r in df_prod.iterrows():
            nome = clean_str(r.get("Nome Comercial"))
            if not nome or nome.lower() in seen_p:
                continue
            seen_p.add(nome.lower())
            prod_rows.append((
                nome, clean_str(r.get("(SEI)")), clean_date(r.get("Data da Revisão")),
                clean_str(r.get("Oleoso/Não Oleoso")), clean_str(r.get("SEI")),
                clean_date(r.get("Data do Laudo")), clean_str(r.get(noc_col)),
                clean_str(r.get(noc_dil_col)), clean_str(r.get("Observação")),
            ))
        with get_conn(db_path) as conn:
            conn.executemany(
                """INSERT OR REPLACE INTO produtos_quimicos
                (nome_comercial, fispq_sei, data_revisao, oleoso, laudo_sei, data_laudo, nocividade_pura, nocividade_diluida, observacao)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                prod_rows,
            )
    stats["produtos"] = len(prod_rows)

    # 5. Processos consolidados dinâmicos (do config.json da UF)
    consolidados_set = set()
    _cfg_cands = [
        os.path.join(os.environ.get("SIGEAC_DATA_DIR", ""), "unidades", uf_sigla, "config.json") if os.environ.get("SIGEAC_DATA_DIR") else "",
        os.path.join(ROOT_DIR, "local_sigeac", "unidades", uf_sigla, "config.json"),
        os.path.join(os.path.dirname(ROOT_DIR), "subir_no_sharepoint", "SIGEAC", "unidades", uf_sigla, "config.json"),
    ]
    _cfg_p = next((p for p in _cfg_cands if p and os.path.exists(p)), "")
    if _cfg_p:
        try:
            with open(_cfg_p, encoding="utf-8") as _fc:
                consolidados_set = set(json.load(_fc).get("processos_consolidados_ids") or [])
        except Exception:
            consolidados_set = set()

    # 6. Incidentes
    df_inv = pd.read_excel(excel_path, sheet_name="Investigação do Acidente", header=1)
    est_col = [c for c in df_inv.columns if "Estado da Investigação" in str(c)][0]
    proc_ai_col = [c for c in df_inv.columns if "Auto de Infração" in str(c) and "Processo" in str(c)][0]

    inc_dicts = []
    inc_tuples = []
    ai_rows = []
    seq_by_year = {}
    now_iso = datetime.now().isoformat(timespec="seconds")

    for _, r in df_inv.iterrows():
        proc = clean_str(r.get("Processo"))
        siema = re.sub(r"\.0$", "", clean_str(r.get("N.º SIEMA")))
        if not proc and not siema:
            continue

        dt_inc_raw = r.get("Data do Incidente")
        dt_inc = clean_date(dt_inc_raw)
        if not dt_inc and pd.notna(dt_inc_raw):
            stats["datas_corrigidas"] += 1

        yr = int(dt_inc[:4]) if dt_inc else 2000
        seq_by_year[yr] = seq_by_year.get(yr, 0) + 1
        id_inc = f"SGC-{uf_sigla}-{yr}-{seq_by_year[yr]:04d}"

        origem_raw = clean_str(r.get("Origem do Acidente"))
        origem = ORIGEM_CANONICA.get(origem_raw.lower(), origem_raw)
        if origem != origem_raw:
            stats["origens_padronizadas"] += 1

        unid_raw = clean_str(r.get("Unidade de Medida"))
        unid = UNIDADE_CANONICA.get(unid_raw.lower(), unid_raw)
        if unid != unid_raw and unid_raw:
            stats["unidades_corrigidas"] += 1

        obs = clean_str(r.get("Observações"))
        proc_origem = proc
        if proc in consolidados_set:
            m_orig = re.search(r"(\d{5}\.\d{6}/\d{4}-\d{2})", obs)
            if m_orig:
                proc_origem = m_orig.group(1)

        # Coordenadas: tenta corrigir decimal/inversão; senão resgata DMS de Distancia Costa / Lat_Lon_Todos_Siemas
        raw_lat = r.get("Latitude")
        raw_lon = r.get("Longitude")
        num_lat_orig = pd.to_numeric(raw_lat, errors="coerce")
        lat = fix_coord(raw_lat)
        lon = fix_coord(raw_lon)
        if lat is not None and lon is not None and abs(lat) > 35 and abs(lon) < 35:
            lat, lon = lon, lat

        mun_costa = clean_str(r.get("Mun_Costa"))
        dist_costa = clean_float(r.get("Dist_Mun_Costa(Km)"))

        if _valid_br_pair(lat, lon):
            if pd.isna(num_lat_orig) or abs(float(num_lat_orig)) > 180 or float(num_lat_orig) > 0:
                stats["coords_resgatadas_decimal_swap"] += 1
        elif siema in dc_coords:
            lat, lon, mc_r, dc_r = dc_coords[siema]
            mun_costa = mun_costa or mc_r
            if dist_costa is None:
                dist_costa = dc_r
            stats["coords_resgatadas_dist_costa"] += 1
        elif siema in ll_coords:
            lat, lon = ll_coords[siema]
            stats["coords_resgatadas_latlon_siemas"] += 1
        else:
            lat, lon = None, None
            stats["coords_ainda_vazias"] += 1

        ai_num = clean_str(r.get("Auto de Infração Ibama"))
        has_ai = bool(ai_num and ai_num.lower() not in {"não se aplica", "nao se aplica", "n/a", "-"})
        fiscal_v = clean_str(r.get("Fiscal")) if has_ai else ""
        dt_multa_v = clean_date(r.get("Data da Multa")) if has_ai else ""
        val_multa_v = clean_float(r.get("Valor da Multa")) if has_ai else None
        proc_ai_v = clean_str(r.get(proc_ai_col)) if has_ai else ""

        rec_d = {
            "id_incidente": id_inc,
            "uf_unidade": uf_sigla,
            "processo_origem_sei": proc_origem,
            "processo_tramitacao_sei": proc,
            "nro_siema": siema,
            "validacao": clean_str(r.get("Validação")),
            "cadinc": clean_str(r.get("CADINC")),
            "motor_risco": "Legado Excel",
            "score_risco": None,
            "nivel_risco": clean_str(r.get("Prioridade")),
            "prioridade": clean_str(r.get("Prioridade")),
            "fluxo_id": "",
            "servidor_responsavel": clean_str(r.get("Servidor Responsável")),
            "estado_investigacao": clean_str(r.get(est_col)),
            "observacoes": obs,
            "residuo_potencial": clean_str(r.get("Resíduo Potenc./Efet.")),
            "produto_harmonizado": clean_str(r.get("Nome Comercial Harmonizado")),
            "nro_onu": "",
            "classe_onu": "",
            "frases_ghs": "",
            "oleoso": clean_str(r.get("Oleoso/Não-Oleoso")),
            "classe_perigo_9966": clean_str(r.get("Classificação de Perigo")),
            "quantidade": clean_float(r.get("Quantidade Declarada")),
            "unidade": unid,
            "origem": origem,
            "ambiente_sensivel": clean_str(r.get("Ambiente Sensível Afetado")),
            "tipo_operacao": clean_str(r.get("Tipo de Operação")),
            "equipamento": clean_str(r.get("Equipamento Envolvido")),
            "causa_1": clean_str(r.get("Causa 1")),
            "causa_2": clean_str(r.get("Causa 2")),
            "causa_3": clean_str(r.get("Causa 3")),
            "licenciamento": clean_str(r.get("Licenciamento (Competência)")),
            "empresa": clean_str(r.get("Empresa")),
            "cnpj": clean_str(r.get("CNPJ")),
            "lat_dec": lat,
            "lon_dec": lon,
            "mun_costa": mun_costa,
            "dist_costa_km": dist_costa,
            "profundidade": clean_str(r.get("Profundidade (m)")),
            "localidade": clean_str(r.get("Localidade (Continente e Porto)")),
            "campo_bloco": clean_str(r.get("Campo de Produção / Bloco Exploratório")),
            "instalacao": clean_str(r.get("Instalação")),
            "poco": clean_str(r.get("Poço")),
            "bacia": clean_str(r.get("Bacia Sedimentar")),
            "municipio": clean_str(r.get("Município")),
            "jurisdicao": clean_str(r.get("Jurisdição")),
            "cetesb_atuou": 0,
            "data_incidente": dt_inc,
            "data_1a_remessa": clean_date(r.get("Data da 1.ª Remessa ao NUPAEM-SP")),
            "data_1a_diligencia": clean_date(r.get("Data da 1.ª Diligência")),
            "sei_1a_diligencia": clean_str(r.get("Doc. SEI 1ª Diligência")),
            "autor_1a_diligencia": clean_str(r.get("Autor da 1ª Diligência")),
            "data_relatorio_recebido": "",
            "sei_relatorio_empresa": clean_str(r.get("Relatório (nº SEI)")),
            "sei_vistoria": clean_str(r.get("Vistoria (nº SEI)")),
            "sei_doc_final": clean_str(r.get("Doc. de Análise Final (SEI)")),
            "data_doc_final": clean_date(r.get("Data Doc. Final")),
            "tipo_doc_final": clean_str(r.get("Tipo de Doc. Final")),
            "autor_doc_final": clean_str(r.get("Autor do Doc. Final")),
            "unidade_doc_final": clean_str(r.get("Unidade de Elaboração do Doc. Final")),
            "data_arquivamento": clean_date(r.get("Data do Arquivamento")),
            "prazo_relatorio_dias": 30,
            "nro_auto": ai_num if has_ai else "",
            "fiscal": fiscal_v,
            "data_multa": dt_multa_v,
            "valor_multa": val_multa_v,
            "processo_ai": proc_ai_v,
            "atualizado_em": now_iso,
        }
        inc_dicts.append(rec_d)
        if has_ai:
            ai_rows.append((id_inc, ai_num, fiscal_v, dt_multa_v, val_multa_v, proc_ai_v))

    if inc_dicts:
        cols_order = list(inc_dicts[0].keys())
        inc_tuples = [tuple(d[c] for c in cols_order) for d in inc_dicts]
        with get_conn(db_path) as conn:
            conn.executemany(
                f"INSERT INTO incidentes ({','.join(cols_order)}) VALUES ({','.join(['?'] * len(cols_order))})",
                inc_tuples,
            )
            if ai_rows:
                conn.executemany(
                    "INSERT INTO autuacoes (id_incidente, nro_auto, fiscal, data_multa, valor_multa, processo_ai) VALUES (?, ?, ?, ?, ?, ?)",
                    ai_rows,
                )

    stats["incidentes"] = len(inc_dicts)
    stats["autuacoes"] = len(ai_rows)

    if out_sharepoint_xlsx and inc_dicts:
        _export_sharepoint_excel(inc_dicts, out_sharepoint_xlsx)
        stats["sharepoint_xlsx"] = out_sharepoint_xlsx

    return stats


if __name__ == "__main__":
    excel = sys.argv[1] if len(sys.argv) > 1 else "01. Incidentes NUPAEM-SP_00.xlsx"
    uf = sys.argv[2] if len(sys.argv) > 2 else "SP"
    res = migrate_excel_to_sqlite(
        excel,
        uf_sigla=uf,
        out_sharepoint_xlsx=f"SIGEAC_Incidentes_CargaInicial_{uf}.xlsx",
        out_jurisdicoes_json=f"jurisdicoes_{uf}.json",
        out_vocabulario_json=f"vocabulario_{uf}.json",
    )
    print("Migração v1.3 concluída:", json.dumps(res, ensure_ascii=False, indent=2))
