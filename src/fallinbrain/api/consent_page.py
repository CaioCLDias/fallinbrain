"""HTML for the OAuth consent page. Every value is escaped; the page loads nothing external."""

from html import escape

from fallinbrain.domain.oauth import ConsentScreen

STYLE = """
:root { color-scheme: light dark; --fg: #1d1d1f; --muted: #6e6e73; --line: #d2d2d7;
  --bg: #fbfbfd; --card: #fff; --accent: #2f5bea; --warn: #a15c00; }
@media (prefers-color-scheme: dark) { :root { --fg: #f5f5f7; --muted: #a1a1a6;
  --line: #3a3a3c; --bg: #111113; --card: #1c1c1e; --accent: #7d9bff; --warn: #f0b35a; } }
* { box-sizing: border-box; }
body { margin: 0; min-height: 100vh; display: grid; place-items: center; padding: 24px;
  font: 15px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; color: var(--fg);
  background: var(--bg); }
main { width: 100%; max-width: 440px; background: var(--card); border: 1px solid var(--line);
  border-radius: 14px; padding: 28px; }
h1 { font-size: 20px; margin: 0 0 4px; }
p { margin: 8px 0; }
.muted { color: var(--muted); font-size: 13px; }
.warn { color: var(--warn); font-size: 13px; }
label { display: block; margin: 16px 0 6px; font-weight: 600; }
input[type=password] { width: 100%; padding: 10px 12px; border: 1px solid var(--line);
  border-radius: 8px; font: inherit; background: transparent; color: inherit; }
fieldset { border: 1px solid var(--line); border-radius: 10px; margin: 16px 0; padding: 8px 14px; }
legend { font-weight: 600; padding: 0 4px; }
.scope { display: flex; gap: 8px; align-items: center; margin: 6px 0; font-weight: 400; }
.actions { display: flex; gap: 10px; margin-top: 20px; }
button { flex: 1; padding: 10px; border-radius: 8px; font: inherit; font-weight: 600;
  cursor: pointer; border: 1px solid var(--line); background: transparent; color: inherit; }
button.primary { background: var(--accent); border-color: var(--accent); color: #fff; }
code { font-size: 13px; }
.deny button { width: 100%; margin-top: 8px; }
"""


def _page(title: str, body: str) -> str:
    return (
        "<!DOCTYPE html><html lang=en><head><meta charset=utf-8>"
        '<meta name=viewport content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)} · fallinbrain</title><style>{STYLE}</style></head>"
        f"<body><main>{body}</main></body></html>"
    )


def _header(screen: ConsentScreen) -> str:
    return (
        f"<h1>Connect {escape(screen.client_name)}</h1>"
        f"<p>This app wants to use your <strong>fallinbrain</strong> memory. "
        f"When you finish it sends you back to <code>{escape(screen.redirect_host)}</code>.</p>"
        f"<p class=warn>Continue only if you started this from "
        f"{escape(screen.redirect_host)} yourself.</p>"
    )


def _deny(request_id: str) -> str:
    return (
        f'<form class=deny method=post action="/oauth/consent/deny">'
        f'<input type=hidden name=request value="{escape(request_id)}">'
        "<button type=submit>Cancel</button></form>"
    )


def login_page(screen: ConsentScreen, request_id: str, error: str | None = None) -> str:
    alert = f"<p class=warn>{escape(error)}</p>" if error else ""
    return _page(
        "Connect",
        _header(screen)
        + alert
        + '<form method=post action="/oauth/consent/login" autocomplete=off>'
        f'<input type=hidden name=request value="{escape(request_id)}">'
        "<label for=token>Your personal access token</label>"
        "<input id=token name=token type=password required autofocus spellcheck=false>"
        "<p class=muted>It proves you own this memory. It is checked here and never shared "
        "with the app; the app gets its own token with only the permissions you pick next.</p>"
        "<div class=actions><button class=primary type=submit>Continue</button></div></form>"
        + _deny(request_id),
    )


def _scope_label(scope: str) -> tuple[str, str]:
    """``vault:personal:read`` → ``("personal", "read")``."""
    _, vault, action = scope.split(":", 2)
    return vault, action


ACTION_HELP = {
    "read": "read and search memories",
    "write": "save, correct and forget memories",
    "review": "accept memories waiting for review",
}


def choose_page(screen: ConsentScreen, request_id: str) -> str:
    vaults: dict[str, list[str]] = {}
    for scope in screen.offered_scopes:
        vault, action = _scope_label(scope)
        vaults.setdefault(vault, []).append(action)
    groups = ""
    for vault, actions in sorted(vaults.items()):
        boxes = "".join(
            f"<label class=scope><input type=checkbox name=scope "
            f'value="{escape(f"vault:{vault}:{action}")}"'
            f"{' checked' if action in {'read', 'write'} else ''}> "
            f"{escape(action)} <span class=muted>({escape(ACTION_HELP.get(action, action))})"
            "</span></label>"
            for action in sorted(actions)
        )
        groups += f"<fieldset><legend>{escape(vault)}</legend>{boxes}</fieldset>"
    return _page(
        "Choose permissions",
        _header(screen) + '<form method=post action="/oauth/consent/approve">'
        f'<input type=hidden name=request value="{escape(request_id)}">'
        "<p>Pick what this app may do. You can revoke it any time from the credentials "
        "list.</p>"
        + groups
        + "<div class=actions><button class=primary type=submit>Allow</button></div></form>"
        + _deny(request_id),
    )


def error_page(message: str) -> str:
    return _page(
        "Cannot continue",
        f"<h1>Cannot continue</h1><p>{escape(message)}</p>"
        "<p class=muted>Go back to the app and connect again.</p>",
    )
