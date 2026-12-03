"""Regras de negócio — preenchimento colaborativo da matriz pareada AHP."""
from __future__ import annotations

import math
import logging
import json
import secrets
import unicodedata
import base64
import binascii
import re
from collections import Counter
from functools import lru_cache
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import UUID
from zoneinfo import ZoneInfo

from api.constants import TIPO_DEMANDA_ID_TO_COD
from api.exceptions import DemandaValidationError
from api.repositories import comparacao_colaborativa_repository as repo
from api.repositories import convite_individual_repository as convites_repo
from api.repositories import hierarquizacao_repository as hierarq_repo
from api.repositories import config_multicriterio_repository as config_repo
from api.repositories import comparacao_colaborativa_analise_repository as analise_repo
from api.schemas.comparacao_colaborativa import (
    AmbienteColaborativoCreateSchema,
    AmbienteColaborativoResponseSchema,
    AmbienteColaborativoUpdateSchema,
    AmbientePublicoSchema,
    AnaliseColaborativaCreateSchema,
    AnaliseColaborativaResponseSchema,
    ConsolidacaoColaborativaSchema,
    IdentificacaoColaboradorSchema,
    InscricaoPublicaSchema,
    PesosGlobaisCreateSchema,
    RespostaColaborativaCreateSchema,
    RespostaColaborativaInicioSchema,
    RespostaColaborativaProgressoSchema,
    RespostaColaborativaReinicioSchema,
    RespostaColaborativaResponseSchema,
    RespostaColaborativaUpdateSchema,
    EMAIL_ASSUNTO_PADRAO,
    EMAIL_REMETENTE_ALIAS_PADRAO,
)
from api.services import ahp_engine, contexto_julgamento_ahp, superficie_ahp, matrizes_criterios, mensagens_ahp
from api.services import associacao_dimensoes_ahp
from api.services import julgadores_exogenos

logger = logging.getLogger(__name__)


class HomologadaError(DemandaValidationError):
    """Exclusão bloqueada por envolver a análise homologada (HTTP 409)."""
METODO_PESOS_GLOBAIS = "pesos_por_dimensao"
METODO_PRIORIDADES_INDIVIDUAIS = "media_pesos_individuais"


def gerar_token_acesso() -> str:
    return secrets.token_urlsafe(32)


def nome_cookie_inscricao(token: str) -> str:
    return "sicard_ahp_" + sha256(token.encode()).hexdigest()[:24]


def _inscricao_por_segredo(ambiente: dict[str, Any], segredo: str | None) -> dict[str, Any] | None:
    if not segredo or not re.fullmatch(r"[A-Za-z0-9_-]{43}", segredo):
        return None
    return repo.get_inscricao(str(ambiente["id"]), sha256(segredo.encode()).hexdigest())


def contexto_inscricao(token: str, segredo: str | None = None) -> tuple[dict[str, Any], dict[str, Any] | None]:
    ambiente = repo.get_ambiente_by_token(token)
    if not ambiente or ambiente.get("modo_participacao") != "publico":
        raise DemandaValidationError("Link de inscrição inválido.", field="token")
    return ambiente, _inscricao_por_segredo(ambiente, segredo)


def inscricao_publica_enviada(token: str, segredo: str | None, *, email: str | None = None) -> bool:
    if not segredo:
        return False
    try:
        ambiente, inscricao = contexto_inscricao(token, segredo)
    except DemandaValidationError:
        return False
    if not inscricao or (email is not None and inscricao["email"] != email.strip().lower()):
        return False
    resposta = repo.get_resposta_by_ambiente_email(str(ambiente["id"]), inscricao["email"])
    return bool(resposta and resposta["status"] == "enviada" and resposta["inscricao_id"] == inscricao["id"])


def estado_fila_publica(ambiente: dict[str, Any], inscricao: dict[str, Any] | None) -> dict[str, Any]:
    _validar_ambiente_ativo(ambiente)
    if not inscricao:
        raise DemandaValidationError("Confirme sua inscrição para entrar na fila.", field="email")
    return repo.solicitar_vaga_publica(str(inscricao["id"]))


def cadastrar_inscricao(token: str, dados: InscricaoPublicaSchema, sessao: str | None) -> str:
    ambiente, atual = contexto_inscricao(token, sessao)
    _validar_ambiente_ativo(ambiente)
    email = str(dados.email).strip().lower()
    if atual:
        if atual["email"] != email:
            raise DemandaValidationError("Este navegador já está vinculado a outra inscrição nesta coleta.", field="email")
        return sessao
    if dados.codigo_retomada:
        recuperada = _inscricao_por_segredo(ambiente, dados.codigo_retomada)
        if recuperada and recuperada["email"] == email:
            return dados.codigo_retomada
        raise DemandaValidationError("O código de retomada não corresponde ao e-mail informado.", field="codigo_retomada")
    if not dados.nome_completo or not dados.instituicao:
        raise DemandaValidationError("Informe o nome completo e a instituição.", field="nome_completo")
    # O navegador recebe a chave pendente na abertura da página. Ela só passa
    # a autorizar acesso depois do commit, inclusive se a resposta HTTP se perder.
    segredo = sessao if sessao and re.fullmatch(r"[A-Za-z0-9_-]{43}", sessao) else gerar_token_acesso()
    inscricao = repo.insert_inscricao(
        str(ambiente["id"]), dados.nome_completo, email, dados.instituicao,
        sha256(segredo.encode()).hexdigest(),
    )
    if not inscricao:
        ambiente, existente = contexto_inscricao(token, segredo)
        _validar_ambiente_ativo(ambiente)
        if existente and existente["email"] == email:
            return segredo
        raise DemandaValidationError("Este e-mail já está inscrito. Use o código de retomada para continuar.", field="email")
    return segredo


def _validar_email_token(
    row: dict[str, Any], email: str, token_acesso: str | None, sessao_inscricao: str | None = None
) -> dict[str, Any] | None:
    _validar_ambiente_ativo(row)
    email = email.strip().lower()
    if row.get("modo_participacao") == "publico":
        inscricao = _inscricao_por_segredo(row, sessao_inscricao)
        if inscricao and inscricao["email"] == email:
            if not repo.renovar_vaga_publica(str(inscricao["id"])):
                raise DemandaValidationError("Aguarde uma vaga para preencher o formulário.", field="fila_publica")
            return inscricao
        raise DemandaValidationError("Confirme sua inscrição para acessar este formulário.", field="email")
    if (email not in _emails_convites(row.get("convites") or [])
            or not convites_repo.validar(str(row["id"]), email, token_acesso)):
        logger.warning("Acesso colaborativo recusado ambiente=%s", row["id"])
        raise DemandaValidationError(
            "Convite individual inválido, revogado ou expirado. Solicite um novo convite por e-mail.",
            field="token_acesso",
        )


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


_TZ_SP = ZoneInfo("America/Sao_Paulo")


def _mesmo_instante(limite: datetime, atual: Any) -> bool:
    """Prazo reenviado sem alteração pelo formulário de edição."""
    if isinstance(atual, str):
        try:
            atual = datetime.fromisoformat(atual.replace("Z", "+00:00"))
        except ValueError:
            return False
    if not isinstance(atual, datetime):
        return False
    if atual.tzinfo is None:
        atual = atual.replace(tzinfo=timezone.utc)
    return abs((limite - atual).total_seconds()) < 1


def _float(value: Any) -> float | None:
    if value is None:
        return None
    return float(value)


def _emails_convites(convites: list[dict[str, Any]]) -> list[str]:
    return [str(c.get("email", "")).strip().lower() for c in convites if c.get("email")]


def instituicao_convidado(convite: dict[str, Any], ambiente: dict[str, Any]) -> str | None:
    email = str(convite.get("email", "")).strip().lower()
    return convite.get("instituicao") or (ambiente.get("instituicoes_convidados") or {}).get(email)


def _convite_para_gestao(convite: dict[str, Any], ambiente: dict[str, Any]) -> dict[str, Any]:
    dados = {k: convite[k] for k in ("email", "nome", "dimensoes") if k in convite}
    instituicao = instituicao_convidado(convite, ambiente)
    if instituicao:
        dados["instituicao"] = instituicao
    return dados

def _carregar_hierarquizacao(hierarq_id: UUID) -> dict[str, Any]:
    """Carrega a hierarquização e sua matriz de premissas e critérios."""
    row = hierarq_repo.get_by_id(hierarq_id)
    if not row:
        raise DemandaValidationError(
            f"Hierarquização {hierarq_id} não encontrada.", field="hierarquizacao_id"
        )
    return row


def _nome_arquivo_hierarquizacao(hierarq: dict[str, Any]) -> str | None:
    matriz = ((hierarq.get("dados_hierarquizacao") or {}).get("cabecalho_grupo") or {}).get("matriz_premissas_criterios")
    return matriz.get("arquivo") if isinstance(matriz, dict) else None


def _criterios_from_hierarquizacao(hierarq: dict[str, Any]) -> list[dict[str, Any]]:
    """Extrai a lista de critérios da matriz de premissas e critérios da hierarquização."""
    dados = hierarq.get("dados_hierarquizacao") or {}
    matriz = (dados.get("cabecalho_grupo") or {}).get("matriz_premissas_criterios")
    if isinstance(matriz, dict):
        for chave in ("linhas", "rows", "criterios", "dados"):
            if isinstance(matriz.get(chave), list):
                return [item for item in matriz[chave] if isinstance(item, dict)]
    if isinstance(matriz, list):
        return [item for item in matriz if isinstance(item, dict)]
    return [item for item in (dados.get("criterios") or []) if isinstance(item, dict)]


def _criterios_from_matriz(matriz: Any) -> list[dict[str, Any]]:
    criterios = matrizes_criterios.comparavel(matriz)["linhas"]
    if len(criterios) < 2 or any(not isinstance(c, dict) or not c for c in criterios):
        raise DemandaValidationError("A matriz deve possuir ao menos dois critérios válidos para abrir um julgamento AHP.", field="criterios")
    if any("_superficie_id" in c for c in criterios):
        raise DemandaValidationError("Selecione uma matriz de critérios e premissas para o julgamento. Superfícies são configuradas separadamente.", field="criterios")
    return criterios


def _exigir_criterios_julgamento(ambiente: dict[str, Any]) -> None:
    if ambiente.get("matriz_integral"):
        _criterios_from_matriz(ambiente.get("criterios") or [])
    else:
        matrizes_criterios.exigir_julgamento_fase3(ambiente)


def _arquivo_matriz(base64_value: str | None) -> bytes | None:
    if not base64_value:
        return None
    try:
        conteudo = base64.b64decode(base64_value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise DemandaValidationError(
            "O arquivo original da matriz possui codificação inválida.",
            field="arquivo_matriz_base64",
        ) from exc
    if len(conteudo) > 20 * 1024 * 1024:
        raise DemandaValidationError(
            "O arquivo original da matriz deve ter no máximo 20 MB.",
            field="arquivo_matriz_base64",
        )
    return conteudo


def _criterio_nomes(criterios: list[dict[str, Any]]) -> list[str]:
    nomes: list[str] = []
    for idx, c in enumerate(criterios):
        normalizados = {
            unicodedata.normalize("NFKD", str(chave)).encode("ascii", "ignore").decode("ascii").casefold(): valor
            for chave, valor in c.items()
        }
        nome = normalizados.get("criterio") or normalizados.get("nome") or f"Critério {idx + 1}"
        nomes.append(str(nome))
    return nomes


def _criterios_com_pesos(criterios: list[dict[str, Any]], pesos: list[float]) -> list[dict[str, Any]]:
    return [{**criterio, "peso_ahp": peso} for criterio, peso in zip(criterios, pesos, strict=True)]


def _link_publico(row: dict[str, Any], *, base_url: str = "") -> str:
    token = quote(str(row["token"]), safe="")
    pagina = "participar" if row.get("modo_participacao") == "publico" else "formulario-comparacao-pareada"
    return f"{base_url.rstrip('/')}/public/analise-multicriterio/{pagina}/{token}/"


def _proteger_link_publico(row: dict[str, Any], mensagem: str, *, base_url: str = "") -> str:
    """Normaliza o único trecho imutável da mensagem para o link canônico do julgamento."""
    token = quote(str(row["token"]), safe="")
    caminhos = (
        _link_publico(row),
        f"/public/analise-multicriterio/formulario-comparacao-pareada/{token}/",
        f"/public/analise-multicriterio/{token}/",
    )
    for caminho in caminhos:
        padrao = re.compile(rf"(?:https?://)?[^\s]*{re.escape(caminho)}")
        normalizada, quantidade = padrao.subn(_link_publico(row, base_url=base_url), mensagem)
        if quantidade:
            return normalizada
    raise DemandaValidationError(
        "A mensagem deve manter o link persistente deste julgamento.", field="email_mensagem"
    )


def _prazo_email(row: dict[str, Any], formato: str) -> str:
    prazo = row.get("valido_ate")
    if isinstance(prazo, str):
        try:
            prazo = datetime.fromisoformat(prazo.replace("Z", "+00:00"))
        except ValueError:
            pass
    if isinstance(prazo, datetime) and prazo.tzinfo is None:
        prazo = prazo.replace(tzinfo=timezone.utc)
    return prazo.astimezone(_TZ_SP).strftime(formato) if isinstance(prazo, datetime) else str(prazo or "")


def _mensagem_email_padrao(
    row: dict[str, Any], *, base_url: str = "",
) -> str:
    return mensagens_ahp.convite(
        row, _link_publico(row, base_url=base_url), _prazo_email(row, "%d/%m/%Y, às %Hh%M"),
    )["texto"]


def _mensagem_email_padrao_anterior(row: dict[str, Any], *, base_url: str = "") -> str:
    nomes = _criterio_nomes(row.get("criterios") or [])
    prazo = _prazo_email(row, "%d/%m/%Y, às %Hh%M, horário de Brasília")
    linhas = ["Olá, colaborador(a)!", "", contexto_julgamento_ahp.abertura_convite(row, nomes), "",
              contexto_julgamento_ahp.orientacao_convite(row, len(nomes))]
    if nomes:
        linhas.extend(["", f"Critérios a comparar ({len(nomes)}):"])
        linhas.extend(f"{indice}. {nome}" for indice, nome in enumerate(nomes, 1))
    linhas.extend([
        "", f"Acesse o formulário colaborativo pelo botão abaixo até {prazo}:" if prazo
        else "Acesse o formulário colaborativo pelo botão abaixo:",
        "Para entrar, use o e-mail que recebeu este convite e a chave individual.",
        "Antes de enviar, complete todos os pares e confira se a Razão de Consistência (RC) está abaixo de 0,10.",
        _link_publico(row, base_url=base_url), "", "Atenciosamente,", "Equipe SICARD-PLI",
    ])
    return "\n".join(linhas)


def _mensagem_email_legada(row: dict[str, Any], link: str, prazo_rotulo: str, origem: str | None) -> str:
    """Reconhece o modelo anterior completo, preservando os textos editados."""
    convite = (
        f'Você foi convidado(a) a preencher a matriz de comparação pareada da análise "{origem}" no SICARD.'
        if origem else "Você foi convidado(a) a preencher uma matriz de comparação pareada AHP no SICARD."
    )
    linhas = ["Olá, colaborador(a)!", "", convite]
    criterios = _criterio_nomes(row.get("criterios") or [])
    if criterios:
        linhas.extend(["", f"Critérios a comparar ({len(criterios)}):"])
        linhas.extend(f"{indice}. {nome}" for indice, nome in enumerate(criterios, 1))
    linhas.extend([
        "", f"Acesse o formulário colaborativo pelo botão abaixo até {prazo_rotulo}:" if prazo_rotulo
        else "Acesse o formulário colaborativo pelo botão abaixo:", link, "",
        "Atenção: para enviar a resposta, a consistência (RC) deve ser menor que 0,10.",
        "", "Atenciosamente,", "Equipe SICARD-PLI",
    ])
    return "\n".join(linhas)


def base_mensagem_padrao(row: dict[str, Any]) -> str | None:
    """Identifica modelos do sistema e recupera a origem do link persistido."""
    mensagem = (row.get("email_mensagem") or "").replace("\r\n", "\n").strip()
    caminho = _link_publico(row)
    link = next((linha for linha in mensagem.splitlines() if linha.endswith(caminho)), None)
    if link is None:
        return None
    base = link[:-len(caminho)]
    if mensagem in (_mensagem_email_padrao(row, base_url=base), _mensagem_email_padrao_anterior(row, base_url=base)):
        return base
    prazo_legado = re.search(r"(?m)^Acesse o formulário colaborativo pelo botão abaixo até (\d{2}/\d{2}/\d{4}):$", mensagem)
    origem_legada = re.search(r'(?m)^Você foi convidado\(a\) a preencher a matriz de comparação pareada da análise "([^\n]+)" no SICARD\.$', mensagem)
    prazo = prazo_legado.group(1) if prazo_legado else ""
    origem = origem_legada.group(1) if origem_legada else None
    return base if mensagem == _mensagem_email_legada(row, link, prazo, origem) else None


@lru_cache(maxsize=512)
def _chave_de_dimensao(chave: str) -> bool:
    normalizado = unicodedata.normalize("NFKD", chave).encode("ascii", "ignore").decode("ascii").strip().casefold()
    return normalizado in {"dimensao", "dimensao de criterio", "dimensao de criterios"}


def _dimensao(criterio: dict[str, Any]) -> str:
    for key, value in criterio.items():
        if _chave_de_dimensao(str(key)):
            return str(value or "").strip()
    return ""


def _grupos_comparacao(criterios: list[dict[str, Any]]) -> dict[str, list[int]]:
    grupos: dict[str, list[int]] = {}
    for indice, criterio in enumerate(criterios):
        grupos.setdefault(_dimensao(criterio), []).append(indice)
    return grupos


def _validar_dimensoes(convites: list[dict[str, Any]], criterios: list[dict[str, Any]], modo: str = "todos") -> None:
    if modo in {"dimensoes", "duas_etapas"}:
        if any(c.get("dimensoes") is not None for c in convites):
            raise DemandaValidationError("Neste modo, atribua todas as dimensões a cada colaborador.", field="convites")
        return
    disponiveis = {_dimensao(c) for c in criterios} - {""}
    grupos = _grupos_comparacao(criterios) if modo == "por_grupo" else {}
    if "" in grupos:
        raise DemandaValidationError("Preencha a coluna Dimensão de todos os critérios da matriz para comparar por grupo.", field="modo_comparacao")
    for convite in convites:
        dimensoes = convite.get("dimensoes")
        if dimensoes is not None and (not dimensoes or len(set(dimensoes)) != len(dimensoes) or set(dimensoes) - disponiveis):
            raise DemandaValidationError("Selecione dimensões válidas da matriz, sem repetições.", field="convites")
        if modo == "por_grupo" and not any(len(indices) >= 2 for nome, indices in grupos.items() if dimensoes is None or nome in dimensoes):
            nome = convite.get("nome") or convite["email"]
            raise DemandaValidationError(f"Atribua a {nome} pelo menos um grupo com dois ou mais critérios para comparar por grupo.", field="convites")
        if dimensoes is not None and sum(_dimensao(c) in dimensoes for c in criterios) < 2:
            raise DemandaValidationError("O recorte do colaborador deve conter ao menos dois critérios.", field="convites")


def _criterios_convidado(ambiente: dict[str, Any], email: str) -> list[dict[str, Any]]:
    _exigir_criterios_julgamento(ambiente)
    criterios = ambiente.get("criterios") or []
    if ambiente.get("modo_participacao") == "publico":
        return criterios
    convite = next((c for c in ambiente.get("convites", []) if c["email"].strip().lower() == email.strip().lower()), None)
    if convite is None:
        raise DemandaValidationError("Colaborador não pertence ao julgamento.", field="email")
    dimensoes = convite.get("dimensoes")
    return criterios if dimensoes is None else [c for c in criterios if _dimensao(c) in dimensoes]


def _estatisticas_recorte(ambiente: dict[str, Any], email: str, estatisticas: dict | None) -> dict:
    criterios = _criterios_convidado(ambiente, email)
    recebidas = dict(estatisticas or {})
    recebidas.pop("resultados_por_grupo", None)
    recebidas.pop("modo_comparacao", None)
    recebidas.pop("julgamento_dimensoes", None)
    recebidas.pop("pesos_globais_individuais", None)
    recebidas.pop("exogeno", None)
    if ambiente.get("modo_comparacao") in {"por_grupo", "duas_etapas"}:
        recebidas["modo_comparacao"] = ambiente["modo_comparacao"]
    return {**recebidas, "criterios_atribuidos": criterios,
            "dimensoes_atribuidas": list(dict.fromkeys(_dimensao(c) for c in criterios if _dimensao(c)))}


def _criterios_resposta(ambiente: dict[str, Any], resposta: dict[str, Any]) -> list[dict[str, Any]]:
    snapshot = (resposta.get("estatisticas") or {}).get("criterios_atribuidos")
    return snapshot if snapshot is not None else ambiente.get("criterios") or []


def _recorte_analise(ambiente: dict[str, Any], respostas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    criterios = _criterios_resposta(ambiente, respostas[0])
    if any(_criterios_resposta(ambiente, resposta) != criterios for resposta in respostas):
        raise DemandaValidationError(
            "Selecione respostas do mesmo recorte de dimensões. Respostas com critérios diferentes não podem ser agregadas.",
            field="resposta_ids",
        )
    return criterios


def _respostas_da_dimensao(ambiente: dict[str, Any], respostas: list[dict[str, Any]], dimensao: str) -> list[dict[str, Any]]:
    projetadas = []
    for resposta in respostas:
        if "criterios" not in julgadores_exogenos.escopos(resposta):
            continue
        criterios = _criterios_resposta(ambiente, resposta)
        indices = _grupos_comparacao(criterios).get(dimensao, [])
        if not indices:
            continue
        stats = resposta.get("estatisticas") or {}
        bloco = _submatriz(resposta["matriz_comparacao"], indices)
        resultado = (stats.get("resultados_por_grupo") or {}).get(dimensao)
        if resultado is None:
            resultado = ahp_engine.analyze_matrix(bloco) if len(indices) == 1 else {}
        projetadas.append({
            **resposta, "matriz_comparacao": bloco,
            "lambda_max": resultado.get("lambdaMax"), "indice_consistencia": resultado.get("CI"),
            "indice_aleatorio": resultado.get("RI"), "razao_consistencia": resultado.get("CR"),
            "consistente": bool(resultado and resultado["CR"] < 0.10),
            "estatisticas": {**stats, "criterios_atribuidos": [criterios[i] for i in indices],
                             "dimensoes_atribuidas": [dimensao]},
        })
    return projetadas


def _consolidacao_from_row(row: dict[str, Any]) -> ConsolidacaoColaborativaSchema | None:
    matriz = row.get("matriz_consolidada") or []
    if not matriz and not row.get("pesos_consolidados"):
        return None
    return ConsolidacaoColaborativaSchema(
        matriz_consolidada=matriz,
        pesos_consolidados=row.get("pesos_consolidados") or [],
        lambda_max=(_float(row.get("lambda_max")) or 0.0) if matriz else None,
        indice_consistencia=(_float(row.get("indice_consistencia")) or 0.0) if matriz else None,
        indice_aleatorio=(_float(row.get("indice_aleatorio")) or 0.0) if matriz else None,
        razao_consistencia=(_float(row.get("razao_consistencia")) or 0.0) if matriz else None,
        consistente=bool(row.get("consistente")),
        respostas_consolidadas=int(row.get("respostas_consolidadas") or 0),
        consolidadoEm=_iso(row.get("consolidado_em")) or "",
    )


def revisao_convites(row: dict[str, Any]) -> str:
    """Identifica a configuração do envio, independente da atividade dos colaboradores."""
    campos = (
        "id", "token", "nome", "status", "valido_ate", "matriz_id", "arquivo_matriz_nome",
        "criterios", "convites", "email_remetente_alias", "email_assunto", "email_mensagem",
    )
    dados = {campo: row.get(campo) for campo in campos}
    dados["valido_ate"] = _iso(dados["valido_ate"])
    return sha256(json.dumps(dados, sort_keys=True, default=str).encode()).hexdigest()


def _ambiente_to_response(row: dict[str, Any], *, base_url: str = "", gestao: bool = False) -> AmbienteColaborativoResponseSchema:
    token = row["token"]
    url = _link_publico(row, base_url=base_url)
    salva = row.get("email_mensagem")
    modo_participacao = row.get("modo_participacao", "convite")
    texto_padrao = gestao and modo_participacao == "convite" and (not salva or base_mensagem_padrao(row) is not None)
    convites = row.get("convites") or []
    lista_colaboradores = row.get("lista_colaboradores", convites) if gestao else []
    consolidacao = _consolidacao_from_row(row)
    analise_exibida = row.get("analise_exibida")
    if consolidacao and analise_exibida and analise_exibida["status"] != "homologada":
        analise_exibida = None
    return AmbienteColaborativoResponseSchema(
        matriz_id=str(row["matriz_id"]) if row.get("matriz_id") else None,
        matriz_nome=row.get("matriz_nome"),
        id=str(row["id"]),
        nome=row.get("nome") or f"Julgamento {row['id']}",
        superficie_id=superficie_ahp.superficie_id(row),
        hierarquizacao_id=str(row["hierarquizacao_id"]) if row.get("hierarquizacao_id") else None,
        hierarquizacao_codigo=row.get("hierarquizacao_codigo") or row.get("config_codigo") or "",
        hierarquizacao_nome=row.get("hierarquizacao_nome"),
        config_tipo=row.get("config_tipo"),
        config_id=str(row["config_id"]) if row.get("config_id") else None,
        config_codigo=row.get("config_codigo"),
        config_nome=row.get("config_nome"),
        criterios=row.get("criterios") or [],
        n_criterios=int(row.get("n_criterios") or 0),
        modo_comparacao=row.get("modo_comparacao", "todos"),
        modo_participacao=modo_participacao,
        arquivo_matriz_nome=row.get("arquivo_matriz_nome"),
        token=token if gestao else "",
        token_acesso=None,
        total_convites=len(convites),
        total_inscritos=int(row.get("total_inscritos") or 0),
        convites=[_convite_para_gestao(c, row) for c in convites] if gestao else [],
        lista_colaboradores=[_convite_para_gestao(c, row) for c in lista_colaboradores],
        valido_ate=_iso(row.get("valido_ate")) or "",
        status="encerrada" if row["status"] == "ativa" and _prazo_encerrado(row) else row["status"],
        url_publica=url if gestao else "",
        criadoEm=_iso(row.get("criado_em")) or "",
        atualizadoEm=_iso(row.get("atualizado_em")) or "",
        total_respostas=int(row.get("total_respostas") or 0),
        respostas_em_preenchimento=int(row.get("respostas_em_preenchimento") or 0),
        respostas_consistentes=int(row.get("respostas_consistentes") or 0),
        total_analises=int(row.get("total_analises") or 0),
        analise_homologada_id=str(row["analise_homologada_id"]) if row.get("analise_homologada_id") else None,
        consolidacao=consolidacao,
        analise_exibida=analise_exibida,
        email_remetente_alias=(row.get("email_remetente_alias") or EMAIL_REMETENTE_ALIAS_PADRAO) if gestao else EMAIL_REMETENTE_ALIAS_PADRAO,
        email_assunto=(row.get("email_assunto") or EMAIL_ASSUNTO_PADRAO) if gestao else EMAIL_ASSUNTO_PADRAO,
        email_mensagem=(_mensagem_email_padrao(row, base_url=base_url) if texto_padrao else (salva or "")) if gestao else "",
        email_texto_padrao=texto_padrao,
        email_config_persistida=bool(row.get("email_mensagem")) if gestao else False,
        revisao_convites=revisao_convites(row) if gestao else None,
    )


def _resposta_to_response(row: dict[str, Any]) -> RespostaColaborativaResponseSchema:
    return RespostaColaborativaResponseSchema(
        id=str(row["id"]),
        ambiente_id=str(row["ambiente_id"]),
        inscricao_id=str(row["inscricao_id"]) if row.get("inscricao_id") else None,
        nome_completo=row["nome_completo"],
        email=row["email"],
        instituicao=row["instituicao"],
        matriz_comparacao=row.get("matriz_comparacao") or [],
        lambda_max=_float(row.get("lambda_max")),
        indice_consistencia=_float(row.get("indice_consistencia")),
        indice_aleatorio=_float(row.get("indice_aleatorio")),
        razao_consistencia=_float(row.get("razao_consistencia")),
        consistente=bool(row.get("consistente")),
        status=row.get("status") or "enviada",
        estatisticas=row.get("estatisticas") or {},
        iniciadoEm=_iso(row.get("iniciado_em")),
        atualizadoEm=_iso(row.get("atualizado_em")),
        enviadoEm=_iso(row.get("enviado_em")),
    )


def criar_ambiente(
    payload: AmbienteColaborativoCreateSchema, *, base_url: str = ""
) -> AmbienteColaborativoResponseSchema:
    """Cria ambiente colaborativo a partir de uma configuração multicritério."""
    if payload.modo_participacao == "publico":
        if payload.convites or payload.modo_comparacao != "duas_etapas":
            raise DemandaValidationError("Para usar o link público, selecione o julgamento em duas etapas e dispense a lista de convites.", field="modo_participacao")
    elif not payload.convites:
        raise DemandaValidationError("Adicione pelo menos um colaborador à lista de convites.", field="convites")
    matriz = None
    if payload.matriz_id:
        if payload.hierarquizacao_id or payload.config_id or payload.superficie_id or payload.matriz_premissas_criterios is not None or payload.arquivo_matriz_base64:
            raise DemandaValidationError("Selecione somente a matriz cadastrada.", field="matriz_id")
        matriz = matrizes_criterios.obter(payload.matriz_id)
        criterios = _criterios_from_matriz(matriz["conteudo"])
        config = hierarq = None
    elif payload.superficie_id:
        raise DemandaValidationError(
            "Selecione uma matriz de critérios e premissas para o julgamento. Superfícies são configuradas separadamente.",
            field="superficie_id",
        )
    elif payload.config_tipo and payload.config_id:
        if payload.config_tipo not in {"avulsa", "portfolio"}:
            raise DemandaValidationError("Origem de configuração inválida.", field="config_tipo")
        config = config_repo.get_by_id(payload.config_tipo, payload.config_id)
        if not config:
            raise DemandaValidationError("Configuração multicritério não encontrada.", field="config_id")
        criterios = _criterios_from_matriz(config.get("criterios") or [])
        hierarq = None
    elif payload.hierarquizacao_id:
        hierarq = _carregar_hierarquizacao(payload.hierarquizacao_id)
        if hierarq.get("matriz_id"):
            matriz = matrizes_criterios.obter(hierarq["matriz_id"])
        criterios = _criterios_from_matriz(matriz["conteudo"] if matriz else _criterios_from_hierarquizacao(hierarq))
        config = None
    elif payload.matriz_premissas_criterios is not None:
        criterios = _criterios_from_matriz(payload.matriz_premissas_criterios)
        config = hierarq = None
    else:
        raise DemandaValidationError("Selecione uma matriz de critérios e premissas.", field="matriz_id")

    criterios_da_matriz = criterios
    if payload.modo_comparacao in {"dimensoes", "duas_etapas"}:
        dimensoes = _grupos_comparacao(criterios_da_matriz)
        if "" in dimensoes or len(dimensoes) < 2:
            raise DemandaValidationError(
                "Para julgar as dimensões, preencha a coluna Dimensão de todos os critérios e informe pelo menos duas dimensões.",
                field="modo_comparacao",
            )
        if payload.modo_comparacao == "dimensoes":
            criterios = [{"Critério": nome, "Dimensão": nome} for nome in dimensoes]

    valido_ate = payload.valido_ate
    if valido_ate.tzinfo is None:
        valido_ate = valido_ate.replace(tzinfo=timezone.utc)
    if valido_ate <= datetime.now(timezone.utc):
        raise DemandaValidationError(
            "A data limite deve ser futura.", field="valido_ate"
        )

    convites = [{"email": str(c.email).strip().lower(), "nome": (c.nome or "").strip() or None,
                **({"instituicao": c.instituicao.strip()} if c.instituicao and c.instituicao.strip() else {}),
                **({"dimensoes": [d.strip() for d in c.dimensoes]} if c.dimensoes is not None else {})} for c in payload.convites]
    _validar_dimensoes(convites, criterios, payload.modo_comparacao)
    emails = {c["email"] for c in convites}
    if len(emails) != len(convites):
        raise DemandaValidationError(
            "Há e-mails duplicados na lista de convites.", field="convites"
        )

    if not matriz:
        conteudo = (matrizes_criterios.da_hierarquizacao(hierarq) if hierarq
                    else payload.matriz_premissas_criterios) or {"linhas": criterios_da_matriz}
        matriz = matrizes_criterios.criar(
            payload.arquivo_matriz_nome or payload.nome or "Matriz AHP",
            conteudo, payload.arquivo_matriz_base64,
            _nome_arquivo_hierarquizacao(hierarq) if hierarq else payload.arquivo_matriz_nome,
        )
    token = secrets.token_urlsafe(32)
    nomes_criterios = _criterio_nomes(criterios)
    arquivo_superficie = None
    if payload.superficie_id:
        from api.services.superficie_criterios import matriz_excel
        arquivo_superficie = matriz_excel({
            'id': str(payload.superficie_id),
            'hierarquizacao_id': str(payload.hierarquizacao_id), 'criterios': criterios,
        })

    ambiente_data = {
        "matriz_id": matriz["id"],
        "matriz_integral": True,
        **({"modo_participacao": "publico"} if payload.modo_participacao == "publico" else {}),
        **({"modo_comparacao": payload.modo_comparacao} if payload.modo_comparacao != "todos" else {}),
        "nome": (payload.nome or "").strip() or "Julgamento " + (hierarq.get("nome", "") if hierarq else (config or {}).get("nome", "AHP")),
        "hierarquizacao_id": str(payload.hierarquizacao_id) if payload.superficie_id else None,
        "hierarquizacao_codigo": hierarq.get("codigo", "") if payload.superficie_id else None,
        "config_tipo": None,
        "config_id": None,
        "config_avulsa_id": None,
        "config_portfolio_id": None,
        "config_codigo": config.get("codigo") if config else None,
        "config_nome": config.get("nome") if config else None,
        "criterios": criterios,
        "n_criterios": len(nomes_criterios),
        "arquivo_excel_matriz_criterios_premissas": arquivo_superficie if payload.superficie_id else (None if hierarq else _arquivo_matriz(payload.arquivo_matriz_base64)),
        "arquivo_matriz_nome": "matriz_fase2.xlsx" if payload.superficie_id else matriz.get("arquivo_nome"),
        "token": token,
        "token_acesso": None,
        "convites": convites,
        "valido_ate": valido_ate,
        "status": "ativa",
        "email_remetente_alias": EMAIL_REMETENTE_ALIAS_PADRAO,
        "email_assunto": EMAIL_ASSUNTO_PADRAO,
    }
    contexto_matriz = {"matriz_nome": matriz["nome"], "matriz_contexto": matriz.get("conteudo") if isinstance(matriz.get("conteudo"), dict) else {}}
    if payload.modo_participacao == "convite":
        ambiente_data["email_mensagem"] = _mensagem_email_padrao({**ambiente_data, **contexto_matriz}, base_url=base_url)
    row = repo.insert_ambiente(ambiente_data)
    row.update(contexto_matriz)
    if hierarq:
        row["hierarquizacao_nome"] = hierarq.get("nome")
    return _ambiente_to_response(row, base_url=base_url, gestao=True)


def obter_ambiente_hierarquizacao(hierarq_id: UUID, *, base_url: str = "", gestao: bool = False) -> AmbienteColaborativoResponseSchema | None:
    """Retorna o ambiente colaborativo mais recente da hierarquização."""
    row = repo.get_ambiente_by_hierarquizacao(hierarq_id)
    if not row:
        return None
    return _ambiente_to_response(row, base_url=base_url, gestao=gestao)


def obter_ambiente_id(ambiente_id: str, *, base_url: str = "", gestao: bool = False) -> AmbienteColaborativoResponseSchema:
    """Retorna o registro completo do ambiente para a gestão autenticada."""
    row = repo.get_ambiente_by_id(ambiente_id)
    if not row:
        raise DemandaValidationError("Ambiente não encontrado.", field="ambiente_id")
    return _ambiente_to_response(row, base_url=base_url, gestao=gestao)


def listar_configuracoes_origem() -> list[dict[str, Any]]:
    itens: list[dict[str, Any]] = []
    for tipo in ("avulsa", "portfolio"):
        for config in config_repo.list_all(tipo):
            itens.append({
                "id": str(config["id"]), "tipo": tipo, "codigo": config["codigo"],
                "nome": config["nome"], "descricao": config.get("descricao"),
                "status": config.get("status"), "criterios": config.get("criterios") or [],
                "n_criterios": int(config.get("n_criterios") or len(config.get("criterios") or [])),
                "alias": f'{config["nome"]} — {config["codigo"]}',
            })
    return sorted(itens, key=lambda item: (item["nome"].casefold(), item["codigo"].casefold()))


def listar_ambientes(*, base_url: str = "", gestao: bool = False) -> list[AmbienteColaborativoResponseSchema]:
    """Lista todos os julgamentos interativos persistidos."""
    return [_ambiente_to_response(row, base_url=base_url, gestao=gestao) for row in repo.list_ambientes()]


def atualizar_ambiente(
    ambiente_id: str,
    payload: AmbienteColaborativoUpdateSchema,
    *,
    base_url: str = "",
) -> AmbienteColaborativoResponseSchema:
    atual = repo.get_ambiente_by_id(ambiente_id)
    if not atual:
        raise DemandaValidationError("Julgamento não encontrado.", field="julgamento_id")
    if atual.get("modo_participacao") == "publico" and (
        payload.convites is not None or payload.email_mensagem is not None
        or payload.email_assunto is not None or payload.email_remetente_alias is not None
    ):
        raise DemandaValidationError("Este julgamento recebe colaboradores por inscrição pública.", field="convites")
    if payload.modo_comparacao is not None and payload.modo_comparacao != atual.get("modo_comparacao", "todos"):
        raise DemandaValidationError("O modo de comparação é definido na criação do julgamento. Crie outro julgamento para usar um modo diferente.", field="modo_comparacao")
    versao_lista = payload.versao_lista_colaboradores
    mensagem_conflito = "O julgamento foi alterado depois que você abriu a lista. Recarregue o julgamento para conferir a versão atual."
    if versao_lista is not None and payload.convites is None:
        raise DemandaValidationError("Informe a lista de colaboradores a confirmar.", field="convites")
    somente_nome = payload.model_fields_set == {"nome"} and payload.nome is not None
    if not somente_nome:
        _exigir_criterios_julgamento(atual)
    if atual.get("status") != "ativa" and not somente_nome and not payload.reabrir:
        raise DemandaValidationError(
            "Somente julgamentos abertos podem ser editados.", field="status"
        )
    data: dict[str, Any] = {}
    if payload.reabrir:
        if payload.valido_ate is None:
            raise DemandaValidationError("Informe um prazo futuro para reabrir a coleta.", field="valido_ate")
        data["status"] = "ativa"
    if payload.nome is not None:
        if not payload.nome.strip():
            raise DemandaValidationError("Informe o nome do julgamento.", field="nome")
        data["nome"] = payload.nome.strip()
    if payload.email_remetente_alias is not None:
        alias = payload.email_remetente_alias.strip()
        if not alias:
            raise DemandaValidationError("Informe o alias do remetente.", field="email_remetente_alias")
        data["email_remetente_alias"] = alias
    if payload.email_assunto is not None:
        assunto = payload.email_assunto.strip()
        if not assunto:
            raise DemandaValidationError("Informe o assunto do e-mail.", field="email_assunto")
        data["email_assunto"] = assunto
    if payload.email_mensagem is not None:
        if not payload.email_mensagem.strip():
            raise DemandaValidationError("Informe a mensagem enviada aos colaboradores.", field="email_mensagem")
        data["email_mensagem"] = _proteger_link_publico(
            atual, payload.email_mensagem, base_url=base_url
        )
    if atual.get("matriz_id"):
        if payload.matriz_id is not None and str(payload.matriz_id) != str(atual["matriz_id"]):
            raise DemandaValidationError(
                "A matriz deste julgamento é imutável. Crie outro julgamento para a nova matriz.",
                field="matriz_id",
            )
        if (payload.matriz_premissas_criterios is not None or payload.arquivo_matriz_base64 is not None
                or payload.config_id is not None
                or (payload.hierarquizacao_id is not None
                    and str(payload.hierarquizacao_id) != str(atual.get("hierarquizacao_id")))):
            raise DemandaValidationError("O julgamento referencia diretamente uma matriz imutável.", field="matriz_id")
    superficie_vinculada = superficie_ahp.superficie_id(atual)
    if superficie_vinculada:
        if (
            payload.config_tipo is not None or payload.config_id is not None
            or payload.matriz_premissas_criterios is not None
            or payload.arquivo_matriz_base64 is not None
            or (payload.hierarquizacao_id is not None and str(payload.hierarquizacao_id) != str(atual.get("hierarquizacao_id")))
        ):
            raise DemandaValidationError("A origem e o snapshot da superfície não podem ser alterados.", field="superficie_id")
    if payload.arquivo_matriz_base64 is not None:
        if atual.get("hierarquizacao_id") or payload.hierarquizacao_id:
            raise DemandaValidationError("O arquivo da matriz pertence ao cadastro da hierarquização.", field="arquivo_matriz_base64")
        if int(atual.get("total_respostas") or 0) > 0:
            raise DemandaValidationError(
                "O arquivo da matriz não pode ser alterado após o recebimento de respostas.",
                field="arquivo_matriz_base64",
            )
        data["arquivo_excel_matriz_criterios_premissas"] = _arquivo_matriz(payload.arquivo_matriz_base64)
        data["arquivo_matriz_nome"] = payload.arquivo_matriz_nome
    if payload.hierarquizacao_id is not None and (
        payload.config_tipo is not None or payload.config_id is not None
    ):
        raise DemandaValidationError(
            "Informe somente a hierarquização selecionada.", field="hierarquizacao_id"
        )
    if (payload.config_tipo is None) != (payload.config_id is None):
        raise DemandaValidationError(
            "Informe o tipo e o identificador da configuração.", field="config_id"
        )
    if payload.hierarquizacao_id is not None and not superficie_vinculada:
        hierarq = _carregar_hierarquizacao(payload.hierarquizacao_id)
        criterios = matrizes_criterios.criterios_fase3(_criterios_from_hierarquizacao(hierarq))
        if len(criterios) < 2:
            raise DemandaValidationError(
                "A hierarquização deve possuir ao menos dois critérios.",
                field="hierarquizacao_id",
            )
        if int(atual.get("total_respostas") or 0) > 0 and criterios != atual.get("criterios"):
            raise DemandaValidationError("A matriz não pode mudar após o recebimento de respostas.", field="criterios")
        origem_alterada = str(atual.get("hierarquizacao_id") or "") != str(payload.hierarquizacao_id)
        if origem_alterada and int(atual.get("total_respostas") or 0) > 0:
            raise DemandaValidationError(
                "A hierarquização não pode ser alterada após o recebimento de respostas.",
                field="hierarquizacao_id",
            )
        outro_ambiente = repo.get_ambiente_by_hierarquizacao(payload.hierarquizacao_id)
        if (
            origem_alterada
            and outro_ambiente
            and outro_ambiente.get("status") == "ativa"
            and str(outro_ambiente.get("id")) != str(ambiente_id)
        ):
            raise DemandaValidationError(
                "A hierarquização selecionada já possui outro julgamento aberto.",
                field="hierarquizacao_id",
            )
        data.update(
            {
                "hierarquizacao_id": str(payload.hierarquizacao_id),
                "hierarquizacao_codigo": hierarq.get("codigo"),
                "config_tipo": None,
                "config_id": None,
                "config_avulsa_id": None,
                "config_portfolio_id": None,
                "config_codigo": None,
                "config_nome": None,
                "criterios": criterios,
                "n_criterios": len(_criterio_nomes(criterios)),
            }
        )
    elif payload.matriz_premissas_criterios is not None:
        if atual.get("hierarquizacao_id"):
            raise DemandaValidationError("A matriz deve ser definida no cadastro da hierarquização.", field="matriz_premissas_criterios")
        criterios = matrizes_criterios.criterios_fase3(payload.matriz_premissas_criterios)
        if len(criterios) < 2:
            raise DemandaValidationError(
                "A matriz deve possuir ao menos dois critérios.", field="criterios"
            )
        if int(atual.get("total_respostas") or 0) > 0:
            raise DemandaValidationError(
                "A matriz não pode ser alterada após o recebimento de respostas.",
                field="criterios",
            )
        data.update({"criterios": criterios, "n_criterios": len(_criterio_nomes(criterios))})
    elif payload.config_tipo is not None and payload.config_id is not None:
        if payload.config_tipo not in {"avulsa", "portfolio"}:
            raise DemandaValidationError("Origem de configuração inválida.", field="config_tipo")
        config = config_repo.get_by_id(payload.config_tipo, payload.config_id)
        if not config:
            raise DemandaValidationError("Configuração multicritério não encontrada.", field="config_id")
        criterios = matrizes_criterios.criterios_fase3(config.get("criterios") or [])
        if len(criterios) < 2:
            raise DemandaValidationError(
                "A configuração deve possuir ao menos dois critérios.", field="config_id"
            )
        origem_alterada = (
            atual.get("config_tipo") != payload.config_tipo
            or str(atual.get("config_id") or "") != str(payload.config_id)
        )
        if origem_alterada and int(atual.get("total_respostas") or 0) > 0:
            raise DemandaValidationError(
                "A hierarquização não pode ser alterada após o recebimento de respostas.",
                field="config_id",
            )
        outro_ambiente = repo.get_active_ambiente_by_config(payload.config_tipo, payload.config_id)
        if origem_alterada and outro_ambiente and str(outro_ambiente.get("id")) != str(ambiente_id):
            raise DemandaValidationError(
                "A configuração selecionada já possui outro julgamento aberto.",
                field="config_id",
            )
        data.update(
            {
                "hierarquizacao_id": str(config["hierarquizacao_id"]) if config.get("hierarquizacao_id") else None,
                "hierarquizacao_codigo": None,
                "config_tipo": payload.config_tipo,
                "config_id": str(payload.config_id),
                "config_avulsa_id": str(payload.config_id) if payload.config_tipo == "avulsa" else None,
                "config_portfolio_id": str(payload.config_id) if payload.config_tipo == "portfolio" else None,
                "config_codigo": config.get("codigo"),
                "config_nome": config.get("nome"),
                "criterios": criterios,
                "n_criterios": len(_criterio_nomes(criterios)),
            }
        )
    if payload.convites is not None:
        nomes_atuais = {str(c.get("email", "")).strip().lower(): c.get("nome") for c in atual.get("convites", [])}
        convites = [{"email": str(item.email).strip().lower(),
                    "nome": ((item.nome or "").strip() or None) if "nome" in item.model_fields_set
                    else nomes_atuais.get(str(item.email).strip().lower())} for item in payload.convites]
        anteriores = {c["email"].strip().lower(): c for c in atual.get("convites", [])}
        for convite, item in zip(convites, payload.convites):
            anterior = anteriores.get(convite["email"], {})
            instituicao = item.instituicao if "instituicao" in item.model_fields_set else anterior.get("instituicao")
            if instituicao and instituicao.strip():
                convite["instituicao"] = instituicao.strip()
            dimensoes = item.dimensoes if "dimensoes" in item.model_fields_set else anterior.get("dimensoes")
            if dimensoes is not None:
                convite["dimensoes"] = [d.strip() for d in dimensoes]
        _validar_dimensoes(convites, atual.get("criterios") or [], atual.get("modo_comparacao", "todos"))
        respostas = repo.list_respostas(ambiente_id)
        proposto = {**atual, "convites": convites}
        for resposta in respostas:
            if (resposta.get("estatisticas") or {}).get("exogeno"):
                continue
            email = resposta["email"].strip().lower()
            if email not in {c["email"] for c in convites} or _criterios_convidado(proposto, email) != _criterios_resposta(atual, resposta):
                raise DemandaValidationError(
                    "Não é possível remover ou mudar o recorte de quem já iniciou uma resposta. Crie outro julgamento.",
                    field="convites",
                )
        emails = [item["email"] for item in convites]
        if len(set(emails)) != len(emails):
            raise DemandaValidationError("Há e-mails duplicados.", field="convites")
        data["convites"] = convites
    if payload.valido_ate is not None:
        limite = payload.valido_ate
        if limite.tzinfo is None:
            limite = limite.replace(tzinfo=timezone.utc)
        if _mesmo_instante(limite, atual.get("valido_ate")) and not payload.reabrir:
            pass
        elif limite <= datetime.now(timezone.utc):
            raise DemandaValidationError(
                f"O prazo deve ser futuro: a data limite informada ({limite.astimezone(_TZ_SP).strftime('%d/%m/%Y')}) já passou.",
                field="valido_ate",
                sugestao="Informe no campo \"Data limite\" uma data posterior a hoje e salve novamente. "
                         "Se a coleta já estiver encerrada, a nova data reabre o julgamento.",
            )
        else:
            data["valido_ate"] = limite
    if payload.reabrir:
        origem = {**atual, **data}
        def mesma_origem(outro: dict[str, Any]) -> bool:
            if origem.get("matriz_id"):
                return str(outro.get("matriz_id")) == str(origem["matriz_id"])
            superficie = superficie_ahp.superficie_id(origem)
            if superficie:
                return superficie_ahp.superficie_id(outro) == superficie
            if superficie_ahp.superficie_id(outro):
                return False
            if origem.get("config_id"):
                return (outro.get("config_tipo") == origem.get("config_tipo")
                        and str(outro.get("config_id")) == str(origem["config_id"]))
            return bool(origem.get("hierarquizacao_id")) and str(outro.get("hierarquizacao_id")) == str(origem["hierarquizacao_id"])
        if any(str(outro["id"]) != str(ambiente_id) and outro.get("status") == "ativa" and mesma_origem(outro)
               for outro in repo.list_ambientes()):
            raise DemandaValidationError("Já existe outro julgamento aberto para esta origem. Encerre-o antes de reabrir este julgamento.", field="status")
    mensagem_recebida = data.get("email_mensagem")
    if mensagem_recebida is None:
        base_padrao = base_mensagem_padrao(atual) if {"valido_ate", "nome", "criterios"} & data.keys() else None
    else:
        base_padrao = base_mensagem_padrao({**atual, "email_mensagem": mensagem_recebida})
    if base_padrao is not None:
        data["email_mensagem"] = _mensagem_email_padrao({**atual, **data}, base_url=base_url or base_padrao)
    if versao_lista is not None:
        atualizado = repo.update_ambiente(ambiente_id, data, atualizado_em_esperado=versao_lista)
        if not atualizado:
            raise DemandaValidationError(mensagem_conflito, field="convites")
    else:
        atualizado = repo.update_ambiente(ambiente_id, data)
    if not atualizado:
        raise DemandaValidationError("Julgamento não encontrado.", field="julgamento_id")
    atualizado.setdefault("matriz_nome", atual.get("matriz_nome"))
    atualizado.setdefault("matriz_contexto", atual.get("matriz_contexto"))
    atualizado.setdefault("analise_exibida", atual.get("analise_exibida"))
    if "convites" in data:
        novos = {c["email"].strip().lower(): c for c in data["convites"]}
        for anterior in atual.get("convites") or []:
            email = anterior["email"].strip().lower()
            if email not in novos or anterior.get("dimensoes") != novos[email].get("dimensoes"):
                convites_repo.revogar(ambiente_id, email)
    atualizado["total_respostas"] = sum(1 for r in repo.list_respostas(ambiente_id) if r.get("status", "enviada") == "enviada")
    if payload.hierarquizacao_id is not None and not superficie_vinculada:
        atualizado["hierarquizacao_nome"] = hierarq.get("nome")
    return _ambiente_to_response(atualizado, base_url=base_url, gestao=True)


def excluir_ambiente(ambiente_id: str) -> None:
    if not repo.delete_ambiente(ambiente_id):
        raise DemandaValidationError("Julgamento não encontrado.", field="julgamento_id")


def listar_ambientes_hierarquizacao(
    hierarq_id: UUID, *, base_url: str = "", gestao: bool = False
) -> list[AmbienteColaborativoResponseSchema]:
    """Lista o histórico completo de julgamentos colaborativos da hierarquização."""
    _carregar_hierarquizacao(hierarq_id)
    return [
        _ambiente_to_response(row, base_url=base_url, gestao=gestao)
        for row in repo.list_ambientes_by_hierarquizacao(hierarq_id)
    ]


def obter_modelo_formulario_pli() -> dict[str, Any]:
    """Simulação pública com comparações dentro das dimensões da matriz oficial do PLI."""
    from openpyxl import load_workbook

    arquivo = Path(__file__).with_name("dados") / "Matriz_Criterios_Premissas_PLI.xlsx"
    with arquivo.open("rb") as stream:
        workbook = load_workbook(stream, read_only=True, data_only=True)
        try:
            dimensoes = {
                nome: {"codigo": str(codigo), "nome": nome, "criterios": []}
                for codigo, nome, *_ in workbook["Dimensões de Critérios"].iter_rows(min_row=2, values_only=True)
                if codigo is not None and nome
            }
            matriz = workbook["Matriz Crit Premissas v3"].values
            colunas = next(matriz)
            criterios = [
                dict(zip(colunas, linha, strict=True)) for linha in matriz if any(linha)
            ]
        finally:
            workbook.close()
    premissas = {}
    for criterio in criterios:
        nome = criterio["Critério"]
        dimensao = criterio["Dimensão"]
        if not nome or nome in premissas or dimensao not in dimensoes or not criterio["Premissa"]:
            raise DemandaValidationError(
                f"Confira o nome, a dimensão e a premissa do critério “{nome}” na matriz PLI.",
                field="criterios",
            )
        dimensoes[dimensao]["criterios"].append(nome)
        premissas[nome] = criterio["Premissa"]
    grupos = _grupos_comparacao(criterios)
    if not any(len(indices) > 1 for indices in grupos.values()):
        raise DemandaValidationError("A matriz do PLI precisa ter ao menos uma dimensão com dois critérios.", field="criterios")
    return {
        "escopo": "Hierarquização da carteira de projetos e ações — PLI-SP 2050",
        "objetivo": (
            f"Simular a comparação dos critérios do PLI-SP 2050 dentro de cada uma das {len(dimensoes)} dimensões, "
            "sem gravação de respostas nem aplicação dos pesos às hierarquizações."
        ),
        "criterios": list(premissas),
        "modo_comparacao": "por_grupo",
        "grupos_comparacao": grupos,
        "dimensoes": list(dimensoes.values()),
        "premissas": premissas,
        "contextualizacao": contexto_julgamento_ahp.contextualizacao_formulario(
            {"matriz_nome": "PLI-SP 2050"}, criterios, grupos_comparacao=grupos
        ),
        "valido_ate": None,
        "status": "ativa",
        "email_autorizado": True,
    }


def obter_ambiente_publico(
    token: str, email: str | None = None, token_acesso: str | None = None,
    *, sessao_inscricao: str | None = None,
) -> AmbientePublicoSchema:
    """Metadados públicos do ambiente (sem matriz de respostas de terceiros)."""
    row = repo.get_ambiente_by_token(token)
    if not row:
        raise DemandaValidationError("Link de preenchimento inválido ou expirado.", field="token")

    autorizado = email is not None
    if email is not None:
        _validar_email_token(row, email, token_acesso, sessao_inscricao)
    criterios_snapshot = row.get("criterios") or []
    if not autorizado:
        criterios_atribuidos = []
    elif criterios_snapshot:
        criterios_atribuidos = _criterios_convidado(row, email)
    else:
        hierarq = _carregar_hierarquizacao(row["hierarquizacao_id"])
        criterios_atribuidos = _criterios_from_hierarquizacao(hierarq)
    criterios = _criterio_nomes(criterios_atribuidos)
    modo_comparacao = row.get("modo_comparacao", "todos")
    grupos_comparacao = _grupos_comparacao(criterios_atribuidos) if modo_comparacao in {"por_grupo", "duas_etapas"} else {}
    dimensoes_comparacao = list(grupos_comparacao) if modo_comparacao == "duas_etapas" else []
    dimensoes_associadas = bool(email and associacao_dimensoes_ahp.vinculo(row, email.strip().lower()))

    valido_ate = row.get("valido_ate")
    if isinstance(valido_ate, datetime) and valido_ate.tzinfo is None:
        valido_ate = valido_ate.replace(tzinfo=timezone.utc)

    status = row["status"]
    if status == "ativa" and _prazo_encerrado(row):
        status = "encerrada"

    if row.get("matriz_id"):
        matriz = row.get("matriz_nome")
        objetivo = (
            "Avaliar a importância relativa das dimensões da matriz."
            if modo_comparacao == "dimensoes" else (row.get("matriz_contexto") or {}).get("objetivo")
        )
        return AmbientePublicoSchema(
            token=token, escopo=matriz,
            objetivo=objetivo if isinstance(objetivo, str) and objetivo.strip() else "Avaliar a importância relativa dos critérios da matriz de critérios e premissas.",
            criterios=criterios, valido_ate=_iso(valido_ate) or "", status=status,
            modo_comparacao=modo_comparacao,
            grupos_comparacao=grupos_comparacao,
            dimensoes_comparacao=dimensoes_comparacao,
            dimensoes_associadas=dimensoes_associadas,
            email_autorizado=autorizado,
            contextualizacao=contexto_julgamento_ahp.contextualizacao_formulario(row, criterios_atribuidos, grupos_comparacao=grupos_comparacao),
        )
    # Contexto dos registros anteriores à migração.
    try:
        hierarq = _carregar_hierarquizacao(row["hierarquizacao_id"])
        escopo = hierarq.get("nome") or hierarq.get("codigo")
        objetivo = hierarq.get("objetivo")
        if not objetivo or not objetivo.strip():
            tipo = TIPO_DEMANDA_ID_TO_COD.get(hierarq.get("tipo_demanda_id"))
            demandas = f"os {tipo}s" if tipo else "as demandas"
            objetivo = (
                f"Hierarquizar {demandas} quanto à favorabilidade à sua implantação "
                "ou execução, com base nos critérios definidos para esta análise, "
                "para subsidiar a definição de prioridades."
            )
    except DemandaValidationError:
        escopo = None
        objetivo = None

    return AmbientePublicoSchema(
        token=token,
        escopo=escopo,
        objetivo=objetivo,
        criterios=criterios,
        modo_comparacao=modo_comparacao,
        grupos_comparacao=grupos_comparacao,
        dimensoes_comparacao=dimensoes_comparacao,
        dimensoes_associadas=dimensoes_associadas,
        valido_ate=_iso(valido_ate) or "",
        status=status,
        email_autorizado=autorizado,
        contextualizacao=contexto_julgamento_ahp.contextualizacao_formulario(
            {**row, "hierarquizacao_nome": escopo}, criterios_atribuidos, grupos_comparacao=grupos_comparacao,
        ),
    )


def _validar_ambiente_ativo(row: dict[str, Any]) -> None:
    if row.get("status") != "ativa":
        raise DemandaValidationError(
            "Este ambiente de preenchimento não está mais ativo.", field="status"
        )
    if _prazo_encerrado(row):
        raise DemandaValidationError(
            "O prazo de preenchimento foi encerrado. Não é mais possível iniciar, salvar ou enviar respostas.",
            field="valido_ate",
        )
    _exigir_criterios_julgamento(row)


def _validar_matriz_pareada(matriz: list[list[float]], n: int) -> None:
    if len(matriz) != n or any(len(linha) != n for linha in matriz):
        raise DemandaValidationError(
            f"A matriz deve ser {n}×{n} para os critérios deste convite.",
            field="matriz_comparacao",
        )
    for i in range(n):
        for j in range(n):
            valor = matriz[i][j]
            if valor is None or not math.isfinite(valor) or valor <= 0:
                raise DemandaValidationError(
                    "Todos os valores da matriz devem ser positivos e finitos.",
                    field="matriz_comparacao",
                )
            if i == j and not math.isclose(valor, 1.0, rel_tol=0.0, abs_tol=1e-9):
                raise DemandaValidationError(
                    "A diagonal principal da matriz deve ser igual a 1.",
                    field="matriz_comparacao",
                )
            if i < j and (matriz[j][i] is None or not math.isclose(
                valor * matriz[j][i], 1.0, rel_tol=1e-6, abs_tol=1e-6
            )):
                raise DemandaValidationError(
                    "A matriz deve ser recíproca: a comparação inversa deve ser 1/valor.",
                    field="matriz_comparacao",
                )


def _submatriz(matriz, indices):
    return [[matriz[i][j] for j in indices] for i in indices]


def _validar_matriz_rascunho(matriz, n):
    if len(matriz) != n or any(len(linha) != n for linha in matriz):
        raise DemandaValidationError(f"A matriz deve ser {n}×{n} para este convite.", field="matriz_comparacao")
    if any((valor is None) != (matriz[j][i] is None) for i, linha in enumerate(matriz) for j, valor in enumerate(linha)):
        raise DemandaValidationError("Os pares do rascunho devem ser recíprocos.", field="matriz_comparacao")
    preenchida = [[1.0 if valor is None and i != j else valor for j, valor in enumerate(linha)]
                  for i, linha in enumerate(matriz)]
    _validar_matriz_pareada(preenchida, n)


def _validar_comparacao_por_grupo(matriz, criterios, *, rascunho=False):
    n = len(criterios)
    if len(matriz) != n or any(len(linha) != n for linha in matriz):
        raise DemandaValidationError(f"A matriz deve ser {n}×{n} para os critérios deste convite.", field="matriz_comparacao")
    dimensoes = [_dimensao(criterio) for criterio in criterios]
    if any(valor is not None and dimensoes[i] != dimensoes[j]
           for i, linha in enumerate(matriz) for j, valor in enumerate(linha)):
        raise DemandaValidationError("A resposta contém comparações entre grupos diferentes.", field="matriz_comparacao")
    resultados = {}
    for grupo, indices in _grupos_comparacao(criterios).items():
        bloco = _submatriz(matriz, indices)
        if rascunho:
            _validar_matriz_rascunho(bloco, len(indices))
            continue
        if any(valor is None for linha in bloco for valor in linha):
            raise DemandaValidationError(f"Preencha todos os pares do grupo {grupo} antes de enviar.", field="matriz_comparacao")
        _validar_matriz_pareada(bloco, len(indices))
        resultado = ahp_engine.analyze_matrix(bloco)
        if not math.isfinite(resultado["CR"]) or resultado["CR"] >= 0.10:
            raise DemandaValidationError(
                f"Revise a dimensão {grupo}: RC = {resultado['CR']:.4f} (necessário RC < 0,10).",
                field="razao_consistencia",
            )
        resultados[grupo] = {**resultado, "criterios": _criterio_nomes([criterios[i] for i in indices])}
    return resultados


def _matriz_inicial_resposta(ambiente, n):
    por_grupo = ambiente.get("modo_comparacao") in {"por_grupo", "duas_etapas"}
    return [[1.0 if i == j or not por_grupo else None for j in range(n)] for i in range(n)]


def iniciar_resposta(token: str, payload: RespostaColaborativaInicioSchema, *, sessao_inscricao: str | None = None) -> RespostaColaborativaResponseSchema:
    """Cria ou recupera o preenchimento persistente assim que o formulário é liberado."""
    ambiente = repo.get_ambiente_by_token(token)
    if not ambiente:
        raise DemandaValidationError("Ambiente não encontrado.", field="token")
    ident = payload.identificacao
    email = str(ident.email).strip().lower()
    inscricao = _validar_email_token(ambiente, email, payload.token_acesso, sessao_inscricao)
    existente = repo.get_resposta_by_ambiente_email(str(ambiente["id"]), email)
    if existente:
        resposta = _resposta_to_response(existente)
        if associacao_dimensoes_ahp.vinculo(ambiente, email):
            return _resposta_sem_dimensoes_associadas(resposta)
        return resposta
    n = len(_criterios_convidado(ambiente, email))
    inserted = repo.insert_resposta({
        "ambiente_id": str(ambiente["id"]),
        **({"inscricao_id": inscricao["id"]} if inscricao else {}),
        "nome_completo": inscricao["nome_completo"] if inscricao else ident.nome_completo.strip(),
        "email": email,
        "instituicao": inscricao["instituicao"] if inscricao else ident.instituicao.strip(),
        "matriz_comparacao": _matriz_inicial_resposta(ambiente, n),
        "consistente": False,
        "status": "em_preenchimento",
        "estatisticas": _estatisticas_recorte(ambiente, email, None),
        "enviado_em": None,
    })
    if not inserted:
        _validar_ambiente_ativo(ambiente)
        inserted = repo.get_resposta_by_ambiente_email(str(ambiente["id"]), email)
    if not inserted:
        raise DemandaValidationError("Não foi possível iniciar a resposta. Recarregue o formulário.", field="resposta")
    return _resposta_to_response(inserted)


def _gravar_rascunho_versionado(resposta, dados, versao):
    if not resposta or versao is None or versao != resposta.get("atualizado_em"):
        raise DemandaValidationError("O rascunho foi atualizado. Recarregue o formulário para continuar.", field="versao")
    liberar_vaga = bool(resposta.get("inscricao_id")) and dados.get("status") == "enviada"
    updated = repo.update_resposta_progresso(
        str(resposta["id"]), dados, versao=versao, liberar_vaga=liberar_vaga,
    )
    if not updated:
        ambiente = repo.get_ambiente_by_id(str(resposta["ambiente_id"]))
        if ambiente:
            _validar_ambiente_ativo(ambiente)
        raise DemandaValidationError("O rascunho foi atualizado ou já enviado. Recarregue o formulário.", field="versao")
    return _resposta_to_response(updated)


def reiniciar_resposta(token: str, payload: RespostaColaborativaReinicioSchema, *,
                       sessao_inscricao: str | None = None) -> RespostaColaborativaResponseSchema:
    ambiente = repo.get_ambiente_by_token(token)
    if not ambiente:
        raise DemandaValidationError("Ambiente não encontrado.", field="token")
    email = payload.email.strip().lower()
    _validar_email_token(ambiente, email, payload.token_acesso, sessao_inscricao)
    resposta = repo.get_resposta_by_ambiente_email(str(ambiente["id"]), email)
    if not resposta or resposta.get("status") != "em_preenchimento":
        raise DemandaValidationError("Somente um julgamento em preenchimento pode ser reiniciado.", field="status")
    criterios = _criterios_convidado(ambiente, email)
    return _gravar_rascunho_versionado(resposta, {
        "matriz_comparacao": _matriz_inicial_resposta(ambiente, len(criterios)),
        "estatisticas": _estatisticas_recorte(ambiente, email, None),
        "lambda_max": None,
        "indice_consistencia": None,
        "indice_aleatorio": None,
        "razao_consistencia": None,
        "consistente": False,
    }, payload.versao)


def _salvar_progresso_duas_etapas(ambiente, resposta, criterios, payload):
    anteriores = resposta.get("estatisticas") or {}
    primeira = anteriores.get("julgamento_dimensoes") or {}
    matriz = payload.matriz_comparacao
    associada = associacao_dimensoes_ahp.vinculo(ambiente, payload.email.strip().lower())
    if associada and (payload.etapa == "dimensoes" or payload.concluir_etapa):
        raise DemandaValidationError("As dimensões já foram validadas pelo gestor. Preencha somente os critérios.", field="etapa")
    if payload.etapa == "dimensoes":
        dimensoes = list(_grupos_comparacao(criterios))
        resultado = primeira.get("resultado") if primeira.get("matriz") == matriz else None
        if payload.concluir_etapa and resultado is None:
            if any(valor is None for linha in matriz for valor in linha):
                raise DemandaValidationError("Responda a todos os pares de dimensões para avançar.", field="matriz_comparacao")
            _validar_matriz_pareada(matriz, len(dimensoes))
            resultado = ahp_engine.analyze_matrix(matriz)
            if not math.isfinite(resultado["CR"]) or resultado["CR"] >= 0.10:
                raise DemandaValidationError(
                    f"Revise as comparações entre dimensões. RC = {resultado['CR']:.4f} e deve ser inferior a 0,10.",
                    field="razao_consistencia",
                )
        elif resultado is None:
            _validar_matriz_rascunho(matriz, len(dimensoes))
        primeira = {
            "dimensoes": dimensoes, "matriz": matriz, "resultado": resultado,
            "revisoes_por_par": (payload.estatisticas or {}).get("revisoes_por_par") or {},
        }
        dados = {"estatisticas": {**anteriores, "julgamento_dimensoes": primeira}}
        if (payload.estatisticas or {}).get("duracao_ms") is not None:
            dados["estatisticas"]["duracao_ms"] = payload.estatisticas["duracao_ms"]
    else:
        if payload.concluir_etapa or (not associada and not primeira.get("resultado")):
            raise DemandaValidationError("Conclua a etapa das dimensões para preencher os critérios.", field="etapa")
        _validar_comparacao_por_grupo(matriz, criterios, rascunho=True)
        estatisticas = _estatisticas_recorte(ambiente, payload.email, payload.estatisticas)
        if not associada:
            estatisticas["julgamento_dimensoes"] = primeira
        dados = {
            "matriz_comparacao": matriz,
            "estatisticas": estatisticas,
        }
    return _gravar_rascunho_versionado(resposta, dados, payload.versao)


def salvar_progresso_resposta(token: str, payload: RespostaColaborativaProgressoSchema, *, sessao_inscricao: str | None = None) -> RespostaColaborativaResponseSchema:
    ambiente = repo.get_ambiente_by_token(token)
    if not ambiente:
        raise DemandaValidationError("Ambiente não encontrado.", field="token")
    email = payload.email.strip().lower()
    _validar_email_token(ambiente, email, payload.token_acesso, sessao_inscricao)
    resposta = repo.get_resposta_by_ambiente_email(str(ambiente["id"]), email)
    if not resposta:
        raise DemandaValidationError("Inicie o preenchimento antes de salvar o progresso.", field="email")
    if resposta.get("status", "enviada") == "enviada":
        raise DemandaValidationError("Esta resposta já foi enviada.", field="status")
    criterios = _criterios_convidado(ambiente, email)
    if ambiente.get("modo_comparacao") == "duas_etapas":
        return _salvar_progresso_duas_etapas(ambiente, resposta, criterios, payload)
    if payload.etapa != "criterios" or payload.concluir_etapa:
        raise DemandaValidationError("Este julgamento é respondido em uma etapa.", field="etapa")
    if ambiente.get("modo_comparacao") == "por_grupo":
        _validar_comparacao_por_grupo(payload.matriz_comparacao, criterios, rascunho=True)
    else:
        _validar_matriz_pareada(payload.matriz_comparacao, len(criterios))
    dados = {
        "matriz_comparacao": payload.matriz_comparacao,
        "estatisticas": _estatisticas_recorte(ambiente, email, payload.estatisticas),
    }
    if payload.versao is not None:
        return _gravar_rascunho_versionado(resposta, dados, payload.versao)
    updated = repo.update_resposta_progresso(str(resposta["id"]), dados)
    if not updated:
        _validar_ambiente_ativo(ambiente)
        raise DemandaValidationError("O rascunho foi atualizado ou já enviado. Recarregue o formulário.", field="versao")
    return _resposta_to_response(updated)


def _resposta_sem_dimensoes_associadas(resposta: RespostaColaborativaResponseSchema) -> RespostaColaborativaResponseSchema:
    # O link público usa a inscrição. As comparações antigas ficam na resposta oficial e na apuração restrita.
    estatisticas = {chave: valor for chave, valor in (resposta.estatisticas or {}).items()
                    if chave not in {"julgamento_dimensoes", "pesos_globais_individuais"}}
    return resposta.model_copy(update={"estatisticas": estatisticas, "razao_consistencia": None})


def registrar_resposta(token: str, payload: RespostaColaborativaCreateSchema, *, sessao_inscricao: str | None = None) -> RespostaColaborativaResponseSchema:
    """Registra resposta colaborativa após validar e-mail, matriz e RC < 0,10."""
    row = repo.get_ambiente_by_token(token)
    if not row:
        raise DemandaValidationError("Ambiente não encontrado.", field="token")
    ident: IdentificacaoColaboradorSchema = payload.identificacao
    email = str(ident.email).strip().lower()
    inscricao = _validar_email_token(row, email, payload.token_acesso, sessao_inscricao)

    existente = repo.get_resposta_by_ambiente_email(str(row["id"]), email)
    if existente and existente.get("status", "enviada") == "enviada":
        raise DemandaValidationError("Já existe uma resposta enviada para este e-mail.", field="email")

    criterios_snapshot = row.get("criterios") or []
    if criterios_snapshot:
        criterios_lista = _criterios_convidado(row, email)
    else:
        hierarq = _carregar_hierarquizacao(row["hierarquizacao_id"])
        criterios_lista = _criterios_from_hierarquizacao(hierarq)

    matriz = payload.matriz_comparacao
    estatisticas = _estatisticas_recorte(row, email, payload.estatisticas)
    duas_etapas = row.get("modo_comparacao") == "duas_etapas"
    vinculo = associacao_dimensoes_ahp.vinculo(row, email)
    if duas_etapas:
        primeira = ((existente or {}).get("estatisticas") or {}).get("julgamento_dimensoes") or {}
        if not vinculo and not primeira.get("resultado"):
            raise DemandaValidationError("Conclua e valide a etapa das dimensões antes de enviar.", field="etapa")
    if row.get("modo_comparacao") == "por_grupo" or duas_etapas:
        resultados = _validar_comparacao_por_grupo(matriz, criterios_lista)
        resultado = {}
        rc = max(float(item["CR"]) for item in resultados.values())
        estatisticas["resultados_por_grupo"] = resultados
        if duas_etapas:
            if vinculo:
                primeira = associacao_dimensoes_ahp.dimensoes_para_envio(vinculo, email, list(_grupos_comparacao(criterios_lista)))
            estatisticas["julgamento_dimensoes"] = primeira
            pesos_dimensoes = dict(zip(primeira["dimensoes"], primeira["resultado"]["weights"], strict=True))
            globais = [0.0] * len(criterios_lista)
            for nome, indices in _grupos_comparacao(criterios_lista).items():
                for i, peso in zip(indices, resultados[nome]["weights"], strict=True):
                    globais[i] = pesos_dimensoes[nome] * peso
            estatisticas["pesos_globais_individuais"] = globais
            rc = max(rc, primeira["resultado"]["CR"])
    else:
        _validar_matriz_pareada(matriz, len(criterios_lista))
        resultado = ahp_engine.analyze_matrix(matriz)
        rc = float(resultado["CR"])
        if rc >= 0.10:
            raise DemandaValidationError(
                f"Resposta rejeitada: RC = {rc:.4f} (necessário RC < 0,10). "
                "Revise as comparações antes de enviar.",
                field="razao_consistencia",
            )

    dados_resposta = {
            "ambiente_id": str(row["id"]),
            "nome_completo": inscricao["nome_completo"] if inscricao else ident.nome_completo.strip(),
            "email": email,
            "instituicao": inscricao["instituicao"] if inscricao else ident.instituicao.strip(),
            "matriz_comparacao": matriz,
            "lambda_max": resultado.get("lambdaMax"),
            "indice_consistencia": resultado.get("CI"),
            "indice_aleatorio": resultado.get("RI"),
            "razao_consistencia": rc,
            "consistente": True,
            "status": "enviada",
            "estatisticas": estatisticas,
            "enviado_em": datetime.now(timezone.utc),
        }
    if duas_etapas or payload.versao is not None:
        resposta = _gravar_rascunho_versionado(existente, dados_resposta, payload.versao)
        return _resposta_sem_dimensoes_associadas(resposta) if vinculo else resposta
    inserted = repo.update_resposta_progresso(str(existente["id"]), dados_resposta) if existente else repo.insert_resposta(dados_resposta)
    if not inserted:
        _validar_ambiente_ativo(ambiente)
        raise DemandaValidationError(
            "Já existe uma resposta registrada para este e-mail.", field="email"
        )
    return _resposta_to_response(inserted)


def listar_respostas(ambiente_id: str) -> list[RespostaColaborativaResponseSchema]:
    """Lista respostas de um ambiente colaborativo."""
    amb = repo.get_ambiente_by_id(ambiente_id)
    if not amb:
        raise DemandaValidationError("Ambiente não encontrado.", field="ambiente_id")
    return [_resposta_to_response(r) for r in repo.list_respostas(ambiente_id)]


def listar_respostas_central() -> list[dict[str, Any]]:
    """Lista todas as respostas com a procedência do ambiente e da hierarquização."""
    return [
        {
            **_resposta_to_response(row).model_dump(),
            "hierarquizacao_id": str(row["hierarquizacao_id"]) if row.get("hierarquizacao_id") else None,
            "hierarquizacao_codigo": row.get("hierarquizacao_codigo") or "",
            "matriz_id": str(row["matriz_id"]) if row.get("matriz_id") else None,
            "matriz_nome": row.get("matriz_nome"),
            "hierarquizacao_nome": row.get("hierarquizacao_nome"),
            "criterios": _criterios_resposta(row, row),
            "token": "",
            "config_tipo": row.get("config_tipo"),
            "config_id": str(row["config_id"]) if row.get("config_id") else None,
            "config_codigo": row.get("config_codigo"),
            "config_nome": row.get("config_nome"),
        }
        for row in repo.list_respostas_central()
    ]


def atualizar_resposta(
    resposta_id: str, payload: RespostaColaborativaUpdateSchema
) -> RespostaColaborativaResponseSchema:
    data = payload.model_dump(exclude_none=True)
    for field in ("nome_completo", "email", "instituicao"):
        if field in data:
            data[field] = str(data[field]).strip()
    if "email" in data:
        data["email"] = data["email"].lower()
    atualizado = repo.update_resposta(resposta_id, data)
    if not atualizado:
        raise DemandaValidationError("Resposta não encontrada.", field="resposta_id")
    return _resposta_to_response(atualizado)


def excluir_resposta(resposta_id: str) -> None:
    if not repo.delete_resposta(resposta_id):
        raise DemandaValidationError("Resposta não encontrada.", field="resposta_id")


def _dimensao_comum(matrizes: list[list[list[float]]]) -> int:
    if not matrizes:
        raise DemandaValidationError("Não há matrizes para consolidar.", field="respostas")
    n = len(matrizes[0])
    for m in matrizes:
        if len(m) != n or any(len(linha) != n for linha in m):
            raise DemandaValidationError(
                "As respostas possuem matrizes de dimensões diferentes.",
                field="respostas",
            )
    return n


def media_aritmetica_matrizes(matrizes: list[list[list[float]]]) -> list[list[float]]:
    """Agrega matrizes pareadas pela média aritmética do triângulo superior (AIJ).

    O triângulo inferior recebe o recíproco, de modo que a matriz do grupo
    permanece recíproca; a diagonal é 1.
    """
    n = _dimensao_comum(matrizes)
    k = len(matrizes)
    consolidada = [[1.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            soma = 0.0
            for m in matrizes:
                valor = float(m[i][j])
                if valor <= 0:
                    raise DemandaValidationError(
                        "Há valores inválidos (≤ 0) nas matrizes enviadas.",
                        field="respostas",
                    )
                soma += valor
            consolidada[i][j] = soma / k
            consolidada[j][i] = 1 / consolidada[i][j]
    return consolidada


def media_geometrica_matrizes(matrizes: list[list[list[float]]]) -> list[list[float]]:
    """Agrega matrizes pareadas por média geométrica elemento a elemento (AIJ)."""
    n = _dimensao_comum(matrizes)
    k = len(matrizes)
    consolidada: list[list[float]] = []
    for i in range(n):
        linha: list[float] = []
        for j in range(n):
            soma_logs = 0.0
            for m in matrizes:
                valor = float(m[i][j])
                if valor <= 0:
                    raise DemandaValidationError(
                        "Há valores inválidos (≤ 0) nas matrizes enviadas.",
                        field="respostas",
                    )
                soma_logs += math.log(valor)
            linha.append(math.exp(soma_logs / k))
        consolidada.append(linha)
    return consolidada


def agregar_matrizes(matrizes: list[list[list[float]]], metodo: str) -> list[list[float]]:
    """Agrega as matrizes individuais pela medida de tendência central escolhida (AIJ).

    Aritmética, mediana e moda incidem sobre o triângulo superior; o inferior recebe o recíproco.
    """
    if metodo == "geometrica":
        return media_geometrica_matrizes(matrizes)
    if metodo == "aritmetica":
        return media_aritmetica_matrizes(matrizes)
    calcular = {"mediana": _mediana, "moda": _moda_para_matriz}.get(metodo)
    if calcular is None:
        raise DemandaValidationError("Medida de agregação inválida.", field="metodo_agregacao")
    n = _dimensao_comum(matrizes)
    consolidada = [[1.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            consolidada[i][j] = calcular([float(m[i][j]) for m in matrizes])
            consolidada[j][i] = 1 / consolidada[i][j]
    return consolidada


def _analise_response(row: dict[str, Any]) -> AnaliseColaborativaResponseSchema:
    pareada = row["metodo_agregacao"] not in {METODO_PESOS_GLOBAIS, METODO_PRIORIDADES_INDIVIDUAIS}
    return AnaliseColaborativaResponseSchema(
        id=str(row["id"]), ambiente_id=str(row["ambiente_id"]), codigo=row["codigo"], nome=row["nome"],
        descricao=row.get("descricao"), metodo_agregacao=row["metodo_agregacao"], rc_maximo=float(row["rc_maximo"]),
        excluir_inconsistentes=bool(row["excluir_inconsistentes"]), matriz_consolidada=row["matriz_consolidada"],
        pesos_consolidados=row["pesos_consolidados"], lambda_max=float(row["lambda_max"]) if pareada else None,
        indice_consistencia=float(row["indice_consistencia"]) if pareada else None,
        indice_aleatorio=float(row["indice_aleatorio"]) if pareada else None,
        razao_consistencia=float(row["razao_consistencia"]) if pareada else None, consistente=bool(row["consistente"]),
        estatisticas_analise=row.get("estatisticas_analise") or {}, status=row["status"],
        respostas_incluidas=int(row.get("respostas_incluidas") or 0), resposta_ids=list(row["resposta_ids"]) if row.get("resposta_ids") is not None else analise_repo.list_resposta_ids(str(row["id"])),
        criadoEm=_iso(row.get("criado_em")) or "", atualizadoEm=_iso(row.get("atualizado_em")) or "",
        homologadoEm=_iso(row.get("homologado_em")),
        parcial=bool(row.get("parcial")), base_pesos=row.get("base_pesos"),
        medida_tendencia_central=row.get("medida_tendencia_central"),
        respostas_recebidas=row.get("respostas_recebidas"), convidados=row.get("convidados"),
        calculado_em=_iso(row.get("calculado_em")), pesos_criterios=row.get("pesos_criterios") or [],
    )


def _modas(valores: list[float], *, casas: int = 4) -> list[float]:
    """Valor(es) mais frequente(s). Como os indices sao razoes (3, 1/3, 1,1667),
    a contagem usa o valor arredondado; sem repeticao alguma, a serie e amodal e
    a lista volta vazia."""
    contagem: dict[float, int] = {}
    for valor in valores:
        chave = round(float(valor), casas)
        contagem[chave] = contagem.get(chave, 0) + 1
    maior = max(contagem.values())
    if maior < 2:
        return []
    return sorted(chave for chave, vezes in contagem.items() if vezes == maior)


def _mediana(valores: list[float]) -> float:
    ordenados = sorted(valores)
    meio = len(ordenados) // 2
    if len(ordenados) % 2:
        return ordenados[meio]
    return (ordenados[meio - 1] + ordenados[meio]) / 2


def _moda_para_matriz(valores: list[float]) -> float:
    frequencias = Counter(valores)
    maior = max(frequencias.values())
    return _mediana([valor for valor, frequencia in frequencias.items() if frequencia == maior])


def _estatisticas_respostas(respostas: list[dict[str, Any]], criterios: list[str]) -> dict[str, Any]:
    """Estatisticas descritivas das respostas enviadas, na forma em que o espaco
    analitico as consome: um mesmo fato (julgador x par de criterios x indice
    atribuido) lido ora por par, ora por criterio.

    Cada valor vai rotulado com o julgador que o atribuiu (``pontos``), para que
    a interface possa identificar o discrepante; ``valores`` e mantido como lista
    numerica pura por compatibilidade com as analises ja gravadas.
    """
    individuais = []
    for resposta in respostas:
        resultado = ahp_engine.analyze_matrix(resposta["matriz_comparacao"])
        individuais.append({"resposta_id": str(resposta["id"]), "respondente": resposta["nome_completo"], "email": resposta["email"], "pesos": resultado["weights"], "rc": float(resultado["CR"])})

    def _pontos(valores: list[float]) -> list[dict[str, Any]]:
        return [{"resposta_id": individuais[k]["resposta_id"], "respondente": individuais[k]["respondente"], "valor": valor} for k, valor in enumerate(valores)]

    por_criterio = []
    for i, nome in enumerate(criterios):
        valores = [item["pesos"][i] for item in individuais]
        media = sum(valores) / len(valores)
        desvio = math.sqrt(sum((v - media) ** 2 for v in valores) / len(valores))
        por_criterio.append({
            "criterio": nome, "valores": valores, "pontos": _pontos(valores), "n": len(valores),
            "media": media, "mediana": _mediana(valores), "minimo": min(valores), "maximo": max(valores),
            "desvio": desvio, "cv": (desvio / media) if media else 0.0,
        })
    por_par = []
    for i in range(len(criterios)):
        for j in range(i + 1, len(criterios)):
            valores = [float(r["matriz_comparacao"][i][j]) for r in respostas]
            gm = math.exp(sum(math.log(v) for v in valores) / len(valores))
            dispersao = math.sqrt(sum((math.log(v) - math.log(gm)) ** 2 for v in valores) / len(valores))
            pontos = _pontos(valores)
            # Discrepante: maior afastamento da media geometrica em escala log,
            # que e a escala em que a razao de Saaty e simetrica (3 e 1/3 distam
            # o mesmo de 1).
            discrepante = max(pontos, key=lambda ponto: abs(math.log(ponto["valor"]) - math.log(gm))) if len(pontos) > 1 else None
            por_par.append({
                "i": i, "j": j, "criterio_a": criterios[i], "criterio_b": criterios[j],
                "valores": valores, "pontos": pontos, "n": len(valores),
                "media": sum(valores) / len(valores), "modas": _modas(valores),
                "media_geometrica": gm, "mediana": _mediana(valores),
                "minimo": min(valores), "maximo": max(valores), "dispersao_log": dispersao,
                "discrepante": discrepante["respondente"] if discrepante else None,
                "discrepante_valor": discrepante["valor"] if discrepante else None,
            })
    return {"individuais": individuais, "por_criterio": por_criterio, "por_par": por_par}


def criar_analise(ambiente_id: str, payload: AnaliseColaborativaCreateSchema, usuario_id: str | None = None) -> AnaliseColaborativaResponseSchema:
    ambiente = repo.get_ambiente_by_id(ambiente_id)
    if not ambiente:
        raise DemandaValidationError("Julgamento não encontrado.", field="ambiente_id")
    _exigir_criterios_julgamento(ambiente)
    respostas = [r for r in repo.list_respostas(ambiente_id) if r.get("status", "enviada") == "enviada"]
    if ambiente.get("modo_comparacao") == "duas_etapas":
        if payload.dimensao:
            raise DemandaValidationError("A consolidação em duas etapas considera a matriz inteira, sem recorte por dimensão.", field="dimensao")
        if payload.resposta_ids is not None:
            escolhidas = {str(v) for v in payload.resposta_ids}
            if not escolhidas:
                raise DemandaValidationError("Selecione ao menos uma resposta para calcular os pesos globais.", field="resposta_ids")
            if escolhidas - {str(r["id"]) for r in respostas}:
                raise DemandaValidationError("Há respostas que não pertencem a este julgamento ou ainda não foram enviadas.", field="resposta_ids")
            respostas = [r for r in respostas if str(r["id"]) in escolhidas]
        return _consolidar_prioridades_individuais(ambiente, respostas, payload.nome, usuario_id, payload)
    selecionadas = {str(v) for v in payload.resposta_ids} if payload.resposta_ids is not None else None
    if selecionadas is not None:
        if selecionadas - {str(r["id"]) for r in respostas}:
            raise DemandaValidationError("Há respostas que não pertencem a este julgamento ou ainda não foram enviadas.", field="resposta_ids")
        respostas = [r for r in respostas if str(r["id"]) in selecionadas]
    if ambiente.get("modo_comparacao") == "por_grupo":
        dimensao = payload.dimensao
        grupos = _grupos_comparacao(ambiente.get("criterios") or [])
        if dimensao not in grupos:
            raise DemandaValidationError("Selecione uma dimensão da matriz para consolidar.", field="dimensao")
        projetadas = _respostas_da_dimensao(ambiente, respostas, dimensao)
        if selecionadas is not None and len(projetadas) != len(respostas):
            raise DemandaValidationError("Selecione apenas respostas de colaboradores que receberam este grupo.", field="resposta_ids")
        respostas = projetadas
    if payload.excluir_inconsistentes:
        respostas = [r for r in respostas if r.get("consistente") and float(r.get("razao_consistencia") or 0) <= payload.rc_maximo]
    if not respostas:
        raise DemandaValidationError("Nenhuma resposta enviada atende aos filtros da análise.", field="respostas")
    criterios_recorte = _recorte_analise(ambiente, respostas)
    superficie_vinculada = superficie_ahp.superficie_id(ambiente)
    if superficie_vinculada:
        for resposta in respostas:
            _validar_matriz_pareada(resposta["matriz_comparacao"], len(ambiente.get("criterios") or []))
    metodo = payload.metodo_agregacao
    consolidada = agregar_matrizes([r["matriz_comparacao"] for r in respostas], metodo)
    resultado = ahp_engine.analyze_matrix(consolidada)
    nomes = _criterio_nomes(criterios_recorte)
    estatisticas = _estatisticas_respostas(respostas, nomes)
    estatisticas["total_respostas"] = len(respostas)
    estatisticas["criterios_atribuidos"] = criterios_recorte
    estatisticas["criterios_com_pesos"] = _criterios_com_pesos(criterios_recorte, resultado["weights"])
    estatisticas["respostas_snapshot"] = json.loads(json.dumps(respostas, default=str))
    if ambiente.get("modo_comparacao") == "por_grupo":
        estatisticas["dimensao"] = payload.dimensao
    row = analise_repo.insert_with_respostas({
        "ambiente_id": ambiente_id, "codigo": _codigo_analise(False), "nome": payload.nome.strip(),
        "descricao": payload.descricao, "metodo_agregacao": {"geometrica": "aij_media_geometrica", "aritmetica": "aij_media_aritmetica", "mediana": "aij_mediana", "moda": "aij_moda"}[metodo], "rc_maximo": payload.rc_maximo,
        "excluir_inconsistentes": payload.excluir_inconsistentes, "matriz_consolidada": consolidada,
        "pesos_consolidados": resultado["weights"], "lambda_max": resultado["lambdaMax"],
        "indice_consistencia": resultado["CI"], "indice_aleatorio": resultado["RI"],
        "razao_consistencia": resultado["CR"],
        "consistente": float(resultado["CR"]) <= min(payload.rc_maximo, 0.10) if superficie_vinculada else float(resultado["CR"]) < payload.rc_maximo,
        "estatisticas_analise": estatisticas, "status": "calculada", "criado_por": usuario_id,
    }, [{"resposta_id": str(r["id"]), "considerada_por": usuario_id} for r in respostas])
    row["respostas_incluidas"] = len(respostas)
    return _analise_response(row)


TIPOS_USUARIO = {"GESTOR": "Gestor", "ANALISTA": "Analista", "OPERADOR": "Operador",
                 "VISUALIZADOR": "Visualizador", "ADMIN": "Administrador"}


def listar_analises(ambiente_id: str) -> list[AnaliseColaborativaResponseSchema]:
    from api.repositories import sigma_usuario_repository

    linhas = analise_repo.list_by_ambiente(ambiente_id)
    try:
        autores = sigma_usuario_repository.autores_por_ids([r.get("criado_por") for r in linhas])
    except Exception:
        logger.warning("Autoria das análises indisponível no SIGMA.", exc_info=True)
        autores = {}
    analises = []
    for row in linhas:
        autor = autores.get(str(row.get("criado_por") or ""), {})
        tipo = autor.get("tipo_usuario")
        analises.append(_analise_response(row).model_copy(update={
            "criado_por_nome": autor.get("nome"), "criado_por_tipo": TIPOS_USUARIO.get(tipo, tipo)}))
    return analises


def _pesos_validos(valores: list[float], quantidade: int) -> bool:
    return (
        len(valores) == quantidade
        and all(isinstance(peso, (int, float)) and math.isfinite(peso) and peso >= 0 for peso in valores)
        and math.isclose(sum(valores), 1.0, abs_tol=1e-8)
    )


def _linhas_pesos_criterios(criterios: list[dict[str, Any]], pesos: list[float], dados: dict[str, Any]) -> list[dict[str, Any]]:
    """Uma linha por critério, já na ordem do ranking, como a tabela da interface a exibe."""
    if len(criterios) != len(pesos) or not math.isclose(math.fsum(pesos), 1.0, abs_tol=1e-6):
        raise DemandaValidationError("Os pesos globais devem cobrir todos os critérios e somar 1.", field="pesos")
    nomes = _criterio_nomes(criterios)
    ordem = dados.get("ordem_ranking") or sorted(range(len(pesos)), key=lambda i: -pesos[i])
    pesos_dimensoes, pesos_locais = dados.get("pesos_dimensoes"), dados.get("pesos_locais")
    com_locais = bool(pesos_dimensoes and pesos_locais)
    faixas = dados.get("faixas_pesos_individuais") or []
    linhas = []
    for posicao, i in enumerate(ordem):
        dimensao = _dimensao(criterios[i])
        faixa = faixas[i] if i < len(faixas) else {}
        linhas.append({
            "criterio_indice": i, "ranking": posicao + 1, "codigo": f"CT{i + 1}", "criterio": nomes[i], "dimensao": dimensao,
            "peso_dimensao": pesos_dimensoes.get(dimensao) if com_locais else None,
            "peso_local": pesos_locais[i] if com_locais else None,
            "peso_global": pesos[i], "peso_global_minimo": faixa.get("minimo"), "peso_global_maximo": faixa.get("maximo"),
        })
    return linhas


def _pesos_da_analise(analise: dict[str, Any]) -> list[float]:
    """peso_global por critério, lido das linhas gravadas; sem elas, o JSONB da análise."""
    linhas = sorted(analise.get("pesos_criterios") or [], key=lambda p: p["criterio_indice"])
    if linhas and [p["criterio_indice"] for p in linhas] == list(range(len(analise["pesos_consolidados"]))):
        return [float(p["peso_global"]) for p in linhas]
    return analise.get("pesos_consolidados") or []


def _datahora(valor: Any) -> datetime | None:
    if isinstance(valor, str):
        return datetime.fromisoformat(valor.replace("Z", "+00:00"))
    return valor


def _prazo_encerrado(ambiente: dict[str, Any], *, agora: datetime | None = None) -> bool:
    limite = _datahora(ambiente.get("valido_ate"))
    if limite is None:
        return False
    if limite.tzinfo is None:
        limite = limite.replace(tzinfo=timezone.utc)
    return limite <= (agora if agora is not None else datetime.now(timezone.utc))


def _codigo_analise(parcial: bool) -> str:
    """ANL identifica a análise do julgamento; PAR ou FNL, o tipo de cálculo."""
    return f'ANL-{"PAR" if parcial else "FNL"}-{secrets.token_hex(6).upper()}'


def _gravar_analise_de_pesos(ambiente_id, nome, metodo, respostas, estatisticas, pesos, usuario_id):
    linhas = _linhas_pesos_criterios(estatisticas["criterios_atribuidos"], pesos, estatisticas)
    row = analise_repo.insert_with_respostas({
        "parcial": bool(estatisticas.get("parcial")), "base_pesos": estatisticas.get("base_pesos") or "ponderados",
        "medida_tendencia_central": estatisticas.get("medida_tendencia_central"),
        "respostas_recebidas": estatisticas.get("respostas_recebidas"), "convidados": estatisticas.get("convidados"),
        "calculado_em": _datahora(estatisticas.get("calculado_em")), "pesos_criterios": linhas,
        "ambiente_id": ambiente_id, "codigo": _codigo_analise(bool(estatisticas.get("parcial"))), "nome": nome,
        "metodo_agregacao": metodo, "rc_maximo": 0.10, "excluir_inconsistentes": True,
        "matriz_consolidada": [], "pesos_consolidados": pesos,
        "lambda_max": 0, "indice_consistencia": 0, "indice_aleatorio": 0, "razao_consistencia": 0,
        "consistente": estatisticas.get("consistente", True), "status": "calculada", "criado_por": usuario_id,
        "estatisticas_analise": estatisticas,
    }, [{"resposta_id": ident, "considerada_por": usuario_id} for ident in sorted(respostas)])
    row["respostas_incluidas"] = len(respostas)
    return _analise_response(row)


def _participantes_do_julgamento(ambiente: dict[str, Any]) -> int:
    if ambiente.get("modo_participacao") == "publico":
        return len(repo.list_inscricoes(str(ambiente["id"])))
    return len(ambiente.get("convites") or [])


def _registro_de_parcial(ambiente: dict[str, Any], recebidas: int, parcial: bool | None) -> dict[str, Any]:
    """Identifica a fotografia das respostas usada no cálculo dos pesos globais."""
    if parcial is None:
        raise DemandaValidationError("Escolha o tipo de cálculo: Final ou Parcial.", field="parcial")
    agora = datetime.now(timezone.utc)
    encerrado = _prazo_encerrado(ambiente, agora=agora)
    if not parcial and not encerrado:
        raise DemandaValidationError(
            "O cálculo final só está disponível após o prazo de preenchimento. Antes disso, escolha Parcial.",
            field="parcial",
        )
    return {
        "parcial": parcial, "respostas_recebidas": recebidas,
        "convidados": _participantes_do_julgamento(ambiente),
        "calculado_em": agora.isoformat(),
        "prazo_preenchimento": _iso(ambiente.get("valido_ate")),
        "prazo_encerrado": encerrado,
    }


def _pesos_globais_da_base(
    base_pesos: str, pesos_dimensoes: list[float], pesos_locais: list[float], grupos: dict[str, list[int]],
) -> list[float]:
    """Peso do critério sob a base escolhida.

    Ponderado: peso da dimensão × peso do critério dentro da dimensão (soma 1).
    Bruto: só o peso do critério dentro da dimensão; cada dimensão soma 1, então
    o conjunto é dividido pelo número de dimensões para continuar somando 1.
    """
    globais = [0.0] * len(pesos_locais)
    for posicao, indices in enumerate(grupos.values()):
        for i in indices:
            globais[i] = (pesos_locais[i] / len(grupos)) if base_pesos == "brutos" else pesos_dimensoes[posicao] * pesos_locais[i]
    return globais


def _pesos_da_matriz(matriz: list[list[float]]) -> dict[str, Any]:
    if len(matriz) == 1:
        return {"weights": [1.0], "CR": 0.0}
    return ahp_engine.analyze_matrix(matriz)


def _respostas_validas_duas_etapas(ambiente, respostas):
    criterios = ambiente["criterios"]
    for resposta in respostas:
        dados = resposta.get("estatisticas") or {}
        if dados.get("exogeno"):
            if _criterios_resposta(ambiente, resposta) != criterios or not resposta.get("consistente"):
                raise DemandaValidationError("Há observações exógenas incompatíveis com a matriz atual ou inconsistentes.",
                                            field="respostas")
            continue
        pesos = dados.get("pesos_globais_individuais") or []
        if (not resposta.get("consistente") or not (dados.get("julgamento_dimensoes") or {}).get("resultado")
                or _criterios_resposta(ambiente, resposta) != criterios or not _pesos_validos(pesos, len(criterios))):
            raise DemandaValidationError("Há uma resposta registrada sem validação e pesos das duas etapas.", field="respostas")


def _consolidar_prioridades_individuais(ambiente, respostas, nome, usuario_id, payload=None):
    if not nome.strip():
        raise DemandaValidationError("Informe o nome da análise.", field="nome")
    if not respostas:
        raise DemandaValidationError("Nenhuma resposta concluiu as duas etapas.", field="respostas")
    criterios = ambiente["criterios"]
    _respostas_validas_duas_etapas(ambiente, respostas)
    individuais = [(r.get("estatisticas") or {})["pesos_globais_individuais"] for r in respostas
                   if not (r.get("estatisticas") or {}).get("exogeno")]
    base_pesos = payload.base_pesos if payload else "ponderados"
    por_criterio = list(zip(*individuais, strict=True))
    registro = _registro_de_parcial(ambiente, len(respostas), payload.parcial if payload else None)
    if any((r.get("estatisticas") or {}).get("exogeno") for r in respostas):
        registro["respostas_recebidas"] = sum(
            r.get("status", "enviada") == "enviada" and not (r.get("estatisticas") or {}).get("exogeno")
            for r in repo.list_respostas(str(ambiente["id"])))
    por_medida = bool(payload and "metodo_agregacao" in payload.model_fields_set)
    if any((r.get("estatisticas") or {}).get("exogeno") for r in respostas):
        por_medida = True
    if not por_medida and base_pesos == "ponderados":
        pesos = [math.fsum(valores) / len(valores) for valores in por_criterio]
        medida = None
        extras: dict[str, Any] = {}
    else:
        metodo = payload.metodo_agregacao if payload else "aritmetica"
        grupos = _grupos_comparacao(criterios)
        dimensoes = list(grupos)
        respostas_dimensoes = [r for r in respostas if "dimensoes" in julgadores_exogenos.escopos(r)]
        respostas_criterios = [r for r in respostas if "criterios" in julgadores_exogenos.escopos(r)]
        if not respostas_dimensoes or not respostas_criterios:
            raise DemandaValidationError(
                "Inclua ao menos uma observação de dimensões e uma de critérios para calcular os pesos globais.",
                field="resposta_ids")
        for resposta in respostas_dimensoes:
            if (resposta["estatisticas"]["julgamento_dimensoes"].get("dimensoes") or dimensoes) != dimensoes:
                raise DemandaValidationError("As dimensões da resposta não correspondem às do julgamento.", field="respostas")
        resultado_dimensoes = _pesos_da_matriz(agregar_matrizes(
            [r["estatisticas"]["julgamento_dimensoes"]["matriz"] for r in respostas_dimensoes], metodo))
        pesos_locais = [1.0] * len(criterios)
        rc_por_dimensao: dict[str, float] = {}
        for nome_dimensao, indices in grupos.items():
            resultado_local = _pesos_da_matriz(agregar_matrizes(
                [_submatriz(r["matriz_comparacao"], indices) for r in respostas_criterios], metodo))
            rc_por_dimensao[nome_dimensao] = float(resultado_local["CR"])
            for i, peso in zip(indices, resultado_local["weights"], strict=True):
                pesos_locais[i] = peso
        pesos = _pesos_globais_da_base(base_pesos, resultado_dimensoes["weights"], pesos_locais, grupos)
        medida = metodo
        extras = {
            "pesos_dimensoes": dict(zip(dimensoes, resultado_dimensoes["weights"], strict=True)),
            "pesos_locais": pesos_locais, "rc_dimensoes": float(resultado_dimensoes["CR"]),
            "rc_por_dimensao": rc_por_dimensao,
            "observacoes_dimensoes": len(respostas_dimensoes),
            "observacoes_criterios": len(respostas_criterios),
            "consistente": float(resultado_dimensoes["CR"]) < .10 and all(rc < .10 for rc in rc_por_dimensao.values()),
        }
    dados = {
        "criterios_atribuidos": criterios, "criterios_com_pesos": _criterios_com_pesos(criterios, pesos),
        "faixas_pesos_individuais": [{"minimo": min(valores), "maximo": max(valores)} for valores in por_criterio]
        if individuais else [{"minimo": None, "maximo": None} for _ in criterios],
        "ordem_ranking": sorted(range(len(criterios)), key=lambda i: -pesos[i]),
        "base_pesos": base_pesos, "medida_tendencia_central": medida, **registro, **extras,
        "respostas_snapshot": json.loads(json.dumps(respostas, default=str)),
    }
    return _gravar_analise_de_pesos(
        str(ambiente["id"]), nome.strip(), METODO_PRIORIDADES_INDIVIDUAIS,
        [str(r["id"]) for r in respostas], dados, pesos, usuario_id,
    )


def _pesos_das_dimensoes(
    ambiente: dict, grupos: dict[str, list[int]], payload: PesosGlobaisCreateSchema,
) -> dict[str, float]:
    percentuais = payload.percentuais_dimensoes
    analise_id = payload.analise_dimensoes_id
    if (percentuais is None) == (analise_id is None):
        raise DemandaValidationError("Escolha pesos manuais ou um julgamento homologado das dimensões.", field="percentuais_dimensoes")
    if percentuais is not None:
        if percentuais.keys() != grupos.keys() or any(not 0 <= p <= 100 for p in percentuais.values()):
            raise DemandaValidationError("Informe um percentual de 0 a 100 para cada dimensão.", field="percentuais_dimensoes")
        total = math.fsum(percentuais.values())
        if not math.isclose(total, 100, rel_tol=0, abs_tol=1e-8):
            raise DemandaValidationError("A soma dos percentuais das dimensões deve ser 100%.", field="percentuais_dimensoes")
        return {nome: percentuais[nome] / total for nome in grupos}

    analise = analise_repo.get_by_id(str(analise_id))
    if not analise or analise["status"] != "homologada" or not analise["consistente"]:
        raise DemandaValidationError("Selecione uma análise homologada das dimensões.", field="analise_dimensoes_id")
    origem = repo.get_ambiente_by_id(str(analise["ambiente_id"]))
    if (not origem or origem.get("modo_comparacao") != "dimensoes"
            or not ambiente.get("matriz_id") or str(origem.get("matriz_id")) != str(ambiente["matriz_id"])
            or str(origem.get("analise_homologada_id")) != str(analise_id)):
        raise DemandaValidationError("Selecione um julgamento das dimensões da mesma matriz, com homologação vigente.", field="analise_dimensoes_id")
    criterios = origem.get("criterios") or []
    nomes = _criterio_nomes(criterios)
    pesos = _pesos_da_analise(analise)
    if (set(nomes) != grupos.keys() or len(nomes) != len(grupos) or not _pesos_validos(pesos, len(nomes))
            or (analise.get("estatisticas_analise") or {}).get("criterios_atribuidos") != criterios):
        raise DemandaValidationError("A análise homologada deve conter pesos válidos para todas as dimensões desta matriz.", field="analise_dimensoes_id")
    return dict(zip(nomes, pesos, strict=True))


def compor_pesos_globais(
    ambiente_id: str, payload: PesosGlobaisCreateSchema, usuario_id: str | None = None,
) -> AnaliseColaborativaResponseSchema:
    ambiente = repo.get_ambiente_by_id(ambiente_id)
    if not ambiente or ambiente.get("modo_comparacao") != "por_grupo":
        raise DemandaValidationError("Selecione um julgamento com comparação somente dentro dos grupos.", field="ambiente_id")
    _exigir_criterios_julgamento(ambiente)
    nome = payload.nome.strip()
    if not nome:
        raise DemandaValidationError("Informe o nome da análise.", field="nome")
    criterios = ambiente["criterios"]
    grupos = _grupos_comparacao(criterios)
    pesos_dimensoes = _pesos_das_dimensoes(ambiente, grupos, payload)
    if payload.analises_locais.keys() != {dimensao for dimensao, indices in grupos.items() if len(indices) > 1}:
        raise DemandaValidationError("Selecione uma análise local para cada dimensão com dois ou mais critérios.", field="analises_locais")
    pesos_locais = [1.0] * len(criterios)
    respostas: set[str] = set()
    for dimensao, indices in grupos.items():
        if len(indices) > 1:
            analise_id = str(payload.analises_locais[dimensao])
            local = analise_repo.get_by_id(analise_id)
            dados = (local or {}).get("estatisticas_analise") or {}
            pesos = (local or {}).get("pesos_consolidados") or []
            if (not local or str(local["ambiente_id"]) != ambiente_id or not local["consistente"]
                    or local["status"] not in {"calculada", "homologada"} or dados.get("dimensao") != dimensao
                    or dados.get("criterios_atribuidos") != [criterios[i] for i in indices]
                    or not _pesos_validos(pesos, len(indices))):
                raise DemandaValidationError(f"Selecione uma análise local consistente e válida para “{dimensao}”.", field="analises_locais")
            for i, peso in zip(indices, pesos, strict=True):
                pesos_locais[i] = peso
            respostas.update(analise_repo.list_resposta_ids(analise_id))
    pesos_globais = _pesos_globais_da_base(
        payload.base_pesos, [pesos_dimensoes[dimensao] for dimensao in grupos], pesos_locais, grupos)

    dados = {
        "criterios_atribuidos": criterios, "criterios_com_pesos": _criterios_com_pesos(criterios, pesos_globais),
        "pesos_dimensoes": pesos_dimensoes, "pesos_locais": pesos_locais,
        "analises_locais": {dimensao: str(ident) for dimensao, ident in payload.analises_locais.items()},
        "analise_dimensoes_id": str(payload.analise_dimensoes_id) if payload.analise_dimensoes_id else None,
        "base_pesos": payload.base_pesos,
        **_registro_de_parcial(ambiente, len(respostas), payload.parcial),
    }
    return _gravar_analise_de_pesos(ambiente_id, nome, METODO_PESOS_GLOBAIS, respostas, dados, pesos_globais, usuario_id)


def _estatisticas_dimensoes(ambiente: dict[str, Any], enviadas: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Índices de importância das dimensões atribuídos por cada julgador (duas etapas)."""
    if ambiente.get("modo_comparacao") != "duas_etapas":
        return None
    nomes = list(_grupos_comparacao(ambiente.get("criterios") or []))
    julgamentos = []
    for resposta in enviadas:
        etapa = (resposta.get("estatisticas") or {}).get("julgamento_dimensoes") or {}
        if etapa.get("matriz") and etapa.get("resultado"):
            julgamentos.append({
                "id": str(resposta["id"]), "nome_completo": resposta["nome_completo"], "email": resposta["email"],
                "matriz_comparacao": etapa["matriz"], "razao_consistencia": float(etapa["resultado"]["CR"]),
            })
    vazio = {"individuais": [], "por_criterio": [], "por_par": []}
    estatisticas = _estatisticas_respostas(julgamentos, nomes) if julgamentos and len(nomes) > 1 else vazio
    return {"dimensoes": nomes, "respostas": julgamentos, "estatisticas": estatisticas}


def obter_espaco_analitico(ambiente_id: str, *, base_url: str = "", gestao: bool = False) -> dict[str, Any]:
    ambiente = repo.get_ambiente_by_id(ambiente_id)
    if not ambiente:
        raise DemandaValidationError("Julgamento não encontrado.", field="ambiente_id")
    respostas = repo.list_respostas(ambiente_id)
    intrinsecas = [r for r in respostas if not (r.get("estatisticas") or {}).get("exogeno")]
    publico = ambiente.get("modo_participacao") == "publico"
    inscricoes = repo.list_inscricoes(ambiente_id) if publico and gestao else []
    participantes = len(inscricoes) if publico else len(ambiente.get("convites") or [])
    enviados = [r for r in respostas if r.get("status", "enviada") == "enviada"]
    enviadas_intrinsecas = [r for r in intrinsecas if r.get("status", "enviada") == "enviada"]
    criterios = ambiente.get("criterios") or []
    por_grupo = ambiente.get("modo_comparacao") in {"por_grupo", "duas_etapas"}
    grupos: list[dict[str, Any]] = []
    if por_grupo:
        grupos = [{"dimensao": dimensao, "criterios": [criterios[i] for i in indices],
                   "respostas": _respostas_da_dimensao(ambiente, respostas, dimensao)}
                  for dimensao, indices in _grupos_comparacao(criterios).items()]
    else:
        for resposta in respostas:
            criterios_recorte = _criterios_resposta(ambiente, resposta)
            grupo = next((g for g in grupos if g["criterios"] == criterios_recorte), None)
            if grupo is None:
                grupo = {"criterios": criterios_recorte, "respostas": []}
                grupos.append(grupo)
            grupo["respostas"].append(resposta)
    for grupo in grupos:
        enviadas = [r for r in grupo["respostas"] if r.get("status", "enviada") == "enviada"]
        grupo["estatisticas"] = _estatisticas_respostas(enviadas, _criterio_nomes(grupo["criterios"])) if enviadas else {"individuais": [], "por_criterio": [], "por_par": []}
        respostas_grupo = grupo.pop("respostas")
        grupo["resposta_ids"] = [str(r["id"]) for r in respostas_grupo]
        if por_grupo:
            grupo["respostas"] = [_resposta_to_response(r).model_dump() for r in respostas_grupo]
    estatisticas = grupos[0]["estatisticas"] if len(grupos) == 1 else {"individuais": [], "por_criterio": [], "por_par": []}
    associados = associacao_dimensoes_ahp.emails_associados(ambiente) if gestao else set()
    respostas_exibidas = [_resposta_to_response(r).model_dump() for r in respostas]
    for resposta in respostas_exibidas:
        if resposta["status"] == "em_preenchimento" and resposta["email"] in associados:
            resposta["dimensoes_associadas"] = True
    return {
        "ambiente": _ambiente_to_response(ambiente, base_url=base_url, gestao=gestao).model_dump(),
        "participacao": {"convidados": participantes, "nao_iniciados": max(0, participantes-len(intrinsecas)), "em_preenchimento": sum(r.get("status") == "em_preenchimento" for r in intrinsecas), "enviadas": len(enviadas_intrinsecas), "consistentes": sum(bool(r.get("consistente")) for r in enviadas_intrinsecas), "inconsistentes": sum(not bool(r.get("consistente")) for r in enviadas_intrinsecas)},
        "inscritos": inscricoes,
        "respostas": respostas_exibidas,
        "estatisticas": estatisticas,
        "recortes": grupos,
        "dimensoes": _estatisticas_dimensoes(ambiente, enviados),
        "analises": [a.model_dump() for a in listar_analises(ambiente_id)],
        "fontes_pesos_dimensoes": repo.list_fontes_pesos_dimensoes(ambiente["matriz_id"])
        if gestao and ambiente.get("modo_comparacao") == "por_grupo" and ambiente.get("matriz_id") else [],
        "analise_homologada_id": str(ambiente["analise_homologada_id"]) if ambiente.get("analise_homologada_id") else None,
    }


def _dados_relatorio_pesos_globais(analise: dict[str, Any], ambiente: dict[str, Any], respostas: list[dict[str, Any]]) -> dict[str, Any]:
    dados = analise.get("estatisticas_analise") or {}
    medida = dados.get("medida_tendencia_central")
    if analise.get("metodo_agregacao") != METODO_PRIORIDADES_INDIVIDUAIS or not medida or not dados.get("pesos_dimensoes"):
        raise DemandaValidationError(
            "O relatório está disponível para o ranking coletivo calculado por medida de tendência central.", field="analise_id")
    criterios = dados.get("criterios_atribuidos") or ambiente.get("criterios") or []
    nomes = _criterio_nomes(criterios)
    grupos = _grupos_comparacao(criterios)
    dimensoes = list(grupos)
    respostas_dimensoes = [r for r in respostas if "dimensoes" in julgadores_exogenos.escopos(r)]
    respostas_criterios = [r for r in respostas if "criterios" in julgadores_exogenos.escopos(r)]
    matrizes_dimensoes = [r["estatisticas"]["julgamento_dimensoes"]["matriz"] for r in respostas_dimensoes]
    matriz_dimensoes = agregar_matrizes(matrizes_dimensoes, medida)
    resultado_dimensoes = _pesos_da_matriz(matriz_dimensoes)
    pesos_dimensoes = dict(zip(dimensoes, resultado_dimensoes["weights"], strict=True))
    pares_dimensoes = [{
        "rotulo": f"{dimensoes[i]} × {dimensoes[j]}", "primeiro": dimensoes[i], "segundo": dimensoes[j],
        "central": matriz_dimensoes[i][j],
        "notas": [float(m[i][j]) for m in matrizes_dimensoes],
    } for i in range(len(dimensoes)) for j in range(i + 1, len(dimensoes))]
    bruto = [1.0] * len(criterios)
    grupos_relatorio = []
    consistencia = [{"rotulo": "Dimensões", "rc": float(resultado_dimensoes["CR"])}]
    for dimensao, indices in grupos.items():
        sub = [_submatriz(r["matriz_comparacao"], indices) for r in respostas_criterios]
        agregada = agregar_matrizes(sub, medida)
        resultado = _pesos_da_matriz(agregada)
        for i, peso in zip(indices, resultado["weights"], strict=True):
            bruto[i] = peso
        grupos_relatorio.append({
            "dimensao": dimensao, "indices": indices, "criterios": [nomes[i] for i in indices], "matriz": agregada,
            "pesos": resultado["weights"], "resultado": resultado,
            "pares": [{
                "rotulo": f"{nomes[indices[a]]} × {nomes[indices[b]]}", "primeiro": nomes[indices[a]],
                "segundo": nomes[indices[b]], "central": agregada[a][b],
                "notas": [float(m[a][b]) for m in sub],
            } for a in range(len(indices)) for b in range(a + 1, len(indices))],
        })
        if len(indices) > 1:
            consistencia.append({"rotulo": f"Critérios da dimensão {dimensao}", "rc": float(resultado["CR"])})
    finais = _pesos_da_analise(analise)
    faixas = dados.get("faixas_pesos_individuais") or [{"minimo": None, "maximo": None}] * len(criterios)
    ordem = dados.get("ordem_ranking") or sorted(range(len(criterios)), key=lambda i: -finais[i])
    por_criterio = []
    for posicao, i in enumerate(ordem, 1):
        dimensao = _dimensao(criterios[i])
        por_criterio.append({
            "posicao": posicao, "indice": i, "codigo": f"CT{i + 1}", "criterio": nomes[i], "dimensao": dimensao, "bruto": bruto[i],
            "peso_dimensao": pesos_dimensoes[dimensao], "ponderado": pesos_dimensoes[dimensao] * bruto[i],
            "final": finais[i], "minimo": faixas[i]["minimo"], "maximo": faixas[i]["maximo"],
        })
    return {
        "parcial": bool(dados.get("parcial")), "respostas_recebidas": dados.get("respostas_recebidas", len(respostas)),
        "prazo_preenchimento": dados.get("prazo_preenchimento"),
        "prazo_encerrado": dados.get("prazo_encerrado", False),
        "convidados": dados.get("convidados", _participantes_do_julgamento(ambiente)),
        "calculado_em": dados.get("calculado_em") or _iso(analise.get("criado_em")),
        "emitido_em": datetime.now(timezone.utc).isoformat(), "medida": medida,
        "base_pesos": dados.get("base_pesos", "ponderados"), "rc_maximo": 0.10,
        "ambiente_nome": ambiente.get("nome") or "", "ambiente_codigo": ambiente.get("codigo") or "",
        "analise_nome": analise["nome"], "analise_codigo": analise["codigo"],
        "respostas": respostas, "ambiente": ambiente, "modo_participacao": ambiente.get("modo_participacao"),
        "julgadores": [{
            "nome": r["nome_completo"], "email": r["email"],
            "resposta": r,
            "codigo": (r.get("estatisticas") or {}).get("exogeno", {}).get("codigo") or f"J{i + 1}",
            "exogeno": (r.get("estatisticas") or {}).get("exogeno"),
            "rc_dimensoes": float(_pesos_da_matriz(r["estatisticas"]["julgamento_dimensoes"]["matriz"])["CR"])
            if "dimensoes" in julgadores_exogenos.escopos(r) else None,
        } for i, r in enumerate(respostas)],
        "observacoes_dimensoes": len(respostas_dimensoes), "observacoes_criterios": len(respostas_criterios),
        "dimensoes": dimensoes, "matriz_dimensoes": matriz_dimensoes, "pesos_dimensoes": resultado_dimensoes["weights"],
        "resultado_dimensoes": resultado_dimensoes, "pares_dimensoes": pares_dimensoes,
        "grupos": grupos_relatorio, "consistencia": consistencia, "criterios": por_criterio,
    }


def _analise_para_relatorio(analise_id: str) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """Análise, julgamento e a fotografia das respostas incluídas, comuns ao PDF e ao CSV."""
    analise = analise_repo.get_by_id(analise_id)
    if not analise:
        raise DemandaValidationError("Análise não encontrada.", field="analise_id")
    ambiente = repo.get_ambiente_by_id(str(analise["ambiente_id"]))
    if not ambiente:
        raise DemandaValidationError("Julgamento da análise não encontrado.", field="ambiente_id")
    incluidas = {str(ident) for ident in analise_repo.list_resposta_ids(analise_id)}
    snapshot = (analise.get("estatisticas_analise") or {}).get("respostas_snapshot")
    respostas = snapshot if snapshot is not None else [
        r for r in repo.list_respostas(str(ambiente["id"])) if str(r["id"]) in incluidas]
    if not respostas or len(respostas) != len(incluidas):
        raise DemandaValidationError("As respostas incluídas na análise não estão mais disponíveis.", field="analise_id")
    return analise, ambiente, respostas


def relatorio_pdf_analise(analise_id: str) -> tuple[str, bytes]:
    """PDF completo do ranking coletivo (parcial ou não), refeito a partir das respostas incluídas na análise."""
    from api.nome_arquivo import nome_arquivo
    from api.services import relatorio_pesos_globais_pdf as relatorio

    analise, ambiente, respostas = _analise_para_relatorio(analise_id)
    if analise["metodo_agregacao"] not in {METODO_PRIORIDADES_INDIVIDUAIS, METODO_PESOS_GLOBAIS}:
        dados = {"analise": analise, "ambiente": ambiente, "respostas": respostas,
                 "criterios": _criterio_nomes((analise.get("estatisticas_analise") or {}).get("criterios_atribuidos") or ambiente["criterios"])}
        parcial = bool((analise.get("estatisticas_analise") or {}).get("parcial"))
        nome = nome_arquivo(ambiente.get("nome"), "relatorio_analise_ahp", "pdf")
        construir = relatorio.documento_pareado
    else:
        dados = _dados_relatorio_pesos_globais(analise, ambiente, respostas)
        parcial = dados["parcial"]
        produto = "relatorio_parcial_pesos_globais" if parcial else "relatorio_pesos_globais"
        nome = nome_arquivo(ambiente.get("nome"), produto, "pdf", referencia=analise.get("nome"))
        construir = relatorio.documento
    with repo.emissao_relatorio(analise_id, parcial) as codigo:
        dados["codigo_relatorio"] = codigo
        return nome, construir(dados)


def relatorio_csv_analise(analise_id: str) -> tuple[str, bytes]:
    """CSV completo da análise: julgadores do julgamento, pares, agregação, consistência e rankings."""
    from api.nome_arquivo import nome_arquivo
    from api.services import relatorio_pesos_globais_csv as planilha

    analise, ambiente, respostas = _analise_para_relatorio(analise_id)
    ambiente_id = str(ambiente["id"])
    atuais = repo.list_respostas(ambiente_id)
    inscricoes = repo.list_inscricoes(ambiente_id) if ambiente.get("modo_participacao") == "publico" else []
    nome = nome_arquivo(ambiente.get("nome"), "dados_analise_ahp", "csv", referencia=analise.get("nome"))
    if analise["metodo_agregacao"] == METODO_PESOS_GLOBAIS:
        raise DemandaValidationError(
            "O CSV completo está disponível para análises calculadas a partir das respostas.", field="analise_id")
    if analise["metodo_agregacao"] == METODO_PRIORIDADES_INDIVIDUAIS:
        dados = _dados_relatorio_pesos_globais(analise, ambiente, respostas)
        parcial = dados["parcial"]

        def gerar(codigo):
            return planilha.csv_pesos_globais(dados, respostas_atuais=atuais, inscricoes=inscricoes, codigo=codigo)
    else:
        parcial = bool((analise.get("estatisticas_analise") or {}).get("parcial"))

        def gerar(codigo):
            return planilha.csv_pareado(analise, ambiente, respostas, respostas_atuais=atuais,
                                        inscricoes=inscricoes, codigo=codigo)
    with repo.emissao_relatorio(analise_id, parcial, "csv") as codigo:
        return nome, gerar(codigo)


def excluir_analises(ambiente_id: str, ids: list[str]) -> list[str]:
    """Exclui cálculos (análises) do julgamento; as respostas dos colaboradores são sempre preservadas."""
    ids = list(dict.fromkeys(str(i) for i in ids))
    if not ids:
        raise DemandaValidationError("Informe ao menos uma análise para excluir.", field="ids")
    resultado = analise_repo.excluir_calculos(ambiente_id, ids)
    if resultado["ausentes"]:
        raise DemandaValidationError("Há análises que não pertencem a este julgamento. Nada foi excluído.", field="ids")
    if resultado["homologadas"]:
        raise HomologadaError("Uma análise homologada não pode ser excluída. Homologue outra análise antes de excluí-la.")
    return resultado["excluidos"]


def homologar_analise(analise_id: str, usuario_id: str | None = None, *, base_url: str = "") -> AnaliseColaborativaResponseSchema:
    analise = analise_repo.get_by_id(analise_id)
    if not analise:
        raise DemandaValidationError("Análise não encontrada.", field="analise_id")
    if not analise.get("consistente"):
        raise DemandaValidationError("Somente uma análise consistente pode ser homologada.", field="consistente")
    ambiente = repo.get_ambiente_by_id(str(analise["ambiente_id"]))
    if not ambiente:
        raise DemandaValidationError("Julgamento da análise não encontrado.", field="ambiente_id")
    _exigir_criterios_julgamento(ambiente)
    criterios_analise = (analise.get("estatisticas_analise") or {}).get("criterios_atribuidos", ambiente.get("criterios") or [])
    if (analise.get("estatisticas_analise") or {}).get("parcial"):
        raise DemandaValidationError("O cálculo parcial considera as respostas recebidas até o momento do cálculo e não pode ser homologado.", field="analise_id")
    if criterios_analise != (ambiente.get("criterios") or []):
        raise DemandaValidationError("Esta análise contém apenas um recorte de dimensões e não pode substituir os pesos da matriz inteira.", field="analise_id")
    if analise.get("metodo_agregacao") in {METODO_PESOS_GLOBAIS, METODO_PRIORIDADES_INDIVIDUAIS} and not _prazo_encerrado(ambiente):
        raise DemandaValidationError("Os pesos globais finais só podem ser homologados após o prazo de preenchimento.", field="analise_id")
    if superficie_ahp.superficie_id(ambiente):
        _validar_matriz_pareada(analise["matriz_consolidada"], len(ambiente["criterios"]))
        resultado = ahp_engine.analyze_matrix(analise["matriz_consolidada"])
        if not math.isfinite(float(resultado["CR"])) or resultado["CR"] > 0.10:
            raise DemandaValidationError("A análise da superfície deve possuir RC menor ou igual a 0,10.", field="razao_consistencia")
        analise = dict(analise, pesos_consolidados=resultado["weights"], lambda_max=resultado["lambdaMax"],
                       indice_consistencia=resultado["CI"], indice_aleatorio=resultado["RI"],
                       razao_consistencia=resultado["CR"], consistente=True)
    if ambiente.get("hierarquizacao_id"):
        _carregar_hierarquizacao(ambiente["hierarquizacao_id"])
    dados_hierarquizacao = None
    if ambiente.get("hierarquizacao_id") and ambiente.get("modo_comparacao") != "dimensoes" and not superficie_ahp.superficie_id(ambiente):
        criterios = ambiente.get("criterios") or []
        pesos = _pesos_da_analise(analise)
        dados_hierarquizacao = {"comparacao_colaborativa": {
            "analise_homologada_id": analise_id,
            "ambiente_id": str(ambiente["id"]),
            "hierarquizacao_id": str(ambiente["hierarquizacao_id"]),
            "criterios": criterios,
            "matriz_integral": bool(ambiente.get("matriz_integral")),
            "criterios_com_pesos": _criterios_com_pesos(criterios, pesos),
            "matriz_comparacao": analise["matriz_consolidada"],
            "pesos": {"criteria": _criterio_nomes(criterios), "weights": pesos},
        }}
    if not analise.get("pesos_criterios"):
        dados = analise.get("estatisticas_analise") or {}
        criterios = dados.get("criterios_atribuidos") or ambiente.get("criterios") or []
        analise_repo.garantir_pesos(analise_id, _linhas_pesos_criterios(criterios, [float(p) for p in analise["pesos_consolidados"]], dados))
    agora = datetime.now(timezone.utc)
    repo.atualizar_consolidacao(str(analise["ambiente_id"]), {
        "matriz_consolidada": analise["matriz_consolidada"], "pesos_consolidados": analise["pesos_consolidados"],
        "lambda_max": analise["lambda_max"], "indice_consistencia": analise["indice_consistencia"],
        "indice_aleatorio": analise["indice_aleatorio"], "razao_consistencia": analise["razao_consistencia"],
        "consistente": analise["consistente"], "respostas_consolidadas": len(analise_repo.list_resposta_ids(analise_id)),
        "consolidado_em": agora, "status": "consolidada",
    }, dados_hierarquizacao, homologacao=(analise_id, usuario_id))
    atualizado = analise_repo.get_by_id(analise_id)
    atualizado["respostas_incluidas"] = len(analise_repo.list_resposta_ids(analise_id))
    return _analise_response(atualizado)


def consolidar_ambiente(
    ambiente_id: str, *, base_url: str = "", metodo: str = "aritmetica"
) -> AmbienteColaborativoResponseSchema:
    """Consolida as respostas consistentes pela medida de tendência central escolhida e grava o resultado."""
    amb = repo.get_ambiente_by_id(ambiente_id)
    if not amb:
        raise DemandaValidationError("Ambiente não encontrado.", field="ambiente_id")
    if amb.get("modo_comparacao") == "duas_etapas":
        raise DemandaValidationError("Calcule o ranking coletivo na Central de Respostas.", field="ambiente_id")
    if amb.get("modo_comparacao") == "por_grupo":
        raise DemandaValidationError("Abra o espaço analítico e selecione o grupo de critérios a consolidar.", field="dimensao")

    _exigir_criterios_julgamento(amb)
    respostas = [
        r for r in repo.list_respostas(ambiente_id)
        if r.get("status", "enviada") == "enviada" and r.get("consistente")
    ]
    if not respostas:
        raise DemandaValidationError(
            "Nenhuma resposta consistente recebida até o momento — não há o que consolidar.",
            field="respostas",
        )

    if _recorte_analise(amb, respostas) != (amb.get("criterios") or []):
        raise DemandaValidationError("Use análises separadas por recorte de dimensões. Não há julgamento da matriz inteira para consolidar.", field="respostas")
    matrizes = [r.get("matriz_comparacao") or [] for r in respostas]
    superficie_vinculada = superficie_ahp.superficie_id(amb)
    if superficie_vinculada:
        for matriz in matrizes:
            _validar_matriz_pareada(matriz, len(amb.get("criterios") or []))
    consolidada = agregar_matrizes(matrizes, metodo)
    resultado = ahp_engine.analyze_matrix(consolidada)
    rc = float(resultado["CR"])
    if superficie_vinculada and (not math.isfinite(rc) or rc > 0.10):
        raise DemandaValidationError("A consolidação da superfície deve possuir RC menor ou igual a 0,10.", field="razao_consistencia")

    criterios = amb.get("criterios") or []
    nomes = _criterio_nomes(criterios)
    pesos = {"criteria": nomes, "weights": resultado["weights"]}

    agora = datetime.now(timezone.utc)

    colaborativa = {
        "versao": 1,
        "hierarquizacao_id": str(amb["hierarquizacao_id"]) if amb.get("hierarquizacao_id") else None,
        "hierarquizacao_codigo": amb.get("hierarquizacao_codigo"),
        "config_tipo": amb.get("config_tipo"),
        "config_id": str(amb["config_id"]) if amb.get("config_id") else None,
        "config_codigo": amb.get("config_codigo"),
        "metodo_comparacao": "formulario",
        "modo_preenchimento": "colaborativo",
        "n_criterios": len(criterios),
        "criterios": criterios,
        "matriz_integral": bool(amb.get("matriz_integral")),
        "criterios_com_pesos": _criterios_com_pesos(criterios, resultado["weights"]),
        "matriz_comparacao": consolidada,
        "pesos": pesos,
        "lambda_max": resultado["lambdaMax"],
        "indice_consistencia": resultado["CI"],
        "indice_aleatorio": resultado["RI"],
        "razao_consistencia": rc,
        "consistente": rc <= 0.10 if superficie_vinculada else rc < 0.10,
        "respostas_consolidadas": len(respostas),
        "consolidado_em": agora.isoformat(),
    }

    atualizado = repo.atualizar_consolidacao(
        ambiente_id,
        {
            "matriz_consolidada": consolidada,
            "pesos_consolidados": resultado["weights"],
            "lambda_max": resultado["lambdaMax"],
            "indice_consistencia": resultado["CI"],
            "indice_aleatorio": resultado["RI"],
            "razao_consistencia": rc,
            "consistente": rc <= 0.10 if superficie_vinculada else rc < 0.10,
            "respostas_consolidadas": len(respostas),
            "consolidado_em": agora,
            "status": "consolidada",
        },
        {"comparacao_colaborativa": colaborativa} if amb.get("hierarquizacao_id") and not superficie_ahp.superficie_id(amb) else None,
    )
    if not atualizado:
        raise DemandaValidationError("Falha ao gravar a consolidação.", field="ambiente_id")
    atualizado["total_respostas"] = sum(1 for r in repo.list_respostas(ambiente_id) if r.get("status", "enviada") == "enviada")
    if amb.get("config_tipo") and amb.get("config_codigo"):
        config_repo.update(amb["config_tipo"], amb["config_codigo"], {
            "matriz_comparacao": consolidada,
            "pesos": resultado["weights"],
            "lambda_max": resultado["lambdaMax"],
            "indice_consistencia": resultado["CI"],
            "indice_aleatorio": resultado["RI"],
            "razao_consistencia": rc,
            "consistente": rc < 0.10,
            "modo_preenchimento": "colaborativo",
        })
    return _ambiente_to_response(atualizado, base_url=base_url, gestao=True)
