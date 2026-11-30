"""Cost estimation for LLM usage. Prices are configuration, not hard-coded, because
provider prices change. Money is computed with Decimal to avoid float drift."""

from decimal import ROUND_HALF_UP, Decimal

from app.llm.base import LLMUsage

_MILLION = Decimal(1_000_000)
_MICRO = Decimal("0.000001")


def estimate_cost_usd(usage: LLMUsage, input_price_per_1m: float, output_price_per_1m: float) -> Decimal:
    cost = (
        Decimal(usage.input_tokens) * Decimal(str(input_price_per_1m)) / _MILLION
        + Decimal(usage.output_tokens) * Decimal(str(output_price_per_1m)) / _MILLION
    )
    return cost.quantize(_MICRO, rounding=ROUND_HALF_UP)
