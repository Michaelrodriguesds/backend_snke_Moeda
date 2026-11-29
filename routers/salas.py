import random

from fastapi import APIRouter, Header, HTTPException

from database import jogadores_col, salas_col, transacoes_col
from models import (
    EPSILON_SALDO,
    FAIXAS_ENTRADA,
    MAX_JOGADORES_SALA,
    MAX_REACOES_GUARDADAS,
    MIN_JOGADORES_REAIS,
    EntrarRapidoCriar,
    FaixaEspera,
    Jogador,
    JogadorNaSala,
    ReacaoSala,
    ReagirCriar,
    Sala,
    SalaCriar,
    SalaPublica,
    StatusSala,
    Transacao,
    TIMEOUT_CONFIRMACAO_SEGUNDOS,
    TipoTransacao,
    now_utc,
)
from routers.jogadores import obter_jogador_pelo_token
from routers.config import obter_config

router = APIRouter(prefix="/salas", tags=["salas"])


def gerar_pin() -> str:
    return str(random.randint(1000, 9999))


def calcular_projecao_premio(sala: Sala) -> float:
    """
    pote = jogadores_reais x faixa_entrada
    premio_base = pote x (100 - taxa_casa) / 100
    bonus_comida = comidas x valor_por_comida (fictício)
    premio_total = min(premio_base + bonus_comida, pote)  <- trava de segurança:
        a casa nunca paga mais do que arrecadou na própria rodada.
    """
    pote = sala.pote
    premio_base = pote * (100 - sala.taxa_casa_percentual) / 100
    return round(premio_base, 2)


def sala_para_publica(sala: Sala) -> SalaPublica:
    return SalaPublica(
        pin=sala.pin,
        faixa_entrada=sala.faixa_entrada,
        jogadores=sala.jogadores,
        status=sala.status,
        pote=sala.pote,
        taxa_casa_percentual=sala.taxa_casa_percentual,
        valor_por_comida=sala.valor_por_comida,
        projecao_premio=calcular_projecao_premio(sala),
        vencedor_id=sala.vencedor_id,
        reacoes=sala.reacoes,
        cancelada=sala.cancelada,
    )


@router.get("/faixas")
async def listar_faixas():
    return {
        "faixas_entrada": FAIXAS_ENTRADA,
        "taxa_casa_percentual": 10.0,
        "valor_por_comida": 0.10,
        "min_jogadores_reais": MIN_JOGADORES_REAIS,
        "max_jogadores_sala": MAX_JOGADORES_SALA,
        "aviso": "AMBIENTE DE DEMONSTRAÇÃO — fichas virtuais, sem qualquer valor monetário real.",
    }


@router.post("", response_model=SalaPublica)
async def criar_sala(dados: SalaCriar, x_player_token: str | None = Header(default=None)):
    dados.validar()
    jogador = await obter_jogador_pelo_token(x_player_token)

    if jogador.saldo_fichas + EPSILON_SALDO < dados.faixa_entrada:
        raise HTTPException(status_code=400, detail="Saldo de fichas virtuais insuficiente para essa faixa.")

    pin = gerar_pin()
    while await salas_col.find_one({"pin": pin}):
        pin = gerar_pin()

    config = await obter_config()
    sala = Sala(
        pin=pin,
        faixa_entrada=dados.faixa_entrada,
        jogadores=[JogadorNaSala(jogador_id=jogador.id, nome=jogador.nome)],
        pote=dados.faixa_entrada,
        valor_por_comida=config.valor_por_comida,
    )
    await salas_col.insert_one(sala.model_dump())
    await _debitar_entrada(jogador, dados.faixa_entrada, pin)
    return sala_para_publica(sala)


@router.post("/{pin}/entrar", response_model=SalaPublica)
async def entrar_na_sala(pin: str, x_player_token: str | None = Header(default=None)):
    jogador = await obter_jogador_pelo_token(x_player_token)
    doc = await salas_col.find_one({"pin": pin})
    if not doc:
        raise HTTPException(status_code=404, detail="Sala não encontrada.")
    sala = Sala(**doc)
    sala = await _entrar_em_sala(sala, jogador)
    return sala_para_publica(sala)


async def _entrar_em_sala(sala: Sala, jogador: Jogador) -> Sala:
    if sala.status != StatusSala.AGUARDANDO:
        raise HTTPException(status_code=400, detail="Essa sala já começou ou já terminou.")
    if len(sala.jogadores) >= MAX_JOGADORES_SALA:
        raise HTTPException(status_code=400, detail="Sala cheia.")
    if any(j.jogador_id == jogador.id for j in sala.jogadores):
        return sala
    if jogador.saldo_fichas + EPSILON_SALDO < sala.faixa_entrada:
        raise HTTPException(status_code=400, detail="Saldo de fichas virtuais insuficiente para essa faixa.")

    sala.jogadores.append(JogadorNaSala(jogador_id=jogador.id, nome=jogador.nome))
    sala.pote = round(sala.pote + sala.faixa_entrada, 2)
    await salas_col.update_one({"pin": sala.pin}, {"$set": sala.model_dump()})
    await _debitar_entrada(jogador, sala.faixa_entrada, sala.pin)
    return sala


@router.post("/{pin}/sair", response_model=SalaPublica)
async def sair_da_sala(pin: str, x_player_token: str | None = Header(default=None)):
    """
    Sai de uma sala que ainda não começou e recebe a entrada de volta (fichas virtuais).
    Depois que a partida começa, a entrada já faz parte do pote e não pode mais ser retirada.
    """
    jogador = await obter_jogador_pelo_token(x_player_token)
    doc = await salas_col.find_one({"pin": pin})
    if not doc:
        raise HTTPException(status_code=404, detail="Sala não encontrada.")
    sala = Sala(**doc)

    if sala.status != StatusSala.AGUARDANDO:
        raise HTTPException(status_code=400, detail="A partida já começou — não é mais possível sair com estorno.")

    alvo = next((j for j in sala.jogadores if j.jogador_id == jogador.id), None)
    if alvo is None:
        raise HTTPException(status_code=403, detail="Você não está nesta sala.")

    sala.jogadores = [j for j in sala.jogadores if j.jogador_id != jogador.id]
    sala.pote = round(max(0.0, sala.pote - sala.faixa_entrada), 2)
    await salas_col.update_one({"pin": pin}, {"$set": sala.model_dump()})

    novo_saldo = round(jogador.saldo_fichas + sala.faixa_entrada, 2)
    await jogadores_col.update_one({"id": jogador.id}, {"$set": {"saldo_fichas": novo_saldo}})
    await transacoes_col.insert_one(
        Transacao(
            jogador_id=jogador.id,
            tipo=TipoTransacao.ESTORNO,
            valor=sala.faixa_entrada,
            descricao=f"Saída da sala #{pin} antes do início (entrada devolvida)",
            sala_pin=pin,
        ).model_dump()
    )
    return sala_para_publica(sala)


@router.get("/lobby/aguardando", response_model=list[FaixaEspera])
async def listar_espera_por_faixa():
    """Quantos jogadores reais estão esperando (salas 'aguardando') em cada faixa de entrada."""
    resultado = []
    for faixa in FAIXAS_ENTRADA:
        cursor = salas_col.find({"status": StatusSala.AGUARDANDO.value, "faixa_entrada": faixa})
        salas = [Sala(**d) async for d in cursor]
        jogadores_esperando = sum(len(s.jogadores) for s in salas)
        salas_disponiveis = sum(1 for s in salas if len(s.jogadores) < MAX_JOGADORES_SALA)
        resultado.append(
            FaixaEspera(faixa_entrada=faixa, jogadores_esperando=jogadores_esperando, salas_disponiveis=salas_disponiveis)
        )
    return resultado


@router.post("/entrar-rapido", response_model=SalaPublica)
async def entrar_rapido(dados: EntrarRapidoCriar, x_player_token: str | None = Header(default=None)):
    """
    Fecha o ciclo do matchmaking: entra numa sala existente da faixa escolhida que
    ainda tenha vaga, ou cria uma nova se não houver nenhuma disponível.
    """
    dados.validar()
    jogador = await obter_jogador_pelo_token(x_player_token)

    cursor = salas_col.find({"status": StatusSala.AGUARDANDO.value, "faixa_entrada": dados.faixa_entrada})
    async for doc in cursor:
        sala = Sala(**doc)
        if len(sala.jogadores) < MAX_JOGADORES_SALA and not any(j.jogador_id == jogador.id for j in sala.jogadores):
            sala = await _entrar_em_sala(sala, jogador)
            return sala_para_publica(sala)

    if jogador.saldo_fichas + EPSILON_SALDO < dados.faixa_entrada:
        raise HTTPException(status_code=400, detail="Saldo de fichas virtuais insuficiente para essa faixa.")

    pin = gerar_pin()
    while await salas_col.find_one({"pin": pin}):
        pin = gerar_pin()
    config = await obter_config()
    sala = Sala(
        pin=pin,
        faixa_entrada=dados.faixa_entrada,
        jogadores=[JogadorNaSala(jogador_id=jogador.id, nome=jogador.nome)],
        pote=dados.faixa_entrada,
        valor_por_comida=config.valor_por_comida,
    )
    await salas_col.insert_one(sala.model_dump())
    await _debitar_entrada(jogador, dados.faixa_entrada, pin)
    return sala_para_publica(sala)


async def _debitar_entrada(jogador: Jogador, valor: float, pin: str):
    novo_saldo = round(jogador.saldo_fichas - valor, 2)
    await jogadores_col.update_one({"id": jogador.id}, {"$set": {"saldo_fichas": novo_saldo}})
    transacao = Transacao(
        jogador_id=jogador.id,
        tipo=TipoTransacao.ENTRADA_SALA,
        valor=-valor,
        descricao=f"Entrada na sala #{pin} (fichas virtuais)",
        sala_pin=pin,
    )
    await transacoes_col.insert_one(transacao.model_dump())


async def cancelar_sala_com_reembolso(sala: Sala) -> Sala:
    """
    Cancela a rodada e devolve a entrada de TODOS os jogadores (fichas virtuais).
    Atômico: se duas rotinas tentarem cancelar ao mesmo tempo, só uma devolve.
    """
    claim = await salas_col.update_one(
        {"pin": sala.pin, "status": StatusSala.EM_ANDAMENTO.value},
        {"$set": {"status": StatusSala.FINALIZADA.value, "cancelada": True, "finalizada_em": now_utc()}},
    )
    if claim.modified_count == 0:
        doc = await salas_col.find_one({"pin": sala.pin})
        return Sala(**doc) if doc else sala

    for j in sala.jogadores:
        jogador_doc = await jogadores_col.find_one({"id": j.jogador_id})
        if jogador_doc:
            novo_saldo = round(jogador_doc["saldo_fichas"] + sala.faixa_entrada, 2)
            await jogadores_col.update_one({"id": j.jogador_id}, {"$set": {"saldo_fichas": novo_saldo}})
        await transacoes_col.insert_one(
            Transacao(
                jogador_id=j.jogador_id,
                tipo=TipoTransacao.ESTORNO,
                valor=sala.faixa_entrada,
                descricao=f"Sala #{sala.pin} cancelada — nem todos conectaram a tempo (entrada devolvida)",
                sala_pin=sala.pin,
            ).model_dump()
        )
    sala.cancelada = True
    sala.status = StatusSala.FINALIZADA
    sala.finalizada_em = now_utc()
    return sala


async def liquidar_sala(sala: Sala, ranking: list[dict]) -> dict | None:
    """
    Fecha a partida com o resultado calculado PELO SERVIDOR.
    `ranking`: lista (melhor primeiro) de {"jogador_id", "comidas", "viva"}.
    Retorna o resumo financeiro, ou None se a sala já tinha sido fechada (idempotente).

    premio_base  = pote x (100 - taxa) / 100
    premio_total = min(premio_base + comidas_do_vencedor x valor_por_comida, pote)
    taxa_casa    = pote - premio_total
    """
    claim = await salas_col.update_one(
        {"pin": sala.pin, "status": StatusSala.EM_ANDAMENTO.value},
        {"$set": {"status": StatusSala.FINALIZADA.value, "finalizada_em": now_utc()}},
    )
    if claim.modified_count == 0:
        return None

    vencedor_info = ranking[0]
    vencedor_id = vencedor_info["jogador_id"]
    premio_base = round(sala.pote * (100 - sala.taxa_casa_percentual) / 100, 2)
    bonus = round(vencedor_info["comidas"] * sala.valor_por_comida, 2)
    premio_total = round(min(premio_base + bonus, sala.pote), 2)
    taxa_arrecadada = round(sala.pote - premio_total, 2)

    por_id = {r["jogador_id"]: (i + 1, r) for i, r in enumerate(ranking)}
    for j in sala.jogadores:
        pos, r = por_id.get(j.jogador_id, (len(ranking), {"comidas": 0, "viva": False}))
        j.posicao_final = pos
        j.comidas_comidas = r["comidas"]
        j.sobreviveu = bool(r["viva"])
        j.premio_recebido = premio_total if j.jogador_id == vencedor_id else 0.0

    vencedor_doc = await jogadores_col.find_one({"id": vencedor_id})
    if vencedor_doc:
        novo_saldo = round(vencedor_doc["saldo_fichas"] + premio_total, 2)
        await jogadores_col.update_one({"id": vencedor_id}, {"$set": {"saldo_fichas": novo_saldo}})

    await transacoes_col.insert_one(
        Transacao(
            jogador_id=vencedor_id,
            tipo=TipoTransacao.PREMIO,
            valor=premio_total,
            descricao=f"Prêmio da sala #{sala.pin} (fichas virtuais)",
            sala_pin=sala.pin,
        ).model_dump()
    )
    await transacoes_col.insert_one(
        Transacao(
            jogador_id=None,
            tipo=TipoTransacao.TAXA_CASA,
            valor=taxa_arrecadada,
            descricao=f"Taxa da casa — sala #{sala.pin}",
            sala_pin=sala.pin,
        ).model_dump()
    )
    await salas_col.update_one(
        {"pin": sala.pin},
        {
            "$set": {
                "jogadores": [j.model_dump() for j in sala.jogadores],
                "vencedor_id": vencedor_id,
                "finalizada_em": now_utc(),
            }
        },
    )
    return {
        "vencedor_id": vencedor_id,
        "pote": sala.pote,
        "taxa_percentual": sala.taxa_casa_percentual,
        "premio_base": premio_base,
        "bonus_comidas": bonus,
        "premio_total": premio_total,
        "taxa_casa": taxa_arrecadada,
    }


async def _verificar_cancelamento_por_timeout(sala: Sala) -> Sala:
    """
    Rede de segurança (checada quando a sala é consultada): se a partida começou e
    ninguém conectou ao tempo real dentro do prazo — ex.: servidor reiniciou —
    cancela e devolve as entradas. O caso normal é tratado pelo gerenciador em tempo real.
    """
    if sala.status != StatusSala.EM_ANDAMENTO or sala.iniciada_em is None:
        return sala
    if all(j.pronto for j in sala.jogadores):
        return sala
    agora = now_utc()
    iniciada_em = sala.iniciada_em
    if iniciada_em.tzinfo is None:
        iniciada_em = iniciada_em.replace(tzinfo=agora.tzinfo)  # Mongo às vezes devolve sem timezone
    if (agora - iniciada_em).total_seconds() < TIMEOUT_CONFIRMACAO_SEGUNDOS + 5:
        return sala
    return await cancelar_sala_com_reembolso(sala)


@router.get("/{pin}", response_model=SalaPublica)
async def ver_sala(pin: str):
    doc = await salas_col.find_one({"pin": pin})
    if not doc:
        raise HTTPException(status_code=404, detail="Sala não encontrada.")
    sala = await _verificar_cancelamento_por_timeout(Sala(**doc))
    return sala_para_publica(sala)


@router.post("/{pin}/iniciar", response_model=SalaPublica)
async def iniciar_partida(pin: str, x_player_token: str | None = Header(default=None)):
    jogador = await obter_jogador_pelo_token(x_player_token)
    doc = await salas_col.find_one({"pin": pin})
    if not doc:
        raise HTTPException(status_code=404, detail="Sala não encontrada.")
    sala = Sala(**doc)

    if sala.status != StatusSala.AGUARDANDO:
        raise HTTPException(status_code=400, detail="Sala não está aguardando jogadores.")
    if not any(j.jogador_id == jogador.id for j in sala.jogadores):
        raise HTTPException(status_code=403, detail="Você não está nesta sala.")
    if len(sala.jogadores) < MIN_JOGADORES_REAIS:
        raise HTTPException(
            status_code=400,
            detail=f"É preciso pelo menos {MIN_JOGADORES_REAIS} jogadores reais para valer fichas.",
        )

    # Preenche visualmente com cobras-bot até o máximo, só de enfeite (não pagam, não ganham)
    sala.slots_bots = max(0, MAX_JOGADORES_SALA - len(sala.jogadores))
    sala.status = StatusSala.EM_ANDAMENTO
    sala.iniciada_em = now_utc()
    for j in sala.jogadores:
        j.pronto = False  # cada jogador confirma de novo ao carregar a tela do jogo
    await salas_col.update_one({"pin": pin}, {"$set": sala.model_dump()})
    return sala_para_publica(sala)


@router.post("/{pin}/confirmar-entrada", response_model=SalaPublica)
async def confirmar_entrada(pin: str, x_player_token: str | None = Header(default=None)):
    """
    O jogador chama isso assim que a tela do jogo carrega de verdade no aparelho
    dele. Se alguém não confirmar a tempo, a rodada é cancelada e todo mundo é
    reembolsado automaticamente (ver `_verificar_cancelamento_por_timeout`).
    """
    jogador = await obter_jogador_pelo_token(x_player_token)
    doc = await salas_col.find_one({"pin": pin})
    if not doc:
        raise HTTPException(status_code=404, detail="Sala não encontrada.")
    sala = Sala(**doc)

    alvo = next((j for j in sala.jogadores if j.jogador_id == jogador.id), None)
    if alvo is None:
        raise HTTPException(status_code=403, detail="Você não está nesta sala.")

    if sala.status == StatusSala.EM_ANDAMENTO and not alvo.pronto:
        alvo.pronto = True
        await salas_col.update_one({"pin": pin}, {"$set": {"jogadores": [j.model_dump() for j in sala.jogadores]}})

    sala = await _verificar_cancelamento_por_timeout(sala)
    return sala_para_publica(sala)


@router.post("/{pin}/reagir", response_model=SalaPublica)
async def reagir(pin: str, dados: ReagirCriar, x_player_token: str | None = Header(default=None)):
    """
    Reação rápida (emoji) visível para todos os jogadores da sala.
    Fica guardada na própria sala e some junto com ela — não é um chat persistente.
    """
    jogador = await obter_jogador_pelo_token(x_player_token)
    doc = await salas_col.find_one({"pin": pin})
    if not doc:
        raise HTTPException(status_code=404, detail="Sala não encontrada.")
    sala = Sala(**doc)

    if not any(j.jogador_id == jogador.id for j in sala.jogadores):
        raise HTTPException(status_code=403, detail="Você não está nesta sala.")

    sala.reacoes.append(ReacaoSala(jogador_nome=jogador.nome, emoji=dados.emoji))
    sala.reacoes = sala.reacoes[-MAX_REACOES_GUARDADAS:]  # mantém só as mais recentes

    await salas_col.update_one({"pin": pin}, {"$set": {"reacoes": [r.model_dump() for r in sala.reacoes]}})
    return sala_para_publica(sala)
