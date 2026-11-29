import asyncio
import hmac
import os
from datetime import timedelta

from fastapi import APIRouter, Header, HTTPException

from notificacoes import notificar_telegram

from database import compras_col, config_col, jogadores_col, resgates_col, transacoes_col
from models import (
    EPSILON_SALDO,
    AdminLogin,
    BanirCriar,
    CompraCriar,
    ConfigAtualizar,
    ConfigJogo,
    CreditoAdmin,
    Jogador,
    JogadorAdmin,
    JogadorPublico,
    PainelResumo,
    ResgateCriar,
    ResolverResgate,
    SolicitacaoCompra,
    SolicitacaoResgate,
    StatusResgate,
    Transacao,
    TipoTransacao,
    now_utc,
)
from routers.jogadores import obter_jogador_pelo_token
from routers.config import obter_config

router = APIRouter(prefix="/admin", tags=["admin"])

ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "admin@example.com").strip().lower()
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "troque-esta-senha")
COOLDOWN_RESGATE_HORAS = 24

MAX_TENTATIVAS_LOGIN = 5
BLOQUEIO_LOGIN_MINUTOS = 15

# Estado de bloqueio em memória — suficiente para um admin único (não é multiusuário).
_tentativas_falhas = 0
_bloqueado_ate = None


def _comparar_seguro(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def checar_admin(x_admin_token: str | None):
    """
    Autenticação simples de administrador único (você).
    Não é multiusuário — existe apenas um painel admin por instalação.
    """
    if not x_admin_token or not _comparar_seguro(x_admin_token, ADMIN_PASSWORD):
        raise HTTPException(status_code=401, detail="Acesso admin negado.")


@router.post("/login")
async def login_admin(dados: AdminLogin):
    global _tentativas_falhas, _bloqueado_ate

    agora = now_utc()
    if _bloqueado_ate and agora < _bloqueado_ate:
        minutos_restantes = int((_bloqueado_ate - agora).total_seconds() // 60) + 1
        raise HTTPException(
            status_code=429,
            detail=f"Muitas tentativas incorretas. Tente de novo em {minutos_restantes} min.",
        )

    email_ok = _comparar_seguro(dados.email.lower(), ADMIN_EMAIL)
    senha_ok = _comparar_seguro(dados.senha, ADMIN_PASSWORD)
    if not (email_ok and senha_ok):
        _tentativas_falhas += 1
        if _tentativas_falhas >= MAX_TENTATIVAS_LOGIN:
            _bloqueado_ate = agora + timedelta(minutes=BLOQUEIO_LOGIN_MINUTOS)
            _tentativas_falhas = 0
            raise HTTPException(
                status_code=429,
                detail=f"Muitas tentativas incorretas. Acesso bloqueado por {BLOQUEIO_LOGIN_MINUTOS} min.",
            )
        raise HTTPException(status_code=401, detail="E-mail ou senha incorretos.")

    _tentativas_falhas = 0
    _bloqueado_ate = None
    return {"token": ADMIN_PASSWORD}


@router.get("/jogadores", response_model=list[JogadorAdmin])
async def listar_jogadores(x_admin_token: str | None = Header(default=None)):
    checar_admin(x_admin_token)
    docs = await jogadores_col.find({"eh_admin": False}).sort("criado_em", -1).to_list(length=500)
    return [JogadorAdmin.de_jogador(Jogador(**d)) for d in docs]


@router.post("/jogadores/{jogador_id}/banir", response_model=JogadorAdmin)
async def banir_jogador(jogador_id: str, dados: BanirCriar, x_admin_token: str | None = Header(default=None)):
    """Bane ou reabilita um jogador. Jogador banido não consegue mais logar nem jogar."""
    checar_admin(x_admin_token)
    doc = await jogadores_col.find_one({"id": jogador_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Jogador não encontrado.")
    await jogadores_col.update_one({"id": jogador_id}, {"$set": {"banido": dados.banir}})
    atualizado = await jogadores_col.find_one({"id": jogador_id})
    return JogadorAdmin.de_jogador(Jogador(**atualizado))


@router.get("/config", response_model=ConfigJogo)
async def ver_config(x_admin_token: str | None = Header(default=None)):
    checar_admin(x_admin_token)
    return await obter_config()


@router.put("/config", response_model=ConfigJogo)
async def atualizar_config(dados: ConfigAtualizar, x_admin_token: str | None = Header(default=None)):
    """
    Ajusta o valor da comida (pra criar 'eventos' que estimulam mais jogo) e o
    aviso global (manutenção/evento). A taxa da casa NUNCA é editável por aqui —
    ela fica fixa em código, de propósito, pra garantir que a casa sempre tenha
    sua margem protegida.
    """
    checar_admin(x_admin_token)
    dados.validar()
    atualizacao = dados.model_dump(exclude_none=True)
    if atualizacao:
        atualizacao["atualizado_em"] = now_utc()
        await config_col.update_one({"id": "config_global"}, {"$set": atualizacao}, upsert=True)
    return await obter_config()


@router.post("/creditar", response_model=JogadorAdmin)
async def creditar_fichas(dados: CreditoAdmin, x_admin_token: str | None = Header(default=None)):
    """
    Único caminho de entrada de saldo no sistema além de prêmios ganhos em partida.
    Fichas virtuais — não representa depósito bancário real.
    """
    checar_admin(x_admin_token)
    doc = await jogadores_col.find_one({"id": dados.jogador_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Jogador não encontrado.")

    novo_saldo = round(doc["saldo_fichas"] + dados.valor, 2)
    await jogadores_col.update_one({"id": dados.jogador_id}, {"$set": {"saldo_fichas": novo_saldo}})
    await transacoes_col.insert_one(
        Transacao(
            jogador_id=dados.jogador_id,
            tipo=TipoTransacao.CREDITO_ADMIN,
            valor=dados.valor,
            descricao=dados.descricao,
        ).model_dump()
    )
    atualizado = await jogadores_col.find_one({"id": dados.jogador_id})
    return JogadorAdmin.de_jogador(Jogador(**atualizado))


@router.get("/transacoes", response_model=list[Transacao])
async def listar_transacoes(x_admin_token: str | None = Header(default=None)):
    checar_admin(x_admin_token)
    docs = await transacoes_col.find().sort("criado_em", -1).to_list(length=500)
    return [Transacao(**d) for d in docs]


@router.get("/resumo", response_model=PainelResumo)
async def resumo_painel(x_admin_token: str | None = Header(default=None)):
    checar_admin(x_admin_token)
    total_jogadores = await jogadores_col.count_documents({"eh_admin": False})

    async def soma(tipo: TipoTransacao) -> float:
        total = 0.0
        async for t in transacoes_col.find({"tipo": tipo.value}):
            total += t["valor"]
        return round(total, 2)

    total_creditado = await soma(TipoTransacao.CREDITO_ADMIN)
    total_taxas = await soma(TipoTransacao.TAXA_CASA)
    total_premios = await soma(TipoTransacao.PREMIO)
    total_repassado = abs(await soma(TipoTransacao.RESGATE_APROVADO))  # essa soma vem negativa, exibe positivo

    async def soma_valor_pendente(colecao, campo_valor: str) -> tuple[int, float]:
        total_valor = 0.0
        contagem = 0
        async for doc in colecao.find({"status": StatusResgate.PENDENTE.value}):
            total_valor += doc[campo_valor]
            contagem += 1
        return contagem, round(total_valor, 2)

    resgates_pendentes, valor_resgates_pendentes = await soma_valor_pendente(resgates_col, "valor")
    compras_pendentes, valor_compras_pendentes = await soma_valor_pendente(compras_col, "valor_desejado")

    saldo_casa = round(total_taxas, 2)  # a casa só "ganha" via taxa; prêmios saem do próprio pote dos jogadores

    return PainelResumo(
        total_jogadores=total_jogadores,
        saldo_casa=saldo_casa,
        total_creditado_admin=total_creditado,
        total_taxas_arrecadadas=total_taxas,
        total_premios_pagos=total_premios,
        total_ja_repassado=total_repassado,
        resgates_pendentes=resgates_pendentes,
        valor_resgates_pendentes=valor_resgates_pendentes,
        compras_pendentes=compras_pendentes,
        valor_compras_pendentes=valor_compras_pendentes,
    )


@router.get("/resgates", response_model=list[SolicitacaoResgate])
async def listar_resgates(x_admin_token: str | None = Header(default=None)):
    checar_admin(x_admin_token)
    docs = await resgates_col.find().sort("criado_em", -1).to_list(length=500)
    return [SolicitacaoResgate(**d) for d in docs]


@router.post("/resgates/{resgate_id}/resolver", response_model=SolicitacaoResgate)
async def resolver_resgate(
    resgate_id: str, dados: ResolverResgate, x_admin_token: str | None = Header(default=None)
):
    checar_admin(x_admin_token)
    doc = await resgates_col.find_one({"id": resgate_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Solicitação não encontrada.")
    resgate = SolicitacaoResgate(**doc)

    if resgate.status != StatusResgate.PENDENTE:
        raise HTTPException(status_code=400, detail="Essa solicitação já foi resolvida.")

    resgate.resolvido_em = now_utc()
    resgate.observacao_admin = dados.observacao_admin

    if dados.aprovar:
        resgate.status = StatusResgate.APROVADO
        jogador_doc = await jogadores_col.find_one({"id": resgate.jogador_id})
        if jogador_doc:
            novo_saldo = round(jogador_doc["saldo_fichas"] - resgate.valor, 2)
            await jogadores_col.update_one({"id": resgate.jogador_id}, {"$set": {"saldo_fichas": novo_saldo}})
        await transacoes_col.insert_one(
            Transacao(
                jogador_id=resgate.jogador_id,
                tipo=TipoTransacao.RESGATE_APROVADO,
                valor=-resgate.valor,
                descricao="Resgate de fichas virtuais aprovado pelo admin (simulação — sem transferência real).",
            ).model_dump()
        )
    else:
        resgate.status = StatusResgate.NEGADO

    await resgates_col.update_one({"id": resgate_id}, {"$set": resgate.model_dump()})
    return resgate


# ── Rota do jogador para solicitar resgate (fica aqui pois é regra ligada ao admin) ──

resgate_router = APIRouter(prefix="/resgates", tags=["resgates"])


@resgate_router.post("", response_model=SolicitacaoResgate)
async def solicitar_resgate(dados: ResgateCriar, x_player_token: str | None = Header(default=None)):
    jogador = await obter_jogador_pelo_token(x_player_token)

    if jogador.saldo_fichas + EPSILON_SALDO < dados.valor:
        raise HTTPException(status_code=400, detail="Saldo insuficiente para esse resgate.")

    pendente = await resgates_col.find_one(
        {"jogador_id": jogador.id, "status": StatusResgate.PENDENTE.value}
    )
    if pendente:
        raise HTTPException(
            status_code=400,
            detail="Você já tem uma solicitação de resgate pendente. Aguarde a análise do administrador.",
        )

    ultimo = await resgates_col.find_one(
        {"jogador_id": jogador.id, "status": {"$ne": StatusResgate.PENDENTE.value}},
        sort=[("resolvido_em", -1)],
    )
    if ultimo and ultimo.get("resolvido_em"):
        resolvido_em = ultimo["resolvido_em"]
        if now_utc() - resolvido_em.replace(tzinfo=now_utc().tzinfo) < timedelta(hours=COOLDOWN_RESGATE_HORAS):
            raise HTTPException(
                status_code=400,
                detail=f"Aguarde {COOLDOWN_RESGATE_HORAS}h entre solicitações de resgate.",
            )

    resgate = SolicitacaoResgate(
        jogador_id=jogador.id,
        jogador_nome=jogador.nome,
        jogador_email=jogador.email,
        valor=dados.valor,
    )
    await resgates_col.insert_one(resgate.model_dump())
    asyncio.create_task(
        notificar_telegram(
            f"💸 Novo pedido de RESGATE\n"
            f"Jogador: {jogador.nome} ({jogador.email})\n"
            f"Valor: {dados.valor:.2f} fichas virtuais\n"
            f"Entre no painel admin pra aprovar/negar."
        )
    )
    return resgate


@resgate_router.get("/meus", response_model=list[SolicitacaoResgate])
async def meus_resgates(x_player_token: str | None = Header(default=None)):
    jogador = await obter_jogador_pelo_token(x_player_token)
    docs = await resgates_col.find({"jogador_id": jogador.id}).sort("criado_em", -1).to_list(length=100)
    return [SolicitacaoResgate(**d) for d in docs]


# ── Compra de fichas: fila manual (o dinheiro real é combinado 100% fora do app) ──


@router.get("/compras", response_model=list[SolicitacaoCompra])
async def listar_compras(x_admin_token: str | None = Header(default=None)):
    checar_admin(x_admin_token)
    docs = await compras_col.find().sort("criado_em", -1).to_list(length=500)
    return [SolicitacaoCompra(**d) for d in docs]


@router.post("/compras/{compra_id}/resolver", response_model=SolicitacaoCompra)
async def resolver_compra(
    compra_id: str, dados: ResolverResgate, x_admin_token: str | None = Header(default=None)
):
    """
    Aprovar aqui NÃO processa nenhum pagamento — apenas credita fichas virtuais
    depois que você (admin) já conferiu por fora que recebeu o valor combinado.
    """
    checar_admin(x_admin_token)
    doc = await compras_col.find_one({"id": compra_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Solicitação não encontrada.")
    compra = SolicitacaoCompra(**doc)

    if compra.status != StatusResgate.PENDENTE:
        raise HTTPException(status_code=400, detail="Essa solicitação já foi resolvida.")

    compra.resolvido_em = now_utc()
    compra.observacao_admin = dados.observacao_admin

    if dados.aprovar:
        compra.status = StatusResgate.APROVADO
        jogador_doc = await jogadores_col.find_one({"id": compra.jogador_id})
        if jogador_doc:
            novo_saldo = round(jogador_doc["saldo_fichas"] + compra.valor_desejado, 2)
            await jogadores_col.update_one({"id": compra.jogador_id}, {"$set": {"saldo_fichas": novo_saldo}})
        await transacoes_col.insert_one(
            Transacao(
                jogador_id=compra.jogador_id,
                tipo=TipoTransacao.CREDITO_ADMIN,
                valor=compra.valor_desejado,
                descricao="Compra de fichas virtuais confirmada pelo admin (pagamento tratado fora do app).",
            ).model_dump()
        )
    else:
        compra.status = StatusResgate.NEGADO

    await compras_col.update_one({"id": compra_id}, {"$set": compra.model_dump()})
    return compra


compra_router = APIRouter(prefix="/compras", tags=["compras"])


@compra_router.post("", response_model=SolicitacaoCompra)
async def solicitar_compra(dados: CompraCriar, x_player_token: str | None = Header(default=None)):
    """
    O jogador só registra "eu quero comprar X fichas virtuais" — o combinado de
    pagamento real (valor, forma, comprovante) acontece inteiramente fora do app,
    diretamente entre jogador e administrador.
    """
    jogador = await obter_jogador_pelo_token(x_player_token)

    pendente = await compras_col.find_one(
        {"jogador_id": jogador.id, "status": StatusResgate.PENDENTE.value}
    )
    if pendente:
        raise HTTPException(
            status_code=400,
            detail="Você já tem uma solicitação de compra pendente. Aguarde o administrador.",
        )

    compra = SolicitacaoCompra(
        jogador_id=jogador.id,
        jogador_nome=jogador.nome,
        jogador_email=jogador.email,
        valor_desejado=dados.valor_desejado,
    )
    await compras_col.insert_one(compra.model_dump())
    asyncio.create_task(
        notificar_telegram(
            f"🛒 Novo pedido de COMPRA de fichas\n"
            f"Jogador: {jogador.nome} ({jogador.email})\n"
            f"Quer: {dados.valor_desejado:.2f} fichas virtuais\n"
            f"Combine o pagamento com ele e aprove no painel admin depois de confirmar."
        )
    )
    return compra


@compra_router.get("/minhas", response_model=list[SolicitacaoCompra])
async def minhas_compras(x_player_token: str | None = Header(default=None)):
    jogador = await obter_jogador_pelo_token(x_player_token)
    docs = await compras_col.find({"jogador_id": jogador.id}).sort("criado_em", -1).to_list(length=100)
    return [SolicitacaoCompra(**d) for d in docs]
