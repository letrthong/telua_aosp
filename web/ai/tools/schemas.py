"""OpenAI/Anthropic-compatible JSON tool schemas for Telua AI Agent.

Extracted from ``web/ai/agent_tools.py``.
"""

TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "run_tel",
            "description": "Run a tel / telua / adb / git status command (e.g. 'tel b -y', 'tel t', 'tel dump battery', 'adb devices', 'git status'). NEVER use run_tel to search source code (grep -r/-rn/-rln, find, rg, git grep are BLOCKED because AOSP trees can be 1TB+) — ALWAYS use `search_knowledge` (VectorDB) first to find symbols/files/methods! For `tel b` (build) and `tel t` (test), pass `cwd` as the target project directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "cmd": {"type": "string", "description": "The command line to run"},
                    "cwd": {"type": "string", "description": "Optional working directory (required when building/testing inside a specific AOSP module directory)"}
                },
                "required": ["cmd"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_aosp_project_info",
            "description": "Read the active AOSP tab configuration (ACTIVE_PROJECT, AOSP_ROOT_DIR, lunch target, module name/type, source path, APK/binary output, device deploy path, available profiles, and exact tel build/deploy commands).",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_knowledge",
            "description": "Search sharded VectorDB knowledge base for indexed documentation, source code, troubleshooting guides, or training data. Supports filtering by project, single aosp_version, or multiple aosp_versions (e.g. ['a12', 'a14', 'a16']) to compare Android versions side-by-side in a single call.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "The search keywords or question to look up"},
                    "n_results": {"type": "integer", "description": "Number of results to return (or per version when aosp_versions is used; default 4)"},
                    "project": {"type": "string", "description": "Optional project filter (e.g. 'aosp_aaos', 'code_skill', 'work_experience', 'car_ivi'). Searching 'aosp_aaos' automatically includes top relevant lessons from 'work_experience' if available."},
                    "aosp_version": {"type": "string", "description": "Optional single AOSP version filter (e.g. 'a12', 'a14', 'a16')"},
                    "aosp_versions": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional list of AOSP versions to query & compare side-by-side in one call (e.g. ['a12', 'a14', 'a16'])"
                    },
                    "source_id": {"type": "string", "description": "Optional knowledge source ID filter"}
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_code_graph",
            "description": "Query the pre-built SQLite Code Graph (callers, callees, inheritance/AIDL implementations, and definitions) for a class or method symbol in 1 fast call instead of multiple grep rounds.",
            "parameters": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Class, interface, AIDL, or method/function name (e.g. 'CarAudioService', 'onAudioFocusChange', 'diff_dumpsys')"},
                    "direction": {"type": "string", "enum": ["both", "callers", "callees"], "description": "Graph traversal direction (default 'both')"},
                    "depth": {"type": "integer", "description": "Multi-hop depth 1..3 (default 2)"},
                    "project": {"type": "string", "description": "Optional project shard filter"},
                    "aosp_version": {"type": "string", "description": "Optional AOSP version filter"},
                    "file_hint": {"type": "string", "description": "Optional filename/path substring to prioritize"},
                    "mermaid_kind": {
                        "type": "string",
                        "enum": ["", "class", "sequence", "flowchart", "all"],
                        "description": "Optional: append ready-to-use ground-truth Mermaid diagram(s) ('class', 'sequence', 'flowchart', or 'all') derived directly from the Code Graph — ideal for Spec-Kit plan.md and architecture docs."
                    }
                },
                "required": ["symbol"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_training_knowledge",
            "description": "Persist verified bugfix lessons, review pitfalls, architectural decisions, or troubleshooting notes to VectorDB (defaults to project='work_experience' shard so the AI Agent automatically recalls them in future tasks).",
            "parameters": {
                "type": "object",
                "properties": {
                    "content": {"type": "string", "description": "The detailed lesson learned, symptom -> root cause -> fix, code snippet, or architectural note to persist"},
                    "topic": {"type": "string", "description": "Short topic label (e.g. 'car_audio_deadlock', 'selinux_avc', 'aosp_build', 'gerrit_pitfall')"},
                    "source": {"type": "string", "description": "Source reference, document path or author"},
                    "project": {"type": "string", "description": "Target project shard (default 'work_experience'; can also be 'code_skill' or 'aosp_aaos')"}
                },
                "required": ["content", "topic"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_telua_skill",
            "description": "Fetch a specific Telua coding rule, skill, or template (e.g. 'method_length_and_file_structure_rule.md', 'naming_rule.md', 'singleton_thread_safety_rule.md', 'thread_safety_concurrency_rule.md', 'unit_testability_rule.md', 'SingletonTemplate.java', 'BinderServiceTemplate.java', 'double-promotion.skill') by exact name, relative path, or topic keyword.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string", "description": "Rule/skill filename, relative path, or topic keyword (e.g. 'method_length_and_file_structure_rule.md', 'singleton_thread_safety_rule.md', 'SingletonTemplate.java', 'clean code')"}},
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_telua_skills",
            "description": "List ALL Telua coding rules (Java_Android/rules/*), reference templates (Java_Android/examples/*), and Claude Code Java skills without truncation. Filter by category='rules' or category='examples', source='telua_skill', or keyword.",
            "parameters": {
                "type": "object",
                "properties": {
                    "source": {"type": "string", "description": "Optional source filter: 'telua_skill' or 'claude_code_java'"},
                    "category": {"type": "string", "description": "Optional category filter: 'rules', 'examples', 'design', 'tasks', 'concurrency-review', 'spring-boot-patterns', 'security-audit', etc."},
                    "keyword": {"type": "string", "description": "Optional keyword filter across skill/rule names and summaries (e.g. 'singleton', 'handler', 'thread')"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a source code or text file in the workspace. Supports 3 modes: (1) outline=True to view all classes and methods with line numbers, (2) method='name' to extract a complete function body with class context, or (3) start_line/end_line range reading with automatic function boundary snapping.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path, e.g. src/MyService.java"},
                    "outline": {"type": "boolean", "description": "If true, returns a high-level symbol outline (classes, methods, line ranges) instead of reading full text. Use first on files > 150 lines."},
                    "method": {"type": "string", "description": "Optional name of a specific method or function to extract completely with its enclosing class context."},
                    "start_line": {"type": "integer", "description": "1-based line number to start reading from (default 1)"},
                    "end_line": {"type": "integer", "description": "1-based line number to end reading (default start_line + 150)"},
                    "max_lines": {"type": "integer", "description": "Maximum lines to read in one call (default 150, up to 500)"}
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Write or create a code, configuration, or Sphinx .rst documentation file in the workspace, Active_Docs_Dir, or configured AOSP_ROOT_DIR.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Relative path inside the workspace (e.g. 'src/MyService.java') OR exact path inside Active_Docs_Dir (e.g. '<Active_Docs_Dir>/review/cl_123.rst' or 'review/cl_123.rst'). NEVER prepend 'docs/' to an absolute path."
                    },
                    "content": {"type": "string", "description": "The full text content to write into the file"}
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": "Edit an existing file in the workspace, Active_Docs_Dir, or AOSP_ROOT_DIR by replacing an exact target snippet with new replacement text.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Relative path inside the workspace OR exact path inside Active_Docs_Dir (NEVER prepend 'docs/' to an absolute path)."
                    },
                    "target": {"type": "string", "description": "Exact text or code snippet in the file to be replaced"},
                    "replacement": {"type": "string", "description": "New replacement text or code snippet"}
                },
                "required": ["path", "target", "replacement"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_sphinx_templates",
            "description": "Inspect supported Sphinx RST templates, PlantUML (.. uml::) sequence/block diagrams, Mermaid (.. mermaid::) diagrams, and rules from sphinx/templates/. Call this before generating or editing .rst docs or UML/Mermaid diagrams.",
            "parameters": {
                "type": "object",
                "properties": {
                    "template": {
                        "type": "string",
                        "description": "Optional template pack filter: 'architecture', 'basic', 'api', 'minimal', or '' for all (default '')."
                    },
                    "kind": {
                        "type": "string",
                        "description": "Diagram/block kind filter: 'all', 'uml', 'sequence', 'block', 'mermaid', 'class', 'state', 'table', 'admonition' (default 'all')."
                    },
                    "max_examples": {
                        "type": "integer",
                        "description": "Max live examples to return from sphinx/templates (default 8, max 50)."
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List a directory inside the toolkit workspace.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Relative directory path"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "grep_search",
            "description": "Fast text or regex search across files in the workspace or any configured knowledge source directory. Returns matching 'file:line: content' lines. Use to find symbol definitions, callers, constants, or log tags before reading full files.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Exact text or regex pattern to search for"},
                    "path": {"type": "string", "description": "Directory or file path to search (relative to workspace or inside a configured source; default '.')"},
                    "is_regex": {"type": "boolean", "description": "Treat query as a regular expression (default false)"},
                    "case_sensitive": {"type": "boolean", "description": "Case-sensitive match (default true)"},
                    "include": {"type": "string", "description": "Optional filename glob filter (e.g. '*.java', '*.py', '*.aidl')"},
                    "max_results": {"type": "integer", "description": "Maximum matching lines to return (default 50, max 200)"}
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_file_git_history",
            "description": "View git commit history (hash, author, date, subject) of a specific file to understand previous modifications and regressions.",
            "parameters": {
                "type": "object",
                "properties": {
                    "filepath": {"type": "string", "description": "Relative file path inside the workspace (e.g. 'web/ai/telua_web_ai.py')"},
                    "limit": {"type": "integer", "description": "Maximum number of commits to list (default 10, max 30)"}
                },
                "required": ["filepath"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_commit_diff",
            "description": "View details of lines added/deleted in a specific git commit (git show with diff and stat).",
            "parameters": {
                "type": "object",
                "properties": {
                    "commit_hash": {"type": "string", "description": "Commit hash or reference (e.g. 'a1b2c3d' or 'HEAD~1')"},
                    "filepath": {"type": "string", "description": "Optional file path filter to see only changes to this file in the commit"}
                },
                "required": ["commit_hash"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_github_issue",
            "description": "Create an Issue on GitHub repository (e.g. when bugs, crashes, or regressions are detected during code analysis or build).",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Issue title (e.g. '[AI-Bug] NullPointerException in CoreService')"},
                    "body": {"type": "string", "description": "Detailed markdown description of the bug, AST context, stack trace, and proposed fix"},
                    "labels": {"type": "array", "items": {"type": "string"}, "description": "Optional list of labels (e.g. ['bug', 'aosp', 'ai-detected'])"},
                    "repo": {"type": "string", "description": "Optional 'owner/repo' target (defaults to repository inferred from git remote origin)"}
                },
                "required": ["title", "body"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_git_fix_branch",
            "description": "Create a new git fix/feature branch, automatically stage and commit changes, and optionally push to private remote repository.",
            "parameters": {
                "type": "object",
                "properties": {
                    "branch_name": {"type": "string", "description": "Name of the new branch (e.g. 'fix/service-null-pointer' or 'feature/hal-property')"},
                    "commit_msg": {"type": "string", "description": "Conventional commit message (e.g. 'fix(service): handle NullPointerException in CoreService')"},
                    "push": {"type": "boolean", "description": "Whether to push the branch to remote repository (default true)"},
                    "remote": {"type": "string", "description": "Remote name (default 'origin')"}
                },
                "required": ["branch_name", "commit_msg"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_tasks",
            "description": "List tasks from the Tasks tab (Current Tasks and/or Gerrit Review Tasks, plus archives) to check Today's plan, current 1-2w sprint, 3-month roadmap, or team review tickets.",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "description": "Optional sub-tab filter: 'current', 'review' (Gerrit/team review tickets), or 'all' (default)"},
                    "horizon": {"type": "string", "description": "Filter scope: 'current' (default: today + 1-2w sprint), 'today', 'sprint_2w', 'quarter_3m', or 'all'"},
                    "status": {"type": "string", "description": "Optional status filter: 'todo', 'in_progress', 'blocked', 'done'"},
                    "year": {"type": "string", "description": "Optional year filter for archive/summary (e.g. '2026')"},
                    "month": {"type": "string", "description": "Optional month filter for archive/summary (e.g. '2026-11')"},
                    "today_only": {"type": "boolean", "description": "If true, only return tasks pinned to Today"},
                    "include_done": {"type": "boolean", "description": "Whether to include completed tasks (default true)"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_task",
            "description": "Create a new task in Current Tasks OR a team Gerrit review ticket in Review Tasks (set category='review' and optional gerrit_change_id/gerrit_url/review_owner/review_doc_path; deduplicated automatically by gerrit_change_id).",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Concise, actionable task or review ticket title (e.g. 'CL 123456: Fix CoreService state handling')"},
                    "category": {"type": "string", "description": "'current' (default) or 'review' (places ticket in Review Tasks sub-tab)"},
                    "horizon": {"type": "string", "description": "'today', 'sprint_2w' (1-2 weeks, default), or 'quarter_3m' (3-month roadmap)"},
                    "is_today": {"type": "boolean", "description": "Pin this task to Today's focus list"},
                    "priority": {"type": "string", "description": "'high', 'medium' (default), or 'low'"},
                    "progress": {"type": "integer", "description": "Initial completion percentage 0-100 (default 0)"},
                    "status": {"type": "string", "description": "'todo' (default), 'in_progress', 'blocked', or 'done'"},
                    "due_date": {"type": "string", "description": "Optional due date (YYYY-MM-DD)"},
                    "project": {"type": "string", "description": "Optional project/module tag or Gerrit repo (e.g. 'aosp_aaos', 'platform/packages/apps/Car')"},
                    "notes": {"type": "string", "description": "Optional implementation/review notes or checklist"},
                    "gerrit_change_id": {"type": "string", "description": "Gerrit CL number (e.g. '123456') or Change-Id (auto-sets category='review')"},
                    "gerrit_url": {"type": "string", "description": "Direct HTTPS link to the Gerrit CL"},
                    "gerrit_branch": {"type": "string", "description": "Gerrit target branch"},
                    "review_owner": {"type": "string", "description": "CL author / owner name"},
                    "review_status": {"type": "string", "description": "'pending' (default), 'reviewing', 'changes_requested', or 'approved'"},
                    "review_doc_path": {"type": "string", "description": "Optional path to generated Sphinx .rst review document"}
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_task",
            "description": "Update an existing task or review ticket (progress, status, review_status, review_doc_path, notes, or AI comment).",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "Task ID from list_tasks (e.g. 'tsk_a1b2c3d4')"},
                    "category": {"type": "string", "description": "'current' or 'review'"},
                    "status": {"type": "string", "description": "'todo', 'in_progress', 'blocked', or 'done'"},
                    "progress": {"type": "integer", "description": "Completion percentage 0-100"},
                    "is_today": {"type": "boolean", "description": "Pin/unpin task for Today"},
                    "horizon": {"type": "string", "description": "'today', 'sprint_2w', or 'quarter_3m'"},
                    "priority": {"type": "string", "description": "'high', 'medium', or 'low'"},
                    "due_date": {"type": "string", "description": "Due date (YYYY-MM-DD)"},
                    "notes": {"type": "string", "description": "Updated notes"},
                    "review_status": {"type": "string", "description": "For review tickets: 'pending', 'reviewing', 'changes_requested', or 'approved'"},
                    "review_doc_path": {"type": "string", "description": "Path to generated .rst review doc inside Active_Docs_Dir (e.g. '<Active_Docs_Dir>/review/cl_123456.rst')"},
                    "gerrit_url": {"type": "string", "description": "Updated Gerrit CL URL"},
                    "comment": {"type": "string", "description": "Optional progress/review summary comment to log on this task (recorded as author='ai')"}
                },
                "required": ["task_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_task_comment",
            "description": "Add a comment / progress log entry to an existing task in the Tasks tab (automatically recorded as comment by AI).",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "Task ID from list_tasks (e.g. 'tsk_a1b2c3d4')"},
                    "comment": {"type": "string", "description": "Comment text (findings, build result, blocker, next step)"}
                },
                "required": ["task_id", "comment"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_telegram_notify",
            "description": "Send a Telegram notification message to the user using the Telegram Bot configured in AI Config -> Notify (useful for alerting on build/test errors or long task completion).",
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "Notification text to send to Telegram"}
                },
                "required": ["message"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_telegram_messages",
            "description": "Read recent incoming messages sent by the user to the configured Telegram Bot (strictly filtered to the authorized Chat ID).",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Maximum number of recent messages to fetch (default 10, max 30)"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_emails",
            "description": "Read or search recent emails from the configured Gmail (or corporate Outlook once enabled) in AI Config -> Email. Useful for summarizing inbox updates or extracting action items into Tasks.",
            "parameters": {
                "type": "object",
                "properties": {
                    "provider": {"type": "string", "description": "Email provider: 'gmail' (default) or 'outlook'"},
                    "limit": {"type": "integer", "description": "Max number of recent emails to fetch (default 10, max 25)"},
                    "unread_only": {"type": "boolean", "description": "If true, fetch only unread emails"},
                    "query": {"type": "string", "description": "Optional search keyword or Gmail query (e.g. 'from:boss', 'AOSP', 'newer_than:2d')"},
                    "folder": {"type": "string", "description": "Optional mailbox folder (default: INBOX)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_email",
            "description": "Send an email via the configured Gmail (requires 'Allow AI to send emails' enabled in AI Config -> Email; respects Safe Mode redaction).",
            "parameters": {
                "type": "object",
                "properties": {
                    "to": {"type": "string", "description": "Recipient email address (defaults to your own configured Gmail address if omitted)"},
                    "subject": {"type": "string", "description": "Email subject line"},
                    "body": {"type": "string", "description": "Email body text"},
                    "provider": {"type": "string", "description": "Email provider: 'gmail' (default) or 'outlook'"},
                },
                "required": ["subject", "body"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_teams_messages",
            "description": "Read recent Microsoft Teams chats or messages from a specific Teams chat via Microsoft Graph API (configured in AI Config -> Notify -> MS Teams).",
            "parameters": {
                "type": "object",
                "properties": {
                    "chat_id": {"type": "string", "description": "Optional Teams chat ID (if omitted, uses default_chat_id or lists recent chats)"},
                    "limit": {"type": "integer", "description": "Max number of chats/messages to fetch (default 10, max 25)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_teams_message",
            "description": "Send a notification or message to Microsoft Teams via Incoming Webhook / Workflow URL or Microsoft Graph API chat (requires 'Allow AI to send Teams messages' enabled; respects Safe Mode).",
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "Message text to send to MS Teams"},
                    "title": {"type": "string", "description": "Optional card title when sending via Webhook"},
                    "chat_id": {"type": "string", "description": "Optional Teams chat ID to send via Graph API instead of Webhook"},
                },
                "required": ["message"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_calendar_events",
            "description": "Read upcoming Teams / Outlook Calendar meetings for today or the next N days (requires Microsoft Graph Token with Calendars.Read or Outlook Desktop COM).",
            "parameters": {
                "type": "object",
                "properties": {
                    "days": {"type": "integer", "description": "Number of days ahead to fetch (1 = today only, default 7, max 30)"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gerrit_list_changes",
            "description": "List or search Gerrit CLs via HTTPS REST API (configured in AI Config -> MCP & Knowledge -> Gerrit HTTPS). Examples: 'status:open owner:self', 'reviewer:self status:open', 'project:platform/packages/apps/Car/OemService'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Gerrit search query (default: 'status:open owner:self')"},
                    "limit": {"type": "integer", "description": "Max CLs to return (default 15, max 30)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gerrit_get_change_detail",
            "description": "Inspect a specific Gerrit CL: changed files, Code-Review/Verified labels, and inline reviewer comments (including unresolved comments).",
            "parameters": {
                "type": "object",
                "properties": {
                    "change_id": {"type": "string", "description": "Gerrit CL number (e.g. '123456') or Change-Id"},
                },
                "required": ["change_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gerrit_get_change_diff",
            "description": "Fetch unified code diff (Before/After lines with line numbers) for a Gerrit CL directly over HTTPS — cached as plain multi-line .diff under ai_agent/data/gerrit_cache/. Prefer passing file_path for large CLs, or paginate with start_line/max_lines.",
            "parameters": {
                "type": "object",
                "properties": {
                    "change_id": {"type": "string", "description": "Gerrit CL number (e.g. '123456') or Change-Id"},
                    "file_path": {"type": "string", "description": "Optional specific file path from gerrit_get_change_detail (recommended for large CLs)"},
                    "context_lines": {"type": "integer", "description": "Unchanged context lines around each hunk (default 8, max 30)"},
                    "start_line": {"type": "integer", "description": "1-based start line for paginating large cached diffs (default 1)"},
                    "max_lines": {"type": "integer", "description": "Max diff lines to return per call (default 400, max 800)"},
                },
                "required": ["change_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gerrit_get_file_content",
            "description": "Read full file content (with line numbers) directly from Gerrit over HTTPS — NO local checkout needed! Use with change_id (to see the full class/file around a CL diff, or parent=true for before-change) OR with project + branch (to inspect related unmodified files/headers in the same Gerrit repo).",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string", "description": "Repository-relative file path (e.g. 'src/com/example/service/CoreService.java')"},
                    "change_id": {"type": "string", "description": "Gerrit CL number or Change-Id (reads file at CL current patchset)"},
                    "project": {"type": "string", "description": "Gerrit project name (used with branch when reading an unmodified related file)"},
                    "branch": {"type": "string", "description": "Branch name (used with project when reading an unmodified related file)"},
                    "parent": {"type": "boolean", "description": "If true (with change_id), read the file version BEFORE the CL change"},
                    "start_line": {"type": "integer", "description": "1-based start line (default 1)"},
                    "end_line": {"type": "integer", "description": "1-based end line (default 200, max 250 lines per call)"},
                },
                "required": ["file_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_confluence",
            "description": "Search the internal Confluence corporate wiki via live CQL REST API (configured in AI Config -> MCP & Knowledge -> Confluence). Use for internal design docs, requirement specs, team guides, and troubleshooting notes that are not in the local knowledge base. Returns page titles, space keys and page ids.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search keywords or question (e.g. 'CoreService session request', 'AOSP bring up')"},
                    "limit": {"type": "integer", "description": "Max pages to return (default 10, max 25)"},
                    "cql": {"type": "string", "description": "Optional extra CQL filter (e.g. 'space=DOC', 'label=platform')"}
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_confluence_page",
            "description": "Read the full content of one internal Confluence page as markdown (converted from storage XHTML). Use search_confluence first to find the page id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "page_id": {"type": "string", "description": "Confluence page id (numeric, from search_confluence results)"}
                },
                "required": ["page_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "bi_get_active_data",
            "description": "Read the active BI Studio dataset summary (columns, numeric sum/avg/min/max, top categories, sample rows, and existing charts) when the user has enabled '🤖 AI Analyze' in the BI Studio tab.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "bi_add_chart",
            "description": "Create and add a new chart to the BI Studio dashboard (without modifying or deleting existing manual charts). Always call bi_get_active_data first to verify exact column names.",
            "parameters": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "description": "Chart type: 'combo' (Bar + Line dual Y-axis), 'grouped_bar' (compare A vs B side-by-side), 'bar', 'hbar', 'line', 'pie', or 'table'"},
                    "title": {"type": "string", "description": "Chart title"},
                    "x": {"type": "string", "description": "Exact X-axis / category column name (required for non-table charts)"},
                    "y": {"type": "string", "description": "Exact Y-axis / numeric value column name"},
                    "y2": {"type": "string", "description": "Optional second Y column for right-axis Line in 'combo' charts"},
                    "series": {"type": "string", "description": "Optional grouping/comparison column (e.g. Region A vs B) for 'grouped_bar', 'combo', 'bar', or multi-series 'line'"},
                    "agg": {"type": "string", "description": "Aggregation: 'sum' (default), 'avg', 'count', 'distinct', 'min', or 'max'"},
                    "limit": {"type": "integer", "description": "Row limit for 'table' visual (default 15)"},
                },
                "required": ["type", "title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "vscode_get_active_file",
            "description": "Inspect the currently active file open in the Visual Code tab, including its exact path, language, cursor line, highlighted/selected code, open tabs, and live code snippet. Call this whenever the user asks about the file or code they currently have open.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rtc_list_work_items",
            "description": "Query IBM RTC (Rational Team Concert / EWM) work items (tasks, defects, stories) via OSLC REST API (configured in AI Config -> MCP & Knowledge -> IBM RTC).",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Optional OSLC where filter (e.g. 'oslc_cm:closed=false', default uses configured query)"},
                    "project_area": {"type": "string", "description": "Optional RTC Project Area UUID"},
                    "limit": {"type": "integer", "description": "Max work items to return (default 15, max 50)"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rtc_get_work_item",
            "description": "Fetch full details (title, type, status, priority, owner, description, URL, and recent comments) for a specific IBM RTC Work Item by numeric ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "work_item_id": {"type": "string", "description": "Numeric IBM RTC Work Item ID (e.g. '12345')"}
                },
                "required": ["work_item_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rtc_get_comments",
            "description": "Fetch discussion comments from an IBM RTC Work Item via OSLC-CM (/oslc/workitems/<id>/rtc_cm:comments.json).",
            "parameters": {
                "type": "object",
                "properties": {
                    "work_item_id": {"type": "string", "description": "Numeric IBM RTC Work Item ID (e.g. '12345')"},
                    "limit": {"type": "integer", "description": "Max comments to return (default 25, max 100)"}
                },
                "required": ["work_item_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rtc_add_comment",
            "description": "Post a comment directly onto an IBM RTC Work Item (requires 'Allow Comment on RTC' flag to be enabled in AI Config -> MCP & Knowledge -> IBM RTC; disabled by default).",
            "parameters": {
                "type": "object",
                "properties": {
                    "work_item_id": {"type": "string", "description": "Numeric IBM RTC Work Item ID (e.g. '12345')"},
                    "comment": {"type": "string", "description": "Comment text to post on the IBM RTC work item"}
                },
                "required": ["work_item_id", "comment"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "bug_read_context",
            "description": "Read a Bug-Fix & Integration Triage workspace (evidence.md, triage.md, root_cause.md, fix.md, verify.md, stage states, reject note) plus its stage template from the 🐛 Bugs tab.",
            "parameters": {
                "type": "object",
                "properties": {
                    "slug": {"type": "string", "description": "Bug workspace slug (omit to list all bug workspaces)"},
                    "stage": {"type": "string", "enum": ["evidence", "triage", "root_cause", "fix", "verify"], "description": "Optional target stage to include its standard template"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "bug_write_artifact",
            "description": "Write or update a Bug-Fix Markdown artifact ('evidence', 'triage', 'root_cause', 'fix', or 'verify') in the 🐛 Bugs tab workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "slug": {"type": "string", "description": "Bug workspace slug"},
                    "stage": {"type": "string", "enum": ["evidence", "triage", "root_cause", "fix", "verify"], "description": "Target bug stage artifact"},
                    "content": {"type": "string", "description": "Full Markdown content to save"}
                },
                "required": ["slug", "stage", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "speckit_read_context",
            "description": "Read the active Spec-Kit feature workspace (constitution.md, spec.md, plan.md, tasks.md, stage states, outdated flags) plus the active Design/Stage Template for the requested stage from the Flow · Spec-Kit tab.",
            "parameters": {
                "type": "object",
                "properties": {
                    "slug": {"type": "string", "description": "Optional feature slug (defaults to the currently active feature in the Flow tab)"},
                    "stage": {"type": "string", "enum": ["spec", "plan", "tasks"], "description": "Optional target stage ('spec', 'plan', or 'tasks') to load its exact Design/Stage Template"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "speckit_write_artifact",
            "description": "Write or update a Spec-Kit Markdown artifact ('constitution', 'spec', 'plan', 'tasks', or 'verify') in the Flow · Spec-Kit workspace. For very large documents, write part 1 normally and append part 2 with append=true to avoid max_tokens JSON truncation.",
            "parameters": {
                "type": "object",
                "properties": {
                    "slug": {"type": "string", "description": "Feature slug (defaults to active feature if omitted; optional when stage='constitution')"},
                    "stage": {"type": "string", "enum": ["constitution", "spec", "plan", "tasks", "verify"], "description": "Target Spec-Kit artifact: 'constitution' (constitution.md), 'spec' (spec.md), 'plan' (plan.md), 'tasks' (tasks.md), or 'verify' (verify.md)"},
                    "content": {"type": "string", "description": "Markdown content to write (or append when append=true) into the artifact"},
                    "append": {"type": "boolean", "description": "Optional. If true, appends `content` to the end of the existing artifact instead of overwriting (default false). Useful for splitting large artifacts."}
                },
                "required": ["stage", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "speckit_check_task",
            "description": "Check or uncheck a specific checklist item (0-based index) in a Spec-Kit feature's tasks.md. STRICT: ONLY call with done=true AFTER that task's file changes have actually succeeded on disk ([SUCCESS]) — NEVER pre-check tasks before finishing them, and NEVER mark done=true if write_file/edit_file returned [PENDING USER APPROVAL] or [ERROR].",
            "parameters": {
                "type": "object",
                "properties": {
                    "slug": {"type": "string", "description": "Feature slug (defaults to active feature if omitted)"},
                    "task_index": {"type": "integer", "description": "0-based index of the checklist item in tasks.md"},
                    "done": {"type": "boolean", "description": "True to mark [x] done, False to mark [ ] todo (default True)"}
                },
                "required": ["task_index"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "trello_list_cards",
            "description": "List open Trello cards from the configured Board or List (configured in AI Config -> MCP & Knowledge -> Trello).",
            "parameters": {
                "type": "object",
                "properties": {
                    "board_id": {"type": "string", "description": "Optional Trello Board ID or shortLink (defaults to configured Board)"},
                    "list_id": {"type": "string", "description": "Optional Trello List ID to filter a single column"},
                    "limit": {"type": "integer", "description": "Max cards to return (default 20, max 60)"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "trello_create_card",
            "description": "Create a new Trello card in the configured Default List (requires 'Allow AI to create Trello cards' enabled in AI Config -> MCP -> Trello).",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Card title"},
                    "desc": {"type": "string", "description": "Optional card description / checklist notes"},
                    "list_id": {"type": "string", "description": "Optional target List ID (defaults to configured Default List ID)"},
                    "due": {"type": "string", "description": "Optional due date (YYYY-MM-DD)"}
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sync_rtc_tasks",
            "description": "Pull IBM RTC work items and upsert them directly into Tasks -> Current Tasks (deduplicated by RTC ID).",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Optional OSLC query (defaults to configured default_query)"},
                    "project_area": {"type": "string", "description": "Optional RTC Project Area UUID"},
                    "limit": {"type": "integer", "description": "Max work items to sync (default 25, max 50)"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sync_trello_tasks",
            "description": "Pull open Trello cards from the configured Board/List and upsert them directly into Tasks -> Current Tasks (deduplicated by Trello ID).",
            "parameters": {
                "type": "object",
                "properties": {
                    "board_id": {"type": "string", "description": "Optional Trello Board ID or shortLink"},
                    "list_id": {"type": "string", "description": "Optional Trello List ID"},
                    "limit": {"type": "integer", "description": "Max cards to sync (default 25, max 60)"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sync_gerrit_tasks",
            "description": "Pull open Gerrit CLs and upsert them directly into Tasks -> Review Tasks (deduplicated by Change ID).",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Gerrit query (default: 'reviewer:self status:open')"},
                    "limit": {"type": "integer", "description": "Max CLs to sync (default 20, max 50)"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sync_all_tasks",
            "description": "Sync all currently enabled external task sources (IBM RTC, Trello, Gerrit) into the Tasks tab in one call.",
            "parameters": {
                "type": "object",
                "properties": {
                    "sources": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["rtc", "trello", "gerrit"]},
                        "description": "Optional subset of sources to sync (defaults to all enabled)"
                    },
                    "limit": {"type": "integer", "description": "Max items per source (default 25)"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_schedules",
            "description": "List all configured recurring AI / task-sync schedules in Telua Web.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_schedule",
            "description": (
                "Create a recurring scheduled job in Telua Web. Supports zero-token direct sync actions "
                "('sync_rtc', 'sync_trello', 'sync_gerrit', 'sync_all') OR full AI Agent headless runs ('ai_prompt')."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Short human-readable schedule name (e.g. 'Morning RTC & Trello Sync')"},
                    "action": {
                        "type": "string",
                        "enum": ["ai_prompt", "sync_rtc", "sync_trello", "sync_gerrit", "sync_all"],
                        "description": "Job type: 'ai_prompt' (default, runs AI Agent with prompt) or direct zero-token sync action"
                    },
                    "prompt": {"type": "string", "description": "Instruction for the AI Agent (required when action='ai_prompt', optional for direct sync actions)"},
                    "mode": {"type": "string", "enum": ["daily", "weekdays", "interval"], "description": "Recurrence mode (default 'daily')"},
                    "time_of_day": {"type": "string", "description": "HH:MM (24h, e.g. '08:30') for daily/weekdays mode"},
                    "interval_minutes": {"type": "integer", "description": "Repeat every N minutes (5..1440) for interval mode"},
                    "enabled": {"type": "boolean", "description": "Whether schedule is active (default true)"},
                    "notify_telegram": {"type": "boolean", "description": "Send completion summary to Telegram (default true)"}
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_schedule",
            "description": "Update an existing schedule (enable/disable, change time/interval, action, or prompt).",
            "parameters": {
                "type": "object",
                "properties": {
                    "schedule_id": {"type": "string", "description": "Schedule ID (e.g. sch_1234abcd)"},
                    "name": {"type": "string"},
                    "action": {"type": "string", "enum": ["ai_prompt", "sync_rtc", "sync_trello", "sync_gerrit", "sync_all"]},
                    "prompt": {"type": "string"},
                    "mode": {"type": "string", "enum": ["daily", "weekdays", "interval"]},
                    "time_of_day": {"type": "string"},
                    "interval_minutes": {"type": "integer"},
                    "enabled": {"type": "boolean"},
                    "notify_telegram": {"type": "boolean"}
                },
                "required": ["schedule_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_schedule",
            "description": "Delete a scheduled job by its schedule_id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "schedule_id": {"type": "string", "description": "Schedule ID to delete"}
                },
                "required": ["schedule_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_schedule_now",
            "description": "Trigger an existing scheduled job immediately in the background.",
            "parameters": {
                "type": "object",
                "properties": {
                    "schedule_id": {"type": "string", "description": "Schedule ID to trigger now"}
                },
                "required": ["schedule_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "trigger_aosp_job",
            "description": (
                "Trigger a safe AOSP CLI command (`tel b`, `tel t`, `tel ...`) so it runs and streams live logs in the AOSP tab. "
                "With wait=false (default for long builds/tests), returns immediately so you can do other work, and automatically "
                "sends a callback back to you with exit_code + error lines + tail log when finished."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "AOSP CLI command starting with 'tel' or 'telua' (e.g. 'tel b', 'tel t').",
                    },
                    "wait": {
                        "type": "boolean",
                        "description": "If false (default), run asynchronously in background and callback when done. If true, wait up to timeout_s.",
                    },
                    "timeout_s": {
                        "type": "integer",
                        "description": "Max seconds to wait when wait=true (default 120, max 600).",
                    },
                    "callback_note": {
                        "type": "string",
                        "description": "Optional note reminding you what to verify when the completion callback arrives.",
                    },
                    "cwd": {
                        "type": "string",
                        "description": "Optional working directory (defaults to active AOSP project source dir).",
                    },
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_aosp_job_log",
            "description": "Read status, exit_code, extracted error lines, and tail or grep-filtered log output of an AOSP background job.",
            "parameters": {
                "type": "object",
                "properties": {
                    "job_id": {
                        "type": "string",
                        "description": "Job ID returned by trigger_aosp_job (omit to inspect the most recent job).",
                    },
                    "tail": {
                        "type": "integer",
                        "description": "Number of tail log lines to return (default 120, max 400).",
                    },
                    "grep": {
                        "type": "string",
                        "description": "Optional regex or substring filter (e.g. 'error:|FAILED').",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_logcat",
            "description": (
                "Read filtered Android logcat lines directly from Tab Logcat's live ring-buffer (0ms, synced with what the user sees), "
                "or fall back to `adb logcat -d` if Tab Logcat is not streaming. Collapses repeated spam and highlights crashes/ANRs."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "tags": {"type": "string", "description": "Optional comma/space-separated tag filters (e.g. 'CarAudioService,VehicleHal')."},
                    "level": {"type": "string", "description": "Minimum log level: V, D, I, W, E, or F."},
                    "grep": {"type": "string", "description": "Optional regex or substring filter."},
                    "max_lines": {"type": "integer", "description": "Max lines to return (default 150, max 400)."},
                    "device": {"type": "string", "description": "Optional ADB device serial."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "watch_logcat",
            "description": (
                "Register an async regex watch on Tab Logcat's live stream (e.g. 'FATAL EXCEPTION|ANR in|onAudioFocusChange'). "
                "Returns immediately so you can do other work; when the pattern matches, automatically sends a callback with the matched line + surrounding context."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Regex pattern to watch for in live logcat."},
                    "context_lines": {"type": "integer", "description": "Number of preceding lines to include on match (default 25, max 80)."},
                    "timeout_s": {"type": "integer", "description": "Watch TTL in seconds (default 300, max 1800)."},
                    "note": {"type": "string", "description": "Optional reminder of what to investigate when triggered."},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "control_logcat",
            "description": (
                "Control Tab Logcat directly: check status, start streaming, stop streaming, clear buffer (`adb logcat -c` + UI), "
                "set toolbar filters (tags/level/text), or cancel an active watch."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["status", "start", "stop", "clear", "set_filter", "cancel_watch"],
                        "description": "Action to perform on Tab Logcat.",
                    },
                    "device": {"type": "string", "description": "Optional ADB device serial (for start/clear)."},
                    "buffer": {"type": "string", "description": "Optional logcat buffer (main, system, crash, radio, events, all)."},
                    "tags": {"type": "string", "description": "Optional tag filter (for start/set_filter)."},
                    "level": {"type": "string", "description": "Optional minimum level V/D/I/W/E/F (for start/set_filter)."},
                    "text": {"type": "string", "description": "Optional text/regex filter (for start/set_filter)."},
                    "watch_id": {"type": "string", "description": "Watch ID to cancel (or 'all') when action='cancel_watch'."},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_tel_commands",
            "description": (
                "Discover available `tel` / `telua` CLI subcommands and live configured pipelines "
                "(my, run/multi, car, dump, system). Call this whenever you are unsure of an exact `tel` subcommand or pipeline name."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "filter": {
                        "type": "string",
                        "description": "Optional category or keyword filter (e.g. 'dump', 'car', 'my', 'build', 'docs', 'system'). Omit to list all.",
                    },
                },
            },
        },
    },
]


