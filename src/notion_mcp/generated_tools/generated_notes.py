"""Notion specifics for the common generated.py: wording, annotations, paging and the secret-returning tool."""
import base64
import json
from typing import Any

# No live account has run any generated tool.
UNTESTED = True
MAX_ITEMS = 100
MAX_STR = 4000
DROP_FIELDS = ("access_token", "refresh_token", "client_secret")
SECRET_TOOLS = frozenset(("notion_oauth_token",))
ACK_ID = frozenset((
    "notion_post_page", "notion_create_database", "notion_create_data_source", "notion_create_a_comment",
    "notion_create_file", "notion_create_view", "notion_create_meeting_note_page",
))
ACK_KEY = "id"
ADDITIVE = frozenset(("notion_patch_block_children", "notion_create_view_query", "notion_oauth_token"))
NOT_IDEMPOTENT = frozenset(("notion_patch_block_children", "notion_update_page_markdown", "notion_oauth_token",
                            "notion_agent_batch", "notion_update_agent_credit_limit"))
OVERWRITES = frozenset(("notion_cancel_session", "notion_move_page", "notion_update_page_markdown", "notion_send_file_upload"))
PAGING_PARAMS = (("page_size", "start_cursor"),)
WRITE_KWARGS = {"write": True}
READ_POST_KWARGS = {"read_only": True}
EMPTY_WRITE_UNKNOWN = True

_UNDO_TRASH = "Can be undone: restore it from the trash in Notion."
_NO_UNDO = "Cannot be undone through the API."

EFFECTS = {
    "notion_post_page": "Creates a new page (or database row). Undo: archive it with notion_patch_page (in_trash=true).",
    "notion_patch_page": "Changes the properties, icon, cover, lock or trash state of the page. Setting in_trash=true moves it to the trash; in_trash=false restores it. Property changes cannot be undone except by writing the old values back.",
    "notion_move_page": "Moves the page to a new parent. Undo: move it back.",
    "notion_update_page_markdown": "Changes the page content from markdown (insert or replace). Replaced content cannot be restored through the API.",
    "notion_update_a_block": "Overwrites the content of one block. The old content cannot be restored through the API.",
    "notion_delete_a_block": "Moves the block (and its children) to the trash. " + _UNDO_TRASH,
    "notion_patch_block_children": "Appends new blocks to a page or block. Running it twice adds the content twice. Undo: delete the added blocks.",
    "notion_update_a_data_source": "Changes the title, description or property schema of a data source. Removing a property deletes its values in every row and cannot be undone through the API.",
    "notion_create_data_source": "Creates a new data source (table) inside an existing database. Undo: trash it.",
    "notion_update_database": "Changes the title, description, icon, cover or trash state of a database. Trashing can be undone by setting in_trash=false.",
    "notion_create_database": "Creates a new database under a page. Undo: trash it.",
    "notion_create_a_comment": "Posts a visible comment on a page, block or discussion. Undo: delete it with notion_delete_a_comment.",
    "notion_update_a_comment": "Replaces the text of a comment. The old text cannot be restored through the API.",
    "notion_delete_a_comment": "Deletes the comment. " + _NO_UNDO,
    "notion_create_file": "Creates a file upload object (no content yet). Unused uploads expire by themselves.",
    "notion_send_file_upload": "Uploads file content (or one part) to a file upload. Sending the same part again replaces it.",
    "notion_complete_file_upload": "Finishes a multi-part upload; the file becomes final and can be attached to pages.",
    "notion_update_custom_block_definition": "Changes a custom block definition used by blocks in the workspace. Old values cannot be restored through the API.",
    "notion_create_view": "Creates a new view on a database. Undo: delete it with notion_delete_view.",
    "notion_update_a_view": "Changes the filters, sorts or layout of a view for everyone who uses it. Old settings cannot be restored through the API.",
    "notion_delete_view": "Deletes the view. " + _NO_UNDO,
    "notion_create_view_query": "Starts a cached query of a view; it does not change workspace content. Undo: notion_delete_view_query.",
    "notion_delete_view_query": "Deletes the cached query. Run notion_create_view_query again to get a new one.",
    "notion_create_meeting_note": "Creates a meeting-notes block. Undo: delete the block.",
    "notion_create_meeting_note_page": "Creates a full-page meeting note. Undo: trash the page.",
    "notion_update_meeting_note_page": "Links the meeting note page to a calendar event. Old link cannot be restored through the API.",
    "notion_delete_agent": "Deletes the agent. " + _NO_UNDO,
    "notion_update_agent": "Changes the agent's name, instructions or settings for everyone. Old values cannot be restored through the API.",
    "notion_update_agent_credit_limit": "Changes the credit limit of the agent. Write the old limit back to undo.",
    "notion_agent_batch": "Applies many agent operations in one call; some may delete or overwrite agents and cannot be undone through the API.",
    "notion_update_session": "Changes a session (agent conversation). Old values cannot be restored through the API.",
    "notion_cancel_session": "Stops the running session; work in progress is lost.",
    "notion_revoke_token": "Revokes the OAuth access token: every client using it stops working. Cannot be undone; the user must authorize again.",
    "notion_oauth_token": "Issues OAuth tokens; a refresh_token grant invalidates the previous refresh token. The result is returned unfiltered.",
    "notion_introspect_token": "Returns metadata of an OAuth token (active, scope, workspace); the token itself is not returned.",
}
EFFECTS_READ_NOTE = {
    "notion_get_users": "Returns workspace members with names and email addresses.",
    "notion_get_user_by_id": "Returns a person's name and email address.",
    "notion_list_comments": "Returns comment text and author ids.",
    "notion_retrieve_comment": "Returns comment text and author ids.",
    "notion_query_meeting_notes": "Returns meeting note content (may include transcripts and attendees).",
    "notion_query_agents": "Returns agent definitions including instructions.",
    "notion_get_agent": "Returns the agent definition including instructions.",
    "notion_retrieve_session": "Returns the session of an agent conversation (may contain user messages).",
    "notion_query_sessions": "Returns agent sessions (may contain user messages).",
    "notion_query_session_events": "Returns the events of an agent session (user messages and tool output).",
    "notion_introspect_token": "Returns metadata of an OAuth token (active, scope, workspace, user); never the token.",
}
EFFECTS.update({k: v for k, v in EFFECTS_READ_NOTE.items() if k not in EFFECTS})


def describe(op) -> str:
    return op["summary"]


# ---- paging -------------------------------------------------------------------------------------------------------
MAX_TEXT = 20000


def shape(op, kw, data) -> str | None:
    """Keep next_cursor usable: never drop records inside a page; say how to get a smaller page instead."""
    from .generated import MAX_CHARS, MAX_ITEMS as G_MAX_ITEMS, render  # late: generated imports this module

    if not isinstance(data, dict) or op["name"] in SECRET_TOOLS:
        return None
    md = data.get("markdown")
    if op["name"] == "notion_retrieve_page_markdown" and isinstance(md, str):
        out = {**data}
        if len(md) > MAX_TEXT:
            out.update(markdown=md[:MAX_TEXT], truncated=True,
                       note=f"Only the first {MAX_TEXT} of {len(md)} characters are shown; read the rest with notion_get_block_children (start_cursor).")
        return json.dumps(out, ensure_ascii=False, separators=(",", ":"))
    rows = data.get("results")
    if not isinstance(rows, list):
        return None
    n = min(len(rows), G_MAX_ITEMS)
    while n > 0 and len(render({**data, "results": rows[:n]})) > MAX_CHARS - 800:
        n -= 1
    if n == len(rows):
        return None
    out = {**data, "results": rows[:n]}
    if n == 0:
        out["_truncated"] = ("The first record alone is larger than the size limit, so none is shown; next_cursor skips this page. "
                             "Read that record with its own tool (e.g. notion_retrieve_a_block or notion_retrieve_a_page_property) "
                             "and repeat the call with page_size=1.")
        return render(out)
    out["_truncated"] = (f"Showing {n} of {len(rows)} records of this page; the other {len(rows) - n} are NOT shown and next_cursor skips them. "
                         f"Repeat the call with page_size={n} or less (same start_cursor) and follow next_cursor to read every record.")
    return render(out)


# ---- OAuth calls use HTTP Basic with the integration's client id/secret ---------------------------------------------
async def oauth_guard(op, kw, client):
    return None  # arguments are checked by the schema; the client builds the Basic header


def basic_header(args: dict[str, Any]) -> dict[str, str]:
    raw = f"{args.get('client_id', '')}:{args.get('client_secret', '')}".encode()
    return {"Authorization": "Basic " + base64.b64encode(raw).decode()}
