"""Formatação de nomes de registros (análises AHP) na grafia de frase do português.

Os nomes padrão do sistema seguem essa grafia ("Ranking coletivo dos critérios"): inicial maiúscula,
demais palavras em minúsculas e siglas em maiúsculas. Espaços repetidos, delimitadores sem par e
pontuação ou separadores finais são removidos. Texto digitado inteiramente em maiúsculas passa para a
grafia de frase, preservando siglas conhecidas e termos com algarismos (PLI-2050, V2). Em texto com
caixa mista, a grafia do usuário é mantida, exceto a inicial e as siglas conhecidas.
"""
from __future__ import annotations

import re

SIGLAS = frozenset({"ahp", "csv", "der", "dnit", "gis", "ibge", "mad", "pdf", "pli", "rc",
                    "sicard", "sigma", "slt", "sp", "ui"})
_PARES = {")": "(", "]": "[", "}": "{"}
_FINAL = " -–—_:;,.!?"


def _sem_delimitadores_orfaos(texto: str) -> str:
    abertos: list[int] = []
    remover: set[int] = set()
    for i, char in enumerate(texto):
        if char in "([{":
            abertos.append(i)
        elif char in _PARES:
            if abertos and texto[abertos[-1]] == _PARES[char]:
                abertos.pop()
            else:
                remover.add(i)
    remover.update(abertos)
    return "".join(char for i, char in enumerate(texto) if i not in remover)


def _parte(parte: str, caixa_alta: bool, com_algarismo: bool) -> str:
    if parte.lower() in SIGLAS:
        return parte.upper()
    return parte.lower() if caixa_alta and not com_algarismo else parte


def formatar_nome_registro(nome: str | None) -> str:
    texto = " ".join(_sem_delimitadores_orfaos(str(nome or "")).split()).strip(_FINAL)
    caixa_alta = any(c.isalpha() for c in texto) and not any(c.islower() for c in texto)
    palavras = []
    for palavra in texto.split(" "):
        com_algarismo = any(c.isdigit() for c in palavra)
        palavras.append("".join(_parte(p, caixa_alta, com_algarismo)
                                for p in re.split(r"([^\w]+)", palavra)))
    texto = " ".join(palavras)
    inicio = next((i for i, c in enumerate(texto) if c.isalpha()), None)
    return texto if inicio is None else texto[:inicio] + texto[inicio].upper() + texto[inicio + 1:]
