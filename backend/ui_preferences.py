"""Per-user UI preferences. Only presentation state, never authorization or secrets."""
import json
from typing import Annotated, Literal
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

Column = Literal["name","status","account","region","spec","private_ip","public_ip","os","project","services","flavor","system_disk","data_disk","gpu","id","owner","environment","note","last_seen","actions"]
View = Literal["overview","inventory","assets","manual","accounts","jobs","changes","settings","mock","denied"]
Text = Annotated[str, Field(max_length=1000)]
Page = Annotated[int, Field(ge=1, le=1_000_000)]
Width = Annotated[int, Field(ge=70, le=1400)]

class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

class Layout(StrictModel):
    cols: list[Column] = Field(min_length=2, max_length=20)
    widths: dict[Column, Width] = Field(default_factory=dict, max_length=20)

    @field_validator("cols")
    @classmethod
    def check_columns(cls, cols):
        if cols[0] != "name" or cols[-1] != "actions" or len(set(cols)) != len(cols):
            raise ValueError("invalid column order")
        return cols

    @field_validator("widths")
    @classmethod
    def check_widths(cls, widths):
        if widths.get("name", 120) < 120 or widths.get("actions", 108) < 108:
            raise ValueError("invalid column width")
        return widths

class AssetFilters(StrictModel):
    query: Text = ""
    account: Text = ""
    region: Text = ""
    project: Text = ""
    status: Text = ""

class InventoryFilters(StrictModel):
    manualTable: Text = ""
    query: Text = ""
    source: Text = ""
    category: Text = ""
    service: Text = ""
    product: Text = ""
    account: Text = ""
    region: Text = ""
    resource_type: Text = ""
    status: Text = ""
    page: Page = 1
    size: Literal[10,20,50,100] = 10

    @field_validator('page')
    @classmethod
    def temporary_page(cls, value):
        # Older clients' valid page numbers are accepted, but not persisted.
        return 1

class Route(StrictModel):
    view: View
    settingsTab: Literal["users","sync"] = "users"
    assetFilters: AssetFilters = Field(default_factory=AssetFilters)
    assetPage: Page = 1
    assetSize: Literal[8,15,25,50] = 8
    sortAsc: bool = True
    inventoryViews: dict[Literal["inventory","manual"], InventoryFilters] = Field(default_factory=dict, max_length=2)

    @field_validator("assetPage")
    @classmethod
    def temporary_asset_page(cls, value):
        return 1

class PreferenceUpdate(StrictModel):
    # A precondition, not a target selector: writes always use the session identity.
    user_id: str = Field(min_length=1,max_length=64)
    layout: Layout | None = None
    route: Route | None = None

def init(con):
    con.execute("""CREATE TABLE IF NOT EXISTS user_ui_preferences(
        user_id TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('layout','route')),
        value TEXT NOT NULL, PRIMARY KEY (user_id,kind)
    )""")

def read(con, user_id):
    result = {}
    for row in con.execute("SELECT kind,value FROM user_ui_preferences WHERE user_id=?", (user_id,)):
        try:
            model = Layout if row["kind"] == "layout" else Route
            result[row["kind"]] = model.model_validate_json(row["value"]).model_dump()
        except (ValueError, TypeError):
            # Invalid or obsolete preference must not prevent login.
            continue
    return result

def save(con, user, update):
    if user["id"] != update.user_id:
        raise HTTPException(409, "登录用户已变更，请刷新页面")
    for kind in ("layout", "route"):
        value = getattr(update,kind)
        if value is not None:
            con.execute("""INSERT INTO user_ui_preferences(user_id,kind,value) VALUES(?,?,?)
                ON CONFLICT(user_id,kind) DO UPDATE SET value=excluded.value""",
                (user["id"],kind,value.model_dump_json()))
    return read(con,user["id"])
