"""Popula um banco SQLite de demonstração com 5 registros 100% FICTÍCIOS (v1.3)."""

import os
import sys
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.database import DEFAULT_DB_PATH, get_conn, init_db, upsert_incidente


def seed_demo(db_path: str = DEFAULT_DB_PATH) -> int:
    init_db(db_path)
    hoje = date.today()

    demo_empresas = [
        ("00.000.000/0001-01", "Ferrovia Exemplo S.A.", "Federal", "Email SEI", "Equipe Ambiental", "Coordenação", "emergencia@ferrovia-exemplo.invalid", "", "", "Ferrovia", "LO Demo 001/2025", "02001.000001/2025-01", "Cond. 2.6 (Imediata)", "Cond. 2.6.2 (30 dias)", 30, "Vigente"),
        ("00.000.000/0002-02", "Concessionária Rodoviária Exemplo S.A.", "Federal", "Email SEI", "Equipe Ambiental", "Coordenação", "emergencia@rodovia-exemplo.invalid", "", "", "Rodovia", "LO Demo 002/2025", "02001.000002/2025-01", "Cond. 2.5 (Imediata)", "Cond. 2.5 (30 dias)", 30, "Vigente"),
        ("00.000.000/0003-03", "Operadora Offshore Exemplo S.A.", "Federal", "Email SEI", "Equipe SMS", "Gerência", "emergencia@offshore-exemplo.invalid", "", "", "Plataforma", "LO Demo 003/2025", "02022.000003/2025-01", "IN 15/2014", "PEI/RDI (30 dias)", 30, "Vigente"),
    ]
    with get_conn(db_path) as conn:
        conn.executemany(
            """INSERT OR IGNORE INTO empreendimentos_licencas
            (cnpj, empresa, licenciamento, canal_envio, responsavel, cargo, emails, telefone, endereco,
             tipologia, nro_lo, processo_lo, cond_comunicacao, cond_relatorio, prazo_relatorio_dias, status_lo)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            demo_empresas,
        )
        conn.executemany(
            "INSERT OR IGNORE INTO jurisdicoes (municipio_norm, municipio, jurisdicao, codigo_ibge) VALUES (?,?,?,?)",
            [
                ("sao paulo", "São Paulo", "São Paulo", "3550308"),
                ("campinas", "Campinas", "Campinas", "3509502"),
                ("ribeirao preto", "Ribeirão Preto", "Ribeirão Preto", "3543402"),
                ("santos", "Santos", "Santos", "3548500"),
                ("itirapina", "Itirapina", "Ribeirão Preto", "3523602"),
            ],
        )

    samples = [
        {"id_incidente": "SGC-SP-2026-0001", "uf_unidade": "SP", "processo_origem_sei": "02001.900001/2026-01", "processo_tramitacao_sei": "02001.900001/2026-01", "nro_siema": "202600000001", "validacao": "Validado", "origem": "Ferrovia", "empresa": "Ferrovia Exemplo S.A.", "cnpj": "00.000.000/0001-01", "produto_harmonizado": "Óleo Diesel", "nro_onu": "1202", "quantidade": 1.2, "unidade": "m3", "municipio": "Campinas", "jurisdicao": "Campinas", "lat_dec": -22.9056, "lon_dec": -47.0608, "prioridade": "Prioritário", "nivel_risco": "Nível 3 - Alto (Prioritário)", "score_risco": 9.0, "fluxo_id": "Fluxo 8", "servidor_responsavel": "Servidor A", "data_incidente": (hoje - timedelta(days=50)).isoformat(), "data_1a_remessa": (hoje - timedelta(days=49)).isoformat(), "data_1a_diligencia": (hoje - timedelta(days=48)).isoformat(), "sei_1a_diligencia": "90000001", "autor_1a_diligencia": "Apoio Demo"},
        {"id_incidente": "SGC-SP-2026-0002", "uf_unidade": "SP", "processo_origem_sei": "02001.900002/2026-02", "processo_tramitacao_sei": "02001.900002/2026-02", "nro_siema": "202600000002", "validacao": "Validado", "origem": "Rodovia", "empresa": "Concessionária Rodoviária Exemplo S.A.", "cnpj": "00.000.000/0002-02", "produto_harmonizado": "Etanol", "nro_onu": "1170", "quantidade": 0.4, "unidade": "m3", "municipio": "São Paulo", "jurisdicao": "São Paulo", "lat_dec": -23.5505, "lon_dec": -46.6333, "prioridade": "Não Prioritário", "nivel_risco": "Nível 2 - Médio (Não Prioritário)", "score_risco": 5.0, "fluxo_id": "Fluxo 9", "servidor_responsavel": "Servidor B", "data_incidente": (hoje - timedelta(days=38)).isoformat(), "data_1a_remessa": (hoje - timedelta(days=37)).isoformat(), "data_1a_diligencia": (hoje - timedelta(days=35)).isoformat(), "sei_1a_diligencia": "90000002", "autor_1a_diligencia": "Apoio Demo"},
        {"id_incidente": "SGC-SP-2026-0003", "uf_unidade": "SP", "processo_origem_sei": "02001.900003/2026-03", "processo_tramitacao_sei": "02001.900003/2026-03", "nro_siema": "202600000003", "validacao": "Validado", "origem": "Ferrovia", "empresa": "Ferrovia Exemplo S.A.", "cnpj": "00.000.000/0001-01", "produto_harmonizado": "Milho", "quantidade": 70.0, "unidade": "t", "municipio": "Itirapina", "jurisdicao": "Ribeirão Preto", "lat_dec": -22.2531, "lon_dec": -47.8233, "prioridade": "Não Prioritário", "nivel_risco": "Nível 1 - Baixo (Rito Sumário)", "score_risco": 3.0, "fluxo_id": "Fluxo 7", "servidor_responsavel": "UT-Ribeirão Preto", "data_incidente": (hoje - timedelta(days=25)).isoformat(), "data_1a_remessa": (hoje - timedelta(days=24)).isoformat(), "data_1a_diligencia": (hoje - timedelta(days=22)).isoformat(), "sei_1a_diligencia": "90000003", "autor_1a_diligencia": "Apoio Demo", "data_relatorio_recebido": (hoje - timedelta(days=8)).isoformat(), "sei_relatorio_empresa": "90000013"},
        {"id_incidente": "SGC-SP-2026-0004", "uf_unidade": "SP", "processo_origem_sei": "02001.900004/2026-04", "processo_tramitacao_sei": "02001.900004/2026-04", "nro_siema": "202600000004", "validacao": "Validado", "origem": "Plataforma", "bacia": "Bacia de Santos", "empresa": "Operadora Offshore Exemplo S.A.", "cnpj": "00.000.000/0003-03", "produto_harmonizado": "Óleo Diesel", "classe_perigo_9966": "A", "quantidade": 0.25, "unidade": "m3", "lat_dec": -25.1200, "lon_dec": -44.2000, "prioridade": "Prioritário", "nivel_risco": "Nível 3 - Prioritário", "score_risco": 10.0, "fluxo_id": "Fluxo 2", "servidor_responsavel": "Servidor A", "data_incidente": (hoje - timedelta(days=65)).isoformat(), "data_1a_remessa": (hoje - timedelta(days=63)).isoformat(), "data_1a_diligencia": (hoje - timedelta(days=61)).isoformat(), "sei_1a_diligencia": "90000004", "autor_1a_diligencia": "Apoio Demo", "data_relatorio_recebido": (hoje - timedelta(days=34)).isoformat(), "sei_relatorio_empresa": "90000014", "sei_doc_final": "90000024", "data_doc_final": (hoje - timedelta(days=10)).isoformat(), "tipo_doc_final": "Laudo Técnico", "autor_doc_final": "Servidor A", "nro_auto": "AI-DEMO-001", "fiscal": "Servidor A", "data_multa": (hoje - timedelta(days=8)).isoformat(), "valor_multa": 50000.0, "processo_ai": "02001.900099/2026-99"},
        {"id_incidente": "SGC-SP-2026-0005", "uf_unidade": "SP", "processo_origem_sei": "02001.900005/2026-05", "processo_tramitacao_sei": "02001.900005/2026-05", "nro_siema": "202600000005", "validacao": "Validado", "origem": "Plataforma", "bacia": "Bacia de Santos", "empresa": "Operadora Offshore Exemplo S.A.", "cnpj": "00.000.000/0003-03", "produto_harmonizado": "Erifon HD 603 HP", "classe_perigo_9966": "B", "quantidade": 0.08, "unidade": "m3", "lat_dec": -24.7000, "lon_dec": -43.5000, "prioridade": "Não Prioritário", "nivel_risco": "Nível 2 - Não Prioritário (Força Tarefa)", "score_risco": 2.0, "fluxo_id": "Fluxo 1", "servidor_responsavel": "Força Tarefa", "data_incidente": (hoje - timedelta(days=120)).isoformat(), "data_1a_remessa": (hoje - timedelta(days=119)).isoformat(), "data_1a_diligencia": (hoje - timedelta(days=118)).isoformat(), "sei_1a_diligencia": "90000005", "autor_1a_diligencia": "Apoio Demo", "data_relatorio_recebido": (hoje - timedelta(days=90)).isoformat(), "sei_relatorio_empresa": "90000015", "sei_doc_final": "90000025", "data_doc_final": (hoje - timedelta(days=30)).isoformat(), "tipo_doc_final": "Informação Técnica", "autor_doc_final": "Servidor B", "data_arquivamento": (hoje - timedelta(days=25)).isoformat()},
    ]
    for s in samples:
        upsert_incidente(s, db_path=db_path)

    with get_conn(db_path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO autuacoes (id, id_incidente, nro_auto, fiscal, data_multa, valor_multa, processo_ai) VALUES (1, 'SGC-SP-2026-0004', 'AI-DEMO-001', 'Servidor A', ?, 50000.0, '02001.900099/2026-99')",
            ((hoje - timedelta(days=8)).isoformat(),),
        )
    return len(samples)


if __name__ == "__main__":
    n = seed_demo()
    print(f"Base sintética de demonstração criada com {n} incidentes em {DEFAULT_DB_PATH}")
