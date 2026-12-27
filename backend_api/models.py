"""Modelos Pydantic compartilhados pela API do trader."""

from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

# Ativos monitorados no momento (nomes exatamente como aparecem no MT5).
ATIVOS_MONITORADOS = ("USTEC", "US500", "USDJPY", "BTCUSD")
ALIASES_ATIVOS = {
    "USTEC100": "USTEC",
    "USTEC 100": "USTEC",
    "US100": "USTEC",
    "NAS100": "USTEC",
    "USDBRL=X": "USDBRL",
    "BITCOIN": "BTCUSD",
    "BTC": "BTCUSD",
    "BTCUSDT": "BTCUSD",
    "BTCUSDM": "BTCUSD",
    "MBTUSD": "BTCUSD",
    "XBTUSD": "BTCUSD",
}


def normalizar_simbolo(valor: str) -> str:
    """Canoniza o nome do simbolo e recusa ativos fora da lista monitorada."""
    chave = valor.strip().upper()
    chave = ALIASES_ATIVOS.get(chave, chave)
    if not chave:
        raise ValueError("ativo vazio")
    return chave


class ParametrosAtivo(BaseModel):
    """Stop, alvo e cooldown individuais de um ativo."""

    stop_loss_pct: float = Field(gt=0, le=100, description="Stop loss em percentual")
    take_profit_pct: float = Field(gt=0, le=1000, description="Take profit em percentual")
    cooldown_s: float = Field(default=120.0, ge=0, le=86400, description="Espera mínima entre entradas do ativo, em segundos")
    lote: float = Field(default=1.0, gt=0, le=100, description="Tamanho do lote MT5 para este ativo")


class ConfiguracaoRisco(BaseModel):
    """Parâmetros de risco enviados pelo dashboard."""

    capital_total: float = Field(gt=0, description="Capital total disponível para operar")
    risco_por_operacao_pct: float = Field(
        gt=0, le=100, description="Percentual do capital arriscado por operação"
    )
    stop_loss_pct: float = Field(gt=0, le=100, description="Stop loss em percentual")
    take_profit_pct: float = Field(gt=0, le=1000, description="Take profit em percentual")
    ativo: str = Field(
        default="USTEC",
        min_length=1,
        description="Ativo alvo: USTEC (US Tech 100), USDBRL ou BTCUSD (Bitcoin, 24h)",
    )
    max_posicoes_abertas: int = Field(default=1, ge=1, description="Máximo de posições simultâneas")
    operar: bool = Field(default=False, description="Habilita a execução automática")
    ativos: list[str] = Field(
        default_factory=list,
        description="Ativos autorizados a operar; vazio = apenas o campo ativo",
    )
    stop_financeiro_usd: float = Field(
        default=0.0,
        ge=0,
        description="Fecha a operação quando o ganho em USD atingir este valor (0 desliga)",
    )
    conta_demo: Optional[int] = Field(
        default=None,
        ge=0,
        description="Número da conta demo MT5 autorizada",
    )
    parametros_ativos: dict[str, ParametrosAtivo] = Field(
        default_factory=dict,
        description="Stop, alvo e cooldown por ativo; sobrescreve os percentuais globais",
    )

    @field_validator("ativo", mode="before")
    @classmethod
    def normalizar_ativo(cls, valor: object) -> object:
        """Aceita variações do nome do símbolo e restringe aos ativos monitorados."""
        if not isinstance(valor, str):
            return valor
        return normalizar_simbolo(valor)

    @field_validator("ativos", mode="before")
    @classmethod
    def normalizar_lista_de_ativos(cls, valor: object) -> object:
        """Aceita string única ou lista e canoniza cada símbolo."""
        if valor is None:
            return []
        if isinstance(valor, str):
            valor = [valor]
        if not isinstance(valor, (list, tuple)):
            return valor
        ativos: list[str] = []
        for item in valor:
            simbolo = normalizar_simbolo(str(item))
            if simbolo not in ativos:
                ativos.append(simbolo)
        return ativos

    @field_validator("parametros_ativos", mode="before")
    @classmethod
    def normalizar_parametros_ativos(cls, valor: object) -> object:
        if valor is None:
            return {}
        if not isinstance(valor, dict):
            return valor
        normalizado: dict[str, object] = {}
        for chave, item in valor.items():
            normalizado[normalizar_simbolo(str(chave))] = item
        return normalizado


class SegurancaUSDAtivo(BaseModel):
    """Trailing stop e break-even em USD para um ativo (MACD e Giro Hedge)."""

    break_even_usd: float = Field(
        default=5.0, ge=0, le=1000000, description="Lucro maximo em USD que ativa o break-even"
    )
    trailing_gatilho_usd: float = Field(
        default=10.0, ge=0, le=1000000, description="Lucro maximo em USD que ativa o trailing stop"
    )
    trailing_distancia_usd: float = Field(
        default=5.0, gt=0, le=1000000, description="Distancia em USD entre o pico e o piso do trailing"
    )


class ControleAtivo(BaseModel):
    """Pedido do operador para um ativo: play, pause ou zerar."""

    ativo: str = Field(min_length=1)
    acao: Literal["play", "pause", "zerar"]

    @field_validator("ativo", mode="before")
    @classmethod
    def normalizar_ativo(cls, valor: object) -> object:
        if not isinstance(valor, str):
            return valor
        return normalizar_simbolo(valor)


class ConfiguracaoRenkoAtivo(BaseModel):
    """Tamanho individual do bloco Renko por ativo (em unidade de preco)."""

    ativo: str = Field(min_length=1)
    brick_size: float = Field(gt=0, description="Tamanho do bloco Renko em preco do ativo")

    @field_validator("ativo", mode="before")
    @classmethod
    def normalizar_ativo(cls, valor: object) -> object:
        if not isinstance(valor, str):
            return valor
        return normalizar_simbolo(valor)


class ComandoControle(BaseModel):
    """Comando publicado no canal de comandos.

    O campo ``acao`` segue o contrato acordado com o executor
    (por exemplo ``ATUALIZAR_CONFIGURACAO`` ou ``ZERAR_E_BLOQUEAR``).
    """

    acao: Literal[
        "ATUALIZAR_CONFIGURACAO",
        "ATUALIZAR_RENKO",
        "ZERAR_E_BLOQUEAR",
        "DESBLOQUEAR",
        "CONTROLE_ATIVO",
        "ZERAR_ATIVO",
        "REINICIAR_EXECUTOR",
    ]
    origem: str = "backend_api"
    configuracao: Optional[ConfiguracaoRisco] = None
    ativo: Optional[str] = None
    controle: Optional[Literal["PLAY", "PAUSE"]] = None
    brick_size: Optional[float] = None
