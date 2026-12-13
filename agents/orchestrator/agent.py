import json
import logging
import os
from typing import AsyncGenerator
from google.adk.agents import BaseAgent, LoopAgent, SequentialAgent
from google.adk.agents.remote_a2a_agent import RemoteA2aAgent
from google.adk.events import Event, EventActions
from google.adk.agents.invocation_context import InvocationContext
from google.adk.agents.callback_context import CallbackContext
from opentelemetry import trace

from authenticated_httpx import create_authenticated_client

# --- Callbacks ---
def create_save_output_callback(key: str):
    """Creates a callback to save the agent's final response to session state."""
    def callback(callback_context: CallbackContext, **kwargs) -> None:
        ctx = callback_context
        # Find the last event from this agent that has content
        for event in reversed(ctx.session.events):
            if event.author == ctx.agent_name and event.content and event.content.parts:
                text = event.content.parts[0].text
                if text:
                    # Try to parse as JSON if it looks like it, for judge_feedback
                    if key == "judge_feedback" and text.strip().startswith("{"):
                        try:
                            ctx.state[key] = json.loads(text)
                        except json.JSONDecodeError:
                            ctx.state[key] = text
                    else:
                        ctx.state[key] = text
                    print(f"[{ctx.agent_name}] Saved output to state['{key}']")
                    return
    return callback

# --- Remote Agents ---
# These agents are running in their own containers. We connect to them via SimpleRemoteAgent.

# Default URLs assume local running on different ports if env vars are not set.
# Note: We use the base URL (e.g., http://localhost:8001) instead of the agent card URL.

# Connect to the Researcher (Localhost port 8001)
researcher_url = os.environ.get(
    "RESEARCHER_AGENT_CARD_URL",
    "http://localhost:8001/.well-known/agent.json"
)
researcher = RemoteA2aAgent(
    name="researcher",
    agent_card=researcher_url,
    description="Gathers information using Google Search.",
    # IMPORTANT: Save the output to state for the Judge to see
    after_agent_callback=create_save_output_callback("research_findings"),
    # IMPORTANT: httpx client with Id Token Authentication
    httpx_client=create_authenticated_client(researcher_url)
)

# Connect to the Judge (Localhost port 8002)
judge_url = os.environ.get(
    "JUDGE_AGENT_CARD_URL",
    "http://localhost:8002/.well-known/agent.json"
)
judge = RemoteA2aAgent(
    name="judge",
    agent_card=judge_url,
    description="Evaluates research.",
    after_agent_callback=create_save_output_callback("judge_feedback"),
    # IMPORTANT: httpx client with Id Token Authentication
    httpx_client=create_authenticated_client(judge_url)
)

# Content Builder (Localhost port 8003) - Implementation hidden for this lab
content_builder_url = os.environ.get(
    "CONTENT_BUILDER_AGENT_CARD_URL",
    "http://localhost:8003/.well-known/agent.json"
)
# What the content builder is sent. ADK sends a remote agent the session history
# back to that agent's last reply; the builder runs once, so by default it reads
# every round: each research version and each verdict.
#   BUILDER_HISTORY=full   (default) that whole history
#   BUILDER_HISTORY=final  the user's request, the last research and the last verdict
# Both variants are measured on every call: their sizes go on the orchestrator's
# invoke_agent content_builder span and in a log line, and with
# BUILDER_CAPTURE_DIR set both texts are written there as JSON for replay.
BUILDER_HISTORY = os.environ.get("BUILDER_HISTORY", "full")


def _has_text(event) -> bool:
    return bool(event.content and any(p.text and not p.thought for p in event.content.parts or []))


def _final_round_only(events):
    """The user's messages, the last researcher reply and the last judge reply."""
    last = {}
    for i, event in enumerate(events):
        if event.author in ("researcher", "judge") and _has_text(event):
            last[event.author] = i
    return [e for i, e in enumerate(events) if e.author == "user" or i in last.values()]


def _texts(parts):
    from google.adk.a2a import _compat

    return [_compat.part_text(p) for p in parts if _compat.is_text_part(p)]


def build_content_builder_message(ctx, name, part_converter):
    full_parts, context_id = content_builder._construct_message_parts_from_session(ctx)
    final_session = ctx.session.model_copy(update={"events": _final_round_only(ctx.session.events)})
    final_parts, _ = content_builder._construct_message_parts_from_session(
        ctx.model_copy(update={"session": final_session})
    )
    rounds = sum(1 for e in ctx.session.events if e.author == "researcher" and _has_text(e))
    full_text, final_text = _texts(full_parts), _texts(final_parts)
    sizes = {
        "builder.history": BUILDER_HISTORY,
        "builder.research_rounds": rounds,
        "builder.full.parts": len(full_text),
        "builder.full.chars": sum(map(len, full_text)),
        "builder.final.parts": len(final_text),
        "builder.final.chars": sum(map(len, final_text)),
    }
    span = trace.get_current_span()
    span.set_attributes(sizes)
    trace_id = format(span.get_span_context().trace_id, "032x")
    logging.getLogger(__name__).info("content_builder message: %s", json.dumps(sizes))
    capture = os.environ.get("BUILDER_CAPTURE_DIR")
    if capture:
        os.makedirs(capture, exist_ok=True)
        with open(os.path.join(capture, f"{trace_id}.json"), "w") as f:
            json.dump({"trace_id": trace_id, **sizes, "full": full_text, "final": final_text}, f, indent=1)
    return (final_parts if BUILDER_HISTORY == "final" else full_parts), context_id


content_builder = RemoteA2aAgent(
    name="content_builder",
    agent_card=content_builder_url,
    description="Builds the course.",
    # IMPORTANT: httpx client with Id Token Authentication
    httpx_client=create_authenticated_client(content_builder_url),
    context_builder=build_content_builder_message,
)

# --- Local Orchestration Agents ---

class EscalationChecker(BaseAgent):
    """Checks the judge's feedback and escalates (breaks the loop) if it passed."""

    async def _run_async_impl(
        self, ctx: InvocationContext
    ) -> AsyncGenerator[Event, None]:
        feedback = ctx.session.state.get("judge_feedback")

        # Debug log to see what we got from the remote agent
        print(f"[EscalationChecker] Feedback received: {feedback}")

        if feedback and isinstance(feedback, dict) and feedback.get("status") == "pass":
            yield Event(author=self.name, actions=EventActions(escalate=True))
        elif isinstance(feedback, str) and '"status": "pass"' in feedback:
             yield Event(author=self.name, actions=EventActions(escalate=True))
        else:
            yield Event(author=self.name)

escalation_checker = EscalationChecker(name="escalation_checker")

# --- Orchestration ---

research_loop = LoopAgent(
    name="research_loop",
    description="Iteratively researches and judges until quality standards are met.",
    sub_agents=[researcher, judge, escalation_checker],
    max_iterations=3,
)

root_agent = SequentialAgent(
    name="course_creation_pipeline",
    description="A pipeline that researches a topic and then builds a course from it.",
    sub_agents=[research_loop, content_builder],
)

