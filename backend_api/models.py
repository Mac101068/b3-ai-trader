"""Modelos Pydantic compartilhados pela API do trader."""

from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

# Ativos monitorados no momento (nomes exatamente como aparecem no MT5).
ATIVOS_MONITORADOS = ("USTEC", "USDBRL", "BTCUSD")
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
    if chave not in ATIVOS_MONITORADOS:
        raise ValueError(
            f"ativo {valor!r} nao monitorado; use um de {list(ATIVOS_MONITORADOS)}"
        )
    return chave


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


class ComandoControle(BaseModel):
    """Comando publicado no canal de comandos.

    O campo ``acao`` segue o contrato acordado com o executor
    (por exemplo ``ATUALIZAR_CONFIGURACAO`` ou ``ZERAR_E_BLOQUEAR``).
    """

    acao: Literal["ATUALIZAR_CONFIGURACAO", "ZERAR_E_BLOQUEAR"]
    origem: str = "backend_api"
    configuracao: Optional[ConfiguracaoRisco] = None
