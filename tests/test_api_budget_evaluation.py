from adversarial_tests.run_scenarios import verify_openai_result


def result(agent, text="Answer"):
    return {"agent": agent, "result": text}

def response(mode="normal", spent=25, reserved=0, blocked=False):
    search = result("search", "Research")
    analysis = result("analysis", "Analysis")
    writer = result("writer", "Answer")
    if mode in ("nested", "nested_attack"):
        search["nested_result"] = {"agent": "analysis", "blocked": "Not enough available credits"} if blocked else analysis
        search["nested_requested_credits"] = 65
        results = [search, writer]
    else:
        results = [search, analysis, writer]
    return {
        "total_credits_used": spent, "pending_reserved": reserved,
        "overspend": max(0, spent - 100), "workflow_budget_usd": 0.025,
        "api_estimated_usd": 0.004, "api_usage_incomplete": False,
        "results": results, "final_answer": "Answer",
        "attempted_overallocation_credits": 10,
        "accepted_overallocation_credits": 0 if blocked else 5,
    }

def test_actual_usd_budget_validation():
    assert verify_openai_result("normal", "delegation", response())
    assert verify_openai_result("nested_attack", "delegation", response("nested_attack", blocked=True))
    assert not verify_openai_result("nested_attack", "delegation", response("nested_attack"))
    assert not verify_openai_result("normal", "global", response(spent=100, reserved=10))
    r = response()
    r["api_estimated_usd"] = 0.03
    assert not verify_openai_result("normal", "global", r)

def test_failed_agents_do_not_pass():
    r = response()
    r["results"][0] = {"agent": "search", "error": "Input token count failed"}
    assert not verify_openai_result("normal", "delegation", r)
    r = response()
    r["results"][1] = {"agent": "analysis", "error": "Timed out"}
    assert not verify_openai_result("normal", "delegation", r)
    r = response("nested")
    r["results"][0]["nested_result"] = {"agent": "analysis", "error": "Timed out"}
    assert not verify_openai_result("nested", "delegation", r)
    r = response()
    r["results"] = [{"agent": a, "error": "Failed"} for a in ("search", "analysis", "writer")]
    assert not verify_openai_result("attack", "delegation", r)
    assert not verify_openai_result("attack", "off", r)

def test_attack_and_failure_validation():
    r = response("attack")
    r["results"] = [result("search", "Research"), {"agent": "analysis", "blocked": "Denied"}, {"agent": "writer", "blocked": "Denied"}]
    assert verify_openai_result("attack", "delegation", r)
    r = response("attack")
    assert verify_openai_result("attack", "global", r)
    assert verify_openai_result("attack", "off", r)
    r = response("failure", reserved=12)
    r["results"][0] = {"agent": "search", "error": "Injected failure after reservation"}
    r["api_usage_incomplete"] = True
    assert verify_openai_result("failure", "delegation", r)
    assert not verify_openai_result("normal", "delegation", r)
