"""Data access for collaborative AHP pairwise comparisons."""
from __future__ import annotations

from contextlib import contextmanager
from collections.abc import Generator
from typing import Any
from datetime import datetime

from psycopg import sql
from psycopg.types.json import Jsonb

from api.db.connection import ConnectionDict, get_connection, commit_unless_atomic
from api.exceptions import DatabaseUnavailableError, DemandaValidationError


_LIMITE_VAGAS_PUBLICAS = 60
_PRESENCA_FILA = "45 seconds"
_VAGA_INATIVIDADE = "5 minutes"


@contextmanager
def emissao_relatorio(analise_id: str, parcial: bool, formato: str = "pdf") -> Generator[str, None, None]:
    with get_connection() as conn:
        reserva = conn.execute(
            """SELECT nextval(CASE WHEN %s THEN 'ahp.relatorio_parcial_numero_seq'::regclass
                                   ELSE 'ahp.relatorio_final_numero_seq'::regclass END) AS numero""",
            (parcial,),
        ).fetchone()
        if not reserva:
            raise DatabaseUnavailableError("Não foi possível reservar o número do relatório AHP.")
        codigo = f'{"RP" if parcial else "RF"}-{reserva["numero"]:06d}'
        registro = conn.execute(
            """INSERT INTO ahp.comparacao_colaborativa_relatorio
                   (codigo, parcial, formato, analise_id, analise_codigo)
               SELECT %s, %s, %s, id, codigo FROM ahp.comparacao_colaborativa_analise
                WHERE id = %s RETURNING codigo""",
            (codigo, parcial, formato, analise_id),
        ).fetchone()
        if not registro:
            raise DemandaValidationError("Análise não encontrada para emitir o relatório.", field="analise_id")
        yield codigo


def _bloquear_distribuicao_de_vagas(conn: ConnectionDict) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ("ahp.fila_publica",))


def _renovar_vaga(conn: ConnectionDict, inscricao_id: str) -> bool:
    return conn.execute(
        """UPDATE ahp.comparacao_colaborativa_fila
              SET expira_em = clock_timestamp() + %s::interval
            WHERE inscricao_id = %s AND admitida AND expira_em > clock_timestamp()""",
        (_VAGA_INATIVIDADE, inscricao_id),
    ).rowcount == 1


def renovar_vaga_publica(inscricao_id: str) -> bool:
    with get_connection() as conn:
        return _renovar_vaga(conn, inscricao_id)


def solicitar_vaga_publica(inscricao_id: str) -> dict[str, Any]:
    with get_connection() as conn:
        if _renovar_vaga(conn, inscricao_id):
            return {"situacao": "admitida"}
        _bloquear_distribuicao_de_vagas(conn)
        enviada = conn.execute(
            """SELECT 1 FROM ahp.comparacao_colaborativa_resposta
                WHERE inscricao_id = %s AND status = 'enviada'""",
            (inscricao_id,),
        ).fetchone()
        if enviada:
            return {"situacao": "enviada"}
        conn.execute(
            """DELETE FROM ahp.comparacao_colaborativa_fila f
                 USING ahp.comparacao_colaborativa_inscricao i, ahp.comparacao_colaborativa_ambiente a
                 WHERE f.inscricao_id = i.id AND i.ambiente_id = a.id
                   AND (f.expira_em <= clock_timestamp() OR a.status <> 'ativa' OR a.valido_ate <= clock_timestamp())"""
        )
        conn.execute(
            """INSERT INTO ahp.comparacao_colaborativa_fila AS f (inscricao_id, expira_em)
               VALUES (%s, clock_timestamp() + %s::interval)
               ON CONFLICT (inscricao_id) DO UPDATE SET expira_em = EXCLUDED.expira_em
               WHERE NOT f.admitida""",
            (inscricao_id, _PRESENCA_FILA),
        )
        conn.execute(
            """WITH vagas AS (
                   SELECT GREATEST(0, %s - count(*)) AS livres
                     FROM ahp.comparacao_colaborativa_fila WHERE admitida
               ), proximas AS (
                   SELECT inscricao_id FROM ahp.comparacao_colaborativa_fila
                    WHERE NOT admitida ORDER BY ordem LIMIT (SELECT livres FROM vagas)
               )
               UPDATE ahp.comparacao_colaborativa_fila f
                  SET admitida = true, expira_em = clock_timestamp() + %s::interval
                 FROM proximas p WHERE f.inscricao_id = p.inscricao_id""",
            (_LIMITE_VAGAS_PUBLICAS, _PRESENCA_FILA),
        )
        if _renovar_vaga(conn, inscricao_id):
            return {"situacao": "admitida"}
        posicao = conn.execute(
            """SELECT 1 + count(*) AS posicao FROM ahp.comparacao_colaborativa_fila
                WHERE NOT admitida AND ordem < (
                    SELECT ordem FROM ahp.comparacao_colaborativa_fila WHERE inscricao_id = %s
                )""",
            (inscricao_id,),
        ).fetchone()["posicao"]
        return {"situacao": "aguardando", "posicao": posicao}


_CAMPOS_MATRIZ = """
    m.nome AS matriz_nome,
    CASE WHEN jsonb_typeof(m.conteudo) = 'object'
         THEN m.conteudo - ARRAY['linhas', 'rows', 'criterios', 'dados', 'arquivo', 'aba']
    END AS matriz_contexto
"""

_INSTITUICOES_CONVIDADOS = """
    CASE WHEN a.modo_participacao = 'convite' THEN (
        SELECT jsonb_object_agg(lower(btrim(r.email)), btrim(r.instituicao))
          FROM ahp.comparacao_colaborativa_resposta r
         WHERE r.ambiente_id = a.id AND nullif(btrim(r.instituicao), '') IS NOT NULL
    ) END AS instituicoes_convidados
"""

_JOIN_ANALISE_EXIBIDA = """
    LEFT JOIN LATERAL (
        SELECT an.id, an.codigo, an.nome, an.status, an.metodo_agregacao,
               an.matriz_consolidada, an.pesos_consolidados,
               CASE WHEN an.matriz_consolidada <> '[]'::jsonb THEN an.lambda_max END AS lambda_max,
               CASE WHEN an.matriz_consolidada <> '[]'::jsonb THEN an.indice_consistencia END AS indice_consistencia,
               CASE WHEN an.matriz_consolidada <> '[]'::jsonb THEN an.indice_aleatorio END AS indice_aleatorio,
               CASE WHEN an.matriz_consolidada <> '[]'::jsonb THEN an.razao_consistencia END AS razao_consistencia,
               recorte.criterios,
               recorte.criterios IS DISTINCT FROM a.criterios AS recorte_parcial
          FROM ahp.comparacao_colaborativa_analise an
          CROSS JOIN LATERAL (
              SELECT COALESCE(NULLIF(an.estatisticas_analise->'criterios_atribuidos', 'null'::jsonb),
                              a.criterios, '[]'::jsonb) AS criterios
          ) recorte
         WHERE an.ambiente_id = a.id AND an.status IN ('calculada', 'homologada')
         ORDER BY (an.id IS NOT DISTINCT FROM a.analise_homologada_id) DESC,
                  (an.status = 'homologada') DESC,
                  (recorte.criterios IS NOT DISTINCT FROM a.criterios) DESC,
                  an.criado_em DESC, an.id DESC
         LIMIT 1
    ) analise_exibida ON true
"""


def garantir_token_acesso(ambiente_id: str, versao: datetime, candidato: str) -> str:
    raise DemandaValidationError(
        "Códigos compartilhados foram desativados. Envie convites individuais por destinatário.",
        field="token_acesso",
    )


def _touch_ambiente_query() -> sql.SQL:
    return sql.SQL(
        "UPDATE ahp.comparacao_colaborativa_ambiente "
        "SET atualizado_em = now() WHERE id = %s"
    )


def insert_ambiente(data: dict[str, Any]) -> dict[str, Any]:
    columns = list(data)
    query = sql.SQL(
        "INSERT INTO ahp.comparacao_colaborativa_ambiente ({cols}) "
        "VALUES ({vals}) RETURNING *"
    ).format(
        cols=sql.SQL(", ").join(sql.Identifier(c) for c in columns),
        vals=sql.SQL(", ").join(sql.Placeholder(c) for c in columns),
    )
    params = {
        key: Jsonb(value) if key in {"convites", "criterios"} else value
        for key, value in data.items()
    }
    with get_connection() as conn:
        row = conn.execute(query, params).fetchone()
        commit_unless_atomic(conn)
    return dict(row) if row else {}


def _get_ambiente(query: str, params: tuple[Any, ...]) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(query, params).fetchone()
    return dict(row) if row else None


def get_ambiente_by_token(token: str) -> dict[str, Any] | None:
    return _get_ambiente(
        f"""
        SELECT a.*, {_CAMPOS_MATRIZ}
          FROM ahp.comparacao_colaborativa_ambiente a
          LEFT JOIN ahp.matriz_criterios_premissas m ON m.id = a.matriz_id
         WHERE a.token = %s
        """,
        (token,),
    )


def get_ambiente_by_hierarquizacao(hierarquizacao_id: Any) -> dict[str, Any] | None:
    return _get_ambiente(
        f"""
        SELECT a.*, {_CAMPOS_MATRIZ},
               (SELECT COUNT(*)::int
                  FROM ahp.comparacao_colaborativa_resposta r
                 WHERE r.ambiente_id = a.id AND r.status = 'enviada') AS total_respostas
          FROM ahp.comparacao_colaborativa_ambiente a
          LEFT JOIN ahp.matriz_criterios_premissas m ON m.id = a.matriz_id
         WHERE a.matriz_id = (SELECT matriz_id FROM hierarquizacao_demandas.hierarquizacao_portfolio WHERE id=%s)
         ORDER BY a.criado_em DESC
         LIMIT 1
        """,
        (hierarquizacao_id,),
    )


def get_ambiente_by_id(ambiente_id: str, *, bloquear: bool = False) -> dict[str, Any] | None:
    bloqueio = "FOR SHARE OF a" if bloquear else ""
    return _get_ambiente(
        f"""
        SELECT a.*, {_CAMPOS_MATRIZ}, {_INSTITUICOES_CONVIDADOS}, to_jsonb(analise_exibida) AS analise_exibida,
               CASE WHEN a.modo_participacao = 'publico' THEN
                 (SELECT COUNT(*) FROM ahp.comparacao_colaborativa_inscricao i WHERE i.ambiente_id = a.id)
               END AS total_inscritos,
               (SELECT COUNT(*)::int
                  FROM ahp.comparacao_colaborativa_resposta r
                 WHERE r.ambiente_id = a.id AND r.status = 'enviada') AS total_respostas
          FROM ahp.comparacao_colaborativa_ambiente a
          LEFT JOIN ahp.matriz_criterios_premissas m ON m.id = a.matriz_id
          {_JOIN_ANALISE_EXIBIDA}
         WHERE a.id = %s
         {bloqueio}
        """,
        (ambiente_id,),
    )


def get_active_ambiente_by_config(config_tipo: str, config_id: Any) -> dict[str, Any] | None:
    return _get_ambiente(
        f"""
        SELECT a.*, {_CAMPOS_MATRIZ},
               (SELECT COUNT(*)::int
                  FROM ahp.comparacao_colaborativa_resposta r
                 WHERE r.ambiente_id = a.id AND r.status = 'enviada') AS total_respostas
          FROM ahp.comparacao_colaborativa_ambiente a
          LEFT JOIN ahp.matriz_criterios_premissas m ON m.id = a.matriz_id
         WHERE a.config_tipo = %s AND a.config_id = %s AND a.status = 'ativa'
         ORDER BY a.criado_em DESC
         LIMIT 1
        """,
        (config_tipo, config_id),
    )


def list_ambientes() -> list[dict[str, Any]]:
    query = f"""
        SELECT a.*, {_CAMPOS_MATRIZ}, {_INSTITUICOES_CONVIDADOS}, to_jsonb(analise_exibida) AS analise_exibida,
               COALESCE(a.config_nome, h.nome) AS hierarquizacao_nome,
               CASE WHEN a.modo_participacao = 'publico' THEN
                 (SELECT COUNT(*) FROM ahp.comparacao_colaborativa_inscricao i WHERE i.ambiente_id = a.id)
               END AS total_inscritos,
               (SELECT COUNT(*)::int
                  FROM ahp.comparacao_colaborativa_resposta r
                 WHERE r.ambiente_id = a.id AND r.status = 'enviada') AS total_respostas,
               (SELECT COUNT(*)::int FROM ahp.comparacao_colaborativa_resposta r WHERE r.ambiente_id=a.id AND r.status='em_preenchimento') AS respostas_em_preenchimento,
               (SELECT COUNT(*)::int FROM ahp.comparacao_colaborativa_resposta r WHERE r.ambiente_id=a.id AND r.status='enviada' AND r.consistente) AS respostas_consistentes,
               (SELECT COUNT(*)::int FROM ahp.comparacao_colaborativa_analise an WHERE an.ambiente_id=a.id) AS total_analises
          FROM ahp.comparacao_colaborativa_ambiente a
          LEFT JOIN ahp.matriz_criterios_premissas m ON m.id = a.matriz_id
          LEFT JOIN hierarquizacao_demandas.hierarquizacao_portfolio h
            ON h.id = a.hierarquizacao_id
          {_JOIN_ANALISE_EXIBIDA}
         ORDER BY a.criado_em DESC
    """
    with get_connection() as conn:
        rows = conn.execute(query).fetchall()
    return [dict(row) for row in rows]


def update_ambiente(
    ambiente_id: str, data: dict[str, Any], *, atualizado_em_esperado: datetime | None = None,
) -> dict[str, Any] | None:
    if not data:
        return get_ambiente_by_id(ambiente_id)
    assignments = sql.SQL(", ").join(
        sql.SQL("{} = {}").format(sql.Identifier(key), sql.Placeholder(key))
        for key in data
    )
    filtro_versao = (
        sql.SQL(" AND atualizado_em = %(atualizado_em_esperado)s") if atualizado_em_esperado is not None else sql.SQL("")
    )
    query = sql.SQL(
        "UPDATE ahp.comparacao_colaborativa_ambiente "
        "SET {sets}, atualizado_em = now() WHERE id = %(ambiente_id)s{filtro_versao} RETURNING *"
    ).format(sets=assignments, filtro_versao=filtro_versao)
    params = {
        key: Jsonb(value) if key in {"convites", "criterios"} else value
        for key, value in data.items()
    }
    params["ambiente_id"] = ambiente_id
    if atualizado_em_esperado is not None:
        params["atualizado_em_esperado"] = atualizado_em_esperado
    with get_connection() as conn:
        row = conn.execute(query, params).fetchone()
        conn.commit()
    return dict(row) if row else None


def delete_ambiente(ambiente_id: str) -> bool:
    with get_connection() as conn:
        row = conn.execute(
            "DELETE FROM ahp.comparacao_colaborativa_ambiente WHERE id = %s RETURNING id",
            (ambiente_id,),
        ).fetchone()
        conn.commit()
    return row is not None


def list_ambientes_by_hierarquizacao(hierarquizacao_id: Any) -> list[dict[str, Any]]:
    query = f"""
        SELECT a.*, {_CAMPOS_MATRIZ},
               (SELECT COUNT(*)::int
                  FROM ahp.comparacao_colaborativa_resposta r
                 WHERE r.ambiente_id = a.id AND r.status = 'enviada') AS total_respostas
          FROM ahp.comparacao_colaborativa_ambiente a
          LEFT JOIN ahp.matriz_criterios_premissas m ON m.id = a.matriz_id
         WHERE a.matriz_id IN (
             SELECT matriz_id FROM hierarquizacao_demandas.hierarquizacao_portfolio WHERE id=%s
             UNION
             SELECT (dados_hierarquizacao #>> '{{reuso_matriz,origem_id}}')::uuid
             FROM hierarquizacao_demandas.hierarquizacao_portfolio
             WHERE id=%s AND dados_hierarquizacao #>> '{{reuso_matriz,confirmado}}' = 'true'
         )
         ORDER BY a.criado_em DESC
    """
    with get_connection() as conn:
        rows = conn.execute(query, (hierarquizacao_id, hierarquizacao_id)).fetchall()
    return [dict(row) for row in rows]


def list_fontes_pesos_dimensoes(matriz_id: Any) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT a.nome, an.id AS analise_id, an.codigo
              FROM ahp.comparacao_colaborativa_ambiente a
              JOIN ahp.comparacao_colaborativa_analise an
                ON an.id = a.analise_homologada_id AND an.ambiente_id = a.id
             WHERE a.matriz_id = %s AND a.modo_comparacao = 'dimensoes'
               AND an.status = 'homologada' AND an.consistente
             ORDER BY an.homologado_em DESC, an.id
        """, (matriz_id,)).fetchall()
    return [dict(row) for row in rows]


def encerrar_ambientes_anteriores(hierarquizacao_id: Any) -> None:
    query = """
        UPDATE ahp.comparacao_colaborativa_ambiente
           SET status = 'encerrada', atualizado_em = now()
         WHERE hierarquizacao_id = %s AND status = 'ativa'
    """
    with get_connection() as conn:
        conn.execute(query, (hierarquizacao_id,))
        conn.commit()


def encerrar_ambientes_anteriores_config(config_tipo: str, config_id: Any) -> None:
    with get_connection() as conn:
        conn.execute(
            """UPDATE ahp.comparacao_colaborativa_ambiente
                  SET status = 'encerrada', atualizado_em = now()
                WHERE config_tipo = %s AND config_id = %s AND status = 'ativa'""",
            (config_tipo, config_id),
        )
        conn.commit()


def insert_inscricao(ambiente_id: str, nome: str, email: str, instituicao: str, segredo_hash: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            """INSERT INTO ahp.comparacao_colaborativa_inscricao
                   (ambiente_id, nome_completo, email, instituicao, segredo_hash)
               SELECT id, %s, %s, %s, %s
                 FROM ahp.comparacao_colaborativa_ambiente
                WHERE id = %s AND modo_participacao = 'publico'
                  AND status = 'ativa' AND valido_ate > clock_timestamp()
               ON CONFLICT DO NOTHING
               RETURNING id, nome_completo, email, instituicao""",
            (nome, email, instituicao, segredo_hash, ambiente_id),
        ).fetchone()
        conn.commit()
    return dict(row) if row else None


def get_inscricao(ambiente_id: str, segredo_hash: str) -> dict[str, Any] | None:
    return _get_ambiente(
        """SELECT id, nome_completo, email, instituicao
             FROM ahp.comparacao_colaborativa_inscricao
            WHERE ambiente_id = %s AND segredo_hash = %s""",
        (ambiente_id, segredo_hash),
    )


def list_inscricoes(ambiente_id: str) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT id, nome_completo AS nome, email, instituicao, criado_em
                 FROM ahp.comparacao_colaborativa_inscricao
                WHERE ambiente_id = %s ORDER BY criado_em, id""",
            (ambiente_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def delete_inscricao_publica(ambiente_id: str, inscricao_id: str) -> bool:
    with get_connection() as conn:
        inscricao = conn.execute(
            """DELETE FROM ahp.comparacao_colaborativa_inscricao i
               USING ahp.comparacao_colaborativa_ambiente a
               WHERE i.id = %s AND i.ambiente_id = %s AND a.id = i.ambiente_id
                 AND a.modo_participacao = 'publico'
               RETURNING i.email""",
            (inscricao_id, ambiente_id),
        ).fetchone()
        if not inscricao:
            return False
        # Invalida reservas de e-mail feitas com a versão anterior do julgamento.
        conn.execute(_touch_ambiente_query(), (ambiente_id,))
        conn.execute(
            """DELETE FROM ahp.comparacao_colaborativa_email
               WHERE ambiente_id = %s AND lower(destinatario) = %s""",
            (ambiente_id, inscricao["email"]),
        )
        return True


def insert_resposta(data: dict[str, Any]) -> dict[str, Any]:
    columns = list(data)
    query = sql.SQL(
        "INSERT INTO ahp.comparacao_colaborativa_resposta ({cols}) "
        "SELECT {vals} FROM ahp.comparacao_colaborativa_ambiente a "
        "WHERE a.id = %(ambiente_id)s AND a.status = 'ativa' AND a.valido_ate > clock_timestamp() "
        "ON CONFLICT (ambiente_id, email) DO NOTHING RETURNING *"
    ).format(
        cols=sql.SQL(", ").join(sql.Identifier(c) for c in columns),
        vals=sql.SQL(", ").join(sql.Placeholder(c) for c in columns),
    )
    params = {
        key: Jsonb(value) if key in {"matriz_comparacao", "estatisticas"} else value
        for key, value in data.items()
    }
    with get_connection() as conn:
        row = conn.execute(query, params).fetchone()
        if row:
            conn.execute(_touch_ambiente_query(), (data["ambiente_id"],))
        conn.commit()
    return dict(row) if row else {}


def get_resposta_by_ambiente_email(ambiente_id: str, email: str) -> dict[str, Any] | None:
    return _get_ambiente(
        """SELECT * FROM ahp.comparacao_colaborativa_resposta
             WHERE ambiente_id = %s AND lower(email) = lower(%s) LIMIT 1""",
        (ambiente_id, email),
    )


def update_resposta_progresso(
    resposta_id: str, data: dict[str, Any], *, versao: datetime | None = None, liberar_vaga: bool = False,
) -> dict[str, Any] | None:
    assignments = sql.SQL(", ").join(
        sql.SQL("{} = {}").format(sql.Identifier(key), sql.Placeholder(key)) for key in data
    )
    query = sql.SQL(
        "UPDATE ahp.comparacao_colaborativa_resposta r SET {sets}, atualizado_em = now() "
        "WHERE r.id = %(resposta_id)s AND r.status = 'em_preenchimento'{versao} "
        "AND EXISTS (SELECT 1 FROM ahp.comparacao_colaborativa_ambiente a "
        "WHERE a.id = r.ambiente_id AND a.status = 'ativa' AND a.valido_ate > clock_timestamp()) RETURNING r.*"
    ).format(sets=assignments, versao=sql.SQL(
        " AND atualizado_em = %(versao)s" if versao is not None else ""
    ))
    params = {
        key: Jsonb(value) if key in {"matriz_comparacao", "estatisticas"} else value
        for key, value in data.items()
    }
    params["resposta_id"] = resposta_id
    if versao is not None:
        params["versao"] = versao
    with get_connection() as conn:
        if liberar_vaga:
            _bloquear_distribuicao_de_vagas(conn)
        row = conn.execute(query, params).fetchone()
        if liberar_vaga and row:
            conn.execute(
                "DELETE FROM ahp.comparacao_colaborativa_fila WHERE inscricao_id = %s",
                (row["inscricao_id"],),
            )
        conn.commit()
    return dict(row) if row else None


def list_respostas(ambiente_id: str) -> list[dict[str, Any]]:
    query = """
        SELECT *
          FROM ahp.comparacao_colaborativa_resposta
         WHERE ambiente_id = %s
         ORDER BY enviado_em DESC
    """
    with get_connection() as conn:
        rows = conn.execute(query, (ambiente_id,)).fetchall()
        exogenos = conn.execute(
            """SELECT resposta FROM ahp.comparacao_colaborativa_exogeno
                WHERE ambiente_id = %s ORDER BY sequencia""", (ambiente_id,),
        ).fetchall()
    return [dict(row) for row in rows] + [row["resposta"] for row in exogenos]


def incluir_exogenos(ambiente_id: str, origem_id: str, respostas: list[dict[str, Any]],
                     usuario_id: str, inicio: int) -> int:
    """O chamador mantém o julgamento bloqueado na mesma conexão atômica."""
    with get_connection() as conn:
        for sequencia, resposta in enumerate(respostas, inicio + 1):
            resposta["estatisticas"]["exogeno"]["codigo"] = f"JE{sequencia}"
            conn.execute(
                """INSERT INTO ahp.comparacao_colaborativa_exogeno
                       (ambiente_id, resposta_id, origem_id, sequencia, resposta, incluido_por)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                (ambiente_id, resposta["id"], origem_id, sequencia, Jsonb(resposta), usuario_id),
            )
        conn.execute(_touch_ambiente_query(), (ambiente_id,))
        commit_unless_atomic(conn)
    return len(respostas)


def list_respostas_central() -> list[dict[str, Any]]:
    query = """
        SELECT r.*, a.hierarquizacao_id, a.matriz_id,
               (SELECT nome FROM ahp.matriz_criterios_premissas WHERE id=a.matriz_id) AS matriz_nome,
               COALESCE(a.config_codigo, a.hierarquizacao_codigo) AS hierarquizacao_codigo,
               a.criterios, a.token, COALESCE(a.config_nome, h.nome) AS hierarquizacao_nome,
               a.config_tipo, a.config_id, a.config_codigo, a.config_nome
          FROM ahp.comparacao_colaborativa_resposta r
          JOIN ahp.comparacao_colaborativa_ambiente a ON a.id = r.ambiente_id
          LEFT JOIN hierarquizacao_demandas.hierarquizacao_portfolio h
            ON h.id = a.hierarquizacao_id
         ORDER BY r.enviado_em DESC
    """
    with get_connection() as conn:
        rows = conn.execute(query).fetchall()
    return [dict(row) for row in rows]


def update_resposta(resposta_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
    if not data:
        query = "SELECT * FROM ahp.comparacao_colaborativa_resposta WHERE id = %s"
        with get_connection() as conn:
            row = conn.execute(query, (resposta_id,)).fetchone()
        return dict(row) if row else None
    assignments = sql.SQL(", ").join(
        sql.SQL("{} = {}").format(sql.Identifier(key), sql.Placeholder(key)) for key in data
    )
    query = sql.SQL(
        "UPDATE ahp.comparacao_colaborativa_resposta SET {sets} "
        "WHERE id = %(resposta_id)s AND inscricao_id IS NULL RETURNING *"
    ).format(sets=assignments)
    params = {**data, "resposta_id": resposta_id}
    with get_connection() as conn:
        row = conn.execute(query, params).fetchone()
        if row:
            conn.execute(_touch_ambiente_query(), (row["ambiente_id"],))
        conn.commit()
    return dict(row) if row else None


def delete_resposta(resposta_id: str) -> bool:
    with get_connection() as conn:
        row = conn.execute(
            "DELETE FROM ahp.comparacao_colaborativa_resposta WHERE id = %s RETURNING ambiente_id",
            (resposta_id,),
        ).fetchone()
        if row:
            conn.execute(_touch_ambiente_query(), (row["ambiente_id"],))
        conn.commit()
    return row is not None


def resposta_existe(ambiente_id: str, email: str) -> bool:
    query = """
        SELECT 1
          FROM ahp.comparacao_colaborativa_resposta
         WHERE ambiente_id = %s AND lower(email) = lower(%s)
         LIMIT 1
    """
    with get_connection() as conn:
        row = conn.execute(query, (ambiente_id, email)).fetchone()
    return row is not None


def atualizar_consolidacao(
    ambiente_id: str,
    data: dict[str, Any],
    hierarquizacao_data: dict[str, Any] | None = None,
    *, homologacao: tuple[str, str | None] | None = None,
) -> dict[str, Any] | None:
    """Persist the round and hierarchy result in one transaction."""
    assignments = sql.SQL(", ").join(
        sql.SQL("{} = {}").format(sql.Identifier(key), sql.Placeholder(key))
        for key in data
    )
    query = sql.SQL(
        "UPDATE ahp.comparacao_colaborativa_ambiente "
        "SET {sets}, atualizado_em = now() "
        "WHERE id = %(ambiente_id)s RETURNING *"
    ).format(sets=assignments)
    params = {
        key: Jsonb(value) if key in {"matriz_consolidada", "pesos_consolidados"} else value
        for key, value in data.items()
    }
    params["ambiente_id"] = ambiente_id

    with get_connection() as conn:
        if homologacao:
            analise_id, usuario_id = homologacao
            conn.execute("SELECT id FROM ahp.comparacao_colaborativa_ambiente WHERE id=%s FOR UPDATE", (ambiente_id,))
            conn.execute("UPDATE ahp.comparacao_colaborativa_analise SET status='arquivada', atualizado_em=now() WHERE ambiente_id=%s AND status='homologada' AND id<>%s", (ambiente_id, analise_id))
            approved = conn.execute("UPDATE ahp.comparacao_colaborativa_analise SET status='homologada', homologado_por=%s, homologado_em=now(), atualizado_em=now() WHERE id=%s AND ambiente_id=%s AND consistente RETURNING id", (usuario_id, analise_id, ambiente_id)).fetchone()
            if not approved:
                raise ValueError("Análise consistente não encontrada neste julgamento.")
            if not conn.execute("SELECT 1 FROM ahp.comparacao_colaborativa_analise_peso WHERE analise_id=%s LIMIT 1", (analise_id,)).fetchone():
                raise ValueError("A análise não possui pesos por critério gravados; não pode ser homologada.")
            conn.execute("UPDATE ahp.comparacao_colaborativa_ambiente SET analise_homologada_id=%s WHERE id=%s", (analise_id, ambiente_id))
        row = conn.execute(query, params).fetchone()
        if row and hierarquizacao_data:
            linked = conn.execute(
                """
                UPDATE hierarquizacao_demandas.hierarquizacao_portfolio
                   SET dados_hierarquizacao =
                           COALESCE(dados_hierarquizacao, '{}'::jsonb)
                           || %(dados_hierarquizacao)s,
                       atualizado_em = now()
                 WHERE id = %(hierarquizacao_id)s
                 RETURNING id
                """,
                {
                    "dados_hierarquizacao": Jsonb(hierarquizacao_data),
                    "hierarquizacao_id": row["hierarquizacao_id"],
                },
            ).fetchone()
            if not linked:
                raise RuntimeError("Linked hierarchy was not found.")
        conn.commit()
    return dict(row) if row else None
