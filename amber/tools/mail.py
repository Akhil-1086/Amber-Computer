"""Local mailbox search, read, and idempotent mock send tools."""

from __future__ import annotations

import json
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path
from typing import Any

from pydantic import Field, model_validator

from amber.tools.common import default_data_dir
from amber.tools.registry import Risk, StrictToolModel, ToolRegistry, ToolSpec


IDEMPOTENCY_HEADER = "X-Amber-Idempotency-Key"


class MailSearchInput(StrictToolModel):
    thread: str | None = None
    sender: str | None = None
    idempotency_key: str | None = None

    @model_validator(mode="after")
    def require_filter(self) -> "MailSearchInput":
        if not any((self.thread, self.sender, self.idempotency_key)):
            raise ValueError("provide at least one mailbox search filter")
        return self


class MailReadInput(StrictToolModel):
    message_id: str


class MailRecord(StrictToolModel):
    message_id: str
    thread: str
    sender: str
    date: str
    subject: str
    body: str
    attachments: list[str]
    source_ref: str


class MailSearchOutput(StrictToolModel):
    messages: list[MailRecord]


class MailReadOutput(StrictToolModel):
    message: MailRecord


class MailSendInput(StrictToolModel):
    to: str
    subject: str
    body: str
    idempotency_key: str = Field(min_length=1)


class MailSendOutput(StrictToolModel):
    status: str
    message_id: str
    to: str
    subject: str
    outbox_file: str
    idempotency_key: str


class MailTools:
    def __init__(self, data_dir: str | Path | None = None, outbox_dir: str | Path | None = None):
        self.data_dir = Path(data_dir) if data_dir is not None else default_data_dir()
        self.outbox_dir = Path(outbox_dir) if outbox_dir is not None else self.data_dir / "outbox"

    def _read_messages(self) -> list[MailRecord]:
        result = []
        for path in sorted((self.data_dir / "mailbox").glob("*.json")):
            raw = json.loads(path.read_text(encoding="utf-8"))
            result.append(MailRecord(
                message_id=str(raw["id"]),
                thread=str(raw["thread"]),
                sender=str(raw["sender"]),
                date=str(raw["date"]),
                subject=str(raw["subject"]),
                body=str(raw["body"]),
                attachments=list(raw["attachments"]),
                source_ref=f"mailbox/{path.name}:1",
            ))
        return result

    def _outbox_messages(self) -> list[tuple[EmailMessage, Path]]:
        messages = []
        if not self.outbox_dir.exists():
            return messages
        for path in sorted(self.outbox_dir.glob("*.eml")):
            message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
            messages.append((message, path))
        return messages

    def find_by_key(self, idempotency_key: str) -> dict[str, Any] | None:
        for message, path in self._outbox_messages():
            if message.get(IDEMPOTENCY_HEADER) == idempotency_key:
                return self._send_result(message, path, idempotency_key)
        return None

    @staticmethod
    def _send_result(message: EmailMessage, path: Path, idempotency_key: str) -> dict[str, str]:
        return {
            "status": "sent",
            "message_id": str(message["Message-ID"]),
            "to": str(message["To"]),
            "subject": str(message["Subject"]),
            "outbox_file": path.name,
            "idempotency_key": idempotency_key,
        }

    def search(self, args: MailSearchInput) -> dict[str, Any]:
        matches = []
        for message in self._read_messages():
            if args.thread is not None and args.thread not in message.thread:
                continue
            if args.sender is not None and args.sender.casefold() not in message.sender.casefold():
                continue
            if args.idempotency_key is not None:
                continue
            matches.append(message.model_dump())
        if args.idempotency_key is not None:
            for message, path in self._outbox_messages():
                key = message.get(IDEMPOTENCY_HEADER, "")
                if args.idempotency_key not in key:
                    continue
                matches.append({
                    "message_id": str(message["Message-ID"]),
                    "thread": "",
                    "sender": str(message.get("From", "")),
                    "date": "",
                    "subject": str(message["Subject"]),
                    "body": message.get_content(),
                    "attachments": [],
                    "source_ref": f"outbox/{path.name}:1",
                })
        return {"messages": matches}

    def read(self, args: MailReadInput) -> dict[str, Any]:
        for message in self._read_messages():
            if message.message_id == args.message_id:
                return {"message": message.model_dump()}
        for message, path in self._outbox_messages():
            if message.get("Message-ID") == args.message_id:
                result = MailRecord(
                    message_id=str(message["Message-ID"]),
                    thread="",
                    sender=str(message.get("From", "")),
                    date="",
                    subject=str(message["Subject"]),
                    body=message.get_content(),
                    attachments=[],
                    source_ref=f"outbox/{path.name}:1",
                )
                return {"message": result.model_dump()}
        raise KeyError(f"Unknown message_id: {args.message_id}")

    def send(self, args: MailSendInput) -> dict[str, str]:
        existing = self.find_by_key(args.idempotency_key)
        if existing is not None:
            return existing
        self.outbox_dir.mkdir(parents=True, exist_ok=True)
        next_number = 1
        existing_files = list(self.outbox_dir.glob("mail-*.eml"))
        if existing_files:
            numbers = [int(path.stem.split("-")[-1]) for path in existing_files if path.stem.split("-")[-1].isdigit()]
            next_number = max(numbers, default=0) + 1
        filename = f"mail-{next_number:06d}.eml"
        message = EmailMessage(policy=policy.SMTP)
        message["To"] = args.to
        message["From"] = "amber-mock@example.invalid"
        message["Subject"] = args.subject
        message["Message-ID"] = f"<mock-{next_number:06d}@amber.invalid>"
        message[IDEMPOTENCY_HEADER] = args.idempotency_key
        message.set_content(args.body)
        path = self.outbox_dir / filename
        path.write_bytes(message.as_bytes())
        return self._send_result(message, path, args.idempotency_key)

    def register(self, registry: ToolRegistry) -> None:
        registry.register(ToolSpec("mail.search", "Search synthetic inbox messages and the local outbox.", MailSearchInput, MailSearchOutput, Risk.READ, self.search))
        registry.register(ToolSpec("mail.read", "Read one synthetic inbox or outbox message.", MailReadInput, MailReadOutput, Risk.READ, self.read))
        registry.register(ToolSpec("mail.send", "Write a mock email to the local outbox; never sends to a real mail service.", MailSendInput, MailSendOutput, Risk.IRREVERSIBLE, self.send, self.find_by_key))
