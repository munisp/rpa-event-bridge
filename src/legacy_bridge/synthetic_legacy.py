from __future__ import annotations

import html
import os
from datetime import datetime, timezone
from urllib.parse import parse_qs

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse


def create_synthetic_legacy() -> FastAPI:
    """Disposable legacy UI for local Playwright replay and listener validation."""
    role = os.environ.get("SYNTHETIC_ROLE", "custom")
    records = {
        "C-100": {"id": "C-100", "name": "Ada Lovelace", "status": "new", "version": 1},
        "C-200": {"id": "C-200", "name": "Grace Hopper", "status": "active", "version": 1},
    }
    app = FastAPI(title=f"Synthetic {role} legacy application", docs_url=None, redoc_url=None)

    @app.get("/health", include_in_schema=False)
    async def health():
        return {"status": "ok", "role": role}

    @app.get("/records", response_class=HTMLResponse, include_in_schema=False)
    async def records_page():
        rows = "".join(
            f'<tr class="record-row" data-record-id="{html.escape(record["id"])}" data-version="{record["version"]}">'
            f'<td class="record-id">{html.escape(record["id"])}</td>'
            f'<td class="record-name">{html.escape(record["name"])}</td>'
            f'<td class="record-status">{html.escape(record["status"])}</td>'
            f'<td><a href="/edit?id={html.escape(record["id"])}">Edit</a></td></tr>'
            for record in records.values()
        )
        return HTMLResponse(f"""<!doctype html><html><head><title>{html.escape(role)} records</title></head>
        <body><main><h1>{html.escape(role.title())} legacy records</h1><table><thead><tr><th>ID</th><th>Name</th><th>Status</th><th/></tr></thead>
        <tbody>{rows}</tbody></table></main></body></html>""")

    @app.get("/records.json", include_in_schema=False)
    async def records_json():
        return JSONResponse({"records": list(records.values())})

    @app.get("/edit", response_class=HTMLResponse, include_in_schema=False)
    async def edit(id: str):
        record = records.get(id)
        if record is None:
            return HTMLResponse("<h1>Record not found</h1>", status_code=404)
        return HTMLResponse(f"""<!doctype html><html><head><title>Edit {html.escape(id)}</title></head><body><main>
        <h1>Edit {html.escape(id)}</h1><form method="post" action="/update">
        <input type="hidden" name="id" value="{html.escape(id)}"><input type="hidden" name="version" value="{record['version']}">
        <label for="name">Name</label><input id="name" name="name" value="{html.escape(record['name'])}">
        <label for="status">Status</label><select id="status" name="status"><option>{html.escape(record['status'])}</option><option>new</option><option>active</option><option>closed</option></select>
        <button type="submit" role="button">Save</button></form></main></body></html>""")

    @app.post("/update", response_class=HTMLResponse, include_in_schema=False)
    async def update(request: Request):
        values = parse_qs((await request.body()).decode(), keep_blank_values=True)
        record_id = values.get("id", [""])[0]
        if record_id not in records:
            return HTMLResponse("<h1>Record not found</h1>", status_code=404)
        record = records[record_id]
        record.update(name=values.get("name", [""])[0], status=values.get("status", [""])[0])
        record["version"] += 1
        return HTMLResponse(f"""<!doctype html><html><body><main><h1>Saved</h1>
        <p id="confirmation">Saved {html.escape(record_id)}</p><a href="/records">Records</a></main></body></html>""")

    return app


app = create_synthetic_legacy()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000, access_log=False)
