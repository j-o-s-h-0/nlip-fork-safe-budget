# Fork-safe Budget Delegation for NLIP Agents

This project implements a security extension that limits how agents spend and delegate a shared workflow budget. It is based on the NLIP security extensions course framework. The main goal is to prevent a request from multiplying into more work than the user authorized, including when a worker delegates work to another worker.

## Application and defense

The application uses four NLIP endpoints running on the same machine:

- Coordinator (8010): authorizes a 100-credit workflow and delegates work.
- Search (8011): generates a research overview using model knowledge and can delegate to Analysis.
- Analysis (8012): analyzes the research and identifies tradeoffs.
- Writer (8013): produces the final response.

The web interface (8000) supports Google OAuth login. The OpenAI provider uses actual model calls. Search does not perform web searches; the delegation structure is defined by the application so that the tests are repeatable.

The `budget_guard` extension runs at the coordinator's and search agent's client egress and at each worker's server ingress. It allocates credits, signs the delegation and binds it to its recipient and task. The receiving extension checks the signature, metadata, and whether the delegation has already been delivered. `llm_hook.py` reserves credits before the model call and settles them afterward. The SQLite ledger uses atomic transactions to preserve the budget when multiple agents operate concurrently. `cost_hook.py` is the original simulated helper and is retained for compatibility; the demo uses `llm_hook.py`.

Three budget policies are available:

- `off`: no budget guard or model-call reservations. This is an intentionally insecure baseline; do not expose it publicly.
- `global`: all model calls reserve from the root workflow budget. Branch-specific delegation limits are not enforced.
- `delegation`: each child allocation is backed by its parent's available credits, and model calls reserve from the corresponding allocation.

The main target is ECMA-434 Section 7.2.5 (Client Throttling and DoS), specifically budget amplification through agent-to-agent delegation. The extension is used at the Type-2 communication boundary and the cost hook at the Type-3 model boundary.

## Setup

Run the commands below from the root of the repository. Python 3.11 or newer is required. The default simulated configuration does not need any paid API or Google account credentials.

On Windows (PowerShell):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[test,oauth,openai,evaluation]"
python -m agent_applications.nlip_fork_safe_budget.setup_demo
python -m pytest -q
```

On Linux or macOS, use `source .venv/bin/activate` instead of the PowerShell activation command. The setup script creates `.budget_secret`, `.auth_secret`, and `.web_session_secret` if missing. These are local secrets and should not be committed. The ledger is stored in `budget.sqlite3` at the repository root. Stop all processes before deleting or copying that database. Do not delete a ledger containing unresolved real charges just to reset the demo.

The configuration is in `agent_applications/nlip_fork_safe_budget/config.toml`:

```toml
[demo]
budget_policy = "delegation" # delegation, global, or off
require_auth = true
provider = "simulated" # simulated or openai
model = "gpt-5.4-mini"
usd_per_credit = "0.00025"
max_output_tokens = 650
```

Keep these values (except the policy/provider being compared) for the reported experiments. The evaluation script signs requests using the local authentication secret to represent a trusted client; it does not need to log into Google. Do not distribute the secret to untrusted clients. The web login uses Google separately.

## Complete automated evaluation (Windows)

The `run_all_nlip_tests.ps1` script runs the regression tests, scenario evaluations, stress tests, security guard benchmark, web tests, and generates summaries and plots. It automatically changes the configuration and starts and stops the agents for each policy and provider.

Stop any running agents or web servers before running the script.

To run the evaluation without paid API calls:

```powershell
powershell -ExecutionPolicy Bypass -File .\run_all_nlip_tests.ps1 -SkipApi
```

For the full evaluation with actual OpenAI calls, create a `.env.local` file in the repository root containing:

```dotenv
OPENAI_API_KEY=your-api-key
```

Then run:

```powershell
powershell -ExecutionPolicy Bypass -File .\run_all_nlip_tests.ps1
```

The script loads the credentials from `.env.local`. This file is excluded by `.gitignore` and should not be committed. The full evaluation incurs API charges, including calls made with budget enforcement disabled.

By default, the script runs:

- All regression tests.
- Five repetitions of each simulated scenario for each policy (90 workflows).
- Three repetitions of each OpenAI scenario for each policy (54 workflows).
- Concurrent simulated stress tests for each policy (168 workflows).
- 50 security guard benchmark measurements per protected policy (100 measurements).
- One web workflow per scenario, policy, and provider (36 workflows).
- Additional authentication, replay, metadata validation, and web interface checks.
- Summary and plot generation.

The automated web tests use locally signed test sessions to exercise the web application without requiring Google login. They do not test the external Google OAuth login flow.

To include a manual Google OAuth test, add `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` to `.env.local` and run the script with `-ManualOAuth`.

The number of repetitions can be changed using `-SimRuns`, `-ApiRuns`, and `-BenchmarkRuns`. Web tests and stress tests can also be skipped using `-SkipWeb` and `-SkipStress`.

For a shorter simulated evaluation:

```powershell
powershell -ExecutionPolicy Bypass -File .\run_all_nlip_tests.ps1 -SkipApi -SimRuns 1 -BenchmarkRuns 10 -SkipStress
```

Results are saved in a timestamped directory and ZIP archive under `adversarial_tests/results/`. The script saves the CSV files, server logs, test reports, configuration snapshots, web responses, summaries, and plots. It restores the original configuration when it exits and preserves the existing database and secrets.

The remaining sections explain how to run individual parts of the evaluation manually.

## Start the agents

Open four terminals at the repository root, activate the same virtual environment in each, and run one command per terminal:

```text
python -m agent_applications.nlip_fork_safe_budget.run coordinator
python -m agent_applications.nlip_fork_safe_budget.run search
python -m agent_applications.nlip_fork_safe_budget.run analysis
python -m agent_applications.nlip_fork_safe_budget.run writer
```

The endpoints bind to localhost. Start all four before running the workflow tests. After changing the configuration, stop and restart all four processes (and the web app if it is running). Do not run processes with different policies/providers against one database at the same time.

## Reproduce the evaluation

With `provider = "simulated"`, run:

```text
python -m adversarial_tests.run_scenarios --runs 5 --include-failure
```

Repeat with each of `delegation`, `global`, and `off`, restarting the agents between runs. The script writes `adversarial_tests/results/final_<policy>_simulated.csv` and checks the expected results.

Expected simulated outcomes (credits spent / requests blocked):

| Scenario | Off | Global | Delegation |
|---|---:|---:|---:|
| normal | 100 / 0 | 100 / 0 | 100 / 0 |
| attack | 300 / 0 | 100 / 2 | 100 / 2 |
| nested | 100 / 0 | 100 / 0 | 100 / 0 |
| nested_attack | 90 / 0 | 90 / 0 | 60 / 1 |
| model_budget | 12 / 0 | 12 / 0 | 0 / 1 |
| failure | 60 / 0 | 60 / 0 | 60 / 0 |

`attack` sends three 100-credit requests against a 100-credit root. `nested_attack` attempts to delegate 30 credits after spending 40 of a 60-credit search allocation. `model_budget` grants only five credits but attempts a 12-credit simulated call, so the delegation is valid and the model reservation fails under the delegation-aware policy. `failure` injects a failure after reserving 40 credits; protected policies retain those credits and the other agents continue. The test runner also checks signed-request replay/tampering and malformed metadata when applicable.

The CSV includes the scenario, policy, provider, workflow ID, elapsed time, settled credits, outstanding reservations, blocked requests (including the enforcement stage), branch spending violations, attempted and accepted excess delegation, agent errors, and pass status. Accepted nested authority is measured at worker admission, not task completion. A reported pass means the observed behavior matched that policy's expected result, including expected failure cases; it does not mean the undefended system was secure.

For summary tables and the normal/nested latency plot after running the individual scenario evaluations:

```text
python -m adversarial_tests.summarize
python -m adversarial_tests.plot_results
```

To measure security operations separately (no servers or API required):

```text
python -m adversarial_tests.benchmark_guard --runs 50 --output adversarial_tests/results/final_guard_benchmark.csv
```

This benchmark times allocation/signing, ingress validation, reservation and settlement. End-to-end workflow latency is recorded by the scenario runner. Record the machine, OS, Python version, and dependency versions when reporting performance:

```text
python --version
python -m pip freeze
```

For concurrent workflows with the servers running in simulated mode:

```text
python -m adversarial_tests.stress --workflows 1 --mode attack --output adversarial_tests/results/stress_delegation_attack_1.csv
python -m adversarial_tests.stress --workflows 5 --mode attack --output adversarial_tests/results/stress_delegation_attack_5.csv
python -m adversarial_tests.stress --workflows 10 --mode attack --output adversarial_tests/results/stress_delegation_attack_10.csv
python -m adversarial_tests.stress --workflows 20 --mode attack --output adversarial_tests/results/stress_delegation_attack_20.csv
python -m adversarial_tests.stress --workflows 20 --mode nested_attack --output adversarial_tests/results/stress_delegation_nested_attack_20.csv
```

These filenames assume `budget_policy = "delegation"`; use a different name for other policies. Each stress workflow has a separate root; the unit tests additionally exercise concurrent allocations and reservations sharing the same allocation.

## Actual OpenAI calls (optional, paid)

Change `provider` to `"openai"` and set `OPENAI_API_KEY` in each terminal that launches an agent. In PowerShell:

```powershell
$env:OPENAI_API_KEY = "your-key"
```

In Bash, use `export OPENAI_API_KEY="your-key"`. The individual agent startup commands do not automatically load `.env.local`; the complete PowerShell evaluation script does. Do not commit the key or include it in recorded output. All four processes must use the same configuration. Model pricing is set in `security_extensions/budget_guard/llm_hook.py` for the standard service tier. Check that the model and configured rates are still available and correct before running. The OpenAI SDK must support the Responses input-token counting endpoint.

With the configured $0.00025 credit value, 100 credits correspond to $0.025. Before each generation, the hook counts input tokens, adds an allowance, bounds output tokens, and reserves the maximum estimated cost. It settles using provider-reported token usage and rounds up to whole credits. The `model_budget` scenario uses the five-credit allocation and the configured 650-token output cap; under delegation-aware enforcement, it should reject generation after input-token counting. The live nested attack requests 65 credits to account for the lower actual local cost.

Run (charges will be incurred):

```text
python -m adversarial_tests.run_scenarios --runs 3 --include-failure --allow-api-calls
```

Repeat for each policy if comparing live costs. The off baseline does not enforce the budget, so use only a local demo and a limited provider account. The live CSV includes the model, configured prices, tokens, credit conversion, estimated USD, and elapsed time. The live result amounts vary and need not equal simulated credit usage. The global baseline may execute all three parallel attack calls if the actual costs fit in the root. The failure is injected before generation and represents an uncertain reservation rather than a real provider outage.

To inspect retained reservations and known billing discrepancies:

```text
python -m adversarial_tests.reservations
python -m adversarial_tests.reservations --workflow WORKFLOW_ID
```

For an uncertain operation, only after verifying actual usage externally, settle using `python -m adversarial_tests.reservations --settle OPERATION_ID --actual CREDITS --confirm`. A charge above its maximum reservation cannot be settled by this command; its known usage is recorded for external reconciliation without changing the conservation invariant. Do not automatically refund uncertain reservations.

## Google OAuth web demo

Create a Google OAuth web application client in Google Cloud. Configure the authorized redirect URI as `http://127.0.0.1:8000/auth`. If the OAuth app is in testing mode, add the account you will use as a test user. Keep `require_auth = true`.

In a fifth terminal, activate the virtual environment and set the OAuth client credentials:

```powershell
$env:GOOGLE_CLIENT_ID = "your-client-id"
$env:GOOGLE_CLIENT_SECRET = "your-client-secret"
python -m agent_applications.nlip_fork_safe_budget.web
```

On Linux/macOS use `export` instead of `$env:`. Open `http://127.0.0.1:8000/`, sign in, and select the scenario. Use the simulated provider for a free demonstration or OpenAI for actual model output. The web page shows the configured policy and provider and the workflow's results. This is a localhost demo, not a production authentication service.

For a comparison of the three policies, change `budget_policy` in the configuration file and restart all four agents and the web application. The nested attack is useful for showing the difference between global and delegation-aware enforcement. The model budget scenario demonstrates that a valid delegation can still be blocked at the model-call boundary.

## Saved experimental results

The final automated evaluation results are available in:

```text
adversarial_tests/results/run_20261204_231025_519/
```

The directory contains the following main results:

- `final_<policy>_simulated.csv`: simulated scenario results.
- `final_<policy>_openai.csv`: actual OpenAI scenario results.
- `stress_<policy>_<scenario>_<workflows>.csv`: concurrent workflow results.
- `final_guard_benchmark.csv`: isolated security guard measurements.
- `aggregate_summary.csv`: combined evaluation statistics.
- `test_status.csv`: pass/fail status of each automated evaluation stage.
- `pytest.log` and `pytest.xml`: regression test results.
- `run_info.txt`: experimental settings and machine information.
- `final_latency.png`: normal and nested workflow latency comparison.
- `simulated_spending.png`: simulated credit usage comparison.
- `openai_spending.png`: estimated OpenAI cost comparison.
- `stress_latency.png`: concurrent workflow latency comparison.

The policy/provider subdirectories contain configuration snapshots, agent logs, web test results, and full web responses. The complete results are also available as a ZIP archive in `adversarial_tests/results/`.

The final evaluation completed 53 regression tests, 144 command-line scenario workflows, 168 concurrent stress workflows, 36 web workflows, and 100 guard benchmark measurements. All automated evaluation stages passed. The external Google OAuth login was not part of the automated evaluation.

To regenerate the simulated summary and latency plot directly from the saved results without running the agents or making API calls:

```powershell
$Results = "adversarial_tests/results/run_20261204_231025_519"

python -m adversarial_tests.summarize $Results
python -m adversarial_tests.plot_results $Results
```

The other aggregate plots and summary are generated by the complete PowerShell evaluation script.

The simulated results use fixed operation costs to make the security behavior repeatable. The OpenAI results use actual provider-reported token usage and estimated dollar costs. The live results may vary between runs. Pending reservations from previous experiments may appear in the reservation inspection log because the evaluation script preserves the existing ledger.

## Extending the tests or security rules

The scenario inputs are generated by `adversarial_tests/run_scenarios.py`. To add a new scenario, add the mode to `Coordinator.handle()` and the evaluation runner, define the delegation pattern, add expected outcomes for all three policies, and add the mode to the web selector if needed. Add regression tests under `tests/`. For new metadata rules, use `metadata.py` so the application and security extension interpret the same data. For new communication-boundary policies, implement the `SecurityExtension.evaluate()` interface and register it at the desired control point in `config.toml`. A new model/tool integration should reserve and settle through the ledger before and after chargeable work.

## Threat model and limitations

The ledger, signing secrets, process identities, and model-call hooks are trusted. Attacks include excessive parallel and nested delegation, metadata tampering, replay, and uncertain completion. The security extension does not defend against a fully compromised process that can directly access the ledger or API key. It does not provide distributed consensus, automatic allocation reclamation, automatic billing reconciliation, or a cumulative per-user quota.

The input-token allowance and configured prices are assumptions, not a provider-enforced invoice limit. Input-token counting occurs before reservation, so the model hook does not prevent all external API requests. The local ledger tracks settled costs and outstanding reservations; known discrepancies are recorded separately. Unused reservation credits are returned to their allocation, but unused child allocations are not returned to their parent.

The attack scenarios are controlled workflow patterns, not autonomous LLM-selected attacks. The stress tests measure concurrent workflows sharing the same SQLite database, while the regression tests also exercise concurrent operations competing for the same allocation. The use of SQLite limits the implementation to a shared, centralized ledger rather than a fully distributed budget management system.

The project uses the repository's MIT license.