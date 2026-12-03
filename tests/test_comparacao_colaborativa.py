"""Testes — preenchimento colaborativo da matriz pareada AHP."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from api.exceptions import DemandaValidationError
from api.repositories import comparacao_colaborativa_repository as repo
from api.schemas.comparacao_colaborativa import AmbienteColaborativoUpdateSchema
from api.server import app
from api.services import comparacao_colaborativa_service as service
from api.services.session_service import SessionUser, cookie_name, create_token

AMBIENTE_ID = "22222222-2222-2222-2222-222222222222"
HIERARQUIZACAO_ID = "44444444-4444-4444-4444-444444444444"
CONFIG_ID = "55555555-5555-5555-5555-555555555555"
KEY = "A" * 43


@pytest.fixture(autouse=True)
def convites_sinteticos(monkeypatch):
    monkeypatch.setattr(service.convites_repo, "validar", lambda _, email, key: key == KEY)
    monkeypatch.setattr(service.convites_repo, "revogar", lambda *a: None)


def test_token_individual_tem_256_bits():
    tokens = {service.gerar_token_acesso() for _ in range(10)}
    assert len(tokens) == 10 and all(len(token) == 43 for token in tokens)


def test_token_legado_e_atomico_e_preserva_versao(monkeypatch):
    contexto = MagicMock()
    conn = contexto.__enter__.return_value
    conn.execute.return_value.fetchone.return_value = {"token_acesso": "012345"}
    monkeypatch.setattr(repo, "get_connection", lambda: contexto)
    versao = datetime.now(timezone.utc)
    with pytest.raises(DemandaValidationError, match="desativados"):
        repo.garantir_token_acesso(AMBIENTE_ID, versao, "999999")
    conn.execute.assert_not_called()


def test_token_legado_nao_grava_em_versao_obsoleta(monkeypatch):
    contexto = MagicMock()
    contexto.__enter__.return_value.execute.return_value.fetchone.return_value = None
    monkeypatch.setattr(repo, "get_connection", lambda: contexto)
    with pytest.raises(DemandaValidationError, match="desativados"):
        repo.garantir_token_acesso(AMBIENTE_ID, datetime.now(timezone.utc), "012345")


@pytest.mark.parametrize("operacao", ["acesso", "respostas/iniciar", "respostas/progresso", "respostas"])
@pytest.mark.parametrize("caso", [
    "ausente", "incorreto", "curto", "longo", "letras", "unicode",
    "email", "removido", "sem_codigo", "encerrado", "expirado",
])
def test_rotas_publicas_exigem_email_e_token_antes_de_ler_ou_gravar(monkeypatch, operacao, caso):
    row = _ambiente_row()
    payload = {
        "token_acesso": KEY, "email": "a@x.gov.br",
        "identificacao": {"nome_completo": "Outro nome permitido", "email": "a@x.gov.br", "instituicao": "Instituição"},
        "matriz_comparacao": [[1, 2], [0.5, 1]],
    }
    if caso == "ausente":
        del payload["token_acesso"]
    elif caso in {"incorreto", "curto", "longo", "letras", "unicode"}:
        payload["token_acesso"] = {
            "incorreto": "999999", "curto": "12345", "longo": "1234567",
            "letras": "abcdef", "unicode": "０１２３４５",
        }[caso]
    elif caso == "email":
        payload["email"] = payload["identificacao"]["email"] = "fora@x.gov.br"
    elif caso == "removido":
        row["convites"] = []
    elif caso == "sem_codigo":
        monkeypatch.setattr(service.convites_repo, "validar", lambda *a: False)
    elif caso == "encerrado":
        row["status"] = "encerrada"
    elif caso == "expirado":
        row["valido_ate"] = datetime(2000, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(repo, "get_ambiente_by_token", lambda _: row)
    acesso_respostas = MagicMock(side_effect=AssertionError("Não pode acessar respostas sem autorização"))
    monkeypatch.setattr(repo, "get_resposta_by_ambiente_email", acesso_respostas)
    client = TestClient(app)
    response = client.request(
        "PATCH" if operacao == "respostas/progresso" else "POST",
        f"/api/ahp/comparacao-colaborativa/publico/tok-abc/{operacao}", json=payload,
    )
    assert response.status_code == 422, response.text
    acesso_respostas.assert_not_called()


def test_validacao_normaliza_email_e_nao_retorna_codigo(monkeypatch):
    monkeypatch.setattr(repo, "get_ambiente_by_token", lambda _: _ambiente_row())
    monkeypatch.setattr(service.hierarq_repo, "get_by_id", lambda _: {"nome": "Teste"})
    response = TestClient(app).post("/api/ahp/comparacao-colaborativa/publico/tok-abc/acesso",
                                   json={"email": " A@X.GOV.BR ", "token_acesso": KEY})
    assert response.status_code == 200, response.text
    assert response.json()["email_autorizado"] is True
    assert response.json()["criterios"] == ["Custo", "Prazo"]
    assert "token_acesso" not in response.json()
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("operacao", ["acesso", "respostas/iniciar", "respostas/progresso", "respostas"])
def test_publico_bloqueia_julgamento_legado_misto_sem_reinterpretar_respostas(monkeypatch, operacao):
    row = _ambiente_row()
    row["criterios"].append({"criterio": "Espacial", "Etapa": "Fase 2"})
    monkeypatch.setattr(repo, "get_ambiente_by_token", lambda _: row)
    access = MagicMock(side_effect=AssertionError("Não ler respostas do julgamento incompatível"))
    monkeypatch.setattr(repo, "get_resposta_by_ambiente_email", access)
    payload = {
        "email": "a@x.gov.br", "token_acesso": KEY,
        "identificacao": {"nome_completo": "Ana", "email": "a@x.gov.br", "instituicao": "Instituição"},
        "matriz_comparacao": [[1, 1, 1], [1, 1, 1], [1, 1, 1]],
    }
    response = TestClient(app).request(
        "PATCH" if operacao == "respostas/progresso" else "POST",
        f"/api/ahp/comparacao-colaborativa/publico/tok-abc/{operacao}", json=payload,
    )
    assert response.status_code == 422, response.text
    assert "somente critérios da Fase 3" in response.json()["detail"]
    access.assert_not_called()
    assert len(row["criterios"]) == 3


@pytest.mark.parametrize("tipo_id,demandas", [
    (1, "os planos"), (2, "os programas"), (3, "os projetos"),
    (None, "as demandas"),
])
@pytest.mark.parametrize("objetivo", [None, "", "   ", "Objetivo específico cadastrado"])
def test_contexto_publico_descreve_objetivo_por_tipo(monkeypatch, tipo_id, demandas, objetivo):
    monkeypatch.setattr(repo, "get_ambiente_by_token", lambda _: _ambiente_row())
    monkeypatch.setattr(service.hierarq_repo, "get_by_id", lambda _: {
        "nome": "HIERARQUIZAÇÃO TESTE 01", "tipo_demanda_id": tipo_id, "objetivo": objetivo,
    })
    response = TestClient(app).get("/api/ahp/comparacao-colaborativa/publico/tok-abc")
    assert response.status_code == 200
    contexto = response.json()
    assert contexto["escopo"] == "HIERARQUIZAÇÃO TESTE 01"
    assert contexto["objetivo"] == (objetivo if objetivo and objetivo.strip() else (
        f"Hierarquizar {demandas} quanto à favorabilidade à sua implantação "
        "ou execução, com base nos critérios definidos para esta análise, "
        "para subsidiar a definição de prioridades."
    ))
    assert contexto["criterios"] == []
    assert contexto["email_autorizado"] is False
    assert "token_acesso" not in contexto


def test_contextualizacao_exibe_premissas_e_pares_apenas_do_convite_validado(monkeypatch):
    row = _ambiente_row(
        matriz_id=HIERARQUIZACAO_ID,
        matriz_nome="Matriz PLI-SP 2050",
        convites=[{"email": "a@x.gov.br", "dimensoes": ["Capacidade de entrega"]}],
        criterios=[
            {"Critério": "D1 · Eficiência logística", "Dimensão": "Mérito e resultados", "Etapa": "Fase 3", "Premissa": "Alívio de gargalos."},
            {"Critério": "D6 · Viabilidade", "Dimensão": "Capacidade de entrega", "Etapa": "Fase 3", "Premissa": "Menor esforço fiscal aumenta a prioridade."},
            {"Critério": "D7 · Riscos", "Dimensão": "Capacidade de entrega", "Etapa": "Fase 3", "Premissa": "Riscos de entrega maiores reduzem a prioridade."},
        ],
    )
    monkeypatch.setattr(repo, "get_ambiente_by_token", lambda _: row)
    client = TestClient(app)
    caminho = "/api/ahp/comparacao-colaborativa/publico/tok-abc"
    publico = client.get(caminho).json()
    contexto = publico["contextualizacao"]
    assert contexto["introducao"].startswith("O PLI-SP 2050 reúne demandas")
    assert contexto["exemplos"] == [] and contexto["orientacao"] == ""
    assert publico["criterios"] == []
    acesso = client.post(caminho + "/acesso", json={"email": "a@x.gov.br", "token_acesso": KEY})
    assert acesso.status_code == 200, acesso.text
    personalizado = acesso.json()["contextualizacao"]
    assert personalizado["introducao"] == contexto["introducao"]
    assert "2 critérios em 1 par." in personalizado["orientacao"]
    assert personalizado["exemplos"] == [
        "D6 · Viabilidade — Menor esforço fiscal aumenta a prioridade.",
        "D7 · Riscos — Riscos de entrega maiores reduzem a prioridade.",
    ]


def _client_autenticado(perfil: str = "GESTOR") -> TestClient:
    client = TestClient(app)
    user = SessionUser(
        id="11111111-1111-1111-1111-111111111111",
        email="colab@local",
        username=f"colab_{perfil}",
        nome="Colaborativo",
        tipo_usuario=perfil,
    )
    client.cookies.set(cookie_name(), create_token(user))
    return client


def test_excluir_inscricao_publica_exige_permissao_e_delimita_o_julgamento(monkeypatch):
    chamadas = []

    def excluir(ambiente_id, inscricao_id):
        chamadas.append((ambiente_id, inscricao_id))
        return ambiente_id == AMBIENTE_ID

    monkeypatch.setattr(repo, "delete_inscricao_publica", excluir)
    rota = "/api/ahp/comparacao-colaborativa/ambientes/{}/inscricoes/" + HIERARQUIZACAO_ID
    assert TestClient(app).delete(rota.format(AMBIENTE_ID)).status_code == 401
    assert _client_autenticado("VISUALIZADOR").delete(rota.format(AMBIENTE_ID)).status_code == 403
    assert chamadas == []
    gestor = _client_autenticado()
    assert gestor.delete(rota.format(AMBIENTE_ID)).status_code == 204
    assert gestor.delete(rota.format(HIERARQUIZACAO_ID)).status_code == 404
    assert chamadas == [(AMBIENTE_ID, HIERARQUIZACAO_ID), (HIERARQUIZACAO_ID, HIERARQUIZACAO_ID)]


def _repo_excluir_calculos(monkeypatch, linhas):
    """Repositório de análises com conexão simulada; devolve as instruções SQL executadas."""
    from api.repositories import comparacao_colaborativa_analise_repository as analise_repo

    sqls = []
    contexto = MagicMock()
    conn = contexto.__enter__.return_value

    def executar(consulta, params=None):
        sqls.append(consulta)
        resultado = MagicMock()
        resultado.fetchall.return_value = linhas if consulta.lstrip().startswith("SELECT") else [{"id": l["id"]} for l in linhas]
        return resultado

    conn.execute.side_effect = executar
    monkeypatch.setattr(analise_repo, "get_connection", lambda: contexto)
    return analise_repo, sqls


def test_excluir_calculo_remove_so_a_analise_e_preserva_respostas(monkeypatch):
    analise_id = "66666666-6666-6666-6666-666666666666"
    analise_repo, sqls = _repo_excluir_calculos(monkeypatch, [{"id": analise_id, "status": "calculada", "vigente": False}])
    monkeypatch.setattr(service, "analise_repo", analise_repo)
    assert service.excluir_analises(AMBIENTE_ID, [analise_id, analise_id]) == [analise_id]
    exclusoes = [s for s in sqls if s.lstrip().startswith("DELETE")]
    assert len(exclusoes) == 1 and "FROM ahp.comparacao_colaborativa_analise " in exclusoes[0]
    assert not any("comparacao_colaborativa_resposta" in s or "inscric" in s for s in exclusoes)
    assert not any(" LIKE " in s.upper() for s in sqls)


@pytest.mark.parametrize("linha", [
    {"status": "homologada", "vigente": True},
    {"status": "arquivada", "vigente": True},
    {"status": "homologada", "vigente": False},
], ids=["homologada_vigente", "vigente", "homologada"])
def test_excluir_calculo_bloqueia_analise_homologada(monkeypatch, linha):
    analise_id = "66666666-6666-6666-6666-666666666666"
    analise_repo, sqls = _repo_excluir_calculos(monkeypatch, [{"id": analise_id, **linha}])
    monkeypatch.setattr(service, "analise_repo", analise_repo)
    with pytest.raises(service.HomologadaError, match="homologada"):
        service.excluir_analises(AMBIENTE_ID, [analise_id])
    assert not any(s.lstrip().startswith("DELETE") for s in sqls)


def test_excluir_calculo_rejeita_ids_de_outro_ambiente(monkeypatch):
    analise_repo, sqls = _repo_excluir_calculos(monkeypatch, [])
    monkeypatch.setattr(service, "analise_repo", analise_repo)
    with pytest.raises(DemandaValidationError, match="não pertencem"):
        service.excluir_analises(AMBIENTE_ID, ["77777777-7777-7777-7777-777777777777"])
    assert not any(s.lstrip().startswith("DELETE") for s in sqls)


def test_rota_excluir_analises_exige_permissao_e_mapeia_bloqueios(monkeypatch):
    chamadas = []

    def excluir(ambiente_id, ids):
        chamadas.append((ambiente_id, ids))
        if ids == [CONFIG_ID]:
            raise service.HomologadaError("Uma análise homologada não pode ser excluída.")
        if ids == [HIERARQUIZACAO_ID]:
            raise DemandaValidationError("Há análises que não pertencem a este julgamento.")
        return ids

    monkeypatch.setattr(service, "excluir_analises", excluir)
    rota = f"/api/ahp/comparacao-colaborativa/ambientes/{AMBIENTE_ID}/analises"
    corpo = {"ids": [AMBIENTE_ID]}
    assert TestClient(app).request("DELETE", rota, json=corpo).status_code == 401
    assert _client_autenticado("VISUALIZADOR").request("DELETE", rota, json=corpo).status_code == 403
    assert chamadas == []
    gestor = _client_autenticado()
    resposta = gestor.request("DELETE", rota, json=corpo)
    assert resposta.status_code == 200 and resposta.json() == {"excluidos": [AMBIENTE_ID]}
    assert gestor.request("DELETE", rota, json={"ids": [CONFIG_ID]}).status_code == 409
    assert gestor.request("DELETE", rota, json={"ids": [HIERARQUIZACAO_ID]}).status_code == 422
    assert gestor.request("DELETE", rota, json={"ids": []}).status_code == 422


def _ambiente_row(**extra) -> dict:
    row = {
        "id": AMBIENTE_ID,
        "hierarquizacao_id": HIERARQUIZACAO_ID,
        "hierarquizacao_codigo": "HIER-001",
        "token": "tok-abc",
        "token_acesso": "012345",
        "convites": [{"email": "a@x.gov.br"}],
        "valido_ate": datetime(2030, 1, 1, tzinfo=timezone.utc),
        "status": "ativa",
        "criado_em": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "atualizado_em": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "total_respostas": 0,
        "matriz_consolidada": None,
        "criterios": [{"criterio": "Custo", "Etapa": "Fase 3"}, {"criterio": "Prazo", "Etapa": "Fase 3"}],
        "n_criterios": 2,
    }
    row.update(extra)
    return row


def test_resposta_administrativa_nao_expoe_chave_individual():
    resposta = service._ambiente_to_response(_ambiente_row(), gestao=True)
    assert resposta.token_acesso is None
    assert resposta.token == "tok-abc"
    assert "/tok-abc/" in resposta.url_publica
    assert "012345" not in resposta.url_publica


@pytest.mark.parametrize(("legado", "status", "exibe_analise"), [
    (False, "calculada", True),
    (True, "calculada", False),
    (True, "homologada", True),
])
def test_listagem_exibe_analise_salva_sem_converter_resultado_em_homologacao(legado, status, exibe_analise):
    criterios = [{"Critério": "Custo"}, {"Critério": "Prazo"}]
    analise = {
        "id": AMBIENTE_ID,
        "codigo": "ANL-TESTE",
        "nome": "Análise salva",
        "status": status,
        "metodo_agregacao": "aij_media_aritmetica",
        "criterios": criterios,
        "recorte_parcial": True,
        "matriz_consolidada": [[1.0, 2.0], [0.5, 1.0]],
        "pesos_consolidados": [2 / 3, 1 / 3],
        "lambda_max": 2.0,
        "indice_consistencia": 0.0,
        "indice_aleatorio": 0.0,
        "razao_consistencia": 0.0,
    }
    dados_legados = {"matriz_consolidada": [[1.0, 1.0], [1.0, 1.0]], "pesos_consolidados": [0.5, 0.5]} if legado else {}
    row = _ambiente_row(analise_exibida=analise, **dados_legados)
    resposta = service._ambiente_to_response(row, gestao=True)
    assert (resposta.consolidacao is not None) == legado
    assert (resposta.analise_exibida is not None) == exibe_analise
    if exibe_analise:
        assert resposta.analise_exibida.criterios == criterios
        assert resposta.analise_exibida.razao_consistencia == 0.0
        assert resposta.analise_exibida.metodo_agregacao == "aij_media_aritmetica"


def test_resposta_de_consulta_nao_expoe_configuracao_do_convite():
    row = _ambiente_row(
        email_remetente_alias="Alias privado",
        email_assunto="Assunto privado",
        email_mensagem="Mensagem privada com /public/analise-multicriterio/tok-abc/",
    )
    resposta = service._ambiente_to_response(row, gestao=False)
    assert resposta.email_mensagem == ""
    assert resposta.email_config_persistida is False
    assert resposta.token == "" and resposta.convites == [] and resposta.url_publica == ""
    assert resposta.lista_colaboradores == []


def test_alias_assunto_e_mensagem_do_convite_persistem_no_julgamento(monkeypatch):
    atual = _ambiente_row(status="ativa")
    monkeypatch.setattr(repo, "get_ambiente_by_id", lambda _: dict(atual))
    monkeypatch.setattr(repo, "list_respostas", lambda _: [])
    capturado = {}
    monkeypatch.setattr(repo, "update_ambiente", lambda _, data: capturado.update(data) or {**atual, **data})
    resposta = service.atualizar_ambiente(
        AMBIENTE_ID,
        AmbienteColaborativoUpdateSchema(
            email_remetente_alias="SICARD-PLI Editado",
            email_assunto="Assunto editado",
            email_mensagem="Mensagem editada\n/public/analise-multicriterio/formulario-comparacao-pareada/tok-abc/",
        ),
    )
    assert capturado == {
        "email_remetente_alias": "SICARD-PLI Editado",
        "email_assunto": "Assunto editado",
        "email_mensagem": "Mensagem editada\n/public/analise-multicriterio/formulario-comparacao-pareada/tok-abc/",
    }
    assert resposta.email_remetente_alias == "SICARD-PLI Editado"
    assert resposta.email_assunto == "Assunto editado"
    assert resposta.email_mensagem.startswith("Mensagem editada")
    assert resposta.email_config_persistida is True


def test_link_do_formulario_e_normalizado_pelo_backend_e_nao_pode_ser_alterado(monkeypatch):
    atual = _ambiente_row(status="ativa")
    monkeypatch.setattr(repo, "get_ambiente_by_id", lambda _: dict(atual))
    monkeypatch.setattr(repo, "list_respostas", lambda _: [])
    capturado = {}
    monkeypatch.setattr(repo, "update_ambiente", lambda _, data: capturado.update(data) or {**atual, **data})

    service.atualizar_ambiente(
        AMBIENTE_ID,
        AmbienteColaborativoUpdateSchema(
            email_mensagem=(
                "Texto editável\n"
                "https://endereco-incorreto.example/public/analise-multicriterio/"
                "formulario-comparacao-pareada/tok-abc/\nAssinatura editável"
            )
        ),
        base_url="https://sicard.example/sicard",
    )

    assert capturado["email_mensagem"] == (
        "Texto editável\n"
        "https://sicard.example/sicard/public/analise-multicriterio/"
        "formulario-comparacao-pareada/tok-abc/\nAssinatura editável"
    )


@pytest.mark.parametrize("status", ["encerrada", "consolidada"])
def test_reabre_julgamento_com_prazo_futuro_preservando_respostas(monkeypatch, status):
    atual = _ambiente_row(status=status, total_respostas=1)
    monkeypatch.setattr(repo, "get_ambiente_by_id", lambda _: dict(atual))
    monkeypatch.setattr(repo, "list_ambientes", lambda: [atual])
    monkeypatch.setattr(repo, "list_respostas", lambda _: [{"status": "enviada"}])
    captured = {}
    def update(_, data):
        captured.update(data)
        return {**atual, **data}
    monkeypatch.setattr(repo, "update_ambiente", update)
    result = service.atualizar_ambiente(AMBIENTE_ID, AmbienteColaborativoUpdateSchema(
        reabrir=True, valido_ate="2035-12-31T23:59:59+00:00"))
    assert result.status == "ativa"
    assert result.total_respostas == 1
    assert set(captured) == {"status", "valido_ate"}
    with pytest.raises(DemandaValidationError):
        service.atualizar_ambiente(AMBIENTE_ID, AmbienteColaborativoUpdateSchema(reabrir=True))
    with pytest.raises(DemandaValidationError):
        service.atualizar_ambiente(AMBIENTE_ID, AmbienteColaborativoUpdateSchema(
            reabrir=True, valido_ate="2020-01-01T00:00:00+00:00"))


def test_prazo_vencido_inalterado_nao_bloqueia_edicao_mas_novo_prazo_passado_explica(monkeypatch):
    vencido = datetime(2020, 5, 10, 2, 59, 59, tzinfo=timezone.utc)
    atual = _ambiente_row(status="ativa", valido_ate=vencido)
    monkeypatch.setattr(repo, "get_ambiente_by_id", lambda _: dict(atual))
    monkeypatch.setattr(repo, "list_respostas", lambda _: [])
    captured = {}
    monkeypatch.setattr(repo, "update_ambiente", lambda _, data: captured.update(data) or {**atual, **data})
    service.atualizar_ambiente(AMBIENTE_ID, AmbienteColaborativoUpdateSchema(
        nome="Renomeado", valido_ate=vencido.isoformat()))
    assert captured == {"nome": "Renomeado"}
    with pytest.raises(DemandaValidationError) as erro:
        service.atualizar_ambiente(AMBIENTE_ID, AmbienteColaborativoUpdateSchema(
            valido_ate="2021-03-01T02:59:59+00:00"))
    assert "28/02/2021" in str(erro.value)
    assert erro.value.field == "valido_ate" and "Data limite" in erro.value.sugestao


def test_atualiza_todos_os_campos_da_configuracao_do_preenchimento(monkeypatch) -> None:
    atual = _ambiente_row(config_tipo="portfolio", config_id=HIERARQUIZACAO_ID, total_respostas=0)
    captured: dict = {}
    monkeypatch.setattr(repo, "get_ambiente_by_id", lambda _id: dict(atual))
    monkeypatch.setattr(repo, "get_active_ambiente_by_config", lambda *_args: None)
    monkeypatch.setattr(repo, "list_respostas", lambda _id: [])
    monkeypatch.setattr(
        service.config_repo,
        "get_by_id",
        lambda *_args: {
            "id": CONFIG_ID,
            "codigo": "CFG-EDITADA",
            "nome": "Configuração editada",
            "hierarquizacao_id": HIERARQUIZACAO_ID,
            "criterios": [{"criterio": "Custo", "Etapa": "Fase 3"}, {"criterio": "Prazo", "Etapa": "Fase 3"}],
        },
    )

    def fake_update(_id: str, data: dict) -> dict:
        captured.update(data)
        return {**atual, **data}

    monkeypatch.setattr(repo, "update_ambiente", fake_update)
    service.atualizar_ambiente(
        AMBIENTE_ID,
        AmbienteColaborativoUpdateSchema.model_validate({
            "config_tipo": "avulsa",
            "config_id": CONFIG_ID,
            "convites": [{"email": "novo@x.gov.br"}],
            "valido_ate": "2031-01-31T23:59:59+00:00",
        }),
    )

    assert captured["config_tipo"] == "avulsa"
    assert captured["config_id"] == CONFIG_ID
    assert captured["config_avulsa_id"] == CONFIG_ID
    assert captured["config_portfolio_id"] is None
    assert captured["config_codigo"] == "CFG-EDITADA"
    assert captured["n_criterios"] == 2
    assert captured["convites"] == [{"email": "novo@x.gov.br", "nome": None}]
    assert captured["valido_ate"].year == 2031


def test_atualiza_ambiente_a_partir_da_hierarquizacao_selecionada(monkeypatch) -> None:
    atual = _ambiente_row(total_respostas=0)
    nova_hierarquizacao_id = "66666666-6666-6666-6666-666666666666"
    captured: dict = {}
    monkeypatch.setattr(repo, "get_ambiente_by_id", lambda _id: dict(atual))
    monkeypatch.setattr(repo, "get_ambiente_by_hierarquizacao", lambda _id: None)
    monkeypatch.setattr(repo, "list_respostas", lambda _id: [])
    monkeypatch.setattr(
        service.hierarq_repo,
        "get_by_id",
        lambda _id: {
            "id": nova_hierarquizacao_id,
            "codigo": "HIER-NOVA",
            "nome": "Nova hierarquização",
            "dados_hierarquizacao": {
                "cabecalho_grupo": {
                    "matriz_premissas_criterios": {
                        "linhas": [
                            {"criterio": "Custo", "premissa": "Menor é melhor", "Etapa": "Fase 3"},
                            {"criterio": "Prazo", "premissa": "Menor é melhor", "Etapa": "Fase 3"},
                        ]
                    }
                }
            },
        },
    )

    def fake_update(_id: str, data: dict) -> dict:
        captured.update(data)
        return {**atual, **data}

    monkeypatch.setattr(repo, "update_ambiente", fake_update)
    resposta = service.atualizar_ambiente(
        AMBIENTE_ID,
        AmbienteColaborativoUpdateSchema.model_validate({"hierarquizacao_id": nova_hierarquizacao_id}),
    )

    assert captured["hierarquizacao_id"] == nova_hierarquizacao_id
    assert captured["hierarquizacao_codigo"] == "HIER-NOVA"
    assert captured["config_id"] is None
    assert captured["criterios"][0]["premissa"] == "Menor é melhor"
    assert resposta.hierarquizacao_nome == "Nova hierarquização"


def _resposta_row(matriz, *, consistente=True, email="a@x.gov.br") -> dict:
    return {
        "id": "33333333-3333-3333-3333-333333333333",
        "ambiente_id": AMBIENTE_ID,
        "nome_completo": "Ana",
        "email": email,
        "instituicao": "SP Águas",
        "matriz_comparacao": matriz,
        "lambda_max": 2.0,
        "indice_consistencia": 0.0,
        "indice_aleatorio": 0.0,
        "razao_consistencia": 0.0,
        "consistente": consistente,
        "estatisticas": {},
        "enviado_em": datetime(2026, 1, 2, tzinfo=timezone.utc),
    }


def _ambiente_dimensoes():
    return _ambiente_row(
        criterios=[{"Critério": "Custo", "Dimensão": "Financeira", "Etapa": "Fase 3"}, {"Critério": "Retorno", "Dimensão": "Financeira", "Etapa": "Fase 3"},
                   {"Critério": "Acesso", "Dimensão": "Social", "Etapa": "Fase 3"}, {"Critério": "Equidade", "Dimensão": "Social", "Etapa": "Fase 3"}],
        n_criterios=4, convites=[{"email": "a@x.gov.br", "dimensoes": ["Social"]},
                                {"email": "b@x.gov.br", "dimensoes": ["Financeira", "Social"]}],
    )


def test_formulario_publico_limita_criterios_por_email(monkeypatch):
    row = _ambiente_dimensoes()
    monkeypatch.setattr(repo, "get_ambiente_by_token", lambda _: row)
    monkeypatch.setattr(service.hierarq_repo, "get_by_id", lambda _: {"nome": "Teste"})
    assert service.obter_ambiente_publico("tok-abc").criterios == []
    assert service.obter_ambiente_publico("tok-abc", "a@x.gov.br", KEY).criterios == ["Acesso", "Equidade"]
    assert len(service.obter_ambiente_publico("tok-abc", "b@x.gov.br", KEY).criterios) == 4


@pytest.mark.parametrize("dimensoes", [[], ["Inexistente"], ["Social", "Social"]])
def test_recusa_dimensoes_invalidas(dimensoes):
    with pytest.raises(DemandaValidationError):
        service._validar_dimensoes([{"dimensoes": dimensoes}], _ambiente_dimensoes()["criterios"])


def test_snapshot_recorte_nao_aceita_estatisticas_forjadas():
    row = _ambiente_dimensoes()
    stats = service._estatisticas_recorte(row, "a@x.gov.br", {"criterios_atribuidos": row["criterios"], "duracao_ms": 10})
    assert service._criterio_nomes(stats["criterios_atribuidos"]) == ["Acesso", "Equidade"]
    assert stats["dimensoes_atribuidas"] == ["Social"]
    assert stats["duracao_ms"] == 10


def test_resposta_dimensoes_valida_tamanho_e_grava_snapshot(monkeypatch):
    from api.schemas.comparacao_colaborativa import RespostaColaborativaCreateSchema
    row = _ambiente_dimensoes()
    monkeypatch.setattr(repo, "get_ambiente_by_token", lambda _: row)
    monkeypatch.setattr(repo, "get_resposta_by_ambiente_email", lambda *_: None)
    inserted = MagicMock(side_effect=lambda data: {**_resposta_row(data["matriz_comparacao"]), **data})
    monkeypatch.setattr(repo, "insert_resposta", inserted)
    payload = RespostaColaborativaCreateSchema(
        token_acesso=KEY, identificacao={"nome_completo": "Ana", "email": "a@x.gov.br", "instituicao": "Teste"},
        matriz_comparacao=[[1, 2], [.5, 1]],
    )
    result = service.registrar_resposta("tok-abc", payload)
    assert service._criterio_nomes(result.estatisticas["criterios_atribuidos"]) == ["Acesso", "Equidade"]
    payload.matriz_comparacao = [[1] * 4 for _ in range(4)]
    with pytest.raises(DemandaValidationError):
        service.registrar_resposta("tok-abc", payload)
    assert inserted.call_count == 1


def test_recortes_diferentes_mesmo_tamanho_nao_sao_agregados():
    row = _ambiente_dimensoes()
    social = {**_resposta_row([[1, 1], [1, 1]]), "estatisticas": {"criterios_atribuidos": row["criterios"][2:]}}
    financeira = {**_resposta_row([[1, 1], [1, 1]], email="b@x.gov.br"), "estatisticas": {"criterios_atribuidos": row["criterios"][:2]}}
    with pytest.raises(DemandaValidationError, match="mesmo recorte"):
        service._recorte_analise(row, [social, financeira])
    assert service._recorte_analise(row, [social]) == row["criterios"][2:]


def test_nao_altera_recorte_apos_inicio(monkeypatch):
    row = _ambiente_dimensoes()
    resposta = {**_resposta_row([[1, 1], [1, 1]]), "status": "em_preenchimento",
                "estatisticas": service._estatisticas_recorte(row, "a@x.gov.br", None)}
    monkeypatch.setattr(repo, "get_ambiente_by_id", lambda _: row)
    monkeypatch.setattr(repo, "list_respostas", lambda _: [resposta])
    update = MagicMock()
    monkeypatch.setattr(repo, "update_ambiente", update)
    with pytest.raises(DemandaValidationError, match="recorte"):
        service.atualizar_ambiente(AMBIENTE_ID, AmbienteColaborativoUpdateSchema(
            convites=[{"email": "a@x.gov.br", "dimensoes": ["Financeira"]}],
        ))
    update.assert_not_called()


def test_confirmacao_salva_lista_com_grupos_e_exige_versao_atual(monkeypatch):
    atual = _ambiente_dimensoes()
    monkeypatch.setattr(repo, "get_ambiente_by_id", lambda _: atual)
    monkeypatch.setattr(repo, "list_respostas", lambda _: [])
    atualizar = MagicMock(side_effect=lambda _, dados, **kwargs: {
        **atual, **dados, "lista_colaboradores": dados["convites"],
    })
    monkeypatch.setattr(repo, "update_ambiente", atualizar)
    payload = AmbienteColaborativoUpdateSchema(
        versao_lista_colaboradores=atual["atualizado_em"],
        convites=[{"nome": "Ana", "email": "a@x.gov.br", "dimensoes": None, "instituicao": " Instituto Alfa "},
                  {"nome": "Bia", "email": "b@x.gov.br", "dimensoes": ["Financeira"]}],
    )
    resultado = service.atualizar_ambiente(AMBIENTE_ID, payload)
    lista = [{"email": "a@x.gov.br", "nome": "Ana", "instituicao": "Instituto Alfa"},
             {"email": "b@x.gov.br", "nome": "Bia", "dimensoes": ["Financeira"]}]
    atualizar.assert_called_once_with(AMBIENTE_ID, {"convites": lista}, atualizado_em_esperado=atual["atualizado_em"])
    assert resultado.lista_colaboradores == lista

    atualizar.side_effect = None
    atualizar.return_value = None
    with pytest.raises(DemandaValidationError, match="alterado depois"):
        service.atualizar_ambiente(AMBIENTE_ID, payload)


def test_nao_homologa_pesos_locais_como_globais(monkeypatch):
    row = _ambiente_dimensoes()
    monkeypatch.setattr(repo, "get_ambiente_by_id", lambda _: row)
    monkeypatch.setattr(service.analise_repo, "get_by_id", lambda _: {
        "ambiente_id": AMBIENTE_ID, "consistente": True,
        "estatisticas_analise": {"criterios_atribuidos": row["criterios"][2:]},
    })
    gravar = MagicMock()
    monkeypatch.setattr(repo, "atualizar_consolidacao", gravar)
    with pytest.raises(DemandaValidationError, match="recorte"):
        service.homologar_analise("analise-local")
    gravar.assert_not_called()


def test_espaco_analitico_separa_recortes_mesmo_tamanho(monkeypatch):
    row = _ambiente_dimensoes()
    respostas = [
        {**_resposta_row([[1, 1], [1, 1]]), "estatisticas": {"criterios_atribuidos": row["criterios"][2:]}},
        {**_resposta_row([[1, 2], [.5, 1]], email="b@x.gov.br"), "id": "outra",
         "estatisticas": {"criterios_atribuidos": row["criterios"][:2]}},
    ]
    monkeypatch.setattr(repo, "get_ambiente_by_id", lambda _: row)
    monkeypatch.setattr(repo, "list_respostas", lambda _: respostas)
    monkeypatch.setattr(service, "listar_analises", lambda _: [])
    result = service.obter_espaco_analitico(AMBIENTE_ID)
    assert len(result["recortes"]) == 2
    assert result["estatisticas"]["por_par"] == []
    assert result["recortes"][0]["estatisticas"]["por_par"][0]["criterio_a"] == "Acesso"
    assert result["recortes"][1]["estatisticas"]["por_par"][0]["criterio_a"] == "Custo"


# ------------------------------------------------------------------
# média geométrica (AIJ)
# ------------------------------------------------------------------

def test_media_geometrica_de_uma_matriz_e_identidade() -> None:
    m = [[1.0, 3.0], [1 / 3, 1.0]]

    resultado = service.media_geometrica_matrizes([m])

    for i in range(2):
        for j in range(2):
            assert resultado[i][j] == pytest.approx(m[i][j])


def test_media_geometrica_preserva_reciprocidade() -> None:
    m1 = [[1.0, 3.0], [1 / 3, 1.0]]
    m2 = [[1.0, 1 / 5], [5.0, 1.0]]

    resultado = service.media_geometrica_matrizes([m1, m2])

    assert resultado[0][1] == pytest.approx((3.0 * (1 / 5)) ** 0.5)
    assert resultado[0][1] * resultado[1][0] == pytest.approx(1.0)
    assert resultado[0][0] == pytest.approx(1.0)


def test_media_geometrica_rejeita_dimensoes_diferentes() -> None:
    m1 = [[1.0, 2.0], [0.5, 1.0]]
    m2 = [[1.0]]

    with pytest.raises(DemandaValidationError):
        service.media_geometrica_matrizes([m1, m2])


def test_media_geometrica_rejeita_valores_nao_positivos() -> None:
    m = [[1.0, 0.0], [0.5, 1.0]]

    with pytest.raises(DemandaValidationError):
        service.media_geometrica_matrizes([m])


def test_media_geometrica_sem_matrizes_e_erro() -> None:
    with pytest.raises(DemandaValidationError):
        service.media_geometrica_matrizes([])


def test_agregar_matrizes_aplica_a_medida_escolhida() -> None:
    m1 = [[1.0, 3.0], [1 / 3, 1.0]]
    m2 = [[1.0, 9.0], [1 / 9, 1.0]]
    m3 = [[1.0, 9.0], [1 / 9, 1.0]]
    esperado = {"aritmetica": 7.0, "geometrica": (3 * 9 * 9) ** (1 / 3), "mediana": 9.0, "moda": 9.0}
    for metodo, valor in esperado.items():
        agregada = service.agregar_matrizes([m1, m2, m3], metodo)
        assert agregada[0][1] == pytest.approx(valor), metodo
        assert agregada[1][0] == pytest.approx(1 / valor), metodo
    with pytest.raises(DemandaValidationError):
        service.agregar_matrizes([m1], "inexistente")


def test_media_aritmetica_preserva_reciprocidade_e_diagonal() -> None:
    m1 = [[1.0, 3.0], [1 / 3, 1.0]]
    m2 = [[1.0, 1 / 5], [5.0, 1.0]]

    resultado = service.media_aritmetica_matrizes([m1, m2])

    assert resultado[0][1] == pytest.approx((3.0 + 1 / 5) / 2)
    assert resultado[0][1] * resultado[1][0] == pytest.approx(1.0)
    assert resultado[0][0] == pytest.approx(1.0)


def test_media_aritmetica_rejeita_dimensoes_diferentes_e_nao_positivos() -> None:
    with pytest.raises(DemandaValidationError):
        service.media_aritmetica_matrizes([[[1.0, 2.0], [0.5, 1.0]], [[1.0]]])
    with pytest.raises(DemandaValidationError):
        service.media_aritmetica_matrizes([[[1.0, 0.0], [0.5, 1.0]]])


def test_resposta_usa_snapshot_de_criterios_e_ambiente_correto(monkeypatch) -> None:
    gravado: dict = {}
    monkeypatch.setattr(repo, "get_ambiente_by_token", lambda _token: _ambiente_row())
    monkeypatch.setattr(repo, "get_resposta_by_ambiente_email", lambda _ambiente, _email: None)
    monkeypatch.setattr(
        service.hierarq_repo,
        "get_by_id",
        lambda *_args: {"dados_hierarquizacao": {"criterios": [{"criterio": "A"}, {"criterio": "B"}, {"criterio": "C"}]}},
    )

    def fake_insert(data: dict) -> dict:
        gravado.update(data)
        return _resposta_row(data["matriz_comparacao"])

    monkeypatch.setattr(repo, "insert_resposta", fake_insert)
    payload = service.RespostaColaborativaCreateSchema.model_validate({
        "token_acesso": KEY,
        "identificacao": {
            "nome_completo": "Ana",
            "email": "A@X.GOV.BR",
            "instituicao": "SP Águas",
        },
        "matriz_comparacao": [[1.0, 3.0], [1 / 3, 1.0]],
    })

    service.registrar_resposta("tok-abc", payload)

    assert gravado["ambiente_id"] == AMBIENTE_ID
    assert gravado["email"] == "a@x.gov.br"


@pytest.mark.parametrize("matriz", (
    [[2.0, 3.0], [1 / 3, 1.0]],
    [[1.0, 3.0], [0.5, 1.0]],
    [[1.0, 0.0], [1.0, 1.0]],
))
def test_resposta_rejeita_matriz_ahp_invalida(monkeypatch, matriz) -> None:
    monkeypatch.setattr(repo, "get_ambiente_by_token", lambda _token: _ambiente_row())
    monkeypatch.setattr(repo, "get_resposta_by_ambiente_email", lambda _ambiente, _email: None)
    payload = service.RespostaColaborativaCreateSchema.model_validate({
        "token_acesso": KEY,
        "identificacao": {
            "nome_completo": "Ana",
            "email": "a@x.gov.br",
            "instituicao": "SP Águas",
        },
        "matriz_comparacao": matriz,
    })

    with pytest.raises(DemandaValidationError):
        service.registrar_resposta("tok-abc", payload)


# ------------------------------------------------------------------
# consolidação do ambiente
# ------------------------------------------------------------------

def test_consolidar_ambiente_sem_respostas_consistentes_e_erro(monkeypatch) -> None:
    monkeypatch.setattr(repo, "get_ambiente_by_id", lambda _id: _ambiente_row())
    monkeypatch.setattr(
        repo,
        "list_respostas",
        lambda _id: [_resposta_row([[1.0, 2.0], [0.5, 1.0]], consistente=False)],
    )

    with pytest.raises(DemandaValidationError):
        service.consolidar_ambiente(AMBIENTE_ID)


def test_consolidar_ambiente_grava_media_geometrica_e_status(monkeypatch) -> None:
    respostas = [
        _resposta_row([[1.0, 3.0], [1 / 3, 1.0]], email="a@x.gov.br"),
        _resposta_row([[1.0, 1 / 3], [3.0, 1.0]], email="b@x.gov.br"),
    ]
    gravado: dict = {}

    def fake_atualizar(ambiente_id: str, data: dict, hierarquizacao_data: dict | None = None) -> dict:
        gravado.update(data)
        gravado["hierarquizacao_data"] = hierarquizacao_data
        return _ambiente_row(
            status=data["status"],
            matriz_consolidada=data["matriz_consolidada"],
            pesos_consolidados=data["pesos_consolidados"],
            lambda_max=data["lambda_max"],
            indice_consistencia=data["indice_consistencia"],
            indice_aleatorio=data["indice_aleatorio"],
            razao_consistencia=data["razao_consistencia"],
            consistente=data["consistente"],
            respostas_consolidadas=data["respostas_consolidadas"],
            consolidado_em=data["consolidado_em"],
        )

    monkeypatch.setattr(repo, "get_ambiente_by_id", lambda _id: _ambiente_row())
    monkeypatch.setattr(repo, "list_respostas", lambda _id: respostas)
    monkeypatch.setattr(repo, "atualizar_consolidacao", fake_atualizar)
    monkeypatch.setattr(
        service.hierarq_repo,
        "get_by_id",
        lambda _id: {
            "codigo": "HIER-001",
            "dados_hierarquizacao": {
                "criterios": [{"criterio": "Custo", "Etapa": "Fase 3"}, {"criterio": "Prazo", "Etapa": "Fase 3"}]
            },
        },
    )

    resultado = service.consolidar_ambiente(AMBIENTE_ID)

    assert gravado["status"] == "consolidada"
    assert gravado["respostas_consolidadas"] == 2
    # média aritmética de 3 e 1/3 → 5/3, com o recíproco no triângulo inferior
    assert gravado["matriz_consolidada"][0][1] == pytest.approx(5 / 3)
    assert gravado["matriz_consolidada"][1][0] == pytest.approx(3 / 5)
    assert gravado["consistente"] is True
    assert gravado["hierarquizacao_data"]["comparacao_colaborativa"]["modo_preenchimento"] == "colaborativo"
    assert gravado["hierarquizacao_data"]["comparacao_colaborativa"]["matriz_comparacao"][0][1] == pytest.approx(5 / 3)
    assert resultado.status == "consolidada"
    assert resultado.consolidacao is not None
    assert resultado.consolidacao.respostas_consolidadas == 2
    assert resultado.total_respostas == 2


# ------------------------------------------------------------------
# resolução de rotas (sufixo fixo antes da rota genérica tipo/codigo)
# ------------------------------------------------------------------

def test_rota_respostas_resolve_para_listar_respostas(monkeypatch) -> None:
    chamado: dict = {}

    def fake_listar(ambiente_id: str):
        chamado["ambiente_id"] = ambiente_id
        return []

    monkeypatch.setattr(service, "listar_respostas", fake_listar)
    client = _client_autenticado("GESTOR")

    resp = client.get(
        f"/api/ahp/comparacao-colaborativa/ambientes/{AMBIENTE_ID}/respostas"
    )

    assert resp.status_code == 200
    assert chamado["ambiente_id"] == AMBIENTE_ID
    assert resp.json() == []


def test_rota_central_lista_respostas_globais(monkeypatch) -> None:
    chamado = {"executou": False}

    def fake_listar():
        chamado["executou"] = True
        return []

    monkeypatch.setattr(service, "listar_respostas_central", fake_listar)
    resp = _client_autenticado("GESTOR").get(
        "/api/ahp/comparacao-colaborativa/respostas"
    )

    assert resp.status_code == 200
    assert chamado["executou"] is True
    assert resp.json() == []


def test_rota_lista_configuracoes_das_duas_tabelas(monkeypatch) -> None:
    itens = [
        {"id": "1", "tipo": "avulsa", "codigo": "AV-1", "nome": "Avulsa", "alias": "Avulsa — AV-1"},
        {"id": "2", "tipo": "portfolio", "codigo": "PF-1", "nome": "Portfólio", "alias": "Portfólio — PF-1"},
    ]
    monkeypatch.setattr(service, "listar_configuracoes_origem", lambda: itens)
    resp = _client_autenticado("GESTOR").get(
        "/api/ahp/comparacao-colaborativa/configuracoes"
    )
    assert resp.status_code == 200
    assert resp.json() == itens


def test_rota_atualiza_resposta_inline(monkeypatch) -> None:
    captured = {}
    row = _resposta_row([[1.0, 2.0], [0.5, 1.0]])

    def fake_update(resposta_id, payload):
        captured.update({"id": resposta_id, **payload.model_dump(exclude_none=True)})
        row.update(payload.model_dump(exclude_none=True))
        return service._resposta_to_response(row)

    monkeypatch.setattr(service, "atualizar_resposta", fake_update)
    resp = _client_autenticado().patch(
        f"/api/ahp/comparacao-colaborativa/respostas/{row['id']}",
        json={"nome_completo": "Ana Silva", "email": "ana@x.gov.br", "instituicao": "SLT"},
    )
    assert resp.status_code == 200
    assert captured["id"] == row["id"]
    assert resp.json()["nome_completo"] == "Ana Silva"


@pytest.mark.parametrize(
    "recurso,identificador",
    [("ambientes", AMBIENTE_ID), ("respostas", "33333333-3333-3333-3333-333333333333")],
)
def test_rotas_excluem_registro_colaborativo(monkeypatch, recurso, identificador) -> None:
    chamado = []
    nome = "excluir_ambiente" if recurso == "ambientes" else "excluir_resposta"
    monkeypatch.setattr(service, nome, chamado.append)
    resp = _client_autenticado().delete(
        f"/api/ahp/comparacao-colaborativa/{recurso}/{identificador}"
    )
    assert resp.status_code == 204
    assert chamado == [identificador]


def test_rota_lista_todas_as_rodadas_da_configuracao(monkeypatch) -> None:
    chamado: dict = {}

    def fake_listar(hierarquizacao_id, *, base_url: str = "", gestao=False):
        chamado["hierarquizacao_id"] = str(hierarquizacao_id)
        return []

    monkeypatch.setattr(service, "listar_ambientes_hierarquizacao", fake_listar)
    client = _client_autenticado("GESTOR")
    resp = client.get(
        "/api/ahp/comparacao-colaborativa/hierarquizacoes/44444444-4444-4444-4444-444444444444/ambientes"
    )

    assert resp.status_code == 200
    assert chamado == {"hierarquizacao_id": HIERARQUIZACAO_ID}
    assert resp.json() == []


def test_rota_consolidar_resolve_para_consolidar_ambiente(monkeypatch) -> None:
    chamado: dict = {}

    def fake_consolidar(ambiente_id: str, *, base_url: str = "", metodo: str = "aritmetica"):
        chamado["ambiente_id"] = ambiente_id
        chamado["metodo"] = metodo
        row = _ambiente_row(
            status="consolidada",
            matriz_consolidada=[[1.0, 1.0], [1.0, 1.0]],
            pesos_consolidados=[0.5, 0.5],
            lambda_max=2.0,
            indice_consistencia=0.0,
            indice_aleatorio=0.0,
            razao_consistencia=0.0,
            consistente=True,
            respostas_consolidadas=2,
            consolidado_em=datetime(2026, 1, 3, tzinfo=timezone.utc),
            total_respostas=2,
        )
        return service._ambiente_to_response(row, base_url=base_url)

    monkeypatch.setattr(service, "consolidar_ambiente", fake_consolidar)
    client = _client_autenticado("GESTOR")

    resp = client.post(
        f"/api/ahp/comparacao-colaborativa/ambientes/{AMBIENTE_ID}/consolidar"
    )

    assert resp.status_code == 200
    assert chamado["ambiente_id"] == AMBIENTE_ID
    corpo = resp.json()
    assert corpo["status"] == "consolidada"
    assert corpo["consolidacao"]["respostas_consolidadas"] == 2


# ------------------------------------------------------------------
# fluxo completo via HTTP com repositório fake em memória
# ------------------------------------------------------------------

class _FakeRepo:
    """Repositório em memória replicando o contrato do repositório real."""

    def __init__(self) -> None:
        self.ambientes: dict[str, dict] = {}
        self.respostas: list[dict] = []
        self._seq = 0

    def _next_id(self) -> str:
        self._seq += 1
        return f"00000000-0000-0000-0000-{self._seq:012d}"

    def insert_ambiente(self, data: dict) -> dict:
        agora = datetime.now(timezone.utc)
        row = dict(data)
        row.update({"id": self._next_id(), "criado_em": agora, "atualizado_em": agora})
        self.ambientes[row["id"]] = row
        return dict(row)

    def get_ambiente_by_token(self, token: str):
        for row in self.ambientes.values():
            if row["token"] == token:
                return dict(row)
        return None

    def get_ambiente_by_hierarquizacao(self, hierarquizacao_id):
        candidatos = [
            r for r in self.ambientes.values()
            if r["hierarquizacao_id"] == str(hierarquizacao_id)
        ]
        if not candidatos:
            return None
        row = dict(sorted(candidatos, key=lambda r: r["criado_em"])[-1])
        row["total_respostas"] = len(self.list_respostas(row["id"]))
        return row

    def get_ambiente_by_id(self, ambiente_id: str):
        row = self.ambientes.get(ambiente_id)
        if not row:
            return None
        row = dict(row)
        row["total_respostas"] = len(self.list_respostas(ambiente_id))
        return row

    def list_ambientes_by_hierarquizacao(self, hierarquizacao_id):
        return [
            self.get_ambiente_by_id(r["id"])
            for r in sorted(self.ambientes.values(), key=lambda item: item["criado_em"], reverse=True)
            if r["hierarquizacao_id"] == str(hierarquizacao_id)
        ]

    def list_ambientes(self):
        return [self.get_ambiente_by_id(row["id"]) for row in self.ambientes.values()]

    def update_ambiente(self, ambiente_id: str, data: dict):
        row = self.ambientes.get(ambiente_id)
        if not row:
            return None
        row.update(data)
        row["atualizado_em"] = datetime.now(timezone.utc)
        return self.get_ambiente_by_id(ambiente_id)

    def encerrar_ambientes_anteriores(self, hierarquizacao_id) -> None:
        for row in self.ambientes.values():
            if row["hierarquizacao_id"] == str(hierarquizacao_id):
                row["status"] = "encerrada"

    def insert_resposta(self, data: dict) -> dict:
        if self.get_resposta_by_ambiente_email(data["ambiente_id"], data["email"]):
            return {}
        row = dict(data)
        agora = datetime.now(timezone.utc)
        row.update({"id": self._next_id(), "enviado_em": agora, "atualizado_em": agora})
        self.respostas.append(row)
        return dict(row)

    def get_resposta_by_ambiente_email(self, ambiente_id: str, email: str):
        return next((dict(r) for r in self.respostas if r["ambiente_id"] == ambiente_id and r["email"].lower() == email.lower()), None)

    def update_resposta_progresso(self, resposta_id: str, data: dict, *, versao=None, liberar_vaga=False):
        row = next((r for r in self.respostas if r["id"] == resposta_id), None)
        if not row or (versao is not None and (row["status"] != "em_preenchimento" or row["atualizado_em"] != versao)):
            return None
        row.update(data)
        row["atualizado_em"] = datetime.now(timezone.utc)
        return dict(row)

    def list_respostas(self, ambiente_id: str) -> list[dict]:
        return [dict(r) for r in self.respostas if r["ambiente_id"] == ambiente_id]

    def resposta_existe(self, ambiente_id: str, email: str) -> bool:
        return any(
            r["ambiente_id"] == ambiente_id and r["email"] == email
            for r in self.respostas
        )

    def atualizar_consolidacao(self, ambiente_id: str, data: dict, hierarquizacao_data: dict | None = None):
        row = self.ambientes.get(ambiente_id)
        if not row:
            return None
        row.update(data)
        row["hierarquizacao_data_persistida"] = hierarquizacao_data
        row["atualizado_em"] = datetime.now(timezone.utc)
        return dict(row)


def _instalar_fake_repo(monkeypatch) -> _FakeRepo:
    fake = _FakeRepo()
    monkeypatch.setattr(repo, "list_fontes_pesos_dimensoes", lambda _: [])
    matrizes = {}
    def criar_matriz(nome, conteudo, arquivo_base64=None, arquivo_nome=None):
        registro = {"id": CONFIG_ID, "nome": nome, "conteudo": conteudo, "arquivo_nome": arquivo_nome}
        matrizes[CONFIG_ID] = registro
        return registro
    monkeypatch.setattr(service.matrizes_criterios, "criar", criar_matriz)
    monkeypatch.setattr(service.matrizes_criterios, "obter", lambda ident: matrizes[str(ident)])
    monkeypatch.setattr(service.superficie_ahp, "encerrar_rodadas_hierarquizacao", fake.encerrar_ambientes_anteriores)
    for nome in (
        "insert_ambiente",
        "get_ambiente_by_token",
        "get_ambiente_by_hierarquizacao",
        "get_ambiente_by_id",
        "list_ambientes_by_hierarquizacao",
        "list_ambientes",
        "update_ambiente",
        "encerrar_ambientes_anteriores",
        "insert_resposta",
        "get_resposta_by_ambiente_email",
        "update_resposta_progresso",
        "list_respostas",
        "resposta_existe",
        "atualizar_consolidacao",
    ):
        monkeypatch.setattr(repo, nome, getattr(fake, nome))
    monkeypatch.setattr(
        service.hierarq_repo,
        "get_by_id",
        lambda _id: {
            "nome": "Configuração de teste",
            "objetivo": "Hierarquizar demandas",
            "codigo": "HIER-001",
            "dados_hierarquizacao": {"cabecalho_grupo": {
                "matriz_premissas_criterios": {"linhas": [{"criterio": "Custo", "Etapa": "Fase 3"}, {"criterio": "Prazo", "Etapa": "Fase 3"}]}
            }},
        },
    )
    return fake


def test_julgamento_anterior_mantem_comparacoes_entre_dimensoes_desde_a_criacao(monkeypatch):
    fake = _instalar_fake_repo(monkeypatch)
    ambiente = fake.insert_ambiente(_ambiente_dimensoes())
    gestor, publico = _client_autenticado("GESTOR"), TestClient(app)
    base = "/api/ahp/comparacao-colaborativa"
    rota_ambiente = f"{base}/ambientes/{ambiente['id']}"
    rota_publica = f"{base}/publico/{ambiente['token']}"
    acesso = {"email": "b@x.gov.br", "token_acesso": KEY}
    identidade = {"token_acesso": KEY, "identificacao": {
        "email": acesso["email"], "nome_completo": "Bia", "instituicao": "Teste",
    }}

    assert not fake.list_respostas(ambiente["id"])
    alteracao_sem_respostas = gestor.patch(rota_ambiente, json={"modo_comparacao": "por_grupo"})
    assert alteracao_sem_respostas.status_code == 422
    assert "definido na criação" in alteracao_sem_respostas.json()["detail"]

    meta = publico.post(f"{rota_publica}/acesso", json=acesso)
    assert meta.status_code == 200, meta.text
    assert meta.json()["modo_comparacao"] == "todos"
    assert meta.json()["grupos_comparacao"] == {}

    inicio = publico.post(f"{rota_publica}/respostas/iniciar", json=identidade)
    assert inicio.status_code == 200, inicio.text
    matriz = inicio.json()["matriz_comparacao"]
    matriz[0][2], matriz[2][0] = 3, 1 / 3  # Custo (Financeira) e Acesso (Social).
    progresso = publico.patch(f"{rota_publica}/respostas/progresso", json={**acesso, "matriz_comparacao": matriz})
    assert progresso.status_code == 200, progresso.text

    alteracao = gestor.patch(rota_ambiente, json={"modo_comparacao": "por_grupo"})
    assert alteracao.status_code == 422
    assert "definido na criação" in alteracao.json()["detail"]
    edicao = gestor.patch(rota_ambiente, json={"nome": "Julgamento em andamento"})
    assert edicao.status_code == 200, edicao.text
    assert edicao.json()["modo_comparacao"] == "todos"
    assert edicao.json()["criterios"] == ambiente["criterios"]

    retomada = publico.post(f"{rota_publica}/respostas/iniciar", json=identidade)
    assert retomada.status_code == 200, retomada.text
    assert retomada.json()["matriz_comparacao"] == matriz


def test_fluxo_por_grupo_preserva_os_pares_e_consolida_separadamente(monkeypatch):
    _instalar_fake_repo(monkeypatch)
    criterios = _ambiente_dimensoes()["criterios"] + [{"Critério": "Ambiental", "Dimensão": "Ambiental", "Etapa": "Fase 3"}]
    criterios[0]["Etapa"] = "Fase 1"
    criterios[1].pop("Etapa")
    criterios[2]["Etapa"] = "Fase 2"
    criterios[2]["Fase"] = 2
    gestor, publico = _client_autenticado("GESTOR"), TestClient(app)
    base = "/api/ahp/comparacao-colaborativa"
    body = {"nome": "Julgamento por grupo", "modo_comparacao": "por_grupo", "valido_ate": "2030-12-31T23:59:59Z",
            "matriz_premissas_criterios": {"linhas": criterios}, "convites": [{"email": "a@x.gov.br"}]}
    erro = gestor.post(f"{base}/ambientes", json={**body, "convites": [{"email": "a@x.gov.br", "dimensoes": ["Ambiental"]}]})
    assert erro.status_code == 422 and "pelo menos um grupo" in erro.json()["detail"]
    criado = gestor.post(f"{base}/ambientes", json=body)
    assert criado.status_code == 201, criado.text
    ambiente = criado.json()
    assert ambiente["modo_comparacao"] == "por_grupo"
    assert ambiente["criterios"] == criterios
    rota_ambiente = f"{base}/ambientes/{ambiente['id']}"
    rota_publica = f"{base}/publico/{ambiente['token']}"
    acesso = {"email": "a@x.gov.br", "token_acesso": KEY}
    dados = {"token_acesso": KEY, "identificacao": {"email": acesso["email"], "nome_completo": "Ana", "instituicao": "Teste"}}
    assert publico.get(rota_publica).json()["grupos_comparacao"] == {}
    meta = publico.post(f"{rota_publica}/acesso", json=acesso).json()
    assert meta["grupos_comparacao"] == {"Financeira": [0, 1], "Social": [2, 3], "Ambiental": [4]}
    assert "2 pares de comparação" in meta["contextualizacao"]["orientacao"]
    iniciado = publico.post(f"{rota_publica}/respostas/iniciar", json=dados)
    assert iniciado.status_code == 200, iniciado.text
    matriz = iniciado.json()["matriz_comparacao"]
    assert matriz == [[1 if i == j else None for j in range(5)] for i in range(5)]
    matriz[0][1], matriz[1][0] = 3, 1 / 3
    progresso = publico.patch(f"{rota_publica}/respostas/progresso", json={**acesso, "matriz_comparacao": matriz})
    assert progresso.status_code == 200, progresso.text
    assert publico.post(f"{rota_publica}/respostas/iniciar", json=dados).json()["matriz_comparacao"] == matriz
    falta_par = publico.post(f"{rota_publica}/respostas", json={**dados, "matriz_comparacao": matriz})
    assert falta_par.status_code == 422 and "grupo Social" in falta_par.json()["detail"]
    matriz[2][3], matriz[3][2] = 2, .5
    cruzada = [linha[:] for linha in matriz]
    cruzada[1][2] = cruzada[2][1] = 1
    erro = publico.post(f"{rota_publica}/respostas", json={**dados, "matriz_comparacao": cruzada})
    assert erro.status_code == 422 and "grupos diferentes" in erro.json()["detail"]
    enviada = publico.post(f"{rota_publica}/respostas", json={**dados, "matriz_comparacao": matriz})
    assert enviada.status_code == 201, enviada.text
    resposta = enviada.json()
    assert resposta["lambda_max"] is None
    assert resposta["estatisticas"]["resultados_por_grupo"]["Financeira"]["weights"] == pytest.approx([.75, .25])
    assert resposta["estatisticas"]["resultados_por_grupo"]["Ambiental"]["weights"] == [1]

    analise_id = "33333333-3333-3333-3333-333333333333"
    gravar = MagicMock(side_effect=lambda data, _: {**data, "id": analise_id})
    monkeypatch.setattr(service.analise_repo, "insert_with_respostas", gravar)
    monkeypatch.setattr(service.analise_repo, "list_resposta_ids", lambda _: [resposta["id"]])
    monkeypatch.setattr(service.analise_repo, "list_by_ambiente", lambda _: [])
    espaco = gestor.get(f"{rota_ambiente}/espaco-analitico")
    assert espaco.status_code == 200, espaco.text
    assert [r["dimensao"] for r in espaco.json()["recortes"]] == ["Financeira", "Social", "Ambiental"]
    assert espaco.json()["recortes"][1]["respostas"][0]["matriz_comparacao"] == [[1, 2], [.5, 1]]
    assert gestor.post(f"{rota_ambiente}/analises", json={"nome": "Sem grupo"}).status_code == 422
    analise = gestor.post(f"{rota_ambiente}/analises", json={"nome": "Análise Social", "dimensao": "Social"})
    assert analise.status_code == 201, analise.text
    assert analise.json()["pesos_consolidados"] == pytest.approx([2 / 3, 1 / 3])
    assert analise.json()["estatisticas_analise"]["dimensao"] == "Social"
    assert analise.json()["estatisticas_analise"]["criterios_com_pesos"] == [
        {**criterios[2], "peso_ahp": pytest.approx(2 / 3)},
        {**criterios[3], "peso_ahp": pytest.approx(1 / 3)},
    ]
    monkeypatch.setattr(service.analise_repo, "get_by_id", lambda _: gravar.call_args.args[0])
    assert gestor.post(f"{base}/analises/{analise_id}/homologar").status_code == 422
    unica = gestor.post(f"{rota_ambiente}/analises", json={"nome": "Análise Ambiental", "dimensao": "Ambiental"})
    assert unica.status_code == 201, unica.text
    assert unica.json()["estatisticas_analise"]["criterios_com_pesos"] == [{**criterios[4], "peso_ahp": 1}]
    assert gestor.patch(rota_ambiente, json={"modo_comparacao": "todos"}).status_code == 422


def test_rodada_das_dimensoes_usa_a_mesma_matriz_e_compara_somente_dimensoes(monkeypatch):
    _instalar_fake_repo(monkeypatch)
    criterios = _ambiente_dimensoes()["criterios"]
    gestor, publico = _client_autenticado("GESTOR"), TestClient(app)
    base = "/api/ahp/comparacao-colaborativa"
    body = {"nome": "Rodada das dimensões", "modo_comparacao": "dimensoes",
            "valido_ate": "2030-12-31T23:59:59Z", "matriz_premissas_criterios": {"linhas": criterios},
            "convites": [{"email": "a@x.gov.br"}]}
    assert gestor.post(f"{base}/ambientes", json={**body, "convites": [{"email": "a@x.gov.br", "dimensoes": ["Social"]}]}).status_code == 422
    criado = gestor.post(f"{base}/ambientes", json=body)
    assert criado.status_code == 201, criado.text
    ambiente = criado.json()
    assert ambiente["modo_comparacao"] == "dimensoes"
    assert ambiente["matriz_id"] == CONFIG_ID
    assert service.matrizes_criterios.obter(CONFIG_ID)["conteudo"]["linhas"] == criterios
    caminho = f"{base}/publico/{ambiente['token']}"
    acesso = {"email": "a@x.gov.br", "token_acesso": KEY}
    meta = publico.post(caminho + "/acesso", json=acesso)
    assert meta.status_code == 200, meta.text
    assert meta.json()["criterios"] == ["Financeira", "Social"]
    assert meta.json()["grupos_comparacao"] == {}
    resposta = publico.post(caminho + "/respostas", json={
        "token_acesso": KEY, "identificacao": {"email": acesso["email"], "nome_completo": "Ana", "instituicao": "Teste"},
        "matriz_comparacao": [[1, 3], [1 / 3, 1]],
    })
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["razao_consistencia"] == 0


def test_pesos_globais_com_fontes_manuais_ou_ahp_e_homologacao(monkeypatch):
    fonte_id = "33333333-3333-3333-3333-333333333333"
    financeira_id = "66666666-6666-6666-6666-666666666666"
    social_id = "77777777-7777-7777-7777-777777777777"
    rodada_dimensoes = "88888888-8888-8888-8888-888888888888"
    global_id = "99999999-9999-9999-9999-999999999999"
    ambiente = _ambiente_dimensoes()
    ambiente.update(modo_comparacao="por_grupo", matriz_integral=True, matriz_id=CONFIG_ID, hierarquizacao_id=None)
    ambiente["criterios"].append({"Critério": "Sinistros graves", "Dimensão": "Segurança", "Etapa": "Fase 2"})
    dimensoes = [{"Critério": nome, "Dimensão": nome} for nome in ("Segurança", "Financeira", "Social")]
    origem = {"id": rodada_dimensoes, "modo_comparacao": "dimensoes", "matriz_id": CONFIG_ID, "criterios": dimensoes, "analise_homologada_id": fonte_id}
    analises = {
        financeira_id: {"ambiente_id": AMBIENTE_ID, "status": "calculada", "consistente": True, "pesos_consolidados": [.75, .25],
                        "estatisticas_analise": {"dimensao": "Financeira", "criterios_atribuidos": ambiente["criterios"][:2]}},
        social_id: {"ambiente_id": AMBIENTE_ID, "status": "calculada", "consistente": True, "pesos_consolidados": [.4, .6],
                    "estatisticas_analise": {"dimensao": "Social", "criterios_atribuidos": ambiente["criterios"][2:4]}},
        fonte_id: {"ambiente_id": rodada_dimensoes, "status": "homologada", "consistente": True, "pesos_consolidados": [.1, .5, .4],
                   "estatisticas_analise": {"criterios_atribuidos": dimensoes}},
    }
    monkeypatch.setattr(repo, "get_ambiente_by_id", {AMBIENTE_ID: ambiente, rodada_dimensoes: origem}.get)
    monkeypatch.setattr(service.analise_repo, "get_by_id", analises.get)
    monkeypatch.setattr(service.analise_repo, "list_resposta_ids", lambda _: ["resp1"])
    def gravar(row, respostas):
        assert [r["resposta_id"] for r in respostas] == ["resp1"]
        analises[global_id] = {**row, "id": global_id}
        return analises[global_id]
    monkeypatch.setattr(service.analise_repo, "insert_with_respostas", gravar)
    gestor = _client_autenticado("GESTOR")
    base = "/api/ahp/comparacao-colaborativa"
    caminho = f"{base}/ambientes/{AMBIENTE_ID}/pesos-globais"
    body = {"nome": "Pesos globais", "analises_locais": {"Financeira": financeira_id, "Social": social_id}, "parcial": False}
    manual = {"Financeira": 50, "Social": 40, "Segurança": 10}
    assert gestor.post(caminho, json={**body, "percentuais_dimensoes": {**manual, "Social": 5}}).status_code == 422
    assert gestor.post(caminho, json={**body, "analises_locais": {}, "percentuais_dimensoes": manual}).status_code == 422
    assert gestor.post(caminho, json={**body, "percentuais_dimensoes": manual, "analise_dimensoes_id": fonte_id}).status_code == 422
    sem_tipo = {k: v for k, v in body.items() if k != "parcial"}
    assert gestor.post(caminho, json={**sem_tipo, "percentuais_dimensoes": manual}).status_code == 422
    antecipado = gestor.post(caminho, json={**body, "percentuais_dimensoes": manual})
    assert antecipado.status_code == 422 and "prazo" in antecipado.json()["detail"]
    ambiente["valido_ate"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    for fonte in ({"percentuais_dimensoes": manual}, {"analise_dimensoes_id": fonte_id}):
        response = gestor.post(caminho, json={**body, **fonte})
        assert response.status_code == 201, response.text
        resultado = response.json()
        assert resultado["matriz_consolidada"] == [] and resultado["razao_consistencia"] is None
        assert resultado["pesos_consolidados"] == pytest.approx([.375, .125, .16, .24, .1])
        assert resultado["estatisticas_analise"]["pesos_locais"] == [.75, .25, .4, .6, 1.]
        assert resultado["estatisticas_analise"]["analise_dimensoes_id"] == fonte.get("analise_dimensoes_id")
        assert resultado["estatisticas_analise"]["base_pesos"] == "ponderados"
        assert resultado["estatisticas_analise"]["parcial"] is False
        assert resultado["estatisticas_analise"]["prazo_encerrado"] is True
        assert resultado["estatisticas_analise"]["prazo_preenchimento"] == ambiente["valido_ate"].isoformat()
        filhas = resultado["pesos_criterios"]
        assert [f["ranking"] for f in filhas] == [1, 2, 3, 4, 5]
        assert [f["peso_global"] for f in filhas] == sorted((f["peso_global"] for f in filhas), reverse=True)
        assert sum(f["peso_global"] for f in filhas) == pytest.approx(1)
        assert filhas[0]["codigo"] == "CT1" and filhas[0]["peso_local"] == .75 and filhas[0]["peso_dimensao"] == .5
        assert resultado["parcial"] is False and resultado["base_pesos"] == "ponderados"
    bruto = gestor.post(caminho, json={**body, "percentuais_dimensoes": manual, "base_pesos": "brutos", "parcial": True})
    assert bruto.status_code == 201, bruto.text
    assert bruto.json()["pesos_consolidados"] == pytest.approx([.25, .0833333, .1333333, .2, .3333333], abs=1e-6)
    assert bruto.json()["estatisticas_analise"]["base_pesos"] == "brutos"
    assert bruto.json()["estatisticas_analise"]["parcial"] is True
    assert bruto.json()["parcial"] is True and bruto.json()["base_pesos"] == "brutos"
    assert sum(f["peso_global"] for f in bruto.json()["pesos_criterios"]) == pytest.approx(1)
    assert gestor.post(caminho, json={**body, "analise_dimensoes_id": fonte_id}).status_code == 201
    parcial_id = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    analises[parcial_id] = {**analises[global_id], "id": parcial_id, "consistente": True,
                            "estatisticas_analise": {**bruto.json()["estatisticas_analise"]}}
    assert gestor.post(f"{base}/analises/{parcial_id}/homologar").status_code == 422
    origem["matriz_id"] = HIERARQUIZACAO_ID
    assert gestor.post(caminho, json={**body, "analise_dimensoes_id": fonte_id}).status_code == 422
    def homologar(ambiente_id, pesos, _, *, homologacao):
        assert ambiente_id == AMBIENTE_ID and homologacao[0] == global_id
        ambiente.update(pesos)
        analises[global_id]["status"] = "homologada"
    monkeypatch.setattr(repo, "atualizar_consolidacao", homologar)
    assert gestor.post(f"{base}/analises/{global_id}/homologar").json()["status"] == "homologada"
    from api.services.ponderacao_fase3 import pesos_do_julgamento
    pesos_fase3 = pesos_do_julgamento(ambiente)
    assert pesos_fase3["custo"] == pytest.approx(.375)
    assert "sinistros_graves" not in pesos_fase3


def test_duas_etapas_validam_uma_vez_e_agregam_pesos_individuais(monkeypatch):
    from api.services import email_resposta_colaborador
    monkeypatch.setattr(email_resposta_colaborador, "notificar", lambda *_: None)
    fake = _instalar_fake_repo(monkeypatch)
    criterios = [{"Critério": nome, "Dimensão": dimensao, "Etapa": "Fase 3"} for nome, dimensao in (
        ("Custo", "Financeira"), ("Prazo", "Financeira"), ("Retorno", "Financeira"),
        ("Acesso", "Social"), ("Equidade", "Social"), ("Sinistros", "Segurança"),
    )]
    gestor, publico = _client_autenticado("GESTOR"), TestClient(app)
    base = "/api/ahp/comparacao-colaborativa"
    body = {"nome": "Duas etapas", "modo_comparacao": "duas_etapas",
            "valido_ate": "2030-12-31T23:59:59Z", "matriz_premissas_criterios": {"linhas": criterios},
            "convites": [{"email": email} for email in ("ana@x.gov.br", "bia@x.gov.br", "caio@x.gov.br")]}
    limitado = {**body, "convites": [{"email": "ana@x.gov.br", "dimensoes": ["Financeira"]}]}
    assert gestor.post(f"{base}/ambientes", json=limitado).status_code == 422
    criado = gestor.post(f"{base}/ambientes", json=body)
    assert criado.status_code == 201, criado.text
    ambiente = criado.json()
    caminho = f"{base}/publico/{ambiente['token']}/respostas"
    calcula = MagicMock(wraps=service.ahp_engine.analyze_matrix)
    monkeypatch.setattr(service.ahp_engine, "analyze_matrix", calcula)

    def iniciar(email):
        acesso = {"email": email, "token_acesso": KEY}
        ident = {"email": email, "nome_completo": "Colaborador", "instituicao": "Teste"}
        resp = publico.post(caminho + "/iniciar", json={"identificacao": ident, "token_acesso": KEY})
        assert resp.status_code == 200, resp.text
        return acesso, ident, resp.json()

    def progresso(acesso, atual, matriz, etapa="dimensoes", concluir=False):
        return publico.patch(caminho + "/progresso", json={
            **acesso, "versao": atual["atualizadoEm"], "matriz_comparacao": matriz,
            "etapa": etapa, "concluir_etapa": concluir,
        })

    def enviar(ident, atual, matriz):
        return publico.post(caminho, json={
            "identificacao": ident, "token_acesso": KEY, "versao": atual["atualizadoEm"],
            "matriz_comparacao": matriz,
            "estatisticas": {"pesos_globais_individuais": [1, 0, 0, 0, 0, 0]},
        })

    def blocos(financeira, social):
        matriz = [[1 if i == j else None for j in range(6)] for i in range(6)]
        for indices, bloco in [([0, 1, 2], financeira), ([3, 4], social)]:
            for i, linha in zip(indices, bloco):
                for j, valor in zip(indices, linha):
                    matriz[i][j] = valor
        return matriz

    ana, id_ana, draft = iniciar("ana@x.gov.br")
    metadados = publico.post(f"{base}/publico/{ambiente['token']}/acesso", json=ana).json()
    assert metadados["dimensoes_comparacao"] == ["Financeira", "Social", "Segurança"]
    assert metadados["grupos_comparacao"] == {"Financeira": [0, 1, 2], "Social": [3, 4], "Segurança": [5]}
    assert enviar(id_ana, draft, draft["matriz_comparacao"]).status_code == 422
    parcial = [[1, None, None], [None, 1, None], [None, None, 1]]
    primeiros_pesos = [[1, 3, 3], [1 / 3, 1, 1], [1 / 3, 1, 1]]
    incoerente = [[1, 9, 1 / 9], [1 / 9, 1, 9], [9, 1 / 9, 1]]
    assert progresso(ana, draft, parcial, concluir=True).status_code == 422
    assert progresso(ana, draft, incoerente, concluir=True).status_code == 422
    validada = progresso(ana, draft, primeiros_pesos, concluir=True)
    assert validada.status_code == 200, validada.text
    validada = validada.json()
    calcula.reset_mock()
    repetida = progresso(ana, validada, primeiros_pesos, concluir=True)
    assert repetida.status_code == 200, repetida.text
    calcula.assert_not_called()
    editada = progresso(ana, repetida.json(), parcial)
    assert editada.status_code == 200, editada.text
    assert editada.json()["estatisticas"]["julgamento_dimensoes"]["resultado"] is None
    assert progresso(ana, validada, primeiros_pesos, concluir=True).status_code == 422
    assert enviar(id_ana, editada.json(), editada.json()["matriz_comparacao"]).status_code == 422
    validada = progresso(ana, editada.json(), primeiros_pesos, concluir=True).json()
    assert enviar(id_ana, validada, blocos(incoerente, [[1, 3], [1 / 3, 1]])).status_code == 422
    calcula.reset_mock()
    final_ana = enviar(id_ana, validada, blocos(primeiros_pesos, [[1, 3], [1 / 3, 1]]))
    assert final_ana.status_code == 201, final_ana.text
    assert [len(call.args[0]) for call in calcula.call_args_list] == [3, 2, 1]
    assert final_ana.json()["estatisticas"]["pesos_globais_individuais"] == pytest.approx([.36, .12, .12, .15, .05, .20])

    bia, id_bia, draft_bia = iniciar("bia@x.gov.br")
    validada_bia = progresso(bia, draft_bia, [[1, 1 / 3, 1], [3, 1, 3], [1, 1 / 3, 1]], concluir=True).json()
    final_bia = enviar(id_bia, validada_bia, blocos([[1] * 3 for _ in range(3)], [[1, 1 / 3], [3, 1]]))
    assert final_bia.status_code == 201, final_bia.text
    caio, id_caio, draft_caio = iniciar("caio@x.gov.br")

    gravar = MagicMock(side_effect=lambda dados, respostas: {**dados, "id": CONFIG_ID})
    monkeypatch.setattr(service.analise_repo, "insert_with_respostas", gravar)
    monkeypatch.setattr(service.analise_repo, "list_resposta_ids", lambda _: [final_ana.json()["id"], final_bia.json()["id"]])
    rota_analise = f"{base}/ambientes/{ambiente['id']}/analises"
    sem_tipo = gestor.post(rota_analise, json={"nome": "Sem tipo"})
    assert sem_tipo.status_code == 422 and "Final ou Parcial" in sem_tipo.json()["detail"]
    antecipado = gestor.post(rota_analise, json={"nome": "Final antes do prazo", "parcial": False})
    assert antecipado.status_code == 422 and "prazo" in antecipado.json()["detail"]
    gravar.assert_not_called()
    limite = datetime.now(timezone.utc)
    assert not service._prazo_encerrado({"valido_ate": limite}, agora=limite - timedelta(microseconds=1))
    assert service._prazo_encerrado({"valido_ate": limite}, agora=limite)
    assert service._prazo_encerrado({"valido_ate": limite.isoformat()}, agora=limite + timedelta(microseconds=1))
    fake.ambientes[ambiente["id"]]["valido_ate"] = limite
    antes = [dict(r) for r in fake.respostas]
    encerrado = publico.get(f"{base}/publico/{ambiente['token']}")
    assert encerrado.status_code == 200 and encerrado.json()["status"] == "encerrada"
    assert publico.post(caminho + "/iniciar", json={"identificacao": id_caio, "token_acesso": KEY}).status_code == 422
    assert progresso(caio, draft_caio, draft_caio["matriz_comparacao"]).status_code == 422
    assert enviar(id_caio, draft_caio, draft_caio["matriz_comparacao"]).status_code == 422
    assert fake.respostas == antes
    analise = gestor.post(rota_analise, json={"nome": "Ranking coletivo", "parcial": False})
    assert analise.status_code == 201, analise.text
    resultado = analise.json()
    assert resultado["metodo_agregacao"] == "media_pesos_individuais"
    assert resultado["respostas_incluidas"] == 2 and resultado["razao_consistencia"] is None
    globais = [(a + b) / 2 for a, b in zip(
        final_ana.json()["estatisticas"]["pesos_globais_individuais"], final_bia.json()["estatisticas"]["pesos_globais_individuais"]
    )]
    assert resultado["pesos_consolidados"] == pytest.approx(globais)
    assert resultado["estatisticas_analise"]["ordem_ranking"] == sorted(range(6), key=lambda i: -globais[i])
    assert resultado["estatisticas_analise"]["base_pesos"] == "ponderados"
    assert resultado["estatisticas_analise"]["parcial"] is False
    assert resultado["estatisticas_analise"]["prazo_encerrado"] is True
    assert resultado["estatisticas_analise"]["respostas_recebidas"] == 2
    assert resultado["respostas_recebidas"] == 2 and resultado["convidados"] == 3 and resultado["parcial"] is False
    filhas = resultado["pesos_criterios"]
    assert [f["criterio_indice"] for f in filhas] == resultado["estatisticas_analise"]["ordem_ranking"]
    assert [f["ranking"] for f in filhas] == list(range(1, 7)) and all(f["peso_local"] is None for f in filhas)
    assert sum(f["peso_global"] for f in filhas) == pytest.approx(1)

    espaco = gestor.get(f"{base}/ambientes/{ambiente['id']}/espaco-analitico")
    assert espaco.status_code == 200, espaco.text
    dimensoes = espaco.json()["dimensoes"]
    assert dimensoes["dimensoes"] == ["Financeira", "Social", "Segurança"]
    assert len(dimensoes["respostas"]) == 2 and len(dimensoes["estatisticas"]["por_par"]) == 3

    por_medida = gestor.post(f"{base}/ambientes/{ambiente['id']}/analises", json={"nome": "Por medida", "metodo_agregacao": "geometrica", "parcial": False})
    assert por_medida.status_code == 201, por_medida.text
    dados = por_medida.json()["estatisticas_analise"]
    assert dados["medida_tendencia_central"] == "geometrica" and dados["base_pesos"] == "ponderados"
    assert sum(por_medida.json()["pesos_consolidados"]) == pytest.approx(1)
    assert sum(dados["pesos_dimensoes"].values()) == pytest.approx(1)
    bruta = gestor.post(f"{base}/ambientes/{ambiente['id']}/analises", json={
        "nome": "Brutos parciais", "metodo_agregacao": "aritmetica", "base_pesos": "brutos", "parcial": True})
    assert bruta.status_code == 201, bruta.text
    dados_brutos = bruta.json()["estatisticas_analise"]
    assert dados_brutos["base_pesos"] == "brutos" and dados_brutos["parcial"] is True
    assert bruta.json()["parcial"] is True and bruta.json()["medida_tendencia_central"] == "aritmetica"
    assert all(f["peso_local"] is not None for f in bruta.json()["pesos_criterios"])
    assert sum(bruta.json()["pesos_consolidados"]) == pytest.approx(1)
    assert bruta.json()["pesos_consolidados"][5] == pytest.approx(1 / 3)

    so_ana = gestor.post(f"{base}/ambientes/{ambiente['id']}/analises", json={
        "nome": "Só Ana", "metodo_agregacao": "aritmetica", "resposta_ids": [final_ana.json()["id"]], "parcial": False})
    assert so_ana.status_code == 201, so_ana.text
    assert [item["resposta_id"] for item in gravar.call_args.args[1]] == [final_ana.json()["id"]]
    assert so_ana.json()["estatisticas_analise"]["respostas_recebidas"] == 1
    assert so_ana.json()["respostas_incluidas"] == 1 and so_ana.json()["respostas_recebidas"] == 1
    for invalido in ({"resposta_ids": []}, {"resposta_ids": ["00000000-0000-4000-8000-000000000099"]}, {"dimensao": "Social"}):
        recusada = gestor.post(f"{base}/ambientes/{ambiente['id']}/analises", json={"nome": "Inválida", **invalido})
        assert recusada.status_code == 422, invalido

def test_associacao_extraordinaria_grava_dimensoes_somente_no_envio_valido(monkeypatch, tmp_path):
    from api.services import associacao_dimensoes_ahp, email_resposta_colaborador

    fake = _instalar_fake_repo(monkeypatch)
    monkeypatch.setattr(repo, "get_ambiente_by_id", lambda ident, **_: fake.get_ambiente_by_id(ident))
    atual = _ambiente_row(modo_participacao="publico", modo_comparacao="duas_etapas", matriz_integral=True,
                          matriz_id=CONFIG_ID, matriz_nome="Matriz atual", nome="Julgamento atual", criterios=[
                              {"Critério": "Acesso", "Dimensão": "Social"},
                              {"Critério": "Equidade", "Dimensão": "Social"},
                              {"Critério": "Custo", "Dimensão": "Financeira"},
                          ])
    origem = _ambiente_row(id=CONFIG_ID, nome="Origem", token="origem", modo_comparacao="todos",
                           status="encerrada", criterios=[{"Critério": "D2 · Financeira"}, {"Critério": "D1 · Social"}])
    fake.ambientes.update({AMBIENTE_ID: atual, CONFIG_ID: origem})
    email, sem_resposta = "ana@x.gov.br", "bia@x.gov.br"
    antiga = [[1, 3], [1 / 3, 1]]
    fake.insert_resposta({"ambiente_id": CONFIG_ID, "email": email, "status": "enviada", "matriz_comparacao": antiga})
    monkeypatch.setattr(associacao_dimensoes_ahp.destinatarios, "listar", lambda _: [
        {"email": email, "nome": "Ana"}, {"email": sem_resposta, "nome": "Bia"},
    ])
    arquivo = tmp_path / "associacoes.json"
    monkeypatch.setenv("SICARD_AHP_ASSOCIACAO_ARQUIVO", str(arquivo))
    monkeypatch.setenv("SICARD_AHP_ASSOCIACAO_JULGAMENTO", AMBIENTE_ID)
    notificar = MagicMock()
    monkeypatch.setattr(email_resposta_colaborador, "notificar", notificar)
    inscricoes = {}

    def inscrever(ambiente_id, nome, email, instituicao, segredo_hash):
        inscricao = {"id": HIERARQUIZACAO_ID, "email": email, "nome_completo": nome, "instituicao": instituicao}
        inscricoes[ambiente_id, segredo_hash] = inscricao
        return inscricao

    monkeypatch.setattr(repo, "insert_inscricao", inscrever)
    monkeypatch.setattr(repo, "get_inscricao", lambda ambiente, hash_: inscricoes.get((ambiente, hash_)))
    monkeypatch.setattr(repo, "renovar_vaga_publica", lambda _: True)

    gestor, publico = _client_autenticado(), TestClient(app, base_url="https://testserver")
    base = "/api/ahp/comparacao-colaborativa"
    gestao = f"{base}/ambientes/{AMBIENTE_ID}/emails/divulgacao/associacao-dimensoes"
    dados = {"origem": CONFIG_ID, "destino": "dimensoes", "destinatarios": [email]}
    assert publico.post(gestao, json=dados).status_code == 401
    assert gestor.get(gestao).json()["origens"] == [{"id": CONFIG_ID, "nome": "Origem"}]
    pendente = gestor.post(gestao, json={**dados, "destinatarios": [email, sem_resposta]})
    assert pendente.status_code == 200, pendente.text
    pendente = pendente.json()
    assert "confirmacao" not in pendente and pendente["destinatarios"][1]["problema"]
    previa = gestor.post(gestao, json=dados).json()
    assert [(par["origem"], par["destino"]) for par in previa["correspondencias"]] == [
        ("D1 · Social", "Social"), ("D2 · Financeira", "Financeira"),
    ]
    assert not arquivo.exists()
    assert gestor.post(gestao, json={**dados, "confirmacao": "0" * 64}).status_code == 422
    confirmada = gestor.post(gestao, json={**dados, "confirmacao": previa["confirmacao"]})
    assert confirmada.json() == {"confirmados": 1}
    assert "matriz" not in arquivo.read_text(encoding="utf-8")
    assert not fake.list_respostas(AMBIENTE_ID)

    rota = f"{base}/publico/{atual['token']}"
    ident = {"email": email, "nome_completo": "Ana Lima", "instituicao": "Instituição"}
    assert publico.get(rota).json()["dimensoes_associadas"] is False
    assert publico.post(rota + "/inscricao", json=ident).status_code == 200
    assert not fake.list_respostas(AMBIENTE_ID)
    acesso = publico.post(rota + "/acesso", json={"email": email})
    assert acesso.json()["dimensoes_associadas"] is True
    respostas = rota + "/respostas"
    inicio = publico.post(respostas + "/iniciar", json={"identificacao": ident})
    assert inicio.status_code == 200, inicio.text
    versao = {"email": email, "versao": inicio.json()["atualizadoEm"]}
    assert publico.patch(respostas + "/progresso", json={
        **versao, "etapa": "dimensoes", "concluir_etapa": True, "matriz_comparacao": antiga,
    }).status_code == 422
    invalida = [[1, None, None], [None, 1, None], [None, None, 1]]
    valida = [[1, 2, None], [1 / 2, 1, None], [None, None, 1]]
    rascunho = publico.patch(respostas + "/progresso", json={**versao, "matriz_comparacao": valida})
    assert rascunho.status_code == 200, rascunho.text
    assert "julgamento_dimensoes" not in rascunho.json()["estatisticas"]
    reiniciada = publico.post(respostas + "/reiniciar", json={**versao, "versao": rascunho.json()["atualizadoEm"]})
    assert reiniciada.status_code == 200, reiniciada.text
    assert "julgamento_dimensoes" not in reiniciada.json()["estatisticas"]
    envio = {"identificacao": ident, "versao": reiniciada.json()["atualizadoEm"]}
    assert publico.post(respostas, json={**envio, "matriz_comparacao": invalida}).status_code == 422
    parcial = fake.get_resposta_by_ambiente_email(AMBIENTE_ID, email)
    assert parcial["status"] == "em_preenchimento" and "julgamento_dimensoes" not in parcial["estatisticas"]
    notificar.assert_not_called()

    final = publico.post(respostas, json={**envio, "matriz_comparacao": valida})
    assert final.status_code == 201, final.text
    assert "julgamento_dimensoes" not in final.json()["estatisticas"]
    oficial = fake.get_resposta_by_ambiente_email(AMBIENTE_ID, email)
    assert oficial["status"] == "enviada"
    dimensoes = oficial["estatisticas"]["julgamento_dimensoes"]
    assert dimensoes["dimensoes"] == ["Social", "Financeira"]
    assert dimensoes["matriz"] == [[1, 1 / 3], [3, 1]]
    assert oficial["estatisticas"]["pesos_globais_individuais"] == pytest.approx([1 / 6, 1 / 12, 3 / 4])
    assert publico.post(respostas, json={**envio, "matriz_comparacao": valida}).status_code == 422
    notificar.assert_called_once()


def test_invitation_uses_active_form_with_production_prefix(monkeypatch) -> None:
    _instalar_fake_repo(monkeypatch)
    response = _client_autenticado("GESTOR").post(
        "/api/ahp/comparacao-colaborativa/ambientes",
        headers={"x-forwarded-prefix": "/sicard"},
        json={
            "hierarquizacao_id": HIERARQUIZACAO_ID,
            "convites": [{"email": "a@x.gov.br"}],
            "valido_ate": "2030-12-31T23:59:59+00:00",
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["url_publica"] == f"http://testserver/sicard/public/analise-multicriterio/formulario-comparacao-pareada/{body['token']}/"


def test_inscricao_publica_transita_da_lista_ate_envio_com_confirmacao(monkeypatch):
    from api.services import email_resposta_colaborador

    fake = _instalar_fake_repo(monkeypatch)
    atualizar = MagicMock(wraps=fake.update_resposta_progresso)
    monkeypatch.setattr(repo, "update_resposta_progresso", atualizar)
    fila = {"situacao": "aguardando", "posicao": 1}
    monkeypatch.setattr(repo, "solicitar_vaga_publica", lambda _: fila)
    monkeypatch.setattr(repo, "renovar_vaga_publica", lambda _: fila["situacao"] == "admitida")
    inscricoes = {}
    indisponivel = False
    notificar = MagicMock()
    monkeypatch.setattr(email_resposta_colaborador, "notificar", notificar)
    monkeypatch.setattr(service.analise_repo, "list_by_ambiente", lambda _: [])

    def inserir(ambiente_id, nome, email, instituicao, segredo_hash):
        if indisponivel:
            from api.exceptions import DatabaseUnavailableError
            raise DatabaseUnavailableError("Banco indisponível.")
        if any(i["email"] == email for i in inscricoes.values()):
            return None
        dados = {"id": HIERARQUIZACAO_ID, "nome_completo": nome, "nome": nome,
                 "email": email, "instituicao": instituicao, "ambiente_id": ambiente_id}
        inscricoes[segredo_hash] = dados
        return dados

    monkeypatch.setattr(repo, "insert_inscricao", inserir)
    monkeypatch.setattr(repo, "get_inscricao", lambda ambiente, chave: next(
        (i for hash_, i in inscricoes.items() if hash_ == chave and i["ambiente_id"] == ambiente), None,
    ))
    monkeypatch.setattr(repo, "list_inscricoes", lambda ambiente: [
        i for i in inscricoes.values() if i["ambiente_id"] == ambiente
    ])
    gestor = _client_autenticado()
    publico = TestClient(app, base_url="https://testserver")
    outro = TestClient(app, base_url="https://testserver")
    api = "/api/ahp/comparacao-colaborativa"
    criacao = {"nome": "Consulta pública", "valido_ate": "2030-10-10T22:00:00Z",
               "modo_participacao": "publico", "modo_comparacao": "duas_etapas",
               "matriz_premissas_criterios": {"linhas": [
                   {"Critério": "Acesso", "Dimensão": "Social", "Etapa": "Fase 1"},
                   {"Critério": "Equidade", "Dimensão": "Social", "Etapa": "Fase 2"},
                   {"Critério": "Custo", "Dimensão": "Financeira", "Etapa": "Fase 3"},
               ]}}
    assert gestor.post(api + "/ambientes", json={**criacao, "modo_comparacao": "todos"}).status_code == 422
    assert gestor.post(api + "/ambientes", json={**criacao, "convites": [{"email": "teste@x.gov.br"}]}).status_code == 422
    criada = gestor.post(api + "/ambientes", json=criacao)
    assert criada.status_code == 201, criada.text
    ambiente = criada.json()
    caminho = f"{api}/publico/{ambiente['token']}"
    pagina = f"/public/analise-multicriterio/participar/{ambiente['token']}/"
    gestao = f"{api}/ambientes/{ambiente['id']}/espaco-analitico"
    ident = {"email": "pessoa@x.gov.br", "nome_completo": "Pessoa Teste", "instituicao": "Instituição Teste"}
    assert ambiente["url_publica"].endswith(pagina)
    assert publico.get(pagina + "formulario/", follow_redirects=False).status_code == 303
    aberta = publico.get(pagina)
    assert aberta.status_code == 200, aberta.text
    assert 'id="ami-monitor-table"' not in aberta.text
    assert 'id="ami-monitor-delete"' not in aberta.text
    assert f'data-formulario-url="{pagina}formulario/"' in aberta.text
    prefixo = {"X-Forwarded-Prefix": "/sicard"}
    assert f'data-formulario-url="/sicard{pagina}formulario/"' in publico.get(pagina, headers=prefixo).text
    chave_pendente = publico.cookies[service.nome_cookie_inscricao(ambiente["token"])]
    assert publico.post(caminho + "/acesso", json={"email": ident["email"], "token_acesso": KEY}).status_code == 422
    indisponivel = True
    falha = publico.post(caminho + "/inscricao", json=ident)
    assert falha.status_code == 503 and "set-cookie" not in falha.headers
    indisponivel = False
    inscrita = publico.post(caminho + "/inscricao", json=ident)
    assert inscrita.status_code == 200, inscrita.text
    assert "HttpOnly" in inscrita.headers["set-cookie"] and "Secure" in inscrita.headers["set-cookie"]
    assert inscrita.json()["codigo_retomada"] == chave_pendente
    assert publico.post(caminho + "/inscricao", json=ident).json() == inscrita.json()
    assert publico.post(caminho + "/inscricao", json={"email": ident["email"]}).json() == inscrita.json()
    retorno = publico.get(pagina, headers=prefixo, follow_redirects=False)
    assert retorno.status_code == 303
    assert retorno.headers["location"] == f"/sicard{pagina}formulario/"
    assert outro.post(caminho + "/inscricao", json={**ident, "email": ident["email"].upper()}).status_code == 422
    codigo = inscrita.json()["codigo_retomada"]
    assert outro.post(caminho + "/inscricao", json={"email": "outra@x.gov.br", "codigo_retomada": codigo}).status_code == 422
    assert outro.post(caminho + "/inscricao", json={"email": ident["email"], "codigo_retomada": codigo}).status_code == 200
    espera = outro.get(pagina + "formulario/", follow_redirects=False)
    assert espera.status_code == 200
    assert "Sua posição na fila é 1" in espera.text
    assert 'id="ami-monitor-table"' not in espera.text
    assert "Código de retomada" in espera.text and codigo not in espera.text
    assert 'id="btn-liberar-form"' not in espera.text
    assert outro.post(caminho + "/fila").json() == fila
    assert publico.post(caminho + "/acesso", json={"email": ident["email"]}).status_code == 409
    assert publico.post(caminho + "/respostas/iniciar", json={"identificacao": ident}).status_code == 409
    assert publico.patch(caminho + "/respostas/progresso", json={
        "email": ident["email"], "matriz_comparacao": [[1, 1], [1, 1]],
    }).status_code == 409
    assert publico.post(caminho + "/respostas", json={
        "identificacao": ident, "matriz_comparacao": [[1, 1], [1, 1]],
    }).status_code == 409
    assert publico.get(gestao).status_code == 401
    antes = gestor.get(gestao)
    assert antes.status_code == 200, antes.text
    assert antes.json()["participacao"]["nao_iniciados"] == 1
    assert antes.json()["inscritos"][0]["instituicao"] == ident["instituicao"]
    assert antes.json()["respostas"] == []
    fila = {"situacao": "admitida"}
    admitida = outro.get(pagina + "formulario/")
    assert admitida.status_code == 200
    assert 'id="collab-public-enrollment"' in admitida.text
    assert 'id="ami-monitor-table"' not in admitida.text
    assert 'id="ami-monitor-delete"' not in admitida.text
    assert 'id="btn-liberar-form"' not in admitida.text
    assert "A avaliação é feita em duas etapas" in admitida.text
    assert ident["instituicao"] in admitida.text
    assert codigo not in admitida.text
    assert publico.post(caminho + "/acesso", json={"email": ident["email"]}).json()["criterios"] == ["Acesso", "Equidade", "Custo"]
    respostas = caminho + "/respostas"
    inicio = publico.post(respostas + "/iniciar", json={"identificacao": {**ident, "nome_completo": "Nome adulterado"}})
    assert inicio.status_code == 200, inicio.text
    assert inicio.json()["nome_completo"] == ident["nome_completo"]
    assert inicio.json()["inscricao_id"] == HIERARQUIZACAO_ID
    matriz = [[1, 1, None], [1, 1, None], [None, None, 1]]
    final = {"identificacao": ident, "matriz_comparacao": matriz, "versao": inicio.json()["atualizadoEm"]}
    assert publico.post(respostas, json=final).status_code == 422
    etapa = publico.patch(respostas + "/progresso", json={
        "email": ident["email"], "matriz_comparacao": [[1, 3], [1 / 3, 1]],
        "versao": inicio.json()["atualizadoEm"], "etapa": "dimensoes", "concluir_etapa": True,
    })
    assert etapa.status_code == 200, etapa.text
    notificar.assert_not_called()
    reset = respostas + "/reiniciar"
    chave_reset = {"email": ident["email"], "versao": etapa.json()["atualizadoEm"]}
    assert TestClient(app).post(reset, json=chave_reset).status_code == 422
    assert publico.post(reset, json={**chave_reset, "versao": inicio.json()["atualizadoEm"]}).status_code == 422
    reinicio = publico.post(reset, json=chave_reset)
    assert reinicio.status_code == 200, reinicio.text
    limpo = reinicio.json()
    assert limpo["id"] == inicio.json()["id"] and limpo["inscricao_id"] == inicio.json()["inscricao_id"]
    assert limpo["status"] == "em_preenchimento" and limpo["matriz_comparacao"] == [[1, None, None], [None, 1, None], [None, None, 1]]
    assert "julgamento_dimensoes" not in limpo["estatisticas"]
    assert atualizar.call_args.kwargs["liberar_vaga"] is False
    assert publico.patch(respostas + "/progresso", json={
        "email": ident["email"], "matriz_comparacao": matriz, "versao": limpo["atualizadoEm"],
    }).status_code == 422
    etapa = publico.patch(respostas + "/progresso", json={
        "email": ident["email"], "matriz_comparacao": [[1, 3], [1 / 3, 1]],
        "versao": limpo["atualizadoEm"], "etapa": "dimensoes", "concluir_etapa": True,
    })
    assert etapa.status_code == 200, etapa.text
    envio = publico.post(respostas, json={**final, "versao": etapa.json()["atualizadoEm"]})
    assert envio.status_code == 201, envio.text
    assert atualizar.call_args.kwargs["liberar_vaga"] is True
    assert envio.json()["estatisticas"]["pesos_globais_individuais"] == pytest.approx([.375, .375, .25])
    assert gestor.get(gestao).json()["participacao"]["enviadas"] == 1
    notificar.assert_called_once_with(ambiente["id"], envio.json()["id"])
    assert publico.post(reset, json={**chave_reset, "versao": envio.json()["atualizadoEm"]}).status_code == 422


def test_fluxo_colaborativo_completo(monkeypatch) -> None:
    fake = _instalar_fake_repo(monkeypatch)
    gestor = _client_autenticado("GESTOR")

    # 1. Gestor cria o ambiente colaborativo com dois convidados.
    resp = gestor.post(
        "/api/ahp/comparacao-colaborativa/ambientes",
        json={
            "hierarquizacao_id": HIERARQUIZACAO_ID,
            "convites": [{"email": "a@x.gov.br"}, {"email": "b@x.gov.br"}],
            "valido_ate": "2030-12-31T23:59:59+00:00",
        },
    )
    assert resp.status_code == 201, resp.text
    ambiente = resp.json()
    token = ambiente["token"]
    assert ambiente["status"] == "ativa"
    assert ambiente["url_publica"].endswith(f"/public/analise-multicriterio/formulario-comparacao-pareada/{token}/")
    assert TestClient(app).get(f"/public/analise-multicriterio/formulario-comparacao-pareada/{token}/", follow_redirects=False).status_code == 200

    # O módulo lista e permite ajustar participantes e prazo do julgamento aberto.
    resp = gestor.get("/api/ahp/comparacao-colaborativa/ambientes")
    assert resp.status_code == 200
    assert [item["id"] for item in resp.json()] == [ambiente["id"]]
    resp = gestor.patch(
        f"/api/ahp/comparacao-colaborativa/ambientes/{ambiente['id']}",
        json={
            "convites": [{"email": "a@x.gov.br"}, {"email": "b@x.gov.br"}],
            "valido_ate": "2031-01-31T23:59:59+00:00",
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["valido_ate"].startswith("2031-01-31")

    # 2. O link sozinho não libera critérios; e-mail e código são necessários.
    publico = TestClient(app)
    resp = publico.get(f"/api/ahp/comparacao-colaborativa/publico/{token}?email=a@x.gov.br")
    assert resp.status_code == 200
    assert resp.json()["email_autorizado"] is False
    assert resp.json()["criterios"] == []
    assert "token_acesso" not in resp.json()
    codigo = KEY
    assert ambiente["token_acesso"] is None
    assert fake.ambientes[ambiente["id"]]["token_acesso"] is None
    resp = publico.post(f"/api/ahp/comparacao-colaborativa/publico/{token}/acesso",
                        json={"email": "a@x.gov.br", "token_acesso": codigo})
    assert resp.status_code == 200, resp.text
    dados = resp.json()
    assert dados["email_autorizado"] is True
    assert dados["criterios"] == ["Custo", "Prazo"]

    # E-mail não convidado não é autorizado.
    resp = publico.post(f"/api/ahp/comparacao-colaborativa/publico/{token}/acesso",
                        json={"email": "z@x.gov.br", "token_acesso": codigo})
    assert resp.status_code == 422

    # 3. Dois participantes enviam respostas consistentes.
    for email, valor in (("a@x.gov.br", 3.0), ("b@x.gov.br", 1 / 3)):
        inicio = publico.post(
            f"/api/ahp/comparacao-colaborativa/publico/{token}/respostas/iniciar",
            json={"token_acesso": codigo, "identificacao": {"nome_completo": "Participante", "email": email, "instituicao": "SP Águas"}},
        )
        assert inicio.status_code == 200, inicio.text
        assert inicio.json()["status"] == "em_preenchimento"
        progresso = publico.patch(
            f"/api/ahp/comparacao-colaborativa/publico/{token}/respostas/progresso",
            json={"email": email, "token_acesso": codigo, "matriz_comparacao": [[1.0, valor], [1.0 / valor, 1.0]]},
        )
        assert progresso.status_code == 200, progresso.text
        assert progresso.json()["status"] == "em_preenchimento"
        resp = publico.post(
            f"/api/ahp/comparacao-colaborativa/publico/{token}/respostas",
            json={
                "token_acesso": codigo,
                "identificacao": {
                    "nome_completo": "Participante",
                    "email": email,
                    "instituicao": "SP Águas",
                },
                "matriz_comparacao": [[1.0, valor], [1.0 / valor, 1.0]],
            },
        )
        assert resp.status_code == 201, resp.text
        assert resp.json()["consistente"] is True
        assert resp.json()["status"] == "enviada"

    # Resposta duplicada do mesmo e-mail é rejeitada.
    resp = publico.post(
        f"/api/ahp/comparacao-colaborativa/publico/{token}/respostas",
        json={
            "token_acesso": codigo,
            "identificacao": {
                "nome_completo": "Participante",
                "email": "a@x.gov.br",
                "instituicao": "SP Águas",
            },
            "matriz_comparacao": [[1.0, 2.0], [0.5, 1.0]],
        },
    )
    assert resp.status_code == 422

    # 4. Gestor lista as respostas recebidas.
    ambiente_id = ambiente["id"]
    resp = gestor.get(
        f"/api/ahp/comparacao-colaborativa/ambientes/{ambiente_id}/respostas"
    )
    assert resp.status_code == 200
    assert len(resp.json()) == 2

    # 5. Gestor consolida por média aritmética (AIJ).
    resp = gestor.post(
        f"/api/ahp/comparacao-colaborativa/ambientes/{ambiente_id}/consolidar"
    )
    assert resp.status_code == 200, resp.text
    corpo = resp.json()
    assert corpo["status"] == "consolidada"
    cons = corpo["consolidacao"]
    assert cons["respostas_consolidadas"] == 2
    # Consolidação por média aritmética (AIJ): (3 + 1/3) / 2 = 5/3; pesos 5/8 e 3/8 e RC = 0.
    assert cons["matriz_consolidada"][0][1] == pytest.approx(5 / 3)
    assert cons["pesos_consolidados"] == pytest.approx([5 / 8, 3 / 8])
    assert cons["consistente"] is True
    assert fake.ambientes[ambiente_id]["status"] == "consolidada"
    assert fake.ambientes[ambiente_id]["hierarquizacao_data_persistida"] is None
    assert fake.ambientes[ambiente_id]["matriz_id"] == CONFIG_ID
    assert fake.ambientes[ambiente_id]["hierarquizacao_id"] is None


def test_julgamento_usa_matriz_cadastrada_ignora_matriz_enviada(monkeypatch):
    fake = _instalar_fake_repo(monkeypatch)
    criteria = [{"criterio":"Oficial A","premissa":"Premissa preservada","Etapa":"Fase 3"},{"criterio":"Oficial B","Etapa":"Fase 3"}]
    monkeypatch.setattr(service.hierarq_repo,"get_by_id",lambda _: {"codigo":"H-1","nome":"Hierarquização","dados_hierarquizacao":{"cabecalho_grupo":{"matriz_premissas_criterios":{"arquivo":"original.xlsx","linhas":criteria}}}})
    response = _client_autenticado().post("/api/ahp/comparacao-colaborativa/ambientes",json={"hierarquizacao_id":HIERARQUIZACAO_ID,"matriz_premissas_criterios":[{"criterio":"Injetado A"},{"criterio":"Injetado B"}],"convites":[{"email":"a@x.gov.br"}],"valido_ate":"2030-12-31T23:59:59+00:00"})
    assert response.status_code == 201, response.text
    saved = fake.ambientes[response.json()["id"]]
    assert saved["criterios"] == criteria
    assert saved["arquivo_matriz_nome"] == "original.xlsx"


def test_julgamento_sem_matriz_na_hierarquizacao_nao_aceita_upload_alternativo(monkeypatch):
    _instalar_fake_repo(monkeypatch)
    monkeypatch.setattr(service.hierarq_repo,"get_by_id",lambda _: {"codigo":"H-1","nome":"Sem matriz","dados_hierarquizacao":{}})
    response = _client_autenticado().post("/api/ahp/comparacao-colaborativa/ambientes",json={"hierarquizacao_id":HIERARQUIZACAO_ID,"matriz_premissas_criterios":[{"criterio":"Outro A"},{"criterio":"Outro B"}],"convites":[{"email":"a@x.gov.br"}],"valido_ate":"2030-12-31T23:59:59+00:00"})
    assert response.status_code == 422, response.text


def _emissoes_pdf_falsas(monkeypatch):
    from contextlib import contextmanager
    sequencias = {True: 0, False: 0}
    emitidos = []

    @contextmanager
    def emitir(analise_id, parcial, formato="pdf"):
        sequencias[parcial] += 1
        codigo = f'{"RP" if parcial else "RF"}-{sequencias[parcial]:06d}'
        yield codigo
        emitidos.append((analise_id, parcial, codigo, formato))

    monkeypatch.setattr(repo, "emissao_relatorio", emitir)
    return emitidos


@pytest.mark.parametrize("parcial,numero", [(True, 1), (False, 1), (True, 1000000)])
def test_emissao_relatorio_registra_codigo_e_reverte_falha_do_pdf(monkeypatch, parcial, numero):
    contexto = MagicMock()
    conn = contexto.__enter__.return_value
    codigo = f'{"RP" if parcial else "RF"}-{numero:06d}'
    conn.execute.return_value.fetchone.side_effect = [
        {"numero": numero}, {"codigo": codigo}] * 3
    monkeypatch.setattr(repo, "get_connection", lambda: contexto)
    with repo.emissao_relatorio(CONFIG_ID, parcial) as recebido:
        assert recebido == codigo
    assert conn.execute.call_args.args[1] == (codigo, parcial, "pdf", CONFIG_ID)
    with repo.emissao_relatorio(CONFIG_ID, parcial, "csv"):
        pass
    assert conn.execute.call_args.args[1] == (codigo, parcial, "csv", CONFIG_ID)
    assert contexto.__exit__.call_args.args[0] is None
    contexto.__exit__.return_value = False
    with pytest.raises(ValueError, match="Falha ao gerar PDF"):
        with repo.emissao_relatorio(CONFIG_ID, parcial):
            raise ValueError("Falha ao gerar PDF")
    assert contexto.__exit__.call_args.args[0] is ValueError


def _validar_tabelas_pdf_em_linha_unica(monkeypatch):
    from api.services import relatorio_pesos_globais_pdf as relatorio
    original = relatorio._tabela_ajustada
    tabelas = []

    def conferir(*args, **kwargs):
        tabela = original(*args, **kwargs)
        assert sum(tabela._argW) == pytest.approx(kwargs.get("largura", relatorio.estilo.LARGURA))
        padding = kwargs.get("padding", 3)
        for linha in tabela._cellvalues:
            for celula, largura in zip(linha, tabela._argW, strict=True):
                celula.wrap(largura - 2 * padding, relatorio.estilo.ALTURA)
                assert len(celula.blPara.lines) <= 1, celula.getPlainText()
        tabelas.append(tabela)
        return tabela

    monkeypatch.setattr(relatorio, "_tabela_ajustada", conferir)
    return tabelas


def _ranking_parcial_de_duas_respostas(monkeypatch):
    _emissoes_pdf_falsas(monkeypatch)
    criterios = [{"Critério": n, "Dimensão": d} for n, d in (("Custo", "Financeira"), ("Prazo", "Financeira"), ("Acesso", "Social"))]
    ambiente = {"id": CONFIG_ID, "nome": "Workshop PLI-SP 2050", "codigo": "JUL-1", "criterios": criterios,
                "modo_comparacao": "duas_etapas", "convites": [{"email": "a@x.gov.br"}, {"email": "b@x.gov.br"}, {"email": "c@x.gov.br"}]}

    def resposta(ident, nome, dimensoes, custo_prazo):
        matriz = [[1, custo_prazo, 1], [1 / custo_prazo, 1, 1], [1, 1, 1]]
        return {"id": ident, "nome_completo": nome, "email": f"{ident}@x.gov.br", "status": "enviada", "consistente": True,
                "matriz_comparacao": matriz, "estatisticas": {
                    "pesos_globais_individuais": [.4, .2, .4],
                    "julgamento_dimensoes": {"resultado": {"CR": 0}, "dimensoes": ["Financeira", "Social"],
                                             "matriz": [[1, dimensoes], [1 / dimensoes, 1]]}}}

    respostas = [resposta("a", "Ana", 3, 3), resposta("b", "Bia", 1 / 3, 5)]
    monkeypatch.setattr(service.repo, "get_ambiente_by_id", lambda _: ambiente)
    monkeypatch.setattr(service.repo, "list_respostas", lambda _: respostas)
    gravado = {}
    monkeypatch.setattr(service.analise_repo, "insert_with_respostas", lambda dados, itens: gravado.update(dados, id=CONFIG_ID) or gravado)
    monkeypatch.setattr(service.analise_repo, "get_by_id", lambda _: {**gravado, "ambiente_id": CONFIG_ID, "criado_em": None})
    monkeypatch.setattr(service.analise_repo, "list_resposta_ids", lambda _: ["a", "b"])
    payload = service.AnaliseColaborativaCreateSchema(nome="Parcial", metodo_agregacao="geometrica", parcial=True)
    service._consolidar_prioridades_individuais(ambiente, respostas, "Parcial", None, payload)
    return gravado


def test_relatorio_pdf_da_parcial_identifica_recebidas_e_usa_nome_do_julgamento(monkeypatch):
    _ranking_parcial_de_duas_respostas(monkeypatch)
    tabelas = _validar_tabelas_pdf_em_linha_unica(monkeypatch)
    nome, pdf = service.relatorio_pdf_analise(CONFIG_ID)
    assert len(tabelas) >= 4
    assert nome == "Workshop_PLI-SP_2050_relatorio_parcial_pesos_globais.pdf"
    assert pdf.startswith(b"%PDF")
    from io import BytesIO
    from pypdf import PdfReader
    leitor = PdfReader(BytesIO(pdf))
    assert len(leitor.pages) <= 4
    texto = " ".join("\n".join(p.extract_text() for p in leitor.pages).split())
    secoes = ["1 Colaboradores", "2 Notas e pesos de critérios e dimensões",
              "3 Parâmetros de cálculo", "4 Resultados", "4.1 Ranking das dimensões",
              "4.2 Ranking dos critérios em cada dimensão", "4.3 Ranking global dos critérios"]
    assert [texto.index(secao) for secao in secoes] == sorted(texto.index(secao) for secao in secoes)
    assert "100,00% (único)" in texto and "critério único (Social)" in texto
    listagem = texto.split("Julgadores incluídos no cálculo", 1)[1].split("RC individual:", 1)[0]
    assert listagem.count("Cód. Colaborador RC") == 3
    assert "Código do relatório: RP-000001" in texto
    assert "Relatório parcial dos pesos globais dos critérios" in texto
    assert "PARCIAL" not in texto
    assert "SICARD - Pesos globais parciais" not in texto
    assert "Comparações pareadas por par" not in texto
    from api.services import relatorio_pesos_globais_pdf as relatorio
    valores = [["Código", "Conteúdo"], ["JE1", "Registro com instituição e origem " * 40]]
    ajustada = relatorio._tabela_ajustada(relatorio.estilo._estilos(), valores)
    assert ajustada._argW[1] > ajustada._argW[0]
    assert ajustada._cellvalues[1][1].getPlainText() == valores[1][1].strip()
    assert ajustada._cellvalues[1][1].style.fontSize < relatorio.estilo._estilos()["cel"].fontSize
    emitidos = _emissoes_pdf_falsas(monkeypatch)
    monkeypatch.setattr(relatorio, "documento", lambda dados: dados["codigo_relatorio"].encode())
    assert service.relatorio_pdf_analise(CONFIG_ID)[1] == b"RP-000001"
    assert service.relatorio_pdf_analise(CONFIG_ID)[1] == b"RP-000002"
    service.analise_repo.get_by_id(CONFIG_ID)["estatisticas_analise"]["parcial"] = False
    assert service.relatorio_pdf_analise(CONFIG_ID)[1] == b"RF-000001"
    assert [codigo for _, _, codigo, _ in emitidos] == ["RP-000001", "RP-000002", "RF-000001"]
    dados = service._dados_relatorio_pesos_globais(
        service.analise_repo.get_by_id(CONFIG_ID), service.repo.get_ambiente_by_id(CONFIG_ID), service.repo.list_respostas(CONFIG_ID))
    assert not dados["parcial"] and (dados["respostas_recebidas"], dados["convidados"]) == (2, 3)
    assert [len(par["notas"]) for par in dados["pares_dimensoes"]] == [2]
    assert sum(linha["ponderado"] for linha in dados["criterios"]) == pytest.approx(1)
    assert all(linha["ponderado"] == pytest.approx(linha["bruto"] * linha["peso_dimensao"]) for linha in dados["criterios"])


@pytest.mark.parametrize("quantidade", [1, 22, 31])
def test_listagem_pdf_distribui_julgadores_em_tres_blocos_sem_omissoes(quantidade):
    from api.services import relatorio_pesos_globais_pdf as relatorio
    codigos = [f'J{i+1}' if i < 20 else f'JE{i+1}' for i in range(quantidade)]
    julgadores = [{"nome": f"Colaborador {i+1}", "rc_dimensoes": None if i >= 20 else .05}
                 for i in range(quantidade)]
    tabela = relatorio._lista_colaboradores(relatorio.estilo._estilos(), {"julgadores": julgadores}, codigos)
    linhas = [[celula.getPlainText() for celula in linha] for linha in tabela._cellvalues]
    por_bloco = (quantidade + 2) // 3
    assert len(linhas) == por_bloco + 1
    assert linhas[0] == ["Cód.", "Colaborador", "RC"] * 3
    observados = []
    for coluna in (0, 3, 6):
        for linha in linhas[1:]:
            if linha[coluna] != "—":
                observados.append(linha[coluna])
                indice = codigos.index(linha[coluna])
                assert linha[coluna + 1] == julgadores[indice]["nome"]
                assert linha[coluna + 2] == ("—" if indice >= 20 else "0,050")
    assert observados == codigos


def test_rota_do_relatorio_pdf_entrega_attachment(monkeypatch):
    _ranking_parcial_de_duas_respostas(monkeypatch)
    resposta = _client_autenticado().get(f"/api/ahp/comparacao-colaborativa/analises/{CONFIG_ID}/relatorio.pdf")
    assert resposta.status_code == 200, resposta.text
    assert resposta.headers["content-type"] == "application/pdf"
    assert 'filename="Workshop_PLI-SP_2050_relatorio_parcial_pesos_globais.pdf"' in resposta.headers["content-disposition"]
    assert resposta.content.startswith(b"%PDF")


def _linhas_csv(conteudo: bytes) -> list[dict[str, str]]:
    import csv as modulo_csv
    import io
    from api.services import relatorio_pesos_globais_csv as planilha
    texto = conteudo.decode("utf-8")
    assert texto.startswith("\ufeff")
    leitor = modulo_csv.DictReader(io.StringIO(texto[1:]), delimiter=";")
    assert leitor.fieldnames[:len(planilha.COLUNAS_FIXAS)] == planilha.COLUNAS_FIXAS
    linhas = list(leitor)
    assert all(None not in linha and len(linha) == len(leitor.fieldnames) for linha in linhas)
    return linhas


def _campos(linha, *colunas):
    return [linha[coluna] for coluna in colunas]


def test_csv_do_ranking_coletivo_tem_uma_linha_por_julgador_e_uma_coluna_por_par(monkeypatch):
    _ranking_parcial_de_duas_respostas(monkeypatch)
    monkeypatch.setattr(service.repo, "list_respostas", lambda _: [
        *service.analise_repo.get_by_id(CONFIG_ID)["estatisticas_analise"]["respostas_snapshot"],
        {"id": "p", "nome_completo": "Paulo", "email": "p@x.gov.br", "instituicao": "DER", "status": "em_preenchimento",
         "estatisticas": {"julgamento_dimensoes": {"resultado": {"CR": 0}}}}])
    emitidos = _emissoes_pdf_falsas(monkeypatch)
    resposta = _client_autenticado().get(f"/api/ahp/comparacao-colaborativa/analises/{CONFIG_ID}/relatorio.csv")
    assert resposta.status_code == 200, resposta.text
    assert emitidos == [(CONFIG_ID, True, "RP-000001", "csv")]
    assert resposta.headers["content-type"].startswith("text/csv")
    assert 'filename="Workshop_PLI-SP_2050_dados_analise_ahp.csv"' in resposta.headers["content-disposition"]
    linhas = _linhas_csv(resposta.content)
    assert {linha["Código do relatório"] for linha in linhas} == {"RP-000001"}
    assert {linha["Julgamento"] for linha in linhas} == {"Workshop PLI-SP 2050 (JUL-1)"}
    assert {linha["Medida de tendência central"] for linha in linhas} == {"Média geométrica dos índices"}
    from api.services import relatorio_pesos_globais_csv as planilha
    dimensoes, custo_prazo = "Dimensões · Par 1: Financeira × Social", "Critérios de Financeira · Par 1: Custo × Prazo"
    texto = resposta.content.decode("utf-8")
    assert texto[1:].split("\r\n", 1)[0].split(";")[len(planilha.COLUNAS_FIXAS):] == [
        dimensoes, custo_prazo, "RC: Dimensões", "RC: Critérios de Financeira",
        "Peso da dimensão: Financeira (%)", "Peso da dimensão: Social (%)", "Peso local do critério: Custo (%)",
        "Peso local do critério: Prazo (%)", "Peso local do critério: Acesso (%)"]
    assert [_campos(l, "Tipo de linha", "Código do julgador", "Nome", dimensoes, custo_prazo) for l in linhas] == [
        ["Julgador", "J1", "Ana", "3,0000", "3,0000"],
        ["Julgador", "J2", "Bia", "0,3333", "5,0000"],
        ["Julgador", "", "Paulo", "", ""],
        ["Julgador", "", "", "", ""],
        ["Agregação", "", "Média aritmética", "1,6667", "4,0000"],
        ["Agregação", "", "Média geométrica", "1,0000", "3,8730"],
        ["Agregação", "", "Mediana", "1,6667", "4,0000"],
        ["Agregação", "", "Moda", "1,6667", "4,0000"],
        ["Agregação", "", "Mínimo", "0,3333", "3,0000"],
        ["Agregação", "", "Máximo", "3,0000", "5,0000"],
        ["Agregação", "", "Valor aplicado", "1,0000", "3,8730"],
    ]
    assert _campos(linhas[0], "RC: Dimensões", "Peso da dimensão: Financeira (%)", "Peso local do critério: Custo (%)",
                   "Peso local do critério: Acesso (%)") == ["0,0000", "75,0000", "75,0000", "100,0000"]
    assert _campos(linhas[-1], "RC: Dimensões", "Peso da dimensão: Financeira (%)", "Peso da dimensão: Social (%)",
                   "Peso local do critério: Custo (%)") == ["0,0000", "50,0000", "50,0000", "79,4787"]
    assert [_campos(l, "Nome", "Instituição", "Situação da resposta", "Etapa das dimensões", "Etapa dos critérios",
                    "Incluído no cálculo") for l in (linhas[0], linhas[2], linhas[3])] == [
        ["Ana", "", "Enviada", "Concluída", "Concluída", "Sim"],
        ["Paulo", "DER", "Em preenchimento", "Concluída", "Em andamento", "Não"],
        ["", "", "Não iniciada", "Não iniciada", "Não iniciada", "Não"],
    ]
    assert linhas[3]["E-mail"] == "c@x.gov.br"


def test_csv_pareado_identifica_etapa_unica_e_participantes_sem_resposta():
    from api.services import relatorio_pesos_globais_csv as planilha
    criterios = [{"Critério": nome, "Dimensão": nome} for nome in ("Social", "=Financeira")]
    ambiente = {"id": CONFIG_ID, "nome": "Dimensões", "modo_comparacao": "dimensoes", "criterios": criterios,
                "convites": [{"email": "a@x.gov.br"}, {"email": "z@x.gov.br"}]}
    ana = {"id": "a", "nome_completo": "Ana", "email": "a@x.gov.br", "instituicao": "SEMIL", "status": "enviada",
           "matriz_comparacao": [[1, 3], [1 / 3, 1]]}
    pendente = {"id": "p", "nome_completo": "Paulo", "email": "p@x.gov.br", "instituicao": "DER",
                "status": "em_preenchimento", "matriz_comparacao": [[1, None], [None, 1]]}
    analise = {"nome": "Pesos", "codigo": "ANL-1", "metodo_agregacao": "aij_media_geometrica", "pesos_consolidados": [.25, .75],
               "matriz_consolidada": [[1, 1 / 3], [3, 1]], "lambda_max": 2, "indice_consistencia": 0, "indice_aleatorio": 0,
               "razao_consistencia": 0, "consistente": True, "rc_maximo": .1, "estatisticas_analise": {"criterios_atribuidos": criterios}}
    linhas = _linhas_csv(planilha.csv_pareado(analise, ambiente, [ana], respostas_atuais=[ana, pendente], inscricoes=[],
                                              codigo="RF-000009"))
    assert {linha["Código do relatório"] for linha in linhas} == {"RF-000009"}
    par = "Dimensões · Par 1: Social × =Financeira"
    assert [_campos(l, "Código do julgador", "Nome", "Instituição", "Situação da resposta", "Etapa das dimensões",
                    "Etapa dos critérios", "Incluído no cálculo") for l in linhas[:3]] == [
        ["J1", "Ana", "SEMIL", "Enviada", "Concluída", "Não se aplica", "Sim"],
        ["", "Paulo", "DER", "Em preenchimento", "Em andamento", "Não se aplica", "Não"],
        ["", "", "", "Não iniciada", "Não iniciada", "Não se aplica", "Não"],
    ]
    assert [_campos(l, "Nome", par, "Peso da dimensão: Social (%)") for l in linhas] == [
        ["Ana", "3,0000", "75,0000"], ["Paulo", "", ""], ["", "", ""],
        *[[nome, "3,0000", ""] for nome in ("Média aritmética", "Média geométrica", "Mediana", "Moda", "Mínimo", "Máximo")],
        ["Valor aplicado", "0,3333", "25,0000"],
    ]


def _cenario_exogenos(monkeypatch, modo_origem="duas_etapas"):
    _emissoes_pdf_falsas(monkeypatch)
    from api.services import julgadores_exogenos
    criterios = [{"Critério": n, "Dimensão": d, "Etapa": "Fase 3"}
                 for n, d in (("Custo", "Financeira"), ("Prazo", "Financeira"), ("Acesso", "Social"))]
    destino = _ambiente_row(id=AMBIENTE_ID, nome="Destino", criterios=criterios,
                            modo_comparacao="duas_etapas", convites=[{"email": "interno@x.gov.br"}])
    origem = _ambiente_row(id=CONFIG_ID, nome="Origem", criterios=criterios, modo_comparacao=modo_origem)
    resposta = {**_resposta_row([[1, 3, None], [1 / 3, 1, None], [None, None, 1]]),
                "id": HIERARQUIZACAO_ID, "ambiente_id": CONFIG_ID, "estatisticas": {
                    "julgamento_dimensoes": {"dimensoes": ["Financeira", "Social"],
                                             "matriz": [[1, 3], [1 / 3, 1]], "resultado": {"CR": 0}}}}
    if modo_origem == "dimensoes":
        origem["criterios"] = [{"Critério": "Social", "Etapa": "Fase 3"}, {"Critério": "Financeira", "Etapa": "Fase 3"}]
        resposta["matriz_comparacao"] = [[1, 1 / 3], [3, 1]]
    monkeypatch.setattr(repo, "get_ambiente_by_id", lambda ident: {AMBIENTE_ID: destino, CONFIG_ID: origem}.get(ident))
    monkeypatch.setattr(repo, "list_respostas", lambda ident: [resposta] if ident == CONFIG_ID else [])
    return julgadores_exogenos, destino, origem, resposta


@pytest.mark.parametrize("modo,escopos", [
    ("duas_etapas", ["dimensoes", "criterios"]), ("por_grupo", ["criterios"]), ("dimensoes", ["dimensoes"]),
])
def test_exogenos_comparam_escopos_separadamente_sem_inventar_indices(monkeypatch, modo, escopos):
    exogenos, _, _, _ = _cenario_exogenos(monkeypatch, modo)
    dados = exogenos.previa(AMBIENTE_ID, CONFIG_ID)
    assert dados["confirmacao"] and dados["quantidade"] == 1
    comparacao = dados["comparacao"]
    assert comparacao["atual_nome"] == "Destino" and comparacao["exogeno_nome"] == "Origem"
    assert comparacao["dimensoes"]["linhas"] == [
        {"atual": "Financeira", "exogeno": "Financeira"},
        {"atual": "Social", "exogeno": "Social"},
    ]
    assert ("100%" in comparacao["dimensoes"]["conclusao"]) == ("dimensoes" in escopos)
    if modo == "dimensoes":
        assert all(linha["exogeno"] is None for linha in comparacao["criterios"]["linhas"])
    resposta = dados["respostas"][0]
    assert resposta["estatisticas"]["exogeno"]["escopos"] == escopos
    if "dimensoes" in escopos:
        assert resposta["estatisticas"]["julgamento_dimensoes"]["matriz"] == [[1, 3], [1 / 3, 1]]
    else:
        assert "julgamento_dimensoes" not in resposta["estatisticas"]
    assert bool(resposta["matriz_comparacao"]) == ("criterios" in escopos)


def test_exogenos_reordenam_criterios_e_preservam_reciprocidade(monkeypatch):
    exogenos, _, origem, resposta = _cenario_exogenos(monkeypatch, "por_grupo")
    ordem = [2, 1, 0]
    origem["criterios"] = [origem["criterios"][i] for i in ordem]
    matriz = resposta["matriz_comparacao"]
    resposta["matriz_comparacao"] = [[matriz[i][j] for j in ordem] for i in ordem]
    dados = exogenos.previa(AMBIENTE_ID, CONFIG_ID)
    assert dados["correspondencia"]["criterios"]
    assert dados["respostas"][0]["matriz_comparacao"] == matriz
    assert all(linha["atual"] == linha["exogeno"] for linha in dados["comparacao"]["criterios"]["linhas"])


def test_exogenos_respeitam_ordem_das_dimensoes_da_resposta(monkeypatch):
    exogenos, _, _, resposta = _cenario_exogenos(monkeypatch)
    etapa = resposta["estatisticas"]["julgamento_dimensoes"]
    etapa.update(dimensoes=["Social", "Financeira"], matriz=[[1, 1 / 3], [3, 1]])
    dados = exogenos.previa(AMBIENTE_ID, CONFIG_ID)
    assert dados["respostas"][0]["estatisticas"]["julgamento_dimensoes"]["matriz"] == [[1, 3], [1 / 3, 1]]


def test_exogenos_associacao_explica_grupo_unico_como_dimensoes_sem_alterar_origem(monkeypatch):
    from copy import deepcopy
    exogenos, _, origem, resposta = _cenario_exogenos(monkeypatch, "todos")
    origem["criterios"] = [{"Critério": n, "Etapa": "Fase 3"} for n in ["Social", "Financeira"]]
    resposta["matriz_comparacao"] = [[1, 1 / 3], [3, 1]]
    antes = deepcopy(origem)
    grupos = exogenos.grupos_disponiveis(AMBIENTE_ID, CONFIG_ID)
    assert grupos["grupos"] == [{"id": "etapa1", "nome": "Grupo de comparação — etapa 1",
                                 "itens": ["Social", "Financeira"]}]
    dados = exogenos.previa(AMBIENTE_ID, CONFIG_ID, {"dimensoes": "etapa1"})
    assert dados["correspondencia"] == {"dimensoes": True, "criterios": False}
    r = dados["respostas"][0]
    assert not r["matriz_comparacao"]
    assert r["estatisticas"]["julgamento_dimensoes"]["matriz"] == [[1, 3], [1 / 3, 1]]
    assert r["estatisticas"]["exogeno"]["associacao"] == {"dimensoes": "etapa1"}
    assert origem == antes


def test_exogenos_grupo_de_primeira_etapa_pode_representar_criterios(monkeypatch):
    exogenos, destino, _, _ = _cenario_exogenos(monkeypatch)
    destino["modo_comparacao"] = "todos"
    destino["criterios"] = [{"Critério": n, "Etapa": "Fase 3"} for n in ["Social", "Financeira"]]
    dados = exogenos.previa(AMBIENTE_ID, CONFIG_ID, {"criterios": "etapa1"})
    assert dados["correspondencia"] == {"dimensoes": False, "criterios": True}
    assert dados["respostas"][0]["matriz_comparacao"] == [[1, 1 / 3], [3, 1]]


@pytest.mark.parametrize("associacao", [{}, {"dimensoes": "etapa1", "criterios": "etapa1"},
                                      {"criterios": "etapa2"}], ids=["vazia", "grupo_reutilizado", "grupo_inexistente"])
def test_exogenos_associacao_rejeita_grupo_duplicado_ou_inexistente(monkeypatch, associacao):
    exogenos, _, _, _ = _cenario_exogenos(monkeypatch, "todos")
    with pytest.raises(DemandaValidationError, match="único escopo"):
        exogenos.previa(AMBIENTE_ID, CONFIG_ID, associacao)


def test_exogenos_grupo_com_pares_ausentes_nao_fornece_dimensoes(monkeypatch):
    exogenos, destino, _, _ = _cenario_exogenos(monkeypatch, "por_grupo")
    destino["criterios"] = [{"Critério": n, "Etapa": "Fase 3"} for n in ["Custo", "Prazo", "Acesso"]]
    destino["modo_comparacao"] = "dimensoes"
    with pytest.raises(DemandaValidationError):
        exogenos.previa(AMBIENTE_ID, CONFIG_ID, {"dimensoes": "etapa1"})


@pytest.mark.parametrize("caso", ["faltante", "ambiguo", "dimensao_diferente"])
def test_exogenos_nao_admitem_correspondencia_parcial_ou_ambigua(monkeypatch, caso):
    from copy import deepcopy
    exogenos, _, origem, _ = _cenario_exogenos(monkeypatch, "por_grupo")
    origem["criterios"] = deepcopy(origem["criterios"])
    if caso == "faltante":
        origem["criterios"].pop()
    elif caso == "ambiguo":
        origem["criterios"][1]["Critério"] = "Custo"
    else:
        origem["criterios"][1]["Dimensão"] = "Social"
    dados = exogenos.previa(AMBIENTE_ID, CONFIG_ID)
    assert not dados["correspondencia"]["criterios"]
    assert dados["confirmacao"] is None and not dados["respostas"]
    assert "Incompatível" in dados["comparacao"]["criterios"]["conclusao"]
    assert any(linha["exogeno"] is None for linha in dados["comparacao"]["criterios"]["linhas"])
    if caso != "faltante":
        assert any(linha["atual"] is None for linha in dados["comparacao"]["criterios"]["linhas"])


def test_exogenos_ignoram_rascunhos_e_nao_reimportam_mesma_resposta(monkeypatch):
    exogenos, _, _, resposta = _cenario_exogenos(monkeypatch)
    resposta["status"] = "em_preenchimento"
    assert exogenos.previa(AMBIENTE_ID, CONFIG_ID)["quantidade"] == 0
    resposta["status"] = "enviada"
    monkeypatch.setattr(repo, "list_respostas", lambda _: [resposta])
    assert exogenos.previa(AMBIENTE_ID, CONFIG_ID)["quantidade"] == 0


def test_rota_exogenos_previa_confirmacao_obsoleta_e_sequencia(monkeypatch):
    from contextlib import contextmanager
    exogenos, _, _, resposta = _cenario_exogenos(monkeypatch)
    banco = MagicMock()
    @contextmanager
    def atomic():
        yield banco
    monkeypatch.setattr(exogenos, "atomic_connection", atomic)
    gravacao = MagicMock(return_value=1)
    monkeypatch.setattr(repo, "incluir_exogenos", gravacao)
    cliente = _client_autenticado("GESTOR")
    url = f"/api/ahp/comparacao-colaborativa/ambientes/{AMBIENTE_ID}/julgadores-exogenos"
    corpo = {"origem_id": CONFIG_ID, "associacao": {"dimensoes": "etapa1", "criterios": "etapa2"}}
    assert cliente.post(url, json={"origem_id": CONFIG_ID}).status_code == 422
    dados = cliente.post(url, json=corpo).json()
    gravacao.assert_not_called()
    assert "respostas" not in dados
    assert dados["comparacao"]["dimensoes"]["linhas"][0]["atual"] == "Financeira"
    grupos = cliente.post(url, json={"origem_id": CONFIG_ID, "consultar_grupos": True}).json()
    assert [g["id"] for g in grupos["grupos"]] == ["etapa1", "etapa2"]
    assert "confirmacao" not in grupos
    resposta["matriz_comparacao"][0][1] = 5
    resposta["matriz_comparacao"][1][0] = 1 / 5
    assert cliente.post(url, json={**corpo, "confirmacao": dados["confirmacao"]}).status_code == 422
    gravacao.assert_not_called()
    dados = cliente.post(url, json=corpo).json()
    assert cliente.post(url, json={**corpo, "associacao": {"dimensoes": "etapa1"},
                                   "confirmacao": dados["confirmacao"]}).status_code == 422
    gravacao.assert_not_called()
    enviado = cliente.post(url, json={**corpo, "confirmacao": dados["confirmacao"]})
    assert enviado.status_code == 200 and enviado.json() == {"incluidos": 1}
    assert gravacao.call_args.args[-1] == 1
    snapshot = gravacao.call_args.args[2][0]["estatisticas"]["exogeno"]
    assert snapshot["origem_id"] == CONFIG_ID and snapshot["incluido_por"] and snapshot["incluido_em"]
    assert TestClient(app).post(url, json={"origem_id": CONFIG_ID}).status_code == 401


def test_calculo_e_pdf_admitem_somente_exogenos_com_coortes_distintas(monkeypatch):
    from copy import deepcopy
    from io import BytesIO
    from pypdf import PdfReader
    exogenos, destino, _, _ = _cenario_exogenos(monkeypatch)
    destino["valido_ate"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    resposta = exogenos.previa(AMBIENTE_ID, CONFIG_ID)["respostas"][0]
    dimensoes, criterios = deepcopy(resposta), deepcopy(resposta)
    dimensoes["estatisticas"]["exogeno"].update(escopos=["dimensoes"], codigo="JE2")
    dimensoes["matriz_comparacao"] = []
    criterios["id"] = CONFIG_ID
    criterios["estatisticas"]["exogeno"].update(escopos=["criterios"], codigo="JE3")
    del criterios["estatisticas"]["julgamento_dimensoes"]
    for r in (dimensoes, criterios):
        r["estatisticas"]["exogeno"].update(incluido_por=AMBIENTE_ID, incluido_em="2026-12-02T13:00:00+00:00")
        r.update(nome_completo="Especialista exógeno", instituicao="Instituição de origem")
    respostas = [dimensoes, criterios]
    monkeypatch.setattr(repo, "list_respostas", lambda _: respostas)
    gravado = {}
    monkeypatch.setattr(service.analise_repo, "insert_with_respostas",
                        lambda dados, itens: gravado.update(dados, id=AMBIENTE_ID) or gravado)
    monkeypatch.setattr(service.analise_repo, "list_resposta_ids", lambda _: [r["id"] for r in respostas])
    monkeypatch.setattr(service.analise_repo, "get_by_id", lambda _: gravado)
    payload = service.AnaliseColaborativaCreateSchema(nome="Coortes distintas", metodo_agregacao="aritmetica", parcial=False)
    resultado = service.criar_analise(AMBIENTE_ID, payload)
    assert resultado.pesos_consolidados == pytest.approx([.5625, .1875, .25])
    assert resultado.estatisticas_analise["observacoes_dimensoes"] == 1
    assert resultado.estatisticas_analise["observacoes_criterios"] == 1
    dados = service._dados_relatorio_pesos_globais(gravado, destino, respostas)
    assert dados["julgadores"][1]["rc_dimensoes"] is None
    assert len(dados["pares_dimensoes"][0]["notas"]) == 1
    assert len(dados["grupos"][0]["pares"][0]["notas"]) == 1
    monkeypatch.setattr(repo, "list_respostas", lambda _: pytest.fail("PDF deve usar a fotografia, não a origem atual"))
    tabelas = _validar_tabelas_pdf_em_linha_unica(monkeypatch)
    _, pdf = service.relatorio_pdf_analise(AMBIENTE_ID)
    assert len(tabelas) >= 5
    texto = "\n".join(p.extract_text() for p in PdfReader(BytesIO(pdf)).pages)
    assert "JE2" in texto and "JE3" in texto and "Origem" in texto
    assert "exógenos" in texto and "observações" in texto and "imputados" in texto
    principal, anexo = texto.split("Anexo A", 1)
    assert "Comparações pareadas por par" not in principal and "Ranking global dos critérios" in principal
    assert "Código do relatório: RF-000001" in principal
    assert "Cálculo final" in principal and "Participantes sem resposta" in principal
    assert "Prazo de preenchimento" in principal
    assert "Registro da inclusão" in anexo
    assert CONFIG_ID not in "".join(principal.split()) and CONFIG_ID in "".join(anexo.split())
    monkeypatch.setattr(repo, "list_respostas", lambda _: respostas)
    linhas = _linhas_csv(service.relatorio_csv_analise(AMBIENTE_ID)[1])
    assert {linha["Código do relatório"] for linha in linhas} == {"RF-000002"}, "CSV consome a numeração após o PDF"
    par_dimensoes, par_criterios = "Dimensões · Par 1: Financeira × Social", "Critérios de Financeira · Par 1: Custo × Prazo"
    assert [_campos(l, "Código do julgador", "Nome", "Instituição", "Tipo de julgador", "Julgamento de origem",
                    "Etapa das dimensões", "Etapa dos critérios", "Incluído no cálculo") for l in linhas[:2]] == [
        ["JE2", "Especialista exógeno", "Instituição de origem", "Exógeno", "Origem", "Concluída", "Não participa", "Sim"],
        ["JE3", "Especialista exógeno", "Instituição de origem", "Exógeno", "Origem", "Não participa", "Concluída", "Sim"],
    ]
    assert [bool(l[par_dimensoes]) for l in linhas[:2]] == [True, False]
    assert [bool(l[par_criterios]) for l in linhas[:2]] == [False, True]
    assert len(linhas) == 3 + 7
    assert _campos(linhas[2], "E-mail", "Situação da resposta", par_dimensoes) == ["interno@x.gov.br", "Não iniciada", ""]
    from api.services import relatorio_pesos_globais_pdf as relatorio
    from reportlab.pdfgen.canvas import Canvas

    def desenhar(reguas):
        saida, seletores = BytesIO(), []
        canvas = Canvas(saida, pagesize=(reguas.width, reguas.height))
        marcador = canvas.roundRect

        def registrar(x, y, largura, altura, *args, **kwargs):
            seletores.append(((x + largura / 2) / reguas.width, y + altura / 2))
            return marcador(x, y, largura, altura, *args, **kwargs)

        monkeypatch.setattr(canvas, "roundRect", registrar)
        reguas.drawOn(canvas, 0, 0)
        canvas.showPage()
        canvas.save()
        return seletores, PdfReader(BytesIO(saida.getvalue())).pages[0].extract_text()

    graficos = relatorio._comparacoes_individuais(relatorio.estilo._estilos(), respostas, destino)[2:]
    titulos = [grafico._content[0].getPlainText() for grafico in graficos]
    assert titulos == ["Dimensões · Par 1 — Financeira × Social", "Critérios · Par 1 — Custo × Prazo"]
    for grafico in graficos:
        titulo, escopo, painel, _ = grafico._content
        tabela, _, reguas = painel._cellvalues[0]
        seletores, texto = desenhar(reguas)
        dimensao = titulo.getPlainText().startswith("Dimensões")
        assert all(rotulo in texto for rotulo in (
            ["JE2", "DM 1", "DM 2"] if dimensao else ["JE3", "CT 1", "CT 2"]))
        assert escopo.getPlainText() == (
            "DM 1: Financeira · DM 2: Social" if dimensao else "CT 1: Custo · CT 2: Prazo")
        celulas = [[(celula[0] if isinstance(celula, (tuple, list)) else celula).getPlainText()
                    for celula in linha] for linha in tabela._cellvalues]
        assert celulas[0] == ["Código", "Nome do colaborador", "Instituição", "Índice atribuído"]
        assert celulas[1] == ["JE2" if dimensao else "JE3", "Especialista exógeno",
                              "Instituição de origem", "3,000"]
        assert len(seletores) == 1
        assert seletores[0][0] == pytest.approx(.25 + .63 * 3 / 8)
    completo = deepcopy(criterios)
    completo["estatisticas"]["exogeno"]["escopos"] = ["dimensoes", "criterios"]
    completo["estatisticas"]["julgamento_dimensoes"] = deepcopy(dimensoes["estatisticas"]["julgamento_dimensoes"])
    reunidos = relatorio._comparacoes_individuais(relatorio.estilo._estilos(), [completo], destino)[2:]
    assert len(reunidos) == 2
    assert [bloco._content[0].getPlainText() for bloco in reunidos] == titulos
    assert all(bloco._content[2]._cellvalues[0][2].observacoes[0]["codigo"] == "JE3" for bloco in reunidos)
    seletores, texto = desenhar(relatorio._ReguasComparacao("Dimensões", [
        {"codigo": f"J{i+1}", "valor": valor} for i, valor in enumerate([1 / 3, 3, 1, 9, 1 / 9, 2])],
        200, [25] * 7))
    assert [x for x, _ in seletores] == pytest.approx(
        [.25 + .63 * indice / 8 for indice in [5, 3, 4, 0, 8, 3]])
    assert all(rotulo in texto for rotulo in ["DM 1", "DM 2", "0,333", "3,000", "1,000", "2,000"])
    intrinseco = deepcopy(completo)
    intrinseco["estatisticas"].pop("exogeno")
    intrinseco["matriz_comparacao"][0][1] = 1 / 3
    intrinseco["matriz_comparacao"][1][0] = 3
    comparados = relatorio._comparacoes_individuais(relatorio.estilo._estilos(), [intrinseco, completo], destino)[2:]
    assert len(comparados) == 2
    for bloco in comparados:
        regua = bloco._content[2]._cellvalues[0][2]
        assert [j["codigo"] for j in regua.observacoes] == ["J1", "JE3"]
    seletores, _ = desenhar(comparados[1]._content[2]._cellvalues[0][2])
    assert [x for x, _ in seletores] == pytest.approx([.25 + .63 * 5 / 8, .25 + .63 * 3 / 8])
    muitos_pares = {"nome_completo": "Julgador com muitos pares", "estatisticas": {},
                   "matriz_comparacao": [[1] * 8 for _ in range(8)]}
    muitos_pares["matriz_comparacao"][0][1] = None
    muitos_pares["matriz_comparacao"][1][0] = None
    muitos_pares["matriz_comparacao"][6][7] = 1 / 3
    muitos_pares["matriz_comparacao"][7][6] = 3
    ambiente = {"modo_comparacao": "todos", "criterios": [{"Critério": f"Item {i}"} for i in range(8)]}
    blocos = relatorio._comparacoes_individuais(relatorio.estilo._estilos(), [muitos_pares], ambiente)[2:]
    assert len(blocos) == 27
    titulos = [bloco._content[0].getPlainText() for bloco in blocos]
    assert len(set(titulos)) == 27 and not any("Item 0 × Item 1" in titulo for titulo in titulos)
    assert titulos[0].startswith("Critérios · Par 2 —") and titulos[-1].startswith("Critérios · Par 28 —")
    reguas = [bloco._content[2]._cellvalues[0][2] for bloco in blocos]
    assert all(len(desenhar(regua)[0]) == 1 for regua in reguas)
    assert desenhar(reguas[-1])[0][-1][0] == pytest.approx(.25 + .63 * 5 / 8)
    numerosas = [deepcopy(criterios) for _ in range(32)]
    for i, resposta in enumerate(numerosas):
        resposta["estatisticas"]["exogeno"]["codigo"] = f"JE{i+1}"
    numerosas[0]["matriz_comparacao"][0][1] = None
    numerosas[0]["matriz_comparacao"][1][0] = None
    continuacoes = relatorio._comparacoes_individuais(relatorio.estilo._estilos(), numerosas, destino)[2:]
    assert len(continuacoes) == 3
    reguas = [bloco._content[2]._cellvalues[0][2] for bloco in continuacoes]
    assert [len(regua.observacoes) for regua in reguas] == [15, 15, 1]
    assert [j["codigo"] for regua in reguas for j in regua.observacoes] == [f"JE{i}" for i in range(2, 33)]
    for resposta in numerosas:
        resposta["instituicao"] = "Instituição com denominação extensa para conferir a paginação " * 8
    extensas = relatorio._comparacoes_individuais(relatorio.estilo._estilos(), numerosas, destino)[2:]
    assert len(extensas) > 3
    assert [j["codigo"] for bloco in extensas for j in bloco._content[2]._cellvalues[0][2].observacoes] == [
        f"JE{i}" for i in range(2, 33)]
    for bloco in extensas:
        tabela, _, regua = bloco._content[2]._cellvalues[0]
        assert regua.height == pytest.approx(tabela.wrap(regua.width, relatorio.estilo.ALTURA)[1])


def test_calculo_exogeno_bloqueia_etapa_inteira_ausente(monkeypatch):
    exogenos, _, _, _ = _cenario_exogenos(monkeypatch, "dimensoes")
    resposta = exogenos.previa(AMBIENTE_ID, CONFIG_ID)["respostas"][0]
    monkeypatch.setattr(repo, "list_respostas", lambda _: [resposta])
    payload = service.AnaliseColaborativaCreateSchema(nome="Incompleto", metodo_agregacao="aritmetica", parcial=True)
    with pytest.raises(DemandaValidationError, match="dimensões e uma de critérios"):
        service.criar_analise(AMBIENTE_ID, payload)


@pytest.mark.parametrize("modo", ["dimensoes", "todos", "por_grupo"])
def test_pdf_de_analise_pareada_explicita_procedencia_exogena(monkeypatch, modo):
    from copy import deepcopy
    from io import BytesIO
    from pypdf import PdfReader
    exogenos, destino, origem, resposta = _cenario_exogenos(monkeypatch, modo)
    destino["modo_comparacao"] = modo
    if modo == "dimensoes":
        destino["criterios"] = origem["criterios"]
    elif modo == "todos":
        resposta["matriz_comparacao"] = [[1, 3, 3], [1 / 3, 1, 1], [1 / 3, 1, 1]]
    projetada = exogenos.previa(AMBIENTE_ID, CONFIG_ID,
                               {"dimensoes" if modo == "dimensoes" else "criterios": "etapa1"})["respostas"][0]
    projetada["estatisticas"]["exogeno"].update(codigo="JE2", incluido_por=AMBIENTE_ID,
                                              incluido_em="2026-12-02T13:00:00+00:00")
    intrinseca = deepcopy(projetada)
    intrinseca.update(id=AMBIENTE_ID, nome_completo="Colaborador intrínseco")
    intrinseca["instituicao"] = "Instituição intrínseca"
    intrinseca["estatisticas"].pop("exogeno")
    projetada["nome_completo"] = "Colaborador exógeno"
    projetada["instituicao"] = "Instituição exógena"
    monkeypatch.setattr(repo, "list_respostas", lambda _: [intrinseca, projetada])
    gravado = {}
    monkeypatch.setattr(service.analise_repo, "insert_with_respostas",
                        lambda dados, itens: gravado.update(dados, id=AMBIENTE_ID) or gravado)
    monkeypatch.setattr(service.analise_repo, "get_by_id", lambda _: gravado)
    monkeypatch.setattr(service.analise_repo, "list_resposta_ids", lambda _: [intrinseca["id"], projetada["id"]])
    service.criar_analise(AMBIENTE_ID, service.AnaliseColaborativaCreateSchema(
        nome="Análise exógena", dimensao="Financeira" if modo == "por_grupo" else None))
    from api.services import relatorio_pesos_globais_pdf as relatorio
    monkeypatch.setattr(relatorio, "_figura", lambda *_args, **_kwargs: pytest.fail(
        "Réguas pareadas devem ser vetoriais, sem rasterização por julgador"))
    tabelas = _validar_tabelas_pdf_em_linha_unica(monkeypatch)
    _, pdf = service.relatorio_pdf_analise(AMBIENTE_ID)
    assert len(tabelas) >= 5
    leitor = PdfReader(BytesIO(pdf))
    gradientes = {ref.idnum for pagina in leitor.pages
                  for nome, ref in pagina["/Resources"].get("/XObject", {}).items()
                  if "sicard_regua_saaty" in nome}
    assert not gradientes
    texto = "\n".join(p.extract_text() for p in leitor.pages)
    assert "JE2" in texto and "Origem" in texto and "Pesos finais" in texto
    assert "Associação declarada nesta análise" in texto and "etapa 1" in texto
    principal, anexo = texto.split("Anexo A", 1)
    listagem = principal.split("Julgadores incluídos no cálculo", 1)[1].split("2  Notas", 1)[0]
    assert all(t in listagem for t in ["J1", "JE2", "Colaborador intrínseco", "Colaborador exógeno"])
    normalizado = " ".join(listagem.split())
    assert normalizado.count("Cód. Colaborador RC") == 3
    secoes = ["1 Colaboradores", "2 Notas e pesos de critérios e dimensões",
              "3 Parâmetros de cálculo", "4 Resultados"]
    normalizado_principal = " ".join(principal.split())
    assert [normalizado_principal.index(secao) for secao in secoes] == sorted(
        normalizado_principal.index(secao) for secao in secoes)
    assert "Comparações pareadas" not in principal
    assert "Pesos resultantes das dimensões" in principal if modo == "dimensoes" else "Pesos resultantes dos critérios" in principal
    assert "Código do relatório: RF-000001" in principal
    assert "Registro da inclusão" in anexo and "Associação declarada" not in principal


def test_frontend_exogenos_lista_origens_e_restaura_coortes():
    from pathlib import Path
    import subprocess
    source = (Path(__file__).parents[1] / "assets" / "js" / "paginas" / "analise-multicriterio-julgamentos.js").read_text(encoding="utf-8")
    funcoes = source[source.index("  function renderExogenousControls("):source.index("  function renderResponsesForConsolidation(")]
    funcoes += source[source.index("  function renderPairsSection("):source.index("  function renderBlocoPares(")]
    funcoes += source[source.index("  function respostasEnviadas("):source.index("  function criteriosDoRegistro(")]
    funcoes += source[source.index("  function abrirModalExogeno("):source.index("  function renderExogenousControls(")]
    funcoes += source[source.index("  function configurarTipoCalculo("):source.index("  function renderGlobalWeights(")]
    harness = """
const assert = require('node:assert/strict');
var nodes = {};
var $ = id => nodes[id] || (nodes[id] = {dataset:{}, options:[],
  add(o){this.options.push(o);},replaceChildren(...itens){this.options=itens;},
  addEventListener(_,fn){this.change=fn;}});
var Option = function(text,value){this.text=text;this.value=value;};
var modo='julgamentos', julgamentos=[], respostasCentral=[{id:'destino'},{id:'origem',nome:'Origem'}];
var analysisSource={ambiente:{id:'destino',modo_comparacao:'duas_etapas'}};
var analysisWorkspace={estatisticas:{por_par:[]},respostas:[
  {id:'dimensoes',status:'enviada',matriz_comparacao:[]},
  {id:'criterios',status:'enviada',matriz_comparacao:[[1]]}]};
var analysisMode='edit',analysisDims=null,selectedJudgeId=null,analysisResponseIds=new Set();
var calculationDeadlineTimer=null,agendamentos=[];
var clearTimeout=()=>{},setTimeout=(fn,delay)=>{agendamentos.push({fn,delay});return agendamentos.length;};
var CTX_CRITERIOS={},CTX_DIMENSOES={};
var judgeOptions=()=>analysisWorkspace.respostas.map(r=>({id:r.id,codigo:r.id,nome:r.id}));
var escapeHtml=x=>x,paresDoJulgador=()=>[];
function renderResponsesForConsolidation(){}
function renderBlocoPares(){}
function renderFioDerivado(){}
"""
    checks = """
renderExogenousControls();
assert.deepEqual($('ami-exogenous-source').options.map(o=>o.value),['','origem']);
var agora=Date.now(),originalNow=Date.now;
Date.now=()=>agora;
var ambientePrazo={id:'prazo',valido_ate:new Date(agora+1000).toISOString()};
configurarTipoCalculo('ami-linked',ambientePrazo);
assert.equal($('ami-linked-final').disabled,true);
assert.throws(()=>validarTipoCalculo('ami-linked',ambientePrazo),/Final ou Parcial/);
$('ami-linked-parcial').checked=true;
assert.doesNotThrow(()=>validarTipoCalculo('ami-linked',ambientePrazo));
assert.equal(agendamentos.at(-1).delay,1000);
analysisWorkspace.ambiente=ambientePrazo;
agora+=1000;
agendamentos.at(-1).fn();
assert.equal($('ami-linked-final').disabled,false);
$('ami-linked-parcial').checked=false;
$('ami-linked-final').checked=true;
assert.doesNotThrow(()=>validarTipoCalculo('ami-linked',ambientePrazo));
Date.now=originalNow;
renderPairsSection();
$('ami-pairs-judge').value='criterios';$('ami-pairs-judge').change();
assert.deepEqual([...analysisResponseIds],['criterios']);
$('ami-pairs-judge').value='';$('ami-pairs-judge').change();
assert.deepEqual([...analysisResponseIds],['dimensoes','criterios']);
var secoes=[];
var seletoresCriados=[];
var document={activeElement:null,createElement(tag){
  var e={value:'',children:[],querySelector(){return {};},
    add(o){this.children.push(o);},append(...itens){this.children.push(...itens);}};
  if(tag==='select')seletoresCriados.push(e);
  return e;
}};
var modal=$('ami-exogenous-modal');
modal.classList={add(){},remove(){}};
modal.addEventListener=()=>{};modal.removeEventListener=()=>{};
$('ami-exogenous-close').focus=()=>{};
var host=$('ami-exogenous-comparison');
host.replaceChildren=()=>{secoes=[];};host.appendChild=s=>secoes.push(s);
host.querySelectorAll=()=>[];
var dadosComparacao={atual_nome:'Atual',exogeno_nome:'Externo',
  dimensoes:{linhas:[{atual:'Social',exogeno:'Social'}],conclusao:'100%'},
  criterios:{linhas:[{atual:'Custo',exogeno:null}],conclusao:'Incompatível'}};
(async()=>{
  var associando=associarGruposExogenos({origem_nome:'Externo',escopos:['dimensoes','criterios'],
    grupos:[{id:'etapa1',nome:'Grupo de comparação — etapa 1',itens:['Social']}]});
  assert.equal($('ami-exogenous-confirm').disabled,true);
  seletoresCriados[0].value='dimensoes';seletoresCriados[0].onchange();
  assert.equal($('ami-exogenous-confirm').disabled,false);
  $('ami-exogenous-confirm').onclick();
  assert.deepEqual(await associando,{dimensoes:'etapa1'});
  seletoresCriados=[];
  associando=associarGruposExogenos({origem_nome:'Externo',escopos:['dimensoes','criterios'],
    grupos:[{id:'etapa1',nome:'Etapa 1',itens:['Social']},{id:'etapa2',nome:'Etapa 2',itens:['Custo']}]});
  seletoresCriados.forEach(s=>s.value='dimensoes');seletoresCriados[1].onchange();
  assert.equal($('ami-exogenous-confirm').disabled,true);
  seletoresCriados[1].value='criterios';seletoresCriados[1].onchange();
  assert.equal($('ami-exogenous-confirm').disabled,false);
  $('ami-exogenous-confirm').onclick();
  assert.deepEqual(await associando,{dimensoes:'etapa1',criterios:'etapa2'});
  var pendente=confirmarComparacaoExogena({comparacao:dadosComparacao,quantidade:1,confirmacao:'hash',
    correspondencia:{dimensoes:true,criterios:false}});
  assert.equal(secoes.length,2);
  assert.match(secoes[0].innerHTML,/Social/);assert.match(secoes[1].innerHTML,/Custo/);
  assert.equal($('ami-exogenous-confirm').disabled,false);
  $('ami-exogenous-cancel').onclick();
  assert.equal(await pendente,false);assert.equal(modal.hidden,true);
  pendente=confirmarComparacaoExogena({comparacao:dadosComparacao,quantidade:0,confirmacao:null,
    correspondencia:{dimensoes:false,criterios:false}});
  assert.equal($('ami-exogenous-confirm').disabled,true);
  assert.match($('ami-exogenous-conclusion').textContent,/incompatíveis/);
  $('ami-exogenous-close').onclick();assert.equal(await pendente,false);
  pendente=confirmarComparacaoExogena({comparacao:dadosComparacao,quantidade:1,confirmacao:'hash',
    correspondencia:{dimensoes:true,criterios:false}});
  $('ami-exogenous-confirm').onclick();assert.equal(await pendente,true);
})().catch(err=>{console.error(err);process.exitCode=1;});
"""
    result = subprocess.run(["node", "-"], input=harness + funcoes + checks,
                            text=True, capture_output=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


def test_secoes_resultados_e_csv_no_navegador(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", str(root / "tests" / "browser" / "central-respostas-pesos-csv.cjs")],
        cwd=root, env={**os.environ, "SICARD_TEST_PYTHON": sys.executable,
                       "SICARD_TEST_SCREENSHOT_DIR": str(tmp_path)},
        text=True, capture_output=True, check=False, timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr


NOMES_PESSOAS = [
    ("SERGIO AUGUSTO PERES DUAILIBE", "Sergio Augusto Peres Duailibe"),
    ("  joão DA silva   júnior ", "João da Silva Júnior"),
    ("Marcelo De Afonseca e Silva", "Marcelo de Afonseca e Silva"),
    ("ana d'ávila", "Ana D'Ávila"),
    ("jean-pierre dos santos", "Jean-Pierre dos Santos"),
    ("pedro ii", "Pedro II"),
    ("Karin Van de Bilt", "Karin Van de Bilt"),
    ("de souza", "De Souza"),
]


def test_nomes_de_pessoas_sao_formatados_na_api_e_na_interface_com_a_mesma_regra():
    import json
    import subprocess
    from pathlib import Path
    from api.schemas.comparacao_colaborativa import ConviteColaborativoSchema, IdentificacaoColaboradorSchema
    from api.schemas.email import DestinatarioDivulgacaoSchema
    from api.services.nome_pessoa import formatar_nome_pessoa

    assert [formatar_nome_pessoa(bruto) for bruto, _ in NOMES_PESSOAS] == [esperado for _, esperado in NOMES_PESSOAS]
    assert IdentificacaoColaboradorSchema(nome_completo="LUIZ NOTARI", email="a@x.gov.br", instituicao="DER").nome_completo == "Luiz Notari"
    assert ConviteColaborativoSchema(email="a@x.gov.br", nome="adriane steigleder motta").nome == "Adriane Steigleder Motta"
    assert DestinatarioDivulgacaoSchema(destinatario="a@x.gov.br", nome="ERNESTO SAMPAIO").nome == "Ernesto Sampaio"
    with pytest.raises(ValueError):
        IdentificacaoColaboradorSchema(nome_completo="   ", email="a@x.gov.br", instituicao="DER")
    script = (Path(__file__).resolve().parents[1] / "assets" / "js" / "nome-pessoa.js").read_text(encoding="utf-8")
    codigo = ("const vm=require('vm');const ctx={window:{},document:{addEventListener(){}}};vm.runInNewContext(" + json.dumps(script) +
              ",ctx);process.stdout.write(JSON.stringify(" + json.dumps([b for b, _ in NOMES_PESSOAS]) + ".map(ctx.window.SicardNomePessoa.formatar)))")
    saida = subprocess.run(["node", "-e", codigo], capture_output=True, check=True)
    assert json.loads(saida.stdout.decode("utf-8")) == [esperado for _, esperado in NOMES_PESSOAS]


NOMES_ANALISES = [
    ("PESOS FINAIS DOS CRITÉRIOS E DIMENSÕES - PLI[[", "Pesos finais dos critérios e dimensões - PLI"),
    ("RANKING FINAL DOS PESOS - WORKSHOP PLI-2050", "Ranking final dos pesos - workshop PLI-2050"),
    ("  ranking   coletivo pli-sp v2 (moda) - ", "Ranking coletivo PLI-SP v2 (moda)"),
    ("ÁGUA E SANEAMENTO (FASE 2)", "Água e saneamento (fase 2)"),
    ("Workshop PLI-SP 2050 - primeira etapa", "Workshop PLI-SP 2050 - primeira etapa"),
]


def test_nomes_de_analises_sao_formatados_na_api_e_na_interface_com_a_mesma_regra():
    import json
    import subprocess
    from pathlib import Path
    from api.schemas.comparacao_colaborativa import AnaliseColaborativaCreateSchema, PesosGlobaisCreateSchema
    from api.services.nome_registro import formatar_nome_registro

    assert [formatar_nome_registro(bruto) for bruto, _ in NOMES_ANALISES] == [esperado for _, esperado in NOMES_ANALISES]
    assert AnaliseColaborativaCreateSchema(nome="RANKING COLETIVO DOS CRITÉRIOS").nome == "Ranking coletivo dos critérios"
    assert PesosGlobaisCreateSchema(nome="pesos globais ahp", analises_locais={}, parcial=False).nome == "Pesos globais AHP"
    with pytest.raises(ValueError):
        AnaliseColaborativaCreateSchema(nome=" [[ - ")
    script = (Path(__file__).resolve().parents[1] / "assets" / "js" / "nome-registro.js").read_text(encoding="utf-8")
    codigo = ("const vm=require('vm');const ctx={window:{},document:{addEventListener(){}}};vm.runInNewContext(" + json.dumps(script) +
              ",ctx);process.stdout.write(JSON.stringify(" + json.dumps([b for b, _ in NOMES_ANALISES]) + ".map(ctx.window.SicardNomeRegistro.formatar)))")
    saida = subprocess.run(["node", "-e", codigo], capture_output=True, check=True)
    assert json.loads(saida.stdout.decode("utf-8")) == [esperado for _, esperado in NOMES_ANALISES]


def test_codigo_da_analise_identifica_parcial_e_final(monkeypatch):
    import re
    assert re.fullmatch(r"ANL-PAR-[0-9A-F]{12}", service._codigo_analise(True))
    assert re.fullmatch(r"ANL-FNL-[0-9A-F]{12}", service._codigo_analise(False))
    assert _ranking_parcial_de_duas_respostas(monkeypatch)["codigo"].startswith("ANL-PAR-")


def test_analises_informam_nome_e_tipo_de_quem_calculou(monkeypatch):
    from api.repositories import sigma_usuario_repository
    linha = {"id": CONFIG_ID, "ambiente_id": AMBIENTE_ID, "codigo": "ANL-FNL-ABC", "nome": "Pesos", "metodo_agregacao": "aij_media_geometrica",
             "rc_maximo": .1, "excluir_inconsistentes": True, "matriz_consolidada": [[1]], "pesos_consolidados": [1],
             "lambda_max": 1, "indice_consistencia": 0, "indice_aleatorio": 0, "razao_consistencia": 0, "consistente": True,
             "status": "calculada", "resposta_ids": [], "criado_por": HIERARQUIZACAO_ID}
    monkeypatch.setattr(service.analise_repo, "list_by_ambiente", lambda _: [linha, {**linha, "id": AMBIENTE_ID, "criado_por": None}])
    monkeypatch.setattr(sigma_usuario_repository, "autores_por_ids", lambda ids: {
        HIERARQUIZACAO_ID: {"nome": "Ana Gestora", "tipo_usuario": "GESTOR"}})
    analises = service.listar_analises(AMBIENTE_ID)
    assert (analises[0].criado_por_nome, analises[0].criado_por_tipo) == ("Ana Gestora", "Gestor")
    assert (analises[1].criado_por_nome, analises[1].criado_por_tipo) == (None, None)

    def indisponivel(_ids):
        raise OSError("SIGMA fora do ar")
    monkeypatch.setattr(sigma_usuario_repository, "autores_por_ids", indisponivel)
    assert service.listar_analises(AMBIENTE_ID)[0].criado_por_nome is None
