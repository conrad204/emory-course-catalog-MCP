# Emory Atlas MCP server

Ask **Claude** about Emory course registration in plain English and get answers
from live [Atlas](https://atlas.emory.edu/) data:

- *"What 200-level math courses have open seats this fall? Who's teaching it?"*
- *"What's MATH 111 about, and what are its prerequisites?"*
- *"List every biology course with a one-line description."*

It works by wrapping Emory's (undocumented) Atlas course-search API as a local
[MCP](https://modelcontextprotocol.io) server that Claude can call.

> **Unofficial, for personal use.** It only *reads* public course data — the same
> data the Atlas website shows — and it caches and rate-limits requests to be
> gentle on Emory's servers.

## Tools

| Tool | What it answers |
|---|---|
| `list_terms` | Which terms exist; resolves "next fall" → a term code |
| `list_subjects` | Department → subject code ("math" → `MATH`) |
| `search_courses` | Sections by subject/keyword: CRN, instructor, meeting time, Open/Closed/Waitlist |
| `get_course_details` | One course in full: description, credits, prerequisites, gen-ed tags, meeting time + location, instructor + email, exact seat counts |
| `get_catalog` | Every distinct course in a department, each with its description |

## Requirements

- **Python 3.10+**
- **Claude Desktop** (macOS or Windows officially; on Linux, community builds
  put the config at `~/.config/Claude/claude_desktop_config.json`)

## Setup

```bash
git clone https://github.com/YOUR_USERNAME/reverse-api-emory.git
cd reverse-api-emory
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

## Connect it to Claude Desktop

1. Open **Settings → Developer → Edit Config** to open `claude_desktop_config.json`:
   - **macOS:** `~/Library/Application Support/Claude/claude_desktop_config.json`
   - **Windows:** `%APPDATA%\Claude\claude_desktop_config.json`
   - **Linux (community build):** `~/.config/Claude/claude_desktop_config.json`

2. Add the `emory-atlas` server (see
   [`claude_desktop_config.example.json`](claude_desktop_config.example.json)),
   using **absolute paths** to this repo. The `command` must be the venv's Python
   so the dependencies are found:

   ```json
   {
     "mcpServers": {
       "emory-atlas": {
         "command": "/absolute/path/to/reverse-api-emory/.venv/bin/python",
         "args": ["/absolute/path/to/reverse-api-emory/server.py"]
       }
     }
   }
   ```

3. **Fully quit and reopen Claude Desktop.** The `emory-atlas` tools should appear
   in the chat box.

## Try it

- *"What math courses are offered this fall, and which have open seats?"*
- *"Tell me about MATH 111 — description, prerequisites, and how many seats are left."*
- *"Who teaches Calculus II and when does it meet?"*
- *"Find courses about machine learning that are still open."*
- *"What CS courses are offered at Oxford?"*

Term defaults to the current one unless you name another (e.g. "in spring 2026").

## How it works

The whole Atlas site runs on one endpoint:

```
POST https://atlas.emory.edu/api/?page=fose&route=search    → list of sections
POST https://atlas.emory.edu/api/?page=fose&route=details   → full info for one section
```

- **No auth** — it just needs browser-like headers (`Origin`, `Referer`,
  `User-Agent`); without them the API returns an empty `202`.
- **Terms, subjects, and campuses** are parsed from the index page.
- The server resolves human terms → API codes, turns the `seats` HTML into
  structured numbers, and strips HTML from descriptions, so Claude gets clean data.

Two files:

- [`atlas_client.py`](atlas_client.py) — the reverse-API client (no MCP/Claude
  dependency; usable as a plain library)
- [`server.py`](server.py) — the MCP server (FastMCP) exposing the five tools

## Notes & limits

- Responses are cached in-memory for 15 minutes; restart Claude Desktop to refresh.
- `search_courses` gives Open/Closed/Waitlist status; use `get_course_details` for
  exact seat counts.
- If Emory changes the site, the parsing in `atlas_client.py` is what to update.
- This is local/stdio only. To use it from claude.ai in a browser, the same code
  can be served over HTTPS as a remote connector (that path needs hosting).
