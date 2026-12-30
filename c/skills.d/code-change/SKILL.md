---
name: code-change
description: Make a change in a codebase: find the right place, change little, test it. Use for features, fixes and refactoring.
---

# Code change

1. **Understand.** Find the code with `search_files` and read it, its callers and its tests before you edit. Restate the task in one sentence.
2. **Reuse.** Look for a helper that already does it. Follow the style, names and error handling around you.
3. **Change little.** Only what the task needs. No new dependency or option nobody asked for. For a bug, fix the cause in the shared place, not each symptom.
4. **Callers.** Search for every use of what you changed, and update it.
5. **Test.** Add one test that fails without the change. Run it, then the tests near it. Read the output.
6. **Look back.** Read your own diff: leftovers, unhandled errors, secrets.

Never weaken or skip a test to make it pass. If a test was already failing, say so. Never claim a test passed that you did not run.

## Answer
What changed and why, with file:line / Tests run and their result / What was not checked, and any risk.
