"""Camada SQLite local + KPIs de Tramitação + Metas GDAEM + Payload 53 colunas SharePoint."""

import os
import re
import sqlite3
import unicodedata
from datetime import datetime
from typing import Any, Dict, List, Optional
import pandas as pd

DEFAULT_DB_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "sigeac_tramitacao.db")

_PREPOSICOES_BR = {"da", "de", "do", "das", "dos", "e", "del", "di", "du"}

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS incidentes (
    id_incidente TEXT PRIMARY KEY,
    uf_unidade TEXT DEFAULT 'SP',
    processo_origem_sei TEXT,
    processo_tramitacao_sei TEXT,
    nro_siema TEXT,
    validacao TEXT,
    cadinc TEXT,
    motor_risco TEXT,
    score_risco REAL,
    nivel_risco TEXT,
    prioridade TEXT,
    fluxo_id TEXT,
    servidor_responsavel TEXT,
    estado_investigacao TEXT,
    observacoes TEXT,
    residuo_potencial TEXT,
    produto_harmonizado TEXT,
    nro_onu TEXT,
    classe_onu TEXT,
    frases_ghs TEXT,
    oleoso TEXT,
    classe_perigo_9966 TEXT,
    quantidade REAL,
    unidade TEXT,
    origem TEXT,
    ambiente_sensivel TEXT,
    tipo_operacao TEXT,
    equipamento TEXT,
    causa_1 TEXT,
    causa_2 TEXT,
    causa_3 TEXT,
    licenciamento TEXT,
    empresa TEXT,
    cnpj TEXT,
    lat_dec REAL,
    lon_dec REAL,
    mun_costa TEXT,
    dist_costa_km REAL,
    profundidade TEXT,
    localidade TEXT,
    campo_bloco TEXT,
    instalacao TEXT,
    poco TEXT,
    bacia TEXT,
    municipio TEXT,
    jurisdicao TEXT,
    cetesb_atuou INTEGER DEFAULT 0,
    data_incidente TEXT,
    data_1a_remessa TEXT,
    data_1a_diligencia TEXT,
    sei_1a_diligencia TEXT,
    autor_1a_diligencia TEXT,
    data_relatorio_recebido TEXT,
    sei_relatorio_empresa TEXT,
    sei_vistoria TEXT,
    sei_doc_final TEXT,
    data_doc_final TEXT,
    tipo_doc_final TEXT,
    autor_doc_final TEXT,
    unidade_doc_final TEXT,
    data_arquivamento TEXT,
    prazo_relatorio_dias INTEGER DEFAULT 30,
    nro_auto TEXT,
    fiscal TEXT,
    data_multa TEXT,
    valor_multa REAL,
    processo_ai TEXT,
    atualizado_em TEXT
);

CREATE INDEX IF NOT EXISTS idx_inc_proc_tram ON incidentes(processo_tramitacao_sei);
CREATE INDEX IF NOT EXISTS idx_inc_siema ON incidentes(nro_siema);
CREATE INDEX IF NOT EXISTS idx_inc_estado ON incidentes(estado_investigacao);

CREATE TABLE IF NOT EXISTS movimentacoes_sei (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    id_incidente TEXT NOT NULL,
    tipo_evento TEXT,
    nro_sei_doc TEXT,
    data_doc TEXT,
    autor TEXT,
    unidade TEXT,
    prazo_limite TEXT,
    descricao TEXT,
    FOREIGN KEY (id_incidente) REFERENCES incidentes(id_incidente)
);

CREATE TABLE IF NOT EXISTS empreendimentos_licencas (
    cnpj TEXT PRIMARY KEY,
    empresa TEXT,
    licenciamento TEXT,
    canal_envio TEXT,
    responsavel TEXT,
    cargo TEXT,
    emails TEXT,
    telefone TEXT,
    endereco TEXT,
    tipologia TEXT,
    nro_lo TEXT,
    processo_lo TEXT,
    cond_comunicacao TEXT,
    cond_relatorio TEXT,
    prazo_relatorio_dias INTEGER DEFAULT 30,
    status_lo TEXT
);

CREATE TABLE IF NOT EXISTS produtos_quimicos (
    nome_comercial TEXT PRIMARY KEY,
    fispq_sei TEXT,
    data_revisao TEXT,
    oleoso TEXT,
    laudo_sei TEXT,
    data_laudo TEXT,
    nocividade_pura TEXT,
    nocividade_diluida TEXT,
    observacao TEXT
);

CREATE TABLE IF NOT EXISTS jurisdicoes (
    municipio_norm TEXT PRIMARY KEY,
    municipio TEXT,
    jurisdicao TEXT,
    codigo_ibge TEXT
);

CREATE TABLE IF NOT EXISTS autuacoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    id_incidente TEXT NOT NULL,
    nro_auto TEXT,
    fiscal TEXT,
    data_multa TEXT,
    valor_multa REAL,
    processo_ai TEXT,
    FOREIGN KEY (id_incidente) REFERENCES incidentes(id_incidente)
);
"""


def _normalize_text(text: str) -> str:
    s = unicodedata.normalize("NFKD", str(text or "")).encode("ASCII", "ignore").decode("ASCII")
    return " ".join(s.lower().strip().split())


def normalizar_sei_comparacao(doc_sei: Any) -> str:
    s = str(doc_sei or "").strip()
    if not s or s.lower() in {"nan", "none", "null", "0", "0.0"}:
        return ""
    alnum = re.sub(r"[^0-9a-zA-Z]", "", s).lower()
    return alnum if len(alnum) >= 5 else s.lower()


def mascarar_nome_servidor_lgpd(nome_raw: Any, lotacao: str = "") -> str:
    s = str(nome_raw or "").strip()
    if not s or s.lower() in {"nan", "none", "null", "-", "força tarefa", "a definir"} or s.lower().startswith("a definir"):
        return s
    tokens = [t for t in re.split(r"\s+", s) if _normalize_text(t) not in _PREPOSICOES_BR]
    if not tokens:
        return s

    def _abrev(tok: str) -> str:
        clean = re.sub(r"^[^A-Za-zÀ-ÖØ-öø-ÿ]+|[^A-Za-zÀ-ÖØ-öø-ÿ]+$", "", tok)
        if not clean:
            return ""
        n = 1 if len(clean) <= 2 else (2 if len(clean) == 3 else 3)
        return clean[:n].capitalize() + "."

    res = _abrev(tokens[0]) if len(tokens) == 1 else f"{_abrev(tokens[0])} {_abrev(tokens[-1])}"
    return f"{res} ({lotacao})" if lotacao else res


def get_conn(db_path: str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_migrations(conn: sqlite3.Connection) -> None:
    """Atualiza bancos SQLite legados (v1 / v1.1 / v1.2) adicionando colunas novas da v1.3."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(incidentes)").fetchall()}
    add_cols = [
        ("uf_unidade", "TEXT DEFAULT 'SP'"),
        ("data_relatorio_recebido", "TEXT"),
        ("prazo_relatorio_dias", "INTEGER DEFAULT 30"),
        ("nro_auto", "TEXT"),
        ("fiscal", "TEXT"),
        ("data_multa", "TEXT"),
        ("valor_multa", "REAL"),
        ("processo_ai", "TEXT"),
    ]
    for col_name, col_def in add_cols:
        if col_name not in cols:
            conn.execute(f"ALTER TABLE incidentes ADD COLUMN {col_name} {col_def}")


def init_db(db_path: str = DEFAULT_DB_PATH) -> None:
    with get_conn(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        _ensure_migrations(conn)


def generate_next_id(
    db_path: str = DEFAULT_DB_PATH,
    prefixo_id: str = "SGC-SP",
    year: Optional[int] = None,
    existing_ids: Optional[List[str]] = None,
) -> str:
    yr = year or datetime.now().year
    prefix = f"{prefixo_id}-{yr}-"
    max_seq = 0
    if existing_ids:
        for eid in existing_ids:
            s = str(eid or "").strip()
            if s.startswith(prefix):
                try:
                    max_seq = max(max_seq, int(s.split("-")[-1]))
                except ValueError:
                    pass
    if os.path.exists(db_path):
        with get_conn(db_path) as conn:
            rows = conn.execute(
                "SELECT id_incidente FROM incidentes WHERE id_incidente LIKE ?",
                (prefix + "%",),
            ).fetchall()
            for r in rows:
                try:
                    max_seq = max(max_seq, int(str(r["id_incidente"]).split("-")[-1]))
                except ValueError:
                    pass
    return f"{prefix}{max_seq + 1:04d}"


def check_duplicate_in_df(
    df_inc: pd.DataFrame,
    nro_siema: str,
    processo_sei: str,
    processos_consolidados: Optional[set] = None,
    id_excluir: str = "",
) -> List[Dict[str, Any]]:
    """Verifica duplicidade em memória (funciona igualmente p/ SharePoint List ou SQLite)."""
    if df_inc is None or df_inc.empty:
        return []
    consolidados = {normalizar_sei_comparacao(p) for p in (processos_consolidados or set()) if p}
    found: List[Dict[str, Any]] = []
    seen_ids = set()

    siema_clean = (nro_siema or "").strip()
    siema_valido = bool(siema_clean and siema_clean.lower() not in {"sem siema", "siema fora do ar", "pendente", "não informado"})
    proc_norm = normalizar_sei_comparacao(processo_sei)
    proc_valido = bool(proc_norm and proc_norm not in consolidados)

    if not siema_valido and not proc_valido:
        return []

    for _, r in df_inc.iterrows():
        rid = str(r.get("id_incidente") or "").strip()
        if not rid or (id_excluir and rid == id_excluir) or rid in seen_ids:
            continue
        match = False
        if siema_valido and str(r.get("nro_siema") or "").strip() == siema_clean:
            match = True
        if not match and proc_valido:
            if (
                normalizar_sei_comparacao(r.get("processo_origem_sei")) == proc_norm
                or normalizar_sei_comparacao(r.get("processo_tramitacao_sei")) == proc_norm
            ):
                match = True
        if match:
            seen_ids.add(rid)
            found.append({
                "id_incidente": rid,
                "processo_tramitacao_sei": str(r.get("processo_tramitacao_sei") or ""),
                "nro_siema": str(r.get("nro_siema") or ""),
                "data_incidente": str(r.get("data_incidente") or ""),
                "empresa": str(r.get("empresa") or ""),
            })
    return found


def check_duplicate(
    nro_siema: str,
    processo_sei: str,
    db_path: str = DEFAULT_DB_PATH,
    processos_consolidados: Optional[set] = None,
    id_excluir: str = "",
) -> List[Dict[str, Any]]:
    return check_duplicate_in_df(
        load_table_df("incidentes", db_path),
        nro_siema=nro_siema,
        processo_sei=processo_sei,
        processos_consolidados=processos_consolidados,
        id_excluir=id_excluir,
    )


def calcular_estado_investigacao(rec: Dict[str, Any]) -> str:
    est_atual = str(rec.get("estado_investigacao") or "").strip()
    if est_atual in {"0.Aguardando Revisão", "6.OEMA/Arquivamento Direto"}:
        return est_atual
    if str(rec.get("data_arquivamento") or "").strip():
        return "5.Arquivado"
    if str(rec.get("sei_doc_final") or "").strip():
        return "4.Instruído"
    if str(rec.get("sei_relatorio_empresa") or "").strip() or str(rec.get("data_relatorio_recebido") or "").strip():
        return "3.Relatório Recebido"
    if str(rec.get("data_1a_diligencia") or "").strip():
        return "2.Investigação Iniciada"
    return "1.Investigação Não Iniciada"


def upsert_incidente(
    data: Dict[str, Any],
    db_path: str = DEFAULT_DB_PATH,
    prefixo_id: str = "SGC-SP",
    forcar_estado: bool = False,
) -> str:
    init_db(db_path)
    rec = dict(data)
    if not str(rec.get("id_incidente") or "").strip():
        rec["id_incidente"] = generate_next_id(db_path, prefixo_id=prefixo_id)
    rec["atualizado_em"] = datetime.now().isoformat(timespec="seconds")
    if not (forcar_estado and str(rec.get("estado_investigacao") or "").strip()):
        rec["estado_investigacao"] = calcular_estado_investigacao(rec)

    with get_conn(db_path) as conn:
        cols_info = conn.execute("PRAGMA table_info(incidentes)").fetchall()
        valid_cols = {c["name"] for c in cols_info}
        filtered = {k: v for k, v in rec.items() if k in valid_cols}
        cols = list(filtered.keys())
        placeholders = ", ".join("?" for _ in cols)
        updates = ", ".join(f"{c}=excluded.{c}" for c in cols if c != "id_incidente")
        sql = f"INSERT INTO incidentes ({', '.join(cols)}) VALUES ({placeholders}) ON CONFLICT(id_incidente) DO UPDATE SET {updates}"
        conn.execute(sql, [filtered[c] for c in cols])
    return rec["id_incidente"]


def update_incidente_andamento(
    id_incidente: str,
    campos: Dict[str, Any],
    db_path: str = DEFAULT_DB_PATH,
    permitir_encerramento: bool = True,
    forcar_estado: bool = False,
) -> Dict[str, Any]:
    init_db(db_path)
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM incidentes WHERE id_incidente = ?", (id_incidente,)).fetchone()
        if not row:
            raise ValueError(f"Incidente '{id_incidente}' não encontrado.")
        rec = dict(row)

    campos_finais = dict(campos)
    if not permitir_encerramento:
        for k_bloq in (
            "sei_doc_final", "data_doc_final", "tipo_doc_final", "autor_doc_final",
            "unidade_doc_final", "data_arquivamento",
            "nro_auto", "fiscal", "data_multa", "valor_multa", "processo_ai",
        ):
            campos_finais.pop(k_bloq, None)
        if campos_finais.get("estado_investigacao") in {"4.Instruído", "5.Arquivado"}:
            campos_finais.pop("estado_investigacao", None)

    rec.update(campos_finais)
    if not (forcar_estado and str(rec.get("estado_investigacao") or "").strip()):
        rec["estado_investigacao"] = calcular_estado_investigacao(rec)
    upsert_incidente(rec, db_path=db_path, forcar_estado=forcar_estado)
    return rec


def delete_incidente(id_incidente: str, db_path: str = DEFAULT_DB_PATH) -> bool:
    init_db(db_path)
    with get_conn(db_path) as conn:
        conn.execute("DELETE FROM movimentacoes_sei WHERE id_incidente = ?", (id_incidente,))
        conn.execute("DELETE FROM autuacoes WHERE id_incidente = ?", (id_incidente,))
        cur = conn.execute("DELETE FROM incidentes WHERE id_incidente = ?", (id_incidente,))
        return cur.rowcount > 0


def load_table_df(table: str, db_path: str = DEFAULT_DB_PATH) -> pd.DataFrame:
    if not os.path.exists(db_path):
        init_db(db_path)
    with get_conn(db_path) as conn:
        return pd.read_sql_query(f"SELECT * FROM {table}", conn)


def lookup_empresa(cnpj: str, db_path: str = DEFAULT_DB_PATH) -> Optional[Dict[str, Any]]:
    if not cnpj or not os.path.exists(db_path):
        return None
    digits = "".join(ch for ch in str(cnpj) if ch.isdigit())
    if not digits:
        return None
    with get_conn(db_path) as conn:
        rows = conn.execute("SELECT * FROM empreendimentos_licencas").fetchall()
        exact, branch = None, None
        for r in rows:
            r_dig = "".join(ch for ch in str(r["cnpj"] or "") if ch.isdigit())
            if not r_dig:
                continue
            if r_dig == digits:
                exact = dict(r)
                break
            if len(digits) >= 8 and r_dig[:8] == digits[:8] and branch is None:
                branch = dict(r)
        return exact or branch




def upsert_empresa(emp: Dict[str, Any], db_path: str = DEFAULT_DB_PATH) -> None:
    """Insere ou atualiza empresa/licença na tabela local empreendimentos_licencas (SQLite)."""
    init_db(db_path)
    cnpj = str(emp.get("cnpj") or "").strip()
    nome = str(emp.get("empresa") or "").strip()
    key = cnpj or f"SEM_CNPJ_{_normalize_text(nome)[:30]}"
    if not key:
        return
    with get_conn(db_path) as conn:
        conn.execute(
            """INSERT OR REPLACE INTO empreendimentos_licencas
            (cnpj, empresa, licenciamento, canal_envio, responsavel, cargo, emails, telefone, endereco,
             tipologia, nro_lo, processo_lo, cond_comunicacao, cond_relatorio, prazo_relatorio_dias, status_lo)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                key,
                nome,
                str(emp.get("licenciamento") or "Federal"),
                str(emp.get("canal_envio") or "Email SEI"),
                str(emp.get("responsavel") or ""),
                str(emp.get("cargo") or ""),
                str(emp.get("emails") or ""),
                str(emp.get("telefone") or ""),
                str(emp.get("endereco") or ""),
                str(emp.get("tipologia") or ""),
                str(emp.get("nro_lo") or ""),
                str(emp.get("processo_lo") or ""),
                str(emp.get("cond_comunicacao") or ""),
                str(emp.get("cond_relatorio") or ""),
                int(emp.get("prazo_relatorio_dias") or 30),
                str(emp.get("status") or "Vigente"),
            ),
        )


def lookup_jurisdicao(municipio: str, db_path: str = DEFAULT_DB_PATH) -> str:
    if not municipio or not os.path.exists(db_path):
        return ""
    norm = _normalize_text(municipio)
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT jurisdicao FROM jurisdicoes WHERE municipio_norm = ?", (norm,)).fetchone()
        return row["jurisdicao"] if row else ""


def lookup_produto(nome: str, db_path: str = DEFAULT_DB_PATH) -> Optional[Dict[str, Any]]:
    if not nome or not os.path.exists(db_path):
        return None
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM produtos_quimicos WHERE LOWER(TRIM(nome_comercial)) = LOWER(TRIM(?))",
            (nome,),
        ).fetchone()
        return dict(row) if row else None


def _stats_dias(serie: pd.Series, meta_dias: Optional[int] = None) -> Dict[str, Any]:
    s = pd.to_numeric(serie, errors="coerce").dropna()
    s = s[(s >= 0) & (s <= 3650)]
    if s.empty:
        return {"n": 0, "media": None, "mediana": None, "min": None, "max": None, "pct_no_prazo": None}
    out = {
        "n": int(len(s)),
        "media": round(float(s.mean()), 1),
        "mediana": round(float(s.median()), 1),
        "min": round(float(s.min()), 1),
        "max": round(float(s.max()), 1),
        "pct_no_prazo": None,
    }
    if meta_dias is not None:
        out["pct_no_prazo"] = round(float((s <= meta_dias).mean() * 100.0), 1)
    return out


def compute_kpis_tramitacao(
    df_inc: pd.DataFrame,
    prazo_sla1: int = 30,
    prazo_sla2: int = 45,
) -> Dict[str, Any]:
    """
    Calcula KPIs de tramitação, gargalos de SLA, envelhecimento do estoque (backlog),
    ranking de produtos/volumes (substitui Consolidação_Prod) e desempenho por empresa (insumo DILIC).
    """
    vazio = {
        "triagem_interna": _stats_dias(pd.Series(dtype=float)),
        "espera_externa": _stats_dias(pd.Series(dtype=float)),
        "instrucao": _stats_dias(pd.Series(dtype=float)),
        "ciclo_total": _stats_dias(pd.Series(dtype=float)),
        "ciclo_prioritario": _stats_dias(pd.Series(dtype=float)),
        "ciclo_nao_prioritario": _stats_dias(pd.Series(dtype=float)),
        "atraso_comunicacao": _stats_dias(pd.Series(dtype=float)),
        "aging_backlog": pd.DataFrame(columns=["Faixa", "Qtd"]),
        "ranking_produtos": pd.DataFrame(columns=["Produto", "Unidade", "Ocorrencias", "Volume_Total"]),
        "desempenho_empresas": pd.DataFrame(columns=["Empresa", "Total", "Em_Aberto", "Vencidos_30d", "Taxa_Resposta_%"]),
    }
    if df_inc is None or df_inc.empty:
        return vazio

    d = df_inc.copy()
    dt_inc = pd.to_datetime(d.get("data_incidente"), errors="coerce")
    dt_rem = pd.to_datetime(d.get("data_1a_remessa"), errors="coerce")
    dt_dil = pd.to_datetime(d.get("data_1a_diligencia"), errors="coerce")
    dt_rel = pd.to_datetime(d.get("data_relatorio_recebido"), errors="coerce") if "data_relatorio_recebido" in d.columns else pd.Series(pd.NaT, index=d.index)
    dt_fin = pd.to_datetime(d.get("data_doc_final"), errors="coerce")
    dt_arq = pd.to_datetime(d.get("data_arquivamento"), errors="coerce")

    d["_triagem_d"] = (dt_dil - dt_rem).dt.days
    d["_espera_ext_d"] = (dt_rel - dt_dil).dt.days
    # Para Instrução: usa Relatório -> Doc Final se existir; caso contrário 1ª Diligência -> Doc Final
    d["_instrucao_d"] = (dt_fin - dt_rel.fillna(dt_dil)).dt.days
    d["_ciclo_d"] = (dt_arq - dt_rem).dt.days
    d["_atraso_com_d"] = (dt_rem - dt_inc).dt.days
    eh_prio = d.get("prioridade", pd.Series("", index=d.index)).fillna("").astype(str).str.strip().str.lower() == "prioritário"

    # Aging do Backlog (processos em aberto sem arquivamento/OEMA)
    est_s = d.get("estado_investigacao", pd.Series("", index=d.index)).fillna("").astype(str)
    mask_aberto = ~est_s.isin(["5.Arquivado", "6.OEMA/Arquivamento Direto"])
    dt_ref_ab = dt_rem.fillna(dt_dil).fillna(dt_inc)
    idade_ab = (pd.Timestamp.today() - dt_ref_ab[mask_aberto]).dt.days.dropna()
    faixas_lbl = ["0–30 dias", "31–60 dias", "61–180 dias", "> 180 dias"]
    bins = pd.cut(idade_ab, bins=[-1, 30, 60, 180, 100000], labels=faixas_lbl)
    aging_df = bins.value_counts().reindex(faixas_lbl, fill_value=0).reset_index()
    aging_df.columns = ["Faixa", "Qtd"]

    # Ranking de Produtos & Volumes (substitui Consolidação_Prod)
    prod_col = d["produto_harmonizado"].fillna("").astype(str).str.strip() if "produto_harmonizado" in d.columns else pd.Series("", index=d.index)
    res_col = d["residuo_potencial"].fillna("").astype(str).str.strip() if "residuo_potencial" in d.columns else pd.Series("", index=d.index)
    d["_prod"] = prod_col.where(prod_col != "", res_col)
    d["_prod"] = d["_prod"].replace("", "Não informado")
    d["_unid"] = d.get("unidade", pd.Series("", index=d.index)).fillna("").astype(str).str.strip().replace("", "-")
    d["_qtd"] = pd.to_numeric(d.get("quantidade"), errors="coerce").fillna(0.0)
    rank_prod = (
        d[d["_prod"] != "Não informado"]
        .groupby(["_prod", "_unid"], as_index=False)
        .agg(Ocorrencias=("id_incidente", "count"), Volume_Total=("_qtd", "sum"))
        .rename(columns={"_prod": "Produto", "_unid": "Unidade"})
        .sort_values("Ocorrencias", ascending=False)
        .head(20)
        .reset_index(drop=True)
    )
    rank_prod["Volume_Total"] = rank_prod["Volume_Total"].round(3)

    # Desempenho & SLA por Empresa (Top 12 — insumo direto para DILIC)
    d["_emp"] = d.get("empresa", pd.Series("", index=d.index)).fillna("").astype(str).str.strip().replace("", "Não informada")
    d["_aberto"] = mask_aberto
    d["_venc30"] = (est_s == "2.Investigação Iniciada") & (((pd.Timestamp.today() - dt_dil).dt.days) > prazo_sla1)
    d["_resp_ok"] = d.get("sei_relatorio_empresa", pd.Series("", index=d.index)).fillna("").astype(str).str.strip().ne("") | dt_rel.notna()
    d["_exigiu_dil"] = dt_dil.notna()
    emp_grp = (
        d[d["_emp"] != "Não informada"]
        .groupby("_emp", as_index=False)
        .agg(
            Total=("id_incidente", "count"),
            Em_Aberto=("_aberto", "sum"),
            Vencidos_30d=("_venc30", "sum"),
            Com_Dilig=("_exigiu_dil", "sum"),
            Respondidos=("_resp_ok", "sum"),
        )
        .rename(columns={"_emp": "Empresa"})
    )
    emp_grp["Taxa_Resposta_%"] = emp_grp.apply(
        lambda r: round(float(r["Respondidos"]) / float(r["Com_Dilig"]) * 100.0, 1) if r["Com_Dilig"] > 0 else 0.0,
        axis=1,
    )
    emp_grp = emp_grp.sort_values("Total", ascending=False).head(12)[
        ["Empresa", "Total", "Em_Aberto", "Vencidos_30d", "Taxa_Resposta_%"]
    ].reset_index(drop=True)

    return {
        "triagem_interna": _stats_dias(d["_triagem_d"], meta_dias=5),
        "espera_externa": _stats_dias(d["_espera_ext_d"], meta_dias=prazo_sla1),
        "instrucao": _stats_dias(d["_instrucao_d"]),
        "ciclo_total": _stats_dias(d["_ciclo_d"]),
        "ciclo_prioritario": _stats_dias(d.loc[eh_prio, "_ciclo_d"]),
        "ciclo_nao_prioritario": _stats_dias(d.loc[~eh_prio, "_ciclo_d"]),
        "atraso_comunicacao": _stats_dias(d["_atraso_com_d"], meta_dias=1),
        "aging_backlog": aging_df,
        "ranking_produtos": rank_prod,
        "desempenho_empresas": emp_grp,
    }


def compute_metas_gdaem(
    df_inc: pd.DataFrame,
    df_aut: Optional[pd.DataFrame],
    dt_ini: str,
    dt_fim: str,
    peso_prio: float = 2.0,
    peso_nao_prio: float = 0.5,
    excluir_oema_meta2: bool = True,
) -> Dict[str, pd.DataFrame]:
    """Calcula Metas GDAEM deduplicando por nº SEI único (lê Autos tanto de df_aut quanto das colunas flat de df_inc)."""
    ts_i, ts_f = pd.Timestamp(dt_ini), pd.Timestamp(dt_fim)

    # Meta 1
    df_m1 = pd.DataFrame(columns=["Servidor", "1as_Diligencias"])
    if df_inc is not None and not df_inc.empty and "data_1a_diligencia" in df_inc.columns:
        d1 = df_inc.copy()
        d1["_dt"] = pd.to_datetime(d1["data_1a_diligencia"], errors="coerce")
        d1 = d1[d1["_dt"].between(ts_i, ts_f)]
        d1["_autor"] = d1["autor_1a_diligencia"].fillna("").astype(str).str.strip()
        d1["_sei_n"] = d1["sei_1a_diligencia"].apply(normalizar_sei_comparacao)
        d1 = d1[(d1["_autor"] != "") & (d1["_sei_n"] != "")].drop_duplicates(subset=["_sei_n"])
        if not d1.empty:
            df_m1 = (
                d1.groupby("_autor").size()
                .reset_index(name="1as_Diligencias")
                .rename(columns={"_autor": "Servidor"})
                .sort_values("1as_Diligencias", ascending=False)
            )

    # Meta 2
    df_m2 = pd.DataFrame(columns=["Servidor", "Docs_Finais", "Prioritarios", "Nao_Prioritarios", "Dias_Equivalentes"])
    if df_inc is not None and not df_inc.empty and "data_doc_final" in df_inc.columns:
        d2 = df_inc.copy()
        if excluir_oema_meta2 and "estado_investigacao" in d2.columns:
            d2 = d2[d2["estado_investigacao"].fillna("").astype(str).str.strip() != "6.OEMA/Arquivamento Direto"]
        d2["_dt"] = pd.to_datetime(d2["data_doc_final"], errors="coerce")
        d2 = d2[d2["_dt"].between(ts_i, ts_f)]
        d2["_autor"] = d2["autor_doc_final"].fillna("").astype(str).str.strip()
        d2["_sei_n"] = d2["sei_doc_final"].apply(normalizar_sei_comparacao)
        d2["_eh_prio"] = d2["prioridade"].fillna("").astype(str).str.strip().str.lower() == "prioritário"
        d2 = d2[(d2["_autor"] != "") & (d2["_sei_n"] != "")].drop_duplicates(subset=["_sei_n"])
        if not d2.empty:
            d2["_eq"] = d2["_eh_prio"].apply(lambda p: peso_prio if p else peso_nao_prio)
            df_m2 = (
                d2.groupby("_autor")
                .agg(
                    Docs_Finais=("_sei_n", "count"),
                    Prioritarios=("_eh_prio", "sum"),
                    Dias_Equivalentes=("_eq", "sum"),
                )
                .reset_index()
                .rename(columns={"_autor": "Servidor"})
            )
            df_m2["Prioritarios"] = df_m2["Prioritarios"].astype(int)
            df_m2["Nao_Prioritarios"] = (df_m2["Docs_Finais"] - df_m2["Prioritarios"]).astype(int)
            df_m2["Dias_Equivalentes"] = df_m2["Dias_Equivalentes"].round(1)
            df_m2 = df_m2[["Servidor", "Docs_Finais", "Prioritarios", "Nao_Prioritarios", "Dias_Equivalentes"]].sort_values("Dias_Equivalentes", ascending=False)

    # Autos de Infração (usa df_aut se preenchido, senão lê colunas flat de df_inc — modo SharePoint único!)
    df_ai_src = df_aut if (df_aut is not None and not df_aut.empty) else (
        df_inc[["nro_auto", "fiscal", "data_multa", "valor_multa"]].copy()
        if (df_inc is not None and not df_inc.empty and "nro_auto" in df_inc.columns)
        else pd.DataFrame()
    )
    df_ai = pd.DataFrame(columns=["Fiscal", "Autos_Lavrados", "Valor_Total_R$"])
    if not df_ai_src.empty and "data_multa" in df_ai_src.columns:
        da = df_ai_src.copy()
        da["_dt"] = pd.to_datetime(da["data_multa"], errors="coerce")
        da = da[da["_dt"].between(ts_i, ts_f)]
        da["_fiscal"] = da["fiscal"].fillna("Não informado").astype(str).str.strip().replace("", "Não informado")
        da["_auto_n"] = da["nro_auto"].apply(normalizar_sei_comparacao)
        da["_val"] = pd.to_numeric(da["valor_multa"], errors="coerce").fillna(0.0)
        da = da[da["_auto_n"] != ""].drop_duplicates(subset=["_auto_n"])
        if not da.empty:
            df_ai = (
                da.groupby("_fiscal")
                .agg(**{"Autos_Lavrados": ("_auto_n", "count"), "Valor_Total_R$": ("_val", "sum")})
                .reset_index()
                .rename(columns={"_fiscal": "Fiscal"})
                .sort_values("Autos_Lavrados", ascending=False)
            )
            df_ai["Valor_Total_R$"] = df_ai["Valor_Total_R$"].round(2)

    return {"meta1": df_m1.reset_index(drop=True), "meta2": df_m2.reset_index(drop=True), "autos": df_ai.reset_index(drop=True)}


def build_power_automate_payload(
    incidente: Dict[str, Any],
    fluxo: Dict[str, Any],
    db_path: str = DEFAULT_DB_PATH,
    prefixo_id: str = "SGC-SP",
    acao: str = "Upsert",
    existing_ids: Optional[List[str]] = None,
    forcar_estado: bool = False,
) -> Dict[str, Any]:
    """Monta JSON padronizado de 53 colunas para SharePoint List 'SIGEAC_Incidentes'."""
    id_inc = str(incidente.get("id_incidente") or "").strip()
    if not id_inc:
        id_inc = generate_next_id(db_path=db_path, prefixo_id=prefixo_id, existing_ids=existing_ids)

    cetesb_flag = "Sim" if str(incidente.get("cetesb_atuou", "")).strip().lower() in {"1", "true", "sim"} else "Não"
    if forcar_estado and str(incidente.get("estado_investigacao") or "").strip():
        estado_final = str(incidente.get("estado_investigacao")).strip()
    else:
        estado_final = calcular_estado_investigacao(incidente)

    return {
        "schema_version": "1.3",
        "Acao": acao,
        "enviado_em": datetime.now().isoformat(timespec="seconds"),
        "incidente": {
            "Title": id_inc,
            "UFUnidade": str(incidente.get("uf_unidade") or "SP"),
            "ProcessoOrigemSEI": str(incidente.get("processo_origem_sei") or ""),
            "ProcessoTramitacaoSEI": str(incidente.get("processo_tramitacao_sei") or ""),
            "NumeroSIEMA": str(incidente.get("nro_siema") or ""),
            "Validacao": str(incidente.get("validacao") or ""),
            "CADINC": str(incidente.get("cadinc") or ""),
            "Prioridade": str(incidente.get("prioridade") or ""),
            "NivelRisco": str(incidente.get("nivel_risco") or ""),
            "ScoreRisco": incidente.get("score_risco"),
            "FluxoID": str(fluxo.get("fluxo_id") or incidente.get("fluxo_id") or ""),
            "ServidorResponsavel": str(incidente.get("servidor_responsavel") or fluxo.get("atribuicao_sugerida") or ""),
            "EstadoInvestigacao": estado_final,
            "Origem": str(incidente.get("origem") or ""),
            "AmbienteSensivel": str(incidente.get("ambiente_sensivel") or ""),
            "Empresa": str(incidente.get("empresa") or ""),
            "CNPJ": str(incidente.get("cnpj") or ""),
            "Licenciamento": str(incidente.get("licenciamento") or ""),
            "Produto": str(incidente.get("produto_harmonizado") or incidente.get("residuo_potencial") or ""),
            "NumeroONU": str(incidente.get("nro_onu") or ""),
            "ClassePerigo9966": str(incidente.get("classe_perigo_9966") or ""),
            "Quantidade": incidente.get("quantidade"),
            "Unidade": str(incidente.get("unidade") or ""),
            "Municipio": str(incidente.get("municipio") or ""),
            "Jurisdicao": str(incidente.get("jurisdicao") or ""),
            "Localidade": str(incidente.get("localidade") or ""),
            "Bacia": str(incidente.get("bacia") or ""),
            "Latitude": incidente.get("lat_dec"),
            "Longitude": incidente.get("lon_dec"),
            "DistCostaKm": incidente.get("dist_costa_km"),
            "Profundidade": str(incidente.get("profundidade") or ""),
            "CetesbAtuou": cetesb_flag,
            "DataIncidente": str(incidente.get("data_incidente") or ""),
            "Data1aRemessa": str(incidente.get("data_1a_remessa") or ""),
            "Data1aDiligencia": str(incidente.get("data_1a_diligencia") or ""),
            "DocSEI1aDiligencia": str(incidente.get("sei_1a_diligencia") or ""),
            "Autor1aDiligencia": str(incidente.get("autor_1a_diligencia") or ""),
            "DataRelatorioRecebido": str(incidente.get("data_relatorio_recebido") or ""),
            "DocSEIRelatorio": str(incidente.get("sei_relatorio_empresa") or ""),
            "DocSEIVistoria": str(incidente.get("sei_vistoria") or ""),
            "DocSEIFinal": str(incidente.get("sei_doc_final") or ""),
            "DataDocFinal": str(incidente.get("data_doc_final") or ""),
            "TipoDocFinal": str(incidente.get("tipo_doc_final") or ""),
            "AutorDocFinal": str(incidente.get("autor_doc_final") or ""),
            "UnidadeDocFinal": str(incidente.get("unidade_doc_final") or ""),
            "DataArquivamento": str(incidente.get("data_arquivamento") or ""),
            "PrazoRelatorioDias": int(fluxo.get("prazo_dias", incidente.get("prazo_relatorio_dias", 30)) or 30),
            "Observacoes": str(incidente.get("observacoes") or ""),
            "AutoInfracao": str(incidente.get("nro_auto") or ""),
            "Fiscal": str(incidente.get("fiscal") or ""),
            "DataMulta": str(incidente.get("data_multa") or ""),
            "ValorMulta": incidente.get("valor_multa"),
            "ProcessoAI": str(incidente.get("processo_ai") or ""),
        },
        "notificacao_teams": {
            "alertar_chefe": bool(fluxo.get("alertar_chefe", False)),
            "mensagem": (
                f"[{id_inc} | {incidente.get('nivel_risco')}] "
                f"{incidente.get('processo_tramitacao_sei')} | "
                f"{incidente.get('origem')} - {incidente.get('empresa')} ({incidente.get('municipio')}) "
                f"-> {fluxo.get('fluxo_nome')}"
            ),
        },
    }
