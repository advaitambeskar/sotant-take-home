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
GMAIL_USER_URL = "https://gmail.googleapis.com/gmail/v1/users/me"
GOOGLE_TIMEOUT = 20
RECONNECT = "Run uv run --locked python -m backend.google_auth to connect the demo account."
SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/drive.readonly",
)


class GoogleSetupError(RuntimeError):
    """The local demo needs Google configuration or authorization."""


def google_setting(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise GoogleSetupError(f"Set {name} in .env.")
    return value


def load_credentials() -> Credentials:
    expected_email = google_setting("GOOGLE_DEMO_EMAIL")
    try:
        token = json.loads(TOKEN_PATH.read_text(encoding="utf-8"))
        if not isinstance(token, dict):
            raise ValueError("Expected an OAuth token object.")
        credentials = Credentials.from_authorized_user_info(token)
    except (AttributeError, OSError, TypeError, ValueError) as error:
        raise GoogleSetupError(RECONNECT) from error

    if (
        token.get("account") != expected_email.casefold()
        or not credentials.refresh_token
        or not credentials.has_scopes(SCOPES)
    ):
        raise GoogleSetupError(RECONNECT)
    return credentials


def authorize() -> str:
    expected_email = google_setting("GOOGLE_DEMO_EMAIL")
    if not CLIENT_PATH.is_file():
        raise GoogleSetupError("Save the Desktop app OAuth credentials as .google/client.json.")

    flow = InstalledAppFlow.from_client_secrets_file(
        str(CLIENT_PATH), scopes=SCOPES, autogenerate_code_verifier=True
    )
    if flow.client_type != "installed":
        raise GoogleSetupError("Create a Desktop app OAuth client and download its JSON file.")
    credentials = flow.run_local_server(
        host="127.0.0.1", port=0, login_hint=expected_email, prompt="consent"
    )
    granted_scopes = credentials.granted_scopes or credentials.scopes or ()
    if not credentials.refresh_token or not set(SCOPES).issubset(granted_scopes):
        raise GoogleSetupError("Approve all requested Gmail and Drive permissions and try again.")

    with AuthorizedSession(credentials, refresh_timeout=GOOGLE_TIMEOUT) as session:
        profile = session.get(f"{GMAIL_USER_URL}/profile", timeout=GOOGLE_TIMEOUT)
        profile.raise_for_status()
        email = profile.json()["emailAddress"]
    if email.casefold() != expected_email.casefold():
        raise GoogleSetupError("Sign in with the Google account configured in GOOGLE_DEMO_EMAIL.")

    token = json.loads(credentials.to_json())
    token["account"] = email.casefold()
    # Replace the saved token only after the new sign-in has passed the checks above.
    file = NamedTemporaryFile(dir=TOKEN_PATH.parent, mode="w", encoding="utf-8", delete=False)
    temporary_path = Path(file.name)
    try:
        with file:
            json.dump(token, file)
        temporary_path.replace(TOKEN_PATH)
    finally:
        temporary_path.unlink(missing_ok=True)
    return email


def main() -> None:
    load_dotenv(PROJECT_ROOT / ".env")
    try:
        email = authorize()
    except GoogleSetupError as error:
        raise SystemExit(str(error)) from None
    except (GoogleAuthError, KeyError, OAuth2Error, OSError, ValueError, Warning) as error:
        raise SystemExit(
            f"Google sign-in failed ({type(error).__name__}). "
            "Check the client JSON, enable both APIs, and approve Gmail and Drive access."
        ) from None
    print(f"Connected Gmail and Drive as {email}.")


if __name__ == "__main__":
    main()
