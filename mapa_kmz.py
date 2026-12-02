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
from shapely.geometry import LineString, MultiLineString, MultiPolygon, Polygon, box, mapping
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


# region Parâmetros Agronômicos de Espaçamento e Limite de Declividade por Cultura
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


def obter_limite_declividade(nome_cultura: str, req_relevo_planilha: str = "") -> dict:
    """
    Define o teto de declividade suportado pela cultura e a largura mínima operacional (abertura morfológica)
    para descartar faixas estreitas onde não é lógico mecanizar ou manejar.
    """
    rel = str(req_relevo_planilha or "")
    nome_low = str(nome_cultura or "").lower()

    eh_so_suave = ("Suave" in rel and "Declivoso" not in rel) or (
        not rel
        and any(k in nome_low for k in ("milho", "mandioca", "soja", "feij", "hortali", "tomate", "polpa", "agroind"))
    )

    if eh_so_suave:
        return {
            "max_decl_pct": 20.0,
            "mecanizada": True,
            "raio_abertura_m": 7.5,  # elimina gargalos < 15 m onde o trator não manobra com eficiência
            "rotulo": "Mecanizável (0–20%)",
        }
    return {
        "max_decl_pct": 45.0,
        "mecanizada": False,
        "raio_abertura_m": 3.5,  # elimina apenas retalhos muito estreitos (< 7 m)
        "rotulo": "Conservacionista (0–45%)",
    }
# endregion


# region Leitura e Classificação de Arquivos KMZ / KML
def _classificar_papel(nome: str, arquivo_origem: str, unico_no_arquivo: bool = True) -> str:
    nome_low = str(nome or "").strip().lower()
    arq_low = str(arquivo_origem or "").strip().lower()
    txt = f"{nome_low} {arq_low}" if unico_no_arquivo else nome_low

    if any(k in txt for k in ("terreiro", "secagem", "armazen", "armazem", "infra", "sede", "galpao", "galpão", "agroind")):
        return "Infraestrutura / Terreiro"
    if any(k in txt for k in ("trabalho", "perimetro", "perímetro", "limite", "contorno", "total", "area_imovel", "área do imóvel")):
        return "Perímetro Total"
    if unico_no_arquivo and "fazenda" in arq_low and not any(k in nome_low for k in ("talhao", "talhão", "zona", "gleba", "piquete", "plantio")):
        return "Perímetro Total"
    if any(k in txt for k in ("app", "reserva", "mata", "preserv", "floresta", "nascente", "ciliar", "riparia", "ripária", "permanente")):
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
                        "poly_wgs84": poly,
                    })

    if not brutos:
        return []

    contagem_por_arq = {}
    for b in brutos:
        contagem_por_arq[b["arquivo"]] = contagem_por_arq.get(b["arquivo"], 0) + 1
    for b in brutos:
        b["papel"] = _classificar_papel(b["nome"], b["arquivo"], unico_no_arquivo=(contagem_por_arq[b["arquivo"]] == 1))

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
    """Consulta em chamada única (até 100 pontos) na API OpenTopoData SRTM 30m."""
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

    pad_x = np.pad(arr, ((0, 0), (raio, raio)), mode="edge")
    temp = np.apply_along_axis(lambda v: np.convolve(v, kernel, mode="valid"), axis=1, arr=pad_x)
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

    fonte = "OpenTopoData (SRTM 30m)"
    try:
        n_srtm = 10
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
        alertas.append(f"{_fmt_pt(pct_app, 1)}% excede 45° (>100% — APP de encosta)")
    if ("Suave" in req_relevo_cultura) and ("Declivoso" not in req_relevo_cultura) and (pct_suave < 75.0):
        alertas.append(
            f"Cultura mecanizável (0–20%), mas {_fmt_pt(100.0 - pct_suave, 0)}% do talhão tem declive >20%"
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


def _separar_zonas_produtivas_e_app(poligonos: list[dict], alocacoes_talhoes: dict[str, dict] | None = None):
    """Separa polígonos editáveis entre Talhões Produtivos e Zonas de APP/Reserva (respeitando o checkbox da tela)."""
    aloc = alocacoes_talhoes or {}
    talhoes_prod = []
    zonas_app = []
    for p in poligonos:
        if p["papel"] in ("Perímetro Total", "Infraestrutura / Terreiro"):
            continue
        cfg = aloc.get(p["nome"], {})
        eh_app = bool(cfg.get("eh_app", p["papel"] == "APP / Reserva"))
        if eh_app:
            zonas_app.append(p)
        else:
            talhoes_prod.append(p)
    return talhoes_prod, zonas_app


def resumir_areas_fazenda(
    poligonos: list[dict],
    dados_relevo: dict | None = None,
    alocacoes_talhoes: dict[str, dict] | None = None,
) -> dict:
    """Calcula métricas de topo (Perímetro, Talhões Úteis, Terreiro, APP/Reserva e áreas Suave/Declivosa fora de APP)."""
    perimetros = [p for p in poligonos if p["papel"] == "Perímetro Total"]
    infras = [p for p in poligonos if p["papel"] == "Infraestrutura / Terreiro"]
    talhoes, apps = _separar_zonas_produtivas_e_app(poligonos, alocacoes_talhoes)

    uniao_apps = unary_union([a["poly_m"] for a in apps]) if apps else Polygon()
    area_app_marcada = round(uniao_apps.area / 10_000.0, 2) if not uniao_apps.is_empty else 0.0

    # Desconta eventual sobreposição de APP dos talhões produtivos
    talhoes_limpos_m = []
    for tal in talhoes:
        g = tal["poly_m"].difference(uniao_apps) if not uniao_apps.is_empty else tal["poly_m"]
        if not g.is_valid:
            g = g.buffer(0)
        if not g.is_empty and g.area > 10.0:
            talhoes_limpos_m.append(g)

    area_perim_tot = round(sum(p["area_ha"] for p in perimetros), 2)
    area_talhoes_tot = round(sum(g.area / 10_000.0 for g in talhoes_limpos_m), 2)
    area_infra_tot = round(sum(p["area_ha"] for p in infras), 2)

    area_remanescente_ha = 0.0
    if perimetros:
        perim_m = unary_union([p["poly_m"] for p in perimetros])
        ocupados = [p["poly_m"] for p in (talhoes + infras + apps)]
        geom_rem = perim_m.difference(unary_union(ocupados)) if ocupados else perim_m
        area_remanescente_ha = round(max(0.0, geom_rem.area / 10_000.0), 2)

    area_suave_tot = 0.0
    area_decl_tot = 0.0
    if dados_relevo is not None:
        for g_tal in talhoes_limpos_m:
            info = analisar_relevo_talhao(g_tal, dados_relevo)
            if info:
                area_suave_tot += info["area_suave_ha"]
                area_decl_tot += info["area_declivosa_ha"]

    return {
        "area_perim_tot": area_perim_tot,
        "area_talhoes_tot": area_talhoes_tot,
        "area_infra_tot": area_infra_tot,
        "area_app_marcada_ha": area_app_marcada,
        "area_remanescente_ha": area_remanescente_ha,
        "area_suave_mde_ha": round(area_suave_tot, 2),
        "area_declivosa_mde_ha": round(area_decl_tot, 2),
    }
# endregion


# region Conversão de Máscaras de Declividade em Polígonos Contínuos & Filtro Operacional
def _limpar_para_poligonos(geom) -> list[Polygon]:
    """Extrai apenas componentes Polygon válidos e com área positiva de qualquer geometria Shapely."""
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom] if geom.area > 1.0 else []
    if isinstance(geom, MultiPolygon):
        return [g for g in geom.geoms if g.area > 1.0]
    if hasattr(geom, "geoms"):
        saida = []
        for g in geom.geoms:
            saida.extend(_limpar_para_poligonos(g))
        return saida
    return []


def _mascara_para_poligono(
    mask_2d: np.ndarray,
    x_m: np.ndarray,
    y_m: np.ndarray,
    dx_m: float,
    dy_m: float,
    suavizar_m: float = 0.0,
):
    """Converte uma máscara booleana 2D em polígono Shapely contínuo e suave via fusão por linha (row-run)."""
    nrows, _ = mask_2d.shape
    retangulos = []
    hx = dx_m * 0.52
    hy = dy_m * 0.52

    for row in range(nrows):
        r_mask = mask_2d[row]
        if not np.any(r_mask):
            continue
        padded = np.concatenate(([False], r_mask, [False]))
        diffs = np.diff(padded.astype(np.int8))
        starts = np.where(diffs == 1)[0]
        ends = np.where(diffs == -1)[0] - 1
        y_center = float(y_m[row, 0])
        for c0, c1 in zip(starts, ends):
            x0 = float(x_m[row, c0]) - hx
            x1 = float(x_m[row, c1]) + hx
            retangulos.append(box(x0, y_center - hy, x1, y_center + hy))

    if not retangulos:
        return Polygon()

    geom = unary_union(retangulos)
    if suavizar_m > 0 and not geom.is_empty:
        geom = geom.buffer(suavizar_m, join_style=1).buffer(-suavizar_m, join_style=1)
        geom = geom.simplify(max(1.2, suavizar_m * 0.28), preserve_topology=True)
    if not geom.is_valid:
        geom = geom.buffer(0)
    return geom


def _remover_buracos_pequenos(geom, area_min_buraco_m2: float = 600.0):
    """Preenche micro-buracos isolados (ex.: 1 pixel avulso) dentro de polígonos aptos."""
    polys = _limpar_para_poligonos(geom)
    limpos = []
    for p in polys:
        aneis_internos = [ring for ring in p.interiors if Polygon(ring).area >= area_min_buraco_m2]
        limpos.append(Polygon(p.exterior, aneis_internos))
    if not limpos:
        return Polygon()
    res = unary_union(limpos)
    return res if res.is_valid else res.buffer(0)


def filtrar_zonas_aptas_talhao(
    talhao_m,
    dados_relevo: dict | None,
    cultura_nome: str,
    req_relevo: str = "",
    area_min_fragmento_ha: float = 0.25,
) -> tuple[object, object, dict]:
    """
    Recorta o talhão mantendo APENAS as zonas dentro da declividade suportada pela cultura,
    eliminando gargalos estreitos (inviáveis de mecanizar/manejar) e retalhos isolados menores
    que `area_min_fragmento_ha`.
    """
    regra = obter_limite_declividade(cultura_nome, req_relevo)
    if dados_relevo is None or talhao_m.is_empty:
        return talhao_m, Polygon(), {
            "regra": regra["rotulo"],
            "max_decl_pct": regra["max_decl_pct"],
            "area_apta_ha": round(talhao_m.area / 10_000.0, 2),
            "area_inapta_ha": 0.0,
            "area_descartada_retalho_ha": 0.0,
            "n_zonas_aptas": 1,
        }

    x_m, y_m = dados_relevo["x_m"], dados_relevo["y_m"]
    dx_m, dy_m = dados_relevo["dx_m"], dados_relevo["dy_m"]
    decl = dados_relevo["decliv_pct"]
    suav_m = max(6.0, 0.85 * max(dx_m, dy_m))

    mask_apto = np.isfinite(decl) & (decl <= regra["max_decl_pct"])
    geom_decl_ok = _mascara_para_poligono(mask_apto, x_m, y_m, dx_m, dy_m, suavizar_m=suav_m)
    geom_bruta = talhao_m.intersection(geom_decl_ok)
    geom_bruta = _remover_buracos_pequenos(geom_bruta, area_min_buraco_m2=600.0)
    area_bruta_m2 = geom_bruta.area if not geom_bruta.is_empty else 0.0

    # 1. Abertura morfológica: elimina faixas/bicos estreitos inviáveis de mecanizar ou manejar
    raio_ab = regra["raio_abertura_m"]
    if not geom_bruta.is_empty and raio_ab > 0:
        geom_aberta = geom_bruta.buffer(-raio_ab, join_style=1).buffer(raio_ab, join_style=1)
        geom_aberta = geom_aberta.intersection(geom_bruta)
    else:
        geom_aberta = geom_bruta

    # 2. Filtro de área mínima por mancha isolada (descarta retalhos ilógicos)
    area_min_m2 = max(0.0, area_min_fragmento_ha) * 10_000.0
    pecas_validas = [p for p in _limpar_para_poligonos(geom_aberta) if p.area >= area_min_m2]

    if pecas_validas:
        geom_apta = unary_union(pecas_validas)
        if not geom_apta.is_valid:
            geom_apta = geom_apta.buffer(0)
        geom_inapta = talhao_m.difference(geom_apta)
        if not geom_inapta.is_valid:
            geom_inapta = geom_inapta.buffer(0)
    else:
        geom_apta = Polygon()
        geom_inapta = talhao_m

    area_tal_ha = talhao_m.area / 10_000.0
    area_apta_ha = round(geom_apta.area / 10_000.0, 2) if not geom_apta.is_empty else 0.0
    area_inapta_ha = max(0.0, round(area_tal_ha - area_apta_ha, 2))
    area_descartada_retalho_ha = max(0.0, round((area_bruta_m2 - geom_apta.area) / 10_000.0, 2))

    return geom_apta, geom_inapta, {
        "regra": regra["rotulo"],
        "max_decl_pct": regra["max_decl_pct"],
        "area_apta_ha": area_apta_ha,
        "area_inapta_ha": area_inapta_ha,
        "area_descartada_retalho_ha": area_descartada_retalho_ha,
        "n_zonas_aptas": len(pecas_validas),
    }


def gerar_poligonos_declividade(perim_m, dados_relevo: dict) -> dict:
    """Particiona exatamente o perímetro da fazenda em 3 polígonos contínuos (sem bolinhas, sem frestas)."""
    x_m, y_m = dados_relevo["x_m"], dados_relevo["y_m"]
    dx_m, dy_m = dados_relevo["dx_m"], dados_relevo["dy_m"]
    decl = dados_relevo["decliv_pct"]
    suav_m = max(6.0, 0.85 * max(dx_m, dy_m))

    mask_forte = np.isfinite(decl) & (decl > 45.0)
    mask_suave = np.isfinite(decl) & (decl <= 20.0)

    poly_forte = perim_m.intersection(_mascara_para_poligono(mask_forte, x_m, y_m, dx_m, dy_m, suavizar_m=suav_m))
    if not poly_forte.is_valid:
        poly_forte = poly_forte.buffer(0)

    resto_sem_forte = perim_m.difference(poly_forte) if not poly_forte.is_empty else perim_m
    poly_suave = resto_sem_forte.intersection(_mascara_para_poligono(mask_suave, x_m, y_m, dx_m, dy_m, suavizar_m=suav_m))
    if not poly_suave.is_valid:
        poly_suave = poly_suave.buffer(0)

    ocupados = [g for g in (poly_forte, poly_suave) if not g.is_empty]
    poly_decl = perim_m.difference(unary_union(ocupados)) if ocupados else perim_m
    if not poly_decl.is_valid:
        poly_decl = poly_decl.buffer(0)

    return {
        "suave": poly_suave,
        "declivoso": poly_decl,
        "forte": poly_forte,
    }


def _geom_para_geojson(geom_m, to_wgs84) -> dict | None:
    """Converte Polygon/MultiPolygon (incluindo buracos internos) para GeoJSON FeatureCollection em WGS84."""
    polys = _limpar_para_poligonos(geom_m)
    if not polys:
        return None
    uniao_wgs = transform(to_wgs84, unary_union(polys))
    return {
        "type": "FeatureCollection",
        "features": [{"type": "Feature", "geometry": mapping(uniao_wgs), "properties": {}}],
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
    max_linhas_tela: int = 20,
) -> tuple[list[LineString], int, float, int]:
    """
    Calcula o número exato de mudas no espaçamento real (`esp_linha` × `esp_planta` × `fator_3d` + 5% replantio),
    desenhando no máximo `max_linhas_tela` linhas-guia limpas dentro das zonas viáveis.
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

    mudas_por_area = ((area_util.area * fator_3d) / (esp_linha * esp_planta)) * 1.05
    mudas_por_linha = (comprimento_real_m / esp_planta) * fator_3d * 1.05
    qtd_mudas = int(math.ceil(0.5 * (mudas_por_area + mudas_por_linha))) if comprimento_real_m > 0 else int(math.ceil(mudas_por_area))

    linhas_m = [affinity.rotate(seg, angulo_graus, origin=centro) for seg in segmentos_rot]
    return linhas_m, qtd_mudas, round(comprimento_real_m, 1), fator_visual


def _extrair_bordas_wgs84(geom_m, to_wgs84) -> tuple[list, list]:
    """Concatena bordas externas e buracos internos de Polygon/MultiPolygon em listas (lons, lats) separadas por None."""
    polys = _limpar_para_poligonos(geom_m)
    if not polys:
        return [], []
    all_lons, all_lats = [], []
    for p in polys:
        pw = transform(to_wgs84, p)
        xs, ys = pw.exterior.xy
        all_lons.extend(list(xs) + [None])
        all_lats.extend(list(ys) + [None])
        for hole in pw.interiors:
            hx, hy = hole.xy
            all_lons.extend(list(hx) + [None])
            all_lats.extend(list(hy) + [None])
    return all_lons, all_lats


def _pontos_hover_wgs84(geom_m, to_wgs84) -> tuple[list, list]:
    """Retorna um ponto interno representativo por polígono para ativar o hover no miolo das manchas."""
    polys = _limpar_para_poligonos(geom_m)
    lons, lats = [], []
    for p in polys:
        pt = transform(to_wgs84, p.representative_point())
        lons.append(pt.x)
        lats.append(pt.y)
    return lons, lats
# endregion


# region Montagem do Croqui com Aptidão por Declividade + Manchas Contínuas + Exportação KMZ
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
    restringir_por_aptidao: bool = True,
    area_min_fragmento_ha: float = 0.25,
    campeoes: dict | None = None,
) -> dict:
    """
    Gera o mapa interativo em 3 modos limpos (1 camada por vez):
    1) Croqui de Plantio: pinta apenas as zonas realmente aptas para a declividade suportada pela cultura,
       descartando faixas ilógicas de mecanizar e retalhos < `area_min_fragmento_ha`.
    2) Relevo & Curvas de Nível (Suavizadas)
    3) Declividade: manchas contínuas translúcidas (Verde 0–20%, Amarelo 20–45%, Vermelho >45%).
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
    talhoes, apps = _separar_zonas_produtivas_e_app(poligonos, alocacoes_talhoes)
    uniao_apps = unary_union([a["poly_m"] for a in apps]) if apps else Polygon()

    area_remanescente_ha = 0.0
    perim_m = unary_union([p["poly_m"] for p in perimetros]) if perimetros else unary_union([p["poly_m"] for p in poligonos])
    if perimetros:
        ocupados = [p["poly_m"] for p in (talhoes + infras + apps)]
        geom_remanescente_m = perim_m.difference(unary_union(ocupados)) if ocupados else perim_m
        area_remanescente_ha = round(max(0.0, geom_remanescente_m.area / 10_000.0), 2)

    orcamento_restante = float(cap_fin_ano0)
    cores_etapa1 = ["#00C853", "#00B0FF", "#AB47BC", "#26A69A", "#FFAB00", "#EC407A"]

    fig = go.Figure()
    camadas_mapa = [
        {
            "below": "traces",
            "sourcetype": "raster",
            "sourceattribution": "Esri World Imagery",
            "source": [
                "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
            ],
        }
    ]
    resumo_linhas = []
    itens_kml = []
    alertas_talhoes = []
    area_suave_mde_tot = 0.0
    area_decl_mde_tot = 0.0

    eh_modo_croqui = modo_mapa.startswith("Croqui")
    eh_modo_consorcio = modo_mapa.startswith("Consórcio") and bool(campeoes and campeoes.get("consorcio"))
    eh_modo_divisao = modo_mapa.startswith("Divisão") and bool(campeoes and campeoes.get("divisao_2"))
    eh_modo_plantio = eh_modo_croqui or eh_modo_consorcio or eh_modo_divisao
    eh_modo_curvas = modo_mapa.startswith("Relevo")
    eh_modo_declive = modo_mapa.startswith("Declividade")

    def _add_fill_layer(geom_m, hex_cor: str, opacidade: float):
        gj = _geom_para_geojson(geom_m, to_wgs84)
        if gj is not None:
            camadas_mapa.append({
                "below": "traces",
                "sourcetype": "geojson",
                "source": gj,
                "type": "fill",
                "color": hex_cor,
                "opacity": opacidade,
            })

    # 1. Perímetro Total da Fazenda (moldura amarela)
    for idx_p, p in enumerate(perimetros):
        lons, lats = _extrair_bordas_wgs84(p["poly_m"], to_wgs84)
        if lons:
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

    # 2. Infraestrutura / Terreiro (visível em todos os modos de plantio)
    for idx_i, inf in enumerate(infras):
        if eh_modo_plantio:
            _add_fill_layer(inf["poly_m"], "#FF9800", 0.45)
            lons, lats = _extrair_bordas_wgs84(inf["poly_m"], to_wgs84)
            if lons:
                fig.add_trace(
                    _TraceMapa(
                        lon=lons,
                        lat=lats,
                        mode="lines",
                        line=dict(color="#FF9800", width=2.2),
                        name=f"Terreiro & Secagem ({_fmt_pt(inf['area_ha'])} ha)",
                        showlegend=(idx_i == 0),
                        hovertemplate=f"<b>{inf['nome']}</b><br>Infraestrutura: {_fmt_pt(inf['area_ha'])} ha<extra></extra>",
                    )
                )
        linha_inf = {
            "Zona / Polígono": inf["nome"],
            "Cultura Alocada": "Terreiro & Secagem",
            "Área Total (ha)": inf["area_ha"],
            "Área Apta (ha)": inf["area_ha"],
            "Inviável / APP (ha)": 0.0,
            "Etapa 1 Ano 0 (ha)": inf["area_ha"],
            "Etapa 2 Expansão (ha)": 0.0,
            "Mudas / Plantas Est.": "-",
            "Investimento Etapa 1 (R$)": 0.0,
        }
        if dados_relevo is not None:
            info_rel_inf = analisar_relevo_talhao(inf["poly_m"], dados_relevo)
            linha_inf["Decliv. Média (%)"] = info_rel_inf["decl_media"] if info_rel_inf else 0.0
            linha_inf["Face Solar"] = info_rel_inf["face"] if info_rel_inf else "-"
            linha_inf["Regra de Relevo"] = "Infraestrutura"
        resumo_linhas.append(linha_inf)
        itens_kml.append({"nome": inf["nome"], "tipo": "infra", "geom_m": inf["poly_m"], "desc": f"Infraestrutura ({_fmt_pt(inf['area_ha'])} ha)"})

    # 2b. Zonas de APP / Reserva Legal (verde floresta — bloqueadas para plantio e subtraídas de talhões sobrepostos)
    legenda_app_mostrada = False
    for app_p in apps:
        cfg_a = alocacoes_talhoes.get(app_p["nome"], {})
        nome_app = str(cfg_a.get("nome_exibicao") or app_p["nome"]).strip()
        if eh_modo_plantio:
            _add_fill_layer(app_p["poly_m"], "#2E7D32", 0.44)
            lons_a, lats_a = _extrair_bordas_wgs84(app_p["poly_m"], to_wgs84)
            if lons_a:
                fig.add_trace(
                    _TraceMapa(
                        lon=lons_a,
                        lat=lats_a,
                        mode="lines",
                        line=dict(color="#66BB6A", width=2.2),
                        name="Zona de APP / Reserva (Proibido Plantar)",
                        showlegend=(not legenda_app_mostrada),
                        hovertemplate=(
                            f"<b>{nome_app} — Zona de APP / Reserva</b><br>"
                            f"Área Protegida: {_fmt_pt(app_p['area_ha'])} ha (Bloqueada para plantio)<extra></extra>"
                        ),
                    )
                )
            hlon, hlat = _pontos_hover_wgs84(app_p["poly_m"], to_wgs84)
            if hlon:
                fig.add_trace(
                    _TraceMapa(
                        lon=hlon,
                        lat=hlat,
                        mode="markers",
                        marker=dict(size=15, color="#2E7D32", opacity=0.01),
                        showlegend=False,
                        hovertemplate=(
                            f"<b>{nome_app} — Zona de APP / Reserva</b><br>"
                            f"Área Protegida: {_fmt_pt(app_p['area_ha'])} ha (Bloqueada para plantio)<extra></extra>"
                        ),
                    )
                )
            legenda_app_mostrada = True
        elif eh_modo_curvas or eh_modo_declive:
            lons_a, lats_a = _extrair_bordas_wgs84(app_p["poly_m"], to_wgs84)
            if lons_a:
                fig.add_trace(
                    _TraceMapa(
                        lon=lons_a,
                        lat=lats_a,
                        mode="lines",
                        line=dict(color="#66BB6A", width=2.0),
                        name=f"{nome_app} — APP ({_fmt_pt(app_p['area_ha'])} ha)",
                        hovertemplate=f"<b>{nome_app} (APP / Reserva)</b><br>Área: {_fmt_pt(app_p['area_ha'])} ha<extra></extra>",
                    )
                )

        linha_app = {
            "Zona / Polígono": nome_app,
            "Cultura Alocada": "APP / Reserva (Protegida)",
            "Área Total (ha)": app_p["area_ha"],
            "Área Apta (ha)": 0.0,
            "Inviável / APP (ha)": app_p["area_ha"],
            "Etapa 1 Ano 0 (ha)": 0.0,
            "Etapa 2 Expansão (ha)": 0.0,
            "Mudas / Plantas Est.": "0 (Preservação)",
            "Investimento Etapa 1 (R$)": 0.0,
        }
        if dados_relevo is not None:
            info_rel_app = analisar_relevo_talhao(app_p["poly_m"], dados_relevo)
            linha_app["Decliv. Média (%)"] = info_rel_app["decl_media"] if info_rel_app else 0.0
            linha_app["Face Solar"] = info_rel_app["face"] if info_rel_app else "-"
            linha_app["Regra de Relevo"] = "APP / Preservação Permanente"
        resumo_linhas.append(linha_app)
        itens_kml.append({
            "nome": f"{nome_app} - APP / Reserva (Proibido Plantar)",
            "tipo": "app",
            "geom_m": app_p["poly_m"],
            "desc": f"Área de Preservação Permanente / Reserva: {_fmt_pt(app_p['area_ha'])} ha",
        })

    # 3A. Modo Automático: Consórcio Campeão (Cenário 3 — sem mexer nos seletores manuais)
    if eh_modo_consorcio:
        cons = campeoes["consorcio"]
        cult_a = cons["cultura_a"]
        cult_b = cons["cultura_b"]
        pct_a = max(0.05, min(0.95, float(cons.get("pct_a", 0.5))))
        pct_b = max(0.05, min(0.95, float(cons.get("pct_b", 1.0 - pct_a))))
        inv_cons_ha = float(cons.get("inv_ha", 0.0))
        rel_a = str(cons.get("relevo_a", ""))
        rel_b = str(cons.get("relevo_b", ""))
        regra_a = obter_limite_declividade(cult_a, rel_a)
        regra_b = obter_limite_declividade(cult_b, rel_b)
        esp_a = obter_espacamento_cultura(cult_a)
        esp_b = obter_espacamento_cultura(cult_b)

        cor_a = "#00C853"  # Verde vibrante = Cultura A
        cor_b = "#00B0FF"  # Azul vibrante = Cultura B

        # Passo 1: recorta cada talhão fora de APP nas zonas aptas de A e B
        itens_cons = []
        area_apta_total_cons = 0.0
        for tal in talhoes:
            cfg_t = alocacoes_talhoes.get(tal["nome"], {})
            nome_exib = str(cfg_t.get("nome_exibicao") or tal["nome"]).strip()
            area_app_sobr = 0.0
            if not uniao_apps.is_empty:
                poly_util = tal["poly_m"].difference(uniao_apps)
                if not poly_util.is_valid:
                    poly_util = poly_util.buffer(0)
                area_app_sobr = max(0.0, round((tal["poly_m"].area - poly_util.area) / 10_000.0, 2))
            else:
                poly_util = tal["poly_m"]

            info_rel = analisar_relevo_talhao(poly_util, dados_relevo)
            if info_rel is not None:
                area_suave_mde_tot += info_rel["area_suave_ha"]
                area_decl_mde_tot += info_rel["area_declivosa_ha"]

            if poly_util.is_empty or poly_util.area < 100.0:
                itens_cons.append({
                    "tal": tal, "nome": nome_exib, "info_rel": info_rel,
                    "geom_a": Polygon(), "geom_b": Polygon(), "geom_inapta": Polygon(),
                    "area_app_sobr": area_app_sobr, "regra_txt": "Bloqueado por APP",
                })
                continue

            if dados_relevo is not None and restringir_por_aptidao:
                if regra_a["max_decl_pct"] == regra_b["max_decl_pct"]:
                    geom_apta, geom_inapta, info_apt = filtrar_zonas_aptas_talhao(
                        poly_util, dados_relevo, cult_a, rel_a, area_min_fragmento_ha=area_min_fragmento_ha
                    )
                    geom_a_m, geom_b_m = fatiar_poligono_por_area(geom_apta, geom_apta.area * pct_a, angulo_linhas)
                    regra_txt = info_apt["regra"]
                else:
                    # Consórcio misto: uma cultura exige 0–20% e a outra suporta 0–45%
                    a_eh_suave = regra_a["max_decl_pct"] < regra_b["max_decl_pct"]
                    geom_suave_m, _, _ = filtrar_zonas_aptas_talhao(
                        poly_util, dados_relevo,
                        cult_a if a_eh_suave else cult_b,
                        "Suave (0-20%)",
                        area_min_fragmento_ha=area_min_fragmento_ha,
                    )
                    geom_45_m, _, _ = filtrar_zonas_aptas_talhao(
                        poly_util, dados_relevo,
                        cult_b if a_eh_suave else cult_a,
                        "Declivoso/Suave",
                        area_min_fragmento_ha=area_min_fragmento_ha,
                    )
                    uniao_apta = unary_union([g for g in (geom_suave_m, geom_45_m) if not g.is_empty])
                    if not uniao_apta.is_valid:
                        uniao_apta = uniao_apta.buffer(0)
                    pct_s_alvo = pct_a if a_eh_suave else pct_b
                    area_s_alvo = uniao_apta.area * pct_s_alvo
                    if not geom_suave_m.is_empty and geom_suave_m.area > area_s_alvo:
                        g_suave_escolhida, _ = fatiar_poligono_por_area(geom_suave_m, area_s_alvo, angulo_linhas)
                    else:
                        g_suave_escolhida = geom_suave_m
                    g_decl_escolhida = uniao_apta.difference(g_suave_escolhida) if not g_suave_escolhida.is_empty else uniao_apta
                    if not g_decl_escolhida.is_valid:
                        g_decl_escolhida = g_decl_escolhida.buffer(0)
                    geom_a_m, geom_b_m = (g_suave_escolhida, g_decl_escolhida) if a_eh_suave else (g_decl_escolhida, g_suave_escolhida)
                    geom_inapta = poly_util.difference(uniao_apta) if not uniao_apta.is_empty else poly_util
                    if not geom_inapta.is_valid:
                        geom_inapta = geom_inapta.buffer(0)
                    regra_txt = "Misto (0–20% / 0–45%)"
            else:
                geom_a_m, geom_b_m = fatiar_poligono_por_area(poly_util, poly_util.area * pct_a, angulo_linhas)
                geom_inapta = Polygon()
                regra_txt = f"{regra_a['rotulo']} (sem recorte)"

            area_apta_tal = (geom_a_m.area + geom_b_m.area) / 10_000.0
            area_apta_total_cons += area_apta_tal
            itens_cons.append({
                "tal": tal, "nome": nome_exib, "info_rel": info_rel,
                "geom_a": geom_a_m, "geom_b": geom_b_m, "geom_inapta": geom_inapta,
                "area_app_sobr": area_app_sobr, "regra_txt": regra_txt,
            })

        # Passo 2: escala proporcional da Etapa 1 (mantém Cultura A e Cultura B visíveis juntas no Ano 0)
        custo_total_cons = area_apta_total_cons * inv_cons_ha
        if limitar_etapa1 and inv_cons_ha > 0 and custo_total_cons > cap_fin_ano0:
            fator_orc_cons = max(0.0, min(1.0, cap_fin_ano0 / custo_total_cons))
        else:
            fator_orc_cons = 1.0

        tot_et1_a_ha = sum((it["geom_a"].area / 10_000.0) * fator_orc_cons for it in itens_cons)
        tot_et1_b_ha = sum((it["geom_b"].area / 10_000.0) * fator_orc_cons for it in itens_cons)

        leg_a_ok = leg_b_ok = leg_et2_ok = leg_inap_ok = False
        for it in itens_cons:
            tal = it["tal"]
            nome_exib = it["nome"]
            info_rel = it["info_rel"]
            geom_a_m, geom_b_m, geom_inapta = it["geom_a"], it["geom_b"], it["geom_inapta"]
            area_app_sobr = it["area_app_sobr"]
            regra_txt = it["regra_txt"]

            area_a_apta = geom_a_m.area / 10_000.0
            area_b_apta = geom_b_m.area / 10_000.0
            area_apta_ha = round(area_a_apta + area_b_apta, 2)
            area_inapta_decl_ha = round(geom_inapta.area / 10_000.0, 2) if not geom_inapta.is_empty else 0.0
            area_inapta_ha = round(area_inapta_decl_ha + area_app_sobr, 2)

            if area_apta_ha <= 0:
                alertas_talhoes.append(
                    f"**{nome_exib} (Consórcio {cons['nome']}):** 100% inviável ou bloqueado por APP/declividade ({regra_txt})."
                )
            elif area_inapta_ha >= 0.15:
                alertas_talhoes.append(
                    f"**{nome_exib} ({cons['nome']}):** **{_fmt_pt(area_apta_ha)} ha** aptos de {_fmt_pt(tal['area_ha'])} ha; "
                    f"**{_fmt_pt(area_inapta_ha)} ha** excluídos por APP/declive/retalho."
                )

            et1_a, et2_a = fatiar_poligono_por_area(geom_a_m, geom_a_m.area * fator_orc_cons, angulo_linhas)
            et1_b, et2_b = fatiar_poligono_por_area(geom_b_m, geom_b_m.area * fator_orc_cons, angulo_linhas)
            et2_list = [g for g in (et2_a, et2_b) if not g.is_empty and g.area > 100.0]
            et2_uniao = unary_union(et2_list) if et2_list else Polygon()

            ha_et1_a = round(et1_a.area / 10_000.0, 2) if not et1_a.is_empty else 0.0
            ha_et1_b = round(et1_b.area / 10_000.0, 2) if not et1_b.is_empty else 0.0
            ha_et1_tot = round(ha_et1_a + ha_et1_b, 2)
            ha_et2_tot = max(0.0, round(area_apta_ha - ha_et1_tot, 2))

            ang_tal = (
                info_rel["angulo_nivel_ideal"]
                if (alinhar_linhas_relevo and info_rel is not None)
                else angulo_linhas
            )
            f3d_a = (analisar_relevo_talhao(et1_a, dados_relevo) or {}).get("fator_3d", 1.0) if (dados_relevo is not None and not et1_a.is_empty) else 1.0
            f3d_b = (analisar_relevo_talhao(et1_b, dados_relevo) or {}).get("fator_3d", 1.0) if (dados_relevo is not None and not et1_b.is_empty) else 1.0

            linhas_a, mudas_a, _, _ = gerar_linhas_plantio(et1_a, esp_a["esp_linha"], esp_a["esp_planta"], ang_tal, fator_3d=f3d_a, max_linhas_tela=14)
            linhas_b, mudas_b, _, _ = gerar_linhas_plantio(et1_b, esp_b["esp_linha"], esp_b["esp_planta"], ang_tal, fator_3d=f3d_b, max_linhas_tela=14)

            # Desenha Inviável
            if not geom_inapta.is_empty and area_inapta_decl_ha >= 0.05:
                _add_fill_layer(geom_inapta, "#EF5350", 0.24)
                li_x, li_y = _extrair_bordas_wgs84(geom_inapta, to_wgs84)
                if li_x:
                    fig.add_trace(_TraceMapa(
                        lon=li_x, lat=li_y, mode="lines",
                        line=dict(color="rgba(239, 83, 80, 0.85)", width=1.5),
                        name="Inviável p/ Consórcio (Declive / Retalho)",
                        showlegend=(not leg_inap_ok),
                        hovertemplate=f"<b>{nome_exib} — Inviável ({cons['nome']})</b><br>Excluído: {_fmt_pt(area_inapta_decl_ha)} ha<extra></extra>",
                    ))
                    leg_inap_ok = True

            # Desenha Etapa 1 — Cultura A (Verde)
            if not et1_a.is_empty and ha_et1_a > 0.02:
                _add_fill_layer(et1_a, cor_a, 0.40)
                la_x, la_y = _extrair_bordas_wgs84(et1_a, to_wgs84)
                if la_x:
                    fig.add_trace(_TraceMapa(
                        lon=la_x, lat=la_y, mode="lines",
                        line=dict(color=cor_a, width=2.6),
                        name=f"Consórcio • {cult_a} ({int(round(pct_a * 100))}% — {_fmt_pt(tot_et1_a_ha)} ha)",
                        showlegend=(not leg_a_ok),
                        hovertemplate=(
                            f"<b>{nome_exib} — Consórcio Campeão ({cult_a})</b><br>"
                            f"Etapa 1: {_fmt_pt(ha_et1_a)} ha | Est.: {mudas_a:,}".replace(",", ".") + f" {esp_a['unidade']}<extra></extra>"
                        ),
                    ))
                    leg_a_ok = True
                hlon, hlat = _pontos_hover_wgs84(et1_a, to_wgs84)
                if hlon:
                    fig.add_trace(_TraceMapa(
                        lon=hlon, lat=hlat, mode="markers",
                        marker=dict(size=16, color=cor_a, opacity=0.01), showlegend=False,
                        hovertemplate=(
                            f"<b>{nome_exib} — Consórcio Campeão ({cult_a})</b><br>"
                            f"Etapa 1: {_fmt_pt(ha_et1_a)} ha | Est.: {mudas_a:,}".replace(",", ".") + f" {esp_a['unidade']}<extra></extra>"
                        ),
                    ))

            # Desenha Etapa 1 — Cultura B (Azul)
            if not et1_b.is_empty and ha_et1_b > 0.02:
                _add_fill_layer(et1_b, cor_b, 0.40)
                lb_x, lb_y = _extrair_bordas_wgs84(et1_b, to_wgs84)
                if lb_x:
                    fig.add_trace(_TraceMapa(
                        lon=lb_x, lat=lb_y, mode="lines",
                        line=dict(color=cor_b, width=2.6),
                        name=f"Consórcio • {cult_b} ({int(round(pct_b * 100))}% — {_fmt_pt(tot_et1_b_ha)} ha)",
                        showlegend=(not leg_b_ok),
                        hovertemplate=(
                            f"<b>{nome_exib} — Consórcio Campeão ({cult_b})</b><br>"
                            f"Etapa 1: {_fmt_pt(ha_et1_b)} ha | Est.: {mudas_b:,}".replace(",", ".") + f" {esp_b['unidade']}<extra></extra>"
                        ),
                    ))
                    leg_b_ok = True
                hlon, hlat = _pontos_hover_wgs84(et1_b, to_wgs84)
                if hlon:
                    fig.add_trace(_TraceMapa(
                        lon=hlon, lat=hlat, mode="markers",
                        marker=dict(size=16, color=cor_b, opacity=0.01), showlegend=False,
                        hovertemplate=(
                            f"<b>{nome_exib} — Consórcio Campeão ({cult_b})</b><br>"
                            f"Etapa 1: {_fmt_pt(ha_et1_b)} ha | Est.: {mudas_b:,}".replace(",", ".") + f" {esp_b['unidade']}<extra></extra>"
                        ),
                    ))

            # Desenha Etapa 2 (Expansão Apta — Cinza)
            if not et2_uniao.is_empty and ha_et2_tot > 0.02:
                _add_fill_layer(et2_uniao, "#E2E8F0", 0.22)
                l2_x, l2_y = _extrair_bordas_wgs84(et2_uniao, to_wgs84)
                if l2_x:
                    fig.add_trace(_TraceMapa(
                        lon=l2_x, lat=l2_y, mode="lines",
                        line=dict(color="#CBD5E1", width=1.8),
                        name="Etapa 2 • Expansão Apta (Cinza)",
                        showlegend=(not leg_et2_ok),
                        hovertemplate=f"<b>{nome_exib} — Etapa 2 ({cons['nome']})</b><br>Expansão Apta: {_fmt_pt(ha_et2_tot)} ha<extra></extra>",
                    ))
                    leg_et2_ok = True

            # Linhas-guia limpas sobre Etapa 1
            if mostrar_linhas_plantio and (linhas_a or linhas_b):
                all_lons, all_lats = [], []
                for seg in (linhas_a + linhas_b):
                    seg_wgs = transform(to_wgs84, seg)
                    xs, ys = seg_wgs.xy
                    all_lons.extend(list(xs) + [None])
                    all_lats.extend(list(ys) + [None])
                fig.add_trace(_TraceMapa(
                    lon=all_lons, lat=all_lats, mode="lines",
                    line=dict(color="rgba(255, 255, 255, 0.70)", width=1.1),
                    showlegend=False, hoverinfo="skip",
                ))

            partes_mudas = []
            if mudas_a > 0:
                partes_mudas.append(f"{mudas_a:,}".replace(",", ".") + f" {esp_a['unidade']}")
            if mudas_b > 0:
                partes_mudas.append(f"{mudas_b:,}".replace(",", ".") + f" {esp_b['unidade']}")
            txt_mudas_c = " + ".join(partes_mudas) if partes_mudas else "0"

            linha_c = {
                "Zona / Polígono": nome_exib,
                "Cultura Alocada": f"{cult_a} ({_fmt_pt(ha_et1_a)} ha) + {cult_b} ({_fmt_pt(ha_et1_b)} ha)",
                "Área Total (ha)": tal["area_ha"],
                "Área Apta (ha)": area_apta_ha,
                "Inviável / APP (ha)": area_inapta_ha,
                "Etapa 1 Ano 0 (ha)": ha_et1_tot,
                "Etapa 2 Expansão (ha)": ha_et2_tot,
                "Mudas / Plantas Est.": txt_mudas_c,
                "Investimento Etapa 1 (R$)": round(ha_et1_tot * inv_cons_ha, 2),
            }
            if dados_relevo is not None:
                linha_c["Decliv. Média (%)"] = info_rel["decl_media"] if info_rel else 0.0
                linha_c["Face Solar"] = info_rel["face"] if info_rel else "-"
                linha_c["Regra de Relevo"] = regra_txt
            resumo_linhas.append(linha_c)

            if not et1_a.is_empty and ha_et1_a > 0.02:
                itens_kml.append({"nome": f"{nome_exib} - Consórcio {cult_a} (Etapa 1)", "tipo": "etapa1", "geom_m": et1_a, "desc": f"{cult_a} | {_fmt_pt(ha_et1_a)} ha"})
            if not et1_b.is_empty and ha_et1_b > 0.02:
                itens_kml.append({"nome": f"{nome_exib} - Consórcio {cult_b} (Etapa 1)", "tipo": "etapa1_b", "geom_m": et1_b, "desc": f"{cult_b} | {_fmt_pt(ha_et1_b)} ha"})
            if not et2_uniao.is_empty and ha_et2_tot > 0.02:
                itens_kml.append({"nome": f"{nome_exib} - Consórcio Expansão Etapa 2", "tipo": "etapa2", "geom_m": et2_uniao, "desc": f"Expansão Apta: {_fmt_pt(ha_et2_tot)} ha"})
            if not geom_inapta.is_empty and area_inapta_decl_ha >= 0.05:
                itens_kml.append({"nome": f"{nome_exib} - Inviável ({cons['nome']})", "tipo": "inapta", "geom_m": geom_inapta, "desc": f"Excluído: {_fmt_pt(area_inapta_decl_ha)} ha"})
            if linhas_a or linhas_b:
                itens_kml.append({"nome": f"Linhas Guia - {nome_exib} ({cons['nome']})", "tipo": "linhas", "geom_m": MultiLineString(linhas_a + linhas_b), "desc": txt_mudas_c})

    # 3B. Modo Automático: Divisão em 2 Culturas (Cenário 2 — Cultura Suave 0–20% + Cultura Declivosa 20–45%)
    elif eh_modo_divisao:
        div = campeoes["divisao_2"]
        cult_s = div["cultura_suave"]
        cult_d = div["cultura_decl"]
        inv_s_ha = float(div.get("inv_ha_suave", 0.0))
        inv_d_ha = float(div.get("inv_ha_decl", 0.0))
        pct_s_barra = float(div.get("pct_suave_barra", 0.5))
        if pct_s_barra <= 0.0 or pct_s_barra >= 1.0:
            pct_s_barra = max(0.0, min(1.0, pct_s_barra))
        esp_s = obter_espacamento_cultura(cult_s)
        esp_d = obter_espacamento_cultura(cult_d)

        cor_s = "#00C853"  # Verde = Zona Suave (0–20%)
        cor_d = "#00B0FF"  # Azul = Zona Declivosa (20–45%)

        itens_div = []
        custo_total_div = 0.0
        tot_suave_apta_all = 0.0
        tot_decl_apta_all = 0.0

        for tal in talhoes:
            cfg_t = alocacoes_talhoes.get(tal["nome"], {})
            nome_exib = str(cfg_t.get("nome_exibicao") or tal["nome"]).strip()
            area_app_sobr = 0.0
            if not uniao_apps.is_empty:
                poly_util = tal["poly_m"].difference(uniao_apps)
                if not poly_util.is_valid:
                    poly_util = poly_util.buffer(0)
                area_app_sobr = max(0.0, round((tal["poly_m"].area - poly_util.area) / 10_000.0, 2))
            else:
                poly_util = tal["poly_m"]

            info_rel = analisar_relevo_talhao(poly_util, dados_relevo)
            if info_rel is not None:
                area_suave_mde_tot += info_rel["area_suave_ha"]
                area_decl_mde_tot += info_rel["area_declivosa_ha"]

            if poly_util.is_empty or poly_util.area < 100.0:
                itens_div.append({
                    "tal": tal, "nome": nome_exib, "info_rel": info_rel,
                    "geom_s": Polygon(), "geom_d": Polygon(), "geom_inapta": Polygon(),
                    "area_app_sobr": area_app_sobr,
                })
                continue

            if dados_relevo is not None:
                if restringir_por_aptidao:
                    # Suave (0–20%) filtrado com largura mínima mecanizável + mancha mínima
                    geom_s_m, _, _ = filtrar_zonas_aptas_talhao(
                        poly_util, dados_relevo, cult_s, "Suave (0-20%)",
                        area_min_fragmento_ha=area_min_fragmento_ha,
                    )
                    resto_m = poly_util.difference(geom_s_m) if not geom_s_m.is_empty else poly_util
                    if not resto_m.is_valid:
                        resto_m = resto_m.buffer(0)
                    # Declivoso (20–45%) no restante do talhão (descartando >45% e retalhos < mancha mínima)
                    geom_d_m, _, _ = filtrar_zonas_aptas_talhao(
                        resto_m, dados_relevo, cult_d, "Declivoso/Suave",
                        area_min_fragmento_ha=area_min_fragmento_ha,
                    )
                else:
                    # Mesmo sem filtro de retalhos, separa 0–20% de >20% pelo relevo de satélite
                    x_m_g, y_m_g = dados_relevo["x_m"], dados_relevo["y_m"]
                    dx_g, dy_g = dados_relevo["dx_m"], dados_relevo["dy_m"]
                    suav_g = max(6.0, 0.85 * max(dx_g, dy_g))
                    mask_s_raw = np.isfinite(dados_relevo["decliv_pct"]) & (dados_relevo["decliv_pct"] <= 20.0)
                    geom_s_m = poly_util.intersection(_mascara_para_poligono(mask_s_raw, x_m_g, y_m_g, dx_g, dy_g, suavizar_m=suav_g))
                    if not geom_s_m.is_valid:
                        geom_s_m = geom_s_m.buffer(0)
                    geom_d_m = poly_util.difference(geom_s_m) if not geom_s_m.is_empty else poly_util
                    if not geom_d_m.is_valid:
                        geom_d_m = geom_d_m.buffer(0)

                aptas_list = [g for g in (geom_s_m, geom_d_m) if not g.is_empty]
                geom_inapta = poly_util.difference(unary_union(aptas_list)) if aptas_list else poly_util
                if not geom_inapta.is_valid:
                    geom_inapta = geom_inapta.buffer(0)
            else:
                geom_s_m, geom_d_m = fatiar_poligono_por_area(poly_util, poly_util.area * pct_s_barra, angulo_linhas)
                geom_inapta = Polygon()

            ha_s_apta = geom_s_m.area / 10_000.0
            ha_d_apta = geom_d_m.area / 10_000.0
            tot_suave_apta_all += ha_s_apta
            tot_decl_apta_all += ha_d_apta
            custo_total_div += (ha_s_apta * inv_s_ha) + (ha_d_apta * inv_d_ha)

            itens_div.append({
                "tal": tal, "nome": nome_exib, "info_rel": info_rel,
                "geom_s": geom_s_m, "geom_d": geom_d_m, "geom_inapta": geom_inapta,
                "area_app_sobr": area_app_sobr,
            })

        if limitar_etapa1 and custo_total_div > cap_fin_ano0 and custo_total_div > 0:
            fator_orc_div = max(0.0, min(1.0, cap_fin_ano0 / custo_total_div))
        else:
            fator_orc_div = 1.0

        tot_et1_s_ha = tot_suave_apta_all * fator_orc_div
        tot_et1_d_ha = tot_decl_apta_all * fator_orc_div

        if dados_relevo is not None:
            if tot_suave_apta_all < 0.05 and tot_decl_apta_all > 0.05:
                alertas_talhoes.append(
                    f"Nenhuma mancha suave (0–20%) viável foi encontrada nos talhões para **{cult_s}**; "
                    f"toda a área apta (20–45%) foi alocada para **{cult_d}**."
                )
            elif tot_decl_apta_all < 0.05 and tot_suave_apta_all > 0.05:
                alertas_talhoes.append(
                    f"Os talhões são predominantemente suaves (0–20%); toda a área apta foi alocada para **{cult_s}**."
                )

        leg_s_ok = leg_d_ok = leg_et2_ok = leg_inap_ok = False
        for it in itens_div:
            tal = it["tal"]
            nome_exib = it["nome"]
            info_rel = it["info_rel"]
            geom_s_m, geom_d_m, geom_inapta = it["geom_s"], it["geom_d"], it["geom_inapta"]
            area_app_sobr = it["area_app_sobr"]

            ha_s_apta = round(geom_s_m.area / 10_000.0, 2) if not geom_s_m.is_empty else 0.0
            ha_d_apta = round(geom_d_m.area / 10_000.0, 2) if not geom_d_m.is_empty else 0.0
            area_inapta_decl_ha = round(geom_inapta.area / 10_000.0, 2) if not geom_inapta.is_empty else 0.0

            et1_s, et2_s = fatiar_poligono_por_area(geom_s_m, geom_s_m.area * fator_orc_div, angulo_linhas)
            et1_d, et2_d = fatiar_poligono_por_area(geom_d_m, geom_d_m.area * fator_orc_div, angulo_linhas)
            et2_list = [g for g in (et2_s, et2_d) if not g.is_empty and g.area > 100.0]
            et2_uniao = unary_union(et2_list) if et2_list else Polygon()

            ha_et1_s = round(et1_s.area / 10_000.0, 2) if not et1_s.is_empty else 0.0
            ha_et2_s = max(0.0, round(ha_s_apta - ha_et1_s, 2))
            ha_et1_d = round(et1_d.area / 10_000.0, 2) if not et1_d.is_empty else 0.0
            ha_et2_d = max(0.0, round(ha_d_apta - ha_et1_d, 2))
            ha_et2_tot = round(ha_et2_s + ha_et2_d, 2)

            ang_tal = (
                info_rel["angulo_nivel_ideal"]
                if (alinhar_linhas_relevo and info_rel is not None)
                else angulo_linhas
            )
            info_s = analisar_relevo_talhao(et1_s, dados_relevo) if (dados_relevo is not None and not et1_s.is_empty) else None
            info_d = analisar_relevo_talhao(et1_d, dados_relevo) if (dados_relevo is not None and not et1_d.is_empty) else None
            f3d_s = info_s["fator_3d"] if info_s else 1.0
            f3d_d = info_d["fator_3d"] if info_d else 1.0

            linhas_s, mudas_s, _, _ = gerar_linhas_plantio(et1_s, esp_s["esp_linha"], esp_s["esp_planta"], ang_tal, fator_3d=f3d_s, max_linhas_tela=14)
            linhas_d, mudas_d, _, _ = gerar_linhas_plantio(et1_d, esp_d["esp_linha"], esp_d["esp_planta"], ang_tal, fator_3d=f3d_d, max_linhas_tela=14)

            # Desenha Inviável (>45% / Retalho)
            if not geom_inapta.is_empty and area_inapta_decl_ha >= 0.05:
                _add_fill_layer(geom_inapta, "#EF5350", 0.24)
                li_x, li_y = _extrair_bordas_wgs84(geom_inapta, to_wgs84)
                if li_x:
                    fig.add_trace(_TraceMapa(
                        lon=li_x, lat=li_y, mode="lines",
                        line=dict(color="rgba(239, 83, 80, 0.85)", width=1.5),
                        name="Inviável (>45% / Retalho)",
                        showlegend=(not leg_inap_ok),
                        hovertemplate=f"<b>{nome_exib} — Inviável (>45% ou Retalho)</b><br>Excluído: {_fmt_pt(area_inapta_decl_ha)} ha<extra></extra>",
                    ))
                    leg_inap_ok = True

            # Desenha Etapa 1 — Zona Suave (0–20%) = Cultura Suave (Verde)
            if not et1_s.is_empty and ha_et1_s > 0.02:
                _add_fill_layer(et1_s, cor_s, 0.40)
                ls_x, ls_y = _extrair_bordas_wgs84(et1_s, to_wgs84)
                if ls_x:
                    fig.add_trace(_TraceMapa(
                        lon=ls_x, lat=ls_y, mode="lines",
                        line=dict(color=cor_s, width=2.6),
                        name=f"Suave (0–20%) • {cult_s} ({_fmt_pt(tot_et1_s_ha)} ha)",
                        showlegend=(not leg_s_ok),
                        hovertemplate=(
                            f"<b>{nome_exib} — Zona Suave (0–20%)</b><br>Cultura Campeã: {cult_s}<br>"
                            f"Etapa 1: {_fmt_pt(ha_et1_s)} ha | Est.: {mudas_s:,}".replace(",", ".") + f" {esp_s['unidade']}<extra></extra>"
                        ),
                    ))
                    leg_s_ok = True
                hlon, hlat = _pontos_hover_wgs84(et1_s, to_wgs84)
                if hlon:
                    fig.add_trace(_TraceMapa(
                        lon=hlon, lat=hlat, mode="markers",
                        marker=dict(size=16, color=cor_s, opacity=0.01), showlegend=False,
                        hovertemplate=(
                            f"<b>{nome_exib} — Zona Suave (0–20%)</b><br>Cultura Campeã: {cult_s}<br>"
                            f"Etapa 1: {_fmt_pt(ha_et1_s)} ha | Est.: {mudas_s:,}".replace(",", ".") + f" {esp_s['unidade']}<extra></extra>"
                        ),
                    ))

            # Desenha Etapa 1 — Zona Declivosa (20–45%) = Cultura Declivosa (Azul)
            if not et1_d.is_empty and ha_et1_d > 0.02:
                _add_fill_layer(et1_d, cor_d, 0.40)
                ld_x, ld_y = _extrair_bordas_wgs84(et1_d, to_wgs84)
                if ld_x:
                    fig.add_trace(_TraceMapa(
                        lon=ld_x, lat=ld_y, mode="lines",
                        line=dict(color=cor_d, width=2.6),
                        name=f"Declivoso (20–45%) • {cult_d} ({_fmt_pt(tot_et1_d_ha)} ha)",
                        showlegend=(not leg_d_ok),
                        hovertemplate=(
                            f"<b>{nome_exib} — Zona Declivosa (20–45%)</b><br>Cultura Campeã: {cult_d}<br>"
                            f"Etapa 1: {_fmt_pt(ha_et1_d)} ha | Est.: {mudas_d:,}".replace(",", ".") + f" {esp_d['unidade']}<extra></extra>"
                        ),
                    ))
                    leg_d_ok = True
                hlon, hlat = _pontos_hover_wgs84(et1_d, to_wgs84)
                if hlon:
                    fig.add_trace(_TraceMapa(
                        lon=hlon, lat=hlat, mode="markers",
                        marker=dict(size=16, color=cor_d, opacity=0.01), showlegend=False,
                        hovertemplate=(
                            f"<b>{nome_exib} — Zona Declivosa (20–45%)</b><br>Cultura Campeã: {cult_d}<br>"
                            f"Etapa 1: {_fmt_pt(ha_et1_d)} ha | Est.: {mudas_d:,}".replace(",", ".") + f" {esp_d['unidade']}<extra></extra>"
                        ),
                    ))

            # Desenha Etapa 2 (Expansão Apta — Cinza)
            if not et2_uniao.is_empty and ha_et2_tot > 0.02:
                _add_fill_layer(et2_uniao, "#E2E8F0", 0.22)
                l2_x, l2_y = _extrair_bordas_wgs84(et2_uniao, to_wgs84)
                if l2_x:
                    fig.add_trace(_TraceMapa(
                        lon=l2_x, lat=l2_y, mode="lines",
                        line=dict(color="#CBD5E1", width=1.8),
                        name="Etapa 2 • Expansão Apta (Cinza)",
                        showlegend=(not leg_et2_ok),
                        hovertemplate=f"<b>{nome_exib} — Etapa 2 (Divisão 2 Culturas)</b><br>Expansão Apta: {_fmt_pt(ha_et2_tot)} ha<extra></extra>",
                    ))
                    leg_et2_ok = True

            # Linhas-guia limpas sobre Etapa 1
            if mostrar_linhas_plantio and (linhas_s or linhas_d):
                all_lons, all_lats = [], []
                for seg in (linhas_s + linhas_d):
                    seg_wgs = transform(to_wgs84, seg)
                    xs, ys = seg_wgs.xy
                    all_lons.extend(list(xs) + [None])
                    all_lats.extend(list(ys) + [None])
                fig.add_trace(_TraceMapa(
                    lon=all_lons, lat=all_lats, mode="lines",
                    line=dict(color="rgba(255, 255, 255, 0.70)", width=1.1),
                    showlegend=False, hoverinfo="skip",
                ))

            # Linhas da tabela resumo (1 por faixa presente no talhão)
            if ha_s_apta > 0.02:
                txt_ms = f"{mudas_s:,}".replace(",", ".") + f" {esp_s['unidade']}" if mudas_s > 0 else "0"
                ls_row = {
                    "Zona / Polígono": f"{nome_exib} (Suave 0–20%)",
                    "Cultura Alocada": cult_s,
                    "Área Total (ha)": ha_s_apta,
                    "Área Apta (ha)": ha_s_apta,
                    "Inviável / APP (ha)": 0.0,
                    "Etapa 1 Ano 0 (ha)": ha_et1_s,
                    "Etapa 2 Expansão (ha)": ha_et2_s,
                    "Mudas / Plantas Est.": txt_ms,
                    "Investimento Etapa 1 (R$)": round(ha_et1_s * inv_s_ha, 2),
                }
                if dados_relevo is not None:
                    ls_row["Decliv. Média (%)"] = info_s["decl_media"] if info_s else (info_rel["decl_media"] if info_rel else 0.0)
                    ls_row["Face Solar"] = info_s["face"] if info_s else (info_rel["face"] if info_rel else "-")
                    ls_row["Regra de Relevo"] = "Suave (0–20%)"
                resumo_linhas.append(ls_row)
                if not et1_s.is_empty:
                    itens_kml.append({"nome": f"{nome_exib} - Suave {cult_s} (Etapa 1)", "tipo": "etapa1", "geom_m": et1_s, "desc": f"{cult_s} | {_fmt_pt(ha_et1_s)} ha | {txt_ms}"})

            if ha_d_apta > 0.02:
                txt_md = f"{mudas_d:,}".replace(",", ".") + f" {esp_d['unidade']}" if mudas_d > 0 else "0"
                ld_row = {
                    "Zona / Polígono": f"{nome_exib} (Declivoso 20–45%)",
                    "Cultura Alocada": cult_d,
                    "Área Total (ha)": ha_d_apta,
                    "Área Apta (ha)": ha_d_apta,
                    "Inviável / APP (ha)": round(area_inapta_decl_ha + area_app_sobr, 2),
                    "Etapa 1 Ano 0 (ha)": ha_et1_d,
                    "Etapa 2 Expansão (ha)": ha_et2_d,
                    "Mudas / Plantas Est.": txt_md,
                    "Investimento Etapa 1 (R$)": round(ha_et1_d * inv_d_ha, 2),
                }
                if dados_relevo is not None:
                    ld_row["Decliv. Média (%)"] = info_d["decl_media"] if info_d else (info_rel["decl_media"] if info_rel else 0.0)
                    ld_row["Face Solar"] = info_d["face"] if info_d else (info_rel["face"] if info_rel else "-")
                    ld_row["Regra de Relevo"] = "Declivoso (20–45%)"
                resumo_linhas.append(ld_row)
                if not et1_d.is_empty:
                    itens_kml.append({"nome": f"{nome_exib} - Declivoso {cult_d} (Etapa 1)", "tipo": "etapa1_b", "geom_m": et1_d, "desc": f"{cult_d} | {_fmt_pt(ha_et1_d)} ha | {txt_md}"})

            if not et2_uniao.is_empty and ha_et2_tot > 0.02:
                itens_kml.append({"nome": f"{nome_exib} - Divisão 2 Culturas (Etapa 2)", "tipo": "etapa2", "geom_m": et2_uniao, "desc": f"Expansão Apta: {_fmt_pt(ha_et2_tot)} ha"})
            if not geom_inapta.is_empty and area_inapta_decl_ha >= 0.05:
                itens_kml.append({"nome": f"{nome_exib} - Inviável (>45% / Retalho)", "tipo": "inapta", "geom_m": geom_inapta, "desc": f"Excluído: {_fmt_pt(area_inapta_decl_ha)} ha"})
            if linhas_s or linhas_d:
                itens_kml.append({"nome": f"Linhas Guia - {nome_exib} (Divisão 2 Culturas)", "tipo": "linhas", "geom_m": MultiLineString(linhas_s + linhas_d), "desc": f"{cult_s} + {cult_d}"})

    else:
        # 3. Talhões Produtivos (descontando APP sobreposta + filtro real de aptidão por declividade)
        legenda_et2_mostrada = False
        legenda_inapta_mostrada = False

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

            # Subtrai automaticamente qualquer zona de APP que esteja dentro ou sobreposta ao talhão
            area_app_sobreposta_ha = 0.0
            if not uniao_apps.is_empty:
                poly_talhao_util = tal["poly_m"].difference(uniao_apps)
                if not poly_talhao_util.is_valid:
                    poly_talhao_util = poly_talhao_util.buffer(0)
                area_app_sobreposta_ha = max(0.0, round((tal["poly_m"].area - poly_talhao_util.area) / 10_000.0, 2))
            else:
                poly_talhao_util = tal["poly_m"]

            info_rel = analisar_relevo_talhao(poly_talhao_util, dados_relevo, req_relevo)
            if info_rel is not None:
                area_suave_mde_tot += info_rel["area_suave_ha"]
                area_decl_mde_tot += info_rel["area_declivosa_ha"]

            fator_3d_tal = info_rel["fator_3d"] if info_rel else 1.0
            angulo_linhas_tal = (
                info_rel["angulo_nivel_ideal"]
                if (alinhar_linhas_relevo and info_rel is not None)
                else angulo_linhas
            )

            hover_rel = ""
            if info_rel:
                hover_rel = (
                    f"<br>Decliv. Média Talhão: {_fmt_pt(info_rel['decl_media'], 1)}% | Suave (0–20%): {_fmt_pt(info_rel['pct_suave'], 0)}%"
                    f"<br>Face Solar: {info_rel['face']}"
                )

            # Nos modos Relevo ou Declividade, desenha apenas o contorno branco limpo do talhão
            if eh_modo_curvas or eh_modo_declive:
                lons, lats = _extrair_bordas_wgs84(tal["poly_m"], to_wgs84)
                if lons:
                    fig.add_trace(
                        _TraceMapa(
                            lon=lons,
                            lat=lats,
                            mode="lines",
                            line=dict(color="#FFFFFF", width=2.2),
                            name=f"{nome_exib} ({_fmt_pt(tal['area_ha'])} ha)",
                            hovertemplate=f"<b>{nome_exib}</b> ({cultura_nome})<br>Área Total: {_fmt_pt(tal['area_ha'])} ha{hover_rel}<extra></extra>",
                        )
                    )

            if cultura_nome == "(Não plantado)":
                if eh_modo_croqui:
                    _add_fill_layer(poly_talhao_util, "#94A3B8", 0.22)
                    lons, lats = _extrair_bordas_wgs84(poly_talhao_util, to_wgs84)
                    if lons:
                        fig.add_trace(
                            _TraceMapa(
                                lon=lons,
                                lat=lats,
                                mode="lines",
                                line=dict(color="#CBD5E1", width=1.8),
                                name=f"{nome_exib} — Sem plantio ({_fmt_pt(tal['area_ha'])} ha)",
                                hovertemplate=f"<b>{nome_exib}</b><br>Sem cultura selecionada ({_fmt_pt(tal['area_ha'])} ha){hover_rel}<extra></extra>",
                            )
                        )
                linha_t = {
                    "Zona / Polígono": nome_exib,
                    "Cultura Alocada": "Não selecionada",
                    "Área Total (ha)": tal["area_ha"],
                    "Área Apta (ha)": 0.0,
                    "Inviável / APP (ha)": 0.0,
                    "Etapa 1 Ano 0 (ha)": 0.0,
                    "Etapa 2 Expansão (ha)": 0.0,
                    "Mudas / Plantas Est.": "0",
                    "Investimento Etapa 1 (R$)": 0.0,
                }
                if dados_relevo is not None:
                    linha_t["Decliv. Média (%)"] = info_rel["decl_media"] if info_rel else 0.0
                    linha_t["Face Solar"] = info_rel["face"] if info_rel else "-"
                    linha_t["Regra de Relevo"] = "-"
                resumo_linhas.append(linha_t)
                continue

            # Aplica recorte real de aptidão sobre a área fora de APP (declividade + abertura operacional + área mínima)
            area_util_pos_app_ha = round(poly_talhao_util.area / 10_000.0, 2) if not poly_talhao_util.is_empty else 0.0
            if dados_relevo is not None and restringir_por_aptidao:
                geom_apta_m, geom_inapta_m, info_apt = filtrar_zonas_aptas_talhao(
                    poly_talhao_util,
                    dados_relevo,
                    cultura_nome,
                    req_relevo,
                    area_min_fragmento_ha=area_min_fragmento_ha,
                )
                area_apta_ha = info_apt["area_apta_ha"]
                area_inapta_decl_ha = info_apt["area_inapta_ha"]
                area_inapta_ha = round(area_inapta_decl_ha + area_app_sobreposta_ha, 2)
                regra_txt = info_apt["regra"]

                if area_apta_ha <= 0:
                    alertas_talhoes.append(
                        f"**{nome_exib} ({cultura_nome}):** 100% bloqueado/inviável para **{regra_txt}** "
                        f"(APP sobreposta, declividade acima do limite ou fragmentos menores que {_fmt_pt(area_min_fragmento_ha)} ha)."
                    )
                elif area_inapta_ha >= 0.15:
                    partes_motivo = []
                    if area_app_sobreposta_ha >= 0.05:
                        partes_motivo.append(f"{_fmt_pt(area_app_sobreposta_ha)} ha de APP sobreposta")
                    if area_inapta_decl_ha >= 0.05:
                        partes_motivo.append(f"{_fmt_pt(area_inapta_decl_ha)} ha por declive/retalho")
                    motivo_str = f" ({' + '.join(partes_motivo)})" if partes_motivo else ""
                    alertas_talhoes.append(
                        f"**{nome_exib} ({cultura_nome} — {regra_txt}):** apenas **{_fmt_pt(area_apta_ha)} ha** de {_fmt_pt(tal['area_ha'])} ha "
                        f"são viáveis; **{_fmt_pt(area_inapta_ha)} ha** foram excluídos da conta{motivo_str}."
                    )
            else:
                geom_apta_m = poly_talhao_util
                geom_inapta_m = Polygon()
                area_apta_ha = area_util_pos_app_ha
                area_inapta_ha = area_app_sobreposta_ha
                regra_txt = obter_limite_declividade(cultura_nome, req_relevo)["rotulo"] + " (sem recorte)"
                if area_app_sobreposta_ha >= 0.15:
                    alertas_talhoes.append(
                        f"**{nome_exib} ({cultura_nome}):** **{_fmt_pt(area_app_sobreposta_ha)} ha** de zona de APP sobreposta foram descontados automaticamente."
                    )

            # Calcula Etapa 1 vs. Etapa 2 APENAS sobre a Área Apta!
            if area_apta_ha <= 0:
                ha_viavel = 0.0
                ha_expansao = 0.0
                et1_m, et2_m = Polygon(), Polygon()
            else:
                if limitar_etapa1 and inv_ha > 0:
                    ha_viavel = min(area_apta_ha, math.floor((orcamento_restante / inv_ha) * 100) / 100.0)
                    ha_viavel = max(0.0, ha_viavel)
                    orcamento_restante = max(0.0, orcamento_restante - (ha_viavel * inv_ha))
                else:
                    ha_viavel = area_apta_ha

                ha_expansao = max(0.0, round(area_apta_ha - ha_viavel, 2))
                et1_m, et2_m = fatiar_poligono_por_area(geom_apta_m, ha_viavel * 10_000.0, angulo_linhas)

            # Fator 3D calculado especificamente sobre a área que será de fato plantada
            info_rel_et1 = analisar_relevo_talhao(et1_m, dados_relevo, req_relevo) if (dados_relevo is not None and not et1_m.is_empty) else info_rel
            fator_3d_et1 = info_rel_et1["fator_3d"] if info_rel_et1 else 1.0

            linhas_m, qtd_mudas, _, _ = gerar_linhas_plantio(
                et1_m, esp_linha, esp_planta, angulo_linhas_tal, fator_3d=fator_3d_et1, max_linhas_tela=20
            )

            if eh_modo_croqui:
                # 3a. Zonas Inaptas / Excluídas (vermelho escuro suave + borda coral fina)
                if not geom_inapta_m.is_empty and area_inapta_ha >= 0.05:
                    _add_fill_layer(geom_inapta_m, "#EF5350", 0.24)
                    lons_in, lats_in = _extrair_bordas_wgs84(geom_inapta_m, to_wgs84)
                    if lons_in:
                        fig.add_trace(
                            _TraceMapa(
                                lon=lons_in,
                                lat=lats_in,
                                mode="lines",
                                line=dict(color="rgba(239, 83, 80, 0.85)", width=1.6),
                                name="Inviável p/ Cultura (Declive / Retalho)",
                                showlegend=(not legenda_inapta_mostrada),
                                hovertemplate=(
                                    f"<b>{nome_exib} — Área Inviável para {cultura_nome}</b><br>"
                                    f"Excluído da conta: {_fmt_pt(area_inapta_ha)} ha ({regra_txt})<extra></extra>"
                                ),
                            )
                        )
                    hlon, hlat = _pontos_hover_wgs84(geom_inapta_m, to_wgs84)
                    if hlon:
                        fig.add_trace(
                            _TraceMapa(
                                lon=hlon,
                                lat=hlat,
                                mode="markers",
                                marker=dict(size=14, color="#EF5350", opacity=0.01),
                                showlegend=False,
                                hovertemplate=(
                                    f"<b>{nome_exib} — Área Inviável para {cultura_nome}</b><br>"
                                    f"Excluído da conta: {_fmt_pt(area_inapta_ha)} ha ({regra_txt})<extra></extra>"
                                ),
                            )
                        )
                    legenda_inapta_mostrada = True

                # 3b. Etapa 1 (Apta e viável hoje — cor vibrante)
                if not et1_m.is_empty and ha_viavel > 0.02:
                    _add_fill_layer(et1_m, cor, 0.38)
                    lons_1, lats_1 = _extrair_bordas_wgs84(et1_m, to_wgs84)
                    if lons_1:
                        fig.add_trace(
                            _TraceMapa(
                                lon=lons_1,
                                lat=lats_1,
                                mode="lines",
                                line=dict(color=cor, width=2.8),
                                name=f"Etapa 1 • {nome_exib}: {cultura_nome} ({_fmt_pt(ha_viavel)} ha)",
                                hovertemplate=(
                                    f"<b>{nome_exib} — Etapa 1 (Apta)</b><br>Cultura: {cultura_nome}<br>"
                                    f"Implantado Ano 0: {_fmt_pt(ha_viavel)} ha (de {_fmt_pt(area_apta_ha)} ha aptos){hover_rel}<extra></extra>"
                                ),
                            )
                        )
                    hlon, hlat = _pontos_hover_wgs84(et1_m, to_wgs84)
                    if hlon:
                        fig.add_trace(
                            _TraceMapa(
                                lon=hlon,
                                lat=hlat,
                                mode="markers",
                                marker=dict(size=16, color=cor, opacity=0.01),
                                showlegend=False,
                                hovertemplate=(
                                    f"<b>{nome_exib} — Etapa 1 (Apta)</b><br>Cultura: {cultura_nome}<br>"
                                    f"Implantado Ano 0: {_fmt_pt(ha_viavel)} ha (de {_fmt_pt(area_apta_ha)} ha aptos){hover_rel}<extra></extra>"
                                ),
                            )
                        )

                # 3c. Etapa 2 (Apta, reservada para expansão — cinza claro)
                if not et2_m.is_empty and ha_expansao > 0.02:
                    _add_fill_layer(et2_m, "#E2E8F0", 0.22)
                    lons_2, lats_2 = _extrair_bordas_wgs84(et2_m, to_wgs84)
                    if lons_2:
                        fig.add_trace(
                            _TraceMapa(
                                lon=lons_2,
                                lat=lats_2,
                                mode="lines",
                                line=dict(color="#CBD5E1", width=1.8),
                                name="Etapa 2 • Expansão Apta (Cinza)",
                                showlegend=(not legenda_et2_mostrada),
                                hovertemplate=(
                                    f"<b>{nome_exib} — Etapa 2 (Expansão Apta)</b><br>Cultura: {cultura_nome}<br>"
                                    f"Área Restante Apta: {_fmt_pt(ha_expansao)} ha<extra></extra>"
                                ),
                            )
                        )
                    legenda_et2_mostrada = True

                # 3d. Linhas-guia limpas somente sobre Etapa 1 Apta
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
                            line=dict(color="rgba(255, 255, 255, 0.72)", width=1.15),
                            name=f"Direção Plantio ({nome_exib})",
                            showlegend=False,
                            hoverinfo="skip",
                        )
                    )

            txt_mudas = f"{qtd_mudas:,}".replace(",", ".") + f" {unidade_mudas}" if qtd_mudas > 0 else "0"
            if sombra_cfg and qtd_mudas > 0:
                _, qtd_sombra, _, _ = gerar_linhas_plantio(
                    et1_m, sombra_cfg["esp_linha"], sombra_cfg["esp_planta"], angulo_linhas_tal, fator_3d=fator_3d_et1
                )
                txt_mudas += " + " + f"{qtd_sombra:,}".replace(",", ".") + f" {sombra_cfg['unidade']}"

            linha_t = {
                "Zona / Polígono": nome_exib,
                "Cultura Alocada": cultura_nome,
                "Área Total (ha)": tal["area_ha"],
                "Área Apta (ha)": area_apta_ha,
                "Inviável / APP (ha)": area_inapta_ha,
                "Etapa 1 Ano 0 (ha)": round(ha_viavel, 2),
                "Etapa 2 Expansão (ha)": round(ha_expansao, 2),
                "Mudas / Plantas Est.": txt_mudas,
                "Investimento Etapa 1 (R$)": round(ha_viavel * inv_ha, 2),
            }
            if dados_relevo is not None:
                linha_t["Decliv. Média (%)"] = info_rel["decl_media"] if info_rel else 0.0
                linha_t["Face Solar"] = info_rel["face"] if info_rel else "-"
                linha_t["Regra de Relevo"] = regra_txt
            resumo_linhas.append(linha_t)

            if not et1_m.is_empty:
                itens_kml.append({
                    "nome": f"{nome_exib} - Etapa 1 Apta ({cultura_nome})",
                    "tipo": "etapa1",
                    "geom_m": et1_m,
                    "desc": f"Cultura: {cultura_nome} ({regra_txt}) | Área Apta Etapa 1: {_fmt_pt(ha_viavel)} ha | {txt_mudas}",
                })
            if not et2_m.is_empty and ha_expansao > 0.02:
                itens_kml.append({
                    "nome": f"{nome_exib} - Etapa 2 Expansão Apta ({cultura_nome})",
                    "tipo": "etapa2",
                    "geom_m": et2_m,
                    "desc": f"Expansão Apta: {cultura_nome} | Área: {_fmt_pt(ha_expansao)} ha",
                })
            if not geom_inapta_m.is_empty and area_inapta_ha >= 0.05:
                itens_kml.append({
                    "nome": f"{nome_exib} - Inviável ({cultura_nome})",
                    "tipo": "inapta",
                    "geom_m": geom_inapta_m,
                    "desc": f"Área excluída ({regra_txt}): {_fmt_pt(area_inapta_ha)} ha",
                })
            if linhas_m:
                itens_kml.append({
                    "nome": f"Linhas Guia - {nome_exib} ({cultura_nome})",
                    "tipo": "linhas",
                    "geom_m": MultiLineString(linhas_m),
                    "desc": f"Espaçamento real {_fmt_pt(esp_linha, 1)}m x {_fmt_pt(esp_planta, 1)}m | {txt_mudas}",
                })


    # 4. Modo 2: Curvas de Nível Suavizadas
    if dados_relevo is not None:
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

    # 5. Modo 3: Declividade em Manchas Contínuas Translúcidas (Verde / Amarelo / Vermelho — sem bolinhas!)
    if dados_relevo is not None and eh_modo_declive:
        faixas = gerar_poligonos_declividade(perim_m, dados_relevo)
        for chave, rotulo_f, cor_hex, opac in [
            ("suave", "Suave 0–20% (Mecanizável)", "#00C853", 0.42),
            ("declivoso", "Declivoso 20–45% (Conservacionista)", "#FFC107", 0.44),
            ("forte", "Forte >45% (Restrição / APP >45°)", "#F44336", 0.50),
        ]:
            geom_f = faixas[chave]
            if geom_f.is_empty or geom_f.area < 100.0:
                continue
            area_f_ha = geom_f.area / 10_000.0
            _add_fill_layer(geom_f, cor_hex, opac)
            lons_f, lats_f = _extrair_bordas_wgs84(geom_f, to_wgs84)
            fig.add_trace(
                _TraceMapa(
                    lon=lons_f,
                    lat=lats_f,
                    mode="lines",
                    line=dict(color=cor_hex, width=1.6),
                    name=f"{rotulo_f} ({_fmt_pt(area_f_ha)} ha)",
                    hovertemplate=f"<b>{rotulo_f}</b><br>Área no Perímetro: {_fmt_pt(area_f_ha)} ha<extra></extra>",
                )
            )
            hlon, hlat = _pontos_hover_wgs84(geom_f, to_wgs84)
            if hlon:
                fig.add_trace(
                    _TraceMapa(
                        lon=hlon,
                        lat=hlat,
                        mode="markers",
                        marker=dict(size=15, color=cor_hex, opacity=0.01),
                        showlegend=False,
                        hovertemplate=f"<b>{rotulo_f}</b><br>Área no Perímetro: {_fmt_pt(area_f_ha)} ha<extra></extra>",
                    )
                )

    cfg_mapa = dict(
        style="white-bg",
        layers=camadas_mapa,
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
            bgcolor="rgba(17, 24, 39, 0.84)",
            font=dict(color="#FFFFFF", size=11),
        ),
        margin=dict(l=0, r=0, t=44, b=0),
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


def _gerar_kmz_saida(itens_kml: list[dict], to_wgs84) -> bytes:
    """Empacota os talhões recortados (aptos e inaptos), curvas de nível e linhas-guia em .kmz para o Google Earth."""
    estilos = {
        "perimetro": ("ff35d8fd", "00ffffff", "3"),
        "infra": ("ff0098ff", "660098ff", "2"),
        "app": ("ff6abb66", "70327d2e", "2.2"),
        "etapa1": ("ff53c800", "6653c800", "2.5"),
        "etapa1_b": ("ffffb000", "66ffb000", "2.5"),
        "etapa2": ("ffe1d5cb", "33e1d5cb", "1.8"),
        "inapta": ("cc5053ef", "405053ef", "1.6"),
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
                coords_ext = " ".join(f"{x:.6f},{y:.6f},0" for x, y in p.exterior.coords)
                inners_xml = ""
                for hole in p.interiors:
                    coords_in = " ".join(f"{x:.6f},{y:.6f},0" for x, y in hole.coords)
                    inners_xml += f"<innerBoundaryIs><LinearRing><coordinates>{coords_in}</coordinates></LinearRing></innerBoundaryIs>"
                suf = "" if len(polys) == 1 else f" ({idx_g + 1})"
                partes_xml.append(
                    f"<Placemark><name>{nome_esc}{suf}</name><description>{desc_esc}</description>"
                    f"<styleUrl>#{st_ref}</styleUrl>"
                    f"<Polygon><outerBoundaryIs><LinearRing><coordinates>{coords_ext}</coordinates></LinearRing></outerBoundaryIs>{inners_xml}</Polygon>"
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
