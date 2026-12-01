"""Relatório em PDF do cálculo dos pesos globais (total ou parcial), resumido em gráficos.

Quatro seções, nesta ordem: 1 Colaboradores, 2 Notas e pesos de critérios e dimensões,
3 Parâmetros de cálculo e 4 Resultados.
"""
from io import BytesIO
import math
import textwrap
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader
from reportlab.platypus import Image, KeepTogether, PageBreak, Paragraph, Spacer, Table, TableStyle

from api.services import extracao_atributos_relatorios as estilo
from api.services.relatorio_fases_pdf import _hero

MEDIDAS = {
    'aritmetica': 'Média aritmética dos índices',
    'geometrica': 'Média geométrica dos índices',
    'mediana': 'Mediana dos índices',
    'moda': 'Moda dos índices',
}
BASES = {
    'ponderados': 'Pesos ponderados (peso do critério × peso da dimensão)',
    'brutos': 'Pesos brutos (peso do critério, sem o peso da dimensão)',
}
ALERTA = colors.HexColor('#e07b24')
ALERTA_FUNDO = colors.HexColor('#fdf1e6')
TINTA = '#1b2a38'
EIXO = '#33495c'
GRADE = '#e3e9ee'
LARGURA_POL = 7.2
ESCALA_SAATY = [1 / 9, 1 / 7, 1 / 5, 1 / 3, 1, 3, 5, 7, 9]


def _num(valor, casas=4):
    if valor is None or not math.isfinite(float(valor)):
        return '—'
    return estilo.numero(valor, casas)


def _pct(valor, casas=2):
    return '—' if valor is None else estilo.numero(float(valor) * 100, casas) + '%'


def _faixa(e, texto):
    quadro = Table([[Paragraph(escape(texto), e['corpo'])]], colWidths=[estilo.LARGURA], hAlign='LEFT')
    quadro.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), ALERTA_FUNDO), ('BOX', (0, 0), (-1, -1), .8, ALERTA),
        ('LINEBEFORE', (0, 0), (0, -1), 4, ALERTA), ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ('RIGHTPADDING', (0, 0), (-1, -1), 8), ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 6)]))
    return quadro


def _secao(e, numero, titulo, subtitulo, parcial):
    """Cabeçalho de seção: faixa clara com filete verde e, no cálculo parcial, o selo PARCIAL."""
    nome = ParagraphStyle('secao', parent=e['h1'], fontSize=13, leading=16, spaceBefore=0, spaceAfter=0)
    texto = [Paragraph(escape(f'{numero}  {titulo}'), nome), Paragraph(escape(subtitulo), e['nota'])]
    selo = Paragraph('PARCIAL', ParagraphStyle('selo', fontName='Helvetica-Bold', fontSize=8, leading=10,
                                               textColor=ALERTA, alignment=1)) if parcial else ''
    tabela = Table([[texto, selo]], colWidths=[estilo.LARGURA - 60, 60], hAlign='LEFT')
    comandos = [('BACKGROUND', (0, 0), (-1, -1), estilo.AZUL_CLARO), ('LINEBEFORE', (0, 0), (0, -1), 5, estilo.VERDE),
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('LEFTPADDING', (0, 0), (-1, -1), 9),
                ('TOPPADDING', (0, 0), (-1, -1), 6), ('BOTTOMPADDING', (0, 0), (-1, -1), 6)]
    if parcial:
        comandos += [('BOX', (1, 0), (1, 0), .8, ALERTA), ('BACKGROUND', (1, 0), (1, 0), ALERTA_FUNDO),
                     ('TOPPADDING', (1, 0), (1, 0), 3), ('BOTTOMPADDING', (1, 0), (1, 0), 3),
                     ('LEFTPADDING', (1, 0), (1, 0), 2), ('RIGHTPADDING', (1, 0), (1, 0), 2)]
    tabela.setStyle(TableStyle(comandos))
    return [tabela, Spacer(1, 8)]


def _figura(fig, largura=estilo.LARGURA):
    """Converte a figura do matplotlib em imagem do PDF, ajustada à largura útil."""
    import matplotlib.pyplot as plt
    buffer = BytesIO()
    fig.savefig(buffer, format='png', dpi=200, bbox_inches='tight', pad_inches=.04)
    plt.close(fig)
    buffer.seek(0)
    w, h = ImageReader(buffer).getSize()
    buffer.seek(0)
    return Image(buffer, width=largura, height=largura * h / w, hAlign='LEFT')


def _eixos(altura, largura=LARGURA_POL, **extra):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    return plt.subplots(figsize=(largura, altura), **extra)


def _limpar(ax, grade='x'):
    for lado in ('top', 'right'):
        ax.spines[lado].set_visible(False)
    for lado in ('left', 'bottom'):
        ax.spines[lado].set_color('#9fb0be')
    ax.grid(axis=grade, color=GRADE, linewidth=.6, zorder=0)
    ax.tick_params(labelsize=7, colors=EIXO)


def _legenda_dimensoes(ax, dimensoes, cores, extra=None):
    from matplotlib.patches import Patch
    itens = [Patch(color=cores[d], label=d) for d in dimensoes] + (extra or [])
    ax.legend(handles=itens, loc='upper center', bbox_to_anchor=(.5, -.12), ncol=min(len(itens), 4), fontsize=6.5,
              frameon=False)


def _cores_dimensoes(dimensoes):
    return {d: estilo.PALETA[i % len(estilo.PALETA)] for i, d in enumerate(dimensoes)}


def _rotulo(texto, largura=40):
    return textwrap.fill(str(texto), largura)


# ------------------------------------------------------------------ seção 1

def _grafico_colaboradores(dados, rotulos):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch
    incluidos, recebidas, convidados = len(dados['julgadores']), dados['respostas_recebidas'], dados['convidados']
    fora = max(recebidas - incluidos, 0)
    pendentes = max(convidados - max(recebidas, incluidos), 0)
    fatias = [(incluidos, 'Incluídas no cálculo', '#02a344'),
              (fora, 'Recebidas e não incluídas', '#e07b24'), (pendentes, 'Sem resposta', '#c9d5df')]
    fatias = [f for f in fatias if f[0] > 0] or [(1, 'Sem respostas', '#c9d5df')]
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(LARGURA_POL, 2.2), gridspec_kw={'width_ratios': [1, 2.4]})
    ax1.pie([f[0] for f in fatias], colors=[f[2] for f in fatias], startangle=90, counterclock=False,
            wedgeprops={'width': .38, 'edgecolor': 'white'})
    ax1.text(0, .06, str(incluidos), ha='center', va='center', fontsize=16, fontweight='bold', color='#003b5a')
    ax1.text(0, -.2, f'de {convidados}', ha='center', va='center', fontsize=7, color=EIXO)
    ax1.legend(handles=[Patch(color=f[2], label=f'{f[1]} ({f[0]})') for f in fatias], loc='upper center',
               bbox_to_anchor=(.5, .02), fontsize=6.5, frameon=False)
    ax1.set_title('Situação dos convidados', fontsize=8, color='#003b5a', fontweight='bold')
    limite = dados['rc_maximo']
    valores = [j['rc_dimensoes'] for j in dados['julgadores']]
    cores = ['#02a344' if v <= limite else '#e07b24' for v in valores]
    ax2.bar(range(len(valores)), valores, color=cores, width=.7, zorder=3)
    ax2.axhline(limite, color='#a34242', linewidth=.9, linestyle='--', zorder=4)
    ax2.text(len(valores) - .4, limite, f' limite {_num(limite, 2)}', va='bottom', ha='right', fontsize=6.5, color='#a34242')
    ax2.set_xticks(range(len(valores)))
    ax2.set_xticklabels(rotulos, fontsize=6, rotation=90)
    ax2.set_ylabel('RC das dimensões', fontsize=7, color=EIXO)
    ax2.set_title('Razão de consistência (RC) por julgador', fontsize=8, color='#003b5a', fontweight='bold')
    _limpar(ax2, 'y')
    fig.tight_layout(w_pad=2)
    return _figura(fig)


def _lista_colaboradores(e, dados, rotulos):
    colunas = 3
    julgadores = dados['julgadores']
    linhas_por_coluna = -(-len(julgadores) // colunas) or 1
    cabecalho = ['Cód.', 'Colaborador', 'RC'] * colunas
    linhas = [cabecalho]
    for r in range(linhas_por_coluna):
        linha = []
        for c in range(colunas):
            k = c * linhas_por_coluna + r
            linha += [rotulos[k], julgadores[k]['nome'], _num(julgadores[k]['rc_dimensoes'], 3)] if k < len(julgadores) \
                else ['', '', '']
        linhas.append(linha)
    nome = (estilo.LARGURA - colunas * (24 + 32)) / colunas
    return estilo._tabela(e, linhas, [24, nome, 32] * colunas, direita=(2, 5, 8))


def _secao_colaboradores(e, dados, rotulos):
    limite = dados['rc_maximo']
    acima = sum(1 for j in dados['julgadores'] if j['rc_dimensoes'] > limite)
    pendentes = max(dados['convidados'] - dados['respostas_recebidas'], 0)
    return [
        *_secao(e, '1', 'Colaboradores', 'Quem respondeu e entrou no cálculo', dados['parcial']),
        estilo._kpis(e, [(str(dados['convidados']), 'Convidados'), (str(dados['respostas_recebidas']), 'Respostas recebidas'),
                         (str(len(dados['julgadores'])), 'Incluídas no cálculo'), (str(pendentes), 'Sem resposta'),
                         (str(acima), f'RC das dimensões acima de {_num(limite, 2)}')]),
        Spacer(1, 8), _grafico_colaboradores(dados, rotulos), Spacer(1, 6),
        estilo._p(e, 'Julgadores incluídos no cálculo', 'h2'),
        _lista_colaboradores(e, dados, rotulos),
        Spacer(1, 3),
        estilo._p(e, 'RC: razão de consistência da comparação entre as dimensões de cada julgador. Todos os incluídos têm '
                      'a mesma participação na medida de tendência central.', 'nota'),
    ]


# ------------------------------------------------------------------ seção 2

def _saaty(valor):
    """Índice de Saaty como o julgador o vê: 3, 1/3, 1,17."""
    valor = float(valor)
    if valor >= 1:
        return _num(valor, 2).replace(',00', '')
    return '1/' + _num(1 / valor, 2).replace(',00', '')


def _grafico_dimensoes(dados, cores):
    """Pesos das dimensões (barras) ao lado do mapa de calor da matriz pareada agregada."""
    from matplotlib.colors import LogNorm
    dimensoes = dados['dimensoes']
    n = len(dimensoes)
    fig, (ax, mapa) = _eixos(max(2.5, .3 * n + .9), gridspec_kw={'width_ratios': [1.35, 1]}, ncols=2)
    pesos = [float(p) for p in dados['pesos_dimensoes']]
    ax.barh(range(n), pesos, color=[cores[d] for d in dimensoes], height=.62, zorder=3)
    for i, p in enumerate(pesos):
        ax.text(p + max(pesos) * .012, i, _pct(p), va='center', fontsize=7, color=TINTA)
    ax.set_yticks(range(n))
    ax.set_yticklabels([f'D{i + 1} · ' + _rotulo(d, 30) for i, d in enumerate(dimensoes)], fontsize=7)
    ax.invert_yaxis()
    ax.set_xlim(0, max(pesos) * 1.2)
    ax.xaxis.set_major_formatter(lambda v, _: _pct(v, 0))
    ax.set_title('Peso de cada dimensão', fontsize=8, color='#003b5a', fontweight='bold', loc='left')
    _limpar(ax)
    ax.tick_params(axis='y', length=0)
    matriz = [[float(v) if j >= i else float('nan') for j, v in enumerate(linha)] for i, linha in enumerate(dados['matriz_dimensoes'])]
    mapa.imshow(matriz, cmap='RdYlBu', norm=LogNorm(vmin=1 / 9, vmax=9), aspect='equal')
    tamanho = 7 if n <= 6 else 6 if n <= 8 else 5
    for i in range(n):
        for j in range(i, n):
            mapa.text(j, i, _saaty(matriz[i][j]), ha='center', va='center', fontsize=tamanho, color=TINTA)
    mapa.set_xticks(range(n))
    mapa.set_yticks(range(n))
    mapa.set_xticklabels([f'D{i + 1}' for i in range(n)], fontsize=7)
    mapa.set_yticklabels([f'D{i + 1}' for i in range(n)], fontsize=7)
    mapa.xaxis.tick_top()
    mapa.tick_params(length=0, colors=EIXO)
    for lado in mapa.spines.values():
        lado.set_visible(False)
    mapa.set_title('Medida central das notas (linha × coluna)', fontsize=8, color='#003b5a', fontweight='bold',
                   loc='right', pad=16)
    fig.tight_layout(w_pad=2)
    return _figura(fig)


def _grafico_distribuicao_notas(dados):
    """Frequência dos índices de Saaty atribuídos em cada etapa, em percentual das notas."""
    import math as m
    def contar(pares):
        total = [0] * len(ESCALA_SAATY)
        for par in pares:
            for nota in par['notas']:
                total[min(range(len(ESCALA_SAATY)), key=lambda k: abs(m.log(float(nota)) - m.log(ESCALA_SAATY[k])))] += 1
        soma = sum(total) or 1
        return [v / soma for v in total], sum(total)
    dim, n_dim = contar(dados['pares_dimensoes'])
    crit, n_crit = contar([p for g in dados['grupos'] for p in g['pares']])
    fig, ax = _eixos(1.65)
    x = range(len(ESCALA_SAATY))
    ax.bar([k - .2 for k in x], dim, width=.38, color='#1769aa', label=f'Dimensões ({n_dim} notas)', zorder=3)
    ax.bar([k + .2 for k in x], crit, width=.38, color='#217f83', label=f'Critérios ({n_crit} notas)', zorder=3)
    ax.set_xticks(list(x))
    ax.set_xticklabels(['1/9', '1/7', '1/5', '1/3', '1', '3', '5', '7', '9'])
    ax.yaxis.set_major_formatter(lambda v, _: _pct(v, 0))
    ax.set_xlabel('Índice de Saaty (acima de 1: o primeiro elemento do par é preferido; abaixo de 1: o segundo)',
                  fontsize=7, color=EIXO)
    ax.set_title('Distribuição das notas dos julgadores', fontsize=8, color='#003b5a', fontweight='bold', loc='left')
    ax.legend(fontsize=7, frameon=False, loc='upper left')
    _limpar(ax, 'y')
    return _figura(fig)


def _grafico_pesos_locais(dados, cores):
    itens = []
    for grupo in dados['grupos']:
        for nome, peso in zip(grupo['criterios'], grupo['pesos']):
            itens.append((nome, float(peso), grupo['dimensao']))
    fig, ax = _eixos(max(1.5, .165 * len(itens) + .8))
    ax.barh(range(len(itens)), [i[1] for i in itens], color=[cores.get(i[2], '#58657a') for i in itens], height=.66, zorder=3)
    maximo = max([i[1] for i in itens] or [1]) or 1
    for k, (_, peso, _) in enumerate(itens):
        ax.text(peso + maximo * .012, k, _pct(peso, 1), va='center', fontsize=6.5, color=TINTA)
    ax.set_yticks(range(len(itens)))
    ax.set_yticklabels([textwrap.shorten(i[0], 58, placeholder='…') for i in itens], fontsize=6.5)
    ax.invert_yaxis()
    ax.set_xlim(0, maximo * 1.16)
    ax.xaxis.set_major_formatter(lambda v, _: _pct(v, 0))
    ax.set_title('Peso local dos critérios dentro de cada dimensão (segunda etapa)', fontsize=8, color='#003b5a',
                 fontweight='bold', loc='left')
    _limpar(ax)
    ax.tick_params(axis='y', length=0)
    _legenda_dimensoes(ax, [g['dimensao'] for g in dados['grupos']], cores)
    return _figura(fig)


def _secao_notas_e_pesos(e, dados, cores):
    return [
        *_secao(e, '2', 'Notas e pesos de critérios e dimensões',
                'Índices de Saaty atribuídos pelos julgadores e pesos locais obtidos pelo método AHP', dados['parcial']),
        _grafico_dimensoes(dados, cores), Spacer(1, 6),
        _grafico_distribuicao_notas(dados), Spacer(1, 6),
        _grafico_pesos_locais(dados, cores),
    ]


# ------------------------------------------------------------------ seção 3

def _parametros(e, pares):
    """Quadro compacto de rótulo/valor em duas colunas de pares."""
    linhas = []
    for k in range(0, len(pares), 2):
        par = pares[k:k + 2] + [('', '')] * (2 - len(pares[k:k + 2]))
        linhas.append([estilo._p(e, par[0][0], 'celN'), estilo._p(e, par[0][1], 'cel'),
                       estilo._p(e, par[1][0], 'celN'), estilo._p(e, par[1][1], 'cel')])
    tabela = Table(linhas, colWidths=[92, estilo.LARGURA / 2 - 92, 92, estilo.LARGURA / 2 - 92], hAlign='LEFT')
    tabela.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'), ('BACKGROUND', (0, 0), (0, -1), estilo.AZUL_CLARO),
        ('BACKGROUND', (2, 0), (2, -1), estilo.AZUL_CLARO), ('BACKGROUND', (1, 0), (1, -1), estilo.FUNDO),
        ('BACKGROUND', (3, 0), (3, -1), estilo.FUNDO), ('GRID', (0, 0), (-1, -1), .4, estilo.LINHA),
        ('LEFTPADDING', (0, 0), (-1, -1), 5), ('RIGHTPADDING', (0, 0), (-1, -1), 5),
        ('TOPPADDING', (0, 0), (-1, -1), 3), ('BOTTOMPADDING', (0, 0), (-1, -1), 3)]))
    return tabela


def _secao_parametros(e, dados):
    return [
        *_secao(e, '3', 'Parâmetros de cálculo', 'Condições em que os pesos foram calculados', dados['parcial']),
        _parametros(e, [
            ('Análise', f'{dados["analise_nome"]} ({dados["analise_codigo"]})'),
            ('Julgamento', dados['ambiente_nome'] + (f' ({dados["ambiente_codigo"]})' if dados['ambiente_codigo'] else '')),
            ('Tipo de cálculo', 'PARCIAL (sem homologação)' if dados['parcial'] else 'Completo, com as respostas validadas'),
            ('Julgadores incluídos', f'{len(dados["julgadores"])} de {dados["convidados"]} convidados '
                                     f'({dados["respostas_recebidas"]} respostas recebidas)'),
            ('Tendência central', MEDIDAS.get(dados['medida'], dados['medida'])),
            ('RC máximo', _num(dados['rc_maximo'], 2)),
            ('Base dos pesos', BASES.get(dados['base_pesos'], dados['base_pesos'])),
            ('Calculado em', estilo.hora(dados['calculado_em'])),
        ]),
        Spacer(1, 10),
    ]


# ------------------------------------------------------------------ seção 4

def _grafico_global(dados, cores):
    linhas = dados['criterios']
    fig, ax = _eixos(max(2, .32 * len(linhas) + 1))
    finais = [float(r['final']) for r in linhas]
    ax.barh(range(len(linhas)), finais, color=[cores.get(r['dimensao'], '#58657a') for r in linhas], height=.66, zorder=3)
    com_faixa = [k for k, r in enumerate(linhas) if r['minimo'] is not None and r['maximo'] is not None]
    if com_faixa:
        ax.errorbar([finais[k] for k in com_faixa], com_faixa,
                    xerr=[[max(finais[k] - float(linhas[k]['minimo']), 0) for k in com_faixa],
                          [max(float(linhas[k]['maximo']) - finais[k], 0) for k in com_faixa]],
                    fmt='none', ecolor='#4a5d6e', elinewidth=.7, capsize=1.8, capthick=.7, zorder=4, alpha=.8)
    maximo = max(max(finais, default=0), max([float(linhas[k]['maximo']) for k in com_faixa], default=0)) or 1
    for k, valor in enumerate(finais):
        topo = float(linhas[k]['maximo']) if k in com_faixa else valor
        ax.text(max(topo, valor) + maximo * .012, k, _pct(valor), va='center', fontsize=6.8, color=TINTA, fontweight='bold')
    ax.set_yticks(range(len(linhas)))
    ax.set_yticklabels([f'{r["posicao"]}. {r["codigo"]} · ' + textwrap.shorten(r['criterio'], 44, placeholder='…')
                        for r in linhas], fontsize=6.8)
    ax.invert_yaxis()
    ax.set_xlim(0, maximo * 1.14)
    ax.xaxis.set_major_formatter(lambda v, _: _pct(v, 0))
    ax.set_title('Ranking dos pesos globais dos critérios', fontsize=8, color='#003b5a', fontweight='bold', loc='left')
    _limpar(ax)
    ax.tick_params(axis='y', length=0)
    from matplotlib.lines import Line2D
    extra = [Line2D([], [], color='#4a5d6e', linewidth=.8, marker='|', markersize=6,
                    label='faixa mín–máx entre julgadores')] if com_faixa else []
    _legenda_dimensoes(ax, dados['dimensoes'], cores, extra)
    return _figura(fig)


def _tabela_ranking(e, dados):
    linhas = [['Rank', 'Cód.', 'Critério', 'Dimensão', 'Peso da dimensão', 'Peso do critério', 'Peso global']] + [
        [r['posicao'], r['codigo'], r['criterio'], r['dimensao'], _pct(r['peso_dimensao']), _pct(r['bruto']),
         _pct(r['final'])] for r in dados['criterios']]
    linhas.append(['\u00a0', '\u00a0', 'Soma dos pesos globais', '\u00a0', '\u00a0', '\u00a0', _pct(sum(float(r['final']) for r in dados['criterios']))])
    larguras = [24, 30, 0, 80, 66, 60, 52]
    larguras[2] = estilo.LARGURA - sum(larguras)
    tabela = estilo._tabela(e, linhas, larguras, direita=(4, 5, 6))
    tabela.setStyle(TableStyle([('LINEABOVE', (0, -1), (-1, -1), .8, estilo.VERDE),
                                ('BACKGROUND', (0, -1), (-1, -1), estilo.AZUL_CLARO)]))
    return tabela


def _tabela_consistencia(e, dados):
    limite = dados['rc_maximo']
    lambdas = [dados['resultado_dimensoes'].get('lambdaMax')] + [
        g['resultado'].get('lambdaMax') for g in dados['grupos'] if len(g['criterios']) > 1]
    linhas = [['Matriz', 'λ máx.', 'RC', 'Situação']]
    for m, lamb in zip(dados['consistencia'], lambdas):
        linhas.append([m['rotulo'], _num(lamb), _num(m['rc']), 'Consistente' if float(m['rc']) <= limite else 'Acima do limite'])
    return estilo._tabela(e, linhas, [estilo.LARGURA * .5, 60, 60, estilo.LARGURA * .5 - 120], direita=(1, 2))


def _secao_resultados(e, dados, cores):
    return [
        *_secao(e, '4', 'Resultados', 'Pesos globais dos critérios, ordenados do maior para o menor', dados['parcial']),
        _grafico_global(dados, cores), Spacer(1, 8),
        PageBreak(), estilo._p(e, 'Ranking dos pesos globais', 'h2'),
        _tabela_ranking(e, dados), Spacer(1, 3),
        estilo._p(e, 'Peso global = peso do critério × peso da dimensão. A soma dos pesos globais é 100%.', 'nota'),
        KeepTogether([estilo._p(e, 'Consistência das matrizes agregadas', 'h2'), _tabela_consistencia(e, dados),
                      Spacer(1, 3),
                      estilo._p(e, 'RC acima do limite indica comparações que merecem revisão; λ máx. é o maior autovalor '
                                    'da matriz pareada agregada.', 'nota')]),
    ]


def documento(dados):
    e = estilo._estilos()
    parcial = dados['parcial']
    rotulos = [f'J{k + 1}' for k in range(len(dados['julgadores']))]
    cores = _cores_dimensoes(dados['dimensoes'])
    titulo = 'Relatório PARCIAL dos pesos globais dos critérios' if parcial else 'Relatório dos pesos globais dos critérios'
    historia = [_hero(e), Spacer(1, 10), estilo._p(e, titulo, 'h1'),
                estilo._p(e, f'{dados["ambiente_nome"]} — análise {dados["analise_nome"]} ({dados["analise_codigo"]})', 'h2')]
    if parcial:
        historia += [_faixa(e, f'CÁLCULO PARCIAL: {dados["respostas_recebidas"]} de {dados["convidados"]} convidados '
                               f'responderam até {estilo.hora(dados["calculado_em"])}. Os resultados consideram somente as '
                               'respostas recebidas até o momento, podem mudar com novas respostas e não podem ser homologados.'),
                     Spacer(1, 8)]
    historia += _secao_colaboradores(e, dados, rotulos)
    historia += [PageBreak(), *_secao_notas_e_pesos(e, dados, cores)]
    historia += [PageBreak(), *_secao_parametros(e, dados), *_secao_resultados(e, dados, cores)]
    buffer = BytesIO()
    estilo._construir(buffer, 'Pesos globais parciais' if parcial else 'Pesos globais dos critérios', historia)
    return buffer.getvalue()
