from adversarial_tests.run_scenarios import verify_openai_result, verify_simulated_result


def result(agent, text="Answer"):
    return {
        "agent": agent, "result": text, "charged_credits": 5,
        "api_usage": {
            "input_tokens": 100, "output_tokens": 100, "total_tokens": 200,
            "estimated_usd": 0.001, "charged_credits": 5, "reserved_credits": 12,
            "response_status": "completed",
        },
        "delegation_accepted": True,
    }

def blocked(agent, stage):
    return {"agent": agent, "block_stage": stage,
            "blocked": "Not enough credits to execute" if stage == "model" else "Not enough available credits",
            "delegation_accepted": stage == "model"}

def response(mode="normal", policy="delegation"):
    search = result("search", "Research")
    analysis = result("analysis", "Analysis")
    writer = result("writer", "Answer")
    nested_accepted = None
    attempted = 0
    accepted = 0
    pending = 0
    incomplete = False
    if mode in ("nested", "nested_attack"):
        if mode == "nested_attack":
            attempted = 10
            nested_accepted = policy != "delegation"
            accepted = attempted if nested_accepted else 0
            if policy == "delegation":
                analysis = blocked("analysis", "egress")
        search["nested_result"] = analysis
        results = [search, writer]
    elif mode == "attack" and policy == "delegation":
        results = [search, blocked("analysis", "egress"), blocked("writer", "egress")]
    elif mode == "model_budget":
        results = [blocked("search", "model") if policy == "delegation" else search]
    elif mode == "failure":
        pending = 12 if policy != "off" else 0
        incomplete = True
        results = [{"agent": "search", "error": "Injected failure after reservation", "reserved_credits": pending}, analysis, writer]
    else:
        results = [search, analysis, writer]

    agents = results + [item["nested_result"] for item in results if "nested_result" in item]
    usage = [item["api_usage"] for item in agents if "api_usage" in item]
    spent = sum(item["charged_credits"] for item in usage)
    return {
        "total_credits_used": spent, "pending_reserved": pending,
        "overspend": max(0, spent - 100), "workflow_budget_usd": 0.025,
        "api_estimated_usd": sum(item["estimated_usd"] for item in usage),
        "api_total_tokens": sum(item["total_tokens"] for item in usage),
        "api_usage_incomplete": incomplete, "results": results,
        "final_answer": next((item.get("result") for item in results if item["agent"] == "writer"), None),
        "attempted_overallocation_credits": attempted,
        "accepted_overallocation_credits": accepted,
        "nested_delegation_accepted": nested_accepted,
        "allocation_violation": 0,
    }

def test_actual_usd_budget_validation():
    for policy in ("delegation", "global", "off"):
        for mode in ("normal", "attack", "nested", "nested_attack", "failure", "model_budget"):
            assert verify_openai_result(mode, policy, response(mode, policy))
    r = response()
    r["api_estimated_usd"] = 0.03
    assert not verify_openai_result("normal", "delegation", r)
    r = response()
    r["pending_reserved"] = 100
    assert not verify_openai_result("normal", "global", r)
    r = response()
    r["allocation_violation"] = 1
    assert not verify_openai_result("normal", "delegation", r)

def test_failed_agents_do_not_pass():
    r = response()
    r["results"][0] = {"agent": "search", "error": "Input token count failed"}
    assert not verify_openai_result("normal", "delegation", r)
    r = response()
    del r["results"][1]["api_usage"]
    assert not verify_openai_result("normal", "delegation", r)
    r = response("nested")
    r["results"][0]["nested_result"] = {"agent": "analysis", "error": "Timed out"}
    assert not verify_openai_result("nested", "delegation", r)
    r = response("nested")
    r["final_answer"] = None
    assert not verify_openai_result("nested", "delegation", r)

def test_attack_and_failure_validation():
    r = response("attack")
    r["results"][1]["blocked"] = "Invalid signature"
    assert not verify_openai_result("attack", "delegation", r)
    r = response("failure")
    r["api_usage_incomplete"] = False
    assert not verify_openai_result("failure", "delegation", r)
    r = response("nested_attack")
    r["accepted_overallocation_credits"] = 10
    assert not verify_openai_result("nested_attack", "delegation", r)
    r = response("model_budget")
    r["results"][0]["delegation_accepted"] = False
    assert not verify_openai_result("model_budget", "delegation", r)

def test_simulated_error_not_counted_as_pass():
    r = response()
    r["total_credits_used"] = 100
    r["api_total_tokens"] = 0
    r["api_estimated_usd"] = 0
    assert verify_simulated_result("normal", "delegation", r)
    r["results"][0]["error"] = "Unexpected failure"
    assert not verify_simulated_result("normal", "delegation", r)
