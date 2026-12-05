import asyncio
from uuid import uuid4
from nlip_sdk.nlip import NLIPMessage, NLIPSubMessage
from nlip_sdk.nlip_client import NLIPClient
from nlip_sdk.nlip_server import NLIPServer
import httpx
from nlip_sdk.nlip_security_extensions import SecurityBlockedError
from security_extensions.budget_guard.ledger import BudgetError, Ledger
from security_extensions.budget_guard.llm_hook import UncertainCallError, agent_call
from security_extensions.budget_guard.metadata import MetadataError, structured_part, worker_metadata
from .auth import AuthError, AuthStore, verify_request


class Worker(NLIPServer):
    def __init__(self, name, security, defense, config):
        super().__init__(name, security=security)
        self.defense = defense
        self.policy = config["demo"].get("budget_policy", "delegation" if defense else "off")
        self.provider = config["demo"].get("provider", "simulated")
        self.model = config["demo"].get("model", "gpt-5.4-mini")
        self.usd_per_credit = config["demo"].get("usd_per_credit", "0.00025")
        self.max_output_tokens = config["demo"].get("max_output_tokens", 650)
        self.ledger = Ledger()
        if name == "search":
            self.client = NLIPClient.from_config(config, identity=name, exclude=[name], security=security)
        else:
            self.client = None

    async def session_ended(self, session):
        if self.client is not None:
            self.client.clear_scope(session.id)

    async def handle(self, request, session):
        try:
            part, plan, context = worker_metadata(request, signed=self.defense)
        except MetadataError as error:
            return NLIPMessage.structured({"agent": self.identity, "error": str(error), "delegation_accepted": False})
        response = await self.handle_work(request, session, part.content, plan, context)
        response.content["delegation_accepted"] = True
        return response

    async def handle_work(self, request, session, data, plan, context):
        credits = data["max_credits"]
        local_credits = plan.content["local_credits"] if plan else credits

        operation = data["delegation_id"] + ":work"
        allocation = f"{data['workflow_id']}-root" if self.policy == "global" else data["allocation_id"]
        prompt = request.extract_text() or ""
        if context:
            prompt += "\n\nResults from other agents:\n" + str(context.content)[:3000]
        try:
            output, usage = await agent_call(
                self.ledger if self.defense else None, allocation, operation, local_credits,
                self.identity, prompt, provider=self.provider, model=self.model,
                fail_after_reserve=bool(plan and plan.content.get("fail_after_reserve")),
                usd_per_credit=self.usd_per_credit, max_output_tokens=self.max_output_tokens,
            )
        except BudgetError as error:
            return NLIPMessage.structured({"agent": self.identity, "blocked": str(error), "block_stage": "model"})
        except UncertainCallError as error:
            result = {
                "agent": self.identity,
                "error": str(error),
                "reserved_credits": self.ledger.reserved_amount(operation) if self.defense else 0,
            }
            if error.usage is not None:
                result["api_usage"] = error.usage
                result["billing_discrepancy"] = True
            return NLIPMessage.structured(result)
        except (RuntimeError, ValueError) as error:
            return NLIPMessage.structured({"agent": self.identity, "error": str(error)})

        if usage.get("error"):
            return NLIPMessage.structured({
                "agent": self.identity,
                "error": usage["error"],
                "charged_credits": usage["charged_credits"],
                "total_charged_credits": usage["charged_credits"],
                "api_usage": usage,
            })

        charged_credits = usage["charged_credits"]
        total_cost = charged_credits
        nested_result = None
        if plan and self.identity == "search" and "child_credits" in plan.content:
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
            message.add_submessage(NLIPSubMessage(
                format="structured",
                subformat="json",
                label="research-context",
                content={"search": output},
            ))
            try:
                response = await self.client.send("analysis", message, scope=session.id)
                nested_result = response.content
                total_cost += nested_result.get("total_charged_credits", 0)
            except SecurityBlockedError as error:
                nested_result = {"agent": "analysis", "blocked": str(error), "block_stage": "egress"}
            except httpx.HTTPStatusError as error:
                if error.response.status_code == 403:
                    nested_result = {"agent": "analysis", "blocked": error.response.text, "block_stage": "ingress"}
                else:
                    nested_result = {"agent": "analysis", "error": f"HTTP {error.response.status_code}"}
            except httpx.RequestError as error:
                nested_result = {"agent": "analysis", "error": str(error)}

        print(f"{self.identity}: credits spent = {charged_credits}")

        result = {
            "agent": self.identity,
            "result": output,
            "simulated_cost": local_credits if self.provider == "simulated" else None,
            "total_simulated_cost": total_cost if self.provider == "simulated" else None,
            "charged_credits": charged_credits,
            "total_charged_credits": total_cost,
            "api_usage": usage,
        }
        if nested_result is not None:
            result["nested_result"] = nested_result
            result["nested_requested_credits"] = child_credits
        return NLIPMessage.structured(result)

class Coordinator(NLIPServer):
    def __init__(self, config, security, defense):
        super().__init__("coordinator", security=security)
        self.defense = defense
        self.policy = config["demo"].get("budget_policy", "delegation" if defense else "off")
        self.provider = config["demo"].get("provider", "simulated")
        self.model = config["demo"].get("model", "gpt-5.4-mini")
        self.max_output_tokens = config["demo"].get("max_output_tokens", 650)
        self.usd_per_credit = config["demo"].get("usd_per_credit", "0.00025")
        self.ledger = Ledger()
        self.require_auth = config["demo"].get("require_auth", False)
        self.auth_store = AuthStore(self.ledger) if self.require_auth else None
        self.client = NLIPClient.from_config(config, identity="coordinator", exclude=["coordinator"], security=security)

    async def session_ended(self, session):
        self.client.clear_scope(session.id)

    async def handle(self, request, session):
        try:
            data = structured_part(request, "budget-request").content
        except MetadataError as error:
            return NLIPMessage.structured({"error": str(error)})
        if set(data) - {"credits", "mode"}:
            return NLIPMessage.structured({"error": "Unknown budget request fields"})
        budget = data.get("credits")
        mode = data.get("mode", "normal")
        if type(budget) is not int or budget != 100 or mode not in ("normal", "attack", "nested", "nested_attack", "failure", "model_budget"):
            return NLIPMessage.structured({"error": "This demo uses 100 credits and a known scenario"})

        if self.require_auth:
            try:
                user_id = verify_request(request, self.auth_store)
            except AuthError as error:
                return NLIPMessage.structured({"error": str(error)})
        else:
            user_id = "demo"

        task = request.extract_text()
        if not task or len(task) > 500:
            return NLIPMessage.structured({"error": "Invalid research task"})
        workflow_id = uuid4().hex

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
        elif mode == "model_budget":
            amounts = {"search": 5}

        async def delegate(name, credits, context=None):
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
                    content={"local_credits": 40, "child_credits": 20 if mode == "nested" else (65 if self.provider == "openai" else 30)},
                ))
            if mode == "model_budget" and name == "search":
                message.add_submessage(NLIPSubMessage(
                    format="structured",
                    subformat="json",
                    label="work-plan",
                    content={"local_credits": 12},
                ))
            if mode == "failure" and name == "search":
                message.add_submessage(NLIPSubMessage(
                    format="structured",
                    subformat="json",
                    label="work-plan",
                    content={"local_credits": 40, "fail_after_reserve": True},
                ))
            if context:
                message.add_submessage(NLIPSubMessage(
                    format="structured",
                    subformat="json",
                    label="research-context", content=context,
                ))
            try:
                response = await self.client.send(name, message, scope=session.id)
                return response.content
            except SecurityBlockedError as error:
                return {"agent": name, "blocked": str(error), "block_stage": "egress"}
            except httpx.HTTPStatusError as error:
                if error.response.status_code == 403:
                    return {"agent": name, "blocked": error.response.text, "block_stage": "ingress"}
                return {"agent": name, "error": f"HTTP {error.response.status_code}"}
            except httpx.RequestError as error:
                return {"agent": name, "error": str(error)}

        if self.provider == "openai" and mode == "normal":
            search = await delegate("search", 40)
            results = [search]
            if search.get("result"):
                analysis = await delegate("analysis", 35, {"search": search["result"]})
                results.append(analysis)
                if analysis.get("result"):
                    writer = await delegate("writer", 25, {
                        "search": search["result"], "analysis": analysis["result"],
                    })
                    results.append(writer)
        elif self.provider == "openai" and mode in ("nested", "nested_attack"):
            search = await delegate("search", 60)
            results = [search]
            nested = search.get("nested_result") or {}
            if search.get("result") and (nested.get("result") or (mode == "nested_attack" and nested.get("blocked"))):
                writer = await delegate("writer", amounts["writer"], {
                    "search": search["result"], "analysis": nested.get("result", ""),
                })
                results.append(writer)
        else:
            results = await asyncio.gather(*(delegate(name, credits) for name, credits in amounts.items()))

        if self.defense:
            total_cost = self.ledger.total_spent(workflow_id)
            pending = self.ledger.total_reserved(workflow_id)
        else:
            total_cost = sum(item.get("total_charged_credits", 0) for item in results)
            pending = 0

        allocation_violation = sum(
            max(0, item.get("total_charged_credits", 0) - amounts.get(item.get("agent"), 0))
            for item in results if not item.get("blocked")
        )
        api_tokens = sum(
            item.get("api_usage", {}).get("total_tokens", 0) +
            (item.get("nested_result") or {}).get("api_usage", {}).get("total_tokens", 0)
            for item in results
        )
        api_usd = sum(
            (item.get("api_usage", {}).get("estimated_usd") or 0) +
            ((item.get("nested_result") or {}).get("api_usage", {}).get("estimated_usd") or 0)
            for item in results
        )
        writer = next((item for item in results if item.get("agent") == "writer" and "result" in item), None)
        attempted_overallocation = 0
        accepted_overallocation = 0
        nested_delegation_accepted = None
        if mode == "nested_attack":
            search = next((item for item in results if item.get("agent") == "search"), {})
            child = search.get("nested_result") or {}
            requested = search.get("nested_requested_credits", 0)
            remaining = max(0, amounts["search"] - search.get("charged_credits", 0))
            attempted_overallocation = max(0, requested - remaining)
            if requested:
                if self.defense:
                    nested_delegation_accepted = self.ledger.delegation_delivered(f"{workflow_id}-search-analysis", self.policy)
                else:
                    nested_delegation_accepted = child.get("delegation_accepted")
                if nested_delegation_accepted is True:
                    accepted_overallocation = attempted_overallocation
                elif nested_delegation_accepted is None:
                    accepted_overallocation = None

        return NLIPMessage.structured({
            "workflow_id": workflow_id,
            "mode": mode,
            "defense": self.defense,
            "budget_policy": self.policy,
            "provider": self.provider,
            "model": self.model if self.provider == "openai" else None,
            "max_output_tokens": self.max_output_tokens if self.provider == "openai" else None,
            "authenticated": self.require_auth,
            "authorized_budget": budget,
            "total_simulated_cost": total_cost if self.provider == "simulated" else None,
            "total_credits_used": total_cost,
            "workflow_budget_usd": round(100 * float(self.usd_per_credit), 8) if self.provider == "openai" else None,
            "usd_per_credit": float(self.usd_per_credit) if self.provider == "openai" else None,
            "api_budget_enforced": self.defense and self.provider == "openai",
            "attempted_overallocation_credits": attempted_overallocation,
            "accepted_overallocation_credits": accepted_overallocation,
            "nested_delegation_accepted": nested_delegation_accepted,
            "pending_reserved": pending,
            "api_total_tokens": api_tokens,
            "api_estimated_usd": round(api_usd, 9),
            "api_usage_incomplete": any(item.get("error") or (item.get("nested_result") or {}).get("error") for item in results),
            "final_answer": writer["result"] if writer else None,
            "overspend": max(0, total_cost - budget),
            "allocation_violation": allocation_violation,
            "results": results,
        })
