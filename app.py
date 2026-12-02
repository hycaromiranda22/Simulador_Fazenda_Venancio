import importlib
import pandas as pd
import streamlit as st
import graficos
import mapa_kmz
import motor

importlib.reload(motor)
importlib.reload(graficos)
importlib.reload(mapa_kmz)

from graficos import (
    fmt_num,
    grafico_barras_status,
    grafico_escala_etapa1,
    grafico_estresse_icd,
    grafico_fluxo_10_anos,
    grafico_margem_seguranca,
    grafico_radar_esg,
)
from mapa_kmz import (
    buscar_relevo_automatico,
    ler_arquivos_kmz,
    obter_espacamento_cultura,
    processar_croqui_fazenda,
    resumir_areas_fazenda,
)
from motor import (
    carregar_dados,
    exportar_excel,
    gerar_ficha_bancaria_html,
    resolver_enquadramento_bb,
    simular,
)

st.set_page_config(page_title="Fazenda Venâncio — Simulador", layout="wide")


# region Entrada Numérica Padrão Brasileiro (1.000.000,00)
def parse_br(texto: str, padrao: float) -> float:
    limpo = str(texto).replace("R$", "").replace(" ", "").strip()
    if not limpo:
        return 0.0
    if "," in limpo:
        limpo = limpo.replace(".", "").replace(",", ".")
    else:
        partes = limpo.split(".")
        if len(partes) > 2 or (len(partes) == 2 and len(partes[1]) == 3):
            limpo = limpo.replace(".", "")
    try:
        return max(0.0, float(limpo))
    except ValueError:
        return padrao


def input_br(label: str, valor_inicial: float, key: str, casas: int = 2, help_txt: str = "") -> float:
    if key not in st.session_state:
        st.session_state[key] = fmt_num(valor_inicial, casas)

    def formatar():
        val = parse_br(st.session_state[key], valor_inicial)
        st.session_state[key] = fmt_num(val, casas)

    st.text_input(label, key=key, on_change=formatar, help=help_txt or None)
    return parse_br(st.session_state[key], valor_inicial)
# endregion


st.title("Fazenda Venâncio | Simulador Estratégico & Plano Safra (BB)")

# region Upload de Planilha & Carregamento de Dados
with st.sidebar:
    arquivo_upload = st.file_uploader(
        "Atualizar Base de Dados (.xlsx) — Opcional",
        type=["xlsx"],
        help="Opcional: envie uma cópia atualizada da planilha modelo para testar novos preços/culturas. Se deixar vazio, usa a base padrão.",
    )
    if st.button("Restaurar Padrões da Planilha", use_container_width=True):
        for k in list(st.session_state.keys()):
            if k.startswith(("in_", "sl_", "sb_", "mix_")):
                del st.session_state[k]
        st.rerun()
    st.divider()

fonte_dados = arquivo_upload if arquivo_upload is not None else "Fazenda Venâncio - Culturas.xlsx"
culturas, consorcios, dados_fazenda = carregar_dados(fonte_dados)
pad = dados_fazenda["padroes"]
linhas_bb = dados_fazenda["linhas_bb"]
# endregion

# region Barra Lateral (Inicializada Dinamicamente pela Planilha)
with st.sidebar:
    st.header("1. Painel do Produtor")
    area_suave = input_br("Área Suave (ha)", pad["area_suave"], key="in_suave", casas=2, help_txt="Terreno plano ou pouco inclinado (0% a 20%), mecanizável.")
    area_decl = input_br("Área Declivosa (ha)", pad["area_decl"], key="in_decl", casas=2, help_txt="Terreno inclinado (>20%), exige manejo conservacionista.")
    cap_prop = input_br("Capital Próprio (R$)", pad["cap_prop"], key="in_cap", casas=2, help_txt="Dinheiro disponível em caixa para entrar como contrapartida no Ano 0.")
    garantia = input_br("Garantia Real Bruta (R$)", pad["garantia"], key="in_gar", casas=2, help_txt="Valor de avaliação das terras e benfeitorias livres para hipoteca.")
    mdo_fixa = st.number_input("Mão de Obra Fixa Disponível (pessoas)", min_value=0.0, value=float(pad["mdo_fixa"]), step=1.0, help="Número de trabalhadores permanentes já disponíveis na fazenda.")
    tma = st.slider("TMA (% a.a.)", 0.0, 25.0, float(pad["tma"]), 0.5, help="Taxa Mínima de Atratividade: quanto seu dinheiro renderia em outra aplicação segura.") / 100

    st.divider()
    st.header("2. Prioridades ESG & Limites")
    p_econ = st.slider("Prioridade Econômica (0–10)", 0, 10, int(pad["p_econ"]))
    p_amb = st.slider("Prioridade Ambiental (0–10)", 0, 10, int(pad["p_amb"]))
    p_soc = st.slider("Prioridade Social (0–10)", 0, 10, int(pad["p_soc"]))

    opcoes_risco = ["Conservador", "Moderado", "Arrojado"]
    idx_risco = opcoes_risco.index(pad["risco"]) if pad["risco"] in opcoes_risco else 0
    risco = st.selectbox("Perfil de Risco", opcoes_risco, index=idx_risco)
    max_payback = st.slider("Payback Máximo Viável (anos)", 1.0, 12.0, float(pad["max_payback"]), 0.5, help="Tempo máximo aceito para o projeto devolver o investimento inicial.")
    aceita_agroind = st.checkbox("Aceita investir em Agroindústria?", value=bool(pad["aceita_agroind"]))

    meta_vpl = input_br("VPL Mínimo Viável (R$/ha)", pad["meta_vpl"], key="in_vpl", casas=2, help_txt="Lucro líquido total já descontado no tempo (VPL) mínimo exigido por hectare.")
    meta_tir = st.number_input("TIR Mínima Viável (% a.a.)", min_value=0.0, value=float(pad["meta_tir"]), step=0.5, help="Taxa Interna de Retorno anual mínima exigida.") / 100
    meta_rbc = st.number_input("RBC Mínima Viável (índice)", min_value=0.0, value=float(pad["meta_rbc"]), step=0.1, help="Relação Benefício/Custo mínima exigida (ex.: 1,30 = R$ 1,30 de retorno por R$ 1,00 gasto).")
    teto_mdo = st.number_input("Teto Mão de Obra Pico (trab/ha)", min_value=0.1, value=float(pad["teto_mdo"]), step=0.1, help="Limite máximo de trabalhadores por hectare na época de maior serviço.")
    vetar_fora_metas = st.checkbox("Zerar score de quem ficar fora dos limites?", value=False)
    mostrar_abaixo_meta = st.checkbox("Mostrar culturas e consórcios abaixo da meta?", value=False)

    st.divider()
    st.header("3. Enquadramento Plano Safra (BB)")
    renda_agro = input_br("Renda Bruta Agropecuária (R$/ano)", pad["renda_agro"], key="in_renda_agro", casas=2, help_txt="Faturamento bruto dos últimos 12 meses vindo da atividade rural (PRONAF exige ≥ 50% da renda familiar).")
    renda_nao_agro = input_br("Outras Rendas Não Agropecuárias (R$/ano)", pad["renda_nao_agro"], key="in_renda_nao_agro", casas=2, help_txt="Salários externos, aposentadoria, aluguéis ou serviços fora da atividade rural.")
    modulos = st.number_input("Módulos Fiscais", min_value=0.1, value=float(pad["modulos_fiscais"]), step=0.5, help="Tamanho da propriedade em Módulos Fiscais (PRONAF exige até 4,0 MF).")
    caf = st.checkbox("Possui CAF Ativo?", value=bool(pad["caf"]), help="Cadastro Nacional da Agricultura Familiar ativo.")
    doc_regular = st.checkbox("CAR/ITR/CCIR Regular?", value=bool(pad["doc_regular"]))

    opcoes_sistema = ["Convencional", "Orgânico / Agroecológico"]
    idx_sist = opcoes_sistema.index(pad["sistema"]) if pad["sistema"] in opcoes_sistema else 0
    sistema = st.selectbox("Sistema de Cultivo", opcoes_sistema, index=idx_sist)

    opcoes_linhas = ["Automático pelo Perfil"] + [l["linha"] for l in linhas_bb]

    def _sincronizar_prazo_carencia():
        cfg_tmp = {
            "renda_agro": parse_br(st.session_state.get("in_renda_agro", "0"), pad["renda_agro"]),
            "renda_nao_agro": parse_br(st.session_state.get("in_renda_nao_agro", "0"), pad["renda_nao_agro"]),
            "modulos_fiscais": modulos,
            "caf": caf,
            "doc_regular": doc_regular,
            "sistema": sistema,
            "linha_credito": st.session_state.get("sb_linha_bb", "Automático pelo Perfil"),
            "garantia": parse_br(st.session_state.get("in_gar", "0"), pad["garantia"]),
        }
        bb_prev = resolver_enquadramento_bb(cfg_tmp, linhas_bb)
        st.session_state["sl_prazo"] = min(15, max(1, bb_prev["prazo_padrao"]))
        st.session_state["sl_carencia"] = min(4, max(0, bb_prev["carencia_padrao"]))

    linha_credito = st.selectbox(
        "Linha de Crédito BB",
        opcoes_linhas,
        key="sb_linha_bb",
        on_change=_sincronizar_prazo_carencia,
        help="Deixe em 'Automático pelo Perfil' ou escolha uma linha específica da planilha (ex.: PROIRRIGA, FUNCAFÉ).",
    )
    mod_garantia = st.selectbox(
        "Modalidade de Garantia",
        ["Hipoteca / Alienação (130%)", "Avalista / Fundo Garantidor (FGI/FAMPE)"],
        help="Na hipoteca tradicional o banco exige 130% de cobertura patrimonial; com avalista/fundo garantidor o limite segue o teto da linha.",
    )
    limite_usado = input_br("Limite Já Utilizado na Safra (R$)", 0.0, key="in_lim_usado", casas=2, help_txt="Crédito rural já contratado neste ano-safra que abate o teto disponível da linha.")
    dividas_garantia = input_br("Dívidas sobre a Garantia (R$)", 0.0, key="in_div_gar", casas=2, help_txt="Saldo de dívidas vigentes vinculadas ao imóvel que reduzem a garantia livre.")

    if "sl_prazo" not in st.session_state:
        st.session_state["sl_prazo"] = min(15, max(1, int(pad["prazo"])))
    if "sl_carencia" not in st.session_state:
        st.session_state["sl_carencia"] = min(4, max(0, int(pad["carencia"])))

    prazo = st.slider("Prazo Total Financiamento (anos)", 1, 15, key="sl_prazo")
    carencia = st.slider("Carência do Empréstimo (anos)", 0, 4, key="sl_carencia", help="Anos iniciais pagando apenas juros antes de amortizar o principal.")

    st.caption("Cenário de Estresse (Simulação de Crise)")
    estresse_rec = st.slider("Queda no Preço / Receita (%)", 0, 40, 15, 5) / 100
    estresse_custo = st.slider("Alta nos Custos de Produção (%)", 0, 40, 10, 5) / 100
# endregion

# region Cálculo de Áreas Totais
area_total = area_suave + area_decl
pct_suave = (area_suave / area_total * 100) if area_total > 0 else 0.0
pct_decl = (area_decl / area_total * 100) if area_total > 0 else 0.0
mix_produtor = []
nome_mix_custom = ""
# endregion

# region Execução da Simulação
cfg = {
    "area_suave": area_suave, "area_decl": area_decl, "cap_prop": cap_prop,
    "garantia": garantia, "dividas_garantia": dividas_garantia,
    "modalidade_garantia": mod_garantia, "mdo_fixa": mdo_fixa, "tma": tma,
    "risco": risco, "max_payback": max_payback, "aceita_agroind": aceita_agroind,
    "p_econ": p_econ, "p_amb": p_amb, "p_soc": p_soc,
    "meta_vpl": meta_vpl, "meta_tir": meta_tir, "meta_rbc": meta_rbc,
    "teto_mdo": teto_mdo, "vetar_fora_metas": vetar_fora_metas,
    "renda_agro": renda_agro, "renda_nao_agro": renda_nao_agro,
    "modulos_fiscais": modulos, "caf": caf, "doc_regular": doc_regular,
    "sistema": sistema, "linha_credito": linha_credito,
    "limite_usado": limite_usado, "prazo": prazo, "carencia": carencia,
    "estresse_receita": estresse_rec, "estresse_custo": estresse_custo,
    "mix_produtor": mix_produtor, "nome_mix_produtor": nome_mix_custom,
}
res = simular(culturas, consorcios, cfg, dados_fazenda)
# endregion

# region Veredito Executivo & Alertas Agronômicos de Relevo
df_det = res["detalhes_cenarios"].copy()
melhor_idx = res["cenarios"]["Score ESG"].idxmax()
vencedor = df_det.iloc[melhor_idx]
tab_venc = res["cenarios"].iloc[melhor_idx]

with st.container(border=True):
    st.markdown(f"### Parecer Prático para o Produtor — Melhor Opção Atual: **{vencedor['Cenário']}**")
    if area_total <= 0:
        st.warning("Informe pelo menos **0,1 ha** de Área Suave ou Área Declivosa na barra lateral para iniciar a simulação.")
    elif vencedor["Etapa 1 (ha)"] <= 0:
        inv_min_01 = (vencedor["Invest. Total (R$)"] / area_total) * 0.1
        st.warning(
            f"Capital insuficiente no Ano 0: somando seu capital próprio (**R\$ {fmt_num(cap_prop, 2)}**) e o crédito disponível "
            f"(**R\$ {fmt_num(res['credito_disponivel'], 2)}**), você dispõe de **R\$ {fmt_num(res['cap_fin'], 2)}**, mas implantar o mínimo "
            f"de **0,1 ha** de **{vencedor['Cenário']}** exige **R\$ {fmt_num(inv_min_01, 2)}**. Aumente o capital próprio, a garantia real ou selecione uma cultura de menor custo."
        )
    else:
        st.markdown(
            f"Com **R\$ {fmt_num(cap_prop, 2)}** de capital próprio e **R\$ {fmt_num(tab_venc['Financ. Etapa 1 (R$)'], 2)}** "
            f"financiados via **{res['enquadramento']}** (juros de **{fmt_num(res['taxa_bb'] * 100, 1, '% a.a.')}**), "
            f"você implanta **{fmt_num(vencedor['Etapa 1 (ha)'], 1, ' ha')}** no Ano 0 (Etapa 1). "
            f"Após a carência de **{carencia} ano(s)**, a parcela anual será de **R\$ {fmt_num(vencedor['PMT Etapa 1 (R$)'], 2)}**, "
            f"frente a um fluxo estabilizado de **R\$ {fmt_num(vencedor['Fluxo Etapa 1 (R$)'], 2)}/ano** — deixando sobra líquida de "
            f"**R\$ {fmt_num(vencedor['Sobra Anual (R$)'], 2)}/ano** e suportando até **-{fmt_num(vencedor['Margem Quebra (%)'], 1)}%** de queda no fluxo antes de empatar com a parcela do banco."
        )
        if vencedor["Área Etapa 2 (ha)"] > 0:
            st.caption(
                f"Plano de Expansão: com a própria sobra de caixa da Etapa 1, você implanta os "
                f"{fmt_num(vencedor['Área Etapa 2 (ha)'], 1)} ha restantes em {vencedor['Anos p/ Etapa 2']} sem precisar de novo empréstimo."
            )

if res["alertas_relevo"]:
    st.warning("**Alerta Agronômico de Topografia / Área:**\n\n" + "\n".join(f"- {a}" for a in res["alertas_relevo"]))
# endregion

# region Quadros de Resumo (6 Cards Alinhados)
col1, col2, col3 = st.columns(3)
with col1:
    with st.container(height=235, border=True):
        st.caption("Território & Topografia")
        st.markdown(f"#### Área Total: {fmt_num(area_total, 1, ' ha')}")
        st.markdown(f"**Área Suave:** {fmt_num(area_suave, 1, ' ha')} ({fmt_num(pct_suave, 0, '%')})")
        st.markdown(f"**Área Declivosa:** {fmt_num(area_decl, 1, ' ha')} ({fmt_num(pct_decl, 0, '%')})")
        st.markdown(f"**Módulos Fiscais:** {fmt_num(modulos, 1, ' MF')}")

with col2:
    with st.container(height=235, border=True):
        st.caption("Enquadramento Oficial (Plano Safra)")
        st.markdown(f"#### {res['enquadramento']}")
        status_pronaf = (
            f"PRONAF Elegível ({fmt_num(res['pct_agro'], 0, '%')} agro)"
            if res["elegivel_pronaf"]
            else f"Fora PRONAF: {res['motivo_desenq']}"
        )
        st.markdown(f"**Perfil:** {status_pronaf}")
        st.markdown(f"**Renda Familiar:** R$ {fmt_num(res['renda_total'], 2)} / ano")
        st.markdown(f"**Sistema:** {sistema}")

with col3:
    with st.container(height=235, border=True):
        st.caption("Condições de Crédito (Banco do Brasil)")
        st.markdown(f"#### Taxa: {fmt_num(res['taxa_bb'] * 100, 1, '% a.a.')}")
        st.markdown(f"**Prazo / Carência:** {prazo} anos ({carencia} carência)")
        st.markdown(f"**Teto Disponível:** R$ {fmt_num(res['teto_linha'], 2)}")
        st.markdown(f"**Garantia Líquida:** R$ {fmt_num(res['garantia_liquida'], 2)}")

col4, col5, col6 = st.columns(3)
with col4:
    with st.container(height=235, border=True):
        st.caption("Capacidade Financeira (Ano 0)")
        st.markdown(f"#### R$ {fmt_num(res['cap_fin'], 2)}")
        st.markdown(f"**Capital Próprio:** R$ {fmt_num(cap_prop, 2)}")
        st.markdown(f"**Crédito BB:** R$ {fmt_num(res['credito_disponivel'], 2)}")
        st.markdown(f"**Limitação:** {res['gargalo_credito']}")

with col5:
    with st.container(height=235, border=True):
        st.caption("Prioridades de Sustentabilidade (ESG)")
        titulo_esg = "Trava Anti-Zero (33,3% cada)" if res["trava_esg"] else f"Notas: {p_econ} / {p_amb} / {p_soc}"
        st.markdown(f"#### {titulo_esg}")
        st.markdown(f"**Econômico:** {fmt_num(res['w_econ'] * 100, 1, '%')} (Nota {p_econ})")
        st.markdown(f"**Ambiental:** {fmt_num(res['w_amb'] * 100, 1, '%')} (Nota {p_amb})")
        st.markdown(f"**Social:** {fmt_num(res['w_soc'] * 100, 1, '%')} (Nota {p_soc})")

with col6:
    with st.container(height=235, border=True):
        st.caption("Critérios & Limites de Viabilidade")
        st.markdown(f"#### TMA: {fmt_num(tma * 100, 1, '% a.a.')}")
        st.markdown(f"**Perfil de Risco:** {risco}")
        st.markdown(f"**Payback Máximo:** {fmt_num(max_payback, 1, ' anos')}")
        st.markdown(f"**Agroindústria:** {'Aceita' if aceita_agroind else 'Vetada'}")
# endregion

st.divider()

# region Comparativo dos Cenários & Exportações (Excel + Ficha Bancária)
topo_esq, topo_dir1, topo_dir2 = st.columns([2.4, 1, 1])
with topo_esq:
    st.subheader("Comparativo dos Cenários Estratégicos")
with topo_dir1:
    st.download_button(
        label="Baixar Planilha (.xlsx)",
        data=exportar_excel(res, cfg),
        file_name="Relatorio_Simulacao_Fazenda_Venancio.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        use_container_width=True,
    )
with topo_dir2:
    st.download_button(
        label="Ficha Bancária (.html)",
        data=gerar_ficha_bancaria_html(res, cfg).encode("utf-8"),
        file_name="Ficha_Bancaria_BB_Fazenda_Venancio.html",
        mime="text/html",
        use_container_width=True,
        help="Abra o arquivo baixado no navegador e clique em 'Imprimir / Salvar PDF' para levar ao Banco do Brasil.",
    )

df_cen = res["cenarios"].copy()
df_cen_exibir = pd.DataFrame({
    "Cenário": df_cen["Cenário"],
    "Investimento (R$)": df_cen["Investimento (R$)"].apply(lambda x: fmt_num(x, 2)),
    "VPL Total (R$)": df_cen["VPL Total (R$)"].apply(lambda x: fmt_num(x, 2)),
    "Score ESG": df_cen["Score ESG"].apply(lambda x: fmt_num(x, 2)),
    "Etapa 1 (ha)": df_cen["Etapa 1 (ha)"].apply(lambda x: fmt_num(x, 1)),
    "Financ. Etapa 1 (R$)": df_cen["Financ. Etapa 1 (R$)"].apply(lambda x: fmt_num(x, 2)),
    "PMT Anual Etapa 1 (R$)": df_cen["PMT Anual Etapa 1 (R$)"].apply(lambda x: fmt_num(x, 2)),
    "ICD Etapa 1": df_cen["ICD Etapa 1"].apply(lambda x: fmt_num(x, 2, "x")),
    "Margem Segurança": df_cen["Margem Segurança"].apply(lambda x: f"-{fmt_num(x, 1)}%"),
})
st.dataframe(
    df_cen_exibir,
    use_container_width=True,
    hide_index=True,
    column_config={
        "VPL Total (R$)": st.column_config.TextColumn(help="Lucro líquido acumulado em 15 anos trazido a valor presente pela TMA."),
        "PMT Anual Etapa 1 (R$)": st.column_config.TextColumn(help="Prestação anual ao Banco do Brasil após o período de carência."),
        "ICD Etapa 1": st.column_config.TextColumn(help="Índice de Cobertura da Dívida: quantas vezes o lucro anual paga a parcela (BB exige ≥ 1,30x)."),
        "Margem Segurança": st.column_config.TextColumn(help="Queda máxima no fluxo/preço que o projeto suporta antes de empatar com a parcela do banco (ICD = 1,0x)."),
    },
)
# endregion

st.divider()

tab1, tab2, tab3, tab4, tab5 = st.tabs([
    "Ranking das Culturas",
    "Matriz dos Consórcios",
    "Análise Visual",
    "Caixa, Expansão & Estresse",
    "Mapa & Croqui de Plantio (KMZ)",
])

# region Aba 1: Ranking das Culturas
with tab1:
    df_mot = res["motor"].copy()
    if not mostrar_abaixo_meta:
        df_mot = df_mot[df_mot["atende_minimos"]].copy()
    df_mot_exibir = pd.DataFrame({
        "Cultura": df_mot["cultura"],
        "Investimento (R$/ha)": df_mot["inv_ha"].apply(lambda x: fmt_num(x, 2)),
        "Fluxo Maturidade (R$/ha/ano)": df_mot["fluxo_ha"].apply(lambda x: fmt_num(x, 2)),
        "VPL Dinâmico (R$/ha)": df_mot["vpl_din_ha"].apply(lambda x: fmt_num(x, 2)),
        "TIR (% a.a.)": df_mot["tir"].apply(lambda x: fmt_num(x * 100, 1, "%")),
        "Payback (anos)": df_mot["payback"].apply(lambda x: fmt_num(x, 1)),
        "RBC (índice)": df_mot["rbc"].apply(lambda x: fmt_num(x, 2)),
        "Mão de Obra (trab/ha)": df_mot["mdo_pico"].apply(lambda x: fmt_num(x, 2)),
        "Relevo": df_mot["relevo"],
        "Viabilidade (Mínimos)": df_mot["status_metas"],
        "Score Econômico": df_mot["score_econ"].apply(lambda x: fmt_num(x, 1)),
        "Score Final": df_mot["score_final"].apply(lambda x: fmt_num(x, 2)),
    })
    st.dataframe(df_mot_exibir, use_container_width=True, hide_index=True)
# endregion

# region Aba 2: Matriz dos Consórcios
with tab2:
    df_con = res["consorcios"].copy()
    if not mostrar_abaixo_meta:
        df_con = df_con[df_con["atende_minimos"] | df_con["eh_mix_produtor"]].copy()
    df_con_exibir = pd.DataFrame({
        "Consórcio": df_con["consorcio"],
        "Investimento (R$/ha)": df_con["inv_ha"].apply(lambda x: fmt_num(x, 2)),
        "Fluxo Maturidade (R$/ha/ano)": df_con["fluxo_ha"].apply(lambda x: fmt_num(x, 2)),
        "VPL Dinâmico (R$/ha)": df_con["vpl_din_ha"].apply(lambda x: fmt_num(x, 2)),
        "TIR (% a.a.)": df_con["tir"].apply(lambda x: fmt_num(x * 100, 1, "%")),
        "Viabilidade (Mínimos)": df_con["status_metas"],
        "Score ESG": df_con["score_esg"].apply(lambda x: fmt_num(x, 2)),
    })
    st.dataframe(df_con_exibir, use_container_width=True, hide_index=True)
# endregion

# region Aba 3: Análise Visual
with tab3:
    df_mot_base = res["motor"].copy()
    df_mot_base["tir_pct"] = df_mot_base["tir"] * 100
    df_con_base = res["consorcios"].copy()
    df_con_base["tir_pct"] = df_con_base["tir"] * 100
    apenas_viaveis = not mostrar_abaixo_meta

    st.subheader("Ranking Comparativo das Culturas")
    metrica_cult = st.radio(
        "Escolha o indicador para ordenar e comparar:",
        ["Score Final (ESG)", "VPL Dinâmico (R$/ha)", "TIR (% a.a.)", "Payback (anos)"],
        horizontal=True,
    )

    mapa_metricas = {
        "Score Final (ESG)": {
            "col": "score_final", "asc": False, "titulo_x": "Score Final ESG (pts)",
            "fmt": lambda x: fmt_num(x, 2, " pts"), "meta": None, "meta_txt": None,
            "label_ok": "Viável (atende todos os mínimos)", "label_abaixo": "Abaixo do mínimo em algum critério",
        },
        "VPL Dinâmico (R$/ha)": {
            "col": "vpl_din_ha", "asc": False, "titulo_x": "VPL Dinâmico (R$/ha)",
            "fmt": lambda x: f"R$ {fmt_num(x, 0)}", "meta": meta_vpl,
            "meta_txt": f"Mínimo Viável (≥ R$ {fmt_num(meta_vpl, 0)}/ha)",
            "label_ok": "Viável (≥ mínimo)", "label_abaixo": "Abaixo do mínimo",
        },
        "TIR (% a.a.)": {
            "col": "tir_pct", "asc": False, "titulo_x": "TIR (% a.a.)",
            "fmt": lambda x: fmt_num(x, 1, "%"), "meta": meta_tir * 100,
            "meta_txt": f"Mínimo Viável (≥ {fmt_num(meta_tir * 100, 1, '%')})",
            "label_ok": "Viável (≥ mínimo)", "label_abaixo": "Abaixo do mínimo",
        },
        "Payback (anos)": {
            "col": "payback", "asc": True, "titulo_x": "Payback (anos) — quanto menor, mais rápido o retorno",
            "fmt": lambda x: fmt_num(x, 1, " anos"), "meta": max_payback,
            "meta_txt": f"Máximo Viável (≤ {fmt_num(max_payback, 1, ' anos')})",
            "label_ok": "Viável (≤ máximo)", "label_abaixo": "Acima do máximo",
        },
    }
    cfg_m = mapa_metricas[metrica_cult]
    df_mot_g = df_mot_base.copy()

    def classificar_cultura(row):
        if row["veto_agro"]:
            return "Vetada"
        if metrica_cult == "Score Final (ESG)":
            return cfg_m["label_ok"] if row["atende_minimos"] else ("Vetada" if vetar_fora_metas else cfg_m["label_abaixo"])
        if metrica_cult == "VPL Dinâmico (R$/ha)":
            return cfg_m["label_ok"] if row["vpl_din_ha"] >= meta_vpl else cfg_m["label_abaixo"]
        if metrica_cult == "TIR (% a.a.)":
            return cfg_m["label_ok"] if row["tir"] >= meta_tir else cfg_m["label_abaixo"]
        return cfg_m["label_ok"] if row["payback"] <= max_payback else cfg_m["label_abaixo"]

    df_mot_g["situacao"] = df_mot_g.apply(classificar_cultura, axis=1)
    if apenas_viaveis:
        df_mot_g = df_mot_g[df_mot_g["situacao"] == cfg_m["label_ok"]].copy()
    df_ord = df_mot_g.sort_values(cfg_m["col"], ascending=cfg_m["asc"]).reset_index(drop=True)

    if df_ord.empty:
        st.warning("Nenhuma cultura atingiu o limite configurado. Reduza o limite na barra lateral ou marque 'Mostrar culturas e consórcios abaixo da meta?'.")
    else:
        hover_cult = (
            "<b>%{y}</b><br>Investimento: R$ %{customdata[0]:,.2f}/ha<br>"
            "VPL Dinâmico: R$ %{customdata[1]:,.2f}/ha<br>TIR: %{customdata[2]:.1f}% a.a.<br>"
            "Payback: %{customdata[3]:.1f} anos<br>RBC: %{customdata[4]:.2f}<br>"
            "Score Final: %{customdata[5]:.2f} pts<br>Viabilidade: %{customdata[6]}<extra></extra>"
        )
        st.plotly_chart(
            grafico_barras_status(
                df_ord, "cultura", cfg_m, "Vetada",
                ["inv_ha", "vpl_din_ha", "tir_pct", "payback", "rbc", "score_final", "status_metas"],
                hover_cult,
            ),
            use_container_width=True,
        )

    st.divider()

    st.subheader("Top 10 Consórcios Agronômicos (Inclui Mix do Produtor)")
    metrica_cons = st.radio(
        "Indicador dos consórcios:",
        ["Score ESG", "VPL Dinâmico (R$/ha)", "TIR (% a.a.)"],
        horizontal=True,
    )

    mapa_cons = {
        "Score ESG": {
            "col": "score_esg", "titulo_x": "Score ESG (pts)",
            "fmt": lambda x: fmt_num(x, 2, " pts"), "meta": None, "meta_txt": None,
            "label_ok": "Viável (atende todos os mínimos)", "label_abaixo": "Abaixo do mínimo em algum critério",
        },
        "VPL Dinâmico (R$/ha)": {
            "col": "vpl_din_ha", "titulo_x": "VPL Dinâmico (R$/ha)",
            "fmt": lambda x: f"R$ {fmt_num(x, 0)}", "meta": meta_vpl,
            "meta_txt": f"Mínimo Viável (≥ R$ {fmt_num(meta_vpl, 0)}/ha)",
            "label_ok": "Viável (≥ mínimo)", "label_abaixo": "Abaixo do mínimo",
        },
        "TIR (% a.a.)": {
            "col": "tir_pct", "titulo_x": "TIR Ponderada (% a.a.)",
            "fmt": lambda x: fmt_num(x, 1, "%"), "meta": meta_tir * 100,
            "meta_txt": f"Mínimo Viável (≥ {fmt_num(meta_tir * 100, 1, '%')})",
            "label_ok": "Viável (≥ mínimo)", "label_abaixo": "Abaixo do mínimo",
        },
    }
    cfg_c = mapa_cons[metrica_cons]
    df_con_g = df_con_base.copy()

    def classificar_consorcio(row):
        if row["veto_agro"]:
            return "Vetado"
        if metrica_cons == "Score ESG":
            return cfg_c["label_ok"] if row["atende_minimos"] else ("Vetado" if vetar_fora_metas else cfg_c["label_abaixo"])
        if metrica_cons == "VPL Dinâmico (R$/ha)":
            return cfg_c["label_ok"] if row["vpl_din_ha"] >= meta_vpl else cfg_c["label_abaixo"]
        return cfg_c["label_ok"] if row["tir"] >= meta_tir else cfg_c["label_abaixo"]

    df_con_g["situacao"] = df_con_g.apply(classificar_consorcio, axis=1)
    if apenas_viaveis:
        df_con_g = df_con_g[(df_con_g["situacao"] == cfg_c["label_ok"]) | (df_con_g["eh_mix_produtor"])].copy()

    df_con_ord = df_con_g.sort_values(cfg_c["col"], ascending=False).reset_index(drop=True)
    df_top10 = df_con_ord.head(10).copy()
    if df_con_ord["eh_mix_produtor"].any() and not df_top10["eh_mix_produtor"].any():
        df_top10 = pd.concat([df_top10, df_con_ord[df_con_ord["eh_mix_produtor"]]], ignore_index=True)

    if df_top10.empty:
        st.warning("Nenhum consórcio atingiu o limite configurado. Reduza o limite na barra lateral ou marque 'Mostrar culturas e consórcios abaixo da meta?'.")
    else:
        hover_cons = (
            "<b>%{y}</b><br>Investimento: R$ %{customdata[0]:,.2f}/ha<br>"
            "Fluxo Maturidade: R$ %{customdata[1]:,.2f}/ha/ano<br>VPL Dinâmico: R$ %{customdata[2]:,.2f}/ha<br>"
            "TIR: %{customdata[3]:.1f}% a.a.<br>Score ESG: %{customdata[4]:.2f} pts<br>"
            "Viabilidade: %{customdata[5]}<extra></extra>"
        )
        st.plotly_chart(
            grafico_barras_status(
                df_top10, "consorcio", cfg_c, "Vetado",
                ["inv_ha", "fluxo_ha", "vpl_din_ha", "tir_pct", "score_esg", "status_metas"],
                hover_cons,
                col_destaque="eh_mix_produtor",
            ),
            use_container_width=True,
        )

    st.divider()

    r_esq, r_dir = st.columns(2)
    with r_esq:
        st.subheader("Equilíbrio ESG dos Cenários")
        st.plotly_chart(
            grafico_radar_esg(
                df_det, "Cenário", "Econômico", "Ambiental", "Social",
                ["#4CAF50", "#2196F3", "#FFC107", "#E040FB"], altura=430, y_leg=-0.12,
            ),
            use_container_width=True,
        )

    with r_dir:
        st.subheader("Equilíbrio ESG por Cultura")
        df_opcoes_cult = df_mot_base[df_mot_base["atende_minimos"]] if apenas_viaveis else df_mot_base
        lista_culturas = df_opcoes_cult["cultura"].tolist()
        if not lista_culturas:
            st.warning("Nenhuma cultura atende todos os limites mínimos. Marque 'Mostrar culturas e consórcios abaixo da meta?' ou ajuste os limites.")
        else:
            selecionadas_esg = st.multiselect(
                "Selecione uma ou mais culturas para comparar:",
                options=lista_culturas, default=lista_culturas[:3], key="sel_radar_culturas",
            )
            if not selecionadas_esg:
                st.info("Selecione ao menos uma cultura acima para exibir o gráfico.")
            else:
                df_sel = df_opcoes_cult[df_opcoes_cult["cultura"].isin(selecionadas_esg)]
                st.plotly_chart(
                    grafico_radar_esg(
                        df_sel, "cultura", "score_econ", "amb", "soc",
                        ["#26A69A", "#FFA726", "#AB47BC", "#42A5F5", "#EF5350", "#EC407A", "#66BB6A"],
                        altura=360, y_leg=-0.14,
                    ),
                    use_container_width=True,
                )

    st.divider()

    st.subheader("Escala Cheia vs. Etapa 1 (Ano 0)")
    modo_escala = st.radio(
        "Visualizar comparação por:",
        ["Cenários Estratégicos", "Por Cultura Única"],
        horizontal=True,
    )

    if modo_escala == "Cenários Estratégicos":
        df_esc = df_det.rename(columns={
            "Cenário": "Item", "Invest. Total (R$)": "InvTotal",
            "Invest. Etapa 1 (R$)": "InvEtapa1", "Área Total (ha)": "AreaTotal",
            "Etapa 1 (ha)": "AreaEtapa1",
        })
    else:
        df_opcoes_esc = df_mot_base[df_mot_base["atende_minimos"]] if apenas_viaveis else df_mot_base
        opcoes_esc = df_opcoes_esc["cultura"].tolist()
        if not opcoes_esc:
            df_esc = pd.DataFrame()
        else:
            sel_escala = st.multiselect(
                "Selecione as culturas únicas para comparar (Escala Cheia vs. Etapa 1):",
                options=opcoes_esc, default=opcoes_esc[:5], key="sel_escala_culturas",
            )
            df_sub = df_opcoes_esc[df_opcoes_esc["cultura"].isin(sel_escala)].copy()
            df_esc = pd.DataFrame({
                "Item": df_sub["cultura"], "InvTotal": df_sub["inv_total"],
                "InvEtapa1": df_sub["inv_etapa1"], "AreaTotal": round(area_total, 1),
                "AreaEtapa1": df_sub["area_etapa1"],
            })

    if df_esc.empty:
        st.info("Nenhuma cultura selecionada ou elegível para exibir. Ajuste os limites ou marque 'Mostrar culturas e consórcios abaixo da meta?'.")
    else:
        st.plotly_chart(grafico_escala_etapa1(df_esc, area_total, res["cap_fin"]), use_container_width=True)
# endregion

# region Aba 4: Caixa, Expansão & Teste de Estresse
with tab4:
    modo_tab4 = st.radio(
        "Analisar caixa, expansão e estresse por:",
        ["Cenários Estratégicos", "Culturas Individuais"],
        horizontal=True,
        key="radio_modo_tab4",
    )

    if modo_tab4 == "Cenários Estratégicos":
        df_base_t4 = df_det.copy()
        dict_fluxos_t4 = res["fluxos_10_anos"]
        rotulo_sel_t4 = "Selecione o cenário para detalhar o fluxo de caixa:"
        idx_padrao_t4 = int(melhor_idx)
        rotulo_col_t4 = "Cenário"
    else:
        df_cult_t4 = res["detalhes_culturas"].copy()
        if not mostrar_abaixo_meta and df_cult_t4["atende_minimos"].any():
            df_cult_t4 = df_cult_t4[df_cult_t4["atende_minimos"]].copy()
        opcoes_t4 = df_cult_t4["Cenário"].tolist()
        sel_t4 = st.multiselect(
            "Selecione as culturas para comparar nas tabelas e gráficos abaixo:",
            options=opcoes_t4,
            default=opcoes_t4[:5],
            key="sel_culturas_tab4",
        )
        df_base_t4 = df_cult_t4[df_cult_t4["Cenário"].isin(sel_t4)].reset_index(drop=True)
        dict_fluxos_t4 = res["fluxos_culturas_10_anos"]
        rotulo_sel_t4 = "Selecione a cultura para detalhar o fluxo de caixa (10 anos):"
        idx_padrao_t4 = 0
        rotulo_col_t4 = "Cultura"

    if df_base_t4.empty:
        st.info("Selecione ao menos uma cultura acima (ou marque 'Mostrar culturas e consórcios abaixo da meta?' na barra lateral).")
    else:
        # 1. Fluxo de Caixa Ano a Ano + Carência
        st.subheader("1. Fluxo de Caixa Ano a Ano & Reserva de Giro (Etapa 1)")
        st.caption("Simula o caixa operacional durante a formação da lavoura e o impacto da carência e amortização do empréstimo ao longo de 10 anos.")

        item_escolhido = st.selectbox(
            rotulo_sel_t4,
            options=df_base_t4["Cenário"].tolist(),
            index=min(idx_padrao_t4, len(df_base_t4) - 1),
            key="sb_fluxo_tab4",
        )
        df_f10 = dict_fluxos_t4[item_escolhido]
        row_sel = df_base_t4[df_base_t4["Cenário"] == item_escolhido].iloc[0]

        m1, m2, m3 = st.columns(3)
        m1.metric("Capital de Giro Extra (Formação)", f"R$ {fmt_num(row_sel['Capital Giro Extra (R$)'], 2)}", help="Reserva adicional recomendada para cobrir eventuais saldos negativos antes da lavoura atingir a maturidade.")
        m2.metric("Parcela Anual Pós-Carência", f"R$ {fmt_num(row_sel['PMT Etapa 1 (R$)'], 2)}")
        m3.metric("Caixa Acumulado no Ano 10", f"R$ {fmt_num(df_f10['Caixa Acumulado (R$)'].iloc[-1], 2)}")

        st.plotly_chart(grafico_fluxo_10_anos(df_f10, item_escolhido), use_container_width=True)

        with st.expander("Ver tabela ano a ano (Anos 0 a 10)"):
            df_f10_exibir = pd.DataFrame({
                "Ano": df_f10["Ano"],
                "Fluxo Operacional (R$)": df_f10["Fluxo Operacional (R$)"].apply(lambda x: fmt_num(x, 2)),
                "Parcela / Juros BB (R$)": df_f10["Parcela / Juros BB (R$)"].apply(lambda x: fmt_num(x, 2)),
                "Saldo Líquido (R$)": df_f10["Saldo Líquido (R$)"].apply(lambda x: fmt_num(x, 2)),
                "Caixa Acumulado (R$)": df_f10["Caixa Acumulado (R$)"].apply(lambda x: fmt_num(x, 2)),
            })
            st.dataframe(df_f10_exibir, use_container_width=True, hide_index=True)

        st.divider()

        # 2. Gargalos Operacionais (Equipe, Água & Relevo) e Expansão (Etapa 2)
        st.subheader("2. Gargalos Operacionais (Equipe, Água & Relevo) e Expansão (Etapa 2)")
        st.caption(f"Baseado na equipe fixa de {fmt_num(mdo_fixa, 0)} pessoas e no limite outorgável IGAM-MG de {fmt_num(res['outorga_m3h'], 0)} m³/h (50% da Q7,10).")

        df_op_exibir = pd.DataFrame({
            rotulo_col_t4: df_base_t4["Cenário"],
            "Etapa 1 (ha)": df_base_t4["Etapa 1 (ha)"].apply(lambda x: fmt_num(x, 1)),
            "Equipe Pico (pessoas)": df_base_t4["Trab. Pico"].apply(lambda x: fmt_num(x, 1)),
            "Contratar no Pico": df_base_t4["Contratar Pico"].apply(
                lambda x: "0 (equipe fixa cobre)" if x <= 0 else f"+{fmt_num(x, 1)} diaristas"
            ),
            "Uso Outorga Água": df_base_t4["Uso Outorga (%)"].apply(lambda x: fmt_num(x, 1, "%")),
            "Aptidão Relevo": df_base_t4["Status Relevo"],
            "Área Restante (Etapa 2)": df_base_t4["Área Etapa 2 (ha)"].apply(lambda x: fmt_num(x, 1, " ha")),
            "Autofinanciamento Etapa 2": df_base_t4["Anos p/ Etapa 2"],
        })
        st.dataframe(df_op_exibir, use_container_width=True, hide_index=True)

        st.divider()

        # 3. Margem de Segurança (Break-even) & Teste de Estresse
        st.subheader(
            f"3. Margem de Segurança (Break-even) & Teste de Estresse (-{int(round(estresse_rec * 100))}% Preço / +{int(round(estresse_custo * 100))}% Custo)"
        )
        st.caption("Mostra o quanto o fluxo/preço pode cair até empatar com a parcela do banco (Break-even) e como o projeto se comporta no cenário de crise configurado.")

        g_b1, g_b2 = st.columns(2)
        with g_b1:
            st.plotly_chart(grafico_margem_seguranca(df_base_t4), use_container_width=True)
        with g_b2:
            st.plotly_chart(
                grafico_estresse_icd(df_base_t4, int(round(estresse_rec * 100)), int(round(estresse_custo * 100))),
                use_container_width=True,
            )

        df_est_exibir = pd.DataFrame({
            rotulo_col_t4: df_base_t4["Cenário"],
            "Fluxo Base (R$/ano)": df_base_t4["Fluxo Etapa 1 (R$)"].apply(lambda x: fmt_num(x, 2)),
            "Margem até Break-even": df_base_t4["Margem Quebra (%)"].apply(lambda x: f"-{fmt_num(x, 1)}%"),
            "Margem Folga BB (1,30x)": df_base_t4["Margem BB 1.3x (%)"].apply(lambda x: f"-{fmt_num(x, 1)}%"),
            "Fluxo Crise (R$/ano)": df_base_t4["Fluxo Estresse (R$)"].apply(lambda x: fmt_num(x, 2)),
            "Sobra Pós-BB Crise": df_base_t4["Sobra Estresse (R$)"].apply(lambda x: fmt_num(x, 2)),
            "ICD Crise": df_base_t4["ICD Estresse"].apply(lambda x: fmt_num(x, 2, "x")),
            "Situação BB": df_base_t4["ICD Estresse"].apply(
                lambda x: "Paga com folga" if x >= 1.30 else ("Apertado (1,0x–1,3x)" if x >= 1.0 else "Risco de atraso")
            ),
        })
        st.dataframe(df_est_exibir, use_container_width=True, hide_index=True)
# endregion

# region Aba 5: Mapa & Croqui de Plantio (KMZ + Aptidão Real por Declividade)
@st.cache_data(ttl=3600, show_spinner=False)
def _buscar_relevo_em_cache(bbox_arredondado: tuple[float, float, float, float], lon0: float, lat0: float):
    return buscar_relevo_automatico(bbox_arredondado, lon0=lon0, lat0=lat0, grade_n=14)


with tab5:
    st.subheader("Mapa Interativo & Croqui de Plantio (.KMZ)")
    st.caption(
        "Envie apenas o(s) arquivo(s) .kmz da propriedade: o simulador consulta o relevo via satélite (SRTM 30m / Copernicus), "
        "filtra automaticamente apenas as zonas aptas para a declividade de cada cultura (descartando faixas inviáveis de mecanizar e retalhos pequenos) "
        "e recorta a Etapa 1 conforme o orçamento do Ano 0."
    )

    up_kmz_col, opt_col = st.columns([1.6, 1.4])
    with up_kmz_col:
        arquivos_kmz = st.file_uploader(
            "Enviar arquivo(s) .KMZ ou .KML da Fazenda",
            type=["kmz", "kml"],
            accept_multiple_files=True,
            key="uploader_kmz_fazenda",
            help="Selecione vários .kmz (perímetro, talhões e terreiro) ou o arquivo único exportado da pasta do Google Earth Pro.",
        )
    with opt_col:
        ativar_relevo_auto = st.checkbox(
            "Ativar leitura automática de relevo (Satélite)",
            value=True,
            help="Calcula declividade, área 3D, face solar e curvas de nível suavizadas usando apenas as coordenadas do .kmz.",
        )
        restringir_aptidao_kmz = st.checkbox(
            "Plantar só em zonas aptas de declividade (descartar inviáveis)",
            value=True,
            disabled=(not ativar_relevo_auto),
            help="Recorta cada talhão mantendo só o que a cultura suporta (0–20% mecanizáveis; 0–45% perenes) e exclui gargalos estreitos e retalhos ilógicos.",
        )
        limitar_orcamento_kmz = st.checkbox(
            "Recortar Etapa 1 pelo orçamento do Ano 0?",
            value=True,
            help="Separa a área apta de cada talhão em Etapa 1 (colorido = viável hoje) e Etapa 2 (cinza = expansão futura).",
        )
        incluir_ocultos_kmz = st.checkbox(
            "Incluir polígonos desmarcados no Google Earth?",
            value=False,
            help="Mantém ignorados polígonos desmarcados no Google Earth (ex.: rascunhos sem título).",
        )

    if not arquivos_kmz:
        st.info(
            "Nenhum arquivo .KMZ carregado ainda. Envie acima os polígonos exportados do Google Earth Pro "
            "(perímetro da fazenda, talhões de plantio e terreiro) para gerar o croqui interativo."
        )
    else:
        poligonos_kmz = ler_arquivos_kmz(arquivos_kmz, incluir_ocultos=incluir_ocultos_kmz)
        if not poligonos_kmz:
            st.warning("Não foram encontrados polígonos válidos nos arquivos .KMZ/.KML enviados.")
        else:
            dados_relevo = None
            if ativar_relevo_auto:
                todas_bounds = [p["poly_wgs84"].bounds for p in poligonos_kmz]
                bbox_key = (
                    round(min(b[0] for b in todas_bounds), 5),
                    round(min(b[1] for b in todas_bounds), 5),
                    round(max(b[2] for b in todas_bounds), 5),
                    round(max(b[3] for b in todas_bounds), 5),
                )
                try:
                    with st.spinner("Consultando relevo de satélite para a área da fazenda..."):
                        dados_relevo = _buscar_relevo_em_cache(
                            bbox_key,
                            round(poligonos_kmz[0]["lon0"], 5),
                            round(poligonos_kmz[0]["lat0"], 5),
                        )
                    st.success(
                        f"Relevo carregado via **{dados_relevo['fonte']}** • "
                        f"Altitude na área: **{fmt_num(dados_relevo['elev_min_geral'], 0)} m a {fmt_num(dados_relevo['elev_max_geral'], 0)} m** "
                        f"(macrozoneamento inicial — marcação fina em campo exige conferência local)."
                    )
                except Exception as exc_rel:
                    st.warning(
                        f"Não foi possível consultar o relevo online neste momento ({exc_rel}). "
                        f"O mapa e o croqui continuam funcionando normalmente no modo plano."
                    )
                    dados_relevo = None

            zonas_editaveis_kmz = [
                p for p in poligonos_kmz if p["papel"] not in ("Perímetro Total", "Infraestrutura / Terreiro")
            ]

            mapa_inv_ha = {"(Não plantado)": 0.0}
            mapa_relevo_req = {"(Não plantado)": ""}
            for _, r_m in res["motor"].iterrows():
                mapa_inv_ha[r_m["cultura"]] = float(r_m["inv_ha"])
                mapa_relevo_req[r_m["cultura"]] = str(r_m["relevo"])
            for _, r_c in res["consorcios"].iterrows():
                mapa_inv_ha[r_c["consorcio"]] = float(r_c["inv_ha"])
                rel_a = mapa_relevo_req.get(r_c["cultura_a"], "")
                rel_b = mapa_relevo_req.get(r_c["cultura_b"], "")
                if ("Suave" in rel_a and "Declivoso" not in rel_a) or ("Suave" in rel_b and "Declivoso" not in rel_b):
                    mapa_relevo_req[r_c["consorcio"]] = "Suave (0-20%)"
                else:
                    mapa_relevo_req[r_c["consorcio"]] = "Declivoso/Suave"

            opcoes_plantio_kmz = ["(Não plantado)"] + res["motor"]["cultura"].tolist() + res["consorcios"]["consorcio"].tolist()

            st.markdown("#### Distribuição de Culturas & Zonas de APP por Polígono")
            alocacoes_kmz = {}
            if not zonas_editaveis_kmz:
                st.warning("Nenhuma zona de plantio ou APP foi identificada (apenas perímetro ou infraestrutura).")
            else:
                cols_tal = st.columns(min(3, len(zonas_editaveis_kmz)))
                for idx_t, tal in enumerate(zonas_editaveis_kmz):
                    with cols_tal[idx_t % len(cols_tal)]:
                        with st.container(border=True):
                            eh_app_padrao = (tal["papel"] == "APP / Reserva")
                            rotulo_padrao = f"APP / Reserva {idx_t + 1}" if eh_app_padrao else f"Talhão {idx_t + 1}"
                            nome_legenda = st.text_input(
                                f"Nome no mapa ({fmt_num(tal['area_ha'], 2, ' ha')}):",
                                value=rotulo_padrao,
                                key=f"kmz_nome_{idx_t}",
                                help=f"Nome original no KMZ: {tal['nome']}",
                            )
                            eh_app = st.checkbox(
                                "Zona de APP / Reserva (proibido plantar)",
                                value=eh_app_padrao,
                                key=f"kmz_app_{idx_t}",
                                help="Bloqueia o plantio nesta área e desconta este polígono de qualquer talhão produtivo que se sobreponha a ele.",
                            )
                            if eh_app:
                                st.caption("Área protegida: excluída do plantio, do orçamento e subtraída de talhões sobrepostos.")
                                alocacoes_kmz[tal["nome"]] = {
                                    "nome_exibicao": nome_legenda,
                                    "eh_app": True,
                                    "cultura": "(Não plantado)",
                                    "inv_ha": 0.0,
                                    "relevo": "",
                                    "esp_linha": 3.0,
                                    "esp_planta": 2.0,
                                    "unidade": "mudas",
                                    "sombra": None,
                                }
                            else:
                                idx_def = min(idx_t + 1, len(opcoes_plantio_kmz) - 1)
                                cult_esc = st.selectbox(
                                    "Cultura / Consórcio:",
                                    options=opcoes_plantio_kmz,
                                    index=idx_def,
                                    key=f"kmz_cult_{idx_t}",
                                )
                                esp_pad = obter_espacamento_cultura(cult_esc)
                                c_e1, c_e2 = st.columns(2)
                                with c_e1:
                                    esp_l = st.number_input(
                                        "Entre linhas (m)",
                                        min_value=0.2,
                                        max_value=50.0,
                                        value=float(esp_pad["esp_linha"]),
                                        step=0.1,
                                        key=f"kmz_espl_{idx_t}",
                                    )
                                with c_e2:
                                    esp_p = st.number_input(
                                        "Entre plantas (m)",
                                        min_value=0.1,
                                        max_value=50.0,
                                        value=float(esp_pad["esp_planta"]),
                                        step=0.1,
                                        key=f"kmz_espp_{idx_t}",
                                    )
                                alocacoes_kmz[tal["nome"]] = {
                                    "nome_exibicao": nome_legenda,
                                    "eh_app": False,
                                    "cultura": cult_esc,
                                    "inv_ha": mapa_inv_ha.get(cult_esc, 0.0),
                                    "relevo": mapa_relevo_req.get(cult_esc, ""),
                                    "esp_linha": esp_l,
                                    "esp_planta": esp_p,
                                    "unidade": esp_pad["unidade"],
                                    "sombra": esp_pad["sombra"],
                                }

            # 1. Cartões de métricas de área (no topo, antes do menu do mapa)
            resumo_areas = resumir_areas_fazenda(poligonos_kmz, dados_relevo, alocacoes_kmz)
            area_protegida_tot = round(resumo_areas["area_app_marcada_ha"] + resumo_areas["area_remanescente_ha"], 2)
            k1, k2, k3, k4 = st.columns(4)
            k1.metric(
                "Perímetro Total (KMZ)",
                f"{fmt_num(resumo_areas['area_perim_tot'], 2)} ha"
                if resumo_areas["area_perim_tot"] > 0
                else f"{fmt_num(resumo_areas['area_talhoes_tot'] + resumo_areas['area_app_marcada_ha'] + resumo_areas['area_infra_tot'], 2)} ha",
            )
            k2.metric("Talhões Úteis (Fora APP)", f"{fmt_num(resumo_areas['area_talhoes_tot'], 2)} ha")
            k3.metric("Terreiro & Secagem", f"{fmt_num(resumo_areas['area_infra_tot'], 2)} ha")
            k4.metric(
                "APP / Reserva & Mata",
                f"{fmt_num(area_protegida_tot, 2)} ha",
                help=f"APP marcada nos polígonos: {fmt_num(resumo_areas['area_app_marcada_ha'], 2)} ha | Remanescente: {fmt_num(resumo_areas['area_remanescente_ha'], 2)} ha",
            )

            # 2. Faixa azul de relevo + botão de aplicar na barra lateral
            if dados_relevo is not None and (resumo_areas["area_suave_mde_ha"] + resumo_areas["area_declivosa_mde_ha"]) > 0:
                s_c1, s_c2 = st.columns([2.2, 1])
                with s_c1:
                    st.info(
                        f"**Relevo estimado nos talhões (Satélite):** "
                        f"**{fmt_num(resumo_areas['area_suave_mde_ha'], 2)} ha** suaves (0–20%) + "
                        f"**{fmt_num(resumo_areas['area_declivosa_mde_ha'], 2)} ha** declivosos (>20%)."
                    )
                with s_c2:
                    def _aplicar_areas_relevo(suave_val: float, decl_val: float):
                        st.session_state["in_suave"] = fmt_num(suave_val, 2)
                        st.session_state["in_decl"] = fmt_num(decl_val, 2)

                    st.button(
                        "Aplicar áreas do Relevo no Simulador",
                        use_container_width=True,
                        on_click=_aplicar_areas_relevo,
                        args=(resumo_areas["area_suave_mde_ha"], resumo_areas["area_declivosa_mde_ha"]),
                        help="Atualiza Área Suave e Área Declivosa na barra lateral com os valores estimados automaticamente.",
                    )

            # Monta os dados dos campeões da simulação (Cenário 2 = Divisão 2 Culturas | Cenário 3 = Consórcio Campeão)
            df_mot_camp = res["motor"]
            df_cons_cat = res["consorcios"][~res["consorcios"]["eh_mix_produtor"]].reset_index(drop=True)
            c3_camp = df_cons_cat.iloc[0] if not df_cons_cat.empty else res["consorcios"].iloc[0]
            c2_s_camp = df_mot_camp.sort_values("score_suave", ascending=False).iloc[0]
            c2_d_df = df_mot_camp[df_mot_camp["cultura"] != c2_s_camp["cultura"]].sort_values("score_decl", ascending=False)
            c2_d_camp = c2_d_df.iloc[0] if not c2_d_df.empty else c2_s_camp

            score_div2_camp = float(res["cenarios"].iloc[1]["Score ESG"]) if len(res["cenarios"]) > 1 else 0.0
            campeoes_mapa = {
                "cenario_vencedor_idx": int(melhor_idx),
                "cenario_vencedor_nome": str(vencedor["Cenário"]),
                "consorcio": {
                    "nome": str(c3_camp["consorcio"]),
                    "cultura_a": str(c3_camp["cultura_a"]),
                    "pct_a": float(c3_camp["pct_a"]),
                    "cultura_b": str(c3_camp["cultura_b"]),
                    "pct_b": float(c3_camp["pct_b"]),
                    "inv_ha": float(c3_camp["inv_ha"]),
                    "relevo_a": mapa_relevo_req.get(str(c3_camp["cultura_a"]), ""),
                    "relevo_b": mapa_relevo_req.get(str(c3_camp["cultura_b"]), ""),
                    "relevo_combinado": mapa_relevo_req.get(str(c3_camp["consorcio"]), ""),
                    "score_esg": float(c3_camp["score_esg"]),
                    "eh_campeao_geral": (int(melhor_idx) == 2),
                },
                "divisao_2": {
                    "nome": f"{c2_s_camp['cultura']} + {c2_d_camp['cultura']}",
                    "cultura_suave": str(c2_s_camp["cultura"]),
                    "inv_ha_suave": float(c2_s_camp["inv_ha"]),
                    "relevo_suave": str(c2_s_camp["relevo"]),
                    "cultura_decl": str(c2_d_camp["cultura"]),
                    "inv_ha_decl": float(c2_d_camp["inv_ha"]),
                    "relevo_decl": str(c2_d_camp["relevo"]),
                    "score_esg": score_div2_camp,
                    "pct_suave_barra": float(pct_suave / 100.0) if area_total > 0 else 0.5,
                    "eh_campeao_geral": (int(melhor_idx) == 1),
                },
            }

            # 3. Menu de marcação do mapa (posicionado abaixo dos valores e abaixo da faixa azul)
            opcoes_vis = [
                "Croqui Manual (por Talhão)",
                "Consórcio Campeão",
                "Divisão 2 Culturas",
            ]
            if dados_relevo is not None:
                opcoes_vis.extend([
                    "Relevo & Curvas de Nível",
                    "Declividade (0–20% / >20%)",
                ])

            modo_mapa = st.radio(
                "Modo de visualização do mapa (alterne sem precisar mexer nos seletores dos talhões):",
                options=opcoes_vis,
                horizontal=True,
                key="kmz_modo_mapa",
            )

            # Caixa resumo automática indicando o que ganhou nos modos dos campeões
            if modo_mapa == "Consórcio Campeão":
                c_info = campeoes_mapa["consorcio"]
                selo_geral = " • Campeão Geral da Simulação" if c_info["eh_campeao_geral"] else ""
                with st.container(border=True):
                    st.markdown(
                        f"**Consórcio Campeão (Cenário 3):** **{c_info['nome']}** "
                        f"(Score ESG: **{fmt_num(c_info['score_esg'], 2)} pts**{selo_geral})"
                    )
                    st.caption(
                        f"Aplicado automaticamente nos talhões fora de APP: "
                        f"{int(round(c_info['pct_a'] * 100))}% {c_info['cultura_a']} (Verde) + "
                        f"{int(round(c_info['pct_b'] * 100))}% {c_info['cultura_b']} (Azul)."
                    )
            elif modo_mapa == "Divisão 2 Culturas":
                d_info = campeoes_mapa["divisao_2"]
                selo_geral = " • Campeão Geral da Simulação" if d_info["eh_campeao_geral"] else ""
                with st.container(border=True):
                    st.markdown(
                        f"**Divisão em 2 Culturas (Cenário 2):** **{d_info['nome']}** "
                        f"(Score ESG: **{fmt_num(d_info['score_esg'], 2)} pts**{selo_geral})"
                    )
                    st.caption(
                        f"Aplicada automaticamente pelo relevo nos talhões fora de APP: "
                        f"{d_info['cultura_suave']} nas zonas Suaves 0–20% (Verde) + "
                        f"{d_info['cultura_decl']} nas zonas Declivosas 20–45% (Azul)."
                    )

            mostrar_linhas_plantio = True
            alinhar_linhas_relevo = (dados_relevo is not None)
            equidistancia_mestra = 10.0
            area_min_frag = 0.25

            eh_vis_plantio = modo_mapa.startswith(("Croqui", "Consórcio", "Divisão"))
            if eh_vis_plantio:
                mc1, mc2, mc3, mc4 = st.columns([1.0, 1.15, 1.0, 1.25])
                with mc1:
                    mostrar_linhas_plantio = st.checkbox(
                        "Mostrar linhas-guia",
                        value=True,
                        key="kmz_chk_linhas_guia",
                        help="Desenha linhas-guia espaçadas de forma limpa somente nas zonas aptas.",
                    )
                with mc2:
                    if dados_relevo is not None and mostrar_linhas_plantio:
                        alinhar_linhas_relevo = st.checkbox(
                            "Alinhar pelo relevo (nível)",
                            value=True,
                            key="kmz_chk_alinhar_relevo",
                            help="Orienta automaticamente as linhas de cada talhão perpendicular à queda média do terreno.",
                        )
                with mc3:
                    if dados_relevo is not None and restringir_aptidao_kmz:
                        area_min_frag = st.number_input(
                            "Mancha mínima (ha)",
                            min_value=0.05,
                            max_value=3.0,
                            value=0.25,
                            step=0.05,
                            key="kmz_min_frag_ha",
                            help="Descarta retalhos isolados menores que este tamanho (inviáveis de mecanizar/manejar).",
                        )
                with mc4:
                    angulo_renques = st.slider(
                        "Ângulo de recorte Etapa 1 (°):",
                        min_value=0,
                        max_value=180,
                        value=30,
                        step=5,
                        key="kmz_angulo_linhas",
                    )
            elif modo_mapa.startswith("Relevo"):
                angulo_renques = float(st.session_state.get("kmz_angulo_linhas", 30))
                area_min_frag = float(st.session_state.get("kmz_min_frag_ha", 0.25))
                equidistancia_mestra = st.slider(
                    "Equidistância das curvas de nível (metros de altitude):",
                    min_value=5,
                    max_value=25,
                    value=10,
                    step=5,
                    key="kmz_eq_curvas",
                )
            else:
                angulo_renques = float(st.session_state.get("kmz_angulo_linhas", 30))
                area_min_frag = float(st.session_state.get("kmz_min_frag_ha", 0.25))

            croqui = processar_croqui_fazenda(
                poligonos=poligonos_kmz,
                alocacoes_talhoes=alocacoes_kmz,
                cap_fin_ano0=res["cap_fin"],
                limitar_etapa1=limitar_orcamento_kmz,
                angulo_linhas=float(angulo_renques),
                dados_relevo=dados_relevo,
                modo_mapa=modo_mapa,
                mostrar_linhas_plantio=mostrar_linhas_plantio,
                alinhar_linhas_relevo=alinhar_linhas_relevo,
                equidistancia_mestra=float(equidistancia_mestra),
                restringir_por_aptidao=restringir_aptidao_kmz,
                area_min_fragmento_ha=float(area_min_frag),
                campeoes=campeoes_mapa,
            )

            if croqui["alertas_talhoes"]:
                st.warning("**Zoneamento de Aptidão & Restrições de Declividade:**\n\n" + "\n".join(f"- {a}" for a in croqui["alertas_talhoes"]))

            st.plotly_chart(croqui["fig"], use_container_width=True)

            df_res_kmz = croqui["resumo_df"]
            if not df_res_kmz.empty:
                df_res_kmz_exibir = df_res_kmz.copy()
                for col_f2 in [
                    "Área Total (ha)",
                    "Área Apta (ha)",
                    "Inviável / APP (ha)",
                    "Etapa 1 Ano 0 (ha)",
                    "Etapa 2 Expansão (ha)",
                    "Investimento Etapa 1 (R$)",
                ]:
                    if col_f2 in df_res_kmz_exibir.columns:
                        df_res_kmz_exibir[col_f2] = df_res_kmz_exibir[col_f2].apply(lambda x: fmt_num(x, 2))
                for col_pct in ["Decliv. Média (%)"]:
                    if col_pct in df_res_kmz_exibir.columns:
                        df_res_kmz_exibir[col_pct] = df_res_kmz_exibir[col_pct].apply(lambda x: fmt_num(x, 1, "%"))
                st.dataframe(df_res_kmz_exibir, use_container_width=True, hide_index=True)

            if croqui["kmz_bytes"]:
                nome_arq_kmz = (
                    "Croqui_Consorcio_Campeao_Fazenda_Venancio.kmz"
                    if modo_mapa == "Consórcio Campeão"
                    else (
                        "Croqui_Divisao_2_Culturas_Fazenda_Venancio.kmz"
                        if modo_mapa == "Divisão 2 Culturas"
                        else "Croqui_Plantio_Fazenda_Venancio.kmz"
                    )
                )
                st.download_button(
                    label=f"Baixar {modo_mapa} (.kmz para Google Earth / Celular)",
                    data=croqui["kmz_bytes"],
                    file_name=nome_arq_kmz,
                    mime="application/vnd.google-earth.kmz",
                    use_container_width=True,
                )
# endregion
