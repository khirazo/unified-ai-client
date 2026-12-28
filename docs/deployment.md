# Legacy ACPBox gateway deployment

This is historical guidance for the deprecated `acpbox` gateway. Its repository launchers and Windows shortcut helper have been removed. For the maintained gateway product, use the independent [LLM via ACP repository](https://github.com/khirazo/llm-via-acp). For the active library, see the [library quickstart](library-quickstart.md).

The old checkout launch procedure is retired. Existing gateway files and example configuration remain temporarily for source migration and are not part of the library installation or runtime instructions.

## Configuration and network access

The legacy gateway used process environment variables to override YAML. See [legacy configuration](config.md) for historical details. Library users should follow the profile interface in the [library quickstart](library-quickstart.md) and keep credentials out of TOML.

The gateway binds to `127.0.0.1:8080` by default. Set `gateway.host` or `ACPBOX_GATEWAY_HOST` explicitly to bind a different address. `0.0.0.0` listens on all IPv4 interfaces: before exposing the gateway, assess authentication, access control, firewalls, workspace permissions and the agent's permissions. Binding an address does not itself provide authentication or tenant isolation.

Each gateway worker starts `acp.processes` ACP agent processes (default 1). They share the configured workspace and agent credentials, so verify agent concurrency and resource limits before increasing the count. The host workspace configured by `acp.workspace` is passed to each agent as its working directory. Manage the agent's installation, authentication and permissions separately using the agent's own guidance. See [agent validation](validation.md) for isolated live checks.

On Windows, each ACP runner owns an isolated Job Object. The gateway closes it when a runner is stopped, which also terminates the runner's normally created descendants. A host that prevents a process from joining the job causes startup to fail; resolve the host's job restrictions instead of changing the agent command. This cleanup does not roll back an agent action or prove control over processes created outside the job.
