"""CSV de uma análise AHP colaborativa em tabela única, pronta para filtros e tabelas dinâmicas.

Cada linha é um julgador do julgamento, tenha ou não enviado a resposta: os incluídos no cálculo,
as demais respostas e os participantes sem resposta, com a situação e as etapas de cada um. Cada
par comparado (de dimensões ou de critérios em cada dimensão) ocupa uma coluna com o índice dado
pelo julgador, seguida das colunas de RC e dos pesos de cada matriz. Fora do cálculo, os índices
só aparecem quando a etapa está concluída. As linhas finais, marcadas como agregação, trazem as
estatísticas de cada par, o valor aplicado, o RC e os pesos das matrizes agregadas. Usa a mesma
fotografia de respostas do relatório em PDF. Separador ponto e vírgula, decimal com vírgula e
UTF-8 com BOM.
"""
from __future__ import annotations

import csv
import io
import math
from typing import Any

from api.services import julgadores_exogenos
from api.services.relatorio_pesos_globais_pdf import MEDIDAS

SITUACOES = {"enviada": "Enviada", "em_preenchimento": "Em preenchimento"}
MEDIDAS_PAREADAS = {"aij_media_aritmetica": "aritmetica", "aij_media_geometrica": "geometrica",
                    "aij_mediana": "mediana", "aij_moda": "moda"}
COLUNAS_FIXAS = [
    "Código do relatório", "Julgamento", "Análise", "Tipo de cálculo", "Medida de tendência central",
    "Tipo de linha", "Código do julgador", "Nome", "E-mail", "Instituição", "Tipo de julgador",
    "Julgamento de origem", "Situação da resposta", "Etapa das dimensões", "Etapa dos critérios",
    "Incluído no cálculo",
]
ESTATISTICAS = ("Média aritmética", "Média geométrica", "Mediana", "Moda", "Mínimo", "Máximo")
VALOR_APLICADO = "Valor aplicado"
_ETAPA = {"dimensoes": 0, "criterios": 1}


def _servico():
    from api.services import comparacao_colaborativa_service
    return comparacao_colaborativa_service


def _num(valor, casas: int = 4) -> str:
    if valor is None:
        return ""
    valor = float(valor)
    return f"{valor:.{casas}f}".replace(".", ",") if math.isfinite(valor) else ""


def _pct(valor) -> str:
    return "" if valor is None else _num(float(valor) * 100)


def _seguro(valor) -> str:
    texto = "" if valor is None else str(valor)
    return "'" + texto if texto[:1] in ("=", "+", "-", "@") else texto


def _exogeno(resposta) -> dict | None:
    return ((resposta or {}).get("estatisticas") or {}).get("exogeno")


def _situacao(resposta) -> str:
    if resposta is None:
        return "Não iniciada"
    status = resposta.get("status", "enviada")
    return SITUACOES.get(status, status)


def _estatistica(nome: str, notas: list[float]) -> float:
    s = _servico()
    return {
        "Média aritmética": lambda: math.fsum(notas) / len(notas),
        "Média geométrica": lambda: math.exp(math.fsum(math.log(v) for v in notas) / len(notas)),
        "Mediana": lambda: s._mediana(notas), "Moda": lambda: s._moda_para_matriz(notas),
        "Mínimo": lambda: min(notas), "Máximo": lambda: max(notas),
    }[nome]()


def _participantes(ambiente: dict, inscricoes: list[dict]) -> list[dict]:
    origem = inscricoes if ambiente.get("modo_participacao") == "publico" else (ambiente.get("convites") or [])
    return [{"nome_completo": p.get("nome") or p.get("nome_completo") or "", "email": p.get("email") or "",
             "instituicao": p.get("instituicao") or ""} for p in origem]


def _julgador(codigo, resposta, base, incluido, etapas) -> dict[str, str]:
    exogeno = _exogeno(resposta)
    etapa_dimensoes, etapa_criterios = etapas(resposta)
    return {"Tipo de linha": "Julgador", "Código do julgador": codigo,
            "Nome": base.get("nome_completo") or base.get("nome") or "",
            "E-mail": base.get("email") or "", "Instituição": base.get("instituicao") or "",
            "Tipo de julgador": "Exógeno" if exogeno else "Intrínseco",
            "Julgamento de origem": (exogeno or {}).get("origem_nome") or "",
            "Situação da resposta": _situacao(resposta), "Etapa das dimensões": etapa_dimensoes,
            "Etapa dos critérios": etapa_criterios, "Incluído no cálculo": "Sim" if incluido else "Não"}


def _julgadores(incluidos, respostas_atuais, participantes, etapas) -> list[tuple[dict, dict | None, bool]]:
    """Incluídos no cálculo, depois as demais respostas do julgamento e os participantes sem resposta."""
    linhas = [(_julgador(codigo, r, r, True, etapas), r, True) for codigo, r in incluidos]
    ids = {str(r.get("id")) for _, r in incluidos}
    emails = {str(r.get("email") or "").strip().lower() for _, r in incluidos if not _exogeno(r)}
    for resposta in respostas_atuais:
        if str(resposta.get("id")) in ids:
            continue
        ids.add(str(resposta.get("id")))
        if not _exogeno(resposta):
            emails.add(str(resposta.get("email") or "").strip().lower())
        linhas.append((_julgador("", resposta, resposta, False, etapas), resposta, False))
    for participante in participantes:
        email = participante["email"].strip().lower()
        if email and email not in emails:
            emails.add(email)
            linhas.append((_julgador("", None, participante, False, etapas), None, False))
    return linhas


def _bloco(etapa, titulo, rotulo_peso, elementos, indices, fonte, central, pesos, rc) -> dict[str, Any]:
    pares = [(a, b) for a in range(len(elementos)) for b in range(a + 1, len(elementos))]
    return {
        "etapa": etapa, "indices": indices, "fonte": fonte, "pares": pares, "central": central,
        "pesos": pesos, "rc": rc,
        "colunas_pares": [f"{titulo} · Par {n}: {elementos[a]} × {elementos[b]}" for n, (a, b) in enumerate(pares, 1)],
        "coluna_rc": f"RC: {titulo}" if len(elementos) > 1 else None,
        "colunas_pesos": [f"{rotulo_peso}: {elemento} (%)" for elemento in elementos],
    }


def _matriz(resposta: dict, fonte: str):
    if fonte == "dimensoes":
        return (((resposta.get("estatisticas") or {}).get("julgamento_dimensoes") or {}).get("matriz"))
    return resposta.get("matriz_comparacao")


def _calculo_do_julgador(bloco: dict, resposta: dict) -> tuple[list[float], float | None, list[float]] | None:
    s = _servico()
    try:
        matriz = _matriz(resposta, bloco["fonte"])
        sub = matriz if bloco["indices"] is None else s._submatriz(matriz, bloco["indices"])
        valores = [float(sub[a][b]) for a, b in bloco["pares"]]
        if not all(math.isfinite(v) and v > 0 for v in valores):
            return None
        if len(bloco["colunas_pesos"]) == 1:
            return valores, None, [1.0]
        resultado = s._pesos_da_matriz(sub)
        return valores, float(resultado["CR"]), [float(p) for p in resultado["weights"]]
    except (TypeError, ValueError, IndexError, KeyError, ZeroDivisionError):
        return None


def _tabela(identificacao: dict[str, str], blocos: list[dict], julgadores, etapas_do_calculo) -> bytes:
    colunas = [*COLUNAS_FIXAS, *(c for b in blocos for c in b["colunas_pares"]),
               *(b["coluna_rc"] for b in blocos if b["coluna_rc"]), *(c for b in blocos for c in b["colunas_pesos"])]
    notas: dict[str, list[float]] = {coluna: [] for b in blocos for coluna in b["colunas_pares"]}
    linhas = []
    for julgador, resposta, incluido in julgadores:
        linha = dict(julgador)
        for bloco in blocos:
            participa = (bloco["etapa"] in etapas_do_calculo(resposta) if incluido else
                         resposta is not None and julgador[("Etapa das dimensões", "Etapa dos critérios")[_ETAPA[bloco["etapa"]]]] == "Concluída")
            calculo = _calculo_do_julgador(bloco, resposta) if participa else None
            if not calculo:
                continue
            valores, rc, pesos = calculo
            for coluna, valor in zip(bloco["colunas_pares"], valores, strict=True):
                linha[coluna] = _num(valor)
                if incluido:
                    notas[coluna].append(valor)
            if bloco["coluna_rc"]:
                linha[bloco["coluna_rc"]] = _num(rc)
            linha.update(zip(bloco["colunas_pesos"], map(_pct, pesos)))
        linhas.append(linha)
    for estatistica in ESTATISTICAS:
        linhas.append({"Tipo de linha": "Agregação", "Nome": estatistica,
                       **{c: _num(_estatistica(estatistica, v)) for c, v in notas.items() if v}})
    aplicado = {"Tipo de linha": "Agregação", "Nome": VALOR_APLICADO}
    for bloco in blocos:
        for coluna, (a, b) in zip(bloco["colunas_pares"], bloco["pares"], strict=True):
            aplicado[coluna] = _num(bloco["central"][a][b]) if bloco["central"] else ""
        if bloco["coluna_rc"]:
            aplicado[bloco["coluna_rc"]] = _num(bloco["rc"])
        if bloco["pesos"]:
            aplicado.update(zip(bloco["colunas_pesos"], map(_pct, bloco["pesos"])))
    linhas.append(aplicado)

    saida = io.StringIO()
    escritor = csv.writer(saida, delimiter=";", lineterminator="\r\n")
    escritor.writerow(colunas)
    for linha in linhas:
        linha = {**identificacao, **linha}
        escritor.writerow([_seguro(linha.get(coluna, "")) for coluna in colunas])
    return ("\ufeff" + saida.getvalue()).encode("utf-8")


def _etapas_duas(resposta) -> tuple[str, str]:
    if resposta is None:
        return "Não iniciada", "Não iniciada"
    if _exogeno(resposta):
        escopos = julgadores_exogenos.escopos(resposta)
        return tuple("Concluída" if escopo in escopos else "Não participa" for escopo in ("dimensoes", "criterios"))
    enviada = resposta.get("status", "enviada") == "enviada"
    dimensoes = ((resposta.get("estatisticas") or {}).get("julgamento_dimensoes") or {}).get("resultado")
    return ("Concluída" if enviada or dimensoes else "Em andamento",
            "Concluída" if enviada else "Em andamento" if dimensoes else "Não iniciada")


def csv_pesos_globais(dados: dict, *, respostas_atuais: list[dict], inscricoes: list[dict], codigo: str) -> bytes:
    """Ranking coletivo em duas etapas: pares de dimensões e pares de critérios em cada dimensão."""
    medida = dados["medida"]
    identificacao = {
        "Código do relatório": codigo,
        "Julgamento": dados["ambiente_nome"] + (f' ({dados["ambiente_codigo"]})' if dados["ambiente_codigo"] else ""),
        "Análise": f'{dados["analise_nome"]} ({dados["analise_codigo"]})',
        "Tipo de cálculo": "Parcial" if dados["parcial"] else "Final",
        "Medida de tendência central": MEDIDAS.get(medida, medida),
    }
    blocos = [_bloco("dimensoes", "Dimensões", "Peso da dimensão", dados["dimensoes"], None, "dimensoes",
                     dados["matriz_dimensoes"], dados["pesos_dimensoes"], float(dados["resultado_dimensoes"]["CR"]))]
    for grupo in dados["grupos"]:
        blocos.append(_bloco("criterios", f'Critérios de {grupo["dimensao"]}', "Peso local do critério",
                             grupo["criterios"], grupo["indices"], "criterios", grupo["matriz"], grupo["pesos"],
                             float(grupo["resultado"]["CR"]) if len(grupo["criterios"]) > 1 else None))
    incluidos = [(j["codigo"], j["resposta"]) for j in dados["julgadores"]]
    julgadores = _julgadores(incluidos, respostas_atuais, _participantes(dados["ambiente"], inscricoes), _etapas_duas)
    return _tabela(identificacao, blocos, julgadores, julgadores_exogenos.escopos)


def csv_pareado(analise: dict, ambiente: dict, respostas: list[dict], *, respostas_atuais: list[dict],
                inscricoes: list[dict], codigo: str) -> bytes:
    """Análise de matriz única: só critérios, só dimensões ou um recorte por dimensão."""
    s = _servico()
    estatisticas = analise.get("estatisticas_analise") or {}
    criterios = estatisticas.get("criterios_atribuidos") or ambiente.get("criterios") or []
    nomes = s._criterio_nomes(criterios)
    escopo = "dimensoes" if ambiente.get("modo_comparacao") == "dimensoes" else "criterios"
    medida = MEDIDAS_PAREADAS.get(analise["metodo_agregacao"], analise["metodo_agregacao"])
    identificacao = {
        "Código do relatório": codigo,
        "Julgamento": (ambiente.get("nome") or "") + (f' ({ambiente["codigo"]})' if ambiente.get("codigo") else ""),
        "Análise": f'{analise["nome"]} ({analise["codigo"]})',
        "Tipo de cálculo": "Parcial" if estatisticas.get("parcial") else "Final",
        "Medida de tendência central": MEDIDAS.get(medida, medida),
    }

    def etapas(resposta):
        if resposta is None:
            situacao = "Não iniciada"
        elif _exogeno(resposta):
            situacao = "Concluída" if escopo in julgadores_exogenos.escopos(resposta) else "Não participa"
        else:
            situacao = "Concluída" if resposta.get("status", "enviada") == "enviada" else "Em andamento"
        return (situacao, "Não se aplica") if escopo == "dimensoes" else ("Não se aplica", situacao)

    titulo = "Dimensões" if escopo == "dimensoes" else "Critérios"
    rotulo_peso = "Peso da dimensão" if escopo == "dimensoes" else "Peso do critério"
    pesos = [float(p) for p in analise.get("pesos_consolidados") or []]
    blocos = [_bloco(escopo, titulo, rotulo_peso, nomes, None, "matriz", analise.get("matriz_consolidada") or [],
                     pesos, analise.get("razao_consistencia"))]
    incluidos = [((_exogeno(r) or {}).get("codigo") or f"J{i + 1}", r) for i, r in enumerate(respostas)]
    julgadores = _julgadores(incluidos, respostas_atuais, _participantes(ambiente, inscricoes), etapas)
    return _tabela(identificacao, blocos, julgadores, lambda _: {escopo})
