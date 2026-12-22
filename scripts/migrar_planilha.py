"""Script de saneamento e migração da planilha '01. Incidentes NUPAEM-SP_00.xlsx' para SQLite limpo."""

import json
import os
import re
import sys
import warnings
from datetime import datetime
import pandas as pd

warnings.filterwarnings("ignore")

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from core.database import DEFAULT_DB_PATH, _normalize_text, get_conn, init_db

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


def fix_coord(val, is_lat=True):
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


def migrate_excel_to_sqlite(excel_path: str, db_path: str = DEFAULT_DB_PATH, uf_sigla: str = "SP") -> dict:
    if os.path.exists(db_path):
        os.remove(db_path)
    init_db(db_path)
    stats = {
        "incidentes": 0, "empresas": 0, "produtos": 0, "jurisdicoes": 0,
        "autuacoes": 0, "datas_corrigidas": 0, "unidades_corrigidas": 0, "origens_padronizadas": 0,
    }

    # 1. Jurisdições
    df_jur = pd.read_excel(excel_path, sheet_name="Jurisdições")
    jur_rows = []
    for _, r in df_jur.iterrows():
        mun = clean_str(r.get("Nome do Município"))
        jur = clean_str(r.get("Jurisdição"))
        cod = clean_str(r.get("Código"))
        if mun:
            jur_rows.append((_normalize_text(mun), mun, jur, cod))
    with get_conn(db_path) as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO jurisdicoes (municipio_norm, municipio, jurisdicao, codigo_ibge) VALUES (?, ?, ?, ?)",
            jur_rows,
        )
    stats["jurisdicoes"] = len(jur_rows)

    # 2. Empreendimentos / CNPJs + merge com licencas_federais.json
    df_cnpj = pd.read_excel(excel_path, sheet_name="Lista de CNPJs", header=2)
    canal_col = next((c for c in df_cnpj.columns if "Canal" in str(c)), None)
    _lic_cands = [
        os.path.join(os.environ.get("SIGEAC_DATA_DIR", ""), "biblioteca_nacional", "licencas_federais.json") if os.environ.get("SIGEAC_DATA_DIR") else "",
        os.path.join(ROOT_DIR, "local_sigeac", "biblioteca_nacional", "licencas_federais.json"),
        os.path.join(os.path.dirname(ROOT_DIR), "subir_no_sharepoint", "SIGEAC", "biblioteca_nacional", "licencas_federais.json"),
        os.path.join(ROOT_DIR, "data", "licencas_federais.json"),
    ]
    lic_json_path = next((p for p in _lic_cands if p and os.path.exists(p)), "")
    lic_map = {}
    if os.path.exists(lic_json_path):
        with open(lic_json_path, encoding="utf-8") as f:
            for item in json.load(f):
                dig = re.sub(r"\D", "", item["cnpj"])
                lic_map[dig] = item

    emp_rows = []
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
            key,
            emp or lic.get("empresa", ""),
            clean_str(r.get("Licenciamento")),
            clean_str(r.get(canal_col)) if canal_col else "",
            clean_str(r.get("Responsável")),
            clean_str(r.get("Cargo")),
            clean_str(r.get("E-mail")),
            clean_str(r.get("Telefone")),
            clean_str(r.get("Endereço")),
            lic.get("tipologia", ""),
            lic.get("nro_lo", ""),
            lic.get("processo_lo", ""),
            lic.get("cond_comunicacao", ""),
            lic.get("cond_relatorio", ""),
            lic.get("prazo_relatorio_dias", 30),
            lic.get("status", ""),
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

    with get_conn(db_path) as conn:
        conn.executemany(
            """INSERT OR REPLACE INTO empreendimentos_licencas
            (cnpj, empresa, licenciamento, canal_envio, responsavel, cargo, emails, telefone, endereco,
             tipologia, nro_lo, processo_lo, cond_comunicacao, cond_relatorio, prazo_relatorio_dias, status_lo)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            emp_rows,
        )
    stats["empresas"] = len(emp_rows)

    # 3. Produtos Químicos
    df_prod = pd.read_excel(excel_path, sheet_name="Prods. Nomes Com.", header=1)
    noc_col = [c for c in df_prod.columns if "Nocividade" in str(c) and "Pura" in str(c)][0]
    noc_dil_col = [c for c in df_prod.columns if "Nocividade" in str(c) and "Dilu" in str(c)][0]
    prod_rows = []
    seen_p = set()
    for _, r in df_prod.iterrows():
        nome = clean_str(r.get("Nome Comercial"))
        if not nome or nome.lower() in seen_p:
            continue
        seen_p.add(nome.lower())
        prod_rows.append((
            nome,
            clean_str(r.get("(SEI)")),
            clean_date(r.get("Data da Revisão")),
            clean_str(r.get("Oleoso/Não Oleoso")),
            clean_str(r.get("SEI")),
            clean_date(r.get("Data do Laudo")),
            clean_str(r.get(noc_col)),
            clean_str(r.get(noc_dil_col)),
            clean_str(r.get("Observação")),
        ))
    with get_conn(db_path) as conn:
        conn.executemany(
            """INSERT OR REPLACE INTO produtos_quimicos
            (nome_comercial, fispq_sei, data_revisao, oleoso, laudo_sei, data_laudo, nocividade_pura, nocividade_diluida, observacao)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            prod_rows,
        )
    stats["produtos"] = len(prod_rows)

    # 4. Incidentes (aba principal)
    df_inv = pd.read_excel(excel_path, sheet_name="Investigação do Acidente", header=1)
    est_col = [c for c in df_inv.columns if "Estado da Investigação" in str(c)][0]
    proc_ai_col = [c for c in df_inv.columns if "Auto de Infração" in str(c) and "Processo" in str(c)][0]

    inc_rows = []
    ai_rows = []
    seq_by_year = {}
    now_iso = datetime.now().isoformat(timespec="seconds")


    # Carrega processos consolidados dinamicamente do config.json da UF (se existir localmente)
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

    for _, r in df_inv.iterrows():
        proc = clean_str(r.get("Processo"))
        siema = clean_str(r.get("N.º SIEMA"))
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

        lat = fix_coord(r.get("Latitude"), is_lat=True)
        lon = fix_coord(r.get("Longitude"), is_lat=False)
        if lat is not None and lon is not None and abs(lat) > 35 and abs(lon) < 35:
            lat, lon = lon, lat

        inc_rows.append((
            id_inc, uf_sigla, proc_origem, proc, siema, clean_str(r.get("Validação")), clean_str(r.get("CADINC")),
            "Legado Excel", None, clean_str(r.get("Prioridade")), clean_str(r.get("Prioridade")),
            "", clean_str(r.get("Servidor Responsável")), clean_str(r.get(est_col)), obs,
            clean_str(r.get("Resíduo Potenc./Efet.")), clean_str(r.get("Nome Comercial Harmonizado")),
            "", "", "", clean_str(r.get("Oleoso/Não-Oleoso")), clean_str(r.get("Classificação de Perigo")),
            clean_float(r.get("Quantidade Declarada")), unid, origem,
            clean_str(r.get("Ambiente Sensível Afetado")), clean_str(r.get("Tipo de Operação")),
            clean_str(r.get("Equipamento Envolvido")),
            clean_str(r.get("Causa 1")), clean_str(r.get("Causa 2")), clean_str(r.get("Causa 3")),
            clean_str(r.get("Licenciamento (Competência)")), clean_str(r.get("Empresa")), clean_str(r.get("CNPJ")),
            lat, lon, clean_str(r.get("Mun_Costa")), clean_float(r.get("Dist_Mun_Costa(Km)")),
            clean_str(r.get("Profundidade (m)")), clean_str(r.get("Localidade (Continente e Porto)")),
            clean_str(r.get("Campo de Produção / Bloco Exploratório")), clean_str(r.get("Instalação")),
            clean_str(r.get("Poço")), clean_str(r.get("Bacia Sedimentar")),
            clean_str(r.get("Município")), clean_str(r.get("Jurisdição")), 0,
            dt_inc, clean_date(r.get("Data da 1.ª Remessa ao NUPAEM-SP")),
            clean_date(r.get("Data da 1.ª Diligência")), clean_str(r.get("Doc. SEI 1ª Diligência")),
            clean_str(r.get("Autor da 1ª Diligência")), clean_str(r.get("Relatório (nº SEI)")),
            clean_str(r.get("Vistoria (nº SEI)")), clean_str(r.get("Doc. de Análise Final (SEI)")),
            clean_date(r.get("Data Doc. Final")), clean_str(r.get("Tipo de Doc. Final")),
            clean_str(r.get("Autor do Doc. Final")), clean_str(r.get("Unidade de Elaboração do Doc. Final")),
            clean_date(r.get("Data do Arquivamento")), now_iso,
        ))

        ai_num = clean_str(r.get("Auto de Infração Ibama"))
        if ai_num and ai_num.lower() not in {"não se aplica", "nao se aplica", "n/a", "-"}:
            ai_rows.append((
                id_inc, ai_num, clean_str(r.get("Fiscal")),
                clean_date(r.get("Data da Multa")), clean_float(r.get("Valor da Multa")),
                clean_str(r.get(proc_ai_col)),
            ))

    with get_conn(db_path) as conn:
        conn.executemany(
            "INSERT INTO incidentes VALUES (" + ",".join(["?"] * 61) + ")",
            inc_rows,
        )
        conn.executemany(
            "INSERT INTO autuacoes (id_incidente, nro_auto, fiscal, data_multa, valor_multa, processo_ai) VALUES (?, ?, ?, ?, ?, ?)",
            ai_rows,
        )

    stats["incidentes"] = len(inc_rows)
    stats["autuacoes"] = len(ai_rows)
    return stats


if __name__ == "__main__":
    excel = sys.argv[1] if len(sys.argv) > 1 else "01. Incidentes NUPAEM-SP_00.xlsx"
    res = migrate_excel_to_sqlite(excel)
    print("Migração concluída com sucesso:", json.dumps(res, ensure_ascii=False, indent=2))
