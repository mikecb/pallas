"""A stand-in for an agent: a runner that makes the tool calls a script
tells it to, through the same server a real agent is given."""

from __future__ import annotations

import json
from collections.abc import Callable

from pallas.agents import AgentDefinition, Outcome
from pallas.agents.runners import run_sync
from pallas.service import Service
from pallas.tools import build_server


class ScriptedRunner:
    def __init__(self, service: Service, script: Callable):
        self.service, self.script = service, script
        self.seen: list[AgentDefinition] = []

    def run(self, job_id: str, definition: AgentDefinition) -> Outcome:
        self.seen.append(definition)
        server = build_server(self.service, self.service.principal_for_job(job_id))

        def call(name: str, **args):
            async def go():
                return await server.call_tool(name, args)

            result = run_sync(go)
            content = result[0] if isinstance(result, tuple) else result
            content = getattr(content, "content", content)
            return json.loads(content[0].text)

        try:
            self.script(call)
        except Exception as e:  # an agent that falls over mid-job
            return Outcome(False, str(e))
        return Outcome(True)
