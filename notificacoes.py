"""
Notificação opcional via Telegram — só avisa o admin que tem um pedido novo
esperando (compra ou resgate). NÃO processa nenhum pagamento, não confirma
nada sozinho; é só uma notificação, igual uma campainha. Se as variáveis de
ambiente não estiverem configuradas, não faz nada (nunca quebra o resto do app).
"""
import asyncio
import json
import os
import urllib.request

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")


def _enviar_sincrono(mensagem: str) -> None:
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    corpo = json.dumps({"chat_id": TELEGRAM_CHAT_ID, "text": mensagem}).encode("utf-8")
    req = urllib.request.Request(url, data=corpo, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=8) as resposta:
        resposta.read()


async def notificar_telegram(mensagem: str) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return  # notificação não configurada — segue a vida normalmente
    try:
        await asyncio.to_thread(_enviar_sincrono, mensagem)
    except Exception as erro:
        print(f"⚠️  Aviso: não consegui enviar notificação pro Telegram ({erro}).")
