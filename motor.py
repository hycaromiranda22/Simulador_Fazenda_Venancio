import html
import io
import math
import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
import pandas as pd


# region Leitura e Conversão de Dados da Planilha
def to_float(valor) -> float:
    if valor is None or valor == "":
        return 0.0
    if isinstance(valor, (int, float)):
        return float(valor)
    txt = str(valor).strip().replace("R$", "").strip()
    if txt in ("-", "–", "—", "N/A", "n/a"):
        return 0.0
    eh_pct = txt.endswith("%")
    txt = txt.rstrip("%").strip()
    if "," in txt and "." in txt:
        txt = txt.replace(".", "").replace(",", ".")
    elif "," in txt:
        txt = txt.replace(",", ".")
    try:
        num = float(txt)
        return num / 100.0 if eh_pct else num
    except ValueError:
        return 0.0


def fmt_br(valor: float, casas: int = 2, sufixo: str = "") -> str:
    texto = f"{valor:,.{casas}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{texto}{sufixo}"


def _linhas_bb_padrao() -> list[dict]:
    return [
        {"linha": "PRONAF B (Microcrédito Rural)", "criterio": "Renda até R$ 50.000/ano", "teto": 60_000.0, "taxa_custeio": 0.005, "taxa_inv": 0.005, "carencia": 3, "prazo": 5},
        {"linha": "PRONAF Orgânico / Agroecológico", "criterio": "Cultivo orgânico ou agroecológico", "teto": 500_000.0, "taxa_custeio": 0.01, "taxa_inv": 0.02, "carencia": 3, "prazo": 10},
        {"linha": "PRONAF Mais Alimentos (Convencional)", "criterio": "CAF ativo e renda até R$ 500.000/ano", "teto": 500_000.0, "taxa_custeio": 0.055, "taxa_inv": 0.05, "carencia": 3, "prazo": 8},
        {"linha": "PRONAMP (Médio Produtor)", "criterio": "Renda bruta até R$ 3.500.000/ano", "teto": 3_500_000.0, "taxa_custeio": 0.09, "taxa_inv": 0.115, "carencia": 3, "prazo": 8},
        {"linha": "PROIRRIGA (Irrigação & Infraestrutura)", "criterio": "Irrigação e reservação de água", "teto": 3_000_000.0, "taxa_custeio": 0.0, "taxa_inv": 0.115, "carencia": 3, "prazo": 10},
        {"linha": "FUNCAFÉ (Específico para Cafeicultura)", "criterio": "Cafeicultores e cooperativas", "teto": 2_000_000.0, "taxa_custeio": 0.115, "taxa_inv": 0.115, "carencia": 2, "prazo": 8},
        {"linha": "DEMAIS PRODUTORES (Empresarial)", "criterio": "Renda bruta acima de R$ 3.500.000/ano", "teto": 5_000_000.0, "taxa_custeio": 0.125, "taxa_inv": 0.125, "carencia": 2, "prazo": 8},
    ]


def carregar_dados(fonte_xlsx):
    """Carrega dados a partir de um caminho (str) ou arquivo enviado (BytesIO/UploadedFile)."""
    wb = openpyxl.load_workbook(fonte_xlsx, data_only=True)

    # 1. Base de Culturas (lê dinamicamente da linha 5 até a última preenchida)
    ws_b = wb["Base de Culturas"]
    culturas = []
    for r in range(5, ws_b.max_row + 1):
        nome = ws_b.cell(r, 2).value
        if not nome:
            continue
        nome_limpo = str(nome).strip()
        if not nome_limpo or nome_limpo.upper().startswith(("MÉDIA", "MEDIA", "TOTAL")):
            continue
        culturas.append({
            "id": ws_b.cell(r, 1).value,
            "cultura": nome_limpo,
            "inv_ha": to_float(ws_b.cell(r, 4).value),
            "fluxo_ha": to_float(ws_b.cell(r, 5).value),
            "vpl6_ha": to_float(ws_b.cell(r, 6).value),
            "tir": to_float(ws_b.cell(r, 8).value),
            "payback": to_float(ws_b.cell(r, 9).value),
            "rbc": to_float(ws_b.cell(r, 10).value),
            "mdo_pico": to_float(ws_b.cell(r, 11).value),
            "agroind": str(ws_b.cell(r, 13).value or "Não").strip(),
            "relevo": str(ws_b.cell(r, 15).value or "").strip(),
            "r_preco": str(ws_b.cell(r, 16).value or "Baixo").strip(),
            "r_prod": str(ws_b.cell(r, 17).value or "Baixo").strip(),
            "r_com": str(ws_b.cell(r, 18).value or "Baixo").strip(),
            "amb": to_float(ws_b.cell(r, 19).value),
            "soc": to_float(ws_b.cell(r, 20).value),
        })

    # 2. Base de Consórcios (lê dinamicamente da linha 4 até a última preenchida)
    ws_c = wb["Base de Consórcios"]
    consorcios = []
    for r in range(4, ws_c.max_row + 1):
        nome = ws_c.cell(r, 2).value
        if not nome:
            continue
        nome_limpo = str(nome).strip()
        if not nome_limpo or nome_limpo.upper().startswith(("MÉDIA", "MEDIA", "TOTAL")):
            continue
        consorcios.append({
            "id": ws_c.cell(r, 1).value,
            "consorcio": nome_limpo,
            "cultura_a": str(ws_c.cell(r, 16).value or "").strip(),
            "pct_a": to_float(ws_c.cell(r, 17).value),
            "cultura_b": str(ws_c.cell(r, 18).value or "").strip(),
            "pct_b": to_float(ws_c.cell(r, 19).value),
            "sinergia_inv": to_float(ws_c.cell(r, 20).value),
        })

    # 3. Tabela de Linhas de Crédito Plano Safra (BB)
    linhas_bb = []
    if "Plano Safra (BB)" in wb.sheetnames:
        ws_ps = wb["Plano Safra (BB)"]
        for r in range(6, 15):
            nome_linha = ws_ps.cell(r, 1).value
            if not nome_linha:
                break
            nome_str = str(nome_linha).strip()
            if nome_str.startswith(("2.", "Parâmetro", "SIMULADOR")):
                break
            teto_val = to_float(ws_ps.cell(r, 3).value)
            taxa_inv_val = to_float(ws_ps.cell(r, 5).value)
            if teto_val <= 0 or taxa_inv_val > 1.0:
                continue
            linhas_bb.append({
                "linha": nome_str,
                "criterio": str(ws_ps.cell(r, 2).value or "").strip(),
                "teto": teto_val,
                "taxa_custeio": to_float(ws_ps.cell(r, 4).value),
                "taxa_inv": taxa_inv_val,
                "carencia": int(round(to_float(ws_ps.cell(r, 6).value))),
                "prazo": max(1, int(round(to_float(ws_ps.cell(r, 7).value)))),
            })
    if not linhas_bb:
        linhas_bb = _linhas_bb_padrao()

    # 4. Parâmetros Iniciais do Produtor & Inventário Hídrico
    outorga_m3h = 2250.0
    if "Inventário & Patrimônio" in wb.sheetnames:
        ws_inv = wb["Inventário & Patrimônio"]
        val_out = to_float(ws_inv["D32"].value)
        if val_out > 0:
            outorga_m3h = val_out

    padroes = {
        "area_suave": 7.0, "area_decl": 18.0, "cap_prop": 100_000.0,
        "garantia": 675_000.0, "tma": 10.0, "risco": "Conservador",
        "max_payback": 5.0, "mdo_fixa": 10.0, "aceita_agroind": False,
        "p_econ": 10, "p_amb": 10, "p_soc": 1,
        "meta_vpl": 50_000.0, "meta_tir": 10.0, "meta_rbc": 1.30, "teto_mdo": 1.50,
        "renda_agro": 280_000.0, "renda_nao_agro": 20_000.0,
        "modulos_fiscais": 2.5, "caf": True, "doc_regular": True,
        "sistema": "Convencional", "prazo": 8, "carencia": 2,
    }
    if "Painel do Produtor" in wb.sheetnames:
        ws_p = wb["Painel do Produtor"]
        padroes["area_suave"] = to_float(ws_p["C6"].value) or 7.0
        padroes["area_decl"] = to_float(ws_p["C7"].value) or 18.0
        padroes["cap_prop"] = to_float(ws_p["C9"].value)
        padroes["garantia"] = to_float(ws_p["C10"].value)
        tma_plan = to_float(ws_p["C11"].value)
        if tma_plan > 0:
            padroes["tma"] = round(tma_plan * 100, 2)
        risco_plan = str(ws_p["C12"].value or "").strip()
        if risco_plan in ("Conservador", "Moderado", "Arrojado"):
            padroes["risco"] = risco_plan
        pb_plan = to_float(ws_p["C13"].value)
        if pb_plan > 0:
            padroes["max_payback"] = pb_plan
        mdo_plan = to_float(ws_p["C14"].value)
        if mdo_plan >= 0:
            padroes["mdo_fixa"] = mdo_plan
        agro_plan = str(ws_p["C15"].value or "").strip().lower()
        padroes["aceita_agroind"] = agro_plan in ("sim", "yes", "true", "1")

        if ws_p["G6"].value is not None:
            padroes["p_econ"] = int(round(to_float(ws_p["G6"].value)))
        if ws_p["G7"].value is not None:
            padroes["p_amb"] = int(round(to_float(ws_p["G7"].value)))
        if ws_p["G8"].value is not None:
            padroes["p_soc"] = int(round(to_float(ws_p["G8"].value)))

        if ws_p["G12"].value is not None:
            padroes["meta_vpl"] = to_float(ws_p["G12"].value)
        if ws_p["G13"].value is not None:
            padroes["meta_tir"] = round(to_float(ws_p["G13"].value) * 100, 2)
        if ws_p["G14"].value is not None:
            padroes["meta_rbc"] = to_float(ws_p["G14"].value)
        if ws_p["G15"].value is not None:
            padroes["teto_mdo"] = to_float(ws_p["G15"].value)

        if ws_p["K6"].value is not None:
            padroes["renda_agro"] = to_float(ws_p["K6"].value)
        if ws_p["K7"].value is not None:
            padroes["renda_nao_agro"] = to_float(ws_p["K7"].value)
        if ws_p["K9"].value is not None:
            padroes["modulos_fiscais"] = to_float(ws_p["K9"].value) or 2.5
        padroes["caf"] = str(ws_p["K10"].value or "Sim").strip().lower() in ("sim", "yes", "true", "1")
        padroes["doc_regular"] = str(ws_p["K11"].value or "Sim").strip().lower() in ("sim", "yes", "true", "1")
        sist_plan = str(ws_p["K12"].value or "").strip()
        if sist_plan in ("Convencional", "Orgânico / Agroecológico"):
            padroes["sistema"] = sist_plan
        pz_plan = int(round(to_float(ws_p["K13"].value)))
        if pz_plan > 0:
            padroes["prazo"] = pz_plan

    dados_fazenda = {
        "outorga_m3h": outorga_m3h,
        "linhas_bb": linhas_bb,
        "padroes": padroes,
    }
    return culturas, consorcios, dados_fazenda
# endregion


# region Enquadramento Dinâmico Plano Safra (BB) & Auditoria de Relevo
def _buscar_linha_bb(linhas_bb: list[dict], termo: str) -> dict:
    termo_up = termo.upper()
    for item in linhas_bb:
        if termo_up in item["linha"].upper():
            return item
    return linhas_bb[0]


def resolver_enquadramento_bb(cfg: dict, linhas_bb: list[dict]) -> dict:
    """Resolve enquadramento automático ou linha escolhida manualmente, puxando teto, juros, carência e prazo da planilha."""
    renda_agro = cfg.get("renda_agro", cfg.get("renda", 0.0))
    renda_nao_agro = cfg.get("renda_nao_agro", 0.0)
    renda_total = renda_agro + renda_nao_agro
    pct_agro = (renda_agro / renda_total * 100.0) if renda_total > 0 else 100.0

    elegivel_pronaf = (
        renda_total <= 500_000.0
        and pct_agro >= 50.0
        and cfg["modulos_fiscais"] <= 4.0
        and cfg["caf"]
        and cfg["doc_regular"]
    )

    motivo_desenq = ""
    if not elegivel_pronaf:
        razoes = []
        if renda_total > 500_000.0:
            razoes.append("renda total > R$ 500 mil")
        if renda_total > 0 and pct_agro < 50.0:
            razoes.append(f"renda agro {pct_agro:.0f}% (< 50%)")
        if cfg["modulos_fiscais"] > 4.0:
            razoes.append("> 4 módulos fiscais")
        if not cfg["caf"]:
            razoes.append("sem CAF ativo")
        if not cfg["doc_regular"]:
            razoes.append("pendência CAR/ITR/CCIR")
        motivo_desenq = ", ".join(razoes)

    escolha = cfg.get("linha_credito", "Automático pelo Perfil")
    if escolha and escolha != "Automático pelo Perfil":
        linha_obj = _buscar_linha_bb(linhas_bb, escolha)
        enquadramento = linha_obj["linha"]
    else:
        if elegivel_pronaf:
            if renda_total <= 50_000.0:
                linha_obj = _buscar_linha_bb(linhas_bb, "PRONAF B")
            elif cfg["sistema"] == "Orgânico / Agroecológico":
                linha_obj = _buscar_linha_bb(linhas_bb, "PRONAF ORGÂNICO")
            else:
                linha_obj = _buscar_linha_bb(linhas_bb, "PRONAF MAIS ALIMENTOS")
            enquadramento = f"PRONAF — {linha_obj['linha'].split('(')[0].strip()}"
        elif renda_total <= 3_500_000.0:
            linha_obj = _buscar_linha_bb(linhas_bb, "PRONAMP")
            enquadramento = "PRONAMP — Médio Produtor"
        else:
            linha_obj = _buscar_linha_bb(linhas_bb, "DEMAIS PRODUTORES")
            enquadramento = "Demais Produtores (Livre)"

    teto_bruto = linha_obj["teto"]
    limite_usado = cfg.get("limite_usado", 0.0)
    teto_disponivel = max(0.0, teto_bruto - limite_usado)

    garantia_bruta = cfg["garantia"]
    dividas_garantia = cfg.get("dividas_garantia", 0.0)
    garantia_liquida = max(0.0, garantia_bruta - dividas_garantia)

    mod_garantia = cfg.get("modalidade_garantia", "Hipoteca / Alienação (130%)")
    if "Avalista" in mod_garantia or "Fundo" in mod_garantia:
        limite_garantia = teto_disponivel
        credito_disponivel = teto_disponivel
        gargalo = "Teto da linha (Avalista / Fundo)" if credito_disponivel > 0 else "Limite da safra esgotado"
    else:
        limite_garantia = garantia_liquida / 1.3
        credito_disponivel = min(teto_disponivel, limite_garantia)
        if credito_disponivel <= 0:
            gargalo = "Sem garantia líquida ou limite esgotado"
        elif teto_disponivel <= limite_garantia:
            gargalo = "Teto disponível da linha"
        else:
            gargalo = "Garantia real líquida (1,3x)"

    return {
        "enquadramento": enquadramento,
        "linha_obj": linha_obj,
        "teto_bruto": teto_bruto,
        "teto_linha": teto_disponivel,
        "taxa_bb": linha_obj["taxa_inv"],
        "carencia_padrao": linha_obj["carencia"],
        "prazo_padrao": linha_obj["prazo"],
        "garantia_liquida": garantia_liquida,
        "credito_disponivel": credito_disponivel,
        "gargalo_credito": gargalo,
        "renda_total": renda_total,
        "pct_agro": pct_agro,
        "elegivel_pronaf": elegivel_pronaf,
        "motivo_desenq": motivo_desenq,
    }


def avaliar_relevo(alocacoes: list[tuple[dict, float]], area_suave: float, area_decl: float) -> tuple[str, list[str]]:
    """Verifica se culturas exclusivas de relevo suave estão invadindo área declivosa (>20%) ou excedendo a área total."""
    area_total = area_suave + area_decl
    ha_total_alocado = sum(ha for _, ha in alocacoes)
    ha_so_suave = 0.0
    culturas_suave = []

    for c, ha in alocacoes:
        if ha <= 0:
            continue
        rel = c.get("relevo", "")
        if ("Suave" in rel) and ("Declivoso" not in rel):
            ha_so_suave += ha
            culturas_suave.append(c["cultura"])

    alertas = []
    if ha_total_alocado > area_total + 0.05:
        excesso_tot = ha_total_alocado - area_total
        alertas.append(f"Área alocada ({fmt_br(ha_total_alocado, 1)} ha) excede a fazenda em {fmt_br(excesso_tot, 1)} ha.")
    if ha_so_suave > area_suave + 0.05:
        excesso_suave = ha_so_suave - area_suave
        nomes = ", ".join(dict.fromkeys(culturas_suave))
        alertas.append(
            f"Relevo: {nomes} exige(m) área suave (0–20%), mas faltam {fmt_br(excesso_suave, 1)} ha planos "
            f"(invade área declivosa — risco de erosão)."
        )

    if not alertas:
        return "Adequado ao relevo", []
    return "Alerta de Relevo/Área", alertas
# endregion


# region Matemática Financeira e Fluxo de Caixa (10 Anos)
def calcular_pmt(taxa: float, prazo: int, valor: float) -> float:
    if valor <= 0 or prazo <= 0:
        return 0.0
    if taxa == 0:
        return valor / prazo
    return valor * (taxa * (1 + taxa) ** prazo) / ((1 + taxa) ** prazo - 1)


def gerar_fluxo_10_anos(
    cap_prop_alocado: float,
    financiamento: float,
    taxa: float,
    prazo: int,
    carencia: int,
    fluxo_maturidade: float,
    payback_ref: float,
) -> pd.DataFrame:
    """Projeta caixa operacional, serviço da dívida (com carência) e caixa acumulado (Anos 0 a 10)."""
    carencia_efetiva = min(max(0, carencia), max(0, prazo - 1)) if financiamento > 0 else 0
    prazo_amort = max(1, prazo - carencia_efetiva)
    pmt_amort = calcular_pmt(taxa, prazo_amort, financiamento)

    anos_mat = max(1, int(round(payback_ref)))
    linhas = []
    acumulado = 0.0

    for ano in range(0, 11):
        if ano == 0:
            fluxo_op = -cap_prop_alocado
            servico_divida = 0.0
        else:
            if ano >= anos_mat:
                fator_mat = 1.0
            else:
                fator_mat = (ano / (anos_mat + 1)) * 0.85
            fluxo_op = fluxo_maturidade * fator_mat

            if financiamento <= 0 or ano > prazo:
                servico_divida = 0.0
            elif ano <= carencia_efetiva:
                servico_divida = financiamento * taxa
            else:
                servico_divida = pmt_amort

        saldo_ano = fluxo_op - servico_divida
        acumulado += saldo_ano
        linhas.append({
            "Ano": f"Ano {ano}",
            "ano_num": ano,
            "Fluxo Operacional (R$)": round(fluxo_op, 2),
            "Parcela / Juros BB (R$)": round(servico_divida, 2),
            "Saldo Líquido (R$)": round(saldo_ano, 2),
            "Caixa Acumulado (R$)": round(acumulado, 2),
        })

    return pd.DataFrame(linhas)
# endregion


# region Motor Principal de Simulação
def simular(culturas, consorcios, cfg: dict, dados_fazenda: dict | None = None):
    dados_fazenda = dados_fazenda or {}
    outorga_m3h = dados_fazenda.get("outorga_m3h", 2250.0)
    linhas_bb = dados_fazenda.get("linhas_bb") or _linhas_bb_padrao()

    # Pesos ESG (trava 1/3 se todos zerados)
    soma_p = cfg["p_econ"] + cfg["p_amb"] + cfg["p_soc"]
    trava_esg = soma_p <= 0
    if trava_esg:
        w_econ = w_amb = w_soc = 1 / 3
    else:
        w_econ = cfg["p_econ"] / soma_p
        w_amb = cfg["p_amb"] / soma_p
        w_soc = cfg["p_soc"] / soma_p

    # Enquadramento Plano Safra (BB) dinâmico da planilha
    bb = resolver_enquadramento_bb(cfg, linhas_bb)
    enquadramento = bb["enquadramento"]
    teto_linha = bb["teto_linha"]
    taxa_bb = bb["taxa_bb"]
    credito_disponivel = bb["credito_disponivel"]
    gargalo_credito = bb["gargalo_credito"]

    area_total = cfg["area_suave"] + cfg["area_decl"]
    cap_fin = cfg["cap_prop"] + credito_disponivel

    # Fator de anuidade (TMA = 0% blindado)
    af_6 = (1 - 1.06 ** -15) / 0.06
    tma = cfg["tma"]
    af_tma = 15.0 if tma <= 0 else (1 - (1 + tma) ** -15) / tma

    # Motor de Decisão por cultura
    motor = []
    for c in culturas:
        vpl_din = (c["vpl6_ha"] + c["inv_ha"]) * (af_tma / af_6) - c["inv_ha"]
        sc_econ = round(
            0.35 * min(100, max(0, vpl_din / 250_000 * 100))
            + 0.30 * min(100, max(0, c["tir"] / 0.45 * 100))
            + 0.20 * min(100, max(0, (11 - c["payback"]) / 9 * 100))
            + 0.15 * min(100, max(0, (c["rbc"] - 1) * 100)),
            1,
        )
        sc_esg = round(sc_econ * w_econ + c["amb"] * w_amb + c["soc"] * w_soc, 2)

        pendencias = []
        if vpl_din < cfg["meta_vpl"]:
            pendencias.append("VPL")
        if c["tir"] < cfg["meta_tir"]:
            pendencias.append("TIR")
        if c["rbc"] < cfg["meta_rbc"]:
            pendencias.append("RBC")
        if c["payback"] > cfg["max_payback"]:
            pendencias.append("Payback")
        if c["mdo_pico"] > cfg["teto_mdo"]:
            pendencias.append("MdO")

        veto_agro = (not cfg["aceita_agroind"]) and (c["agroind"] == "Sim")
        veto_metas = cfg["vetar_fora_metas"] and len(pendencias) > 0
        atende_minimos = (not veto_agro) and (len(pendencias) == 0)

        if veto_agro:
            status_metas = "Vetada (Agroindústria)"
        elif not pendencias:
            status_metas = "Viável (atende mínimos)"
        else:
            status_metas = "Abaixo/Fora: " + ", ".join(pendencias)

        riscos = (c["r_preco"], c["r_prod"], c["r_com"])
        if cfg["risco"] == "Arrojado":
            f_risco = 1.0
        elif cfg["risco"] == "Moderado":
            f_risco = 0.8 if "Alto" in riscos else (0.95 if "Médio" in riscos else 1.0)
        else:
            f_risco = 0.5 if "Alto" in riscos else (0.85 if "Médio" in riscos else 1.0)

        f_pb = 0.75 if c["payback"] > cfg["max_payback"] else 1.0
        sc_base = 0.0 if veto_agro else round(sc_esg * f_risco * f_pb, 2)
        sc_final = 0.0 if veto_metas else sc_base

        inv_tot_c = c["inv_ha"] * area_total
        area_et1_c = (
            min(area_total, math.floor((cap_fin / c["inv_ha"]) * 10) / 10)
            if c["inv_ha"] > 0 else 0.0
        )
        inv_et1_c = c["inv_ha"] * area_et1_c

        motor.append({
            **c,
            "vpl_din_ha": round(vpl_din, 2),
            "score_econ": sc_econ,
            "score_base": sc_base,
            "score_final": sc_final,
            "status_metas": status_metas,
            "veto_agro": veto_agro,
            "atende_minimos": atende_minimos,
            "score_suave": sc_final if "Suave" in c["relevo"] else 0.0,
            "score_decl": sc_final if "Declivoso" in c["relevo"] else 0.0,
            "inv_total": round(inv_tot_c, 2),
            "area_etapa1": round(area_et1_c, 1),
            "inv_etapa1": round(inv_et1_c, 2),
        })

    df_motor = pd.DataFrame(motor).sort_values("score_final", ascending=False).reset_index(drop=True)
    mapa = {row["cultura"]: row for row in motor}

    # Consórcios (avalia limites mínimos no resultado combinado do consórcio)
    lista_cons = []
    for k in consorcios:
        a = mapa.get(k["cultura_a"])
        b = mapa.get(k["cultura_b"])
        if not a or not b:
            continue
        inv = (a["inv_ha"] * k["pct_a"] + b["inv_ha"] * k["pct_b"]) * (1 - k["sinergia_inv"])
        fluxo = (a["fluxo_ha"] * k["pct_a"] + b["fluxo_ha"] * k["pct_b"]) * 1.05
        vpl = (a["vpl_din_ha"] * k["pct_a"] + b["vpl_din_ha"] * k["pct_b"]) * 1.05
        tir_c = a["tir"] * k["pct_a"] + b["tir"] * k["pct_b"]
        pb_c = a["payback"] * k["pct_a"] + b["payback"] * k["pct_b"]
        rbc_c = a["rbc"] * k["pct_a"] + b["rbc"] * k["pct_b"]
        mdo_c = a["mdo_pico"] * k["pct_a"] + b["mdo_pico"] * k["pct_b"]
        sc_econ_c = round(a["score_econ"] * k["pct_a"] + b["score_econ"] * k["pct_b"], 1)
        amb_c = round(min(100.0, a["amb"] * k["pct_a"] + b["amb"] * k["pct_b"] + 5.0), 1)
        soc_c = round(a["soc"] * k["pct_a"] + b["soc"] * k["pct_b"], 1)

        pend_c = []
        if vpl < cfg["meta_vpl"]:
            pend_c.append("VPL")
        if tir_c < cfg["meta_tir"]:
            pend_c.append("TIR")
        if rbc_c < cfg["meta_rbc"]:
            pend_c.append("RBC")
        if pb_c > cfg["max_payback"]:
            pend_c.append("Payback")
        if mdo_c > cfg["teto_mdo"]:
            pend_c.append("MdO")

        veto_agro_c = a["veto_agro"] or b["veto_agro"]
        veto_metas_c = cfg["vetar_fora_metas"] and len(pend_c) > 0
        veto_c = veto_agro_c or veto_metas_c
        atende_c = (not veto_agro_c) and (len(pend_c) == 0)

        esg = 0.0 if veto_c else round(
            (a["score_base"] * k["pct_a"] + b["score_base"] * k["pct_b"]) * 1.05, 2
        )

        if veto_agro_c:
            status_c = "Vetado (Agroindústria)"
        elif not pend_c:
            status_c = "Viável (atende mínimos)"
        else:
            status_c = "Abaixo/Fora: " + ", ".join(pend_c)

        lista_cons.append({
            "consorcio": k["consorcio"],
            "cultura_a": k["cultura_a"],
            "pct_a": k["pct_a"],
            "cultura_b": k["cultura_b"],
            "pct_b": k["pct_b"],
            "inv_ha": round(inv, 2),
            "fluxo_ha": round(fluxo, 2),
            "vpl_din_ha": round(vpl, 2),
            "tir": round(tir_c, 4),
            "payback": round(pb_c, 2),
            "rbc": round(rbc_c, 2),
            "mdo_pico": round(mdo_c, 2),
            "score_esg": esg,
            "score_econ": sc_econ_c,
            "amb": amb_c,
            "soc": soc_c,
            "veto_agro": veto_agro_c,
            "vetado": veto_c,
            "atende_minimos": atende_c,
            "status_metas": status_c,
            "eh_mix_produtor": False,
        })

    # Prepara Mix Livre do Produtor (Cenário 4) e também o insere na lista de consórcios para disputa direta
    mix_itens = cfg.get("mix_produtor") or []
    nome_mix_custom = str(cfg.get("nome_mix_produtor") or "").strip()
    aloc_mix = []
    for item in mix_itens:
        cult_obj = mapa.get(item.get("cultura", ""))
        ha_val = float(item.get("ha", 0.0))
        if cult_obj and ha_val > 0:
            aloc_mix.append((cult_obj, ha_val))

    dados_mix_cenario = None
    if aloc_mix:
        area_mix = sum(ha for _, ha in aloc_mix)
        inv_mix = sum(c["inv_ha"] * ha for c, ha in aloc_mix)
        fluxo_mix = sum(c["fluxo_ha"] * ha for c, ha in aloc_mix)
        vpl_mix = sum(c["vpl_din_ha"] * ha for c, ha in aloc_mix)

        inv_mix_ha = inv_mix / area_mix
        fluxo_mix_ha = fluxo_mix / area_mix
        vpl_mix_ha = vpl_mix / area_mix
        tir_mix = sum(c["tir"] * ha for c, ha in aloc_mix) / area_mix
        pb_mix = sum(c["payback"] * ha for c, ha in aloc_mix) / area_mix
        rbc_mix = sum(c["rbc"] * ha for c, ha in aloc_mix) / area_mix
        mdo_mix = sum(c["mdo_pico"] * ha for c, ha in aloc_mix) / area_mix
        econ_mix = round(sum(c["score_econ"] * ha for c, ha in aloc_mix) / area_mix, 1)
        amb_mix = round(sum(c["amb"] * ha for c, ha in aloc_mix) / area_mix, 1)
        soc_mix = round(sum(c["soc"] * ha for c, ha in aloc_mix) / area_mix, 1)

        pend_mix = []
        if vpl_mix_ha < cfg["meta_vpl"]:
            pend_mix.append("VPL")
        if tir_mix < cfg["meta_tir"]:
            pend_mix.append("TIR")
        if rbc_mix < cfg["meta_rbc"]:
            pend_mix.append("RBC")
        if pb_mix > cfg["max_payback"]:
            pend_mix.append("Payback")
        if mdo_mix > cfg["teto_mdo"]:
            pend_mix.append("MdO")

        veto_agro_mix = any(c["veto_agro"] for c, _ in aloc_mix)
        veto_metas_mix = cfg["vetar_fora_metas"] and len(pend_mix) > 0
        veto_mix = veto_agro_mix or veto_metas_mix
        atende_mix = (not veto_agro_mix) and (len(pend_mix) == 0)

        esg_base_mix = round(sum(c["score_base"] * ha for c, ha in aloc_mix) / area_mix, 2)
        esg_mix = 0.0 if veto_mix else esg_base_mix

        if veto_agro_mix:
            status_mix = "Vetado (Agroindústria)"
        elif not pend_mix:
            status_mix = "Viável (atende mínimos)"
        else:
            status_mix = "Abaixo/Fora: " + ", ".join(pend_mix)

        rotulo_mix = nome_mix_custom if nome_mix_custom else "Consórcio Personalizado"
        titulo_cen4 = f"4. {rotulo_mix}" if not rotulo_mix.startswith("4.") else rotulo_mix
        titulo_cons_mix = f"★ {rotulo_mix}"

        lista_cons.append({
            "consorcio": titulo_cons_mix,
            "cultura_a": aloc_mix[0][0]["cultura"],
            "pct_a": aloc_mix[0][1] / area_mix,
            "cultura_b": aloc_mix[1][0]["cultura"] if len(aloc_mix) > 1 else aloc_mix[0][0]["cultura"],
            "pct_b": (aloc_mix[1][1] / area_mix) if len(aloc_mix) > 1 else 0.0,
            "inv_ha": round(inv_mix_ha, 2),
            "fluxo_ha": round(fluxo_mix_ha, 2),
            "vpl_din_ha": round(vpl_mix_ha, 2),
            "tir": round(tir_mix, 4),
            "payback": round(pb_mix, 2),
            "rbc": round(rbc_mix, 2),
            "mdo_pico": round(mdo_mix, 2),
            "score_esg": esg_mix,
            "score_econ": econ_mix,
            "amb": amb_mix,
            "soc": soc_mix,
            "veto_agro": veto_agro_mix,
            "vetado": veto_mix,
            "atende_minimos": atende_mix,
            "status_metas": status_mix,
            "eh_mix_produtor": True,
        })

        dados_mix_cenario = (
            titulo_cen4, area_mix, inv_mix, fluxo_mix, vpl_mix,
            esg_mix, econ_mix, amb_mix, soc_mix, mdo_mix, pb_mix, aloc_mix,
        )

    df_cons = pd.DataFrame(lista_cons).sort_values("score_esg", ascending=False).reset_index(drop=True)

    c1 = df_motor.iloc[0]
    c2_s = df_motor.sort_values("score_suave", ascending=False).iloc[0]
    c2_d_df = df_motor[df_motor["cultura"] != c2_s["cultura"]].sort_values("score_decl", ascending=False)
    c2_d = c2_d_df.iloc[0] if not c2_d_df.empty else c2_s

    df_cons_catalogo = df_cons[~df_cons["eh_mix_produtor"]].reset_index(drop=True)
    c3 = df_cons_catalogo.iloc[0] if not df_cons_catalogo.empty else df_cons.iloc[0]

    prazo = cfg.get("prazo", bb["prazo_padrao"])
    carencia = cfg.get("carencia", bb["carencia_padrao"])
    mdo_fixa = cfg.get("mdo_fixa", 10.0)
    queda_rec = cfg.get("estresse_receita", 0.15)
    alta_custo = cfg.get("estresse_custo", 0.10)

    fluxos_10_anos = {}
    alertas_relevo = []

    def montar_cenario(nome, area_cen, inv_tot, fluxo_tot, vpl_tot, esg, sc_econ, sc_amb, sc_soc, mdo_ha, pb_ref, alocacoes_rel):
        inv_ha = inv_tot / area_cen if area_cen > 0 else 0
        area_et1 = min(area_cen, math.floor((cap_fin / inv_ha) * 10) / 10) if inv_ha > 0 else 0
        inv_et1 = inv_ha * area_et1
        cap_alocado = min(cfg["cap_prop"], inv_et1)
        fin_et1 = max(0.0, inv_et1 - cap_alocado)

        carencia_ef = min(max(0, carencia), max(0, prazo - 1)) if fin_et1 > 0 else 0
        prazo_amort = max(1, prazo - carencia_ef)
        pmt_et1 = calcular_pmt(taxa_bb, prazo_amort, fin_et1)

        fluxo_et1 = (fluxo_tot / area_cen) * area_et1 if area_cen > 0 else 0
        vpl_et1 = (vpl_tot / area_cen) * area_et1 if area_cen > 0 else 0

        if area_et1 <= 0:
            icd_et1 = 0.0
            margem_quebra = 0.0
            margem_bb = 0.0
        elif pmt_et1 <= 0:
            icd_et1 = 99.0
            margem_quebra = 100.0
            margem_bb = 100.0
        else:
            icd_et1 = fluxo_et1 / pmt_et1
            margem_quebra = max(0.0, (1.0 - (1.0 / icd_et1)) * 100.0) if icd_et1 > 0 else 0.0
            margem_bb = max(0.0, (1.0 - (1.30 / icd_et1)) * 100.0) if icd_et1 > 0 else 0.0

        status_rel, lista_alertas_rel = avaliar_relevo(alocacoes_rel, cfg["area_suave"], cfg["area_decl"])
        for msg in lista_alertas_rel:
            alertas_relevo.append(f"**{nome}:** {msg}")

        df_f10 = gerar_fluxo_10_anos(
            cap_alocado, fin_et1, taxa_bb, prazo, carencia_ef, fluxo_et1, pb_ref
        )
        fluxos_10_anos[nome] = df_f10
        menor_caixa = float(df_f10["Caixa Acumulado (R$)"].min())
        cap_giro_nec = max(0.0, -menor_caixa - cap_alocado)

        trab_pico_et1 = mdo_ha * area_et1
        contratar_pico = max(0.0, trab_pico_et1 - mdo_fixa)
        vazao_et1_m3h = 3.125 * area_et1
        pct_outorga = (vazao_et1_m3h / outorga_m3h * 100) if outorga_m3h > 0 else 0.0

        area_rest = max(0.0, round(area_cen - area_et1, 1))
        inv_et2 = inv_ha * area_rest
        sobra_anual = fluxo_et1 - pmt_et1
        if area_cen <= 0:
            anos_et2_txt = "Área total zerada"
            anos_et2_num = 99
        elif area_et1 <= 0:
            anos_et2_txt = "Inviável (capital < 0,1 ha)"
            anos_et2_num = 99
        elif area_rest <= 0:
            anos_et2_txt = "Imediato (100% na Etapa 1)"
            anos_et2_num = 0
        elif sobra_anual <= 0:
            anos_et2_txt = "Inviável (caixa negativo)"
            anos_et2_num = 99
        else:
            anos_et2_num = math.ceil(inv_et2 / sobra_anual)
            anos_et2_txt = f"{anos_et2_num} ano(s) de safra"

        fator_choque = max(0.0, 1.0 - queda_rec - (alta_custo * 0.65))
        fluxo_estresse = fluxo_et1 * fator_choque
        if area_et1 <= 0:
            icd_estresse = 0.0
        elif pmt_et1 == 0:
            icd_estresse = 99.0
        else:
            icd_estresse = fluxo_estresse / pmt_et1
        sobra_estresse = fluxo_estresse - pmt_et1

        linha_tabela = {
            "Cenário": nome,
            "Investimento (R$)": round(inv_tot, 2),
            "VPL Total (R$)": round(vpl_tot, 2),
            "Score ESG": esg,
            "Etapa 1 (ha)": area_et1,
            "Financ. Etapa 1 (R$)": round(fin_et1, 2),
            "PMT Anual Etapa 1 (R$)": round(pmt_et1, 2),
            "ICD Etapa 1": round(icd_et1, 2),
            "Margem Segurança": round(margem_quebra, 1),
        }
        linha_grafico = {
            "Cenário": nome,
            "Econômico": round(sc_econ, 1),
            "Ambiental": round(sc_amb, 1),
            "Social": round(sc_soc, 1),
            "Invest. Total (R$)": round(inv_tot, 2),
            "Invest. Etapa 1 (R$)": round(inv_et1, 2),
            "Área Total (ha)": round(area_cen, 1),
            "Etapa 1 (ha)": round(area_et1, 1),
            "Fluxo Etapa 1 (R$)": round(fluxo_et1, 2),
            "VPL Etapa 1 (R$)": round(vpl_et1, 2),
            "PMT Etapa 1 (R$)": round(pmt_et1, 2),
            "Sobra Anual (R$)": round(sobra_anual, 2),
            "ICD Base": round(icd_et1, 2),
            "Margem Quebra (%)": round(margem_quebra, 1),
            "Margem BB 1.3x (%)": round(margem_bb, 1),
            "Status Relevo": status_rel,
            "Fluxo Estresse (R$)": round(fluxo_estresse, 2),
            "Sobra Estresse (R$)": round(sobra_estresse, 2),
            "ICD Estresse": round(icd_estresse, 2),
            "Trab. Pico": round(trab_pico_et1, 1),
            "Contratar Pico": round(contratar_pico, 1),
            "Uso Outorga (%)": round(pct_outorga, 1),
            "Área Etapa 2 (ha)": area_rest,
            "Invest. Etapa 2 (R$)": round(inv_et2, 2),
            "Anos p/ Etapa 2": anos_et2_txt,
            "Anos p/ Etapa 2 Num": anos_et2_num,
            "Capital Giro Extra (R$)": round(cap_giro_nec, 2),
        }
        return linha_tabela, linha_grafico

    c2_econ = (
        (c2_s["score_econ"] * cfg["area_suave"] + c2_d["score_econ"] * cfg["area_decl"]) / area_total
        if area_total > 0 else 0.0
    )
    c2_amb = (
        (c2_s["amb"] * cfg["area_suave"] + c2_d["amb"] * cfg["area_decl"]) / area_total
        if area_total > 0 else 0.0
    )
    c2_soc = (
        (c2_s["soc"] * cfg["area_suave"] + c2_d["soc"] * cfg["area_decl"]) / area_total
        if area_total > 0 else 0.0
    )
    c2_esg = (
        round((c2_s["score_final"] * cfg["area_suave"] + c2_d["score_final"] * cfg["area_decl"]) / area_total, 2)
        if area_total > 0 else 0.0
    )
    c2_mdo = (
        (c2_s["mdo_pico"] * cfg["area_suave"] + c2_d["mdo_pico"] * cfg["area_decl"]) / area_total
        if area_total > 0 else 0.0
    )
    c2_pb = (
        (c2_s["payback"] * cfg["area_suave"] + c2_d["payback"] * cfg["area_decl"]) / area_total
        if area_total > 0 else 0.0
    )

    c3_a = mapa.get(c3["cultura_a"], c1)
    c3_b = mapa.get(c3["cultura_b"], c1)

    pares = [
        montar_cenario(
            f"1. {c1['cultura']}",
            area_total,
            c1["inv_ha"] * area_total,
            c1["fluxo_ha"] * area_total,
            c1["vpl_din_ha"] * area_total,
            c1["score_final"],
            c1["score_econ"],
            c1["amb"],
            c1["soc"],
            c1["mdo_pico"],
            c1["payback"],
            [(c1, area_total)],
        ),
        montar_cenario(
            f"2. {c2_s['cultura']} + {c2_d['cultura']}",
            area_total,
            c2_s["inv_ha"] * cfg["area_suave"] + c2_d["inv_ha"] * cfg["area_decl"],
            c2_s["fluxo_ha"] * cfg["area_suave"] + c2_d["fluxo_ha"] * cfg["area_decl"],
            c2_s["vpl_din_ha"] * cfg["area_suave"] + c2_d["vpl_din_ha"] * cfg["area_decl"],
            c2_esg,
            c2_econ,
            c2_amb,
            c2_soc,
            c2_mdo,
            c2_pb,
            [(c2_s, cfg["area_suave"]), (c2_d, cfg["area_decl"])],
        ),
        montar_cenario(
            f"3. {c3['consorcio']}",
            area_total,
            c3["inv_ha"] * area_total,
            c3["fluxo_ha"] * area_total,
            c3["vpl_din_ha"] * area_total,
            c3["score_esg"],
            c3["score_econ"],
            c3["amb"],
            c3["soc"],
            c3["mdo_pico"],
            c3["payback"],
            [(c3_a, area_total * c3["pct_a"]), (c3_b, area_total * c3["pct_b"])],
        ),
    ]

    if dados_mix_cenario is not None:
        pares.append(montar_cenario(*dados_mix_cenario))

    cenarios = pd.DataFrame([p[0] for p in pares])
    detalhes_cenarios = pd.DataFrame([p[1] for p in pares])

    # Detalhamento individual por cultura (Fluxo 10 anos, Expansão Etapa 2, Relevo e Estresse)
    fluxos_culturas_10_anos = {}
    lista_det_cult = []
    alertas_backup = list(alertas_relevo)
    for _, row_c in df_motor.iterrows():
        nome_c = row_c["cultura"]
        _, det_c = montar_cenario(
            nome_c,
            area_total,
            row_c["inv_ha"] * area_total,
            row_c["fluxo_ha"] * area_total,
            row_c["vpl_din_ha"] * area_total,
            row_c["score_final"],
            row_c["score_econ"],
            row_c["amb"],
            row_c["soc"],
            row_c["mdo_pico"],
            row_c["payback"],
            [(row_c.to_dict(), area_total)],
        )
        det_c["atende_minimos"] = bool(row_c["atende_minimos"])
        det_c["veto_agro"] = bool(row_c["veto_agro"])
        fluxos_culturas_10_anos[nome_c] = fluxos_10_anos.pop(nome_c)
        lista_det_cult.append(det_c)
    alertas_relevo[:] = alertas_backup
    detalhes_culturas = pd.DataFrame(lista_det_cult)

    return {
        "enquadramento": enquadramento,
        "teto_bruto": bb["teto_bruto"],
        "teto_linha": teto_linha,
        "taxa_bb": taxa_bb,
        "garantia_liquida": bb["garantia_liquida"],
        "credito_disponivel": credito_disponivel,
        "gargalo_credito": gargalo_credito,
        "renda_total": bb["renda_total"],
        "pct_agro": bb["pct_agro"],
        "elegivel_pronaf": bb["elegivel_pronaf"],
        "motivo_desenq": bb["motivo_desenq"],
        "cap_fin": cap_fin,
        "outorga_m3h": outorga_m3h,
        "w_econ": w_econ,
        "w_amb": w_amb,
        "w_soc": w_soc,
        "trava_esg": trava_esg,
        "alertas_relevo": alertas_relevo,
        "cenarios": cenarios,
        "detalhes_cenarios": detalhes_cenarios,
        "detalhes_culturas": detalhes_culturas,
        "fluxos_10_anos": fluxos_10_anos,
        "fluxos_culturas_10_anos": fluxos_culturas_10_anos,
        "motor": df_motor,
        "consorcios": df_cons,
    }
# endregion


# region Exportação para Excel (.xlsx) e Ficha Bancária Imprimível (.html)
def exportar_excel(res: dict, cfg: dict) -> bytes:
    buffer = io.BytesIO()
    area_total = cfg["area_suave"] + cfg["area_decl"]

    df_param = pd.DataFrame([
        ("Área Suave (ha)", cfg["area_suave"]),
        ("Área Declivosa (ha)", cfg["area_decl"]),
        ("Área Total (ha)", area_total),
        ("Capital Próprio (R$)", cfg["cap_prop"]),
        ("Garantia Real Bruta (R$)", cfg["garantia"]),
        ("Dívidas sobre Garantia (R$)", cfg.get("dividas_garantia", 0.0)),
        ("Garantia Real Líquida (R$)", res["garantia_liquida"]),
        ("Capacidade Financeira Ano 0 (R$)", res["cap_fin"]),
        ("Mão de Obra Fixa (trab/mês)", cfg.get("mdo_fixa", 10.0)),
        ("Renda Bruta Agropecuária (R$/ano)", cfg.get("renda_agro", 0.0)),
        ("Outras Rendas Não Agropecuárias (R$/ano)", cfg.get("renda_nao_agro", 0.0)),
        ("Renda Bruta Familiar Total (R$/ano)", res["renda_total"]),
        ("Participação Renda Agro (%)", round(res["pct_agro"], 1)),
        ("Linha de Crédito Selecionada", cfg.get("linha_credito", "Automático pelo Perfil")),
        ("Enquadramento Oficial", res["enquadramento"]),
        ("Modalidade de Garantia", cfg.get("modalidade_garantia", "Hipoteca / Alienação (130%)")),
        ("Teto Disponível da Linha (R$)", res["teto_linha"]),
        ("Taxa de Juros BB (% a.a.)", round(res["taxa_bb"] * 100, 2)),
        ("Prazo Financiamento (anos)", cfg["prazo"]),
        ("Carência (anos)", cfg.get("carencia", 0)),
        ("TMA (% a.a.)", round(cfg["tma"] * 100, 2)),
        ("Perfil de Risco", cfg["risco"]),
        ("Payback Máximo (anos)", cfg["max_payback"]),
        ("Aceita Agroindústria", "Sim" if cfg["aceita_agroind"] else "Não"),
        ("Peso Econômico (%)", round(res["w_econ"] * 100, 1)),
        ("Peso Ambiental (%)", round(res["w_amb"] * 100, 1)),
        ("Peso Social (%)", round(res["w_soc"] * 100, 1)),
        ("VPL Mínimo Viável (R$/ha)", cfg["meta_vpl"]),
        ("TIR Mínima Viável (% a.a.)", round(cfg["meta_tir"] * 100, 2)),
        ("RBC Mínima Viável", cfg["meta_rbc"]),
        ("Teto Mão de Obra Pico (trab/ha)", cfg["teto_mdo"]),
    ], columns=["Parâmetro", "Valor"])

    df_op = res["detalhes_cenarios"][[
        "Cenário", "Etapa 1 (ha)", "Área Etapa 2 (ha)", "Invest. Etapa 2 (R$)",
        "Anos p/ Etapa 2", "Trab. Pico", "Contratar Pico", "Uso Outorga (%)",
        "Status Relevo", "ICD Base", "Margem Quebra (%)", "ICD Estresse",
        "Sobra Estresse (R$)", "Capital Giro Extra (R$)"
    ]]

    df_mot = res["motor"][[
        "cultura", "inv_ha", "fluxo_ha", "vpl_din_ha", "tir",
        "payback", "rbc", "mdo_pico", "status_metas", "score_econ", "score_final"
    ]].rename(columns={
        "cultura": "Cultura",
        "inv_ha": "Investimento (R$/ha)",
        "fluxo_ha": "Fluxo Maturidade (R$/ha/ano)",
        "vpl_din_ha": "VPL Dinâmico (R$/ha)",
        "tir": "TIR (% a.a.)",
        "payback": "Payback (anos)",
        "rbc": "RBC (índice)",
        "mdo_pico": "Mão de Obra (trab/ha)",
        "status_metas": "Viabilidade (Mínimos)",
        "score_econ": "Score Econômico",
        "score_final": "Score Final",
    })

    df_con = res["consorcios"][[
        "consorcio", "inv_ha", "fluxo_ha", "vpl_din_ha", "tir", "status_metas", "score_esg"
    ]].rename(columns={
        "consorcio": "Consórcio",
        "inv_ha": "Investimento (R$/ha)",
        "fluxo_ha": "Fluxo Maturidade (R$/ha/ano)",
        "vpl_din_ha": "VPL Dinâmico (R$/ha)",
        "tir": "TIR (% a.a.)",
        "status_metas": "Viabilidade (Mínimos)",
        "score_esg": "Score ESG",
    })

    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        df_param.to_excel(writer, sheet_name="Parâmetros", index=False)
        res["cenarios"].to_excel(writer, sheet_name="Cenários", index=False)
        df_op.to_excel(writer, sheet_name="Expansão & Estresse", index=False)
        df_mot.to_excel(writer, sheet_name="Ranking Culturas", index=False)
        df_con.to_excel(writer, sheet_name="Matriz Consórcios", index=False)

        wb = writer.book
        header_fill = PatternFill("solid", fgColor="1F4E3D")
        header_font = Font(bold=True, color="FFFFFF")

        for ws in wb.worksheets:
            ws.freeze_panes = "A2"
            for cell in ws[1]:
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(horizontal="center", vertical="center")
            for col in ws.columns:
                max_len = max(len(str(c.value or "")) for c in col)
                ws.column_dimensions[col[0].column_letter].width = min(max_len + 4, 42)

        ws_c = wb["Cenários"]
        for r in range(2, ws_c.max_row + 1):
            for c in (2, 3, 6, 7):
                ws_c.cell(r, c).number_format = "#,##0.00"

        ws_m = wb["Ranking Culturas"]
        for r in range(2, ws_m.max_row + 1):
            for c in (2, 3, 4):
                ws_m.cell(r, c).number_format = "#,##0.00"
            ws_m.cell(r, 5).number_format = "0.0%"

        ws_k = wb["Matriz Consórcios"]
        for r in range(2, ws_k.max_row + 1):
            for c in (2, 3, 4):
                ws_k.cell(r, c).number_format = "#,##0.00"
            ws_k.cell(r, 5).number_format = "0.0%"

    return buffer.getvalue()


def gerar_ficha_bancaria_html(res: dict, cfg: dict) -> str:
    """Gera ficha resumo de 1 página pronta para impressão / PDF para apresentação no Banco do Brasil."""
    area_total = cfg["area_suave"] + cfg["area_decl"]
    df_det = res["detalhes_cenarios"]
    df_cen = res["cenarios"]
    melhor_idx = int(df_cen["Score ESG"].idxmax())
    venc = df_det.iloc[melhor_idx]
    tab_v = df_cen.iloc[melhor_idx]

    fin_et1 = float(tab_v["Financ. Etapa 1 (R$)"])
    gar_exigida = fin_et1 * 1.30
    cob_gar_pct = (res["garantia_liquida"] / gar_exigida * 100.0) if gar_exigida > 0 else 100.0

    linhas_tabela_html = ""
    for idx, r in df_det.iterrows():
        c_row = df_cen.iloc[idx]
        destaque = ' style="background:#eef7f2;font-weight:600;"' if idx == melhor_idx else ""
        icd_str = f"{fmt_br(r['ICD Base'], 2)}x" if r["ICD Base"] < 90 else "Sem dívida"
        icd_crise_str = f"{fmt_br(r['ICD Estresse'], 2)}x" if r["ICD Estresse"] < 90 else "Sem dívida"
        linhas_tabela_html += (
            f"<tr{destaque}>"
            f"<td>{html.escape(str(r['Cenário']))}</td>"
            f"<td>{fmt_br(r['Etapa 1 (ha)'], 1)} ha</td>"
            f"<td>R$ {fmt_br(r['Invest. Etapa 1 (R$)'], 2)}</td>"
            f"<td>R$ {fmt_br(c_row['Financ. Etapa 1 (R$)'], 2)}</td>"
            f"<td>R$ {fmt_br(r['PMT Etapa 1 (R$)'], 2)}</td>"
            f"<td>{icd_str}</td>"
            f"<td>{fmt_br(r['Margem Quebra (%)'], 1)}%</td>"
            f"<td>{icd_crise_str}</td>"
            f"<td>{html.escape(str(r['Anos p/ Etapa 2']))}</td>"
            f"</tr>"
        )

    alertas_html = ""
    if res.get("alertas_relevo"):
        itens_al = "".join(f"<li>{html.escape(a.replace('**', ''))}</li>" for a in res["alertas_relevo"])
        alertas_html = f'<div class="alert"><strong>Alertas Agronômicos de Relevo/Área:</strong><ul>{itens_al}</ul></div>'

    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<title>Ficha Bancária Plano Safra — Fazenda Venâncio</title>
<style>
  @page {{ size: A4 landscape; margin: 10mm; }}
  body {{ font-family: Arial, Helvetica, sans-serif; color: #1f2933; margin: 18px; font-size: 12px; }}
  .header {{ background: #1F4E3D; color: #fff; padding: 14px 18px; border-radius: 6px; display: flex; justify-content: space-between; align-items: center; }}
  .header h1 {{ margin: 0; font-size: 18px; }}
  .header p {{ margin: 3px 0 0; font-size: 11px; opacity: 0.9; }}
  .badge {{ background: #2e7d5b; padding: 6px 12px; border-radius: 4px; font-weight: bold; font-size: 12px; }}
  .grid {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-top: 12px; }}
  .card {{ border: 1px solid #d9e2ec; border-radius: 6px; padding: 10px 12px; background: #f8fafc; }}
  .card h3 {{ margin: 0 0 6px; font-size: 11px; text-transform: uppercase; color: #52606d; }}
  .card .big {{ font-size: 16px; font-weight: bold; color: #1F4E3D; margin-bottom: 4px; }}
  .card p {{ margin: 2px 0; font-size: 11px; }}
  .verdict {{ border-left: 4px solid #1F4E3D; background: #f0f7f4; padding: 10px 14px; margin-top: 12px; border-radius: 4px; }}
  .alert {{ border-left: 4px solid #d97706; background: #fffbeb; padding: 8px 12px; margin-top: 10px; border-radius: 4px; font-size: 11px; }}
  .alert ul {{ margin: 4px 0 0 18px; padding: 0; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 12px; font-size: 11px; }}
  th {{ background: #1F4E3D; color: #fff; text-align: left; padding: 7px 8px; }}
  td {{ border-bottom: 1px solid #d9e2ec; padding: 6px 8px; }}
  .footer {{ margin-top: 12px; font-size: 10px; color: #616e7c; display: flex; justify-content: space-between; }}
  @media print {{ .no-print {{ display: none; }} body {{ margin: 0; }} }}
</style>
</head>
<body>
  <div class="header">
    <div>
      <h1>FAZENDA VENÂNCIO — PROPOSTA TÉCNICA DE CRÉDITO RURAL (PLANO SAFRA BB)</h1>
      <p>Viçosa / MG • Área Total: {fmt_br(area_total, 1)} ha ({fmt_br(cfg['area_suave'], 1)} ha suave | {fmt_br(cfg['area_decl'], 1)} ha declivosa) • {fmt_br(cfg['modulos_fiscais'], 1)} Módulos Fiscais</p>
    </div>
    <div class="badge">{html.escape(res['enquadramento'])}</div>
  </div>

  <div class="grid">
    <div class="card">
      <h3>1. Enquadramento & Renda</h3>
      <div class="big">R$ {fmt_br(res['renda_total'], 2)}/ano</div>
      <p><strong>Agropecuária:</strong> R$ {fmt_br(cfg.get('renda_agro', 0), 2)} ({fmt_br(res['pct_agro'], 0)}%)</p>
      <p><strong>CAF / Docs:</strong> {'Ativo e Regular' if (cfg['caf'] and cfg['doc_regular']) else 'Com Pendência'}</p>
      <p><strong>Sistema:</strong> {html.escape(cfg['sistema'])}</p>
    </div>
    <div class="card">
      <h3>2. Condições do Crédito BB</h3>
      <div class="big">Taxa: {fmt_br(res['taxa_bb']*100, 1)}% a.a.</div>
      <p><strong>Prazo / Carência:</strong> {cfg['prazo']} anos ({cfg.get('carencia', 0)} carência)</p>
      <p><strong>Teto Disponível:</strong> R$ {fmt_br(res['teto_linha'], 2)}</p>
      <p><strong>Crédito Viável Ano 0:</strong> R$ {fmt_br(res['credito_disponivel'], 2)}</p>
    </div>
    <div class="card">
      <h3>3. Suficiência Patrimonial</h3>
      <div class="big">Cobertura: {fmt_br(cob_gar_pct, 0)}%</div>
      <p><strong>Garantia Líquida:</strong> R$ {fmt_br(res['garantia_liquida'], 2)}</p>
      <p><strong>Exigência BB (130%):</strong> R$ {fmt_br(gar_exigida, 2)}</p>
      <p><strong>Modalidade:</strong> {html.escape(cfg.get('modalidade_garantia', ''))}</p>
    </div>
    <div class="card">
      <h3>4. Capacidade de Pagamento</h3>
      <div class="big">ICD: {fmt_br(venc['ICD Base'], 2)}x</div>
      <p><strong>Margem Quebra:</strong> até -{fmt_br(venc['Margem Quebra (%)'], 1)}% no fluxo</p>
      <p><strong>ICD em Crise:</strong> {fmt_br(venc['ICD Estresse'], 2)}x (mín. BB: 1,30x)</p>
      <p><strong>Outorga Água:</strong> {fmt_br(venc['Uso Outorga (%)'], 1)}% do limite IGAM</p>
    </div>
  </div>

  <div class="verdict">
    <strong>Parecer Executivo — Cenário Recomendado ({html.escape(str(venc['Cenário']))}):</strong>
    Implantação inicial (Etapa 1) de <strong>{fmt_br(venc['Etapa 1 (ha)'], 1)} ha</strong> com investimento total de
    <strong>R$ {fmt_br(venc['Invest. Etapa 1 (R$)'], 2)}</strong> (R$ {fmt_br(cfg['cap_prop'], 2)} de recursos próprios +
    R$ {fmt_br(fin_et1, 2)} financiados). Após carência de {cfg.get('carencia', 0)} ano(s), a prestação anual será de
    <strong>R$ {fmt_br(venc['PMT Etapa 1 (R$)'], 2)}</strong> frente a um fluxo estabilizado de
    <strong>R$ {fmt_br(venc['Fluxo Etapa 1 (R$)'], 2)}/ano</strong>, permitindo autofinanciar a Etapa 2
    ({fmt_br(venc['Área Etapa 2 (ha)'], 1)} ha) em <strong>{html.escape(str(venc['Anos p/ Etapa 2']))}</strong>.
  </div>

  {alertas_html}

  <table>
    <thead>
      <tr>
        <th>Cenário Estratégico</th>
        <th>Etapa 1</th>
        <th>Invest. Etapa 1</th>
        <th>Financiamento BB</th>
        <th>PMT Anual</th>
        <th>ICD Base</th>
        <th>Margem Quebra</th>
        <th>ICD Crise</th>
        <th>Expansão Etapa 2</th>
      </tr>
    </thead>
    <tbody>
      {linhas_tabela_html}
    </tbody>
  </table>

  <div class="footer">
    <span>TMA de referência: {fmt_br(cfg['tma']*100, 1)}% a.a. | Perfil de Risco: {html.escape(cfg['risco'])} | Equipe Fixa: {fmt_br(cfg.get('mdo_fixa', 10), 0)} pessoas</span>
    <span class="no-print"><button onclick="window.print()" style="padding:5px 12px;cursor:pointer;background:#1F4E3D;color:#fff;border:none;border-radius:4px;">Imprimir / Salvar PDF</button></span>
  </div>
</body>
</html>"""
# endregion
