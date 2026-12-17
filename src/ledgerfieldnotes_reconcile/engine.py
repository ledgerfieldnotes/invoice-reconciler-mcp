"""Reconcile invoiced amounts with receipts and refunds by exact reference."""
import argparse
import codecs
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass, field
from itertools import islice, zip_longest
import os
from pathlib import Path
import re
import shutil
from tempfile import NamedTemporaryFile
from typing import NamedTuple

# Currencies with two decimal places (ISO 4217), so every amount is a whole number of cents.
CURRENCIES = frozenset({'USD', 'EUR', 'GBP', 'CAD', 'AUD', 'NZD', 'CHF', 'SEK', 'NOK', 'DKK', 'PLN', 'CZK',
                        'SGD', 'HKD', 'MXN', 'BRL', 'ZAR', 'INR', 'ILS'})
# The currency symbols an amount may carry, and the currencies each is written for.
SYMBOL_CURRENCIES = {'$': frozenset({'USD', 'CAD', 'AUD', 'NZD', 'SGD', 'HKD', 'MXN', 'BRL'}),
                     '€': frozenset({'EUR'}), '£': frozenset({'GBP'})}
SYMBOLS = ''.join(SYMBOL_CURRENCIES)
# Starts with a letter or digit, so no value written to the report reads as a spreadsheet formula.
REFERENCE = re.compile(r'[A-Za-z0-9#](?:[A-Za-z0-9 #_./:-]{0,126}[A-Za-z0-9#_./:-])?', re.ASCII)
REFERENCE_RULE = '1 to 128 letters, digits, spaces or # _ . / : -, starting with a letter, digit or #'
# The label of a total or subtotal line where an ID belongs: Total, TOTAL:, Totals, Subtotal, Grand total, Total for June.
TOTAL_LABEL = re.compile(r'(?:grand |sub-?|sub )?totals?:?(?: .*)?', re.IGNORECASE | re.DOTALL)
DOT_DECIMAL = re.compile(r'(?:0|[1-9]\d{0,2}(?:,\d{3})+|[1-9]\d*)(?:\.\d{1,2})?', re.ASCII)  # 1,234.56
GROUP_MARKS = '[.   ]'  # thousands marks with a decimal comma: dot, space, no-break space, narrow no-break space
COMMA_DECIMAL = re.compile(rf'(?:0|[1-9]\d{{0,2}}(?:{GROUP_MARKS}\d{{3}})+|[1-9]\d*),\d{{1,2}}', re.ASCII)  # 1.234,56
DIGIT_RUN = re.compile(r'\d{3}', re.ASCII)  # in an ID, a date or a year; column titles rarely hold one
MOST_DIGITS = 12
SEPARATORS = (',', '\t', ';')
TITLE_SEARCH = 20  # lines that may come above the column titles: report exports put a few there
TITLES_SHOWN, TITLE_CHARS = 40, 80  # an error lists at most this many column titles, each cut to this length
INVOICES = ('invoice_id', 'currency', 'amount')
MOVEMENTS = ('movement_id', 'invoice_id', 'currency', 'amount')
MONEY_OUT = 'amount_out'  # optional movements column: money out, when a bank file splits money in and out
FIELDS = ('record', 'invoice_id', 'movement_id', 'currency', 'expected', 'observed_net', 'status')
INVOICE_STATUSES = ('paid', 'partial', 'overpaid', 'unpaid', 'fully_refunded', 'net_refund', 'currency_hold')
MOVEMENT_FLAGS = ('unmatched_movement', 'currency_mismatch', 'duplicate_row', 'no_invoice_reference')


class RowError(ValueError):
    """A rejected row: the file, the line, what is wrong, and the value copied from the file (if any)."""

    def __init__(self, source, line, problem, value=None):
        self.source, self.line, self.problem, self.value = source, line, problem, value
        super().__init__(self.without_value() if value is None else f'{self.without_value()} {value}')

    def without_value(self):
        """The same message with nothing copied from the file."""
        return f'{self.source}:{self.line} {self.problem}'


class ColumnsError(ValueError):
    """The file's columns do not hold what the layout asks for.

    missing: the fields (or row-filter column titles) not found. titles: the file's column titles, or
    None when no line above its data reads as titles (then nothing from the file is repeated).
    """

    def __init__(self, source, missing, titles):
        self.source, self.missing, self.titles = source, tuple(missing), titles
        shown = 'no line above its data reads as column titles' if titles is None else \
            f'its column titles are {self.titles_text()}'
        super().__init__(f'{source} has no column for {", ".join(self.missing)}; {shown}')

    def titles_text(self):
        """The column titles, quoted: at most TITLES_SHOWN of them, each cut to TITLE_CHARS characters."""
        quoted = [repr(title if len(title) <= TITLE_CHARS else title[:TITLE_CHARS - 3] + '...')
                  for title in self.titles[:TITLES_SHOWN]]
        if len(self.titles) > TITLES_SHOWN:
            quoted.append(f'and {len(self.titles) - TITLES_SHOWN} more')
        return ', '.join(quoted)


@dataclass(frozen=True)
class Layout:
    """How to read one file.

    fields: INVOICES or MOVEMENTS. columns: field -> the file's column title, for fields whose column
    is not titled like the field (titles match ignoring case, spaces, '_' and '-'); it may also name
    MONEY_OUT, a money-out column, and then amount is the money-in column of the same file. currency: the
    currency of every row, for a file with no currency column. keep: column title -> the values a
    row must have there to be read; other rows are left out and counted.
    """
    fields: tuple
    columns: dict = field(default_factory=dict)
    currency: str = None
    keep: dict = field(default_factory=dict)


@dataclass
class Table:
    """One file, read: items by first field, exact repeats (counted once), and what was left out."""
    items: dict = field(default_factory=dict)
    repeated: list = field(default_factory=list)
    left_out: Counter = field(default_factory=Counter)  # 'filtered', 'total', 'no id', 'zero', 'repeat'
    sources: dict = field(default_factory=dict)  # field -> the column titles it was read from, or how it was set
    named_by_line: int = 0  # movement rows with no ID, named '(line N)' instead


def title_key(title):
    return ' '.join(title.replace('_', ' ').replace('-', ' ').split()).casefold()


class Amount(NamedTuple):
    """An amount as written: whole cents, the currency symbol written with it ('' if none), and its
    decimal mark: '.' or ',' if it has decimals, '?' for 1,234 (thousands, unless the file writes
    decimals with a comma: then three decimals), '' for none."""
    cents: int
    symbol: str
    mark: str


def read_amount(text):
    """The Amount in 1234.56, 1,234.56, 1.234,56, 1 234,56, -$5.00, (5.00), 5,00 €, +5.00 ..."""
    rest = text.strip()
    bracketed = len(rest) > 1 and rest[0] == '(' and rest[-1] == ')'
    if bracketed:
        rest = rest[1:-1].strip()
    sign = symbol = ''
    for _ in range(2):  # sign and symbol before the number, in either order
        if rest[:1] in ('+', '-') and not sign:
            sign, rest = rest[0], rest[1:].lstrip()
        elif rest[:1] and rest[0] in SYMBOLS and not symbol:
            symbol, rest = rest[0], rest[1:].lstrip()
    if rest[-1:] and rest[-1] in SYMBOLS and not symbol:
        symbol, rest = rest[-1], rest[:-1].rstrip()
    if bracketed and sign:
        raise ValueError('amount must be a number such as 1234.56, with at most two decimal places')
    if DOT_DECIMAL.fullmatch(rest):
        units, mark, fraction = rest.replace(',', '').partition('.')
        if not mark and rest.count(',') == 1:
            mark = '?'
    elif COMMA_DECIMAL.fullmatch(rest):
        units, mark, fraction = re.sub(GROUP_MARKS, '', rest).partition(',')
    else:
        raise ValueError('amount must be a number such as 1234.56, with at most two decimal places')
    if len(units) > MOST_DIGITS:
        raise ValueError(f'amount must be a number such as 1234.56, with at most {MOST_DIGITS} digits before the point')
    cents = int(units)*100 + int(fraction.ljust(2, '0'))
    return Amount(-cents if bracketed or sign == '-' else cents, symbol, mark)


def row_amount(row):
    """A row's amount in cents, and the Amounts it was read from: its amount column, or money in minus
    money out when the file splits them. Money out counts as money out whether written 25.00 or -25.00."""
    if MONEY_OUT not in row:
        amount = read_amount(row['amount'])
        return amount.cents, (amount,)
    money_in = read_amount(row['amount']) if row['amount'] else None
    money_out = read_amount(row[MONEY_OUT]) if row[MONEY_OUT] else None
    if not (money_in or money_out):
        read_amount('')  # refused: the row has no amount at all
    cents = (money_in.cents if money_in else 0) - (abs(money_out.cents) if money_out else 0)
    return cents, tuple(amount for amount in (money_in, money_out) if amount)


def reads_as_amount(text):
    try:
        read_amount(text)
        return True
    except ValueError:
        return False


def looks_like_data(cells):
    """True if a cell reads as an amount or holds three digits in a row (an ID, a date, a year)."""
    return any(DIGIT_RUN.search(text) or reads_as_amount(text) for text in cells)


def nonblank(reader):
    """Rows with something in them: a row of only spaces and separators is blank, however it is split."""
    return (row for row in reader if ''.join(row).replace(',', '').replace(';', '').strip())


def locate(titles, layout):
    """Field -> indexes of its column(s) (() when set another way), and the fields not found."""
    keys = [title_key(title) for title in titles]
    where, missing = {}, []
    for name in layout.fields + ((MONEY_OUT,) if MONEY_OUT in layout.columns else ()):
        asked = name in layout.columns
        found = tuple(i for i, key in enumerate(keys) if key == title_key(layout.columns.get(name, name)))
        if found or (not asked and ((name == 'currency' and layout.currency) or name == 'movement_id')):
            where[name] = found
        else:
            missing.append(f'{name} (column {layout.columns[name]!r})' if asked else name)
    return where, missing


@dataclass(frozen=True)
class Columns:
    """Where a file's column titles are, which columns hold each field, and how its text is stored."""
    separator: str
    title_line: int
    titles: tuple
    where: dict
    encoding: str
    errors: str

    def sources(self, layout):
        """Where each field's values come from, in words: column titles only, nothing from the rows."""
        said = {}
        for name, indexes in self.where.items():
            if indexes:
                said[name] = ' + '.join(repr(self.titles[i]) for i in indexes)
            else:
                said[name] = f'{layout.currency} for every row' if name == 'currency' else 'line numbers'
        if MONEY_OUT in said:
            said['amount'] += f' minus {said.pop(MONEY_OUT)}'
        return said


def text_encoding(path):
    """How the file's text is stored, as the encoding and errors arguments of open().

    UTF-8 (with or without a byte-order mark) and UTF-16 or UTF-32 with a mark are read as such. A file
    that is UTF-8 apart from a few bad bytes (it also holds letters such as ä written as UTF-8) is read
    as UTF-8 with each bad byte as U+FFFD, which no ID or amount accepts. Any other file is read as
    Windows-1252, the encoding of Excel's plain "CSV" save in Western languages; a byte Windows-1252
    leaves undefined stops the read with UnicodeDecodeError.
    """
    with path.open('rb') as stream:
        start = stream.read(4)
        if start in (codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE):
            return 'utf-32', 'strict'
        if start[:2] in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE):
            return 'utf-16', 'strict'
        stream.seek(0)
        decoder = codecs.getincrementaldecoder('utf-8')('replace')

        def pieces():
            for chunk in iter(lambda: stream.read(1 << 20), b''):
                yield decoder.decode(chunk)
            yield decoder.decode(b'', final=True)

        bad = beyond_ascii = 0
        for text in pieces():
            bad += text.count('�')
            beyond_ascii += len(text) - len(text.encode('ascii', 'ignore'))
    if not bad:
        return 'utf-8-sig', 'strict'
    return ('utf-8-sig', 'replace') if beyond_ascii > bad else ('cp1252', 'strict')


def likely_titles(seen):
    """For an error message: the line most likely to hold the column titles, or None.

    seen: (line, separator, cells) for each line searched, split each way. The file's separator is the
    one that splits the first line that looks like data into cells holding an amount, else into the most
    cells. A candidate comes above that data line and, split with that separator, has a title over each
    of its amounts and repeats none of its values. So no row of data is ever repeated back as if it were
    titles. Of the candidates: the one with the most cells, then the earliest.
    """
    first_data = min((line for line, _, cells in seen if looks_like_data(cells)), default=None)
    if first_data is None:
        candidates = seen
    else:
        splits = {separator: cells for line, separator, cells in seen if line == first_data}
        file_separator = max(splits, key=lambda s: (any(map(reads_as_amount, splits[s])), len(splits[s])))
        below = splits[file_separator]
        candidates = [(line, separator, cells) for line, separator, cells in seen
                      if line < first_data and separator == file_separator
                      and not any((value and title == value) or (not title and reads_as_amount(value))
                                  for title, value in zip_longest(cells, below, fillvalue=''))]
    best = max(((sum(map(bool, cells)), -line, cells) for line, _, cells in candidates), key=lambda c: c[:2], default=None)
    return best and best[2]


def find_columns(path, layout):
    """The first line, among the first TITLE_SEARCH + 1 and for any separator, whose titles hold every field."""
    seen, broken = [], []
    encoding, errors = text_encoding(path)
    for separator in SEPARATORS:
        with path.open(newline='', encoding=encoding, errors=errors) as stream:
            reader = csv.reader(stream, delimiter=separator, strict=True)
            try:
                for row in islice(nonblank(reader), TITLE_SEARCH + 1):
                    titles = tuple(cell.strip() for cell in row)
                    seen.append((reader.line_num, separator, titles))
                    where, missing = locate(titles, layout)
                    if not missing:
                        return Columns(separator, reader.line_num, titles, where, encoding, errors)
            except csv.Error as error:  # quote marks that only break with the wrong separator
                broken.append(error)
    if not seen:
        if broken:
            raise broken[0]
        raise ValueError(f'{path.name} is empty')
    titles = likely_titles(seen)
    raise ColumnsError(path.name, locate(titles or (), layout)[1], titles)


def cell(row, indexes):
    """The value in these columns: '' if all are blank; None if two of them disagree."""
    found = {row[i].strip() for i in indexes} - {''}
    return found.pop() if len(found) == 1 else (None if found else '')


def read_rows(path, layout, columns, left_out):
    """(line, {field: text}) for each kept row; rows left out by layout.keep are counted in left_out."""
    keys = [title_key(title) for title in columns.titles]
    keep = []
    for title, values in layout.keep.items():
        found = tuple(i for i, key in enumerate(keys) if key == title_key(title))
        if not found:
            raise ColumnsError(path.name, [f'row filter (column {title!r})'], columns.titles)
        keep.append((found, {value.strip().casefold() for value in values}))
    width = len(columns.titles)
    titled = max(i + 1 for i, title in enumerate(columns.titles) if title)  # trailing untitled columns may be cut off
    # A currency set for the whole file cannot be right for a row with another currency code in another column.
    other_columns = ()
    if layout.currency and not columns.where['currency']:
        used = {i for indexes in columns.where.values() for i in indexes}
        other_columns = tuple(i for i in range(width) if i not in used)
    with path.open(newline='', encoding=columns.encoding, errors=columns.errors) as stream:
        reader = csv.reader(stream, delimiter=columns.separator, strict=True)
        for row in nonblank(reader):
            line = reader.line_num
            if line <= columns.title_line:
                continue
            if len(row) < titled or any(extra.strip() for extra in row[width:]):
                raise RowError(path.name, line, f'has {len(row)} fields, but the column titles have {width}')
            row += [''] * (width - len(row))
            filtered = [cell(row, indexes) for indexes, _ in keep]
            values = {name: cell(row, indexes) for name, indexes in columns.where.items()}
            if None in filtered:
                raise RowError(path.name, line, 'has different values in two columns with the same title')
            if not all(found.casefold() in allowed for found, (_, allowed) in zip(filtered, keep)):
                left_out['filtered'] += 1
                continue
            if None in values.values():
                raise RowError(path.name, line, 'has different values in two columns with the same title')
            for i in other_columns:
                code = row[i].strip()
                if code in CURRENCIES and code != layout.currency:
                    title = repr(columns.titles[i]) if columns.titles[i] else f'{i + 1} (it has no title)'
                    raise RowError(path.name, line, f'has a currency other than {layout.currency} in column {title}: '
                                   'read the currency from that column instead of setting one for the whole file')
            yield line, values


def load(path, layout):
    """Read one file into a Table.

    Invoices: a row whose ID is blank or a label such as Total is a total line, left out and counted;
    a repeat of an earlier row (same ID, currency and amount) is counted once; a repeated ID with a
    different currency or amount is an error. Movements: a row whose ID (or, with none, invoice
    reference) is a label such as Total is a total line, left out and counted; an exact repeat is kept
    aside for the report (duplicate_row); a repeated ID that differs is an error; a row with no ID is
    named '(line N)', which no ID can be; a row with no invoice reference is kept with an empty one
    (no_invoice_reference). Zero amounts are left out and counted. An amount's currency symbol must
    fit its row's currency, and 1,234 is refused in a file that writes decimals with a comma.
    """
    table = Table()
    columns = find_columns(path, layout)
    table.sources = columns.sources(layout)
    invoices = layout.fields == INVOICES
    primary = layout.fields[0]
    first_line = {}  # decimal mark -> the first line whose amount was written with it
    for line, row in read_rows(path, layout, columns, table.left_out):
        def rejected(problem, value=None):
            return RowError(path.name, line, problem, value)
        if TOTAL_LABEL.fullmatch(row[primary] or row['invoice_id']):
            table.left_out['total'] += 1
            continue
        if invoices and not row[primary]:  # a total or subtotal line with no label
            table.left_out['no id'] += 1
            continue
        for name in layout.fields[:-2]:
            if row[name] and not REFERENCE.fullmatch(row[name]):
                raise rejected(f'{name} is not a valid ID: use {REFERENCE_RULE}')
        by_line = not row[primary]
        if by_line:
            row[primary] = f'(line {line})'
        currency = row['currency'].upper() if columns.where['currency'] else layout.currency
        if currency not in CURRENCIES:
            raise rejected('unsupported currency', repr(row['currency']))
        try:
            cents, amounts = row_amount(row)
        except ValueError as error:
            raise rejected(str(error)) from error
        for amount in amounts:
            if amount.symbol and currency not in SYMBOL_CURRENCIES[amount.symbol]:
                raise rejected(f'amount is written with {amount.symbol}, which is not a symbol for {currency}')
            first_line.setdefault(amount.mark, line)
        if cents == 0:
            table.left_out['zero'] += 1
            continue
        if invoices and cents < 0:
            raise rejected('invoice amount must be positive')
        key = row[primary]
        record = (*(row[name] for name in layout.fields[1:-2]), currency, cents)
        if key in table.items:
            if table.items[key] != record:
                raise rejected(f'conflicting or repeated {primary}', key)
            if invoices:
                table.left_out['repeat'] += 1
            else:
                table.repeated.append((key, record))
            continue
        table.items[key] = record
        table.named_by_line += by_line
    if ',' in first_line and '?' in first_line:
        raise RowError(path.name, first_line['?'], 'amount has a comma and three digits, which could be a thousands mark '
                       f'or three decimals, and line {first_line[","]} writes decimals with a comma. '
                       'Write every amount with two decimals, such as 1.234,00')
    return table


def status(expected, received, had_movements):
    if received < 0:
        return 'net_refund'
    if received == 0:
        return 'fully_refunded' if had_movements else 'unpaid'
    if received < expected:
        return 'partial'
    if received > expected:
        return 'overpaid'
    return 'paid'


def format_cents(cents):
    units, fraction = divmod(abs(cents), 100)
    prefix = '-' if cents < 0 else ''
    return f'{prefix}{units}.{fraction:02}'


def reconcile(invoices, movements, repeated=()):
    amounts = defaultdict(int)
    found = set()
    holds = set()
    exceptions = []
    for movement, (invoice, currency, cents) in movements.items():
        present = invoices.get(invoice)
        if not invoice:
            issue = 'no_invoice_reference'
        elif present is None:
            issue = 'unmatched_movement'
        elif present[0] != currency:
            issue = 'currency_mismatch'
            holds.add(invoice)
        else:
            amounts[invoice] += cents
            found.add(invoice)
            continue
        exceptions.append(('movement', invoice, movement, currency, '', format_cents(cents), issue))
    for movement, (invoice, currency, cents) in repeated:
        exceptions.append(('movement', invoice, movement, currency, '', format_cents(cents), 'duplicate_row'))
    for invoice, (currency, expected) in sorted(invoices.items()):
        received = amounts[invoice]
        state = 'currency_hold' if invoice in holds else status(expected, received, invoice in found)
        yield ('invoice', invoice, '', currency, format_cents(expected), format_cents(received), state)
    yield from sorted(exceptions)


def write_report(rows, report):
    """Write the report under a name that is not taken yet; never replaces a file (FileExistsError)."""
    temporary = None
    try:
        with NamedTemporaryFile(mode='w', newline='', encoding='utf-8', dir=report.parent,
                                prefix='.reconcile-', delete=False) as output:
            temporary = Path(output.name)
            writer = csv.writer(output)
            writer.writerow(FIELDS)
            writer.writerows(rows)
            output.flush()
            os.fsync(output.fileno())
        try:
            os.link(temporary, report)
        except FileExistsError:
            raise
        except OSError:
            # File systems without hard links (exFAT, many network shares): exclusive
            # creation still never replaces a file, it is just not all at once.
            with temporary.open('rb') as source:
                target = report.open('xb')
                try:
                    with target:
                        shutil.copyfileobj(source, target)
                        target.flush()
                        os.fsync(target.fileno())
                except BaseException:
                    report.unlink(missing_ok=True)  # closed by now, so this works on Windows too
                    raise
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main():
    app = argparse.ArgumentParser(description=__doc__)
    app.add_argument('invoices', type=Path)
    app.add_argument('movements', type=Path)
    app.add_argument('report', type=Path)
    args = app.parse_args()
    try:
        invoices = load(args.invoices, Layout(INVOICES))
        movements = load(args.movements, Layout(MOVEMENTS))
        write_report(reconcile(invoices.items, movements.items, movements.repeated), args.report)
    except (ValueError, OSError, csv.Error) as error:
        app.exit(2, f'{error}\n')


if __name__ == '__main__':
    main()
