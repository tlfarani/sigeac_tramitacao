"""
Integração SharePoint Lists / Power Automate (v1.3):
- Reuso das listas 'Equipes' e 'Unidades' do SisPNAPA
- Mapeamento bidirecional completo das 53 colunas da lista 'SIGEAC_Incidentes'
- Paginação por $skiptoken / odata.nextLink
- Leitura/escrita allowlisted de arquivos em /Aplicativos/SIGEAC/ (URL_FLOW_ARQUIVOS)
- Envio em lote com fallback individual e Patch Delta em memória
"""

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, urlparse
import pandas as pd
from core.http_client import post_power_automate_resiliente

COLS_EQUIPES = [
    "ID_SERV", "Servidor", "UF_Servidor", "Lotacao",
    "UF_Residencia", "Municipio_Residencia",
    "Equipe_Emergencias", "Fiscal", "AEAC", "Funcao",
    "Dedicacao_Maxima", "E_mail", "Perfil", "Token",
]

COLS_UNIDADES = [
    "ID_UF", "UF", "Unidade", "Municipio", "Unidade_Superior",
    "Nome_Chefe_Titular", "Email_Chefe_Titular",
    "Nome_Chefe_Substituto", "Email_Chefe_Substituto",
]

# Mapeamento canônico 1:1 (Coluna SharePoint PascalCase <-> Coluna Interna snake_case)
SP_TO_INTERNAL: Dict[str, str] = {
    "Title": "id_incidente",
    "UFUnidade": "uf_unidade",
    "ProcessoOrigemSEI": "processo_origem_sei",
    "ProcessoTramitacaoSEI": "processo_tramitacao_sei",
    "NumeroSIEMA": "nro_siema",
    "Validacao": "validacao",
    "CADINC": "cadinc",
    "Prioridade": "prioridade",
    "NivelRisco": "nivel_risco",
    "ScoreRisco": "score_risco",
    "FluxoID": "fluxo_id",
    "ServidorResponsavel": "servidor_responsavel",
    "EstadoInvestigacao": "estado_investigacao",
    "Origem": "origem",
    "AmbienteSensivel": "ambiente_sensivel",
    "Empresa": "empresa",
    "CNPJ": "cnpj",
    "Licenciamento": "licenciamento",
    "Produto": "produto_harmonizado",
    "NumeroONU": "nro_onu",
    "ClassePerigo9966": "classe_perigo_9966",
    "Quantidade": "quantidade",
    "Unidade": "unidade",
    "Municipio": "municipio",
    "Jurisdicao": "jurisdicao",
    "Localidade": "localidade",
    "Bacia": "bacia",
    "Latitude": "lat_dec",
    "Longitude": "lon_dec",
    "DistCostaKm": "dist_costa_km",
    "Profundidade": "profundidade",
    "CetesbAtuou": "cetesb_atuou",
    "DataIncidente": "data_incidente",
    "Data1aRemessa": "data_1a_remessa",
    "Data1aDiligencia": "data_1a_diligencia",
    "DocSEI1aDiligencia": "sei_1a_diligencia",
    "Autor1aDiligencia": "autor_1a_diligencia",
    "DataRelatorioRecebido": "data_relatorio_recebido",
    "DocSEIRelatorio": "sei_relatorio_empresa",
    "DocSEIVistoria": "sei_vistoria",
    "DocSEIFinal": "sei_doc_final",
    "DataDocFinal": "data_doc_final",
    "TipoDocFinal": "tipo_doc_final",
    "AutorDocFinal": "autor_doc_final",
    "UnidadeDocFinal": "unidade_doc_final",
    "DataArquivamento": "data_arquivamento",
    "PrazoRelatorioDias": "prazo_relatorio_dias",
    "Observacoes": "observacoes",
    "AutoInfracao": "nro_auto",
    "Fiscal": "fiscal",
    "DataMulta": "data_multa",
    "ValorMulta": "valor_multa",
    "ProcessoAI": "processo_ai",
}

INTERNAL_TO_SP: Dict[str, str] = {v: k for k, v in SP_TO_INTERNAL.items()}
SP_COLUMNS_INCIDENTES: List[str] = list(SP_TO_INTERNAL.keys())

# Mapeamento automático de nomes internos gerados pelo SharePoint ("A partir do Excel")
MAPA_FIELD_TO_SP: Dict[str, str] = {
    f"field_{i}": sp_name
    for i, sp_name in enumerate(SP_COLUMNS_INCIDENTES[1:], start=1)
}

_NUM_INTERNAL_COLS = {"score_risco", "quantidade", "lat_dec", "lon_dec", "dist_costa_km", "prazo_relatorio_dias", "valor_multa"}



def _corrigir_mojibake_utf8(texto: str) -> str:
    """Corrige texto UTF-8 lido acidentalmente como Windows-1252/ISO-8859-1 (ex.: 'Ã³' -> 'ó', 'Âº' -> 'º')."""
    if not isinstance(texto, str) or not texto:
        return texto
    limpo = texto.lstrip("\ufeff")
    if any(m in limpo for m in ("Ã", "Â", "â€", "ï»¿")):
        for enc in ("cp1252", "latin-1"):
            try:
                return limpo.encode(enc).decode("utf-8").lstrip("\ufeff")
            except (UnicodeEncodeError, UnicodeDecodeError):
                continue
    return limpo


def _decodificar_utf8_seguro(resp: Any) -> str:
    """Decodifica os bytes HTTP sempre priorizando UTF-8, ignorando cabeçalhos sem charset."""
    raw_bytes = getattr(resp, "content", None)
    if isinstance(raw_bytes, (bytes, bytearray)):
        try:
            txt = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError:
            txt = raw_bytes.decode("latin-1", errors="replace")
        return _corrigir_mojibake_utf8(txt)
    return _corrigir_mojibake_utf8(str(getattr(resp, "text", "") or ""))


def _extrair_skiptoken(next_link: str) -> str:
    if not next_link or not isinstance(next_link, str):
        return ""
    try:
        qs = parse_qs(urlparse(next_link.strip()).query, keep_blank_values=False)
        for k, vals in qs.items():
            if k.strip().lower() in {"$skiptoken", "skiptoken"} and vals:
                tok = str(vals[0]).strip()
                if tok:
                    return quote(tok, safe="")
    except Exception:
        pass
    return ""


def _extrair_lista_e_nextlink(dados_json: Any) -> Tuple[List[Dict[str, Any]], str]:
    if isinstance(dados_json, str):
        try:
            dados_json = json.loads(dados_json)
        except Exception:
            return [], ""
    if isinstance(dados_json, dict):
        if isinstance(dados_json.get("value"), list):
            items = dados_json["value"]
        elif isinstance(dados_json.get("d"), dict) and isinstance(dados_json["d"].get("results"), list):
            items = dados_json["d"]["results"]
        else:
            items = []
        nxt = (
            dados_json.get("odata.nextLink")
            or dados_json.get("@odata.nextLink")
            or (dados_json.get("d", {}).get("__next") if isinstance(dados_json.get("d"), dict) else "")
        )
        return items, str(nxt or "")
    if isinstance(dados_json, list):
        return dados_json, ""
    return [], ""


def ler_lista_paginada(
    url_flow: str,
    webhook_key: str,
    max_paginas: int = 20,
    timeout: int = 75,
) -> Tuple[List[Dict[str, Any]], bool, str]:
    if not url_flow or not webhook_key:
        return [], False, "Webhook ou chave ausente."
    todos: List[Dict[str, Any]] = []
    skip_token = ""
    vistos = set()

    for _ in range(max(1, int(max_paginas))):
        payload = {"Acao": "Ler"}
        if skip_token:
            payload["SkipToken"] = skip_token
        try:
            resp = post_power_automate_resiliente(
                url_flow, payload, webhook_secret_key=webhook_key,
                timeout=timeout, max_tentativas=3, permitir_retry_timeout=True,
            )
            if resp.status_code != 200:
                return todos, False, f"HTTP {resp.status_code}: {resp.text[:200]}"
            itens, nxt = _extrair_lista_e_nextlink(_decodificar_utf8_seguro(resp))
            todos.extend(itens)
            tok = _extrair_skiptoken(nxt)
            if not tok or tok in vistos:
                break
            vistos.add(tok)
            skip_token = tok
        except Exception as exc:
            return todos, False, str(exc)

    return todos, True, "OK"


def _padronizar_df(registros: List[Dict[str, Any]], cols: List[str], num_cols: set) -> pd.DataFrame:
    df = pd.DataFrame(registros) if registros else pd.DataFrame(columns=cols)
    for c in cols:
        if c not in df.columns:
            df[c] = pd.Series(0, index=df.index, dtype=float) if c in num_cols else pd.Series("", index=df.index, dtype=object)
        elif c in num_cols:
            df[c] = pd.to_numeric(df[c], errors="coerce")
        else:
            df[c] = df[c].astype(object).fillna("").astype(str)
    return df


def carregar_bases_sispnapa(
    url_equipes: str,
    url_unidades: str,
    webhook_key: str,
) -> Tuple[pd.DataFrame, pd.DataFrame]:
    def _ler(url):
        if not url:
            return []
        itens, ok, _ = ler_lista_paginada(url, webhook_key, max_paginas=5, timeout=45)
        return itens if ok else []

    with ThreadPoolExecutor(max_workers=2) as ex:
        fut_eq = ex.submit(_ler, url_equipes)
        fut_un = ex.submit(_ler, url_unidades)
        raw_eq = fut_eq.result()
        raw_un = fut_un.result()

    df_eq = _padronizar_df(raw_eq, COLS_EQUIPES, {"ID_SERV", "Dedicacao_Maxima"})
    df_un = _padronizar_df(raw_un, COLS_UNIDADES, {"ID_UF"})
    return df_eq, df_un


def sp_records_to_df(registros: List[Dict[str, Any]]) -> pd.DataFrame:
    """Converte registros crus da lista SharePoint 'SIGEAC_Incidentes' para DataFrame interno."""
    rows = []
    for raw_orig in (registros or []):
        raw = dict(raw_orig or {})
        for f_key, sp_name in MAPA_FIELD_TO_SP.items():
            if f_key in raw and sp_name not in raw:
                raw[sp_name] = raw[f_key]
        title = str(raw.get("Title", "") or "").strip()
        if not title or title.upper() == "CONFIG_PARAMETROS":
            continue
        item: Dict[str, Any] = {}
        for sp_col, int_col in SP_TO_INTERNAL.items():
            val = raw.get(sp_col)
            if int_col == "cetesb_atuou":
                item[int_col] = 1 if str(val or "").strip().lower() in {"1", "true", "sim"} else 0
            elif int_col in _NUM_INTERNAL_COLS:
                num = pd.to_numeric(val, errors="coerce")
                item[int_col] = None if pd.isna(num) else float(num)
            else:
                s = "" if (val is None or (isinstance(val, float) and pd.isna(val))) else str(val).strip()
                item[int_col] = "" if s.lower() in {"nan", "none", "null"} else _corrigir_mojibake_utf8(s)
        item["residuo_potencial"] = item.get("produto_harmonizado", "")
        if "ID" in raw:
            item["_sp_item_id"] = raw["ID"]
        rows.append(item)

    internal_cols = list(SP_TO_INTERNAL.values()) + ["residuo_potencial"]
    if not rows:
        return pd.DataFrame(columns=internal_cols)
    df = pd.DataFrame(rows)
    for c in internal_cols:
        if c not in df.columns:
            df[c] = None if c in _NUM_INTERNAL_COLS else ""
    # Deduplicação defensiva por id_incidente
    df = df.drop_duplicates(subset=["id_incidente"], keep="last").reset_index(drop=True)
    return df


def ler_incidentes_sp_df(
    url_flow_incidentes: str,
    webhook_key: str,
    max_paginas: int = 25,
) -> Tuple[pd.DataFrame, bool, str]:
    itens, ok, msg = ler_lista_paginada(url_flow_incidentes, webhook_key, max_paginas=max_paginas, timeout=75)
    if not ok:
        return pd.DataFrame(columns=list(SP_TO_INTERNAL.values()) + ["residuo_potencial"]), False, msg
    return sp_records_to_df(itens), True, "OK"


def upsert_incidente_sp(
    url_flow_incidentes: str,
    webhook_key: str,
    pa_payload: Dict[str, Any],
    timeout: int = 45,
) -> Tuple[bool, str]:
    try:
        resp = post_power_automate_resiliente(
            url_flow_incidentes, pa_payload, webhook_secret_key=webhook_key,
            timeout=timeout, max_tentativas=1, permitir_retry_timeout=False,
        )
        if resp.status_code in (200, 202):
            return True, f"HTTP {resp.status_code}"
        return False, f"HTTP {resp.status_code}: {resp.text[:200]}"
    except Exception as exc:
        return False, str(exc)


def excluir_incidente_sp(
    url_flow_incidentes: str,
    webhook_key: str,
    id_incidente: str,
    timeout: int = 30,
) -> Tuple[bool, str]:
    try:
        resp = post_power_automate_resiliente(
            url_flow_incidentes,
            {"Acao": "Excluir", "Title": str(id_incidente).strip()},
            webhook_secret_key=webhook_key,
            timeout=timeout,
            max_tentativas=1,
            permitir_retry_timeout=False,
        )
        if resp.status_code in (200, 202, 404):
            return True, f"HTTP {resp.status_code}"
        return False, f"HTTP {resp.status_code}: {resp.text[:200]}"
    except Exception as exc:
        return False, str(exc)


def enviar_lote_sharepoint(
    url_flow: str,
    webhook_key: str,
    lista_payloads: List[Dict[str, Any]],
    acao_lote: str,
    tamanho_bloco: int = 40,
) -> Tuple[int, List[str]]:
    if not lista_payloads:
        return 0, []
    sucessos = 0
    erros: List[str] = []
    passo = max(1, int(tamanho_bloco))
    blocos = [lista_payloads[i:i + passo] for i in range(0, len(lista_payloads), passo)]

    for idx, bloco in enumerate(blocos, start=1):
        try:
            resp = post_power_automate_resiliente(
                url_flow,
                {"Acao": acao_lote, "Itens": bloco},
                webhook_secret_key=webhook_key,
                timeout=110,
                max_tentativas=1 if acao_lote != "Inserir_Lote" else 2,
                permitir_retry_timeout=False,
                permitir_retry_502=(acao_lote == "Inserir_Lote"),
            )
            if resp.status_code in (200, 202):
                sucessos += len(bloco)
            elif acao_lote in ("Editar_Lote", "Excluir_Lote") and resp.status_code in (400, 404, 500, 502, 503):
                for item in bloco:
                    try:
                        r_ind = post_power_automate_resiliente(
                            url_flow, item, webhook_secret_key=webhook_key,
                            timeout=45, max_tentativas=1, permitir_retry_timeout=False,
                        )
                        if r_ind.status_code in (200, 202):
                            sucessos += 1
                        else:
                            erros.append(f"Item {item.get('Title', '?')}: HTTP {r_ind.status_code}")
                    except Exception as exc_i:
                        erros.append(f"Item {item.get('Title', '?')}: {exc_i}")
            else:
                erros.append(f"Bloco {idx}/{len(blocos)} ({acao_lote}): HTTP {resp.status_code}")
        except Exception as exc:
            erros.append(f"Bloco {idx}/{len(blocos)} ({acao_lote}): {exc}")

    return sucessos, erros


def aplicar_delta_local_df(
    df_base: pd.DataFrame,
    id_incidente: str,
    updates: Optional[Dict[str, Any]] = None,
    excluir: bool = False,
) -> pd.DataFrame:
    """Atualiza, insere ou remove um registro em memória após confirmação HTTP 200/202 (Patch Delta)."""
    if df_base is None:
        df_base = pd.DataFrame(columns=list(SP_TO_INTERNAL.values()) + ["residuo_potencial"])
    df_out = df_base.copy()
    if "id_incidente" not in df_out.columns:
        df_out["id_incidente"] = pd.Series(dtype=object)
    mask = df_out["id_incidente"].astype(str).str.strip() == str(id_incidente).strip()
    if excluir:
        return df_out[~mask].reset_index(drop=True)
    if updates:
        if mask.any():
            idx = df_out.index[mask][0]
            for k, v in updates.items():
                if k not in df_out.columns:
                    df_out[k] = pd.Series("", index=df_out.index, dtype=object)
                if df_out[k].dtype != object and (isinstance(v, str) or v is None):
                    df_out[k] = df_out[k].astype(object)
                df_out.at[idx, k] = v
        else:
            nova_linha = {c: (None if c in _NUM_INTERNAL_COLS else "") for c in df_out.columns}
            nova_linha.update(updates)
            nova_linha["id_incidente"] = str(id_incidente).strip()
            df_out = pd.concat([df_out, pd.DataFrame([nova_linha])], ignore_index=True)
    return df_out


def carregar_parametros_governanca_sp(
    df_incidentes: pd.DataFrame,
    defaults: Dict[str, Any],
) -> Tuple[Dict[str, Any], str]:
    params = dict(defaults)
    id_cfg = ""
    if df_incidentes is not None and not df_incidentes.empty and "id_incidente" in df_incidentes.columns:
        hit = df_incidentes[df_incidentes["id_incidente"].astype(str).str.strip().str.upper() == "CONFIG_PARAMETROS"]
        if not hit.empty:
            id_cfg = str(hit.iloc[0].get("id_incidente", ""))
            raw = str(hit.iloc[0].get("observacoes", "") or "").strip()
            if raw.startswith("{") and raw.endswith("}"):
                try:
                    lidos = json.loads(raw)
                    if isinstance(lidos, dict):
                        params.update(lidos)
                except Exception:
                    pass
    return params, id_cfg


def permitir_acao_sem_duplo_clique(session_state: Dict[str, Any], chave: str, intervalo_s: float = 5.0) -> bool:
    agora = time.time()
    k = f"_ts_{chave}"
    ultimo = float(session_state.get(k, 0) or 0)
    if (agora - ultimo) < intervalo_s:
        return False
    session_state[k] = agora
    return True


# ------------------------------------------------------------------
# Leitura e escrita segura de arquivos em /Aplicativos/SIGEAC/ (URL_FLOW_ARQUIVOS)
# ------------------------------------------------------------------
_ALLOWED_UFS = {
    "AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA", "MG", "MS", "MT",
    "PA", "PB", "PE", "PI", "PR", "RJ", "RN", "RO", "RR", "RS", "SC", "SE", "SP", "TO",
}
_EXTENSOES_PERMITIDAS = (".json", ".html", ".txt")
_SUBPATH_RE = re.compile(r"^[A-Za-z0-9_.\-/]+$")


def validar_caminho_allowlist(escopo: str, uf: str, subcaminho: str) -> Tuple[bool, str]:
    esc = str(escopo or "").strip()
    sub = str(subcaminho or "").strip()
    if esc not in ("biblioteca_nacional", "unidades"):
        return False, "Escopo inválido."
    if esc == "unidades":
        uf_u = str(uf or "").strip().upper()
        if uf_u not in _ALLOWED_UFS:
            return False, f"UF inválida para escopo 'unidades': {uf_u}"
    if not sub or sub.startswith("/") or "\\" in sub or ".." in sub or not _SUBPATH_RE.match(sub):
        return False, f"Subcaminho inválido ou não permitido: {sub}"
    if not sub.lower().endswith(_EXTENSOES_PERMITIDAS):
        return False, f"Extensão não permitida: {sub}"
    return True, "OK"


def ler_arquivo_sharepoint(
    url_flow_arquivos: str,
    webhook_key: str,
    escopo: str,
    subcaminho: str,
    uf: str = "",
    timeout: int = 30,
) -> Tuple[Optional[str], bool, str]:
    ok_val, msg_val = validar_caminho_allowlist(escopo, uf, subcaminho)
    if not ok_val:
        return None, False, msg_val
    if not url_flow_arquivos or not webhook_key:
        return None, False, "URL_FLOW_ARQUIVOS ou WEBHOOK_SECRET_KEY ausente."

    uf_u = str(uf or "").strip().upper() if escopo == "unidades" else ""
    payload = {"Acao": "Ler_Arquivo", "Escopo": escopo, "UF": uf_u, "Subcaminho": subcaminho}
    try:
        resp = post_power_automate_resiliente(
            url_flow_arquivos, payload, webhook_secret_key=webhook_key,
            timeout=timeout, max_tentativas=2, permitir_retry_timeout=True,
        )
        if resp.status_code == 404:
            return None, False, "Arquivo não encontrado."
        if resp.status_code != 200:
            return None, False, f"HTTP {resp.status_code}"
        ctype = resp.headers.get("Content-Type", "").lower()
        if "application/json" in ctype and not subcaminho.lower().endswith(".json"):
            try:
                j = resp.json()
                if isinstance(j, dict) and "conteudo" in j:
                    return _corrigir_mojibake_utf8(str(j["conteudo"])), True, "OK"
            except Exception:
                pass
        return _decodificar_utf8_seguro(resp), True, "OK"
    except Exception as exc:
        return None, False, str(exc)


def salvar_arquivo_sharepoint(
    url_flow_arquivos: str,
    webhook_key: str,
    escopo: str,
    subcaminho: str,
    conteudo: str,
    usuario_email: str,
    uf: str = "",
    permitir_biblioteca_nacional: bool = False,
    timeout: int = 45,
) -> Tuple[bool, str]:
    ok_val, msg_val = validar_caminho_allowlist(escopo, uf, subcaminho)
    if not ok_val:
        return False, msg_val
    if escopo == "biblioteca_nacional" and not permitir_biblioteca_nacional:
        return False, "Escrita na Biblioteca Nacional restrita a Administradores/Curadores."
    if not url_flow_arquivos or not webhook_key:
        return False, "URL_FLOW_ARQUIVOS ou WEBHOOK_SECRET_KEY ausente."

    uf_u = str(uf or "").strip().upper() if escopo == "unidades" else ""
    payload = {
        "Acao": "Salvar_Arquivo",
        "Escopo": escopo,
        "UF": uf_u,
        "Subcaminho": subcaminho,
        "Conteudo": str(conteudo),
        "UsuarioEmail": str(usuario_email or "").strip().lower(),
    }
    try:
        resp = post_power_automate_resiliente(
            url_flow_arquivos, payload, webhook_secret_key=webhook_key,
            timeout=timeout, max_tentativas=1, permitir_retry_timeout=False,
        )
        if resp.status_code in (200, 202):
            return True, "Arquivo salvo no SharePoint."
        return False, f"HTTP {resp.status_code}: {resp.text[:200]}"
    except Exception as exc:
        return False, str(exc)
