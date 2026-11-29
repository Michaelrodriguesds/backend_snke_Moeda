import os

from motor.motor_asyncio import AsyncIOMotorClient

MONGO_URL = os.environ.get("MONGO_URL", "mongodb://localhost:27017")
DB_NAME = os.environ.get("DB_NAME", "snakebet_cyberarcade")

client = AsyncIOMotorClient(MONGO_URL)
db = client[DB_NAME]

jogadores_col = db["jogadores"]
transacoes_col = db["transacoes"]
salas_col = db["salas"]
resgates_col = db["resgates"]
compras_col = db["compras"]
chat_global_col = db["chat_global"]
config_col = db["config"]


async def garantir_indices():
    """
    Cria os índices necessários. Cada um é isolado num try/except: se um falhar
    (ex.: dado antigo no banco que viola uma regra nova de unicidade), ele só
    avisa no log em vez de derrubar o app inteiro na inicialização.
    """
    indices = [
        (jogadores_col, "token", {"unique": True}),
        (jogadores_col, "id", {"unique": True}),
        (jogadores_col, "email", {"unique": True}),
        (salas_col, "pin", {"unique": True}),
        (salas_col, "id", {"unique": True}),
        (transacoes_col, "jogador_id", {}),
        (resgates_col, "jogador_id", {}),
        (compras_col, "jogador_id", {}),
        (chat_global_col, "criado_em", {}),
    ]
    for colecao, campo, opcoes in indices:
        try:
            await colecao.create_index(campo, **opcoes)
        except Exception as erro:
            print(
                f"⚠️  Aviso: não consegui criar o índice '{campo}' em "
                f"'{colecao.name}' ({erro}). O app vai continuar rodando, mas "
                f"verifique se há dados antigos incompatíveis nessa coleção "
                f"(ex.: documentos sem '{campo}' preenchido)."
            )
