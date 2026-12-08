"""Mail through a port of a Namespace gateway: the token becomes the password of the resource, a
command that changes the mailbox closes a read-only session before it reaches the server.

The dialogs are what ``imaplib``, ``poplib`` and ``smtplib`` send, as recorded on the stand of the
spike with GreenMail."""

import base64

import pytest

from yorath.enforcement.nsgateway.rules import (
    Config,
    MailSession,
    Resource,
    mail_command,
    mail_resource,
    swap_bytes,
)

TOKEN = "yns_alpha_Tk7fQ2xP9"
PASSWORD = "mailbox-pw-55"


def box(protocol: str, access: str, **kw) -> Resource:
    return Resource(
        "mailbox", ("mail.alpha.yorath.internal",), protocol=protocol, access=access,
        upstream="mail.example.com:993", listen_port=993, secret=PASSWORD, **kw,
    )  # fmt: skip


def session(protocol: str, access: str = "read", **kw) -> MailSession:
    return MailSession(box(protocol, access, **kw), TOKEN)


@pytest.mark.parametrize(
    "protocol, line, command",
    [
        ("imap", b"a1 LOGIN bot secret", "LOGIN"),
        ("imap", b"a4 UID FETCH 1:* (FLAGS)", "UID FETCH"),
        ("imap", b"a5 uid store 7 +FLAGS (\\Deleted)", "UID STORE"),
        ("imap", b"a6 STORE 1 +FLAGS (\\Deleted)", "STORE"),
        ("imap", b"Subject: closing sale", None),  # a line of a message, not a command
        # literals are not followed: a body line that looks like a command counts as one. It errs
        # to the strict side and a body is only sent after APPEND, which reading refuses anyway
        ("imap", b"Please STORE the boxes", "STORE"),
        ("imap", b"DONE", None),
        ("imap", b"", None),
        ("pop3", b"RETR 1", "RETR"),
        ("pop3", b"dele 1", "DELE"),
        ("smtp", b"MAIL FROM:<bot@example.com>", "MAIL"),
        ("smtp", b"Hello team,", None),
    ],
)
def test_the_command_of_a_client_line(protocol, line, command):
    assert mail_command(protocol, line) == command


@pytest.mark.covers("INV-EGR-2")
def test_the_token_becomes_the_password_in_the_clear_and_inside_base64():
    s = session("imap")
    assert s.client_data(f"a1 LOGIN bot {TOKEN}\r\n".encode()) == b"a1 LOGIN bot mailbox-pw-55\r\n"
    assert s.swapped is True
    plain = base64.b64encode(f"\0bot\0{TOKEN}".encode())
    out = session("imap").client_data(b"a1 AUTHENTICATE PLAIN " + plain + b"\r\n")
    assert out == b"a1 AUTHENTICATE PLAIN AGJvdABtYWlsYm94LXB3LTU1\r\n"  # \0bot\0mailbox-pw-55
    assert session("pop3").client_data(f"PASS {TOKEN}\r\n".encode()) == b"PASS mailbox-pw-55\r\n"
    assert TOKEN.encode() not in out


def test_other_base64_words_are_left_alone():
    word = base64.b64encode(b"just some attachment bytes!")
    assert swap_bytes(b"a2 APPEND INBOX " + word, TOKEN.encode(), PASSWORD.encode()) == (
        b"a2 APPEND INBOX " + word
    )


@pytest.mark.covers("INV-EGR-3")
def test_reading_a_mailbox_passes_and_a_change_closes_the_session():
    s = session("imap")
    for line in (
        f"a1 LOGIN bot {TOKEN}\r\n", "a2 SELECT INBOX\r\n", "a3 UID SEARCH ALL\r\n",
        "a4 UID FETCH 1 (BODY.PEEK[])\r\n",
    ):  # fmt: skip
        assert s.client_data(line.encode()) is not None
    assert (s.commands, s.denied, s.wrote) == (
        ["LOGIN", "SELECT", "UID SEARCH", "UID FETCH"], None, False,
    )  # fmt: skip
    assert s.client_data(b"a5 STORE 1 +FLAGS (\\Deleted)\r\n") is None  # nothing goes to the server
    assert s.denied == "STORE"
    # the session stays closed: a read after the refusal is not sent either
    assert s.client_data(b"a6 NOOP\r\n") is None


@pytest.mark.covers("INV-EGR-3")
@pytest.mark.parametrize(
    "protocol, line, denied",
    [
        ("imap", b"a2 APPEND INBOX {310}\r\n", "APPEND"),
        ("imap", b"a2 UID MOVE 4 Trash\r\n", "UID MOVE"),
        ("imap", b"a2 EXPUNGE\r\n", "EXPUNGE"),
        ("imap", b"a2 CREATE Archive\r\n", "CREATE"),
        ("pop3", b"DELE 1\r\n", "DELE"),
        ("imap", b"a2 NOOP\r\na3 DELETE Old\r\n", "DELETE"),  # hidden behind a read in one packet
    ],
)
def test_every_command_that_changes_a_mailbox_is_refused_for_reading(protocol, line, denied):
    s = session(protocol)
    assert s.client_data(line) is None
    assert s.denied == denied
    # the anchor: the same command reaches the server of a resource opened for writing
    w = session(protocol, "write")
    assert w.client_data(line) == line
    assert (w.denied, w.wrote) == (None, True)


@pytest.mark.covers("INV-EGR-3")
def test_a_read_only_smtp_resource_refuses_the_connection_itself():
    assert session("smtp").start() == "write_not_allowed"
    assert session("imap").start() is None
    w = session("smtp", "write")
    assert w.start() is None
    assert w.client_data(b"EHLO runtime\r\n") == b"EHLO runtime\r\n"
    assert w.client_data(b"MAIL FROM:<bot@example.com>\r\nRCPT TO:<a@example.com>\r\nDATA\r\n")
    assert w.client_data(b"Subject: hi\r\n\r\nHello team,\r\n.\r\n") is not None
    assert (w.commands, w.wrote) == (["EHLO", "MAIL", "RCPT", "DATA"], True)


def test_a_disabled_mail_resource_refuses_the_connection():
    assert session("imap", enabled=False).start() == "resource_disabled"


@pytest.mark.covers("INV-EGR-2")
def test_the_token_does_not_go_to_a_mail_resource_without_a_password():
    bare = Resource("relay", ("smtp.alpha.yorath.internal",), protocol="imap", listen_port=1993)
    s = MailSession(bare, TOKEN)
    assert s.client_data(f"a1 LOGIN bot {TOKEN}\r\n".encode()) is None
    assert s.denied == "token_without_secret"


def test_a_mail_resource_is_found_by_its_gateway_port():
    config = Config("alpha", "enforce", TOKEN, (box("imap", "read"),))
    assert mail_resource(config, 993).name == "mailbox"
    assert mail_resource(config, 995) is None
    assert mail_resource(None, 993) is None
