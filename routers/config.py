import os

from database import config_col
from models import ConfigJogo, TAXA_CASA_PERCENTUAL
from fastapi import APIRouter

router = APIRouter(prefix="/config", tags=["config"])

TELEGRAM_CONTATO_LINK = os.environ.get("TELEGRAM_CONTATO_LINK", "")


async def obter_config() -> ConfigJogo:
    doc = await config_col.find_one({"id": "config_global"})
    if not doc:
        config = ConfigJogo()
        await config_col.insert_one(config.model_dump())
        return config
    return ConfigJogo(**doc)


@router.get("", response_model=dict)
async def ver_config_publica():
    """
    Config visível a todo mundo: valor da comida vigente (pode estar em modo
    evento) e o aviso global do site. A taxa da casa é fixa e nunca editável.
    """
    config = await obter_config()
    return {
        "valor_por_comida": config.valor_por_comida,
        "taxa_casa_percentual": TAXA_CASA_PERCENTUAL,
        "aviso_ativo": config.aviso_ativo,
        "aviso_tipo": config.aviso_tipo,
        "aviso_mensagem": config.aviso_mensagem,
        "telegram_contato_link": TELEGRAM_CONTATO_LINK or None,
    }
