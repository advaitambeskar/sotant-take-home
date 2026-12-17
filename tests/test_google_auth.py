import json
import os
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

from backend import google_auth


class VendorAuthorizationTests(unittest.TestCase):
    def test_vendor_uses_its_own_oauth_client_and_token(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        client_path = directory / "vendor-client.json"
        client_path.touch()
        vendor_token = directory / "vendor-token.json"
        buyer_token = directory / "token.json"
        buyer_token.write_text("buyer credentials", encoding="utf-8")
        self.enterContext(patch.dict(os.environ, {"DEMO_VENDOR_EMAIL": "vendor@gmail.com"}))
        self.enterContext(patch.multiple(
            google_auth, VENDOR_CLIENT_PATH=client_path, VENDOR_TOKEN_PATH=vendor_token, TOKEN_PATH=buyer_token,
        ))
        token = {"refresh_token": "test token", "client_id": "vendor client", "client_secret": "test secret",
                 "scopes": list(google_auth.GMAIL_SCOPES)}
        credentials = Mock(refresh_token=token["refresh_token"], granted_scopes=google_auth.GMAIL_SCOPES)
        credentials.to_json.return_value = json.dumps(token)
        flow = Mock(client_type="installed")
        flow.run_local_server.return_value = credentials
        session = Mock()
        session.get.return_value.json.return_value = {"emailAddress": "vendor@gmail.com"}
        with (
            patch.object(google_auth.InstalledAppFlow, "from_client_secrets_file", return_value=flow) as create_flow,
            patch.object(google_auth, "AuthorizedSession", return_value=nullcontext(session)),
        ):
            self.assertEqual(google_auth.authorize(vendor_mailbox=True), "vendor@gmail.com")
        create_flow.assert_called_once_with(str(client_path), scopes=google_auth.GMAIL_SCOPES,
                                            autogenerate_code_verifier=True)
        self.assertEqual(google_auth.load_credentials(vendor_mailbox=True).client_id, "vendor client")
        self.assertEqual(buyer_token.read_text(encoding="utf-8"), "buyer credentials")
