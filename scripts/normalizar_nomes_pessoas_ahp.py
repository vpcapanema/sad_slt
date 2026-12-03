"""Padroniza nomes de pessoas e de análises gravados no módulo AHP (SLT).

Sem argumentos, apenas lista as alterações. Com --aplicar, grava tudo em uma única transação,
alterando somente a grafia dos nomes, identificados pela chave primária de cada registro.
Datas de atualização, matrizes, pesos e versões de rascunho não são modificadas.

Uso: .venv\\Scripts\\python.exe scripts\\normalizar_nomes_pessoas_ahp.py [--aplicar]
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

import psycopg
from dotenv import dotenv_values
from psycopg.types.json import Jsonb

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from api.services.nome_pessoa import formatar_nome_pessoa  # noqa: E402
from api.services.nome_registro import formatar_nome_registro  # noqa: E402


def _ajustar(lista, chave):
    alterado = False
    for item in lista or []:
        if isinstance(item, dict) and isinstance(item.get(chave), str):
            novo = formatar_nome_pessoa(item[chave])
            if novo != item[chave]:
                item[chave], alterado = novo, True
    return alterado


def coletar(conn):
    alteracoes = []
    for tabela, chave, coluna in (("comparacao_colaborativa_resposta", "id", "nome_completo"),
                                  ("comparacao_colaborativa_inscricao", "id", "nome_completo")):
        for ident, nome in conn.execute(f"SELECT {chave}, {coluna} FROM ahp.{tabela}").fetchall():
            if nome and formatar_nome_pessoa(nome) != nome:
                alteracoes.append((f"UPDATE ahp.{tabela} SET {coluna}=%s WHERE {chave}=%s",
                                   (formatar_nome_pessoa(nome), ident), f"{tabela}: {nome!r}"))
    for ambiente, email, nome in conn.execute(
            "SELECT ambiente_id, email, nome FROM ahp.comparacao_colaborativa_divulgacao").fetchall():
        if formatar_nome_pessoa(nome) != nome:
            alteracoes.append(("UPDATE ahp.comparacao_colaborativa_divulgacao SET nome=%s WHERE ambiente_id=%s AND email=%s",
                               (formatar_nome_pessoa(nome), ambiente, email), f"divulgacao: {nome!r}"))
    for ident, convites in conn.execute("SELECT id, convites FROM ahp.comparacao_colaborativa_ambiente").fetchall():
        if _ajustar(convites, "nome"):
            alteracoes.append(("UPDATE ahp.comparacao_colaborativa_ambiente SET convites=%s WHERE id=%s",
                               (Jsonb(convites), ident), f"convites do julgamento {ident}"))
    for ident, destinatarios in conn.execute(
            "SELECT id, destinatarios FROM ahp.comparacao_colaborativa_divulgacao_lista").fetchall():
        if _ajustar(destinatarios, "nome"):
            alteracoes.append(("UPDATE ahp.comparacao_colaborativa_divulgacao_lista SET destinatarios=%s WHERE id=%s",
                               (Jsonb(destinatarios), ident), f"lista de divulgação {ident}"))
    for ambiente, resposta_id, resposta in conn.execute(
            "SELECT ambiente_id, resposta_id, resposta FROM ahp.comparacao_colaborativa_exogeno").fetchall():
        if _ajustar([resposta], "nome_completo"):
            alteracoes.append(("UPDATE ahp.comparacao_colaborativa_exogeno SET resposta=%s WHERE ambiente_id=%s AND resposta_id=%s",
                               (Jsonb(resposta), ambiente, resposta_id), f"exógeno {resposta_id}"))
    for ident, nome, estatisticas in conn.execute(
            "SELECT id, nome, estatisticas_analise FROM ahp.comparacao_colaborativa_analise").fetchall():
        if nome and formatar_nome_registro(nome) != nome:
            alteracoes.append(("UPDATE ahp.comparacao_colaborativa_analise SET nome=%s WHERE id=%s",
                               (formatar_nome_registro(nome), ident), f"nome da análise: {nome!r}"))
        if _ajustar((estatisticas or {}).get("respostas_snapshot"), "nome_completo"):
            alteracoes.append(("UPDATE ahp.comparacao_colaborativa_analise SET estatisticas_analise=%s WHERE id=%s",
                               (Jsonb(estatisticas), ident), f"fotografia da análise {ident}"))
    return alteracoes


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--aplicar", action="store_true", help="Grava as alterações; sem esta opção, apenas lista.")
    opcoes = parser.parse_args()
    url = dotenv_values(ROOT / ".env").get("SLT_DATABASE_URL")
    with psycopg.connect(url, connect_timeout=15) as conn:
        alteracoes = coletar(conn)
        for _, _, descricao in alteracoes:
            print(descricao)
        print(f"{len(alteracoes)} registros a padronizar.")
        if not opcoes.aplicar:
            conn.rollback()
            print("Simulação: nada foi gravado. Use --aplicar para gravar.")
            return
        sem_permissao = {tabela for sql, _, _ in alteracoes
                         for tabela in [sql.split()[1]]
                         if not conn.execute("SELECT has_table_privilege(%s, 'UPDATE')", (tabela,)).fetchone()[0]}
        aplicaveis = [a for a in alteracoes if a[0].split()[1] not in sem_permissao]
        for sql, parametros, _ in aplicaveis:
            if conn.execute(sql, parametros).rowcount != 1:
                raise SystemExit(f"Registro não encontrado ao aplicar: {parametros[-1]}. Nada foi gravado.")
        conn.commit()
        print(f"{len(aplicaveis)} registros gravados.")
        for tabela in sorted(sem_permissao):
            pendentes = sum(a[0].split()[1] == tabela for a in alteracoes)
            print(f"Pendente: {pendentes} registros em {tabela}; o usuário da aplicação não tem permissão de UPDATE.")


if __name__ == "__main__":
    main()
