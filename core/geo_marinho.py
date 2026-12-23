"""
Motor espacial marinho (integrado do ProMar / Distancia_Mun_Costa):
Calcula distância projetada à linha de costa (IBGE 2024, EPSG:5880),
município defrontante, UF e bacia sedimentar (ANP) a partir de (lat, lon).
"""

import os
from typing import Any, Dict, Optional

BASE_DIR = os.path.dirname(os.path.dirname(__file__))
GEO_DIR = os.path.join(BASE_DIR, "data", "geo")
COSTA_PARQUET = os.path.join(GEO_DIR, "costa_brasil_otimizada.parquet")
BACIAS_PARQUET = os.path.join(GEO_DIR, "bacias_sedimentares_otimizadas.parquet")

_CACHE_GDF: Dict[str, Any] = {}


def _normalizar_nome_bacia(raw: str) -> str:
    s = str(raw or "").strip()
    if not s or s.lower() in {"nan", "none"}:
        return ""
    # Remove sufixos como "Mar" / "Terra"
    s = s.replace(" Mar", "").replace(" Terra", "").strip()
    if not s.lower().startswith("bacia"):
        if s.lower().startswith(("do ", "da ", "de ")):
            s = "Bacia " + s
        elif s.lower() in {"espírito santo", "espirito santo", "pará-maranhão", "para-maranhao", "recôncavo", "reconcavo"}:
            s = "Bacia do " + s
        elif s.lower() in {"foz do amazonas", "margem equatorial"}:
            s = "Bacia da " + s if "foz" in s.lower() else s
        else:
            s = "Bacia de " + s
    return s


def _load_parquets():
    if "costa" in _CACHE_GDF and "bacias" in _CACHE_GDF:
        return _CACHE_GDF["costa"], _CACHE_GDF["bacias"]
    if not (os.path.exists(COSTA_PARQUET) and os.path.exists(BACIAS_PARQUET)):
        return None, None
    try:
        import geopandas as gpd
        gdf_c = gpd.read_parquet(COSTA_PARQUET)
        if gdf_c.crs is None:
            gdf_c.set_crs(epsg=4326, inplace=True)
        gdf_b = gpd.read_parquet(BACIAS_PARQUET)
        if gdf_b.crs is None:
            gdf_b.set_crs(epsg=4326, inplace=True)
        _CACHE_GDF["costa"] = gdf_c
        _CACHE_GDF["bacias"] = gdf_b
        return gdf_c, gdf_b
    except Exception:
        return None, None


def geo_marinho_disponivel() -> bool:
    gdf_c, gdf_b = _load_parquets()
    return (gdf_c is not None) and (gdf_b is not None)


def analisar_ponto_marinho(lat: Optional[float], lon: Optional[float]) -> Dict[str, Any]:
    """
    Retorna dict com:
      ok, dist_costa_km, mun_costa, uf_costa, bacia, bacia_raw, erro
    """
    vazio = {
        "ok": False, "dist_costa_km": None, "mun_costa": "",
        "uf_costa": "", "bacia": "", "bacia_raw": "", "erro": "",
    }
    if lat is None or lon is None or (lat == 0.0 and lon == 0.0):
        vazio["erro"] = "Coordenadas não informadas."
        return vazio
    if not (-36.0 <= float(lat) <= 6.0 and -75.0 <= float(lon) <= -26.0):
        vazio["erro"] = "Coordenadas fora da faixa geográfica do Brasil."
        return vazio

    gdf_costa, gdf_bacias = _load_parquets()
    if gdf_costa is None or gdf_bacias is None:
        vazio["erro"] = "Camadas GeoParquet (ProMar) ou geopandas/pyarrow indisponíveis."
        return vazio

    try:
        import geopandas as gpd
        from shapely.geometry import Point
        from shapely.ops import nearest_points

        pt = Point(float(lon), float(lat))

        # 1. Município costeiro mais próximo + distância projetada (SIRGAS 2000 Polyconic)
        idx_viz = gdf_costa.sindex.nearest(pt)[1][0]
        mun_alvo = gdf_costa.iloc[idx_viz]
        pt_costa = nearest_points(pt, mun_alvo.geometry)[1]
        gs_proj = gpd.GeoSeries([pt, pt_costa], crs="EPSG:4326").to_crs(epsg=5880)
        dist_km = round(float(gs_proj.iloc[0].distance(gs_proj.iloc[1])) / 1000.0, 2)

        nm_mun = str(mun_alvo.get("NM_MUN", "") or "").strip()
        uf_mun = str(mun_alvo.get("SIGLA_UF", "") or "").strip().upper()
        mun_costa = f"{nm_mun}-{uf_mun}" if (nm_mun and uf_mun) else nm_mun

        # 2. Bacia sedimentar ANP
        idxs_bac = gdf_bacias.sindex.query(pt, predicate="intersects")
        if len(idxs_bac) > 0:
            col_name = "name" if "name" in gdf_bacias.columns else gdf_bacias.columns[0]
            bacia_raw = str(gdf_bacias.iloc[idxs_bac[0]][col_name]).strip()
            bacia_norm = _normalizar_nome_bacia(bacia_raw)
        else:
            bacia_raw = ""
            bacia_norm = ""

        return {
            "ok": True,
            "dist_costa_km": dist_km,
            "mun_costa": mun_costa,
            "uf_costa": uf_mun,
            "bacia": bacia_norm,
            "bacia_raw": bacia_raw,
            "erro": "",
        }
    except Exception as exc:
        vazio["erro"] = str(exc)
        return vazio
