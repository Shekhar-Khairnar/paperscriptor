"""The editor backend. Callers use `workspace.<function>`:

- project.py: projects on disk, files, versions, listing and changes made by hand
- preview.py: read-only views of documents and data
- chat.py: chat editing, multi-file edit blocks, verified citations, live status
- build.py: compiling, layout fixes, missing-figure placeholders, SyncTeX jumps, .zip export
"""

from .build import build_zip, compile_run, fix_layout, missing_figures, sync_forward, sync_inverse, _make_placeholders
from .preview import preview_file
from .chat import (EDITOR_SYSTEM_PROMPT, apply_edits, chat, chat_status, parse_edits, stop,
                   _parse_find, _reply_text, _same_title)
from .project import (PID_RE, WorkspaceError, accept_changes, add_comment, clear_chat, compare_versions, copy_file, delete_file, doc_info,
                      outline, restore_part, update_comment, delete_project, is_text, list_files, list_projects,
                      load_state, new_file, new_folder, pdf_path, raw_path, read_file, rename_file, restore, run_dir, safe_rel,
                      save_file, save_state, set_main, summary, title_of, undo_change, upload, _busy)

__all__ = [
    "preview_file",
    "build_zip", "compile_run", "fix_layout", "missing_figures", "sync_forward", "sync_inverse", "_make_placeholders",
    "EDITOR_SYSTEM_PROMPT", "apply_edits", "chat", "chat_status", "parse_edits", "stop",
    "_parse_find", "_reply_text", "_same_title",
    "PID_RE", "WorkspaceError", "accept_changes", "add_comment", "clear_chat", "compare_versions", "copy_file", "delete_file", "doc_info",
    "outline", "restore_part", "update_comment", "delete_project", "is_text", "list_files", "list_projects",
    "load_state", "new_file", "new_folder", "pdf_path", "raw_path", "read_file", "rename_file", "restore", "run_dir", "safe_rel",
    "save_file", "save_state", "set_main", "summary", "title_of", "undo_change", "upload", "_busy",
]
