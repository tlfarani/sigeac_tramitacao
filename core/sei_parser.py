"""Parser determinístico (v1.10) para ZIP/PDF do SEI-Ibama / SIEMA (layout antigo e pós-out/2026) / SISO-ANP / P2R2."""

import difflib
import io
import os
import re
import unicodedata
import zipfile
from typing import Any, Dict, List, Optional, Tuple
from lxml import html as lhtml

ESTADOS_BR_EXTENSO = (
    "Acre|Alagoas|Amap[áa]|Amazonas|Bahia|Cear[áa]|Distrito Federal|Esp[íi]rito Santo|"
    "Goi[áa]s|Maranh[ãa]o|Mato Grosso do Sul|Mato Grosso|Minas Gerais|Par[áa]|Para[íi]ba|"
    "Paran[áa]|Pernambuco|Piau[íi]|Rio de Janeiro|Rio Grande do Norte|Rio Grande do Sul|"
    "Rond[ôo]nia|Roraima|Santa Catarina|S[ãa]o Paulo|Sergipe|Tocantins"
)
UFS_BR_SIGLA = "AC|AL|AM|AP|BA|CE|DF|ES|GO|MA|MG|MS|MT|PA|PB|PE|PI|PR|RJ|RN|RO|RR|RS|SC|SE|SP|TO"


def _norm_ascii(s: Any) -> str:
    txt = unicodedata.normalize("NFKD", str(s or "")).encode("ASCII", "ignore").decode("ASCII")
    return re.sub(r"\s+", " ", txt.lower()).strip()


def _dms_to_decimal(deg: float, minute: float, sec: float, hemi: str = "") -> float:
    sign = -1.0 if (deg < 0 or hemi.upper() in {"S", "W", "O"}) else 1.0
    val = abs(deg) + abs(minute) / 60.0 + abs(sec) / 3600.0
    return round(sign * val, 6)


def parse_coordinate(raw_str: str, is_lat: bool = True) -> Optional[float]:
    if not raw_str:
        return None
    s = raw_str.strip().replace(",", ".")
    pat_dms = r"([+-]?\d{1,2})\s*[°º]\s*(\d{1,2})\s*['’′]\s*(\d{1,2}(?:\.\d+)?)\s*[\"”″]?\s*([NSWO])?"
    m = re.search(pat_dms, s, re.I)
    if m:
        deg, mn, sc, hemi = float(m.group(1)), float(m.group(2)), float(m.group(3)), (m.group(4) or "")
        val = _dms_to_decimal(deg, mn, sc, hemi)
        if val > 0:
            val = -val
        return val
    m2 = re.search(r"([NSWO])?\s*([+-]?\d{1,2}\.\d+)", s, re.I)
    if m2:
        val = float(m2.group(2))
        if val > 0:
            val = -val
        return round(val, 6)
    return None


def _parse_number_smart(raw: str) -> Optional[float]:
    """Interpreta números PT-BR ('0,00002', '200.000', '1.250,50') e EN ('0.00002', '12.5')."""
    s = re.sub(r"[^\d\.,]", "", str(raw or "").strip())
    if not s:
        return None
    try:
        if "." in s and "," in s:
            if s.rfind(",") > s.rfind("."):
                return float(s.replace(".", "").replace(",", "."))
            return float(s.replace(",", ""))
        if "," in s:
            return float(s.replace(",", "."))
        if "." in s:
            parts = s.split(".")
            if len(parts) > 2:
                return float("".join(parts))
            # Ex.: '200.000' -> milhar PT-BR se parte inteira >= 1 e exatamente 3 dígitos decimais
            if parts[0] != "0" and len(parts[1]) == 3 and int(parts[0]) >= 1:
                return float("".join(parts))
            return float(s)
        return float(s)
    except Exception:
        return None


def _normalizar_unidade_qtd(qtd: Optional[float], unid_raw: str) -> Tuple[Optional[float], str]:
    if qtd is None:
        return None, "m3"
    u = str(unid_raw or "").strip().lower()
    if u in {"l", "litro", "litros"}:
        return round(qtd / 1000.0, 6), "m3"
    if u in {"kg", "quilo", "quilos"}:
        return round(qtd / 1000.0, 6), "t"
    if u in {"ton", "tonelada", "toneladas", "t"}:
        return round(qtd, 6), "t"
    if u.startswith("unid"):
        return round(qtd, 6), "unidade"
    if "m" in u or u == "":
        return round(qtd, 6), "m3"
    return round(qtd, 6), u


def _extract_text_from_pdf_bytes(pdf_bytes: bytes) -> str:
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(pdf_bytes))
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception:
        return ""


def _extract_text_from_html_bytes(html_bytes: bytes) -> str:
    try:
        try:
            raw = html_bytes.decode("utf-8")
        except UnicodeDecodeError:
            raw = html_bytes.decode("latin-1", errors="replace")
        doc = lhtml.fromstring(raw)
        for bad in doc.xpath("//style | //script"):
            bad.drop_tree()
        for el in doc.xpath("//br | //p | //div | //tr | //li | //h1 | //h2 | //h3 | //h4 | //h5 | //h6"):
            el.tail = "\n" + (el.tail or "")
        for td in doc.xpath("//td | //th"):
            td.tail = " | " + (td.tail or "")
        txt = doc.text_content()
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in txt.splitlines()]
        return "\n".join(ln for ln in lines if ln)
    except Exception:
        return ""


def _extract_processo_from_filename(filename: str) -> str:
    base = os.path.basename(str(filename or ""))
    m = re.search(r"(\d{5}\.\d{6})[_\-\/](\d{4})[_\-](\d{2})", base)
    if m:
        return f"{m.group(1)}/{m.group(2)}-{m.group(3)}"
    return ""


def _format_cnpj(raw: str) -> str:
    d = re.sub(r"\D", "", raw)
    if len(d) == 14:
        return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"
    return raw.strip()


def _limpar_bacia_texto(raw: str) -> str:
    s = re.sub(r"\s+", " ", str(raw or "")).strip()
    s = re.sub(r"\s+(?:Mar|Terra)$", "", s, flags=re.I).strip()
    if re.search(r"bacia\s+de\s+campo\b", s, re.I):
        s = re.sub(r"bacia\s+de\s+campo\b", "Bacia de Campos", s, flags=re.I)
    return s


def _normalizar_municipio_catalogo(cand: str, jurisdicoes_uf: Optional[Dict[str, Dict[str, Any]]] = None) -> str:
    """Limpa e, se houver dicionário da UF (jurisdicoes.json), corrige acentuação e pequenos typos (ex.: Fernadópolis -> Fernandópolis)."""
    s = re.sub(r"^(?:munic[íi]pio\s+de|cidade\s+de|de|da|do|em)\s+", "", str(cand or "").strip(), flags=re.I)
    s = re.sub(r"\s*[/,\-–]\s*(?:" + UFS_BR_SIGLA + r"|" + ESTADOS_BR_EXTENSO + r")\s*$", "", s, flags=re.I).strip(" .,-–/")
    if not s or len(s) < 3:
        return ""
    if isinstance(jurisdicoes_uf, dict) and jurisdicoes_uf:
        norm = _norm_ascii(s)
        if norm in jurisdicoes_uf:
            return str(jurisdicoes_uf[norm].get("municipio") or s).title()
        # Fuzzy match conservador (cutoff 0.86) para corrigir typos como 'Fernadópolis'
        hits = difflib.get_close_matches(norm, list(jurisdicoes_uf.keys()), n=1, cutoff=0.86)
        if hits:
            return str(jurisdicoes_uf[hits[0]].get("municipio") or s).title()
    return s


def _extrair_municipio_e_localidade(
    text: str,
    docs: Optional[List[Dict[str, str]]] = None,
    jurisdicoes_uf: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[str, str, Optional[Dict[str, str]]]:
    """
    Extrai (municipio, localidade, retificacao_municipio) cobrindo:
      1) Retificação explícita em Despacho posterior ("ocorreu, de fato, no município de X")
      2) Novo SIEMA (pós-out/2026): "Endereço/Localização\\n<trecho> - <Município>, <Estado>"
      3) SIEMA antigo & P2R2: "UF/Município" / "Município:"
      4) E-mails / Despachos / Narrativa: "no município de <Nome>/UF"
      5) Fallback p/ PDFs escaneados: pista em e-mail CETESB/OEMA (<municipio>_cetesb@sp.gov.br)
    """
    mun_inicial = ""
    loc_val = ""
    retif_mun: Optional[Dict[str, str]] = None

    # Camada 1: Novo SIEMA (pós-out/2026) — Endereço/Localização
    m_end = re.search(r"Endere[çc]o/Localiza[çc][ãa]o[ \t]*\n[ \t]*([^\n]{3,180})", text, re.I)
    if m_end:
        linha_end = m_end.group(1).strip()
        # Padrão: "<trecho> - <Município>, <Estado por extenso ou UF>"
        m_cat = re.search(
            r"^(.*?)\s*[-–]\s*([A-ZÀ-ÿ][A-Za-zÀ-ÿ\s'\-]{2,45}?)\s*,\s*(?:" + ESTADOS_BR_EXTENSO + r"|" + UFS_BR_SIGLA + r")\b",
            linha_end,
            re.I,
        )
        if m_cat:
            trecho = m_cat.group(1).strip(" .-–")
            mun_inicial = _normalizar_municipio_catalogo(m_cat.group(2), jurisdicoes_uf)
            if trecho:
                loc_val = trecho
        else:
            # Padrão sem hífen: "<Município>, <Estado>" ou "<trecho> (<Município>/UF)"
            m_cat2 = re.search(
                r"([A-ZÀ-ÿ][A-Za-zÀ-ÿ\s'\-]{2,45}?)\s*[,/]\s*(?:" + ESTADOS_BR_EXTENSO + r"|" + UFS_BR_SIGLA + r")\b",
                linha_end,
                re.I,
            )
            if m_cat2:
                mun_inicial = _normalizar_municipio_catalogo(m_cat2.group(1), jurisdicoes_uf)
            if not loc_val:
                loc_val = linha_end

    # Camada 2: SIEMA antigo (UF/Município) e formulário P2R2 (Município:)
    if not mun_inicial:
        m_old = re.search(
            r"(?:UF/Munic[íi]pio|Munic[íi]pio)\s*:?[ \t]*(?:(?:" + UFS_BR_SIGLA + r")\s*[/\- ]+)?([A-ZÀ-ÿ][A-Za-zÀ-ÿ '\-]{2,40}?)(?:/(?:" + UFS_BR_SIGLA + r")|\n|Endere[çc]o|Coordenadas|Lat|CNPJ|$)",
            text,
            re.I,
        )
        if m_old:
            cand = m_old.group(1).strip()
            if not re.search(r"^(?:n[ãa]o informado|que ocorre|onde|em que)", cand, re.I):
                mun_inicial = _normalizar_municipio_catalogo(cand, jurisdicoes_uf)

    # Camada 3: Narrativa / E-mail ("no município de Fernandópolis/SP")
    if not mun_inicial:
        for m_nar in re.finditer(
            r"munic[íi]pio de\s+([A-ZÀ-ÿ][A-Za-zÀ-ÿ '\-]{2,40}?)(?:/(?:" + UFS_BR_SIGLA + r")|,|\.|\n|\s+e\s+)",
            text,
            re.I,
        ):
            cand = _normalizar_municipio_catalogo(m_nar.group(1), jurisdicoes_uf)
            if cand:
                mun_inicial = cand
                break

    # Camada 4: Fallback para PDFs escaneados sem texto — pista em e-mail CETESB/OEMA validado em jurisdicoes.json
    if not mun_inicial and isinstance(jurisdicoes_uf, dict) and jurisdicoes_uf:
        for m_em in re.finditer(r"\b([a-z]{4,25})(?:_cetesb|@cetesbnet)", text, re.I):
            tok = _norm_ascii(m_em.group(1))
            if tok in jurisdicoes_uf:
                mun_inicial = str(jurisdicoes_uf[tok].get("municipio") or tok).title()
                break

    # Camada 5: Retificação explícita em Despachos posteriores (ex.: UT Caraguatatuba corrigindo Angra dos Reis -> São Sebastião)
    mun_final = mun_inicial
    for d in (docs or []):
        arq = str(d.get("arquivo") or "").lower()
        txt_d = str(d.get("texto") or "")
        if not txt_d or not any(k in arq for k in ("despacho", "informacao", "laudo", "relatorio")):
            continue
        m_ret = re.search(
            r"(?:ocorreu,?\s+de\s+fato,?\s+no\s+munic[íi]pio\s+de|localiza[çc][ãa]o\s+correta[^.\n]{0,30}munic[íi]pio\s+de|"
            r"retifica[çc][ãa]o[^.\n]{0,60}para\s+(?:o\s+munic[íi]pio\s+de\s+)?)\s*([A-ZÀ-ÿ][A-Za-zÀ-ÿ '\-]{2,40}?)(?:/(?:" + UFS_BR_SIGLA + r")|,|\.|\n)",
            txt_d,
            re.I,
        )
        if m_ret:
            mun_corr = _normalizar_municipio_catalogo(m_ret.group(1), jurisdicoes_uf)
            if mun_corr and _norm_ascii(mun_corr) != _norm_ascii(mun_inicial):
                retif_mun = {
                    "de": mun_inicial or "(não identificado)",
                    "para": mun_corr,
                    "doc_sei": d.get("sei") or d.get("arquivo", ""),
                }
                mun_final = mun_corr

    # Localidade complementar caso não tenha vindo do Endereço/Localização
    if not loc_val:
        m_loc = re.search(r"(Km\s*(?:Ferrovi[áa]rio\s*)?\d+\s*\+\s*\d+[^\n\)]{0,30}|Endere[çc]o\s*:?\s*\d+\+\d+[^\n]{0,30})", text, re.I)
        if m_loc:
            loc_val = m_loc.group(1).replace("Endereço:", "").strip(" )")

    return mun_final, loc_val, retif_mun


def _detectar_explosao_incendio(docs: List[Dict[str, str]], full_text: str) -> bool:
    """
    Detecta explosão/incêndio real nos autos evitando falsos positivos em:
    - FDS / FISPQ ("Medidas de combate a incêndio", "Perigo de explosão")
    - Rótulo em branco do formulário P2R2 ("Explosão/ incêndio" sem marcação ✓/✔/☑)
    - Roteiros/checklists de vistoria ("risco de incêndio", "que não gere faísca")
    - Frases de negação ("não houve incêndio", "sem incêndio/explosão")
    """
    for d in (docs or []):
        arq = str(d.get("arquivo") or "").lower()
        txt = str(d.get("texto") or "")
        if not txt or any(k in arq for k in ("fds", "fispq")):
            continue
        if re.search(r"Consequ[êe]ncias do Acidente[ \t]*\n[ \t]*[^\n]*(?:explos[aã]o|inc[eê]ndio)", txt, re.I):
            return True
        if re.search(r"Relat[óo]rio\s+Comunicado\s*#\d+[\s\S]{0,80}\bV[áa]lida\b[ \t]*\n[ \t]*[^\n]*(?:explos[aã]o|inc[eê]ndio)", txt, re.I):
            return True
        if re.search(r"(?:Explos[aã]o\s*/\s*inc[eê]ndio[ \t]*[✓✔☑]|[✓✔☑][ \t]*Explos[aã]o\s*/\s*inc[eê]ndio)", txt, re.I):
            return True

    partes_validas = []
    if docs:
        for d in docs:
            arq = str(d.get("arquivo") or "").lower()
            txt = str(d.get("texto") or "")
            if not txt:
                continue
            if any(k in arq for k in ("fds", "fispq", "check_list", "checklist", "roteiro_de_inspecao")):
                continue
            if re.search(r"medidas de combate a inc[eê]ndio|ficha com dados de seguran[çc]a|ficha de informa[çc][õo]es de seguran[çc]a", txt, re.I):
                continue
            txt_clean = re.sub(r"Desastre natural\s+Explos[aã]o/\s*inc[eê]ndio\s+Mortandade de peixes", " ", txt, flags=re.I)
            partes_validas.append(txt_clean)
        texto_busca = "\n".join(partes_validas)
    else:
        texto_busca = full_text or ""

    if not texto_busca.strip():
        return False

    texto_busca = re.sub(
        r"(?:risco\s+de\s+inc[eê]ndio|combate\s+a\s+inc[eê]ndio|preven[çc][ãa]o\s+de\s+inc[eê]ndio|perigo\s+de\s+explos[aã]o|"
        r"n[ãa]o\s+houve\s+(?:inc[eê]ndio|explos[aã]o)|sem\s+(?:inc[eê]ndio|explos[aã]o|ind[íi]cios?\s+de\s+inc[eê]ndio)|"
        r"aus[êe]ncia\s+de\s+(?:inc[eê]ndio|explos[aã]o)|caso\s+de\s+inc[eê]ndio|em\s+casos?\s+de\s+inc[eê]ndio)",
        " ",
        texto_busca,
        flags=re.I,
    )

    return bool(re.search(
        r"(?:houve\s+(?:inc[eê]ndio|explos[aã]o)|princ[íi]pio\s+de\s+inc[eê]ndio|pegou\s+fogo|em\s+chamas|"
        r"ocorr[êe]ncia\s+de\s+(?:inc[eê]ndio|explos[aã]o)|inc[eê]ndio\s+(?:na|no|em|de|durante|atingiu|controlado|extinto|debelado)|"
        r"explos[aã]o\s+(?:na|no|em|de|do|da|durante))",
        texto_busca,
        re.I,
    ))


def _data_br_para_iso(dt_br: str) -> str:
    m = re.match(r"^(\d{2})/(\d{2})/(\d{2,4})$", str(dt_br or "").strip())
    if not m:
        return ""
    y = ("20" + m.group(3)) if len(m.group(3)) == 2 else m.group(3)
    return f"{y}-{m.group(2)}-{m.group(1)}"


def _eh_ato_ceneac(txt: str) -> bool:
    """Identifica se um Despacho/Ofício/E-mail foi expedido pelo Ceneac/Sede."""
    return bool(re.search(
        r"(?:Despacho|Of[íi]cio)\s+n[º°]?\s*\d+/\d{4}-[^\n]*(?:Ceneac|Secoate|Coate|Cgema)|"
        r"CENTRO NACIONAL DE EMERG[ÊE]NCIAS AMBIENTAIS E CLIM[ÁA]TICAS\s*\n\s*(?:Despacho|Of[íi]cio)|"
        r"Equipe\s+Ceneac|emergenciasambientais\.sede@ibama\.gov\.br",
        txt[:1800],
        re.I,
    ))



def _extrair_unidade_emissora_sei(txt: str, de_unid_hint: str = "") -> str:
    """Extrai a sigla curta da unidade emissora de um documento SEI (ex.: UT-CARAGUATATUBA-SP, NUPAEM-SP)."""
    if de_unid_hint:
        # Ex.: 'UT-CARAGUATATUBA-SP/Supes-SP' -> 'UT-CARAGUATATUBA-SP'; 'Nupaem-SP/Dipam-SP/Supes-SP' -> 'NUPAEM-SP'
        prim = de_unid_hint.split("/")[0].strip()
        if prim:
            return prim.upper() if re.match(r"^(?:UT-|NUPAEM|DIPAM|DIFIS|CENEAC|SUPES)", prim, re.I) else prim

    # Cabeçalho padrão SEI: 'Informação Técnica nº 12/2026-Nupaem-SP/Dipam-SP' ou 'Relatório de Vistoria nº 15/2026-UT-SÃO JOSÉ DO RIO PRETO-SP/Supes-SP'
    m_hdr = re.search(
        r"(?:Despacho|Informa[çc][ãa]o\s+T[ée]cnica|Laudo\s+T[ée]cnico|Laudo\s+de\s+Constata[çc][ãa]o|Parecer(?:\s+T[ée]cnico)?|Relat[óo]rio\s+de\s+Vistoria|Of[íi]cio)\s+n[º°]?\s*\d+/\d{4}-([^\n]+)",
        txt[:2200],
        re.I,
    )
    if m_hdr:
        prim = m_hdr.group(1).split("/")[0].strip()
        if prim:
            return prim.upper() if re.match(r"^(?:UT-|NUPAEM|DIPAM|DIFIS|CENEAC|SUPES)", prim, re.I) else prim

    # Fallback por nome extenso no cabeçalho do SEI
    m_ut = re.search(r"UNIDADE\s+T[ÉE]CNICA\s+EM\s+([A-ZÀ-ÿ\s]+?)\s*-\s*([A-Z]{2})\b", txt[:1500])
    if m_ut:
        cid = re.sub(r"\s+", " ", m_ut.group(1)).strip().upper()
        return f"UT-{cid}-{m_ut.group(2).upper()}"
    m_nup = re.search(r"EQUIPE\s+T[ÉE]CNICA\s+DE\s+PREVEN[ÇC][ÃA]O\s+E\s+ATENDIMENTO\s+[ÀA]S\s+EMERG[ÊE]NCIAS\s+AMBIENTAIS\s*-\s*([A-Z]{2})\b", txt[:1500])
    if m_nup:
        return f"NUPAEM-{m_nup.group(1).upper()}"
    if re.search(r"CENTRO\s+NACIONAL\s+DE\s+EMERG[ÊE]NCIAS\s+AMBIENTAIS", txt[:1500]):
        return "CENEAC"
    return ""


def _extrair_assinante_sei(txt: str) -> str:
    m = re.search(r"Documento assinado eletronicamente por\s+([A-ZÀ-ÿ][A-ZÀ-ÿ\s'\.-]{3,60}?),", txt, re.I)
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip().title()
    return ""


def analisar_evolucao_processo(
    docs: List[Dict[str, str]],
    meta: Dict[str, Any],
    uf_acidente: str = "",
) -> Dict[str, Any]:
    """
    Analisa a linha do tempo real dos autos (v1.13.1):
      - Separa '1ª Remessa' (Ceneac -> UF ou redistribuição inter-UF) de '1ª Diligência'
      - Hierarquia estrita para Documento Final de Análise (sei_doc_final):
          Prioridade 3 (máxima): Documento Técnico conclusivo (Informação Técnica,
                                 Laudo Técnico, Laudo de Constatação, Parecer / Parecer Técnico)
          Prioridade 2: Relatório de Vistoria (quando seguido de despacho conclusivo de retorno/
                        encerramento sem IT/Laudo/Parecer posterior)
          Prioridade 1: Despacho conclusivo da Unidade Técnica (UT -> NUPAEM), quando a própria
                        análise foi feita no corpo do despacho (sem doc técnico nem vistoria)
          Prioridade 0 (fallback): Despacho Simplificado de Encerramento (NUPAEM -> CENEAC),
                        SOMENTE quando não existir documento final anterior (prioridade >= 1)
      - Um despacho de mero encaminhamento da UT após doc técnico, ou o despacho de encerramento/
        arquivamento do NUPAEM ao CENEAC após análise da UT, NUNCA sobrescreve o doc final técnico.
      - Detecta arquivamento explícito ("arquivo o processo", "arquivamento nesta unidade") e
        preenche data_arquivamento / estado_sugerido = '5.Arquivado'.
    """
    uf_norm = str(uf_acidente or "").strip().upper()
    eh_df = (uf_norm == "DF") or (
        not uf_norm and _norm_ascii(meta.get("municipio", "")) in {"brasilia", "distrito federal"}
    )

    ev: Dict[str, Any] = {
        "sei_1a_remessa": "",
        "data_1a_remessa": "",
        "sei_1a_diligencia": "",
        "data_1a_diligencia": "",
        "tipo_1a_diligencia": "",
        "sei_relatorio_empresa": "",
        "data_relatorio_recebido": "",
        "sei_vistoria": "",
        "data_vistoria": "",
        "autor_vistoria": "",
        "unidade_vistoria": "",
        "sei_doc_final": "",
        "data_doc_final": "",
        "tipo_doc_final": "",
        "autor_doc_final": "",
        "unidade_doc_final": "",
        "data_arquivamento": "",
        "sei_despacho_encerramento": "",
        "motivo_encerramento_simplificado": "",
        "ultimo_tramite": {},
        "retificacoes": [],
        "proximos_encaminhamentos": [],
        "estado_sugerido": "",
    }

    if meta.get("retificacao_municipio"):
        rm = meta["retificacao_municipio"]
        ev["retificacoes"].append(
            f"Município retificado nos autos (SEI {rm['doc_sei']}): **{rm['de']}** → **{rm['para']}**."
        )

    doc_final_prioridade = -1  # -1=nenhum, 0=desp simplificado NUPAEM, 1=desp conclusivo UT, 2=vistoria conclusiva, 3=IT/Laudo/Parecer
    sem_vazamento_retif = False
    pediu_retif_ceneac = False
    sugeriu_encerramento = False
    encerrado_simplificado_oema = False
    encerrado_simplificado_ceneac = False
    arquivado_no_nupaem = False
    retorno_ut_para_nupaem = False
    ut_origem_retorno = ""
    enviado_para_ut = ""
    doc_conclusivo_ut = ""

    def _registrar_1a_dil(sei_v: str, dt_v: str, tipo_v: str):
        if not ev["sei_1a_diligencia"] and sei_v:
            ev["sei_1a_diligencia"] = sei_v
            ev["data_1a_diligencia"] = dt_v
            ev["tipo_1a_diligencia"] = tipo_v

    def _registrar_doc_final(sei_v: str, dt_v: str, tipo_v: str, autor_v: str, prioridade: int, unidade_v: str = ""):
        nonlocal doc_final_prioridade
        if not sei_v:
            return
        if prioridade > doc_final_prioridade or (prioridade == 3 and doc_final_prioridade == 3):
            ev["sei_doc_final"] = sei_v
            ev["data_doc_final"] = dt_v
            ev["tipo_doc_final"] = tipo_v
            ev["autor_doc_final"] = autor_v
            ev["unidade_doc_final"] = unidade_v
            doc_final_prioridade = prioridade

    for d in (docs or []):
        arq = str(d.get("arquivo") or "")
        arq_l = arq.lower()
        sei = str(d.get("sei") or "")
        dt_iso = _data_br_para_iso(d.get("data", ""))
        txt = str(d.get("texto") or "")
        eh_ceneac = _eh_ato_ceneac(txt)

        # A) Despachos
        if "despacho" in arq_l:
            m_de = re.search(r"Despacho\s+n[º°]?\s*\d+/\d{4}-([^\n]+)", txt, re.I)
            m_para = re.search(r"[ÀA]/Ao\s+([^\n]+)", txt, re.I)
            m_ass = re.search(r"Assunto:\s*([^\n]+)", txt, re.I)
            de_unid = m_de.group(1).strip() if m_de else ""
            para_unid = m_para.group(1).strip() if m_para else ""
            assunto_d = m_ass.group(1).strip() if m_ass else ""

            # 1ª Remessa: Ceneac -> UF OU redistribuição de outro Nupaem -> esta UF
            eh_rem_ceneac = bool(
                re.search(r"Ceneac|Secoate|Coate", de_unid, re.I)
                and re.search(r"NUPAEM|DIPAM|DIFIS|FISCALIZA[ÇC][ÃA]O|PROTE[ÇC][ÃA]O AMBIENTAL|EQUIPE T[ÉE]CNICA DE PREVEN|SUPES", para_unid, re.I)
            )
            eh_rem_inter_uf = bool(
                uf_norm
                and re.search(r"Nupaem|Dipam|Difis|Supes", de_unid, re.I)
                and (f"-{uf_norm}" not in de_unid.upper())
                and (f"/{uf_norm}" not in de_unid.upper())
                and re.search(rf"(?:NUPAEM|DIPAM|DIFIS|SUPES|EMERG[ÊE]NCIAS)[^\n]*[-/\s]{uf_norm}\b", para_unid, re.I)
            )
            if (not ev["sei_1a_remessa"]) and (eh_rem_ceneac or eh_rem_inter_uf):
                ev["sei_1a_remessa"] = sei
                ev["data_1a_remessa"] = dt_iso

            ev["ultimo_tramite"] = {
                "sei": sei,
                "data": d.get("data", ""),
                "de": de_unid,
                "para": para_unid,
                "arquivo": arq,
            }
            if re.search(r"Nupaem", de_unid, re.I) and re.search(r"UT-[A-ZÀ-ÿ]", para_unid, re.I):
                enviado_para_ut = para_unid

            # Retorno de UT para NUPAEM
            if re.search(r"UT-", de_unid, re.I) and re.search(r"NUPAEM|EQUIPE T[ÉE]CNICA DE PREVEN", para_unid, re.I):
                retorno_ut_para_nupaem = True
                ut_origem_retorno = de_unid
                eh_conclusivo_ut = bool(re.search(
                    r"encerramento|n[ãa]o\s+se\s+vislumbram|aus[êe]ncia\s+de\s+elementos|auto\s+de\s+infra[çc][ãa]o|"
                    r"conclus[ãa]o\s+da\s+investiga|arquivamento|sem\s+provid[êe]ncias\s+adicionais",
                    txt,
                    re.I,
                ))
                if eh_conclusivo_ut:
                    sugeriu_encerramento = True
                    doc_conclusivo_ut = sei
                    if doc_final_prioridade < 3:
                        if ev["sei_vistoria"] and re.search(r"relat[óo]rio\s+de\s+vistoria", txt, re.I):
                            _registrar_doc_final(ev["sei_vistoria"], ev["data_vistoria"], "Relatório de Vistoria", ev["autor_vistoria"], prioridade=2, unidade_v=ev["unidade_vistoria"])
                        else:
                            _registrar_doc_final(sei, dt_iso, "Despacho", _extrair_assinante_sei(txt), prioridade=1, unidade_v=_extrair_unidade_emissora_sei(txt, de_unid))
                if re.search(r"retifica[çc][ãa]o.*ceneac|encaminhamento\s+ao\s+ceneac\s+para\s+retifica", txt, re.I):
                    pediu_retif_ceneac = True

            # Despacho de Encerramento / Arquivamento (NUPAEM/UT/DIPAM/DIFIS/SUPES -> CENEAC/CGEMA)
            eh_unid_regional = bool(re.search(r"Nupaem|UT-|Dipam|Difis|Supes", de_unid, re.I))
            eh_dest_ceneac = bool(re.search(r"CENEAC|CENTRO NACIONAL DE EMERG[ÊE]NCIAS|CGEMA", para_unid, re.I))
            if eh_unid_regional and eh_dest_ceneac:
                bloco_analise = assunto_d + "\n" + txt
                eh_motivo_oema = bool(re.search(
                    r"compet[êe]ncia\s+d[eo]\s+[óo]rg[ãa]o\s+ambiental\s+(?:estadual|municipal)|"
                    r"acidente\s+de\s+compet[êe]ncia\s+(?:estadual|municipal)|"
                    r"compet[êe]ncia\s+(?:da\s+oema|estadual|municipal)[^.\n]{0,80}(?:cetesb|oema|n[ãa]o\s+restam\s+dilig|encerramento)|"
                    r"ap[óo]s\s+comunica[çc][ãa]o\s+[àa]\s+(?:cetesb|oema)[^.\n]{0,80}n[ãa]o\s+restam\s+dilig",
                    bloco_analise,
                    re.I,
                ))
                eh_motivo_enc_simpl = bool(re.search(
                    r"n[ãa]o\s+restam\s+dilig[êe]ncias|encerramento\s+da\s+(?:apura[çc][ãa]o|ocorr[êe]ncia)|"
                    r"despacho\s+de\s+encerramento|sugere-se\s+o\s+encerramento|sugerindo\s+o\s+encerramento|"
                    r"sem\s+provid[êe]ncias\s+adicionais|duplicidade|rito\s+sum[áa]rio|aus[êe]ncia\s+de\s+elementos|"
                    r"arquivo\s+o\s+processo|arquivamento",
                    bloco_analise,
                    re.I,
                ))
                if eh_motivo_oema or eh_motivo_enc_simpl:
                    ev["sei_despacho_encerramento"] = sei
                    encerrado_simplificado_ceneac = True
                    if re.search(r"arquivo\s+o\s+processo|arquiva-se\s+o\s+processo|conclu[íi]do\s+e\s+arquivado", bloco_analise, re.I):
                        arquivado_no_nupaem = True
                        if dt_iso:
                            ev["data_arquivamento"] = dt_iso
                    # Prioridade 0: SÓ vira doc_final se NÃO houver doc técnico (3), vistoria conclusiva (2) nem despacho conclusivo da UT (1)
                    if doc_final_prioridade < 0 and ev["sei_vistoria"] and re.search(r"relat[óo]rio\s+de\s+vistoria", bloco_analise, re.I):
                        _registrar_doc_final(ev["sei_vistoria"], ev["data_vistoria"], "Relatório de Vistoria", ev["autor_vistoria"], prioridade=2, unidade_v=ev["unidade_vistoria"])
                    else:
                        _registrar_doc_final(sei, dt_iso, "Despacho", _extrair_assinante_sei(txt), prioridade=0, unidade_v=_extrair_unidade_emissora_sei(txt, de_unid))

                    if eh_motivo_oema:
                        encerrado_simplificado_oema = True
                        ev["motivo_encerramento_simplificado"] = "Competência OEMA (Estadual/Municipal)"
                    elif re.search(r"autoria|origem\s+desconhecida|aus[êe]ncia\s+de\s+elementos", bloco_analise, re.I):
                        ev["motivo_encerramento_simplificado"] = "Autoria Não Identificada"
                    elif re.search(r"duplicidade|n[ãa]o\s+validado", bloco_analise, re.I):
                        ev["motivo_encerramento_simplificado"] = "Duplicidade / Não Validado"
                    elif re.search(r"n[ãa]o\s+houve\s+vazamento", bloco_analise, re.I):
                        ev["motivo_encerramento_simplificado"] = "Ausência de Vazamento"
                    else:
                        ev["motivo_encerramento_simplificado"] = "Encerramento / Arquivamento (NUPAEM → CENEAC)"

            # Retificação de ausência de vazamento
            if re.search(r"retificar\s+o\s+comunicado\s+do\s+siema|n[ãa]o\s+houve\s+vazamento", txt, re.I):
                if re.search(r"n[ãa]o\s+houve\s+vazamento", txt, re.I):
                    sem_vazamento_retif = True
                    ev["retificacoes"].append(f"Despacho SEI {sei} informa **ausência de vazamento** (revisar quantidade para `0` e ambiente para `Nenhum`).")
            continue

        # B) E-mail SEI (.html) expedido pelo Nupaem/UT (ou Ceneac no DF)
        if "e_mail" in arq_l and arq_l.endswith((".html", ".htm")):
            eh_encam_interno = bool(re.search(r"coord\.meioambiente@antt|sufer@antt|@ibama\.gov\.br", txt[:500].split("Para:")[-1][:200] if "Para:" in txt[:500] else "", re.I))
            if (not eh_encam_interno) and (eh_df or not eh_ceneac):
                if (
                    re.search(r"solicita[çc][ãa]o\s+d[eo]\s+relat[óo]rio|por\s+compet[êe]ncia|solicitamos.*relat[óo]rio|solicitar.*relat[óo]rio|cetesb", txt, re.I)
                    or re.search(r"rumolog|portoss|bravaenergia|petrobras|mrs|vli|cetesb", txt, re.I)
                ):
                    _registrar_1a_dil(sei, dt_iso, "E-mail SEI")
            continue

        # C) Ofício (.html) expedido pelo Nupaem/UT (ou Ceneac no DF)
        if "oficio" in arq_l and arq_l.endswith((".html", ".htm")):
            if eh_df or not eh_ceneac:
                _registrar_1a_dil(sei, dt_iso, "Ofício")
            continue

        # D) Relatório de Vistoria
        if re.search(r"relatorio_de_vistoria|\bvistoria\b", arq_l):
            if not ev["sei_vistoria"]:
                ev["sei_vistoria"] = sei
                ev["data_vistoria"] = dt_iso
                ev["autor_vistoria"] = _extrair_assinante_sei(txt)
                ev["unidade_vistoria"] = _extrair_unidade_emissora_sei(txt)
            if eh_df or not eh_ceneac:
                _registrar_1a_dil(sei, dt_iso, "Relatório de Vistoria")
            continue

        # E) Relatório da Empresa
        if not ev["sei_relatorio_empresa"] and re.search(r"relatorio_de_atendimento|relatorio_tecnico|\b\d+_relatorio\.pdf$", arq_l):
            ev["sei_relatorio_empresa"] = sei
            ev["data_relatorio_recebido"] = dt_iso
            continue

        # F) Documento Final de Análise Técnico (Prioridade 3 — prevalece sobre qualquer despacho)
        if re.search(r"informacao_tecnica|laudo_tecnico|laudo_de_constatacao|\bparecer", arq_l):
            if "informacao" in arq_l:
                tp_doc = "Informação Técnica"
            elif "constatacao" in arq_l:
                tp_doc = "Laudo de Constatação"
            elif "laudo" in arq_l:
                tp_doc = "Laudo Técnico"
            else:
                tp_doc = "Parecer"
            _registrar_doc_final(sei, dt_iso, tp_doc, _extrair_assinante_sei(txt), prioridade=3, unidade_v=_extrair_unidade_emissora_sei(txt))
            if eh_df or not eh_ceneac:
                _registrar_1a_dil(sei, dt_iso, tp_doc)
            continue

    # Deduplica retificações
    ev["retificacoes"] = list(dict.fromkeys(ev["retificacoes"]))

    # Monta sugestões de próximos encaminhamentos e estado sugerido
    ult = ev["ultimo_tramite"]
    if encerrado_simplificado_oema:
        ev["proximos_encaminhamentos"].append(
            f"✅ Despacho Simplificado de Encerramento por **Competência OEMA** já expedido ao CENEAC (SEI `{ev['sei_despacho_encerramento'] or ev['sei_doc_final']}`): "
            f"enquadrar como **`6.OEMA/Arquivamento Direto`** (sai do backlog aberto e pode ser filtrado nas Metas GDAEM)."
        )
        ev["estado_sugerido"] = "6.OEMA/Arquivamento Direto"
    elif arquivado_no_nupaem:
        ev["proximos_encaminhamentos"].append(
            f"🗄️ Processo já encerrado e arquivado nesta unidade (Despacho SEI `{ev['sei_despacho_encerramento']}` em `{ev['data_arquivamento']}`), "
            f"com Doc. Final de Análise preservado: **{ev['tipo_doc_final']}** SEI `{ev['sei_doc_final']}` ({ev.get('autor_doc_final') or 'autor nos autos'})."
        )
        ev["estado_sugerido"] = "5.Arquivado"
    elif encerrado_simplificado_ceneac:
        mot_s = ev.get("motivo_encerramento_simplificado") or "Encerramento Simplificado"
        ev["proximos_encaminhamentos"].append(
            f"🏁 Despacho de Encerramento ao CENEAC identificado (**{mot_s}**, SEI `{ev['sei_despacho_encerramento']}`): "
            f"Doc. Final de Análise = **{ev['tipo_doc_final']}** SEI `{ev['sei_doc_final']}` → estado **`4.Instruído`**."
        )
        ev["estado_sugerido"] = "4.Instruído"
    elif retorno_ut_para_nupaem and sugeriu_encerramento:
        if pediu_retif_ceneac or meta.get("retificacao_municipio"):
            ev["proximos_encaminhamentos"].append(
                f"📨 Processo retornou da **{ut_origem_retorno}** (Doc. Final: **{ev['tipo_doc_final']}** SEI `{ev['sei_doc_final']}`): gerar **Despacho M16a à CENEAC** solicitando **retificação da localidade no SIEMA e encerramento** da ocorrência."
            )
        else:
            ev["proximos_encaminhamentos"].append(
                f"🏁 Processo retornou da **{ut_origem_retorno}** com análise conclusiva (**{ev['tipo_doc_final']}** SEI `{ev['sei_doc_final']}`): gerar **Despacho M16a à CENEAC** para encerramento e arquivar."
            )
        ev["estado_sugerido"] = "4.Instruído"
    elif ev["sei_doc_final"]:
        ev["proximos_encaminhamentos"].append(
            f"📄 Análise final identificada (**{ev['tipo_doc_final']}** SEI `{ev['sei_doc_final']}`): conferir se há pendência de ofício/auto e encaminhar para encerramento (M16a) e arquivamento."
        )
        ev["estado_sugerido"] = "4.Instruído"
    elif ult and re.search(r"Ceneac|Secoate", ult.get("de", ""), re.I) and re.search(r"UT-", ult.get("para", ""), re.I):
        ev["proximos_encaminhamentos"].append(
            f"🔄 CENEAC devolveu o processo à **{ult['para']}** (Despacho SEI `{ult['sei']}`): acompanhar manifestação conclusiva da UT"
            + (f" (Vistoria SEI `{ev['sei_vistoria']}` já registrada)." if ev["sei_vistoria"] else ".")
        )
        ev["estado_sugerido"] = "3.Relatório Recebido" if ev["sei_relatorio_empresa"] else "2.Investigação Iniciada"
    elif ev["sei_relatorio_empresa"]:
        ev["proximos_encaminhamentos"].append(
            f"📥 Relatório da empresa protocolado (SEI `{ev['sei_relatorio_empresa']}`): analisar adequação da resposta e emitir Informação Técnica (M13) ou Laudo."
        )
        ev["estado_sugerido"] = "3.Relatório Recebido"
    elif ev["sei_1a_diligencia"]:
        destino_txt = f" e acompanhar investigação na **{enviado_para_ut}**" if enviado_para_ut else ""
        tp_d = ev.get("tipo_1a_diligencia") or "1ª diligência"
        ev["proximos_encaminhamentos"].append(
            f"⏳ 1ª diligência já realizada (**{tp_d}** SEI `{ev['sei_1a_diligencia']}`): registrar andamento, monitorar prazo de 30 dias{destino_txt}."
        )
        ev["estado_sugerido"] = "2.Investigação Iniciada"
    else:
        rem_txt = f" (1ª Remessa: SEI `{ev['sei_1a_remessa']}`)" if ev["sei_1a_remessa"] else ""
        ev["proximos_encaminhamentos"].append(
            f"🆕 Processo em triagem inicial{rem_txt}: ainda sem 1ª diligência do Nupaem/UT — expedir E-mail/Ofício SEI, realizar vistoria ou emitir análise direta."
        )
        ev["estado_sugerido"] = "1.Investigação Não Iniciada"

    if sem_vazamento_retif:
        ev["proximos_encaminhamentos"].append(
            "✏️ Conferir se o volume na base deve ser zerado (`0`) e o ambiente ajustado para `Nenhum` conforme despacho de retificação."
        )

    return ev


def comparar_com_registro_existente(meta: Dict[str, Any], registro_base: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Compara os dados extraídos do ZIP atualizado com o registro já salvo na base, listando divergências e novos docs SEI."""
    ev = meta.get("evolucao") or {}
    pares = [
        ("municipio", "Município", meta.get("municipio", "")),
        ("localidade", "Localidade", meta.get("localidade", "")),
        ("origem", "Origem", meta.get("origem", "")),
        ("empresa", "Empresa", meta.get("empresa", "")),
        ("produto_harmonizado", "Produto", meta.get("produto_raw", "")),
        ("quantidade", "Quantidade", meta.get("quantidade")),
        ("unidade", "Unidade", meta.get("unidade", "")),
        ("ambiente_sensivel", "Ambiente Sensível", meta.get("ambiente_sensivel", "")),
        ("data_1a_remessa", "Data 1ª Remessa (Ceneac → UF)", ev.get("data_1a_remessa", "")),
        ("sei_1a_diligencia", "Doc. SEI 1ª Diligência", ev.get("sei_1a_diligencia", "")),
        ("data_1a_diligencia", "Data 1ª Diligência", ev.get("data_1a_diligencia", "")),
        ("sei_relatorio_empresa", "Relatório da Empresa (SEI)", ev.get("sei_relatorio_empresa", "")),
        ("data_relatorio_recebido", "Data Relatório Recebido", ev.get("data_relatorio_recebido", "")),
        ("sei_vistoria", "Relatório de Vistoria (SEI)", ev.get("sei_vistoria", "")),
        ("sei_doc_final", "Doc. Análise Final (SEI)", ev.get("sei_doc_final", "")),
        ("data_doc_final", "Data Doc. Final", ev.get("data_doc_final", "")),
        ("tipo_doc_final", "Tipo Doc. Final", ev.get("tipo_doc_final", "")),
        ("autor_doc_final", "Autor Doc. Final", ev.get("autor_doc_final", "")),
        ("unidade_doc_final", "Unidade Doc. Final", ev.get("unidade_doc_final", "")),
        ("data_arquivamento", "Data do Arquivamento", ev.get("data_arquivamento", "")),
        ("estado_investigacao", "Estado da Tramitação (Sugerido)", ev.get("estado_sugerido", "")),
    ]
    diffs: List[Dict[str, Any]] = []
    for campo, rotulo, val_novo in pares:
        if val_novo is None or str(val_novo).strip() == "":
            continue
        val_ant = registro_base.get(campo)
        ant_str = "" if (val_ant is None or str(val_ant).strip().lower() in {"nan", "none"}) else str(val_ant).strip()
        novo_str = str(val_novo).strip()
        if campo == "quantidade":
            try:
                if ant_str and abs(float(ant_str) - float(novo_str)) < 1e-6:
                    continue
            except Exception:
                pass
        elif _norm_ascii(ant_str) == _norm_ascii(novo_str):
            continue
        diffs.append({
            "campo": campo,
            "rotulo": rotulo,
            "valor_base": ant_str or "(vazio)",
            "valor_autos": novo_str,
            "tipo": "Novo dado" if not ant_str else "Alteração",
        })
    return diffs


def parse_sei_bundle(
    file_bytes: bytes,
    filename: str,
    jurisdicoes_uf: Optional[Dict[str, Dict[str, Any]]] = None,
    uf_acidente: str = "",
) -> Dict[str, Any]:
    """Lê um ZIP ou PDF exportado do SEI, extrai metadados, linha do tempo, evolução e alertas."""
    docs: List[Dict[str, str]] = []
    full_text_parts: List[str] = []

    if filename.lower().endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(file_bytes), "r") as z:
            for name in sorted(z.namelist()):
                if name.startswith("__MACOSX") or name.endswith("/"):
                    continue
                b = z.read(name)
                if name.lower().endswith((".html", ".htm")):
                    txt = _extract_text_from_html_bytes(b)
                elif name.lower().endswith(".pdf"):
                    txt = _extract_text_from_pdf_bytes(b)
                else:
                    txt = ""
                base = os.path.basename(name)
                sei_match = re.search(r"(?:_|^|\(|-)(\d{7,8})(?:\)|_|\.|$)", base)
                dt_match = re.search(r"(\d{2}/\d{2}/\d{4})", txt)
                docs.append({
                    "arquivo": base,
                    "sei": sei_match.group(1) if sei_match else "",
                    "data": dt_match.group(1) if dt_match else "",
                    "descricao": base.rsplit(".", 1)[0],
                    "texto": txt,
                })
                full_text_parts.append(f"\n--- DOC: {base} ---\n{txt}")
    elif filename.lower().endswith(".pdf"):
        txt = _extract_text_from_pdf_bytes(file_bytes)
        full_text_parts.append(txt)
        seen = set()
        for m in re.finditer(r"([A-Za-zÀ-ÿ0-9 \-_\/\.]{3,60})\s+\((\d{7,8})\)\s+SEI\s+\d{5}\.\d{6}/\d{4}-\d{2}", txt):
            sei_id = m.group(2)
            if sei_id not in seen:
                seen.add(sei_id)
                docs.append({"arquivo": filename, "sei": sei_id, "data": "", "descricao": m.group(1).strip(), "texto": ""})
        for m in re.finditer(r"(Despacho|E-mail|Informação Técnica|Termo de Encerramento|Emergências Ambientais: Vistoria|Ofício)\s+(\d{7,8})", txt):
            sei_id = m.group(2)
            if sei_id not in seen:
                seen.add(sei_id)
                docs.append({"arquivo": filename, "sei": sei_id, "data": "", "descricao": m.group(1).strip(), "texto": ""})
    else:
        txt = file_bytes.decode("utf-8", errors="replace")
        full_text_parts.append(txt)

    full_text = "\n".join(full_text_parts)
    meta = extract_metadata_from_text(full_text, filename=filename, docs=docs, jurisdicoes_uf=jurisdicoes_uf)
    meta["historico"] = [{"data": d["data"] or "-", "sei": d["sei"] or "-", "descricao": d["descricao"]} for d in docs]
    meta["evolucao"] = analisar_evolucao_processo(docs, meta, uf_acidente=uf_acidente)
    meta["alertas_auditoria"] = run_audit_checks(full_text, meta)
    meta["texto_bruto_resumo"] = full_text[:12000]
    return meta


def extract_metadata_from_text(
    text: str,
    filename: str = "",
    docs: Optional[List[Dict[str, str]]] = None,
    jurisdicoes_uf: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Extração determinística (Regex v1.10) cobrindo SIEMA antigo, SIEMA pós-out/2026, P2R2 e SISO-ANP."""
    out: Dict[str, Any] = {}

    # 1. Processo SEI
    proc_sei = _extract_processo_from_filename(filename)
    if not proc_sei:
        m_ref = re.search(r"(?:Refer[êe]ncia:\s*Processo\s*n[º°]?|Processo\s*n[º°])\s*:?\s*(\d{5}\.\d{6}/\d{4}-\d{2})", text, re.I)
        if m_ref:
            proc_sei = m_ref.group(1)
    if not proc_sei:
        for m_any in re.finditer(r"(\d{5}\.\d{6}/\d{4}-\d{2})", text):
            ctx_prev = text[max(0, m_any.start() - 60):m_any.start()].lower()
            if any(k in ctx_prev for k in ("parecer", "licen", "lo ", "lo:", "licenciamento")):
                continue
            proc_sei = m_any.group(1)
            break
    if not proc_sei:
        m_fb = re.search(r"(\d{5}\.\d{6}/\d{4}-\d{2})", text)
        proc_sei = m_fb.group(1) if m_fb else ""
    out["processo_sei"] = proc_sei

    # 2. SIEMA e Validação
    m = re.search(r"(?:Relat[óo]rio\s+Comunicado\s*#|N[úu]mero de registro|Registro\s*\(?Siema\)?\s*(?:sob\s*o\s*)?n[º°]?|SIEMA\s*(?:n[º°]?|sob\s*o?\s*n[º°]?|#)?)\s*:?\s*\(?(\d{8,14})\)?", text, re.I)
    out["nro_siema"] = m.group(1) if m else ""

    if re.search(r"não houve validação|Não Validado|☐\s*Validado", text, re.I):
        out["validacao"] = "Não Validado"
    elif re.search(r"☑\s*Validado|\bVálida\b|\bValidado\b", text, re.I):
        out["validacao"] = "Validado"
    else:
        out["validacao"] = "Validado" if out["nro_siema"] else "Não Validado"

    # 3. CADINC
    m = re.search(r"\b((?:SUB|SSUB|POCOS|POÇOS|BS|UN-BS|UO-BS|CI)[A-Z0-9\-\/]{2,20})\b", text)
    out["cadinc"] = m.group(1) if m else ""

    # 4. CNPJ e Empresa
    text_no_sei = re.sub(r"\d{5}\.\d{6}/\d{4}-\d{2}", " ", text)
    cnpj_val = ""
    m_head = re.search(r"(?:CNPJ/CPF|CPF/CNPJ|CNPJ)\s*:?\s*\n?\s*(\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2})", text_no_sei, re.I)
    if m_head:
        cnpj_val = _format_cnpj(m_head.group(1))
    else:
        m_fmt = re.search(r"\b(\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2})\b", text_no_sei)
        if m_fmt:
            cnpj_val = m_fmt.group(1)
    out["cnpj"] = cnpj_val

    emp_val = ""
    m_emp_siema = re.search(r"Nome da Empresa/Respons[áa]vel\s*\n\s*([^\n]{3,90})", text, re.I)
    if m_emp_siema:
        emp_val = m_emp_siema.group(1).strip()
    if not emp_val:
        m_emp_mail = re.search(r"^\s*Empresa\s*:\s*([^\n]{3,90})", text, re.I | re.M)
        if m_emp_mail:
            emp_val = m_emp_mail.group(1).strip()
    out["empresa"] = emp_val

    # 5. Data do Incidente
    m = re.search(
        r"(?:Data e hora estimad[ao]s? do incidente|Data Estimada do Acidente|Data e hora da primeira observação|Data da Primeira Observa[çc][ãa]o|primeira observação|estimad[ao]s? do incidente|ocorrido (?:em|domingo|segunda|terça|quarta|quinta|sexta|sábado)?)\s*:?\s*\n?\s*(\d{2}/\d{2}/\d{2,4})",
        text, re.I
    )
    if m:
        dt = m.group(1)
        if len(dt) == 8:
            dt = dt[:6] + "20" + dt[6:]
        out["data_incidente"] = dt
    else:
        out["data_incidente"] = ""

    # 6. Município, Localidade, Instalação e Campo (com suporte a SIEMA antigo + novo + P2R2 + retificações)
    mun_val, loc_val, retif_mun = _extrair_municipio_e_localidade(text, docs=docs, jurisdicoes_uf=jurisdicoes_uf)
    out["municipio"] = mun_val
    out["retificacao_municipio"] = retif_mun

    m_inst = re.search(r"(?:Nome da Embarca[çc][ãa]o/Instala[çc][ãa]o|Nome da plataforma/navio/embarca[çc][ãa]o)\s*:?\s*\n?\s*([^\n]{2,60})", text, re.I)
    out["instalacao"] = m_inst.group(1).strip() if m_inst else ""

    m_campo = re.search(r"(?:Campo Explorat[óo]rio[ \t]*\n[ \t]*([^\n]{2,50})|(Campo de [A-ZÀ-ÿ][A-Za-zÀ-ÿ \-]{2,40}))", text, re.I)
    campo_val = (m_campo.group(1) or m_campo.group(2) or "").strip() if m_campo else ""
    out["campo_bloco"] = campo_val

    if loc_val:
        out["localidade"] = loc_val
    elif out["instalacao"] or campo_val:
        out["localidade"] = " - ".join(x for x in [out["instalacao"], campo_val] if x)
    else:
        out["localidade"] = ""

    # 7. Bacia Sedimentar
    bacia_val = ""
    m_bac_siema = re.search(r"Bacia Sedimentar\s*\n\s*([^\n]{3,60})", text, re.I)
    if m_bac_siema:
        bacia_val = _limpar_bacia_texto(m_bac_siema.group(1))
    if not bacia_val:
        m_bac_txt = re.search(
            r"\b(Bacia\s+(?:de|do|da)\s+(?:Campos?|Santos|Esp[íi]rito Santo|Potiguar|Sergipe|Alagoas|Rec[ôo]ncavo|Camamu|Cear[áa]|Foz do Amazonas|Par[áa]-Maranh[ãa]o|Barreirinhas|Pelotas))\b",
            text, re.I,
        )
        if m_bac_txt:
            bacia_val = _limpar_bacia_texto(m_bac_txt.group(1))
    out["bacia"] = bacia_val

    # 8. Coordenadas (prioriza DMS válido; fallback decimal SIEMA)
    coords_dms = re.findall(r"([NSWO]?\s*[+-]?\d{1,2}\s*[°º]\s*\d{1,2}\s*['’′]\s*\d{1,2}(?:[\.,]\d+)?\s*[\"”″]?\s*[NSWO]?)", text, re.I)
    lat_val, lon_val = None, None
    for c_str in coords_dms:
        val = parse_coordinate(c_str)
        if val is None:
            continue
        if lat_val is None and 5 <= abs(val) <= 34:
            lat_val = val
        elif lon_val is None and 35 <= abs(val) <= 74:
            lon_val = val
        if lat_val is not None and lon_val is not None:
            break
    if lat_val is None:
        lm = re.search(r"Latitude[^\d\-+]{0,20}([NS]?\s*[+-]?\d{1,2}\.\d+)", text, re.I)
        if lm:
            lat_val = parse_coordinate(lm.group(1), is_lat=True)
    if lon_val is None:
        lm = re.search(r"Longitude[^\d\-+]{0,20}([WO]?\s*[+-]?\d{1,2}\.\d+)", text, re.I)
        if lm:
            lon_val = parse_coordinate(lm.group(1), is_lat=False)
    out["lat_dec"] = lat_val
    out["lon_dec"] = lon_val

    # 9. Origem do Acidente
    m_orig_siema = re.search(r"(?:Identifica[çc][ãa]o da origem do acidente|Origem do Acidente)\s*\n\s*([^\n]{3,40})", text, re.I)
    orig_val = ""
    if m_orig_siema:
        cand = m_orig_siema.group(1).strip()
        if cand.lower() not in {"não informado", "nao informado"}:
            orig_val = cand
    if not orig_val:
        orig_map = [
            ("Ferrovia", r"\bferrovia|locomotiva|vag[aã]o|descarrilamento|via permanente\b"),
            ("Plataforma", r"\bplataforma|fpso|navio-sonda|bacia de (?:santos|campos)|offshore\b"),
            ("Rodovia", r"\brodovia|autopista|caminh[aã]o|carreta|br-\d{3}\b"),
            ("Duto", r"\bpoliduto|oleoduto|etanolduto|trepana[çc][aã]o|duto\b"),
            ("Gasoduto", r"\bgasoduto|gaspal\b"),
            ("Terminal/portos/ancoradouros/etc", r"\bporto organizado|terminal portu[aá]rio|cais|atraca[çc][aã]o\b"),
        ]
        orig_val = "Outro(s)"
        for label, pat in orig_map:
            if re.search(pat, text, re.I):
                orig_val = label
                break
    out["origem"] = orig_val

    # 10. Sinais operacionais
    out["sinal_exsudacao"] = bool(re.search(r"solo marinho|leito oce[aâ]nico|abaixo da bap|anular do po[çc]o|exsuda[çc][aã]o", text, re.I))
    out["sinal_mancha_orfa"] = bool(re.search(r"mancha [oó]rf[aã]|fei[çc][aã]o suspeita|origem desconhecida|fei[çc][aã]o oleosa de origem desconhecida", text, re.I))
    out["sinal_fauna_oleada"] = bool(re.search(r"fauna oleada|fingerprint|pmp-bs.*olead", text, re.I))
    out["sinal_vandalismo"] = bool(re.search(r"vandalismo|furto de carga|trepana[çc][aã]o|a[çc][õo]es de terceiros", text, re.I))
    out["sinal_agua_oleosa"] = bool(re.search(r"[aá]gua oleosa", text, re.I))
    out["sinal_explosao_incendio"] = _detectar_explosao_incendio(docs or [], text)

    # 11. ONU, Produto(s) e Quantidade (suporta multilinha e 'unid' no SIEMA novo)
    m = re.search(r"(?:N[º°]?\s*(?:da\s*)?ONU|ONU)\s*:?\s*(\d{4})\b", text, re.I)
    out["nro_onu"] = m.group(1) if m else ""

    prod_raw = ""
    qtd_val: Optional[float] = None
    unid_val = "m3"

    # 11a. Bloco SIEMA: Produto(s) classificado(s) ou não classificado(s) (suporta quebra de linha no nome e 'unid')
    m_p_siema = re.search(
        r"Produto\(s\)(?:\s+perigoso\(s\)|\s+n[ãa]o)?\s+classificado\(s\)(?:\s+na\s+lista\s+ONU)?\s+envolvido\(s\)\s*\n\s*([\s\S]{2,140}?)\s+(?:(\d{4})\s+)?([\d\.,]+)\s*(m³|m3|litros?|l|toneladas?|ton|t|kg|unid(?:ades?)?)\b",
        text, re.I,
    )
    if m_p_siema:
        prod_raw = re.sub(r"\s+", " ", m_p_siema.group(1)).strip()
        if m_p_siema.group(2) and not out["nro_onu"]:
            out["nro_onu"] = m_p_siema.group(2).strip()
        qtd_val, unid_val = _normalizar_unidade_qtd(_parse_number_smart(m_p_siema.group(3)), m_p_siema.group(4))

    # 11b. Tabela SISO-ANP
    if not prod_raw:
        m_p_siso = re.search(
            r"#\s*Subst[aâ]ncia\s+Volume\s+descarregado\s*\(([^)]+)\)\s*\n\s*\d+\s+([^\n]+?)\s+([\d\.,]+)\b",
            text, re.I,
        )
        if m_p_siso:
            prod_raw = m_p_siso.group(2).strip()
            qtd_val, unid_val = _normalizar_unidade_qtd(_parse_number_smart(m_p_siso.group(3)), m_p_siso.group(1))

    # 11c. E-mail empresa
    if not prod_raw:
        m_p_mail = re.search(
            r"Subst[aâ]ncia\s+e\s+volume\s+descarregado\s*\(([^)]+)\)\s*:?\s*([^\n]+?)\s+([\d\.,]+)\b",
            text, re.I,
        )
        if m_p_mail:
            prod_raw = m_p_mail.group(2).strip()
            qtd_val, unid_val = _normalizar_unidade_qtd(_parse_number_smart(m_p_mail.group(3)), m_p_mail.group(1))

    # 11d. Fallback "Substância: ..."
    if not prod_raw:
        for m_sub in re.finditer(r"Subst[aâ]ncia\s*:\s*([^,\n]+?)(?:,\s*Qtd\.?\s*:?\s*([\d\.,]+)\s*,?\s*Unidade\s*:?\s*([A-Za-z³3]+)|\n|$)", text, re.I):
            cand = m_sub.group(1).strip()
            if re.search(r"descarregada|envolvidos?\s+no\s+incidente|volume\s+descarregado", cand, re.I):
                continue
            prod_raw = cand
            if m_sub.group(2):
                qtd_val, unid_val = _normalizar_unidade_qtd(_parse_number_smart(m_sub.group(2)), m_sub.group(3) or "m3")
            break

    if qtd_val is None:
        m_q = re.search(r"(?:Quantidade\s*:?\s*(?:\+\/\-)?\s*|aproximadamente\s*)?([\d\.,]+)\s*(toneladas?|ton|litros?|m³|m3)\b", text, re.I)
        if m_q:
            qtd_val, unid_val = _normalizar_unidade_qtd(_parse_number_smart(m_q.group(1)), m_q.group(2))

    prod_raw = re.sub(r"\s*N[º°]?\s*(?:da\s*)?ONU\b.*$", "", prod_raw, flags=re.I).strip()
    out["produto_raw"] = prod_raw
    out["quantidade"] = qtd_val
    out["unidade"] = unid_val

    # 12. Licenciamento
    if re.search(r"licen[çc]a ambiental federal|licenciamento.*federal|Licen[çc]a Ambiental\s*\n\s*Federal", text, re.I):
        out["licenciamento"] = "Federal"
    elif re.search(r"licen[çc]a ambiental estadual|cetesb", text, re.I):
        out["licenciamento"] = "Estadual"
    elif re.search(r"licen[çc]a ambiental municipal", text, re.I):
        out["licenciamento"] = "Municipal"
    else:
        out["licenciamento"] = "Federal"

    # 13. Ambiente Sensível
    amb_val = ""
    m_amb_siema = re.search(r"Ocorr[êe]ncias e/ou Ambientes Atingidos\s*\n\s*([^\n]{2,50})", text, re.I)
    if m_amb_siema:
        a_cand = m_amb_siema.group(1).strip()
        if a_cand.lower() not in {"não informado", "nao informado"}:
            amb_val = "Solo" if _norm_ascii(a_cand) == "faixa de dominio" else a_cand
    if not amb_val:
        txt_sem_cidades = re.sub(
            r"\b(?:Rio de Janeiro|Rio Grande(?:\s+do\s+(?:Sul|Norte))?|Rio Claro|Rio Preto|Entre Rios|Rio Branco|Rio Verde)\b",
            " ", text, flags=re.I,
        )
        if out["origem"] in {"Plataforma", "Embarcação", "Mancha Órfã", "Exsudação em Poço"} and re.search(r"\bmar\b|oce[aâ]nic|bacia de", txt_sem_cidades, re.I):
            amb_val = "Mar"
        elif re.search(r"\brio\b|c[oó]rrego|corpo h[ií]drico|manancial|nascente", txt_sem_cidades, re.I) and not re.search(r"n[aã]o atingiu nenhum corpo|n[aã]o foram? observadas nascentes", txt_sem_cidades, re.I):
            amb_val = "Rio/córrego"
        elif re.search(r"\bmar\b|oce[aâ]nico|bacia de (?:santos|campos)", txt_sem_cidades, re.I):
            amb_val = "Mar"
        elif re.search(r"\bsolo\b|via permanente|lastro|faixa de dom[íi]nio", txt_sem_cidades, re.I):
            amb_val = "Solo"
        else:
            amb_val = "Nenhum"
    out["ambiente_sensivel"] = amb_val

    text_nfkc = unicodedata.normalize("NFKC", text)
    emails = sorted(set(re.findall(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", text_nfkc)))
    out["emails_encontrados"] = [e for e in emails if "ibama.gov.br" not in e.lower() and "sisonoreply@anp.gov.br" not in e.lower()]

    return out


def run_audit_checks(full_text: str, meta: Dict[str, Any]) -> List[str]:
    """Auditoria automática inspirada nos achados reais dos processos do NUPAEM."""
    alertas = []

    if meta.get("retificacao_municipio"):
        rm = meta["retificacao_municipio"]
        alertas.append(f"RETIFICAÇÃO DE MUNICÍPIO DETECTADA NOS AUTOS (SEI {rm['doc_sei']}): corrigido de '{rm['de']}' para '{rm['para']}'.")

    if meta.get("sinal_agua_oleosa"):
        alertas.append("DUPLA CHECAGEM OBRIGATÓRIA ('Água Oleosa'): conferir TOG nos autos e registrar apenas a fração oleosa/tóxica no volume.")

    if meta.get("sinal_exsudacao"):
        alertas.append("SINALIZAÇÃO TÉCNICA: POSSÍVEL EXSUDAÇÃO EM POÇO — rotear obrigatoriamente pelo Fluxo 4.")

    pediu_fispq = bool(re.search(r"solicitar\s+a\s+FISPQ|solicitar\s+a\s+FDS", full_text, re.I))
    tem_fispq = bool(re.search(r"ficha de informa[çc][oõ]es de seguran[çc]a|ficha com dados de seguran[çc]a|se[çc][aã]o 12.*ecotox", full_text, re.I))
    if pediu_fispq and not tem_fispq:
        alertas.append("PENDÊNCIA DOCUMENTAL: FDS/FISPQ foi solicitada na diligência, mas não foi localizada nos autos anexados.")

    tem_mtr = bool(re.search(r"manifesto de transporte de res[ií]duos|\bMTR\b", full_text, re.I))
    tem_cdr = bool(re.search(r"certificado de destina[çc][aã]o|\bCDR\b|\bCDF\b", full_text, re.I))
    if tem_mtr and not tem_cdr:
        alertas.append("PENDÊNCIA DE RESÍDUOS: Consta MTR nos autos, mas falta o Certificado de Destinação Final (CDR/CDF).")

    if re.search(r"[áa]rea de preserva[çc][aã]o permanente[^.\n]{0,30}\bAPA\b", full_text, re.I):
        alertas.append("IMPRECISÃO TERMINOLÓGICA DETECTADA: APA citada como 'Área de Preservação Permanente' (APA é UC de Uso Sustentável, não APP).")

    if re.search(r"RELAT[ÓO]RIO DE VISTORIA", full_text, re.I):
        if re.search(r"Ordem de Emerg[êe]ncia\s*(?:Data:\s*N[úu]mero:\s*Hora:|[^\n]{0,20}\n[^\n]{0,15}N[úu]mero:\s*\n)", full_text, re.I):
            alertas.append("CONFORMIDADE RIEMA (Art. 13): Relatório de Vistoria sem número de Ordem de Emergência preenchido.")
        if re.search(r"N[ÃA]O SE VERIFICOU NESTE PROCESSO,\s*OS RELAT[ÓO]RIOS", full_text, re.I):
            alertas.append("PENDÊNCIA DE DOCUMENTAÇÃO: O Relatório de Vistoria apontou ausência de relatório de atendimento e destinação de resíduos nos autos.")

    tem_diligencia = bool(re.search(r"E-mail\s*-\s*\d{7,8}", full_text, re.I))
    tem_relatorio_emp = bool(re.search(r"relat[oó]rio de atendimento ao acidente contendo|relat[oó]rio de acompanhamento|RAIPO|RDI|140/GMA|Relatorio_de_Atendimento", full_text, re.I))
    if tem_diligencia and not tem_relatorio_emp:
        alertas.append("SILÊNCIO DO EMPREENDEDOR: Há diligência expedida nos autos, mas nenhum Relatório de Atendimento da empresa foi identificado.")

    if not meta.get("nro_siema"):
        alertas.append("SIEMA NÃO IDENTIFICADO: Verificar se houve instabilidade do sistema (registrar como 'Siema fora do ar' e validar retroativamente).")

    return alertas
