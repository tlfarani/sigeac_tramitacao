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
