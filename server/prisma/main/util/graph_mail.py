"""
Microsoft Graph API client for sending email.

Uses MSAL client-credentials flow; ``get_access_token`` and ``send_mail`` call Graph.
Requires ``GRAPH_CLIENT_ID``, ``GRAPH_CLIENT_SECRET``, ``GRAPH_TENANT_ID``, ``GRAPH_USER``.

``GRAPH_USER`` is the real mailbox in ``POST /users/{GRAPH_USER}/sendMail``
(support@prismavalet.com). The visible From address is the noreply alias
(``GRAPH_FROM_EMAIL`` / ``GRAPH_FROM_NAME``); replies go to ``GRAPH_REPLY_TO``.
Those three are read from Django settings when configured, otherwise from the
environment, otherwise the defaults below. Tenant send-from-alias must be enabled.
"""
import os
import requests
import msal

GRAPH_API_ENDPOINT = "https://graph.microsoft.com/v1.0"
CLIENT_ID = os.getenv("GRAPH_CLIENT_ID")
CLIENT_SECRET = os.getenv("GRAPH_CLIENT_SECRET")
TENANT_ID = os.getenv("GRAPH_TENANT_ID")
USER = os.getenv("GRAPH_USER")  # real mailbox, support@prismavalet.com

DEFAULT_FROM_EMAIL = "noreply@prismavalet.com"
DEFAULT_FROM_NAME = "Prisma Car Care"
DEFAULT_REPLY_TO = "support@prismavalet.com"


def _setting_or_env(name, default=None):
    """
    Resolve a Graph mail setting from Django settings, then the environment.

    A non-empty string on ``django.conf.settings`` wins so ``override_settings``
    and the deployed settings module are the source of truth. Otherwise the
    process environment is used, then ``default``.
    """
    try:
        from django.conf import settings as django_settings
    except ImportError:
        django_settings = None

    if django_settings is not None and django_settings.configured:
        value = getattr(django_settings, name, None)
        if isinstance(value, str) and value.strip():
            return value.strip()

    env_value = os.getenv(name)
    if isinstance(env_value, str) and env_value.strip():
        return env_value.strip()
    return default


def _mailbox_user():
    """Real mailbox for ``POST /users/{user}/sendMail``. Never the From alias."""
    return _setting_or_env("GRAPH_USER", USER)


def get_access_token():
    """
    Acquire a Microsoft Graph access token via MSAL (silent cache or client credentials).

    Returns:
        str: Bearer token for Graph API requests.

    Raises:
        Exception: When token acquisition fails (includes MSAL error description).
    """
    authority = f"https://login.microsoftonline.com/{TENANT_ID}"
    app = msal.ConfidentialClientApplication(
        CLIENT_ID, authority=authority, client_credential=CLIENT_SECRET
    )

    # Prefer cached token from a prior acquisition in-process.
    result = app.acquire_token_silent(
        ["https://graph.microsoft.com/.default"], account=None
    )

    if not result:
        result = app.acquire_token_for_client(
            scopes=["https://graph.microsoft.com/.default"]
        )

    if "access_token" in result:
        return result["access_token"]
    else:
        raise Exception(
            f"Failed to acquire access token: {result.get('error')}, {result.get('error_description')}"
        )


def send_mail(subject, body_html, recipient):
    """
    Send an HTML email via the configured Graph mailbox.

    The request path uses the real mailbox (``GRAPH_USER``). The message From
    header is the noreply alias and Reply-To is the support address.

    Args:
        subject: Email subject line.
        body_html: HTML body content.
        recipient: To-address string.

    Returns:
        bool: True when Graph returns HTTP 202 Accepted.

    Raises:
        Exception: On non-202 Graph API responses (includes response body).
    """
    access_token = get_access_token()
    headers = {"Authorization": f"Bearer {access_token}"}
    from_address = _setting_or_env("GRAPH_FROM_EMAIL", DEFAULT_FROM_EMAIL)
    from_name = _setting_or_env("GRAPH_FROM_NAME", DEFAULT_FROM_NAME)
    reply_to = _setting_or_env("GRAPH_REPLY_TO", DEFAULT_REPLY_TO)
    mailbox = _mailbox_user()
    email_msg = {
        "message": {
            "subject": subject,
            "body": {"contentType": "HTML", "content": body_html},
            "toRecipients": [{"emailAddress": {"address": recipient}}],
            "from": {
                "emailAddress": {
                    "address": from_address,
                    "name": from_name,
                }
            },
            "replyTo": [{"emailAddress": {"address": reply_to}}],
        }
    }

    response = requests.post(
        f"{GRAPH_API_ENDPOINT}/users/{mailbox}/sendMail",
        headers=headers,
        json=email_msg,
    )

    if response.status_code == 202:
        return True
    else:
        raise Exception(f"Graph API error {response.status_code}: {response.text}")
