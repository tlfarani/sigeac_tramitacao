"""
Integração SharePoint Lists / Power Automate adaptada do SisPNAPA v1.21.3:
- Reuso das listas 'Equipes' e 'Unidades' do SisPNAPA (carregamento paralelo)
- Paginação por $skiptoken / odata.nextLink para suportar >2.000 incidentes
- Envio em lote (Inserir_Lote / Editar_Lote / Excluir_Lote, blocos de 40) com fallback individual
- Patch Delta em memória (evita recarga integral após edição/exclusão)
- CONFIG_PARAMETROS em JSON persistente
- Trava anti-duplo clique (debounce)
"""

import json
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
    """Lê todos os registros de uma SharePoint List via Power Automate respeitando $skiptoken."""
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
            itens, nxt = _extrair_lista_e_nextlink(resp.json())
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
    """Carrega em paralelo as listas compartilhadas 'Equipes' e 'Unidades' do SisPNAPA."""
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


def enviar_lote_sharepoint(
    url_flow: str,
    webhook_key: str,
    lista_payloads: List[Dict[str, Any]],
    acao_lote: str,
    tamanho_bloco: int = 40,
) -> Tuple[int, List[str]]:
    """
    Envia lotes para Inserir_Lote / Editar_Lote / Excluir_Lote com fallback individual seguro
    quando o fluxo retorna 400/404/500/502/503.
    """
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
    """Atualiza ou remove uma linha em memória após confirmação HTTP 200/202 (Patch Delta)."""
    if df_base is None or df_base.empty or "id_incidente" not in df_base.columns:
        return df_base
    df_out = df_base.copy()
    mask = df_out["id_incidente"].astype(str).str.strip() == str(id_incidente).strip()
    if excluir:
        return df_out[~mask].reset_index(drop=True)
    if updates and mask.any():
        idx = df_out.index[mask][0]
        for k, v in updates.items():
            if k not in df_out.columns:
                df_out[k] = pd.Series("", index=df_out.index, dtype=object)
            if df_out[k].dtype != object and isinstance(v, str):
                df_out[k] = df_out[k].astype(object)
            df_out.at[idx, k] = v
    return df_out


def carregar_parametros_governanca_sp(
    df_incidentes: pd.DataFrame,
    defaults: Dict[str, Any],
) -> Tuple[Dict[str, Any], str]:
    """Lê JSON dinâmico salvo sob Title/id_incidente == 'CONFIG_PARAMETROS'."""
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
    """Trava anti-duplo clique (debounce) para impedir gravações duplicadas."""
    agora = time.time()
    k = f"_ts_{chave}"
    ultimo = float(session_state.get(k, 0) or 0)
    if (agora - ultimo) < intervalo_s:
        return False
    session_state[k] = agora
    return True



# ------------------------------------------------------------------
# Leitura e escrita segura de arquivos em /SIGEAC/ (URL_FLOW_ARQUIVOS)
# ------------------------------------------------------------------
import re as _re

_ALLOWED_UFS = {
    "AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA", "MG", "MS", "MT",
    "PA", "PB", "PE", "PI", "PR", "RJ", "RN", "RO", "RR", "RS", "SC", "SE", "SP", "TO",
}
_EXTENSOES_PERMITIDAS = (".json", ".html", ".txt")
_SUBPATH_RE = _re.compile(r"^[A-Za-z0-9_.\-/]+$")


def validar_caminho_allowlist(escopo: str, uf: str, subcaminho: str) -> Tuple[bool, str]:
    """
    Valida estritamente escopo/UF/subcaminho antes de chamar URL_FLOW_ARQUIVOS:
    - Escopo permitido: 'biblioteca_nacional' ou 'unidades'
    - Bloqueia '..', '\\', barra inicial e extensões fora de .json/.html/.txt
    """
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
    """Lê texto UTF-8 de /SIGEAC/<escopo>/[UF/]<subcaminho> via webhook allowlisted."""
    ok_val, msg_val = validar_caminho_allowlist(escopo, uf, subcaminho)
    if not ok_val:
        return None, False, msg_val
    if not url_flow_arquivos or not webhook_key:
        return None, False, "URL_FLOW_ARQUIVOS ou WEBHOOK_SECRET_KEY ausente."

    uf_u = str(uf or "").strip().upper() if escopo == "unidades" else ""
    payload = {
        "Acao": "Ler_Arquivo",
        "Escopo": escopo,
        "UF": uf_u,
        "Subcaminho": subcaminho,
    }
    try:
        resp = post_power_automate_resiliente(
            url_flow_arquivos, payload, webhook_secret_key=webhook_key,
            timeout=timeout, max_tentativas=2, permitir_retry_timeout=True,
        )
        if resp.status_code == 404:
            return None, False, "Arquivo não encontrado."
        if resp.status_code != 200:
            return None, False, f"HTTP {resp.status_code}"
        # Suporta resposta em texto bruto ou JSON {"conteudo": "..."}
        ctype = resp.headers.get("Content-Type", "").lower()
        if "application/json" in ctype and not subcaminho.lower().endswith(".json"):
            try:
                j = resp.json()
                if isinstance(j, dict) and "conteudo" in j:
                    return str(j["conteudo"]), True, "OK"
            except Exception:
                pass
        return resp.text, True, "OK"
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
    """
    Salva arquivo texto UTF-8 via URL_FLOW_ARQUIVOS.
    Por segurança, escrita em 'biblioteca_nacional' é bloqueada por padrão (apenas curadores/Admins).
    """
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
