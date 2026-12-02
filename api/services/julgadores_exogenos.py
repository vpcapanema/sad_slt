"""Inclusão auditável de observações de julgamentos com conjuntos equivalentes."""
from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
from typing import Any

from api.db.connection import atomic_connection
from api.exceptions import DemandaValidationError
from api.repositories import comparacao_colaborativa_repository as repo
from api.services import ahp_engine, associacao_dimensoes_ahp


def _erro(texto):
    return DemandaValidationError(texto, field="julgadores_exogenos")


def _ordem(origem, destino):
    correspondencias = associacao_dimensoes_ahp._correspondencias(origem, destino)
    if len(origem) != len(destino) or not destino or any(p["problema"] for p in correspondencias):
        return None
    return [p["indice"] for p in correspondencias]


def _matriz(matriz, ordem, *, criterios=None):
    from api.services.comparacao_colaborativa_service import _validar_matriz_pareada

    if criterios is None:
        _validar_matriz_pareada(matriz, len(ordem))
    elif len(matriz) != len(ordem) or any(len(linha) != len(ordem) for linha in matriz):
        raise _erro("A resposta de origem não possui uma matriz completa.")
    return [[matriz[i][j] for j in ordem] for i in ordem]


def escopos(resposta):
    exogeno = (resposta.get("estatisticas") or {}).get("exogeno")
    return exogeno["escopos"] if exogeno else ["dimensoes", "criterios"]


def _comparacao_visual(atuais, externos, compativel):
    pares = associacao_dimensoes_ahp._correspondencias(externos, atuais)
    usados = {p["indice"] for p in pares if p["indice"] is not None}
    linhas = [{"atual": p["destino"], "exogeno": p["origem"]} for p in pares]
    linhas.extend({"atual": None, "exogeno": nome}
                  for i, nome in enumerate(externos) if i not in usados)
    return {
        "linhas": linhas,
        "conclusao": (
            "Correspondência de 100%. Este escopo admite índices exógenos."
            if compativel else
            "Incompatível para inclusão neste escopo. Confira nomes, dimensões dos critérios "
            "e modalidades de comparação; conjuntos parciais ou ambíguos não são aceitos."
        ),
    }


def _grupos_origem(origem):
    from api.services import comparacao_colaborativa_service as service

    nomes = service._criterio_nomes(origem["criterios"])
    conjuntos = ([list(service._grupos_comparacao(origem["criterios"])), nomes]
                 if origem.get("modo_comparacao") == "duas_etapas" else [nomes])
    return [{"id": f"etapa{i}", "nome": f"Grupo de comparação — etapa {i}", "itens": itens}
            for i, itens in enumerate(conjuntos, 1)]


def grupos_disponiveis(ambiente_id: str, origem_id: str) -> dict:
    from api.services import comparacao_colaborativa_service as service

    ambiente, origem = repo.get_ambiente_by_id(ambiente_id), repo.get_ambiente_by_id(origem_id)
    if not ambiente or not origem or ambiente_id == origem_id:
        raise _erro("Selecione outro julgamento existente.")
    service._exigir_criterios_julgamento(ambiente)
    service._exigir_criterios_julgamento(origem)
    modo = ambiente.get("modo_comparacao", "todos")
    return {"grupos": _grupos_origem(origem), "origem_nome": origem.get("nome") or origem_id,
            "escopos": ["dimensoes", "criterios"] if modo == "duas_etapas"
            else ["dimensoes" if modo == "dimensoes" else "criterios"]}


def previa(ambiente_id: str, origem_id: str, associacao: dict[str, str] | None = None) -> dict:
    from api.services import comparacao_colaborativa_service as service

    ambiente = repo.get_ambiente_by_id(ambiente_id)
    origem = repo.get_ambiente_by_id(origem_id)
    if not ambiente or not origem or ambiente_id == origem_id:
        raise _erro("Selecione outro julgamento existente.")
    service._exigir_criterios_julgamento(ambiente)
    service._exigir_criterios_julgamento(origem)
    criterios = ambiente["criterios"]
    grupos = service._grupos_comparacao(criterios)
    dimensoes = list(grupos)
    modo = ambiente.get("modo_comparacao", "todos")
    modo_origem = origem.get("modo_comparacao", "todos")
    nomes = service._criterio_nomes(criterios)
    grupos_origem = {g["id"]: g["itens"] for g in _grupos_origem(origem)}
    explicita = associacao is not None
    if associacao is None:
        associacao = ({"dimensoes": "etapa1", "criterios": "etapa2"} if modo_origem == "duas_etapas"
                      else {"dimensoes" if modo_origem == "dimensoes" else "criterios": "etapa1"})
        associacao = {escopo: grupo for escopo, grupo in associacao.items()
                      if (escopo == "dimensoes" and modo in {"duas_etapas", "dimensoes"})
                      or (escopo == "criterios" and modo != "dimensoes")}
    if ((explicita and not associacao) or any(k not in {"dimensoes", "criterios"} or v not in grupos_origem
                              for k, v in associacao.items())
            or len(set(associacao.values())) != len(associacao)):
        raise _erro("Associe cada grupo exógeno a um único escopo: dimensões OU critérios.")
    if (("dimensoes" in associacao and modo not in {"duas_etapas", "dimensoes"})
            or ("criterios" in associacao and modo == "dimensoes")):
        raise _erro("O julgamento atual não possui o escopo selecionado.")
    dimensoes_origem = grupos_origem.get(associacao.get("dimensoes"), [])
    nomes_origem = grupos_origem.get(associacao.get("criterios"), [])
    ordem_dimensoes = _ordem(dimensoes_origem, nomes if modo == "dimensoes" else dimensoes)
    ordem_criterios = _ordem(nomes_origem, nomes) if modo != "dimensoes" else None
    # Sem associação explícita, preserva a interpretação dos clientes anteriores.
    if not explicita and ordem_criterios is not None:
        if any(associacao_dimensoes_ahp._chave(service._dimensao(origem["criterios"][i])) !=
               associacao_dimensoes_ahp._chave(service._dimensao(c))
               for c, i in zip(criterios, ordem_criterios, strict=True)):
            ordem_criterios = None
    if not explicita and modo == "todos" and modo_origem != "todos":
        ordem_criterios = None
    existentes = repo.list_respostas(ambiente_id)
    ids = {str(r["id"]) for r in existentes}
    projetadas = []
    for resposta in repo.list_respostas(origem_id):
        if (resposta.get("status", "enviada") != "enviada"
                or (resposta.get("estatisticas") or {}).get("exogeno") or str(resposta["id"]) in ids):
            continue
        estatisticas = resposta.get("estatisticas") or {}
        etapas: dict[str, Any] = {}
        for escopo, ordem in (("dimensoes", ordem_dimensoes), ("criterios", ordem_criterios)):
            if ordem is None:
                continue
            grupo = associacao[escopo]
            if modo_origem == "duas_etapas" and grupo == "etapa1":
                etapa = estatisticas.get("julgamento_dimensoes") or {}
                matriz = etapa.get("matriz")
                ordem = _ordem(etapa.get("dimensoes") or grupos_origem[grupo],
                               (nomes if modo == "dimensoes" else dimensoes) if escopo == "dimensoes" else nomes)
            else:
                if service._criterio_nomes(service._criterios_resposta(origem, resposta)) != grupos_origem[grupo]:
                    continue
                matriz = resposta.get("matriz_comparacao")
            if not matriz or ordem is None:
                continue
            agrupada = escopo == "criterios" and modo in {"por_grupo", "duas_etapas"}
            matriz = _matriz(matriz, ordem, criterios=criterios if agrupada else None)
            if agrupada:
                matriz = [[valor if service._dimensao(criterios[i]) == service._dimensao(criterios[j])
                           else None for j, valor in enumerate(linha)] for i, linha in enumerate(matriz)]
            etapas[escopo] = matriz
        if not etapas:
            continue
        r: dict[str, Any] = {k: str(resposta[k]) if resposta.get(k) is not None else None
             for k in ("id", "nome_completo", "email", "instituicao", "iniciado_em", "enviado_em")}
        r.update(ambiente_id=ambiente_id, status="enviada", consistente=True, matriz_comparacao=[],
                 estatisticas={"criterios_atribuidos": criterios, "exogeno": {
                     "origem_id": origem_id, "origem_nome": origem.get("nome") or origem_id,
                     "resposta_id": str(resposta["id"]), "escopos": list(etapas),
                     **({"associacao": associacao} if explicita else {}),
                 }})
        if "dimensoes" in etapas:
            matriz = etapas["dimensoes"]
            resultado = service._pesos_da_matriz(matriz)
            if float(resultado["CR"]) >= .10:
                raise _erro("A comparação das dimensões de origem não atende a RC < 0,10.")
            r["estatisticas"]["julgamento_dimensoes"] = {
                "dimensoes": nomes if modo == "dimensoes" else dimensoes,
                "matriz": matriz, "resultado": resultado,
            }
            if modo == "dimensoes":
                r["matriz_comparacao"] = matriz
        if "criterios" in etapas:
            r["matriz_comparacao"] = etapas["criterios"]
        if r["matriz_comparacao"]:
            if modo in {"por_grupo", "duas_etapas"}:
                resultados = service._validar_comparacao_por_grupo(r["matriz_comparacao"], criterios)
                r["estatisticas"]["resultados_por_grupo"] = resultados
                r["razao_consistencia"] = max(float(item["CR"]) for item in resultados.values())
            else:
                completa = etapas["dimensoes" if modo == "dimensoes" else "criterios"]
                r["razao_consistencia"] = ahp_engine.analyze_matrix(completa)["CR"]
        else:
            r["razao_consistencia"] = r["estatisticas"]["julgamento_dimensoes"]["resultado"]["CR"]
        r["consistente"] = float(r["razao_consistencia"]) < .10
        projetadas.append(r)
    correspondencia = {"dimensoes": ordem_dimensoes is not None, "criterios": ordem_criterios is not None}
    dimensoes_atuais = nomes if modo == "dimensoes" else dimensoes
    dimensoes_externas = (dimensoes_origem if explicita else
                         service._criterio_nomes(origem["criterios"]) if modo_origem == "dimensoes"
                         else list(service._grupos_comparacao(origem["criterios"])))
    def rotulos(itens):
        return [f"{nome} — {service._dimensao(item)}"
                for nome, item in zip(service._criterio_nomes(itens), itens, strict=True)]
    comparacao = {
        "atual_nome": ambiente.get("nome") or ambiente_id,
        "exogeno_nome": origem.get("nome") or origem_id,
        "dimensoes": _comparacao_visual(dimensoes_atuais, dimensoes_externas, correspondencia["dimensoes"]),
        "criterios": _comparacao_visual(
            [] if modo == "dimensoes" else (nomes if explicita else rotulos(criterios)),
            nomes_origem if explicita or not nomes_origem else rotulos(origem["criterios"]),
            correspondencia["criterios"]),
    }
    if explicita:
        for escopo in ("dimensoes", "criterios"):
            if escopo not in associacao:
                rotulo = "dimensões" if escopo == "dimensoes" else "critérios"
                comparacao[escopo]["conclusao"] = (
                    f"Nenhum grupo exógeno associado a {rotulo}. Este escopo não será incluído.")
    dados = {"correspondencia": correspondencia, "quantidade": len(projetadas),
             "comparacao": comparacao, "respostas": projetadas, "destino": criterios, "modo": modo}
    confirmacao = sha256(json.dumps(dados, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()
    return {**dados, "confirmacao": confirmacao if projetadas else None}


def incluir(ambiente_id: str, origem_id: str, confirmacao: str, usuario_id: str,
            associacao: dict[str, str] | None = None) -> dict:
    with atomic_connection() as conn:
        conn.execute("SELECT id FROM ahp.comparacao_colaborativa_ambiente WHERE id = %s FOR UPDATE",
                     (ambiente_id,))
        dados = previa(ambiente_id, origem_id, associacao)
        if not dados["confirmacao"] or confirmacao != dados["confirmacao"]:
            raise _erro("A prévia mudou ou não há novas respostas compatíveis. Compare os julgamentos novamente.")
        existentes = repo.list_respostas(ambiente_id)
        participantes = repo.get_ambiente_by_id(ambiente_id)
        if not participantes:
            raise _erro("Julgamento de destino não encontrado.")
        intrinsecos = [r for r in existentes if not (r.get("estatisticas") or {}).get("exogeno")]
        emails = {r["email"] for r in intrinsecos}
        emails.update(p["email"] for p in participantes.get("convites") or [])
        if participantes.get("modo_participacao") == "publico":
            emails.update(p["email"] for p in repo.list_inscricoes(ambiente_id))
        numeros = [int(r["estatisticas"]["exogeno"]["codigo"][2:]) for r in existentes
                   if (r.get("estatisticas") or {}).get("exogeno")]
        inicio = max([len(emails), *numeros])
        instante = datetime.now(timezone.utc).isoformat()
        respostas = deepcopy(dados["respostas"])
        for r in respostas:
            r["estatisticas"]["exogeno"].update(incluido_por=usuario_id, incluido_em=instante)
        quantidade = repo.incluir_exogenos(ambiente_id, origem_id, respostas, usuario_id, inicio)
    return {"incluidos": quantidade}
