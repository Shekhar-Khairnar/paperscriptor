"""The editor backend. Callers use `workspace.<function>`:

- project.py: projects on disk, files, versions, listing and changes made by hand
- preview.py: read-only views of documents and data
- chat.py: chat editing, multi-file edit blocks, verified citations, live status
- issues.py: what keeps the paper from being submitted (setup, LaTeX, the venue's rules), and the fixes
- live.py: figures and tables made from the results
- gaps.py: experiments the paper still needs, and a plan of the runs
- reviews.py: reviewer comments, the reply to each, and whether the reply is true
- sources.py: whether the cited papers support the sentences that cite them, and were not retracted
- build.py: compiling, missing-figure placeholders, SyncTeX jumps, .zip export
"""

from .build import build_zip, compile_run, download_zip, missing_figures, sync_forward, sync_inverse, _make_placeholders
from .issues import fix, issues as list_issues, set_guidelines, set_version, review as review_rules
from .live import options as live_options, preview as live_preview, save as live_save
from .preview import preview_file
from . import gaps, reviews, sources
from .chat import (EDITOR_SYSTEM_PROMPT, apply_edits, chat, chat_status, parse_edits, stop,
                   _parse_find, _reply_text, _same_title)
from .project import (PID_RE, WorkspaceError, accept_changes, add_comment, clear_chat, compare_versions, copy_file, delete_file, doc_info,
                      outline, restore_part, update_comment, delete_project, is_text, list_files, list_projects,
                      load_state, new_file, new_folder, pdf_path, raw_path, read_file, rename_file, restore, run_dir, safe_rel,
                      save_file, save_state, set_main, summary, title_of, undo_change, upload, _busy)

__all__ = [
    "gaps", "reviews", "sources", "preview_file", "live_options", "live_preview", "live_save",
    "build_zip", "compile_run", "download_zip", "fix", "list_issues", "review_rules", "set_guidelines", "set_version", "missing_figures", "sync_forward", "sync_inverse", "_make_placeholders",
    "EDITOR_SYSTEM_PROMPT", "apply_edits", "chat", "chat_status", "parse_edits", "stop",
    "_parse_find", "_reply_text", "_same_title",
    "PID_RE", "WorkspaceError", "accept_changes", "add_comment", "clear_chat", "compare_versions", "copy_file", "delete_file", "doc_info",
    "outline", "restore_part", "update_comment", "delete_project", "is_text", "list_files", "list_projects",
    "load_state", "new_file", "new_folder", "pdf_path", "raw_path", "read_file", "rename_file", "restore", "run_dir", "safe_rel",
    "save_file", "save_state", "set_main", "summary", "title_of", "undo_change", "upload", "_busy",
]
