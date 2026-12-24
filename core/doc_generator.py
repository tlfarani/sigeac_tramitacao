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


MOTIVOS_DESPACHO_M16A = [
    ("padrao", "Padrão — Encerramento após documento conclusivo (M16a original)"),
    ("oema", "1. Competência da OEMA (Estadual/Municipal — após ciência à CETESB/OEMA)"),
    ("baixa_prioridade", "2. Baixa Prioridade / Rito Sumário (Nível 1 — sem dano ambiental relevante)"),
    ("autoria_desconhecida", "3. Autoria Não Identificada (Mancha Órfã / FOOD / Fauna Oleada sem nexo causal)"),
    ("sem_vazamento", "4. Ausência de Vazamento / Produto Contido (Dano inexistente)"),
    ("duplicidade_nao_validado", "5. Comunicado SIEMA Não Validado ou Duplicidade de Processo"),
    ("perda_objeto_lo", "6. Perda de Objeto / Acompanhamento Absorvido pelo Licenciamento (DILIC)"),
    ("outro_orgao", "7. Atendimento Encerrado por Outro Órgão (Marinha / ANP / Defesa Civil)"),
    ("incompetencia_territorial", "8. Incompetência Territorial — Redistribuição a outro NUPAEM/UF (não cadastrar local)"),
]


def render_despacho_simplificado_m16a(motivo_chave: str, context: Dict[str, Any], raw_template_padrao: str = "") -> str:
    """Gera HTML SEI (CKEditor) de Despacho Simplificado (M16a) conforme o motivo selecionado."""
    if motivo_chave == "padrao" and raw_template_padrao:
        return render_html_from_text(raw_template_padrao, context)

    sigla = str(context.get("sigla_unidade") or "NUPAEM").strip()
    oema = str(context.get("oema_sigla") or "OEMA/CETESB").strip()
    siema = str(context.get("nro_siema") or "[nº SIEMA]").strip()
    proc_sei = str(context.get("processo_sei") or "[nº Processo SEI]").strip()
    mun = str(context.get("municipio") or "[Município]").strip()
    assinante = str(context.get("assinante_nome") or "[Nome do Assinante]").strip()
    cargo = str(context.get("assinante_cargo") or "[Cargo do Assinante]").strip()

    corpos = {
        "oema": (
            f"Trata-se de acidente ambiental de competência do órgão ambiental estadual/municipal ({oema}), "
            f"registrado no SIEMA sob nº {siema}. Após comunicação formal ao órgão competente e inexistindo indícios "
            f"de impacto ambiental de competência federal, não restam diligências adicionais a serem adotadas neste {sigla}. "
            f"Restitui-se o presente processo à CENEAC para ciência e encerramento."
        ),
        "baixa_prioridade": (
            f"Trata-se de ocorrência de baixa criticidade (Rito Sumário / Nível 1), registrada no SIEMA sob nº {siema}, "
            f"envolvendo pequeno volume ou material não perigoso sem indícios de dano ambiental relevante e com ações "
            f"iniciais de limpeza/contenção adotadas. Diante da proporcionalidade da atuação fiscalizatória, não restam "
            f"diligências adicionais no âmbito deste {sigla}, sugerindo-se à CENEAC o encerramento da apuração."
        ),
        "autoria_desconhecida": (
            f"Refere-se ao registro SIEMA nº {siema} (mancha órfã / feição oleosa de origem desconhecida / fauna oleada). "
            f"Concluídas as verificações preliminares no âmbito deste {sigla}, não foram identificados elementos técnicos "
            f"suficientes para vincular embarcação, instalação ou agente poluidor ao evento, tampouco nexo de causalidade "
            f"que fundamente lavratura de auto de infração. Sugere-se à CENEAC o encerramento da ocorrência, sem prejuízo "
            f"de reabertura caso surjam novos elementos."
        ),
        "sem_vazamento": (
            f"Conforme informações constantes dos autos referentes ao registro SIEMA nº {siema}, confirmou-se que não houve "
            f"vazamento do produto para o meio ambiente (carga mantida íntegra ou totalmente contida em superfície impermeável), "
            f"inexistindo dano ambiental decorrente da ocorrência. Solicita-se à CENEAC a eventual retificação do registro "
            f"no SIEMA (volume zerado) e o encerramento da apuração no âmbito deste {sigla}."
        ),
        "duplicidade_nao_validado": (
            f"Verificou-se que o evento objeto do presente processo ({proc_sei}, SIEMA nº {siema}) corresponde a comunicado "
            f"não validado pela CENEAC ou encontra-se em duplicidade com outro processo SEI principal já em acompanhamento. "
            f"Dessa forma, não há diligências adicionais a serem adotadas neste {sigla}, restituindo-se os autos para "
            f"encerramento e arquivamento."
        ),
        "perda_objeto_lo": (
            f"Considerando as reduzidas dimensões do evento registrado no SIEMA sob nº {siema}, sua rápida dispersão e o lapso "
            f"temporal decorrido, não se vislumbram medidas adicionais de contenção ou vistoria emergencial tecnicamente "
            f"justificáveis neste {sigla}. Eventuais impactos residuais permanecem cobertos pelos programas de monitoramento "
            f"ambiental no âmbito do licenciamento federal (DILIC). Sugere-se à CENEAC o encerramento da ocorrência."
        ),
        "outro_orgao": (
            f"Considerando que o atendimento emergencial relativo ao registro SIEMA nº {siema} já foi concluído no âmbito "
            f"dos órgãos competentes atuantes (Marinha do Brasil / ANP / Defesa Civil), sem residual de emergência ambiental "
            f"ou indício de infração ambiental federal a apurar, não restam diligências adicionais neste {sigla}. "
            f"Restitui-se o processo à CENEAC para ciência e encerramento."
        ),
        "incompetencia_territorial": (
            f"Verifica-se que a ocorrência registrada no SIEMA sob nº {siema} (localizada em {mun} / área de jurisdição externa) "
            f"não se enquadra na circunscrição territorial deste {sigla}. Dessa forma, restitui-se/encaminha-se o presente "
            f"processo ao NUPAEM competente (com ciência à CENEAC) para conhecimento e adoção das providências cabíveis, "
            f"sem registro na base local desta unidade."
        ),
    }
    p_txt = corpos.get(motivo_chave, corpos["oema"])
    return (
        f'<p class="Paragrafo_Numerado_Nivel1">{p_txt}</p>\n'
        f'<p class="Texto_Justificado_Recuo_Primeira_Linha">Atenciosamente,</p>\n'
        f'<p class="Texto_Centralizado_Espacamento_Simples">(assinado eletronicamente)</p>\n'
        f'<p class="Texto_Centralizado_Espacamento_Simples"><strong>{assinante}</strong></p>\n'
        f'<p class="Texto_Centralizado_Espacamento_Simples">{cargo}</p>'
    )
