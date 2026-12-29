import re
from html.parser import HTMLParser

from qgis.PyQt.QtCore import (Qt, QCoreApplication, QLocale, QDate, QT_TRANSLATE_NOOP)

from qgis.PyQt.QtGui import (QStandardItem, QStandardItemModel)


class CbParseError(Exception):
    pass


class ConvertError(Exception):
    def __init__(self, msg, row, col):
        self.row = row
        self.col = col
        super(ConvertError, self).__init__(msg)


class Field(object):
    STRING, INTEGER, INTEGER64, DOUBLE, DATE, BOOLEAN, SKIP = range(7)
    FIELD_DATA_TYPES = (QT_TRANSLATE_NOOP('Field', 'String'),
                        QT_TRANSLATE_NOOP('Field', 'Integer'),
                        QT_TRANSLATE_NOOP('Field', 'Integer (64 bit)'),
                        QT_TRANSLATE_NOOP('Field', 'Double'),
                        QT_TRANSLATE_NOOP('Field', 'Date'),
                        QT_TRANSLATE_NOOP('Field', 'Boolean'),
                        QT_TRANSLATE_NOOP('Field', 'Don\'t import'))
    NUMERIC_TYPES = (INTEGER, INTEGER64, DOUBLE)

    @staticmethod
    def type_name(data_type):
        return QCoreApplication.translate('Field', Field.FIELD_DATA_TYPES[data_type])

    def __init__(self, name, data_type=0):
        self.name = name
        self.data_type = data_type
        self.importField = True
        self.geom = None

    def h_align(self):
        return Qt.AlignmentFlag.AlignRight if self.data_type in Field.NUMERIC_TYPES else Qt.AlignmentFlag.AlignLeft


# Day first: 31/12/2024, 31-12-2024, 31.12.2024; plus ISO 2024-12-31
DATE_FORMATS = ('yyyy-MM-dd', 'd/M/yyyy', 'd-M-yyyy', 'd.M.yyyy')
TRUE_VALUES = {'true', 'yes', 'si', 'sí', 'verdadero'}
FALSE_VALUES = {'false', 'no', 'falso'}
# Codes such as zip codes (01001) lose their leading zeros if read as numbers
LEADING_ZERO = re.compile(r'^[+-]?0\d')


def parse_date(text):
    text = text.strip()
    for fmt in DATE_FORMATS:
        date = QDate.fromString(text, fmt)
        if date.isValid():
            return date
    return None


def parse_bool(text):
    value = text.strip().lower()
    if value in TRUE_VALUES:
        return True
    if value in FALSE_VALUES:
        return False
    return None


def split_delimited(text, separators):
    """Split delimited text into rows of fields.

    Any of the separators ends a field. A field enclosed in double quotes may
    contain separators, line breaks and doubled quotes ("").
    """
    if not separators:
        return [[line] for line in text.splitlines()]
    pattern = re.compile('|'.join(re.escape(s) for s in sorted(separators, key=len, reverse=True)))
    if '"' not in text:
        return [pattern.split(line) for line in text.splitlines()]

    rows, row, field = [], [], []
    in_quotes = False
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if in_quotes:
            if c == '"':
                if i + 1 < n and text[i + 1] == '"':
                    field.append('"')
                    i += 2
                    continue
                in_quotes = False
            else:
                field.append(c)
            i += 1
        elif c == '"' and not field:  # quotes only open at the start of a field
            in_quotes = True
            i += 1
        elif c in '\r\n':
            row.append(''.join(field))
            rows.append(row)
            row, field = [], []
            i += 2 if c == '\r' and i + 1 < n and text[i + 1] == '\n' else 1
        else:
            m = pattern.match(text, i)
            if m:
                row.append(''.join(field))
                field = []
                i = m.end()
            else:
                field.append(c)
                i += 1
    if in_quotes:
        # unbalanced quote: it was not CSV quoting, split the text as is
        return [pattern.split(line) for line in text.splitlines()]
    if field or row:
        row.append(''.join(field))
        rows.append(row)
    return rows


class _HtmlTableParser(HTMLParser):
    """Collects the rows of the first table (nested tables are flattened into their cell)."""

    def __init__(self):
        super(_HtmlTableParser, self).__init__(convert_charrefs=True)
        self.rows = []
        self._depth = 0
        self._done = False
        self._row = None
        self._cell = None
        self._colspan = 1

    def _close_cell(self):
        if self._cell is not None and self._row is not None:
            text = ' '.join(''.join(self._cell).split())  # also collapses &nbsp;
            self._row.append(text)
            self._row.extend([''] * (self._colspan - 1))
        self._cell = None

    def _close_row(self):
        self._close_cell()
        if self._row:
            self.rows.append(self._row)
        self._row = None

    def handle_starttag(self, tag, attrs):
        if self._done:
            return
        if tag == 'table':
            self._depth += 1
            if self._cell is not None:
                self._cell.append(' ')
        elif self._depth != 1:
            if tag in ('br', 'td', 'th', 'tr') and self._cell is not None:
                self._cell.append(' ')
        elif tag == 'tr':
            self._close_row()
            self._row = []
        elif tag in ('td', 'th'):
            self._close_cell()
            if self._row is None:
                self._row = []
            self._cell = []
            try:
                self._colspan = max(1, int(dict(attrs).get('colspan') or 1))
            except ValueError:
                self._colspan = 1
        elif tag == 'br' and self._cell is not None:
            self._cell.append(' ')

    def handle_endtag(self, tag):
        if self._done:
            return
        if tag == 'table':
            self._depth -= 1
            if self._cell is not None:
                self._cell.append(' ')
            if self._depth == 0:
                self._close_row()
                self._done = bool(self.rows)
        elif self._depth == 1:
            if tag in ('td', 'th'):
                self._close_cell()
            elif tag == 'tr':
                self._close_row()

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def rows_from_html(html):
    """Rows of the first table in html, or None if there is no table."""
    if not html or '<table' not in html.lower():
        return None
    parser = _HtmlTableParser()
    parser.feed(html)
    parser.close()
    return parser.rows or None


class CbDataModel(QStandardItemModel):

    def __init__(self, text='', rows=None, **options):
        """
            text: delimited text
            rows: already split rows (e.g. from an html table); if given, text and separators are ignored
            options: separators=['\t'], decimal_point='.', header_at_first=True
        """
        super(CbDataModel, self).__init__(None)
        self._text = text.strip('\r\n')
        self._source_rows = rows
        self._fields = []
        self._separators = ['\t']
        self._decimal_point = '.'
        self._header_at_first = True
        self.parseText(**options)

    def read_options(self, **options):
        if 'separators' in options:
            self._separators = options['separators']
        self._decimal_point = options.get('decimal_point') or self._decimal_point
        if 'header_at_first' in options:
            self._header_at_first = options['header_at_first']

    def get_fields(self):
        return self._fields

    def get_field(self, index):
        return self._fields[index]

    def _split(self):
        if self._source_rows is not None:
            rows = [list(r) for r in self._source_rows]
        else:
            rows = split_delimited(self._text, self._separators)
        return [r for r in rows if any(v.strip() for v in r)]  # skip blank lines

    def parseText(self, **options):
        self.clear()
        self.read_options(**options)
        data = self._split()
        if len(data) == 0:
            raise CbParseError(self.tr(u'Clipboard text is empty'))
        if len(data) == 1 and self._header_at_first:
            raise CbParseError(self.tr(u'Data has single line.\nUnmark \'First line has field names\' an try again'))
        if self._header_at_first:
            header = [name.strip() for name in data.pop(0)]
        else:
            header = ["Col " + str(n) for n in range(max(len(row) for row in data))]
        self._fields = [Field(name) for name in self.check_field_names(header)]
        numFields = len(self._fields)
        # ensure that the number of data in each row and in the header are the same
        for row in data:
            numDat = len(row)
            if numDat < numFields:
                row.extend([''] * (numFields - len(row)))
            elif numDat > numFields:
                del row[numFields:]
        self.test_field_types(data)

        for c, field in enumerate(self._fields):
            self.setHorizontalHeaderItem(c, QStandardItem(field.name))
            item = QStandardItem()
            item.setEditable(True)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.setItem(0, c, item)
        self.setVerticalHeaderItem(0, QStandardItem(self.tr(u'Type:')))

        for numRow, rowData in enumerate(data):
            self.setVerticalHeaderItem(numRow + 1, QStandardItem(str(numRow + 1)))
            for numField, field in enumerate(self._fields):
                fieldValue = rowData[numField]
                item = QStandardItem(fieldValue)
                item.setEditable(False)
                item.setTextAlignment(field.h_align() | Qt.AlignmentFlag.AlignVCenter)
                self.setItem(numRow + 1, numField, item)

    def check_field_names(self, header):
        def get_unique_name(name_list, prefix_name):
            if len(prefix_name) == 0:
                return get_unique_name(name_list, "Col")
            n = 1
            name = prefix_name
            while name in name_list:
                name = "{0}_{1}".format(prefix_name, n)
                n = n + 1
            return name

        if header is None or len(header) == 0: return []
        field_names = []
        for f in header:
            field_names.append(get_unique_name(field_names, f))
        return field_names

    def getFieldCount(self):
        return len(self._fields)

    def _locale(self):
        loc = QLocale(QLocale.Language.Spanish if self._decimal_point == ',' else QLocale.Language.C)
        # don't read 1.234 as 1234 (decimal comma) or 1,234 as 1234 (decimal point)
        loc.setNumberOptions(QLocale.NumberOption.RejectGroupSeparator)
        return loc

    def detect_type(self, values, loc):
        values = [v.strip() for v in values if v.strip()]
        if not values:
            return Field.STRING
        if all(parse_bool(v) is not None for v in values):
            return Field.BOOLEAN
        if not any(LEADING_ZERO.match(v) for v in values):
            if all(loc.toInt(v)[1] for v in values):
                return Field.INTEGER
            if all(loc.toLongLong(v)[1] for v in values):
                return Field.INTEGER64
            if all(loc.toDouble(v)[1] for v in values):
                return Field.DOUBLE
        if all(parse_date(v) is not None for v in values):
            return Field.DATE
        return Field.STRING

    def test_field_types(self, data):
        loc = self._locale()
        for col, field in enumerate(self._fields):
            field.data_type = self.detect_type([row[col] for row in data], loc)

    def get_converters(self):
        loc = self._locale()

        def number(to_number):
            return lambda s: to_number(s) if s.strip() else (None, True)

        def parsed(parse):
            def convert(s):
                if not s.strip():
                    return None, True
                value = parse(s)
                return value, value is not None
            return convert

        return {
            Field.STRING: lambda s: (s, True),
            Field.INTEGER: number(loc.toInt),
            Field.INTEGER64: number(loc.toLongLong),
            Field.DOUBLE: number(loc.toDouble),
            Field.DATE: parsed(parse_date),
            Field.BOOLEAN: parsed(parse_bool),
        }

    def convert_data(self, x_field, y_field):
        converters = self.get_converters()
        attribute_data = []
        selected_fields = {field: index for index, field in enumerate(self._fields) if field.data_type != Field.SKIP}
        for r in range(1, self.rowCount()):
            row = []
            for field in selected_fields:
                item = self.item(r, selected_fields[field])
                textValue = item.text()
                value, converted = converters[field.data_type](textValue)
                if not converted:
                    type_name = Field.type_name(field.data_type)
                    raise ConvertError(self.tr(u'Can\'t convert to {0}: {1}').format(type_name, textValue),
                                       r, selected_fields[field])
                row.append(value)

            if x_field is not None and y_field is not None:
                textValue = self.item(r, x_field).text()
                x_coord, converted = converters[Field.DOUBLE](textValue)
                if not converted or x_coord is None:
                    raise ConvertError(" ".join((self.tr(u'Can\'t convert to double coordinate'), 'x', textValue)), r,
                                                     x_field)
                textValue = self.item(r, y_field).text()
                y_coord, converted = converters[Field.DOUBLE](textValue)
                if not converted or y_coord is None:
                    raise ConvertError(" ".join((self.tr(u'Can\'t convert to double coordinate'), 'y', textValue)), r,
                                                     y_field)
                row.append((x_coord, y_coord))
            attribute_data.append(row)
        return attribute_data
