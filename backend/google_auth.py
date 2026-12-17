import argparse
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from dotenv import load_dotenv
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from oauthlib.oauth2 import OAuth2Error

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CLIENT_PATH = PROJECT_ROOT / ".google" / "client.json"
TOKEN_PATH = PROJECT_ROOT / ".google" / "token.json"
VENDOR_CLIENT_PATH = PROJECT_ROOT / ".google" / "vendor-client.json"
VENDOR_TOKEN_PATH = PROJECT_ROOT / ".google" / "vendor-token.json"
GMAIL_USER_URL = "https://gmail.googleapis.com/gmail/v1/users/me"
GOOGLE_TIMEOUT = 20
RECONNECT = "Run uv run --locked python -m backend.google_auth to connect the demo account."
VENDOR_RECONNECT = "Run uv run --locked python -m backend.google_auth --vendor to connect the demo vendor."
GMAIL_SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
)
SCOPES = (*GMAIL_SCOPES, "https://www.googleapis.com/auth/drive.readonly")


class GoogleSetupError(RuntimeError):
    """The local demo needs Google configuration or authorization."""


def google_setting(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise GoogleSetupError(f"Set {name} in .env.")
    return value


def load_credentials(*, vendor_mailbox: bool = False) -> Credentials:
    email_setting = "DEMO_VENDOR_EMAIL" if vendor_mailbox else "GOOGLE_DEMO_EMAIL"
    expected_email = google_setting(email_setting)
    token_path = VENDOR_TOKEN_PATH if vendor_mailbox else TOKEN_PATH
    scopes = GMAIL_SCOPES if vendor_mailbox else SCOPES
    reconnect = VENDOR_RECONNECT if vendor_mailbox else RECONNECT
    try:
        token = json.loads(token_path.read_text(encoding="utf-8"))
        if not isinstance(token, dict):
            raise ValueError("Expected an OAuth token object.")
        credentials = Credentials.from_authorized_user_info(token)
    except (AttributeError, OSError, TypeError, ValueError) as error:
        raise GoogleSetupError(reconnect) from error

    if (
        token.get("account") != expected_email.casefold()
        or not credentials.refresh_token
        or not credentials.has_scopes(scopes)
    ):
        raise GoogleSetupError(reconnect)
    return credentials


def authorize(*, vendor_mailbox: bool = False) -> str:
    email_setting = "DEMO_VENDOR_EMAIL" if vendor_mailbox else "GOOGLE_DEMO_EMAIL"
    expected_email = google_setting(email_setting)
    client_path = VENDOR_CLIENT_PATH if vendor_mailbox else CLIENT_PATH
    token_path = VENDOR_TOKEN_PATH if vendor_mailbox else TOKEN_PATH
    scopes = GMAIL_SCOPES if vendor_mailbox else SCOPES
    if not client_path.is_file():
        raise GoogleSetupError(f"Save the Desktop app OAuth credentials as .google/{client_path.name}.")

    flow = InstalledAppFlow.from_client_secrets_file(
        str(client_path), scopes=scopes, autogenerate_code_verifier=True
    )
    if flow.client_type != "installed":
        raise GoogleSetupError("Create a Desktop app OAuth client and download its JSON file.")
    credentials = flow.run_local_server(
        host="127.0.0.1", port=0, login_hint=expected_email, prompt="consent"
    )
    granted_scopes = credentials.granted_scopes or credentials.scopes or ()
    if not credentials.refresh_token or not set(scopes).issubset(granted_scopes):
        raise GoogleSetupError("Approve all requested Google permissions and try again.")

    with AuthorizedSession(credentials, refresh_timeout=GOOGLE_TIMEOUT) as session:
        profile = session.get(f"{GMAIL_USER_URL}/profile", timeout=GOOGLE_TIMEOUT)
        profile.raise_for_status()
        email = profile.json()["emailAddress"]
    if email.casefold() != expected_email.casefold():
        raise GoogleSetupError(f"Sign in with the Google account configured in {email_setting}.")

    token = json.loads(credentials.to_json())
    token["account"] = email.casefold()
    # Replace the saved token only after the new sign-in has passed the checks above.
    file = NamedTemporaryFile(dir=token_path.parent, mode="w", encoding="utf-8", delete=False)
    temporary_path = Path(file.name)
    try:
        with file:
            json.dump(token, file)
        temporary_path.replace(token_path)
    finally:
        temporary_path.unlink(missing_ok=True)
    return email


def main() -> None:
    parser = argparse.ArgumentParser(description="Connect a Gmail account for the demo.")
    parser.add_argument("--vendor", action="store_true", help="Connect the separate demo vendor mailbox.")
    args = parser.parse_args()
    load_dotenv(PROJECT_ROOT / ".env")
    try:
        email = authorize(vendor_mailbox=args.vendor)
    except GoogleSetupError as error:
        raise SystemExit(str(error)) from None
    except (GoogleAuthError, KeyError, OAuth2Error, OSError, ValueError, Warning) as error:
        raise SystemExit(
            f"Google sign-in failed ({type(error).__name__}). "
            "Check the client JSON, enabled APIs, and requested permissions."
        ) from None
    service = "vendor Gmail" if args.vendor else "Gmail and Drive"
    print(f"Connected {service} as {email}.")


if __name__ == "__main__":
    main()
