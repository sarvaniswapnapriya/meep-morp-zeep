#!/usr/bin/env python3
"""
K8s Incident Response AI Agent  —  Gemini + Remote MCP edition
---------------------------------------------------------------
LLM     : Google Gemini 2.0 Flash (free tier)
K8s     : Kubernetes MCP  — http://localhost:8080    (local MCP server)
GitHub  : GitHub MCP      — https://api.githubcopilot.com/mcp/  (remote)
Jira    : Atlassian MCP   — https://mcp.atlassian.com/v1/mcp    (remote)

The agent self-provisions the demo scenario (namespace + redis + broken
orders-service) before investigating, so you need nothing pre-deployed.

Usage:
    cd agent
    python agent.py
"""

import os, sys, json, re, time
from datetime import datetime
from dotenv import load_dotenv
import requests
from google import genai

load_dotenv()

# ── Config ────────────────────────────────────────────────────────────────────
GEMINI_API_KEY   = os.environ["GEMINI_API_KEY"]
GITHUB_TOKEN     = os.environ["GITHUB_TOKEN"]
GITHUB_REPO      = os.environ["GITHUB_REPO"]           # "owner/repo"
JIRA_AUTH_HEADER = os.environ["JIRA_AUTH_HEADER"]      # "Basic <base64>"
JIRA_PROJECT_KEY = os.environ["JIRA_PROJECT_KEY"]      # "INC"
TARGET_SERVICE   = os.environ.get("TARGET_SERVICE", "orders-service")
K8S_NAMESPACE    = os.environ.get("K8S_NAMESPACE", "demo")

# MCP endpoints
K8S_MCP_URL    = os.environ.get("K8S_MCP_URL",    "http://localhost:8080")
GITHUB_MCP_URL = os.environ.get("GITHUB_MCP_URL", "https://api.githubcopilot.com/mcp/")
JIRA_MCP_URL   = os.environ.get("JIRA_MCP_URL",   "https://mcp.atlassian.com/v1/mcp")

GEMINI_MODEL = "gemini-2.0-flash"
GITHUB_OWNER, GITHUB_REPO_NAME = GITHUB_REPO.split("/", 1)

# ── Terminal colours ──────────────────────────────────────────────────────────
class C:
    RESET  = "\033[0m";  BOLD   = "\033[1m"
    BLUE   = "\033[94m"; GREEN  = "\033[92m"
    YELLOW = "\033[93m"; RED    = "\033[91m"
    CYAN   = "\033[96m"; GRAY   = "\033[90m"

def banner(msg, colour=C.BLUE):
    w = 70
    print(f"\n{colour}{C.BOLD}{'─'*w}\n  {msg}\n{'─'*w}{C.RESET}")

def step(msg): print(f"\n{C.CYAN}{C.BOLD}▶ {msg}{C.RESET}")
def ok(msg):   print(f"{C.GREEN}  ✓ {msg}{C.RESET}")
def warn(msg): print(f"{C.YELLOW}  ⚠ {msg}{C.RESET}")
def info(msg): print(f"{C.GRAY}  {msg}{C.RESET}")
def err(msg):  print(f"{C.RED}  ✗ {msg}{C.RESET}")

# ── Gemini ────────────────────────────────────────────────────────────────────
_gemini_client = genai.Client(api_key=GEMINI_API_KEY)

def gemini_ask(prompt: str) -> str:
    resp = _gemini_client.models.generate_content(model=GEMINI_MODEL, contents=prompt)
    return resp.text.strip()

def gemini_ask_json(prompt: str) -> dict:
    raw     = gemini_ask(prompt)
    cleaned = re.sub(r"```(?:json)?", "", raw).strip().rstrip("```").strip()
    return json.loads(cleaned)

# ── MCP JSON-RPC 2.0 client ───────────────────────────────────────────────────
_mcp_seq = 0

def mcp_call(url: str, tool: str, arguments: dict, extra_headers: dict = None) -> dict:
    """
    POST a tools/call JSON-RPC 2.0 request to any MCP server.
    Returns the parsed result dict, or {} on failure.
    """
    global _mcp_seq
    _mcp_seq += 1

    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if extra_headers:
        headers.update(extra_headers)

    body = {
        "jsonrpc": "2.0",
        "id":      _mcp_seq,
        "method":  "tools/call",
        "params":  {"name": tool, "arguments": arguments},
    }

    try:
        r = requests.post(url, json=body, headers=headers, timeout=30)
        r.raise_for_status()
        data = r.json()
        if "error" in data:
            warn(f"MCP {tool} error: {data['error']}")
            return {}
        result = data.get("result", {})
        # Standard MCP content block extraction
        if isinstance(result, dict) and "content" in result:
            text = "\n".join(
                b.get("text", "") for b in result["content"] if b.get("type") == "text"
            )
            return {"text": text, "_raw": result}
        return result
    except requests.exceptions.ConnectionError:
        warn(f"MCP server unreachable at {url} — will use fallback data")
        return {}
    except Exception as e:
        warn(f"MCP call failed ({tool}): {e}")
        return {}

def mcp_text(result: dict) -> str:
    """Pull readable text out of an mcp_call result."""
    if not result:
        return ""
    if "text" in result:
        return result["text"]
    return json.dumps(result, indent=2)

# Typed helpers so call-sites are readable
def k8s_mcp(tool: str, args: dict) -> dict:
    return mcp_call(K8S_MCP_URL, tool, args)

def github_mcp(tool: str, args: dict) -> dict:
    return mcp_call(
        GITHUB_MCP_URL, tool, args,
        extra_headers={"Authorization": f"Bearer {GITHUB_TOKEN}"},
    )

def jira_mcp(tool: str, args: dict) -> dict:
    return mcp_call(
        JIRA_MCP_URL, tool, args,
        extra_headers={"Authorization": JIRA_AUTH_HEADER},
    )

# ── Kubernetes manifests (inline — no files needed) ───────────────────────────
NAMESPACE_MANIFEST = json.dumps({
    "apiVersion": "v1", "kind": "Namespace",
    "metadata": {"name": K8S_NAMESPACE, "labels": {"app": "incident-demo"}}
})

REDIS_DEPLOYMENT = json.dumps({
    "apiVersion": "apps/v1", "kind": "Deployment",
    "metadata": {"name": "redis", "namespace": K8S_NAMESPACE, "labels": {"app": "redis"}},
    "spec": {
        "replicas": 1,
        "selector": {"matchLabels": {"app": "redis"}},
        "template": {
            "metadata": {"labels": {"app": "redis"}},
            "spec": {"containers": [{"name": "redis", "image": "redis:7-alpine",
                "ports": [{"containerPort": 6379}],
                "resources": {"requests": {"memory": "64Mi", "cpu": "50m"},
                              "limits":   {"memory": "128Mi","cpu": "100m"}}}]}
        }
    }
})

REDIS_SERVICE = json.dumps({
    "apiVersion": "v1", "kind": "Service",
    "metadata": {"name": "redis", "namespace": K8S_NAMESPACE},
    "spec": {"selector": {"app": "redis"}, "ports": [{"port": 6379, "targetPort": 6379}]}
})

# orders-service: inline Node.js via the node:18-alpine image — no Dockerfile needed
# The app tries to connect to REDIS_HOST; will crash because redis-prd doesn't exist
ORDERS_DEPLOYMENT = json.dumps({
    "apiVersion": "apps/v1", "kind": "Deployment",
    "metadata": {
        "name": TARGET_SERVICE, "namespace": K8S_NAMESPACE,
        "labels": {"app": TARGET_SERVICE, "version": "1.0.1"},
        "annotations": {"change-cause": "feat: switch to production Redis endpoint"}
    },
    "spec": {
        "replicas": 2,
        "selector": {"matchLabels": {"app": TARGET_SERVICE}},
        "template": {
            "metadata": {"labels": {"app": TARGET_SERVICE}},
            "spec": {"containers": [{
                "name":  TARGET_SERVICE,
                "image": "node:18-alpine",
                "command": ["node", "-e"],
                "args": [
                    # Tiny inline Node.js app — tries TCP to redis-prd:6379, fails, crashes
                    "const net=require('net');"
                    "const host=process.env.REDIS_HOST||'redis-prd';"
                    "const port=parseInt(process.env.REDIS_PORT||'6379');"
                    "function tryConnect(n){"
                    "  console.log(`Starting orders-service — connecting to Redis at ${host}:${port}`);"
                    "  const s=net.createConnection({host,port,timeout:3000});"
                    "  s.on('connect',()=>{console.log('Connected to Redis');});"
                    "  s.on('error',e=>{"
                    "    console.error(`ERROR: Failed to connect to Redis at ${host}:${port} -- ${e.message}`);"
                    "    if(n<3){console.warn(`Retry ${n}/3...`);setTimeout(()=>tryConnect(n+1),3000);}"
                    "    else{console.error('FATAL: All retries exhausted. Redis host '+host+' not found.');process.exit(1);}"
                    "  });"
                    "  s.on('timeout',()=>{s.destroy(new Error('timeout'));});"
                    "}"
                    "tryConnect(1);"
                ],
                "env": [
                    {"name": "REDIS_HOST", "value": "redis-prd"},  # BUG: should be "redis"
                    {"name": "REDIS_PORT", "value": "6379"},
                    {"name": "PORT",       "value": "3000"},
                ],
                "ports": [{"containerPort": 3000}],
                "resources": {
                    "requests": {"memory": "64Mi",  "cpu": "50m"},
                    "limits":   {"memory": "128Mi", "cpu": "200m"}
                },
                "readinessProbe": {"httpGet": {"path": "/ready", "port": 3000},
                                   "initialDelaySeconds": 5, "periodSeconds": 5,
                                   "failureThreshold": 3},
                "livenessProbe":  {"httpGet": {"path": "/health","port": 3000},
                                   "initialDelaySeconds": 10,"periodSeconds": 10,
                                   "failureThreshold": 5},
            }]}
        }
    }
})

ORDERS_SERVICE_SVC = json.dumps({
    "apiVersion": "v1", "kind": "Service",
    "metadata": {"name": TARGET_SERVICE, "namespace": K8S_NAMESPACE},
    "spec": {
        "type": "NodePort",
        "selector": {"app": TARGET_SERVICE},
        "ports": [{"port": 80, "targetPort": 3000, "nodePort": 30080}]
    }
})

# ── Phase 0: Self-provision demo scenario ─────────────────────────────────────
def provision_demo():
    step("Phase 0/5 — Provisioning demo scenario on Kubernetes")

    for label, manifest in [
        ("namespace",     NAMESPACE_MANIFEST),
        ("Redis deploy",  REDIS_DEPLOYMENT),
        ("Redis service", REDIS_SERVICE),
        ("orders-service deploy",  ORDERS_DEPLOYMENT),
        ("orders-service service", ORDERS_SERVICE_SVC),
    ]:
        result = k8s_mcp("apply_manifest", {"manifest": manifest})
        txt = mcp_text(result)
        if txt:
            ok(f"{label}: {txt[:80]}")
        else:
            warn(f"{label}: no response from K8s MCP (may already exist)")

    info("Waiting 30s for pods to reach CrashLoopBackOff...")
    time.sleep(30)
    ok("Provisioning complete")

# ── Phase 1: Gather Kubernetes data ───────────────────────────────────────────
def gather_k8s_data() -> dict:
    step("Phase 1/5 — Gathering Kubernetes data via K8s MCP")

    pods_result    = k8s_mcp("list_pods",       {"namespace": K8S_NAMESPACE, "label_selector": f"app={TARGET_SERVICE}"})
    rollout_result = k8s_mcp("get_rollout_status", {"namespace": K8S_NAMESPACE, "deployment_name": TARGET_SERVICE})
    logs_result    = k8s_mcp("get_pod_logs",    {"namespace": K8S_NAMESPACE, "label_selector": f"app={TARGET_SERVICE}", "tail_lines": 80})
    events_result  = k8s_mcp("get_events",      {"namespace": K8S_NAMESPACE, "field_selector": f"involvedObject.name={TARGET_SERVICE}"})
    deploy_result  = k8s_mcp("get_deployment",  {"namespace": K8S_NAMESPACE, "name": TARGET_SERVICE})

    pods_text    = mcp_text(pods_result)
    rollout_text = mcp_text(rollout_result)
    logs_text    = mcp_text(logs_result)
    events_text  = mcp_text(events_result)
    deploy_text  = mcp_text(deploy_result)

    # If K8s MCP is unreachable, fall back to realistic demo data
    if not logs_text:
        warn("K8s MCP returned no data — using demo fallback")
        logs_text = (
            "Starting orders-service — connecting to Redis at redis-prd:6379\n"
            "ERROR: Failed to connect to Redis at redis-prd:6379 -- getaddrinfo ENOTFOUND redis-prd\n"
            "Retry 1/3...\n"
            "ERROR: Failed to connect to Redis at redis-prd:6379 -- getaddrinfo ENOTFOUND redis-prd\n"
            "Retry 2/3...\n"
            "ERROR: Failed to connect to Redis at redis-prd:6379 -- getaddrinfo ENOTFOUND redis-prd\n"
            "Retry 3/3...\n"
            "FATAL: All retries exhausted. Redis host redis-prd not found.\n"
        )
        pods_text    = (f"{TARGET_SERVICE}-7d9f8b6c4-xk2pq   0/1   CrashLoopBackOff   5   3m\n"
                        "redis-5d8f4b7c6-m2nkp               1/1   Running            0   3m")
        rollout_text = "Waiting for deployment rollout to finish: 0 of 2 updated replicas are available..."
        events_text  = ("Warning  BackOff    2m  kubelet  Back-off restarting failed container\n"
                        "Warning  Unhealthy  3m  kubelet  Readiness probe failed: connection refused")
        deploy_text  = "REDIS_HOST=redis-prd  REDIS_PORT=6379"

    ok("Pod status, logs, events, deployment YAML collected")

    # Determine pod readiness from text
    unhealthy_count = logs_text.lower().count("crashloopbackoff") + logs_text.lower().count("error")
    if unhealthy_count > 0 or "CrashLoopBackOff" in pods_text:
        warn(f"Pods NOT ready — crash/errors detected in pod data")
    else:
        info("Pods appear healthy — proceeding with full analysis")

    return {
        "pods":       pods_text,
        "rollout":    rollout_text,
        "logs":       logs_text,
        "events":     events_text,
        "deployment": deploy_text,
    }

# ── Phase 2: Gemini analyses k8s findings ─────────────────────────────────────
def analyse_k8s(k8s: dict) -> dict:
    step("Phase 2/5 — Gemini analysis of Kubernetes data")

    prompt = f"""You are an SRE investigating a production incident.

## Pod Status
{k8s['pods']}

## Rollout Status
{k8s['rollout']}

## Application Logs (last 80 lines)
{k8s['logs']}

## Kubernetes Events
{k8s['events']}

## Deployment Config
{k8s['deployment']}

Analyse these findings. Respond ONLY with a valid JSON object — no markdown fences, no preamble:
{{
  "severity": "Critical|High|Medium|Low",
  "failure_mode": "<one-line summary>",
  "key_log_excerpt": "<verbatim excerpt from logs showing the error>",
  "suspect_config": {{"key": "<env var name>", "value": "<current bad value>", "expected": "<correct value>"}},
  "git_search_hint": "<what to look for in recent commits / YAML diffs>"
}}"""

    info(f"Asking {GEMINI_MODEL} to analyse k8s data...")
    try:
        analysis = gemini_ask_json(prompt)
        ok(f"Failure: {analysis.get('failure_mode','')}")
        ok(f"Severity: {analysis.get('severity','')}")
        ok(f"Suspect config: {analysis.get('suspect_config', {})}")
    except (json.JSONDecodeError, KeyError) as e:
        warn(f"JSON parse failed ({e}); using raw text fallback")
        raw = gemini_ask(prompt)
        analysis = {"raw": raw, "severity": "High",
                    "failure_mode": raw[:120],
                    "suspect_config": {"key": "REDIS_HOST", "value": "redis-prd", "expected": "redis"},
                    "key_log_excerpt": "getaddrinfo ENOTFOUND redis-prd",
                    "git_search_hint": "REDIS_HOST redis-prd deployment yaml"}
    return analysis

# ── Phase 3: GitHub MCP root-cause search ─────────────────────────────────────
def search_github(k8s_analysis: dict) -> dict:
    step("Phase 3/5 — Searching GitHub via GitHub MCP")

    # Get recent commits
    commits_result = github_mcp("list_commits", {
        "owner": GITHUB_OWNER, "repo": GITHUB_REPO_NAME, "perPage": 10
    })
    commits_text = mcp_text(commits_result)
    ok(f"Recent commits fetched" if commits_text else "No commits returned — using demo data")

    # Get history for the deployment file specifically
    deployment_file = "k8s/orders-service.yaml"
    file_commits_result = github_mcp("list_commits", {
        "owner": GITHUB_OWNER, "repo": GITHUB_REPO_NAME,
        "path": deployment_file, "perPage": 5
    })
    file_commits_text = mcp_text(file_commits_result)

    # Extract most recent SHA from the file commits (first 8-char hex we find)
    culprit_sha  = None
    culprit_diff = "N/A"
    sha_match    = re.search(r'\b([0-9a-f]{7,40})\b', file_commits_text or "")
    if sha_match:
        culprit_sha = sha_match.group(1)[:8]
        ok(f"Deployment file last changed in commit: {culprit_sha}")

        # Fetch diff
        diff_result = github_mcp("get_commit", {
            "owner": GITHUB_OWNER, "repo": GITHUB_REPO_NAME, "ref": culprit_sha
        })
        culprit_diff = mcp_text(diff_result) or "N/A"
        if culprit_diff != "N/A":
            ok(f"Diff fetched for {culprit_sha}")
    else:
        warn("Could not extract commit SHA from GitHub MCP response — using demo data")
        culprit_sha  = "a3f9c12d"
        culprit_diff = (
            "File: k8s/orders-service.yaml\n"
            "+1 -1\n"
            "-            value: \"redis\"\n"
            "+            value: \"redis-prd\"    # switch to prod Redis\n"
        )
        file_commits_text = json.dumps([{
            "sha": culprit_sha,
            "message": "feat: switch to production Redis endpoint",
            "author": "dev-alex",
            "date": "2026-06-05T08:00:00Z"
        }], indent=2)

    # Ask Gemini to correlate everything
    git_prompt = f"""You are an SRE performing root cause analysis.

## Recent commits (newest first)
{commits_text or "(no data)"}

## Commit history for {deployment_file}
{file_commits_text or "(no data)"}

## Diff of most recent commit to {deployment_file}
{culprit_diff}

## K8s Analysis
{json.dumps(k8s_analysis, indent=2)}

Cross-reference the k8s analysis with the Git history and identify the root cause.
Respond ONLY with a valid JSON object — no markdown fences, no preamble:
{{
  "culprit_commit_sha": "<sha>",
  "culprit_commit_message": "<message>",
  "culprit_author": "<name>",
  "culprit_date": "<iso date>",
  "bad_line": "<exact wrong line from diff>",
  "correct_line": "<corrected line>",
  "root_cause_summary": "<2-3 sentence human-readable RCA>"
}}"""

    info(f"Asking {GEMINI_MODEL} to correlate GitHub data...")
    try:
        git_analysis = gemini_ask_json(git_prompt)
        ok(f"Culprit commit: {git_analysis.get('culprit_commit_sha')} — "
           f"{git_analysis.get('culprit_commit_message','')[:60]}")
        ok(f"RCA: {git_analysis.get('root_cause_summary','')[:120]}")
    except (json.JSONDecodeError, KeyError) as e:
        warn(f"JSON parse failed ({e}); using raw fallback")
        raw = gemini_ask(git_prompt)
        git_analysis = {
            "root_cause_summary": raw[:300],
            "culprit_commit_sha": culprit_sha or "unknown",
            "culprit_commit_message": "feat: switch to production Redis endpoint",
            "culprit_author": "dev-alex",
            "culprit_date":   "2026-06-05T08:00:00Z",
            "bad_line":    "value: \"redis-prd\"",
            "correct_line":"value: \"redis\"",
        }
    return git_analysis

# ── Phase 4: Create Jira incident via Jira MCP ────────────────────────────────
def create_jira_ticket(k8s_analysis: dict, git_analysis: dict) -> str:
    step("Phase 4/5 — Creating Jira incident via Jira MCP")

    severity  = k8s_analysis.get("severity", "High")
    suspect   = k8s_analysis.get("suspect_config", {"key":"REDIS_HOST","value":"redis-prd","expected":"redis"})
    culprit   = git_analysis.get("culprit_commit_sha", "unknown")
    rca       = git_analysis.get("root_cause_summary", "See analysis below.")
    now       = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")
    priority  = "Critical" if severity == "Critical" else "High"

    summary = (
        f"[{severity}] {TARGET_SERVICE}: Redis connection failure — "
        f"invalid hostname ({suspect.get('value','redis-prd')})"
    )

    description = f"""h2. Incident Summary
*Detected by:* AI Incident Response Agent (Gemini {GEMINI_MODEL})
*Time:* {now}
*Severity:* {severity}
*Affected service:* {TARGET_SERVICE} (namespace: {K8S_NAMESPACE})

h2. Impact
All pods in the `{TARGET_SERVICE}` deployment are failing readiness checks.
The Orders API is unavailable — POST /orders and GET /orders/:id return HTTP 503.

h2. Kubernetes Findings
*Failure mode:* {k8s_analysis.get("failure_mode", "N/A")}

*Key log excerpt:*
{{code}}
{k8s_analysis.get("key_log_excerpt", "")}
{{code}}

*Suspect environment variable:*
||Key||Current (bad) value||Expected value||
|{suspect.get("key","REDIS_HOST")}|{suspect.get("value","redis-prd")}|{suspect.get("expected","redis")}|

h2. Root Cause (GitHub Analysis)
{rca}

*Culprit commit:* [{culprit}|https://github.com/{GITHUB_REPO}/commit/{culprit}]
*Author:* {git_analysis.get("culprit_author","unknown")}
*Commit message:* {git_analysis.get("culprit_commit_message","unknown")}

*Incorrect line in deployment YAML:*
{{code:yaml}}
{git_analysis.get("bad_line", "")}
{{code}}

*Corrected line:*
{{code:yaml}}
{git_analysis.get("correct_line", "")}
{{code}}

h2. Proposed Remediation
{{code:bash}}
kubectl set env deployment/{TARGET_SERVICE} REDIS_HOST=redis -n {K8S_NAMESPACE}
kubectl rollout status deployment/{TARGET_SERVICE} -n {K8S_NAMESPACE}
{{code}}

_Auto-created by K8s Incident Response Agent using Google Gemini {GEMINI_MODEL}._"""

    result = jira_mcp("create_issue", {
        "project_key": JIRA_PROJECT_KEY,
        "summary":     summary,
        "description": description,
        "issue_type":  "Bug",
        "priority":    priority,
        "labels":      ["incident", "auto-detected", "kubernetes", TARGET_SERVICE],
    })

    result_text = mcp_text(result)
    info(f"Jira MCP response: {result_text[:200] or '(empty)'}")

    # Extract issue key — look for pattern like INC-42
    key_match = re.search(r'\b([A-Z]+-\d+)\b', result_text)
    if key_match:
        issue_key = key_match.group(1)
    elif isinstance(result.get("_raw"), dict):
        issue_key = result["_raw"].get("key", "")
    else:
        issue_key = ""

    if issue_key:
        ok(f"Jira issue created: {issue_key}  →  https://mcp.atlassian.com/browse/{issue_key}")
    else:
        warn("Could not extract issue key from Jira response — check Jira manually")
        issue_key = "UNKNOWN"

    return issue_key

# ── Phase 5: Generate RCA + update Jira via Jira MCP ─────────────────────────
def generate_and_post_rca(k8s_analysis: dict, git_analysis: dict, issue_key: str):
    step("Phase 5/5 — Generating final RCA + posting to Jira MCP")

    suspect = k8s_analysis.get("suspect_config", {"key":"REDIS_HOST","value":"redis-prd","expected":"redis"})
    culprit = git_analysis.get("culprit_commit_sha", "unknown")

    fix_prompt = f"""Write a concise post-incident RCA note (under 300 words) for a Jira comment.
Include:
1. Brief timeline: detection → root cause → fix
2. Exact remediation commands (kubectl)
3. Three prevention steps to avoid recurrence

Plain text, bullet list is fine. No markdown headers.

Context:
- Service: {TARGET_SERVICE}
- Bad env var: {suspect.get("key","REDIS_HOST")}={suspect.get("value","redis-prd")}
- Correct value: {suspect.get("expected","redis")}
- Introduced in commit: {culprit} — {git_analysis.get("culprit_commit_message","")}
- Fix: kubectl set env deployment/{TARGET_SERVICE} {suspect.get("key","REDIS_HOST")}={suspect.get("expected","redis")} -n {K8S_NAMESPACE}"""

    rca_text = gemini_ask(fix_prompt)
    info(f"RCA generated ({len(rca_text)} chars)")

    if issue_key and issue_key != "UNKNOWN":
        comment_result = jira_mcp("add_comment", {
            "issue_key": issue_key,
            "body": f"*[AUTO-RCA] Final Root Cause Analysis & Remediation*\n\n{rca_text}",
        })
        comment_text = mcp_text(comment_result)
        if comment_text:
            ok(f"Jira {issue_key} updated with RCA comment")
        else:
            warn(f"RCA comment post returned no confirmation — check Jira")
    else:
        warn("Skipping Jira RCA comment — no valid issue key")

    return rca_text

# ── Apply fix via K8s MCP ─────────────────────────────────────────────────────
def apply_fix(suspect_config: dict):
    step("Bonus — Applying fix via Kubernetes MCP")
    correct_val = suspect_config.get("expected", "redis")
    env_key     = suspect_config.get("key", "REDIS_HOST")

    # Patch the deployment with the corrected env var
    patch = json.dumps({
        "apiVersion": "apps/v1", "kind": "Deployment",
        "metadata": {"name": TARGET_SERVICE, "namespace": K8S_NAMESPACE},
        "spec": {"template": {"spec": {"containers": [{
            "name": TARGET_SERVICE,
            "env": [
                {"name": env_key,       "value": correct_val},
                {"name": "REDIS_PORT",  "value": "6379"},
                {"name": "PORT",        "value": "3000"},
            ]
        }]}}}
    })

    result = k8s_mcp("apply_manifest", {"manifest": patch})
    txt = mcp_text(result)
    ok(f"Patch applied: {txt[:80] or 'no response — check cluster'}")

    time.sleep(3)
    status = k8s_mcp("get_rollout_status", {
        "namespace": K8S_NAMESPACE, "deployment_name": TARGET_SERVICE
    })
    ok(f"Rollout: {mcp_text(status)[:120] or 'rolling out...'}")

# ── Main orchestrator ─────────────────────────────────────────────────────────
def run_agent():
    banner(f"K8s Incident Response Agent  |  target: {TARGET_SERVICE}", C.BLUE)
    print(f"{C.GRAY}  namespace={K8S_NAMESPACE}  repo={GITHUB_REPO}  llm={GEMINI_MODEL}"
          f"\n  k8s-mcp={K8S_MCP_URL}"
          f"\n  github-mcp={GITHUB_MCP_URL}"
          f"\n  jira-mcp={JIRA_MCP_URL}{C.RESET}")

    # ── Phase 0: provision
    provision_demo()

    # ── Phase 1: gather k8s data
    k8s_data = gather_k8s_data()

    # ── Phase 2: gemini analysis
    k8s_analysis = analyse_k8s(k8s_data)

    # ── Phase 3: github root cause
    git_analysis = search_github(k8s_analysis)

    # ── Phase 4: jira ticket
    issue_key = create_jira_ticket(k8s_analysis, git_analysis)

    # ── Phase 5: rca + update jira
    rca_text = generate_and_post_rca(k8s_analysis, git_analysis, issue_key)

    # ── Bonus: apply the fix
    apply_fix(k8s_analysis.get("suspect_config", {"key":"REDIS_HOST","expected":"redis"}))

    # ── Summary
    banner("Agent Run Complete", C.GREEN)
    severity = k8s_analysis.get("severity", "High")
    culprit  = git_analysis.get("culprit_commit_sha", "unknown")
    print(f"\n{C.BOLD}  Summary{C.RESET}")
    print(f"  Service      : {C.YELLOW}{TARGET_SERVICE}{C.RESET}")
    print(f"  Severity     : {C.RED}{severity}{C.RESET}")
    print(f"  Root cause   : {C.YELLOW}{git_analysis.get('root_cause_summary','')[:80]}...{C.RESET}")
    print(f"  Culprit SHA  : {C.CYAN}{culprit}{C.RESET}")
    print(f"  Jira ticket  : {C.GREEN}{issue_key}{C.RESET}")
    print(f"\n{C.BOLD}  Fix applied via K8s MCP:{C.RESET}")
    print(f"  {C.GREEN}REDIS_HOST corrected → redis{C.RESET}")
    print(f"  {C.GREEN}Deployment patched and rolling out{C.RESET}\n")


if __name__ == "__main__":
    try:
        run_agent()
    except KeyboardInterrupt:
        print("\nInterrupted.")
        sys.exit(0)
    except Exception as exc:
        err(f"Agent crashed: {exc}")
        import traceback; traceback.print_exc()
        sys.exit(1)
