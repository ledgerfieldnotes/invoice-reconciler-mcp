# Invoice Reconciler MCP (free edition)

<!-- mcp-name: io.github.ledgerfieldnotes/invoice-reconciler-mcp -->

An MCP server for month-end: it checks invoices against payments and refunds. Give it two CSVs in a chat with Claude (or any MCP client) and it returns a report of which invoices are paid, partly paid, overpaid, unpaid or refunded, and which payments match no invoice.

- Runs on your computer. No network calls, no dependencies beyond Python 3.10 or later.
- Read-only: it never makes or schedules a payment.
- Exact matching on invoice numbers, in whole cents. No fuzzy guessing.

## Install

You need [uv](https://docs.astral.sh/uv/).

Claude Code:

```bash
claude mcp add invoice-reconciler -- uvx --from git+https://github.com/ledgerfieldnotes/invoice-reconciler-mcp invoice-reconciler-mcp
```

Claude Desktop (`claude_desktop_config.json`), Cursor, VS Code or any other MCP client:

```json
{
  "mcpServers": {
    "invoice-reconciler": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/ledgerfieldnotes/invoice-reconciler-mcp", "invoice-reconciler-mcp"]
    }
  }
}
```

## The tool: `reconcile_invoices`

| Input | Columns |
|---|---|
| `invoices_csv` | `invoice_id`, `currency`, `amount` |
| `movements_csv` | `movement_id`, `invoice_id`, `currency`, `amount` (refunds negative) |

The report has one line per invoice and one per payment that needs a look:

- Invoices: `paid`, `partial`, `overpaid`, `unpaid`, `fully_refunded`, `net_refund`, or `currency_hold` (a payment for it came in another currency, so a person should check it).
- Payments: `duplicate_row` (the same row twice, counted once), `unmatched_movement` (its invoice is not in the invoices file), `currency_mismatch`, `no_invoice_reference`.

It reads CSVs the way programs export them:

- column titles in any capitals or spacing (`Invoice ID` reads as `invoice_id`), extra columns, and title lines above the column titles
- comma, semicolon or tab separated
- amounts like `1,234.56`, `$75.00`, `(10.00)` and `1.234,56 €`
- 19 currencies with two decimals: USD, EUR, GBP, CAD, AUD, NZD, CHF, SEK, NOK, DKK, PLN, CZK, SGD, HKD, MXN, BRL, ZAR, INR, ILS
- Total lines and zero-amount rows are left out, and a row listed twice is counted once; the answer says how many

It refuses what it cannot read safely and names the line, for example a `€` amount on a USD row.

Each CSV can be up to 1 MiB of text, since it passes through the conversation.

## Example

`invoices_csv`:

```csv
invoice_id,currency,amount
INV-41,USD,120.00
INV-42,USD,300.00
INV-43,EUR,97.25
INV-44,USD,75.00
INV-45,GBP,22.00
```

`movements_csv`:

```csv
movement_id,invoice_id,currency,amount
P-100,INV-41,USD,40.00
P-101,INV-41,USD,80.00
P-101,INV-41,USD,80.00
P-102,INV-42,USD,300.00
R-103,INV-42,USD,-25.00
P-104,INV-43,USD,97.25
P-105,INV-44,USD,75.00
R-106,INV-44,USD,-75.00
P-107,INV-99,USD,70.00
```

Report:

```csv
record,invoice_id,movement_id,currency,expected,observed_net,status
invoice,INV-41,,USD,120.00,120.00,paid
invoice,INV-42,,USD,300.00,275.00,partial
invoice,INV-43,,EUR,97.25,0.00,currency_hold
invoice,INV-44,,USD,75.00,0.00,fully_refunded
invoice,INV-45,,GBP,22.00,0.00,unpaid
movement,INV-41,P-101,USD,,80.00,duplicate_row
movement,INV-43,P-104,USD,,97.25,currency_mismatch
movement,INV-99,P-107,USD,,70.00,unmatched_movement
```

## Free and full editions

The free edition reads CSV text that is already in the chat, so your invoice numbers and amounts go to the AI model you are using. The [full edition](https://sigrix.io/mcp/c88e41af-4d89-450b-8789-6154fd8fcb4c) ($29 on Sigrix) adds a second tool that reads the files on your computer instead.

| | Free (this repo) | Full edition |
|---|---|---|
| Reconcile CSV text in the chat | Yes | Yes |
| Read the files on your computer by path | No | Yes |
| What reaches the AI model | The CSV text and the report | Only counts by status, the column titles it read and where it saved the report |
| Size | 1 MiB of text per CSV | Files up to 100 MB |
| Your own column names (Stripe, PayPal, bank Debit/Credit exports) | No | Yes |
| Keep only some rows (for example Stripe charges and refunds) | No | Yes |
| Report saved beside your files, never replacing one | No | Yes |

## Privacy

No network calls and no telemetry. The CSV text is written to a temporary folder for reading and deleted when the call ends.

## License

MIT
