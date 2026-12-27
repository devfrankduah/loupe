"""The encoding a browser reads a page or a stylesheet in.

Python knows encodings no browser does, and turns bytes into characters where a browser wouldn't. Read as UTF-7, a
tooltip can hold the quote that ends it and become a paragraph for loupe alone, with an order no person sees. So this
knows the browsers' own names and nothing else, takes a page's word for its encoding only where every browser would
find it, and raises UnclearEncodingError for a page they might read another way than loupe.

It follows https://encoding.spec.whatwg.org and the HTML standard's "determining the character encoding". What Chromium
makes of every code was compared with Python's in December 2026.
"""

from __future__ import annotations

import codecs
import html
import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from typing import Final

UTF_8: Final[str] = "utf-8"
# What a browser outside Asia and Eastern Europe takes a page for that doesn't say, UTF-8 pages among them.
WESTERN: Final[str] = "windows-1252"
XHTML_TYPE: Final[str] = "application/xhtml+xml"
_UTF_16: Final[tuple[str, str]] = ("utf-16le", "utf-16be")


class UnclearEncodingError(Exception):
    """A browser could read the bytes another way than loupe. The message completes "Fetching the page failed: "."""


# Every encoding browsers read, with every name they know it by.
_NAMES: Final[Mapping[str, str]] = {
    "utf-8": "unicode-1-1-utf-8 unicode11utf8 unicode20utf8 utf-8 utf8 x-unicode20utf8",
    "ibm866": "866 cp866 csibm866 ibm866",
    "iso-8859-2": "csisolatin2 iso-8859-2 iso-ir-101 iso8859-2 iso88592 iso_8859-2 iso_8859-2:1987 l2 latin2",
    "iso-8859-3": "csisolatin3 iso-8859-3 iso-ir-109 iso8859-3 iso88593 iso_8859-3 iso_8859-3:1988 l3 latin3",
    "iso-8859-4": "csisolatin4 iso-8859-4 iso-ir-110 iso8859-4 iso88594 iso_8859-4 iso_8859-4:1988 l4 latin4",
    "iso-8859-5": "csisolatincyrillic cyrillic iso-8859-5 iso-ir-144 iso8859-5 iso88595 iso_8859-5 iso_8859-5:1988",
    "iso-8859-6": "arabic asmo-708 csiso88596e csiso88596i csisolatinarabic ecma-114 iso-8859-6 iso-8859-6-e "
    "iso-8859-6-i iso-ir-127 iso8859-6 iso88596 iso_8859-6 iso_8859-6:1987",
    "iso-8859-7": "csisolatingreek ecma-118 elot_928 greek greek8 iso-8859-7 iso-ir-126 iso8859-7 iso88597 iso_8859-7 "
    "iso_8859-7:1987 sun_eu_greek",
    "iso-8859-8": "csiso88598e csisolatinhebrew hebrew iso-8859-8 iso-8859-8-e iso-ir-138 iso8859-8 iso88598 "
    "iso_8859-8 iso_8859-8:1988 visual",
    "iso-8859-8-i": "csiso88598i iso-8859-8-i logical",
    "iso-8859-10": "csisolatin6 iso-8859-10 iso-ir-157 iso8859-10 iso885910 l6 latin6",
    "iso-8859-13": "iso-8859-13 iso8859-13 iso885913",
    "iso-8859-14": "iso-8859-14 iso8859-14 iso885914",
    "iso-8859-15": "csisolatin9 iso-8859-15 iso8859-15 iso885915 iso_8859-15 l9",
    "iso-8859-16": "iso-8859-16",
    "koi8-r": "cskoi8r koi koi8 koi8-r koi8_r",
    "koi8-u": "koi8-ru koi8-u",
    "macintosh": "csmacintosh mac macintosh x-mac-roman",
    "windows-874": "dos-874 iso-8859-11 iso8859-11 iso885911 tis-620 windows-874",
    "windows-1250": "cp1250 windows-1250 x-cp1250",
    "windows-1251": "cp1251 windows-1251 x-cp1251",
    "windows-1252": "ansi_x3.4-1968 ascii cp1252 cp819 csisolatin1 ibm819 iso-8859-1 iso-ir-100 iso8859-1 iso88591 "
    "iso_8859-1 iso_8859-1:1987 l1 latin1 us-ascii windows-1252 x-cp1252",
    "windows-1253": "cp1253 windows-1253 x-cp1253",
    "windows-1254": "cp1254 csisolatin5 iso-8859-9 iso-ir-148 iso8859-9 iso88599 iso_8859-9 iso_8859-9:1989 l5 latin5 "
    "windows-1254 x-cp1254",
    "windows-1255": "cp1255 windows-1255 x-cp1255",
    "windows-1256": "cp1256 windows-1256 x-cp1256",
    "windows-1257": "cp1257 windows-1257 x-cp1257",
    "windows-1258": "cp1258 windows-1258 x-cp1258",
    "x-mac-cyrillic": "x-mac-cyrillic x-mac-ukrainian",
    "gbk": "chinese csgb2312 csiso58gb231280 gb2312 gb_2312 gb_2312-80 gbk iso-ir-58 x-gbk",
    "gb18030": "gb18030",
    "big5": "big5 big5-hkscs cn-big5 csbig5 x-x-big5",
    "euc-jp": "cseucpkdfmtjapanese euc-jp x-euc-jp",
    "iso-2022-jp": "csiso2022jp iso-2022-jp",
    "shift_jis": "csshiftjis ms932 ms_kanji shift-jis shift_jis sjis windows-31j x-sjis",
    "euc-kr": "cseuckr csksc56011987 euc-kr iso-ir-149 korean ks_c_5601-1987 ks_c_5601-1989 ksc5601 ksc_5601 "
    "windows-949",
    "replacement": "csiso2022kr hz-gb-2312 iso-2022-cn iso-2022-cn-ext iso-2022-kr replacement",
    "utf-16be": "unicodefffe utf-16be",
    "utf-16le": "csunicode iso-10646-ucs-2 ucs-2 unicode unicodefeff utf-16 utf-16le",
    "x-user-defined": "x-user-defined",
}
_BY_NAME: Final[Mapping[str, str]] = {label: name for name, labels in _NAMES.items() for label in labels.split()}

# Python's name for each encoding of one byte a character.
_ONE_BYTE: Final[Mapping[str, str]] = {
    "ibm866": "cp866",
    **{f"iso-8859-{part}": f"iso8859-{part}" for part in (2, 3, 4, 5, 6, 7, 8, 10, 13, 14, 15, 16)},
    "iso-8859-8-i": "iso8859-8",
    "koi8-r": "koi8-r",
    "koi8-u": "koi8-u",
    "macintosh": "mac-roman",
    "windows-874": "cp874",
    **{f"windows-{page}": f"cp{page}" for page in range(1250, 1259)},
    "x-mac-cyrillic": "mac-cyrillic",
}
# The bytes of those Python reads as another character than a browser does, or as none.
_READ_OTHERWISE: Final[Mapping[str, Mapping[int, str]]] = {
    "koi8-u": {0xAE: "\N{CYRILLIC SMALL LETTER SHORT U}", 0xBE: "\N{CYRILLIC CAPITAL LETTER SHORT U}"},
    "windows-1255": {0xCA: "\N{HEBREW POINT HOLAM HASER FOR VAV}"},
}


@dataclass(frozen=True)
class _ManyBytes:
    """An East Asian encoding: Python's name for it, the characters Python takes some of its codes for and a browser
    another, and those Python makes of codes a browser doesn't know, or that both characters could be meant by."""

    codec: str
    instead: Mapping[int, int]
    unclear: str = ""


_CHINESE: Final[_ManyBytes] = _ManyBytes(
    "gb18030",
    {
        0xE5E5: 0x3000,
        **dict(zip(range(0xE78D, 0xE797), (0xFE10, 0xFE12, 0xFE11, *range(0xFE13, 0xFE1A)), strict=True)),
        **dict(
            zip((0xE81E, 0xE826, 0xE82B, 0xE82C, 0xE832, 0xE843, 0xE854, 0xE864), range(0x9FB4, 0x9FBC), strict=True)
        ),
        0xE7C7: 0x1E3F,
        0x1E3F: 0xE7C7,
    },
)
_MANY_BYTES: Final[Mapping[str, _ManyBytes]] = {
    "gbk": _CHINESE,
    "gb18030": _CHINESE,
    "big5": _ManyBytes(
        "big5hkscs",
        {
            **{0x2022: 0x2027, 0xFF64: 0xFE51, 0x203E: 0x00AF, 0x223C: 0xFF5E, 0x2641: 0x2295, 0x2609: 0x2299},
            **{0x00A5: 0xFFE5, 0x00A2: 0xFFE0, 0x00A3: 0xFFE1},
        },
        "\N{FULLWIDTH SOLIDUS}\N{FULLWIDTH REVERSE SOLIDUS}\N{COMBINING MACRON}\N{COMBINING CARON}",
    ),
    "euc-jp": _ManyBytes(
        "euc_jp", {0x301C: 0xFF5E, 0x2016: 0x2225, 0x2212: 0xFF0D, 0x00A2: 0xFFE0, 0x00A3: 0xFFE1, 0x00AC: 0xFFE2}
    ),
    "shift_jis": _ManyBytes("cp932", {}, "\uf8f0\uf8f1\uf8f2\uf8f3"),
    "euc-kr": _ManyBytes("cp949", {}),
}
# Python takes this code for a plain ~, where a browser takes it for the wide one.
_JAPANESE_TILDE: Final[bytes] = b"\x8f\xa2\xb7"
# What switches ISO-2022-JP out of ASCII. Without one, a page in it is ASCII.
_SWITCHES: Final[re.Pattern[bytes]] = re.compile(rb"[\x0e\x0f\x1b\x80-\xff]")


@cache
def _table(encoding: str) -> str:
    """The character each byte stands for in an encoding of one byte a character. A browser gives a byte below 0xA0
    that has none the control character of the same number, and any other a replacement character."""
    characters: list[str] = []
    for value in range(256):
        try:
            character = bytes([value]).decode(_ONE_BYTE[encoding])
        except UnicodeDecodeError:
            character = chr(value) if value < 0xA0 else "\N{REPLACEMENT CHARACTER}"
        characters.append(_READ_OTHERWISE.get(encoding, {}).get(value, character))
    return "".join(characters)


def _known(label: str) -> str | None:
    """The encoding a browser knows label as, or None for a name it doesn't know and passes over."""
    return _BY_NAME.get(label.strip("\t\n\f\r ").lower())


def _mark(body: bytes) -> str | None:
    """The encoding of the byte order mark body starts with, which a browser goes by before anything else."""
    for mark, encoding in (
        (codecs.BOM_UTF8, UTF_8),
        (codecs.BOM_UTF16_LE, _UTF_16[0]),
        (codecs.BOM_UTF16_BE, _UTF_16[1]),
    ):
        if body.startswith(mark):
            return encoding
    return None


def _decode(body: bytes, encoding: str, *, strict: bool = True) -> str:
    """body in encoding, read as browsers read it. Without strict, bytes East Asian encodings have no character for
    are replaced, though a browser may replace others."""
    if encoding == UTF_8 or encoding in _UTF_16:
        text = body.decode(encoding, errors="replace")
        return text.removeprefix("\ufeff")
    if encoding in _ONE_BYTE:
        return codecs.charmap_decode(body, "strict", _table(encoding))[0]
    if encoding == "iso-2022-jp" and _SWITCHES.search(body) is None:
        return body.decode("ascii")
    many = _MANY_BYTES.get(encoding)
    if many is None:
        raise UnclearEncodingError(f"it's in the encoding {encoding}, which loupe doesn't read")
    try:
        text = body.decode(many.codec, errors="strict" if strict else "replace")
    except UnicodeDecodeError:
        unclear = True
    else:
        unclear = strict and (any(character in text for character in many.unclear) or _JAPANESE_TILDE in body)
    if unclear:
        raise UnclearEncodingError(
            f"it's in {encoding}, and browsers would read some of its bytes another way than loupe"
        )
    return text.translate(many.instead) if many.instead else text


# In place of an encoding, for a page that names none a browser knows.
_UNSAID: Final[str] = ""

_PARAMETER: Final[str] = r"""[\w!\#$%&'*+.^`|~-]+=(?:"[^"\\]*"|[^\s;,"']*)"""
_HEADER: Final[re.Pattern[str]] = re.compile(rf"""\s*[^\s;,"]*\s*(?:;\s*(?:{_PARAMETER}\s*)?)*""")
_PARAMETERS: Final[re.Pattern[str]] = re.compile(rf";\s*({_PARAMETER})")
_ANY_CHARSET: Final[re.Pattern[str]] = re.compile(
    r"""(?:charset|encoding)\s*=\s*["']?\s*([^\s"'/>;,]*)""", re.IGNORECASE
)


def _header_names(content_type: str) -> set[str]:
    """What a Content-Type may name: one encoding or _UNSAID, or more when browsers could read the header otherwise."""
    if _HEADER.fullmatch(content_type) is not None:
        parameters = [parameter.partition("=") for parameter in _PARAMETERS.findall(content_type)]
        labels = [value.strip('"') for name, _, value in parameters if name.lower() == "charset"]
        return {_known(label) or _UNSAID for label in labels} or {_UNSAID}
    return {_UNSAID, *(_known(label) or _UNSAID for label in _ANY_CHARSET.findall(content_type))}


_SPACE: Final[bytes] = rb"[\t\n\f\r ]"
_VALUE: Final[bytes] = rb"""(?:"[^"]*"|'[^']*'|[^\t\n\f\r "'<>=`]+)"""
_ATTRIBUTES: Final[bytes] = rb"(?:%s+[a-z][\w:.-]*(?:%s*=%s*%s)?)*%s*/?>" % (_SPACE, _SPACE, _SPACE, _VALUE, _SPACE)
# What can come before the tag that names a page's encoding and leave every browser to find it: whole comments, a
# doctype, an XML declaration that says UTF-8 or nothing, and the tags of a <head>, with the text of those that hold
# text. A <noscript> can't, nor markup in a title or a script, which some browsers take for tags and others don't.
_PASSED_OVER: Final[re.Pattern[bytes]] = re.compile(
    rb"""%s+|<!--(?!-?>)[^-]*(?:-(?!-!?>)[^-]*)*-->|<![a-z][^<>]*>
    |<\?xml(?![^<>]*encoding(?!\s*=\s*["']utf-8["']))[^<>]*\?>
    |<(?:html|head|link|base)%s
    |<(title|script|style)%s[^<]*(?:<(?!/\1|!--|meta)[^<]*)*</\1%s*>"""
    % (_SPACE, _ATTRIBUTES, _ATTRIBUTES, _SPACE),
    re.IGNORECASE | re.VERBOSE,
)
_META: Final[re.Pattern[bytes]] = re.compile(rb"<meta" + _ATTRIBUTES, re.IGNORECASE)
_META_ATTRIBUTE: Final[re.Pattern[bytes]] = re.compile(
    rb"%s([a-z][\w:.-]*)(?:%s*=%s*(%s))?" % (_SPACE, _SPACE, _SPACE, _VALUE), re.IGNORECASE
)
_IN_CONTENT: Final[re.Pattern[str]] = re.compile(r"[^;]*;\s*charset\s*=\s*([\w:.+-]+)\s*(?:;\s*)?", re.IGNORECASE)


def _known_in_markup(label: str) -> str:
    """What a page's own HTML names by label. It was read as ASCII to get that far, so it can't be UTF-16."""
    named = _known(label)
    return UTF_8 if named in _UTF_16 else named or _UNSAID


def _meta_names(tag: bytes) -> str | None:
    """The encoding a <meta> tag names, _UNSAID for none a browser knows, or None when browsers may differ on it."""
    attributes: dict[str, str] = {}
    for found in _META_ATTRIBUTE.finditer(tag):
        name = found[1].decode("ascii").lower()
        if name in attributes:
            return None
        value = (found[2] or b"").decode("latin-1")
        attributes[name] = value[1:-1] if value[:1] in ('"', "'") else value
    is_type = attributes.get("http-equiv", "").lower() == "content-type"
    content = attributes.get("content", "") if is_type else ""
    if "&" in content or "&" in attributes.get("charset", "") or ("charset" in attributes and content):
        return None
    if "charset" in attributes:
        return _known_in_markup(attributes["charset"])
    if "charset" not in content.lower():
        return _UNSAID
    match = _IN_CONTENT.fullmatch(content)
    return None if match is None else _known_in_markup(match[1])


def _page_names(body: bytes) -> set[str]:
    """What a page's HTML may name: the one encoding every browser would find, or else all it could be taken for."""
    at = 0
    while (passed := _PASSED_OVER.match(body, at) or _META.match(body, at)) is not None:
        named = _meta_names(passed[0]) if passed[0][:5].lower() == b"<meta" else _UNSAID
        if named:
            return {named}
        if named is None:
            break
        at = passed.end()
    markup = body.decode("latin-1")
    labels = _ANY_CHARSET.findall(markup) + _ANY_CHARSET.findall(html.unescape(markup))
    return {_UNSAID, *map(_known_in_markup, labels)}


_XML_ENCODING: Final[re.Pattern[bytes]] = re.compile(
    rb"""<\?xml\s[^<>]*?\sencoding\s*=\s*["']([^"'<>]*)["'][^<>]*\?>"""
)


def _xml_names(body: bytes) -> set[str]:
    """What a page read as XML names, UTF-8 when it names nothing."""
    declared = _XML_ENCODING.match(body)
    return {UTF_8 if declared is None else _known_in_markup(declared[1].decode("latin-1")) or UTF_8}


@dataclass(frozen=True)
class DecodedPage:
    text: str
    # As browsers name it. They read a stylesheet that doesn't name its own in the page's.
    encoding: str


def _names(body: bytes, content_type: str) -> set[str]:
    """What a page may name, its header going before its HTML."""
    names = _header_names(content_type)
    if _UNSAID not in names:
        return names
    is_xml = content_type.partition(";")[0].strip().lower() == XHTML_TYPE
    return (names - {_UNSAID}) | (_xml_names(body) if is_xml else _page_names(body))


def decode_page(body: bytes, content_type: str) -> DecodedPage:
    """A page as every browser would read it, content_type being its header's value. Raises UnclearEncodingError when they could read it differently, or loupe can't read it as they do."""
    marked = _mark(body)
    if marked is not None:
        return DecodedPage(_decode(body, marked), marked)
    names = _names(body, content_type)
    if len(names) > 1 or b"\0" in body[:2]:
        raise UnclearEncodingError(
            "it isn't clear what encoding it's in, and browsers could read it another way than loupe"
        )
    [name] = names
    if name == _UNSAID:
        if not _is_utf_8(body):
            raise UnclearEncodingError("it doesn't say what encoding it's in, and browsers would guess")
        name = WESTERN
    return DecodedPage(_decode(body, name), name)


def decode_loaded_page(body: bytes, content_type: str, encoding: str) -> str:
    """A page a browser loaded and showed in encoding, from the body it gives back: the text it read, in UTF-8, when
    the page names an encoding and is all valid in it, or else the page's own bytes."""
    encoding = encoding.lower()
    has_text = encoding == UTF_8 or encoding in _UTF_16 or encoding in _names(body, content_type)
    return body.decode(UTF_8) if has_text and _is_utf_8(body) else _decode(body, encoding)


def decode_saved_page(body: bytes, content_type: str = "") -> str:
    """A page whose headers loupe doesn't have, or not all of them: in the encoding it names, or else in UTF-8 when
    it's valid. A header may have named another, so this is a best guess, and never raises."""
    names = _names(body, content_type)
    named = _mark(body) or (names.pop() if len(names) == 1 else _UNSAID)
    if named == _UNSAID:
        named = UTF_8 if _is_utf_8(body) else WESTERN
    try:
        return _decode(body, named, strict=False)
    except UnclearEncodingError:
        return _decode(body, UTF_8)


_CSS_CHARSET: Final[re.Pattern[bytes]] = re.compile(rb'@charset "([^"]{1,60})";')


def decode_stylesheet(body: bytes, content_type: str) -> str:
    """A stylesheet for a page in UTF-8, which is what a browser reads one that names no encoding in then."""
    marked = _mark(body)
    if marked is not None:
        return _decode(body, marked)
    names = _header_names(content_type)
    if names == {_UNSAID}:
        declared = _CSS_CHARSET.match(body)
        names = {UTF_8 if declared is None else _known_in_markup(declared[1].decode("latin-1")) or UTF_8}
    if len(names) > 1:
        raise UnclearEncodingError("it isn't clear what encoding it's in")
    [name] = names
    return _decode(body, name)


def _is_utf_8(body: bytes) -> bool:
    try:
        body.decode(UTF_8)
    except UnicodeDecodeError:
        return False
    return True
