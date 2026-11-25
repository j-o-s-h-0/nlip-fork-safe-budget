import asyncio


async def simulated_call(ledger, allocation, operation, credits):
    ledger.reserve(allocation, operation, credits)
    await asyncio.sleep(0.2) # placeholder for real action
    ledger.settle(operation, credits)
    return credits
