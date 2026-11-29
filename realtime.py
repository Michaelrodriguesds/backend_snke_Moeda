"""
Partidas em tempo real via WebSocket.

Uma `Partida` por sala em andamento. O servidor:
  1. espera todos os jogadores reais conectarem (até TIMEOUT_CONEXAO_S; senão cancela e devolve as entradas);
  2. faz a contagem regressiva 3-2-1 (todo mundo vê o mesmo tabuleiro parado);
  3. roda o `Motor` em ritmo fixo e transmite o MESMO estado para todos;
  4. ao fim, liquida a economia (prêmio, taxa da casa) e avisa todo mundo.

Mensagens servidor -> cliente (JSON):
  hello      dados fixos da sala (tabuleiro, pote, taxa, valor da comida, quem é você)
  aguardando quantos já conectaram
  contagem   3, 2, 1
  estado     snapshot do tabuleiro (ver game_engine.Motor.estado)
  fim        resultado + resumo financeiro
  cancelada  rodada cancelada com reembolso
  erro       mensagem de erro (conexão é fechada em seguida)

Mensagens cliente -> servidor:
  {"t":"dir","dx":1,"dy":0} | {"t":"nitro"} | {"t":"desistir"} | {"t":"ping"}

Observação: o estado das partidas vive na memória do processo. Rode UM único
processo/instância do backend (o plano gratuito do Render já é assim).
"""
from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

import game_engine as ge
from database import jogadores_col, salas_col
from models import MAX_JOGADORES_SALA, Sala, StatusSala
from routers.salas import cancelar_sala_com_reembolso, liquidar_sala

router = APIRouter(tags=["tempo-real"])

TIMEOUT_CONEXAO_S = 20.0
CONTAGEM_S = 3
GRACA_DESCONEXAO_S = 10.0
PAUSA_FINAL_S = 1.5


class Partida:
    def __init__(self, sala: Sala):
        self.pin = sala.pin
        self.sala = sala
        self.conexoes: dict[str, WebSocket] = {}
        self.desconectado_desde: dict[str, float] = {}
        self.motor: ge.Motor | None = None
        self.task: asyncio.Task | None = None
        self.encerrada = False

    # ───────────── envio ─────────────
    async def enviar(self, ws: WebSocket, msg: dict):
        try:
            await ws.send_json(msg)
        except Exception:
            self._largar(ws)

    async def broadcast(self, msg: dict):
        for ws in list(self.conexoes.values()):
            await self.enviar(ws, msg)

    def _largar(self, ws: WebSocket):
        for jid, w in list(self.conexoes.items()):
            if w is ws:
                del self.conexoes[jid]
                self.desconectado_desde.setdefault(jid, time.monotonic())

    # ───────────── ciclo da partida ─────────────
    async def rodar(self):
        try:
            if not await self._esperar_todos():
                nova = await cancelar_sala_com_reembolso(self.sala)
                await self.broadcast({"t": "cancelada", "motivo": "Nem todos os jogadores conectaram a tempo. Entradas devolvidas."})
                self.sala = nova
                return

            humanos = [(j.jogador_id, j.nome) for j in self.sala.jogadores]
            n_bots = max(0, min(self.sala.slots_bots, MAX_JOGADORES_SALA - len(humanos)))
            self.motor = ge.Motor(humanos, n_bots)

            for n in range(CONTAGEM_S, 0, -1):
                await self.broadcast({**self.motor.estado(), "t": "contagem", "n": n})
                await asyncio.sleep(1.0)

            await self.broadcast(self.motor.estado())
            proximo = time.monotonic()
            while not self.motor.fim:
                proximo += self.motor.tick_ms_atual() / 1000.0
                self._aplicar_desconexoes_longas()
                self.motor.passo()
                await self.broadcast(self.motor.estado())
                espera = proximo - time.monotonic()
                if espera > 0:
                    await asyncio.sleep(espera)
                else:
                    proximo = time.monotonic()  # ficou para trás: não tenta "recuperar" em rajada
                    await asyncio.sleep(0)

            await self._finalizar()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # nunca deixar fichas presas: devolve tudo se algo quebrar
            print(f"⚠️  Erro na partida #{self.pin}: {exc!r}")
            try:
                await cancelar_sala_com_reembolso(self.sala)
                await self.broadcast({"t": "cancelada", "motivo": "Erro no servidor. Entradas devolvidas."})
            except Exception as exc2:
                print(f"⚠️  Falha ao reembolsar sala #{self.pin}: {exc2!r}")
        finally:
            await self._fechar()

    async def _esperar_todos(self) -> bool:
        limite = time.monotonic() + TIMEOUT_CONEXAO_S
        total = len(self.sala.jogadores)
        while time.monotonic() < limite:
            if len(self.conexoes) >= total:
                return True
            await self.broadcast(
                {"t": "aguardando", "conectados": len(self.conexoes), "total": total,
                 "restam_s": max(0, int(limite - time.monotonic()))}
            )
            await asyncio.sleep(0.5)
        return len(self.conexoes) >= total

    def _aplicar_desconexoes_longas(self):
        agora = time.monotonic()
        for jid, desde in list(self.desconectado_desde.items()):
            if jid not in self.conexoes and agora - desde > GRACA_DESCONEXAO_S and self.motor:
                self.motor.matar(jid, "desconectou")
                del self.desconectado_desde[jid]

    async def _finalizar(self):
        assert self.motor is not None
        m = self.motor
        ranking = [
            {"jogador_id": c.id, "comidas": c.comidas, "viva": c.viva} for c in m.ranking_humanos()
        ]
        resumo = await liquidar_sala(self.sala, ranking)
        nomes = {c.id: c.nome for c in m.cobras}
        await asyncio.sleep(0)  # deixa o último estado chegar antes do "fim"
        await self.broadcast(
            {
                **m.estado(),
                "t": "fim",
                "motivo": m.fim,
                "vencedor_id": ranking[0]["jogador_id"],
                "vencedor_nome": nomes.get(ranking[0]["jogador_id"], "?"),
                "ranking": [
                    {"jogador_id": r["jogador_id"], "nome": nomes.get(r["jogador_id"], "?"),
                     "comidas": r["comidas"], "viva": r["viva"]}
                    for r in ranking
                ],
                "financeiro": resumo,
            }
        )

    async def _fechar(self):
        self.encerrada = True
        await asyncio.sleep(PAUSA_FINAL_S)
        for ws in list(self.conexoes.values()):
            try:
                await ws.close()
            except Exception:
                pass
        self.conexoes.clear()
        if gerenciador.get(self.pin) is self:
            gerenciador.pop(self.pin, None)


gerenciador: dict[str, Partida] = {}
_trava = asyncio.Lock()


async def _obter_ou_criar_partida(sala: Sala) -> Partida:
    async with _trava:
        p = gerenciador.get(sala.pin)
        if p is None or p.encerrada:
            p = Partida(sala)
            gerenciador[sala.pin] = p
            p.task = asyncio.create_task(p.rodar())
        return p


@router.websocket("/ws/sala/{pin}")
async def ws_sala(ws: WebSocket, pin: str, token: str = ""):
    await ws.accept()

    async def erro(msg: str):
        await ws.send_json({"t": "erro", "mensagem": msg})
        await ws.close()

    jogador = await jogadores_col.find_one({"token": token}) if token else None
    if not jogador:
        return await erro("Sessão inválida. Entre novamente.")
    if jogador.get("banido"):
        return await erro("Conta suspensa.")

    doc = await salas_col.find_one({"pin": pin})
    if not doc:
        return await erro("Sala não encontrada.")
    sala = Sala(**doc)
    jid = jogador["id"]
    if not any(j.jogador_id == jid for j in sala.jogadores):
        return await erro("Você não está nesta sala.")
    if sala.status != StatusSala.EM_ANDAMENTO:
        return await erro("Esta partida não está em andamento.")

    partida = await _obter_ou_criar_partida(sala)
    if partida.encerrada:
        return await erro("Esta partida já terminou.")

    # troca de aparelho/reconexão: a conexão mais nova assume
    antiga = partida.conexoes.get(jid)
    partida.conexoes[jid] = ws
    partida.desconectado_desde.pop(jid, None)
    if antiga is not None and antiga is not ws:
        try:
            await antiga.close()
        except Exception:
            pass

    await salas_col.update_one(
        {"pin": pin, "jogadores.jogador_id": jid}, {"$set": {"jogadores.$.pronto": True}}
    )

    await ws.send_json(
        {
            "t": "hello",
            "voce": jid,
            "pin": pin,
            "cols": ge.COLS,
            "rows": ge.ROWS,
            "pote": sala.pote,
            "faixa_entrada": sala.faixa_entrada,
            "taxa_percentual": sala.taxa_casa_percentual,
            "valor_por_comida": sala.valor_por_comida,
            "nomes": {j.jogador_id: j.nome for j in sala.jogadores},
        }
    )
    if partida.motor is not None:  # reconexão no meio do jogo: já manda o quadro atual
        await ws.send_json(partida.motor.estado())

    try:
        while True:
            msg = await ws.receive_json()
            motor = partida.motor
            if not isinstance(msg, dict):
                continue
            tipo = msg.get("t")
            if tipo == "ping":
                await ws.send_json({"t": "pong"})
            elif motor is None or motor.fim or partida.encerrada:
                continue
            elif tipo == "dir":
                dx, dy = msg.get("dx"), msg.get("dy")
                if isinstance(dx, int) and isinstance(dy, int):
                    motor.definir_direcao(jid, dx, dy)
            elif tipo == "nitro":
                motor.ativar_nitro(jid)
            elif tipo == "desistir":
                motor.matar(jid, "desistiu")
    except (WebSocketDisconnect, RuntimeError, ValueError):
        pass
    finally:
        if partida.conexoes.get(jid) is ws:
            del partida.conexoes[jid]
            partida.desconectado_desde[jid] = time.monotonic()
