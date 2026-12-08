"""The real worker installer, with host commands and the main node at the boundary."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
JOIN_COMMAND = ("--join", "http://main", "yorath_join_example.-")
OLD_KEY = "A" * 43 + "="
NEW_KEY = "B" * 43 + "="

SYSTEM = r'''
import hashlib, base64, json, os, shutil, sys
from pathlib import Path

command = Path(sys.argv[0]).name
args = sys.argv[1:]
host = Path(os.environ['HOST'])
result = os.environ.get('JOIN_RESULT', 'accepted')
if command == 'id':
    print('0')
elif command == 'uname':
    print('x86_64')
elif command == 'nproc':
    if result == 'before':
        sys.exit(1)
    print('4')
elif command == 'nvidia-smi':
    sys.exit(1)
elif command == 'wg':
    if args[0] == 'genkey':
        print(os.environ['PRIVATE_KEY'])
    elif args[0] == 'pubkey':
        print(base64.b64encode(hashlib.sha256(sys.stdin.buffer.read()).digest()).decode())
    else:
        sys.exit(not (host / 'applied-wg').exists())
elif command == 'curl':
    request = json.load(sys.stdin)
    with (host / 'requests').open('a') as log:
        print(json.dumps(request), file=log)
    if result == 'lost':
        sys.exit(56)
    if result == 'refused':
        response = {'detail': {'code': 'node_exists', 'message': request['token']}}
        print('409', end='')
    else:
        new = os.environ['PRIVATE_KEY'].startswith('B')
        response = {'status': 'pending', 'node_id': '019d0000-0000-7000-8000-00000000000' + ('3' if new else '2'),
                    'overlay_ip': '10.88.0.3' if new else '10.88.0.2', 'main_overlay_ip': '10.88.0.1',
                    'main_public_key': 'M' * 43 + '=', 'endpoint': 'main:51820',
                    'node_token': 'yorath_node_fixture_new' if new else 'yorath_node_fixture_old'}
        print('200', end='')
    Path(args[args.index('--output') + 1]).write_text(json.dumps(response))
elif command == 'systemctl':
    if args[0] == 'is-active':
        sys.exit(not (host / 'applied-wg').exists())
    if args[-1] == 'wg-quick@yorath-wg':
        if os.environ.get('WG_FAIL') == '1':
            sys.exit(1)
        if args[0] == 'restart' or not (host / 'applied-wg').exists():
            shutil.copyfile(host / 'wireguard' / 'yorath-wg.conf', host / 'applied-wg')
elif command == 'docker':
    if args[0] == 'version':
        print('29.0.0')
    if (args[:2] in (['volume', 'rm'], ['volume', 'prune']) or
            (('down' in args or 'rm' in args) and ('-v' in args or '--volumes' in args))):
        (host / 'ollama-volume').unlink(missing_ok=True)
    if 'up' in args and 'installer/compose.worker.yaml' in args and args[-1] != 'egress':
        if os.environ.get('COMPOSE_FAIL') == '1':
            print('image pull interrupted: yorath_node_fixture_old ' + os.environ['PRIVATE_KEY'], file=sys.stderr)
            sys.exit(19)
        env = Path('installer/.env').read_text().splitlines()
        env = [line for line in env if not line.startswith('YORATH_NODE_TOKEN=')]
        token = os.environ.get('YORATH_NODE_TOKEN', '')
        (host / 'running-env').write_text('\n'.join([*env, f'YORATH_NODE_TOKEN={token}']) + '\n')
'''


@pytest.fixture
def worker(tmp_path):
    host = tmp_path / "host"
    checkout = tmp_path / "checkout"
    binaries = tmp_path / "bin"
    binaries.mkdir()
    (host / "systemd").mkdir(parents=True)
    (host / "units").mkdir()
    (host / "units" / "yorath-scan.timer").touch()
    (host / "meminfo").write_text("MemTotal: 8388608 kB\n")
    (host / "ollama-volume").write_text("cached model")
    installer = checkout / "installer"
    installer.mkdir(parents=True)
    shutil.copy(ROOT / "distribution.yaml", checkout)
    for name in ("install.sh", "join.sh", "node-models.sh", "render-env.py", "host_scan.py"):
        shutil.copy(ROOT / "installer" / name, installer)
    shutil.copytree(ROOT / "installer" / "systemd", installer / "systemd")
    for script in ("worker-join.py", "yorath.sh"):
        text = (ROOT / "installer" / script).read_text()
        for original, replacement in {
            "/var/lib/yorath": host / "state",
            "/etc/wireguard": host / "wireguard",
            "/run/systemd/system": host / "systemd",
            "/etc/systemd/system": host / "units",
            "/usr/local/bin/yorath": host / "yorath",
            "/proc/meminfo": host / "meminfo",
        }.items():
            text = text.replace(original, str(replacement))
        (installer / script).write_text(text)
    python = binaries / "python3"
    python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    python.chmod(0o755)
    stub = binaries / "command"
    stub.write_text("#!/usr/bin/env python3\n" + SYSTEM)
    stub.chmod(0o755)
    for name in ("id", "uname", "nproc", "nvidia-smi", "wg", "curl", "systemctl", "docker"):
        (binaries / name).symlink_to(stub)

    def run(*args, key=OLD_KEY, **environment):
        return subprocess.run(
            ["sh", str(installer / "install.sh"), *args], cwd=checkout,
            env={**os.environ, "PATH": f"{binaries}:{os.environ['PATH']}", "HOST": str(host),
                 "YORATH_NODE_NAME": "node-2", "PRIVATE_KEY": key, **environment},
            capture_output=True, text=True, timeout=20,
        )

    return host, run


def test_worker_continues_after_compose_failure_without_another_join(worker):
    host, install = worker
    failed = install(*JOIN_COMMAND, COMPOSE_FAIL="1")
    assert failed.returncode == 1, failed.stdout + failed.stderr
    assert "Docker Compose failed (exit 19)" in failed.stderr
    assert "image pull interrupted" in failed.stderr and "--resume-join" in failed.stderr
    assert "worker services started" not in failed.stdout
    assert "yorath_node_fixture_old" not in failed.stderr and OLD_KEY not in failed.stderr
    for _ in range(2):
        resumed = install("--resume-join")
        assert resumed.returncode == 0, resumed.stdout + resumed.stderr
        assert "check the heartbeat" in resumed.stdout
    assert len((host / "requests").read_text().splitlines()) == 1
    assert "YORATH_NODE_TOKEN=yorath_node_fixture_old\n" in (host / "running-env").read_text()
    assert (host / "ollama-volume").read_text() == "cached model"


def test_rejoin_restarts_an_active_tunnel_only_if_registration_was_accepted(worker):
    host, install = worker
    first = install(*JOIN_COMMAND)
    assert first.returncode == 0, first.stdout + first.stderr
    live = (host / "applied-wg").read_text(), (host / "running-env").read_text()
    next_join = ("--join", "http://main", "yorath_join_fresh.-")
    refused = install(*next_join, JOIN_RESULT="refused", key=NEW_KEY)
    assert refused.returncode == 1 and "HTTP 409, node_exists" in refused.stderr
    assert "yorath_join_fresh" not in refused.stderr
    assert live == ((host / "applied-wg").read_text(), (host / "running-env").read_text())
    replacement = install(*next_join, key=NEW_KEY, YORATH_NODE_TOKEN="stale-shell-token",
                          YORATH_NODE_NAME="")
    assert replacement.returncode == 0, replacement.stdout + replacement.stderr
    assert "Address = 10.88.0.3/32" in (host / "applied-wg").read_text()
    assert NEW_KEY in (host / "applied-wg").read_text()
    assert '"name": "node-2"' in (host / "requests").read_text().splitlines()[-1]
    assert "YORATH_NODE_TOKEN=yorath_node_fixture_new\n" in (host / "running-env").read_text()
    assert (host / "ollama-volume").read_text() == "cached model"


def test_a_lost_join_response_prevents_resuming_with_the_old_identity(worker):
    host, install = worker
    no_registration = install("--resume-join")
    assert no_registration.returncode == 1 and "no worker registration was saved" in no_registration.stderr
    assert not (host / "running-env").exists()
    early = install(*JOIN_COMMAND, JOIN_RESULT="before")
    assert early.returncode == 1 and not (host / "requests").exists()
    assert "retry the original --join command" in early.stderr
    retry = install(*JOIN_COMMAND, WG_FAIL="1")
    assert retry.returncode == 1 and "WireGuard tunnel" in retry.stderr
    assert not (host / "running-env").exists()
    resumed = install("--resume-join")
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert len((host / "requests").read_text().splitlines()) == 1
    before = (host / "running-env").read_text()
    lost = install("--join", "http://main", "yorath_join_fresh.-", JOIN_RESULT="lost", key=NEW_KEY)
    assert lost.returncode == 1 and "registration outcome is unknown" in lost.stderr
    resume = install("--resume-join")
    assert resume.returncode == 1 and "revoke the unfinished registration" in resume.stderr
    assert len((host / "requests").read_text().splitlines()) == 2
    assert (host / "running-env").read_text() == before
