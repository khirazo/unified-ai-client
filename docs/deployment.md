# Deployment

## Host startup from a checkout

Install and authenticate the ACP agent on the host. Copy `config.example.yaml` to `config.yaml`, set `acp.command` to the installed agent, and start the gateway from the checkout:

```powershell
.\llm-via-acp.ps1
```

```bash
bash ./llm-via-acp.sh
```

The launchers require a YAML file, export its absolute path as `ACPBOX_CONFIG_PATH`, and run in the foreground. They prefer `uv run --locked -- acpbox`, followed by the checkout-local `.venv`, and finally a prepared Python 3.11+ environment with the project and dependencies installed. They do not install packages into a global Python environment. Use `-ConfigPath <path>` in PowerShell or `--config <path>` in the shell launcher to select another file; relative paths are resolved from the invoking directory.

For a shared Windows and WSL checkout, use separate checkouts or different `UV_PROJECT_ENVIRONMENT` paths. Virtual environments are platform-specific and must not be copied between environments.

On Windows, `create-shortcut.cmd` creates a desktop shortcut to the PowerShell launcher, asking before replacing an existing shortcut. The gateway runs in a console using the normal configuration selection. Recreate the shortcut if the checkout moves. Both the creator and shortcut use a process-scoped PowerShell execution policy bypass; creating the shortcut does not configure the gateway or agent.

## Configuration and network access

Process environment variables override YAML. The launchers do not load `.env`; set environment variables explicitly before starting the process. See [configuration](config.md) and `.env.example` for supported values. Never commit credentials or put them in YAML.

The gateway binds to `127.0.0.1:8080` by default. Set `gateway.host` or `ACPBOX_GATEWAY_HOST` explicitly to bind a different address. `0.0.0.0` listens on all IPv4 interfaces: before exposing the gateway, assess authentication, access control, firewalls, workspace permissions and the agent's permissions. Binding an address does not itself provide authentication or tenant isolation.

Each gateway worker starts `acp.processes` ACP agent processes (default 1). They share the configured workspace and agent credentials, so verify agent concurrency and resource limits before increasing the count. The host workspace configured by `acp.workspace` is passed to each agent as its working directory. Manage the agent's installation, authentication and permissions separately using the agent's own guidance. See [agent validation](validation.md) for isolated live checks.

On Windows, each ACP runner owns an isolated Job Object. The gateway closes it when a runner is stopped, which also terminates the runner's normally created descendants. A host that prevents a process from joining the job causes startup to fail; resolve the host's job restrictions instead of changing the agent command. This cleanup does not roll back an agent action or prove control over processes created outside the job.
