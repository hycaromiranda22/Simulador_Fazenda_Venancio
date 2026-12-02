import html
import io
import math
import zipfile
import xml.etree.ElementTree as ET
import pandas as pd
import plotly.graph_objects as go
from shapely import affinity
from shapely.geometry import LineString, MultiLineString, MultiPolygon, Polygon, box
from shapely.ops import transform, unary_union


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


# region Fatiamento Espacial (Etapa 1 vs. Etapa 2) e Linhas de Plantio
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
) -> tuple[list[LineString], int, float]:
    """Gera renques paralelos dentro da área útil do talhão e calcula a quantidade de mudas (+5% replantio)."""
    if talhao_m.is_empty or talhao_m.area <= 0 or esp_linha <= 0 or esp_planta <= 0:
        return [], 0, 0.0

    area_util = talhao_m.buffer(-bordadura_m)
    if area_util.is_empty or area_util.area <= 0:
        area_util = talhao_m.buffer(-1.0)
    if area_util.is_empty:
        return [], 0, 0.0

    centro = area_util.centroid
    rot = affinity.rotate(area_util, -angulo_graus, origin=centro)
    minx, miny, maxx, maxy = rot.bounds

    segmentos_rot = []
    comprimento_m = 0.0
    y = miny + (esp_linha * 0.5)
    # Limita a no máximo 450 linhas por talhão para manter renderização instantânea no navegador
    passo_visual = esp_linha
    n_linhas_est = (maxy - miny) / esp_linha if esp_linha > 0 else 0
    fator_amostra = 1
    if n_linhas_est > 450:
        fator_amostra = math.ceil(n_linhas_est / 450)
        passo_visual = esp_linha * fator_amostra

    while y <= maxy:
        corte = LineString([(minx - 5, y), (maxx + 5, y)]).intersection(rot)
        if not corte.is_empty:
            comprimento_m += corte.length * fator_amostra
            if isinstance(corte, LineString):
                segmentos_rot.append(corte)
            elif isinstance(corte, MultiLineString):
                segmentos_rot.extend(list(corte.geoms))
        y += passo_visual

    linhas_m = [affinity.rotate(seg, angulo_graus, origin=centro) for seg in segmentos_rot]
    qtd_mudas = int(math.ceil((comprimento_m / esp_planta) * 1.05))
    return linhas_m, qtd_mudas, round(comprimento_m, 1)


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


# region Montagem do Croqui Espacial + Mapa Satélite + Exportação KMZ
def processar_croqui_fazenda(
    poligonos: list[dict],
    alocacoes_talhoes: dict[str, dict],
    cap_fin_ano0: float,
    limitar_etapa1: bool,
    angulo_linhas: float = 25.0,
) -> dict:
    """Cruza os polígonos do KMZ com as culturas selecionadas e o orçamento da Etapa 1."""
    if not poligonos:
        return {"resumo_df": pd.DataFrame(), "fig": go.Figure(), "kmz_bytes": b"", "area_remanescente_ha": 0.0}

    to_wgs84 = poligonos[0]["to_wgs84"]
    lon0, lat0 = poligonos[0]["lon0"], poligonos[0]["lat0"]

    perimetros = [p for p in poligonos if p["papel"] == "Perímetro Total"]
    infras = [p for p in poligonos if p["papel"] == "Infraestrutura / Terreiro"]
    apps = [p for p in poligonos if p["papel"] == "APP / Reserva"]
    talhoes = [p for p in poligonos if p["papel"] == "Talhão Produtivo"]

    # Área remanescente (Mata / Pasto nativo / Não alocada dentro do perímetro total)
    area_remanescente_ha = 0.0
    geom_remanescente_m = Polygon()
    if perimetros:
        perim_m = unary_union([p["poly_m"] for p in perimetros])
        ocupados = [p["poly_m"] for p in (talhoes + infras + apps)]
        if ocupados:
            geom_remanescente_m = perim_m.difference(unary_union(ocupados))
        else:
            geom_remanescente_m = perim_m
        area_remanescente_ha = round(max(0.0, geom_remanescente_m.area / 10_000.0), 2)

    orcamento_restante = float(cap_fin_ano0)
    cores_talhoes = ["#00BCD4", "#EF5350", "#AB47BC", "#26A69A", "#42A5F5", "#EC407A"]

    fig = go.Figure()
    resumo_linhas = []
    itens_kml = []

    # 1. Desenha Perímetro Total da Fazenda (contorno amarelo)
    for idx_p, p in enumerate(perimetros):
        for lons, lats in _extrair_aneis_wgs84(p["poly_m"], to_wgs84):
            fig.add_trace(
                go.Scattermapbox(
                    lon=lons,
                    lat=lats,
                    mode="lines",
                    line=dict(color="#FDD835", width=3.5),
                    name=f"Perímetro Fazenda ({p['area_ha']:.2f} ha)",
                    showlegend=(idx_p == 0),
                    hovertemplate=f"<b>{p['nome']}</b><br>Área Total: {p['area_ha']:.2f} ha<extra></extra>",
                )
            )
        itens_kml.append({"nome": p["nome"], "tipo": "perimetro", "geom_m": p["poly_m"], "desc": f"Área Total: {p['area_ha']:.2f} ha"})

    # 2. Desenha Infraestrutura / Terreiro e Secagem (laranja)
    for idx_i, inf in enumerate(infras):
        for lons, lats in _extrair_aneis_wgs84(inf["poly_m"], to_wgs84):
            fig.add_trace(
                go.Scattermapbox(
                    lon=lons,
                    lat=lats,
                    mode="lines",
                    fill="toself",
                    fillcolor="rgba(255, 152, 0, 0.42)",
                    line=dict(color="#FF9800", width=2.5),
                    name=f"Terreiro & Secagem ({inf['area_ha']:.2f} ha)",
                    showlegend=(idx_i == 0),
                    hovertemplate=f"<b>{inf['nome']}</b><br>Infraestrutura: {inf['area_ha']:.2f} ha<extra></extra>",
                )
            )
        resumo_linhas.append({
            "Zona / Polígono": inf["nome"],
            "Classificação": "Infraestrutura / Terreiro",
            "Cultura Alocada": "Terreiro, Secagem & Armazenagem",
            "Área Zona (ha)": inf["area_ha"],
            "Etapa 1 Ano 0 (ha)": inf["area_ha"],
            "Etapa 2 Expansão (ha)": 0.0,
            "Mudas / Plantas Est.": "-",
            "Investimento Etapa 1 (R$)": 0.0,
        })
        itens_kml.append({"nome": inf["nome"], "tipo": "infra", "geom_m": inf["poly_m"], "desc": f"Infraestrutura ({inf['area_ha']:.2f} ha)"})

    # 3. Processa cada Talhão Produtivo
    for idx_t, tal in enumerate(talhoes):
        cor = cores_talhoes[idx_t % len(cores_talhoes)]
        cfg_t = alocacoes_talhoes.get(tal["nome"], {})
        cultura_nome = cfg_t.get("cultura", "(Não plantado)")
        inv_ha = float(cfg_t.get("inv_ha", 0.0))
        esp_linha = float(cfg_t.get("esp_linha", 3.0))
        esp_planta = float(cfg_t.get("esp_planta", 2.0))
        unidade_mudas = cfg_t.get("unidade", "mudas")
        sombra_cfg = cfg_t.get("sombra")

        if cultura_nome == "(Não plantado)":
            for lons, lats in _extrair_aneis_wgs84(tal["poly_m"], to_wgs84):
                fig.add_trace(
                    go.Scattermapbox(
                        lon=lons,
                        lat=lats,
                        mode="lines",
                        fill="toself",
                        fillcolor="rgba(158, 158, 158, 0.22)",
                        line=dict(color=cor, width=2),
                        name=f"{tal['nome']} ({tal['area_ha']:.2f} ha — Livre)",
                        hovertemplate=f"<b>{tal['nome']}</b><br>Área: {tal['area_ha']:.2f} ha (Sem cultura selecionada)<extra></extra>",
                    )
                )
            resumo_linhas.append({
                "Zona / Polígono": tal["nome"],
                "Classificação": "Talhão Produtivo",
                "Cultura Alocada": "Não selecionada",
                "Área Zona (ha)": tal["area_ha"],
                "Etapa 1 Ano 0 (ha)": 0.0,
                "Etapa 2 Expansão (ha)": tal["area_ha"],
                "Mudas / Plantas Est.": "0",
                "Investimento Etapa 1 (R$)": 0.0,
            })
            continue

        if limitar_etapa1 and inv_ha > 0:
            ha_viavel = min(tal["area_ha"], math.floor((orcamento_restante / inv_ha) * 100) / 100.0)
            ha_viavel = max(0.0, ha_viavel)
            orcamento_restante = max(0.0, orcamento_restante - (ha_viavel * inv_ha))
        else:
            ha_viavel = tal["area_ha"]

        ha_expansao = max(0.0, round(tal["area_ha"] - ha_viavel, 2))
        et1_m, et2_m = fatiar_poligono_por_area(tal["poly_m"], ha_viavel * 10_000.0, angulo_linhas)

        # Desenha Etapa 1 (preenchido)
        for idx_a, (lons, lats) in enumerate(_extrair_aneis_wgs84(et1_m, to_wgs84)):
            fig.add_trace(
                go.Scattermapbox(
                    lon=lons,
                    lat=lats,
                    mode="lines",
                    fill="toself",
                    fillcolor=_hex_para_rgba(cor, 0.36),
                    line=dict(color=cor, width=2.5),
                    name=f"{tal['nome']} • {cultura_nome} ({ha_viavel:.2f} ha)",
                    showlegend=(idx_a == 0),
                    hovertemplate=(
                        f"<b>{tal['nome']} — Etapa 1</b><br>Cultura: {cultura_nome}<br>"
                        f"Área Implantada: {ha_viavel:.2f} ha<extra></extra>"
                    ),
                )
            )

        # Desenha Etapa 2 (expansão futura, borda tracejada/transparente)
        if not et2_m.is_empty and ha_expansao > 0.02:
            for idx_b, (lons, lats) in enumerate(_extrair_aneis_wgs84(et2_m, to_wgs84)):
                fig.add_trace(
                    go.Scattermapbox(
                        lon=lons,
                        lat=lats,
                        mode="lines",
                        fill="toself",
                        fillcolor="rgba(255, 255, 255, 0.10)",
                        line=dict(color=cor, width=1.8),
                        name=f"{tal['nome']} • Expansão Etapa 2 ({ha_expansao:.2f} ha)",
                        showlegend=(idx_b == 0),
                        hovertemplate=(
                            f"<b>{tal['nome']} — Etapa 2 (Expansão)</b><br>Cultura: {cultura_nome}<br>"
                            f"Área Restante: {ha_expansao:.2f} ha<extra></extra>"
                        ),
                    )
                )

        # Gera linhas de plantio dentro da Etapa 1
        linhas_m, qtd_mudas, _ = gerar_linhas_plantio(et1_m, esp_linha, esp_planta, angulo_linhas)
        if linhas_m:
            all_lons, all_lats = [], []
            for seg in linhas_m:
                seg_wgs = transform(to_wgs84, seg)
                xs, ys = seg_wgs.xy
                all_lons.extend(list(xs) + [None])
                all_lats.extend(list(ys) + [None])

            fig.add_trace(
                go.Scattermapbox(
                    lon=all_lons,
                    lat=all_lats,
                    mode="lines",
                    line=dict(color="#FFFFFF", width=1.1),
                    opacity=0.78,
                    name=f"Linhas {cultura_nome} ({esp_linha}m × {esp_planta}m)",
                    hoverinfo="skip",
                )
            )

        txt_mudas = f"{qtd_mudas:,}".replace(",", ".") + f" {unidade_mudas}"
        if sombra_cfg:
            _, qtd_sombra, _ = gerar_linhas_plantio(
                et1_m, sombra_cfg["esp_linha"], sombra_cfg["esp_planta"], angulo_linhas
            )
            txt_mudas += " + " + f"{qtd_sombra:,}".replace(",", ".") + f" {sombra_cfg['unidade']}"

        resumo_linhas.append({
            "Zona / Polígono": tal["nome"],
            "Classificação": "Talhão Produtivo",
            "Cultura Alocada": cultura_nome,
            "Área Zona (ha)": tal["area_ha"],
            "Etapa 1 Ano 0 (ha)": round(ha_viavel, 2),
            "Etapa 2 Expansão (ha)": round(ha_expansao, 2),
            "Mudas / Plantas Est.": txt_mudas,
            "Investimento Etapa 1 (R$)": round(ha_viavel * inv_ha, 2),
        })

        if not et1_m.is_empty:
            itens_kml.append({
                "nome": f"{tal['nome']} - Etapa 1 ({cultura_nome})",
                "tipo": "etapa1",
                "geom_m": et1_m,
                "desc": f"Cultura: {cultura_nome} | Área: {ha_viavel:.2f} ha | {txt_mudas}",
            })
        if not et2_m.is_empty and ha_expansao > 0.02:
            itens_kml.append({
                "nome": f"{tal['nome']} - Etapa 2 Expansão ({cultura_nome})",
                "tipo": "etapa2",
                "geom_m": et2_m,
                "desc": f"Expansão Futura: {cultura_nome} | Área: {ha_expansao:.2f} ha",
            })
        if linhas_m:
            itens_kml.append({
                "nome": f"Linhas Plantio - {tal['nome']} ({cultura_nome})",
                "tipo": "linhas",
                "geom_m": MultiLineString(linhas_m),
                "desc": f"Espaçamento {esp_linha}m x {esp_planta}m | {txt_mudas}",
            })

    fig.update_layout(
        height=610,
        mapbox=dict(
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
        ),
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.01,
            xanchor="left",
            x=0,
            bgcolor="rgba(17, 24, 39, 0.78)",
            font=dict(color="#FFFFFF", size=11),
        ),
        margin=dict(l=0, r=0, t=45, b=0),
    )

    kmz_bytes = _gerar_kmz_saida(itens_kml, to_wgs84)
    return {
        "resumo_df": pd.DataFrame(resumo_linhas),
        "fig": fig,
        "kmz_bytes": kmz_bytes,
        "area_remanescente_ha": area_remanescente_ha,
    }


def _hex_para_rgba(hex_cor: str, alfa: float) -> str:
    h = hex_cor.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return f"rgba({r}, {g}, {b}, {alfa})"


def _gerar_kmz_saida(itens_kml: list[dict], to_wgs84) -> bytes:
    """Empacota os talhões recortados e as linhas de plantio em um arquivo .kmz pronto para o Google Earth."""
    estilos = {
        "perimetro": ("ff35d8fd", "00ffffff", "3"),
        "infra": ("ff0098ff", "660098ff", "2"),
        "etapa1": ("ffd4bc00", "66d4bc00", "2.5"),
        "etapa2": ("ff5053ef", "265053ef", "1.5"),
        "linhas": ("ffffffff", "00ffffff", "1"),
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
