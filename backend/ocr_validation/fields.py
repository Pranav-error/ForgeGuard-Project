"""Per-document-type field extraction and format validation -- FR-D3."""
import re
from datetime import date

DATE_RE = re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4}|\d{2})\b")
ID_RE = re.compile(r"\b(?=[A-Z]*\d)[A-Z][A-Z0-9]{5,11}\b")  # needs a digit: "CERTIFICATE" is not an id

FINANCIAL_TYPES = {"invoice", "receipt", "bank_statement"}

RULES = {
    "identity": {"date": DATE_RE, "id_number": ID_RE},
    "certificate": {"date": DATE_RE, "id_number": ID_RE},
    "legal": {"date": DATE_RE},
    "invoice": {"date": DATE_RE, "total": None, "net": None, "tax": None},  # amounts via extract_amounts
    "receipt": {"date": DATE_RE, "total": None, "net": None, "tax": None},
    "bank_statement": {"date": DATE_RE, "total": None, "net": None, "tax": None},
}


def find_date(text: str) -> str | None:
    """The first date that exists, read as day-month or month-day."""
    for m in DATE_RE.finditer(text):
        a, b, year = map(int, m.groups())
        for day, month in ((a, b), (b, a)):
            try:
                date(year if year > 99 else 2000 + year, month, day)
                return m.group(0)
            except ValueError:
                pass
    return None


def extract_amounts(text: str) -> dict:
    out = {}
    for label in ("total", "net", "tax"):
        # "Total", "Total Amount Payable", "Total (INR)", "GST @ 18%", "Tax (18%)"
        word = "(?:tax|gst)" if label == "tax" else label
        m = re.search(rf"\b{word}(?:[ \t]+(?:amount|due|payable))*(?:[ \t]*@[ \t]*[\d.]+[ \t]*%|[ \t]*\([^)\n]{{0,20}}\))?"
                      # every \s* follows something required: two in a row take cubic time on a run of spaces
                      rf"(?:\s*[:\-])?(?:\s*(?:\$|₹|rs\.?|inr))?\s*([\d,]{{1,20}}\.\d{{2}})", text, re.IGNORECASE)
        if m:
            out[label] = m.group(1).replace(",", "")
    return out


def extract_fields(text: str, doc_type: str) -> dict:
    rules = RULES.get(doc_type)
    if rules is None:
        return {}

    fields = {}
    if doc_type in FINANCIAL_TYPES:
        fields.update(extract_amounts(text))
        if "date" in rules and (found := find_date(text)):
            fields["date"] = found
    else:
        for name, pattern in rules.items():
            if name == "date":
                found = find_date(text)
            else:
                found = (m := pattern.search(text)) and m.group(0)
            if found:
                fields[name] = found
    return fields


def validate_fields(fields: dict, doc_type: str) -> dict:
    rules = RULES.get(doc_type)
    if rules is None:
        return {}
    return {name: (name in fields and bool(fields[name])) for name in rules}
