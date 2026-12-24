# Airlie tool mapping for Studio Stack

Skills speak in actions. In an Airlie chat they resolve to the tools below.

| Action skills request | Airlie |
|---|---|
| Invoke a skill | `skill(name)` |
| Read a skill's sibling file (a playbook, a reference, a script) | `skill(name, file)` |
| Create a todo list | `todo` |
| Dispatch a subagent | `task` (repository chats only). Load `studio-agent` and put its instructions in the brief. A subagent has no `skill` tool. |
| Read, create or edit a file; list or search files | repository chats: `read_file`, `write_file`, `edit_file`, `list_dir`, `grep`. Plain chat: not available; say what you would do, or write the content in your reply |
| Run a shell command, the tests or git | repository chats: `shell`, `run_tests`, `git`. Plain chat: not available; say what you would run |
| Search the web / fetch a URL | `web_search`, `web_fetch` |
| Ask the human | ask in your reply and stop; their answer is the next message |

If a skill asks for a tool this chat does not have, do the work inline or say what you would do. Never invent a tool call.
