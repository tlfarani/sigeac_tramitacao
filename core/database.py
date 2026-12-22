"""Camada SQLite local (espelho das SharePoint Lists do SIGEAC Tramitação) + Metas GDAEM + LGPD."""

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
    sei_relatorio_empresa TEXT,
    sei_vistoria TEXT,
    sei_doc_final TEXT,
    data_doc_final TEXT,
    tipo_doc_final TEXT,
    autor_doc_final TEXT,
    unidade_doc_final TEXT,
    data_arquivamento TEXT,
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
    """Normaliza nº SEI removendo pontuação/espaços (reaproveitado do SisPNAPA)."""
    s = str(doc_sei or "").strip()
    if not s or s.lower() in {"nan", "none", "null", "0", "0.0"}:
        return ""
    alnum = re.sub(r"[^0-9a-zA-Z]", "", s).lower()
    return alnum if len(alnum) >= 5 else s.lower()


def mascarar_nome_servidor_lgpd(nome_raw: Any, lotacao: str = "") -> str:
    """Mascaramento parcial de nomes para relatórios compartilhados (LGPD, adaptado do SisPNAPA)."""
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
    """Adiciona uf_unidade em bancos legados migrados da v1 (nupaem_sp.db)."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(incidentes)").fetchall()}
    if "uf_unidade" not in cols:
        conn.execute("ALTER TABLE incidentes ADD COLUMN uf_unidade TEXT DEFAULT 'SP'")


def init_db(db_path: str = DEFAULT_DB_PATH) -> None:
    with get_conn(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        _ensure_migrations(conn)


def generate_next_id(db_path: str = DEFAULT_DB_PATH, prefixo_id: str = "SGC-SP", year: Optional[int] = None) -> str:
    yr = year or datetime.now().year
    prefix = f"{prefixo_id}-{yr}-"
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT id_incidente FROM incidentes WHERE id_incidente LIKE ? ORDER BY id_incidente DESC LIMIT 1",
            (prefix + "%",),
        ).fetchone()
        if row:
            try:
                seq = int(row["id_incidente"].split("-")[-1]) + 1
            except ValueError:
                seq = 1
        else:
            seq = 1
    return f"{prefix}{seq:04d}"


def check_duplicate(
    nro_siema: str,
    processo_sei: str,
    db_path: str = DEFAULT_DB_PATH,
    processos_consolidados: Optional[set] = None,
    id_excluir: str = "",
) -> List[Dict[str, Any]]:
    """Verifica duplicidade por SIEMA válido ou processo SEI normalizado (evita falsos positivos em consolidados)."""
    consolidados = processos_consolidados or set()
    found = []
    with get_conn(db_path) as conn:
        siema_clean = (nro_siema or "").strip()
        if siema_clean and siema_clean.lower() not in {"sem siema", "siema fora do ar", "pendente", "não informado"}:
            rows = conn.execute(
                "SELECT id_incidente, processo_tramitacao_sei, nro_siema, data_incidente, empresa FROM incidentes WHERE TRIM(nro_siema) = ?",
                (siema_clean,),
            ).fetchall()
            for r in rows:
                if id_excluir and r["id_incidente"] == id_excluir:
                    continue
                found.append(dict(r))

        proc_clean = (processo_sei or "").strip()
        proc_norm = normalizar_sei_comparacao(proc_clean)
        cons_norm = {normalizar_sei_comparacao(p) for p in consolidados}
        if proc_norm and proc_norm not in cons_norm:
            rows = conn.execute(
                "SELECT id_incidente, processo_origem_sei, processo_tramitacao_sei, nro_siema, data_incidente, empresa FROM incidentes"
            ).fetchall()
            for r in rows:
                if id_excluir and r["id_incidente"] == id_excluir:
                    continue
                if normalizar_sei_comparacao(r["processo_origem_sei"]) == proc_norm or normalizar_sei_comparacao(r["processo_tramitacao_sei"]) == proc_norm:
                    if r["id_incidente"] not in {x["id_incidente"] for x in found}:
                        found.append(dict(r))
    return found


def calcular_estado_investigacao(rec: Dict[str, Any]) -> str:
    est_atual = str(rec.get("estado_investigacao") or "").strip()
    if est_atual in {"0.Aguardando Revisão", "6.OEMA/Arquivamento Direto"}:
        return est_atual
    if str(rec.get("data_arquivamento") or "").strip():
        return "5.Arquivado"
    if str(rec.get("sei_doc_final") or "").strip():
        return "4.Instruído"
    if str(rec.get("sei_relatorio_empresa") or "").strip():
        return "3.Relatório Recebido"
    if str(rec.get("data_1a_diligencia") or "").strip():
        return "2.Investigação Iniciada"
    return "1.Investigação Não Iniciada"


def upsert_incidente(
    data: Dict[str, Any],
    db_path: str = DEFAULT_DB_PATH,
    prefixo_id: str = "SGC-SP",
) -> str:
    init_db(db_path)
    rec = dict(data)
    if not str(rec.get("id_incidente") or "").strip():
        rec["id_incidente"] = generate_next_id(db_path, prefixo_id=prefixo_id)
    rec["atualizado_em"] = datetime.now().isoformat(timespec="seconds")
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
) -> Dict[str, Any]:
    """Atualiza campos de tramitação/andamento de um incidente existente respeitando RBAC."""
    init_db(db_path)
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM incidentes WHERE id_incidente = ?", (id_incidente,)).fetchone()
        if not row:
            raise ValueError(f"Incidente '{id_incidente}' não encontrado.")
        rec = dict(row)

    campos_finais = dict(campos)
    if not permitir_encerramento:
        for k_bloq in ("sei_doc_final", "data_doc_final", "tipo_doc_final", "autor_doc_final", "unidade_doc_final", "data_arquivamento"):
            campos_finais.pop(k_bloq, None)
        if campos_finais.get("estado_investigacao") in {"4.Instruído", "5.Arquivado"}:
            campos_finais.pop("estado_investigacao", None)

    rec.update(campos_finais)
    rec["estado_investigacao"] = calcular_estado_investigacao(rec)
    upsert_incidente(rec, db_path=db_path)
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


def compute_metas_gdaem(
    df_inc: pd.DataFrame,
    df_aut: pd.DataFrame,
    dt_ini: str,
    dt_fim: str,
    peso_prio: float = 2.0,
    peso_nao_prio: float = 0.5,
) -> Dict[str, pd.DataFrame]:
    """
    Calcula Metas Individuais (GDAEM / AvaliaGov) deduplicando por nº SEI único:
    - Meta 1: 1ªs Diligências (data_1a_diligencia no período, únicas por sei_1a_diligencia)
    - Meta 2: Docs Finais (data_doc_final no período, únicos por sei_doc_final + Dias Equivalentes)
    - Autos de Infração (data_multa no período, únicos por nro_auto)
    """
    ts_i, ts_f = pd.Timestamp(dt_ini), pd.Timestamp(dt_fim)

    # Meta 1
    m1_rows = []
    if df_inc is not None and not df_inc.empty and "data_1a_diligencia" in df_inc.columns:
        d1 = df_inc.copy()
        d1["_dt"] = pd.to_datetime(d1["data_1a_diligencia"], errors="coerce")
        d1 = d1[d1["_dt"].between(ts_i, ts_f)]
        d1["_autor"] = d1["autor_1a_diligencia"].fillna("").astype(str).str.strip()
        d1["_sei_n"] = d1["sei_1a_diligencia"].apply(normalizar_sei_comparacao)
        d1 = d1[(d1["_autor"] != "") & (d1["_sei_n"] != "")].drop_duplicates(subset=["_sei_n"])
        if not d1.empty:
            grp = d1.groupby("_autor").size().reset_index(name="1as_Diligencias").sort_values("1as_Diligencias", ascending=False)
            grp = grp.rename(columns={"_autor": "Servidor"})
            m1_rows = grp
    df_m1 = m1_rows if isinstance(m1_rows, pd.DataFrame) else pd.DataFrame(columns=["Servidor", "1as_Diligencias"])

    # Meta 2
    df_m2 = pd.DataFrame(columns=["Servidor", "Docs_Finais", "Prioritarios", "Nao_Prioritarios", "Dias_Equivalentes"])
    if df_inc is not None and not df_inc.empty and "data_doc_final" in df_inc.columns:
        d2 = df_inc.copy()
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

    # Autos de Infração
    df_ai = pd.DataFrame(columns=["Fiscal", "Autos_Lavrados", "Valor_Total_R$"])
    if df_aut is not None and not df_aut.empty and "data_multa" in df_aut.columns:
        da = df_aut.copy()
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
) -> Dict[str, Any]:
    """
    Monta JSON padronizado para SharePoint List 'SIGEAC_Incidentes' via Power Automate.
    Corrige o bug da v1 garantindo que Title (id_incidente) NUNCA vá vazio/None.
    """
    id_inc = str(incidente.get("id_incidente") or "").strip()
    if not id_inc:
        id_inc = generate_next_id(db_path=db_path, prefixo_id=prefixo_id)

    return {
        "schema_version": "1.1",
        "Acao": acao,
        "enviado_em": datetime.now().isoformat(timespec="seconds"),
        "incidente": {
            "Title": id_inc,
            "UFUnidade": incidente.get("uf_unidade", "SP"),
            "ProcessoOrigemSEI": incidente.get("processo_origem_sei", ""),
            "ProcessoTramitacaoSEI": incidente.get("processo_tramitacao_sei", ""),
            "NumeroSIEMA": incidente.get("nro_siema", ""),
            "Validacao": incidente.get("validacao", ""),
            "Prioridade": incidente.get("prioridade", ""),
            "NivelRisco": incidente.get("nivel_risco", ""),
            "ScoreRisco": incidente.get("score_risco"),
            "FluxoID": fluxo.get("fluxo_id", ""),
            "ServidorResponsavel": incidente.get("servidor_responsavel") or fluxo.get("atribuicao_sugerida", ""),
            "EstadoInvestigacao": calcular_estado_investigacao(incidente),
            "Origem": incidente.get("origem", ""),
            "Empresa": incidente.get("empresa", ""),
            "CNPJ": incidente.get("cnpj", ""),
            "Produto": incidente.get("produto_harmonizado") or incidente.get("residuo_potencial", ""),
            "NumeroONU": incidente.get("nro_onu", ""),
            "Quantidade": incidente.get("quantidade"),
            "Unidade": incidente.get("unidade", ""),
            "Municipio": incidente.get("municipio", ""),
            "Jurisdicao": incidente.get("jurisdicao", ""),
            "Latitude": incidente.get("lat_dec"),
            "Longitude": incidente.get("lon_dec"),
            "DataIncidente": incidente.get("data_incidente", ""),
            "Data1aDiligencia": incidente.get("data_1a_diligencia", ""),
            "DocSEI1aDiligencia": incidente.get("sei_1a_diligencia", ""),
            "DocSEIRelatorio": incidente.get("sei_relatorio_empresa", ""),
            "DocSEIVistoria": incidente.get("sei_vistoria", ""),
            "DocSEIFinal": incidente.get("sei_doc_final", ""),
            "DataArquivamento": incidente.get("data_arquivamento", ""),
            "Observacoes": incidente.get("observacoes", ""),
            "PrazoRelatorioDias": fluxo.get("prazo_dias", 30),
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
