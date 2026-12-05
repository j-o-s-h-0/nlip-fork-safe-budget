import asyncio
import os
import sqlite3
from .ledger import BudgetError
from decimal import Decimal, ROUND_CEILING

# Prices as of December 2026.
PRICES = {"gpt-5.4-mini": (Decimal("0.75"), Decimal("0.075"), Decimal("4.50"))}
DEFAULT_USD_PER_CREDIT = "0.00025"
MAX_OUTPUT_TOKENS = 650

INSTRUCTIONS = {
    "search": "You are the research agent. Identify useful evidence, explanations, and questions for the user's topic. Use only your general knowledge. Do not invent citations or claim to have searched the web. Keep your response under 200 words.",
    "analysis": "You are the analysis agent. Examine the research provided, distinguish well-supported points from uncertainties, and identify tradeoffs. Keep your response under 200 words.",
    "writer": "You are the writing agent. Combine the research and analysis into a clear, useful answer. Do not invent sources. Keep your response under 250 words.",
}


class UncertainCallError(Exception):
    def __init__(self, message, usage=None):
        super().__init__(message)
        self.usage = usage


def billing_error(ledger, operation, usage, reason):
    try:
        ledger.record_billing_discrepancy(operation, usage, reason)
    except (BudgetError, sqlite3.Error) as error:
        reason += f"; could not save billing discrepancy: {type(error).__name__}"
    return UncertainCallError(reason, usage)

def token_cost(input_tokens, output_tokens, model="gpt-5.4-mini", cached_tokens=0):
    if model not in PRICES:
        raise ValueError("No verified token prices for this model")
    if min(input_tokens, output_tokens, cached_tokens) < 0 or cached_tokens > input_tokens:
        raise ValueError("Invalid token usage")
    input_rate, cached_rate, output_rate = PRICES[model]
    return (
        (input_tokens - cached_tokens) * input_rate +
        cached_tokens * cached_rate + output_tokens * output_rate
    ) / Decimal(1000000)

def usd_to_credits(amount_usd, usd_per_credit):
    unit = Decimal(str(usd_per_credit))
    if unit <= 0:
        raise ValueError("usd_per_credit must be positive")
    return int((Decimal(amount_usd) / unit).to_integral_value(rounding=ROUND_CEILING))

async def agent_call(ledger, allocation, operation, credits, agent, prompt, provider="simulated", model="gpt-5.4-mini", fail_after_reserve=False, usd_per_credit=DEFAULT_USD_PER_CREDIT, max_output_tokens=MAX_OUTPUT_TOKENS):
    if provider not in ("simulated", "openai"):
        raise ValueError("Unknown agent provider")

    if provider == "simulated":
        if ledger is not None:
            ledger.reserve(allocation, operation, credits)
        if fail_after_reserve:
            raise UncertainCallError("Injected failure after reservation")
        await asyncio.sleep(0.2)
        result = f"Simulated {agent} output for: {prompt[:180]}"
        usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "estimated_usd": 0, "charged_credits": credits, "reserved_credits": credits if ledger else 0}
        if ledger is not None:
            ledger.settle(operation, credits)
        return result, usage

    if model not in PRICES:
        raise ValueError("No verified token prices for this model")
    if not os.environ.get("OPENAI_API_KEY"):
        raise RuntimeError("Set OPENAI_API_KEY before using the OpenAI provider")
    if type(max_output_tokens) is not int or max_output_tokens < 1:
        raise ValueError("max_output_tokens must be a positive integer")

    from openai import AsyncOpenAI
    client = AsyncOpenAI(max_retries=0, timeout=45.0)
    reserved_credits = 0
    try:
        try:
            count = await client.responses.input_tokens.count(
                model=model, instructions=INSTRUCTIONS[agent], input=prompt,
            )
        except Exception as error:
            raise RuntimeError(f"Could not count input tokens: {type(error).__name__}") from error

        counted_tokens = count.input_tokens
        if type(counted_tokens) is not int or counted_tokens < 0:
            raise RuntimeError("Input token counter returned an invalid count")
        buffer = max(32, (counted_tokens + 19) // 20)  # at least 5% plus small-token allowance
        reserved_input = counted_tokens + buffer
        maximum_usd = token_cost(reserved_input, max_output_tokens, model)
        maximum_credits = usd_to_credits(maximum_usd, usd_per_credit)

        if ledger is not None:
            ledger.reserve(allocation, operation, maximum_credits)
            reserved_credits = maximum_credits

        if fail_after_reserve:
            raise UncertainCallError("Injected failure after reservation")

        try:
            response = await client.responses.create(
                model=model,
                instructions=INSTRUCTIONS[agent],
                input=prompt,
                max_output_tokens=max_output_tokens,
                service_tier="default",
                store=False,
            )
        except Exception as error:
            raise UncertainCallError(f"OpenAI request failed: {type(error).__name__}") from error

        api_usage = response.usage
        if api_usage is None or api_usage.input_tokens is None or api_usage.output_tokens is None:
            raise UncertainCallError("OpenAI returned no usable billing information")
        input_tokens = api_usage.input_tokens
        output_tokens = api_usage.output_tokens
        details = getattr(api_usage, "input_tokens_details", None)
        cached_tokens = getattr(details, "cached_tokens", 0) if details is not None else 0
        cached_tokens = cached_tokens or 0
        actual_usd = token_cost(input_tokens, output_tokens, model, cached_tokens)
        actual_credits = usd_to_credits(actual_usd, usd_per_credit)

        status = getattr(response, "status", "completed")
        output = (response.output_text or "").strip()
        usage = {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cached_input_tokens": cached_tokens,
            "total_tokens": api_usage.total_tokens,
            "estimated_usd": float(actual_usd),
            "max_reserved_usd": float(maximum_usd),
            "reserved_credits": reserved_credits,
            "charged_credits": actual_credits,
            "response_status": status,
            "response_id": getattr(response, "id", None),
        }
        if ledger is not None:
            if input_tokens > reserved_input or output_tokens > max_output_tokens or actual_credits > maximum_credits:
                raise billing_error(ledger, operation, usage, "OpenAI usage exceeded the preflight reservation; external reconciliation required")
            try:
                ledger.settle(operation, actual_credits)
            except (BudgetError, sqlite3.Error) as error:
                raise billing_error(ledger, operation, usage, f"Could not settle OpenAI usage: {error}") from error

        if status != "completed":
            usage["error"] = f"OpenAI response status: {status}"
        elif not output:
            usage["error"] = "OpenAI returned no text"
        return output, usage
    finally:
        await client.close()
