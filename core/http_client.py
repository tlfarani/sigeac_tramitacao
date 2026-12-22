"""Cliente HTTP resiliente para Webhooks Power Automate / M365 (adaptado do SisPNAPA)."""

import math
import threading
import time
from typing import Any, Dict, Optional
import pandas as pd
import requests

_HTTP_TLS = threading.local()


def sanitizar_json_payload(obj: Any) -> Any:
    """Converte recursivamente NaN/Inf/pd.NA e tipos NumPy/Pandas para JSON estrito."""
    if obj is None or isinstance(obj, (bool, int)):
        return obj
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, dict):
        return {str(k): sanitizar_json_payload(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitizar_json_payload(x) for x in obj]
    if hasattr(obj, "item") and callable(getattr(obj, "item")):
        try:
            return sanitizar_json_payload(obj.item())
        except Exception:
            pass
    try:
        if pd.isna(obj):
            return None
    except Exception:
        pass
    return obj


def build_m365_headers(webhook_secret_key: str) -> Dict[str, str]:
    """Monta cabeçalho autenticado compatível com os fluxos M365 do SisPNAPA."""
    key = str(webhook_secret_key or "").strip()
    return {
        "Content-Type": "application/json",
        "X-SisPNAPA-Key": key,
    }


def _obter_sessao_http() -> requests.Session:
    sess = getattr(_HTTP_TLS, "session", None)
    if sess is None:
        sess = requests.Session()
        adapter = requests.adapters.HTTPAdapter(pool_connections=10, pool_maxsize=10)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        _HTTP_TLS.session = sess
    return sess


def post_power_automate_resiliente(
    url: str,
    payload: Any,
    webhook_secret_key: str = "",
    timeout: int = 60,
    max_tentativas: int = 3,
    espera_base: float = 2.0,
    permitir_retry_timeout: bool = True,
    permitir_retry_502: bool = True,
    headers_extra: Optional[Dict[str, str]] = None,
) -> requests.Response:
    """
    POST autenticado ao Power Automate com pool keep-alive e retry seguro:
    - Leituras (permitir_retry_timeout=True): retenta em Timeout, ConnectionError e 429/502/503/504.
    - Escritas (permitir_retry_timeout=False): evita duplicar registros em timeout ou 502 de Switch.
    """
    if not url or not str(url).strip():
        raise ValueError("URL do webhook do Power Automate não configurada.")

    status_transitorios = {429, 503, 504}
    if permitir_retry_502:
        status_transitorios.add(502)

    headers = build_m365_headers(webhook_secret_key)
    if headers_extra:
        headers.update(headers_extra)

    sess = _obter_sessao_http()
    payload_seguro = sanitizar_json_payload(payload)
    ultimo_erro = None
    ultima_resp = None

    for tentativa in range(1, max(1, int(max_tentativas)) + 1):
        try:
            resp = sess.post(url, json=payload_seguro, headers=headers, timeout=timeout)
            ultima_resp = resp
            if resp.status_code not in status_transitorios or tentativa == max_tentativas:
                return resp
            time.sleep(espera_base * tentativa)
        except requests.exceptions.Timeout as exc:
            ultimo_erro = exc
            if (not permitir_retry_timeout) or tentativa == max_tentativas:
                raise
            time.sleep(espera_base * tentativa)
        except requests.exceptions.ConnectionError as exc:
            ultimo_erro = exc
            if tentativa == max_tentativas:
                raise
            time.sleep(espera_base * tentativa)

    if ultima_resp is not None:
        return ultima_resp
    raise ultimo_erro  # type: ignore[misc]
