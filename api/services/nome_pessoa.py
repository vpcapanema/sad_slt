"""Formatação de nomes de pessoas: iniciais maiúsculas e partículas de ligação em minúsculas.

Segue a grafia usual de nomes próprios em português: cada nome começa com maiúscula, as
partículas portuguesas (da, das, de, do, dos, e) ficam em minúsculas quando não iniciam o nome,
numerais romanos ficam em maiúsculas e espaços repetidos são removidos. Acentos são preservados.
Partículas estrangeiras (Van, Del) seguem como palavras comuns, preservando a grafia usual desses sobrenomes.
"""
from __future__ import annotations

import re

PARTICULAS = frozenset({"da", "das", "de", "do", "dos", "e"})
_ROMANOS = re.compile(r"^(?=[ivxlc]+$)c{0,3}(xc|xl|l?x{0,3})(ix|iv|v?i{0,3})$")


def _maiuscula(trecho: str) -> str:
    return trecho[:1].upper() + trecho[1:]


def _palavra(palavra: str, inicial: bool) -> str:
    minuscula = palavra.lower()
    if not inicial and minuscula in PARTICULAS:
        return minuscula
    if len(minuscula) > 1 and _ROMANOS.match(minuscula):
        return minuscula.upper()
    partes = re.split(r"([-'’])", minuscula)
    return "".join(_maiuscula(parte) if parte not in "-'’" else parte for parte in partes)


def formatar_nome_pessoa(nome: str | None) -> str:
    palavras = " ".join(str(nome or "").split()).split(" ")
    return " ".join(_palavra(p, i == 0) for i, p in enumerate(palavras) if p)
