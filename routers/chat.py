from fastapi import APIRouter, Header, HTTPException

from database import chat_global_col, jogadores_col
from models import (
    LIMITE_MENSAGENS_RETORNADAS,
    MAX_MENSAGENS_CHAT_GLOBAL,
    MensagemChatCriar,
    MensagemChatGlobal,
)

router = APIRouter(prefix="/chat", tags=["chat"])


@router.get("", response_model=list[MensagemChatGlobal])
async def listar_mensagens():
    cursor = chat_global_col.find().sort("criado_em", -1).limit(LIMITE_MENSAGENS_RETORNADAS)
    docs = await cursor.to_list(length=LIMITE_MENSAGENS_RETORNADAS)
    docs.reverse()  # devolve em ordem cronológica
    return [MensagemChatGlobal(**d) for d in docs]


@router.post("", response_model=MensagemChatGlobal)
async def enviar_mensagem(dados: MensagemChatCriar, x_player_token: str | None = Header(default=None)):
    """
    Chat público — funciona mesmo sem cadastro (mostra como visitante).
    Se o token de jogador for enviado, usa o apelido cadastrado.
    """
    if x_player_token:
        doc = await jogadores_col.find_one({"token": x_player_token})
        if not doc:
            raise HTTPException(status_code=401, detail="Sessão de jogador inválida.")
        nome = doc["nome"]
        visitante = False
    else:
        if not dados.nome_visitante:
            raise HTTPException(status_code=400, detail="Informe um nome para conversar como visitante.")
        nome = dados.nome_visitante.strip()
        visitante = True

    mensagem = MensagemChatGlobal(nome=nome, mensagem=dados.mensagem.strip(), visitante=visitante)
    await chat_global_col.insert_one(mensagem.model_dump())

    total = await chat_global_col.count_documents({})
    if total > MAX_MENSAGENS_CHAT_GLOBAL:
        mais_antigas = (
            await chat_global_col.find().sort("criado_em", 1).limit(total - MAX_MENSAGENS_CHAT_GLOBAL).to_list(length=None)
        )
        ids_para_remover = [d["id"] for d in mais_antigas]
        await chat_global_col.delete_many({"id": {"$in": ids_para_remover}})

    return mensagem
