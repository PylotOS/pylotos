"""Action policy gate for local, USB, and remote LAN/MCP operations (`pylotos.policy`).

Classifies operations into `ALLOW`, `ASK` (on-device physical confirmation), or
`DENY` (hard denial for secret credentials that survives session approvals).
"""

ALLOW = "allow"
ASK = "ask"
DENY = "deny"

HARD_DENIED_KEYS = (
    "wifi_pass",
    "wifi2_pass",
    "wifi_pass_2",
    "bridge_pin",
    "ota_token",
    "ota_key",
    "admin_pass",
    "gh_token",
    "acme_dns_token",
)

_SECRET_SUFFIXES = ("_pass", "_password", "_secret", "_token", "_pin")

ALLOW_ACTIONS = (
    "board.describe",
    "sys.status",
    "sys.mem",
    "sys.selftest",
    "i2c.scan",
    "display.screenshot",
    "display.stream",
    "wifi.status",
    "wifi.scan",
    "apps.list",
    "apps.logs",
    "apps.git_status",
    "config.public",
    "ota.info",
    "ota.identify",
    "ui.state",
    "web.status",
    "admin.state",
    "diag.coredump",
)

ASK_ACTIONS = (
    "ota.flash",
    "ota.rollback",
    "nvs.set",
    "nvs.reset",
    "wifi.set",
    "power.off",
    "apps.read",
    "apps.write",
    "apps.delete",
    "apps.run",
    "apps.stop",
    "apps.rollback",
    "apps.autostart",
    "apps.action",
    "apps.git_sync",
    "web.config",
    "web.acme",
    "admin.config",
    "admin.action",
    "ssh.config",
    "diag.coredump_erase",
    "sys.reboot",
)


def _is_secret_key(target):
    if not target:
        return False
    key = str(target).strip().lower()
    if key in HARD_DENIED_KEYS:
        return True
    for suf in _SECRET_SUFFIXES:
        if key.endswith(suf):
            return True
    return False


class PolicyEngine:
    """Session-aware policy evaluator with non-overridable secret protection."""

    def __init__(self):
        self.session_allow_all = False

    def reset_session(self):
        """Clear any temporary session-wide approval."""
        self.session_allow_all = False

    def is_hard_denied(self, action, target=None, source="lan"):
        """Return True if the action attempts remote access to protected secrets."""
        if source == "local":
            return False
        act = str(action or "").strip().lower()
        if act in ("nvs.get", "config.get", "secret.read") and _is_secret_key(target):
            return True
        return False

    def evaluate(self, action, target=None, source="lan"):
        """Evaluate `(action, target, source)` and return `(decision, reason)`."""
        act = str(action or "").strip().lower()
        src = str(source or "lan").strip().lower()

        if self.is_hard_denied(act, target, src):
            return (DENY, "protected credential cannot be read remotely")

        if src == "local":
            return (ALLOW, "local interactive action")

        if act in ALLOW_ACTIONS:
            return (ALLOW, "read-only action")

        if act in ASK_ACTIONS:
            if self.session_allow_all:
                return (ALLOW, "approved for current session")
            return (ASK, "requires on-device confirmation")

        if self.session_allow_all:
            return (ALLOW, "approved for current session")
        return (ASK, "unclassified remote action")


policy = PolicyEngine()


def evaluate(action, target=None, source="lan"):
    """Evaluate an action against the default system policy engine."""
    return policy.evaluate(action, target=target, source=source)
