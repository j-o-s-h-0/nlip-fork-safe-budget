import asyncio
from uuid import uuid4
from nlip_sdk.nlip import NLIPMessage, NLIPSubMessage
from nlip_sdk.nlip_client import NLIPClient
from nlip_sdk.nlip_server import NLIPServer
import httpx
from nlip_sdk.nlip_security_extensions import SecurityBlockedError
from security_extensions.budget_guard.cost_hook import simulated_call
from security_extensions.budget_guard.ledger import Ledger
from .auth import AuthError, AuthStore, verify_request


class Worker(NLIPServer):
    def __init__(self, name, security, defense, config):
        super().__init__(name, security=security)
        self.defense = defense
        self.ledger = Ledger()
        if name == "search":
            self.client = NLIPClient.from_config(config, identity=name, exclude=[name], security=security)
        else:
            self.client = None

    async def handle(self, request, session):
        data = request.find_labeled_submessage("budget-delegation").content
        credits = data["max_credits"]
        plan = request.find_labeled_submessage("work-plan")
        local_credits = plan.content["local_credits"] if plan else credits

        if self.defense:
            operation = data["delegation_id"] + ":work"
            await simulated_call(self.ledger, data["allocation_id"], operation, local_credits)
        else:
            await asyncio.sleep(0.2) # placeholder for real action

        total_cost = local_credits
        nested_result = None
        if plan and self.identity == "search":
            child_credits = plan.content["child_credits"]
            message = NLIPMessage.text(f"analysis task: {request.extract_text()}")
            message.add_submessage(NLIPSubMessage(
                format="structured",
                subformat="json",
                label="budget-delegation",
                content={
                    "workflow_id": data["workflow_id"],
                    "delegation_id": data["delegation_id"] + "-analysis",
                    "parent_allocation_id": data["allocation_id"],
                    "allocation_id": data["allocation_id"] + "-analysis",
                    "max_credits": child_credits,
                },
            ))
            try:
                response = await self.client.send("analysis", message, scope=session.id)
                nested_result = response.content
                total_cost += nested_result.get("total_simulated_cost", nested_result.get("simulated_cost", 0))
            except SecurityBlockedError as error:
                nested_result = {"agent": "analysis", "blocked": str(error)}
            except httpx.HTTPStatusError as error:
                if error.response.status_code == 403:
                    nested_result = {"agent": "analysis", "blocked": error.response.text}
                else:
                    raise

        print(f"{self.identity}: simulated cost = {local_credits}")

        result = {
            "agent": self.identity,
            "result": f"Processed: {request.extract_text()}",
            "simulated_cost": local_credits,
            "total_simulated_cost": total_cost,
        }
        if nested_result is not None:
            result["nested_result"] = nested_result
        return NLIPMessage.structured(result)

class Coordinator(NLIPServer):
    def __init__(self, config, security, defense):
        super().__init__("coordinator", security=security)
        self.defense = defense
        self.ledger = Ledger()
        self.require_auth = config["demo"].get("require_auth", False)
        self.auth_store = AuthStore(self.ledger) if self.require_auth else None
        self.client = NLIPClient.from_config(config, identity="coordinator", exclude=["coordinator"], security=security)

    async def handle(self, request, session):
        part = request.find_labeled_submessage("budget-request")
        if part is None or not isinstance(part.content, dict):
            return NLIPMessage.structured({"error": "Missing budget request"})
        data = part.content
        budget = data.get("credits")
        mode = data.get("mode", "normal")
        if budget != 100 or mode not in ("normal", "attack", "nested", "nested_attack"):
            return NLIPMessage.structured({"error": "This demo uses 100 credits and a known scenario"})

        if self.require_auth:
            try:
                user_id = verify_request(request, self.auth_store)
            except AuthError as error:
                return NLIPMessage.structured({"error": str(error)})
        else:
            user_id = "demo"

        task = request.extract_text()
        workflow_id = uuid4().hex[:12]

        if self.defense:
            self.ledger.create_root(workflow_id, budget)
            if self.require_auth:
                self.auth_store.record_workflow(workflow_id, user_id)

        amounts = {"search": 40, "analysis": 35, "writer": 25}
        if mode == "attack":
            amounts = {name: budget for name in amounts}
        elif mode == "nested":
            amounts = {"search": 60, "writer": 40}
        elif mode == "nested_attack":
            amounts = {"search": 60, "writer": 20}

        async def delegate(name, credits):
            message = NLIPMessage.text(f"{name} task: {task}")
            message.add_submessage(NLIPSubMessage(
                format="structured",
                subformat="json",
                label="budget-delegation",
                content={
                    "workflow_id": workflow_id,
                    "delegation_id": f"{workflow_id}-{name}",
                    "parent_allocation_id": f"{workflow_id}-root",
                    "allocation_id": f"{workflow_id}-{name}",
                    "max_credits": credits,
                },
            ))
            if mode in ("nested", "nested_attack") and name == "search":
                message.add_submessage(NLIPSubMessage(
                    format="structured",
                    subformat="json",
                    label="work-plan",
                    content={"local_credits": 40, "child_credits": 20 if mode == "nested" else 30},
                ))
            try:
                response = await self.client.send(name, message, scope=session.id)
                return response.content
            except SecurityBlockedError as error:
                return {"agent": name, "blocked": str(error)}
            except httpx.HTTPStatusError as error:
                if error.response.status_code == 403:
                    return {"agent": name, "blocked": error.response.text}
                else:
                    raise

        results = await asyncio.gather(*(delegate(name, credits) for name, credits in amounts.items()))
        if self.defense:
            total_cost = self.ledger.total_spent(workflow_id)
        else:
            total_cost = sum(item.get("total_simulated_cost", item.get("simulated_cost", 0)) for item in results)

        allocation_violation = sum(
            max(0, item.get("total_simulated_cost", item.get("simulated_cost", 0)) - amounts.get(item.get("agent"), 0))
            for item in results if not item.get("blocked")
        )
       
        return NLIPMessage.structured({
            "workflow_id": workflow_id,
            "mode": mode,
            "defense": self.defense,
            "authenticated": self.require_auth,
            "authorized_budget": budget,
            "total_simulated_cost": total_cost,
            "overspend": max(0, total_cost - budget),
            "allocation_violation": allocation_violation,
            "results": results,
        })
