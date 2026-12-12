from collections import defaultdict

from apps.accounting.models import Account, JournalEntry, JournalLine, JournalReversal
from apps.common.errors import DomainError
from apps.common.money import MAX_MINOR


def entry(ctx, source, period, specs, *, event_key="posted", closing=False):
    """Positive signed values are debits; negative values are credits."""
    accounts = {
        a.code: a for a in Account.objects.filter(organization=ctx.organization, active=True)
    }
    totals = defaultdict(int)
    for spec in specs:
        code, signed = spec[:2]
        account = accounts.get(code)
        if account is None:
            raise DomainError("missing_account", f"Configure active account {code}.", 422)
        if abs(signed) > MAX_MINOR:
            raise DomainError("amount_overflow", "Journal amount is too large.", 422)
        dimensions = spec[2] if len(spec) > 2 else {}
        totals[
            (
                account.id,
                dimensions.get("party"),
                dimensions.get("product"),
                dimensions.get("warehouse"),
            )
        ] += signed
    totals = {key: value for key, value in totals.items() if value}
    if any(abs(value) > MAX_MINOR for value in totals.values()):
        raise DomainError("amount_overflow", "Aggregated journal amount is too large.", 422)
    if not totals:
        return None
    if len(totals) < 2 or sum(totals.values()) != 0:
        raise DomainError("unbalanced_journal", "The posting journal does not balance.")
    journal = JournalEntry.objects.create(
        organization=ctx.organization,
        source=source,
        period=period,
        business_date=source.business_date,
        event_key=event_key,
        closing=closing,
        description=f"{source.kind}: {source.reference or source.id}",
    )
    JournalLine.objects.bulk_create(
        [
            JournalLine(
                organization=ctx.organization,
                entry=journal,
                account_id=account,
                debit_minor=max(value, 0),
                credit_minor=max(-value, 0),
                party_id=party,
                product_id=product,
                warehouse_id=warehouse,
            )
            for (account, party, product, warehouse), value in totals.items()
        ]
    )
    return journal


def reverse_entry(ctx, original, source, period):
    if JournalReversal.objects.filter(original=original).exists():
        raise DomainError("already_reversed", "This journal has already been reversed.")
    specs = [
        (
            line.account.code,
            line.credit_minor - line.debit_minor,
            {
                "party": line.party_id,
                "product": line.product_id,
                "warehouse": line.warehouse_id,
            },
        )
        for line in original.lines.select_related("account")
    ]
    reversing = entry(
        ctx,
        source,
        period,
        specs,
        event_key=f"reverse:{original.id}",
        closing=original.closing,
    )
    JournalReversal.objects.create(
        organization=ctx.organization,
        original=original,
        reversing_entry=reversing,
    )
    return reversing
