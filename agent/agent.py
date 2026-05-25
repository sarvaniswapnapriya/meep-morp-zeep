#!/usr/bin/env python3
"""
K8s Incident Response AI Agent  —  Gemini edition
---------------------------------------------------
Uses Google Gemini (free tier via google-genai SDK) instead of Anthropic.
Everything else is identical: kubectl for k8s, PyGithub for GitHub,
jira-python for Jira.

Usage:
    python agent.py

Requirements:
    pip install google-genai PyGithub jira python-dotenv requests
"""

import os
import sys
import json
import re
import subprocess
from datetime import datetime
from dotenv import load_dotenv

load_dotenv()

from google import genai
from github import Github
from jira import JIRA

# ── Config ────────────────────────────────────────────────────────────────────
GEMINI_API_KEY   = os.environ["GEMINI_API_KEY"]
GITHUB_TOKEN     = os.environ["GITHUB_TOKEN"]
GITHUB_REPO      = os.environ["GITHUB_REPO"]        # "username/k8s-incident-demo"
JIRA_SERVER      = os.environ["JIRA_SERVER"]        # "https://yourorg.atlassian.net"
JIRA_EMAIL       = os.environ["JIRA_EMAIL"]
JIRA_API_TOKEN   = os.environ["JIRA_API_TOKEN"]
JIRA_PROJECT_KEY = os.environ["JIRA_PROJECT_KEY"]   # "INC"
TARGET_SERVICE   = os.environ.get("TARGET_SERVICE", "orders-service")
K8S_NAMESPACE    = os.environ.get("K8S_NAMESPACE", "demo")

# Gemini model — gemini-2.0-flash is free and fast
GEMINI_MODEL = "gemini-2.0-flash"

# ── Terminal colours ──────────────────────────────────────────────────────────
class C:
    RESET  = "\033[0m"
    BOLD   = "\033[1m"
    BLUE   = "\033[94m"
    GREEN  = "\033[92m"
    YELLOW = "\033[93m"
    RED    = "\033[91m"
    CYAN   = "\033[96m"
    GRAY   = "\033[90m"

def banner(msg, colour=C.BLUE):
    w = 70
    print(f"\n{colour}{C.BOLD}{'─' * w}\n  {msg}\n{'─' * w}{C.RESET}")

def step(msg):  print(f"\n{C.CYAN}{C.BOLD}▶ {msg}{C.RESET}")
def ok(msg):    print(f"{C.GREEN}  ✓ {msg}{C.RESET}")
def warn(msg):  print(f"{C.YELLOW}  ⚠ {msg}{C.RESET}")
def info(msg):  print(f"{C.GRAY}  {msg}{C.RESET}")
def err(msg):   print(f"{C.RED}  ✗ {msg}{C.RESET}")


# ── Gemini helper ─────────────────────────────────────────────────────────────
def gemini_ask(prompt: str, max_tokens: int = 1024) -> str:
    """Send a prompt to Gemini and return the text response."""
    client = genai.Client(api_key=GEMINI_API_KEY)
    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
    )
    return response.text.strip()

def gemini_ask_json(prompt: str) -> dict:
    """Ask Gemini for a JSON response; strip fences and parse."""
    raw = gemini_ask(prompt)
    cleaned = re.sub(r"```(?:json)?", "", raw).strip().rstrip("```").strip()
    return json.loads(cleaned)


# ── Kubernetes helpers (kubectl subprocess) ───────────────────────────────────
def kubectl(*args) -> str:
    cmd = ["kubectl", "-n", K8S_NAMESPACE] + list(args)
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    return (result.stdout + result.stderr).strip()

def get_pod_status() -> dict:
    raw = kubectl("get", "pods", "-l", f"app={TARGET_SERVICE}", "-o", "json")
    try:
        data = json.loads(raw)
        pods = []
        for item in data.get("items", []):
            name  = item["metadata"]["name"]
            phase = item["status"].get("phase", "Unknown")
            conditions = {c["type"]: c["status"]
                          for c in item["status"].get("conditions", [])}
            containers = []
            for cs in item["status"].get("containerStatuses", []):
                containers.append({
                    "name": cs["name"],
                    "ready": cs["ready"],
                    "restarts": cs["restartCount"],
                    "state": list(cs.get("state", {}).keys()),
                })
            pods.append({
                "name": name, "phase": phase,
                "conditions": conditions, "containers": containers,
            })
        return {"pods": pods, "raw_count": len(pods)}
    except json.JSONDecodeError:
        return {"error": raw}

def get_rollout_status() -> str:
    return kubectl("rollout", "status",
                   f"deployment/{TARGET_SERVICE}", "--timeout=5s")

def get_pod_logs(lines: int = 60) -> str:
    return kubectl("logs", f"deployment/{TARGET_SERVICE}",
                   "--tail", str(lines), "--all-containers")

def get_deployment_yaml() -> str:
    return kubectl("get", "deployment", TARGET_SERVICE, "-o", "yaml")

def get_events() -> str:
    return kubectl("get", "events",
                   "--field-selector",
                   f"involvedObject.name={TARGET_SERVICE}",
                   "--sort-by=.lastTimestamp")


# ── GitHub helpers ────────────────────────────────────────────────────────────
def get_recent_commits(limit: int = 10):
    repo = Github(GITHUB_TOKEN).get_repo(GITHUB_REPO)
    return [
        {
            "sha":     c.sha[:8],
            "message": c.commit.message.strip(),
            "author":  c.commit.author.name,
            "date":    c.commit.author.date.isoformat(),
        }
        for c in repo.get_commits()[:limit]
    ]

def get_file_history(filepath: str, limit: int = 5):
    repo = Github(GITHUB_TOKEN).get_repo(GITHUB_REPO)
    return [
        {
            "sha":     c.sha[:8],
            "message": c.commit.message.strip(),
            "author":  c.commit.author.name,
            "date":    c.commit.author.date.isoformat(),
        }
        for c in repo.get_commits(path=filepath)[:limit]
    ]

def get_diff_for_commit(sha: str) -> str:
    repo   = Github(GITHUB_TOKEN).get_repo(GITHUB_REPO)
    commit = repo.get_commit(sha)
    diffs  = []
    for f in commit.files[:5]:
        diffs.append(f"--- {f.filename} ---\n{f.patch or '(binary)'}")
    return "\n\n".join(diffs)


# ── Jira helpers ──────────────────────────────────────────────────────────────
def _jira() -> JIRA:
    return JIRA(server=JIRA_SERVER,
                basic_auth=(JIRA_EMAIL, JIRA_API_TOKEN))

def create_jira_incident(summary: str, description: str,
                          priority: str = "High") -> str:
    issue = _jira().create_issue(fields={
        "project":     {"key": JIRA_PROJECT_KEY},
        "summary":     summary,
        "description": description,
        "issuetype":   {"name": "Bug"},
        "priority":    {"name": priority},
        "labels":      ["incident", "auto-detected", "kubernetes", TARGET_SERVICE],
    })
    return issue.key

def update_jira_issue(issue_key: str, comment: str):
    _jira().add_comment(issue_key, comment)
    ok(f"Jira {issue_key} updated with RCA comment")


# ── Agent orchestrator ────────────────────────────────────────────────────────
def run_agent():
    banner(f"K8s Incident Response Agent  |  target: {TARGET_SERVICE}", C.BLUE)
    print(f"{C.GRAY}  namespace={K8S_NAMESPACE}  repo={GITHUB_REPO}  "
          f"llm={GEMINI_MODEL}  jira={JIRA_SERVER}{C.RESET}")

    # ── Phase 1: Gather Kubernetes data ──────────────────────────────────────
    step("Phase 1/5 — Gathering Kubernetes data")
    pod_status     = get_pod_status()
    rollout_status = get_rollout_status()
    pod_logs       = get_pod_logs(80)
    events         = get_events()
    deployment_env = get_deployment_yaml()
    ok("Pod status, logs, events, deployment YAML collected")

    pods      = pod_status.get("pods", [])
    unhealthy = [p for p in pods
                 if not all(cs["ready"] for cs in p.get("containers", []))]
    if unhealthy:
        warn(f"{len(unhealthy)}/{len(pods)} pods NOT ready")
    else:
        info("All pods ready — proceeding with full analysis anyway")

    # ── Phase 2: Gemini analyses k8s findings ────────────────────────────────
    step("Phase 2/5 — Gemini analysis of Kubernetes data")

    k8s_prompt = f"""You are an SRE investigating a production incident.

## Pod Status (JSON)
{json.dumps(pod_status, indent=2)}

## Rollout Status
{rollout_status}

## Application Logs (last 80 lines)
{pod_logs}

## Kubernetes Events
{events}

## Deployment YAML
{deployment_env}

Analyse these findings. Respond ONLY with a valid JSON object — no markdown fences, no preamble:
{{
  "severity": "Critical|High|Medium|Low",
  "failure_mode": "<one-line summary>",
  "key_log_excerpt": "<verbatim excerpt from logs showing the error>",
  "suspect_config": {{"key": "<env var name>", "value": "<current bad value>", "expected": "<correct value>"}},
  "git_search_hint": "<what to look for in recent commits / YAML diffs>"
}}"""

    info(f"Asking {GEMINI_MODEL} to analyse k8s data …")
    try:
        k8s_analysis = gemini_ask_json(k8s_prompt)
        ok(f"Failure: {k8s_analysis['failure_mode']}")
        ok(f"Severity: {k8s_analysis['severity']}")
        ok(f"Suspect config: {k8s_analysis.get('suspect_config', {})}")
    except (json.JSONDecodeError, KeyError) as e:
        warn(f"JSON parse failed ({e}); falling back to raw text")
        raw = gemini_ask(k8s_prompt)
        k8s_analysis = {"raw": raw, "severity": "High",
                        "failure_mode": raw[:120]}

    # ── Phase 3: GitHub root-cause search ────────────────────────────────────
    step("Phase 3/5 — Searching GitHub for root cause")

    recent_commits = get_recent_commits(10)
    ok(f"Fetched {len(recent_commits)} recent commits")

    deployment_file = "k8s/orders-service.yaml"
    try:
        file_history = get_file_history(deployment_file, 3)
        culprit_sha  = file_history[0]["sha"] if file_history else None
        culprit_diff = get_diff_for_commit(culprit_sha) if culprit_sha else "N/A"
        ok(f"Deployment file last changed in commit: {culprit_sha}")
    except Exception as e:
        warn(f"GitHub file history unavailable: {e}")
        file_history, culprit_sha, culprit_diff = [], None, "N/A"

    git_prompt = f"""You are an SRE performing root cause analysis.

## Recent commits (newest first)
{json.dumps(recent_commits, indent=2)}

## Commit history for {deployment_file}
{json.dumps(file_history, indent=2)}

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

    info(f"Asking {GEMINI_MODEL} to correlate GitHub data …")
    try:
        git_analysis = gemini_ask_json(git_prompt)
        ok(f"Culprit commit: {git_analysis.get('culprit_commit_sha')} — "
           f"{git_analysis.get('culprit_commit_message','')[:60]}")
        ok(f"RCA: {git_analysis.get('root_cause_summary','')[:120]}")
    except (json.JSONDecodeError, KeyError) as e:
        warn(f"JSON parse failed ({e}); using raw")
        raw = gemini_ask(git_prompt)
        git_analysis = {"root_cause_summary": raw[:300],
                        "culprit_commit_sha": culprit_sha or "unknown"}

    # ── Phase 4: Create Jira incident ────────────────────────────────────────
    step("Phase 4/5 — Creating Jira incident ticket")

    severity     = k8s_analysis.get("severity", "High")
    jira_priority = "Critical" if severity == "Critical" else "High"
    now          = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")
    suspect      = k8s_analysis.get("suspect_config", {})
    rca          = git_analysis.get("root_cause_summary", "See analysis below.")
    culprit      = git_analysis.get("culprit_commit_sha", "unknown")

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
kubectl apply -f k8s/orders-service-fixed.yaml
kubectl rollout status deployment/orders-service -n {K8S_NAMESPACE}
{{code}}

_Auto-created by K8s Incident Response Agent using Google Gemini {GEMINI_MODEL}._"""

    jira_summary = (
        f"[{severity}] {TARGET_SERVICE}: Redis connection failure — "
        f"invalid hostname ({suspect.get('value','redis-prd')})"
    )

    try:
        issue_key = create_jira_incident(jira_summary, description, jira_priority)
        ok(f"Jira issue created: {issue_key}  →  {JIRA_SERVER}/browse/{issue_key}")
    except Exception as e:
        err(f"Jira creation failed: {e}")
        issue_key = None

    # ── Phase 5: Generate RCA note + update ticket ───────────────────────────
    step("Phase 5/5 — Generating final RCA + remediation notes")

    fix_prompt = f"""Write a concise post-incident RCA note (under 300 words) for a Jira comment.
Include:
1. Brief timeline: detection → root cause → fix
2. Exact remediation command (kubectl patch or apply)
3. Three prevention steps to avoid recurrence

Plain text, bullet list is fine. No markdown headers.

Context:
- Service: {TARGET_SERVICE}
- Bad env var: REDIS_HOST={suspect.get("value","redis-prd")}
- Correct value: {suspect.get("expected","redis")}
- Introduced in commit: {culprit}
- Fix manifest: k8s/orders-service-fixed.yaml"""

    rca_notes = gemini_ask(fix_prompt)

    if issue_key:
        try:
            update_jira_issue(
                issue_key,
                f"*[AUTO-RCA] Final Root Cause Analysis & Remediation*\n\n{rca_notes}"
            )
        except Exception as e:
            warn(f"Could not update Jira ticket: {e}")

    # ── Summary ───────────────────────────────────────────────────────────────
    banner("Agent Run Complete", C.GREEN)
    print(f"\n{C.BOLD}  Summary{C.RESET}")
    print(f"  Service      : {C.YELLOW}{TARGET_SERVICE}{C.RESET}")
    print(f"  Severity     : {C.RED}{severity}{C.RESET}")
    print(f"  Root cause   : {C.YELLOW}{git_analysis.get('root_cause_summary','')[:80]}…{C.RESET}")
    print(f"  Culprit SHA  : {C.CYAN}{culprit}{C.RESET}")
    if issue_key:
        print(f"  Jira ticket  : {C.GREEN}{issue_key}  →  {JIRA_SERVER}/browse/{issue_key}{C.RESET}")
    print(f"\n{C.BOLD}  Recommended fix:{C.RESET}")
    print(f"  {C.GREEN}kubectl apply -f k8s/orders-service-fixed.yaml{C.RESET}")
    print(f"  {C.GREEN}kubectl rollout status deployment/{TARGET_SERVICE} -n {K8S_NAMESPACE}{C.RESET}\n")


if __name__ == "__main__":
    try:
        run_agent()
    except KeyboardInterrupt:
        print("\nInterrupted.")
        sys.exit(0)
    except Exception as exc:
        err(f"Agent crashed: {exc}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
