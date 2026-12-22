"""Geocodificador offline 3-camadas e mapa interativo Plotly (adaptado do SisPNAPA v1.21.3)."""

import hashlib
import math
import unicodedata
from typing import Optional, Tuple
import pandas as pd

_COORDS_UFS_BR = {
    "AC": (-9.0238, -70.8120), "AL": (-9.5713, -36.7820), "AM": (-3.4168, -65.8561),
    "AP": (1.4102, -51.7700),  "BA": (-12.5797, -41.7007), "CE": (-5.4984, -39.3206),
    "DF": (-15.7939, -47.8828), "ES": (-19.1834, -40.3089), "GO": (-15.8270, -49.8362),
    "MA": (-4.9609, -45.2744), "MG": (-18.5122, -44.5550), "MS": (-20.7722, -54.7852),
    "MT": (-12.6819, -56.9211), "PA": (-3.7970, -52.4820), "PB": (-7.2400, -36.7820),
    "PE": (-8.8137, -36.9541), "PI": (-7.7183, -42.7289), "PR": (-24.8900, -51.5500),
    "RJ": (-22.2533, -42.6581), "RN": (-5.7945, -36.5916), "RO": (-10.8300, -63.3400),
    "RR": (2.7376, -62.0751),  "RS": (-30.0346, -53.2177), "SC": (-27.2423, -50.2189),
    "SE": (-10.5741, -37.3857), "SP": (-22.2500, -48.7500), "TO": (-10.1753, -48.2982),
}

_COORDS_POLOS_BR = {
    ("SP", "sao paulo"): (-23.5505, -46.6333), ("SP", "santos"): (-23.9608, -46.3336),
    ("SP", "cubatao"): (-23.8953, -46.4253), ("SP", "sao sebastiao"): (-23.7604, -45.4097),
    ("SP", "campinas"): (-22.9056, -47.0608), ("SP", "paulinia"): (-22.7611, -47.1542),
    ("SP", "ribeirao preto"): (-21.1775, -47.8103), ("SP", "sao roque"): (-23.5292, -47.1353),
    ("SP", "itirapina"): (-22.2531, -47.8233), ("SP", "araraquara"): (-21.7944, -48.1756),
    ("SP", "bauru"): (-22.3145, -49.0606), ("SP", "sao jose do rio preto"): (-20.8113, -49.3758),
    ("SP", "sorocaba"): (-23.5015, -47.4526), ("SP", "limeira"): (-22.5647, -47.4017),
    ("SP", "piracicaba"): (-22.7253, -47.6492), ("SP", "registro"): (-24.4878, -47.8439),
    ("RJ", "rio de janeiro"): (-22.9068, -43.1729), ("RJ", "macae"): (-22.3708, -41.7869),
    ("PR", "curitiba"): (-25.4284, -49.2733), ("PR", "paranagua"): (-25.5161, -48.5225),
    ("DF", "brasilia"): (-15.7939, -47.8828), ("BA", "salvador"): (-12.9714, -38.5014),
    ("PE", "recife"): (-8.0476, -34.8770), ("ES", "vitoria"): (-20.3155, -40.3128),
    ("MG", "belo horizonte"): (-19.9167, -43.9345), ("SC", "florianopolis"): (-27.5954, -48.5480),
    ("RS", "porto alegre"): (-30.0346, -51.2177), ("RS", "rio grande"): (-32.0350, -52.0986),
    ("PA", "belem"): (-1.4558, -48.4902), ("CE", "fortaleza"): (-3.7172, -38.5433),
}


def _norm(txt: str) -> str:
    s = unicodedata.normalize("NFKD", str(txt or "")).encode("ASCII", "ignore").decode("ASCII")
    return " ".join(s.lower().strip().split())


def estimar_coordenada_municipio(municipio: str, uf: str = "SP") -> Tuple[Optional[float], Optional[float]]:
    u = str(uf or "SP").strip().upper()
    if u not in _COORDS_UFS_BR:
        return None, None
    mn = _norm(municipio)
    if (u, mn) in _COORDS_POLOS_BR:
        return _COORDS_POLOS_BR[(u, mn)]
    base_lat, base_lon = _COORDS_UFS_BR[u]
    if not mn:
        return base_lat, base_lon
    h = int(hashlib.md5(f"{u}|{mn}".encode("utf-8")).hexdigest()[:8], 16)
    ang = (h % 360) * math.pi / 180.0
    raio = 0.15 + ((h >> 8) % 50) / 100.0
    return round(base_lat + raio * math.sin(ang), 4), round(base_lon + raio * math.cos(ang), 4)


def construir_mapa_incidentes_plotly(df_inc: pd.DataFrame):
    """Mapa interativo Plotly (compatível com Plotly 5.x e 6.x, tiles gratuitos carto-positron)."""
    import plotly.graph_objects as go

    if df_inc is None or df_inc.empty:
        return None

    df = df_inc.copy()
    df["_lat"] = pd.to_numeric(df.get("lat_dec"), errors="coerce")
    df["_lon"] = pd.to_numeric(df.get("lon_dec"), errors="coerce")
    # Descarta coordenadas fora da faixa do Brasil / 0.0
    mask_ok = df["_lat"].between(-35.0, 6.0) & df["_lon"].between(-75.0, -28.0)
    df = df[mask_ok].copy()
    if df.empty:
        return None

    usar_maplibre = hasattr(go, "Scattermap")
    TraceCls = go.Scattermap if usar_maplibre else go.Scattermapbox
    layout_key = "map" if usar_maplibre else "mapbox"

    df["_prio"] = df["prioridade"].fillna("Não Prioritário").astype(str).str.strip()
    cores = {
        "Prioritário": "#DC2626",
        "Não Prioritário": "#2563EB",
    }

    fig = go.Figure()
    for p_lbl in ["Prioritário", "Não Prioritário"]:
        sub = df[df["_prio"] == p_lbl] if p_lbl == "Prioritário" else df[df["_prio"] != "Prioritário"]
        if sub.empty:
            continue
        hover_txts = [
            (
                f"<b>{r.get('id_incidente', '')}</b> — {r.get('origem', '')}<br>"
                f"Processo: {r.get('processo_tramitacao_sei', '')}<br>"
                f"SIEMA: {r.get('nro_siema', '')}<br>"
                f"Empresa: {r.get('empresa', '')}<br>"
                f"Produto: {r.get('produto_harmonizado') or r.get('residuo_potencial') or '-'} "
                f"({r.get('quantidade', '-')} {r.get('unidade', '')})<br>"
                f"Local: {r.get('municipio', '-') or r.get('mun_costa', '-')}<br>"
                f"Status: {r.get('estado_investigacao', '')}"
            )
            for _, r in sub.iterrows()
        ]
        fig.add_trace(TraceCls(
            lat=sub["_lat"],
            lon=sub["_lon"],
            mode="markers",
            name=p_lbl,
            marker=dict(size=8, color=cores[p_lbl], opacity=0.78),
            text=hover_txts,
            hovertemplate="%{text}<extra></extra>",
        ))

    lat_c = float(df["_lat"].median())
    lon_c = float(df["_lon"].median())
    span = max(float(df["_lat"].max() - df["_lat"].min()), float(df["_lon"].max() - df["_lon"].min()))
    zoom = 7.0 if span < 2.0 else (6.0 if span < 5.0 else (5.0 if span < 12.0 else 4.0))

    fig.update_layout(**{
        layout_key: dict(style="carto-positron", center=dict(lat=lat_c, lon=lon_c), zoom=zoom),
        "margin": dict(t=8, b=8, l=0, r=0),
        "height": 440,
        "legend": dict(orientation="h", yanchor="top", y=-0.02, xanchor="center", x=0.5),
    })
    return fig
