"""
Motor de jogo AUTORITATIVO (roda no servidor).

Todos os jogadores — PC ou celular — veem exatamente o mesmo tabuleiro lógico
(COLS x ROWS células). O cliente só desenha o que o servidor manda e envia
comandos de direção; quem decide movimento, colisão, comida e vencedor é este
módulo. Assim ninguém consegue trapacear nem ver uma versão diferente da partida.

Regras:
- Tabuleiro 40x30 com bordas "mágicas" (sair por um lado entra pelo outro).
- Bater em qualquer corpo (próprio ou alheio) elimina. Cabeça contra cabeça elimina os dois.
- Velocidade começa devagar (220 ms/passo) e acelera até 100 ms em 40 s.
- Nitro: 1,8 s de passo duplo, recarga de 6 s.
- Bots são só enfeite (nunca pagam nem entram no pote).
- Fim: sobrou no máximo 1 humano vivo, ou passaram 180 s.
"""
from __future__ import annotations

import random
from collections import deque
from dataclasses import dataclass, field

COLS = 40
ROWS = 30
TICK_INICIAL_MS = 220
TICK_MINIMO_MS = 100
TEMPO_RAMPA_MS = 40_000
NITRO_DURACAO_MS = 1_800
NITRO_COOLDOWN_MS = 6_000
DURACAO_MAX_MS = 180_000
N_COMIDAS = 3
TAMANHO_INICIAL = 3
FILA_MAX_DIRECOES = 2
PROB_BOT_GULOSO = 0.82

# (x, y, dx, dy): cantos do tabuleiro, apontando para o centro
SPAWNS = [
    (4, 4, 1, 0),
    (COLS - 5, ROWS - 5, -1, 0),
    (COLS - 5, 4, -1, 0),
    (4, ROWS - 5, 1, 0),
]
CORES_HUMANOS = ["#10f5a0", "#22e5ff", "#ffc83d", "#ff6bd6"]
CORES_BOTS = ["#7a8aa8", "#8e7cc3", "#c98b5e", "#5fa8a0"]


@dataclass
class Cobra:
    id: str
    nome: str
    cor: str
    bot: bool
    ordem: int
    corpo: list[tuple[int, int]] = field(default_factory=list)  # cabeça no índice 0
    dx: int = 1
    dy: int = 0
    fila: deque = field(default_factory=deque)
    viva: bool = True
    comidas: int = 0
    morte_tick: int = -1
    nitro_fim_ms: int = -1
    nitro_livre_ms: int = 0


class Motor:
    def __init__(self, humanos: list[tuple[str, str]], n_bots: int = 0, rng: random.Random | None = None):
        self.rng = rng or random.Random()
        self.tick = 0
        self.t_ms = 0
        self.cobras: list[Cobra] = []
        self.comidas: list[tuple[int, int]] = []
        self.eventos: list[dict] = []
        self.fim: str | None = None  # None | "ultimo_de_pe" | "tempo"
        self.n_humanos_inicial = len(humanos)

        total = len(humanos) + n_bots
        if total > len(SPAWNS):
            raise ValueError("Jogadores demais para o tabuleiro.")

        for i, (cid, nome) in enumerate(humanos):
            self._criar(cid, nome, i, bot=False)
        for j in range(n_bots):
            self._criar(f"bot{j + 1}", f"Bot {j + 1}", len(humanos) + j, bot=True)
        while len(self.comidas) < N_COMIDAS:
            self._nova_comida()

    # ───────────── criação ─────────────
    def _criar(self, cid: str, nome: str, idx: int, bot: bool):
        x, y, dx, dy = SPAWNS[idx]
        corpo = [((x - dx * k) % COLS, (y - dy * k) % ROWS) for k in range(TAMANHO_INICIAL)]
        cor = (CORES_BOTS if bot else CORES_HUMANOS)[idx % 4]
        self.cobras.append(Cobra(id=cid, nome=nome, cor=cor, bot=bot, ordem=idx, corpo=corpo, dx=dx, dy=dy))

    def _ocupadas(self) -> set[tuple[int, int]]:
        occ: set[tuple[int, int]] = set()
        for c in self.cobras:
            if c.viva:
                occ.update(c.corpo)
        return occ

    def _nova_comida(self):
        occ = self._ocupadas() | set(self.comidas)
        livres = [(x, y) for x in range(COLS) for y in range(ROWS) if (x, y) not in occ]
        if livres:
            self.comidas.append(self.rng.choice(livres))

    def _por_id(self, cid: str) -> Cobra | None:
        return next((c for c in self.cobras if c.id == cid), None)

    # ───────────── entradas dos jogadores ─────────────
    def definir_direcao(self, cid: str, dx: int, dy: int):
        c = self._por_id(cid)
        if c is None or not c.viva or c.bot:
            return
        if (dx, dy) not in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            return
        ref_dx, ref_dy = c.fila[-1] if c.fila else (c.dx, c.dy)
        if (dx, dy) == (ref_dx, ref_dy) or (dx, dy) == (-ref_dx, -ref_dy):
            return  # igual à atual ou reversão imediata
        if len(c.fila) < FILA_MAX_DIRECOES:
            c.fila.append((dx, dy))

    def ativar_nitro(self, cid: str) -> bool:
        c = self._por_id(cid)
        if c is None or not c.viva or c.bot or self.t_ms < c.nitro_livre_ms:
            return False
        c.nitro_fim_ms = self.t_ms + NITRO_DURACAO_MS
        c.nitro_livre_ms = self.t_ms + NITRO_COOLDOWN_MS
        return True

    def matar(self, cid: str, motivo: str = "desistiu"):
        c = self._por_id(cid)
        if c is None or not c.viva:
            return
        self._eliminar(c, motivo)
        self._checar_fim()

    # ───────────── tempo ─────────────
    def tick_ms_atual(self) -> int:
        f = min(1.0, self.t_ms / TEMPO_RAMPA_MS)
        return int(round(TICK_INICIAL_MS + (TICK_MINIMO_MS - TICK_INICIAL_MS) * f))

    # ───────────── passo da simulação ─────────────
    def passo(self) -> list[dict]:
        """Avança um tick. Retorna os eventos gerados (comeu / morreu)."""
        self.eventos = []
        if self.fim:
            return self.eventos
        self.tick += 1
        self.t_ms += self.tick_ms_atual()

        self._mover([c for c in self.cobras if c.viva])
        extras = [c for c in self.cobras if c.viva and not c.bot and self.t_ms < c.nitro_fim_ms]
        if extras:
            self._mover(extras)

        self._checar_fim()
        if not self.fim and self.t_ms >= DURACAO_MAX_MS:
            self.fim = "tempo"
        return self.eventos

    def _escolher_bot(self, c: Cobra):
        occ = self._ocupadas()
        hx, hy = c.corpo[0]
        melhor, melhor_d = None, 10**9
        for d in ((c.dx, c.dy), (c.dy, c.dx), (-c.dy, -c.dx)):  # frente, e os dois lados
            nx, ny = (hx + d[0]) % COLS, (hy + d[1]) % ROWS
            if (nx, ny) in occ:
                continue
            if self.comidas and self.rng.random() < PROB_BOT_GULOSO:
                dist = min(self._dist(nx, ny, fx, fy) for fx, fy in self.comidas)
            else:
                dist = self.rng.randint(0, 50)
            if dist < melhor_d:
                melhor, melhor_d = d, dist
        if melhor is not None and melhor != (c.dx, c.dy):
            c.fila.clear()
            c.fila.append(melhor)

    @staticmethod
    def _dist(ax, ay, bx, by) -> int:
        dx = abs(ax - bx)
        dy = abs(ay - by)
        return min(dx, COLS - dx) + min(dy, ROWS - dy)

    def _mover(self, movem: list[Cobra]):
        if not movem:
            return
        novas_cabecas: dict[str, tuple[int, int]] = {}
        comeu: set[str] = set()
        for c in movem:
            if c.bot:
                self._escolher_bot(c)
            if c.fila:
                c.dx, c.dy = c.fila.popleft()
            hx, hy = c.corpo[0]
            nh = ((hx + c.dx) % COLS, (hy + c.dy) % ROWS)
            novas_cabecas[c.id] = nh
            if nh in self.comidas:
                comeu.add(c.id)

        # aplica movimento (novo corpo)
        for c in movem:
            c.corpo.insert(0, novas_cabecas[c.id])
            if c.id not in comeu:
                c.corpo.pop()

        # colisões avaliadas sobre os corpos já atualizados
        mortos: list[Cobra] = []
        vivos = [c for c in self.cobras if c.viva]
        for c in movem:
            cab = c.corpo[0]
            if cab in c.corpo[1:]:
                mortos.append(c)
                continue
            for o in vivos:
                if o is c:
                    continue
                if cab in o.corpo:  # inclui cabeça contra cabeça
                    mortos.append(c)
                    break

        for c in mortos:
            self._eliminar(c, "bateu")

        # comida (quem comeu e sobreviveu)
        for c in movem:
            if c.id in comeu and c.viva:
                cab = c.corpo[0]
                if cab in self.comidas:
                    self.comidas.remove(cab)
                    c.comidas += 1
                    self.eventos.append({"t": "comeu", "id": c.id, "x": cab[0], "y": cab[1], "bot": c.bot})
        while len(self.comidas) < N_COMIDAS:
            self._nova_comida()

    def _eliminar(self, c: Cobra, motivo: str):
        c.viva = False
        c.morte_tick = self.tick
        cab = c.corpo[0] if c.corpo else (0, 0)
        self.eventos.append({"t": "morreu", "id": c.id, "nome": c.nome, "bot": c.bot, "motivo": motivo, "x": cab[0], "y": cab[1]})
        c.corpo = []
        c.fila.clear()

    def _checar_fim(self):
        if self.fim:
            return
        if self.n_humanos_inicial >= 2:
            vivos_h = sum(1 for c in self.cobras if c.viva and not c.bot)
            if vivos_h <= 1:
                self.fim = "ultimo_de_pe"
        else:
            if not any(c.viva and not c.bot for c in self.cobras):
                self.fim = "ultimo_de_pe"

    # ───────────── resultado ─────────────
    def ranking_humanos(self) -> list[Cobra]:
        """Melhor primeiro: vivo > morreu mais tarde > mais comidas > entrou antes."""
        humanos = [c for c in self.cobras if not c.bot]

        def chave(c: Cobra):
            return (1 if c.viva else 0, 0 if c.viva else c.morte_tick, c.comidas, -c.ordem)

        return sorted(humanos, key=chave, reverse=True)

    # ───────────── estado para o cliente ─────────────
    def estado(self) -> dict:
        return {
            "t": "estado",
            "tick": self.tick,
            "t_ms": self.t_ms,
            "tick_ms": self.tick_ms_atual(),
            "cobras": [
                {
                    "id": c.id,
                    "nome": c.nome,
                    "cor": c.cor,
                    "bot": c.bot,
                    "viva": c.viva,
                    "comidas": c.comidas,
                    "corpo": [list(p) for p in c.corpo],
                    "nitro_cd": max(0, c.nitro_livre_ms - self.t_ms),
                    "nitro_on": self.t_ms < c.nitro_fim_ms and c.viva,
                }
                for c in self.cobras
            ],
            "comidas": [list(p) for p in self.comidas],
            "eventos": self.eventos,
        }
