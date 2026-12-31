"""
In-process Stripe stub for local deep tests.

No network calls, no real money. Activated when PRISMA_STRIPE_STUB=1.
Webhook helper: send header Stripe-Signature: t=1,v1=stub with raw JSON body.
"""
from __future__ import annotations

import json
import time
import uuid
from types import SimpleNamespace


_STORE: dict[str, dict] = {
    "customers": {},
    "payment_intents": {},
    "refunds": {},
    "invoices": {},
    "subscriptions": {},
    "ephemeral_keys": {},
}


def _id(prefix: str) -> str:
    return f"{prefix}_stub_{uuid.uuid4().hex[:24]}"


class _StripeObj(SimpleNamespace):
    def __getitem__(self, key):
        return getattr(self, key)

    def get(self, key, default=None):
        return getattr(self, key, default)

    def to_dict(self):
        return dict(self.__dict__)


def _pi_obj(data: dict) -> _StripeObj:
    return _StripeObj(**data)


class _CustomerAPI:
    @staticmethod
    def create(**kwargs):
        cid = _id("cus")
        obj = {"id": cid, "email": kwargs.get("email"), "metadata": kwargs.get("metadata") or {}}
        _STORE["customers"][cid] = obj
        return _StripeObj(**obj)

    @staticmethod
    def retrieve(customer_id, **kwargs):
        obj = _STORE["customers"].get(customer_id)
        if not obj:
            # Auto-create missing so retrieve-or-create flows work
            obj = {"id": customer_id, "email": None, "metadata": {}}
            _STORE["customers"][customer_id] = obj
        return _StripeObj(**obj)


class _PaymentIntentAPI:
    @staticmethod
    def create(**kwargs):
        pi_id = _id("pi")
        amount = int(kwargs.get("amount") or 0)
        data = {
            "id": pi_id,
            "object": "payment_intent",
            "amount": amount,
            "currency": kwargs.get("currency") or "eur",
            "status": "requires_payment_method",
            "client_secret": f"{pi_id}_secret_stub",
            "customer": kwargs.get("customer"),
            "metadata": dict(kwargs.get("metadata") or {}),
            "payment_method_types": kwargs.get("payment_method_types") or ["card"],
        }
        _STORE["payment_intents"][pi_id] = data
        return _pi_obj(data)

    @staticmethod
    def retrieve(pi_id, **kwargs):
        data = _STORE["payment_intents"].get(pi_id)
        if not data:
            data = {
                "id": pi_id,
                "object": "payment_intent",
                "amount": 0,
                "currency": "eur",
                "status": "succeeded",
                "client_secret": f"{pi_id}_secret_stub",
                "customer": None,
                "metadata": {},
            }
            _STORE["payment_intents"][pi_id] = data
        return _pi_obj(data)

    @staticmethod
    def confirm(pi_id, **kwargs):
        data = _STORE["payment_intents"].setdefault(
            pi_id,
            {
                "id": pi_id,
                "object": "payment_intent",
                "amount": 0,
                "currency": "eur",
                "status": "succeeded",
                "client_secret": f"{pi_id}_secret_stub",
                "customer": None,
                "metadata": {},
            },
        )
        data["status"] = "succeeded"
        return _pi_obj(data)


class _EphemeralKeyAPI:
    @staticmethod
    def create(**kwargs):
        eid = _id("ephkey")
        obj = {"id": eid, "secret": f"{eid}_secret", "object": "ephemeral_key"}
        _STORE["ephemeral_keys"][eid] = obj
        return _StripeObj(**obj)


class _RefundAPI:
    @staticmethod
    def create(**kwargs):
        rid = _id("re")
        obj = {
            "id": rid,
            "object": "refund",
            "amount": kwargs.get("amount"),
            "payment_intent": kwargs.get("payment_intent"),
            "status": "succeeded",
            "metadata": dict(kwargs.get("metadata") or {}),
        }
        _STORE["refunds"][rid] = obj
        return _StripeObj(**obj)


class _InvoiceAPI:
    @staticmethod
    def create(**kwargs):
        iid = _id("in")
        obj = {
            "id": iid,
            "object": "invoice",
            "status": "draft",
            "customer": kwargs.get("customer"),
            "metadata": dict(kwargs.get("metadata") or {}),
            "hosted_invoice_url": f"http://127.0.0.1:8000/stub-invoice/{iid}",
            "invoice_pdf": None,
            "amount_due": 0,
            "amount_paid": 0,
            "currency": "eur",
            "lines": {"data": []},
        }
        _STORE["invoices"][iid] = obj
        return _StripeObj(**obj)

    @staticmethod
    def retrieve(invoice_id, **kwargs):
        obj = _STORE["invoices"].get(invoice_id) or {
            "id": invoice_id,
            "object": "invoice",
            "status": "paid",
            "customer": None,
            "metadata": {},
            "hosted_invoice_url": f"http://127.0.0.1:8000/stub-invoice/{invoice_id}",
            "amount_due": 0,
            "amount_paid": 0,
            "currency": "eur",
            "lines": {"data": []},
        }
        return _StripeObj(**obj)

    @staticmethod
    def finalize_invoice(invoice_id, **kwargs):
        obj = _STORE["invoices"].setdefault(invoice_id, {"id": invoice_id, "object": "invoice"})
        obj["status"] = "open"
        return _StripeObj(**obj)

    @staticmethod
    def send_invoice(invoice_id, **kwargs):
        obj = _STORE["invoices"].setdefault(invoice_id, {"id": invoice_id, "object": "invoice"})
        obj["status"] = "open"
        return _StripeObj(**obj)

    @staticmethod
    def void_invoice(invoice_id, **kwargs):
        obj = _STORE["invoices"].setdefault(invoice_id, {"id": invoice_id, "object": "invoice"})
        obj["status"] = "void"
        return _StripeObj(**obj)


class _InvoiceItemAPI:
    @staticmethod
    def create(**kwargs):
        iid = _id("ii")
        return _StripeObj(id=iid, object="invoiceitem", amount=kwargs.get("amount"), currency=kwargs.get("currency"))


class _SubscriptionAPI:
    @staticmethod
    def retrieve(sub_id, **kwargs):
        obj = _STORE["subscriptions"].get(sub_id) or {
            "id": sub_id,
            "object": "subscription",
            "status": "active",
            "items": {"data": []},
            "metadata": {},
        }
        return _StripeObj(**obj)

    @staticmethod
    def delete(sub_id, **kwargs):
        obj = {"id": sub_id, "object": "subscription", "status": "canceled"}
        _STORE["subscriptions"][sub_id] = obj
        return _StripeObj(**obj)


class _WebhookAPI:
    @staticmethod
    def construct_event(payload, sig_header, secret, tolerance=None):
        import stripe

        if not sig_header:
            raise stripe.error.SignatureVerificationError("No signature", sig_header)
        # Accept explicit stub signature, or any signature when secret is our stub secret.
        ok = (
            "v1=stub" in str(sig_header)
            or str(secret or "").startswith("whsec_local_stub")
            or str(sig_header).startswith("stub")
        )
        if not ok:
            raise stripe.error.SignatureVerificationError("Invalid stub signature", sig_header)
        if isinstance(payload, bytes):
            payload = payload.decode("utf-8")
        data = json.loads(payload)
        if "id" not in data:
            data["id"] = _id("evt")
        if "object" not in data:
            data["object"] = "event"
        if "created" not in data:
            data["created"] = int(time.time())
        return data


def install_stripe_stub() -> None:
    """Monkeypatch the stripe module used by Django views."""
    import stripe

    stripe.api_key = "sk_test_local_stub_not_a_real_key"
    stripe.Customer = _CustomerAPI
    stripe.PaymentIntent = _PaymentIntentAPI
    stripe.EphemeralKey = _EphemeralKeyAPI
    stripe.Refund = _RefundAPI
    stripe.Invoice = _InvoiceAPI
    stripe.InvoiceItem = _InvoiceItemAPI
    stripe.Subscription = _SubscriptionAPI
    stripe.Webhook = _WebhookAPI

    # Convenience used in some code paths
    if not hasattr(stripe, "StripeError"):
        stripe.StripeError = stripe.error.StripeError

    # Expose store for harness assertions
    stripe._PRISMA_STUB_STORE = _STORE
