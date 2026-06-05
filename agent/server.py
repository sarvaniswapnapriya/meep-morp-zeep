#!/usr/bin/env python3
"""
K8s Incident Agent — Open WebUI compatible server
--------------------------------------------------
Exposes an OpenAI-compatible /v1/chat/completions endpoint so Open WebUI
can talk to it directly. When a user types a message, the agent runs and
streams progress back as chat tokens.

Usage:
    pip install fastapi uvicorn
    python server.py

Then in Open WebUI:
    Settings → Connections → Add OpenAI-compatible API
    URL: http://localhost:9090
    API Key: any-string
"""

import os
import sys
import json
import asyncio
import time
import uuid
from typing import AsyncGenerator

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse, JSONResponse
from dotenv import load_dotenv

load_dotenv()

# Import all agent functions
sys.path.insert(0, os.path.dirname(__file__))
from agent import (
    get_pod_status, get_rollout_status, get_pod_logs,
    get_deployment_yaml, get_events,
    get_recent_commits, get_file_history, get_diff_for_commit,
    create_jira_incident, update_jira_issue,
    gemini_ask, gemini_ask_json,
    TARGET_SERVICE, K8S_NAMESPACE, GITHUB_REPO, JIRA_SERVER,
    GROQ_MODEL,
)

app = FastAPI(title="K8s Incident Agent API")

SYSTEM_PROMPT = f"""You are an AI-powered Kubernetes Incident Response Agent.

You are connected to:
- Kubernetes cluster (namespace: {K8S_NAMESPACE})
- GitHub repo: {GITHUB_REPO}
- Jira: {JIRA_SERVER}
- Target service: {TARGET_SERVICE}

When the user asks you to investigate, run a full incident analysis:
1. Inspect pod health, logs, and events
2. Identify the root cause using AI analysis
3. Search GitHub for the culprit commit
4. Create a Jira incident ticket
5. Propose the fix

You can also answer general questions about Kubernetes, incident response, and the project."""


# ── OpenAI-compatible models endpoint ────────────────────────────────────────
@app.get("/v1/models")
async def list_models():
    return {
        "object": "list",
        "data": [{
            "id": "k8s-incident-agent",
            "object": "model",
            "created": int(time.time()),
            "owned_by": "local",
        }]
    }


# ── Streaming response generator ──────────────────────────────────────────────
async def run_agent_stream(user_message: str) -> AsyncGenerator[str, None]:
    """Run the incident agent and yield SSE chunks compatible with OpenAI format."""

    request_id = f"chatcmpl-{uuid.uuid4().hex[:8]}"

    def chunk(content: str) -> str:
        payload = {
            "id": request_id,
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": "k8s-incident-agent",
            "choices": [{
                "index": 0,
                "delta": {"content": content},
                "finish_reason": None,
            }]
        }
        return f"data: {json.dumps(payload)}\n\n"

    def done_chunk() -> str:
        payload = {
            "id": request_id,
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": "k8s-incident-agent",
            "choices": [{
                "index": 0,
                "delta": {},
                "finish_reason": "stop",
            }]
        }
        return f"data: {json.dumps(payload)}\n\ndata: [DONE]\n\n"

    # Detect if user wants a full investigation
    investigate = any(w in user_message.lower() for w in [
        "investigate", "analyse", "analyze", "check", "debug",
        "what's wrong", "whats wrong", "failing", "broken", "incident", "run"
    ])

    if not investigate:
        # General question — just ask the LLM
        prompt = f"{SYSTEM_PROMPT}\n\nUser: {user_message}"
        response = gemini_ask(prompt, max_tokens=512)
        yield chunk(response)
        yield done_chunk()
        return

    # Full investigation flow
    try:
        yield chunk(f"## 🔍 K8s Incident Response Agent\n")
        yield chunk(f"**Target:** `{TARGET_SERVICE}` in namespace `{K8S_NAMESPACE}`\n\n")
        await asyncio.sleep(0.1)

        # ── Phase 1 ──────────────────────────────────────────────────────────
        yield chunk("---\n### ▶ Phase 1/5 — Gathering Kubernetes Data\n")
        await asyncio.sleep(0.1)

        pod_status     = get_pod_status()
        rollout_status = get_rollout_status()
        pod_logs       = get_pod_logs(80)
        events         = get_events()
        deployment_env = get_deployment_yaml()

        pods      = pod_status.get("pods", [])
        unhealthy = [p for p in pods if not all(
            cs["ready"] for cs in p.get("containers", [])
        )]

        yield chunk(f"✓ Pod status collected — **{len(unhealthy)}/{len(pods)} pods NOT ready**\n")
        yield chunk(f"✓ Logs, events, deployment YAML collected\n\n")
        await asyncio.sleep(0.1)

        # ── Phase 2 ──────────────────────────────────────────────────────────
        yield chunk("---\n### ▶ Phase 2/5 — AI Analysis of Kubernetes Data\n")
        yield chunk(f"_Asking {GROQ_MODEL} to analyse findings…_\n\n")
        await asyncio.sleep(0.1)

        k8s_prompt = f"""You are an SRE investigating a production incident.

## Pod Status
{json.dumps(pod_status, indent=2)}

## Rollout Status
{rollout_status}

## Application Logs (last 80 lines)
{pod_logs}

## Kubernetes Events
{events}

## Deployment YAML
{deployment_env}

Analyse these findings. Respond ONLY with a valid JSON object — no markdown fences:
{{
  "severity": "Critical|High|Medium|Low",
  "failure_mode": "<one-line summary>",
  "key_log_excerpt": "<verbatim excerpt from logs showing the error>",
  "suspect_config": {{"key": "<env var name>", "value": "<current bad value>", "expected": "<correct value>"}},
  "git_search_hint": "<what to look for in recent commits>"
}}"""

        import re
        try:
            k8s_analysis = gemini_ask_json(k8s_prompt)
            suspect = k8s_analysis.get("suspect_config", {})
            yield chunk(f"**Failure:** {k8s_analysis.get('failure_mode', 'N/A')}\n")
            yield chunk(f"**Severity:** `{k8s_analysis.get('severity', 'N/A')}`\n")
            yield chunk(f"**Suspect config:** `{suspect.get('key','?')}={suspect.get('value','?')}` (expected: `{suspect.get('expected','?')}`)\n\n")
        except Exception as e:
            k8s_analysis = {"severity": "High", "failure_mode": str(e)[:120], "suspect_config": {}}
            suspect = {}
            yield chunk(f"⚠ Analysis parse issue: {e}\n\n")

        await asyncio.sleep(0.1)

        # ── Phase 3 ──────────────────────────────────────────────────────────
        yield chunk("---\n### ▶ Phase 3/5 — Searching GitHub for Root Cause\n")
        await asyncio.sleep(0.1)

        recent_commits = get_recent_commits(10)
        yield chunk(f"✓ Fetched {len(recent_commits)} recent commits\n")

        deployment_file = "k8s/orders-service.yaml"
        try:
            file_history = get_file_history(deployment_file, 3)
            culprit_sha  = file_history[0]["sha"] if file_history else None
            culprit_diff = get_diff_for_commit(culprit_sha) if culprit_sha else "N/A"
            yield chunk(f"✓ Deployment file last changed in commit: `{culprit_sha}`\n\n")
        except Exception as e:
            file_history, culprit_sha, culprit_diff = [], None, "N/A"
            yield chunk(f"⚠ GitHub history unavailable: {e}\n\n")

        yield chunk(f"_Asking {GROQ_MODEL} to correlate commits with the error…_\n\n")

        git_prompt = f"""You are an SRE performing root cause analysis.

## Recent commits
{json.dumps(recent_commits, indent=2)}

## Commit history for {deployment_file}
{json.dumps(file_history, indent=2)}

## Diff of most recent commit
{culprit_diff}

## K8s Analysis
{json.dumps(k8s_analysis, indent=2)}

Respond ONLY with a valid JSON object — no markdown fences:
{{
  "culprit_commit_sha": "<sha>",
  "culprit_commit_message": "<message>",
  "culprit_author": "<name>",
  "culprit_date": "<iso date>",
  "bad_line": "<exact wrong line from diff>",
  "correct_line": "<corrected line>",
  "root_cause_summary": "<2-3 sentence human-readable RCA>"
}}"""

        try:
            git_analysis = gemini_ask_json(git_prompt)
            culprit = git_analysis.get("culprit_commit_sha", "unknown")
            yield chunk(f"**Culprit commit:** `{culprit}` — _{git_analysis.get('culprit_commit_message','')[:60]}_\n")
            yield chunk(f"**Author:** {git_analysis.get('culprit_author','unknown')}\n")
            yield chunk(f"**RCA:** {git_analysis.get('root_cause_summary','')}\n\n")
        except Exception as e:
            git_analysis = {"root_cause_summary": str(e)[:200], "culprit_commit_sha": culprit_sha or "unknown"}
            culprit = culprit_sha or "unknown"
            yield chunk(f"⚠ Git analysis issue: {e}\n\n")

        await asyncio.sleep(0.1)

        # ── Phase 4 ──────────────────────────────────────────────────────────
        yield chunk("---\n### ▶ Phase 4/5 — Creating Jira Incident Ticket\n")
        await asyncio.sleep(0.1)

        from datetime import datetime, timezone
        now      = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        severity = k8s_analysis.get("severity", "High")
        rca      = git_analysis.get("root_cause_summary", "See analysis.")

        description = f"""Incident Summary
Detected by: AI Incident Response Agent ({GROQ_MODEL})
Time: {now}
Severity: {severity}
Affected service: {TARGET_SERVICE} (namespace: {K8S_NAMESPACE})

Impact
All pods in the {TARGET_SERVICE} deployment are failing readiness checks.
Orders API unavailable — POST /orders and GET /orders/:id return HTTP 503.

Kubernetes Findings
Failure mode: {k8s_analysis.get('failure_mode', 'N/A')}

Key log excerpt:
{k8s_analysis.get('key_log_excerpt', '')}

Suspect environment variable:
Key: {suspect.get('key','REDIS_HOST')}
Current (bad) value: {suspect.get('value','redis-prd')}
Expected value: {suspect.get('expected','redis')}

Root Cause (GitHub Analysis)
{rca}

Culprit commit: {culprit}
https://github.com/{GITHUB_REPO}/commit/{culprit}
Author: {git_analysis.get('culprit_author','unknown')}
Commit message: {git_analysis.get('culprit_commit_message','unknown')}

Incorrect line: {git_analysis.get('bad_line', '')}
Corrected line: {git_analysis.get('correct_line', '')}

Proposed Remediation:
kubectl apply -f k8s/orders-service-fixed.yaml
kubectl rollout status deployment/orders-service -n {K8S_NAMESPACE}

Auto-created by K8s Incident Response Agent."""

        jira_summary = f"[{severity}] {TARGET_SERVICE}: Redis connection failure — invalid hostname ({suspect.get('value','redis-prd')})"

        try:
            issue_key = create_jira_incident(jira_summary, description)
            yield chunk(f"✓ **Jira ticket created:** `{issue_key}`\n\n")
        except Exception as e:
            issue_key = None
            yield chunk(f"⚠ Jira creation failed: {e}\n\n")

        await asyncio.sleep(0.1)

        # ── Phase 5 ──────────────────────────────────────────────────────────
        yield chunk("---\n### ▶ Phase 5/5 — Generating RCA & Remediation Notes\n")
        await asyncio.sleep(0.1)

        fix_prompt = f"""Write a concise post-incident RCA note (under 300 words).
Include:
1. Brief timeline: detection → root cause → fix
2. Exact remediation command
3. Three prevention steps

Plain text, bullet list fine.

Context:
- Service: {TARGET_SERVICE}
- Bad env var: REDIS_HOST={suspect.get('value','redis-prd')}
- Correct value: {suspect.get('expected','redis')}
- Introduced in commit: {culprit}
- Fix manifest: k8s/orders-service-fixed.yaml"""

        rca_notes = gemini_ask(fix_prompt)

        if issue_key:
            try:
                update_jira_issue(issue_key, f"[AUTO-RCA] Final Root Cause Analysis & Remediation\n\n{rca_notes}")
                yield chunk(f"✓ Jira ticket `{issue_key}` updated with RCA\n\n")
            except Exception as e:
                yield chunk(f"⚠ Could not update Jira: {e}\n\n")

        # ── Final summary ─────────────────────────────────────────────────────
        yield chunk("---\n## ✅ Investigation Complete\n\n")
        yield chunk(f"| Field | Value |\n|---|---|\n")
        yield chunk(f"| Service | `{TARGET_SERVICE}` |\n")
        yield chunk(f"| Severity | `{severity}` |\n")
        yield chunk(f"| Culprit commit | `{culprit}` |\n")
        if issue_key:
            yield chunk(f"| Jira ticket | `{issue_key}` |\n")
        yield chunk(f"\n**Apply the fix:**\n```bash\nkubectl apply -f k8s/orders-service-fixed.yaml\nkubectl rollout status deployment/{TARGET_SERVICE} -n {K8S_NAMESPACE}\n```\n")

    except Exception as e:
        yield chunk(f"\n❌ **Agent error:** {e}\n")
        import traceback
        yield chunk(f"```\n{traceback.format_exc()}\n```\n")

    yield done_chunk()


# ── Chat completions endpoint ─────────────────────────────────────────────────
@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    body = await request.json()
    messages = body.get("messages", [])
    stream   = body.get("stream", True)

    # Get the last user message
    user_message = ""
    for msg in reversed(messages):
        if msg.get("role") == "user":
            user_message = msg.get("content", "")
            break

    if stream:
        return StreamingResponse(
            run_agent_stream(user_message),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    else:
        # Non-streaming: collect all chunks
        full_text = ""
        async for chunk in run_agent_stream(user_message):
            if chunk.startswith("data: ") and not chunk.strip().endswith("[DONE]"):
                try:
                    data = json.loads(chunk[6:])
                    content = data["choices"][0]["delta"].get("content", "")
                    full_text += content
                except Exception:
                    pass

        return JSONResponse({
            "id": f"chatcmpl-{uuid.uuid4().hex[:8]}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": "k8s-incident-agent",
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": full_text},
                "finish_reason": "stop",
            }]
        })


if __name__ == "__main__":
    import uvicorn
    print("\n🚀 K8s Incident Agent server starting...")
    print("   URL: http://localhost:9090")
    print("   Add to Open WebUI: Settings → Connections → http://localhost:9090")
    print("   API Key: any-string\n")
    uvicorn.run(app, host="0.0.0.0", port=9090)