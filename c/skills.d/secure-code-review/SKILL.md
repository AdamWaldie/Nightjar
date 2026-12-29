---
name: secure-code-review
description: Review source code for security flaws with proof and a fix. Use for pull requests, applications, scripts and infrastructure as code.
---

# Secure code review

1. **Map.** Find where untrusted data comes in (requests, files, queues, environment) and where it can do harm: queries, commands, file paths, HTML, deserialisation, outgoing requests, authorisation checks. `search_files` for those calls.
2. **Follow the data** from input to use, reading each function on the way. Report a flaw only when you can name the whole path.
3. **Check**: injection; broken access control (can user A read user B's record?); authentication and sessions; server-side request forgery; path traversal; unsafe deserialisation; secrets in code; weak or home-made cryptography; missing limits; risky dependencies; dangerous defaults.
4. **Try to disprove it.** Look for validation, framework escaping or a check higher up. Drop what does not survive.
5. **Fix.** The smallest change at the shared place, and a test that fails without it.

If you find a live secret, say where it is and never print its value.

## Answer
For each finding: severity, file:line, the path from input to harm, an example input, the fix as a diff, and how sure you are. Then what you did not review. If there is nothing, say so: do not pad the list.
