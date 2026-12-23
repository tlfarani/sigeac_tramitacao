"""Parser determinístico (v1.6) para arquivos ZIP ou PDF exportados do SEI-Ibama / SIEMA / SISO-ANP."""

import io
import os
import re
import unicodedata
import zipfile
from typing import Any, Dict, List, Optional, Tuple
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
    """
    Interpreta números em PT-BR ('0,00002', '1.250,50') e em inglês ('0.00002', '12.5')
    sem destruir zeros decimais como ocorria com replace('.', '').
    """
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
            # Um único ponto: se começa com '0.' ou parte decimal != 3 dígitos -> decimal inglês
            if parts[0] == "0" or len(parts[1]) != 3:
                return float(s)
            # Ex.: '1.500' -> milhar PT-BR apenas se inteiro >= 1 e 3 dígitos exatos; mas em volume SIEMA '0.095' já caiu acima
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


def _extract_processo_from_filename(filename: str) -> str:
    base = os.path.basename(str(filename or ""))
    m = re.search(r"(\d{5}\.\d{6})[_\-\/](\d{4})[_\-](\d{2})", base)
    if m:
        return f"{m.group(1)}/{m.group(2)}-{m.group(3)}"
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
    meta = extract_metadata_from_text(full_text, filename=filename, docs=docs)
    meta["historico"] = [{"data": d["data"] or "-", "sei": d["sei"] or "-", "descricao": d["descricao"]} for d in docs]
    meta["alertas_auditoria"] = run_audit_checks(full_text, meta)
    meta["texto_bruto_resumo"] = full_text[:12000]
    return meta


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



def _detectar_explosao_incendio(docs: List[Dict[str, str]], full_text: str) -> bool:
    """
    Detecta explosão/incêndio real nos autos evitando falsos positivos em:
    - FDS / FISPQ ("Medidas de combate a incêndio", "Perigo de explosão")
    - Rótulo em branco do formulário P2R2 ("Explosão/ incêndio" sem marcação ✓/✔/☑)
    - Roteiros/checklists de vistoria ("risco de incêndio", "que não gere faísca")
    - Frases de negação ("não houve incêndio", "sem incêndio/explosão")
    """
    # 1) Campos estruturados oficiais (SIEMA e P2R2 marcado) em qualquer documento não-FDS
    for d in (docs or []):
        arq = str(d.get("arquivo") or "").lower()
        txt = str(d.get("texto") or "")
        if not txt:
            continue
        if any(k in arq for k in ("fds", "fispq")):
            continue
        # SIEMA: cabeçalho ou Consequências do Acidente
        if re.search(r"Consequ[êe]ncias do Acidente[ \t]*\n[ \t]*[^\n]*(?:explos[aã]o|inc[eê]ndio)", txt, re.I):
            return True
        if re.search(r"Relat[óo]rio\s+Comunicado\s*#\d+[\s\S]{0,80}\bV[áa]lida\b[ \t]*\n[ \t]*[^\n]*(?:explos[aã]o|inc[eê]ndio)", txt, re.I):
            return True
        # P2R2: caixa efetivamente marcada com ✓, ✔ ou ☑
        if re.search(r"(?:Explos[aã]o\s*/\s*inc[eê]ndio[ \t]*[✓✔☑]|[✓✔☑][ \t]*Explos[aã]o\s*/\s*inc[eê]ndio)", txt, re.I):
            return True

    # 2) Narrativa afirmativa fora de FDS/FISPQ, checklists e formulários P2R2 em branco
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
            # Remove rótulo padrão do formulário P2R2 (sem check)
            txt_clean = re.sub(r"Desastre natural\s+Explos[aã]o/\s*inc[eê]ndio\s+Mortandade de peixes", " ", txt, flags=re.I)
            partes_validas.append(txt_clean)
        texto_busca = "\n".join(partes_validas)
    else:
        texto_busca = full_text or ""

    if not texto_busca.strip():
        return False

    # Remove expressões de prevenção / risco potencial / negação
    texto_busca = re.sub(
        r"(?:risco\s+de\s+inc[eê]ndio|combate\s+a\s+inc[eê]ndio|preven[çc][ãa]o\s+de\s+inc[eê]ndio|perigo\s+de\s+explos[aã]o|"
        r"n[ãa]o\s+houve\s+(?:inc[eê]ndio|explos[aã]o)|sem\s+(?:inc[eê]ndio|explos[aã]o|ind[íi]cios?\s+de\s+inc[eê]ndio)|"
        r"aus[êe]ncia\s+de\s+(?:inc[eê]ndio|explos[aã]o)|caso\s+de\s+inc[eê]ndio|em\s+casos?\s+de\s+inc[eê]ndio)",
        " ",
        texto_busca,
        flags=re.I,
    )

    if re.search(
        r"(?:houve\s+(?:inc[eê]ndio|explos[aã]o)|princ[íi]pio\s+de\s+inc[eê]ndio|pegou\s+fogo|em\s+chamas|"
        r"ocorr[êe]ncia\s+de\s+(?:inc[eê]ndio|explos[aã]o)|inc[eê]ndio\s+(?:na|no|em|de|durante|atingiu|controlado|extinto|debelado)|"
        r"explos[aã]o\s+(?:na|no|em|de|do|da|durante))",
        texto_busca,
        re.I,
    ):
        return True

    return False


def extract_metadata_from_text(text: str, filename: str = "", docs: Optional[List[Dict[str, str]]] = None) -> Dict[str, Any]:
    """Extração determinística (Regex v1.6) priorizando campos oficiais do SEI, SIEMA e SISO-ANP."""
    out: Dict[str, Any] = {}

    # 1. Processo SEI: 1º nome do arquivo ZIP/PDF -> 2º cabeçalho de Despacho/Referência SEI -> 3º fallback sem LO/Parecer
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
    m = re.search(r"(?:Relat[óo]rio\s+Comunicado\s*#|N[úu]mero de registro|Registro\s*\(?Siema\)?\s*n[º°]?|SIEMA\s*(?:n[º°]?|sob\s*n[º°]?|#)?)\s*:?\s*(\d{8,14})", text, re.I)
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

    # 6. Município / Instalação / Campo / Localidade
    m = re.search(r"(?:UF/Município|Município)\s*:?\s*(?:[A-Z]{2}\s+)?([A-ZÀ-ÿ][A-Za-zÀ-ÿ\s'\-]{2,35}?)(?:/[A-Z]{2}|\n|Endereço|Lat|CNPJ)", text, re.I)
    if not m:
        m = re.search(r"município de\s+([A-ZÀ-ÿ][A-Za-zÀ-ÿ\s'\-]{2,35}?)(?:/[A-Z]{2}|,|\.)", text, re.I)
    mun_raw = (m.group(1).strip() if m else "")
    mun_raw = re.sub(r"^(?:de|da|do|em)\s+", "", mun_raw, flags=re.I).strip()
    out["municipio"] = mun_raw

    m_inst = re.search(r"(?:Nome da Embarca[çc][ãa]o/Instala[çc][ãa]o|Nome da plataforma/navio/embarca[çc][ãa]o)\s*:?\s*\n?\s*([^\n]{2,60})", text, re.I)
    out["instalacao"] = m_inst.group(1).strip() if m_inst else ""

    m_campo = re.search(r"(?:Campo Explorat[óo]rio[ \t]*\n[ \t]*([^\n]{2,50})|(Campo de [A-ZÀ-ÿ][A-Za-zÀ-ÿ \-]{2,40}))", text, re.I)
    campo_val = ""
    if m_campo:
        campo_val = (m_campo.group(1) or m_campo.group(2) or "").strip()
    out["campo_bloco"] = campo_val

    m_loc = re.search(r"(Km\s*\d+\s*\+\s*\d+[^\n]{0,30}|Endereço\s*:?\s*\d+\+\d+[^\n]{0,30})", text, re.I)
    if m_loc:
        out["localidade"] = m_loc.group(1).replace("Endereço:", "").strip()
    elif out["instalacao"] or campo_val:
        out["localidade"] = " - ".join(x for x in [out["instalacao"], campo_val] if x)
    else:
        out["localidade"] = ""

    # 7. Bacia Sedimentar (SIEMA explícito -> menção no texto)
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

    # 9. Origem do Acidente (prioriza campo SIEMA)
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
    out["sinal_mancha_orfa"] = bool(re.search(r"mancha [oó]rf[aã]|fei[çc][aã]o suspeita|origem desconhecida", text, re.I))
    out["sinal_fauna_oleada"] = bool(re.search(r"fauna oleada|fingerprint|pmp-bs.*olead", text, re.I))
    out["sinal_vandalismo"] = bool(re.search(r"vandalismo|furto de carga|trepana[çc][aã]o", text, re.I))
    out["sinal_agua_oleosa"] = bool(re.search(r"[aá]gua oleosa", text, re.I))
    out["sinal_explosao_incendio"] = _detectar_explosao_incendio(docs or [], text)

    # 11. ONU, Produto(s) e Quantidade (com parser numérico smart)
    m = re.search(r"(?:N[º°]?\s*ONU|ONU)\s*:?\s*(\d{4})\b", text, re.I)
    out["nro_onu"] = m.group(1) if m else ""

    prod_raw = ""
    qtd_val: Optional[float] = None
    unid_val = "m3"

    # 11a. Bloco SIEMA: "Produto(s) não classificado(s) envolvido(s)\nÓleo Diesel 0.00002m³ sim paralisada"
    m_p_siema = re.search(
        r"Produto\(s\)(?:\s+n[ãa]o)?\s+classificado\(s\)\s+envolvido\(s\)\s*\n\s*([^\n]+?)\s+([\d\.,]+)\s*(m³|m3|litros?|l|toneladas?|ton|t|kg)\b",
        text, re.I,
    )
    if m_p_siema:
        prod_raw = m_p_siema.group(1).strip()
        qtd_val, unid_val = _normalizar_unidade_qtd(_parse_number_smart(m_p_siema.group(2)), m_p_siema.group(3))

    # 11b. Tabela SISO-ANP: "# Substância Volume descarregado (m³)\n1 Óleo Diesel 0,00002"
    if not prod_raw:
        m_p_siso = re.search(
            r"#\s*Subst[aâ]ncia\s+Volume\s+descarregado\s*\(([^)]+)\)\s*\n\s*\d+\s+([^\n]+?)\s+([\d\.,]+)\b",
            text, re.I,
        )
        if m_p_siso:
            prod_raw = m_p_siso.group(2).strip()
            qtd_val, unid_val = _normalizar_unidade_qtd(_parse_number_smart(m_p_siso.group(3)), m_p_siso.group(1))

    # 11c. E-mail empresa: "Substância e volume descarregado (m³): Óleo Diesel 0,00002"
    if not prod_raw:
        m_p_mail = re.search(
            r"Subst[aâ]ncia\s+e\s+volume\s+descarregado\s*\(([^)]+)\)\s*:?\s*([^\n]+?)\s+([\d\.,]+)\b",
            text, re.I,
        )
        if m_p_mail:
            prod_raw = m_p_mail.group(2).strip()
            qtd_val, unid_val = _normalizar_unidade_qtd(_parse_number_smart(m_p_mail.group(3)), m_p_mail.group(1))

    # 11d. Fallback "Substância: ..." ignorando cabeçalhos como "descarregada e/ou produtos envolvidos"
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

    # 13. Ambiente Sensível (1º campo SIEMA -> 2º fallback sem confundir "Rio de Janeiro")
    amb_val = ""
    m_amb_siema = re.search(r"Ocorr[êe]ncias e/ou Ambientes Atingidos\s*\n\s*([^\n]{2,50})", text, re.I)
    if m_amb_siema:
        a_cand = m_amb_siema.group(1).strip()
        if a_cand.lower() not in {"não informado", "nao informado"}:
            amb_val = a_cand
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
        elif re.search(r"\bsolo\b|via permanente|lastro", txt_sem_cidades, re.I):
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
