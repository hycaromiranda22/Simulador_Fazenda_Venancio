import plotly.graph_objects as go


def fmt_num(valor: float, casas: int = 2, sufixo: str = "") -> str:
    texto = f"{valor:,.{casas}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{texto}{sufixo}"


# region Barras Horizontais com Status e Linha de Limite
def grafico_barras_status(df, col_y, cfg_m, label_veto, cols_hover, hovertemplate, col_destaque: str | None = None):
    cores = {cfg_m["label_ok"]: "#26A69A", cfg_m["label_abaixo"]: "#FFA726", label_veto: "#EF5350"}
    fig = go.Figure()
    largura = 0.5 if len(df) <= 3 else None

    for situacao in [cfg_m["label_ok"], cfg_m["label_abaixo"], label_veto]:
        sub = df[df["situacao"] == situacao]
        if sub.empty:
            continue
        if col_destaque and col_destaque in sub.columns:
            borda_cor = ["#FFD54F" if bool(flag) else "rgba(0,0,0,0)" for flag in sub[col_destaque]]
            borda_larg = [2.5 if bool(flag) else 0.0 for flag in sub[col_destaque]]
        else:
            borda_cor = "rgba(0,0,0,0)"
            borda_larg = 0.0

        fig.add_trace(
            go.Bar(
                y=sub[col_y],
                x=sub[cfg_m["col"]],
                name=situacao,
                orientation="h",
                width=largura,
                marker=dict(
                    color=cores[situacao],
                    line=dict(color=borda_cor, width=borda_larg),
                ),
                text=[cfg_m["fmt"](v) for v in sub[cfg_m["col"]]],
                textposition="outside",
                cliponaxis=False,
                customdata=sub[cols_hover],
                hovertemplate=hovertemplate,
            )
        )

    if cfg_m["meta"] is not None and cfg_m["meta"] > 0:
        fig.add_vline(
            x=cfg_m["meta"],
            line_dash="dash",
            line_color="#F4B400",
            annotation_text=cfg_m["meta_txt"],
            annotation_position="top right",
            annotation_yshift=14,
        )

    fig.update_layout(
        height=max(220, len(df) * 40 + 115),
        barmode="overlay",
        xaxis_title=cfg_m["titulo_x"],
        yaxis=dict(categoryorder="array", categoryarray=df[col_y].tolist(), autorange="reversed"),
        legend=dict(orientation="h", yanchor="bottom", y=1.06, xanchor="left", x=0),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        margin=dict(l=10, r=95, t=65, b=40),
    )
    return fig
# endregion


# region Gráfico Radar ESG
def grafico_radar_esg(df, col_nome, col_econ, col_amb, col_soc, cores, altura=420, y_leg=-0.12):
    categorias = ["Econômico", "Ambiental", "Social", "Econômico"]
    fig = go.Figure()
    for idx, (_, row) in enumerate(df.iterrows()):
        valores = [row[col_econ], row[col_amb], row[col_soc], row[col_econ]]
        fig.add_trace(
            go.Scatterpolar(
                r=valores,
                theta=categorias,
                fill="toself",
                name=row[col_nome],
                line=dict(color=cores[idx % len(cores)], width=2),
                opacity=0.72,
            )
        )
    fig.update_layout(
        height=altura,
        polar=dict(
            bgcolor="rgba(0,0,0,0)",
            radialaxis=dict(visible=True, range=[0, 100], gridcolor="rgba(255,255,255,0.18)"),
            angularaxis=dict(gridcolor="rgba(255,255,255,0.18)"),
        ),
        legend=dict(orientation="h", yanchor="top", y=y_leg, xanchor="center", x=0.5),
        paper_bgcolor="rgba(0,0,0,0)",
        margin=dict(l=40, r=40, t=25, b=70),
    )
    return fig
# endregion


# region Gráfico Escala Cheia vs. Etapa 1
def grafico_escala_etapa1(df_esc, area_total: float, cap_fin: float):
    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            y=df_esc["Item"],
            x=df_esc["InvTotal"],
            name=f"Escala Cheia ({fmt_num(area_total, 1, ' ha')})",
            orientation="h",
            marker_color="#5C6BC0",
            text=[f"{fmt_num(a, 1)} ha" for a in df_esc["AreaTotal"]],
            textposition="auto",
            hovertemplate="<b>%{y}</b><br>Escala Cheia: R$ %{x:,.2f} (%{text})<extra></extra>",
        )
    )
    fig.add_trace(
        go.Bar(
            y=df_esc["Item"],
            x=df_esc["InvEtapa1"],
            name="Etapa 1 (Viável no Ano 0)",
            orientation="h",
            marker_color="#26A69A",
            text=[f"{fmt_num(a, 1)} ha" for a in df_esc["AreaEtapa1"]],
            textposition="auto",
            hovertemplate="<b>%{y}</b><br>Etapa 1: R$ %{x:,.2f} (%{text})<extra></extra>",
        )
    )
    fig.add_vline(
        x=cap_fin,
        line_dash="dash",
        line_color="#FF7043",
        annotation_text=f"Limite Ano 0 (R$ {fmt_num(cap_fin, 0)})",
        annotation_position="top right",
        annotation_yshift=14,
    )
    fig.update_layout(
        height=max(320, len(df_esc) * 75 + 125),
        barmode="group",
        xaxis_title="Investimento (R$)",
        yaxis=dict(autorange="reversed"),
        legend=dict(orientation="h", yanchor="bottom", y=1.06, xanchor="left", x=0),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        margin=dict(l=10, r=30, t=65, b=40),
    )
    return fig
# endregion


# region Gráfico Fluxo de Caixa 10 Anos (Anual + Acumulado)
def grafico_fluxo_10_anos(df_f10, nome_cenario: str):
    fig = go.Figure()
    cores_saldo = ["#EF5350" if v < 0 else "#26A69A" for v in df_f10["Saldo Líquido (R$)"]]
    fig.add_trace(
        go.Bar(
            x=df_f10["Ano"],
            y=df_f10["Saldo Líquido (R$)"],
            name="Saldo Líquido do Ano (Pós-Parcela BB)",
            marker_color=cores_saldo,
            opacity=0.82,
            hovertemplate="<b>%{x}</b><br>Saldo no Ano: R$ %{y:,.2f}<extra></extra>",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=df_f10["Ano"],
            y=df_f10["Caixa Acumulado (R$)"],
            name="Caixa Acumulado",
            mode="lines+markers",
            line=dict(color="#F4B400", width=3),
            marker=dict(size=8),
            hovertemplate="<b>%{x}</b><br>Caixa Acumulado: R$ %{y:,.2f}<extra></extra>",
        )
    )
    fig.add_hline(y=0, line_dash="dot", line_color="rgba(255,255,255,0.4)")
    fig.update_layout(
        title=dict(text=f"Evolução do Caixa (Anos 0 a 10) — {nome_cenario}", font=dict(size=15)),
        height=410,
        xaxis_title="Horizonte do Projeto",
        yaxis_title="Valor (R$)",
        legend=dict(orientation="h", yanchor="bottom", y=1.04, xanchor="left", x=0),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        margin=dict(l=20, r=20, t=75, b=40),
    )
    return fig
# endregion


# region Gráfico Teste de Estresse & Margem de Segurança
def grafico_estresse_icd(df_det, queda_rec_pct: int, alta_custo_pct: int):
    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            x=df_det["Cenário"],
            y=df_det["ICD Base"].clip(upper=12),
            name="ICD Cenário Base",
            marker_color="#26A69A",
            text=[f"{fmt_num(v, 2)}x" if v < 90 else "Sem dívida" for v in df_det["ICD Base"]],
            textposition="outside",
            cliponaxis=False,
        )
    )
    fig.add_trace(
        go.Bar(
            x=df_det["Cenário"],
            y=df_det["ICD Estresse"].clip(upper=12),
            name=f"ICD Estresse (-{queda_rec_pct}% preço / +{alta_custo_pct}% custo)",
            marker_color="#FFA726",
            text=[f"{fmt_num(v, 2)}x" if v < 90 else "Sem dívida" for v in df_det["ICD Estresse"]],
            textposition="outside",
            cliponaxis=False,
        )
    )
    fig.add_hline(
        y=1.30,
        line_dash="dash",
        line_color="#EF5350",
        annotation_text="Exigência Mínima BB (1,30x)",
        annotation_position="top right",
        annotation_yshift=10,
    )
    fig.update_layout(
        height=390,
        barmode="group",
        yaxis_title="Índice de Cobertura da Dívida (ICD)",
        legend=dict(orientation="h", yanchor="bottom", y=1.06, xanchor="left", x=0),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        margin=dict(l=20, r=20, t=65, b=40),
    )
    return fig


def grafico_margem_seguranca(df_det):
    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            y=df_det["Cenário"],
            x=df_det["Margem Quebra (%)"],
            name="Queda máxima até empatar com o banco (ICD = 1,0x)",
            orientation="h",
            marker_color="#42A5F5",
            text=[f"-{fmt_num(v, 1)}%" for v in df_det["Margem Quebra (%)"]],
            textposition="outside",
            cliponaxis=False,
        )
    )
    fig.add_trace(
        go.Bar(
            y=df_det["Cenário"],
            x=df_det["Margem BB 1.3x (%)"],
            name="Queda máxima mantendo folga BB (ICD ≥ 1,30x)",
            orientation="h",
            marker_color="#26A69A",
            text=[f"-{fmt_num(v, 1)}%" for v in df_det["Margem BB 1.3x (%)"]],
            textposition="outside",
            cliponaxis=False,
        )
    )
    fig.update_layout(
        height=max(290, len(df_det) * 70 + 115),
        barmode="group",
        xaxis_title="Queda Suportada no Fluxo / Preço (%)",
        xaxis=dict(range=[0, 115]),
        yaxis=dict(autorange="reversed"),
        legend=dict(orientation="h", yanchor="bottom", y=1.06, xanchor="left", x=0),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        margin=dict(l=10, r=60, t=65, b=40),
    )
    return fig
# endregion
