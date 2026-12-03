from __future__ import annotations

from typing import Any
from uuid import UUID
from psycopg import sql
from psycopg.types.json import Jsonb
from api.db.connection import get_connection

JSON_FIELDS = {"matriz_consolidada", "pesos_consolidados", "estatisticas_analise"}
PESO_COLUMNS = ("criterio_indice", "ranking", "codigo", "criterio", "dimensao", "peso_dimensao", "peso_local",
                "peso_global", "peso_global_minimo", "peso_global_maximo")
METODOS_PESOS_GLOBAIS = ("pesos_por_dimensao", "media_pesos_individuais")


def _gravar_pesos(conn, analise_id: str, pesos: list[dict[str, Any]]) -> None:
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO ahp.comparacao_colaborativa_analise_peso (analise_id," + ",".join(PESO_COLUMNS) + ") VALUES (%s," + ",".join(["%s"] * len(PESO_COLUMNS)) + ")"
            " ON CONFLICT (analise_id, criterio_indice) DO NOTHING",
            [(analise_id, *(p.get(c) for c in PESO_COLUMNS)) for p in pesos],
        )


def _anexar_pesos(conn, rows: list[dict[str, Any]], *, todas: bool = False) -> None:
    ids = [str(r["id"]) for r in rows if todas or r.get("metodo_agregacao") in METODOS_PESOS_GLOBAIS or r.get("status") == "homologada"]
    por_analise: dict[str, list[dict[str, Any]]] = {i: [] for i in ids}
    if ids:
        for w in conn.execute(
            "SELECT analise_id," + ",".join(PESO_COLUMNS) + " FROM ahp.comparacao_colaborativa_analise_peso WHERE analise_id = ANY(%s::uuid[]) ORDER BY analise_id, ranking",
            (ids,),
        ).fetchall():
            item = {c: (float(w[c]) if w[c] is not None and c.startswith("peso_") else w[c]) for c in PESO_COLUMNS}
            por_analise[str(w["analise_id"])].append(item)
    for r in rows:
        if str(r["id"]) in por_analise:
            r["pesos_criterios"] = por_analise[str(r["id"])]


def insert(data: dict[str, Any]) -> dict[str, Any]:
    cols = list(data)
    query = sql.SQL("INSERT INTO ahp.comparacao_colaborativa_analise ({}) VALUES ({}) RETURNING *").format(
        sql.SQL(",").join(map(sql.Identifier, cols)), sql.SQL(",").join(sql.Placeholder(c) for c in cols)
    )
    params = {k: Jsonb(v) if k in JSON_FIELDS else v for k, v in data.items()}
    with get_connection() as conn:
        row = conn.execute(query, params).fetchone(); conn.commit()
    return dict(row)


def insert_with_respostas(data: dict[str, Any], respostas: list[dict[str, Any]]) -> dict[str, Any]:
    """Cria o cenário, seu recorte de respostas e as linhas por critério na mesma transação."""
    data = dict(data)
    pesos = data.pop("pesos_criterios", None) or []
    cols = list(data)
    query = sql.SQL("INSERT INTO ahp.comparacao_colaborativa_analise ({}) VALUES ({}) RETURNING *").format(
        sql.SQL(",").join(map(sql.Identifier, cols)), sql.SQL(",").join(sql.Placeholder(c) for c in cols)
    )
    params = {k: Jsonb(v) if k in JSON_FIELDS else v for k, v in data.items()}
    with get_connection() as conn:
        row = dict(conn.execute(query, params).fetchone())
        with conn.cursor() as cursor:
            cursor.executemany(
                """INSERT INTO ahp.comparacao_colaborativa_analise_resposta
                   (analise_id,resposta_id,incluida,motivo_exclusao,considerada_por)
                   VALUES (%s,%s,%s,%s,%s)""",
                [(str(row["id"]), r["resposta_id"], r.get("incluida", True), r.get("motivo_exclusao"), r.get("considerada_por")) for r in respostas],
            )
        _gravar_pesos(conn, str(row["id"]), pesos)
        conn.commit()
    if pesos:
        row["pesos_criterios"] = [{c: (float(p[c]) if p.get(c) is not None and c.startswith("peso_") else p.get(c)) for c in PESO_COLUMNS}
                                  for p in sorted(pesos, key=lambda p: p["ranking"])]
    return row


def add_respostas(analise_id: str, respostas: list[dict[str, Any]]) -> None:
    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.executemany(
                """INSERT INTO ahp.comparacao_colaborativa_analise_resposta
                   (analise_id,resposta_id,incluida,motivo_exclusao,considerada_por)
                   VALUES (%s,%s,%s,%s,%s)""",
                [(analise_id, r["resposta_id"], r.get("incluida", True), r.get("motivo_exclusao"), r.get("considerada_por")) for r in respostas],
            )
        conn.commit()


def list_by_ambiente(ambiente_id: str) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT " + _colunas_listagem(conn) + """, count(ar.resposta_id) FILTER (WHERE ar.incluida) AS respostas_incluidas,
                      coalesce(array_agg(ar.resposta_id::text ORDER BY ar.resposta_id) FILTER (WHERE ar.incluida), '{}') AS resposta_ids
                 FROM ahp.comparacao_colaborativa_analise a
                 LEFT JOIN ahp.comparacao_colaborativa_analise_resposta ar ON ar.analise_id=a.id
                WHERE a.ambiente_id=%s GROUP BY a.id ORDER BY a.criado_em DESC""", (ambiente_id,)
        ).fetchall()
        itens = [dict(r) for r in rows]
        _anexar_pesos(conn, itens)
    return itens


_COLUNAS_LISTAGEM: str | None = None


def _colunas_listagem(conn) -> str:
    """Colunas da análise sem a fotografia das respostas, lida apenas pelo PDF e pelo CSV (get_by_id)."""
    global _COLUNAS_LISTAGEM
    if _COLUNAS_LISTAGEM is None:
        nomes = [r["column_name"] for r in conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema='ahp'"
            " AND table_name='comparacao_colaborativa_analise' ORDER BY ordinal_position").fetchall()]
        _COLUNAS_LISTAGEM = ",".join(
            "a.estatisticas_analise - 'respostas_snapshot' AS estatisticas_analise" if nome == "estatisticas_analise"
            else "a." + sql.Identifier(nome).as_string(conn) for nome in nomes)
    return _COLUNAS_LISTAGEM


def get_by_id(analise_id: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM ahp.comparacao_colaborativa_analise WHERE id=%s", (analise_id,)).fetchone()
        item = dict(row) if row else None
        if item:
            _anexar_pesos(conn, [item], todas=True)
    return item


def tem_pesos(analise_id: str) -> bool:
    with get_connection() as conn:
        return bool(conn.execute("SELECT 1 FROM ahp.comparacao_colaborativa_analise_peso WHERE analise_id=%s LIMIT 1", (analise_id,)).fetchone())


def garantir_pesos(analise_id: str, pesos: list[dict[str, Any]]) -> None:
    """Completa as linhas por critério de uma análise que ainda não as tem."""
    with get_connection() as conn:
        _gravar_pesos(conn, analise_id, pesos)
        conn.commit()


def pesos_homologados_do_ambiente(ambiente_id: str) -> list[dict[str, Any]]:
    """Pesos da análise homologada vigente do julgamento, por ranking."""
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT ambiente_id, analise_id, codigo_analise, homologado_em, homologado_por, base_pesos,
                      medida_tendencia_central, criterio_indice, ranking, codigo, criterio, dimensao,
                      peso_dimensao, peso_local, peso_global
                 FROM ahp.vw_pesos_homologados WHERE ambiente_id=%s ORDER BY ranking""", (ambiente_id,)
        ).fetchall()
    return [{k: (float(v) if k.startswith("peso_") and v is not None else v) for k, v in r.items()} for r in rows]


def list_resposta_ids(analise_id: str) -> list[str]:
    with get_connection() as conn:
        rows = conn.execute("SELECT resposta_id FROM ahp.comparacao_colaborativa_analise_resposta WHERE analise_id=%s AND incluida ORDER BY resposta_id", (analise_id,)).fetchall()
    return [str(r["resposta_id"]) for r in rows]


def homologar(analise_id: str, ambiente_id: str, usuario_id: str | None) -> dict[str, Any]:
    with get_connection() as conn:
        conn.execute("UPDATE ahp.comparacao_colaborativa_analise SET status='arquivada',atualizado_em=now() WHERE ambiente_id=%s AND status='homologada' AND id<>%s", (ambiente_id, analise_id))
        row = conn.execute("UPDATE ahp.comparacao_colaborativa_analise SET status='homologada',homologado_por=%s,homologado_em=now(),atualizado_em=now() WHERE id=%s RETURNING *", (usuario_id, analise_id)).fetchone()
        conn.execute("UPDATE ahp.comparacao_colaborativa_ambiente SET analise_homologada_id=%s,atualizado_em=now() WHERE id=%s", (analise_id, ambiente_id))
        conn.commit()
    return dict(row) if row else {}


def excluir_calculos(ambiente_id: str, ids: list[str]) -> dict[str, list[str]]:
    """Exclui análises (cálculos) do ambiente por lista de ids, sem tocar em respostas ou inscrições.

    Tudo ou nada: se algum id não pertencer ao ambiente ou estiver homologado, nada é excluído.
    Linhas por critério e vínculos de respostas saem por ON DELETE CASCADE.
    """
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT a.id, a.status, (a.id IS NOT DISTINCT FROM amb.analise_homologada_id) AS vigente
                 FROM ahp.comparacao_colaborativa_analise a
                 JOIN ahp.comparacao_colaborativa_ambiente amb ON amb.id = a.ambiente_id
                WHERE a.ambiente_id=%s AND a.id = ANY(%s::uuid[]) FOR UPDATE OF a""",
            (ambiente_id, ids),
        ).fetchall()
        encontrados = {str(r["id"]) for r in rows}
        ausentes = [i for i in ids if i not in encontrados]
        homologadas = [str(r["id"]) for r in rows if r["status"] == "homologada" or r["vigente"]]
        excluidos: list[str] = []
        if not ausentes and not homologadas:
            excluidos = [str(r["id"]) for r in conn.execute(
                "DELETE FROM ahp.comparacao_colaborativa_analise WHERE ambiente_id=%s AND id = ANY(%s::uuid[]) RETURNING id",
                (ambiente_id, ids),
            ).fetchall()]
        conn.commit()
    return {"excluidos": excluidos, "ausentes": ausentes, "homologadas": homologadas}


def _vetor(rows, quantidade: int | None) -> list[float]:
    """Pesos globais na ordem dos critérios; vazio se faltar linha ou a contagem divergir."""
    ordenados = sorted(rows, key=lambda r: r["criterio_indice"])
    if not ordenados or [r["criterio_indice"] for r in ordenados] != list(range(len(ordenados))):
        return []
    if quantidade is not None and len(ordenados) != quantidade:
        return []
    return [float(r["peso_global"]) for r in ordenados]


def pesos_vetor_do_ambiente(ambiente_id: str, quantidade: int | None = None) -> list[float]:
    """Vetor de peso_global da análise homologada vigente do julgamento (view ahp.vw_pesos_homologados)."""
    try:
        UUID(str(ambiente_id))
    except ValueError:
        return []
    with get_connection() as conn:
        rows = conn.execute("SELECT criterio_indice, peso_global FROM ahp.vw_pesos_homologados WHERE ambiente_id=%s", (str(ambiente_id),)).fetchall()
    return _vetor(rows, quantidade)


def pesos_vetor_da_analise(analise_id: str, quantidade: int | None = None) -> list[float]:
    """Vetor de peso_global de uma análise, a partir das linhas por critério."""
    try:
        UUID(str(analise_id))
    except ValueError:
        return []
    with get_connection() as conn:
        rows = conn.execute("SELECT criterio_indice, peso_global FROM ahp.comparacao_colaborativa_analise_peso WHERE analise_id=%s", (str(analise_id),)).fetchall()
    return _vetor(rows, quantidade)
