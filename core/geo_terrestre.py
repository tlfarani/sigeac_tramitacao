"""
Motor espacial terrestre (v1.7 — integração sob demanda com os GeoParquets do ViaPrev):
- Lê apenas as camadas necessárias para o ponto (lat, lon) via:
    1) Pasta local (VIAPREV_DATA_DIR ou ../viaprev/dados)
    2) Download sob demanda do GitHub (com cache em /tmp/viaprev_cache/ e fallback automático p/ Git LFS)
- Aplica filtro espacial Bounding Box (±0,05° ≈ 5,5 km) para manter baixo consumo de RAM no Streamlit Cloud.
- Calcula automaticamente o nível Geo (0 a 4) compatível com core/risk_engine.py (Matriz Terrestre v2).
"""

import os
import re
import tempfile
import unicodedata
from typing import Any, Dict, List, Optional, Tuple
import requests

CACHE_DIR_DEFAULT = os.path.join(tempfile.gettempdir(), "viaprev_cache")

_UC_USO_SUSTENTAVEL_KWS = (
    "apa ", "apa-", "area de protecao ambiental", "arie", "area de relevante interesse",
    "flona", "floresta nacional", "floresta estadual", "resex", "reserva extrativista",
    "rds", "reserva de desenvolvimento", "rppn", "reserva particular",
)
_UC_PROTECAO_INTEGRAL_KWS = (
    "parna", "parque nacional", "parque estadual", "parque natural", "pe ",
    "esec", "estacao ecologica", "rebio", "reserva biologica",
    "mona", "monumento natural", "revis", "refugio de vida",
)


def _norm(txt: Any) -> str:
    s = unicodedata.normalize("NFKD", str(txt or "")).encode("ASCII", "ignore").decode("ASCII")
    return re.sub(r"\s+", " ", s.lower()).strip()


def _classificar_grupo_uc(nome_uc: str, grupo_col: str = "") -> str:
    """Retorna 'PI' (Proteção Integral) ou 'US' (Uso Sustentável)."""
    g = _norm(grupo_col)
    if any(k in g for k in ("protecao integral", "integral", "pi")):
        return "PI"
    if any(k in g for k in ("uso sustentavel", "sustentavel", "us")):
        return "US"
    n = _norm(nome_uc)
    if any(k in n for k in _UC_USO_SUSTENTAVEL_KWS):
        return "US"
    if any(k in n for k in _UC_PROTECAO_INTEGRAL_KWS):
        return "PI"
    # Precaução: UC sem grupo identificável entra como PI
    return "PI"


def _is_valid_parquet_file(path: str) -> bool:
    if not path or not os.path.isfile(path) or os.path.getsize(path) < 12:
        return False
    try:
        with open(path, "rb") as f:
            head = f.read(4)
            f.seek(-4, os.SEEK_END)
            tail = f.read(4)
        return head == b"PAR1" and tail == b"PAR1"
    except Exception:
        return False


def _raw_to_media_lfs_url(url: str) -> Optional[str]:
    """Converte raw.githubusercontent.com/<user>/<repo>/<branch>/<path> para media.githubusercontent.com (Git LFS)."""
    m = re.match(r"^https://raw\.githubusercontent\.com/([^/]+/[^/]+/.+)$", url.strip())
    if m:
        return f"https://media.githubusercontent.com/media/{m.group(1)}"
    return None


def _baixar_parquet_github(
    rel_path: str,
    base_url: str,
    github_token: str = "",
    cache_dir: str = CACHE_DIR_DEFAULT,
    timeout: int = 45,
) -> Tuple[Optional[str], str]:
    """Baixa um arquivo .parquet sob demanda para /tmp/viaprev_cache/ (com suporte a Git LFS e repo privado)."""
    rel_clean = rel_path.strip().lstrip("/")
    local_dest = os.path.join(cache_dir, *rel_clean.split("/"))
    if _is_valid_parquet_file(local_dest):
        return local_dest, "cache"

    base_clean = str(base_url or "").strip().rstrip("/")
    if not base_clean:
        return None, "URL base do ViaPrev não configurada"

    url = f"{base_clean}/{rel_clean}"
    headers = {"User-Agent": "SIGEAC-Tramitacao/1.7"}
    if str(github_token or "").strip():
        headers["Authorization"] = f"Bearer {str(github_token).strip()}"

    os.makedirs(os.path.dirname(local_dest), exist_ok=True)
    tmp_dest = local_dest + ".tmp"

    for tentativa_url in [url, _raw_to_media_lfs_url(url)]:
        if not tentativa_url:
            continue
        try:
            with requests.get(tentativa_url, headers=headers, stream=True, timeout=timeout) as resp:
                if resp.status_code == 404:
                    return None, "arquivo opcional ausente no repositório (404)"
                if resp.status_code in (401, 403):
                    return None, f"acesso negado ao GitHub (HTTP {resp.status_code})"
                if resp.status_code != 200:
                    continue

                with open(tmp_dest, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=65536):
                        if chunk:
                            f.write(chunk)

            if _is_valid_parquet_file(tmp_dest):
                os.replace(tmp_dest, local_dest)
                return local_dest, "github"

            # Verifica se o arquivo baixado é ponteiro Git LFS
            is_lfs = False
            try:
                with open(tmp_dest, "rb") as f:
                    snippet = f.read(128)
                is_lfs = b"git-lfs.github.com/spec/v1" in snippet
            except Exception:
                pass
            if os.path.exists(tmp_dest):
                os.remove(tmp_dest)
            if not is_lfs:
                return None, "arquivo remoto não é um Parquet válido"
        except Exception as exc:
            if os.path.exists(tmp_dest):
                try:
                    os.remove(tmp_dest)
                except Exception:
                    pass
            if tentativa_url == url and _raw_to_media_lfs_url(url):
                continue
            return None, f"erro HTTP: {exc}"

    return None, "falha ao baixar Parquet remoto"


def resolver_camada_parquet(
    rel_path: str,
    local_data_dir: str = "",
    github_base_url: str = "",
    github_token: str = "",
    cache_dir: str = CACHE_DIR_DEFAULT,
) -> Tuple[Optional[str], str]:
    """Resolve caminho físico de um Parquet: 1º disco local -> 2º cache/download GitHub."""
    rel_clean = rel_path.strip().lstrip("/")
    candidatos_locais = [
        local_data_dir,
        os.environ.get("VIAPREV_DATA_DIR", "").strip(),
        os.path.join(os.path.dirname(os.path.dirname(__file__)), "dados_viaprev"),
        os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "viaprev", "dados"),
    ]
    for base_dir in candidatos_locais:
        if base_dir and os.path.isdir(base_dir):
            cand = os.path.join(base_dir, *rel_clean.split("/"))
            if _is_valid_parquet_file(cand):
                return cand, "local"

    if github_base_url:
        return _baixar_parquet_github(rel_clean, github_base_url, github_token=github_token, cache_dir=cache_dir)
    return None, "sem fonte configurada"


def _ler_parquet_bbox(path: str, bbox_wgs84: Tuple[float, float, float, float]):
    """Lê apenas feições dentro da BBox (WGS84) para preservar RAM no Streamlit Cloud."""
    import geopandas as gpd
    from shapely.geometry import box

    try:
        gdf = gpd.read_parquet(path, bbox=bbox_wgs84)
        gdf = gdf.to_crs(epsg=4326) if gdf.crs is not None else gdf.set_crs(epsg=4326)
        if not gdf.empty:
            return gdf
    except Exception:
        pass

    # Fallback para parquets sem metadados de bbox por row-group
    gdf_full = gpd.read_parquet(path)
    gdf_full = gdf_full.to_crs(epsg=4326) if gdf_full.crs is not None else gdf_full.set_crs(epsg=4326)
    recorte = box(*bbox_wgs84)
    return gdf_full[gdf_full.intersects(recorte)].copy()


def viaprev_fonte_configurada(local_data_dir: str = "", github_base_url: str = "") -> bool:
    if str(github_base_url or "").strip():
        return True
    if str(local_data_dir or "").strip() and os.path.isdir(local_data_dir):
        return True
    env_dir = os.environ.get("VIAPREV_DATA_DIR", "").strip()
    return bool(env_dir and os.path.isdir(env_dir))


def analisar_ponto_terrestre(
    lat: Optional[float],
    lon: Optional[float],
    uf: str = "SP",
    local_data_dir: str = "",
    github_base_url: str = "",
    github_token: str = "",
    cache_dir: str = CACHE_DIR_DEFAULT,
) -> Dict[str, Any]:
    """
    Cruza (lat, lon) com as camadas do ViaPrev (buffer 200 m / 500 m / ZA 3 km em EPSG:5880)
    e retorna o nível Geo sugerido (0 a 4) + justificativas e telemetria das camadas.
    """
    res: Dict[str, Any] = {
        "ok": False,
        "geo_nivel": 1,
        "resumo": "",
        "justificativas": [],
        "terras_indigenas": [],
        "ucs_pi": [],
        "ucs_us": [],
        "ucs_za": [],
        "dist_rio_m": None,
        "rio_proximo": "",
        "riscos_cprm": [],
        "patio_proximo": "",
        "dist_patio_m": None,
        "telemetria": [],
        "erro": "",
    }

    if lat is None or lon is None or (float(lat) == 0.0 and float(lon) == 0.0):
        res["erro"] = "Coordenadas não informadas."
        return res
    lat_f, lon_f = float(lat), float(lon)
    if not (-36.0 <= lat_f <= 6.0 and -75.0 <= lon_f <= -28.0):
        res["erro"] = "Coordenadas fora da faixa geográfica do Brasil."
        return res
    if not viaprev_fonte_configurada(local_data_dir, github_base_url):
        res["erro"] = "Configure [viaprev].GITHUB_BASE_URL em st.secrets ou VIAPREV_DATA_DIR."
        return res

    try:
        import geopandas as gpd
        from shapely.geometry import Point
    except Exception as exc:
        res["erro"] = f"Bibliotecas GIS indisponíveis: {exc}"
        return res

    uf_low = str(uf or "SP").strip().lower()
    # BBox de ±0,05° (~5,5 km) garante captura de ZA de UC (3 km), rios (500 m) e pátios (1 km)
    margem = 0.05
    bbox = (lon_f - margem, lat_f - margem, lon_f + margem, lat_f + margem)

    pt_wgs = Point(lon_f, lat_f)
    pt_m = gpd.GeoSeries([pt_wgs], crs="EPSG:4326").to_crs(epsg=5880).iloc[0]

    camadas_spec = [
        ("ti", "terras_indigenas.parquet", "Terras Indígenas (FUNAI)"),
        ("uc", "unidades_conservacao.parquet", "Unidades de Conservação (MMA/ICMBio)"),
        ("rios", f"rios/rios_{uf_low}.parquet", f"Hidrografia ANA ({uf_low.upper()})"),
        ("risco", "areas_risco.parquet", "Áreas de Risco Geológico (SGB/CPRM)"),
        ("patios", "patios_oficinas.parquet", "Pátios e Oficinas Ferroviárias (DNIT)"),
    ]

    nivel = 0
    camadas_ok = 0

    for chave, rel_p, label in camadas_spec:
        path_p, origem_src = resolver_camada_parquet(
            rel_p,
            local_data_dir=local_data_dir,
            github_base_url=github_base_url,
            github_token=github_token,
            cache_dir=cache_dir,
        )
        if not path_p:
            res["telemetria"].append({"camada": label, "fonte": origem_src, "feicoes_bbox": 0})
            continue

        try:
            gdf = _ler_parquet_bbox(path_p, bbox)
            camadas_ok += 1
            res["telemetria"].append({"camada": label, "fonte": origem_src, "feicoes_bbox": int(len(gdf))})
            if gdf.empty:
                continue
            gdf_m = gdf.to_crs(epsg=5880)
            dists = gdf_m.geometry.distance(pt_m)

            if chave == "ti":
                hits_200 = gdf[dists <= 200.0]
                hits_500 = gdf[(dists > 200.0) & (dists <= 500.0)]
                col_ti = "nome_ti" if "nome_ti" in gdf.columns else gdf.columns[0]
                if not hits_200.empty:
                    nomes = sorted(set(hits_200[col_ti].dropna().astype(str).str.strip().tolist()))
                    res["terras_indigenas"] = nomes
                    nivel = max(nivel, 4)
                    res["justificativas"].append(f"🏹 Terra Indígena (≤ 200 m): {', '.join(nomes[:3])} → Nível 4")
                elif not hits_500.empty:
                    nomes = sorted(set(hits_500[col_ti].dropna().astype(str).str.strip().tolist()))
                    res["terras_indigenas"] = nomes
                    nivel = max(nivel, 3)
                    res["justificativas"].append(f"🏹 Entorno imediato de Terra Indígena (≤ 500 m): {', '.join(nomes[:3])} → Nível 3")

            elif chave == "uc":
                col_uc = "nome_uc" if "nome_uc" in gdf.columns else gdf.columns[0]
                col_grp = next((c for c in ("grupo", "categoria", "tipo_uc", "categoria_") if c in gdf.columns), None)
                for idx_u, row_u in gdf.iterrows():
                    d_u = float(dists.loc[idx_u])
                    if d_u > 3000.0:
                        continue
                    nm_u = str(row_u.get(col_uc) or "UC").strip()
                    grp_u = _classificar_grupo_uc(nm_u, str(row_u.get(col_grp) or "") if col_grp else "")
                    if d_u <= 200.0:
                        if grp_u == "PI":
                            res["ucs_pi"].append(nm_u)
                            nivel = max(nivel, 4)
                        else:
                            res["ucs_us"].append(nm_u)
                            nivel = max(nivel, 2)
                    elif grp_u == "PI" and d_u <= 3000.0:
                        res["ucs_za"].append(f"{nm_u} ({int(round(d_u))} m)")
                        nivel = max(nivel, 3)

                res["ucs_pi"] = sorted(set(res["ucs_pi"]))
                res["ucs_us"] = sorted(set(res["ucs_us"]))
                res["ucs_za"] = sorted(set(res["ucs_za"]))
                if res["ucs_pi"]:
                    res["justificativas"].append(f"🌳 UC Proteção Integral (≤ 200 m): {', '.join(res['ucs_pi'][:3])} → Nível 4")
                if res["ucs_za"]:
                    res["justificativas"].append(f"🌳 Zona de Amortecimento de UC PI (≤ 3 km): {', '.join(res['ucs_za'][:3])} → Nível 3")
                if res["ucs_us"]:
                    res["justificativas"].append(f"🌳 UC Uso Sustentável / APA (≤ 200 m): {', '.join(res['ucs_us'][:3])} → Nível 2")

            elif chave == "rios":
                idx_min = dists.idxmin()
                d_min = float(dists.loc[idx_min])
                col_rio = "nome_rio" if "nome_rio" in gdf.columns else (gdf.columns[0] if len(gdf.columns) > 1 else "")
                nm_rio = str(gdf.loc[idx_min, col_rio]).strip() if col_rio else "Curso d'água"
                if not nm_rio or nm_rio.lower() in {"nan", "none"}:
                    nm_rio = "Curso d'água (ANA BHO)"
                res["dist_rio_m"] = round(d_min, 1)
                res["rio_proximo"] = nm_rio
                if d_min <= 100.0:
                    nivel = max(nivel, 3)
                    res["justificativas"].append(f"💧 Hidrografia < 100 m ({nm_rio} a {int(round(d_min))} m — APP) → Nível 3")
                elif d_min <= 500.0:
                    nivel = max(nivel, 2)
                    res["justificativas"].append(f"💧 Hidrografia 100–500 m ({nm_rio} a {int(round(d_min))} m) → Nível 2")

            elif chave == "risco":
                hits_r = gdf[dists <= 200.0]
                if not hits_r.empty:
                    col_r = "classe_risco" if "classe_risco" in gdf.columns else gdf.columns[0]
                    classes = sorted(set(hits_r[col_r].dropna().astype(str).str.strip().tolist()))
                    res["riscos_cprm"] = classes
                    if any("MUITO ALTO" in c.upper() for c in classes):
                        nivel = max(nivel, 3)
                        res["justificativas"].append(f"⚠️ Área de Risco Geológico CPRM ({', '.join(classes)}) → Nível 3")
                    elif any("ALTO" in c.upper() for c in classes):
                        nivel = max(nivel, 2)
                        res["justificativas"].append(f"⚠️ Área de Risco Geológico CPRM ({', '.join(classes)}) → Nível 2")

            elif chave == "patios":
                idx_p = dists.idxmin()
                d_p = float(dists.loc[idx_p])
                if d_p <= 1000.0:
                    nm_p = str(gdf.loc[idx_p, "nome"]).strip() if "nome" in gdf.columns else "Estrutura ferroviária"
                    tp_p = str(gdf.loc[idx_p, "tipo_logistico"]).strip() if "tipo_logistico" in gdf.columns else ""
                    res["patio_proximo"] = f"{nm_p} ({tp_p})" if tp_p else nm_p
                    res["dist_patio_m"] = round(d_p, 1)
                    res["justificativas"].append(f"🚂 Estrutura logística próxima ({int(round(d_p))} m): {res['patio_proximo']}")

        except Exception as exc_l:
            res["telemetria"].append({"camada": label, "fonte": f"erro: {exc_l}", "feicoes_bbox": 0})

    if camadas_ok == 0:
        res["erro"] = "Nenhuma camada GeoParquet do ViaPrev pôde ser lida (verifique GITHUB_BASE_URL / TOKEN)."
        return res

    res["ok"] = True
    res["geo_nivel"] = int(nivel)
    if not res["justificativas"]:
        res["justificativas"].append("Nenhuma interferência socioambiental direta mapeada (fora de UC/TI/Risco e > 500 m de drenagem) → Nível 0.")
    res["resumo"] = " · ".join(res["justificativas"][:3])
    return res


def recalcular_risco_terrestre_lote(
    df_incidentes: Any,
    uf_padrao: str = "SP",
    local_data_dir: str = "",
    github_base_url: str = "",
    github_token: str = "",
    cache_dir: str = CACHE_DIR_DEFAULT,
) -> Tuple[Any, Dict[str, Any]]:
    """
    Recalcula retroativamente a sensibilidade Geo (0-4) via camadas ViaPrev e o risco terrestre
    para todos os incidentes terrestres com (lat_dec, lon_dec) válidos na base.
    Carrega cada camada Parquet UMA única vez e usa índice espacial (sindex) para alta velocidade.
    """
    import pandas as pd
    from core.config import ORIGENS_MARINHAS
    from core.risk_engine import evaluate_risk

    stats: Dict[str, Any] = {
        "ok": False, "total_base": 0, "elegiveis_terrestres": 0,
        "alterados": 0, "subiram_prioritario": 0, "telemetria": [], "erro": "",
    }
    cols_out = [
        "id_incidente", "processo_tramitacao_sei", "origem", "empresa", "municipio",
        "geo_nivel_viaprev", "resumo_viaprev",
        "score_antes", "score_depois", "nivel_antes", "nivel_depois",
        "prioridade_antes", "prioridade_depois", "mudou",
    ]
    if df_incidentes is None or df_incidentes.empty:
        stats["erro"] = "Base de incidentes vazia."
        return pd.DataFrame(columns=cols_out), stats

    stats["total_base"] = int(len(df_incidentes))
    if not viaprev_fonte_configurada(local_data_dir, github_base_url):
        stats["erro"] = "Configure [viaprev].GITHUB_BASE_URL em st.secrets ou VIAPREV_DATA_DIR."
        return pd.DataFrame(columns=cols_out), stats

    try:
        import geopandas as gpd
        from shapely.geometry import Point
    except Exception as exc:
        stats["erro"] = f"Bibliotecas GIS indisponíveis: {exc}"
        return pd.DataFrame(columns=cols_out), stats

    df = df_incidentes.copy()
    lat_num = pd.to_numeric(df.get("lat_dec"), errors="coerce")
    lon_num = pd.to_numeric(df.get("lon_dec"), errors="coerce")
    orig_s = df.get("origem", pd.Series("", index=df.index)).fillna("").astype(str).str.strip()
    mask_eleg = (
        (~orig_s.isin(ORIGENS_MARINHAS))
        & lat_num.between(-36.0, 6.0)
        & lon_num.between(-75.0, -28.0)
    )
    df_elig = df[mask_eleg].copy()
    stats["elegiveis_terrestres"] = int(len(df_elig))
    if df_elig.empty:
        stats["ok"] = True
        return pd.DataFrame(columns=cols_out), stats

    # Carrega camadas nacionais uma única vez em EPSG:5880
    def _load_m(rel_p: str, label: str):
        p_f, src = resolver_camada_parquet(
            rel_p, local_data_dir=local_data_dir,
            github_base_url=github_base_url, github_token=github_token, cache_dir=cache_dir,
        )
        if not p_f:
            stats["telemetria"].append({"camada": label, "fonte": src, "registros": 0})
            return None
        try:
            g = gpd.read_parquet(p_f)
            g = g.to_crs(epsg=4326) if g.crs is not None else g.set_crs(epsg=4326)
            g_m = g.to_crs(epsg=5880)
            stats["telemetria"].append({"camada": label, "fonte": src, "registros": int(len(g_m))})
            return g_m
        except Exception as exc_l:
            stats["telemetria"].append({"camada": label, "fonte": f"erro: {exc_l}", "registros": 0})
            return None

    gdf_ti = _load_m("terras_indigenas.parquet", "Terras Indígenas")
    gdf_uc = _load_m("unidades_conservacao.parquet", "Unidades de Conservação")
    gdf_risco = _load_m("areas_risco.parquet", "Áreas de Risco (CPRM)")
    gdf_patios = _load_m("patios_oficinas.parquet", "Pátios e Oficinas")

    ufs_presentes = sorted(set(
        df_elig.get("uf_unidade", pd.Series(uf_padrao, index=df_elig.index))
        .fillna(uf_padrao).astype(str).str.strip().str.lower().replace("", uf_padrao.lower()).tolist()
    ))
    rios_por_uf: Dict[str, Any] = {}
    for uf_l in ufs_presentes:
        g_r = _load_m(f"rios/rios_{uf_l}.parquet", f"Hidrografia ANA ({uf_l.upper()})")
        if g_r is not None:
            rios_por_uf[uf_l] = g_r

    if all(x is None for x in (gdf_ti, gdf_uc, gdf_risco, gdf_patios)) and not rios_por_uf:
        stats["erro"] = "Nenhuma camada GeoParquet do ViaPrev pôde ser carregada."
        return pd.DataFrame(columns=cols_out), stats

    # Projeta todos os pontos terrestres de uma vez para EPSG:5880
    pts_wgs = [Point(float(lon_num.loc[i]), float(lat_num.loc[i])) for i in df_elig.index]
    pts_m_series = gpd.GeoSeries(pts_wgs, index=df_elig.index, crs="EPSG:4326").to_crs(epsg=5880)

    col_ti = ("nome_ti" if (gdf_ti is not None and "nome_ti" in gdf_ti.columns) else (gdf_ti.columns[0] if gdf_ti is not None else ""))
    col_uc = ("nome_uc" if (gdf_uc is not None and "nome_uc" in gdf_uc.columns) else (gdf_uc.columns[0] if gdf_uc is not None else ""))
    col_uc_grp = next((c for c in ("grupo", "categoria", "tipo_uc", "categoria_") if (gdf_uc is not None and c in gdf_uc.columns)), None)
    col_risco = ("classe_risco" if (gdf_risco is not None and "classe_risco" in gdf_risco.columns) else (gdf_risco.columns[0] if gdf_risco is not None else ""))

    rows_preview: List[Dict[str, Any]] = []
    for idx_row, row in df_elig.iterrows():
        pt_m = pts_m_series.loc[idx_row]
        uf_l = str(row.get("uf_unidade") or uf_padrao).strip().lower() or uf_padrao.lower()
        nivel = 0
        justs: List[str] = []

        # TI (até 500 m)
        if gdf_ti is not None and not gdf_ti.empty:
            cand = gdf_ti.iloc[gdf_ti.sindex.query(pt_m.buffer(500.0), predicate="intersects")]
            if not cand.empty:
                d_ti = cand.geometry.distance(pt_m)
                if (d_ti <= 200.0).any():
                    nm = str(cand.loc[d_ti.idxmin(), col_ti]).strip()
                    nivel = max(nivel, 4)
                    justs.append(f"TI <=200m ({nm})")
                elif (d_ti <= 500.0).any():
                    nm = str(cand.loc[d_ti.idxmin(), col_ti]).strip()
                    nivel = max(nivel, 3)
                    justs.append(f"TI <=500m ({nm})")

        # UC (até 3000 m)
        if gdf_uc is not None and not gdf_uc.empty:
            cand = gdf_uc.iloc[gdf_uc.sindex.query(pt_m.buffer(3000.0), predicate="intersects")]
            if not cand.empty:
                d_uc = cand.geometry.distance(pt_m)
                for i_u, r_u in cand.iterrows():
                    du = float(d_uc.loc[i_u])
                    if du > 3000.0:
                        continue
                    nm_u = str(r_u.get(col_uc) or "UC").strip()
                    grp_u = _classificar_grupo_uc(nm_u, str(r_u.get(col_uc_grp) or "") if col_uc_grp else "")
                    if du <= 200.0:
                        if grp_u == "PI":
                            nivel = max(nivel, 4)
                            justs.append(f"UC PI ({nm_u})")
                        else:
                            nivel = max(nivel, 2)
                            justs.append(f"UC US ({nm_u})")
                    elif grp_u == "PI" and du <= 3000.0:
                        nivel = max(nivel, 3)
                        justs.append(f"ZA UC PI ({nm_u}, {int(round(du))}m)")

        # Rios (até 500 m)
        g_rios = rios_por_uf.get(uf_l)
        if g_rios is not None and not g_rios.empty:
            cand = g_rios.iloc[g_rios.sindex.query(pt_m.buffer(500.0), predicate="intersects")]
            if not cand.empty:
                d_r = cand.geometry.distance(pt_m)
                d_min = float(d_r.min())
                if d_min <= 100.0:
                    nivel = max(nivel, 3)
                    justs.append(f"Rio {int(round(d_min))}m")
                elif d_min <= 500.0:
                    nivel = max(nivel, 2)
                    justs.append(f"Rio {int(round(d_min))}m")

        # Áreas de Risco (até 200 m)
        if gdf_risco is not None and not gdf_risco.empty:
            cand = gdf_risco.iloc[gdf_risco.sindex.query(pt_m.buffer(200.0), predicate="intersects")]
            if not cand.empty:
                cls_r = " ".join(cand[col_risco].dropna().astype(str).tolist()).upper()
                if "MUITO ALTO" in cls_r:
                    nivel = max(nivel, 3)
                    justs.append("CPRM Muito Alto")
                elif "ALTO" in cls_r:
                    nivel = max(nivel, 2)
                    justs.append("CPRM Alto")

        # Recalcula risco terrestre completo com geo_nivel obtido
        rec_eval = dict(row.to_dict())
        rec_eval["geo_nivel"] = int(nivel)
        rec_eval["contido_impermeavel"] = (str(row.get("ambiente_sensivel") or "").strip().lower() == "nenhum")
        r_new = evaluate_risk(rec_eval)

        sc_ant = pd.to_numeric(row.get("score_risco"), errors="coerce")
        sc_ant_v = None if pd.isna(sc_ant) else round(float(sc_ant), 2)
        sc_new_v = round(float(r_new["score"]), 2)
        nv_ant = str(row.get("nivel_risco") or "").strip()
        nv_new = str(r_new["nivel_risco"]).strip()
        pr_ant = str(row.get("prioridade") or "").strip()
        pr_new = str(r_new["prioridade"]).strip()
        mudou = (sc_ant_v != sc_new_v) or (nv_ant != nv_new) or (pr_ant != pr_new)

        if mudou:
            stats["alterados"] += 1
        if pr_ant != "Prioritário" and pr_new == "Prioritário":
            stats["subiram_prioritario"] += 1

        rows_preview.append({
            "id_incidente": str(row.get("id_incidente") or ""),
            "processo_tramitacao_sei": str(row.get("processo_tramitacao_sei") or ""),
            "origem": str(row.get("origem") or ""),
            "empresa": str(row.get("empresa") or ""),
            "municipio": str(row.get("municipio") or ""),
            "geo_nivel_viaprev": int(nivel),
            "resumo_viaprev": "; ".join(justs[:4]) if justs else "Sem interferência direta (Nível 0)",
            "score_antes": sc_ant_v,
            "score_depois": sc_new_v,
            "nivel_antes": nv_ant,
            "nivel_depois": nv_new,
            "prioridade_antes": pr_ant,
            "prioridade_depois": pr_new,
            "mudou": bool(mudou),
        })

    stats["ok"] = True
    return pd.DataFrame(rows_preview, columns=cols_out), stats
