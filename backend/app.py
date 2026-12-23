"""Single-worker FastAPI application for trusted internal deployment."""
import base64
import contextlib
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from cryptography.fernet import Fernet
from fastapi import FastAPI, HTTPException, Request, Query
from fastapi.responses import Response, JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment
from pydantic import BaseModel, Field
from . import collector, inventory, access, schedule, ui_preferences, manual_tables

DATA = Path(os.getenv("ASSET_DATA_DIR", "/data"))
DATA.mkdir(parents=True, exist_ok=True)
DB = DATA / "assets.db"
USERNAME = os.getenv("ASSET_ADMIN_USER", "admin")
PASSWORD = os.getenv("ASSET_ADMIN_PASSWORD", "")
KEY = os.getenv("ASSET_ENCRYPTION_KEY", "")
MANUAL = ("project", "services", "owner", "environment", "note")
RETIRABLE = {"MISSING", "DELETED"}
RUN_LOCK = threading.Lock()
SCHED_STOP = threading.Event()
MAX_IMPORT = 5 * 1024 * 1024

def now():
    return datetime.now(timezone.utc).isoformat()

def uid():
    return uuid.uuid4().hex

@contextlib.contextmanager
def db():
    con = sqlite3.connect(DB, timeout=30)
    con.row_factory = sqlite3.Row
    try:
        with con:
            yield con
    finally:
        con.close()

def init_db():
    with db() as con:
        con.executescript("""
        PRAGMA journal_mode = WAL;
        CREATE TABLE IF NOT EXISTS accounts (
            id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, regions TEXT NOT NULL,
            enabled INTEGER NOT NULL, ak TEXT NOT NULL, sk TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS assets (
            key TEXT PRIMARY KEY, account_id TEXT NOT NULL, region TEXT NOT NULL, id TEXT NOT NULL,
            cloud TEXT NOT NULL, project TEXT NOT NULL DEFAULT '', services TEXT NOT NULL DEFAULT '',
            owner TEXT NOT NULL DEFAULT '', environment TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
            last_seen TEXT NOT NULL, UNIQUE(account_id, region, id)
        );
        CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY, started_at TEXT, finished_at TEXT, status TEXT, trigger TEXT,
            scope TEXT, total INTEGER DEFAULT 0, added INTEGER DEFAULT 0, updated INTEGER DEFAULT 0,
            missing INTEGER DEFAULT 0, message TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS changes (id INTEGER PRIMARY KEY, at TEXT, name TEXT, type TEXT, field TEXT, before TEXT, after TEXT);
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS inventory (
            key TEXT PRIMARY KEY, source TEXT NOT NULL, account_id TEXT NOT NULL DEFAULT '',
            identity TEXT NOT NULL, cloud TEXT NOT NULL, manual TEXT NOT NULL DEFAULT '{}',
            last_seen TEXT NOT NULL, UNIQUE(source,account_id,identity)
        );
        INSERT OR IGNORE INTO settings VALUES ('interval', '6');
        UPDATE jobs SET status='FAILED', finished_at=datetime('now'), message='服务重启：任务中断，请重新同步' WHERE status='RUNNING';
        """)
        access.init(con,USERNAME,PASSWORD,uid,now)
        ui_preferences.init(con)
        manual_tables.init(con)
        existing={r[1] for r in con.execute("PRAGMA table_info(accounts)")}
        for col, definition in [("rms_enabled","INTEGER NOT NULL DEFAULT 0"),("domain_id","TEXT NOT NULL DEFAULT ''"),("rms_region","TEXT NOT NULL DEFAULT 'cn-north-4'")]:
            if col not in existing:
                con.execute(f"ALTER TABLE accounts ADD COLUMN {col} {definition}")

        for table in ("assets", "inventory"):
            if "retired_at" not in {r[1] for r in con.execute(f"PRAGMA table_info({table})")}:
                con.execute(f"ALTER TABLE {table} ADD COLUMN retired_at TEXT NOT NULL DEFAULT ''")

def cipher():
    return Fernet(KEY.encode())

def encrypt(value):
    return cipher().encrypt(value.encode()).decode()

def decrypt(value):
    return cipher().decrypt(value.encode()).decode()

def safe_error(exc):
    # Never pass SDK dumps, authorization headers, credentials, or full tracebacks to clients.
    status = getattr(exc, "status_code", None)
    code = getattr(exc, "error_code", None)
    if status:
        return "云 API 请求失败 (HTTP " + str(status) + (", " + str(code)[:70] if code else "") + ")"
    if isinstance(exc, ModuleNotFoundError):
        return "云 SDK 未安装"
    if isinstance(exc, RuntimeError):
        return "采集一致性检查失败，未覆盖该区域旧数据"
    return "请求失败（请检查区域、网络和 IAM 权限以及加密密钥）"

def public_account(row):
    return {"id":row["id"], "name":row["name"], "regions":json.loads(row["regions"]), "enabled":bool(row["enabled"]), "configured":bool(row["ak"] and row["sk"]), "rms_enabled":bool(row["rms_enabled"]), "domain_id":row["domain_id"], "rms_region":row["rms_region"]}

def all_assets(con):
    rows = con.execute("SELECT a.*, c.name account FROM assets a JOIN accounts c ON a.account_id=c.id WHERE a.retired_at='' ORDER BY a.key").fetchall()
    return [{**json.loads(a["cloud"]), "key":a["key"], "id":a["id"], "account_id":a["account_id"], "region":a["region"],
             "account":a["account"], "provider":"华为云", "last_seen":a["last_seen"], **{k:a[k] for k in MANUAL}} for a in rows]

def log_change(con, name, kind, field, before, after):
    def stringify(v):
        return "" if v is None else str(v)[:500]
    con.execute("INSERT INTO changes(at,name,type,field,before,after) VALUES (?,?,?,?,?,?)",
                (now(), name, kind, field, stringify(before), stringify(after)))

def archive_absent(con, table, prev, status):
    """Keep the historical row and manual fields; retire only a visible row."""
    if prev["retired_at"]: return 0
    cloud=json.loads(prev["cloud"])
    log_change(con,cloud.get("name",cloud.get("id",prev["key"])),"自动移除","台账退役",
               cloud.get("status"),f"{status} / {cloud.get('id','')} / {prev['account_id']} / {cloud.get('region',prev['region'] if table=='assets' else '')}")
    cloud["status"]=status
    con.execute(f"UPDATE {table} SET cloud=?,retired_at=? WHERE key=?",
                (json.dumps(cloud,ensure_ascii=False),now(),prev["key"]))
    return 1

def merge_region(account_id, region, items):
    """Atomic per-region merge; a failing API call never invokes this function."""
    incoming = {i["id"]: i for i in items}
    if len(incoming) != len(items) or "" in incoming:
        raise RuntimeError("invalid asset ids")
    added = updated = missing = 0
    with db() as con:
        old = {a["id"]: a for a in con.execute("SELECT * FROM assets WHERE account_id=? AND region=?", (account_id, region))}
        for item_id, item in incoming.items():
            t = now()
            prev = old.get(item_id)
            if item.get("status") in RETIRABLE:
                if prev is not None: missing += archive_absent(con,"assets",prev,item["status"])
                continue
            if prev is None:
                con.execute("INSERT INTO assets(key,account_id,region,id,cloud,last_seen) VALUES (?,?,?,?,?,?)",
                            (uid(), account_id, region, item_id, json.dumps(item, ensure_ascii=False), t))
                log_change(con, item["name"], "新增", "id", "", item_id)
                added += 1
            else:
                before = json.loads(prev["cloud"])
                changed = False
                retired_at = prev["retired_at"]
                if retired_at and item.get("status") not in RETIRABLE:
                    log_change(con, item["name"], "恢复", "台账退役", retired_at, item_id)
                    retired_at = ""
                    changed = True
                for field, value in item.items():
                    if before.get(field) != value:
                        log_change(con, item["name"], "更新", field, before.get(field), value)
                        changed = True
                updated += int(changed)
                con.execute("UPDATE assets SET cloud=?,last_seen=?,retired_at=? WHERE key=?", (json.dumps(item, ensure_ascii=False), t, retired_at, prev["key"]))
        for item_id, prev in old.items():
            if item_id not in incoming:
                missing += archive_absent(con,"assets",prev,"MISSING")
    return added, updated, missing

def run_sync(job_id, accounts):
    total = added = updated = missing = success = failure = 0
    messages = []
    warnings = False
    try:
        for account in accounts:
            if account["rms_enabled"]:
                prefix=f'{account["name"]} / Config 台账范围'
                try:
                    rows=inventory.collect_rms(decrypt(account["ak"]),decrypt(account["sk"]),account["domain_id"],account["rms_region"])
                    a,u,m=merge_rms(account["id"],rows)
                    total+=len(rows);added+=a;updated+=u;missing+=m;success+=1
                    messages.append(f"{prefix}: {len(rows)} 项 (+{a}, 更新 {u}, 自动移除 {m})；VPC 仅保留实例，不采集子网、安全组等子资源；以记录器覆盖范围和延迟为准")
                    if not rows:
                        warnings=True;messages.append("Config 台账范围内无资源，请核实记录器及权限；原资产保留")
                    detailed=[r for r in rows if r.get("detail_state")]
                    available=sum(r["detail_state"]=="available" for r in detailed)
                    limited=sum(r["detail_state"]=="limited" for r in detailed)
                    failures=[r for r in detailed if r["detail_state"]=="partial"]
                    if detailed:
                        messages.append(f"云产品详情：已查询 {available} 项；接口未返回属性 {limited} 项；部分查询失败 {len(failures)} 项（资源清单仍保留）")
                    if failures:
                        warnings=True
                        # Aggregate by product + safe reason, not hundreds of repeated errors.
                        groups={}
                        for r in failures:
                            product=inventory.product_key(r)
                            context=f' / {r["resource_type"]} / {r["region"]}' if product=="VPC" else ""
                            key=(product+context,r.get("detail_error","未知原因"))
                            groups[key]=groups.get(key,0)+1
                        messages.extend(f"{product} 详情：{reason}（{count} 项）" for (product,reason),count in groups.items())
                except Exception as exc:
                    failure+=1
                    messages.append(f"{prefix}: {safe_error(exc)}；保留原有数据")
            for region in json.loads(account["regions"]):
                prefix = f'{account["name"]} / {region}'
                try:
                    items, notes = collector.collect(decrypt(account["ak"]), decrypt(account["sk"]), region)
                    a, u, m = merge_region(account["id"], region, items)
                    total += len(items); added += a; updated += u; missing += m; success += 1
                    messages.append(f"{prefix}: {len(items)} 台 (+{a}, 更新 {u}, 自动移除 {m})")
                    if notes:
                        warnings = True
                        messages.extend(notes)
                except Exception as exc:
                    failure += 1
                    messages.append(f"{prefix}: {safe_error(exc)}；保留原有数据")
        status = "SUCCESS" if success and not failure and not warnings else "PARTIAL" if success else "FAILED"
    except Exception:
        status = "FAILED"
        messages.append("任务发生内部错误，请检查服务运行状态")
    finally:
        try:
            with db() as con:
                con.execute("UPDATE jobs SET finished_at=?,status=?,total=?,added=?,updated=?,missing=?,message=? WHERE id=?",
                            (now(), status, total, added, updated, missing, "\n".join(messages), job_id))
                if success:
                    con.execute("INSERT OR REPLACE INTO settings VALUES ('last_sync', ?)", (now(),))
        finally:
            RUN_LOCK.release()

def start_sync(account_id=None, trigger="手动", daily_date=None):
    if not RUN_LOCK.acquire(blocking=False):
        raise HTTPException(409, "已有同步任务运行中，请稍后刷新记录")
    try:
        with db() as con:
            if daily_date is not None:
                # Serialize with settings writes; reserve the calendar slot in the same
                # transaction as the job. A restart cannot submit it twice.
                con.execute("BEGIN IMMEDIATE")
                settings = dict(con.execute("SELECT key,value FROM settings"))
                if schedule.daily_slot(settings, datetime.now(timezone.utc)) != daily_date:
                    raise HTTPException(409, "定时设置已变更或任务已触发")
            accounts = [dict(r) for r in con.execute("SELECT * FROM accounts WHERE enabled=1") if not account_id or r["id"] == account_id]
            if not accounts:
                raise HTTPException(400, "没有启用的云账号")
            job_id = uid()
            scope = accounts[0]["name"] if account_id else f"{len(accounts)} 个账号"
            con.execute("INSERT INTO jobs(id,started_at,status,trigger,scope,message) VALUES (?,?,?,?,?,?)",
                        (job_id, now(), "RUNNING", trigger, scope, "正在查询云 API"))
            if daily_date is not None:
                con.execute("INSERT OR REPLACE INTO settings VALUES ('last_daily_date', ?)",(daily_date,))
        threading.Thread(target=run_sync, args=(job_id, accounts), daemon=True).start()
        return {"job_id":job_id, "message":"同步任务已开始，请在同步记录中查看"}
    except Exception:
        RUN_LOCK.release()
        raise

def scheduler_tick():
    with db() as con:
        settings = dict(con.execute("SELECT key,value FROM settings"))
        latest = con.execute("SELECT started_at FROM jobs ORDER BY started_at DESC LIMIT 1").fetchone()
        accounts = con.execute("SELECT 1 FROM accounts WHERE enabled=1 LIMIT 1").fetchone()
    if not accounts:
        return
    current = datetime.now(timezone.utc)
    if schedule.mode(settings) == "daily":
        slot = schedule.daily_slot(settings, current)
        if slot:
            start_sync(trigger="定时", daily_date=slot)
    elif schedule.mode(settings) == "interval":
        interval = int(settings["interval"])
        if interval > 0 and (not latest or (current - datetime.fromisoformat(latest[0])).total_seconds() >= interval*3600):
            start_sync(trigger="定时")

def scheduler():
    while not SCHED_STOP.wait(30):
        try:
            scheduler_tick()
        except HTTPException:
            # A manual task is running, settings changed, or there are no enabled accounts.
            pass
        except Exception:
            # Retry the scheduler on the next tick; do not emit secret-bearing SDK errors.
            pass

@contextlib.asynccontextmanager
async def lifespan(app):
    if len(PASSWORD) < 12 or not KEY:
        raise RuntimeError("Set ASSET_ADMIN_PASSWORD (>=12 characters) and ASSET_ENCRYPTION_KEY before starting.")
    cipher()  # Validate encryption key before serving.
    init_db()
    SCHED_STOP.clear()
    worker = threading.Thread(target=scheduler, daemon=True)
    worker.start()
    yield
    SCHED_STOP.set()

app = FastAPI(title="Cloud Asset Manager", version="0.5.8", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    return JSONResponse({"detail":"请求参数无效，请检查输入格式"}, status_code=422)

@app.middleware("http")
async def auth(request: Request, call_next):
    if request.url.path == "/health":
        return Response("ok", media_type="text/plain")
    path=request.url.path
    if path.startswith("/api/"):
        if request.method not in ("GET","HEAD","OPTIONS") and request.headers.get("x-asset-request")!="1":
            return JSONResponse({"detail":"缺少请求校验头"},status_code=403)
        if path!="/api/auth/login":
            with db() as con:
                user=access.lookup(con,request.cookies.get(access.COOKIE,""))
            if not user: return JSONResponse({"detail":"请先登录"},status_code=401,headers={"Cache-Control":"no-store"})
            request.state.user=user
            if not access.route_allowed(user,path,request.method,request.query_params):
                return JSONResponse({"detail":"无权执行此操作"},status_code=403,headers={"Cache-Control":"no-store"})
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'"
    return response

class Account(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    regions: list[str] = Field(min_length=1, max_length=30)
    enabled: bool = True
    ak: str = Field(default="", max_length=200)
    sk: str = Field(default="", max_length=200)
    rms_enabled: bool = False
    domain_id: str = Field(default="", max_length=36)
    rms_region: str = Field(default="cn-north-4", max_length=40)

class Manual(BaseModel):
    project: str = Field(default="", max_length=500)
    services: str = Field(default="", max_length=2000)
    owner: str = Field(default="", max_length=500)
    environment: str = Field(default="", max_length=500)
    note: str = Field(default="", max_length=2000)

class SyncRequest(BaseModel):
    account_id: str | None = None

class Settings(BaseModel):
    interval: int = Field(default=6, ge=0, le=168)
    schedule_mode: Literal["off", "interval", "daily"] | None = None
    daily_time: str = Field(default="09:00", pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")

def validate_account(p, new=False):
    name = p.name.strip()
    regions = sorted(set(p.regions))
    if not name or any(not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)+", v) or len(v)>40 for v in regions):
        raise HTTPException(400, "账号名称或区域 ID 不合法")
    if (new or p.ak or p.sk) and not (p.ak.strip() and p.sk.strip()):
        raise HTTPException(400, "AK/SK 必须同时填写")
    if p.rms_enabled and (not re.fullmatch(r"[a-zA-Z0-9_-]{1,36}", p.domain_id) or p.rms_region not in ("cn-north-4","ap-southeast-1")):
        raise HTTPException(400, "启用全量资源采集时请填写账号 ID，并选择站点")
    return name, json.dumps(regions)

class LoginInput(BaseModel):
    username: str = Field(min_length=1,max_length=100)
    password: str = Field(min_length=1,max_length=128)

class UserInput(BaseModel):
    username: str = Field(default="",max_length=40)
    display_name: str = Field(min_length=1,max_length=80)
    password: str = Field(default="",max_length=128)
    role: str = "member"
    enabled: bool = True
    permissions: dict[str,str] = Field(default_factory=dict)

class PasswordInput(BaseModel):
    current_password: str = Field(min_length=1,max_length=128)
    password: str = Field(min_length=1,max_length=128)

@app.post("/api/auth/login")
def sign_in(p:LoginInput,request:Request):
    with db() as con:
        user,token,code=access.login(con,p.username,p.password,request.client.host if request.client else "unknown")
    if code!=200: raise HTTPException(code,"登录尝试过多，请稍后再试" if code==429 else "用户名或密码错误，或账号已停用")
    response=JSONResponse({"user":user})
    secure=request.url.scheme=="https" or os.getenv("ASSET_COOKIE_SECURE","false").lower()=="true"
    response.set_cookie(access.COOKIE,token,max_age=access.TTL,httponly=True,secure=secure,samesite="strict",path="/")
    return response

@app.get("/api/auth/me")
def me(request:Request):
    return {"user":request.state.user}

@app.get("/api/auth/preferences")
def get_preferences(request: Request):
    with db() as con:
        return {"preferences":ui_preferences.read(con,request.state.user["id"])}

@app.put("/api/auth/preferences")
def put_preferences(p:ui_preferences.PreferenceUpdate, request:Request):
    with db() as con:
        return {"preferences":ui_preferences.save(con,request.state.user,p)}

@app.post("/api/auth/logout")
def sign_out(request:Request):
    with db() as con: con.execute("DELETE FROM sessions WHERE token_hash=?",(access.token_hash(request.cookies.get(access.COOKIE,"")),))
    response=JSONResponse({"ok":True});response.delete_cookie(access.COOKIE,path="/");return response

@app.post("/api/auth/password")
def change_password(p:PasswordInput, request:Request):
    new=access.valid_password(p.password)
    with db() as con:
        row=con.execute("SELECT * FROM users WHERE id=?",(request.state.user["id"],)).fetchone()
        if not access.verify(p.current_password,row["password_hash"]):raise HTTPException(400,"当前密码错误")
        con.execute("UPDATE users SET password_hash=? WHERE id=?",(access.password_hash(new),row["id"]))
        access.revoke(con,row["id"])
    response=JSONResponse({"ok":True});response.delete_cookie(access.COOKIE,path="/");return response

@app.get("/api/users")
def list_users():
    with db() as con:return {"users":[access.public(r) for r in con.execute("SELECT * FROM users ORDER BY protected DESC, username")]}

def check_user_input(p):
    if p.role not in ("admin","member") or not p.display_name.strip():raise HTTPException(400,"用户角色或姓名无效")
    return access.clean_permissions(p.permissions) if p.role=="member" else {}

@app.post("/api/users")
def create_user(p:UserInput):
    name=access.valid_username(p.username);perms=check_user_input(p);pw=access.password_hash(access.valid_password(p.password));key=uid()
    try:
        with db() as con:
            con.execute("INSERT INTO users VALUES (?,?,?,?,?,?,?,?,?)",(key,name,p.display_name.strip(),pw,p.role,int(p.enabled),0,json.dumps(perms),now()))
    except sqlite3.IntegrityError:raise HTTPException(409,"用户名已存在")
    return {"ok":True,"id":key}

@app.put("/api/users/{key}")
def update_user(key:str,p:UserInput,request:Request):
    perms=check_user_input(p);current=request.state.user
    with db() as con:
        old=con.execute("SELECT * FROM users WHERE id=?",(key,)).fetchone()
        if not old:raise HTTPException(404,"用户不存在")
        if old["protected"] and current["id"]!=key:raise HTTPException(403,"仅初始管理员可修改自己的账号")
        if (old["protected"] or current["id"]==key) and (p.role!="admin" or not p.enabled):raise HTTPException(400,"不能停用自身或降低自身管理员权限")
        if p.password and current["id"]==key:raise HTTPException(400,"请通过右上角修改自己的密码")
        pw=access.password_hash(access.valid_password(p.password)) if p.password else old["password_hash"]
        con.execute("UPDATE users SET display_name=?,role=?,enabled=?,permissions=?,password_hash=? WHERE id=?",
                    (p.display_name.strip(),p.role,int(p.enabled),json.dumps(perms),pw,key))
        if p.password or not p.enabled or old["role"]!=p.role or json.loads(old["permissions"])!=perms:access.revoke(con,key)
    return {"ok":True}

@app.get("/api/state")
def state(request:Request):
    u=request.state.user
    can=lambda menu:access.allowed(u,menu)
    with db() as con:
        settings=dict(con.execute("SELECT key,value FROM settings"))
        cloud=can("inventory");ecs=can("assets");manual=can("manual")
        resources=[r for r in all_inventory(con) if (r["source"]=="manual" and manual) or (r["source"]=="rms" and cloud)]
        accounts=[public_account(a) for a in con.execute("SELECT * FROM accounts ORDER BY name")] if can("accounts") else ([{"id":a["id"],"name":a["name"],"enabled":bool(a["enabled"])} for a in con.execute("SELECT id,name,enabled FROM accounts ORDER BY name")] if cloud or ecs else [])
        return {"user":u,"ui_preferences":ui_preferences.read(con,u["id"]),"assets":all_assets(con) if cloud or ecs else [],"accounts":accounts,
                "resources":resources,"manual_tables":manual_tables.list_tables(con) if manual else [],"jobs":[dict(j) for j in con.execute("SELECT * FROM jobs ORDER BY started_at DESC LIMIT 100")] if can("jobs") else [],
                "changes":[dict(c) for c in con.execute("SELECT * FROM changes ORDER BY id DESC LIMIT 500")] if can("changes") else [],
                "settings":schedule.public(settings) if can("settings") else {}, "last_sync":settings.get("last_sync") if cloud or ecs or can("jobs") else None}

@app.post("/api/accounts")
def create_account(p: Account):
    name, regions = validate_account(p, True)
    try:
        with db() as con:
            con.execute("INSERT INTO accounts(id,name,regions,enabled,ak,sk,rms_enabled,domain_id,rms_region) VALUES (?,?,?,?,?,?,?,?,?)", (uid(),name,regions,int(p.enabled),encrypt(p.ak.strip()),encrypt(p.sk.strip()),int(p.rms_enabled),p.domain_id,p.rms_region))
    except sqlite3.IntegrityError:
        raise HTTPException(409, "账号名称已存在")
    return {"ok":True}

@app.patch("/api/accounts/{account_id}")
def update_account(account_id: str, p: Account):
    name, regions = validate_account(p)
    try:
        with db() as con:
            old = con.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
            if not old:
                raise HTTPException(404, "账号不存在")
            ak, sk = (encrypt(p.ak.strip()),encrypt(p.sk.strip())) if p.ak else (old["ak"],old["sk"])
            con.execute("UPDATE accounts SET name=?,regions=?,enabled=?,ak=?,sk=?,rms_enabled=?,domain_id=?,rms_region=? WHERE id=?", (name,regions,int(p.enabled),ak,sk,int(p.rms_enabled),p.domain_id,p.rms_region,account_id))
    except sqlite3.IntegrityError:
        raise HTTPException(409, "账号名称已存在")
    return {"ok":True}

@app.post("/api/accounts/{account_id}/test")
def test_account(account_id: str):
    with db() as con:
        a = con.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
    if a is None:
        raise HTTPException(404, "账号不存在")
    failures, ok = [], 0
    for region in json.loads(a["regions"]):
        try:
            collector.test_connection(decrypt(a["ak"]),decrypt(a["sk"]),region)
            ok += 1
        except Exception as exc:
            failures.append(region + ": " + safe_error(exc))
    if a["rms_enabled"]:
        try:
            inventory.test_rms(decrypt(a["ak"]),decrypt(a["sk"]),a["domain_id"],a["rms_region"])
            failures.append("Config 全量清单测试成功（请核对记录器范围）")
        except Exception as exc:
            failures.append("Config: "+safe_error(exc))
    return {"message":f"{ok} 个 ECS 区域测试成功" + ("；"+"；".join(failures) if failures else "")}

@app.post("/api/sync")
def sync(p: SyncRequest):
    return start_sync(p.account_id)

@app.patch("/api/assets/{key}")
def edit_asset(key: str, p: Manual):
    with db() as con:
        result = con.execute("UPDATE assets SET project=?,services=?,owner=?,environment=?,note=? WHERE key=? AND retired_at=''",
                             (*[getattr(p,k) for k in MANUAL],key))
        if result.rowcount == 0:
            raise HTTPException(404, "资产不存在")
    return {"ok":True}

@app.put("/api/settings")
def save_settings(p: Settings):
    selected = p.schedule_mode or ("interval" if p.interval else "off")
    if selected == "interval" and p.interval == 0:
        raise HTTPException(400, "间隔同步周期必须为 1–168 小时")
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        old = dict(con.execute("SELECT key,value FROM settings"))
        values = {"interval":str(p.interval), "schedule_mode":selected, "daily_time":p.daily_time}
        if selected == "daily" and (schedule.mode(old) != "daily" or old.get("daily_time","09:00") != p.daily_time):
            # Changing a schedule after its target time never immediately launches yesterday's/today's missed slot.
            values["schedule_effective_at"] = now()
        con.executemany("INSERT OR REPLACE INTO settings VALUES (?,?)", values.items())
    return {"ok":True}

COLUMNS = [
    ("华为云账号","account"), ("类型","project"), ("名称","name"), ("ID","id"),
    ("区域","region"), ("实例状态","status"), ("规格名称","flavor"), ("vCPUs","cpu"),
    ("内存(GiB)","ram"), ("操作系统","os"), ("操作系统类型","os_type"), ("私有 IP 地址","private_ip"),
    ("弹性公网 IP","public_ip"), ("系统盘(GiB)","system_disk"), ("数据盘(GiB)","data_disk"),
    ("GPU","gpu"), ("VPC","vpc"), ("企业项目 ID","enterprise_project_id"), ("创建时间","created_at"),
    ("环境","environment"), ("负责人","owner"), ("部署的服务","services"), ("备注","note"), ("最近采集","last_seen")
]

def export_safe(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value

@app.get("/api/export")
def export(query: str="", account: str="", region: str="", project: str="", status: str=""):
    with db() as con:
        assets = all_assets(con)
    q = query.lower().strip()
    records = [a for a in assets if (not account or a["account_id"]==account) and (not region or a["region"]==region)
               and (not project or a["project"]==project) and (not status or a["status"]==status)
               and (not q or q in " ".join(str(a.get(k,"")) for k in ("name","id","private_ip","public_ip","services","project","account","os","flavor")).lower())]
    wb = Workbook(); ws = wb.active; ws.title="云服务器资产台账"
    ws.append([label for label,_ in COLUMNS])
    for a in records:
        ws.append([export_safe(a.get(key)) for _,key in COLUMNS])
    for c in ws[1]:
        c.fill=PatternFill("solid",fgColor="173B66"); c.font=Font(color="FFFFFF",bold=True); c.alignment=Alignment(vertical="center")
    for idx,(label,key) in enumerate(COLUMNS,1):
        ws.column_dimensions[ws.cell(1,idx).column_letter].width = 36 if key in ("id","services","note","private_ip","public_ip","os") else 19
    ws.freeze_panes="D2"; ws.auto_filter.ref=ws.dimensions
    buffer=io.BytesIO(); wb.save(buffer)
    return Response(buffer.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": "attachment; filename=cloud-assets.xlsx"})

@app.post("/api/import")
async def import_xlsx(request: Request):
    chunks=[]; length=0
    async for chunk in request.stream():
        length+=len(chunk)
        if length>MAX_IMPORT:
            raise HTTPException(413,"文件过大（上限 5 MiB）")
        chunks.append(chunk)
    try:
        contents=b"".join(chunks)
        with zipfile.ZipFile(io.BytesIO(contents)) as z:
            if sum(i.file_size for i in z.infolist())>50*1024*1024:
                raise ValueError("oversized expanded file")
        wb=load_workbook(io.BytesIO(contents),read_only=True,data_only=True)
        ws=wb.active
        if (ws.max_row or 0)>10001 or (ws.max_column or 0)>200:
            raise ValueError()
        rows=ws.iter_rows(values_only=True)
        headers={str(v).strip():i for i,v in enumerate(next(rows))}
        idx={k:headers[label] for label,k in COLUMNS if label in headers}
        # Common aliases from the original ledger; require unique identity, not just server name.
        for label,key in {"实例 ID":"id","实例ID":"id","云账号":"account","项目":"project","部署服务":"services"}.items():
            if key not in idx and label in headers:
                idx[key]=headers[label]
        if not {"account","region","id"}<=idx.keys():
            raise HTTPException(400,"Excel 缺少华为云账号、区域或 ID 标识列，请先导出模板")
        def val(row,k):
            return str(row[idx[k]]).strip() if k in idx and idx[k]<len(row) and row[idx[k]] is not None else ""
        updates=unmatched=0
        with db() as con:
            lookup={(a["account"],a["region"],a["id"]):a for a in all_assets(con)}
            for row in rows:
                if not any(v is not None for v in row): continue
                a=lookup.get(tuple(val(row,k) for k in ("account","region","id")))
                if not a:
                    unmatched+=1;continue
                data={k:val(row,k)[:2000 if k in ("services","note") else 500] for k in MANUAL if val(row,k)}
                if data:
                    con.execute("UPDATE assets SET "+",".join(k+"=?" for k in data)+" WHERE key=?", (*data.values(),a["key"]))
                    updates+=1
        wb.close()
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(400,"无法读取 Excel，请使用标准 xlsx 文件")
    return {"updated":updates,"unmatched":unmatched}

# V0.2.0 unified inventory, additive schema: v0.1 ECS rows and manual fields preserved.
def is_ecs_mirror(cloud):
    return cloud.get("service") == "ECS" and str(cloud.get("resource_type", "")).lower() == "cloudservers"

def all_inventory(con):
    records=[]
    retired_ecs={tuple(r) for r in con.execute("SELECT account_id,region,id FROM assets WHERE retired_at<>''")}
    for row in con.execute("SELECT i.*,a.name account_name FROM inventory i LEFT JOIN accounts a ON a.id=i.account_id WHERE i.retired_at='' ORDER BY i.key"):
        cloud=json.loads(row["cloud"]); manual=json.loads(row["manual"])
        if row["source"]=="rms":
            if not inventory.in_scope(cloud):continue
            if is_ecs_mirror(cloud) and (row["account_id"],cloud.get("region"),cloud.get("id")) in retired_ecs:continue
        records.append({**cloud,**manual,"key":row["key"],"source":row["source"],"account_id":row["account_id"],
                        "account":row["account_name"] or cloud.get("platform","自有机房"),"last_seen":row["last_seen"]})
    return records

def rms_identity(row):
    return json.dumps([row["service"],row["resource_type"],row["region"],row["cloud_project_id"],row["id"]],ensure_ascii=False,separators=(",",":"))

def merge_rms(account_id, rows):
    rows=[r for r in rows if inventory.in_scope(r)]
    incoming={rms_identity(r):r for r in rows}
    if len(incoming)!=len(rows): raise RuntimeError("duplicate RMS identity")
    # No marking an entire previous inventory missing on an unexpectedly empty scan.
    if not rows: return 0,0,0
    added=updated=missing=0
    with db() as con:
        # Scope-excluded historical rows are intentionally retained as-is,
        # not interpreted as deletions or missing cloud resources.
        old={r["identity"]:r for r in con.execute("SELECT * FROM inventory WHERE source='rms' AND account_id=?",(account_id,))
             if inventory.in_scope(json.loads(r["cloud"]))}
        for identity, item in incoming.items():
            prev=old.get(identity)
            if item.get("status") in RETIRABLE:
                if prev is not None: missing+=archive_absent(con,"inventory",prev,item["status"])
                continue
            if prev is None:
                con.execute("INSERT INTO inventory(key,source,account_id,identity,cloud,last_seen) VALUES (?,?,?,?,?,?)",(uid(),"rms",account_id,identity,json.dumps(item,ensure_ascii=False),now()))
                log_change(con,item["name"],"新增","id","",item["id"]);added+=1
            else:
                previous=json.loads(prev["cloud"])
                if item.get("detail_state")=="partial":
                    old_props=previous.get("properties") or {}
                    new_props=item.get("properties") or {}
                    retained={k:v for k,v in old_props.items() if k not in new_props}
                    if retained:
                        item={**item,"properties":{**retained,**new_props},"detail_state":"stale"}
                        for key in ("private_ip","public_ip","spec"):
                            if not item.get(key) and previous.get(key):item[key]=previous[key]
                changed=False
                retired_at=prev["retired_at"]
                if retired_at and item.get("status") not in RETIRABLE:
                    log_change(con,item["name"],"恢复","台账退役",retired_at,item["id"])
                    retired_at=""
                    changed=True
                # Avoid noisy timestamp and provider change event values.
                for field in ("name","status","private_ip","public_ip","spec","enterprise_project","provisioning","properties"):
                    if previous.get(field)!=item.get(field):
                        log_change(con,item["name"],"更新",field,previous.get(field),item.get(field));changed=True
                updated+=int(changed)
                con.execute("UPDATE inventory SET cloud=?,last_seen=?,retired_at=? WHERE key=?",(json.dumps(item,ensure_ascii=False),now(),retired_at,prev["key"]))
        for identity,prev in old.items():
            if identity not in incoming:
                missing+=archive_absent(con,"inventory",prev,"MISSING")
    return added,updated,missing

MANUAL_STATUS={"ACTIVE","SHUTOFF","MAINTENANCE","STANDBY","RETIRED","UNKNOWN"}
CATEG={"physical","compute","database","storage","network","container","middleware","security","backup","monitor","other"}
class ManualResource(BaseModel):
    name: str = Field(min_length=1,max_length=200)
    asset_tag: str = Field(min_length=1,max_length=100)
    category: str = "physical"
    resource_type: str = Field(default="物理服务器",max_length=80)
    platform: str = Field(default="自有机房",max_length=100)
    region: str = Field(default="",max_length=150)
    rack: str = Field(default="",max_length=100)
    serial: str = Field(default="",max_length=100)
    vendor: str = Field(default="",max_length=100)
    model: str = Field(default="",max_length=100)
    private_ip: str = Field(default="",max_length=200)
    public_ip: str = Field(default="",max_length=200)
    management_ip: str = Field(default="",max_length=200)
    cpu: str = Field(default="",max_length=100)
    ram: str = Field(default="",max_length=100)
    system_disk: str = Field(default="",max_length=100)
    data_disk: str = Field(default="",max_length=200)
    gpu: str = Field(default="",max_length=100)
    os: str = Field(default="",max_length=150)
    status: str = "UNKNOWN"
    purchase_date: str = Field(default="",max_length=40)
    warranty_date: str = Field(default="",max_length=40)
    project: str = Field(default="",max_length=500)
    services: str = Field(default="",max_length=2000)
    owner: str = Field(default="",max_length=500)
    environment: str = Field(default="",max_length=500)
    note: str = Field(default="",max_length=2000)

def manual_fields(p):
    data={k:str(v).strip() for k,v in p.model_dump().items()}; 
    if not data["name"] or not data["asset_tag"] or data["category"] not in CATEG or data["status"] not in MANUAL_STATUS:
        raise HTTPException(400,"请填写名称、唯一资产编号、有效分类与状态")
    if not data["platform"] or not data["resource_type"]:
        raise HTTPException(400,"请填写资产归属及类型")
    attrs={k:data[k] for k in MANUAL}
    cloud={k:v for k,v in data.items() if k not in MANUAL}
    cloud.update({"id":data["asset_tag"],"service":data["resource_type"],"spec":" / ".join(v for v in (data["model"],data["cpu"],data["ram"]) if v)})
    return cloud,attrs

def save_manual(con,p,key=None,upsert=False):
    cloud,attrs=manual_fields(p)
    tag=cloud["asset_tag"].casefold()
    existing=con.execute("SELECT * FROM inventory WHERE source='manual' AND account_id='' AND identity=?",(tag,)).fetchone()
    if upsert and existing: key=existing["key"]
    if key:
        old=con.execute("SELECT * FROM inventory WHERE key=? AND source='manual'",(key,)).fetchone()
        if not old: raise HTTPException(404,"手工资产不存在")
        if existing and existing["key"]!=key: raise HTTPException(409,"资产编号已存在")
        before=json.loads(old["cloud"])
        if before.get("manual_table_id"): raise HTTPException(409,"请通过对应 Excel 资产表编辑")
        new_status=cloud["status"]
        if before.get("status")!=new_status: log_change(con,cloud["name"],"手工状态变更","status",before.get("status"),new_status)
        con.execute("UPDATE inventory SET identity=?,cloud=?,manual=?,last_seen=? WHERE key=?",(tag,json.dumps(cloud,ensure_ascii=False),json.dumps(attrs,ensure_ascii=False),now(),key))
    else:
        if existing: raise HTTPException(409,"资产编号已存在")
        key=uid()
        con.execute("INSERT INTO inventory(key,source,account_id,identity,cloud,manual,last_seen) VALUES (?,?,?,?,?,?,?)",(key,"manual","",tag,json.dumps(cloud,ensure_ascii=False),json.dumps(attrs,ensure_ascii=False),now()))
        log_change(con,cloud["name"],"手工新增","id","",cloud["id"])
    return key

@app.post("/api/manual")
def add_manual(p: ManualResource):
    try:
        with db() as con: key=save_manual(con,p)
    except sqlite3.IntegrityError: raise HTTPException(409,"资产编号已存在")
    return {"ok":True,"key":key}

@app.put("/api/manual/{key}")
def update_manual(key:str,p:ManualResource):
    try:
        with db() as con: save_manual(con,p,key)
    except sqlite3.IntegrityError: raise HTTPException(409,"资产编号已存在")
    return {"ok":True}

@app.post("/api/manual/tables/import")
async def import_manual_tables(request:Request,header_row:int=Query(0,ge=0,le=100)):
    data=bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data)>MAX_IMPORT: raise HTTPException(413,"文件过大（上限 5 MiB）")
    pending=manual_tables.read_excel(data,header_row)
    with db() as con: return manual_tables.import_tables(con,pending,now)

@app.post("/api/manual/tables/{table_id}/rows")
def add_table_row(table_id:str,p:manual_tables.RowValues):
    with db() as con: key=manual_tables.save_row(con,table_id,p.values,now)
    return {"ok":True,"key":key}

@app.put("/api/manual/tables/{table_id}/rows/{key}")
def edit_table_row(table_id:str,key:str,p:manual_tables.RowValues):
    with db() as con: manual_tables.save_row(con,table_id,p.values,now,key)
    return {"ok":True}

@app.patch("/api/inventory/{key}")
def edit_inventory(key:str,p:Manual):
    with db() as con:
        result=con.execute("UPDATE inventory SET manual=? WHERE key=? AND source='rms' AND retired_at=''",(json.dumps(p.model_dump(),ensure_ascii=False),key))
        if result.rowcount==0: raise HTTPException(404,"云资源不存在")
    return {"ok":True}

def retire_cloud_record(key, source):
    """Retire one local missing resource without making any cloud API call."""
    if not RUN_LOCK.acquire(blocking=False):
        raise HTTPException(409,"同步任务正在运行，请完成后再处理未发现资产")
    try:
        with db() as con:
            con.execute("BEGIN IMMEDIATE")
            if source=="ecs":
                row=con.execute("SELECT * FROM assets WHERE key=? AND retired_at=''",(key,)).fetchone()
                table="assets"
            else:
                row=con.execute("SELECT * FROM inventory WHERE key=? AND source='rms' AND retired_at=''",(key,)).fetchone()
                table="inventory"
            if not row: raise HTTPException(404,"云资源不存在或已移除")
            cloud=json.loads(row["cloud"])
            if cloud.get("status") not in RETIRABLE:
                raise HTTPException(409,"仅可移除未发现或已删除的云资源，请先核对云端并同步")
            if source=="rms" and is_ecs_mirror(cloud):
                native=con.execute("SELECT key FROM assets WHERE account_id=? AND region=? AND id=?",
                                   (row["account_id"],cloud.get("region"),cloud.get("id"))).fetchone()
                if native: raise HTTPException(409,"此资源由云服务器台账管理，请在对应 ECS 记录处理")
            con.execute(f"UPDATE {table} SET retired_at=? WHERE key=?",(now(),key))
            log_change(con,cloud.get("name",key),"移除","台账退役",cloud.get("status"),
                       f"{cloud.get('id','')} / {cloud.get('private_ip','')} / {row['account_id']}")
        return {"ok":True,"message":"已移出台账，保留历史记录"}
    finally:
        RUN_LOCK.release()

@app.delete("/api/assets/{key}")
def retire_asset(key:str, request:Request):
    if request.state.user["role"]!="admin": raise HTTPException(403,"仅管理员可移除资产")
    return retire_cloud_record(key,"ecs")

@app.delete("/api/inventory/{key}")
def retire_inventory(key:str, request:Request):
    if request.state.user["role"]!="admin": raise HTTPException(403,"仅管理员可移除资产")
    return retire_cloud_record(key,"rms")

def is_anomaly(row):
    return row.get("source")!="manual" and (row.get("status") in {"ERROR","MISSING","DELETED"} or row.get("detail_state") in {"partial","stale"})

def combined(con):
    ecs=[{**a,"source":"ecs","service":"ECS","resource_type":"cloudservers","category":"compute","spec":f"{a.get('cpu') or '—'} 核 / {a.get('ram') or '—'} GiB"} for a in all_assets(con)]
    native={(a["account_id"],a["region"],a["id"]) for a in ecs}
    others=[r for r in all_inventory(con) if not (r["source"]=="rms" and r["service"]=="ECS" and r["resource_type"].lower()=="cloudservers" and (r["account_id"],r["region"],r["id"]) in native)]
    return ecs+others

INV_COLUMNS=[("来源","source"),("服务","service"),("类型","resource_type"),("分类","category"),("名称","name"),("资源ID/资产编号","id"),("云账号/归属","account"),("区域/机房","region"),("状态","status"),("规格","spec"),("私有IP","private_ip"),("公网IP","public_ip"),("资产编号","asset_tag"),("机柜","rack"),("序列号","serial"),("品牌","vendor"),("型号","model"),("带外管理IP","management_ip"),("CPU","cpu"),("内存","ram"),("系统盘","system_disk"),("数据盘","data_disk"),("GPU","gpu"),("操作系统","os"),("采购日期","purchase_date"),("质保到期","warranty_date"),("企业项目","enterprise_project"),("项目","project"),("部署服务","services"),("负责人","owner"),("环境","environment"),("备注","note"),("最近更新","last_seen")]
MANUAL_COLUMNS=[("资产编号","asset_tag"),("名称","name"),("分类","category"),("资源类型","resource_type"),("归属平台","platform"),("机房/位置","region"),("机柜","rack"),("序列号","serial"),("品牌","vendor"),("型号","model"),("私有IP","private_ip"),("公网IP","public_ip"),("带外管理IP","management_ip"),("CPU","cpu"),("内存","ram"),("系统盘","system_disk"),("数据盘","data_disk"),("GPU","gpu"),("操作系统","os"),("状态","status"),("采购日期","purchase_date"),("质保到期","warranty_date"),("项目","project"),("部署服务","services"),("负责人","owner"),("环境","environment"),("备注","note")]

CLOUD_COMMON_COLUMNS=[("资源名称","name"),("资源ID","id"),("云产品","service"),("资源类型","resource_type"),("云账号","account"),("区域","region"),("清单状态","status")]
CLOUD_METADATA_COLUMNS=[("企业项目","enterprise_project"),("归属项目","project"),("部署服务","services"),("负责人","owner"),("环境","environment"),("备注","note"),("详情来源","detail_source"),("详情状态","detail_state"),("最近更新","last_seen")]
def write_sheet(ws,columns,records):
    ws.append([label for label,k in columns])
    for r in records: ws.append([export_safe(r.get(k)) for label,k in columns])
    for c in ws[1]:
        c.fill=PatternFill("solid",fgColor="173B66");c.font=Font(color="FFFFFF",bold=True)
    for i,(label,k) in enumerate(columns,1): ws.column_dimensions[ws.cell(1,i).column_letter].width=25
    ws.freeze_panes="C2";ws.auto_filter.ref=ws.dimensions

def workbook_download(wb,filename):
    out=io.BytesIO();wb.save(out)
    return Response(out.getvalue(),media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",headers={"Content-Disposition":f"attachment; filename={filename}"})

def workbook_response(columns,records,filename,title):
    wb=Workbook();ws=wb.active;ws.title=title
    write_sheet(ws,columns,records)
    return workbook_download(wb,filename)

def product_export_columns(product,resource_type=""):
    if product=="VPC" and not resource_type:resource_type="vpcs"
    if product=="VPC" and inventory.details.key_token(resource_type)=="vpc":resource_type="vpcs"
    fields=inventory.details.product_fields(product,resource_type)
    if inventory.details.key_token(resource_type) in inventory.details.SCHEMA["subtypes"].get(product,{}):
        fields=inventory.details.product_fields(product,resource_type,table=True)
    return CLOUD_COMMON_COLUMNS+[(f["label"],"detail_"+f["key"]) for f in fields]+CLOUD_METADATA_COLUMNS

def product_export_rows(rows,product):
    fields=inventory.details.product_fields(product)
    return [{**r,**{"detail_"+f["key"]:inventory.details.display_field_value(r,product,f["key"]) for f in fields},
             "detail_source":"ECS API" if r.get("source")=="ecs" else r.get("detail_source","Config 清单"),
             "detail_state":"已采集" if r.get("source")=="ecs" else
             {"available":"已采集","limited":"接口未返回详细属性","partial":"部分详情查询失败","stale":"保留上次详情"}.get(r.get("detail_state"),"尚未同步详情")}
            for r in rows]

@app.get("/api/inventory/export")
def export_inventory(query:str="",source:str="",category:str="",service:str="",account:str="",status:str="",product:str="",region:str="",resource_type:str="",table_id:str=""):
    with db() as con:
        rows=combined(con)
        tables=manual_tables.list_tables(con) if source=="manual" else []
    if source=="manual" and table_id and table_id!="legacy":
        table=next((t for t in tables if t["id"]==table_id),None)
        if not table: raise HTTPException(404,"资产表不存在")
        wb=Workbook();ws=wb.active;ws.title=table["name"][:31]
        manual_tables.write_sheet(ws,table,sorted([r for r in rows if r.get("manual_table_id")==table_id and manual_tables.matches(r,query.strip().lower())],key=lambda r:r["manual_order"]))
        return workbook_download(wb,"manual-assets.xlsx")
    dynamic=[r for r in rows if r.get("manual_table_id")]
    if source=="manual": rows=[r for r in rows if not r.get("manual_table_id")]
    q=query.strip().lower()
    if source=="manual" and table_id=="legacy":
        cats={"physical":"物理设备","compute":"计算","database":"数据库","storage":"存储","network":"网络","container":"容器","middleware":"中间件","security":"安全","backup":"备份恢复","monitor":"监控日志","other":"其他"}
        statuses={"ACTIVE":"运行中","SHUTOFF":"已停止","MAINTENANCE":"维修中","STANDBY":"备用","RETIRED":"已退役","UNKNOWN":"未知"}
        rows=[r for r in rows if not q or q in " ".join(str((cats.get(r.get(k),r.get(k)) if k=="category" else statuses.get(r.get(k),r.get(k)) if k=="status" else r.get(k)) or "") for _,k in MANUAL_COLUMNS).lower()]
        return workbook_response(MANUAL_COLUMNS,rows,"manual-assets.xlsx","机房资产")
    rows=[r for r in rows if (not source or (source=="cloud" and r["source"]!="manual") or r["source"]==source) and (not category or r["category"]==category) and (not service or r["service"]==service) and (not product or inventory.product_key(r)==product) and (not region or r.get("region")==region) and (not resource_type or r.get("resource_type")==resource_type) and (not account or r.get("account")==account) and (not status or (is_anomaly(r) if status=="ANOMALY" else r["status"]==status)) and (not q or q in (" ".join(str(r.get(k,"")) for k in ("name","id","private_ip","public_ip","services","project","region","asset_tag","serial","account","service"))+" "+" ".join(str(v) for v in (r.get("properties") or {}).values())).lower())]
    if source=="manual":
        if not tables or table_id=="legacy":
            return workbook_response(MANUAL_COLUMNS,rows,"manual-assets.xlsx","机房资产")
        wb=Workbook();wb.remove(wb.active)
        if rows: write_sheet(wb.create_sheet("机房资产"),MANUAL_COLUMNS,rows)
        for table in tables:
            match=sorted([r for r in dynamic if r.get("manual_table_id")==table["id"] and manual_tables.matches(r,q)],key=lambda r:r["manual_order"])
            manual_tables.write_sheet(wb.create_sheet(table["name"][:31]),table,match)
        return workbook_download(wb,"manual-assets.xlsx")
    if product and source!="manual":
        return workbook_response(product_export_columns(product,resource_type),product_export_rows(rows,product),"cloud-product-assets.xlsx","云产品资产")
    # Cross-product downloads: common overview followed by one specific sheet per product.
    if source=="cloud":
        wb=Workbook();wb.active.title="全部云资源"
        write_sheet(wb.active,CLOUD_COMMON_COLUMNS+CLOUD_METADATA_COLUMNS,rows)
        for k in sorted({inventory.product_key(r) for r in rows}):
            safe_title="".join(c if c.isalnum() or c in "-_" else "_" for c in k)[:28] or "OTHER"
            ws=wb.create_sheet(safe_title)
            match=[r for r in rows if inventory.product_key(r)==k]
            write_sheet(ws,product_export_columns(k),product_export_rows(match,k))
        return workbook_download(wb,"cloud-assets.xlsx")
    return workbook_response(INV_COLUMNS,rows,"all-assets.xlsx","统一资产台账")

@app.get("/api/manual/template")
def manual_template():
    return workbook_response(MANUAL_COLUMNS,[],"manual-assets-template.xlsx","手工资产导入")

@app.post("/api/manual/import")
async def manual_import(request:Request):
    data=bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data)>MAX_IMPORT: raise HTTPException(413,"文件过大（上限 5 MiB）")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist())>50*1024*1024: raise ValueError()
        wb=load_workbook(io.BytesIO(data),read_only=True,data_only=True)
        ws=wb.active
        if (ws.max_row or 0)>10001 or (ws.max_column or 0)>200: raise ValueError()
        rows=ws.iter_rows(values_only=True)
        headers={str(v).strip():i for i,v in enumerate(next(rows)) if v is not None}
        if not {"资产编号","名称"}<=headers.keys(): raise HTTPException(400,"请使用手工资产模板，填写资产编号、名称")
        pending=[];tags=set()
        cats={"物理设备":"physical","物理服务器":"physical","计算":"compute","数据库":"database","存储":"storage","网络":"network","容器":"container","中间件":"middleware","安全":"security","备份":"backup","监控":"monitor","其他":"other"}
        statuses={"运行中":"ACTIVE","已关机":"SHUTOFF","已停止":"SHUTOFF","维修中":"MAINTENANCE","备用":"STANDBY","已退役":"RETIRED","未知":"UNKNOWN"}
        for index,row in enumerate(rows,2):
            if not any(v is not None for v in row): continue
            vals={}
            for label,k in MANUAL_COLUMNS:
                j=headers.get(label)
                if j is not None and j<len(row) and row[j] is not None: vals[k]=str(row[j]).strip()
            vals["category"]=cats.get(vals.get("category"),vals.get("category") or "physical")
            vals["status"]=statuses.get(vals.get("status"),vals.get("status") or "UNKNOWN")
            tag=vals.get("asset_tag","").casefold()
            if not tag or tag in tags: raise HTTPException(400,f"第 {index} 行资产编号为空或在导入文件中重复")
            tags.add(tag)
            try: p=ManualResource(**vals);manual_fields(p)
            except Exception: raise HTTPException(400,f"第 {index} 行格式不正确")
            pending.append(p)
        wb.close()
    except HTTPException: raise
    except Exception: raise HTTPException(400,"无法读取 Excel，请使用手工资产导入模板")
    added=updated=0
    with db() as con:
        for p in pending:
            # Import is add-only: existing asset numbers never get overwritten silently.
            existing=con.execute("SELECT key FROM inventory WHERE source='manual' AND account_id='' AND identity=?",(p.asset_tag.strip().casefold(),)).fetchone()
            if existing: updated+=1;continue
            save_manual(con,p);added+=1
    return {"added":added,"skipped":updated}


app.mount("/", StaticFiles(directory=str(Path(__file__).resolve().parent.parent/"frontend"), html=True), name="frontend")
