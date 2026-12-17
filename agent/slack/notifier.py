"""SlackNotifier: the incident workflow's Notifier, posting to one Slack channel.

One top-level message per incident (updated as its state changes) and a thread under it
with the investigation steps, the diagnosis + buttons, the outcome and the RCA draft.
"""

from typing import Any

from agent.agent import StepRecord
from agent.models import Diagnosis
from agent.slack import blocks
from agent.store import Approval, Incident, Store


class SlackNotifier:
    def __init__(self, client: Any, channel: str, store: Store) -> None:
        self.client = client  # slack_sdk AsyncWebClient (or a fake in tests)
        self.channel = channel
        self.store = store

    async def _thread(self, incident: Incident, text: str, blks: list | None = None) -> None:
        ts = self.store.incident(incident.id).slack_ts
        await self.client.chat_postMessage(
            channel=self.channel, thread_ts=ts, text=text, blocks=blks
        )

    async def _refresh_header(self, incident: Incident) -> None:
        incident = self.store.incident(incident.id)
        if incident.slack_ts:
            await self.client.chat_update(
                channel=self.channel,
                ts=incident.slack_ts,
                text=blocks.header_text(incident),
                blocks=blocks.incident_header(incident),
            )

    async def opened(self, incident: Incident) -> None:
        resp = await self.client.chat_postMessage(
            channel=self.channel,
            text=blocks.header_text(incident),
            blocks=blocks.incident_header(incident),
        )
        self.store.update_incident(incident.id, slack_ts=resp["ts"])

    async def progress(self, incident: Incident, step: StepRecord) -> None:
        await self._thread(incident, blocks.step_line(step))

    async def diagnosed(
        self, incident: Incident, diagnosis: Diagnosis, approval: Approval | None
    ) -> None:
        await self._thread(
            incident,
            f"Root cause: {diagnosis.root_cause}",
            blocks.diagnosis_blocks(diagnosis, approval),
        )
        await self._refresh_header(incident)

    async def decided(self, incident: Incident, approval: Approval) -> None:
        await self._refresh_header(incident)  # the button message is updated by the handler

    async def remediated(self, incident: Incident, ok: bool, output: str) -> None:
        await self._thread(incident, f"{':wrench:' if ok else ':boom:'} {output}")
        await self._refresh_header(incident)

    async def closed(self, incident: Incident, rca: str) -> None:
        await self._refresh_header(incident)
        ts = self.store.incident(incident.id).slack_ts
        try:  # the RCA as a Markdown file in the thread (needs the files:write scope)
            await self.client.files_upload_v2(
                channel=self.channel,
                thread_ts=ts,
                content=rca,
                filename=f"{incident.id}-rca.md",
                title=f"RCA draft: {incident.id}",
            )
        except Exception:  # noqa: BLE001  no scope / API error: fall back to plain text
            await self._thread(incident, f"RCA draft ({incident.rca_path}):\n```{rca[:2500]}```")
