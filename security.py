"""
Utilitários de segurança — hash de senha usando só a biblioteca padrão do Python
(pbkdf2_hmac), sem dependências externas. Suficiente para uma aplicação pequena
como esta; nunca guarda senha em texto puro.
"""
import hashlib
import hmac
import os

_ITERACOES = 260_000
_ALGORITMO = "sha256"


def gerar_hash_senha(senha: str) -> str:
    sal = os.urandom(16)
    derivado = hashlib.pbkdf2_hmac(_ALGORITMO, senha.encode("utf-8"), sal, _ITERACOES)
    return f"{sal.hex()}${derivado.hex()}"


def verificar_senha(senha: str, hash_guardado: str) -> bool:
    try:
        sal_hex, derivado_hex = hash_guardado.split("$")
    except ValueError:
        return False
    sal = bytes.fromhex(sal_hex)
    esperado = bytes.fromhex(derivado_hex)
    calculado = hashlib.pbkdf2_hmac(_ALGORITMO, senha.encode("utf-8"), sal, _ITERACOES)
    return hmac.compare_digest(calculado, esperado)
