"""Excel-defined manual asset tables, independent of cloud collection."""
import io
import json
import re
import uuid
import zipfile
from collections import Counter
from datetime import date, time, datetime
from fastapi import HTTPException
from openpyxl import load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.utils import get_column_letter
from pydantic import BaseModel, Field

MAX_ROWS=10000
MAX_COLS=200
MAX_CELLS=500000
MAX_CHARS=10000000

def init(con):
    con.execute("""CREATE TABLE IF NOT EXISTS manual_tables (
        id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, sheet_name TEXT NOT NULL,
        headers TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(sheet_name,headers)
    )""")

def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",",":"))

def list_tables(con):
    return [{**dict(r),"headers":json.loads(r["headers"])} for r in con.execute("SELECT * FROM manual_tables ORDER BY created_at,id")]

def get_table(con, table_id):
    r=con.execute("SELECT * FROM manual_tables WHERE id=?", (table_id,)).fetchone()
    if not r: raise HTTPException(404,"资产表不存在")
    return {**dict(r),"headers":json.loads(r["headers"])}

def cell_text(cell):
    value=cell.value
    if value is None: return ""
    if isinstance(value,(date,time,datetime)): return value.isoformat(sep=" ") if isinstance(value,datetime) else value.isoformat()
    if isinstance(value,int) and not isinstance(value,bool) and re.fullmatch(r"0+",getattr(cell,"number_format","") or ""):
        return str(value).zfill(len(cell.number_format))
    return str(value)

def read_excel(data, header_row=0):
    """Validate whole workbook before writing anything. Formulas are literal text."""
    pending=[]; count=0; cells=0; chars=0
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist())>50*1024*1024: raise ValueError()
        wb=load_workbook(io.BytesIO(data),read_only=True,data_only=False,keep_links=False)
        try:
            sheets=[s for s in wb.worksheets if s.sheet_state=="visible"]
            if len(sheets)>30: raise HTTPException(400,"最多导入 30 张可见工作表")
            for ws in sheets:
                if (ws.max_row or 0)>MAX_ROWS+100 or (ws.max_column or 0)>MAX_COLS:
                    raise HTTPException(400,"每张表最多 200 列、10000 条数据")
                # Some writers omit worksheet dimensions; stream with explicit resource bounds.
                headers=None; rows=[]; width=0; has_content=False
                for index, row in enumerate(ws.iter_rows(),1):
                    cells+=len(row)
                    if index>MAX_ROWS+100 or len(row)>MAX_COLS or cells>MAX_CELLS:
                        raise HTTPException(400,"Excel 数据量过大")
                    values=[cell_text(c) for c in row]
                    chars+=sum(map(len,values))
                    if chars>MAX_CHARS: raise HTTPException(400,"Excel 文本量过大")
                    if any(len(v)>32767 for v in values): raise HTTPException(400,"单元格内容过长")
                    while values and values[-1]=="": values.pop()
                    has_content=has_content or bool(values)
                    if headers is None:
                        if header_row and index!=header_row: continue
                        if not any(v.strip() for v in values):
                            if header_row: raise HTTPException(400,"指定表头行为空："+ws.title)
                            continue
                        headers=values; width=len(values)
                    elif any(v!="" for v in values):
                        rows.append(values);width=max(width,len(values));count+=1
                        if count>MAX_ROWS: raise HTTPException(400,"单次最多导入 10000 条数据")
                if headers is None:
                    if header_row and has_content:
                        raise HTTPException(400,"无法获取表头："+ws.title)
                    continue
                headers=(headers+[""]*width)[:width]
                headers=[v if v.strip() else f"列{i+1}" for i,v in enumerate(headers)]
                pending.append((ws.title,headers,[r+[""]*(width-len(r)) for r in rows]))
        finally: wb.close()
    except HTTPException: raise
    except Exception: raise HTTPException(400,"无法读取 Excel，请使用标准 .xlsx 文件")
    if not pending: raise HTTPException(400,"未找到有效表头")
    return pending

def records(con, table_id):
    rows=[]
    for r in con.execute("SELECT * FROM inventory WHERE source='manual' AND account_id=''"):
        cloud=json.loads(r["cloud"])
        if cloud.get("manual_table_id")==table_id:
            rows.append({**cloud,"key":r["key"]})
    return sorted(rows,key=lambda r:r["manual_order"])

def table_for(con,sheet,headers,now):
    encoded=dumps(headers)
    old=con.execute("SELECT * FROM manual_tables WHERE sheet_name=? AND headers=?",(sheet,encoded)).fetchone()
    if old: return {**dict(old),"headers":headers}
    name=sheet; n=2
    while con.execute("SELECT 1 FROM manual_tables WHERE name=?",(name,)).fetchone():
        name=f"{sheet}（{n}）";n+=1
    table={"id":uuid.uuid4().hex,"name":name,"sheet_name":sheet,"headers":headers,"created_at":now()}
    con.execute("INSERT INTO manual_tables VALUES (?,?,?,?,?)",(table["id"],name,sheet,encoded,table["created_at"]))
    return table

class RowValues(BaseModel):
    values:list[str]=Field(max_length=MAX_COLS)

def make_cloud(table, values, key, order):
    fields={h.strip().casefold():v for h,v in zip(table["headers"],values)}
    def pick(*names):
        return next((fields[x.casefold()] for x in names if fields.get(x.casefold())), "")
    return {"id":key,"name":pick("名称","资产名称","设备名称","主机名","服务器名称","name","hostname") or next((v for v in values if v),key),
            "asset_tag":pick("资产编号","编号","资产编码"),"category":"physical",
            "service":table["name"],"resource_type":table["name"],"platform":"自有机房",
            "region":pick("机房","位置","区域"),"status":"UNKNOWN","private_ip":pick("IP","IP地址","IP 地址","内网IP","私网IP","管理IP"),
            "manual_table_id":table["id"],"manual_values":values,"manual_order":order}

def insert_row(con, table, values, order, now):
    key=uuid.uuid4().hex;cloud=make_cloud(table,values,key,order)
    con.execute("INSERT INTO inventory(key,source,account_id,identity,cloud,manual,last_seen) VALUES (?,?,?,?,?,?,?)",
                (key,"manual","","excel:"+key,dumps(cloud),"{}",now()))
    return key

def import_tables(con,pending,now):
    # Serialize imports and manual edits so order and deduplication are consistent.
    con.execute("BEGIN IMMEDIATE")
    added=skipped=0; tables=[]
    for sheet,headers,rows in pending:
        table=table_for(con,sheet,headers,now); tables.append(table)
        existing=records(con,table["id"])
        seen=Counter(tuple(r["manual_values"]) for r in existing)
        order=max((r["manual_order"] for r in existing),default=0)
        for values in rows:
            signature=tuple(values)
            if seen[signature]>0:
                seen[signature]-=1;skipped+=1;continue
            order+=1;insert_row(con,table,values,order,now)
            added+=1
    return {"added":added,"skipped":skipped,"tables":tables}

def save_row(con,table_id,values,now,key=None):
    con.execute("BEGIN IMMEDIATE")
    table=get_table(con,table_id)
    if len(values)!=len(table["headers"]) or not any(v!="" for v in values) or any(len(v)>32767 or ILLEGAL_CHARACTERS_RE.search(v) for v in values):
        raise HTTPException(400,"请按表头填写有效数据")
    existing=records(con,table_id)
    if key:
        old=next((r for r in existing if r["key"]==key),None)
        if not old: raise HTTPException(404,"资产不存在")
        con.execute("UPDATE inventory SET cloud=?,last_seen=? WHERE key=?",(dumps(make_cloud(table,values,key,old["manual_order"])),now(),key))
    else:
        key=insert_row(con,table,values,max((r["manual_order"] for r in existing),default=0)+1,now)
    return key

def matches(row, query):
    return not query or query in " ".join(row.get("manual_values",[])).lower()

def write_sheet(ws,table,rows):
    # Force strings, including =HYPERLINK(...), instead of executing imported formulas.
    for i,values in enumerate([table["headers"]]+[r["manual_values"] for r in rows],1):
        for j,value in enumerate(values,1):
            cell=ws.cell(i,j,value);cell.data_type="s"
            if i==1:
                cell.fill=PatternFill("solid",fgColor="173B66");cell.font=Font(color="FFFFFF",bold=True)
    for i in range(1,len(table["headers"])+1):ws.column_dimensions[get_column_letter(i)].width=24
    ws.freeze_panes="A2";ws.auto_filter.ref=ws.dimensions
