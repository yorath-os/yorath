"""Register a worker and resume its local installation after an interruption."""

import fcntl
import hashlib
import ipaddress
import json
import os
import re
import shlex
import shutil
import ssl
import subprocess
import sys
import tempfile
import uuid
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit

STATE_DIR = Path("/var/lib/yorath/wg")
WG_CONF = Path("/etc/wireguard/yorath-wg.conf")
SYSTEMD = Path("/run/systemd/system")
MEMINFO = Path("/proc/meminfo")
CLI = Path("/usr/local/bin/yorath")
LOCAL_ENV = Path("installer/.env.local")
WG_UNIT = "wg-quick@yorath-wg"
OVERLAY = ipaddress.IPv4Network("10.88.0.0/24")
INSTALL = f"sh {shlex.quote(str(Path.cwd() / 'installer/install.sh'))}"
RESUME = f"{INSTALL} --resume-join"
FRESH_TOKEN = "Run yorath node token on the main node and retry --join with the fresh token"
CHECK_RECORD = (
    "Check System → Nodes on the main node and revoke the unfinished registration if present. "
)
REFUSALS = {
    "join_token_used": (
        f"If this registration is saved locally, run {RESUME}. "
        f"{CHECK_RECORD}{FRESH_TOKEN} if the registration was lost."
    ),
    "join_token_expired": FRESH_TOKEN,
    "join_token_invalid": FRESH_TOKEN,
    "node_exists": "check this node's status in System → Nodes on the main node before retrying",
    "node_key_in_use": "retry --join to generate another WireGuard key for this registration",
    "cluster_not_ready": "on the main node, run yorath node token to set up the tunnel",
    "community_limit": "check Community capacity in System → Nodes on the main node",
    "overlay_full": "no addresses are available in the main node's WireGuard network",
}


class JoinError(Exception):
    """An error safe to print to the operator."""


def say(message):
    print(f"[yorath] {message}", flush=True)


def atomic_write(path, contents):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as output:
        staged = Path(output.name)
        try:
            output.write(contents)
            output.flush()
            os.fsync(output.fileno())
            output.close()
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def state_at(path):
    try:
        state = json.loads(path.read_text())
    except FileNotFoundError:
        return {"phase": "empty"}
    except (UnicodeError, ValueError):
        return {"phase": "unknown"}
    return state if isinstance(state, dict) else {"phase": "unknown"}


def save_state(path, state):
    atomic_write(path, json.dumps(state) + "\n")


def valid_fields(state):
    """Allow only values safe for the generated environment and WireGuard configuration."""
    try:
        uuid.UUID(state["node_id"])
        main_ip = ipaddress.IPv4Address(state["main_overlay_ip"])
        worker_ip = ipaddress.IPv4Address(state["overlay_ip"])
        endpoint = state["endpoint"]
        return (
            re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,62}", state["name"])
            and re.fullmatch(r"yorath_node_[A-Za-z0-9_-]{1,100}", state["node_token"])
            and all(
                re.fullmatch(r"[A-Za-z0-9+/]{43}=", state[key])
                for key in ("main_public_key", "private_key")
            )
            and re.fullmatch(r"(?:\[[a-zA-Z0-9:.%_-]+\]|[a-zA-Z0-9._-]+):[0-9]{1,5}", endpoint)
            and 1 <= int(endpoint.rsplit(":", 1)[1]) <= 65535
            and main_ip in OVERLAY
            and worker_ip in OVERLAY
            and main_ip != worker_ip
            and isinstance(state["has_model"], bool)
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def curl_args(main, token, work):
    args = ["curl", "--disable", "--silent", "--connect-timeout", "15", "--max-time", "60"]
    fingerprint = token.rpartition(".")[2]
    if not main.startswith("https://") or fingerprint in (token, "-"):
        return args
    ca = work / "main-ca.crt"
    result = subprocess.run(
        [*args, "--fail", "--insecure", "--output", ca, f"{main}/yorath-root-ca.crt"],
        check=False,
    )
    if result.returncode:
        raise JoinError("could not download the main node's root certificate")
    try:
        actual = hashlib.sha256(ssl.PEM_cert_to_DER_cert(ca.read_text())).hexdigest()
    except (ValueError, UnicodeError, OSError):
        raise JoinError("the main node did not serve a valid root certificate") from None
    if actual != fingerprint:
        raise JoinError("the main node's root certificate does not match the join token")
    return [*args, "--cacert", ca]


def register(main, token, checkpoint, work):
    main = main.rstrip("/")
    address = urlsplit(main)
    if address.scheme not in ("http", "https") or not address.hostname:
        raise JoinError("use the HTTP or HTTPS address in the join command from the main node")
    previous = state_at(checkpoint)
    local_env = LOCAL_ENV.read_text() if LOCAL_ENV.is_file() else ""
    name = os.getenv("YORATH_NODE_NAME") or previous.get("name")
    if not name:
        name = next(
            (
                line.partition("=")[2]
                for line in local_env.splitlines()
                if line.startswith("YORATH_NODE_NAME=")
            ),
            "",
        ).strip('"')
    if not name:
        name = subprocess.check_output(["hostname", "-s"], text=True).strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,62}", name):
        raise JoinError("invalid worker name. Set YORATH_NODE_NAME to a valid hostname")
    hardware = json.loads(
        subprocess.check_output(["sh", "installer/node-models.sh", "--inventory"])
    )
    memory = next(line for line in MEMINFO.read_text().splitlines() if line.startswith("MemTotal:"))
    private_key = subprocess.check_output(["wg", "genkey"], text=True).strip()
    public_key = subprocess.check_output(
        ["wg", "pubkey"], input=private_key + "\n", text=True
    ).strip()
    curl = curl_args(main, token, work)
    request = {
        **hardware,
        "token": token,
        "name": name,
        "wg_public_key": public_key,
        "cpu_count": int(subprocess.check_output(["nproc"])),
        "ram_gb": int(int(memory.split()[1]) / 1024 / 1024 + 0.5),
    }
    say(f"registering worker {name} on the main node")
    save_state(checkpoint, {"phase": "unknown", "name": name})
    reply = work / "reply.json"
    result = subprocess.run(
        [
            *curl,
            "--output",
            reply,
            "--write-out",
            "%{http_code}",
            "--header",
            "Content-Type: application/json",
            "--data-binary",
            "@-",
            "--",
            f"{main}/api/cluster/join",
        ],
        input=json.dumps(request),
        text=True,
        stdout=subprocess.PIPE,
        check=False,
    )
    http = result.stdout.strip()
    response = state_at(reply)
    if not result.returncode and re.fullmatch(r"4\d\d", http):
        detail = response.get("detail")
        code = detail.get("code") if isinstance(detail, dict) else None
        if isinstance(code, str) and code in REFUSALS:
            save_state(checkpoint, previous)
            raise JoinError(f"registration refused (HTTP {http}, {code}). {REFUSALS[code]}")
        if http == "422" and isinstance(detail, list):
            save_state(checkpoint, previous)
            raise JoinError(
                "registration refused (HTTP 422). Check the worker name and hardware inventory"
            )
    if not result.returncode and http == "200" and response.get("status") == "pending":
        state = {
            "phase": "registered",
            "name": name,
            "private_key": private_key,
            "has_model": hardware["has_model"],
            **{
                key: response.get(key)
                for key in (
                    "node_id",
                    "node_token",
                    "endpoint",
                    "overlay_ip",
                    "main_overlay_ip",
                    "main_public_key",
                )
            },
        }
        if valid_fields(state):
            save_state(checkpoint, state)
            return state
    status = f" (HTTP {http})" if re.fullmatch(r"[1-5]\d\d", http) else ""
    raise JoinError(f"registration outcome is unknown{status}. {CHECK_RECORD}{FRESH_TOKEN}")


def configure(state):
    name, overlay, main_ip = state["name"], state["overlay_ip"], state["main_overlay_ip"]
    env = os.environ | {"YORATH_NODE_MODEL": "on" if state["has_model"] else "off"}
    if subprocess.run(["sh", "installer/node-models.sh"], env=env, check=False).returncode:
        raise JoinError(f"could not configure worker model services. Retry with {RESUME}")

    WG_CONF.parent.mkdir(mode=0o700, exist_ok=True)
    atomic_write(
        WG_CONF,
        f"""# Yorath worker {name}
[Interface]
Address = {overlay}/32
PrivateKey = {state["private_key"]}

[Peer]
PublicKey = {state["main_public_key"]}
Endpoint = {state["endpoint"]}
AllowedIPs = {OVERLAY}
PersistentKeepalive = 25
""",
    )

    # enable --now leaves an already active service running with the previous key and address.
    def quiet_status(*args):
        return subprocess.run(
            args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False
        ).returncode

    systemd = SYSTEMD.is_dir()
    if systemd and not quiet_status("systemctl", "is-active", "--quiet", WG_UNIT):
        failed = quiet_status("systemctl", "restart", WG_UNIT)
    else:
        failed = not quiet_status("wg", "show", "yorath-wg") and quiet_status(
            "wg-quick", "down", "yorath-wg"
        )
        if not failed:
            failed = (
                quiet_status("systemctl", "enable", "--now", WG_UNIT)
                if systemd
                else quiet_status("wg-quick", "up", "yorath-wg")
            )
    if failed:
        raise JoinError(f"could not apply the worker WireGuard tunnel. Retry with {RESUME}")

    values = {
        "YORATH_ROLE": "worker",
        "YORATH_NODE_NAME": name,
        "YORATH_NODE_TOKEN": state["node_token"],
        "YORATH_NODE_OVERLAY_IP": overlay,
        "YORATH_MAIN_OVERLAY_IP": main_ip,
        "YORATH_NODE_CORE_URL": f"http://{main_ip}:8000",
    }
    lines = [
        line for line in LOCAL_ENV.read_text().splitlines() if line.split("=", 1)[0] not in values
    ]
    lines.extend(f"{key}={value}" for key, value in values.items())
    atomic_write(LOCAL_ENV, "\n".join(lines) + "\n")
    return os.environ | values


def start_services(work, retry, private_key="", env=None):
    if subprocess.run(
        ["python3", "installer/render-env.py"], stdout=subprocess.DEVNULL, check=False
    ).returncode:
        raise JoinError(f"could not render worker service configuration. Retry with {retry}")
    say("building and starting worker services (a few minutes the first time)")
    with (work / "compose.log").open("w+", encoding="utf-8", errors="replace") as log:
        result = subprocess.run(
            [
                "docker",
                "compose",
                "--project-directory",
                "installer",
                "-f",
                "installer/compose.worker.yaml",
                "-f",
                "installer/compose.models.yaml",
                "up",
                "-d",
                "--build",
                "--quiet-pull",
                "--remove-orphans",
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
            env=env,
        )
        if result.returncode:
            log.seek(0)
            output = "".join(deque(log, maxlen=10))
            if private_key:
                output = output.replace(private_key, "[redacted]")
            output = re.sub(r"yorath_(?:join|node)_[A-Za-z0-9_.-]+", "[redacted]", output)
            print(output, file=sys.stderr, end="")
            raise JoinError(f"Docker Compose failed (exit {result.returncode}). Retry with {retry}")


def install_worker(args, work):
    if args == ["--update"]:
        if subprocess.run(["sh", "installer/node-models.sh"], check=False).returncode:
            raise JoinError(f"could not configure worker model services. Retry with {INSTALL}")
        start_services(work, INSTALL)
        return

    checkpoint = STATE_DIR / "registration.json"
    resume = args == ["--resume-join"]
    if not resume and len(args) != 2:
        raise JoinError("use install.sh --join <main node URL> <token> or install.sh --resume-join")
    if resume:
        state = state_at(checkpoint)
        if state.get("phase") == "empty":
            raise JoinError(f"no worker registration was saved. {CHECK_RECORD}{FRESH_TOKEN}")
        if state.get("phase") != "registered" or not valid_fields(state):
            raise JoinError(f"registration outcome is unknown. {CHECK_RECORD}{FRESH_TOKEN}")

    if not shutil.which("wg"):
        say("installing WireGuard")
        apt = [
            "apt-get",
            "-o",
            "DPkg::Lock::Timeout=900",
            "install",
            "-y",
            "-qq",
            "wireguard-tools",
        ]
        if subprocess.run(
            apt, env=os.environ | {"DEBIAN_FRONTEND": "noninteractive"}, check=False
        ).returncode:
            raise JoinError("could not install WireGuard. Check apt and retry the installation")

    if not resume:
        try:
            state = register(*args, checkpoint, work)
        except (OSError, subprocess.SubprocessError, ValueError, StopIteration):
            raise JoinError(
                "could not complete the join request. Check System → Nodes, and if no "
                "registration is listed, retry the original --join command"
            ) from None
    env = configure(state)
    start_services(work, RESUME, state["private_key"], env=env)
    subprocess.run(["ln", "-sf", Path.cwd() / "installer/yorath.sh", CLI], check=True)
    if subprocess.run(
        ["sh", "installer/yorath.sh", "egress", "on"],
        env=env | {"YORATH_DIR": str(Path.cwd())},
        check=False,
    ).returncode:
        say("warning: egress control was not enabled (yorath egress status)")
    say(
        "worker services started. Open System → Nodes on the main node, "
        "approve if pending, and check the heartbeat"
    )


def main(args):
    try:
        STATE_DIR.mkdir(parents=True, mode=0o700, exist_ok=True)
        STATE_DIR.chmod(0o700)
        with (STATE_DIR / "worker-install.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise JoinError(
                    "another worker installation is running. Retry when it finishes"
                ) from None
            with tempfile.TemporaryDirectory(dir=STATE_DIR) as work:
                install_worker(args, Path(work))
    except JoinError as error:
        print(f"[yorath] error: {error}", file=sys.stderr)
        return 1
    except (OSError, subprocess.SubprocessError, ValueError, StopIteration):
        print(
            f"[yorath] error: worker installation could not finish. "
            f"Check the local setup and retry with {RESUME}",
            file=sys.stderr,
        )
        return 1
    except KeyboardInterrupt:
        print(
            f"[yorath] worker installation interrupted. Check System → Nodes or run {RESUME}",
            file=sys.stderr,
        )
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
