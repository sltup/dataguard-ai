"""Read-only, client-bound 1C OData v3 bank movements. No caller-supplied URLs or queries."""

import base64
import hashlib
import hmac
import secrets
import json
import os
import re
import ssl
import stat
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal
from http.client import HTTPSConnection, HTTPException
from threading import BoundedSemaphore
from time import monotonic
from urllib.parse import quote, urlencode, urlsplit
from xml.etree.ElementTree import ParseError

from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException

from .one_c_files import Movement, check_number, cents

PAGE_SIZE = 250
MAX_RECORDS = 5000
SLOTS = BoundedSemaphore(2)
GUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")
REFS = ("organization", "account", "currency")
STANDARD = {"Ref_Key":"Guid", "DataVersion":"String", "Date":"DateTime",
            "Posted":"Boolean", "DeletionMark":"Boolean"}


class Unavailable(Exception):
    """Fixed messages only. Raw errors can contain credentials or customer data."""


def require(condition):
    if not condition:
        raise ValueError("Invalid 1C data")


def unique_keys(items):
    result = {}
    for key, value in items:
        require(key not in result)
        result[key] = value
    return result


_PRESET_KEY = secrets.token_bytes(32)


def configuration(key):
    path = os.environ.get("DATAGUARD_ONE_C_CONFIG")
    if not path:
        return None
    try:
        # Only an administrator can bind an immutable client ID to an HTTPS endpoint.
        require(os.path.isabs(path))
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as f:
            info = os.fstat(fd)
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077)
            raw = f.read(262145)
        require(len(raw) <= 262144)
        cfg = json.loads(raw, object_pairs_hook=unique_keys)[key]
        if isinstance(cfg, dict) and set(cfg) == {"publications"}:
            values = cfg["publications"]
            require(isinstance(values, list) and 1 <= len(values) <= 16)
            for item in values:
                validate(item, preset=True)
            require(len({item["label"].strip().casefold() for item in values}) == len(values))
        else:
            validate(cfg)
        return cfg
    except (OSError,ValueError,TypeError,KeyError,OverflowError,RecursionError):
        return None


def validate(cfg, *, preset=False):
    identity = {"label"} if preset else {"username","password"}
    require(isinstance(cfg,dict) and set(cfg) == {"url","incoming","outgoing","fields",*REFS,*identity})
    require(all(isinstance(v,str) and 0 < len(v) <= 1024 and v.isprintable()
                for k,v in cfg.items() if k != "fields"))
    url = urlsplit(cfg["url"])
    require(url.scheme == "https" and url.hostname and not url.username and not url.password
            and re.fullmatch(r"[a-zA-Z0-9.-]+(:[0-9]{1,5})?",url.netloc)
            and url.port != 0 and not url.query and not url.fragment
            and re.fullmatch(r"(?:/[\w-]+)*/odata/standard\.odata/?",url.path))
    if preset:
        require(len(cfg["label"]) <= 80 and cfg["label"].strip())
    else:
        require(":" not in cfg["username"])
    require(all(GUID.fullmatch(cfg[k]) and int(cfg[k].replace("-",""),16) for k in REFS))
    require(cfg["incoming"] != cfg["outgoing"] and all(
        re.fullmatch(r"Document_\w{1,110}", cfg[k]) for k in ("incoming","outgoing")))
    fields = cfg["fields"]
    require(isinstance(fields,dict) and set(fields) == {*REFS,"number","amount"})
    require(all(isinstance(v,str) and re.fullmatch(r"[^\W\d]\w{0,110}",v) for v in fields.values()))
    require(len(set(fields.values()) | set(STANDARD)) == len(fields)+len(STANDARD))


def preset_id(key, item):
    raw = json.dumps([key, item], sort_keys=True).encode()
    return hmac.digest(_PRESET_KEY, raw, "sha256").hex()


def options(key, owner):
    cfg = configuration(key)
    if not cfg or "publications" not in cfg:
        return bool(cfg), []
    if not owner:
        return False, []
    return True, [{"id": preset_id(key, p), "label": p["label"]} for p in cfg["publications"]]


def profile(key, access=None):
    cfg = configuration(key)
    if not cfg or "publications" not in cfg:
        return cfg if access is None else None
    if access is None:
        return None
    for item in cfg["publications"]:
        if hmac.compare_digest(access.publication, preset_id(key, item)):
            values = {k:v for k,v in item.items() if k != "label"}
            values.update(username=access.username, password=access.password.get_secret_value())
            validate(values)
            return values
    return None


class Reader:
    def __init__(self, cfg, authorize):
        self.cfg = cfg
        self.authorize = authorize
        self.endpoint = urlsplit(cfg["url"])
        self.deadline = monotonic()+60
        self.remaining = 32 << 20
        # SSLContext does not opt into process-wide SSLKEYLOGFILE diagnostics.
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.context.load_default_certs()
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2
        fields = cfg["fields"]
        self.types = {**STANDARD, **{fields[k]:"Guid" for k in REFS},
                      fields["amount"]:"Decimal", fields["number"]:"String"}

    def select_day(self, day):
        cfg = self.cfg
        fields = cfg["fields"]
        self.day = day
        next_day = (date.fromisoformat(day)+timedelta(days=1)).isoformat()
        self.where = (f"Date ge datetime'{day}T00:00:00' and Date lt datetime'{next_day}T00:00:00' "
                      f"and {fields['organization']} eq guid'{cfg['organization']}' "
                      f"and {fields['account']} eq guid'{cfg['account']}' and DeletionMark eq false")

    def get(self, suffix, params=None, limit=1<<20):
        self.authorize()
        timeout = min(8, self.deadline-monotonic())
        require(timeout > 0 and self.remaining > 0)
        url = quote(self.endpoint.path.rstrip("/")+"/"+suffix,safe="/$")
        if params:
            url += "?" + urlencode(params,quote_via=quote,safe="$")
        auth = base64.b64encode((self.cfg["username"]+":"+self.cfg["password"]).encode()).decode()
        # A fresh verified connection cannot inherit proxies, cookies or follow redirects.
        with closing(HTTPSConnection(self.endpoint.hostname, self.endpoint.port, context=self.context,
                                     timeout=timeout)) as conn:
            conn.request("GET",url,headers={"Authorization":"Basic "+auth,"Accept-Encoding":"identity"})
            with closing(conn.getresponse()) as response:
                if response.status in (401,403):
                    raise Unavailable("1С отклонила доступ. Проверь учётную запись и права чтения.")
                require(response.status == 200 and response.getheader("Content-Encoding","identity") == "identity")
                limit = min(limit,self.remaining)
                data = response.read(limit+1)
                length = response.getheader("Content-Length")
                require(0 < len(data) <= limit and (length is None or length == str(len(data))))
                self.remaining -= len(data)
                require(monotonic() <= self.deadline)
                return data

    def metadata(self):
        xml = fromstring(self.get("$metadata",limit=8<<20),forbid_dtd=True)
        for entity in (self.cfg["incoming"],self.cfg["outgoing"]):
            refs = [node.get("EntityType") for node in xml.iter()
                    if node.tag.endswith("}EntitySet") and node.get("Name") == entity]
            require(len(refs) == 1 and isinstance(refs[0],str))
            matches = [t for schema in xml.iter() if schema.tag.endswith("}Schema")
                       for t in schema if t.tag.endswith("}EntityType")
                       and schema.get("Namespace","")+"."+t.get("Name","") == refs[0]]
            require(len(matches)==1)
            fields = unique_keys((n.get("Name"),n.get("Type")) for n in matches[0] if n.tag.endswith("}Property"))
            require(all(fields.get(name) == "Edm."+kind for name,kind in self.types.items()))

    def parse(self, item, direction):
        fields = self.cfg["fields"]
        require(isinstance(item,dict) and isinstance(item["Ref_Key"],str))
        key = item["Ref_Key"].lower()
        require(GUID.fullmatch(key) and isinstance(item["DataVersion"],str) and item["DataVersion"])
        require(item["DeletionMark"] is False and type(item["Posted"]) is bool)
        require(all(isinstance(item[fields[k]],str) and item[fields[k]].lower()==self.cfg[k] for k in REFS))
        stamp = item["Date"]
        require(isinstance(stamp,str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?",stamp)
                and datetime.fromisoformat(stamp).date().isoformat()==self.day)
        number = item[fields["number"]]
        require(isinstance(number,str))
        check_number(number)
        amount = str(item[fields["amount"]])
        require(re.fullmatch(r"[0-9]{1,12}(\.[0-9]{1,2})?",amount))
        value = cents(format(Decimal(amount),".2f"))
        return key, (item["DataVersion"],stamp,item["Posted"],Movement(self.day,number,direction,value))

    def snapshot(self):
        entries = {}
        for entity,direction in ((self.cfg["incoming"],"in"),(self.cfg["outgoing"],"out")):
            raw = self.get(entity+"/$count",{"$filter":self.where},limit=32).strip()
            require(raw.isdigit())
            count = int(raw)
            require(count+len(entries) <= MAX_RECORDS)
            for offset in range(0,count,PAGE_SIZE):
                size = min(PAGE_SIZE,count-offset)
                data = self.get(entity,{"$filter":self.where,"$select":",".join(self.types),"$format":"json",
                                        "$orderby":"Ref_Key asc","$skip":offset,"$top":size})
                page = json.loads(data,parse_float=Decimal,object_pairs_hook=unique_keys)
                require(isinstance(page,dict) and not any(k.lower().endswith("nextlink") or k=="__next" for k in page))
                require(isinstance(page["value"],list) and len(page["value"])==size)
                for row in page["value"]:
                    key, entry = self.parse(row,direction)
                    require((direction,key) not in entries)
                    entries[direction,key] = entry
        return entries


def read(key, authorize, *, day=None, access=None):
    cfg = profile(key, access)
    if not cfg:
        raise Unavailable("Для клиента нет проверенного профиля 1С. Обратись к администратору.")
    if not SLOTS.acquire(blocking=False):
        raise Unavailable("Чтение 1С занято. Повтори сверку позже.")
    try:
        def verify():
            authorize()
            if profile(key, access) != cfg:
                raise Unavailable("Профиль 1С изменился. Открой клиента заново.")

        reader = Reader(cfg, verify)
        try:
            reader.metadata()
        except (ValueError,ParseError,DefusedXmlException):
            raise Unavailable("Не подтверждена схема OData. Сверь метаданные публикации и настройку полей.") from None
        if day is None:
            verify()
            return
        reader.select_day(day)
        snapshot = reader.snapshot()
        if reader.snapshot() != snapshot:
            raise Unavailable("Данные или профиль 1С изменились во время чтения. Повтори сверку.")
        verify()
        posted, pending = [], []
        digest = hashlib.sha256(b"1C-OData-v1")
        for identity,entry in sorted(snapshot.items()):
            digest.update(json.dumps([identity,entry],ensure_ascii=False).encode())
            (posted if entry[2] else pending).append(entry[3])
        return posted,pending,digest.hexdigest()
    except (OSError,HTTPException,ValueError,KeyError,TypeError,OverflowError,RecursionError,ArithmeticError):
        raise Unavailable("Не удалось подтвердить полный срез 1С. Проверь HTTPS, фильтры, состав и объём документов.") from None
    finally:
        SLOTS.release()
