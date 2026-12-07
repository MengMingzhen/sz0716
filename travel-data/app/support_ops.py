"""Published FAQ, guides, and task templates editable by operations staff."""
import json
import re
import unicodedata
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, model_validator
from typing import Literal

from .database import db_cursor, execute, fetch_all, fetch_one
from .errors import conflict, not_found
from .support_auth import ops
from .utils import local_now
from .support_privacy import redact_identifiers

router = APIRouter(prefix="/api/support/ops", dependencies=[Depends(ops)])


def normalize(value):
    return "".join(re.findall(r"[\w]+",unicodedata.normalize("NFKC",value).lower()))


def terms(value):
    text = normalize(value)
    return {text[i:i+2] for i in range(len(text)-1)} if len(text)>1 else {text}


def lookup_knowledge(query, product_type=None, product_id=None):
    now = local_now()
    rows = fetch_all("SELECT k.*,m.version,m.valid_from,m.valid_until FROM cs_knowledge k "
                     "LEFT JOIN cs_knowledge_meta m ON m.knowledge_id=k.id "
                     "WHERE k.published=1 AND (m.valid_from IS NULL OR m.valid_from<=%s) "
                     "AND (m.valid_until IS NULL OR m.valid_until>%s) AND (k.product_type IS NULL "
                     "OR (k.product_type=%s AND (k.product_id IS NULL OR k.product_id=%s)))",
                     (now,now,product_type,product_id))
    q = normalize(query)
    if not q:
        return []
    words = terms(q)
    ranked = []
    for row in rows:
        # Existing installations may still contain the exact original demo FAQ.
        # Never advertise the retired auto-approval policy after upgrading code.
        if row["title"] == "退款要等多久？" and row["body"] == "退款申请创建后，客服会在 48 小时内审核。到期仍待审核的申请会自动批准并进入模拟退款。":
            row = {**row, "body": "退款申请由客服审核，超过 48 小时仍未审核将升级人工优先处理，不会自动批准。"}
        score = 0
        for key,weight in (("title",3),("intent",2),("body",1)):
            target = normalize(row[key] or "")
            if not target:
                continue
            common = len(words & terms(target))
            relevance = common / max(1,min(len(words),len(terms(target))))
            if len(target) >= 2 and (target in q or q in target):
                relevance = 1
            if common >= 2 or (common and relevance >= 0.5):
                score = max(score,weight * relevance)
        if score >= 0.34:
            ranked.append((score + (1 if row["product_id"] else 0), row["id"],row))
    ranked.sort(key=lambda e:(e[0],e[1]),reverse=True)
    return [r for _,_,r in ranked[:4]]


def record_gap(query):
    query = redact_identifiers(query.strip())[:500]
    if query:
        execute("INSERT INTO cs_gaps(query) VALUES(%s) ON DUPLICATE KEY UPDATE hits=hits+1", (query,))


class Knowledge(BaseModel):
    id: int | None = None
    kind: Literal["faq","guide"]
    title: str = Field(min_length=1,max_length=200)
    body: str = Field(min_length=1,max_length=16000)
    source: str = Field(min_length=1,max_length=255)
    intent: str = Field(default="",max_length=100)
    published: bool = False
    product_type: str | None = Field(default=None,max_length=40)
    product_id: int | None = Field(default=None,gt=0)
    version: int | None = Field(default=None,ge=0)
    valid_from: datetime | None = None
    valid_until: datetime | None = None

    @model_validator(mode="after")
    def check_scope(self):
        if self.id is not None and self.version is None:
            raise ValueError("编辑知识条目时必须提供当前版本号")
        if self.product_id and not self.product_type:
            raise ValueError("指定产品编号时需同时选择产品类型")
        if any(value is not None and value.tzinfo is not None for value in (self.valid_from, self.valid_until)):
            raise ValueError("生效时间请使用北京时间，不要附加时区")
        if self.valid_from and self.valid_until and self.valid_from >= self.valid_until:
            raise ValueError("失效时间必须晚于生效时间")
        return self


class Step(BaseModel):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,40}$")
    label: str = Field(min_length=1,max_length=80)


class Flow(BaseModel):
    id: int | None = None
    title: str = Field(min_length=1,max_length=160)
    trigger_text: str = Field(min_length=1,max_length=200)
    fields: list[Step] = Field(min_length=1,max_length=16)
    kind: Literal["invoice","service","complaint"]
    published: bool = False

    @model_validator(mode="after")
    def unique_steps(self):
        keys = [s.key for s in self.fields]
        if len(set(keys)) != len(keys):
            raise ValueError("步骤字段不能重复")
        return self


def save_record(table, data):
    # Column and table names originate exclusively from the two model definitions below.
    record = data.model_dump(exclude={"id"})
    if "fields" in record:
        record["fields"] = json.dumps(record["fields"],ensure_ascii=False)
    with db_cursor() as (_,cur):
        if data.id is None:
            marks = ",".join(["%s"]*len(record))
            cur.execute(f"INSERT INTO {table} ({','.join(record)}) VALUES ({marks})",tuple(record.values()))
            return {"id":cur.lastrowid}
        cur.execute(f"SELECT id FROM {table} WHERE id=%s FOR UPDATE",(data.id,))
        if not cur.fetchone():
            raise not_found("条目不存在")
        assignments = ",".join(key+"=%s" for key in record)
        cur.execute(f"UPDATE {table} SET {assignments} WHERE id=%s",(*record.values(),data.id))
        return {"id":data.id}


@router.get("/knowledge")
def knowledge():
    return fetch_all("SELECT k.*,COALESCE(m.version,0) AS version,m.valid_from,m.valid_until "
                     "FROM cs_knowledge k LEFT JOIN cs_knowledge_meta m ON m.knowledge_id=k.id ORDER BY k.id DESC")


@router.post("/knowledge")
def save_knowledge(data: Knowledge, actor: dict = Depends(ops)):
    content = data.model_dump(exclude={"id","version","valid_from","valid_until"})
    with db_cursor() as (_,cur):
        if data.id is None:
            marks = ",".join(["%s"]*len(content))
            cur.execute(f"INSERT INTO cs_knowledge ({','.join(content)}) VALUES ({marks})",tuple(content.values()))
            kid, version = cur.lastrowid, 1
        else:
            cur.execute("SELECT * FROM cs_knowledge WHERE id=%s FOR UPDATE",(data.id,))
            previous = cur.fetchone()
            if not previous:
                raise not_found("知识条目不存在")
            kid = data.id
            cur.execute("SELECT version FROM cs_knowledge_meta WHERE knowledge_id=%s FOR UPDATE",(kid,))
            metadata = cur.fetchone()
            current = metadata["version"] if metadata else 0
            if data.version is not None and data.version != current:
                raise conflict("知识内容已被其他人修改，请刷新后重试")
            if not metadata:
                cur.execute("INSERT INTO cs_knowledge_versions(knowledge_id,version,snapshot,changed_by) VALUES(%s,1,%s,%s)",
                            (kid,json.dumps(previous,ensure_ascii=False,default=str),actor["id"]))
                current = 1
            version = current + 1
            cur.execute("UPDATE cs_knowledge SET " + ",".join(key+"=%s" for key in content) + " WHERE id=%s",
                        (*content.values(),kid))
        cur.execute("INSERT INTO cs_knowledge_meta(knowledge_id,version,valid_from,valid_until) VALUES(%s,%s,%s,%s) "
                    "ON DUPLICATE KEY UPDATE version=VALUES(version),valid_from=VALUES(valid_from),valid_until=VALUES(valid_until)",
                    (kid,version,data.valid_from,data.valid_until))
        snapshot = {**content,"valid_from":data.valid_from,"valid_until":data.valid_until}
        cur.execute("INSERT INTO cs_knowledge_versions(knowledge_id,version,snapshot,changed_by) VALUES(%s,%s,%s,%s)",
                    (kid,version,json.dumps(snapshot,ensure_ascii=False,default=str),actor["id"]))
    return {"id":kid,"version":version}


@router.get("/knowledge/{knowledge_id}/versions")
def knowledge_versions(knowledge_id: int):
    return fetch_all("SELECT version,snapshot,changed_by,created_at FROM cs_knowledge_versions "
                     "WHERE knowledge_id=%s ORDER BY version DESC",(knowledge_id,))


class RestoreKnowledge(BaseModel):
    version: int = Field(ge=1)
    current_version: int = Field(ge=1)


@router.post("/knowledge/{knowledge_id}/restore")
def restore_knowledge(knowledge_id: int, data: RestoreKnowledge, actor: dict = Depends(ops)):
    row = fetch_one("SELECT snapshot FROM cs_knowledge_versions WHERE knowledge_id=%s AND version=%s",
                    (knowledge_id,data.version))
    if not row:
        raise not_found("知识历史版本不存在")
    snapshot = json.loads(row["snapshot"]) if isinstance(row["snapshot"],str) else row["snapshot"]
    keys = {"kind","title","body","source","intent","product_type","product_id","published","valid_from","valid_until"}
    payload = {key:value for key,value in snapshot.items() if key in keys}
    return save_knowledge(Knowledge(**payload,id=knowledge_id,version=data.current_version),actor)


class Preview(BaseModel):
    query: str = Field(min_length=1,max_length=1000)
    product_type: str | None = None
    product_id: int | None = None


@router.post("/preview")
def preview(data: Preview):
    return lookup_knowledge(data.query,data.product_type,data.product_id)


@router.get("/gaps")
def gaps():
    return fetch_all("SELECT * FROM cs_gaps ORDER BY hits DESC,updated_at DESC")


@router.get("/overview")
def overview():
    """Simple operational counts; these are not AI resolution statistics."""
    start = local_now() - timedelta(days=7)
    row = fetch_one("""
        SELECT
          (SELECT COUNT(*) FROM support_chat_sessions WHERE created_at >= %s) AS sessions_7d,
          (SELECT COUNT(*) FROM cs_tickets WHERE created_at >= %s) AS tickets_7d,
          (SELECT COUNT(*) FROM cs_tickets WHERE status='open') AS awaiting_claim,
          (SELECT COUNT(*) FROM cs_tickets WHERE status='claimed') AS in_progress,
          (SELECT COUNT(*) FROM cs_gaps) AS knowledge_gap_types
    """, (start, start))
    return {"window_days": 7, **row}


def flows(only_published=False):
    rows = fetch_all("SELECT * FROM cs_flows" + (" WHERE published=1" if only_published else "") + " ORDER BY id DESC")
    for row in rows:
        row["fields"] = json.loads(row["fields"])
    return rows


def published_flows():
    return flows(True)


@router.get("/flows")
def all_flows():
    return flows()


@router.post("/flows")
def save_flow(data: Flow):
    return save_record("cs_flows",data)
