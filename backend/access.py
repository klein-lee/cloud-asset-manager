"""Session authentication and menu-scoped authorization for the self-hosted service."""
import hashlib
import hmac
import json
import re
import secrets
import time
from fastapi import HTTPException

MENU = ("overview", "inventory", "assets", "manual", "accounts", "jobs", "changes")
EDITABLE = {"inventory", "assets", "manual"}
COOKIE = "asset_session"
TTL = 12 * 3600
ROUNDS = 600_000

def password_hash(password):
    salt = secrets.token_hex(16)
    return salt + ":" + hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), ROUNDS).hex()

def verify(password, encoded):
    salt, digest = encoded.split(":", 1)
    candidate = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), ROUNDS).hex()
    return hmac.compare_digest(candidate, digest)

def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()

def valid_password(password):
    if not 12 <= len(password) <= 128 or not password.strip():
        raise HTTPException(400, "密码须为 12–128 个字符")
    return password

def valid_username(username):
    name = username.strip().lower()
    if not re.fullmatch(r"[a-z0-9_.-]{3,40}", name):
        raise HTTPException(400, "用户名为 3–40 位字母、数字、点、下划线或短横线")
    return name

def clean_permissions(perms):
    if not isinstance(perms, dict) or any(k not in MENU or v not in ("read", "write") or (v == "write" and k not in EDITABLE) for k,v in perms.items()):
        raise HTTPException(400, "权限配置无效")
    return perms

def public(row):
    return {"id":row["id"],"username":row["username"],"display_name":row["display_name"],
            "role":row["role"],"enabled":bool(row["enabled"]),"protected":bool(row["protected"]),
            "permissions":json.loads(row["permissions"]),"created_at":row["created_at"]}

def allowed(user, menu, write=False):
    if not user: return False
    if user["role"] == "admin": return True
    value=user["permissions"].get(menu)
    return value == "write" if write else value in ("read","write")

def init(con, username, password, uid, now):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS users(
        id TEXT PRIMARY KEY, username TEXT UNIQUE COLLATE NOCASE NOT NULL,
        display_name TEXT NOT NULL, password_hash TEXT NOT NULL, role TEXT NOT NULL,
        enabled INTEGER NOT NULL, protected INTEGER NOT NULL DEFAULT 0,
        permissions TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS sessions(
        token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, expires_at INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
    CREATE TABLE IF NOT EXISTS login_attempts(
        scope TEXT PRIMARY KEY, count INTEGER NOT NULL, expires_at INTEGER NOT NULL
    );
    """)
    if not con.execute("SELECT 1 FROM users LIMIT 1").fetchone():
        con.execute("INSERT INTO users VALUES (?,?,?,?,?,?,?,?,?)",
                    (uid(),valid_username(username),"运维管理员",password_hash(valid_password(password)),
                    "admin",1,1,"{}",now()))

def lookup(con, token):
    if not token or len(token)>128: return None
    row=con.execute("SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=? AND s.expires_at>? AND u.enabled=1",
                    (token_hash(token),int(time.time()))).fetchone()
    return public(row) if row else None

def login(con, username, password, ip):
    now=int(time.time())
    scopes=["ip:"+ip, "user:"+hashlib.sha256(username.strip().lower().encode()).hexdigest()]
    con.execute("DELETE FROM login_attempts WHERE expires_at<=?",(now,))
    for scope,limit in zip(scopes,(25,8)):
        row=con.execute("SELECT count FROM login_attempts WHERE scope=?",(scope,)).fetchone()
        if row and row[0]>=limit: return None,None,429
    for scope in scopes:
        con.execute("INSERT INTO login_attempts VALUES (?,1,?) ON CONFLICT(scope) DO UPDATE SET count=count+1",(scope,now+300))
    row=con.execute("SELECT * FROM users WHERE username=?",(username.strip(),)).fetchone()
    dummy="00"*16+":"+"00"*32
    valid=verify(password,row["password_hash"] if row else dummy)
    if not row or not row["enabled"] or not valid: return None,None,401
    con.execute("DELETE FROM login_attempts WHERE scope=?", (scopes[1],))
    con.execute("DELETE FROM sessions WHERE expires_at<=?",(now,))
    token=secrets.token_urlsafe(32)
    con.execute("INSERT INTO sessions VALUES (?,?,?)",(token_hash(token),row["id"],now+TTL))
    return public(row),token,200

def revoke(con, user_id):
    con.execute("DELETE FROM sessions WHERE user_id=?",(user_id,))

def route_allowed(user, path, method, query):
    if path in ("/api/state","/api/auth/me","/api/auth/logout","/api/auth/password","/api/auth/preferences"): return True
    if path.startswith("/api/mock/"):return False
    if user["role"]=="admin":return True
    if method=="DELETE" and (path.startswith("/api/assets/") or path.startswith("/api/inventory/")):return False
    if path.startswith("/api/users") or path.startswith("/api/settings") or path.startswith("/api/accounts") or path=="/api/sync":return False
    if path=="/api/export": return allowed(user,"assets")
    if path=="/api/import": return allowed(user,"assets",True)
    if path.startswith("/api/assets/"): return allowed(user,"assets",True) or allowed(user,"inventory",True)
    if path=="/api/inventory/export":
        source=query.get("source","")
        if source=="manual": return allowed(user,"manual")
        if source=="cloud": return allowed(user,"inventory")
        return False
    if path.startswith("/api/inventory/"):return allowed(user,"inventory",True)
    if path=="/api/manual/template":return allowed(user,"manual",True)
    if path=="/api/manual" or path.startswith("/api/manual/"):return allowed(user,"manual",True)
    return False
