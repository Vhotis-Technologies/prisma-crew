"""Graph sendMail payload: From alias and Reply-To, with the network mocked."""
from unittest.mock import patch

from django.template.loader import render_to_string
from django.test import SimpleTestCase, override_settings

from main.util.graph_mail import send_mail


def _accepted_response():
    response = type("Response", (), {})()
    response.status_code = 202
    response.text = ""
    return response


class GraphMailPayloadTests(SimpleTestCase):
    def _send(self, recipient="customer@example.com"):
        with patch("main.util.graph_mail.get_access_token", return_value="test-token") as token, patch(
            "main.util.graph_mail.requests.post", return_value=_accepted_response()
        ) as post:
            sent = send_mail("Booking update", "<p>Hello</p>", recipient)
        self.assertTrue(sent)
        token.assert_called_once_with()
        post.assert_called_once()
        url = post.call_args.args[0]
        payload = post.call_args.kwargs["json"]
        headers = post.call_args.kwargs["headers"]
        self.assertEqual(headers["Authorization"], "Bearer test-token")
        return url, payload

    def test_default_from_and_reply_to(self):
        url, payload = self._send()
        message = payload["message"]
        self.assertEqual(
            message["from"]["emailAddress"],
            {
                "address": "noreply@prismavalet.com",
                "name": "Prisma Car Care",
            },
        )
        self.assertEqual(
            message["replyTo"],
            [{"emailAddress": {"address": "support@prismavalet.com"}}],
        )
        self.assertEqual(
            message["toRecipients"],
            [{"emailAddress": {"address": "customer@example.com"}}],
        )
        self.assertIn("/users/support@prismavalet.com/sendMail", url)
        self.assertNotIn("noreply@prismavalet.com", url)

    @override_settings(
        GRAPH_USER="support@prismavalet.com",
        GRAPH_FROM_EMAIL="alias-from@prismavalet.com",
        GRAPH_FROM_NAME="Prisma Alias",
        GRAPH_REPLY_TO="replies@prismavalet.com",
    )
    def test_settings_override_from_and_reply_to(self):
        url, payload = self._send("driver@example.com")
        message = payload["message"]
        self.assertEqual(
            message["from"]["emailAddress"],
            {"address": "alias-from@prismavalet.com", "name": "Prisma Alias"},
        )
        self.assertEqual(
            message["replyTo"],
            [{"emailAddress": {"address": "replies@prismavalet.com"}}],
        )
        self.assertIn("/users/support@prismavalet.com/sendMail", url)
        self.assertNotIn("alias-from@prismavalet.com", url)

    @override_settings(
        GRAPH_USER="support@prismavalet.com",
        GRAPH_FROM_EMAIL="",
        GRAPH_FROM_NAME="",
        GRAPH_REPLY_TO="",
    )
    def test_code_defaults_when_settings_and_env_blank(self):
        blank = {
            "GRAPH_FROM_EMAIL": "",
            "GRAPH_FROM_NAME": "",
            "GRAPH_REPLY_TO": "",
        }
        with patch.dict("os.environ", blank, clear=False):
            url, payload = self._send()
        message = payload["message"]
        self.assertEqual(
            message["from"]["emailAddress"],
            {
                "address": "noreply@prismavalet.com",
                "name": "Prisma Car Care",
            },
        )
        self.assertEqual(
            message["replyTo"],
            [{"emailAddress": {"address": "support@prismavalet.com"}}],
        )
        self.assertIn("/users/support@prismavalet.com/sendMail", url)

    @override_settings(
        GRAPH_USER="",
        GRAPH_FROM_EMAIL="",
        GRAPH_FROM_NAME="",
        GRAPH_REPLY_TO="",
    )
    def test_env_fallback_when_settings_blank(self):
        env = {
            "GRAPH_USER": "support@prismavalet.com",
            "GRAPH_FROM_EMAIL": "env-from@prismavalet.com",
            "GRAPH_FROM_NAME": "Env Name",
            "GRAPH_REPLY_TO": "env-reply@prismavalet.com",
        }
        with patch.dict("os.environ", env, clear=False):
            url, payload = self._send()
        message = payload["message"]
        self.assertEqual(message["from"]["emailAddress"]["address"], "env-from@prismavalet.com")
        self.assertEqual(message["from"]["emailAddress"]["name"], "Env Name")
        self.assertEqual(
            message["replyTo"],
            [{"emailAddress": {"address": "env-reply@prismavalet.com"}}],
        )
        self.assertIn("/users/support@prismavalet.com/sendMail", url)


class BaseEmailFooterTests(SimpleTestCase):
    def test_footer_adds_support_contact_without_duplicating_legal_links(self):
        html = render_to_string("base_email.html")
        self.assertEqual(html.count('href="mailto:support@prismavalet.com"'), 1)
        self.assertIn("Contact us:", html)
        self.assertEqual(html.count("Privacy Policy"), 1)
        self.assertEqual(html.count("Terms of Service"), 1)

    def test_child_template_keeps_its_own_contact_link(self):
        html = render_to_string("welcome_email.html")
        # Body already links support@; the shared footer adds one more, not a second copy of that body link.
        self.assertEqual(html.count('href="mailto:support@prismavalet.com"'), 2)
        self.assertIn("Contact us:", html)
        self.assertEqual(html.count("Privacy Policy"), 1)
