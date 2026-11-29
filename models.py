"""
Modelos Pydantic v2 do SnakeBet CyberArcade.

IMPORTANTE — ECONOMIA FICTÍCIA:
Todo valor monetário neste sistema é expresso em "Fichas Virtuais" (FV).
Não existe integração com PIX, bancos ou gateways de pagamento reais.
Nenhum saldo aqui representa dinheiro de verdade.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, EmailStr


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> str:
    return str(uuid.uuid4())


# Tolerância para comparações de saldo — evita falso "saldo insuficiente" por
# imprecisão de ponto flutuante acumulada em somas/subtrações repetidas.
EPSILON_SALDO = 0.005


# ────────────────────────────── JOGADOR ──────────────────────────────

class Jogador(BaseModel):
    """Documento interno completo — NUNCA retornar direto numa resposta de API (tem senha_hash)."""

    id: str = Field(default_factory=new_id)
    nome: str  # apelido exibido no jogo
    nome_completo: str
    email: EmailStr
    telefone: str
    senha_hash: str
    token: str = Field(default_factory=new_id)  # token simples de sessão do dispositivo
    saldo_fichas: float = 0.0
    eh_admin: bool = False
    banido: bool = False
    criado_em: datetime = Field(default_factory=now_utc)


class JogadorSessao(BaseModel):
    """O que a API devolve para o dono da própria sessão — sem o hash de senha."""

    id: str
    nome: str
    nome_completo: str
    email: EmailStr
    telefone: str
    token: str
    saldo_fichas: float
    eh_admin: bool
    criado_em: datetime

    @classmethod
    def de_jogador(cls, j: "Jogador") -> "JogadorSessao":
        return cls(**j.model_dump(exclude={"senha_hash", "banido"}))


class JogadorAdmin(BaseModel):
    """O que o painel admin pode ver de cada jogador — sem o hash de senha."""

    id: str
    nome: str
    nome_completo: str
    email: EmailStr
    telefone: str
    saldo_fichas: float
    eh_admin: bool
    banido: bool
    criado_em: datetime

    @classmethod
    def de_jogador(cls, j: "Jogador") -> "JogadorAdmin":
        return cls(**j.model_dump(exclude={"senha_hash", "token"}))


class BanirCriar(BaseModel):
    banir: bool


class JogadorCriar(BaseModel):
    nome: str = Field(min_length=2, max_length=24, description="Apelido exibido no jogo")
    nome_completo: str = Field(min_length=3, max_length=80)
    email: EmailStr
    telefone: str = Field(min_length=8, max_length=20)
    senha: str = Field(min_length=6, max_length=72)


class LoginCriar(BaseModel):
    email: EmailStr
    senha: str


class AlterarSenhaCriar(BaseModel):
    senha_atual: str
    senha_nova: str = Field(min_length=6, max_length=72)


class JogadorPublico(BaseModel):
    id: str
    nome: str
    saldo_fichas: float
    criado_em: datetime


# ────────────────────────────── TRANSAÇÕES ──────────────────────────────

class TipoTransacao(str, Enum):
    CREDITO_ADMIN = "credito_admin"
    ENTRADA_SALA = "entrada_sala"
    PREMIO = "premio"
    TAXA_CASA = "taxa_casa"
    RESGATE_APROVADO = "resgate_aprovado"
    ESTORNO = "estorno"


class Transacao(BaseModel):
    id: str = Field(default_factory=new_id)
    jogador_id: Optional[str] = None  # None quando a transação é só da casa (ex.: taxa)
    tipo: TipoTransacao
    valor: float  # positivo = crédito, negativo = débito
    descricao: str
    sala_pin: Optional[str] = None
    criado_em: datetime = Field(default_factory=now_utc)


# ────────────────────────────── SALAS / MULTIPLAYER DEMO ──────────────────────────────

FAIXAS_ENTRADA = [0.50, 0.80, 1.00, 1.20]
TAXA_CASA_PERCENTUAL = 10.0
VALOR_POR_COMIDA = 0.10
MIN_JOGADORES_REAIS = 2
MAX_JOGADORES_SALA = 4


class StatusSala(str, Enum):
    AGUARDANDO = "aguardando"
    EM_ANDAMENTO = "em_andamento"
    FINALIZADA = "finalizada"


class JogadorNaSala(BaseModel):
    jogador_id: str
    nome: str
    pronto: bool = False
    comidas_comidas: int = 0
    sobreviveu: Optional[bool] = None  # preenchido ao fim da partida
    posicao_final: Optional[int] = None
    premio_recebido: float = 0.0


class ReacaoSala(BaseModel):
    id: str = Field(default_factory=new_id)
    jogador_nome: str
    emoji: str
    criado_em: datetime = Field(default_factory=now_utc)


MAX_REACOES_GUARDADAS = 30


TIMEOUT_CONFIRMACAO_SEGUNDOS = 20  # tempo máximo pra todo mundo confirmar que a tela carregou


class Sala(BaseModel):
    id: str = Field(default_factory=new_id)
    pin: str
    faixa_entrada: float
    jogadores: list[JogadorNaSala] = Field(default_factory=list)
    slots_bots: int = 0  # cobras-bot só de enfeite visual, não entram no pote
    status: StatusSala = StatusSala.AGUARDANDO
    pote: float = 0.0
    taxa_casa_percentual: float = TAXA_CASA_PERCENTUAL
    valor_por_comida: float = VALOR_POR_COMIDA
    vencedor_id: Optional[str] = None
    reacoes: list[ReacaoSala] = Field(default_factory=list)
    criado_em: datetime = Field(default_factory=now_utc)
    iniciada_em: Optional[datetime] = None  # quando o status virou em_andamento
    cancelada: bool = False  # True quando nem todos confirmaram a tempo (fichas devolvidas)
    finalizada_em: Optional[datetime] = None


class SalaCriar(BaseModel):
    faixa_entrada: float

    def validar(self):
        if self.faixa_entrada not in FAIXAS_ENTRADA:
            raise ValueError("Faixa de entrada inválida.")


class ReagirCriar(BaseModel):
    emoji: str = Field(min_length=1, max_length=8)


class SalaPublica(BaseModel):
    pin: str
    faixa_entrada: float
    jogadores: list[JogadorNaSala]
    status: StatusSala
    pote: float
    taxa_casa_percentual: float
    valor_por_comida: float
    projecao_premio: float
    vencedor_id: Optional[str] = None
    reacoes: list[ReacaoSala] = Field(default_factory=list)
    cancelada: bool = False


class ResultadoPartida(BaseModel):
    comidas_comidas: int = Field(ge=0, le=500)
    sobreviveu: bool
    posicao_final: int = Field(ge=1, le=MAX_JOGADORES_SALA)


class EntrarRapidoCriar(BaseModel):
    faixa_entrada: float

    def validar(self):
        if self.faixa_entrada not in FAIXAS_ENTRADA:
            raise ValueError("Faixa de entrada inválida.")


class FaixaEspera(BaseModel):
    faixa_entrada: float
    jogadores_esperando: int
    salas_disponiveis: int


# ────────────────────────────── RESGATE (SAQUE FICTÍCIO) ──────────────────────────────

class StatusResgate(str, Enum):
    PENDENTE = "pendente"
    APROVADO = "aprovado"
    NEGADO = "negado"


class SolicitacaoResgate(BaseModel):
    id: str = Field(default_factory=new_id)
    jogador_id: str
    jogador_nome: str
    jogador_email: Optional[EmailStr] = None
    valor: float
    status: StatusResgate = StatusResgate.PENDENTE
    criado_em: datetime = Field(default_factory=now_utc)
    resolvido_em: Optional[datetime] = None
    observacao_admin: Optional[str] = None


class ResgateCriar(BaseModel):
    valor: float = Field(gt=0)


class SolicitacaoCompra(BaseModel):
    id: str = Field(default_factory=new_id)
    jogador_id: str
    jogador_nome: str
    jogador_email: Optional[EmailStr] = None
    valor_desejado: float
    status: StatusResgate = StatusResgate.PENDENTE  # mesmos 3 estados: pendente/aprovado/negado
    criado_em: datetime = Field(default_factory=now_utc)
    resolvido_em: Optional[datetime] = None
    observacao_admin: Optional[str] = None


class CompraCriar(BaseModel):
    valor_desejado: float = Field(gt=0)


# ────────────────────────────── ADMIN ──────────────────────────────

class AdminLogin(BaseModel):
    email: EmailStr
    senha: str


class CreditoAdmin(BaseModel):
    jogador_id: str
    valor: float = Field(gt=0)
    descricao: str = "Crédito manual do administrador"


class ResolverResgate(BaseModel):
    aprovar: bool
    observacao_admin: Optional[str] = None


class PainelResumo(BaseModel):
    total_jogadores: int
    saldo_casa: float  # é SÓ a taxa arrecadada — o único dinheiro que é "da casa" de verdade
    total_creditado_admin: float
    total_taxas_arrecadadas: float
    total_premios_pagos: float
    total_ja_repassado: float  # soma de todos os resgates já aprovados (já "saiu" pro jogador)
    resgates_pendentes: int
    valor_resgates_pendentes: float  # quanto precisaria repassar AGORA se aprovasse tudo pendente
    compras_pendentes: int
    valor_compras_pendentes: float  # quanto precisaria confirmar ter recebido se aprovasse tudo pendente


# ────────────────────────────── CHAT GLOBAL ──────────────────────────────

MAX_MENSAGENS_CHAT_GLOBAL = 100
LIMITE_MENSAGENS_RETORNADAS = 60


class MensagemChatGlobal(BaseModel):
    id: str = Field(default_factory=new_id)
    nome: str
    mensagem: str
    visitante: bool = False  # True quando quem mandou não tem cadastro
    criado_em: datetime = Field(default_factory=now_utc)


class MensagemChatCriar(BaseModel):
    mensagem: str = Field(min_length=1, max_length=280)
    nome_visitante: Optional[str] = Field(default=None, min_length=2, max_length=24)


# ────────────────────────────── CONFIGURAÇÃO DO JOGO (admin) ──────────────────────────────

TIPOS_AVISO = ("info", "evento", "manutencao")


class ConfigJogo(BaseModel):
    id: str = "config_global"
    valor_por_comida: float = VALOR_POR_COMIDA
    aviso_ativo: bool = False
    aviso_tipo: str = "info"  # "info" | "evento" | "manutencao"
    aviso_mensagem: str = ""
    atualizado_em: datetime = Field(default_factory=now_utc)


class ConfigAtualizar(BaseModel):
    valor_por_comida: Optional[float] = Field(default=None, gt=0, le=5.0)
    aviso_ativo: Optional[bool] = None
    aviso_tipo: Optional[str] = None
    aviso_mensagem: Optional[str] = Field(default=None, max_length=200)

    def validar(self):
        if self.aviso_tipo is not None and self.aviso_tipo not in TIPOS_AVISO:
            raise ValueError("Tipo de aviso inválido.")
