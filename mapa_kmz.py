import html
import io
import json
import math
import urllib.parse
import urllib.request
import zipfile
import xml.etree.ElementTree as ET
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from shapely import affinity, contains_xy
from shapely.geometry import LineString, MultiLineString, MultiPolygon, Polygon, box
from shapely.ops import linemerge, transform, unary_union

try:
    import contourpy
    _TEM_CONTOURPY = True
except ImportError:
    _TEM_CONTOURPY = False

# Compatibilidade automática entre Plotly 6.x (Streamlit Cloud / Python 3.14) e Plotly 5.x
_USAR_SCATTERMAP = hasattr(go, "Scattermap")
_TraceMapa = go.Scattermap if _USAR_SCATTERMAP else go.Scattermapbox


def _fmt_pt(valor: float, casas: int = 2) -> str:
    return f"{valor:,.{casas}f}".replace(",", "X").replace(".", ",").replace("X", ".")


# region Parâmetros Agronômicos de Espaçamento por Cultura
ESPACAMENTOS_PADRAO = {
    "Café Arábica": {"esp_linha": 3.5, "esp_planta": 0.7, "unidade": "mudas de café", "sombra": None},
    "Cacau (c/ Sombra Banana)": {
        "esp_linha": 3.0,
        "esp_planta": 3.0,
        "unidade": "mudas de cacau",
        "sombra": {"esp_linha": 6.0, "esp_planta": 6.0, "unidade": "touceiras de banana (sombra)"},
    },
    "Banana": {"esp_linha": 3.0, "esp_planta": 2.5, "unidade": "mudas de banana", "sombra": None},
    "Eucalipto (Madeira)": {"esp_linha": 3.0, "esp_planta": 2.0, "unidade": "mudas de eucalipto", "sombra": None},
    "Mandioca": {"esp_linha": 1.0, "esp_planta": 0.6, "unidade": "manivas de mandioca", "sombra": None},
    "Milho (Grão/Silagem)": {"esp_linha": 0.8, "esp_planta": 0.25, "unidade": "sementes/plantas de milho", "sombra": None},
    "Gado de Leite": {"esp_linha": 25.0, "esp_planta": 25.0, "unidade": "piquetes/subdivisões", "sombra": None},
}


def obter_espacamento_cultura(nome_cultura: str) -> dict:
    if nome_cultura in ESPACAMENTOS_PADRAO:
        return ESPACAMENTOS_PADRAO[nome_cultura]
    nome_low = nome_cultura.lower()
    if "cacau" in nome_low:
        return ESPACAMENTOS_PADRAO["Cacau (c/ Sombra Banana)"]
    if "café" in nome_low or "cafe" in nome_low:
        return ESPACAMENTOS_PADRAO["Café Arábica"]
    if "banana" in nome_low:
        return ESPACAMENTOS_PADRAO["Banana"]
    if "eucalipto" in nome_low:
        return ESPACAMENTOS_PADRAO["Eucalipto (Madeira)"]
    if "mandioca" in nome_low:
        return ESPACAMENTOS_PADRAO["Mandioca"]
    if "milho" in nome_low:
        return ESPACAMENTOS_PADRAO["Milho (Grão/Silagem)"]
    if "gado" in nome_low or "leite" in nome_low or "pasto" in nome_low:
        return ESPACAMENTOS_PADRAO["Gado de Leite"]
    return {"esp_linha": 3.0, "esp_planta": 2.0, "unidade": "mudas", "sombra": None}
# endregion


# region Leitura e Classificação de Arquivos KMZ / KML
def _classificar_papel(nome: str, arquivo_origem: str) -> str:
    txt = f"{nome} {arquivo_origem}".lower()
    if any(k in txt for k in ("terreiro", "secagem", "armazen", "armazem", "infra", "sede", "galpao", "galpão", "agroind")):
        return "Infraestrutura / Terreiro"
    if any(k in txt for k in ("trabalho", "perimetro", "perímetro", "fazenda", "limite", "contorno", "total")):
        return "Perímetro Total"
    if any(k in txt for k in ("app", "reserva", "mata", "preserv", "floresta")):
        return "APP / Reserva"
    return "Talhão Produtivo"


def _parse_coords_kml(coord_txt: str) -> list[tuple[float, float]]:
    pontos = []
    for token in str(coord_txt or "").strip().split():
        partes = token.split(",")
        if len(partes) >= 2:
            try:
                lon = float(partes[0])
                lat = float(partes[1])
                pontos.append((lon, lat))
            except ValueError:
                continue
    return pontos


def ler_arquivos_kmz(arquivos_enviados, incluir_ocultos: bool = False) -> list[dict]:
    """Lê um ou vários arquivos .kmz/.kml e extrai todos os polígonos válidos com área em hectares."""
    if not arquivos_enviados:
        return []
    if not isinstance(arquivos_enviados, (list, tuple)):
        arquivos_enviados = [arquivos_enviados]

    brutos = []
    for arq in arquivos_enviados:
        nome_arq = getattr(arq, "name", str(arq))
        if hasattr(arq, "seek"):
            arq.seek(0)
        raw_bytes = arq.read() if hasattr(arq, "read") else open(arq, "rb").read()

        kml_datas = []
        if nome_arq.lower().endswith(".kmz"):
            with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
                for member in zf.namelist():
                    if member.lower().endswith(".kml"):
                        kml_datas.append(zf.read(member))
        else:
            kml_datas.append(raw_bytes)

        for kml_bytes in kml_datas:
            root = ET.fromstring(kml_bytes)
            for elem in root.iter():
                if not elem.tag.endswith("Placemark"):
                    continue
                nome_pm = ""
                visivel = True
                coords_listas = []
                for sub in elem.iter():
                    if sub.tag.endswith("name") and sub.text and not nome_pm:
                        nome_pm = sub.text.strip()
                    elif sub.tag.endswith("visibility") and sub.text is not None:
                        visivel = sub.text.strip() != "0"
                    elif sub.tag.endswith("coordinates") and sub.text:
                        pts = _parse_coords_kml(sub.text)
                        if len(pts) >= 3:
                            coords_listas.append(pts)

                if not visivel and not incluir_ocultos:
                    continue
                if not coords_listas:
                    continue

                nome_final = nome_pm or nome_arq.rsplit(".", 1)[0]
                for idx_p, pts in enumerate(coords_listas):
                    poly = Polygon(pts)
                    if not poly.is_valid:
                        poly = poly.buffer(0)
                    if poly.is_empty or poly.area <= 0:
                        continue
                    rotulo = nome_final if len(coords_listas) == 1 else f"{nome_final} ({idx_p + 1})"
                    brutos.append({
                        "nome": rotulo,
                        "arquivo": nome_arq,
                        "papel": _classificar_papel(rotulo, nome_arq),
                        "poly_wgs84": poly,
                    })

    if not brutos:
        return []

    uniao_geral = unary_union([item["poly_wgs84"] for item in brutos])
    centroide = uniao_geral.centroid
    lon0, lat0 = centroide.x, centroide.y
    m_por_grau_lon = 111_320.0 * math.cos(math.radians(lat0))
    m_por_grau_lat = 110_574.0

    def to_metros(lon, lat, z=None):
        return ((lon - lon0) * m_por_grau_lon, (lat - lat0) * m_por_grau_lat)

    def to_wgs84(x, y, z=None):
        return (lon0 + (x / m_por_grau_lon), lat0 + (y / m_por_grau_lat))

    resultado = []
    for item in brutos:
        poly_m = transform(to_metros, item["poly_wgs84"])
        area_ha = poly_m.area / 10_000.0
        resultado.append({
            **item,
            "poly_m": poly_m,
            "area_ha": round(area_ha, 2),
            "lon0": lon0,
            "lat0": lat0,
            "to_metros": to_metros,
            "to_wgs84": to_wgs84,
        })

    return resultado
# endregion


# region Relevo Automático via Satélite (Suavizado para Evitar Degraus de Pixel)
def _http_get_json(url: str, timeout: float = 12.0) -> dict:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "SimuladorFazendaVenancio/1.0 (Streamlit Agronomia)"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _consultar_open_meteo(lats_flat: np.ndarray, lons_flat: np.ndarray) -> np.ndarray:
    """Consulta elevação em lotes de até 95 pontos na API aberta Open-Meteo (Copernicus DEM)."""
    elevacoes = []
    lote = 95
    for i in range(0, len(lats_flat), lote):
        lat_str = ",".join(f"{v:.6f}" for v in lats_flat[i : i + lote])
        lon_str = ",".join(f"{v:.6f}" for v in lons_flat[i : i + lote])
        url = f"https://api.open-meteo.com/v1/elevation?latitude={lat_str}&longitude={lon_str}"
        payload = _http_get_json(url, timeout=12.0)
        vals = payload.get("elevation")
        if not vals or len(vals) != len(lats_flat[i : i + lote]):
            raise ValueError("Resposta incompleta da API Open-Meteo.")
        elevacoes.extend(vals)
    arr = np.array([np.nan if v is None else float(v) for v in elevacoes], dtype=np.float64)
    if not np.any(np.isfinite(arr)):
        raise ValueError("Nenhum valor válido de altitude retornado pela Open-Meteo.")
    return arr


def _consultar_opentopodata_srtm(lats_flat: np.ndarray, lons_flat: np.ndarray) -> np.ndarray:
    """Fallback em chamada única (até 100 pontos) na API OpenTopoData SRTM 30m."""
    locs = "|".join(f"{la:.6f},{lo:.6f}" for la, lo in zip(lats_flat, lons_flat))
    url = "https://api.opentopodata.org/v1/srtm30m?locations=" + urllib.parse.quote(locs, safe="|,.-")
    payload = _http_get_json(url, timeout=14.0)
    results = payload.get("results") or []
    if len(results) != len(lats_flat):
        raise ValueError("Resposta incompleta da API OpenTopoData.")
    arr = np.array(
        [np.nan if r.get("elevation") is None else float(r["elevation"]) for r in results],
        dtype=np.float64,
    )
    if not np.any(np.isfinite(arr)):
        raise ValueError("Nenhum valor válido de altitude retornado pela OpenTopoData.")
    return arr


def _interpolar_grade_bilinear(z_bruto: np.ndarray, n_saida_y: int, n_saida_x: int) -> np.ndarray:
    """Densifica a grade de elevação via interpolação bilinear em NumPy puro."""
    ny, nx = z_bruto.shape
    z_clean = z_bruto.copy()
    if np.isnan(z_clean).any():
        z_clean[np.isnan(z_clean)] = float(np.nanmedian(z_clean))

    ys = np.linspace(0.0, ny - 1.0, n_saida_y)
    xs = np.linspace(0.0, nx - 1.0, n_saida_x)
    y0 = np.floor(ys).astype(int)
    x0 = np.floor(xs).astype(int)
    y1 = np.minimum(y0 + 1, ny - 1)
    x1 = np.minimum(x0 + 1, nx - 1)

    wy = (ys - y0)[:, None]
    wx = (xs - x0)[None, :]

    top = z_clean[y0[:, None], x0[None, :]] * (1.0 - wx) + z_clean[y0[:, None], x1[None, :]] * wx
    bot = z_clean[y1[:, None], x0[None, :]] * (1.0 - wx) + z_clean[y1[:, None], x1[None, :]] * wx
    return top * (1.0 - wy) + bot * wy


def _suavizar_gaussiano(arr: np.ndarray, sigma: float = 3.2) -> np.ndarray:
    """Aplica filtro gaussiano separável em NumPy puro para eliminar degraus quadrados do satélite."""
    raio = max(2, int(round(3.0 * sigma)))
    k_x = np.arange(-raio, raio + 1, dtype=np.float64)
    kernel = np.exp(-0.5 * (k_x / sigma) ** 2)
    kernel /= np.sum(kernel)

    # Convolução nas linhas
    pad_x = np.pad(arr, ((0, 0), (raio, raio)), mode="edge")
    temp = np.apply_along_axis(lambda v: np.convolve(v, kernel, mode="valid"), axis=1, arr=pad_x)
    # Convolução nas colunas
    pad_y = np.pad(temp, ((raio, raio), (0, 0)), mode="edge")
    suave = np.apply_along_axis(lambda v: np.convolve(v, kernel, mode="valid"), axis=0, arr=pad_y)
    return suave


def buscar_relevo_automatico(
    bbox_wgs84: tuple[float, float, float, float],
    lon0: float,
    lat0: float,
    grade_n: int = 14,
) -> dict:
    """
    Obtém automaticamente a altitude (MDE) sobre a fazenda usando apenas as coordenadas do KMZ
    e aplica suavização gaussiana para eliminar degraus artificiais de pixels de satélite (30–90 m).
    """
    min_lon, min_lat, max_lon, max_lat = bbox_wgs84
    pad_lon = max(0.0012, (max_lon - min_lon) * 0.15)
    pad_lat = max(0.0012, (max_lat - min_lat) * 0.15)

    lon_min_p, lon_max_p = min_lon - pad_lon, max_lon + pad_lon
    lat_min_p, lat_max_p = min_lat - pad_lat, max_lat + pad_lat

    # Preferência por SRTM 30m (mais detalhado que GLO-90 para fazendas), com Open-Meteo como fallback rápido
    fonte = "OpenTopoData (SRTM 30m)"
    try:
        n_srtm = 10  # 10x10 = 100 pontos em 1 única requisição leve
        lons_1d = np.linspace(lon_min_p, lon_max_p, n_srtm)
        lats_1d = np.linspace(lat_max_p, lat_min_p, n_srtm)
        lon_g, lat_g = np.meshgrid(lons_1d, lats_1d)
        elev_flat = _consultar_opentopodata_srtm(lat_g.ravel(), lon_g.ravel())
        z_bruto = elev_flat.reshape(n_srtm, n_srtm)
        n_amostras = n_srtm * n_srtm
    except Exception:
        lons_1d = np.linspace(lon_min_p, lon_max_p, grade_n)
        lats_1d = np.linspace(lat_max_p, lat_min_p, grade_n)
        lon_g, lat_g = np.meshgrid(lons_1d, lats_1d)
        elev_flat = _consultar_open_meteo(lat_g.ravel(), lon_g.ravel())
        z_bruto = elev_flat.reshape(grade_n, grade_n)
        fonte = "Open-Meteo (Copernicus DEM)"
        n_amostras = grade_n * grade_n

    # Densifica e suaviza (remove quinas quadradas e platôs artificiais de satélite)
    n_fino = 80
    dem_lin = _interpolar_grade_bilinear(z_bruto, n_fino, n_fino)
    dem = _suavizar_gaussiano(dem_lin, sigma=3.8)

    lons_f = np.linspace(lon_min_p, lon_max_p, n_fino)
    lats_f = np.linspace(lat_max_p, lat_min_p, n_fino)
    lons, lats = np.meshgrid(lons_f, lats_f)

    m_por_grau_lon = 111_320.0 * math.cos(math.radians(lat0))
    m_por_grau_lat = 110_574.0
    x_m = (lons - lon0) * m_por_grau_lon
    y_m = (lats - lat0) * m_por_grau_lat

    dx_m = abs(float(x_m[0, 1] - x_m[0, 0]))
    dy_m = abs(float(y_m[0, 0] - y_m[1, 0]))
    espacamento_amostra_m = round(
        0.5 * ((lon_max_p - lon_min_p) * m_por_grau_lon + (lat_max_p - lat_min_p) * m_por_grau_lat)
        / max(1, z_bruto.shape[0] - 1),
        1,
    )

    dz_drow, dz_dcol = np.gradient(dem, dy_m, dx_m)
    dz_dx = dz_dcol
    dz_dy = -dz_drow
    grad_mag = np.hypot(dz_dx, dz_dy)
    decliv_pct = grad_mag * 100.0
    fator_3d = np.sqrt(1.0 + grad_mag**2)

    return {
        "fonte": fonte,
        "n_amostras": n_amostras,
        "espacamento_amostra_m": espacamento_amostra_m,
        "resolucao_m": round(0.5 * (dx_m + dy_m), 1),
        "elev_min_geral": round(float(np.nanmin(dem)), 1),
        "elev_max_geral": round(float(np.nanmax(dem)), 1),
        "x_m": x_m,
        "y_m": y_m,
        "lons": lons,
        "lats": lats,
        "dem": dem,
        "decliv_pct": decliv_pct,
        "fator_3d": fator_3d,
        "dz_dx": dz_dx,
        "dz_dy": dz_dy,
        "dx_m": dx_m,
        "dy_m": dy_m,
    }


def analisar_relevo_talhao(talhao_m, dados_relevo: dict | None, req_relevo_cultura: str = "") -> dict | None:
    """Cruza os pontos do relevo dentro de `talhao_m`, calcula declividade, face solar, área 3D e ângulo ideal em nível."""
    if dados_relevo is None or talhao_m.is_empty:
        return None

    x_m = dados_relevo["x_m"]
    y_m = dados_relevo["y_m"]
    minx, miny, maxx, maxy = talhao_m.bounds

    mask_bb = (x_m >= minx) & (x_m <= maxx) & (y_m >= miny) & (y_m <= maxy)
    if not np.any(mask_bb):
        return None

    dentro = np.zeros(x_m.shape, dtype=bool)
    dentro[mask_bb] = contains_xy(talhao_m, x_m[mask_bb], y_m[mask_bb])

    decl = dados_relevo["decliv_pct"][dentro]
    valido = np.isfinite(decl)
    if not np.any(valido):
        cx, cy = talhao_m.centroid.x, talhao_m.centroid.y
        dist2 = (x_m - cx) ** 2 + (y_m - cy) ** 2
        r_min, c_min = np.unravel_index(int(np.argmin(dist2)), dist2.shape)
        dentro[r_min, c_min] = True
        decl = dados_relevo["decliv_pct"][dentro]
        valido = np.isfinite(decl)
        if not np.any(valido):
            return None

    decl_v = decl[valido]
    f3d_v = dados_relevo["fator_3d"][dentro][valido]

    area_2d_ha = talhao_m.area / 10_000.0
    fator_3d_medio = float(np.mean(f3d_v))
    area_3d_ha = area_2d_ha * fator_3d_medio

    pct_suave = float(np.mean(decl_v <= 20.0) * 100.0)
    pct_decl = float(np.mean((decl_v > 20.0) & (decl_v <= 45.0)) * 100.0)
    pct_forte = float(np.mean((decl_v > 45.0) & (decl_v <= 100.0)) * 100.0)
    pct_app = float(np.mean(decl_v > 100.0) * 100.0)

    decl_media = float(np.mean(decl_v))
    decl_max = float(np.max(decl_v))

    dem_v = dados_relevo["dem"][dentro][valido]
    elev_min = round(float(np.nanmin(dem_v)), 1) if np.any(np.isfinite(dem_v)) else None
    elev_max = round(float(np.nanmax(dem_v)), 1) if np.any(np.isfinite(dem_v)) else None

    # Vetor médio de subida (dz_dx, dz_dy) → vetor de curva de nível é perpendicular (-dz_dy, dz_dx)
    gx = float(np.nanmean(dados_relevo["dz_dx"][dentro][valido]))
    gy = float(np.nanmean(dados_relevo["dz_dy"][dentro][valido]))
    angulo_nivel_ideal = 0.0
    if math.hypot(gx, gy) >= 0.01:
        angulo_nivel_ideal = round((math.degrees(math.atan2(gx, -gy))) % 180.0, 1)

    sx_mean, sy_mean = -gx, -gy
    if math.hypot(sx_mean, sy_mean) < 0.02:
        face_txt = "Plano / Topo"
    else:
        az = (math.degrees(math.atan2(sx_mean, sy_mean)) + 360.0) % 360.0
        if az < 45 or az >= 315:
            face_txt = "Norte (mais sol)"
        elif az < 135:
            face_txt = "Leste (sol manhã)"
        elif az < 225:
            face_txt = "Sul (mais sombra/umidade)"
        else:
            face_txt = "Oeste (sol tarde)"

    alertas = []
    if pct_app >= 2.0:
        alertas.append(f"{_fmt_pt(pct_app, 1)}% do talhão excede 45° (>100% — APP de encosta)")
    if ("Suave" in req_relevo_cultura) and ("Declivoso" not in req_relevo_cultura) and (pct_suave < 75.0):
        alertas.append(
            f"Cultura exige relevo suave (0–20%), mas {_fmt_pt(100.0 - pct_suave, 0)}% do talhão tem declive >20%"
        )

    return {
        "n_pixels": int(np.sum(valido)),
        "decl_media": round(decl_media, 1),
        "decl_max": round(decl_max, 1),
        "pct_suave": round(pct_suave, 1),
        "pct_decl": round(pct_decl, 1),
        "pct_forte": round(pct_forte, 1),
        "pct_app": round(pct_app, 1),
        "area_suave_ha": round(area_2d_ha * (pct_suave / 100.0), 2),
        "area_declivosa_ha": round(area_2d_ha * ((100.0 - pct_suave) / 100.0), 2),
        "fator_3d": round(fator_3d_medio, 4),
        "area_3d_ha": round(area_3d_ha, 2),
        "elev_min": elev_min,
        "elev_max": elev_max,
        "face": face_txt,
        "angulo_nivel_ideal": angulo_nivel_ideal,
        "status_alerta": " | ".join(alertas) if alertas else "Adequado ao relevo",
    }
# endregion


# region Extração de Curvas de Nível Suaves (ContourPy + Fallback NumPy Puro)
def _marching_squares_nivel(x_grid: np.ndarray, y_grid: np.ndarray, z: np.ndarray, nivel: float) -> list[LineString]:
    """Extrai curvas de nível vetorizadas em NumPy puro (sem depender de C++/GDAL)."""
    z00 = z[:-1, :-1]
    z10 = z[:-1, 1:]
    z11 = z[1:, 1:]
    z01 = z[1:, :-1]

    valido = np.isfinite(z00) & np.isfinite(z10) & np.isfinite(z11) & np.isfinite(z01)
    b0 = (z00 >= nivel).astype(np.uint8)
    b1 = (z10 >= nivel).astype(np.uint8)
    b2 = (z11 >= nivel).astype(np.uint8)
    b3 = (z01 >= nivel).astype(np.uint8)
    caso = (b0 | (b1 << 1) | (b2 << 2) | (b3 << 3))
    ativo = valido & (caso > 0) & (caso < 15)
    if not np.any(ativo):
        return []

    rs, cs = np.where(ativo)

    def interp(xa, ya, za, xb, yb, zb):
        denom = zb - za
        t = np.where(np.abs(denom) > 1e-12, (nivel - za) / denom, 0.5)
        t = np.clip(t, 0.0, 1.0)
        return xa + t * (xb - xa), ya + t * (yb - ya)

    x00, y00 = x_grid[rs, cs], y_grid[rs, cs]
    x10, y10 = x_grid[rs, cs + 1], y_grid[rs, cs + 1]
    x11, y11 = x_grid[rs + 1, cs + 1], y_grid[rs + 1, cs + 1]
    x01, y01 = x_grid[rs + 1, cs], y_grid[rs + 1, cs]

    zv00, zv10, zv11, zv01 = z00[rs, cs], z10[rs, cs], z11[rs, cs], z01[rs, cs]
    e0 = interp(x00, y00, zv00, x10, y10, zv10)
    e1 = interp(x10, y10, zv10, x11, y11, zv11)
    e2 = interp(x01, y01, zv01, x11, y11, zv11)
    e3 = interp(x00, y00, zv00, x01, y01, zv01)
    arestas = [e0, e1, e2, e3]

    tabela = {
        1: [(3, 0)], 2: [(0, 1)], 3: [(3, 1)], 4: [(1, 2)],
        5: [(3, 2), (0, 1)], 6: [(0, 2)], 7: [(3, 2)], 8: [(2, 3)],
        9: [(0, 2)], 10: [(0, 3), (1, 2)], 11: [(1, 2)], 12: [(1, 3)],
        13: [(0, 1)], 14: [(3, 0)],
    }

    casos_v = caso[rs, cs]
    segs = []
    for idx_cell in range(len(rs)):
        for a_i, b_i in tabela[int(casos_v[idx_cell])]:
            p1 = (float(arestas[a_i][0][idx_cell]), float(arestas[a_i][1][idx_cell]))
            p2 = (float(arestas[b_i][0][idx_cell]), float(arestas[b_i][1][idx_cell]))
            if p1 != p2:
                segs.append(LineString([p1, p2]))

    if not segs:
        return []
    merged = linemerge(segs)
    if isinstance(merged, LineString):
        return [merged]
    if isinstance(merged, MultiLineString):
        return list(merged.geoms)
    return segs


def extrair_curvas_nivel(dados_relevo: dict, niveis: list[float], mascara_poly_m=None) -> list[tuple[float, list[LineString]]]:
    """Extrai curvas de nível suaves em metros locais, recortadas opcionalmente por `mascara_poly_m`."""
    if dados_relevo is None or dados_relevo.get("dem") is None or not niveis:
        return []

    x_m = dados_relevo["x_m"]
    y_m = dados_relevo["y_m"]
    z = dados_relevo["dem"]

    cg = contourpy.contour_generator(x=x_m, y=y_m, z=z) if _TEM_CONTOURPY else None
    saida = []

    for nv in niveis:
        linhas_raw = []
        if cg is not None:
            for arr_pts in cg.lines(float(nv)):
                if len(arr_pts) >= 2:
                    linhas_raw.append(LineString(arr_pts))
        else:
            linhas_raw = _marching_squares_nivel(x_m, y_m, z, float(nv))

        if not linhas_raw:
            continue

        if mascara_poly_m is not None and not mascara_poly_m.is_empty:
            recortadas = []
            for ln in linhas_raw:
                inter = ln.intersection(mascara_poly_m)
                if inter.is_empty:
                    continue
                if isinstance(inter, LineString) and inter.length > 3.0:
                    recortadas.append(inter)
                elif isinstance(inter, MultiLineString):
                    recortadas.extend([g for g in inter.geoms if g.length > 3.0])
            if recortadas:
                saida.append((float(nv), recortadas))
        else:
            saida.append((float(nv), linhas_raw))

    return saida
# endregion


# region Fatiamento Espacial (Etapa 1 vs. Etapa 2) e Linhas de Plantio Limpas
def fatiar_poligono_por_area(poly_m, area_alvo_m2: float, angulo_graus: float = 0.0):
    """Recorta exatamente `area_alvo_m2` de `poly_m` ao longo da orientação escolhida usando busca binária."""
    if area_alvo_m2 <= 0 or poly_m.is_empty:
        return Polygon(), poly_m
    if area_alvo_m2 >= poly_m.area * 0.999:
        return poly_m, Polygon()

    centro = poly_m.centroid
    rot = affinity.rotate(poly_m, -angulo_graus, origin=centro)
    minx, miny, maxx, maxy = rot.bounds
    esq, dir_ = minx, maxx
    melhor_x = minx

    for _ in range(30):
        meio = 0.5 * (esq + dir_)
        rec = rot.intersection(box(minx - 10, miny - 10, meio, maxy + 10))
        if rec.area < area_alvo_m2:
            esq = meio
        else:
            dir_ = meio
        melhor_x = 0.5 * (esq + dir_)

    et1_rot = rot.intersection(box(minx - 10, miny - 10, melhor_x, maxy + 10))
    et2_rot = rot.difference(box(minx - 10, miny - 10, melhor_x, maxy + 10))

    et1_m = affinity.rotate(et1_rot, angulo_graus, origin=centro)
    et2_m = affinity.rotate(et2_rot, angulo_graus, origin=centro)
    return et1_m, et2_m


def gerar_linhas_plantio(
    talhao_m,
    esp_linha: float,
    esp_planta: float,
    angulo_graus: float = 0.0,
    bordadura_m: float = 4.0,
    fator_3d: float = 1.0,
    max_linhas_tela: int = 24,
) -> tuple[list[LineString], int, float, int]:
    """
    Calcula o número exato de mudas no espaçamento real (`esp_linha` × `esp_planta` × `fator_3d` + 5% replantio),
    mas desenha no máximo `max_linhas_tela` linhas-guia espaçadas de forma limpa para não poluir o satélite.
    """
    if talhao_m.is_empty or talhao_m.area <= 0 or esp_linha <= 0 or esp_planta <= 0:
        return [], 0, 0.0, 1

    area_util = talhao_m.buffer(-bordadura_m)
    if area_util.is_empty or area_util.area <= 0:
        area_util = talhao_m.buffer(-1.0)
    if area_util.is_empty:
        return [], 0, 0.0, 1

    centro = area_util.centroid
    rot = affinity.rotate(area_util, -angulo_graus, origin=centro)
    minx, miny, maxx, maxy = rot.bounds

    largura_y = maxy - miny
    n_linhas_reais = largura_y / esp_linha if esp_linha > 0 else 0
    fator_visual = max(1, math.ceil(n_linhas_reais / max_linhas_tela))
    passo_visual = esp_linha * fator_visual

    segmentos_rot = []
    comprimento_real_m = 0.0
    y = miny + (passo_visual * 0.5)
    while y <= maxy:
        corte = LineString([(minx - 5, y), (maxx + 5, y)]).intersection(rot)
        if not corte.is_empty:
            comprimento_real_m += corte.length * fator_visual
            if isinstance(corte, LineString):
                segmentos_rot.append(corte)
            elif isinstance(corte, MultiLineString):
                segmentos_rot.extend(list(corte.geoms))
        y += passo_visual

    # Cálculo exato de mudas usando área útil 3D como referência estável
    mudas_por_area = ((area_util.area * fator_3d) / (esp_linha * esp_planta)) * 1.05
    mudas_por_linha = (comprimento_real_m / esp_planta) * fator_3d * 1.05
    qtd_mudas = int(math.ceil(0.5 * (mudas_por_area + mudas_por_linha))) if comprimento_real_m > 0 else int(math.ceil(mudas_por_area))

    linhas_m = [affinity.rotate(seg, angulo_graus, origin=centro) for seg in segmentos_rot]
    return linhas_m, qtd_mudas, round(comprimento_real_m, 1), fator_visual


def _extrair_aneis_wgs84(geom_m, to_wgs84):
    """Extrai listas de (lons, lats) de Polygon ou MultiPolygon projetados em metros."""
    if geom_m.is_empty:
        return []
    geom_wgs = transform(to_wgs84, geom_m)
    polys = [geom_wgs] if isinstance(geom_wgs, Polygon) else (list(geom_wgs.geoms) if isinstance(geom_wgs, MultiPolygon) else [])
    aneis = []
    for p in polys:
        if p.is_empty:
            continue
        xs, ys = p.exterior.xy
        aneis.append((list(xs), list(ys)))
    return aneis
# endregion


# region Montagem do Croqui Limpo (Modos de Visualização Separados) + Exportação KMZ
def processar_croqui_fazenda(
    poligonos: list[dict],
    alocacoes_talhoes: dict[str, dict],
    cap_fin_ano0: float,
    limitar_etapa1: bool,
    angulo_linhas: float = 25.0,
    dados_relevo: dict | None = None,
    modo_mapa: str = "Croqui de Plantio (Etapa 1 vs. Etapa 2)",
    mostrar_linhas_plantio: bool = True,
    alinhar_linhas_relevo: bool = True,
    equidistancia_mestra: float = 10.0,
) -> dict:
    """
    Gera um mapa limpo e legível em 3 modos independentes para evitar poluição visual:
    1) Croqui de Plantio (Etapa 1 vs. Etapa 2)
    2) Relevo & Curvas de Nível (Suavizadas)
    3) Declividade (Suave 0–20% vs. Declivoso >20%)
    """
    if not poligonos:
        return {
            "resumo_df": pd.DataFrame(),
            "fig": go.Figure(),
            "kmz_bytes": b"",
            "area_remanescente_ha": 0.0,
            "area_suave_mde_ha": 0.0,
            "area_declivosa_mde_ha": 0.0,
            "alertas_talhoes": [],
        }

    to_wgs84 = poligonos[0]["to_wgs84"]
    lon0, lat0 = poligonos[0]["lon0"], poligonos[0]["lat0"]

    perimetros = [p for p in poligonos if p["papel"] == "Perímetro Total"]
    infras = [p for p in poligonos if p["papel"] == "Infraestrutura / Terreiro"]
    apps = [p for p in poligonos if p["papel"] == "APP / Reserva"]
    talhoes = [p for p in poligonos if p["papel"] == "Talhão Produtivo"]

    area_remanescente_ha = 0.0
    perim_m = unary_union([p["poly_m"] for p in perimetros]) if perimetros else unary_union([p["poly_m"] for p in poligonos])
    if perimetros:
        ocupados = [p["poly_m"] for p in (talhoes + infras + apps)]
        geom_remanescente_m = perim_m.difference(unary_union(ocupados)) if ocupados else perim_m
        area_remanescente_ha = round(max(0.0, geom_remanescente_m.area / 10_000.0), 2)

    orcamento_restante = float(cap_fin_ano0)
    # Paleta bem distinta para Etapa 1 (verde, azul-turquesa, roxo) vs. Etapa 2 (cinza claro neutro)
    cores_etapa1 = ["#00C853", "#00B0FF", "#AB47BC", "#26A69A", "#FFAB00", "#EC407A"]

    fig = go.Figure()
    resumo_linhas = []
    itens_kml = []
    alertas_talhoes = []
    area_suave_mde_tot = 0.0
    area_decl_mde_tot = 0.0

    eh_modo_croqui = modo_mapa.startswith("Croqui")
    eh_modo_curvas = modo_mapa.startswith("Relevo")
    eh_modo_declive = modo_mapa.startswith("Declividade")

    # 1. Perímetro Total da Fazenda (sempre visível como moldura fina amarela)
    for idx_p, p in enumerate(perimetros):
        for lons, lats in _extrair_aneis_wgs84(p["poly_m"], to_wgs84):
            fig.add_trace(
                _TraceMapa(
                    lon=lons,
                    lat=lats,
                    mode="lines",
                    line=dict(color="#FDD835", width=2.8),
                    name=f"Perímetro ({_fmt_pt(p['area_ha'])} ha)",
                    showlegend=(idx_p == 0),
                    hovertemplate=f"<b>{p['nome']}</b><br>Área Total: {_fmt_pt(p['area_ha'])} ha<extra></extra>",
                )
            )
        itens_kml.append({"nome": p["nome"], "tipo": "perimetro", "geom_m": p["poly_m"], "desc": f"Área Total: {_fmt_pt(p['area_ha'])} ha"})

    # 2. Infraestrutura / Terreiro (visível no Croqui)
    for idx_i, inf in enumerate(infras):
        if eh_modo_croqui:
            for lons, lats in _extrair_aneis_wgs84(inf["poly_m"], to_wgs84):
                fig.add_trace(
                    _TraceMapa(
                        lon=lons,
                        lat=lats,
                        mode="lines",
                        fill="toself",
                        fillcolor="rgba(255, 152, 0, 0.48)",
                        line=dict(color="#FF9800", width=2.2),
                        name=f"Terreiro & Secagem ({_fmt_pt(inf['area_ha'])} ha)",
                        showlegend=(idx_i == 0),
                        hovertemplate=f"<b>{inf['nome']}</b><br>Infraestrutura: {_fmt_pt(inf['area_ha'])} ha<extra></extra>",
                    )
                )
        linha_inf = {
            "Zona / Polígono": inf["nome"],
            "Classificação": "Infraestrutura",
            "Cultura Alocada": "Terreiro & Secagem",
            "Área 2D (ha)": inf["area_ha"],
            "Etapa 1 Ano 0 (ha)": inf["area_ha"],
            "Etapa 2 Expansão (ha)": 0.0,
            "Mudas / Plantas Est.": "-",
            "Investimento Etapa 1 (R$)": 0.0,
        }
        if dados_relevo is not None:
            info_rel_inf = analisar_relevo_talhao(inf["poly_m"], dados_relevo)
            linha_inf["Área Real 3D (ha)"] = info_rel_inf["area_3d_ha"] if info_rel_inf else inf["area_ha"]
            linha_inf["Decliv. Média (%)"] = info_rel_inf["decl_media"] if info_rel_inf else 0.0
            linha_inf["Suave 0–20% (%)"] = info_rel_inf["pct_suave"] if info_rel_inf else 100.0
            linha_inf["Face Solar"] = info_rel_inf["face"] if info_rel_inf else "-"
            linha_inf["Aptidão Relevo"] = "Infraestrutura"
        resumo_linhas.append(linha_inf)
        itens_kml.append({"nome": inf["nome"], "tipo": "infra", "geom_m": inf["poly_m"], "desc": f"Infraestrutura ({_fmt_pt(inf['area_ha'])} ha)"})

    # 3. Talhões Produtivos (calcula dados sempre; desenha conforme o modo escolhido)
    legenda_et2_mostrada = False
    for idx_t, tal in enumerate(talhoes):
        cor = cores_etapa1[idx_t % len(cores_etapa1)]
        cfg_t = alocacoes_talhoes.get(tal["nome"], {})
        nome_exib = str(cfg_t.get("nome_exibicao") or tal["nome"]).strip()
        cultura_nome = cfg_t.get("cultura", "(Não plantado)")
        inv_ha = float(cfg_t.get("inv_ha", 0.0))
        esp_linha = float(cfg_t.get("esp_linha", 3.0))
        esp_planta = float(cfg_t.get("esp_planta", 2.0))
        unidade_mudas = cfg_t.get("unidade", "mudas")
        sombra_cfg = cfg_t.get("sombra")
        req_relevo = str(cfg_t.get("relevo", ""))

        info_rel = analisar_relevo_talhao(tal["poly_m"], dados_relevo, req_relevo)
        if info_rel is not None:
            area_suave_mde_tot += info_rel["area_suave_ha"]
            area_decl_mde_tot += info_rel["area_declivosa_ha"]
            if cultura_nome != "(Não plantado)" and info_rel["status_alerta"] != "Adequado ao relevo":
                alertas_talhoes.append(f"**{nome_exib} ({cultura_nome}):** {info_rel['status_alerta']}.")

        fator_3d_tal = info_rel["fator_3d"] if info_rel else 1.0
        angulo_linhas_tal = (
            info_rel["angulo_nivel_ideal"]
            if (alinhar_linhas_relevo and info_rel is not None)
            else angulo_linhas
        )

        hover_rel = ""
        if info_rel:
            hover_rel = (
                f"<br>Decliv. Média: {_fmt_pt(info_rel['decl_media'], 1)}% | Suave (0–20%): {_fmt_pt(info_rel['pct_suave'], 0)}%"
                f"<br>Área Real 3D: {_fmt_pt(info_rel['area_3d_ha'])} ha | Face: {info_rel['face']}"
            )

        # Nos modos Relevo ou Declividade, desenha apenas o contorno limpo do talhão (sem preenchimento pesado)
        if eh_modo_curvas or eh_modo_declive:
            for idx_o, (lons, lats) in enumerate(_extrair_aneis_wgs84(tal["poly_m"], to_wgs84)):
                fig.add_trace(
                    _TraceMapa(
                        lon=lons,
                        lat=lats,
                        mode="lines",
                        line=dict(color="#FFFFFF", width=2.2),
                        name=f"{nome_exib} ({_fmt_pt(tal['area_ha'])} ha)",
                        showlegend=(idx_o == 0),
                        hovertemplate=f"<b>{nome_exib}</b> ({cultura_nome})<br>Área: {_fmt_pt(tal['area_ha'])} ha{hover_rel}<extra></extra>",
                    )
                )

        if cultura_nome == "(Não plantado)":
            if eh_modo_croqui:
                for idx_l, (lons, lats) in enumerate(_extrair_aneis_wgs84(tal["poly_m"], to_wgs84)):
                    fig.add_trace(
                        _TraceMapa(
                            lon=lons,
                            lat=lats,
                            mode="lines",
                            fill="toself",
                            fillcolor="rgba(148, 163, 184, 0.22)",
                            line=dict(color="#CBD5E1", width=1.8),
                            name=f"{nome_exib} — Sem plantio ({_fmt_pt(tal['area_ha'])} ha)",
                            showlegend=(idx_l == 0),
                            hovertemplate=f"<b>{nome_exib}</b><br>Sem cultura selecionada ({_fmt_pt(tal['area_ha'])} ha){hover_rel}<extra></extra>",
                        )
                    )
            linha_t = {
                "Zona / Polígono": nome_exib,
                "Classificação": "Talhão Produtivo",
                "Cultura Alocada": "Não selecionada",
                "Área 2D (ha)": tal["area_ha"],
                "Etapa 1 Ano 0 (ha)": 0.0,
                "Etapa 2 Expansão (ha)": tal["area_ha"],
                "Mudas / Plantas Est.": "0",
                "Investimento Etapa 1 (R$)": 0.0,
            }
            if dados_relevo is not None:
                linha_t["Área Real 3D (ha)"] = info_rel["area_3d_ha"] if info_rel else tal["area_ha"]
                linha_t["Decliv. Média (%)"] = info_rel["decl_media"] if info_rel else 0.0
                linha_t["Suave 0–20% (%)"] = info_rel["pct_suave"] if info_rel else 0.0
                linha_t["Face Solar"] = info_rel["face"] if info_rel else "-"
                linha_t["Aptidão Relevo"] = info_rel["status_alerta"] if info_rel else "-"
            resumo_linhas.append(linha_t)
            continue

        if limitar_etapa1 and inv_ha > 0:
            ha_viavel = min(tal["area_ha"], math.floor((orcamento_restante / inv_ha) * 100) / 100.0)
            ha_viavel = max(0.0, ha_viavel)
            orcamento_restante = max(0.0, orcamento_restante - (ha_viavel * inv_ha))
        else:
            ha_viavel = tal["area_ha"]

        ha_expansao = max(0.0, round(tal["area_ha"] - ha_viavel, 2))
        et1_m, et2_m = fatiar_poligono_por_area(tal["poly_m"], ha_viavel * 10_000.0, angulo_linhas)

        # Gera linhas-guia limpas (máximo 20 linhas por talhão na tela para não formar bloco branco)
        linhas_m, qtd_mudas, _, fator_vis = gerar_linhas_plantio(
            et1_m, esp_linha, esp_planta, angulo_linhas_tal, fator_3d=fator_3d_tal, max_linhas_tela=20
        )

        if eh_modo_croqui:
            # Etapa 1: cor vibrante bem visível
            if not et1_m.is_empty and ha_viavel > 0.02:
                for idx_a, (lons, lats) in enumerate(_extrair_aneis_wgs84(et1_m, to_wgs84)):
                    fig.add_trace(
                        _TraceMapa(
                            lon=lons,
                            lat=lats,
                            mode="lines",
                            fill="toself",
                            fillcolor=_hex_para_rgba(cor, 0.34),
                            line=dict(color=cor, width=2.8),
                            name=f"Etapa 1 • {nome_exib}: {cultura_nome} ({_fmt_pt(ha_viavel)} ha)",
                            showlegend=(idx_a == 0),
                            hovertemplate=(
                                f"<b>{nome_exib} — Etapa 1 (Ano 0)</b><br>Cultura: {cultura_nome}<br>"
                                f"Área Implantada: {_fmt_pt(ha_viavel)} ha{hover_rel}<extra></extra>"
                            ),
                        )
                    )

            # Etapa 2: cinza translúcido neutro (contraste imediato com Etapa 1!)
            if not et2_m.is_empty and ha_expansao > 0.02:
                for idx_b, (lons, lats) in enumerate(_extrair_aneis_wgs84(et2_m, to_wgs84)):
                    fig.add_trace(
                        _TraceMapa(
                            lon=lons,
                            lat=lats,
                            mode="lines",
                            fill="toself",
                            fillcolor="rgba(226, 232, 240, 0.16)",
                            line=dict(color="#CBD5E1", width=1.8),
                            name="Etapa 2 • Expansão Futura (Cinza)",
                            showlegend=(not legenda_et2_mostrada and idx_b == 0),
                            hovertemplate=(
                                f"<b>{nome_exib} — Etapa 2 (Expansão)</b><br>Cultura prevista: {cultura_nome}<br>"
                                f"Área Restante: {_fmt_pt(ha_expansao)} ha{hover_rel}<extra></extra>"
                            ),
                        )
                    )
                legenda_et2_mostrada = True

            # Linhas-guia limpas e sutis sobre Etapa 1
            if mostrar_linhas_plantio and linhas_m:
                all_lons, all_lats = [], []
                for seg in linhas_m:
                    seg_wgs = transform(to_wgs84, seg)
                    xs, ys = seg_wgs.xy
                    all_lons.extend(list(xs) + [None])
                    all_lats.extend(list(ys) + [None])

                fig.add_trace(
                    _TraceMapa(
                        lon=all_lons,
                        lat=all_lats,
                        mode="lines",
                        line=dict(color="rgba(255, 255, 255, 0.65)", width=1.1),
                        name=f"Direção Plantio ({nome_exib})",
                        showlegend=False,
                        hoverinfo="skip",
                    )
                )

        txt_mudas = f"{qtd_mudas:,}".replace(",", ".") + f" {unidade_mudas}"
        if sombra_cfg:
            _, qtd_sombra, _, _ = gerar_linhas_plantio(
                et1_m, sombra_cfg["esp_linha"], sombra_cfg["esp_planta"], angulo_linhas_tal, fator_3d=fator_3d_tal
            )
            txt_mudas += " + " + f"{qtd_sombra:,}".replace(",", ".") + f" {sombra_cfg['unidade']}"

        linha_t = {
            "Zona / Polígono": nome_exib,
            "Classificação": "Talhão Produtivo",
            "Cultura Alocada": cultura_nome,
            "Área 2D (ha)": tal["area_ha"],
            "Etapa 1 Ano 0 (ha)": round(ha_viavel, 2),
            "Etapa 2 Expansão (ha)": round(ha_expansao, 2),
            "Mudas / Plantas Est.": txt_mudas,
            "Investimento Etapa 1 (R$)": round(ha_viavel * inv_ha, 2),
        }
        if dados_relevo is not None:
            linha_t["Área Real 3D (ha)"] = info_rel["area_3d_ha"] if info_rel else tal["area_ha"]
            linha_t["Decliv. Média (%)"] = info_rel["decl_media"] if info_rel else 0.0
            linha_t["Suave 0–20% (%)"] = info_rel["pct_suave"] if info_rel else 0.0
            linha_t["Face Solar"] = info_rel["face"] if info_rel else "-"
            linha_t["Aptidão Relevo"] = info_rel["status_alerta"] if info_rel else "-"
        resumo_linhas.append(linha_t)

        if not et1_m.is_empty:
            itens_kml.append({
                "nome": f"{nome_exib} - Etapa 1 ({cultura_nome})",
                "tipo": "etapa1",
                "geom_m": et1_m,
                "desc": f"Cultura: {cultura_nome} | Área: {_fmt_pt(ha_viavel)} ha | {txt_mudas}",
            })
        if not et2_m.is_empty and ha_expansao > 0.02:
            itens_kml.append({
                "nome": f"{nome_exib} - Etapa 2 Expansão ({cultura_nome})",
                "tipo": "etapa2",
                "geom_m": et2_m,
                "desc": f"Expansão Futura: {cultura_nome} | Área: {_fmt_pt(ha_expansao)} ha",
            })
        if linhas_m:
            itens_kml.append({
                "nome": f"Linhas Guia - {nome_exib} ({cultura_nome})",
                "tipo": "linhas",
                "geom_m": MultiLineString(linhas_m),
                "desc": f"Espaçamento real {_fmt_pt(esp_linha, 1)}m x {_fmt_pt(esp_planta, 1)}m | {txt_mudas}",
            })

    # 4. Modo 2: Curvas de Nível Suavizadas (sem poluição de outros elementos)
    if dados_relevo is not None and (eh_modo_curvas or True):
        mask_p = contains_xy(perim_m, dados_relevo["x_m"], dados_relevo["y_m"])
        elevs_p = dados_relevo["dem"][mask_p]
        elevs_p = elevs_p[np.isfinite(elevs_p)]
        if len(elevs_p) >= 2:
            z0 = math.ceil(float(np.min(elevs_p)) / equidistancia_mestra) * equidistancia_mestra
            z1 = float(np.max(elevs_p))
            niveis_m = list(np.arange(z0, z1 + 0.01, equidistancia_mestra))
            curvas_m = extrair_curvas_nivel(dados_relevo, niveis_m, mascara_poly_m=perim_m)
            c_lons, c_lats = [], []
            linhas_m_kml = []
            for _, lns in curvas_m:
                for ln in lns:
                    linhas_m_kml.append(ln)
                    if eh_modo_curvas:
                        ln_wgs = transform(to_wgs84, ln)
                        xs, ys = ln_wgs.xy
                        c_lons.extend(list(xs) + [None])
                        c_lats.extend(list(ys) + [None])
            if eh_modo_curvas and c_lons:
                fig.add_trace(
                    _TraceMapa(
                        lon=c_lons,
                        lat=c_lats,
                        mode="lines",
                        line=dict(color="#FFD54F", width=2.0),
                        name=f"Curvas de Nível Suavizadas (a cada {_fmt_pt(equidistancia_mestra, 0)} m)",
                        hoverinfo="skip",
                    )
                )
            if linhas_m_kml:
                itens_kml.append({
                    "nome": f"Curvas de Nível ({_fmt_pt(equidistancia_mestra, 0)}m)",
                    "tipo": "curvas_mestras",
                    "geom_m": MultiLineString(linhas_m_kml),
                    "desc": f"Equidistância vertical: {_fmt_pt(equidistancia_mestra, 0)} m ({dados_relevo['fonte']})",
                })

    # 5. Modo 3: Declividade Limpa (Verde = Suave 0–20%, Amarelo = 20–45%, Vermelho = >45%)
    if dados_relevo is not None and eh_modo_declive:
        # Subamostra espaçada uniformemente (1 a cada 2 pontos) para parecer um mapa limpo e respirável
        sub_r = slice(None, None, 2)
        sub_c = slice(None, None, 2)
        xm_s = dados_relevo["x_m"][sub_r, sub_c]
        ym_s = dados_relevo["y_m"][sub_r, sub_c]
        lons_s = dados_relevo["lons"][sub_r, sub_c]
        lats_s = dados_relevo["lats"][sub_r, sub_c]
        decl_s = dados_relevo["decliv_pct"][sub_r, sub_c]
        mask_s = contains_xy(perim_m, xm_s, ym_s)

        for faixa_nome, cond, cor_pt in [
            ("Suave 0–20% (Mecanizável)", mask_s & (decl_s <= 20.0), "rgba(0, 200, 83, 0.72)"),
            ("Declivoso 20–45% (Conservacionista)", mask_s & (decl_s > 20.0) & (decl_s <= 45.0), "rgba(255, 193, 7, 0.78)"),
            ("Forte >45% (Restrição / APP >45°)", mask_s & (decl_s > 45.0), "rgba(244, 67, 54, 0.85)"),
        ]:
            rs, cs = np.where(cond)
            if len(rs) > 0:
                fig.add_trace(
                    _TraceMapa(
                        lon=lons_s[rs, cs],
                        lat=lats_s[rs, cs],
                        mode="markers",
                        marker=dict(size=9, color=cor_pt),
                        name=faixa_nome,
                        customdata=np.round(decl_s[rs, cs], 1),
                        hovertemplate=f"<b>{faixa_nome}</b><br>Declividade estimada: %{{customdata}}%<extra></extra>",
                    )
                )

    cfg_mapa = dict(
        style="white-bg",
        layers=[
            {
                "below": "traces",
                "sourcetype": "raster",
                "sourceattribution": "Esri World Imagery",
                "source": [
                    "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
                ],
            }
        ],
        center=dict(lat=lat0, lon=lon0),
        zoom=14.6,
    )

    layout_kwargs = dict(
        height=600,
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.01,
            xanchor="left",
            x=0,
            bgcolor="rgba(17, 24, 39, 0.82)",
            font=dict(color="#FFFFFF", size=11),
        ),
        margin=dict(l=0, r=0, t=42, b=0),
    )
    if _USAR_SCATTERMAP:
        layout_kwargs["map"] = cfg_mapa
    else:
        layout_kwargs["mapbox"] = cfg_mapa

    fig.update_layout(**layout_kwargs)

    kmz_bytes = _gerar_kmz_saida(itens_kml, to_wgs84)
    return {
        "resumo_df": pd.DataFrame(resumo_linhas),
        "fig": fig,
        "kmz_bytes": kmz_bytes,
        "area_remanescente_ha": area_remanescente_ha,
        "area_suave_mde_ha": round(area_suave_mde_tot, 2),
        "area_declivosa_mde_ha": round(area_decl_mde_tot, 2),
        "alertas_talhoes": alertas_talhoes,
    }


def _hex_para_rgba(hex_cor: str, alfa: float) -> str:
    h = hex_cor.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return f"rgba({r}, {g}, {b}, {alfa})"


def _gerar_kmz_saida(itens_kml: list[dict], to_wgs84) -> bytes:
    """Empacota os talhões recortados, curvas de nível e linhas de plantio em um arquivo .kmz para o Google Earth."""
    estilos = {
        "perimetro": ("ff35d8fd", "00ffffff", "3"),
        "infra": ("ff0098ff", "660098ff", "2"),
        "etapa1": ("ff53c800", "6653c800", "2.5"),
        "etapa2": ("ffe1d5cb", "33e1d5cb", "1.8"),
        "linhas": ("ccffffff", "00ffffff", "1"),
        "curvas_mestras": ("cc4fd5ff", "00ffffff", "1.6"),
    }

    partes_xml = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<kml xmlns="http://www.opengis.net/kml/2.2">',
        "<Document>",
        "<name>Croqui de Plantio — Fazenda Venâncio</name>",
    ]
    for st_id, (cor_linha, cor_fill, larg) in estilos.items():
        partes_xml.append(
            f'<Style id="{st_id}">'
            f"<LineStyle><color>{cor_linha}</color><width>{larg}</width></LineStyle>"
            f"<PolyStyle><color>{cor_fill}</color></PolyStyle>"
            f"</Style>"
        )

    for item in itens_kml:
        geom_wgs = transform(to_wgs84, item["geom_m"])
        if geom_wgs.is_empty:
            continue
        nome_esc = html.escape(item["nome"])
        desc_esc = html.escape(item["desc"])
        st_ref = item["tipo"]

        if isinstance(geom_wgs, (Polygon, MultiPolygon)):
            polys = [geom_wgs] if isinstance(geom_wgs, Polygon) else list(geom_wgs.geoms)
            for idx_g, p in enumerate(polys):
                if p.is_empty:
                    continue
                coords_str = " ".join(f"{x:.6f},{y:.6f},0" for x, y in p.exterior.coords)
                suf = "" if len(polys) == 1 else f" ({idx_g + 1})"
                partes_xml.append(
                    f"<Placemark><name>{nome_esc}{suf}</name><description>{desc_esc}</description>"
                    f"<styleUrl>#{st_ref}</styleUrl>"
                    f"<Polygon><outerBoundaryIs><LinearRing><coordinates>{coords_str}</coordinates></LinearRing></outerBoundaryIs></Polygon>"
                    f"</Placemark>"
                )
        elif isinstance(geom_wgs, (LineString, MultiLineString)):
            lines = [geom_wgs] if isinstance(geom_wgs, LineString) else list(geom_wgs.geoms)
            partes_xml.append(
                f"<Placemark><name>{nome_esc}</name><description>{desc_esc}</description>"
                f"<styleUrl>#{st_ref}</styleUrl><MultiGeometry>"
            )
            for ln in lines:
                if ln.is_empty:
                    continue
                coords_str = " ".join(f"{x:.6f},{y:.6f},0" for x, y in ln.coords)
                partes_xml.append(f"<LineString><coordinates>{coords_str}</coordinates></LineString>")
            partes_xml.append("</MultiGeometry></Placemark>")

    partes_xml.append("</Document></kml>")
    kml_str = "\n".join(partes_xml)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("doc.kml", kml_str.encode("utf-8"))
    return buf.getvalue()
# endregion
