"""A mail server of a third party, as much of it as ``imaplib`` and ``poplib`` use: it speaks in
the clear, checks the password and remembers every line a client sent (R1: only the third party is
a stub; R12: an unexpected command gets an explicit error)."""

import asyncio
from dataclasses import dataclass, field


@dataclass
class MailServer:
    protocol: str  # imap | pop3
    password: str
    lines: list[str] = field(default_factory=list)
    flags: dict[int, set[str]] = field(default_factory=lambda: {1: set()})
    deleted: set[int] = field(default_factory=set)
    port: int = 0
    _server: asyncio.Server | None = None

    async def start(self) -> MailServer:
        self._server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        assert self._server is not None
        self._server.close()
        await self._server.wait_closed()

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        def say(text: str) -> None:
            writer.write(text.encode() + b"\r\n")

        say("* OK IMAP4rev1 ready" if self.protocol == "imap" else "+OK POP3 ready")
        try:
            while line := (await reader.readline()).decode().rstrip("\r\n"):
                self.lines.append(line)
                done = self._imap(line, say) if self.protocol == "imap" else self._pop3(line, say)
                await writer.drain()
                if done:
                    break
        except ConnectionError:
            pass
        finally:
            writer.close()

    def _imap(self, line: str, say) -> bool:
        tag, _, rest = line.partition(" ")
        command, _, args = rest.partition(" ")
        command = command.upper()
        if command == "CAPABILITY":
            say("* CAPABILITY IMAP4rev1")
        elif command == "LOGIN":
            user, _, password = args.partition(" ")
            if password.strip('"') != self.password:
                say(f"{tag} NO LOGIN failed")
                return False
        elif command == "SELECT":
            say("* 1 EXISTS")
        elif command == "FETCH":
            body = "Subject: hello\r\n\r\nFirst letter."
            say(f"* 1 FETCH (RFC822 {{{len(body)}}}\r\n{body})")
        elif command == "STORE":
            number = int(args.split()[0])
            self.flags[number].add(args.split("(")[1].rstrip(")"))
            say(f"* {number} FETCH (FLAGS (\\Deleted))")
        elif command == "LOGOUT":
            say("* BYE")
            say(f"{tag} OK LOGOUT completed")
            return True
        elif command != "NOOP":
            say(f"{tag} BAD the test server does not know {command}")
            return False
        say(f"{tag} OK {command} completed")
        return False

    def _pop3(self, line: str, say) -> bool:
        command, _, args = line.partition(" ")
        command = command.upper()
        if command == "USER":
            say("+OK")
        elif command == "PASS":
            say("+OK logged in" if args == self.password else "-ERR wrong password")
        elif command == "STAT":
            say("+OK 1 28")
        elif command == "RETR":
            say("+OK 28 octets")
            say("Subject: hello")
            say("")
            say("First letter.")
            say(".")
        elif command == "DELE":
            self.deleted.add(int(args))
            say("+OK deleted")
        elif command == "QUIT":
            say("+OK bye")
            return True
        else:
            say(f"-ERR the test server does not know {command}")
        return False
