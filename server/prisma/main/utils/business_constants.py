"""
Canonical business rules for Prisma Car Care (crew / detailer service).

Keep VAT and travel-fee values here so settings, geo pricing, docs, and tests
do not drift. Import from this module rather than hard-coding elsewhere.
"""
from decimal import Decimal

# Irish VAT applied to B2C pricing (13.5%).
VAT_RATE = Decimal("0.135")
VAT_PERCENT = Decimal("13.5")

# Travel surcharge when the client is outside the free zone but still in range
# (> 25 km and ≤ 35 km from the Spire of Dublin).
TRAVEL_SURCHARGE_EUR = Decimal("10.00")
