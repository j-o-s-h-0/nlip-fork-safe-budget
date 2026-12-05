import sys
from pathlib import Path
import uvicorn
from nlip_sdk.config import load_config
from nlip_sdk.nlip_security_extensions import SecurityExtensionManager
from .agents import Coordinator, Worker


config = load_config(Path(__file__).with_name("config.toml"))
name = sys.argv[1]
policy = config["demo"].get("budget_policy", "delegation" if config["demo"].get("defense", True) else "off")
if policy not in ("delegation", "global", "off"):
    raise ValueError("budget_policy must be delegation, global, or off")
defense = policy != "off"
config["demo"]["budget_policy"] = policy
if config["demo"].get("provider", "simulated") == "openai":
    import os
    if not os.environ.get("OPENAI_API_KEY"):
        raise RuntimeError("Set OPENAI_API_KEY before starting agents in OpenAI mode")
    from security_extensions.budget_guard.llm_hook import PRICES, usd_to_credits
    if config["demo"].get("model", "gpt-5.4-mini") not in PRICES:
        raise ValueError("No verified USD rates for the selected OpenAI model")
    usd_to_credits("0.01", config["demo"].get("usd_per_credit", "0.00025"))
    if type(config["demo"].get("max_output_tokens", 650)) is not int or config["demo"].get("max_output_tokens", 650) < 1:
        raise ValueError("max_output_tokens must be positive")

if defense:
    config["security_extensions"]["budget_guard"]["options"] = {"policy": policy}
    security = SecurityExtensionManager.from_config(config, entity=name)
else:
    security = SecurityExtensionManager(name)
if name == "coordinator":
    agent = Coordinator(config, security, defense)
else:
    agent = Worker(name, security, defense, config)

uvicorn.run(agent.create_nlip_app(), host="127.0.0.1", port=config["entities"][name]["port"])
