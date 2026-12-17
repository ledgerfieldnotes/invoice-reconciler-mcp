"""Plain-language notes the tools share."""


def count(n, what):
    return f"{n} {what}{'' if n == 1 else 's'}"


def left_out(invoices, movements, invoice_filter="the invoice row filter", movement_filter="the payment row filter"):
    """What was not reconciled, in words; '' if nothing."""
    said = []
    for table, kind, rule in ((invoices, "invoice", invoice_filter), (movements, "payment", movement_filter)):
        n = table.left_out
        if n["filtered"]:
            said.append(f"{count(n['filtered'], kind + ' row')} not matching {rule}")
        if n["total"]:
            said.append(f"{count(n['total'], 'total line')} in the {kind}s file")
        if n["no id"]:
            said.append(f"{count(n['no id'], 'invoice row')} with no invoice number (such as a total line)")
        if n["zero"]:
            said.append(count(n["zero"], f"zero-amount {kind} row"))
        if n["repeat"]:
            said.append(f"{count(n['repeat'], 'repeated invoice row')} (each invoice counted once)")
    return "Left out: " + ", ".join(said) + "." if said else ""
