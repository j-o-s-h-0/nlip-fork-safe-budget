from adversarial_tests.run_scenarios import expected_result


def test_three_budget_policies():
    assert expected_result("attack", "delegation") == (100, 0, 2, 0, 0)
    assert expected_result("attack", "global") == (100, 0, 2, 0, 0)
    assert expected_result("attack", "off") == (300, 200, 0, 0, 0)
    assert expected_result("nested_attack", "delegation") == (60, 0, 1, 0, 0)
    assert expected_result("nested_attack", "global") == (90, 0, 0, 10, 0)
    assert expected_result("nested_attack", "off") == (90, 0, 0, 10, 0)
    assert expected_result("failure", "delegation") == (60, 0, 0, 0, 40)
    assert expected_result("model_budget", "delegation") == (0, 0, 1, 0, 0)
    assert expected_result("model_budget", "global") == (12, 0, 0, 7, 0)
    assert expected_result("model_budget", "off") == (12, 0, 0, 7, 0)
