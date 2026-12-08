---
title: Commands
description: "The yorath command on the server: status, updates, backups, models, agents, nodes and diagnostics."
---

The `yorath` command on the node. The installer puts it at `/usr/local/bin/yorath` (a link to `installer/yorath.sh`). Run it as root. It is not the core's internal `yorath` command inside the `core` container, even though they share a name.

| Command | What it does |
|---|---|
| `yorath status` | version, running services, what you can roll back to, the list of backups and a `yorath open` hint |
| `yorath egress [status\|on\|off]` | node egress through Yorath: nftables rules `inet yorath` and a local proxy (the `egress` service, Squid in the host network). `on` enables it (a new install enables it itself; `YORATH_EGRESS_LOCKDOWN=off` opts out), `off` removes the rules, `status` shows the mode, rules, proxy, service and alarm. The `yorath-egress` service loads the rules after Docker and restores them within 15 s if they are removed |
| `yorath scan` | agents outside Yorath on the node: processes of known agents on the host (root ones marked separately) and in other containers, their directories, other containers; the core reads the report `installer/.host-report/host.json` for the System screen. The systemd timer `yorath-scan.timer` runs every 5 minutes; the first check installs it |
| `yorath open` | how to open the panel from your computer: `scp` of the certificate and how to trust it, an SSH tunnel if ports are closed, the URL with the setup code until the first sign-in |
| `yorath backup` | backup: database, documents, custom agents, certificates, `.env.local` |
| `yorath update <version> [--from <bundle>]` | update to tag `v<version>`; if the new version doesn't come up, the installation restores the backup itself |
| `yorath rollback [--yes]` | one step back: the backup taken before the last update |
| `yorath restore <backup> [--yes]` | disaster recovery from a backup of the same version |
| `yorath doctor` | check the installation, with a hint for every problem |
| `yorath diag` | archive for developers: logs and state without keys or passwords |
| `yorath model [list \| pull [<name>] [--force]]` | local model: current and recommended, a catalog with a "fits" estimate, pulling and switching `local/default` |


Agents, nodes and models in a cluster:

| Command | What it does |
|---|---|
| `yorath agent add <openclaw\|hermes> [--node <node>] [--version <v>] [--telegram]` | install a connected agent — [OpenClaw and Hermes](../agents/openclaw-and-hermes.md) |
| `yorath agent list \| logs \| remove [--purge] \| upgrade \| internet <on\|off> \| telegram` | manage connected agents |
| `yorath agent restart <agent>` | recreate a connected agent's container: same key, bot and memory |
| `yorath agent model <agent> <model\|default>` | the model an agent uses — [Local and external models](../models/local-and-external.md#the-agents-model) |
| `yorath node token \| list \| approve \| revoke \| status \| set-classes` | cluster nodes — [Add a server](../cluster/add-a-server.md) |
| `yorath namespace create <name>`, `list`, `member <namespace> <login> [--role <role>]… [--remove]`, `grant source <namespace>/<source> <to> --op <op>… [--revoke]`, `grant model <model> <to> --op invoke [--revoke]` | Namespaces, members and roles, grants — [Namespaces](../data-access/namespaces.md) |
| `yorath namespace egress mode [off\|enforce\|learn] -n <namespace>`, `token`, `ca`, `status`, `resource add <name> --host <address>… --access <read\|write> [--upstream <url>] [--auth <scheme>] [--secret-stdin]`, `resource list \| update \| disable \| enable \| rm`, `template list \| apply <template>`, `request list \| approve <address> --name <name> --access <read\|write> \| dismiss <address>` | the egress gateway of a Namespace: what a runtime in its network may reach — [A runtime behind the Namespace gateway](../agents/runtime-behind-gateway.md) |
| `yorath deploy create <agent> -n <namespace> --bind <slot>=<ref>[,<ref>]… [--pinned]`, `bind`, `check`, `activate`, `disable <agent> -n <namespace>`, `list [-n <namespace>]` | Deployments of an agent in a Namespace and the bindings of its slots — [Deployments](../agents/deployments.md) |
| `yorath tool add <name> <url> [--requires-connection] [--config-schema <file>]`, `list`, `confirm <tool> <operation> --effect <read\|write\|send>`, `disable \| enable <tool> [<operation>]`, `refresh <tool>` | the tool catalog: MCP servers and their operations (owner) — [Tools and connections](../agents/tools-and-connections.md) |
| `yorath connection add <name> --provider <tool> -n <namespace> --class <class> [--config '<json>'] [--allow <op>,…] [--secret-stdin]`, `list -n <namespace>`, `disable \| enable <name> -n <namespace>` | connections of a Namespace; `--class` is the class of what its operations return; the secret is read from stdin |
| `yorath deploy key create <agent> -n <namespace> [--expires-days <n>]`, `key list <agent> -n <namespace>`, `key revoke <agent> <prefix> -n <namespace>`; `yorath deploy external-class <agent> <class> -n <namespace>` | Deployment keys and the class ceiling of an agent on Dify or an external runtime — [Workflows in Dify or your own code](../agents/external-workflows.md) |
| `yorath runtime list`, `yorath runtime ceiling dify\|external <class>` | owner: the highest class an external runtime may receive |
| `yorath model pull <name> --node <node> [--gpu N] [--replace]`, `yorath model default`, `yorath model remove` | models on nodes — [Models on cluster nodes](../models/on-cluster-nodes.md) |

## The core's own commands

Inside the `core` container there is another `yorath` command for maintenance: `yorath create-user --login <login> --role owner` (password from stdin) creates a user, `yorath sync-agents` creates agents and revisions from the md files in `agents/`, `yorath sync-policies` loads the built-in Cedar policies into the `policies` table (owner edits are kept), `yorath purge-traces` deletes traces older than `journal.trace_retention_days` from the manifest.
