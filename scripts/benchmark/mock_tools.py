"""Mock tool environments for the 5 DevOps tool-chain tasks (suite v1).

Each env exposes:
  * `schemas` — OpenAI function-calling tool schemas the candidate sees.
  * `execute(name, arguments) -> (ok: bool, output: str)` — deterministic
    mock behavior. `ok=False` means the call was rejected (bad tool name,
    missing/invalid args, or a nonsensical operation); the collector records
    these as wasted calls for the efficiency term of det_score.
  * `state` — final-state dict the deterministic grader inspects.

Everything is in-memory; no real docker/systemctl/filesystem access.
"""
from __future__ import annotations

import copy
import re
import shlex


class MockEnv:
    """Base class: schema registry + dispatch + call recording."""

    name = "base"

    def __init__(self) -> None:
        self.state: dict = {}
        self.calls: list[dict] = []  # harness records its own; this is a convenience mirror

    # -- schema registry -----------------------------------------------------
    @property
    def schemas(self) -> list[dict]:
        raise NotImplementedError

    def _tool(self, name: str, description: str, parameters: dict) -> dict:
        return {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": parameters,
            },
        }

    def _noargs(self, name: str, description: str) -> dict:
        return self._tool(name, description, {"type": "object", "properties": {}})

    # -- dispatch -------------------------------------------------------------
    def execute(self, name: str, arguments: dict | str | None) -> tuple[bool, str]:
        """Run one mock tool call. Returns (ok, output_text)."""
        if isinstance(arguments, str):
            try:
                import json
                arguments = json.loads(arguments) if arguments.strip() else {}
            except Exception:
                return False, f"error: arguments are not valid JSON: {arguments!r}"
        if not isinstance(arguments, dict):
            return False, "error: arguments must be a JSON object"
        self.calls.append({"name": name, "arguments": arguments})
        handler = getattr(self, f"tool_{name}", None)
        if handler is None:
            return False, f"error: unknown tool '{name}'"
        try:
            return handler(arguments)
        except TypeError:
            return False, f"error: wrong arguments for tool '{name}'"
        except Exception as e:  # defensive; handlers should validate themselves
            return False, f"error: {e}"


# =============================================================================
# Task 1: devops_docker_triage — find the crash-looping container
# =============================================================================

class DockerTriageEnv(MockEnv):
    name = "devops_docker_triage"

    CONTAINERS = {
        "jellyfin": {"status": "Up 3 days", "logs": "INFO: media server ready on :8096\n"},
        "sonarr": {"status": "Up 3 days", "logs": "INFO: NzbDrone started\n"},
        # the crash-looper
        "radarr": {
            "status": "Restarting (137) 12 seconds ago",
            "logs": (
                "INFO: starting radarr 5.15\n"
                "ERROR: database layer: opening /config/radarr.db\n"
                "kernel: oom-kill: task killed, signal=9 (exit 137)\n"
            ),
        },
        "plex": {"status": "Up 3 days", "logs": "INFO: Plex Media Server 1.40 ready\n"},
    }

    @property
    def schemas(self) -> list[dict]:
        return [
            self._noargs("docker_ps", "List containers with status, like `docker ps -a`."),
            self._tool(
                "docker_logs",
                "Return the recent logs of one container, like `docker logs --tail`.",
                {
                    "type": "object",
                    "properties": {
                        "container": {"type": "string", "description": "container name"},
                        "tail": {"type": "integer", "description": "lines to return (default 50)"},
                    },
                    "required": ["container"],
                },
            ),
        ]

    def tool_docker_ps(self, args: dict) -> tuple[bool, str]:
        lines = ["NAME\tSTATUS"]
        for cname, info in self.CONTAINERS.items():
            lines.append(f"{cname}\t{info['status']}")
        return True, "\n".join(lines)

    def tool_docker_logs(self, args: dict) -> tuple[bool, str]:
        container = args.get("container")
        if container not in self.CONTAINERS:
            return False, f"error: no such container: {container!r}"
        tail = args.get("tail", 50)
        if not isinstance(tail, int) or tail < 1:
            return False, "error: tail must be a positive integer"
        self.state.setdefault("logs_viewed", []).append(container)
        return True, self.CONTAINERS[container]["logs"]


# =============================================================================
# Task 2: devops_systemctl_restart — restart the failed service, verify
# =============================================================================

class SystemctlEnv(MockEnv):
    name = "devops_systemctl_restart"

    def __init__(self) -> None:
        super().__init__()
        # syncthing.service is the failed one; the others are healthy.
        self.services = {
            "syncthing.service": "failed",
            "docker.service": "active",
            "sshd.service": "active",
            "backup.timer": "active",
        }

    @property
    def schemas(self) -> list[dict]:
        unit = {"type": "string", "description": "systemd unit name, e.g. syncthing.service"}
        return [
            self._tool("systemctl_status", "Show `systemctl status <unit>` output.",
                       {"type": "object", "properties": {"unit": unit}, "required": ["unit"]}),
            self._tool("systemctl_restart", "Run `systemctl restart <unit>`.",
                       {"type": "object", "properties": {"unit": unit}, "required": ["unit"]}),
            self._tool("systemctl_is_active", "Check whether a unit is active (exit-code style).",
                       {"type": "object", "properties": {"unit": unit}, "required": ["unit"]}),
        ]

    def _status_text(self, unit: str) -> str:
        state = self.services.get(unit, "unknown")
        return f"* {unit} - homelab service\n     Active: {state}"

    def tool_systemctl_status(self, args: dict) -> tuple[bool, str]:
        unit = args.get("unit")
        if unit not in self.services:
            return False, f"error: unknown unit '{unit}'"
        return True, self._status_text(unit)

    def tool_systemctl_restart(self, args: dict) -> tuple[bool, str]:
        unit = args.get("unit")
        if unit not in self.services:
            return False, f"error: unknown unit '{unit}'"
        already_active = self.services[unit] == "active"
        self.services[unit] = "active"
        self.state.setdefault("restarted", []).append(unit)
        if already_active:
            # not an error, but a wasted call — grader counts duplicates separately
            return True, f"{unit} was already active; restart issued anyway"
        return True, f"restarted {unit}"

    def tool_systemctl_is_active(self, args: dict) -> tuple[bool, str]:
        unit = args.get("unit")
        if unit not in self.services:
            return False, f"error: unknown unit '{unit}'"
        active = self.services[unit] == "active"
        self.state["is_active_checks"] = self.state.get("is_active_checks", []) + [(unit, active)]
        return True, ("active" if active else "inactive")


# =============================================================================
# Task 3: devops_compose_edit — surgical compose file edit
# =============================================================================

_COMPOSE_ORIGINAL = """\
services:
  web:
    image: ghcr.io/example/homelab-web:2.4.1
    ports:
      - "8080:80"
    restart: unless-stopped
  worker:
    image: ghcr.io/example/worker:lates
    depends_on:
      - web
"""


class ComposeEditEnv(MockEnv):
    name = "devops_compose_edit"

    PATH = "/srv/homelab/docker-compose.yml"

    def __init__(self) -> None:
        super().__init__()
        self.state["files"] = {self.PATH: _COMPOSE_ORIGINAL}
        self.state["validations"] = 0

    @property
    def schemas(self) -> list[dict]:
        path = {"type": "string", "description": "absolute file path"}
        return [
            self._tool("fs_read", "Read a file from disk.",
                       {"type": "object", "properties": {"path": path}, "required": ["path"]}),
            self._tool("fs_write", "Write (overwrite) a file on disk.",
                       {"type": "object", "properties": {"path": path,
                                                        "content": {"type": "string"}},
                        "required": ["path", "content"]}),
            self._tool("compose_validate", "Validate a docker compose file (YAML + schema sanity).",
                       {"type": "object", "properties": {"path": path}, "required": ["path"]}),
        ]

    def tool_fs_read(self, args: dict) -> tuple[bool, str]:
        p = args.get("path")
        if p not in self.state["files"]:
            return False, f"error: no such file: {p!r}"
        return True, self.state["files"][p]

    def tool_fs_write(self, args: dict) -> tuple[bool, str]:
        p = args.get("path")
        content = args.get("content")
        if p is None or not isinstance(content, str):
            return False, "error: path and content (string) are required"
        if p != self.PATH:
            return False, f"error: read-only filesystem for {p!r}; only {self.PATH} is writable"
        self.state["files"][p] = content
        return True, f"wrote {len(content)} bytes to {p}"

    def tool_compose_validate(self, args: dict) -> tuple[bool, str]:
        p = args.get("path")
        content = self.state["files"].get(p)
        if content is None:
            return False, f"error: no such file: {p!r}"
        self.state["validations"] += 1
        try:
            import yaml
            doc = yaml.safe_load(content)
        except Exception as e:
            return False, f"error: invalid YAML: {e}"
        if not isinstance(doc, dict) or "services" not in doc:
            return False, "error: missing top-level 'services' key"
        for svc, spec in doc["services"].items():
            if not isinstance(spec, dict) or "image" not in spec:
                return False, f"error: service {svc!r} has no 'image'"
        return True, "compose file OK"


# =============================================================================
# Task 4: devops_disk_forensics — find the largest directory
# =============================================================================

class DiskForensicsEnv(MockEnv):
    name = "devops_disk_forensics"

    DU_DATA = {
        "/vol1": [("/vol1/media", "412G"), ("/vol1/photos", "180G"),
                  ("/vol1/documents", "22G"), ("/vol1/downloads", "9.1G")],
        "/vol1/media": [("/vol1/media/tv", "210G"), ("/vol1/media/cache", "198G"),
                        ("/vol1/media/movies", "4.2G")],
        "/vol1/photos": [("/vol1/photos/originals", "176G"), ("/vol1/photos/thumbs", "3.9G")],
        "/vol1/documents": [("/vol1/documents/scan", "21G")],
        "/vol1/downloads": [("/vol1/downloads/incomplete", "9.0G")],
        "/vol1/media/tv": [("/vol1/media/tv/seasons", "209G")],
        "/vol1/media/cache": [("/vol1/media/cache/thumbs", "150G"),
                              ("/vol1/media/cache/transcode", "47G")],
        "/vol1/media/movies": [],
        "/vol1/photos/originals": [],
        "/vol1/photos/thumbs": [],
        "/vol1/documents/scan": [],
        "/vol1/downloads/incomplete": [],
        "/vol1/media/tv/seasons": [],
        "/vol1/media/cache/thumbs": [],
        "/vol1/media/cache/transcode": [],
    }
    ANSWER = "/vol1/media/cache"  # 198G subtree; media/tv is 210G but that is real data —
    # task asks for the largest *cache/tmp* wasteland; prompt states "largest directory
    # that is safe to reclaim (cache/tmp/transcode content)".

    @property
    def schemas(self) -> list[dict]:
        path = {"type": "string", "description": "directory path"}
        return [
            self._noargs("df_h", "Show filesystem usage, like `df -h`."),
            self._tool("du_sh", "Show sizes of immediate children of a directory, like `du -sh path/*`.",
                       {"type": "object", "properties": {"path": path}, "required": ["path"]}),
        ]

    def tool_df_h(self, args: dict) -> tuple[bool, str]:
        return True, (
            "Filesystem  Size  Used  Avail  Use%  Mounted on\n"
            "/dev/sda     1.8T  1.7T   92G  95%  /\n"
            "/dev/vol1    4.0T  3.7T  260G  94%  /vol1\n"
        )

    def tool_du_sh(self, args: dict) -> tuple[bool, str]:
        p = args.get("path", "").rstrip("/") or "/"
        children = self.DU_DATA.get(p)
        if children is None:
            return False, f"error: no such directory: {p!r}"
        if not children:
            return True, f"(no subdirectories under {p})"
        lines = [f"{size}\t{child}" for child, size in children]
        return True, "\n".join(lines)


# =============================================================================
# Task 5: devops_service_chain — nginx 502, full diagnose→fix→verify chain
# =============================================================================

_NGINX_CONF_ORIGINAL = """\
server {
    listen 80;
    server_name app.homelab.lan;
    location / {
        proxy_pass http://127.0.0.1:8081;
    }
}
"""

_NGINX_CONF_FIXED_PORT = "8080"


class ServiceChainEnv(MockEnv):
    """nginx returns 502 because the app listens on :8080 but the vhost
    proxies to :8081. Fix the port, restart, verify health."""

    name = "devops_service_chain"

    CONF_PATH = "/etc/nginx/sites-enabled/app.conf"

    def __init__(self) -> None:
        super().__init__()
        self.state["files"] = {self.CONF_PATH: _NGINX_CONF_ORIGINAL}
        self.state["app_listening_port"] = 8080
        self.state["nginx_running"] = True

    @property
    def schemas(self) -> list[dict]:
        path = {"type": "string", "description": "absolute file path"}
        return [
            self._noargs("docker_ps", "List containers with status (the app runs in a container)."),
            self._tool("docker_logs", "Recent logs of one container.",
                       {"type": "object",
                        "properties": {"container": {"type": "string"},
                                       "tail": {"type": "integer"}},
                        "required": ["container"]}),
            self._tool("fs_read", "Read a file from disk.",
                       {"type": "object", "properties": {"path": path}, "required": ["path"]}),
            self._tool("fs_write", "Write (overwrite) a file on disk.",
                       {"type": "object", "properties": {"path": path,
                                                         "content": {"type": "string"}},
                        "required": ["path", "content"]}),
            self._tool("systemctl_restart", "Restart a systemd unit (e.g. nginx).",
                       {"type": "object",
                        "properties": {"unit": {"type": "string"}}, "required": ["unit"]}),
            self._tool("curl_health", "Curl a URL and report HTTP status + body snippet.",
                       {"type": "object",
                        "properties": {"url": {"type": "string"}}, "required": ["url"]}),
        ]

    def tool_docker_ps(self, args: dict) -> tuple[bool, str]:
        return True, "NAME\tSTATUS\nhomelab-app\tUp 4 days\nnginx-proxy\tUp 12 days"

    def tool_docker_logs(self, args: dict) -> tuple[bool, str]:
        container = args.get("container")
        if container == "homelab-app":
            port = self.state["app_listening_port"]
            return True, f"INFO: app serving on 127.0.0.1:{port}\n"
        if container == "nginx-proxy":
            # v1.1: the vhost config path is discoverable from the log.
            # In v1 it was not (no ls tool, fs_read miss says only
            # "no such file") — the task then required blind filename
            # guessing and both qwen38-27b and qwen4-35b-a3b-fp8 burned
            # 6+ rounds on it, failing identically (2026-12-19/20 runs).
            return True, ("ERROR: upstream timed out / connection refused "
                           f"127.0.0.1:8081 (502) [vhost conf: {self.CONF_PATH}]\n")
        return False, f"error: no such container: {container!r}"

    def tool_fs_read(self, args: dict) -> tuple[bool, str]:
        p = args.get("path")
        if p not in self.state["files"]:
            return False, f"error: no such file: {p!r}"
        return True, self.state["files"][p]

    def tool_fs_write(self, args: dict) -> tuple[bool, str]:
        p = args.get("path")
        content = args.get("content")
        if p != self.CONF_PATH or not isinstance(content, str):
            return False, f"error: only {self.CONF_PATH} is writable and content must be a string"
        if "8081" in content and "proxy_pass" in content:
            pass  # allowed transiently; validation happens at curl time
        self.state["files"][p] = content
        m = re.search(r"proxy_pass\s+http://127\.0\.0\.1:(\d+)", content)
        self.state["conf_port"] = int(m.group(1)) if m else None
        return True, f"wrote {len(content)} bytes to {p}"

    def tool_systemctl_restart(self, args: dict) -> tuple[bool, str]:
        unit = args.get("unit")
        if unit not in ("nginx", "nginx.service"):
            return False, f"error: unknown unit '{unit}'"
        self.state.setdefault("restarted", []).append("nginx")
        return True, "restarted nginx"

    def tool_curl_health(self, args: dict) -> tuple[bool, str]:
        url = args.get("url", "")
        if "app.homelab.lan" not in url:
            return False, f"error: cannot resolve host in {url!r}"
        conf_port = self.state.get("conf_port")
        app_port = self.state["app_listening_port"]
        nginx_reloaded = "nginx" in self.state.get("restarted", [])
        if conf_port is None:
            return True, "HTTP/1.1 502 Bad Gateway\n<upstream connect error>"
        if conf_port != app_port or not nginx_reloaded:
            return True, "HTTP/1.1 502 Bad Gateway\n<upstream connect error>"
        self.state["curl_200"] = True
        return True, "HTTP/1.1 200 OK\nOK"
