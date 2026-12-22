"""Parser determinístico para arquivos ZIP ou PDF exportados do SEI-Ibama."""

import io
import os
import re
import zipfile
from typing import Any, Dict, List, Optional
from lxml import html as lhtml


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
            val = -val  # Brasil/SP: Hemisfério Sul e Oeste
        return val
    m2 = re.search(r"([NSWO])?\s*([+-]?\d{1,2}\.\d+)", s, re.I)
    if m2:
        val = float(m2.group(2))
        if val > 0:
            val = -val
        return round(val, 6)
    return None


def _extract_text_from_pdf_bytes(pdf_bytes: bytes) -> str:
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(pdf_bytes))
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception:
        return ""


def _extract_text_from_html_bytes(html_bytes: bytes) -> str:
    try:
        raw = html_bytes.decode("utf-8", errors="replace")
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


def parse_sei_bundle(file_bytes: bytes, filename: str) -> Dict[str, Any]:
    """Lê um ZIP ou PDF exportado do SEI, extrai metadados, linha do tempo e alertas de auditoria."""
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
                sei_match = re.search(r"(?:_|^|\()(\d{7,8})(?:\)|_|\.|$)", base)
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
    meta = extract_metadata_from_text(full_text)
    meta["historico"] = [{"data": d["data"] or "-", "sei": d["sei"] or "-", "descricao": d["descricao"]} for d in docs]
    meta["alertas_auditoria"] = run_audit_checks(full_text, meta)
    meta["texto_bruto_resumo"] = full_text[:12000]
    return meta


def _format_cnpj(raw: str) -> str:
    d = re.sub(r"\D", "", raw)
    if len(d) == 14:
        return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"
    return raw.strip()


def extract_metadata_from_text(text: str) -> Dict[str, Any]:
    """Extração determinística (Regex) dos campos essenciais do SIEMA e SEI."""
    out: Dict[str, Any] = {}

    m = re.search(r"(\d{5}\.\d{6}/\d{4}-\d{2})", text)
    out["processo_sei"] = m.group(1) if m else ""

    m = re.search(r"(?:Número de registro|Registro\s*\(?Siema\)?\s*n[º°]?|SIEMA\s*(?:n[º°]?|sob\s*n[º°]?|#)?)\s*:?\s*(\d{8,14})", text, re.I)
    out["nro_siema"] = m.group(1) if m else ""

    if re.search(r"não houve validação|Não Validado|☐\s*Validado", text, re.I):
        out["validacao"] = "Não Validado"
    elif re.search(r"☑\s*Validado|\bVálida\b|\bValidado\b", text, re.I):
        out["validacao"] = "Validado"
    else:
        out["validacao"] = "Validado" if out["nro_siema"] else "Não Validado"

    m = re.search(r"\b((?:SUB|SSUB|POCOS|POÇOS|BS|UN-BS|UO-BS|CI)[A-Z0-9\-\/]{2,20})\b", text)
    out["cadinc"] = m.group(1) if m else ""

    # CNPJ: prioriza rótulo CPF/CNPJ no início dos autos (antes de MTR/CDR de terceiros)
    text_no_sei = re.sub(r"\d{5}\.\d{6}/\d{4}-\d{2}", " ", text)
    cnpj_val = ""
    m_head = re.search(r"(?:CPF/CNPJ|CNPJ)\s*:?\s*(\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2})", text_no_sei, re.I)
    if m_head:
        cnpj_val = _format_cnpj(m_head.group(1))
    else:
        m_fmt = re.search(r"\b(\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2})\b", text_no_sei)
        if m_fmt:
            cnpj_val = m_fmt.group(1)
    out["cnpj"] = cnpj_val

    m = re.search(
        r"(?:Data e hora da primeira observação|Data e hora estimad[ao]s? do incidente|primeira observação|estimad[ao]s? do incidente|Data Estimada do Acidente|ocorrido (?:em|domingo|segunda|terça|quarta|quinta|sexta|sábado)?)\s*:?\s*(\d{2}/\d{2}/\d{2,4})",
        text, re.I
    )
    if m:
        dt = m.group(1)
        if len(dt) == 8:
            dt = dt[:6] + "20" + dt[6:]
        out["data_incidente"] = dt
    else:
        out["data_incidente"] = ""

    m = re.search(r"(?:UF/Município|Município)\s*:?\s*(?:SP\s+)?([A-ZÀ-ÿ][A-Za-zÀ-ÿ\s'\-]{2,35}?)(?:/SP|\n|Endereço|Lat|CNPJ)", text, re.I)
    if not m:
        m = re.search(r"município de\s+([A-ZÀ-ÿ][A-Za-zÀ-ÿ\s'\-]{2,35}?)(?:/SP|,|\.)", text, re.I)
    mun_raw = (m.group(1).strip() if m else "")
    mun_raw = re.sub(r"^(?:de|da|do|em)\s+", "", mun_raw, flags=re.I).strip()
    out["municipio"] = mun_raw

    m = re.search(r"(Km\s*\d+\s*\+\s*\d+[^\n]{0,30}|Endereço\s*:?\s*\d+\+\d+[^\n]{0,30})", text, re.I)
    out["localidade"] = m.group(1).replace("Endereço:", "").strip() if m else ""

    # Coordenadas: distingue faixa de latitude (~10-34°S) e longitude (~35-74°W) no Brasil
    coords_dms = re.findall(r"([NSWO]?\s*[+-]?\d{1,2}\s*[°º]\s*\d{1,2}\s*['’′]\s*\d{1,2}(?:\.\d+)?\s*[\"”″]?\s*[NSWO]?)", text, re.I)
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

    orig_map = [
        ("Ferrovia", r"\bferrovia|locomotiva|vag[aã]o|descarrilamento|via permanente\b"),
        ("Plataforma", r"\bplataforma|fpso|navio-sonda|bacia de santos|offshore\b"),
        ("Rodovia", r"\brodovia|autopista|caminh[aã]o|carreta|br-\d{3}\b"),
        ("Duto", r"\bpoliduto|oleoduto|etanolduto|trepana[çc][aã]o|duto\b"),
        ("Gasoduto", r"\bgasoduto|gaspal\b"),
        ("Terminal/portos/ancoradouros/etc", r"\bporto organizado|terminal portu[aá]rio|cais|atraca[çc][aã]o\b"),
    ]
    out["origem"] = "Outro(s)"
    for label, pat in orig_map:
        if re.search(pat, text, re.I):
            out["origem"] = label
            break

    out["sinal_exsudacao"] = bool(re.search(r"solo marinho|leito oce[aâ]nico|abaixo da bap|anular do po[çc]o|exsuda[çc][aã]o", text, re.I))
    out["sinal_mancha_orfa"] = bool(re.search(r"mancha [oó]rf[aã]|fei[çc][aã]o suspeita|origem desconhecida", text, re.I))
    out["sinal_fauna_oleada"] = bool(re.search(r"fauna oleada|fingerprint|pmp-bs.*olead", text, re.I))
    out["sinal_vandalismo"] = bool(re.search(r"vandalismo|furto de carga|trepana[çc][aã]o", text, re.I))
    out["sinal_agua_oleosa"] = bool(re.search(r"[aá]gua oleosa", text, re.I))
    out["sinal_explosao_incendio"] = bool(re.search(r"explos[aã]o|inc[eê]ndio", text, re.I))

    m = re.search(r"(?:N[º°]?\s*ONU|ONU)\s*:?\s*(\d{4})\b", text, re.I)
    out["nro_onu"] = m.group(1) if m else ""

    m = re.search(r"Subst[aâ]ncia\s*:?\s*([^,\n]+?)(?:,\s*Qtd\.?\s*:?\s*([\d\.,]+)\s*,?\s*Unidade\s*:?\s*([A-Za-z³3]+)|\n|$)", text, re.I)
    if m:
        out["produto_raw"] = m.group(1).strip()
        if m.group(2):
            qtd = float(m.group(2).replace(".", "").replace(",", "."))
            unid = m.group(3).strip().lower()
            if unid in {"l", "litro", "litros"}:
                out["quantidade"] = round(qtd / 1000.0, 6)
                out["unidade"] = "m3"
            elif unid in {"kg", "quilo", "quilos"}:
                out["quantidade"] = round(qtd / 1000.0, 6)
                out["unidade"] = "t"
            elif unid in {"ton", "tonelada", "toneladas", "t"}:
                out["quantidade"] = qtd
                out["unidade"] = "t"
            else:
                out["quantidade"] = qtd
                out["unidade"] = "m3" if "m" in unid else unid
    else:
        out["produto_raw"] = ""

    if out.get("quantidade") is None:
        m_q = re.search(r"(?:Quantidade\s*:?\s*(?:\+\/\-)?\s*|aproximadamente\s*)?([\d\.,]+)\s*(toneladas?|ton|litros?|m³|m3)\b", text, re.I)
        if m_q:
            qtd = float(m_q.group(1).replace(".", "").replace(",", "."))
            u = m_q.group(2).lower()
            if "litro" in u:
                out["quantidade"], out["unidade"] = round(qtd / 1000.0, 6), "m3"
            elif "ton" in u:
                out["quantidade"], out["unidade"] = qtd, "t"
            else:
                out["quantidade"], out["unidade"] = qtd, "m3"

    if re.search(r"licen[çc]a ambiental federal|licenciamento.*federal", text, re.I):
        out["licenciamento"] = "Federal"
    elif re.search(r"licen[çc]a ambiental estadual|cetesb", text, re.I):
        out["licenciamento"] = "Estadual"
    elif re.search(r"licen[çc]a ambiental municipal", text, re.I):
        out["licenciamento"] = "Municipal"
    else:
        out["licenciamento"] = "Federal"

    if re.search(r"\brio\b|c[oó]rrego|corpo h[ií]drico|manancial|nascente", text, re.I) and not re.search(r"n[aã]o atingiu nenhum corpo|n[aã]o foram? observadas nascentes", text, re.I):
        out["ambiente_sensivel"] = "Rio/córrego"
    elif re.search(r"\bmar\b|oce[aâ]nico|bacia de santos", text, re.I):
        out["ambiente_sensivel"] = "Mar"
    elif re.search(r"\bsolo\b|via permanente|lastro", text, re.I):
        out["ambiente_sensivel"] = "Solo"
    else:
        out["ambiente_sensivel"] = "Nenhum"

    emails = sorted(set(re.findall(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", text)))
    out["emails_encontrados"] = [e for e in emails if "ibama.gov.br" not in e.lower()]

    return out


def run_audit_checks(full_text: str, meta: Dict[str, Any]) -> List[str]:
    """Auditoria automática inspirada nos achados reais dos processos do NUPAEM."""
    alertas = []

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
    tem_relatorio_emp = bool(re.search(r"relat[oó]rio de atendimento ao acidente contendo|relat[oó]rio de acompanhamento|RAIPO|RDI|140/GMA", full_text, re.I))
    if tem_diligencia and not tem_relatorio_emp:
        alertas.append("SILÊNCIO DO EMPREENDEDOR: Há diligência expedida nos autos, mas nenhum Relatório de Atendimento da empresa foi identificado.")

    if not meta.get("nro_siema"):
        alertas.append("SIEMA NÃO IDENTIFICADO: Verificar se houve instabilidade do sistema (registrar como 'Siema fora do ar' e validar retroativamente).")

    return alertas
