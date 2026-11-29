import os

from dotenv import load_dotenv

load_dotenv()  # lê o arquivo .env automaticamente — não precisa exportar nada manualmente

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from database import garantir_indices
import realtime
from routers import admin, chat, config, jogadores, salas

app = FastAPI(
    title="SnakeBet CyberArcade API",
    description=(
        "API do SnakeBet CyberArcade — ambiente de DEMONSTRAÇÃO. "
        "Toda a economia interna usa fichas virtuais sem qualquer valor monetário real. "
        "Não há integração com PIX, bancos ou gateways de pagamento."
    ),
    version="1.0.0",
)

# Todas as rotas de negócio vivem aqui, com prefixo /api
api_router = APIRouter(prefix="/api")


@api_router.get("/")
async def raiz():
    return {
        "app": "SnakeBet CyberArcade",
        "status": "online",
        "aviso": "Ambiente de demonstração — fichas virtuais, sem valor monetário real.",
    }


@api_router.get("/health")
async def health():
    return {"status": "ok"}


api_router.include_router(jogadores.router)
api_router.include_router(salas.router)
api_router.include_router(admin.router)
api_router.include_router(admin.resgate_router)
api_router.include_router(admin.compra_router)
api_router.include_router(chat.router)
api_router.include_router(config.router)
api_router.include_router(realtime.router)


@app.on_event("startup")
async def on_startup():
    await garantir_indices()

    admin_email = os.environ.get("ADMIN_EMAIL", "admin@example.com")
    admin_senha = os.environ.get("ADMIN_PASSWORD", "troque-esta-senha")
    if admin_email == "admin@example.com" or admin_senha == "troque-esta-senha":
        print(
            "\n⚠️  AVISO: ADMIN_EMAIL e/ou ADMIN_PASSWORD ainda estão com o valor "
            "padrão (não foram definidos no .env). O login do painel admin vai "
            "usar esses valores padrão até você configurar o .env corretamente.\n"
        )
    else:
        print(f"\n✅ Admin configurado para o e-mail: {admin_email}\n")


cors_origins = [
    o.strip().rstrip("/")
    for o in os.environ.get("CORS_ORIGINS", "http://localhost:5173").split(",")
    if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Deve ser a última instrução de montagem de rotas
app.include_router(api_router)
