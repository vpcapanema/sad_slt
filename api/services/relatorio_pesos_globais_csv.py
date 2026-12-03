"""CSV de uma análise AHP colaborativa em tabela única, pronta para filtros e tabelas dinâmicas.

Cada linha é a nota de um julgador em um par (de dimensões ou de critérios), acompanhada dos
dados do julgador, da agregação do par e da consistência das matrizes. Participantes que não
entraram no cálculo ocupam uma linha cada, com as colunas do par vazias. Usa a mesma fotografia
de respostas do relatório em PDF. Separador ponto e vírgula, decimal com vírgula e UTF-8 com BOM.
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
COLUNAS = [
    "Código do relatório", "Julgamento", "Análise", "Tipo de cálculo", "Medida de tendência central",
    "Código do julgador", "Nome", "E-mail", "Instituição", "Tipo de julgador", "Julgamento de origem",
    "Situação da resposta", "Etapa das dimensões", "Etapa dos critérios", "Incluído no cálculo",
    "Etapa do par", "Dimensão", "Par", "Elemento 1", "Elemento 2", "Índice do julgador",
    "RC individual da matriz", "Média aritmética", "Média geométrica", "Mediana", "Moda", "Mínimo", "Máximo",
    "Valor aplicado", "RC da matriz agregada", "Situação da matriz agregada",
    "Peso agregado do elemento 1 (%)", "Peso agregado do elemento 2 (%)",
]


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


def _agregacao(notas: list[float], aplicado) -> dict[str, str]:
    s = _servico()
    geometrica = math.exp(math.fsum(math.log(v) for v in notas) / len(notas))
    return {"Média aritmética": _num(math.fsum(notas) / len(notas)), "Média geométrica": _num(geometrica),
            "Mediana": _num(s._mediana(notas)), "Moda": _num(s._moda_para_matriz(notas)),
            "Mínimo": _num(min(notas)), "Máximo": _num(max(notas)), "Valor aplicado": _num(aplicado)}


def _situacao_matriz(rc, limite) -> str:
    return "" if rc is None else "Consistente" if float(rc) <= limite else "Acima do limite"


def _participantes(ambiente: dict, inscricoes: list[dict]) -> list[dict]:
    origem = inscricoes if ambiente.get("modo_participacao") == "publico" else (ambiente.get("convites") or [])
    return [{"nome_completo": p.get("nome") or p.get("nome_completo") or "", "email": p.get("email") or "",
             "instituicao": p.get("instituicao") or ""} for p in origem]


def _julgador(codigo, resposta, base, incluido, etapas) -> dict[str, str]:
    exogeno = _exogeno(resposta)
    etapa_dimensoes, etapa_criterios = etapas(resposta)
    return {"Código do julgador": codigo, "Nome": base.get("nome_completo") or base.get("nome") or "",
            "E-mail": base.get("email") or "", "Instituição": base.get("instituicao") or "",
            "Tipo de julgador": "Exógeno" if exogeno else "Intrínseco",
            "Julgamento de origem": (exogeno or {}).get("origem_nome") or "",
            "Situação da resposta": _situacao(resposta), "Etapa das dimensões": etapa_dimensoes,
            "Etapa dos critérios": etapa_criterios, "Incluído no cálculo": "Sim" if incluido else "Não"}


def _nao_incluidos(incluidos, respostas_atuais, participantes, etapas) -> list[dict[str, str]]:
    """Demais respostas do julgamento e, depois, participantes sem resposta."""
    ids = {str(r.get("id")) for _, r in incluidos}
    emails = {str(r.get("email") or "").strip().lower() for _, r in incluidos if not _exogeno(r)}
    linhas = []
    for resposta in respostas_atuais:
        if str(resposta.get("id")) in ids:
            continue
        ids.add(str(resposta.get("id")))
        if not _exogeno(resposta):
            emails.add(str(resposta.get("email") or "").strip().lower())
        linhas.append(_julgador("", resposta, resposta, False, etapas))
    for participante in participantes:
        email = participante["email"].strip().lower()
        if email and email not in emails:
            emails.add(email)
            linhas.append(_julgador("", None, participante, False, etapas))
    return linhas


def _tabela(identificacao: dict[str, str], linhas_pares: list[tuple[dict, dict]], outros: list[dict]) -> bytes:
    saida = io.StringIO()
    escritor = csv.writer(saida, delimiter=";", lineterminator="\r\n")
    escritor.writerow(COLUNAS)
    for julgador, par in [*linhas_pares, *((j, {}) for j in outros)]:
        linha = {**identificacao, **julgador, **par}
        escritor.writerow([_seguro(linha.get(coluna, "")) for coluna in COLUNAS])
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
    s = _servico()
    medida, limite = dados["medida"], dados["rc_maximo"]
    identificacao = {
        "Código do relatório": codigo,
        "Julgamento": dados["ambiente_nome"] + (f' ({dados["ambiente_codigo"]})' if dados["ambiente_codigo"] else ""),
        "Análise": f'{dados["analise_nome"]} ({dados["analise_codigo"]})',
        "Tipo de cálculo": "Parcial" if dados["parcial"] else "Final",
        "Medida de tendência central": MEDIDAS.get(medida, medida),
    }
    incluidos = [(j["codigo"], j["resposta"]) for j in dados["julgadores"]]
    julgadores = {id(r): _julgador(c, r, r, True, _etapas_duas) for c, r in incluidos}
    por_dimensoes = [r for _, r in incluidos if "dimensoes" in julgadores_exogenos.escopos(r)]
    por_criterios = [r for _, r in incluidos if "criterios" in julgadores_exogenos.escopos(r)]
    linhas: list[tuple[dict, dict]] = []

    rc_agregado = float(dados["resultado_dimensoes"]["CR"])
    pesos = dict(zip(dados["dimensoes"], dados["pesos_dimensoes"], strict=True))
    rc_individual = {id(r): float(s._pesos_da_matriz(r["estatisticas"]["julgamento_dimensoes"]["matriz"])["CR"])
                     for r in por_dimensoes}
    for numero, par in enumerate(dados["pares_dimensoes"], 1):
        agregacao = _agregacao([float(v) for v in par["notas"]], par["central"])
        for resposta, nota in zip(por_dimensoes, par["notas"], strict=True):
            linhas.append((julgadores[id(resposta)], {
                "Etapa do par": "Dimensões", "Par": f"Par {numero}", "Elemento 1": par["primeiro"],
                "Elemento 2": par["segundo"], "Índice do julgador": _num(nota),
                "RC individual da matriz": _num(rc_individual[id(resposta)]), **agregacao,
                "RC da matriz agregada": _num(rc_agregado), "Situação da matriz agregada": _situacao_matriz(rc_agregado, limite),
                "Peso agregado do elemento 1 (%)": _pct(pesos[par["primeiro"]]),
                "Peso agregado do elemento 2 (%)": _pct(pesos[par["segundo"]])}))

    for grupo in dados["grupos"]:
        if len(grupo["criterios"]) == 1:
            continue
        rc_agregado = float(grupo["resultado"]["CR"])
        pesos = dict(zip(grupo["criterios"], grupo["pesos"], strict=True))
        rc_individual = {id(r): float(s._pesos_da_matriz(s._submatriz(r["matriz_comparacao"], grupo["indices"]))["CR"])
                         for r in por_criterios}
        for numero, par in enumerate(grupo["pares"], 1):
            agregacao = _agregacao([float(v) for v in par["notas"]], par["central"])
            for resposta, nota in zip(por_criterios, par["notas"], strict=True):
                linhas.append((julgadores[id(resposta)], {
                    "Etapa do par": "Critérios", "Dimensão": grupo["dimensao"], "Par": f"Par {numero}",
                    "Elemento 1": par["primeiro"], "Elemento 2": par["segundo"], "Índice do julgador": _num(nota),
                    "RC individual da matriz": _num(rc_individual[id(resposta)]), **agregacao,
                    "RC da matriz agregada": _num(rc_agregado),
                    "Situação da matriz agregada": _situacao_matriz(rc_agregado, limite),
                    "Peso agregado do elemento 1 (%)": _pct(pesos[par["primeiro"]]),
                    "Peso agregado do elemento 2 (%)": _pct(pesos[par["segundo"]])}))
    outros = _nao_incluidos(incluidos, respostas_atuais, _participantes(dados["ambiente"], inscricoes), _etapas_duas)
    return _tabela(identificacao, linhas, outros)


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

    incluidos = [((_exogeno(r) or {}).get("codigo") or f"J{i + 1}", r) for i, r in enumerate(respostas)]
    julgadores = [_julgador(c, r, r, True, etapas) for c, r in incluidos]
    rc_individual = [float(s._pesos_da_matriz(r["matriz_comparacao"])["CR"]) for r in respostas]
    agregada = analise.get("matriz_consolidada") or []
    pesos = [float(p) for p in analise.get("pesos_consolidados") or []]
    rc_agregado = analise.get("razao_consistencia")
    situacao = "Consistente" if analise.get("consistente") else "Acima do limite"
    linhas: list[tuple[dict, dict]] = []
    numero = 0
    for i in range(len(nomes)):
        for j in range(i + 1, len(nomes)):
            numero += 1
            notas = [float(r["matriz_comparacao"][i][j]) for r in respostas]
            agregacao = _agregacao(notas, agregada[i][j] if agregada else None)
            dimensao = s._dimensao(criterios[i]) if escopo == "criterios" else ""
            mesma = dimensao if dimensao and dimensao == s._dimensao(criterios[j]) else ""
            for julgador, nota, rc in zip(julgadores, notas, rc_individual, strict=True):
                linhas.append((julgador, {
                    "Etapa do par": "Dimensões" if escopo == "dimensoes" else "Critérios", "Dimensão": mesma,
                    "Par": f"Par {numero}", "Elemento 1": nomes[i], "Elemento 2": nomes[j],
                    "Índice do julgador": _num(nota), "RC individual da matriz": _num(rc), **agregacao,
                    "RC da matriz agregada": _num(rc_agregado), "Situação da matriz agregada": situacao,
                    "Peso agregado do elemento 1 (%)": _pct(pesos[i] if pesos else None),
                    "Peso agregado do elemento 2 (%)": _pct(pesos[j] if pesos else None)}))
    outros = _nao_incluidos(incluidos, respostas_atuais, _participantes(ambiente, inscricoes), etapas)
    return _tabela(identificacao, linhas, outros)
