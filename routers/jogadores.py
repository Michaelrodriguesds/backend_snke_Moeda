from fastapi import APIRouter, Header, HTTPException

from database import jogadores_col, transacoes_col
from models import (
    AlterarSenhaCriar,
    Jogador,
    JogadorCriar,
    JogadorPublico,
    JogadorSessao,
    LoginCriar,
    Transacao,
)
from security import gerar_hash_senha, verificar_senha

router = APIRouter(prefix="/jogadores", tags=["jogadores"])


async def obter_jogador_pelo_token(x_player_token: str | None) -> Jogador:
    if not x_player_token:
        raise HTTPException(status_code=401, detail="Token de jogador ausente.")
    doc = await jogadores_col.find_one({"token": x_player_token})
    if not doc:
        raise HTTPException(status_code=401, detail="Sessão de jogador inválida.")
    jogador = Jogador(**doc)
    if jogador.banido:
        raise HTTPException(status_code=403, detail="Sua conta foi suspensa pelo administrador.")
    return jogador


@router.post("", response_model=JogadorSessao)
async def criar_jogador(dados: JogadorCriar):
    """
    Cria um novo perfil completo (apelido, nome completo, e-mail, telefone, senha).
    O e-mail + senha servem só para você recuperar o acesso de outro aparelho —
    não pedimos nenhum dado financeiro. Saldo inicial é sempre ZERO.
    """
    existente = await jogadores_col.find_one({"email": dados.email.lower()})
    if existente:
        raise HTTPException(status_code=400, detail="Já existe um cadastro com esse e-mail.")

    jogador = Jogador(
        nome=dados.nome.strip(),
        nome_completo=dados.nome_completo.strip(),
        email=dados.email.lower(),
        telefone=dados.telefone.strip(),
        senha_hash=gerar_hash_senha(dados.senha),
        saldo_fichas=0.0,
    )
    await jogadores_col.insert_one(jogador.model_dump())
    return JogadorSessao.de_jogador(jogador)


@router.post("/entrar", response_model=JogadorSessao)
async def entrar(dados: LoginCriar):
    """Recupera o acesso à conta (e-mail + senha) em qualquer aparelho."""
    doc = await jogadores_col.find_one({"email": dados.email.lower()})
    if not doc or not verificar_senha(dados.senha, doc["senha_hash"]):
        raise HTTPException(status_code=401, detail="E-mail ou senha incorretos.")
    if doc.get("banido"):
        raise HTTPException(status_code=403, detail="Sua conta foi suspensa pelo administrador.")
    return JogadorSessao.de_jogador(Jogador(**doc))


@router.post("/eu/alterar-senha")
async def alterar_senha(dados: AlterarSenhaCriar, x_player_token: str | None = Header(default=None)):
    jogador = await obter_jogador_pelo_token(x_player_token)
    if not verificar_senha(dados.senha_atual, jogador.senha_hash):
        raise HTTPException(status_code=401, detail="Senha atual incorreta.")
    novo_hash = gerar_hash_senha(dados.senha_nova)
    await jogadores_col.update_one({"id": jogador.id}, {"$set": {"senha_hash": novo_hash}})
    return {"ok": True}


@router.get("/eu", response_model=JogadorSessao)
async def meu_perfil(x_player_token: str | None = Header(default=None)):
    return JogadorSessao.de_jogador(await obter_jogador_pelo_token(x_player_token))


@router.get("/ranking", response_model=list[JogadorPublico])
async def ranking_global():
    cursor = jogadores_col.find({"eh_admin": False}).sort("saldo_fichas", -1).limit(20)
    docs = await cursor.to_list(length=20)
    return [JogadorPublico(**d) for d in docs]


@router.get("/eu/extrato", response_model=list[Transacao])
async def meu_extrato(x_player_token: str | None = Header(default=None)):
    jogador = await obter_jogador_pelo_token(x_player_token)
    cursor = transacoes_col.find({"jogador_id": jogador.id}).sort("criado_em", -1).limit(100)
    docs = await cursor.to_list(length=100)
    return [Transacao(**d) for d in docs]
