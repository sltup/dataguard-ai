"""Local comparison with two pinned messages from STO BR NDO-1.0-2026."""
from hashlib import sha256
from pathlib import Path
import re
import subprocess
from xml.etree.ElementTree import ParseError

from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException

from .cbr_attachments import NDO_ARCHIVE
from .public_ocr import atomic

LIMIT = 512 * 1024
ROOT = Path("var/knowledge/annex")
NAMESPACE = "{urn:cbr-ru:RecDepCash}"
XS = "{http://www.w3.org/2001/XMLSchema}"
MEMBERS = {
    "NoticeRecDepCash": "b1171c6e4ab9a3e9b959ab7293a2367031bf0c33d88e02dc932f6af57b6fbdd9",
    "RequestRecDepCash": "6eac2e6b8d855f4bfc58760d1600f43725da79c87b85e97ee916384a9eae4843",
}
ERROR_TYPES = {
    "SCHEMAV_CVC_COMPLEX_TYPE_4": ("required", "Проверьте обязательные атрибуты."),
    "SCHEMAV_CVC_COMPLEX_TYPE_3_2_1": ("attribute", "Проверьте название и регистр атрибутов."),
    "SCHEMAV_ELEMENT_CONTENT": ("structure", "Проверьте состав и порядок вложенных элементов."),
    "SCHEMAV_CVC_ENUMERATION_VALID": ("choice", "Значение отсутствует в перечне схемы."),
    "SCHEMAV_CVC_DATATYPE_VALID_1_2_1": ("type", "Проверьте тип значения, дату или число."),
    "SCHEMAV_CVC_LENGTH_VALID": ("length", "Длина реквизита отличается от заданной."),
    "SCHEMAV_CVC_MAXLENGTH_VALID": ("length", "Превышена длина реквизита."),
    "SCHEMAV_CVC_TOTALDIGITS_VALID": ("digits", "Слишком много цифр в числе."),
}


def _verify(kind, raw):
    if kind not in MEMBERS or len(raw) > 16384 or sha256(raw).hexdigest() != MEMBERS[kind]:
        raise ValueError("Unrecognised CBR schema")
    return raw


def _parts(raw):
    root = fromstring(raw, forbid_dtd=True)
    sections = []
    for item in root:
        if item.tag not in {XS + name for name in ("complexType", "simpleType", "element")}:
            continue
        lines = []
        for element in item.iter():
            if element.tag == XS + "documentation":
                lines.append(" ".join(" ".join(element.itertext()).split()))
            elif element.tag != XS + "annotation":
                lines.append(" ".join([element.tag.removeprefix(XS)] +
                                      [f"{k}={v}" for k, v in element.attrib.items()]))
        sections.append("\n".join(lines))
    return sections


def descriptions(raw, folder=ROOT):
    """Expand only the exact, known publication, with fixed member names and no disk extraction."""
    if len(raw) != 3124 or sha256(raw).hexdigest() != NDO_ARCHIVE:
        raise ValueError("Unrecognised CBR publication")
    files = {}
    for kind in MEMBERS:
        result = subprocess.run(["bsdtar", "-xOf", "-", kind + ".xsd"], input=raw,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=10, check=True, env={"PATH": "/usr/bin:/bin"})
        files[kind] = _verify(kind, result.stdout)
    target = folder / "xsd"
    if target.is_symlink() or folder.is_symlink():
        raise ValueError("Invalid local schema folder")
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    for kind, body in files.items():
        atomic(target / (kind + ".xsd"), body)
        yield "СТО БР НДО-1.0-2026 · " + kind + ".xsd", MEMBERS[kind], _parts(body)


def read_schema(kind, folder=ROOT):
    if kind not in MEMBERS:
        raise ValueError("Unsupported message")
    path = folder / "xsd" / (kind + ".xsd")
    if folder.is_symlink() or path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        raise ValueError("Unavailable schema")
    with path.open("rb") as stream:
        return _verify(kind, stream.read(16385))


def _parse(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= LIMIT or b"\0" in raw:
        raise ValueError
    body = raw.removeprefix(b"\xef\xbb\xbf")
    if body.startswith(b"<?xml ") or body.startswith((b"<?xml\n", b"<?xml\t", b"<?xml\r")):
        header, end, body = body.partition(b"?>")
        if not end or len(header) > 180:
            raise ValueError
        if b"encoding" in header and not re.search(
            rb"""encoding\s*=\s*['"](?:utf-8|windows-1251)['"]""", header, re.I
        ):
            raise ValueError
    if b"<?" in body:
        raise ValueError
    root = fromstring(raw, forbid_dtd=True)
    stack = [(root, 1)]
    count = 0
    while stack:
        item, depth = stack.pop()
        count += 1
        if (depth > 24 or count > 20000 or len(item.attrib) > 32
                or item.tag.startswith("{") and not item.tag.startswith(NAMESPACE)
                or any(name.startswith("{") for name in item.attrib)):
            raise ValueError
        stack.extend((child, depth + 1) for child in item)
    return root


def validate(raw, folder=ROOT):
    """No XML, names, arbitrary diagnostics, links, or model calls leave this function."""
    out = dict(status="invalid_xml", review_only=True, findings=[], xsd_match=None)
    try:
        root = _parse(raw)
    except (ValueError, ParseError, DefusedXmlException, UnicodeError, LookupError):
        return out
    kind = root.tag.removeprefix(NAMESPACE)
    if kind not in MEMBERS or root.tag != NAMESPACE + kind:
        return dict(out, status="unsupported")
    try:
        from lxml import etree
        body = read_schema(kind, folder)
    except (ImportError, ValueError, OSError):
        return dict(out, status="unavailable")
    try:
        parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False,
                                 huge_tree=False, recover=False, collect_ids=False)
        schema = etree.XMLSchema(etree.fromstring(body, parser))
        doc = etree.fromstring(raw, parser)
        match = schema.validate(doc)
    except (etree.LxmlError, ValueError, LookupError):
        return out
    out.update(schema=kind, sha256=MEMBERS[kind], xsd_match=match)
    if not match:
        reasons = {}
        for error in schema.error_log:
            code, reason = ERROR_TYPES.get(error.type_name, ("schema", "Структура или значение расходится с XSD."))
            reasons[code] = reason
        return dict(out, status="format_error",
                    findings=[dict(code=k, message=v) for k, v in reasons.items()])
    if kind == "NoticeRecDepCash" and "CtrlCode" in root.attrib and not re.fullmatch(
            "[0-9]{4}", root.attrib["CtrlCode"]):
        return dict(out, status="format_review", findings=[dict(
            code="control_width", page=7,
            message="Схема приняла число. Сверьте запись CtrlCode из четырёх цифр со страницей 7 стандарта.",
        )])
    return dict(out, status="format_match")
