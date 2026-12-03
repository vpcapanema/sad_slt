"""Rotas HTTP — preenchimento colaborativo da matriz pareada AHP."""
from __future__ import annotations

from uuid import UUID
from collections import Counter
from threading import Lock
from time import monotonic

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from psycopg.errors import ForeignKeyViolation

from api.deps.auth import require_analyst, require_authenticated
from api.exceptions import DatabaseUnavailableError, DemandaValidationError
from api.nome_arquivo import anexo
from api.schemas.comparacao_colaborativa import (
    AcessoColaborativoSchema,
    AmbienteColaborativoCreateSchema,
    AmbienteColaborativoResponseSchema,
    AmbienteColaborativoUpdateSchema,
    AmbientePublicoSchema,
    InscricaoPublicaSchema,
    AnaliseColaborativaCreateSchema,
    AnaliseColaborativaResponseSchema,
    ExclusaoAnalisesSchema,
    PesosGlobaisCreateSchema,
    RespostaColaborativaCreateSchema,
    RespostaColaborativaInicioSchema,
    RespostaColaborativaProgressoSchema,
    RespostaColaborativaReinicioSchema,
    RespostaColaborativaResponseSchema,
    RespostaColaborativaUpdateSchema,
    RespostaCentralResponseSchema,
)
from api.services import comparacao_colaborativa_service as service
from api.services import email_resposta_colaborador
from api.services import julgadores_exogenos
from api.services.session_service import SessionUser
from pydantic import BaseModel, Field
from typing import Any, Literal
from api.services import matrizes_criterios

router = APIRouter(prefix="/ahp/comparacao-colaborativa", tags=["ahp-comparacao-colaborativa"])


class InclusaoExogenosSchema(BaseModel):
    origem_id: UUID
    confirmacao: str | None = Field(None, min_length=64, max_length=64)
    consultar_grupos: bool = False
    associacao: dict[Literal["dimensoes", "criterios"], Literal["etapa1", "etapa2"]] | None = None


@router.post("/ambientes/{ambiente_id}/julgadores-exogenos")
def incluir_julgadores_exogenos(
    ambiente_id: UUID, body: InclusaoExogenosSchema, user: SessionUser = Depends(require_analyst),
) -> dict:
    try:
        if body.consultar_grupos:
            if body.confirmacao is not None:
                raise HTTPException(status_code=422, detail="A consulta de grupos não permite inclusão.")
            return julgadores_exogenos.grupos_disponiveis(str(ambiente_id), str(body.origem_id))
        if body.associacao is None:
            raise HTTPException(status_code=422, detail="Associe os grupos exógenos a dimensões ou critérios antes de comparar.")
        associacao: dict[str, str] = {escopo: grupo for escopo, grupo in body.associacao.items()}
        if body.confirmacao is not None:
            return julgadores_exogenos.incluir(str(ambiente_id), str(body.origem_id), body.confirmacao,
                                              str(user.id), associacao)
        dados = julgadores_exogenos.previa(str(ambiente_id), str(body.origem_id), associacao)
        return {k: v for k, v in dados.items() if k not in {"respostas", "destino", "modo"}}
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


_inscricoes_lock = Lock()
_inscricoes_por_ip: Counter[str] = Counter()
_inscricoes_periodo = -1
_inscricoes_total = 0


def _limitar_inscricoes(request: Request) -> None:
    global _inscricoes_periodo, _inscricoes_total
    agora = int(monotonic())
    periodo = agora // 60
    ip = request.client.host if request.client else ""
    with _inscricoes_lock:
        if periodo != _inscricoes_periodo:
            _inscricoes_por_ip.clear()
            _inscricoes_total = 0
            _inscricoes_periodo = periodo
        if _inscricoes_total >= 360 or _inscricoes_por_ip[ip] >= 120:
            raise HTTPException(
                status_code=429, detail="Muitas tentativas de inscrição. Aguarde e tente novamente.",
                headers={"Retry-After": str(60 - agora % 60), "Cache-Control": "no-store"},
            )
        _inscricoes_por_ip[ip] += 1
        _inscricoes_total += 1


@router.post("/publico/{token}/inscricao")
def inscrever_participante(token: str, body: InscricaoPublicaSchema, request: Request, response: Response) -> dict:
    _limitar_inscricoes(request)
    cookie = service.nome_cookie_inscricao(token)
    try:
        segredo = service.cadastrar_inscricao(token, body, request.cookies.get(cookie))
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc), headers={"Cache-Control": "no-store"}) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail="Não foi possível confirmar a inscrição. Tente novamente.", headers={"Cache-Control": "no-store"}) from exc
    response.headers["Cache-Control"] = "no-store"
    definir_cookie_inscricao(request, response, token, segredo)
    return {"codigo_retomada": segredo}


def definir_cookie_inscricao(request: Request, response: Response, token: str, segredo: str) -> None:
    seguro = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(service.nome_cookie_inscricao(token), segredo, httponly=True, secure=seguro, samesite="lax")


@router.post("/publico/{token}/fila")
def consultar_fila_publica(token: str, request: Request, response: Response) -> dict:
    try:
        ambiente, inscricao = service.contexto_inscricao(
            token, request.cookies.get(service.nome_cookie_inscricao(token)),
        )
        response.headers["Cache-Control"] = "no-store"
        return service.estado_fila_publica(ambiente, inscricao)
    except DemandaValidationError as exc:
        raise _erro_preenchimento(exc) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail="Não foi possível atualizar a fila. Tente novamente.", headers={"Cache-Control": "no-store"}) from exc


def _erro_preenchimento(exc: DemandaValidationError) -> HTTPException:
    status = 409 if exc.field == "fila_publica" else 422
    return HTTPException(status_code=status, detail=str(exc), headers={"Cache-Control": "no-store"})


class MatrizCreateSchema(BaseModel):
    nome: str = Field(..., min_length=1, max_length=200)
    conteudo: dict[str, Any] | list[dict[str, Any]]
    arquivo_base64: str | None = None
    arquivo_nome: str | None = Field(None, max_length=255)


@router.get("/matrizes")
def listar_matrizes(_user: SessionUser = Depends(require_authenticated)) -> list[dict]:
    try:
        return matrizes_criterios.listar()
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/matrizes/{matriz_id}")
def obter_matriz(matriz_id: UUID, _user: SessionUser = Depends(require_authenticated)) -> dict:
    try:
        return matrizes_criterios.obter(matriz_id)
    except DemandaValidationError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/matrizes", status_code=201)
def criar_matriz(body: MatrizCreateSchema, _user: SessionUser = Depends(require_analyst)) -> dict:
    try:
        return matrizes_criterios.criar(body.nome, body.conteudo, body.arquivo_base64, body.arquivo_nome)
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/configuracoes")
def listar_configuracoes_origem(
    _user: SessionUser = Depends(require_authenticated),
) -> list[dict]:
    try:
        return service.listar_configuracoes_origem()
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/respostas", response_model=list[RespostaCentralResponseSchema])
def listar_respostas_central(
    _user: SessionUser = Depends(require_authenticated),
) -> list[RespostaCentralResponseSchema]:
    """Lista global da Central de respostas colaborativas."""
    try:
        return service.listar_respostas_central()
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _base_url(request: Request) -> str:
    prefix = request.headers.get("x-forwarded-prefix", "").rstrip("/")
    url = request.base_url
    if prefix and request.headers.get("x-forwarded-proto") == "https":
        url = url.replace(scheme="https")
    base = str(url).rstrip("/")
    return base if not prefix or base.endswith(prefix) else base + prefix


def _gestao(user: SessionUser) -> bool:
    from api.services.autorizacao import permite
    return permite(user, 'mad.operar')


@router.get("/ambientes", response_model=list[AmbienteColaborativoResponseSchema])
def listar_ambientes(
    request: Request,
    _user: SessionUser = Depends(require_authenticated),
) -> list[AmbienteColaborativoResponseSchema]:
    try:
        return service.listar_ambientes(base_url=_base_url(request), gestao=_gestao(_user))
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/hierarquizacoes/{codigo}/pesos-fase3")
def pesos_fase3(codigo: str, _user: SessionUser = Depends(require_authenticated)) -> list[dict]:
    from api.exceptions import HierarquizacaoNotFoundError
    from api.services.hierarquizacao_service import _carregar
    from api.services.ponderacao_fase3 import listar_julgamentos
    try:
        return listar_julgamentos(_carregar(codigo))
    except HierarquizacaoNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/ambientes", response_model=AmbienteColaborativoResponseSchema, status_code=201)
def criar_ambiente(
    body: AmbienteColaborativoCreateSchema,
    request: Request,
    _user: SessionUser = Depends(require_analyst),
) -> AmbienteColaborativoResponseSchema:
    """Cria ambiente colaborativo com convites e prazo."""
    try:
        return service.criar_ambiente(body, base_url=_base_url(request))
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.patch("/ambientes/{ambiente_id}", response_model=AmbienteColaborativoResponseSchema)
def atualizar_ambiente(
    ambiente_id: str,
    body: AmbienteColaborativoUpdateSchema,
    request: Request,
    _user: SessionUser = Depends(require_analyst),
) -> AmbienteColaborativoResponseSchema:
    try:
        return service.atualizar_ambiente(ambiente_id, body, base_url=_base_url(request))
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.delete("/ambientes/{ambiente_id}", status_code=204)
def excluir_ambiente(
    ambiente_id: str,
    _user: SessionUser = Depends(require_analyst),
) -> None:
    try:
        service.excluir_ambiente(ambiente_id)
    except ForeignKeyViolation as exc:
        if exc.diag.constraint_name not in {
            "comparacao_colaborativa_exogeno_origem_id_fkey",
            "comparacao_colaborativa_exogeno_resposta_id_fkey",
        }:
            raise
        raise HTTPException(status_code=409, detail="Este julgamento fornece observações exógenas a outro julgamento e foi preservado.") from exc
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.delete("/ambientes/{ambiente_id}/inscricoes/{inscricao_id}", status_code=204)
def excluir_inscricao_publica(
    ambiente_id: UUID, inscricao_id: UUID, _user: SessionUser = Depends(require_analyst),
) -> None:
    from api.repositories import comparacao_colaborativa_repository as repo

    try:
        if not repo.delete_inscricao_publica(str(ambiente_id), str(inscricao_id)):
            raise HTTPException(status_code=404, detail="Esta inscrição não foi encontrada neste julgamento público.")
    except ForeignKeyViolation as exc:
        if exc.diag.constraint_name not in {
            "comparacao_colaborativa_analise_resposta_resposta_id_fkey",
            "comparacao_colaborativa_exogeno_resposta_id_fkey",
        }:
            raise
        raise HTTPException(
            status_code=409, detail="A resposta desta inscrição faz parte de uma análise salva ou de uma inclusão exógena. O registro foi preservado.",
        ) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail="O banco de dados está indisponível. Tente excluir a inscrição novamente.") from exc


@router.patch("/respostas/{resposta_id}", response_model=RespostaColaborativaResponseSchema)
def atualizar_resposta(
    resposta_id: str,
    body: RespostaColaborativaUpdateSchema,
    _user: SessionUser = Depends(require_analyst),
) -> RespostaColaborativaResponseSchema:
    try:
        return service.atualizar_resposta(resposta_id, body)
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.delete("/respostas/{resposta_id}", status_code=204)
def excluir_resposta(
    resposta_id: str,
    _user: SessionUser = Depends(require_analyst),
) -> None:
    try:
        service.excluir_resposta(resposta_id)
    except ForeignKeyViolation as exc:
        if exc.diag.constraint_name != "comparacao_colaborativa_exogeno_resposta_id_fkey":
            raise
        raise HTTPException(status_code=409, detail="Esta resposta fornece observações exógenas e foi preservada.") from exc
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


# Rotas com sufixo fixo registradas antes de "/ambientes/{tipo}/{codigo}"
# para não serem capturadas pela rota genérica de dois segmentos.
@router.get(
    "/hierarquizacoes/{hierarquizacao_id}/ambientes",
    response_model=list[AmbienteColaborativoResponseSchema],
)
def listar_ambientes_hierarquizacao(
    hierarquizacao_id: UUID,
    request: Request,
    _user: SessionUser = Depends(require_authenticated),
) -> list[AmbienteColaborativoResponseSchema]:
    """Lista todos os julgamentos colaborativos de uma hierarquização."""
    try:
        return service.listar_ambientes_hierarquizacao(hierarquizacao_id, base_url=_base_url(request), gestao=_gestao(_user))
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/ambientes/{ambiente_id}/respostas", response_model=list[RespostaColaborativaResponseSchema])
def listar_respostas(
    ambiente_id: str,
    _user: SessionUser = Depends(require_authenticated),
) -> list[RespostaColaborativaResponseSchema]:
    """Lista respostas recebidas (gestor da análise)."""
    try:
        return service.listar_respostas(ambiente_id)
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/ambientes/{ambiente_id}/espaco-analitico")
def obter_espaco_analitico(ambiente_id: str, request: Request, _user: SessionUser = Depends(require_authenticated)) -> dict:
    try:
        return service.obter_espaco_analitico(ambiente_id, base_url=_base_url(request), gestao=_gestao(_user))
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/ambientes/{ambiente_id}/analises", response_model=list[AnaliseColaborativaResponseSchema])
def listar_analises(ambiente_id: str, _user: SessionUser = Depends(require_authenticated)) -> list[AnaliseColaborativaResponseSchema]:
    return service.listar_analises(ambiente_id)


@router.post("/ambientes/{ambiente_id}/analises", response_model=AnaliseColaborativaResponseSchema, status_code=201)
def criar_analise(ambiente_id: str, body: AnaliseColaborativaCreateSchema, user: SessionUser = Depends(require_analyst)) -> AnaliseColaborativaResponseSchema:
    try:
        return service.criar_analise(ambiente_id, body, str(user.id))
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.delete("/ambientes/{ambiente_id}/analises")
def excluir_analises(ambiente_id: UUID, body: ExclusaoAnalisesSchema, _user: SessionUser = Depends(require_analyst)) -> dict:
    try:
        return {"excluidos": service.excluir_analises(str(ambiente_id), [str(i) for i in body.ids])}
    except service.HomologadaError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/analises/{analise_id}/relatorio.pdf")
def relatorio_pdf_analise(analise_id: UUID, _user: SessionUser = Depends(require_analyst)) -> Response:
    try:
        nome, conteudo = service.relatorio_pdf_analise(str(analise_id))
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return Response(conteudo, media_type="application/pdf", headers={
        "Content-Disposition": anexo(nome), "Cache-Control": "no-store",
    })


@router.get("/analises/{analise_id}/relatorio.csv")
def relatorio_csv_analise(analise_id: UUID, _user: SessionUser = Depends(require_analyst)) -> Response:
    try:
        nome, conteudo = service.relatorio_csv_analise(str(analise_id))
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return Response(conteudo, media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": anexo(nome), "Cache-Control": "no-store",
    })


@router.post("/analises/{analise_id}/homologar", response_model=AnaliseColaborativaResponseSchema)
def homologar_analise(analise_id: str, user: SessionUser = Depends(require_analyst)) -> AnaliseColaborativaResponseSchema:
    try:
        return service.homologar_analise(analise_id, str(user.id))
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/ambientes/{ambiente_id}/pesos-globais", response_model=AnaliseColaborativaResponseSchema, status_code=201)
def compor_pesos_globais(
    ambiente_id: UUID, body: PesosGlobaisCreateSchema, user: SessionUser = Depends(require_analyst),
) -> AnaliseColaborativaResponseSchema:
    try:
        return service.compor_pesos_globais(str(ambiente_id), body, str(user.id))
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/ambientes/{ambiente_id}", response_model=AmbienteColaborativoResponseSchema)
def obter_ambiente_id(
    ambiente_id: str,
    request: Request,
    _user: SessionUser = Depends(require_authenticated),
) -> AmbienteColaborativoResponseSchema:
    """Obtém todas as informações persistidas do ambiente colaborativo."""
    try:
        return service.obter_ambiente_id(ambiente_id, base_url=_base_url(request), gestao=_gestao(_user))
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/ambientes/{ambiente_id}/consolidar", response_model=AmbienteColaborativoResponseSchema)
def consolidar_ambiente(
    ambiente_id: str,
    request: Request,
    metodo: Literal["geometrica", "aritmetica", "mediana", "moda"] = "aritmetica",
    _user: SessionUser = Depends(require_analyst),
) -> AmbienteColaborativoResponseSchema:
    """Consolida as respostas consistentes pela medida de tendência central escolhida (AIJ)."""
    try:
        return service.consolidar_ambiente(ambiente_id, base_url=_base_url(request), metodo=metodo)
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/hierarquizacoes/{hierarquizacao_id}/ambiente", response_model=AmbienteColaborativoResponseSchema)
def obter_ambiente_hierarquizacao(
    hierarquizacao_id: UUID,
    request: Request,
    _user: SessionUser = Depends(require_authenticated),
) -> AmbienteColaborativoResponseSchema:
    """Obtém o ambiente colaborativo mais recente de uma configuração."""
    try:
        amb = service.obter_ambiente_hierarquizacao(hierarquizacao_id, base_url=_base_url(request), gestao=_gestao(_user))
        if not amb:
            raise HTTPException(status_code=404, detail="Ambiente colaborativo não encontrado.")
        return amb
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.delete("/ambientes/{ambiente_id}/convites/{email}", status_code=204)
def revogar_convite(ambiente_id: UUID, email: str, _user: SessionUser = Depends(require_analyst)):
    from api.repositories import convite_individual_repository
    try:
        convite_individual_repository.revogar(str(ambiente_id), email.strip().lower())
    except DatabaseUnavailableError as exc:
        raise HTTPException(503, "Não foi possível revogar o convite. Tente novamente.") from exc


@router.get("/modelo-pli")
def obter_modelo_formulario_pli(response: Response) -> dict:
    """Critérios do PLI-SP 2050 para o formulário-modelo público (sem gravação)."""
    response.headers["Cache-Control"] = "no-store"
    try:
        return service.obter_modelo_formulario_pli()
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/publico/{token}", response_model=AmbientePublicoSchema)
def obter_ambiente_publico(
    token: str,
    response: Response,
) -> AmbientePublicoSchema:
    """Metadados públicos do ambiente (participante)."""
    try:
        response.headers["Cache-Control"] = "no-store"
        return service.obter_ambiente_publico(token)
    except DemandaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/publico/{token}/acesso", response_model=AmbientePublicoSchema)
def validar_acesso_publico(
    token: str, body: AcessoColaborativoSchema, response: Response, request: Request,
) -> AmbientePublicoSchema:
    response.headers["Cache-Control"] = "no-store"
    try:
        return service.obter_ambiente_publico(
            token, email=body.email, token_acesso=body.token_acesso,
            sessao_inscricao=request.cookies.get(service.nome_cookie_inscricao(token)),
        )
    except DemandaValidationError as exc:
        raise _erro_preenchimento(exc) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc), headers={"Cache-Control": "no-store"}) from exc


@router.post("/publico/{token}/respostas", response_model=RespostaColaborativaResponseSchema, status_code=201)
def enviar_resposta(
    token: str,
    body: RespostaColaborativaCreateSchema,
    segundo_plano: BackgroundTasks,
    request: Request,
    response: Response,
) -> RespostaColaborativaResponseSchema:
    """Envia resposta colaborativa (RC < 0,10 obrigatório) e confirma o recebimento por e-mail."""
    try:
        response.headers["Cache-Control"] = "no-store"
        resposta = service.registrar_resposta(
            token, body, sessao_inscricao=request.cookies.get(service.nome_cookie_inscricao(token)),
        )
    except DemandaValidationError as exc:
        raise _erro_preenchimento(exc) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    segundo_plano.add_task(email_resposta_colaborador.notificar, resposta.ambiente_id, resposta.id)
    return resposta


@router.post("/publico/{token}/respostas/iniciar", response_model=RespostaColaborativaResponseSchema)
def iniciar_resposta_publica(
    token: str, body: RespostaColaborativaInicioSchema, request: Request, response: Response,
) -> RespostaColaborativaResponseSchema:
    try:
        response.headers["Cache-Control"] = "no-store"
        return service.iniciar_resposta(
            token, body, sessao_inscricao=request.cookies.get(service.nome_cookie_inscricao(token)),
        )
    except DemandaValidationError as exc:
        raise _erro_preenchimento(exc) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.patch("/publico/{token}/respostas/progresso", response_model=RespostaColaborativaResponseSchema)
def salvar_progresso_resposta_publica(
    token: str, body: RespostaColaborativaProgressoSchema, request: Request, response: Response,
) -> RespostaColaborativaResponseSchema:
    try:
        response.headers["Cache-Control"] = "no-store"
        return service.salvar_progresso_resposta(
            token, body, sessao_inscricao=request.cookies.get(service.nome_cookie_inscricao(token)),
        )
    except DemandaValidationError as exc:
        raise _erro_preenchimento(exc) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/publico/{token}/respostas/reiniciar", response_model=RespostaColaborativaResponseSchema)
def reiniciar_resposta_publica(
    token: str, body: RespostaColaborativaReinicioSchema, request: Request, response: Response,
) -> RespostaColaborativaResponseSchema:
    try:
        response.headers["Cache-Control"] = "no-store"
        return service.reiniciar_resposta(
            token, body, sessao_inscricao=request.cookies.get(service.nome_cookie_inscricao(token)),
        )
    except DemandaValidationError as exc:
        raise _erro_preenchimento(exc) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
