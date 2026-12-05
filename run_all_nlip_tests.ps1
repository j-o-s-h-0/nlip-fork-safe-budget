# Run from the root of nlip-fork-safe-budget after applying the final cleanup.
[CmdletBinding()]
param(
    [ValidateRange(1, 100)][int]$SimRuns = 5,
    [ValidateRange(1, 20)][int]$ApiRuns = 3,
    [ValidateRange(1, 1000)][int]$BenchmarkRuns = 50,
    [switch]$SkipApi,
    [switch]$SkipWeb,
    [switch]$ManualOAuth,
    [switch]$SkipStress,
    [string]$Python = '',
    [string]$Repo = (Get-Location).Path
)

$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path -LiteralPath $Repo).Path
$App = 'agent_applications.nlip_fork_safe_budget'
$Config = Join-Path $Root 'agent_applications/nlip_fork_safe_budget/config.toml'
$EnvFile = Join-Path $Root '.env.local'
if (!(Test-Path $Config)) { throw 'Run this script from the repository root (or supply -Repo).' }
if (!$Python) {
    $VenvPython = Join-Path $Root '.venv/Scripts/python.exe'
    if (Test-Path $VenvPython) { $Python = $VenvPython }
    else { $Python = (Get-Command python -ErrorAction Stop).Source }
}
$Python = (Get-Command $Python -ErrorAction Stop).Source
$RunId = Get-Date -Format 'yyyyMMdd_HHmmss_fff'
$Output = Join-Path $Root "adversarial_tests/results/run_$RunId"
$Archive = "$Output.zip"
$Work = Join-Path ([System.IO.Path]::GetTempPath()) "nlip_eval_$RunId"
$null = New-Item -ItemType Directory -Path $Output, $Work
$OriginalConfig = [System.IO.File]::ReadAllBytes($Config)
$Utf8 = New-Object System.Text.UTF8Encoding($false)
$EnvNames = @('OPENAI_API_KEY', 'GOOGLE_CLIENT_ID', 'GOOGLE_CLIENT_SECRET', 'PYTHONUNBUFFERED', 'PYTHONIOENCODING', 'MPLBACKEND')
$OldEnv = @{}
foreach ($Name in $EnvNames) { $OldEnv[$Name] = [Environment]::GetEnvironmentVariable($Name, 'Process') }
$Processes = @()
$Status = New-Object 'System.Collections.Generic.List[object]'
$Secrets = New-Object 'System.Collections.Generic.List[string]'
$OriginalLocation = Get-Location
$Fatal = $null

function Add-Status($Name, $Result, $Detail = '') {
    $Status.Add([pscustomobject]@{test=$Name; status=$Result; detail=$Detail})
    Write-Host "[$Result] $Name $Detail"
    $Status | Export-Csv -NoTypeInformation -Encoding UTF8 -Path (Join-Path $Output 'test_status.csv')
}

function Import-LocalEnv {
    # Only import these specific variables. Do not evaluate .env.local as a script.
    if (!(Test-Path $EnvFile)) { return }
    foreach ($Line in [System.IO.File]::ReadAllLines($EnvFile)) {
        if ($Line -match '^\s*(?:export\s+)?(OPENAI_API_KEY|GOOGLE_CLIENT_ID|GOOGLE_CLIENT_SECRET)\s*=\s*(.*?)\s*$') {
            $Name = $Matches[1].ToUpperInvariant()
            $Value = $Matches[2].Trim()
            if ($Value -match '^"([^"]*)"\s*(?:#.*)?$' -or $Value -match "^'([^']*)'\s*(?:#.*)?$") { $Value = $Matches[1] }
            else { $Value = ($Value -replace '\s+#.*$', '').Trim() }
            [Environment]::SetEnvironmentVariable($Name, $Value, 'Process')
        }
    }
}

function Quote-Arguments([string[]]$Arguments) {
    # No argument below ends in a backslash or contains an embedded double quote.
    return (($Arguments | ForEach-Object { '"' + $_ + '"' }) -join ' ')
}

function Invoke-Test([string]$Name, [string[]]$Arguments, [string]$Folder) {
    $Log = Join-Path $Folder "$Name.log"
    $Err = Join-Path $Folder "$Name.stderr.log"
    Write-Host "Running $Name ..."
    try {
        $P = Start-Process -FilePath $Python -ArgumentList (Quote-Arguments $Arguments) -WorkingDirectory $Root -NoNewWindow -RedirectStandardOutput $Log -RedirectStandardError $Err -PassThru -Wait
        $P.Refresh()
        if ($P.ExitCode -eq 0) { Add-Status $Name 'PASS' }
        else { Add-Status $Name 'FAIL' "exit=$($P.ExitCode)" }
    } catch { Add-Status $Name 'FAIL' 'could not run process (see logs if available)' }
}

function Set-DemoConfig([string]$Policy, [string]$Provider, [string]$Folder) {
    $Text = [System.Text.Encoding]::UTF8.GetString($OriginalConfig).TrimStart([char]0xFEFF)
    $Values = @{budget_policy=('"' + $Policy + '"'); provider=('"' + $Provider + '"'); require_auth='true'}
    foreach ($Key in $Values.Keys) {
        $Pattern = '(?m)^([ \t]*' + $Key + '[ \t]*=[ \t]*)[^#\r\n]+'
        if ([regex]::Matches($Text, $Pattern).Count -ne 1) { throw "Expected exactly one config key: $Key" }
        $Text = [regex]::Replace($Text, $Pattern, '${1}' + $Values[$Key] + ' ')
    }
    [System.IO.File]::WriteAllText($Config, $Text, $Utf8)
    # The demo configuration contains policy/model/localhost settings, not credentials.
    Copy-Item -LiteralPath $Config -Destination (Join-Path $Folder 'config.toml')
}

function Assert-PortFree([int]$Port) {
    $Client = New-Object System.Net.Sockets.TcpClient
    try {
        $Task = $Client.ConnectAsync('127.0.0.1', $Port)
        try { $null = $Task.Wait(800) } catch { return }
        if ($Client.Connected) { throw "Port $Port is already in use. Stop existing demo servers first." }
    } finally { $Client.Dispose() }
}

function Start-Server([string]$Name, [string[]]$Arguments, [string]$Folder) {
    $P = Start-Process -FilePath $Python -ArgumentList (Quote-Arguments $Arguments) -WorkingDirectory $Root -NoNewWindow -RedirectStandardOutput (Join-Path $Folder "$Name.stdout.log") -RedirectStandardError (Join-Path $Folder "$Name.stderr.log") -PassThru
    $script:Processes += $P
    return $P
}

function Wait-Server([System.Diagnostics.Process]$Process, [string]$Url) {
    $Deadline = (Get-Date).AddSeconds(40)
    while ((Get-Date) -lt $Deadline) {
        $Process.Refresh()
        if ($Process.HasExited) { throw "Server exited before becoming ready: $Url" }
        try {
            $R = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2
            if ($R.StatusCode -eq 200) { return }
        } catch { }
        Start-Sleep -Milliseconds 500
    }
    throw "Server did not become ready: $Url"
}

function Stop-Servers {
    foreach ($P in $script:Processes) {
        try {
            $P.Refresh()
            if (!$P.HasExited) { Stop-Process -Id $P.Id -Force -ErrorAction SilentlyContinue; $null = $P.WaitForExit(5000) }
        } catch { }
        $P.Dispose()
    }
    $script:Processes = @()
    Start-Sleep -Milliseconds 800
}

# The helper exercises the real web server, not a mock of the coordinator or model.
# A locally signed session is used instead of automating the Google login itself.
$WebHelper = Join-Path $Work 'web_tests.py'
@'
import argparse
import base64
import html
import json
import re
import sys
from pathlib import Path
from time import perf_counter

import httpx
from itsdangerous import TimestampSigner

sys.path.insert(0, str(Path.cwd()))
from adversarial_tests.run_scenarios import MODES, evaluation_row, save_rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('policy')
    parser.add_argument('provider')
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    rows = []
    checks = []

    def check(name, passed, detail=''):
        checks.append({'test': name, 'passed': bool(passed), 'detail': detail})
        print(f"{name}: {'PASS' if passed else 'FAIL'} {detail}", flush=True)

    base = 'http://127.0.0.1:8000'
    with httpx.Client(base_url=base, timeout=150, follow_redirects=False) as client:
        response = client.get('/')
        check('anonymous home', response.status_code == 200 and 'Sign in with Google' in response.text)
        response = client.post('/run', data={'task': 'Test', 'mode': 'normal'})
        check('anonymous run rejected', response.status_code == 401)

        # Starlette SessionMiddleware uses a base64 JSON value signed by TimestampSigner.
        # This is a local test fixture, not a real Google-authenticated session.
        secret = Path('.web_session_secret').read_text().strip()
        payload = base64.b64encode(json.dumps({'user': {'sub': 'local-web-evaluation', 'name': 'Local test user'}}).encode())
        cookie = TimestampSigner(secret).sign(payload).decode()
        client.cookies.set(
            'session', cookie,
            domain='127.0.0.1', path='/',
        )
        response = client.get('/')
        check('authenticated home', response.status_code == 200 and 'Run NLIP workflow' in response.text and args.policy in response.text and args.provider in response.text)
        response = client.post('/run', data={'task': 'Test', 'mode': 'not-a-mode'})
        check('invalid mode rejected', response.status_code == 400)
        response = client.post('/run', data={'task': '', 'mode': 'normal'})
        check('empty task rejected', response.status_code == 400)

        for mode in (*MODES, 'failure'):
            try:
                start = perf_counter()
                response = client.post('/run', data={
                    'task': 'Research how AI tools affect employee job satisfaction', 'mode': mode,
                })
                elapsed = round((perf_counter() - start) * 1000, 2)
                # Save the rendered form result and the extracted raw workflow data.
                (args.output / f'{mode}.html').write_text(response.text, encoding='utf-8')
                match = re.search(r'<h3>NLIP budget results</h3>\s*<pre>(.*?)</pre>', response.text, re.S)
                if response.status_code != 200 or not match:
                    check(mode, False, f'HTTP {response.status_code}; result not found')
                    continue
                data = json.loads(html.unescape(match.group(1)))
                (args.output / f'{mode}.json').write_text(json.dumps(data, indent=2), encoding='utf-8')
                if 'error' in data or data.get('budget_policy') != args.policy or data.get('provider') != args.provider or data.get('authenticated') is not True:
                    check(mode, False, 'coordinator error or mismatched configuration')
                    continue
                row = evaluation_row(mode, 1, args.policy, args.provider, data, elapsed)
                rows.append(row)
                check(mode, row['passed'])
            except Exception as error:
                check(mode, False, type(error).__name__)

        response = client.get('/logout')
        check('logout redirect', response.status_code == 303)
        response = client.post('/run', data={'task': 'Test', 'mode': 'normal'})
        check('logged-out run rejected', response.status_code == 401)

    if rows:
        save_rows(args.output / 'web_results.csv', rows)
    (args.output / 'web_checks.json').write_text(json.dumps(checks, indent=2), encoding='utf-8')
    if not all(item['passed'] for item in checks):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
'@ | Set-Content -LiteralPath $WebHelper -Encoding UTF8

$AggregateHelper = Join-Path $Work 'aggregate.py'
@'
import csv
import math
import sys
from collections import defaultdict
from pathlib import Path
from statistics import mean, median

import matplotlib.pyplot as plt

root = Path(sys.argv[1])
groups = defaultdict(list)
for path in sorted(root.glob('final_*_simulated.csv')) + sorted(root.glob('final_*_openai.csv')):
    with path.open(encoding='utf-8-sig', newline='') as file:
        for row in csv.DictReader(file):
            groups[('scenario', row['provider'], row['policy'], row['mode'], '')].append(row)
for path in sorted(root.glob('stress_*.csv')):
    with path.open(encoding='utf-8-sig', newline='') as file:
        for row in csv.DictReader(file):
            groups[('stress', row['provider'], row['policy'], row['mode'], path.stem.rsplit('_', 1)[-1])].append(row)
for path in sorted(root.glob('*/web_results/web_results.csv')):
    with path.open(encoding='utf-8-sig', newline='') as file:
        for row in csv.DictReader(file):
            groups[('web', row['provider'], row['policy'], row['mode'], '')].append(row)

summary = []
for (kind, provider, policy, mode, concurrency), rows in sorted(groups.items()):
    latency = sorted(float(row['elapsed_ms']) for row in rows)
    values = {'test_type': kind, 'provider': provider, 'policy': policy, 'mode': mode,
              'concurrency': concurrency, 'runs': len(rows),
              'passed': sum(row['passed'].lower() == 'true' for row in rows),
              'mean_ms': round(mean(latency), 3), 'median_ms': round(median(latency), 3),
              'p95_ms': round(latency[math.ceil(0.95 * len(latency)) - 1], 3)}
    for field in ('spent', 'overspend', 'blocked', 'allocation_violation', 'pending_reserved',
                  'attempted_overallocation_credits', 'accepted_overallocation_credits',
                  'api_total_tokens', 'api_estimated_usd'):
        numbers = [float(row[field]) for row in rows if row.get(field) not in ('', None)]
        values[f'mean_{field}'] = round(mean(numbers), 9) if numbers else ''
    summary.append(values)

if not summary:
    raise SystemExit('No scenario, stress, or web CSVs found')
with (root / 'aggregate_summary.csv').open('w', encoding='utf-8', newline='') as file:
    writer = csv.DictWriter(file, fieldnames=summary[0].keys())
    writer.writeheader()
    writer.writerows(summary)
print('Saved aggregate_summary.csv')

for provider in ('simulated', 'openai'):
    rows = [row for row in summary if row['test_type'] == 'scenario' and row['provider'] == provider]
    if not rows:
        continue
    modes = ['normal', 'attack', 'nested', 'nested_attack', 'model_budget', 'failure']
    policies = ['off', 'global', 'delegation']
    metric = 'mean_api_estimated_usd' if provider == 'openai' else 'mean_spent'
    lookup = {(row['mode'], row['policy']): row[metric] for row in rows}
    plt.figure(figsize=(11, 5))
    for i, policy in enumerate(policies):
        x = [j + (i - 1) * 0.25 for j in range(len(modes)) if (modes[j], policy) in lookup]
        y = [lookup[(mode, policy)] for mode in modes if (mode, policy) in lookup]
        plt.bar(x, y, width=0.25, label=policy)
    plt.xticks(range(len(modes)), modes, rotation=15)
    plt.ylabel('Mean estimated USD (known usage)' if provider == 'openai' else 'Mean settled credits')
    plt.title(f'{provider.capitalize()} workflow spending by policy')
    plt.legend()
    plt.tight_layout()
    plt.savefig(root / f'{provider}_spending.png', dpi=160)
    plt.close()

rows = [row for row in summary if row['test_type'] == 'stress' and row['mode'] == 'attack']
if rows:
    plt.figure(figsize=(8, 5))
    for policy in ('off', 'global', 'delegation'):
        subset = sorted((int(row['concurrency']), row['mean_ms']) for row in rows if row['policy'] == policy)
        if subset:
            plt.plot([x for x, _ in subset], [y for _, y in subset], marker='o', label=policy)
    plt.xlabel('Concurrent independent workflows')
    plt.ylabel('Mean workflow latency (ms)')
    plt.title('Simulated parallel attack stress test')
    plt.legend()
    plt.tight_layout()
    plt.savefig(root / 'stress_latency.png', dpi=160)
    plt.close()
'@ | Set-Content -LiteralPath $AggregateHelper -Encoding UTF8

try {
    Set-Location -LiteralPath $Root
    Import-LocalEnv
    $env:PYTHONUNBUFFERED = '1'
    $env:PYTHONIOENCODING = 'utf-8'
    $env:MPLBACKEND = 'Agg'
    $HasGoogle = [bool]($env:GOOGLE_CLIENT_ID -and $env:GOOGLE_CLIENT_SECRET)
    if (!$SkipApi -and !$env:OPENAI_API_KEY) { throw 'OPENAI_API_KEY was not found in .env.local or the process environment. Use -SkipApi for free tests.' }
    foreach ($Name in @('OPENAI_API_KEY', 'GOOGLE_CLIENT_ID', 'GOOGLE_CLIENT_SECRET')) {
        $Value = [Environment]::GetEnvironmentVariable($Name, 'Process')
        if ($Value) { $Secrets.Add($Value) }
    }
    if (!$SkipWeb -and !$HasGoogle) {
        # The web app requires these to initialize OAuth, even for local fixture tests.
        # Placeholder credentials are never used for an OAuth redirect or network login.
        $env:GOOGLE_CLIENT_ID = 'local-test.invalid'
        $env:GOOGLE_CLIENT_SECRET = 'local-test-placeholder'
    }
    foreach ($Port in @(8000, 8010, 8011, 8012, 8013)) { Assert-PortFree $Port }

    if (!(Test-Path (Join-Path $Root 'agent_applications/nlip_fork_safe_budget/setup_demo.py'))) { throw 'Final cleanup has not been applied: setup_demo.py is missing.' }
    $Info = @(
        "Run: $RunId", "OS: $([Environment]::OSVersion.VersionString)", "Logical CPUs: $([Environment]::ProcessorCount)",
        "Simulated repetitions per scenario: $SimRuns", "Live repetitions per scenario: $ApiRuns", "Benchmark repetitions per policy: $BenchmarkRuns",
        'Web tests: real HTTP requests with a locally signed test session; Google login is a separate optional manual test.',
        'Stress tests use simulated provider. Existing database and secrets are preserved. The reservation log may include older operations.'
    )
    try { $Info += "Commit: $(git rev-parse HEAD 2>$null)"; $Info += 'Working tree status:'; $Info += @(git status --short 2>$null) } catch { }
    $Info | Set-Content -LiteralPath (Join-Path $Output 'run_info.txt') -Encoding UTF8
    Invoke-Test 'python_version' @('--version') $Output
    Invoke-Test 'dependencies' @('-m', 'pip', 'freeze') $Output
    Invoke-Test 'setup' @('-m', "$App.setup_demo") $Output
    if ($Status[$Status.Count-1].status -ne 'PASS') { throw 'Setup failed.' }
    foreach ($File in @('.budget_secret', '.auth_secret', '.web_session_secret')) {
        $Path = Join-Path $Root $File
        if (Test-Path $Path) { $Value = [System.IO.File]::ReadAllText($Path).Trim(); if ($Value) { $Secrets.Add($Value) } }
    }
    Invoke-Test 'pytest' @('-m', 'pytest', '-q', '--junitxml', (Join-Path $Output 'pytest.xml')) $Output
    Invoke-Test 'guard_benchmark' @('-m', 'adversarial_tests.benchmark_guard', '--runs', "$BenchmarkRuns", '--output', (Join-Path $Output 'final_guard_benchmark.csv')) $Output

    $Providers = @('simulated')
    if (!$SkipApi) { $Providers += 'openai'; Write-Host 'Live tests will make paid OpenAI calls, including the intentionally unprotected off baseline.' }
    else { Add-Status 'live API tests' 'SKIP' '-SkipApi' }
    foreach ($Provider in $Providers) {
        foreach ($Policy in @('delegation', 'global', 'off')) {
            $Label = "${Policy}_${Provider}"
            $Folder = Join-Path $Output $Label
            $null = New-Item -ItemType Directory -Path $Folder
            try {
                Set-DemoConfig $Policy $Provider $Folder
                Write-Host "`n=== $Label ==="
                foreach ($Agent in @('search', 'analysis', 'writer', 'coordinator')) {
                    $Port = @{coordinator=8010; search=8011; analysis=8012; writer=8013}[$Agent]
                    Assert-PortFree $Port
                    $P = Start-Server $Agent @('-m', "$App.run", $Agent) $Folder
                    Wait-Server $P "http://127.0.0.1:$Port/health"
                }
                Add-Status "${Label}_startup" 'PASS'
                $Runs = $SimRuns
                if ($Provider -eq 'openai') { $Runs = $ApiRuns }
                $ScenarioArgs = @('-m', 'adversarial_tests.run_scenarios', '--runs', "$Runs", '--include-failure', '--output', (Join-Path $Output "final_${Label}.csv"))
                if ($Provider -eq 'openai') { $ScenarioArgs += '--allow-api-calls' }
                Invoke-Test "${Label}_scenarios" $ScenarioArgs $Folder

                if ($Provider -eq 'simulated' -and !$SkipStress) {
                    foreach ($Count in @(1, 5, 10, 20)) {
                        $Name = "stress_${Policy}_attack_$Count"
                        Invoke-Test $Name @('-m', 'adversarial_tests.stress', '--workflows', "$Count", '--mode', 'attack', '--output', (Join-Path $Output "$Name.csv")) $Folder
                    }
                    $Name = "stress_${Policy}_nested_attack_20"
                    Invoke-Test $Name @('-m', 'adversarial_tests.stress', '--workflows', '20', '--mode', 'nested_attack', '--output', (Join-Path $Output "$Name.csv")) $Folder
                }

                if (!$SkipWeb) {
                    Assert-PortFree 8000
                    $P = Start-Server 'web' @('-m', "$App.web") $Folder
                    Wait-Server $P 'http://127.0.0.1:8000/'
                    Invoke-Test "${Label}_web" @($WebHelper, $Policy, $Provider, (Join-Path $Folder 'web_results')) $Folder
                    if ($ManualOAuth -and $Policy -eq 'delegation' -and (($Provider -eq 'openai') -or $SkipApi)) {
                        if (!$HasGoogle) { Add-Status 'manual_google_oauth' 'SKIP' 'Google credentials not configured' }
                        else {
                            $ManualFile = Join-Path $Folder 'manual_oauth_result.html'
                            Write-Host "Open Google login, run one Normal workflow, then save the result page as HTML only to: $ManualFile"
                            Start-Process 'http://127.0.0.1:8000/'
                            $Answer = Read-Host 'Enter y after successful login, run and page save (or n to skip)'
                            if ($Answer -eq 'y' -and (Test-Path $ManualFile)) { Add-Status 'manual_google_oauth' 'USER_CONFIRMED' 'Saved result page; Google login confirmed by operator' }
                            else { Add-Status 'manual_google_oauth' 'SKIP' 'Not confirmed or result page not saved' }
                        }
                    }
                }
            } catch {
                Add-Status "${Label}_batch" 'FAIL' 'Server startup or batch orchestration failed; inspect logs'
                Write-Warning $_.Exception.Message
            } finally { Stop-Servers }
        }
    }
    if ($SkipStress) { Add-Status 'stress tests' 'SKIP' '-SkipStress' }
    if ($SkipWeb) { Add-Status 'web tests' 'SKIP' '-SkipWeb' }
    if (!$ManualOAuth) { Add-Status 'manual_google_oauth' 'SKIP' 'Run with -ManualOAuth to verify real browser login' }
    elseif ($SkipWeb) { Add-Status 'manual_google_oauth' 'SKIP' '-SkipWeb' }
    Invoke-Test 'summary' @('-m', 'adversarial_tests.summarize', $Output, '--prefix', 'final') $Output
    Invoke-Test 'latency_plot' @('-m', 'adversarial_tests.plot_results', $Output, '--prefix', 'final') $Output
    Invoke-Test 'aggregate_summary_and_plots' @($AggregateHelper, $Output) $Output
    # This reports pending operations from the existing database; no database or secrets are copied.
    Invoke-Test 'pending_reservations' @('-m', 'adversarial_tests.reservations') $Output
} catch {
    $Fatal = $_.Exception.Message
    Add-Status 'runner' 'FAIL' 'Execution stopped early; see console'
    Write-Warning $Fatal
} finally {
    Stop-Servers
    [System.IO.File]::WriteAllBytes($Config, $OriginalConfig)
    foreach ($Name in $EnvNames) { [Environment]::SetEnvironmentVariable($Name, $OldEnv[$Name], 'Process') }
    Set-Location $OriginalLocation
    # Redact known local credentials and OAuth URL parameters before packaging.
    # Never include .env.local, cookies, signing-secret files, the ledger, or raw request headers.
    foreach ($File in Get-ChildItem -LiteralPath $Output -Recurse -File) {
        if ($File.Extension -notin @('.log', '.txt', '.csv', '.json', '.html', '.xml', '.toml')) { continue }
        $Text = [System.IO.File]::ReadAllText($File.FullName)
        foreach ($Secret in $Secrets) { if ($Secret) { $Text = $Text.Replace($Secret, '[REDACTED]') } }
        $Text = $Text -replace '(?i)([?&](?:code|state|access_token|id_token|refresh_token)=)[^&\s"<>]+', '$1[REDACTED]'
        $Text = $Text -replace '(?i)(https?://)[^/\s:@]+:[^/\s@]+@', '$1[REDACTED]@'
        $Text = $Text -replace '\bsk-[A-Za-z0-9_-]{16,}', '[REDACTED]'
        [System.IO.File]::WriteAllText($File.FullName, $Text, $Utf8)
    }
    Remove-Item -LiteralPath $Work -Recurse -Force -ErrorAction SilentlyContinue
    Compress-Archive -Path (Join-Path $Output '*') -DestinationPath $Archive -CompressionLevel Optimal
    Write-Host "`nResults folder: $Output"
    Write-Host "Upload this ZIP: $Archive"
    Write-Host "Original config restored. No database or secrets included."
    $Status | Format-Table -AutoSize
}
if ($Fatal -or @($Status | Where-Object status -eq 'FAIL').Count -gt 0) { exit 1 }
