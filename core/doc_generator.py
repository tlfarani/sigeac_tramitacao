"""Motor Jinja2 multi-camadas: renderiza templates lidos do SharePoint ou pasta local."""

from typing import Any, Dict, Tuple
from jinja2 import BaseLoader, Environment


_ENV = Environment(loader=BaseLoader(), autoescape=False)


def render_email_from_text(template_text: str, context: Dict[str, Any]) -> Tuple[str, str]:
    """Renderiza string de template de e-mail e separa (assunto, corpo)."""
    if not template_text:
        return "", ""
    rendered = _ENV.from_string(template_text).render(**context).strip()
    lines = rendered.splitlines()
    assunto = ""
    body_lines = []
    for idx, line in enumerate(lines):
        if idx == 0 and line.upper().startswith("ASSUNTO:"):
            assunto = line.split(":", 1)[1].strip()
        else:
            body_lines.append(line)
    return assunto, "\n".join(body_lines).strip()


def render_html_from_text(template_html: str, context: Dict[str, Any]) -> str:
    """Renderiza string HTML Jinja2 compatível com o CKEditor do SEI."""
    if not template_html:
        return ""
    return _ENV.from_string(template_html).render(**context).strip()


def build_bacia_history_table_html(df_incidentes, cnpj: str = "", bacia: str = "") -> str:
    """Gera dinamicamente a tabela do item 2.5 do Laudo a partir do banco de incidentes."""
    import pandas as pd

    if df_incidentes is None or df_incidentes.empty:
        return "<p>[Sem histórico disponível no banco.]</p>"

    df = df_incidentes.copy()
    if bacia:
        termo = bacia.replace("Bacia de ", "").replace("Bacia do ", "").strip()
        df = df[df["bacia"].fillna("").str.contains(termo, case=False, na=False)]
    if cnpj:
        digits = "".join(c for c in cnpj if c.isdigit())[:8]
        if digits:
            df = df[df["cnpj"].fillna("").str.replace(r"\D", "", regex=True).str.startswith(digits)]

    df["ano"] = pd.to_datetime(df["data_incidente"], errors="coerce").dt.year
    df = df[df["ano"].between(2019, 2026)]
    if df.empty:
        return "<p>[Sem ocorrências registradas no período 2019–2026 para os filtros selecionados.]</p>"

    grp = df.groupby("ano").agg(
        qtd=("id_incidente", "count"),
        vol_total=("quantidade", lambda s: round(pd.to_numeric(s, errors="coerce").fillna(0).sum(), 3)),
        vol_medio=("quantidade", lambda s: round(pd.to_numeric(s, errors="coerce").fillna(0).mean(), 3)),
    ).reset_index()

    rows_html = [
        f"<tr><td class='Tabela_Texto_Centralizado'>{int(r['ano'])}</td>"
        f"<td class='Tabela_Texto_Centralizado'>{int(r['qtd'])}</td>"
        f"<td class='Tabela_Texto_Centralizado'>{r['vol_total']}</td>"
        f"<td class='Tabela_Texto_Centralizado'>{r['vol_medio']}</td></tr>"
        for _, r in grp.iterrows()
    ]

    return (
        "<table border='1' cellpadding='4' cellspacing='0' style='width:100%; border-collapse:collapse;'>"
        "<thead><tr>"
        "<th class='Tabela_Texto_Centralizado'>Ano</th>"
        "<th class='Tabela_Texto_Centralizado'>Quantidade de Incidentes</th>"
        "<th class='Tabela_Texto_Centralizado'>Volume Total Declarado (m³)</th>"
        "<th class='Tabela_Texto_Centralizado'>Volume Médio (m³)</th>"
        "</tr></thead><tbody>" + "".join(rows_html) + "</tbody></table>"
    )
